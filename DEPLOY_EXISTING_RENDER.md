# Пошаговый запуск SyncView с уже существующей PostgreSQL

## Важно перед началом
- Не создавайте новую PostgreSQL и не удаляйте текущую.
- Не присылайте никому `DATABASE_URL`, `BOT_TOKEN` или `PAYMENT_WEBHOOK_SECRET`.
- Если токен Telegram-бота когда-либо был опубликован, сначала отзовите его через @BotFather и получите новый.

## 1. Подготовить GitHub
1. Создайте приватный репозиторий GitHub.
2. Загрузите в него содержимое папки `SyncView` из архива.
3. Убедитесь, что `.env` и любые файлы с реальными секретами не загружены.

## 2. Создать API на Render
1. Render Dashboard → New → Web Service.
2. Подключите приватный GitHub-репозиторий.
3. Name: `syncview-api`.
4. Runtime: Python.
5. Build Command: `pip install -r requirements.txt`.
6. Start Command: `alembic upgrade head && uvicorn backend.app:app --host 0.0.0.0 --port $PORT`.
7. Health Check Path: `/health`.
8. Выберите Free, если он доступен и подходит; бесплатный сервис может засыпать.
9. Создайте сервис.

## 3. Переменные API
В API → Environment добавьте:
- `DATABASE_URL` = Internal Database URL уже существующей PostgreSQL.
- `BOT_TOKEN` = токен Telegram BotFather.
- `CORS_ORIGINS` = точный HTTPS-адрес сайта Netlify.
- `PAYMENT_WEBHOOK_SECRET` = длинная случайная строка, которую вы создадите сами.
- `ADMIN_ID` = `8642254406` (если отсутствует).

Нажмите Save Changes. Значения секретов не отправляйте в чат.

## 4. Настроить существующий Worker `syncview-bot`
Не создавайте второй бот Worker, если текущий `syncview-bot` — нужный сервис. Откройте его Settings:
- Build Command: `pip install -r requirements.txt`
- Start Command: `python main.py`

В Environment задайте:
- `BOT_TOKEN` = тот же токен BotFather.
- `BOT_USERNAME` = username бота без `@`.
- `WEBAPP_URL` = публичный HTTPS-адрес Netlify.
- `SERVER_URL` = публичный URL API `syncview-api`, без завершающего `/`.
- `PAYMENT_WEBHOOK_SECRET` = точно такое же значение, как в API.
- `DB_PATH` = `/var/data/bot.db`.
- `ADMIN_ID` = `8642254406`.

Если Worker уже использует Persistent Disk, не удаляйте его. Убедитесь, что он смонтирован в `/var/data`.

## 5. Настроить Mini App
После получения фактического URL API измените `webapp/config.js`:
- `SYNCVIEW_SERVER_URL` = публичный URL API.
- `SYNCVIEW_BOT_USERNAME` = username бота без `@`.

## 6. Netlify
В Netlify подключите тот же GitHub-репозиторий:
- Base directory: пусто (корень репозитория).
- Build command: пусто.
- Publish directory: `webapp`.

Или используйте `netlify.toml` из проекта. После публикации внесите Netlify URL в API `CORS_ORIGINS` и Worker `WEBAPP_URL`.

## 7. Проверка
1. Откройте `https://ВАШ-API.onrender.com/health` — должен вернуться успешный ответ.
2. Проверьте логи API: успешное подключение к PostgreSQL и применение миграций.
3. Проверьте логи Worker: бот запустился без ошибки токена и видит `SERVER_URL`.
4. Откройте Mini App из Telegram.
5. Сначала протестируйте создание комнаты и вход вторым тестовым аккаунтом. Реальные платежи проверяйте только после проверки тестовых сценариев.

Эта инструкция не выполняет деплой автоматически. Реальные адреса API/Netlify и доступность платформенных плееров проверяются после публикации.
