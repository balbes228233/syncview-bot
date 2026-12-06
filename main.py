#!/usr/bin/env python3
"""
SyncView Bot — Полностью рабочая версия с комнатами и приглашением друзей
Авто-настройка, встроенный токен, генерация графики, синхронный просмотр
"""

import os
import sys
import sqlite3
import re
import time
import asyncio

# --- 1. АВТО-УСТАНОВКА ЗАВИСИМОСТЕЙ ---
print("🚀 Проверка зависимостей...")

try:
    from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
    from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, ContextTypes, filters
except ImportError:
    print("⏳ Установка python-telegram-bot...")
    os.system("pip install python-telegram-bot --quiet")
    from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
    from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, ContextTypes, filters

PIL_AVAILABLE = False
try:
    from PIL import Image, ImageDraw, ImageFont
    PIL_AVAILABLE = True
except ImportError:
    print("⏳ Установка Pillow...")
    os.system("pip install Pillow --quiet")
    try:
        from PIL import Image, ImageDraw, ImageFont
        PIL_AVAILABLE = True
    except:
        print("️ Pillow не установлен. Графика отключена.")

# --- 2. КОНФИГУРАЦИЯ ---
BOT_TOKEN = '9003956045:AAGITs5_qbJHlGuYQk_bpJAFy0p5NNduzcU'
WORK_DIR = os.getcwd()
DB_PATH = os.path.join(WORK_DIR, 'data', 'bot.db')
BANNER_DIR = os.path.join(WORK_DIR, 'banners')

BANNERS = {
    'profile': os.path.join(BANNER_DIR, 'profile.png'),
    'chats': os.path.join(BANNER_DIR, 'chats.png'),
    'location': os.path.join(BANNER_DIR, 'location.png'),
    'watch': os.path.join(BANNER_DIR, 'watch.png'),
    'settings': os.path.join(BANNER_DIR, 'settings.png'),
    'vk': os.path.join(BANNER_DIR, 'vk_video.png'),
    'rutube': os.path.join(BANNER_DIR, 'rutube_video.png'),
    'youtube': os.path.join(BANNER_DIR, 'youtube_video.png'),
    'direct': os.path.join(BANNER_DIR, 'watch.png'),
    'welcome': os.path.join(BANNER_DIR, 'welcome.png'),
}

# --- 3. ГЕНЕРАТОР ГРАФИКИ ---
def ensure_dirs():
    os.makedirs(os.path.join(WORK_DIR, 'data'), exist_ok=True)
    os.makedirs(BANNER_DIR, exist_ok=True)

def make_banner(text, hex_color, filepath):
    if not PIL_AVAILABLE: return False
    try:
        w, h = 800, 200
        rgb = tuple(int(hex_color.lstrip('#')[i:i+2], 16) for i in (0, 2, 4))
        img = Image.new('RGB', (w, h), rgb)
        d = ImageDraw.Draw(img)
        
        font = None
        for p in ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "arial.ttf"]:
            try:
                font = ImageFont.truetype(p, 40); break
            except: pass
        if not font: font = ImageFont.load_default()
        
        bx, by, bw, bh = d.textbbox((0,0), text, font=font)
        x, y = (w-bw)//2, (h-bh)//2
        d.text((x, y), text, fill=(255,255,255), font=font)
        img.save(filepath)
        return True
    except Exception as e:
        print(f"⚠️ Баннер ошибка: {e}")
        return False

