"""Telegram Mini App authentication. Never trusts initDataUnsafe or browser IDs."""
import hashlib, hmac, json, os, time
from urllib.parse import parse_qsl
from dotenv import load_dotenv
load_dotenv()

from fastapi import Header, HTTPException, WebSocket
from .db import SessionLocal, User

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
MAX_AGE = int(os.getenv("TELEGRAM_AUTH_MAX_AGE", "86400"))

def verify_init_data(raw: str):
    if not BOT_TOKEN or not isinstance(raw, str) or not raw or len(raw) > 8192:
        return None
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True)
        fields = dict(pairs)
        if len(fields) != len(pairs):
            return None
        received = fields.pop("hash", "")
        if len(received) != 64:
            return None
        check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
        expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, received):
            return None
        auth_date = int(fields.get("auth_date", "0"))
        now = int(time.time())
        if auth_date <= 0 or auth_date > now + 60 or now - auth_date > MAX_AGE:
            return None
        user = json.loads(fields.get("user", "{}"))
        uid = int(user.get("id", 0))
        if uid <= 0:
            return None
        return {"id": uid, "first_name": str(user.get("first_name", ""))[:100],
                "last_name": str(user.get("last_name", ""))[:100],
                "username": str(user.get("username", ""))[:64] or None,
                "photo_url": str(user.get("photo_url", ""))[:2048] or None}
    except (ValueError, TypeError, KeyError, json.JSONDecodeError):
        return None


def upsert_user(identity):
    with SessionLocal() as db:
        user = db.get(User, identity["id"])
        if user is None:
            user = User(id=identity["id"], referral_code=hashlib.sha256(str(identity["id"]).encode()).hexdigest()[:12])
            db.add(user)
        user.first_name = identity["first_name"]
        user.last_name = identity["last_name"]
        user.username = identity["username"]
        user.photo_url = identity["photo_url"]
        db.commit()
        return {"id": user.id, "first_name": user.first_name, "last_name": user.last_name,
                "username": user.username, "photo_url": user.photo_url, "display_name": user.display_name, "referral_code": user.referral_code}

async def current_user(x_telegram_init_data: str = Header(default="")):
    identity = verify_init_data(x_telegram_init_data)
    if not identity:
        raise HTTPException(401, "Telegram authentication required")
    return upsert_user(identity)

async def websocket_user(websocket: WebSocket):
    raw = websocket.query_params.get("initData", "")
    identity = verify_init_data(raw)
    if not identity:
        return None
    return upsert_user(identity)
