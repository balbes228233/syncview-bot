#!/usr/bin/env python3
"""SyncView bot: creates persistent video rooms and serves Web App/invite links."""

import base64
import binascii
import html
import json
import logging
import os
import re
import sqlite3
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, MenuButtonWebApp, Update, WebAppInfo
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

# Keep this token in place as requested. It is also possible to supply BOT_TOKEN in hosting.
BOT_TOKEN = os.getenv("BOT_TOKEN", "9141386296:AAEGhnn0ZYNyyv1gIWrysFgb9Rjrs5Ib7e4")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.getenv("DB_PATH", os.path.join(BASE_DIR, "data", "bot.db"))
MINI_APP_URL = "https://stellular-pie-eed458.netlify.app"
BOT_USERNAME = os.getenv("BOT_USERNAME", "SyncViewBot")
MAX_ROOMS_PER_USER = 5

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("syncview.bot")


def connect_db():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    with connect_db() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS rooms (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            creator_id INTEGER NOT NULL,
            video_url TEXT NOT NULL,
            platform TEXT NOT NULL,
            start_time INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            room_key TEXT UNIQUE
        )""")
        columns = {row[1] for row in conn.execute("PRAGMA table_info(rooms)")}
        if "start_time" not in columns:
            conn.execute("ALTER TABLE rooms ADD COLUMN start_time INTEGER NOT NULL DEFAULT 0")
        if "room_key" not in columns:
            conn.execute("ALTER TABLE rooms ADD COLUMN room_key TEXT UNIQUE")
        conn.execute("""CREATE TABLE IF NOT EXISTS room_members (
            room_id INTEGER NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL,
            joined_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(room_id, user_id)
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rooms_creator ON rooms(creator_id, id DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_rooms_key ON rooms(room_key)")
        conn.commit()
    logger.info("Database ready: %s", DB_PATH)


def create_room(user_id, video_url, platform, start_time=0, room_key=None):
    with connect_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        cur = conn.execute(
            "INSERT INTO rooms(creator_id,video_url,platform,start_time,room_key) VALUES(?,?,?,?,?)",
            (user_id, video_url, platform, max(0, int(start_time)), room_key),
        )
        room_id = cur.lastrowid
        conn.execute("INSERT OR IGNORE INTO room_members(room_id,user_id) VALUES(?,?)", (room_id, user_id))
        room_ids = [row[0] for row in conn.execute(
            "SELECT id FROM rooms WHERE creator_id=? ORDER BY id DESC", (user_id,)
        )]
        for old_room_id in room_ids[MAX_ROOMS_PER_USER:]:
            conn.execute("DELETE FROM room_members WHERE room_id=?", (old_room_id,))
            conn.execute("DELETE FROM rooms WHERE id=? AND creator_id=?", (old_room_id, user_id))
        conn.commit()
        return room_id


def get_room(room_id):
    with connect_db() as conn:
        row = conn.execute(
            "SELECT id,creator_id,video_url,platform,start_time,created_at,room_key FROM rooms WHERE id=?", (room_id,)
        ).fetchone()
    if not row:
        return None
    return {"id": row[0], "creator_id": row[1], "url": row[2], "platform": row[3], "start_time": row[4] or 0, "created_at": row[5], "room_key": row[6]}


def get_room_by_key(room_key):
    with connect_db() as conn:
        row = conn.execute(
            "SELECT id,creator_id,video_url,platform,start_time,created_at FROM rooms WHERE room_key=?", (room_key,)
        ).fetchone()
    if not row:
        return None
    return {"id": row[0], "creator_id": row[1], "url": row[2], "platform": row[3], "start_time": row[4] or 0, "created_at": row[5]}


def join_room(room_id, user_id):
    with connect_db() as conn:
        if not conn.execute("SELECT 1 FROM rooms WHERE id=?", (room_id,)).fetchone():
            return False
        conn.execute("INSERT OR IGNORE INTO room_members(room_id,user_id) VALUES(?,?)", (room_id, user_id))
        conn.commit()
        return True


def list_user_rooms(user_id, limit=MAX_ROOMS_PER_USER):
    with connect_db() as conn:
        return conn.execute(
            "SELECT id,platform,created_at,room_key FROM rooms WHERE creator_id=? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()


def delete_room(room_id, user_id):
    with connect_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        owner = conn.execute("SELECT creator_id FROM rooms WHERE id=?", (room_id,)).fetchone()
        if not owner or owner[0] != user_id:
            return False
        conn.execute("DELETE FROM room_members WHERE room_id=?", (room_id,))
        result = conn.execute("DELETE FROM rooms WHERE id=? AND creator_id=?", (room_id, user_id))
        conn.commit()
        return result.rowcount == 1


def parse_time_seconds(raw):
    raw = raw.strip().lower()
    if not raw:
        return 0
    if raw.isdigit():
        return int(raw)
    if re.fullmatch(r"\d+(?::\d{1,2}){1,2}", raw):
        parts = [int(x) for x in raw.split(":")]
        if len(parts) > 1 and any(x >= 60 for x in parts[1:]):
            raise ValueError("Некорректный таймкод")
        total = 0
        for x in parts:
            total = total * 60 + x
        return total
    if not re.fullmatch(r"\d+(?:h\d+m?(?:\d+s?)?|m\d+s?|s)", raw):
        raise ValueError("Таймкод должен быть вида 90, 1m30s, 1h2m3s или 1:30")
    total = 0
    for value, unit in re.findall(r"(\d+)(h|m|s)", raw):
        total += int(value) * {"h": 3600, "m": 60, "s": 1}[unit]
    return total


def parse_video_link(text):
    """Return (canonical_url, platform, start_time) or raise ValueError."""
    candidate = next(
        (part.strip("<>[](){}.,!?\"'") for part in text.split() if "http://" in part or "https://" in part),
        None,
    )
    if not candidate:
        raise ValueError("В сообщении нет http/https ссылки")
    parts = urlsplit(candidate)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("Некорректная ссылка")
    host = parts.hostname.lower().removeprefix("www.")
    query = parse_qs(parts.query)
    raw_time = (query.get("t") or query.get("start") or query.get("time") or [None])[0]
    if raw_time is None and parts.fragment:
        raw_time = re.sub(r"^(?:t=|start=)", "", parts.fragment)
    start = parse_time_seconds(raw_time) if raw_time else 0
    query.pop("t", None)
    query.pop("start", None)
    query.pop("time", None)
    query.pop("si", None)
    query.pop("feature", None)

    if host in {"youtu.be", "youtube.com", "m.youtube.com", "music.youtube.com"}:
        video_id = parts.path.strip("/").split("/")[-1] if host == "youtu.be" else (query.get("v") or [None])[0]
        if not video_id and parts.path.startswith(("/shorts/", "/embed/", "/live/")):
            video_id = parts.path.split("/")[2]
        if not video_id or not re.fullmatch(r"[A-Za-z0-9_-]{6,20}", video_id):
            raise ValueError("Не удалось определить ID YouTube-видео")
        return f"https://www.youtube.com/watch?v={video_id}", "youtube", start

    if host in {"vk.com", "m.vk.com", "vkvideo.ru", "m.vkvideo.ru"}:
        match = re.search(r"(?:video|clip)(-?\d+_\d+)", parts.path + ("?" + parts.query if parts.query else ""))
        if not match:
            raise ValueError("Не удалось определить ID видео VK")
        return f"https://vk.com/video{match.group(1)}", "vk", start

    if host in {"rutube.ru", "rutube.com"}:
        match = re.search(r"/(?:video|play/embed)/([a-fA-F0-9-]{8,})", parts.path)
        if not match:
            raise ValueError("Не удалось определить ID видео Rutube")
        return f"https://rutube.ru/video/{match.group(1)}/", "rutube", start

    if not re.search(r"\.(mp4|m4v|webm|mov)$", parts.path, re.I):
        raise ValueError("Поддерживаются VK, YouTube, Rutube и прямые MP4/M4V/WEBM/MOV ссылки")
    clean_url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query, doseq=True), ""))
    return clean_url, "direct", start


