# SyncView Bot + Mini App

Готовый проект: Telegram-бот создаёт постоянные комнаты в SQLite, Netlify публикует интерфейс, Render обслуживает WebSocket-состояние комнаты.

## Состав для GitHub

```text
main.py
server.py
requirements.txt
runtime.txt
render.yaml
webapp/index.html
webapp/app.js
webapp/player.js
.gitignore
README.md
```

На Netlify публикуется содержимое папки `webapp/`, а не корень репозитория.

## Переменная запуска бота

В окружении хостинга бота задайте `BOT_TOKEN`. Не коммитьте токен в публичный GitHub. Бот ожидает его из переменной окружения.

## Render

Render Web Service `syncview-bot` запускает `python server.py` согласно `render.yaml`. Health check: `https://syncview-bot.onrender.com/health`. WebSocket URL приложения: `wss://syncview-bot.onrender.com`. Если имя сервиса другое, поменяйте `wsUrl` в `webapp/app.js` на `wss://ИМЯ-СЕРВИСА.onrender.com`.

## Netlify

Опубликуйте файлы `index.html`, `app.js` и `player.js` из `webapp/` в корень сайта. URL Mini App: `https://lively-sunburst-4b5158.netlify.app/`.

В BotFather задайте Menu Button URL на этот Netlify URL. Для открытия комнаты из бота также используется Web App-кнопка.

## Запуск бота

Установите зависимости из `requirements.txt`, задайте `BOT_TOKEN`, затем выполните:

```sh
python3 main.py
```

Бот создаёт `data/bot.db` автоматически. Старые базы мигрируются: добавляется `rooms.start_time` без удаления данных. Путь к базе можно изменить переменной `DB_PATH`, если на хостинге каталог проекта доступен только для чтения. Username приглашений задаётся `BOT_USERNAME` (по умолчанию `SyncViewBot`), дополнительный запрос `getMe` при создании комнаты не нужен.

## Поток использования

1. Пользователь отправляет боту ссылку или открывает Mini App из меню.
2. Mini App передаёт короткую ссылку через Telegram deep link `room_new_` боту. Для длинной ссылки Mini App копирует её и открывает чат с ботом для обычной отправки. Бот создаёт постоянную комнату и возвращает кнопку входа.
3. Друг открывает invite deep link, бот добавляет участника и выдаёт кнопку Web App.
4. Клиенты одной комнаты подключаются к Render WebSocket и получают состояние/сообщения.

Deep-link payload Telegram ограничен длиной. Если URL слишком длинный, используйте отправку видео-ссылки непосредственно боту.

## Управление комнатами

Команда `/rooms` и кнопка «Мои комнаты» показывают сохранённые комнаты. Нажатие на комнату открывает её данные, кнопку входа и приглашение. Владелец может удалить комнату после подтверждения. У каждого пользователя хранятся последние 5 созданных комнат: при создании шестой самая старая и записи её участников удаляются автоматически, а новая становится пятой в списке.

## Поддержка ссылок

VK Video, YouTube, Rutube, прямые MP4/M4V/WEBM/MOV URL. Поддерживаются таймкоды `?t=90`, `?t=1m30s`, `?start=90` и форматы времени `1:30`.

## Ограничения воспроизведения

Play, pause и seek управляют плеерами через официальные API: YouTube IFrame API, VK VideoPlayer и Rutube postMessage. Прямые HTML5-видеофайлы управляются нативно. Браузер может заблокировать автозапуск до первого касания; в этом случае участник нажимает Play самостоятельно. VK предупреждает, что блокировщики Firefox/Safari могут мешать виджету.

## Проверка

```sh
python3 -m unittest -v test_syncview.py
node --test webapp/player.test.js
node --check webapp/app.js
node --check webapp/player.js
```

Тесты бота используют временную SQLite-базу. Если `websockets` не установлен локально, тесты подставляют модуль-заглушку только для импорта и проверяют relay через имитированные сокеты.
