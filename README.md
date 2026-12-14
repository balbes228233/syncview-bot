# SyncView

SyncView — Telegram-сервис совместного просмотра видео. Проект разделён на четыре части: Telegram Bot, Mini App, FastAPI backend и PostgreSQL. Бот работает отдельным Render Worker и синхронизирует созданные через него комнаты/платежи с API по закрытому `PAYMENT_WEBHOOK_SECRET`.

## Состав проекта

```text
SyncView/
├── backend/
│   ├── app.py             # FastAPI REST API + WebSocket
│   ├── auth.py            # проверка Telegram initData
│   └── db.py              # SQLAlchemy-модели PostgreSQL
├── main.py               # Telegram Bot worker (совместимый существующий бот)
├── server.py             # поисковые адаптеры YouTube/VK/Rutube и legacy helpers
├── webapp/
│   ├── index.html
│   ├── app.js
│   ├── dashboard.js
│   ├── player.js
│   └── config.js
├── migrations/           # Alembic migrations
├── tests/test_backend.py
├── test_auth_security.py
├── requirements.txt
├── render.yaml
├── netlify.toml
└── .env.example
```

## Реализовано

- FastAPI backend на SQLAlchemy; production database — PostgreSQL через `DATABASE_URL` и psycopg.
- Alembic migration; таблицы пользователей, комнат, участников, прав, video state, чатов, подписок, платежей, рефералов, администраторов, настроек, приглашений и логов.
- Telegram Mini App `initData` проверяется на backend по HMAC, `auth_date` и Telegram user ID. Клиентский `initDataUnsafe` не используется как источник авторизации.
- Mini App с пятью вкладками: Главная, Комнаты, Чат, Профиль, Ещё.
- Создание комнат, вход по коду/паролю, приглашения по токену, сохранение комнат после выхода, закрытие владельцем и запрет повторного входа.
- Комнатные сообщения сохраняются в PostgreSQL, REST history + WebSocket broadcast.
- Отдельная вкладка «Чат» содержит общий чат SyncView с постоянной историей в PostgreSQL и WebSocket-рассылкой между подключёнными пользователями; чаты комнат доступны отдельно в раскрывающемся блоке.
- Синхронизация видео через общий legacy WebSocket протокол; сервер хранит позицию, Play/Pause, платформу, URL, время обновления и версию.
- Серверные права владельца и участников: Play/Pause, Seek, Change Video. Владелец сохраняет все полномочия.
- YouTube/VK/Rutube поиск исходного проекта сохранён. Плеер использует доступные embed/API возможности; управление зависит от ограничений платформы.
- Профиль Telegram, отображаемое имя, статистика комнат, реферальный код и история платежей.
- Персональные сезонные темы и глобальная тема главного администратора.
- Telegram Stars: 7 дней — 15 ⭐, 30 дней — 50 ⭐, навсегда — 65 ⭐; XTR, pre-checkout, successful payment, сверка payload/суммы/пользователя, уникальный Telegram charge ID.
- Подписки и платежи хранятся в PostgreSQL; уведомления о скором истечении/истечении подписки отправляются фоновым notifier.
- Реферальные регистрации и первые покупки учитываются. Бонус 3 дня не начисляется, пока механика отдельно не утверждена.
- Админ API: профили, выдача/отзыв подписок, администраторы, платежи, комнаты, глобальная тема и журнал действий. Главный ID `8642254406` защищён от удаления.
- Rate limiting HTTP API, проверка членства и прав, хеширование паролей комнат через scrypt, ограничение частоты WebSocket сообщений.

## Что ещё не завершено

- Полный VK OAuth с пользовательскими access token и refresh flow. Текущий VK поиск не равен официальной OAuth-интеграции.
- Полная проверка embed-плееров YouTube/VK/Rutube в реальном Telegram WebView и на реальных видео/аккаунтах.
- Отдельный глобальный чат вне комнат. Вкладка «Чат» открывает чаты комнат.
- Автоматический бонус 3 дня рефереру — намеренно выключен до утверждения.
- Полный нагрузочный тест большого числа одновременных комнат/участников.
- Настроенное расписание резервного копирования PostgreSQL и проверенная процедура восстановления.
- Внешнее развёртывание Render/Netlify и реальная Telegram Stars покупка в этом запуске не выполнялись.

