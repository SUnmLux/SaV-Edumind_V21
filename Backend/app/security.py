import hashlib
import secrets
import time
from typing import Annotated
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, InvalidHashError
from fastapi import Depends, HTTPException, Request, Response
from itsdangerous import URLSafeTimedSerializer, BadData
from sqlalchemy.orm import Session
from . import config
from .database import get_db
from .models import User, LoginSession

hasher = PasswordHasher()
DUMMY_HASH = hasher.hash(secrets.token_hex(32))
DB = Annotated[Session, Depends(get_db)]

def verify_password(password, encoded):
    try:
        return hasher.verify(encoded, password)
    except (VerificationError, InvalidHashError):
        return False

def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()

def serializer():
    return URLSafeTimedSerializer(config.SECRET_KEY, salt='edumind-auth-v1')

def read_session(request, db):
    raw = request.cookies.get(config.COOKIE_NAME)
    if not raw:
        return None
    try:
        data = serializer().loads(raw, max_age=config.SESSION_AGE)
        row = db.get(LoginSession, digest(data['token']))
        if row and row.user_id == data['uid'] and row.expires_at > int(time.time()):
            return row
    except (BadData, KeyError, TypeError, AttributeError):
        pass
    return None

def issue_session(request, response, db, user):
    old = read_session(request, db)
    if old:
        db.delete(old)
    token = secrets.token_urlsafe(32)
    db.add(LoginSession(token_hash=digest(token), user_id=user.id, expires_at=int(time.time()) + config.SESSION_AGE))
    db.commit()
    response.set_cookie(config.COOKIE_NAME, serializer().dumps({'uid': user.id, 'token': token}), max_age=config.SESSION_AGE, httponly=True, secure=config.COOKIE_SECURE, samesite='lax', path='/')

def current_user(request: Request, db: DB):
    row = read_session(request, db)
    user = db.get(User, row.user_id) if row else None
    if not user:
        raise HTTPException(401, 'Войдите в аккаунт')
    return user

CurrentUser = Annotated[User, Depends(current_user)]
