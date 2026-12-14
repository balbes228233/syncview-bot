"""SyncView HTTP + WebSocket API."""
import asyncio, hashlib, json, logging, os, re, secrets, time, uuid
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
import httpx
from typing import Optional
from fastapi import FastAPI, Depends, HTTPException, WebSocket, WebSocketDisconnect, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from sqlalchemy import select, func, desc, or_
from sqlalchemy.exc import IntegrityError
from .db import (init_db, SessionLocal, User, Room, RoomMember, RoomPermission,
                 VideoState, RoomMessage, GlobalMessage, Subscription, Payment, Referral, Admin,
                 GlobalSetting, AdminLog, Invitation, UserSetting, utcnow)
from .auth import current_user, websocket_user

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("syncview.api")
app = FastAPI(title="SyncView API", version="1.0.0")
origins = [x.strip() for x in os.getenv("CORS_ORIGINS", "*").split(",") if x.strip()]
app.add_middleware(CORSMiddleware, allow_origins=origins, allow_credentials=False,
                   allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"], allow_headers=["*"])
_rate_hits = defaultdict(deque)
@app.middleware("http")
async def request_rate_limit(request, call_next):
    if request.url.path == "/health" or request.method == "OPTIONS":
        return await call_next(request)
    ip = request.client.host if request.client else "unknown"
    now = time.monotonic(); hits = _rate_hits[ip]
    while hits and now - hits[0] > 60: hits.popleft()
    if len(hits) >= 120:
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail":"Rate limit exceeded"}, status_code=429)
    hits.append(now)
    return await call_next(request)
ADMIN_ID = int(os.getenv("ADMIN_ID", "8642254406"))
PLANS = {"7d": (15, 7), "30d": (50, 30), "lifetime": (65, None)}
connections: dict[str, set[WebSocket]] = {}
connection_names: dict[str, dict[WebSocket, str]] = {}
global_chat_connections: set[WebSocket] = set()

_notifier_task = None

@app.on_event("startup")
async def startup():
    global _notifier_task
    init_db()
    _notifier_task = asyncio.create_task(subscription_notifier())
    log.info("[INFO] SERVER_STARTED")
    log.info("[OK] DATABASE_CONNECTED")

@app.on_event("shutdown")
async def shutdown():
    if _notifier_task:
        _notifier_task.cancel()
        try: await _notifier_task
        except asyncio.CancelledError: pass

async def send_bot_message(user_id: int, text: str):
    token=os.getenv("BOT_TOKEN","").strip()
    if not token: return False
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response=await client.post(f"https://api.telegram.org/bot{token}/sendMessage",json={"chat_id":user_id,"text":text})
            return response.status_code==200 and response.json().get("ok",False)
    except Exception:
        log.exception("[ERROR] TELEGRAM_NOTIFICATION_FAILED user=%s",user_id)
        return False

async def subscription_notifier():
    while True:
        try:
            now=utcnow(); warning_end=now+timedelta(hours=24)
            with SessionLocal() as db:
                warnings=db.scalars(select(Subscription).where(Subscription.active==True,Subscription.ends_at!=None,
                    Subscription.ends_at>now,Subscription.ends_at<=warning_end,Subscription.expiry_notice_sent==False)).all()
                expired=db.scalars(select(Subscription).where(Subscription.active==True,Subscription.ends_at!=None,
                    Subscription.ends_at<=now,Subscription.expired_notice_sent==False)).all()
                notice=[(x.user_id,x.ends_at,"warning",x) for x in warnings]+[(x.user_id,x.ends_at,"expired",x) for x in expired]
                for uid,end_at,kind,row in notice:
                    if kind=="warning":
                        ok=await send_bot_message(uid,"⭐ Ваша подписка SyncView закончится в течение 24 часов.")
                        if ok: row.expiry_notice_sent=True
                    else:
                        ok=await send_bot_message(uid,"⌛ Срок подписки SyncView истёк. Вы можете продлить её в Mini App.")
                        if ok:
                            row.active=False; row.expired_notice_sent=True
                db.commit()
        except asyncio.CancelledError: raise
        except Exception: log.exception("[ERROR] SUBSCRIPTION_NOTIFIER_FAILED")
        await asyncio.sleep(3600)

@app.get("/health")
def health():
    return {"status": "ok", "service": "syncview", "time": utcnow().isoformat()}

class RoomCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    access: str = "code"
    password: Optional[str] = Field(default=None, max_length=128)
    source_url: Optional[str] = Field(default=None, max_length=2048)

class JoinRoom(BaseModel):
    code: str = Field(min_length=4, max_length=32)
    password: Optional[str] = None

class DisplayName(BaseModel):
    display_name: str = Field(min_length=1, max_length=80)

class MessageIn(BaseModel):
    body: str = Field(min_length=1, max_length=2000)

class PermissionIn(BaseModel):
    user_id: int
    can_play_pause: bool = False
    can_seek: bool = False
    can_change_video: bool = False

class VideoIn(BaseModel):
    platform: str = Field(max_length=20)
    video_url: str = Field(max_length=2048)
    position: float = Field(ge=0, le=86400)
    is_playing: bool = False
    action: str = "change_video"

class ThemeIn(BaseModel):
    theme: str

class AdminSubscription(BaseModel):
    user_id: int
    plan: str

class InvoiceIn(BaseModel):
    plan: str


def password_hash(password: str):
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return salt.hex() + "$" + digest.hex()

def password_ok(password, encoded):
    try:
        salt_hex, digest_hex = encoded.split("$", 1)
        digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1)
        return secrets.compare_digest(digest.hex(), digest_hex)
    except Exception:
        return False

def room_json(db, room, uid):
    count = db.scalar(select(func.count()).select_from(RoomMember).where(RoomMember.room_id == room.id)) or 0
    my_membership=db.get(RoomMember,(room.id,uid))
    return {"id": room.id, "code": room.code, "name": room.name, "owner_id": room.owner_id,
            "access": room.access, "status": room.status, "source_url": room.source_url,
            "participants": count, "created_at": room.created_at.isoformat(),
            "last_visited_at": my_membership.last_seen_at.isoformat() if my_membership and my_membership.last_seen_at else None,
            "is_owner": room.owner_id == uid}

def member(db, room_id, uid):
    return db.get(RoomMember, (room_id, uid)) is not None

def is_owner(room, uid):
    return room is not None and room.owner_id == uid

def can(db, room, uid, permission):
    if is_owner(room, uid): return True
    p = db.get(RoomPermission, (room.id, uid))
    return bool(p and getattr(p, permission, False))