def decode_room_payload(payload):
    """Decode a Telegram room_new_ start parameter back to its video URL."""
    if not isinstance(payload, str) or not payload.startswith("room_new_") or len(payload) > 64:
        raise ValueError("Некорректная ссылка создания комнаты")
    encoded = payload[len("room_new_"):]
    if not encoded or not re.fullmatch(r"[A-Za-z0-9_-]+", encoded):
        raise ValueError("Некорректная ссылка создания комнаты")
    try:
        raw = base64.b64decode(encoded + "=" * (-len(encoded) % 4), altchars=b"-_", validate=True)
        if not raw or len(raw) > 2048:
            raise ValueError("Некорректная ссылка создания комнаты")
        return raw.decode("utf-8")
    except (binascii.Error, UnicodeDecodeError) as exc:
        raise ValueError("Некорректная ссылка создания комнаты") from exc


def app_url(room):
    room_key = room.get("room_key") or f"room_{room['id']}"
    return MINI_APP_URL + "?" + urlencode({
        "room": room_key, "video": room["url"], "platform": room["platform"], "start": room["start_time"]
    })


def room_keyboard(room):
    return InlineKeyboardMarkup([[InlineKeyboardButton("▶ Открыть комнату", web_app=WebAppInfo(url=app_url(room)))]])


