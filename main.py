#!/usr/bin/env python3
"""
SyncView Bot — Final Version with Beautiful Menu
Полная проверка, миграция БД, красивое меню, надежная работа.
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
MINI_APP_URL = 'https://thunderous-raindrop-0f8d42.netlify.app'

# Логирование
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s', handlers=[logging.FileHandler('bot.log'), logging.StreamHandler()])
logger = logging.getLogger(__name__)

# --- БАЗА ДАННЫХ ---
def init_db():
    try:
        os.makedirs(os.path.join(WORK_DIR, 'data'), exist_ok=True)
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('''CREATE TABLE IF NOT EXISTS rooms (id INTEGER PRIMARY KEY AUTOINCREMENT, creator_id INTEGER, video_url TEXT NOT NULL, platform TEXT NOT NULL, start_time INTEGER DEFAULT 0, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
        c.execute('''CREATE TABLE IF NOT EXISTS room_members (room_id INTEGER, user_id INTEGER, joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY (room_id, user_id))''')
        try:
            c.execute("ALTER TABLE rooms ADD COLUMN start_time INTEGER DEFAULT 0")
            conn.commit()
            logger.info("✅ Миграция БД: добавлена start_time")
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e): raise
        conn.commit()
        conn.close()
        logger.info("✅ База данных готова.")
    except Exception as e:
        logger.error(f"❌ Ошибка БД: {e}", exc_info=True)
        raise

def create_room(user_id, url, platform, start_time=0):
    conn = None
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('INSERT INTO rooms (creator_id, video_url, platform, start_time) VALUES (?, ?, ?, ?)', (user_id, url, platform, start_time))
        room_id = c.lastrowid
        c.execute('INSERT INTO room_members (room_id, user_id) VALUES (?, ?)', (room_id, user_id))
        conn.commit()
        logger.info(f"✅ Комната {room_id} создана")
        return room_id
    except Exception as e:
        logger.error(f"❌ Ошибка создания комнаты: {e}")
        return None
    finally:
        if conn: conn.close()

def get_room_data(room_id):
    conn = None
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('SELECT video_url, platform, start_time FROM rooms WHERE id = ?', (room_id,))
        row = c.fetchone()
        return {'url': row[0], 'platform': row[1], 'start_time': row[2]} if row else None
    except Exception as e:
        logger.error(f"Ошибка получения комнаты: {e}")
        return None
    finally:
        if conn: conn.close()

def add_member(room_id, user_id):
    conn = None
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('INSERT OR IGNORE INTO room_members (room_id, user_id) VALUES (?, ?)', (room_id, user_id))
        conn.commit()
        return True
    except: return False
    finally:
        if conn: conn.close()

# --- ПАРСИНГ ССЫЛОК ---
def parse_time_to_seconds(time_str):
    if not time_str: return 0
    total = 0
    h, m, s = re.search(r'(\d+)h', time_str), re.search(r'(\d+)m', time_str), re.search(r'(\d+)s', time_str)
    if h: total += int(h.group(1)) * 3600
    if m: total += int(m.group(1)) * 60
    if s: total += int(s.group(1))
    if total == 0 and time_str.isdigit(): total = int(time_str)
    if total == 0 and ':' in time_str:
        parts = time_str.split(':')
        total = int(parts[0])*3600 + int(parts[1])*60 + (int(parts[2]) if len(parts)>2 else 0)
    return total

def parse_video_link(text):
    text = text.strip()
    start_time = 0
    m = re.search(r'[?&](?:t|start|time)=([^&]+)', text)
    if m:
        start_time = parse_time_to_seconds(m.group(1))
        text = re.sub(r'[?&](?:t|start|time)=[^&]+', '', text).rstrip('?')
    
    if 'vk.com' in text or 'vkvideo.ru' in text:
        m = re.search(r'video(-?\d+_\d+)', text)
        if m: return 'vk', f'https://vk.com/video{m.group(1)}', start_time
    if 'youtube.com' in text or 'youtu.be' in text:
        m = re.search(r'[?&]v=([a-zA-Z0-9_-]+)', text) or re.search(r'youtu\.be/([a-zA-Z0-9_-]+)', text)
        if m: return 'youtube', f'https://www.youtube.com/watch?v={m.group(1)}', start_time
    if 'rutube.ru' in text:
        m = re.search(r'video/([a-zA-Z0-9]+)', text)
        if m: return 'rutube', f'https://rutube.ru/video/{m.group(1)}/', start_time
    if re.search(r'\.(mp4|mkv|avi|mov|webm)(\?|$)', text, re.I): return 'direct', text, start_time
    return None, None, 0

# --- ОБРАБОТЧИКИ ---
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    logger.info(f"Start от {user.id}")
    
    # Deep link
    if context.args and len(context.args) > 0 and context.args[0].startswith('room_'):
        try:
            room_id = int(context.args[0].split('_')[1])
            data = get_room_data(room_id)
            if data:
                add_member(room_id, user.id)
                url = f"{MINI_APP_URL}?room={room_id}&video={data['url']}&platform={data['platform']}&start={data['start_time']}"
                kb = [[InlineKeyboardButton("🎬 ВОЙТИ В КОМНАТУ", web_app=WebAppInfo(url=url))]]
                await update.message.reply_text(f"🚪 *Комната #{room_id}*\n🎥 {data['platform'].upper()}\nНажми кнопку.", reply_markup=InlineKeyboardMarkup(kb), parse_mode='Markdown')
                return
        except Exception as e: logger.error(f"Deep link error: {e}")
    
    await show_main_menu(update)

async def show_main_menu(update: Update):
    user = update.effective_user
    kb = [
        [InlineKeyboardButton("🎬 Создать комнату", callback_data="create_cmd")],
        [InlineKeyboardButton(" Мои комнаты", callback_data="rooms_cmd")],
        [InlineKeyboardButton("️ Помощь", callback_data="help_cmd"), InlineKeyboardButton("⚙️ Настройки", callback_data="settings_cmd")]
    ]
    text = f" *Привет, {user.first_name}!*\n\nЯ *SyncView* — смотрим видео синхронно.\n\n✨ *Возможности:*\n• Создавай комнаты\n• Смотри с друзьями\n• Чат внутри\n\n👇 *Что делаем?*"
    await update.effective_message.reply_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode='Markdown')

async def create_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    await update.effective_message.reply_text("🎬 *Отправь ссылку на видео:*\nVK, YouTube, Rutube, .mp4\n Можно со временем: `?t=1m30s`", parse_mode='Markdown')

async def rooms_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    await update.effective_message.reply_text("📂 *Твои комнаты*\n_(В разработке)_", parse_mode='Markdown')

async def settings_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    await update.effective_message.reply_text("⚙️ *Настройки*\n_(В разработке)_", parse_mode='Markdown')

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    text = "ℹ️ *Как использовать:*\n1. Нажми 'Создать комнату'\n2. Отправь ссылку\n3. Жми 'Открыть комнату'\n4. Зови друзей!\n\n⏱️ Таймкоды: `?t=1m30s`"
    await update.effective_message.reply_text(text, parse_mode='Markdown')

async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = update.message.text
    logger.info(f"Link from {user.id}: {text}")
    
    platform, url, start_time = parse_video_link(text)
    if not url:
        await update.message.reply_text("❌ Не понял ссылку. Попробуй VK, YouTube или Rutube.")
        return
    
    room_id = create_room(user.id, url, platform, start_time)
    if not room_id:
        await update.message.reply_text("️ Ошибка создания комнаты.")
        return
    
    bot_user = (await context.bot.get_me()).username
    invite = f"https://t.me/{bot_user}?start=room_{room_id}"
    app_url = f"{MINI_APP_URL}?room={room_id}&video={url}&platform={platform}&start={start_time}"
    
    kb = [
        [InlineKeyboardButton("🚀 ОТКРЫТЬ КОМНАТУ", web_app=WebAppInfo(url=app_url))],
        [InlineKeyboardButton("📩 Пригласить друга", url=invite)]
    ]
    time_txt = f" (старт с {start_time}с)" if start_time else ""
    await update.message.reply_text(f"✅ *Комната #{room_id} создана!*\n {platform.upper()}{time_txt}\n\n👇 Жми:", reply_markup=InlineKeyboardMarkup(kb), parse_mode='Markdown')

# --- ЗАПУСК ---
if __name__ == '__main__':
    logger.info("="*40 + "\nЗАПУСК SyncView Bot (FINAL)\n" + "="*40)
    try:
        init_db()
        app = Application.builder().token(BOT_TOKEN).build()
        app.add_handler(CommandHandler("start", start))
        app.add_handler(CallbackQueryHandler(lambda u, c: (show_main_menu(u) if u.callback_query.data == "menu_cmd" else (create_cmd(u, c) if u.callback_query.data == "create_cmd" else (rooms_cmd(u, c) if u.callback_query.data == "rooms_cmd" else (settings_cmd(u, c) if u.callback_query.data == "settings_cmd" else help_cmd(u, c)))))))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_link))
        logger.info("✅ Бот готов!")
        app.run_polling(allowed_updates=Update.ALL_TYPES)
    except Exception as e:
        logger.critical(f"CRASH: {e}", exc_info=True)
