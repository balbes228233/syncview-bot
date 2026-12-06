#!/usr/bin/env python3
"""
SyncView Backend Server — Сервер синхронизации для Mini App
Использует WebSockets для мгновенной передачи состояния между пользователями.
Работает на Render.com / Railway / любом хостинге с Python.
Добавлен HTTP-эндпоинт для Health Check от Render.
"""

import os
import json
import asyncio
import websockets
from datetime import datetime
from http import HTTPStatus

# Хранилище активных комнат: { room_id: { 'state': {...}, 'clients': [ws, ...] } }
rooms = {}

async def handler(websocket, path):
    """Обрабатывает подключение каждого клиента"""
    room_id = None
    client_name = "Аноним"
    
    try:
        # Ожидаем первое сообщение с данными входа
        async for message in websocket:
            data = json.loads(message)
            
            if data.get('type') == 'join':
                room_id = data.get('room_id')
                client_name = data.get('name', 'User')
                
                # Создаем комнату если нет
                if room_id not in rooms:
                    rooms[room_id] = {
                        'state': {
                            'is_playing': False,
                            'current_time': 0,
                            'video_url': data.get('video_url', ''),
                            'platform': data.get('platform', 'vk'),
                            'last_update': datetime.now().timestamp()
                        },
                        'clients': []
                    }
                
                # Добавляем клиента
                rooms[room_id]['clients'].append(websocket)
                
                # Отправляем текущее состояние новому клиенту
                await websocket.send(json.dumps({
                    'type': 'init',
                    'state': rooms[room_id]['state'],
                    'participants': len(rooms[room_id]['clients'])
                }))
                
                # Рассылаем уведомление остальным
                await broadcast(room_id, {
                    'type': 'user_joined',
                    'name': client_name,
                    'participants': len(rooms[room_id]['clients'])
                }, exclude=websocket)
                
                print(f"[{room_id}] {client_name} подключился. Всего: {len(rooms[room_id]['clients'])}")
            
            elif data.get('type') == 'update_state' and room_id:
                # Клиент прислал изменение (Play/Pause/Seek)
                new_state = data.get('state', {})
                
                # Обновляем состояние комнаты
                if 'is_playing' in new_state:
                    rooms[room_id]['state']['is_playing'] = new_state['is_playing']
                if 'current_time' in new_state:
                    rooms[room_id]['state']['current_time'] = new_state['current_time']
                
                rooms[room_id]['state']['last_update'] = datetime.now().timestamp()
                
                # Рассылаем обновленное состояние ВСЕМ в комнате (включая отправителя для подтверждения)
                await broadcast(room_id, {
                    'type': 'state_updated',
                    'state': rooms[room_id]['state'],
                    'updated_by': client_name
                })
                
            elif data.get('type') == 'chat_message' and room_id:
                # Сообщение в чат
                await broadcast(room_id, {
                    'type': 'new_message',
                    'message': data.get('message'),
                    'author': client_name
                })
                
    except websockets.exceptions.ConnectionClosed:
        pass
    finally:
        # Клиент отключился
        if room_id and room_id in rooms:
            if websocket in rooms[room_id]['clients']:
                rooms[room_id]['clients'].remove(websocket)
            
            await broadcast(room_id, {
                'type': 'user_left',
                'name': client_name,
                'participants': len(rooms[room_id]['clients'])
            })
            
            print(f"[{room_id}] {client_name} отключился. Осталось: {len(rooms[room_id]['clients'])}")
            
            # Если комната пустая, удаляем её через минуту (оптимизация)
            if len(rooms[room_id]['clients']) == 0:
                asyncio.create_task(cleanup_room(room_id))

async def broadcast(room_id, message, exclude=None):
    """Рассылает сообщение всем клиентам в комнате"""
    if room_id not in rooms:
        return
    
    msg_json = json.dumps(message)
    
    for client in list(rooms[room_id]['clients']):
        if client != exclude:
            try:
                await client.send(msg_json)
            except:
                pass

async def cleanup_room(room_id):
    """Удаляет пустую комнату через 60 секунд"""
    await asyncio.sleep(60)
    if room_id in rooms and len(rooms[room_id]['clients']) == 0:
        del rooms[room_id]
        print(f"[{room_id}] Комната удалена (пустая)")

# --- HTTP Handler для Health Check (Render requirement) ---
async def health_check_handler(path, request_headers):
    """Отвечает на HTTP запросы от Render для проверки здоровья"""
    if path == "/":
        return HTTPStatus.OK, [("Content-Type", "text/plain")], b"SyncView Server is running OK"
    elif path == "/health":
        return HTTPStatus.OK, [("Content-Type", "application/json")], json.dumps({"status": "ok"}).encode()
    return None  # Продолжить обработку как WebSocket

async def main():
    port = int(os.environ.get('PORT', 8080))
    print(f" SyncView Server запускается на порту {port}...")
    print("Ожидание подключений...")
    
    # Запускаем сервер с поддержкой HTTP health check
    async with websockets.serve(handler, "0.0.0.0", port, process_request=health_check_handler):
        await asyncio.Future()  # Бесконечный цикл

if __name__ == "__main__":
    asyncio.run(main())