def require_room(db, room_id, uid):
    room = db.get(Room, room_id)
    if room is None: raise HTTPException(404, "Room not found")
    if room.status == "closed": raise HTTPException(410, "Room is closed")
    if not member(db, room_id, uid): raise HTTPException(403, "Room membership required")
    return room

def log_admin(db, actor, action, target="", details=""):
    db.add(AdminLog(admin_id=actor, action=action, target_id=str(target), details=details[:1000]))

@app.get("/api/me")
def me(user=Depends(current_user)):
    with SessionLocal() as db:
        sub = db.scalar(select(Subscription).where(Subscription.user_id == user["id"], Subscription.active == True, or_(Subscription.ends_at == None, Subscription.ends_at > utcnow())).order_by(desc(Subscription.id)))
        referral_count = db.scalar(select(func.count()).select_from(Referral).where(Referral.referrer_id == user["id"])) or 0
        referral_purchases = db.scalar(select(func.count()).select_from(Referral).where(Referral.referrer_id == user["id"], Referral.first_purchase_at != None)) or 0
        rooms_count = db.scalar(select(func.count()).select_from(RoomMember).where(RoomMember.user_id == user["id"])) or 0
        admin=db.get(Admin,user["id"])
        return {**user, "admin_role": admin.role if admin else ("owner" if user["id"]==ADMIN_ID else None),
                "subscription": ({"plan": sub.plan, "ends_at": sub.ends_at.isoformat() if sub.ends_at else None} if sub else None),
                "rooms_count": rooms_count, "referrals": referral_count, "referral_purchases": referral_purchases,
                "referral_code": user.get("referral_code") or hashlib.sha256(str(user["id"]).encode()).hexdigest()[:12]}

@app.patch("/api/me")
def update_me(body: DisplayName, user=Depends(current_user)):
    with SessionLocal() as db:
        row = db.get(User, user["id"]); row.display_name = body.display_name.strip(); db.commit()
        return {"ok": True, "display_name": row.display_name}

@app.get("/api/me/payments")
def my_payments(user=Depends(current_user)):
    with SessionLocal() as db:
        rows=db.scalars(select(Payment).where(Payment.user_id==user["id"]).order_by(desc(Payment.created_at)).limit(50)).all()
        return {"payments":[{"plan":x.plan,"amount":x.amount,"currency":x.currency,"created_at":x.created_at.isoformat()} for x in rows]}

@app.get("/api/chat/messages")
def global_chat_history(before: Optional[str] = None, limit: int = Query(50, ge=1, le=100), user=Depends(current_user)):
    """Persistent service-wide chat, separate from room conversations."""
    with SessionLocal() as db:
        q = select(GlobalMessage).where(GlobalMessage.id != "")
        if before:
            try:
                q = q.where(GlobalMessage.created_at < datetime.fromisoformat(before))
            except ValueError:
                raise HTTPException(400, "Invalid cursor")
        rows = db.scalars(q.order_by(desc(GlobalMessage.created_at)).limit(limit)).all()
        items = []
        for row in reversed(rows):
            author = db.get(User, row.user_id)
            items.append({"id": row.id, "user_id": row.user_id,
                          "author": (author.display_name or author.first_name or "Пользователь") if author else "Пользователь",
                          "username": author.username if author else None,
                          "photo_url": author.photo_url if author else None,
                          "body": row.body, "created_at": row.created_at.isoformat()})
        return {"messages": items}


@app.post("/api/chat/messages")
async def global_chat_send(body: MessageIn, user=Depends(current_user)):
    clean = body.body.strip()
    if not clean:
        raise HTTPException(400, "Message cannot be empty")
    with SessionLocal() as db:
        row = GlobalMessage(id=str(uuid.uuid4()), user_id=user["id"], body=clean)
        db.add(row); db.commit()
        result = {"id": row.id, "user_id": row.user_id,
                  "author": user.get("display_name") or user.get("first_name") or "Пользователь",
                  "username": user.get("username"), "photo_url": user.get("photo_url"),
                  "body": row.body, "created_at": row.created_at.isoformat()}
    await publish_global({"type": "chat_message", "message": result})
    log.info("[CHAT] GLOBAL_MESSAGE user=%s", user["id"])
    return result

@app.get("/api/rooms")
def list_rooms(user=Depends(current_user)):
    with SessionLocal() as db:
        rows = db.scalars(select(Room).join(RoomMember, RoomMember.room_id == Room.id).where(RoomMember.user_id == user["id"]).order_by(desc(Room.created_at))).all()
        return {"rooms": [room_json(db, r, user["id"]) for r in rows]}

@app.post("/api/rooms/list-bot")
def list_rooms_bot(payload: dict):
    secret=os.getenv("PAYMENT_WEBHOOK_SECRET","")
    if not secret or not secrets.compare_digest(str(payload.get("secret", "")), secret): raise HTTPException(403,"Forbidden")
    uid=int(payload.get("user_id",0))
    if uid<=0: raise HTTPException(400,"Invalid user")
    with SessionLocal() as db:
        rows=db.scalars(select(Room).join(RoomMember,RoomMember.room_id==Room.id).where(RoomMember.user_id==uid).order_by(desc(Room.created_at)).limit(100)).all()
        result=[]
        for room in rows:
            state=db.get(VideoState,room.id)
            result.append({**room_json(db,room,uid),"video":{"url":state.video_url,"platform":state.platform,"position":state.position} if state else None})
        return {"rooms":result}

@app.post("/api/rooms/detail-bot")
def room_detail_bot(payload: dict):
    secret=os.getenv("PAYMENT_WEBHOOK_SECRET","")
    if not secret or not secrets.compare_digest(str(payload.get("secret", "")), secret): raise HTTPException(403,"Forbidden")
    uid=int(payload.get("user_id",0)); rid=str(payload.get("room_id",""))
    if uid<=0 or not rid: raise HTTPException(400,"Invalid request")
    with SessionLocal() as db:
        room=db.get(Room,rid)
        if not room or not member(db,rid,uid): raise HTTPException(403,"Room membership required")
        state=db.get(VideoState,rid)
        members=db.scalars(select(RoomMember).where(RoomMember.room_id==rid)).all()
        users=[db.get(User,m.user_id) for m in members]
        return {**room_json(db,room,uid),"video":{"url":state.video_url,"platform":state.platform,"position":state.position} if state else None,
                "participants_list":[{"id":u.id,"name":u.display_name or u.first_name or "Пользователь","username":u.username} for u in users if u]}