MINI_APP_ROOM_PREFIX = "roomid_"
MINI_APP_ROOM_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def miniapp_invite_payload(room_key):
    """Build a Telegram start payload for a Mini App room key.

    Mini App rooms use a client-generated key such as ``room_mxerauqd_yo31``.
    Telegram allows at most 64 characters of [A-Za-z0-9_-], so the key is
    stripped of its own ``room_`` prefix and tagged once with ``roomid_``.
    """
    key = str(room_key or "").strip()
    if key.startswith(MINI_APP_ROOM_PREFIX):
        key = key[len(MINI_APP_ROOM_PREFIX):]
    if key.startswith("room_"):
        key = key[len("room_"):]
    if not MINI_APP_ROOM_RE.fullmatch(key):
        raise ValueError("Некорректный ключ комнаты")
    return f"{MINI_APP_ROOM_PREFIX}{key}"


def miniapp_invite_link(room_key):
    return f"https://t.me/{BOT_USERNAME}?start={miniapp_invite_payload(room_key)}"


def miniapp_room_url(room_key, video_url=None, platform=None, start_time=0):
    key = str(room_key or "").strip()
    if key.startswith("room_"):
        key = key[len("room_"):]
    params = {"room": key}
    if video_url:
        params["video"] = video_url
    if platform:
        params["platform"] = platform
    if start_time:
        params["start"] = str(start_time)
    return MINI_APP_URL + "?" + urlencode(params)


def main_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎬 Создать просмотр", callback_data="menu:create")],
        [InlineKeyboardButton("📂 Мои комнаты", callback_data="menu:rooms")],
        [InlineKeyboardButton("❔ Помощь", callback_data="menu:help")],
    ])


async def show_user_rooms(message, user_id):
    rows = list(reversed(list_user_rooms(user_id)))
    if not rows:
        await message.reply_text("Комнат пока нет. Нажмите «Создать просмотр».", reply_markup=main_keyboard())
        return
    buttons = []
    for position, (room_id, platform, _, room_key) in enumerate(rows, 1):
        buttons.append([
            InlineKeyboardButton(f"{position}. #{room_id} · {platform.upper()}", callback_data=f"room:view:{room_id}"),
            InlineKeyboardButton("🗑", callback_data=f"room:delete:{room_id}"),
        ])
    await message.reply_text(
        "Ваши комнаты (до 5). Нажмите на комнату для просмотра или 🗑 для удаления. "
        "При создании шестой самая старая удаляется автоматически.",
        reply_markup=InlineKeyboardMarkup(buttons),
    )


async def show_room_details(message, user_id, room_id):
    room = get_room(room_id)
    if not room or room["creator_id"] != user_id:
        await message.reply_text("Комната не найдена или у вас нет доступа к её настройкам.")
        return
    room_key = room.get("room_key") or f"room_{room_id}"
    invite = f"https://t.me/{BOT_USERNAME}?start={miniapp_invite_payload(room_key)}"
    share = f"https://t.me/share/url?{urlencode({'url': invite, 'text': 'Заходи смотреть видео вместе!'})}"
    timing = f"{room['start_time'] // 60}:{room['start_time'] % 60:02d}" if room["start_time"] else "с начала"
    display_url = room["url"] if len(room["url"]) <= 900 else room["url"][:900] + "…"
    buttons = [
        [InlineKeyboardButton("▶ Открыть комнату", web_app=WebAppInfo(url=miniapp_room_url(room_key, room["url"], room["platform"], room["start_time"])))],
        [InlineKeyboardButton("✉ Пригласить друга", url=share)],
        [InlineKeyboardButton("🗑 Удалить комнату", callback_data=f"room:delete:{room_id}")],
        [InlineKeyboardButton("⬅ К списку комнат", callback_data="room:list")],
    ]
    await message.reply_text(
        f"Комната #{room_id}\nПлатформа: {room['platform'].upper()}\n"
        f"Старт: {timing}\nСоздана: {room['created_at']}\nВидео: {display_url}",
        reply_markup=InlineKeyboardMarkup(buttons),
    )


async def rooms_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await show_user_rooms(update.effective_message, update.effective_user.id)


