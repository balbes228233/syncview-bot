#!/usr/bin/env python3
"""
SyncView Bot — Надежная версия для реального использования
Логика: Старт -> Ссылка -> Комната -> Mini App -> Синхронизация
"""

import os
import sqlite3
import re
import logging
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, ContextTypes, filters

# --- НАСТРОЙКИ ---
BOT_TOKEN = '9003956045:AAGITs5_qbJHlGuYQk_bpJAFy0p5NNduzcU'
WORK_DIR = os.getcwd()
DB_PATH = os.path.join(WORK_DIR, 'data', 'bot.db')
# Адрес твоего работающего сервера на Render
MINI_APP_URL = 'https://syncview-bot.onrender.com'

# Логирование для отладки
logging.basicConfig(format='%(asctime)s - %(name)s - %(levelname)s - %(message)s', level=logging.INFO)
logger = logging.getLogger(__name__)

# --- БАЗА ДАННЫХ ---
def init_db():
    """Инициализация БД. Создает таблицы, если их нет."""
    os.makedirs(os.path.join(WORK_DIR, 'data'), exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    
    # Таблица комнат: хранит ссылку на видео и платформу
    c.execute('''CREATE TABLE IF NOT EXISTS rooms (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        creator_id INTEGER,
        video_url TEXT NOT NULL,
        platform TEXT NOT NULL,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )''')
    
    # Таблица участников: кто в какой комнате
    c.execute('''CREATE TABLE IF NOT EXISTS room_members (
        room_id INTEGER,
        user_id INTEGER,
        joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (room_id, user_id),
        FOREIGN KEY (room_id) REFERENCES rooms(id)
    )''')
    
    conn.commit()
    conn.close()
    logger.info("База данных готова.")

def create_room(user_id, url, platform):
    """Создает новую комнату и добавляет создателя."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    try:
        c.execute('INSERT INTO rooms (creator_id, video_url, platform) VALUES (?, ?, ?)', 
                  (user_id, url, platform))
        room_id = c.lastrowid
        
        # Добавляем создателя как первого участника
        c.execute('INSERT INTO room_members (room_id, user_id) VALUES (?, ?)', 
                  (room_id, user_id))
        conn.commit()
        logger.info(f"Комната {room_id} создана для пользователя {user_id}")
        return room_id
    except Exception as e:
        logger.error(f"Ошибка создания комнаты: {e}")
        return None
    finally:
        conn.close()

def add_member(room_id, user_id):
    """Добавляет пользователя в комнату. Возвращает True если успешно."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    try:
        c.execute('INSERT INTO room_members (room_id, user_id) VALUES (?, ?)', 
                  (room_id, user_id))
        conn.commit()
        logger.info(f"Пользователь {user_id} добавлен в комнату {room_id}")
        return True
    except sqlite3.IntegrityError:
        logger.warning(f"Пользователь {user_id} уже в комнате {room_id}")
        return False # Уже там
    except Exception as e:
        logger.error(f"Ошибка добавления участника: {e}")
        return False
    finally:
        conn.close()

def get_room_data(room_id):
    """Получает данные комнаты (ссылка, платформа)."""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('SELECT video_url, platform FROM rooms WHERE id = ?', (room_id,))
    row = c.fetchone()
    conn.close()
    if row:
        return {'url': row[0], 'platform': row[1]}
    return None

def parse_video_link(text):
    """Парсит ссылку и возвращает (platform, url)."""
    text = text.strip()
    
    # VK
    if 'vk.com' in text or 'vkvideo.ru' in text:
        m = re.search(r'video(-?\d+_\d+)', text)
        if m:
            return 'vk', f'https://vk.com/video{m.group(1)}'
    
    # YouTube
    if 'youtube.com' in text or 'youtu.be' in text:
        # Полная ссылка
        m = re.search(r'[?&]v=([a-zA-Z0-9_-]+)', text)
        # Короткая ссылка
        if not m:
            m = re.search(r'youtu\.be/([a-zA-Z0-9_-]+)', text)
        if m:
            return 'youtube', f'https://www.youtube.com/watch?v={m.group(1)}'
    
    # Rutube
    if 'rutube.ru' in text:
        m = re.search(r'video/([a-zA-Z0-9]+)', text)
        if m:
            return 'rutube', f'https://rutube.ru/video/{m.group(1)}/'
    
    # Прямые ссылки на файлы
    if re.search(r'\.(mp4|mkv|avi|mov|webm)(\?|$)', text, re.I):
        return 'direct', text
    
    return None, None

# --- ОБРАБОТЧИКИ КОМАНД ---

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик /start и deep links (ссылок приглашения)."""
    user = update.effective_user
    
    # Проверка аргументов (deep link)
    if context.args and len(context.args) > 0:
        arg = context.args[0]
        if arg.startswith('room_'):
            try:
                room_id = int(arg.split('_')[1])
                
                # Проверяем существование комнаты
                room_data = get_room_data(room_id)
                
                if room_data:
                    # Добавляем пользователя в комнату
                    add_member(room_id, user.id)
                    
                    # Формируем ссылку на Mini App
                    app_url = f"{MINI_APP_URL}?room={room_id}&video={room_data['url']}&platform={room_data['platform']}"
                    
                    keyboard = [
                        [InlineKeyboardButton("🎬 ВОЙТИ В КОМНАТУ", web_app=WebAppInfo(url=app_url))]
                    ]
                    
                    await update.message.reply_text(
                        f" *Тебя пригласили в комнату #{room_id}!*\n\n"
                        f"Нажми кнопку ниже, чтобы начать синхронный просмотр.",
                        reply_markup=InlineKeyboardMarkup(keyboard),
                        parse_mode='Markdown'
                    )
                    return
                else:
                    await update.message.reply_text("❌ Эта комната не найдена или уже закрыта.")
                    return
            except ValueError:
                pass # Неверный формат ID
    
    # Обычный старт
    await update.message.reply_text(
        f" *Привет, {user.first_name}!*\n\n"
        f"Я бот для синхронного просмотра видео.\n"
        f"Просто **отправь мне ссылку** на видео (VK, YouTube, Rutube), "
        f"и я создам комнату, куда ты сможешь позвать друзей!",
        parse_mode='Markdown'
    )

async def handle_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обрабатывает отправленную ссылку на видео."""
    user = update.effective_user
    text = update.message.text
    
    platform, url = parse_video_link(text)
    
    if not url:
        await update.message.reply_text(
            "❌ Я не распознал ссылку.\n"
            "Пожалуйста, отправь ссылку на видео из **VK**, **YouTube** или **Rutube**.\n"
            "Или прямую ссылку на файл (.mp4)."
        )
        return
    
    # Создаем комнату
    room_id = create_room(user.id, url, platform)
    
    if not room_id:
        await update.message.reply_text("⚠️ Произошла ошибка при создании комнаты. Попробуй позже.")
        return
    
    # Ссылки
    bot_username = (await context.bot.get_me()).username
    invite_link = f"https://t.me/{bot_username}?start=room_{room_id}"
    app_url = f"{MINI_APP_URL}?room={room_id}&video={url}&platform={platform}"
    
    keyboard = [
        [InlineKeyboardButton("🎬 ОТКРЫТЬ КОМНАТУ", web_app=WebAppInfo(url=app_url))],
        [InlineKeyboardButton(" Пригласить друга", url=invite_link)]
    ]
    
    await update.message.reply_text(
        f"✅ *Комната #{room_id} создана!*\n\n"
        f" Видео: {platform.upper()}\n\n"
        f"1️⃣ Нажми **'ОТКРЫТЬ КОМНАТУ'**, чтобы начать смотреть.\n"
        f"2️⃣ Нажми **'Пригласить друга'** и отправь ссылку другу.\n"
        f"3️⃣ Когда друг зайдет, нажмите **Play** одновременно!",
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode='Markdown'
    )

# --- ЗАПУСК ---
if __name__ == '__main__':
    logger.info("Запуск SyncView Bot...")
    
    try:
        init_db()
        
        application = Application.builder().token(BOT_TOKEN).build()
        
        # Регистрируем обработчики
        application.add_handler(CommandHandler("start", start))
        application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_link))
        
        logger.info("Бот запущен и готов к работе!")
        application.run_polling(allowed_updates=Update.ALL_TYPES)
        
    except Exception as e:
        logger.error(f"Критическая ошибка запуска: {e}")