@app.post("/api/rooms/create-bot")
def create_room_bot(payload: dict):
    """Idempotently mirror a bot-created room into the canonical PostgreSQL store."""
    secret=os.getenv("PAYMENT_WEBHOOK_SECRET","")
    if not secret or not secrets.compare_digest(str(payload.get("secret", "")), secret):
        raise HTTPException(403,"Forbidden")
    uid=int(payload.get("user_id",0)); code=str(payload.get("room_key", "")).removeprefix("room_").upper()[:16]
    if uid<=0 or len(code)<6: raise HTTPException(400,"Invalid room data")
    with SessionLocal() as db:
        u=db.get(User,uid)
        if not u:
            u=User(id=uid,first_name=str(payload.get("first_name",""))[:100],last_name=str(payload.get("last_name",""))[:100],username=payload.get("username"),referral_code=hashlib.sha256(str(uid).encode()).hexdigest()[:12]);db.add(u);db.flush()
        room=db.scalar(select(Room).where(Room.code==code))
        if room:
            if room.owner_id != uid:
                raise HTTPException(409,"Room code already belongs to another owner")
            if room.status == "closed": raise HTTPException(410,"Room is closed")
            membership=db.get(RoomMember,(room.id,uid))
            if not membership: db.add(RoomMember(room_id=room.id,user_id=uid))
            db.commit()
            return {"id":room.id,"code":room.code,"created":False}
        rid=str(uuid.uuid4())
        room=Room(id=rid,code=code,owner_id=uid,name=str(payload.get("name") or "Комната SyncView")[:100],access="code",status="active",source_url=str(payload.get("source_url") or "")[:2048] or None)
        db.add(room);db.add(RoomMember(room_id=rid,user_id=uid));db.add(VideoState(room_id=rid,platform=str(payload.get("platform") or "none"),video_url=payload.get("source_url"),position=max(0,float(payload.get("position") or 0))))
        db.commit()
        log.info("[ROOM] ROOM_CREATED_FROM_BOT id=%s owner=%s",rid,uid)
        return {"id":rid,"code":code,"created":True}

@app.post("/api/rooms/close-bot")
async def close_room_bot(payload: dict):
    secret=os.getenv("PAYMENT_WEBHOOK_SECRET","")
    if not secret or payload.get("secret") != secret: raise HTTPException(403,"Forbidden")
    code=str(payload.get("room_key","")).removeprefix("room_").upper()[:16]
    uid=int(payload.get("user_id",0))
    if uid<=0: raise HTTPException(400,"Invalid owner")
    with SessionLocal() as db:
        room=db.scalar(select(Room).where(Room.code==code))
        if not room: raise HTTPException(404,"Room not found")
        if room.owner_id != uid: raise HTTPException(403,"Only the room owner can close it")
        if room.status == "closed": return {"ok":True,"already_closed":True}
        room.status="closed";room.closed_at=utcnow();rid=room.id;name=room.name
        member_ids=db.scalars(select(RoomMember.user_id).where(RoomMember.room_id==rid)).all();db.commit()
    await publish(rid,{"type":"room_closed"})
    await close_room_connections(rid)
    for member_id in member_ids: await send_bot_message(member_id, f"Комната «{name}» закрыта владельцем.")
    return {"ok":True}

@app.post("/api/rooms/join-bot")
async def join_room_bot(payload: dict):
    secret=os.getenv("PAYMENT_WEBHOOK_SECRET","")
    if not secret or not secrets.compare_digest(str(payload.get("secret", "")),secret): raise HTTPException(403,"Forbidden")
    uid=int(payload.get("user_id",0)); code=str(payload.get("code", "")).removeprefix("room_").upper()[:16]
    if uid<=0 or not code: raise HTTPException(400,"Invalid room data")
    with SessionLocal() as db:
        u=db.get(User,uid)
        if not u: u=User(id=uid,first_name=str(payload.get("first_name",""))[:100],username=payload.get("username"),referral_code=hashlib.sha256(str(uid).encode()).hexdigest()[:12]);db.add(u);db.flush()
        room=db.scalar(select(Room).where(Room.code==code))
        if not room or room.status=="closed": raise HTTPException(404,"Room not found")
        if room.access != "code": raise HTTPException(403,"This room requires its private invitation or password")
        existing=db.get(RoomMember,(room.id,uid))
        if not existing:
            db.add(RoomMember(room_id=room.id,user_id=uid));db.commit()
            await publish(room.id,{"type":"member_joined","user":{"id":uid,"name":u.display_name or u.first_name or "Пользователь"}})
            log.info("[ROOM] MEMBER_JOINED_VIA_BOT room=%s user=%s",room.id,uid)
        else:
            existing.last_seen_at=utcnow();db.commit()
        return {"id":room.id,"code":room.code}

@app.post("/api/rooms")
def create_room(body: RoomCreate, user=Depends(current_user)):
    if body.access not in {"code", "private", "password"}: raise HTTPException(400, "Invalid access mode")
    if body.access == "password" and not body.password: raise HTTPException(400, "Password required")
    rid = str(uuid.uuid4()); code = secrets.token_urlsafe(6).replace("-", "").replace("_", "").upper()[:8]
    with SessionLocal() as db:
        while db.scalar(select(Room).where(Room.code == code)):
            code = secrets.token_urlsafe(6).replace("-", "").replace("_", "").upper()[:8]
        room = Room(id=rid, code=code, owner_id=user["id"], name=body.name.strip(), access=body.access,
                    password_hash=password_hash(body.password) if body.password else None,
                    source_url=body.source_url, status="active")
        db.add(room); db.add(RoomMember(room_id=rid, user_id=user["id"])); db.add(VideoState(room_id=rid))
        db.commit(); log.info("[ROOM] ROOM_CREATED id=%s owner=%s", rid, user["id"])
        return room_json(db, room, user["id"])

@app.post("/api/rooms/join")
async def join_room(body: JoinRoom, user=Depends(current_user)):
    with SessionLocal() as db:
        room = db.scalar(select(Room).where(Room.code == body.code.upper()))
        if not room or room.status == "closed": raise HTTPException(404, "Room not found or closed")
        if room.access == "private": raise HTTPException(403, "This room requires an invitation")
        if room.access == "password" and (not body.password or not password_ok(body.password, room.password_hash or "")):
            raise HTTPException(403, "Incorrect room password")
        membership=db.get(RoomMember,(room.id,user["id"]))
        if not membership: db.add(RoomMember(room_id=room.id, user_id=user["id"]))
        else: membership.last_seen_at=utcnow()
        db.commit(); log.info("[ROOM] MEMBER_JOINED room=%s user=%s", room.id, user["id"])
        result=room_json(db, room, user["id"]); owner_id=room.owner_id
    await publish(room.id,{"type":"member_joined","user":{"id":user["id"],"name":user.get("display_name") or user.get("first_name") or "Пользователь"}})
    if owner_id != user["id"]: await send_bot_message(owner_id, f"👋 {user.get('display_name') or user.get('first_name')} вошёл в комнату «{result['name']}».")
    return result

