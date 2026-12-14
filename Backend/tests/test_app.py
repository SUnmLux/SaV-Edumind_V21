import os
import tempfile
from pathlib import Path

TMP = tempfile.TemporaryDirectory()
os.environ['DATABASE_URL'] = 'sqlite:///' + str(Path(TMP.name) / 'test.db')
os.environ['SECRET_KEY'] = 'test-secret-only-not-for-production-1234567890'
os.environ['PUBLIC_ORIGIN'] = 'https://demo.a.tuna.free'
os.environ['COOKIE_SECURE'] = 'true'

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.main import app
from app.database import SessionLocal
from app.models import User
from app.config import COOKIE_NAME

HEAD = {'Origin': 'https://demo.a.tuna.free', 'X-EduMind': '1'}

def test_full_flow():
    cfg = Config('alembic.ini')
    command.upgrade(cfg, 'head')
    command.check(cfg)
    with TestClient(app, base_url=HEAD['Origin'], headers=HEAD) as a, TestClient(app, base_url=HEAD['Origin'], headers=HEAD) as b:
        assert a.get('/api/auth/me').status_code == 401
        creds = {'email':'student@example.com','password':'Unique-password-123'}
        r = a.post('/api/auth/register',json=creds)
        assert r.status_code == 201, r.text
        cookie = r.headers['set-cookie']
        assert all(x in cookie.lower() for x in ('httponly','secure','samesite=lax'))
        original = a.cookies.get(COOKIE_NAME)
        with SessionLocal() as db:
            u = db.scalar(select(User).where(User.email == creds['email']))
            assert u.password_hash.startswith('$argon2id$') and u.password_hash != creds['password']
        assert a.post('/api/auth/register',json=creds).status_code == 409
        assert a.post('/api/subjects',json={'name':'blocked'},headers={'Origin':'https://evil.example'}).status_code == 403
        s = a.post('/api/subjects',json={'name':'Physics'}).json()['id']
        c = a.post(f'/api/subjects/{s}/cards',json={'front':'Force','back':'Mass times acceleration'}).json()['id']
        assert a.post(f'/api/cards/{c}/review',json={'remembered':True}).status_code == 200
        assert a.post(f'/api/cards/{c}/review',json={'remembered':True}).status_code == 409
        q = a.post(f'/api/subjects/{s}/questions',json={'prompt':'2+2','options':['3','4','5'],'correct':1}).json()['id']
        assert 'correct' not in a.get(f'/api/subjects/{s}/questions').json()[0]
        res = a.post(f'/api/subjects/{s}/submit',json={'answers':[{'question_id':q,'selected':1}]})
        assert res.json()['score'] == 1
        assert a.get('/api/stats').json()['average'] == 100
        assert b.post('/api/auth/register',json={'email':'other@example.com','password':'Other-password-123'}).status_code == 201
        assert b.get('/api/subjects').json() == []
        assert b.get(f'/api/subjects/{s}/cards').status_code == 404
        assert b.delete(f'/api/cards/{c}').status_code == 404
        assert b.delete(f'/api/questions/{q}').status_code == 404
        assert b.delete(f'/api/subjects/{s}').status_code == 404
        assert a.post('/api/auth/logout').status_code == 200
        assert a.get('/api/auth/me',headers={'Cookie':f'{COOKIE_NAME}={original}'}).status_code == 401
        assert a.post('/api/auth/login',json={**creds,'password':'Wrong-password-123'}).status_code == 401
        assert a.post('/api/auth/login',json=creds).status_code == 200
        assert a.get('/api/auth/me').json()['email'] == creds['email']
        assert a.delete(f'/api/subjects/{s}').status_code == 200
        assert a.get('/api/stats').json()['cards'] == 0
        assert a.get('/api/stats').json()['attempts'] == 0
    command.downgrade(cfg,'base')
    command.upgrade(cfg,'head')
