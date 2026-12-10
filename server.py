#!/usr/bin/env python3
"""SyncView WebSocket relay with health endpoint and room state synchronization."""

import asyncio
import json
import logging
import math
import os
import time
from http import HTTPStatus
from urllib.parse import urlparse

import websockets

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("syncview.server")
rooms = {}
EMPTY_ROOM_TTL = 6 * 60 * 60


def _seconds(value, default=0.0):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(number):
        return default
    return max(0.0, min(number, 86400.0))


def cleanup_empty_rooms(now=None):
    now = time.time() if now is None else now
    for room_id, room in list(rooms.items()):
        empty_since = room.get("empty_since")
        if not room["clients"] and empty_since is not None and now - empty_since >= EMPTY_ROOM_TTL:
            rooms.pop(room_id, None)


def _get_path(request):
    # websockets 12 process_request receives (path, request_headers).
    # Newer versions pass (connection, request).
    if isinstance(request, str):
        return request
    return getattr(request, "path", "/")


async def process_request(path, request_headers=None):
    path = urlparse(_get_path(path)).path
    headers = getattr(request_headers, "headers", request_headers)
    upgrade = ""
    if headers is not None and hasattr(headers, "get"):
        upgrade = headers.get("Upgrade") or headers.get("upgrade") or ""
    if str(upgrade).strip().lower() == "websocket":
        return None
    if path in ("/", "/health", "/healthz"):
        body = json.dumps({"status": "ok", "rooms": len(rooms)}).encode()
        return HTTPStatus.OK, [("Content-Type", "application/json"), ("Content-Length", str(len(body)))], body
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
                if room_id and room_id != requested_room and ws in rooms.get(room_id, {}).get("clients", []):
                    old_room = rooms[room_id]
                    old_room["clients"].remove(ws)
                    old_room.get("participants", {}).pop(ws, None)
                    await broadcast(room_id, {"type": "user_left", "name": name, "participants": len(old_room["clients"])})
                room_id = requested_room
                name = str(data.get("name") or "Гость")[:50]
                cleanup_empty_rooms()
                start_time = _seconds(data.get("start_time"))
                room = rooms.setdefault(room_id, {"state": {
                    "is_playing": False,
                    "current_time": start_time,
                    "video_url": str(data.get("video_url") or "")[:2048],
                    "platform": str(data.get("platform") or "other")[:30],
                    "last_update": time.time(),
                }, "clients": [], "messages": [], "participants": {}, "start_time": start_time, "empty_since": None})
                room["empty_since"] = None
                room.setdefault("participants", {})
                # Первый подключившийся считается временным "хостом" для управления видео
                is_host = len(room["clients"]) == 0 and not room["state"].get("video_url")
                is_new_client = ws not in room["clients"]
                room["participants"][ws] = {"name": name, "joined_at": time.time(), "is_host": is_host}
                if is_host and data.get("video_url"):
                    room["state"]["video_url"] = str(data["video_url"])[:2048]
                    room["state"]["platform"] = str(data.get("platform") or "other")[:30]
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
                await ws.send(json.dumps({"type": "init", "state": room["state"], "participants": len(room["clients"]), "names": [item["name"] for item in room["participants"].values()], "messages": room.get("messages", [])}, ensure_ascii=False))
                if seeded:
                    await broadcast(room_id, {
                        "type": "video_changed",
                        "video": {"url": room["state"]["video_url"], "platform": room["state"]["platform"],
                                  "start_time": room["state"]["current_time"], "auto_play": False},
                        "state": room["state"], "changed_by": name,
                        "participants": len(room["clients"]),
                    }, exclude=ws)
                if is_new_client:
                    await broadcast(room_id, {"type": "user_joined", "name": name, "participants": len(room["clients"])}, exclude=ws)
                log.info("join room=%s name=%s count=%d", room_id, name, len(room["clients"]))
            elif kind == "ping":
                room = rooms.get(room_id) if room_id else None
                await ws.send(json.dumps({"type": "pong", "time": time.time(), "participants": len(room["clients"]) if room else 0}))
            elif not room_id:
                await ws.send(json.dumps({"type": "error", "message": "join_first"}))
            elif kind == "update_state":
                room = rooms.get(room_id)
                if not room:
                    continue
                state = data.get("state") if isinstance(data.get("state"), dict) else {}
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
                # Рассылаем ВСЕМ включая отправителя для гарантии синхронизации
                await broadcast(room_id, {"type": "state_updated", "state": room["state"], "updated_by": name, "participants": len(room["clients"])})
            elif kind == "change_video":
                # Менять видео может любой участник комнаты, не только создатель.
                room = rooms.get(room_id)
                if not room:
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
                })
                # Рассылаем ВСЕМ включая отправителя для гарантии синхронизации
                await broadcast(room_id, {
                    "type": "video_changed",
                    "video": {"url": video_url, "platform": video_platform, "start_time": start_time, "auto_play": auto_play},
                    "state": room["state"],
                    "changed_by": name,
                    "participants": len(room["clients"]),
                })
            elif kind == "chat_message":
                msg = data.get("message") if isinstance(data.get("message"), dict) else {}
                text = str(msg.get("text") or "").strip()
                if not text:
                    continue
                item = {"text": text[:1000], "time": str(msg.get("time") or "")[:16], "author": name}
                room = rooms.get(room_id)
                if room is not None:
                    room.setdefault("messages", []).append(item)
                    room["messages"] = room["messages"][-100:]
                await broadcast(room_id, {"type": "new_message", "message": item, "author": name}, exclude=ws)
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
            await broadcast(room_id, {"type": "user_left", "name": name, "participants": count})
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
        await asyncio.sleep(15 * 60)
        cleanup_empty_rooms()


async def main():
    port = int(os.environ.get("PORT", "10000"))
    janitor = asyncio.create_task(room_janitor())
    try:
        async with websockets.serve(handler, "0.0.0.0", port, process_request=process_request, ping_interval=20, ping_timeout=20, max_size=16_384):
            log.info("SyncView server live on port %d", port)
            await asyncio.Future()
    finally:
        janitor.cancel()


if __name__ == "__main__":
    asyncio.run(main())