## Настройка окружения

Скопируйте `.env.example` в `.env` локально либо задайте значения в Render:

- `BOT_TOKEN` — токен BotFather. Не добавлять в ZIP/Git.
- `BOT_USERNAME` — username бота без `@`.
- `ADMIN_ID=8642254406` — главный администратор.
- `DATABASE_URL` — PostgreSQL connection string для API.
- `WEBAPP_URL` — опубликованный HTTPS URL Mini App.
- `SERVER_URL` — публичный URL FastAPI Render service, используемый ботом для синхронизации.
- `DB_PATH=/var/data/bot.db` — постоянная SQLite база самого Telegram worker (локальные bot-specific данные); основная сервисная база — PostgreSQL.
- `PAYMENT_WEBHOOK_SECRET` — один и тот же случайный секрет для API и worker; никогда не передавать в Mini App.
- `CORS_ORIGINS` — точный Netlify origin.
- `TELEGRAM_AUTH_MAX_AGE` — допустимый возраст initData в секундах.

`webapp/config.js` содержит публичный API URL и username бота. Укажите там фактические адреса своих Render/Telegram сервисов перед публикацией.

## Render (использование уже созданной PostgreSQL и Worker)

Этот комплект настроен так, чтобы **не создавать новую PostgreSQL**. `render.yaml` описывает только API `syncview-api`; база и существующий Worker `syncview-bot` не удаляются и не заменяются.

1. Загрузите папку `SyncView` в GitHub.
2. В Render создайте Web Service из репозитория (или примените `render.yaml` как Blueprint). Имя API: `syncview-api`; Runtime: Python; Build Command: `pip install -r requirements.txt`; Start Command: `alembic upgrade head && uvicorn backend.app:app --host 0.0.0.0 --port $PORT`; Health Check Path: `/health`. Для бесплатного тарифа сервис может засыпать при простое.
3. В API → Environment добавьте `DATABASE_URL` со значением **Internal Database URL уже существующей PostgreSQL**. Не вставляйте URL в GitHub, исходники или сообщения. Код автоматически преобразует `postgresql://` в драйвер `postgresql+psycopg://`.
4. В API → Environment добавьте `BOT_TOKEN`, `CORS_ORIGINS` и `PAYMENT_WEBHOOK_SECRET`. `ADMIN_ID` уже задан как `8642254406`. `CORS_ORIGINS` должен быть точным HTTPS-адресом Netlify.
5. После создания API скопируйте его публичный URL (например, `https://syncview-api.onrender.com`). Проверьте `/health`.
6. В существующем Worker `syncview-bot` установите из этого же репозитория: Build Command `pip install -r requirements.txt`, Start Command `python main.py`. В Environment задайте `BOT_TOKEN`, `BOT_USERNAME` (без `@`), `WEBAPP_URL` (Netlify URL), `SERVER_URL` (публичный URL API без завершающего `/`), `PAYMENT_WEBHOOK_SECRET` (тот же самый, что у API), `DB_PATH=/var/data/bot.db`, `ADMIN_ID=8642254406`. Если у Worker уже есть постоянный диск, не удаляйте и не меняйте его.
7. Убедитесь, что `PAYMENT_WEBHOOK_SECRET` одинаков в API и Worker, но не публикуйте его.

**Не создавайте новую PostgreSQL через Blueprint.** `DATABASE_URL` вносится вручную в API Environment и указывает на существующую базу. Не меняйте её URL и не вставляйте URL в чат.

## Netlify

1. Подключите GitHub-репозиторий.
2. `netlify.toml` публикует папку `webapp` и включает SPA fallback.
3. В `webapp/config.js` укажите URL API и username бота.
4. Опубликуйте Mini App по HTTPS и внесите этот URL в `WEBAPP_URL` и `CORS_ORIGINS`.
5. В BotFather установите Mini App/Menu Button URL.

