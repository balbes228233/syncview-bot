#!/usr/bin/env python3
"""
SyncView Backend Server — Надежный сервер синхронизации
WebSocket сервер для мгновенной передачи состояния (Play/Pause/Seek) между клиентами.
Включает HTTP Health Check для Render.com.
"""

import os
import json
import asyncio
import websockets
import logging
from datetime import datetime
from http import HTTPStatus

# Настройка логирования
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# Хранилище комнат в памяти: { room_id: { 'state': {...}, 'clients': [ws, ...] } }
rooms = {}

async def handler(websocket, path=None):
    """Основной обработчик WebSocket подключений."""
    # В новых версиях websockets аргументы могут отличаться, адаптируемся
    if isinstance(path, websockets.WebSocketServerProtocol):
        # Новый стиль (websockets >= 10.0)
        actual_websocket = websocket
        actual_path = path.path if hasattr(path, 'path') else '/'
    else:
        # Старый стиль
        actual_websocket = websocket
        actual_path = path

    room_id = None
    client_name = "Unknown"
    
    logger.info(f"Новое подключение с {actual_websocket.remote_address}")

    try:
        async for message in actual_websocket:
            try:
                data = json.loads(message)
            except json.JSONDecodeError:
                logger.warning("Получены некорректные JSON данные")
                continue

            msg_type = data.get('type')
            
            if msg_type == 'join':
                room_id = str(data.get('room_id'))
                client_name = data.get('name', 'User')
                
                # Инициализация комнаты
                if room_id not in rooms:
                    rooms[room_id] = {
                        'state': {
                            'is_playing': False,
                            'current_time': 0,
                            'video_url': data.get('video_url', ''),
                            'platform': data.get('platform', 'unknown'),
                            'last_update': datetime.now().timestamp()
                        },
                        'clients': []
                    }
                    logger.info(f"Создана новая комната: {room_id}")
                
                # Добавление клиента
                if actual_websocket not in rooms[room_id]['clients']:
                    rooms[room_id]['clients'].append(actual_websocket)
                
                participant_count = len(rooms[room_id]['clients'])
                logger.info(f"{client_name} присоединился к комнате {room_id}. Всего участников: {participant_count}")
                
                # Отправка текущего состояния новому клиенту
                await actual_websocket.send(json.dumps({
                    'type': 'init',
                    'state': rooms[room_id]['state'],
                    'participants': participant_count
                }))
                
                # Уведомление остальным о новом участнике
                await broadcast(room_id, {
                    'type': 'user_joined',
                    'name': client_name,
                    'participants': participant_count
                }, exclude=actual_websocket)

            elif msg_type == 'update_state' and room_id:
                if room_id in rooms:
                    new_state = data.get('state', {})
                    updated_by = data.get('name', client_name)
                    
                    # Обновляем состояние
                    if 'is_playing' in new_state:
                        rooms[room_id]['state']['is_playing'] = new_state['is_playing']
                    if 'current_time' in new_state:
                        rooms[room_id]['state']['current_time'] = new_state['current_time']
                    
                    rooms[room_id]['state']['last_update'] = datetime.now().timestamp()
                    
                    logger.info(f"Обновление состояния в комнате {room_id}: Play={new_state.get('is_playing')} от {updated_by}")
                    
                    # Рассылка всем (включая отправителя для подтверждения)
                    await broadcast(room_id, {
                        'type': 'state_updated',
                        'state': rooms[room_id]['state'],
                        'updated_by': updated_by
                    })

            elif msg_type == 'chat_message' and room_id:
                # Пересылка сообщений чата
                await broadcast(room_id, {
                    'type': 'new_message',
                    'message': data.get('message'),
                    'author': client_name
                })
                
            elif msg_type == 'ping':
                await actual_websocket.send(json.dumps({'type': 'pong'}))

    except websockets.exceptions.ConnectionClosed as e:
        logger.info(f"Клиент отключился: {e.code} {e.reason}")
    except Exception as e:
        logger.error(f"Ошибка в обработке сообщения: {e}")
    finally:
        # Очистка при отключении
        if room_id and room_id in rooms:
            if actual_websocket in rooms[room_id]['clients']:
                rooms[room_id]['clients'].remove(actual_websocket)
            
            remaining = len(rooms[room_id]['clients'])
            logger.info(f"{client_name} покинул комнату {room_id}. Осталось участников: {remaining}")
            
            # Уведомление остальных
            await broadcast(room_id, {
                'type': 'user_left',
                'name': client_name,
                'participants': remaining
            })
            
            # Удаление пустой комнаты
            if remaining == 0:
                del rooms[room_id]
                logger.info(f"Комната {room_id} удалена (пустая)")

async def broadcast(room_id, message, exclude=None):
    """Рассылает сообщение всем клиентам в комнате."""
    if room_id not in rooms:
        return
    
    msg_json = json.dumps(message)
    clients = list(rooms[room_id]['clients'])
    
    disconnected_clients = []
    
    for client in clients:
        if client != exclude:
            try:
                await client.send(msg_json)
            except websockets.exceptions.ConnectionClosed:
                disconnected_clients.append(client)
            except Exception as e:
                logger.error(f"Ошибка отправки сообщения клиенту: {e}")
                disconnected_clients.append(client)
    
    # Удаляем отключившихся клиентов из списка
    for client in disconnected_clients:
        if client in rooms[room_id]['clients']:
            rooms[room_id]['clients'].remove(client)

async def health_check_handler(path, request_headers):
    """HTTP обработчик для Health Check от Render."""
    if path == "/":
        body = b"SyncView WebSocket Server is running OK"
        return HTTPStatus.OK, [("Content-Type", "text/plain")], body
    elif path == "/health":
        body = json.dumps({"status": "ok", "active_rooms": len(rooms)}).encode()
        return HTTPStatus.OK, [("Content-Type", "application/json")], body
    return None  # Продолжить обработку как WebSocket

async def main():
    port = int(os.environ.get('PORT', 8080))
    logger.info(f"Запуск SyncView Server на порту {port}...")
    
    try:
        async with websockets.serve(
            handler, 
            "0.0.0.0", 
            port, 
            process_request=health_check_handler
        ):
            logger.info("Сервер успешно запущен и ожидает подключений.")
            await asyncio.Future()  # Бесконечный цикл
    except Exception as e:
        logger.error(f"Критическая ошибка сервера: {e}")
        raise

if __name__ == "__main__":
    asyncio.run(main())