async def create_and_reply(update, context, raw_url, source="bot"):
    message = update.effective_message
    user = update.effective_user
    url, platform, start_time = parse_video_link(raw_url)
    room_key = f"room_{binascii.hexlify(os.urandom(8)).decode()[:16]}"
    room_id = create_room(user.id, url, platform, start_time, room_key)
    room = get_room(room_id)
    logger.info("Room created: id=%s creator=%s platform=%s key=%s", room_id, user.id, platform, room_key)
    invite = f"https://t.me/{BOT_USERNAME}?start={miniapp_invite_payload(room_key)}"
    buttons = [
        [InlineKeyboardButton("▶ Открыть комнату", web_app=WebAppInfo(url=miniapp_room_url(room_key, url, platform, start_time))), InlineKeyboardButton("▶ Запустить сейчас", callback_data=f"play_now:{room_id}")],
        [InlineKeyboardButton("✉ Пригласить друга", url=f"https://t.me/share/url?{urlencode({'url': invite, 'text': 'Заходи смотреть видео вместе!'})}")],
    ]
    timing = f" · старт {start_time // 60}:{start_time % 60:02d}" if start_time else ""
    suffix = " из Mini App" if source == "miniapp" else ""
    await message.reply_text(
        f"Комната **#{room_id}** создана{suffix}\nПлатформа: {platform.upper()}{timing}\nОткройте комнату и поделитесь приглашением.",
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode="Markdown",
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    argument = context.args[0] if context.args else ""
    if argument.startswith("room_new_"):
        try:
            raw_url = decode_room_payload(argument)
            await create_and_reply(update, context, raw_url, source="miniapp")
        except ValueError as exc:
            await update.effective_message.reply_text(f"Не удалось создать комнату: {html.escape(str(exc))}")
        except Exception:
            logger.exception("Mini App deep-link room creation failed")
            await update.effective_message.reply_text("Ошибка создания комнаты. Отправьте ссылку на видео обычным сообщением.")
        return
    if argument == "create":
        await update.effective_message.reply_text(
            "Вставьте ссылку на VK, YouTube, Rutube или прямой видеофайл ответным сообщением."
        )
        return
    if argument.startswith(MINI_APP_ROOM_PREFIX):
        key = argument[len(MINI_APP_ROOM_PREFIX):]
        if not MINI_APP_ROOM_RE.fullmatch(key):
            await update.effective_message.reply_text("Не удалось открыть приглашение. Попросите новую ссылку.")
            return
        room_data = get_room_by_key(key)
        if room_data:
            await update.effective_message.reply_text(
                f"Вы приглашены в комнату. Нажмите кнопку ниже, чтобы войти.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("▶ Войти в комнату", web_app=WebAppInfo(url=miniapp_room_url(key, room_data["url"], room_data["platform"], room_data["start_time"])))
                ]]),
            )
        else:
            await update.effective_message.reply_text(
                f"Вы приглашены в комнату. Нажмите кнопку ниже, чтобы войти.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("▶ Войти в комнату", web_app=WebAppInfo(url=miniapp_room_url(key)))
                ]]),
            )
        return
    if argument.startswith("room_") and argument[5:].isdigit():
        try:
            room_id = int(argument[5:])
            room = get_room(room_id)
            if room and join_room(room_id, user.id):
                await update.effective_message.reply_text(
                    f"Вы приглашены в комнату **#{room_id}**. Нажмите, чтобы войти.",
                    reply_markup=room_keyboard(room), parse_mode="Markdown",
                )
            else:
                await update.effective_message.reply_text("Комната не найдена. Попросите новую ссылку.")
            return
        except (ValueError, sqlite3.Error):
            logger.exception("Bad invite payload")
            await update.effective_message.reply_text("Не удалось открыть приглашение. Проверьте ссылку.")
            return
    await update.effective_message.reply_text(
        f"Привет, {html.escape(user.first_name or 'друг')}!\n\n"
        "Смотри видео вместе с друзьями. Создай комнату кнопкой ниже или просто отправь ссылку на видео.",
        reply_markup=main_keyboard(),
    )