## Локальный запуск

```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
cp .env.example .env
alembic upgrade head
uvicorn backend.app:app --host 0.0.0.0 --port 8000
```

В отдельном терминале запустите Telegram worker:

```bash
python main.py
```

## Тесты

```bash
python -m pytest -q tests/test_backend.py test_auth_security.py
```

Полный набор bot tests находится в `test_syncview.py`; его запуск требует установленного `python-telegram-bot` и доступного окружения. В текущем контейнере этот пакет не установлен, поэтому импорт bot test suite не прошёл.

## Безопасность

- Токены и секреты нельзя помещать в ZIP/Git. В этой версии BOT_TOKEN читается только из переменной окружения. Если токен когда-либо публиковался или попадал в чужой архив, отзовите его через BotFather и задайте новый в Render Environment.
- Не включайте `.env`, базы данных, токены и секреты в итоговый ZIP.
- Не включайте реферальный бонус до утверждения условий.
- Никогда не используйте `initDataUnsafe` или переданный браузером Telegram ID для серверной авторизации.

## Seasonal cartoon interface (December 2026)

The Mini App now has four shared seasonal skins: Winter, Spring, Summer and Autumn. Choose a season from **Ещё → Оформление**. The selection is applied to both the dashboard and the watch-room interface; when signed in, the chosen theme is saved through the user-settings API. The admin global-theme control remains separate and is applied by the backend settings response. Room cards use the illustrated glass-card style, and the room header includes a **🏠 Меню** control to return to the room list.

The seasonal artwork in this build is CSS illustration/gradient styling with emoji decorations; it does not bundle copyrighted background illustrations.

### Animated seasonal room update

- The watch-room screen now has a dedicated seasonal banner with a season icon and live-together indicator.
- Seasonal ambient particles are generated locally in the Mini App (snowflakes, petals, summer sparkles and autumn leaves); no remote image service is required.
- The user can disable ambient motion in **Ещё → Оформление**. The preference is stored locally; `prefers-reduced-motion` is respected automatically.
- Room cards now show readable access code, participant count and translated room status. Closed rooms are visibly disabled and no longer offer an enter action.
- Room controls, player and chat keep their existing backend/API behavior; this update is presentation and interaction polish, not a claim that third-party player APIs gained new capabilities.


### Обновление оформления 14.12.2026

- Добавлены четыре иллюстрированных сезонных фона: зима, весна, лето и осень (`webapp/assets/season-*.webp`).
- Фон автоматически меняется вместе с выбранной сезонной темой и применяется на главной странице и в комнате просмотра.
- Добавлен мягкий круговой эффект «водной ряби» при нажатии на кнопки, вкладки и интерактивные карточки.
- Сохранены настройки отключения анимации и системная настройка `prefers-reduced-motion`.


## Unified rooms and bot navigation update

PostgreSQL is the canonical room store shared by the Mini App and Telegram bot. The bot mirrors newly created rooms through protected server-to-server endpoints; bot room listing and details are read from PostgreSQL, so rooms created in either interface are visible from the other. Room UUIDs are unique primary IDs; short invite codes are separately unique. Membership is persisted in `room_members`, while current online status is based on active WebSocket connections. Repeated joins are idempotent. Private rooms are entered through their invitation link, not the generic room-code endpoint.

The bot main menu includes Mini App launch, create room, room list, video search, watch-with-friend, profile, Stars subscription and help. The seasonal image banner is used only on the main menu; secondary bot screens are text-based. Set `PAYMENT_WEBHOOK_SECRET` to the same long random value in the Render API and bot worker environments.

Latest local verification: `pytest -q tests/test_backend.py test_auth_security.py` — 16 passed. Python compilation and `node --check` for the Mini App scripts passed. The legacy bot test module needs the `python-telegram-bot` dependency installed (`pip install -r requirements.txt`) before it can be collected. Deployment and real Telegram account tests have not been performed.
