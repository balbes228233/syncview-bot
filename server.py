#!/usr/bin/env python3
"""SyncView WebSocket relay with health endpoint and room state synchronization."""

import asyncio
from contextlib import contextmanager
import json
import sqlite3
import logging
import math
import os
import time
import re
import html
import json as jsonlib
import urllib.request
import hashlib
import hmac
import secrets

from urllib.parse import parse_qsl
from urllib.parse import urlparse, parse_qs, quote
from http import HTTPStatus
import websockets
from aiohttp import web, WSMsgType

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("syncview.server")
rooms = {}
# Shared with the Telegram bot database. Set DB_PATH to a persistent Render disk
# (for example /var/data/bot.db) to retain room state across deploys/restarts.
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE_DIR, "data", "bot.db"))


@contextmanager
def _db_connect():
    os.makedirs(os.path.dirname(os.path.abspath(DB_PATH)), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=20)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_room_storage():
    with _db_connect() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS rooms (
            id INTEGER PRIMARY KEY AUTOINCREMENT, creator_id INTEGER NOT NULL,
            video_url TEXT NOT NULL DEFAULT '', platform TEXT NOT NULL DEFAULT 'other',
            start_time INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            room_key TEXT UNIQUE, status TEXT NOT NULL DEFAULT 'active'
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS room_members (
            room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL, joined_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(room_id,user_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT NOT NULL DEFAULT '',
            last_name TEXT NOT NULL DEFAULT '', referral_code TEXT UNIQUE,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS user_profiles (
            user_id INTEGER PRIMARY KEY, display_name TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS subscriptions (
            user_id INTEGER PRIMARY KEY, plan TEXT NOT NULL, expires_at TEXT,
            is_lifetime INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS payments (
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,
            telegram_charge_id TEXT NOT NULL UNIQUE, provider_charge_id TEXT,
            plan TEXT NOT NULL, amount INTEGER NOT NULL, currency TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'paid', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS referrals (
            invited_user_id INTEGER PRIMARY KEY, referrer_user_id INTEGER NOT NULL,
            referral_code TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            first_purchase_at TEXT, bonus_granted INTEGER NOT NULL DEFAULT 0
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS admins (
            user_id INTEGER PRIMARY KEY, role TEXT NOT NULL DEFAULT 'moderator',
            created_by INTEGER, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        conn.execute("INSERT OR IGNORE INTO admins(user_id,role,created_by) VALUES(?,?,?)", (OWNER_ADMIN_ID,'owner',OWNER_ADMIN_ID))
        conn.execute("""CREATE TABLE IF NOT EXISTS global_settings (
            setting_key TEXT PRIMARY KEY, setting_value TEXT NOT NULL, updated_by INTEGER,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS admin_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT, actor_id INTEGER NOT NULL, action TEXT NOT NULL,
            target_id INTEGER, details_json TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS sync_room_state (
            room_id TEXT PRIMARY KEY,
            state_json TEXT NOT NULL,
            messages_json TEXT NOT NULL DEFAULT '[]',
            updated_at REAL NOT NULL
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS sync_room_permissions (
            room_key TEXT NOT NULL,
            user_id INTEGER NOT NULL,
            can_control INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(room_key, user_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS room_meta (
            room_id INTEGER PRIMARY KEY, title TEXT NOT NULL DEFAULT '',
            access_type TEXT NOT NULL DEFAULT 'code', password_hash TEXT,
            status TEXT NOT NULL DEFAULT 'active', closed_at TEXT,
            last_visited_at TEXT
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS room_permissions (
            room_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
            can_play_pause INTEGER NOT NULL DEFAULT 0,
            can_seek INTEGER NOT NULL DEFAULT 0,
            can_change_video INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(room_id,user_id)
        )""")
        conn.execute("""CREATE TABLE IF NOT EXISTS room_chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, room_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL, author TEXT NOT NULL, text TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            client_message_id TEXT UNIQUE
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_room_chat_room ON room_chat_messages(room_id,id DESC)")
        conn.commit()


def persist_room(room_id):
    room = rooms.get(room_id)
    if room is None:
        return
    state = room.get("state") or {}
    messages = room.get("messages") or []
    with _db_connect() as conn:
        conn.execute(
            """INSERT INTO sync_room_state(room_id,state_json,messages_json,updated_at)
               VALUES(?,?,?,?)
               ON CONFLICT(room_id) DO UPDATE SET
                 state_json=excluded.state_json,
                 messages_json=excluded.messages_json,
                 updated_at=excluded.updated_at""",
            (room_id, json.dumps(state, ensure_ascii=False),
             json.dumps(messages[-100:], ensure_ascii=False), time.time()),
        )
        conn.commit()


def restore_rooms():
    init_room_storage()
    restored = 0
    with _db_connect() as conn:
        rows = conn.execute(
            "SELECT room_id,state_json,messages_json FROM sync_room_state"
        ).fetchall()
    for room_id, state_json, messages_json in rows:
        try:
            state = json.loads(state_json)
            messages = json.loads(messages_json)
            if not isinstance(state, dict) or not isinstance(messages, list):
                continue
            owner_id = lookup_room_owner(room_id)
            rooms[room_id] = {
                "state": state, "clients": [], "messages": messages[-100:],
                "participants": {}, "start_time": _seconds(state.get("current_time")),
                "empty_since": None, "owner_id": owner_id, "room_key": room_id,
            }
            restored += 1
        except (TypeError, ValueError, json.JSONDecodeError):
            log.exception("Could not restore room state room=%s", room_id)
    log.info("ROOM_STORAGE restored=%d database=%s", restored, DB_PATH)
    return restored


EMPTY_ROOM_TTL = None  # Rooms are retained until an explicit owner-close flow is added.


BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
OWNER_ADMIN_ID = int(os.environ.get("ADMIN_ID", "8642254406"))
TELEGRAM_AUTH_MAX_AGE = 86400


def verify_telegram_init_data(init_data):
    """Verify Telegram Mini App initData and return the signed Telegram user."""
    if not BOT_TOKEN or not isinstance(init_data, str) or not init_data or len(init_data) > 8192:
        return None
    try:
        fields = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
        received_hash = fields.pop("hash", "")
        if not re.fullmatch(r"[0-9a-f]{64}", received_hash):
            return None
        data_check_string = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
        secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        calculated = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated, received_hash):
            return None
        auth_date = int(fields.get("auth_date", "0"))
        now = int(time.time())
        if auth_date <= 0 or auth_date > now + 60 or now - auth_date > TELEGRAM_AUTH_MAX_AGE:
            return None
        user = json.loads(fields.get("user", "{}"))
        user_id = int(user.get("id", 0))
        if user_id <= 0:
            return None
        return {"id": user_id, "first_name": str(user.get("first_name") or "Участник")[:50],
                "last_name": str(user.get("last_name") or "")[:50],
                "username": str(user.get("username") or "")[:32]}
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


def lookup_room_owner(room_key):
    """Resolve the room against the bot's persistent SQLite room registry."""
    try:
        with _db_connect() as conn:
            row = conn.execute(
                "SELECT r.creator_id FROM rooms r LEFT JOIN room_meta m ON m.room_id=r.id "
                "WHERE r.room_key=? AND COALESCE(r.status,'active')!='closed' AND COALESCE(m.status,'active')!='closed'",
                (str(room_key),),
            ).fetchone()
            if row is None:
                numeric = str(room_key).strip()
                if numeric.isdigit():
                    row = conn.execute("SELECT r.creator_id FROM rooms r LEFT JOIN room_meta m ON m.room_id=r.id "
                                       "WHERE r.id=? AND COALESCE(r.status,'active')!='closed' AND COALESCE(m.status,'active')!='closed'", (int(numeric),)).fetchone()
        return int(row[0]) if row else None
    except sqlite3.Error:
        log.exception("ROOM_AUTH database lookup failed")
        return None


def can_control_room(room, user_id, action=None):
    if not room or not user_id:
        return False
    if int(room.get("owner_id") or 0) == int(user_id):
        return True
    try:
        with _db_connect() as conn:
            row = conn.execute(
                "SELECT can_play_pause,can_seek,can_change_video FROM room_permissions "
                "WHERE room_id=(SELECT id FROM rooms WHERE room_key=? OR CAST(id AS TEXT)=? LIMIT 1) AND user_id=?",
                (room.get("room_key"), room.get("room_key"), int(user_id)),
            ).fetchone()
            legacy = conn.execute(
                "SELECT 1 FROM sync_room_permissions WHERE room_key=? AND user_id=? AND can_control=1",
                (room.get("room_key"), int(user_id)),
            ).fetchone()
        if legacy:
            return True
        if not row:
            return False
        if action == "play_pause": return bool(row[0])
        if action == "seek": return bool(row[1])
        if action == "change_video": return bool(row[2])
        return any(bool(x) for x in row)
    except sqlite3.Error:
        log.exception("ROOM_AUTH permission lookup failed")
        return False



def _seconds(value, default=0.0):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return max(0.0, min(number, 86400.0))


def cleanup_empty_rooms(now=None):
    # Deliberately do not expire rooms merely because everyone disconnected.
    # Explicit owner-controlled room closure is handled by a separate feature.
    return None


def participant_names(room):
    """Return a stable snapshot of names currently connected to a room."""
    return [item.get("name", "Гость") for item in room.get("participants", {}).values()]


def _get_path(request):
    # websockets 12 process_request receives (path, request_headers).
    # Newer versions pass (connection, request).
    if isinstance(request, str):
        return request
    return getattr(request, "path", "/")



def _search_normalize(value):
    value = html.unescape(str(value or "")).lower().replace("ё", "е")
    value = re.sub(r"https?://\S+", " ", value)
    value = re.sub(r"[^\w\s]", " ", value, flags=re.UNICODE)
    return re.sub(r"\s+", " ", value).strip()


def _youtube_initial_data(body):
    """Extract ytInitialData without relying on a fragile non-greedy JSON regex."""
    marker = re.search(r"ytInitialData\s*=\s*", body)
    if not marker:
        marker = re.search(r'"ytInitialData"\s*:\s*', body)
    if not marker:
        return None
    begin = body.find("{", marker.end())
    if begin < 0:
        return None
    depth, quoted, escaped = 0, False, False
    for pos in range(begin, min(len(body), begin + 8_000_000)):
        char = body[pos]
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                try:
                    return jsonlib.loads(body[begin:pos + 1])
                except Exception:
                    return None
    return None


def _video_search(query, sources):
    """Best-effort multi-provider public search with normalized relevance ranking."""
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36",
        "Accept-Language": "ru-RU,ru;q=0.9,en;q=0.7",
    }
    query_norm = _search_normalize(query)
    query_terms = set(query_norm.split())
    collected, seen = [], set()

    def add(source, link, title):
        link = html.unescape(str(link or "")).replace("\\u0026", "&").strip()
        title = html.unescape(re.sub(r"<[^>]+>", "", str(title or ""))).strip()
        if not link.startswith("https://") or not title:
            return
        if source == "youtube" and "youtube.com/watch?v=" not in link:
            return
        if source == "vk" and not re.search(r"(?:video|clip)-?\d+_\d+", link):
            return
        if source == "rutube" and "/video/" not in link:
            return
        key = re.sub(r"[?#].*$", "", link).rstrip("/").lower()
        if key in seen:
            return
        seen.add(key)
        title_norm = _search_normalize(title)
        title_terms = set(title_norm.split())
        overlap = len(query_terms & title_terms) / max(1, len(query_terms))
        phrase = 1.0 if query_norm and query_norm in title_norm else 0.0
        relevance = int(min(99, round(25 + overlap * 65 + phrase * 9)))
        collected.append({"url": link, "title": title[:180], "platform": source, "_score": overlap + phrase * 0.5, "relevance": relevance})

    for source in sources:
        try:
            bodies = []
            if source == "youtube":
                urls = ["https://www.youtube.com/results?search_query=" + quote(query)]
            elif source == "rutube":
                urls = ["https://rutube.ru/api/search/video/?format=json&query=" + quote(query)]
            elif source == "vk":
                urls = [
                    "https://vkvideo.ru/video?q=" + quote(query),
                    "https://vk.com/video?section=search&q=" + quote(query),
                ]
            else:
                continue
            for url in urls:
                try:
                    req = urllib.request.Request(url, headers=headers)
                    with urllib.request.urlopen(req, timeout=8) as response:
                        bodies.append(response.read(3_000_000).decode("utf-8", "replace"))
                    if source != "vk" or bodies[-1]:
                        # One good page is usually enough; VK gets a fallback if no IDs are found below.
                        if source != "vk":
                            break
                except Exception as exc:
                    log.info("video search provider %s endpoint failed: %s", source, exc)

            if source == "youtube":
                for body in bodies:
                    data = _youtube_initial_data(body)
                    if not data:
                        continue
                    def walk(obj):
                        if isinstance(obj, dict):
                            renderer = obj.get("videoRenderer")
                            if isinstance(renderer, dict):
                                yield renderer
                            for value in obj.values():
                                yield from walk(value)
                        elif isinstance(obj, list):
                            for value in obj:
                                yield from walk(value)
                    for video in walk(data):
                        vid = str(video.get("videoId") or "")
                        title_obj = video.get("title") or {}
                        title = "".join(part.get("text", "") for part in title_obj.get("runs", []) if isinstance(part, dict))
                        if not title:
                            title = title_obj.get("simpleText", "") if isinstance(title_obj, dict) else ""
                        if re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                            add(source, f"https://www.youtube.com/watch?v={vid}", title or "YouTube видео")
            elif source == "rutube":
                for body in bodies:
                    try:
                        data = jsonlib.loads(body)
                        items = data.get("results") or data.get("items") or data.get("data") or []
                        for item in items:
                            if not isinstance(item, dict):
                                continue
                            vid = str(item.get("id") or item.get("video_id") or "")
                            title = str(item.get("title") or item.get("name") or "Rutube видео")
                            if re.fullmatch(r"[a-fA-F0-9-]{32,36}", vid):
                                add(source, f"https://rutube.ru/video/{vid}/", title)
                    except Exception:
                        continue
            elif source == "vk":
                for body in bodies:
                    # Search pages expose video identifiers in links and embedded JSON.
                    patterns = [
                        r"(?:https?:\\?/\\?/)?(?:www\\.)?(?:vkvideo\\.ru|vk\\.com)/(?:video)?(-?\d+_\d+)",
                        r"video(-?\d+_\d+)",
                    ]
                    ids = []
                    for pattern in patterns:
                        ids.extend(re.findall(pattern, body))
                    # Pair an identifier with nearby title text when available.
                    for video_id in ids:
                        escaped_id = re.escape(video_id)
                        title = ""
                        nearby = re.search(r"(.{0,500})" + escaped_id + r"(.{0,500})", body, re.S)
                        if nearby:
                            chunk = nearby.group(1) + " " + nearby.group(2)
                            candidates = re.findall(r'"(?:title|name)"\s*:\s*"((?:\\.|[^"\\]){3,180})"', chunk)
                            if candidates:
                                title = candidates[-1]
                                try:
                                    title = jsonlib.loads('"' + title + '"')
                                except Exception:
                                    pass
                        add(source, f"https://vk.com/video{video_id}", title or f"VK Видео {video_id}")
        except Exception as exc:
            log.info("video search provider %s failed: %s", source, exc)

    # Rank by title match, then interleave providers to avoid one source dominating.
    collected.sort(key=lambda item: item["_score"], reverse=True)
    selected, counts = [], {source: 0 for source in sources}
    for item in collected:
        if len(selected) >= 10:
            break
        if counts.get(item["platform"], 0) >= 5:
            continue
        selected.append(item)
        counts[item["platform"]] = counts.get(item["platform"], 0) + 1
    for item in selected:
        item.pop("_score", None)
    return selected


def _auth_from_headers(headers):
    if headers is None or not hasattr(headers, "get"):
        return None
    value = headers.get("Authorization") or headers.get("authorization") or ""
    if value.startswith("tma "):
        return verify_telegram_init_data(value[4:].strip())
    value = headers.get("X-Telegram-Init-Data") or headers.get("x-telegram-init-data") or ""
    return verify_telegram_init_data(value)


def _room_row(room_key):
    with _db_connect() as conn:
        row = conn.execute("SELECT r.id,r.creator_id,r.video_url,r.platform,r.start_time,r.created_at,r.room_key,"
                           "COALESCE(m.title,''),CASE WHEN COALESCE(r.status,'active')='closed' THEN 'closed' ELSE COALESCE(m.status,'active') END,COALESCE(m.access_type,'code') "
                           "FROM rooms r LEFT JOIN room_meta m ON m.room_id=r.id "
                           "WHERE r.room_key=? OR CAST(r.id AS TEXT)=? LIMIT 1",
                           (str(room_key), str(room_key))).fetchone()
    return row


def _api_json(status, payload, origin="*"):
    body = json.dumps(payload, ensure_ascii=False).encode()
    return status, [("Content-Type", "application/json; charset=utf-8"),
                    ("Content-Length", str(len(body))), ("Access-Control-Allow-Origin", origin),
                    ("Access-Control-Allow-Headers", "Authorization, Content-Type"),
                    ("Cache-Control", "no-store")], body


def _profile_payload(user):
    with _db_connect() as conn:
        profile = conn.execute("SELECT display_name FROM user_profiles WHERE user_id=?", (user["id"],)).fetchone()
        owned = conn.execute("SELECT COUNT(*) FROM rooms WHERE creator_id=?", (user["id"],)).fetchone()[0]
        visited = conn.execute("SELECT COUNT(DISTINCT room_id) FROM room_members WHERE user_id=?", (user["id"],)).fetchone()[0]
        sub = conn.execute("SELECT plan,expires_at,is_lifetime FROM subscriptions WHERE user_id=?", (user["id"],)).fetchone()
    return {"id": user["id"], "first_name": user["first_name"], "last_name": user["last_name"],
            "username": user["username"], "display_name": profile[0] if profile else "",
            "rooms_created": owned, "rooms_visited": visited,
            "subscription": ({"plan": sub[0], "expires_at": sub[1], "lifetime": bool(sub[2])} if sub else None)}


async def process_request(path, request_headers=None):
    request_path = _get_path(path)
    parsed_request = urlparse(request_path)
    path = parsed_request.path
    headers = getattr(request_headers, "headers", request_headers)
    upgrade = ""
    if headers is not None and hasattr(headers, "get"):
        upgrade = headers.get("Upgrade") or headers.get("upgrade") or ""
    if str(upgrade).strip().lower() == "websocket":
        return None
    if path in ("/", "/health", "/healthz"):
        body = json.dumps({"status": "ok", "rooms": len(rooms)}).encode()
        return HTTPStatus.OK, [("Content-Type", "application/json"), ("Content-Length", str(len(body)))], body
    if path.startswith("/api/"):
        user = _auth_from_headers(headers)
        if user is None:
            return _api_json(HTTPStatus.UNAUTHORIZED, {"error": "telegram_auth_required"})
        if path == "/api/profile":
            return _api_json(HTTPStatus.OK, {"profile": _profile_payload(user)})
        if path == "/api/rooms":
            with _db_connect() as conn:
                rows = conn.execute("SELECT r.id,r.room_key,r.creator_id,r.platform,r.created_at,r.video_url,"
                                    "COALESCE(m.title,''),COALESCE(m.status,'active'),"
                                    "(SELECT COUNT(*) FROM room_members rm WHERE rm.room_id=r.id) "
                                    "FROM rooms r LEFT JOIN room_meta m ON m.room_id=r.id "
                                    "WHERE r.creator_id=? OR EXISTS(SELECT 1 FROM room_members rm WHERE rm.room_id=r.id AND rm.user_id=?) "
                                    "ORDER BY r.id DESC LIMIT 100", (user["id"], user["id"])).fetchall()
            data = [{"id": x[0], "code": x[1] or str(x[0]), "owner_id": x[2], "platform": x[3],
                     "created_at": x[4], "video_url": x[5], "title": x[6] or "Комната " + str(x[0]),
                     "status": x[7], "participants": x[8]} for x in rows]
            return _api_json(HTTPStatus.OK, {"rooms": data})
        if path.startswith("/api/room/") and path.endswith("/messages"):
            room_key = path[len("/api/room/"):-len("/messages")].strip("/")
            row = _room_row(room_key)
            if not row:
                return _api_json(HTTPStatus.NOT_FOUND, {"error": "room_not_found"})
            with _db_connect() as conn:
                allowed = row[1] == user["id"] or conn.execute("SELECT 1 FROM room_members WHERE room_id=? AND user_id=?", (row[0], user["id"])).fetchone()
                if not allowed:
                    return _api_json(HTTPStatus.FORBIDDEN, {"error": "room_access_denied"})
                messages = conn.execute("SELECT id,user_id,author,text,created_at FROM room_chat_messages WHERE room_id=? ORDER BY id DESC LIMIT 50", (row[0],)).fetchall()
            return _api_json(HTTPStatus.OK, {"messages": [{"id": m[0],"user_id":m[1],"author":m[2],"text":m[3],"created_at":m[4]} for m in reversed(messages)]})
    if path == "/api/video-search":
        params = parse_qs(parsed_request.query)
        query = (params.get("q") or [""])[0].strip()[:120]
        sources = [x for x in (params.get("sources") or ["youtube,vk,rutube"])[0].split(",") if x in {"youtube", "vk", "rutube"}]
        if not query:
            payload = {"results": [], "error": "Введите запрос"}
            status = HTTPStatus.BAD_REQUEST
        else:
            payload = {"results": await asyncio.to_thread(_video_search, query, sources)}
            status = HTTPStatus.OK
        body = json.dumps(payload, ensure_ascii=False).encode()
        return status, [("Content-Type", "application/json; charset=utf-8"), ("Content-Length", str(len(body))), ("Access-Control-Allow-Origin", "*"), ("Cache-Control", "no-store")], body
    return None


async def handler(ws, path=None):
    room_id = None
    name = "Гость"
    try:
        async for raw in ws:
            if len(raw) > 16_384:
                await ws.close(code=1009, reason="message too large")
                break
            try:
                data = json.loads(raw)
            except (json.JSONDecodeError, TypeError):
                await ws.send(json.dumps({"type": "error", "message": "invalid_json"}))
                continue
            if not isinstance(data, dict):
                continue
            kind = data.get("type")
            if kind == "join":
                requested_room = str(data.get("room_id", ""))[:80]
                if not requested_room:
                    await ws.send(json.dumps({"type": "error", "message": "room_required"}))
                    continue
                identity = verify_telegram_init_data(data.get("init_data", ""))
                if identity is None:
                    await ws.send(json.dumps({"type": "error", "message": "telegram_auth_required"}))
                    await ws.close(code=1008, reason="Telegram authentication required")
                    break
                owner_id = lookup_room_owner(requested_room)
                if owner_id is None:
                    await ws.send(json.dumps({"type": "error", "message": "room_not_found"}))
                    await ws.close(code=1008, reason="Room not found")
                    break
                if room_id and room_id != requested_room and ws in rooms.get(room_id, {}).get("clients", []):
                    old_room = rooms[room_id]
                    old_room["clients"].remove(ws)
                    old_room.get("participants", {}).pop(ws, None)
                    await broadcast(room_id, {"type": "user_left", "name": name, "participants": len(old_room["clients"]), "names": participant_names(old_room)})
                room_record = _room_row(requested_room)
                if room_record is None or room_record[8] == "closed":
                    await ws.send(json.dumps({"type": "error", "message": "room_closed_or_missing"}))
                    await ws.close(code=1008, reason="Room closed")
                    break
                room_id = requested_room
                name = (identity["first_name"] + ((" " + identity["last_name"]) if identity["last_name"] else ""))[:50]
                with _db_connect() as conn:
                    meta=conn.execute("SELECT access_type,password_hash FROM room_meta WHERE room_id=?",(room_record[0],)).fetchone()
                    already_member=bool(conn.execute("SELECT 1 FROM room_members WHERE room_id=? AND user_id=?",(room_record[0],identity["id"])).fetchone())
                    access_type=meta[0] if meta else "code"
                    if access_type == "private" and not already_member and identity["id"] != owner_id:
                        await ws.send(json.dumps({"type":"error","message":"invite_required"}))
                        await ws.close(code=1008,reason="Invite required")
                        break
                    if access_type == "password" and not already_member and identity["id"] != owner_id:
                        stored=meta[1] if meta else ""
                        try:
                            salt_hex,hash_hex=str(stored or "").split(":",1)
                            supplied=str(data.get("password") or "")
                            actual=hashlib.scrypt(supplied.encode(),salt=bytes.fromhex(salt_hex),n=2**14,r=8,p=1).hex()
                            if not hmac.compare_digest(actual,hash_hex): raise ValueError("bad password")
                        except Exception:
                            await ws.send(json.dumps({"type":"error","message":"wrong_password"}))
                            await ws.close(code=1008,reason="Room password required")
                            break
                    conn.execute("INSERT OR IGNORE INTO room_members(room_id,user_id) VALUES(?,?)", (room_record[0], identity["id"]))
                    conn.execute("UPDATE room_meta SET last_visited_at=CURRENT_TIMESTAMP WHERE room_id=?", (room_record[0],))
                    conn.commit()
                cleanup_empty_rooms()
                start_time = _seconds(data.get("start_time"))
                room = rooms.setdefault(room_id, {"state": {
                    "is_playing": False,
                    "current_time": start_time,
                    "video_url": str(data.get("video_url") or "")[:2048],
                    "platform": str(data.get("platform") or "other")[:30],
                    "last_update": time.time(),
                }, "clients": [], "messages": [], "participants": {}, "start_time": start_time, "empty_since": None,
                    "owner_id": owner_id, "room_key": requested_room})
                room["owner_id"] = owner_id
                room["room_key"] = requested_room
                room["empty_since"] = None
                room.setdefault("participants", {})
                # No host/owner role: every connected participant has equal controls.
                # The shared room state is authoritative for everyone.
                is_new_client = ws not in room["clients"]
                room["participants"][ws] = {"name": name, "user_id": identity["id"], "is_owner": identity["id"] == owner_id, "joined_at": time.time()}
                # Видео из любого join восстанавливает пустое состояние комнаты
                # (перезапуск сервера или вход по ссылке без параметров).
                seeded = False
                if data.get("video_url") and not room["state"].get("video_url"):
                    room["state"]["video_url"] = str(data["video_url"])[:2048]
                    room["state"]["platform"] = str(data.get("platform") or "other")[:30]
                    room["state"]["current_time"] = start_time
                    seeded = True
                if is_new_client:
                    room["clients"].append(ws)
                persist_room(room_id)
                await ws.send(json.dumps({"type": "init", "state": room["state"], "participants": len(room["clients"]), "names": participant_names(room), "messages": room.get("messages", [])}, ensure_ascii=False))
                if seeded:
                    await broadcast(room_id, {
                        "type": "video_changed",
                        "video": {"url": room["state"]["video_url"], "platform": room["state"]["platform"],
                                  "start_time": room["state"]["current_time"], "auto_play": False},
                        "state": room["state"], "changed_by": name,
                        "participants": len(room["clients"]), "names": participant_names(room),
                    }, exclude=ws)
                if is_new_client:
                    await broadcast(room_id, {"type": "user_joined", "name": name, "participants": len(room["clients"]), "names": participant_names(room)}, exclude=ws)
                log.info("join room=%s name=%s count=%d", room_id, name, len(room["clients"]))
            elif kind == "create_room":
                identity = verify_telegram_init_data(data.get("init_data", ""))
                if identity is None:
                    await ws.send(json.dumps({"type":"error","message":"telegram_auth_required"}))
                    continue
                title = str(data.get("title") or "Совместный просмотр").strip()[:80] or "Совместный просмотр"
                video_url = str(data.get("video_url") or "").strip()[:2048]
                platform = str(data.get("platform") or "other").strip().lower()[:20]
                key = "room_" + secrets.token_urlsafe(6).replace("-", "").replace("_", "")[:10].upper()
                with _db_connect() as conn:
                    cur = conn.execute("INSERT INTO rooms(creator_id,video_url,platform,start_time,room_key) VALUES(?,?,?,?,?)",
                                       (identity["id"], video_url, platform, 0, key))
                    new_id = cur.lastrowid
                    conn.execute("INSERT INTO room_members(room_id,user_id) VALUES(?,?)", (new_id, identity["id"]))
                    conn.execute("INSERT INTO room_meta(room_id,title,status,access_type) VALUES(?,?,'active','code')", (new_id,title))
                    conn.commit()
                await ws.send(json.dumps({"type":"room_created","room":{"id":new_id,"code":key,"title":title}}))
                log.info("ROOM_CREATED room=%s owner=%s", key, identity["id"])
            elif kind == "update_profile":
                identity = verify_telegram_init_data(data.get("init_data", ""))
                if identity is None:
                    await ws.send(json.dumps({"type":"error","message":"telegram_auth_required"}))
                    continue
                display_name = str(data.get("display_name") or "").strip()[:50]
                if not display_name:
                    await ws.send(json.dumps({"type":"error","message":"display_name_required"}))
                    continue
                with _db_connect() as conn:
                    conn.execute("INSERT INTO user_profiles(user_id,display_name) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET display_name=excluded.display_name,updated_at=CURRENT_TIMESTAMP",
                                 (identity["id"], display_name))
                    conn.commit()
                await ws.send(json.dumps({"type":"profile_updated","display_name":display_name}))
            elif kind == "ping":
                room = rooms.get(room_id) if room_id else None
                await ws.send(json.dumps({"type": "pong", "time": time.time(), "participants": len(room["clients"]) if room else 0, "names": participant_names(room) if room else []}))
            elif not room_id:
                await ws.send(json.dumps({"type": "error", "message": "join_first"}))
            elif kind == "update_state":
                room = rooms.get(room_id)
                identity = locals().get("identity")
                participant = room.get("participants", {}).get(ws, {}) if room else {}
                state = data.get("state") if isinstance(data.get("state"), dict) else {}
                actions = (["play_pause"] if "is_playing" in state else []) + (["seek"] if "current_time" in state else [])
                if not room or any(not can_control_room(room, participant.get("user_id"), action) for action in actions):
                    await ws.send(json.dumps({"type": "error", "message": "permission_denied"}))
                    continue
                changed = False
                if "is_playing" in state:
                    old_playing = room["state"]["is_playing"]
                    room["state"]["is_playing"] = bool(state["is_playing"])
                    if old_playing != room["state"]["is_playing"]:
                        changed = True
                if "current_time" in state:
                    try:
                        old_time = room["state"]["current_time"]
                        room["state"]["current_time"] = _seconds(state["current_time"], room["state"]["current_time"])
                        if abs(old_time - room["state"]["current_time"]) > 0.5:
                            changed = True
                    except (TypeError, ValueError):
                        pass
                room["state"]["last_update"] = time.time()
                room["state"]["version"] = int(room["state"].get("version",0)) + 1
                persist_room(room_id)
                # Рассылаем ВСЕМ включая отправителя для гарантии синхронизации
                await broadcast(room_id, {"type": "state_updated", "state": room["state"], "updated_by": name, "participants": len(room["clients"]), "names": participant_names(room)})
            elif kind == "change_video":
                room = rooms.get(room_id)
                participant = room.get("participants", {}).get(ws, {}) if room else {}
                if not room or not can_control_room(room, participant.get("user_id"), "change_video"):
                    await ws.send(json.dumps({"type": "error", "message": "permission_denied"}))
                    continue
                video = data.get("video") if isinstance(data.get("video"), dict) else {}
                video_url = str(video.get("url") or "").strip()
                video_platform = str(video.get("platform") or "").strip().lower()
                from urllib.parse import urlsplit
                parsed_url = urlsplit(video_url)
                valid_host = (parsed_url.scheme in {"http", "https"} and bool(parsed_url.hostname))
                if video_platform == "youtube":
                    valid_host = valid_host and parsed_url.hostname.lower().removeprefix("www.") in {"youtube.com", "m.youtube.com", "youtu.be"}
                elif video_platform == "vk":
                    valid_host = valid_host and parsed_url.hostname.lower().removeprefix("www.") in {"vk.com", "m.vk.com", "vkvideo.ru", "m.vkvideo.ru"}
                elif video_platform == "rutube":
                    valid_host = valid_host and parsed_url.hostname.lower().removeprefix("www.") in {"rutube.ru", "rutube.com"}
                elif video_platform == "direct":
                    valid_host = valid_host and parsed_url.path.lower().endswith((".mp4", ".m4v", ".webm", ".mov"))
                if not valid_host or len(video_url) > 2048 or video_platform not in {"youtube", "vk", "rutube", "direct"}:
                    await ws.send(json.dumps({"type": "error", "message": "invalid_video"}))
                    continue
                room = rooms.get(room_id)
                if room is None:
                    continue
                start_time = _seconds(video.get("start_time"))
                auto_play = bool(video.get("auto_play", False))
                room["state"].update({
                    "video_url": video_url,
                    "platform": video_platform,
                    "current_time": start_time,
                    "is_playing": auto_play,
                    "last_update": time.time(),
                    "version": int(room["state"].get("version",0)) + 1,
                })
                persist_room(room_id)
                # Рассылаем ВСЕМ включая отправителя для гарантии синхронизации
                await broadcast(room_id, {
                    "type": "video_changed",
                    "video": {"url": video_url, "platform": video_platform, "start_time": start_time, "auto_play": auto_play},
                    "state": room["state"],
                    "changed_by": name,
                    "participants": len(room["clients"]), "names": participant_names(room),
                })
            elif kind == "chat_message":
                msg = data.get("message") if isinstance(data.get("message"), dict) else {}
                text = str(msg.get("text") or "").strip()
                if not text:
                    continue
                participant = rooms.get(room_id, {}).get("participants", {}).get(ws, {})
                user_id = int(participant.get("user_id") or 0)
                client_message_id = str(msg.get("client_message_id") or "")[:80] or None
                if len(text) > 1000 or not user_id:
                    continue
                with _db_connect() as conn:
                    try:
                        cur = conn.execute("INSERT INTO room_chat_messages(room_id,user_id,author,text,client_message_id) VALUES((SELECT id FROM rooms WHERE room_key=? OR CAST(id AS TEXT)=? LIMIT 1),?,?,?,?)",
                                           (room_id, room_id, user_id, name, text[:1000], client_message_id))
                        message_id = cur.lastrowid
                        conn.commit()
                    except sqlite3.IntegrityError:
                        continue
                item = {"id": message_id, "text": text[:1000], "time": time.strftime("%H:%M"), "author": name, "user_id": user_id}
                room = rooms.get(room_id)
                if room is not None:
                    room.setdefault("messages", []).append(item)
                    room["messages"] = room["messages"][-100:]
                    persist_room(room_id)
                await broadcast(room_id, {"type": "new_message", "message": item, "author": name}, exclude=ws)
            elif kind == "close_room":
                room = rooms.get(room_id)
                participant = room.get("participants", {}).get(ws, {}) if room else {}
                if not room or int(participant.get("user_id") or 0) != int(room.get("owner_id") or 0):
                    await ws.send(json.dumps({"type": "error", "message": "owner_only"}))
                    continue
                record = _room_row(room_id)
                if record:
                    with _db_connect() as conn:
                        conn.execute("UPDATE rooms SET status='closed' WHERE id=?",(record[0],))
                        conn.execute("UPDATE rooms SET status='closed' WHERE id=?",(record[0],))
                        conn.execute("INSERT OR REPLACE INTO room_meta(room_id,title,status,closed_at) VALUES(?,?, 'closed', CURRENT_TIMESTAMP)",
                                     (record[0], record[7] or ("Комната " + str(record[0]))))
                        conn.commit()
                await broadcast(room_id, {"type": "room_closed", "by": name})
                for client in list(room.get("clients", [])):
                    try: await client.close(code=1000, reason="Room closed by owner")
                    except Exception: pass
                room["clients"].clear()
                room["participants"].clear()
                rooms.pop(room_id, None)
                log.info("ROOM_CLOSED room=%s owner=%s", room_id, participant.get("user_id"))
            elif kind == "set_permission":
                room = rooms.get(room_id)
                participant = room.get("participants", {}).get(ws, {}) if room else {}
                if not room or int(participant.get("user_id") or 0) != int(room.get("owner_id") or 0):
                    await ws.send(json.dumps({"type": "error", "message": "owner_only"}))
                    continue
                target_id = int(data.get("user_id") or 0)
                permissions = data.get("permissions") if isinstance(data.get("permissions"), dict) else {}
                with _db_connect() as conn:
                    row = _room_row(room_id)
                    if row and target_id > 0:
                        conn.execute("INSERT INTO room_permissions(room_id,user_id,can_play_pause,can_seek,can_change_video) VALUES(?,?,?,?,?) "
                                     "ON CONFLICT(room_id,user_id) DO UPDATE SET can_play_pause=excluded.can_play_pause,can_seek=excluded.can_seek,can_change_video=excluded.can_change_video",
                                     (row[0], target_id, int(bool(permissions.get("play_pause"))), int(bool(permissions.get("seek"))), int(bool(permissions.get("change_video")))))
                        conn.commit()
                await ws.send(json.dumps({"type":"permission_updated","user_id":target_id,"permissions":permissions}))
    except websockets.exceptions.ConnectionClosed:
        pass
    except Exception:
        log.exception("websocket handler failed")
    finally:
        if room_id and room_id in rooms:
            clients = rooms[room_id]["clients"]
            if ws in clients:
                clients.remove(ws)
            rooms[room_id].get("participants", {}).pop(ws, None)
            count = len(clients)
            await broadcast(room_id, {"type": "user_left", "name": name, "participants": count, "names": participant_names(rooms[room_id])})
            if not count:
                rooms[room_id]["empty_since"] = time.time()


async def broadcast(room_id, message, exclude=None):
    room = rooms.get(room_id)
    if not room:
        return
    payload = json.dumps(message, ensure_ascii=False)
    clients = list(room["clients"])
    results = await asyncio.gather(*(client.send(payload) for client in clients if client is not exclude), return_exceptions=True)
    for client, result in zip([c for c in clients if c is not exclude], results):
        if isinstance(result, Exception) and client in room["clients"]:
            room["clients"].remove(client)


async def room_janitor():
    while True:
        await asyncio.sleep(3)
        cleanup_empty_rooms()
        try:
            with _db_connect() as conn:
                closed = conn.execute("SELECT r.room_key,CAST(r.id AS TEXT) FROM rooms r LEFT JOIN room_meta m ON m.room_id=r.id WHERE COALESCE(r.status,'active')='closed' OR COALESCE(m.status,'active')='closed'").fetchall()
            for room_key, numeric_id in closed:
                for key in {str(room_key or numeric_id), str(numeric_id)}:
                    room=rooms.get(key)
                    if not room: continue
                    await broadcast(key,{"type":"room_closed","by":"Владелец"})
                    for client in list(room.get("clients",[])):
                        try: await client.close(code=1000,reason="Room closed by owner")
                        except Exception: pass
                    rooms.pop(key,None)
        except sqlite3.Error:
            log.exception("ROOM_JANITOR_DATABASE_ERROR")


class AiohttpSocketAdapter:
    """Small adapter so the existing room protocol can run on aiohttp's WS server."""
    def __init__(self, socket): self.socket = socket
    def __aiter__(self): return self._iterate()
    async def _iterate(self):
        async for message in self.socket:
            if message.type == WSMsgType.TEXT:
                yield message.data
            elif message.type in (WSMsgType.CLOSE, WSMsgType.CLOSED, WSMsgType.ERROR):
                break
    async def send(self, payload): await self.socket.send_str(payload)
    async def close(self, code=1000, reason=""):
        await self.socket.close(code=code, message=str(reason).encode()[:120])


def _json_response(payload, status=200):
    return web.json_response(payload, status=status, headers={"Cache-Control":"no-store", "Access-Control-Allow-Origin":"*", "Access-Control-Allow-Headers":"Content-Type, X-Telegram-Init-Data, Authorization", "Access-Control-Allow-Methods":"GET,POST,PATCH,OPTIONS"})


def _require_user(request):
    user = _auth_from_headers(request.headers)
    if user is None:
        raise web.HTTPUnauthorized(text='{"error":"telegram_auth_required"}', content_type="application/json")
    code=hashlib.sha256(f"syncview-ref:{user['id']}".encode()).hexdigest()[:10].upper()
    with _db_connect() as conn:
        conn.execute("INSERT INTO users(user_id,username,first_name,last_name,referral_code) VALUES(?,?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET username=excluded.username,first_name=excluded.first_name,last_name=excluded.last_name,updated_at=CURRENT_TIMESTAMP",(user['id'],user.get('username',''),user.get('first_name',''),user.get('last_name',''),code))
        conn.commit()
    return user


def _room_summary_rows(user_id):
    with _db_connect() as conn:
        return conn.execute("SELECT r.id,r.room_key,r.creator_id,r.platform,r.created_at,r.video_url,COALESCE(m.title,''),CASE WHEN COALESCE(r.status,'active')='closed' THEN 'closed' ELSE COALESCE(m.status,'active') END,COALESCE((SELECT COUNT(*) FROM room_members rm WHERE rm.room_id=r.id),0) FROM rooms r LEFT JOIN room_meta m ON m.room_id=r.id WHERE r.creator_id=? OR EXISTS(SELECT 1 FROM room_members rm WHERE rm.room_id=r.id AND rm.user_id=?) ORDER BY r.id DESC LIMIT 100", (user_id,user_id)).fetchall()


def _subscription_active(conn, user_id):
    row = conn.execute("SELECT plan,expires_at,is_lifetime FROM subscriptions WHERE user_id=?", (user_id,)).fetchone()
    if not row: return None
    if row[2]: return {"plan":row[0],"ends_at":None,"lifetime":True}
    expires = row[1]
    if not expires: return None
    try:
        from datetime import datetime, timezone
        expiry = datetime.fromisoformat(expires.replace("Z", "+00:00"))
        if expiry.tzinfo is None: expiry = expiry.replace(tzinfo=timezone.utc)
        if expiry <= datetime.now(timezone.utc): return None
    except ValueError: return None
    return {"plan":row[0],"ends_at":expires,"lifetime":False}


def _admin_role(conn, user_id):
    if int(user_id) == OWNER_ADMIN_ID: return "owner"
    row = conn.execute("SELECT role FROM admins WHERE user_id=?", (int(user_id),)).fetchone()
    return row[0] if row else None


async def api_video_search(request):
    user=_require_user(request)
    query=request.query.get("q","").strip()[:120]
    sources=[x for x in request.query.get("sources","youtube,vk,rutube").split(",") if x in {"youtube","vk","rutube"}]
    if not query: return _json_response({"results":[],"error":"Введите запрос"},400)
    results=await asyncio.to_thread(_video_search,query,sources)
    return _json_response({"results":results})


async def api_me(request):
    user = _require_user(request)
    if request.method == "PATCH":
        body = await request.json()
        display = str(body.get("display_name") or "").strip()[:50]
        if not display: return _json_response({"error":"display_name_required"},400)
        with _db_connect() as conn:
            conn.execute("INSERT INTO user_profiles(user_id,display_name) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET display_name=excluded.display_name,updated_at=CURRENT_TIMESTAMP", (user["id"],display)); conn.commit()
    with _db_connect() as conn:
        profile = conn.execute("SELECT display_name FROM user_profiles WHERE user_id=?", (user["id"],)).fetchone()
        created = conn.execute("SELECT COUNT(*) FROM rooms WHERE creator_id=?", (user["id"],)).fetchone()[0]
        visited = conn.execute("SELECT COUNT(DISTINCT room_id) FROM room_members WHERE user_id=?", (user["id"],)).fetchone()[0]
        subscription = _subscription_active(conn,user["id"])
        referral_count = conn.execute("SELECT COUNT(*) FROM referrals WHERE referrer_user_id=?",(user["id"],)).fetchone()[0]
        referral_purchases = conn.execute("SELECT COUNT(*) FROM referrals WHERE referrer_user_id=? AND first_purchase_at IS NOT NULL",(user["id"],)).fetchone()[0]
        theme_row=conn.execute("SELECT setting_value FROM global_settings WHERE setting_key='theme'").fetchone()
    code = hashlib.sha256(f"syncview-ref:{user['id']}".encode()).hexdigest()[:10].upper()
    return _json_response({"id":user["id"],"first_name":user["first_name"],"last_name":user["last_name"],"username":user["username"],"display_name":profile[0] if profile else "","rooms_created":created,"rooms_count":visited,"rooms_visited":visited,"subscription":subscription,"referral_code":code,"theme":theme_row[0] if theme_row else "winter","referrals":{"registered":referral_count,"first_purchases":referral_purchases,"bonus_enabled":os.environ.get("REFERRAL_BONUS_ENABLED","false").lower()=="true"}})


async def api_rooms(request):
    user = _require_user(request)
    if request.method == "GET":
        rows = _room_summary_rows(user["id"])
        return _json_response({"rooms":[{"id":r[0],"code":r[1] or str(r[0]),"owner_id":r[2],"platform":r[3],"created_at":r[4],"video_url":r[5],"name":r[6] or f"Комната {r[0]}","title":r[6] or f"Комната {r[0]}","status":r[7],"participants":r[8]} for r in rows]})
    body = await request.json()
    title = str(body.get("name") or "Комната SyncView").strip()[:80] or "Комната SyncView"
    access = str(body.get("access") or "code")
    if access not in {"code","password","private"}: return _json_response({"error":"invalid_access_type"},400)
    password = str(body.get("password") or "")
    if access == "password" and not (6 <= len(password) <= 128): return _json_response({"error":"password_length_6_128"},400)
    password_hash = None
    # Store salt alongside hash as salt:hash.
    if password:
        salt = secrets.token_bytes(16)
        password_hash = salt.hex() + ":" + hashlib.scrypt(password.encode(),salt=salt,n=2**14,r=8,p=1).hex()
    key = "room_" + secrets.token_urlsafe(7).replace("-", "").replace("_", "")[:10].upper()
    with _db_connect() as conn:
        cur = conn.execute("INSERT INTO rooms(creator_id,video_url,platform,start_time,room_key) VALUES(?,?,?,?,?)",(user["id"],"","other",0,key))
        room_id=cur.lastrowid
        conn.execute("INSERT INTO room_members(room_id,user_id) VALUES(?,?)",(room_id,user["id"]))
        conn.execute("INSERT INTO room_meta(room_id,title,access_type,password_hash,status) VALUES(?,?,?,?, 'active')",(room_id,title,access,password_hash))
        conn.commit()
    log.info("ROOM_CREATED room=%s owner=%s",key,user["id"])
    return _json_response({"id":room_id,"code":key,"name":title,"status":"active"},201)


async def api_join_room(request):
    user = _require_user(request); body=await request.json()
    code=str(body.get("code") or "").strip()[:80]; password=str(body.get("password") or "")
    row=_room_row(code)
    if not row or row[8]=="closed": return _json_response({"error":"room_not_found_or_closed"},404)
    with _db_connect() as conn:
        meta=conn.execute("SELECT access_type,password_hash FROM room_meta WHERE room_id=?",(row[0],)).fetchone()
        if meta and meta[0]=="private" and row[1]!=user["id"]: return _json_response({"error":"invite_required"},403)
        if meta and meta[0]=="password":
            stored=meta[1] or ""
            try:
                salt_hex,hash_hex=stored.split(":",1); actual=hashlib.scrypt(password.encode(),salt=bytes.fromhex(salt_hex),n=2**14,r=8,p=1).hex()
                if not hmac.compare_digest(actual,hash_hex): return _json_response({"error":"wrong_password"},403)
            except Exception: return _json_response({"error":"wrong_password"},403)
        conn.execute("INSERT OR IGNORE INTO room_members(room_id,user_id) VALUES(?,?)",(row[0],user["id"]))
        conn.execute("UPDATE room_meta SET last_visited_at=CURRENT_TIMESTAMP WHERE room_id=?",(row[0],)); conn.commit()
    return _json_response({"id":row[0],"code":row[6] or str(row[0]),"name":row[7] or f"Комната {row[0]}"})


async def api_room_messages(request):
    user=_require_user(request); key=request.match_info["room"]
    row=_room_row(key)
    if not row: return _json_response({"error":"room_not_found"},404)
    with _db_connect() as conn:
        allowed=row[1]==user["id"] or conn.execute("SELECT 1 FROM room_members WHERE room_id=? AND user_id=?",(row[0],user["id"])).fetchone()
        if not allowed: return _json_response({"error":"room_access_denied"},403)
        before=request.query.get("before")
        if before and before.isdigit(): rows=conn.execute("SELECT id,user_id,author,text,created_at FROM room_chat_messages WHERE room_id=? AND id<? ORDER BY id DESC LIMIT 50",(row[0],int(before))).fetchall()
        else: rows=conn.execute("SELECT id,user_id,author,text,created_at FROM room_chat_messages WHERE room_id=? ORDER BY id DESC LIMIT 50",(row[0],)).fetchall()
    return _json_response({"messages":[{"id":x[0],"user_id":x[1],"author":x[2],"text":x[3],"created_at":x[4]} for x in reversed(rows)]})


async def api_close_room(request):
    user=_require_user(request); key=request.match_info["room"]
    row=_room_row(key)
    if not row: return _json_response({"error":"room_not_found"},404)
    if row[1] != user["id"]: return _json_response({"error":"owner_only"},403)
    with _db_connect() as conn:
        conn.execute("UPDATE rooms SET status='closed' WHERE id=?",(row[0],))
        conn.execute("INSERT INTO room_meta(room_id,title,status,closed_at) VALUES(?,?,'closed',CURRENT_TIMESTAMP) ON CONFLICT(room_id) DO UPDATE SET status='closed',closed_at=CURRENT_TIMESTAMP",(row[0],row[7] or f"Комната {row[0]}")); conn.commit()
    room_keys={str(row[6] or row[0]),str(row[0])}
    for room_key in room_keys:
        room=rooms.get(room_key)
        if room:
            await broadcast(room_key,{"type":"room_closed","by":user.get("first_name","Владелец")})
            for client in list(room.get("clients",[])):
                try: await client.close(code=1000,reason="Room closed by owner")
                except Exception: pass
            rooms.pop(room_key,None)
    log.info("ROOM_CLOSED room=%s owner=%s",room_key,user["id"])
    return _json_response({"ok":True,"status":"closed"})


async def api_plans(request):
    _require_user(request)
    return _json_response({"plans":[{"id":"7d","days":7,"stars":15},{"id":"30d","days":30,"stars":50},{"id":"lifetime","days":None,"stars":65}]})


async def api_invoice(request):
    user=_require_user(request); body=await request.json(); plan=str(body.get("plan") or "")
    prices={"7d":(15,"7 дней"),"30d":(50,"30 дней"),"lifetime":(65,"Навсегда")}
    if plan not in prices: return _json_response({"error":"invalid_plan"},400)
    token=os.environ.get("BOT_TOKEN","").strip()
    if not token: return _json_response({"error":"payments_not_configured"},503)
    amount,label=prices[plan]; payload=f"syncview:{plan}:{user['id']}"
    params={"title":f"SyncView — {label}","description":f"Подписка SyncView: {label}","payload":payload,"currency":"XTR","prices":[{"label":label,"amount":amount}]}
    def call_api():
        req=urllib.request.Request(f"https://api.telegram.org/bot{token}/createInvoiceLink",data=json.dumps(params).encode(),headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req,timeout=15) as response: return json.loads(response.read())
    try:
        result=await asyncio.to_thread(call_api)
        if not result.get("ok"): raise RuntimeError("Telegram rejected invoice link")
        return _json_response({"url":result["result"]})
    except Exception:
        log.exception("PAYMENT_INVOICE_CREATE_FAILED user=%s",user["id"])
        return _json_response({"error":"invoice_creation_failed"},502)


async def api_admin_overview(request):
    user=_require_user(request)
    with _db_connect() as conn:
        role=_admin_role(conn,user["id"])
        if not role: return _json_response({"error":"admin_required"},403)
        users=conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        room_count=conn.execute("SELECT COUNT(*) FROM rooms r LEFT JOIN room_meta m ON m.room_id=r.id WHERE COALESCE(r.status,'active')='active' AND COALESCE(m.status,'active')='active'").fetchone()[0]
        payments=conn.execute("SELECT COUNT(*) FROM payments WHERE status='paid'").fetchone()[0]
        subs=conn.execute("SELECT COUNT(*) FROM subscriptions").fetchone()[0]
    return _json_response({"users":users,"rooms":room_count,"payments":payments,"subscriptions":subs,"role":role})


async def api_admin_users(request):
    user=_require_user(request); q=request.query.get("q","").strip()
    with _db_connect() as conn:
        if not _admin_role(conn,user["id"]): return _json_response({"error":"admin_required"},403)
        if q.isdigit(): rows=conn.execute("SELECT u.user_id,COALESCE(p.display_name,u.first_name),u.username FROM users u LEFT JOIN user_profiles p ON p.user_id=u.user_id WHERE u.user_id=? LIMIT 20",(int(q),)).fetchall()
        else:
            needle=q.lstrip("@")[:50]
            rows=conn.execute("SELECT u.user_id,COALESCE(p.display_name,u.first_name),u.username FROM users u LEFT JOIN user_profiles p ON p.user_id=u.user_id WHERE u.username LIKE ? OR p.display_name LIKE ? LIMIT 20",("%"+needle+"%","%"+needle+"%")).fetchall()
    return _json_response({"users":[{"id":r[0],"name":r[1] or "Пользователь","username":r[2] or ""} for r in rows]})


async def api_admin_subscriptions(request):
    user=_require_user(request); body=await request.json()
    with _db_connect() as conn:
        role=_admin_role(conn,user["id"])
        if not role: return _json_response({"error":"admin_required"},403)
        target=int(body.get("user_id") or 0); plan=str(body.get("plan") or "30d")
        if target<=0: return _json_response({"error":"invalid_user_id"},400)
        if request.path.endswith("/revoke"):
            exists=conn.execute("SELECT 1 FROM subscriptions WHERE user_id=?",(target,)).fetchone()
            if not exists: return _json_response({"ok":False,"message":"У этого пользователя не было доступа"},404)
            conn.execute("DELETE FROM subscriptions WHERE user_id=?",(target,)); action="SUBSCRIPTION_REVOKED"
        else:
            from datetime import datetime,timedelta,timezone
            if plan not in {"7d","30d","lifetime"}: return _json_response({"error":"invalid_plan"},400)
            expires=None if plan=="lifetime" else (datetime.now(timezone.utc)+timedelta(days=7 if plan=="7d" else 30)).isoformat()
            conn.execute("INSERT INTO subscriptions(user_id,plan,expires_at,is_lifetime) VALUES(?,?,?,?) ON CONFLICT(user_id) DO UPDATE SET plan=excluded.plan,expires_at=excluded.expires_at,is_lifetime=excluded.is_lifetime,updated_at=CURRENT_TIMESTAMP",(target,plan,expires,int(plan=="lifetime")))
            action="SUBSCRIPTION_GRANTED"
        conn.execute("INSERT INTO admin_logs(actor_id,action,target_id,details_json) VALUES(?,?,?,?)",(user["id"],action,target,json.dumps({"plan":plan},ensure_ascii=False)))
        conn.commit()
    return _json_response({"ok":True,"action":action})


async def api_admin_admins(request):
    user=_require_user(request)
    if user["id"] != OWNER_ADMIN_ID: return _json_response({"error":"owner_only"},403)
    body=await request.json(); target=int(body.get("user_id") or 0)
    if target<=0 or target==OWNER_ADMIN_ID: return _json_response({"error":"invalid_target"},400)
    with _db_connect() as conn:
        if request.method=="POST":
            conn.execute("INSERT INTO admins(user_id,role,created_by) VALUES(?,?,?) ON CONFLICT(user_id) DO UPDATE SET role='moderator',created_by=excluded.created_by",(target,"moderator",user["id"]))
            action="ADMIN_ASSIGNED"
        else:
            conn.execute("DELETE FROM admins WHERE user_id=? AND user_id!=?",(target,OWNER_ADMIN_ID)); action="ADMIN_REMOVED"
        conn.execute("INSERT INTO admin_logs(actor_id,action,target_id) VALUES(?,?,?)",(user["id"],action,target)); conn.commit()
    return _json_response({"ok":True,"action":action})


async def api_admin_theme(request):
    user=_require_user(request); body=await request.json(); theme=str(body.get("theme") or "")
    if user["id"]!=OWNER_ADMIN_ID: return _json_response({"error":"owner_only"},403)
    if theme not in {"winter","spring","summer","autumn"}: return _json_response({"error":"invalid_theme"},400)
    with _db_connect() as conn:
        conn.execute("INSERT INTO global_settings(setting_key,setting_value,updated_by) VALUES('theme',?,?) ON CONFLICT(setting_key) DO UPDATE SET setting_value=excluded.setting_value,updated_by=excluded.updated_by,updated_at=CURRENT_TIMESTAMP",(theme,user["id"]))
        conn.execute("INSERT INTO admin_logs(actor_id,action,details_json) VALUES(?,?,?)",(user["id"],"GLOBAL_THEME_UPDATED",json.dumps({"theme":theme}))); conn.commit()
    return _json_response({"ok":True,"theme":theme})


async def api_health(request): return _json_response({"status":"ok","rooms":len(rooms),"database":"sqlite"})
async def api_options(request): return web.Response(status=204,headers={"Access-Control-Allow-Origin":"*","Access-Control-Allow-Headers":"Content-Type, X-Telegram-Init-Data, Authorization","Access-Control-Allow-Methods":"GET,POST,PATCH,OPTIONS"})


async def websocket_route(request):
    socket=web.WebSocketResponse(max_msg_size=16_384,heartbeat=20)
    await socket.prepare(request)
    await handler(AiohttpSocketAdapter(socket))
    return socket


async def main():
    port=int(os.environ.get("PORT","10000"))
    restore_rooms()
    janitor=asyncio.create_task(room_janitor())
    app=web.Application(client_max_size=32*1024)
    app.router.add_get("/",api_health); app.router.add_get("/health",api_health); app.router.add_get("/healthz",api_health)
    app.router.add_route("OPTIONS","/{tail:.*}",api_options)
    app.router.add_route("GET","/api/me",api_me); app.router.add_route("PATCH","/api/me",api_me)
    app.router.add_get("/api/video-search",api_video_search)
    app.router.add_route("GET","/api/rooms",api_rooms); app.router.add_route("POST","/api/rooms",api_rooms)
    app.router.add_post("/api/rooms/join",api_join_room); app.router.add_delete("/api/rooms/{room}",api_close_room)
    app.router.add_get("/api/rooms/{room}/messages",api_room_messages)
    app.router.add_get("/api/subscriptions/plans",api_plans); app.router.add_post("/api/subscriptions/invoice",api_invoice)
    app.router.add_get("/api/admin/overview",api_admin_overview); app.router.add_get("/api/admin/users",api_admin_users)
    app.router.add_post("/api/admin/subscriptions",api_admin_subscriptions); app.router.add_post("/api/admin/subscriptions/revoke",api_admin_subscriptions)
    app.router.add_post("/api/admin/theme",api_admin_theme)
    app.router.add_post("/api/admin/admins",api_admin_admins); app.router.add_delete("/api/admin/admins",api_admin_admins)
    app.router.add_get("/ws",websocket_route)
    runner=web.AppRunner(app,access_log=None)
    await runner.setup(); site=web.TCPSite(runner,"0.0.0.0",port); await site.start()
    log.info("SERVER_STARTED port=%d database=%s",port,DB_PATH)
    try: await asyncio.Future()
    finally:
        janitor.cancel()
        await runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