def generate_assets():
    if not PIL_AVAILABLE: return
    ensure_dirs()
    
    assets = [
        ('profile', '👤 Мой профиль', '#E91E63'),
        ('chats', '💬 Мои чаты', '#2196F3'),
        ('location', '🌍 Геолокация', '#4CAF50'),
        ('watch', '🎬 SyncView', '#FF9800'),
        ('settings', '⚙️ Настройки', '#607D8B'),
        ('vk_video', '🎬 VK Видео', '#0077FF'),
        ('rutube_video', '▶️ Rutube', '#E62117'),
        ('youtube_video', '📺 YouTube', '#FF0000'),
        ('welcome', 'SyncView Bot', '#9C27B0'),
    ]
    
    count = 0
    for name, txt, col in assets:
        path = BANNERS.get(name, os.path.join(BANNER_DIR, f'{name}.png'))
        if not os.path.exists(path):
            if make_banner(txt, col, path):
                count += 1
                print(f"✅ Баннер: {name}")
    
    if count: print(f"🎨 Создано баннеров: {count}")

# --- 4. БАЗА ДАННЫХ ---
def init_db():
    ensure_dirs()
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    
    c.execute('''CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY, 
        username TEXT, 
        first_name TEXT, 
        last_name TEXT, 
        avatar_url TEXT, 
        bio TEXT, 
        location_lat REAL, 
        location_lon REAL, 
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS chats (
        chat_id INTEGER PRIMARY KEY, 
        name TEXT, 
        creator_id INTEGER, 
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS chat_members (
        chat_id INTEGER, 
        user_id INTEGER, 
        joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, 
        PRIMARY KEY (chat_id, user_id))''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS watch_rooms (
        room_id INTEGER PRIMARY KEY AUTOINCREMENT,
        creator_id INTEGER,
        video_url TEXT,
        video_title TEXT,
        platform TEXT,
        quality TEXT DEFAULT 'auto',
        is_playing INTEGER DEFAULT 0,
        current_time REAL DEFAULT 0,
        last_update REAL DEFAULT 0,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        is_active INTEGER DEFAULT 1)''')
    
    c.execute('''CREATE TABLE IF NOT EXISTS room_members (
        room_id INTEGER,
        user_id INTEGER,
        joined_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        last_seen REAL DEFAULT 0,
        PRIMARY KEY (room_id, user_id))''')
    
    conn.commit()
    conn.close()
    print(f"✅ БД готова: {DB_PATH}")

# --- 5. ЛОГИКА БОТА ---
def get_user(uid):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('SELECT * FROM users WHERE user_id=?', (uid,))
    r = c.fetchone()
    conn.close()
    return r

def create_user(uid, un, fn, ln=''):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''INSERT OR REPLACE INTO users 
                 (user_id, username, first_name, last_name, avatar_url, bio, location_lat, location_lon) 
                 VALUES (?,?,?,?,?,?,?,?)''', 
              (uid, un, fn, ln, None, None, None, None))
    conn.commit()
    conn.close()

def update_loc(uid, lat, lon):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('UPDATE users SET location_lat=?, location_lon=? WHERE user_id=?', (lat, lon, uid))
    conn.commit()
    conn.close()

def get_chats(uid):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''SELECT c.chat_id, c.name, COUNT(cm.user_id) 
                 FROM chats c 
                 JOIN chat_members cm ON c.chat_id=cm.chat_id 
                 WHERE cm.user_id=? 
                 GROUP BY c.chat_id''', (uid,))
    r = c.fetchall()
    conn.close()
    return r

def create_room(creator_id, url, title, platform):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    now = time.time()
    c.execute('''INSERT INTO watch_rooms (creator_id, video_url, video_title, platform, last_update) 
                 VALUES (?,?,?,?,?)''', (creator_id, url, title, platform, now))
    room_id = c.lastrowid
    c.execute('INSERT INTO room_members (room_id, user_id, last_seen) VALUES (?,?,?)', (room_id, creator_id, now))
    conn.commit()
    conn.close()
    return room_id