@app.get("/api/rooms/{room_id}")
def room_detail(room_id: str, user=Depends(current_user)):
    with SessionLocal() as db:
        room = require_room(db, room_id, user["id"])
        participants = db.scalars(select(RoomMember).where(RoomMember.room_id == room_id).order_by(RoomMember.joined_at)).all()
        users = [db.get(User, x.user_id) for x in participants]
        state = db.get(VideoState, room_id)
        online_ids={int(getattr(ws,"_syncview_user_id",0)) for ws in connections.get(room_id,set())}
        participant_rows=[{"id": x.id, "name": x.display_name or x.first_name or "Пользователь", "username": x.username,
                           "online": x.id in online_ids, "is_owner": x.id == room.owner_id} for x in users if x]
        return {**room_json(db, room, user["id"]), "participants_list": participant_rows,
                "online_count": sum(1 for x in participant_rows if x["online"]),
                "video": {"platform": state.platform, "url": state.video_url, "position": state.position, "is_playing": state.is_playing, "version": state.version} if state else None}

@app.post("/api/rooms/{room_id}/close")
async def close_room(room_id: str, user=Depends(current_user)):
    with SessionLocal() as db:
        room = db.get(Room, room_id)
        if not room: raise HTTPException(404, "Room not found")
        if not is_owner(room, user["id"]): raise HTTPException(403, "Only owner can close room")
        room.status = "closed"; room.closed_at = utcnow()
        member_ids=db.scalars(select(RoomMember.user_id).where(RoomMember.room_id==room_id)).all()
        db.commit()
    await publish(room_id, {"type": "room_closed"})
    await close_room_connections(room_id)
    for member_id in member_ids:
        if member_id != user["id"]: await send_bot_message(member_id, f"Комната «{room.name}» закрыта владельцем.")
    log.info("[ROOM] ROOM_CLOSED id=%s", room_id)
    return {"ok": True}

@app.post("/api/rooms/{room_id}/permissions")
async def set_permissions(room_id: str, body: PermissionIn, user=Depends(current_user)):
    with SessionLocal() as db:
        room = db.get(Room, room_id)
        if not room or room.status == "closed": raise HTTPException(404, "Room not found")
        if not is_owner(room, user["id"]): raise HTTPException(403, "Owner only")
        if not member(db, room_id, body.user_id): raise HTTPException(404, "Participant not found")
        p = db.get(RoomPermission, (room_id, body.user_id)) or RoomPermission(room_id=room_id, user_id=body.user_id)
        p.can_play_pause = body.can_play_pause; p.can_seek = body.can_seek; p.can_change_video = body.can_change_video
        db.add(p); db.commit()
    granted = body.can_play_pause or body.can_seek or body.can_change_video
    await send_bot_message(body.user_id, "Вам выданы права управления видео в комнате." if granted else "Ваши права управления видео отозваны.")
    return {"ok": True}

@app.get("/api/rooms/{room_id}/messages")
def get_messages(room_id: str, before: Optional[str] = None, limit: int = Query(50, ge=1, le=100), user=Depends(current_user)):
    with SessionLocal() as db:
        require_room(db, room_id, user["id"])
        q = select(RoomMessage).where(RoomMessage.room_id == room_id)
        if before:
            try: q = q.where(RoomMessage.created_at < datetime.fromisoformat(before))
            except ValueError: raise HTTPException(400, "Invalid cursor")
        rows = db.scalars(q.order_by(desc(RoomMessage.created_at)).limit(limit)).all()
        return {"messages": [{"id": m.id, "user_id": m.user_id, "body": m.body, "created_at": m.created_at.isoformat()} for m in reversed(rows)]}

@app.post("/api/rooms/{room_id}/messages")
async def send_message(room_id: str, body: MessageIn, user=Depends(current_user)):
    with SessionLocal() as db:
        require_room(db, room_id, user["id"])
        msg = RoomMessage(id=str(uuid.uuid4()), room_id=room_id, user_id=user["id"], body=body.body.strip())
        db.add(msg); db.commit()
        result = {"id": msg.id, "user_id": msg.user_id, "body": msg.body, "created_at": msg.created_at.isoformat()}
    await publish(room_id, {"type": "chat_message", "message": result})
    return result

@app.post("/api/rooms/{room_id}/video")
async def update_video(room_id: str, body: VideoIn, user=Depends(current_user)):
    if body.platform not in {"youtube", "vk", "rutube", "direct"}: raise HTTPException(400, "Unsupported platform")
    with SessionLocal() as db:
        room = require_room(db, room_id, user["id"])
        permission = {"play": "can_play_pause", "pause": "can_play_pause", "seek": "can_seek", "change_video": "can_change_video"}.get(body.action)
        if not permission or not can(db, room, user["id"], permission): raise HTTPException(403, "Permission denied")
        state = db.get(VideoState, room_id)
        state.platform = body.platform; state.video_url = body.video_url; state.position = body.position
        state.is_playing = body.is_playing; state.version += 1; state.updated_at = utcnow(); db.commit()
        payload = {"platform": state.platform, "url": state.video_url, "position": state.position,
                   "is_playing": state.is_playing, "version": state.version, "updated_at": state.updated_at.isoformat()}
    await publish(room_id, {"type": "video_state", "state": payload})
    log.info("[SYNC] VIDEO_%s room=%s", body.action.upper(), room_id)
    return payload

@app.post("/api/settings/theme")
def set_user_theme(body: ThemeIn, user=Depends(current_user)):
    if body.theme not in {"winter", "spring", "summer", "autumn"}: raise HTTPException(400,"Invalid theme")
    with SessionLocal() as db:
        setting=db.get(UserSetting,user["id"]) or UserSetting(user_id=user["id"])
        setting.theme=body.theme;db.add(setting);db.commit()
        global_theme=db.get(GlobalSetting,"theme")
        return {"ok":True,"theme":global_theme.value if global_theme else body.theme}

@app.get("/api/settings")
def settings(user=Depends(current_user)):
    with SessionLocal() as db:
        theme = db.get(GlobalSetting, "theme")
        personal = db.get(UserSetting, user["id"])
        return {"global_theme": theme.value if theme else "winter", "theme": personal.theme if personal else "winter"}

@app.get("/api/subscriptions/plans")
def plans():
    return {"plans": [{"id": ("forever" if k == "lifetime" else k), "stars": v[0], "days": v[1]} for k, v in PLANS.items()]}

