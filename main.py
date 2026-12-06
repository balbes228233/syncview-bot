#!/usr/bin/env python3
"""
SyncView Bot — Исправленная версия
Поддержка ссылок с временем (?t=...), надежное создание комнат, красивое меню.
"""

import os
import sqlite3
import re
import logging
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, ContextTypes, filters

# --- НАСТРОЙКИ ---
BOT_TOKEN = '9141386296:AAH6C-dpJJdfSJPh-qV95Xyb2yUs29pnjJg'
WORK_DIR = os.getcwd()
DB_PATH = os.path.join(WORK_DIR, 'data', 'bot.db')
MINI_APP_URL = 'https://syncview-bot.onrender.com'

logging.basicConfig(format='%(asctime)s - %(levelname)s - %(message)s', level=logging.INFO)
logger = logging.getLogger(__name__)

# --- БАЗА ДАННЫХ ---
def init_db():
    os.makedirs(os.path.join(WORK_DIR, 'data'), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS rooms (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        creator_id INTEGER,
        video_url TEXT NOT NULL,
        platform TEXT NOT NULL,
        start_time INTEGER DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS room_members (
        room_id INTEGER,
        user_id INTEGER,
        joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (room_id, user_id)
    )''')
    conn.commit()
    conn.close()

def create_room(user_id, url, platform, start_time=0):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    try:
        c.execute('INSERT INTO rooms (creator_id, video_url, platform, start_time) VALUES (?, ?, ?, ?)', 
                  (user_id, url, platform, start_time))
        room_id = c.lastrowid
        c.execute('INSERT INTO room_members (room_id, user_id) VALUES (?, ?)', (room_id, user_id))
        conn.commit()
        return room_id
    except Exception as e:
        logger.error(f"Ошибка БД: {e}")
        return None
    finally:
        conn.close()

def get_room_data(room_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('SELECT video_url, platform, start_time FROM rooms WHERE id = ?', (room_id,))
    row = c.fetchone()
    conn.close()
    if row:
        return {'url': row[0], 'platform': row[1], 'start_time': row[2]}
    return None

def add_member(room_id, user_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    try:
        c.execute('INSERT OR IGNORE INTO room_members (room_id, user_id) VALUES (?, ?)', (room_id, user_id))
        conn.commit()
        return True
    except:
        return False
    finally:
        conn.close()

# --- ПАРСИНГ ССЫЛОК ---
def parse_time_to_seconds(time_str):
    """Преобразует строку времени (1m30s, 90, 1:30) в секунды."""
    if not time_str:
        return 0
    
    total_seconds = 0
    
    # Формат 1m30s или 2h15m10s
    h_match = re.search(r'(\d+)h', time_str)
    m_match = re.search(r'(\d+)m', time_str)
    s_match = re.search(r'(\d+)s', time_str)
    
    if h_match:
        total_seconds += int(h_match.group(1)) * 3600
    if m_match:
        total_seconds += int(m_match.group(1)) * 60
    if s_match:
        total_seconds += int(s_match.group(1))
    
    # Если нет букв, пробуем просто число (секунды)
    if total_seconds == 0 and time_str.isdigit():
        total_seconds = int(time_str)
    
    # Формат 1:30:00
    if total_seconds == 0 and ':' in time_str:
        parts = time_str.split(':')
        if len(parts) == 3:
            total_seconds = int(parts[0])*3600 + int(parts[1])*60 + int(parts[2])
        elif len(parts) == 2:
            total_seconds = int(parts[0])*60 + int(parts[1])
            
    return total_seconds

def parse_video_link(text):
    text = text.strip()
    start_time = 0
    
    # Извлекаем время из параметров URL (?t=..., &start=...)
    time_match = re.search(r'[?&](?:t|start|time)=([^&]+)', text)
    if time_match:
        start_time = parse_time_to_seconds(time_match.group(1))
        # Очищаем ссылку от параметров времени для чистоты
        text = re.sub(r'[?&](?:t|start|time)=[^&]+', '', text)
        text = re.sub(r'\?$', '', text) # Убрать висячий ?

    # VK
    if 'vk.com' in text or 'vkvideo.ru' in text:
        m = re.search(r'video(-?\d+_\d+)', text)
        if m:
            return 'vk', f'https://vk.com/video{m.group(1)}', start_time
    
    # YouTube
    if 'youtube.com' in text or 'youtu.be' in text:
        m = re.search(r'[?&]v=([a-zA-Z0-9_-]+)', text)
        if not m:
            m = re.search(r'youtu\.be/([a-zA-Z0-9_-]+)', text)
        if m:
            return 'youtube', f'https://www.youtube.com/watch?v={m.group(1)}', start_time
    
    # Rutube
    if 'rutube.ru' in text:
        m = re.search(r'video/([a-zA-Z0-9]+)', text)
        if m:
            return 'rutube', f'https://rutube.ru/video/{m.group(1)}/', start_time
    
    # Прямые ссылки
    if re.search(r'\.(mp4|mkv|avi|mov|webm)(\?|$)', text, re.I):
        return 'direct', text, start_time
    
    return None, None, 0

# --- ОБРАБОТЧИКИ ---
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    
    # Deep link обработка
    if context.args and len(context.args) > 0:
        arg = context.args[0]
        if arg.startswith('room_'):
            try:
                room_id = int(arg.split('_')[1])
                room_data = get_room_data(room_id)
                
                if room_data:
                    add_member(room_id, user.id)
                    app_url = f"{MINI_APP_URL}?room={room_id}&video={room_data['url']}&platform={room_data['platform']}&start={room_data['start_time']}"
                    
                    keyboard = [[InlineKeyboardButton("🎬 ВОЙТИ В КОМНАТУ", web_app=WebAppInfo(url=app_url))]]
                    await update.message.reply_text(
                        f"🚪 *Тебя пригласили в комнату #{room_id}!*\n\nНажми кнопку ниже.",
                        reply_markup=InlineKeyboardMarkup(keyboard),
                        parse_mode='Markdown'
                    )
                    return
            except: pass

    # Обычный старт
    kb = [
        [InlineKeyboardButton("🎬 Начать просмотр", callback_data="cmd_create")],
        [InlineKeyboardButton("️ Помощь", callback_data="cmd_help")]
    ]
    await update.message.reply_text(
        f" *Привет, {user.first_name}!* 👋\n\n"
        f"Я *SyncView* — смотрим видео синхронно.\n\n"
        f"👇 *Что делать:*\n"
        f"1. Нажми **'Начать просмотр'** или просто пришли ссылку на видео.\n"
        f"2. Я создам комнату.\n"
        f"3. Зови друзей и жмите Play!",
        reply_markup=InlineKeyboardMarkup(kb),
        parse_mode='Markdown'
    )

async def cmd_create(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    await update.effective_message.reply_text(
        " *Отправь мне ссылку на видео.*\n\n"
        "Поддерживаю: VK, YouTube, Rutube, прямые ссылки (.mp4).\n"
        "_Можно со временем (например, ?t=1m30s)_",
        parse_mode='Markdown'
    )

async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = update.message.text
    
    platform, url, start_time = parse_video_link(text)
    
    if not url:
        await update.message.reply_text("❌ Не понял ссылку. Попробуй VK, YouTube или Rutube.")
        return
    
    logger.info(f"Создание комнаты: {platform}, {url}, start={start_time}")
    
    room_id = create_room(user.id, url, platform, start_time)
    
    if not room_id:
        await update.message.reply_text("⚠️ Ошибка создания комнаты. Попробуй позже.")
        return
    
    bot_user = (await context.bot.get_me()).username
    invite_link = f"https://t.me/{bot_user}?start=room_{room_id}"
    app_url = f"{MINI_APP_URL}?room={room_id}&video={url}&platform={platform}&start={start_time}"
    
    # Кнопка с WebApp
    keyboard = [
        [InlineKeyboardButton(" ОТКРЫТЬ КОМНАТУ", web_app=WebAppInfo(url=app_url))],
        [InlineKeyboardButton(" Пригласить друга", url=invite_link)]
    ]
    
    time_txt = f" (начало с {start_time} сек)" if start_time > 0 else ""
    
    await update.message.reply_text(
        f"✅ *Комната #{room_id} создана!*\n\n"
        f"🎬 Видео: {platform.upper()}{time_txt}\n\n"
        f"1. Жми **'ОТКРЫТЬ КОМНАТУ'** 👆\n"
        f"2. Внутри жми 'Пригласить друга' и зови остальных.",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode='Markdown'
    )

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    text = (
        "️ *Как пользоваться:*\n\n"
        "1. Отправь ссылку на видео.\n"
        "2. Бот создаст комнату.\n"
        "3. Нажми кнопку 'Открыть комнату'.\n"
        "4. Внутри приложения жми Play и зови друзей!\n\n"
        "💡 *Совет:* Ссылки с временем (?t=1m30s) работают автоматически."
    )
    await update.effective_message.reply_text(text, parse_mode='Markdown')

# --- ЗАПУСК ---
if __name__ == '__main__':
    logger.info("Запуск SyncView Bot (Fixed)...")
    init_db()
    
    app = Application.builder().token(BOT_TOKEN).build()
    
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_cmd))
    app.add_handler(CallbackQueryHandler(lambda u, c: cmd_create(u, c) if u.callback_query.data == "cmd_create" else help_cmd(u, c)))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_link))
    
    logger.info("Бот готов!")
    app.run_polling(allowed_updates=Update.ALL_TYPES)