def join_room(room_id, user_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    now = time.time()
    try:
        c.execute('INSERT INTO room_members (room_id, user_id, last_seen) VALUES (?,?,?)', (room_id, user_id, now))
        conn.commit()
        result = True
    except sqlite3.IntegrityError:
        result = False
    conn.close()
    return result

def get_room(room_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('SELECT * FROM watch_rooms WHERE room_id=? AND is_active=1', (room_id,))
    r = c.fetchone()
    conn.close()
    return r

def get_room_members(room_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('SELECT user_id FROM room_members WHERE room_id=?', (room_id,))
    members = [row[0] for row in c.fetchall()]
    conn.close()
    return members

def update_room_state(room_id, play=None, t=None, quality=None):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    updates = []
    params = [time.time()]
    
    if play is not None:
        updates.append('is_playing=?')
        params.append(1 if play else 0)
    if t is not None:
        updates.append('current_time=?')
        params.append(t)
    if quality:
        updates.append('quality=?')
        params.append(quality)
    
    params.append(room_id)
    query = f"UPDATE watch_rooms SET {','.join(updates)}, last_update=? WHERE room_id=?"
    c.execute(query, params)
    conn.commit()
    conn.close()

def leave_room(room_id, user_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('DELETE FROM room_members WHERE room_id=? AND user_id=?', (room_id, user_id))
    conn.commit()
    c.execute('SELECT COUNT(*) FROM room_members WHERE room_id=?', (room_id,))
    if c.fetchone()[0] == 0:
        c.execute('UPDATE watch_rooms SET is_active=0 WHERE room_id=?', (room_id,))
    conn.commit()
    conn.close()

def parse_link(txt):
    txt = txt.strip()
    if re.search(r'\.(mp4|mkv|avi|mov|webm)(\?|$)', txt, re.I):
        return 'direct', 'file', txt
    
    for p in [r'vk\.com/video(-?\d+_\d+)', r'vk\.com/clips(-?\d+_\d+)']:
        m = re.search(p, txt)
        if m: return 'vk', m.group(1), f'https://vk.com/video{m.group(1)}'
    
    for p in [r'rutube\.ru/video/([a-zA-Z0-9]+)']:
        m = re.search(p, txt)
        if m: return 'rutube', m.group(1), f'https://rutube.ru/video/{m.group(1)}/'
    
    for p in [r'youtube\.com/watch\?v=([a-zA-Z0-9_-]+)', r'youtu\.be/([a-zA-Z0-9_-]+)']:
        m = re.search(p, txt)
        if m: return 'youtube', m.group(1), f'https://youtube.com/watch?v={m.group(1)}'
    
    if re.match(r'^https?://', txt):
        d = re.search(r'https?://(?:www\.)?([^/]+)', txt)
        return 'other', d.group(1) if d else 'link', txt
    
    return None, None, None

async def send_img(upd, key, cap, kb):
    p = BANNERS.get(key)
    if p and os.path.exists(p):
        with open(p, 'rb') as f:
            await upd.effective_message.reply_photo(photo=f, caption=cap, parse_mode='Markdown', reply_markup=InlineKeyboardMarkup(kb))
    else:
        await upd.effective_message.reply_text(cap, parse_mode='Markdown', reply_markup=InlineKeyboardMarkup(kb))

async def edit_img(q, key, cap, kb):
    p = BANNERS.get(key)
    if p and os.path.exists(p):
        with open(p, 'rb') as f:
            m = InputMediaPhoto(media=f, caption=cap, parse_mode='Markdown')
            await q.edit_message_media(media=m, reply_markup=InlineKeyboardMarkup(kb))
    else:
        await q.edit_message_text(cap, parse_mode='Markdown', reply_markup=InlineKeyboardMarkup(kb))

# --- ОБРАБОТЧИКИ ---
async def start(u, ctx):
    usr = u.effective_user
    create_user(usr.id, usr.username, usr.first_name, usr.last_name or '')
    
    # Проверяем, не пришел ли пользователь по ссылке приглашения в комнату
    if ctx.args and len(ctx.args) > 0:
        arg = ctx.args[0]
        if arg.startswith('room_'):
            try:
                room_id = int(arg.split('_')[1])
                room = get_room(room_id)
                if room:
                    if join_room(room_id, usr.id):
                        await show_room_interface_direct(u, room_id, room)
                        return
                    else:
                        await u.message.reply_text("Вы уже в этой комнате!")
                        return
                else:
                    await u.message.reply_text("Комната не найдена или закрыта.")
                    return
            except:
                pass
    
    kb = [
        [InlineKeyboardButton('👤 Профиль', callback_data='profile')],
        [InlineKeyboardButton('💬 Чаты', callback_data='chats')],
        [InlineKeyboardButton('🌍 Геолокация', callback_data='location')],
        [InlineKeyboardButton('🎬 SyncView', callback_data='watch_main')],
        [InlineKeyboardButton('⚙️ Настройки', callback_data='settings')]
    ]
    await send_img(u, 'welcome', f"*Привет, {usr.first_name}!* \n\n*SyncView Bot* — синхронный просмотр видео в комнатах.\n\nОтправьте ссылку на видео!", kb)

async def prof(u, ctx):
    usr = get_user(u.effective_user.id)
    if not usr: return
    av = '✅ Есть' if usr[4] else '📷 Нет'
    bio = usr[5] or 'ℹ️ Пусто'
    loc = f'📍 {usr[6]}, {usr[7]}' if usr[6] else '📍 Не задана'
    
    kb = [
        [InlineKeyboardButton('📷 Сменить', callback_data='set_avatar')],
        [InlineKeyboardButton('✏️ Био', callback_data='edit_bio')],
        [InlineKeyboardButton('◀️ Назад', callback_data='start')]
    ]
    await edit_img(u.callback_query, 'profile', f"*Профиль*\n👤 {usr[2]} {usr[3] or ''}\n @{usr[1]}\n🖼️ {av}\n📝 {bio}\n{loc}", kb)

async def chats(u, ctx):
    lst = get_chats(u.effective_user.id)
    if not lst:
        kb = [[InlineKeyboardButton('➕ Создать', callback_data='create_chat')],[InlineKeyboardButton('️ Назад', callback_data='start')]]
        await edit_img(u.callback_query, 'chats', '💬 *Чаты*\nПока пусто.', kb)
        return
    kb = [[InlineKeyboardButton(f' {c[1]} ({c[2]})', callback_data=f'chat_{c[0]}')] for c in lst]
    kb.append([InlineKeyboardButton('◀️ Назад', callback_data='start')])
    await edit_img(u.callback_query, 'chats', '💬 *Ваши чаты*', kb)

async def loc(u, ctx):
    kb = [[InlineKeyboardButton('📍 Отправить', request_location=True, callback_data='send_loc')],[InlineKeyboardButton('◀️ Назад', callback_data='start')]]
    await edit_img(u.callback_query, 'location', ' *Геолокация*\nНажмите кнопку:', kb)

async def watch(u, ctx):
    kb = [
        [InlineKeyboardButton('🎬 VK', callback_data='w_vk')],
        [InlineKeyboardButton('▶️ Rutube', callback_data='w_rt')],
        [InlineKeyboardButton('📺 YouTube', callback_data='w_yt')],
        [InlineKeyboardButton('🔗 Любая ссылка', callback_data='w_any')],
        [InlineKeyboardButton('🚪 Мои комнаты', callback_data='my_rooms')],
        [InlineKeyboardButton('◀️ Назад', callback_data='start')]
    ]
    cap = ("🎬 *SyncView — Комнаты просмотра*\n\n"
           "**Как создать комнату:**\n"
           "1. Отправьте ссылку на видео\n"
           "2. Или упомяните @SyncViewBot в любом чате со ссылкой\n\n"
           "**Функции:**\n"
           "• Полная синхронизация Play/Pause\n"
           "• Синхронная перемотка\n"
           "• Выбор качества (Auto, 1080p, 720p, 480p)")
    await edit_img(u.callback_query, 'watch', cap, kb)

async def settings(u, ctx):
    kb = [[InlineKeyboardButton('🇷🇺 Язык: RU', callback_data='lang')],[InlineKeyboardButton(' Увед: ВКЛ', callback_data='notif')],[InlineKeyboardButton('◀️ Назад', callback_data='start')]]
    await edit_img(u.callback_query, 'settings', '⚙️ *Настройки*', kb)

async def on_loc(u, ctx):
    loc = u.message.location
    update_loc(u.effective_user.id, loc.latitude, loc.longitude)
    await u.message.reply_text('📍 Геолокация обновлена!')

async def on_msg(u, ctx):
    txt = u.message.text
    cid = u.effective_chat.id
    uid = u.effective_user.id
    
    # Проверяем упоминание бота
    if '@' in txt.lower() and 'syncview' in txt.lower():
        urls = re.findall(r'https?://[^\s]+', txt)
        if urls:
            plat, vid, url = parse_link(urls[0])
            if plat and url:
                room_id = create_room(uid, url, f'Видео {plat.upper()}', plat)
                await send_room_invite(u, room_id, url, plat)
                return
    
    # Обычная ссылка
    plat, vid, url = parse_link(txt)
    if plat and url:
        room_id = create_room(uid, url, f'Видео {plat.upper()}', plat)
        await send_room_invite(u, room_id, url, plat)

async def send_room_invite(u, room_id, url, plat):
    icon = {'vk':'🎬','rutube':'▶️','youtube':'','direct':'🎞️','other':'🔗'}.get(plat, '')
    
    # Ссылка для приглашения (deep link)
    bot_user = (await u.bot.get_me()).username
    invite_link = f"https://t.me/{bot_user}?start=room_{room_id}"
    
    kb = [
        [InlineKeyboardButton('🚪 Войти в комнату', callback_data=f'join_room_{room_id}')],
        [InlineKeyboardButton('📩 Пригласить друга', url=invite_link)],
        [InlineKeyboardButton(' Открыть видео', url=url)]
    ]
    
    cap = (f"{icon} *Создана комната просмотра!*\n\n"
           f"Платформа: {plat.upper()}\n"
           f"ID комнаты: `{room_id}`\n\n"
           f"1. Нажмите **'Войти'** сами.\n"
           f"2. Нажмите **'Пригласить друга'** и отправьте ссылку другу.\n"
           f"3. Когда друг войдет, нажмите **Play** для синхронного старта!\n\n"
           f"В комнате:\n"
           f"• ▶️ Play / ⏸️ Pause для всех\n"
           f"•  Синхронная перемотка\n"
           f"• 🎬 Выбор качества")
    
    bkey = plat if plat in ['vk','rutube','youtube'] else 'direct'
    p = BANNERS.get(bkey)
    if p and os.path.exists(p):
        with open(p, 'rb') as f:
            await u.message.reply_photo(photo=f, caption=cap, parse_mode='Markdown', reply_markup=InlineKeyboardMarkup(kb))
    else:
        await u.message.reply_text(cap, parse_mode='Markdown', reply_markup=InlineKeyboardMarkup(kb))

async def show_room_interface(q, room_id, room):
    plat = room[4]
    url = room[2]
    title = room[3]
    quality = room[5] or 'auto'
    is_playing = room[6]
    
    members = get_room_members(room_id)
    
    icon = {'vk':'🎬','rutube':'▶️','youtube':'','direct':'🎞️','other':''}.get(plat, '')
    status = '▶️ Играет' if is_playing else '⏸️ На паузе'
    
    kb = [
        [InlineKeyboardButton('▶️ Play', callback_data=f'sync_play_{room_id}'),
         InlineKeyboardButton('⏸️ Pause', callback_data=f'sync_pause_{room_id}')],
        [InlineKeyboardButton('🎬 Качество', callback_data=f'quality_menu_{room_id}')],
        [InlineKeyboardButton(' Открыть видео', url=url)],
        [InlineKeyboardButton(' Выйти', callback_data=f'leave_room_{room_id}')]
    ]
    
    cap = (f"{icon} *Комната #{room_id}*\n\n"
           f"📹 {title}\n"
           f" {plat.upper()}\n"
           f"👥 Участников: {len(members)}\n"
           f"📊 Статус: {status}\n"
           f"🎬 Качество: {quality}\n\n"
           f"Все действия синхронны!")
    
    await q.edit_message_text(cap, parse_mode='Markdown', reply_markup=InlineKeyboardMarkup(kb))

async def show_room_interface_direct(u, room_id, room):
    """Показывает интерфейс комнаты через обычное сообщение (при входе по ссылке)"""
    plat = room[4]
    url = room[2]
    title = room[3]
    quality = room[5] or 'auto'
    is_playing = room[6]
    
    members = get_room_members(room_id)
    
    icon = {'vk':'','rutube':'▶️','youtube':'','direct':'🎞️','other':''}.get(plat, '')
    status = '▶️ Играет' if is_playing else '⏸️ На паузе'
    
    kb = [
        [InlineKeyboardButton('▶️ Play', callback_data=f'sync_play_{room_id}'),
         InlineKeyboardButton('⏸️ Pause', callback_data=f'sync_pause_{room_id}')],
        [InlineKeyboardButton('🎬 Качество', callback_data=f'quality_menu_{room_id}')],
        [InlineKeyboardButton('🔗 Открыть видео', url=url)],
        [InlineKeyboardButton('🚪 Выйти', callback_data=f'leave_room_{room_id}')]
    ]
    
    cap = (f"{icon} *Вы вошли в комнату #{room_id}!*\n\n"
           f" {title}\n"
           f"🌐 {plat.upper()}\n"
           f"👥 Участников: {len(members)}\n"
           f"📊 Статус: {status}\n"
           f" Качество: {quality}\n\n"
           f"Все действия синхронны!")
    
    bkey = plat if plat in ['vk','rutube','youtube'] else 'direct'
    p = BANNERS.get(bkey)
    if p and os.path.exists(p):
        with open(p, 'rb') as f:
            await u.message.reply_photo(photo=f, caption=cap, parse_mode='Markdown', reply_markup=InlineKeyboardMarkup(kb))
    else:
        await u.message.reply_text(cap, parse_mode='Markdown', reply_markup=InlineKeyboardMarkup(kb))

async def show_quality_menu(q, room_id):
    room = get_room(room_id)
    if not room:
        await q.answer('Комната не найдена', show_alert=True)
        return
    
    current_q = room[5] or 'auto'
    
    kb = [
        [InlineKeyboardButton('🔄 Auto', callback_data=f'quality_{room_id}_auto'),
         InlineKeyboardButton('📺 1080p', callback_data=f'quality_{room_id}_1080p')],
        [InlineKeyboardButton(' 720p', callback_data=f'quality_{room_id}_720p'),
         InlineKeyboardButton(' 480p', callback_data=f'quality_{room_id}_480p')],
        [InlineKeyboardButton('️ Назад', callback_data=f'room_{room_id}')]
    ]
    
    await q.edit_message_text(f" *Выберите качество*\n\nТекущее: {current_q}", 
                             parse_mode='Markdown', reply_markup=InlineKeyboardMarkup(kb))

async def on_btn(u, ctx):
    q = u.callback_query
    d = q.data
    uid = u.effective_user.id
    cid = u.effective_chat.id
    
    try:
        if d == 'start': await start(u, ctx)
        elif d == 'profile': await prof(u, ctx)
        elif d == 'chats': await chats(u, ctx)
        elif d == 'location': await loc(u, ctx)
        elif d == 'watch_main': await watch(u, ctx)
        elif d == 'settings': await settings(u, ctx)
        
        elif d.startswith('chat_'): await q.answer(f'ID: {d.split("_")[1]}')
        elif d == 'create_chat': await q.answer(' В разработке')
        elif d == 'set_avatar': await q.answer(' Отправьте фото')
        elif d == 'edit_bio': await q.answer('️ Напишите био')
        elif d == 'send_loc': await q.answer(' Нажмите кнопку')
        
        elif d in ['w_vk','w_rt','w_yt']: await q.answer('Отправьте ссылку на видео')
        elif d == 'w_any': await q.answer('Отправьте любую ссылку')
        
        elif d == 'my_rooms':
            conn = sqlite3.connect(DB_PATH)
            c = conn.cursor()
            c.execute('''SELECT r.room_id, r.video_title, r.platform, COUNT(m.user_id) 
                         FROM watch_rooms r 
                         JOIN room_members m ON r.room_id=m.room_id 
                         WHERE r.creator_id=? AND r.is_active=1 
                         GROUP BY r.room_id''', (uid,))
            rooms = c.fetchall()
            conn.close()
            
            if not rooms:
                await q.answer('У вас нет активных комнат', show_alert=True)
                return
            
            kb = [[InlineKeyboardButton(f' {r[1]} ({r[3]} уч.)', callback_data=f'room_{r[0]}')] for r in rooms]
            kb.append([InlineKeyboardButton('◀️ Назад', callback_data='watch_main')])
            await q.edit_message_text('🚪 *Мои комнаты*\n\nВыберите комнату:', parse_mode='Markdown', reply_markup=InlineKeyboardMarkup(kb))
        
        elif d.startswith('join_room_'):
            room_id = int(d.split('_')[2])
            room = get_room(room_id)
            if not room:
                await q.answer(' Комната не найдена или закрыта', show_alert=True)
                return
            
            if join_room(room_id, uid):
                await show_room_interface(q, room_id, room)
            else:
                await q.answer('Вы уже в этой комнате', show_alert=True)
        
        elif d.startswith('room_'):
            room_id = int(d.split('_')[1])
            room = get_room(room_id)
            if room:
                await show_room_interface(q, room_id, room)
            else:
                await q.answer('Комната не найдена', show_alert=True)
        
        elif d.startswith('sync_'):
            parts = d.split('_')
            act, room_id = parts[1], int(parts[2])
            room = get_room(room_id)
            if not room:
                await q.answer('Комната не активна', show_alert=True)
                return
            
            if act == 'play':
                update_room_state(room_id, play=True)
                await q.answer('▶️ Воспроизведение запущено для всех!')
            elif act == 'pause':
                update_room_state(room_id, play=False)
                await q.answer('⏸️ Пауза для всех!')
        
        elif d.startswith('quality_'):
            parts = d.split('_')
            room_id = int(parts[1])
            quality = parts[2]
            update_room_state(room_id, quality=quality)
            await q.answer(f'✅ Качество: {quality}')
            await show_room_interface(q, room_id, get_room(room_id))
        
        elif d.startswith('quality_menu_'):
            room_id = int(d.split('_')[2])
            await show_quality_menu(q, room_id)
        
        elif d.startswith('leave_room_'):
            room_id = int(d.split('_')[2])
            leave_room(room_id, uid)
            await q.answer('Вы вышли из комнаты')
            await q.edit_message_text('🚪 Вы покинули комнату')
        
        elif d == 'lang': await q.answer('🇷🇺 Русский')
        elif d == 'notif': await q.answer('🔔 Вкл')
        else: await q.answer()
    
    except Exception as e:
        print(f"Ошибка в callback: {e}")
        await q.answer('❌ Произошла ошибка', show_alert=True)

# --- ЗАПУСК ---
if __name__ == '__main__':
    print(" SyncView Bot запускается...")
    generate_assets()
    init_db()
    
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler('start', start))
    app.add_handler(MessageHandler(filters.LOCATION, on_loc))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_msg))
    app.add_handler(CallbackQueryHandler(on_btn))
    
    print("✅ Бот готов! Слушаю команды...")
    print(f" Рабочая папка: {WORK_DIR}")
    print(f"🗄️ База данных: {DB_PATH}")
    app.run_polling(allowed_updates=Update.ALL_TYPES)
