#!/usr/bin/env python3
"""
SyncView Bot — Стабильная версия с подробным логированием
Исправлены ошибки БД, улучшена кнопка WebApp.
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

# Настройка логирования в файл и консоль
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[
        logging.FileHandler('bot.log'),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger(__name__)

# --- БАЗА ДАННЫХ ---
def init_db():
    """Инициализация БД с проверкой прав доступа."""
    try:
        data_dir = os.path.join(WORK_DIR, 'data')
        os.makedirs(data_dir, exist_ok=True)
        logger.info(f"Папка data создана/проверена: {data_dir}")
        
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        
        # Проверка прав записи
        c.execute("CREATE TABLE IF NOT EXISTS test_write (id INTEGER)")
        c.execute("INSERT INTO test_write VALUES (1)")
        c.execute("DROP TABLE test_write")
        conn.commit()
        logger.info("Проверка прав записи в БД успешна.")
        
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
        logger.info("База данных успешно инициализирована.")
        
    except Exception as e:
        logger.error(f"КРИТИЧЕСКАЯ ОШИБКА ИНИЦИАЛИЗАЦИИ БД: {e}", exc_info=True)
        raise

def create_room(user_id, url, platform, start_time=0):
    """Создает комнату с полной обработкой ошибок."""
    conn = None
    try:
        logger.info(f"Попытка создания комнаты для {user_id}: {url} ({platform}), start={start_time}")
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        
        c.execute('INSERT INTO rooms (creator_id, video_url, platform, start_time) VALUES (?, ?, ?, ?)', 
                  (user_id, url, platform, start_time))
        room_id = c.lastrowid
        
        c.execute('INSERT INTO room_members (room_id, user_id) VALUES (?, ?)', (room_id, user_id))
        conn.commit()
        
        logger.info(f"Комната {room_id} успешно создана.")
        return room_id
        
    except sqlite3.Error as db_err:
        logger.error(f"Ошибка SQLite при создании комнаты: {db_err}", exc_info=True)
        return None
    except Exception as e:
        logger.error(f"Неизвестная ошибка при создании комнаты: {e}", exc_info=True)
        return None
    finally:
        if conn:
            conn.close()

def get_room_data(room_id):
    conn = None
    try:
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute('SELECT video_url, platform, start_time FROM rooms WHERE id = ?', (room_id,))
        row = c.fetchone()
        if row:
            return {'url': row[0], 'platform': row[1], 'start_time': row[2]}
        return None
    except Exception as e:
        logger.error(f"Ошибка получения данных комнаты: {e}")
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
    except Exception as e:
        logger.error(f"Ошибка добавления участника: {e}")
        return False
    finally:
        if conn: conn.close()

# --- ПАРСИНГ ССЫЛОК ---
def parse_time_to_seconds(time_str):
    if not time_str: return 0
    total_seconds = 0
    h_match = re.search(r'(\d+)h', time_str)
    m_match = re.search(r'(\d+)m', time_str)
    s_match = re.search(r'(\d+)s', time_str)
    if h_match: total_seconds += int(h_match.group(1)) * 3600
    if m_match: total_seconds += int(m_match.group(1)) * 60
    if s_match: total_seconds += int(s_match.group(1))
    if total_seconds == 0 and time_str.isdigit():
        total_seconds = int(time_str)
    if total_seconds == 0 and ':' in time_str:
        parts = time_str.split(':')
        if len(parts) == 3: total_seconds = int(parts[0])*3600 + int(parts[1])*60 + int(parts[2])
        elif len(parts) == 2: total_seconds = int(parts[0])*60 + int(parts[1])
    return total_seconds

def parse_video_link(text):
    text = text.strip()
    start_time = 0
    
    # Извлекаем время
    time_match = re.search(r'[?&](?:t|start|time)=([^&]+)', text)
    if time_match:
        start_time = parse_time_to_seconds(time_match.group(1))
        text = re.sub(r'[?&](?:t|start|time)=[^&]+', '', text)
        text = re.sub(r'\?$', '', text)

    # VK
    if 'vk.com' in text or 'vkvideo.ru' in text:
        m = re.search(r'video(-?\d+_\d+)', text)
        if m: return 'vk', f'https://vk.com/video{m.group(1)}', start_time
    
    # YouTube
    if 'youtube.com' in text or 'youtu.be' in text:
        m = re.search(r'[?&]v=([a-zA-Z0-9_-]+)', text)
        if not m: m = re.search(r'youtu\.be/([a-zA-Z0-9_-]+)', text)
        if m: return 'youtube', f'https://www.youtube.com/watch?v={m.group(1)}', start_time
    
    # Rutube
    if 'rutube.ru' in text:
        m = re.search(r'video/([a-zA-Z0-9]+)', text)
        if m: return 'rutube', f'https://rutube.ru/video/{m.group(1)}/', start_time
    
    # Прямые ссылки
    if re.search(r'\.(mp4|mkv|avi|mov|webm)(\?|$)', text, re.I):
        return 'direct', text, start_time
    
    return None, None, 0

# --- ОБРАБОТЧИКИ ---
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    logger.info(f"Пользователь {user.id} ({user.username}) запустил бота.")
    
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
                        f" *Тебя пригласили в комнату #{room_id}!*\n\nНажми кнопку ниже.",
                        reply_markup=InlineKeyboardMarkup(keyboard),
                        parse_mode='Markdown'
                    )
                    return
                else:
                    await update.message.reply_text("❌ Комната не найдена.")
            except Exception as e:
                logger.error(f"Ошибка deep link: {e}")
                await update.message.reply_text("❌ Ошибка обработки ссылки.")

    kb = [
        [InlineKeyboardButton("🎬 Начать просмотр", callback_data="cmd_create")],
        [InlineKeyboardButton("ℹ️ Помощь", callback_data="cmd_help")]
    ]
    await update.message.reply_text(
        f" *Привет, {user.first_name}!* \n\n"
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
    logger.info(f"Получена ссылка от {user.id}: {text}")
    
    platform, url, start_time = parse_video_link(text)
    
    if not url:
        await update.message.reply_text("❌ Не понял ссылку. Попробуй VK, YouTube или Rutube.")
        return
    
    logger.info(f"Парсинг успешен: {platform}, {url}, start={start_time}")
    
    room_id = create_room(user.id, url, platform, start_time)
    
    if not room_id:
        logger.error(f"Не удалось создать комнату для {user.id}")
        await update.message.reply_text(
            "️ *Ошибка создания комнаты.*\n\nПопробуй позже или напиши /start заново.",
            parse_mode='Markdown'
        )
        return
    
    bot_user = (await context.bot.get_me()).username
    invite_link = f"https://t.me/{bot_user}?start=room_{room_id}"
    app_url = f"{MINI_APP_URL}?room={room_id}&video={url}&platform={platform}&start={start_time}"
    
    logger.info(f"Отправка кнопки WebApp: {app_url}")
    
    keyboard = [
        [InlineKeyboardButton("🚀 ОТКРЫТЬ КОМНАТУ", web_app=WebAppInfo(url=app_url))],
        [InlineKeyboardButton("📩 Пригласить друга", url=invite_link)]
    ]
    
    time_txt = f" (начало с {start_time} сек)" if start_time > 0 else ""
    
    await update.message.reply_text(
        f"✅ *Комната #{room_id} создана!*\n\n"
        f" Видео: {platform.upper()}{time_txt}\n\n"
        f"👇 *Жми кнопку ниже:*",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode='Markdown'
    )
    logger.info(f"Сообщение с комнатой {room_id} отправлено.")

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.callback_query.answer()
    text = (
        "ℹ️ *Как пользоваться:*\n\n"
        "1. Отправь ссылку на видео.\n"
        "2. Бот создаст комнату.\n"
        "3. Нажми кнопку 'Открыть комнату'.\n"
        "4. Внутри приложения жми Play и зови друзей!\n\n"
        "💡 *Совет:* Ссылки с временем (?t=1m30s) работают автоматически."
    )
    await update.effective_message.reply_text(text, parse_mode='Markdown')

# --- ЗАПУСК ---
if __name__ == '__main__':
    logger.info("="*50)
    logger.info("ЗАПУСК SyncView Bot (Stable Version)")
    logger.info("="*50)
    
    try:
        init_db()
        logger.info("База данных готова.")
        
        application = Application.builder().token(BOT_TOKEN).build()
        
        application.add_handler(CommandHandler("start", start))
        application.add_handler(CommandHandler("help", help_cmd))
        application.add_handler(CallbackQueryHandler(lambda u, c: cmd_create(u, c) if u.callback_query.data == "cmd_create" else help_cmd(u, c)))
        application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_link))
        
        logger.info("Обработчики зарегистрированы. Запуск polling...")
        application.run_polling(allowed_updates=Update.ALL_TYPES)
        
    except Exception as e:
        logger.critical(f"Бот упал при запуске: {e}", exc_info=True)