async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    if data.startswith("play_now:"):
        room_id = int(data.split(":")[1])
        room = get_room(room_id)
        if not room or room["creator_id"] != query.from_user.id:
            await query.message.reply_text("Комната не найдена или вы не её владелец.")
            return
        await query.message.reply_text(
            f"Видео **#{room_id}** ({room['platform'].upper()}) готово к запуску!\nНажмите кнопку ниже, чтобы открыть комнату и начать просмотр.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("▶ Открыть комнату", web_app=WebAppInfo(url=app_url(room)))]]),
            parse_mode="Markdown",
        )
        return
    if data == "menu:create":
        await query.message.reply_text(
            "Отправьте ссылку на VK, YouTube, Rutube или прямой видеофайл. Поддерживаются таймкоды, например `?t=1m30s`.",
            parse_mode="Markdown",
        )
        return
    if data == "menu:help":
        await query.message.reply_text(
            "1. Отправьте ссылку на видео.\n2. Нажмите «Открыть комнату».\n3. Поделитесь приглашением.\n\n"
            "Play, пауза и перемотка синхронизируются у участников. В разделе «Мои комнаты» можно открыть или удалить комнату. "
            "Хранятся 5 последних: при создании шестой самая старая удаляется автоматически."
        )
        return
    if data in {"menu:rooms", "room:list"}:
        await show_user_rooms(query.message, query.from_user.id)
        return

    match = re.fullmatch(r"room:(view|delete|confirm):(\d+)", data)
    if not match:
        return
    action = match.group(1)
    room_id = int(match.group(2))
    user_id = query.from_user.id
    if action == "view":
        await show_room_details(query.message, user_id, room_id)
        return
    if action == "delete":
        room = get_room(room_id)
        if not room or room["creator_id"] != user_id:
            await query.message.reply_text("Комната не найдена или вы не её владелец.")
            return
        buttons = InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Да, удалить", callback_data=f"room:confirm:{room_id}")],
            [InlineKeyboardButton("Отмена", callback_data=f"room:view:{room_id}")],
        ])
        await query.message.reply_text(
            f"Удалить комнату #{room_id}? Все участники потеряют доступ к ней. Это действие нельзя отменить.",
            reply_markup=buttons,
        )
        return

    if delete_room(room_id, user_id):
        await query.message.reply_text(f"Комната #{room_id} удалена.")
    else:
        await query.message.reply_text("Комната уже удалена или вы не её владелец.")
    await show_user_rooms(query.message, user_id)


async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        await create_and_reply(update, context, update.effective_message.text or "")
    except ValueError as exc:
        await update.effective_message.reply_text(f"Не смог распознать ссылку: {html.escape(str(exc))}")
    except Exception as exc:
        logger.exception("Room creation failed; database path: %s", DB_PATH)
        detail = str(exc).strip() or "Неизвестная ошибка"
        await update.effective_message.reply_text(
            f"Комнату создать не получилось: {type(exc).__name__}: {detail[:400]}"
        )


async def webapp_data(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Receives Telegram Web App sendData() payloads, creates a real SQLite room."""
    message = update.effective_message
    try:
        raw = getattr(message, "web_app_data", None)
        if not raw:
            await message.reply_text("Нет данных Mini App. Отправьте ссылку обычным сообщением.")
            return
        payload = json.loads(raw.data)
        if payload.get("type") != "create_room":
            raise ValueError("Неверный тип данных Mini App")
        await create_and_reply(update, context, str(payload.get("url", "")), source="miniapp")
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        await message.reply_text(f"Mini App не смог создать комнату: {html.escape(str(exc))}")
    except Exception:
        logger.exception("Mini App room creation failed")
        await message.reply_text("Ошибка создания комнаты из Mini App. Отправьте ссылку боту обычным сообщением.")


async def text_router(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = (update.effective_message.text or "").strip()
    if "http://" in text or "https://" in text:
        await handle_link(update, context)
    else:
        await update.effective_message.reply_text("Отправьте ссылку на видео или откройте меню /start.", reply_markup=main_keyboard())


async def post_init(application: Application):
    await application.bot.set_my_commands([
        ("start", "Открыть SyncView"), ("rooms", "Мои комнаты"), ("help", "Как пользоваться")
    ])
    await application.bot.set_chat_menu_button(menu_button=MenuButtonWebApp(text="🎬 SyncView", web_app=WebAppInfo(url=MINI_APP_URL)))


def main():
    if not BOT_TOKEN:
        raise RuntimeError("BOT_TOKEN is empty")
    init_db()
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("rooms", rooms_command))
    app.add_handler(CommandHandler("help", lambda u, c: u.effective_message.reply_text("Отправьте ссылку, откройте комнату и пригласите друга.")))
    app.add_handler(MessageHandler(filters.StatusUpdate.WEB_APP_DATA, webapp_data))
    app.add_handler(CallbackQueryHandler(callbacks, pattern=r"^(?:menu:|room:)"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_router))
    logger.info("SyncView bot polling started")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