@app.post("/api/subscriptions/invoice")
def invoice(body: InvoiceIn, user=Depends(current_user)):
    plan = "lifetime" if body.plan == "forever" else body.plan
    if plan not in PLANS: raise HTTPException(400, "Unknown plan")
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token: raise HTTPException(503, "Payments are not configured")
    import urllib.request
    amount, days = PLANS[plan]
    payload = json.dumps({"title": f"SyncView — {body.plan}", "description": "Подписка SyncView",
                          "payload": f"syncview:{plan}:{user['id']}",
                          "provider_token": "", "currency": "XTR", "prices": [{"label": "SyncView", "amount": amount}]}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/createInvoiceLink", data=payload, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=12) as response: result = json.loads(response.read())
    except Exception: log.exception("Telegram invoice creation failed"); raise HTTPException(502, "Telegram payment service unavailable")
    if not result.get("ok"): raise HTTPException(502, "Could not create invoice")
    return {"url": result["result"]}

@app.get("/api/admin/overview")
def admin_overview(user=Depends(current_user)):
    with SessionLocal() as db:
        a = db.get(Admin, user["id"])
        if user["id"] != ADMIN_ID and not a: raise HTTPException(403, "Admin only")
        return {"users": db.scalar(select(func.count()).select_from(User)) or 0,
                "rooms": db.scalar(select(func.count()).select_from(Room).where(Room.status != "closed")) or 0,
                "payments": db.scalar(select(func.count()).select_from(Payment)) or 0,
                "subscriptions": db.scalar(select(func.count()).select_from(Subscription).where(Subscription.active == True)) or 0}

@app.get("/api/admin/users")
def admin_users(q: str = "", user=Depends(current_user)):
    with SessionLocal() as db:
        if user["id"] != ADMIN_ID and not db.get(Admin, user["id"]): raise HTTPException(403, "Admin only")
        stmt = select(User)
        if q.isdigit(): stmt = stmt.where(User.id == int(q))
        elif q: stmt = stmt.where(User.username.ilike(f"%{q[:64]}%"))
        return {"users": [{"id": x.id, "username": x.username, "name": x.display_name or x.first_name} for x in db.scalars(stmt.limit(50)).all()]}

@app.post("/api/admin/subscriptions")
async def admin_subscription(body: AdminSubscription, user=Depends(current_user)):
    with SessionLocal() as db:
        admin = db.get(Admin, user["id"])
        if user["id"] != ADMIN_ID and not admin: raise HTTPException(403, "Admin only")
        if body.plan not in PLANS: raise HTTPException(400, "Unknown plan")
        target = db.get(User, body.user_id)
        if not target: raise HTTPException(404, "User not found")
        amount, days = PLANS[body.plan]
        existing=db.scalars(select(Subscription).where(Subscription.user_id==body.user_id,Subscription.active==True,or_(Subscription.ends_at==None,Subscription.ends_at>utcnow())).order_by(desc(Subscription.id))).all()
        has_lifetime=any(x.ends_at is None for x in existing)
        if not (has_lifetime and body.plan != "lifetime"):
            end_at=None if body.plan=="lifetime" else max([utcnow()]+[x.ends_at for x in existing if x.ends_at is not None])+timedelta(days=days)
            for old in existing: old.active=False
            db.add(Subscription(user_id=body.user_id, plan=body.plan, ends_at=end_at, active=True))
        log_admin(db, user["id"], "SUBSCRIPTION_GRANTED", body.user_id, body.plan); db.commit()
    await send_bot_message(body.user_id, f"⭐ Администратор SyncView выдал вам подписку: {body.plan}.")
    return {"ok": True}

@app.post("/api/admin/theme")
def set_theme(body: ThemeIn, user=Depends(current_user)):
    if body.theme not in {"winter", "spring", "summer", "autumn"}: raise HTTPException(400, "Invalid theme")
    with SessionLocal() as db:
        if user["id"] != ADMIN_ID: raise HTTPException(403, "Owner only")
        setting = db.get(GlobalSetting, "theme") or GlobalSetting(key="theme", value=body.theme)
        setting.value = body.theme; setting.updated_at = utcnow(); db.add(setting)
        log_admin(db, user["id"], "GLOBAL_THEME_CHANGED", "theme", body.theme); db.commit()
    return {"ok": True, "theme": body.theme}

@app.post("/api/referrals/attach")
def attach_referral(code: str = Query(min_length=6, max_length=16), user=Depends(current_user)):
    with SessionLocal() as db:
        if db.scalar(select(Referral).where(Referral.referred_id == user["id"])): return {"ok": True, "already_registered": True}
        referrer = db.scalar(select(User).where(User.referral_code == code))
        if not referrer or referrer.id == user["id"]: raise HTTPException(400, "Invalid referral code")
        db.add(Referral(referrer_id=referrer.id, referred_id=user["id"], code=code)); db.commit()
        return {"ok": True}

@app.get("/api/rooms/{room_id}/chat")
def room_chat_page(room_id: str, user=Depends(current_user)):
    with SessionLocal() as db:
        require_room(db, room_id, user["id"])
        rows = db.scalars(select(RoomMessage).where(RoomMessage.room_id == room_id).order_by(desc(RoomMessage.created_at)).limit(100)).all()
        out=[]
        for m in reversed(rows):
            author=db.get(User,m.user_id) if m.user_id else None
            out.append({"id":m.id,"body":m.body,"user_id":m.user_id,"author":(author.display_name or author.first_name) if author else "Система","created_at":m.created_at.isoformat()})
        return {"messages":out}

@app.get("/api/admin/admins")
def admin_list(user=Depends(current_user)):
    with SessionLocal() as db:
        if user["id"] != ADMIN_ID and not db.get(Admin,user["id"]): raise HTTPException(403,"Admin only")
        rows=db.scalars(select(Admin).order_by(Admin.created_at)).all()
        return {"admins":[{"user_id":x.user_id,"role":x.role,"created_at":x.created_at.isoformat()} for x in rows]}

@app.get("/api/admin/logs")
def admin_logs(user=Depends(current_user)):
    with SessionLocal() as db:
        if user["id"] != ADMIN_ID: raise HTTPException(403,"Owner only")
        rows=db.scalars(select(AdminLog).order_by(desc(AdminLog.created_at)).limit(100)).all()
        return {"logs":[{"admin_id":x.admin_id,"action":x.action,"target_id":x.target_id,"details":x.details,"created_at":x.created_at.isoformat()} for x in rows]}

@app.post("/api/admin/admins/{target_id}")
def add_admin(target_id: int, user=Depends(current_user)):
    with SessionLocal() as db:
        if user["id"] != ADMIN_ID: raise HTTPException(403,"Owner only")
        if not db.get(User,target_id): raise HTTPException(404,"User not found")
        db.merge(Admin(user_id=target_id,role="support")); log_admin(db,user["id"],"ADMIN_ADDED",target_id); db.commit()
        return {"ok":True}

@app.delete("/api/admin/admins/{target_id}")
def remove_admin(target_id: int, user=Depends(current_user)):
    with SessionLocal() as db:
        if user["id"] != ADMIN_ID or target_id == ADMIN_ID: raise HTTPException(403,"Owner only; primary owner is protected")
        admin=db.get(Admin,target_id)
        if admin: db.delete(admin); log_admin(db,user["id"],"ADMIN_REMOVED",target_id); db.commit()
        return {"ok":True}

@app.delete("/api/admin/subscriptions/{target_id}")
async def revoke_subscription(target_id: int, user=Depends(current_user)):
    with SessionLocal() as db:
        admin=db.get(Admin,user["id"])
        if user["id"] != ADMIN_ID and (not admin or admin.role not in {"support","owner"}): raise HTTPException(403,"Admin only")
        rows=db.scalars(select(Subscription).where(Subscription.user_id==target_id,Subscription.active==True,or_(Subscription.ends_at==None,Subscription.ends_at>utcnow()))).all()
        if not rows: return {"ok":False,"message":"У этого пользователя не было доступа"}
        for row in rows: row.active=False
        log_admin(db,user["id"],"SUBSCRIPTION_REVOKED",target_id); db.commit()
    await send_bot_message(target_id, "Доступ к подписке SyncView был отозван администратором.")
    return {"ok":True}

@app.get("/api/video-search")
async def video_search(q: str = Query(min_length=1,max_length=120), sources: str = "youtube,vk,rutube"):
    allowed=[x for x in sources.split(",") if x in {"youtube","vk","rutube"}]
    try:
        from server import _video_search
        import asyncio
        results=await asyncio.to_thread(_video_search,q,allowed)
        return {"results":results}
    except Exception:
        log.exception("video search failed")
        raise HTTPException(502,"Video search is temporarily unavailable")

@app.websocket("/ws/rooms/{room_id}")
async def room_socket(ws: WebSocket, room_id: str):
    user = await websocket_user(ws)
    if not user:
        await ws.close(code=4401); return
    with SessionLocal() as db:
        room = db.get(Room, room_id)
        if not room or room.status == "closed" or not member(db, room_id, user["id"]):
            await ws.close(code=4403); return
        state = db.get(VideoState, room_id)
        initial = {"type": "init", "state": {"platform": state.platform, "url": state.video_url,
                    "position": state.position, "is_playing": state.is_playing, "version": state.version} if state else None}
    await ws.accept(); connections.setdefault(room_id, set()).add(ws)
    ws._syncview_user_id=user["id"]
    display=user.get("display_name") or user.get("first_name") or "Пользователь"
    connection_names.setdefault(room_id,{})[ws]=display
    await ws.send_json(initial)
    await publish(room_id,{"type":"participant_presence","participants":len(connections[room_id]),
                           "names":list(connection_names.get(room_id,{}).values())},exclude=ws)
    try:
        while True:
            data = await ws.receive_json()
            if data.get("type") == "ping": await ws.send_json({"type": "pong"})
            # State-changing operations go through authenticated HTTP endpoints,
            # so WebSocket clients cannot bypass the permission layer.
    except WebSocketDisconnect:
        pass
    finally:
        connections.get(room_id, set()).discard(ws)
        connection_names.get(room_id,{}).pop(ws,None)
        await publish(room_id,{"type":"participant_presence","participants":len(connections.get(room_id,set())),
                               "names":list(connection_names.get(room_id,{}).values())})

async def close_room_connections(room_id):
    clients=list(connections.get(room_id,set()))
    for ws in clients:
        try: await ws.close(code=1000)
        except Exception: pass
    connections.pop(room_id,None)
    connection_names.pop(room_id,None)


async def publish(room_id, payload, exclude=None):
    stale = []
    for ws in list(connections.get(room_id, set())):
        if ws is exclude: continue
        try: await ws.send_json(payload)
        except Exception: stale.append(ws)
    for ws in stale: connections.get(room_id, set()).discard(ws)

@app.get("/api/rooms/{room_id}/invite")
def room_invite(room_id: str, user=Depends(current_user)):
    with SessionLocal() as db:
        room = require_room(db, room_id, user["id"])
        if room.owner_id != user["id"]: raise HTTPException(403, "Owner only")
        token = secrets.token_urlsafe(24)
        db.add(Invitation(room_id=room_id, token_hash=hashlib.sha256(token.encode()).hexdigest(), created_by=user["id"]))
        db.commit()
        bot = os.getenv("BOT_USERNAME", "SyncViewBot")
        return {"url": f"https://t.me/{bot}?start=invite_{token}"}

@app.post("/api/invitations/join-bot")
async def join_invitation_bot(payload: dict):
    secret=os.getenv("PAYMENT_WEBHOOK_SECRET","")
    if not secret or payload.get("secret") != secret: raise HTTPException(403,"Forbidden")
    uid=int(payload.get("user_id",0)); token=str(payload.get("token", ""))
    if uid<=0 or len(token)>128: raise HTTPException(400,"Invalid invitation")
    digest=hashlib.sha256(token.encode()).hexdigest()
    with SessionLocal() as db:
        user=db.get(User,uid)
        if not user: user=User(id=uid,first_name=str(payload.get("first_name",""))[:100],username=payload.get("username"),referral_code=hashlib.sha256(str(uid).encode()).hexdigest()[:12]);db.add(user);db.flush()
        inv=db.scalar(select(Invitation).where(Invitation.token_hash==digest))
        if not inv: raise HTTPException(404,"Invitation not found")
        room=db.get(Room,inv.room_id)
        if not room or room.status=="closed": raise HTTPException(410,"Room closed")
        existing=db.get(RoomMember,(room.id,uid))
        if not existing:
            db.add(RoomMember(room_id=room.id,user_id=uid));db.commit()
            await publish(room.id,{"type":"member_joined","user":{"id":uid,"name":user.display_name or user.first_name or "Пользователь"}})
            log.info("[ROOM] MEMBER_JOINED_BY_INVITE room=%s user=%s",room.id,uid)
        else: existing.last_seen_at=utcnow();db.commit()
        return {"id":room.id,"name":room.name,"code":room.code,"owner_id":room.owner_id}

@app.post("/api/invitations/join")
async def join_invitation(token: str = Query(min_length=8, max_length=128), user=Depends(current_user)):
    digest = hashlib.sha256(token.encode()).hexdigest()
    with SessionLocal() as db:
        inv = db.scalar(select(Invitation).where(Invitation.token_hash == digest))
        if not inv: raise HTTPException(404, "Invitation not found")
        room = db.get(Room, inv.room_id)
        if not room or room.status == "closed": raise HTTPException(410, "Room is closed")
        existing=db.get(RoomMember,(room.id,user["id"]))
        if not existing:
            db.add(RoomMember(room_id=room.id,user_id=user["id"]))
            db.commit()
            await publish(room.id,{"type":"member_joined","user":{"id":user["id"],"name":user.get("display_name") or user.get("first_name") or "Пользователь"}})
        else:
            existing.last_seen_at=utcnow();db.commit()
        return room_json(db, room, user["id"])

@app.get("/api/admin/rooms")
def admin_rooms(user=Depends(current_user)):
    if user["id"] != ADMIN_ID: raise HTTPException(403, "Owner only")
    with SessionLocal() as db:
        rows=db.scalars(select(Room).order_by(desc(Room.created_at)).limit(100)).all()
        return {"rooms":[room_json(db,room,user["id"]) for room in rows]}


@app.post("/api/admin/rooms/{room_id}/close")
async def admin_close_room(room_id: str, user=Depends(current_user)):
    if user["id"] != ADMIN_ID: raise HTTPException(403, "Owner only")
    with SessionLocal() as db:
        room=db.get(Room,room_id)
        if not room: raise HTTPException(404,"Room not found")
        room.status="closed"; room.closed_at=utcnow(); db.commit()
    await publish(room_id,{"type":"room_closed"})
    await close_room_connections(room_id)
    log.info("[ADMIN] ROOM_CLOSED room=%s admin=%s",room_id,user["id"])
    return {"ok":True}


@app.get("/api/admin/payments")
def admin_payments(user=Depends(current_user)):
    with SessionLocal() as db:
        if user["id"] != ADMIN_ID: raise HTTPException(403, "Owner only")
        rows = db.scalars(select(Payment).order_by(desc(Payment.created_at)).limit(100)).all()
        return {"payments": [{"user_id": p.user_id, "plan": p.plan, "amount": p.amount, "currency": p.currency,
                               "created_at": p.created_at.isoformat()} for p in rows]}

@app.post("/api/referrals/attach-bot")
def attach_referral_bot(payload: dict):
    secret=os.getenv("PAYMENT_WEBHOOK_SECRET","")
    if not secret or payload.get("secret") != secret: raise HTTPException(403,"Forbidden")
    uid=int(payload.get("user_id",0)); code=str(payload.get("code",""))
    if uid<=0: raise HTTPException(400,"Invalid user")
    with SessionLocal() as db:
        u=db.get(User,uid)
        if not u:
            u=User(id=uid,first_name=str(payload.get("first_name",""))[:100],last_name=str(payload.get("last_name",""))[:100],username=payload.get("username"),referral_code=hashlib.sha256(str(uid).encode()).hexdigest()[:12]);db.add(u);db.flush()
        if db.scalar(select(Referral).where(Referral.referred_id==uid)): return {"ok":True,"duplicate":True}
        ref=db.scalar(select(User).where(User.referral_code==code))
        if not ref or ref.id==uid: return {"ok":False,"attached":False}
        db.add(Referral(referrer_id=ref.id,referred_id=uid,code=code));db.commit()
        return {"ok":True,"attached":True}

@app.post("/api/payments/telegram/confirm")
def confirm_telegram_payment(payload: dict):
    """Private bot-to-backend callback. Protected by a shared webhook secret."""
    secret = os.getenv("PAYMENT_WEBHOOK_SECRET", "")
    if not secret or payload.get("secret") != secret: raise HTTPException(403, "Forbidden")
    uid = int(payload.get("user_id", 0)); plan = str(payload.get("plan", ""))
    charge = str(payload.get("telegram_charge_id", "")); amount = int(payload.get("amount", 0))
    if plan not in PLANS or not charge or amount != PLANS[plan][0]: raise HTTPException(400, "Payment mismatch")
    try:
        with SessionLocal() as db:
            if db.scalar(select(Payment).where(Payment.telegram_charge_id == charge)):
                return {"ok": True, "duplicate": True}
            if not db.get(User, uid):
                db.add(User(id=uid, referral_code=hashlib.sha256(str(uid).encode()).hexdigest()[:12]))
                db.flush()
            db.add(Payment(user_id=uid, telegram_charge_id=charge, provider_charge_id=str(payload.get("provider_charge_id", "")), plan=plan, amount=amount))
            days = PLANS[plan][1]
            existing=db.scalars(select(Subscription).where(Subscription.user_id==uid,Subscription.active==True,or_(Subscription.ends_at==None,Subscription.ends_at>utcnow())).order_by(desc(Subscription.id))).all()
            has_lifetime=any(x.ends_at is None for x in existing)
            if not (has_lifetime and plan != "lifetime"):
                if plan == "lifetime": end_at=None
                else:
                    base=max([utcnow()]+[x.ends_at for x in existing if x.ends_at is not None])
                    end_at=base+timedelta(days=days) if days else None
                for old in existing: old.active=False
                db.add(Subscription(user_id=uid, plan=plan, ends_at=end_at, active=True))
            referral=db.scalar(select(Referral).where(Referral.referred_id==uid, Referral.first_purchase_at==None))
            if referral: referral.first_purchase_at=utcnow()
            db.commit()
    except IntegrityError:
        log.info("[PAYMENT] DUPLICATE_PAYMENT_EVENT charge=%s", charge)
        return {"ok": True, "duplicate": True}
    log.info("[PAYMENT] PAYMENT_SUCCESS user=%s plan=%s", uid, plan)
    return {"ok": True}

async def publish_global(payload):
    stale = []
    for ws in list(global_chat_connections):
        try:
            await ws.send_json(payload)
        except Exception:
            stale.append(ws)
    for ws in stale:
        global_chat_connections.discard(ws)


@app.websocket("/ws/chat")
async def global_chat_socket(ws: WebSocket):
    """Authenticated WebSocket for the standalone global chat."""
    await ws.accept()
    try:
        first = await asyncio.wait_for(ws.receive_json(), timeout=10)
        from .auth import verify_init_data, upsert_user
        identity = verify_init_data(first.get("init_data", ""))
        if not identity:
            await ws.close(code=4401)
            return
        upsert_user(identity)
        global_chat_connections.add(ws)
        with SessionLocal() as db:
            rows = db.scalars(select(GlobalMessage).order_by(desc(GlobalMessage.created_at)).limit(50)).all()
            history = []
            for row in reversed(rows):
                author = db.get(User, row.user_id)
                history.append({"id": row.id, "user_id": row.user_id,
                    "author": (author.display_name or author.first_name or "Пользователь") if author else "Пользователь",
                    "body": row.body, "created_at": row.created_at.isoformat()})
        await ws.send_json({"type": "history", "messages": history})
        while True:
            data = await ws.receive_json()
            if data.get("type") == "ping":
                await ws.send_json({"type": "pong"})
    except (WebSocketDisconnect, asyncio.TimeoutError):
        pass
    finally:
        global_chat_connections.discard(ws)


# Compatibility endpoint for the existing SyncView player protocol.
@app.websocket("/")
async def legacy_player_socket(ws: WebSocket):
    await ws.accept()
    room_id = None; uid = None; display = "Участник"
    try:
        first = await ws.receive_json()
        if first.get("type") != "join": await ws.close(code=4400); return
        from .auth import verify_init_data
        identity = verify_init_data(first.get("init_data", ""))
        if not identity: await ws.send_json({"type":"error", "message":"telegram_auth_required"}); await ws.close(code=4401); return
        from .auth import upsert_user
        user = upsert_user(identity); uid = user["id"]; display = user.get("display_name") or user["first_name"] or "Участник"
        requested = str(first.get("room_id", ""))[:80]
        with SessionLocal() as db:
            room = db.get(Room, requested) or db.get(Room, requested.removeprefix("room_")) or db.scalar(select(Room).where(Room.code == requested.removeprefix("room_").upper()))
            if not room or room.status == "closed": await ws.send_json({"type":"error", "message":"room_not_found"}); await ws.close(code=4404); return
            if not member(db, room.id, uid): await ws.send_json({"type":"error", "message":"room_membership_required"}); await ws.close(code=4403); return
            room_id = room.id
            membership=db.get(RoomMember,(room_id,uid))
            if membership: membership.last_seen_at=utcnow(); db.commit()
            state = db.get(VideoState, room_id)
            if first.get("video_url") and not state.video_url:
                state.video_url = str(first.get("video_url"))[:2048]; state.platform = str(first.get("platform") or "youtube")[:20]
                state.position = max(0, float(first.get("start_time") or 0)); db.commit()
            state_payload = {"is_playing": state.is_playing, "current_time": state.position,
                             "video_url": state.video_url, "platform": state.platform,
                             "last_update": state.updated_at.timestamp(), "version": state.version}
            messages = db.scalars(select(RoomMessage).where(RoomMessage.room_id == room_id).order_by(RoomMessage.created_at).limit(100)).all()
            message_payload = [{"text": m.body, "author": (db.get(User, m.user_id).display_name or db.get(User, m.user_id).first_name) if m.user_id and db.get(User, m.user_id) else "Система", "time": m.created_at.strftime("%H:%M")} for m in messages]
        connections.setdefault(room_id, set()).add(ws)
        ws._syncview_user_id=uid
        connection_names.setdefault(room_id, {})[ws] = display
        clients = len(connections[room_id])
        names = list(connection_names[room_id].values())
        await ws.send_json({"type":"init", "state":state_payload, "participants":clients, "names":names, "messages":message_payload})
        await publish(room_id, {"type":"user_joined", "name":display, "participants":clients, "names":names}, exclude=ws)
        message_times = deque()
        while True:
            data = await ws.receive_json(); kind = data.get("type")
            now_mono = time.monotonic()
            message_times.append(now_mono)
            while message_times and now_mono - message_times[0] > 10: message_times.popleft()
            if len(message_times) > 30:
                await ws.close(code=4429); break
            if kind == "ping": await ws.send_json({"type":"pong", "participants":len(connections.get(room_id,set()))})
            elif kind in {"update_state", "change_video"}:
                with SessionLocal() as db:
                    room = db.get(Room, room_id)
                    state = db.get(VideoState, room_id)
                    incoming = data.get("state") or {} if kind == "update_state" else {}
                    if kind == "update_state":
                        target_pos = max(0, min(float(incoming.get("current_time", state.position)), 86400))
                        changed_play = bool(incoming.get("is_playing", state.is_playing)) != bool(state.is_playing)
                        is_seek = abs(target_pos - float(state.position or 0)) > 0.5
                        allowed = (not changed_play or can(db, room, uid, "can_play_pause")) and (not is_seek or can(db, room, uid, "can_seek"))
                    else:
                        allowed = can(db, room, uid, "can_change_video")
                    if not room or not allowed:
                        await ws.send_json({"type":"error", "message":"permission_denied"}); continue
                    if kind == "update_state":
                        state.position = target_pos; state.is_playing = bool(incoming.get("is_playing", state.is_playing))
                    else:
                        video = data.get("video") or {}; url = str(video.get("url", ""))[:2048]; platform = str(video.get("platform", ""))
                        if platform not in {"youtube", "vk", "rutube", "direct"} or not re.match(r"^https://", url):
                            await ws.send_json({"type":"error", "message":"invalid_video"}); continue
                        state.video_url=url; state.platform=platform; state.position=max(0,min(float(video.get("start_time",0)),86400)); state.is_playing=bool(video.get("auto_play",False))
                    state.updated_at=utcnow(); state.version += 1; db.commit()
                    current = {"is_playing":state.is_playing,"current_time":state.position,"video_url":state.video_url,"platform":state.platform,"last_update":state.updated_at.timestamp(),"version":state.version}
                current_names=list(connection_names.get(room_id,{}).values())
                if kind == "update_state": await publish(room_id,{"type":"state_updated","state":current,"participants":len(connections.get(room_id,set())),"names":current_names})
                else: await publish(room_id,{"type":"video_changed","video":{"url":current["video_url"],"platform":current["platform"],"start_time":current["current_time"],"auto_play":current["is_playing"]},"state":current,"changed_by":display,"participants":len(connections.get(room_id,set())),"names":current_names})
            elif kind == "chat_message":
                item = data.get("message") or {}; body = str(item.get("text", "")).strip()[:1000]
                if not body: continue
                with SessionLocal() as db:
                    msg=RoomMessage(id=str(uuid.uuid4()),room_id=room_id,user_id=uid,body=body); db.add(msg); db.commit()
                    payload={"text":body,"author":display,"time":msg.created_at.strftime("%H:%M"),"id":msg.id}
                await publish(room_id,{"type":"new_message","message":payload,"author":display},exclude=ws)
    except WebSocketDisconnect:
        pass
    except Exception:
        log.exception("[ERROR] websocket failed")
    finally:
        if room_id:
            connections.get(room_id,set()).discard(ws)
            connection_names.get(room_id,{}).pop(ws,None)
            names=list(connection_names.get(room_id,{}).values())
            await publish(room_id,{"type":"user_left","name":display,"participants":len(connections.get(room_id,set())),"names":names})
