import time
from collections import defaultdict, deque
from threading import Lock
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, delete
from sqlalchemy.exc import IntegrityError
from . import config
from .models import User, Subject, Card, Question, Attempt, LoginSession
from .schemas import Credentials, SubjectIn, CardIn, ReviewIn, QuestionIn, Submission
from .security import DB, CurrentUser, hasher, DUMMY_HASH, verify_password, issue_session, read_session

@asynccontextmanager
async def lifespan(app):
    if len(config.SECRET_KEY) < 32 or config.SECRET_KEY == 'replace-me':
        raise RuntimeError('Set SECRET_KEY in backend/.env (at least 32 characters)')
    if config.PUBLIC_ORIGIN and (not config.PUBLIC_ORIGIN.startswith('https://') or not config.COOKIE_SECURE):
        raise RuntimeError('Public mode requires HTTPS and COOKIE_SECURE=true')
    yield

app = FastAPI(title='EduMind', lifespan=lifespan)

@app.middleware('http')
async def protect(request: Request, call_next):
    if request.url.path.startswith('/api/') and request.method not in {'GET', 'HEAD', 'OPTIONS'}:
        if request.headers.get('x-edumind') != '1' or request.headers.get('origin') not in config.ALLOWED_ORIGINS:
            return JSONResponse({'detail': 'Запрос отклонён: неверный origin или CSRF-заголовок'}, 403)
    response = await call_next(request)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Referrer-Policy'] = 'no-referrer'
    if request.url.path.startswith('/api/'):
        response.headers['Cache-Control'] = 'no-store'
    return response

# Small single-process demo limiter; not a distributed production limiter.
limits = defaultdict(deque)
limit_lock = Lock()
def throttle(key):
    now = time.monotonic()
    with limit_lock:
        for k in list(limits):
            q = limits[k]
            while q and q[0] <= now - 60:
                q.popleft()
            if not q:
                del limits[k]
        if len(limits) >= 3000 and key not in limits:
            raise HTTPException(429, 'Слишком много запросов')
        q = limits[key]
        if len(q) >= (60 if key == 'global' else 6):
            raise HTTPException(429, 'Слишком много попыток. Попробуйте через минуту.')
        q.append(now)

def account(user):
    return {'id': user.id, 'email': user.email}

@app.post('/api/auth/register', status_code=201)
def register(data: Credentials, request: Request, response: Response, db: DB):
    email = str(data.email).lower()
    throttle('global'); throttle(email)
    user = User(email=email, password_hash=hasher.hash(data.password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, 'Не удалось создать аккаунт с этой почтой')
    issue_session(request, response, db, user)
    return account(user)

@app.post('/api/auth/login')
def login(data: Credentials, request: Request, response: Response, db: DB):
    email = str(data.email).lower()
    throttle('global'); throttle(email)
    user = db.scalar(select(User).where(User.email == email))
    if not verify_password(data.password, user.password_hash if user else DUMMY_HASH) or not user:
        raise HTTPException(401, 'Неверная почта или пароль')
    if hasher.check_needs_rehash(user.password_hash):
        user.password_hash = hasher.hash(data.password)
    db.execute(delete(LoginSession).where(LoginSession.expires_at <= int(time.time())))
    issue_session(request, response, db, user)
    return account(user)

@app.post('/api/auth/logout')
def logout(request: Request, response: Response, db: DB):
    row = read_session(request, db)
    if row:
        db.delete(row); db.commit()
    response.delete_cookie(config.COOKIE_NAME, path='/', secure=config.COOKIE_SECURE, httponly=True, samesite='lax')
    return {'ok': True}

@app.get('/api/auth/me')
def me(user: CurrentUser):
    return account(user)

def owned(db, user, subject_id):
    subject = db.scalar(select(Subject).where(Subject.id == subject_id, Subject.user_id == user.id))
    if not subject:
        raise HTTPException(404, 'Предмет не найден')
    return subject

def child(db, user, model, item_id):
    item = db.get(model, item_id)
    if not item:
        raise HTTPException(404, 'Элемент не найден')
    owned(db, user, item.subject_id)
    return item

def as_card(c):
    return {'id': c.id, 'front': c.front, 'back': c.back, 'due_at': c.due_at, 'streak': c.streak, 'reviews': c.reviews}

def as_question(q):
    return {'id': q.id, 'prompt': q.prompt, 'options': [q.option1, q.option2, q.option3]}

@app.get('/api/subjects')
def subjects(db: DB, user: CurrentUser):
    return [{'id': s.id, 'name': s.name} for s in db.scalars(select(Subject).where(Subject.user_id == user.id).order_by(Subject.id))]

@app.post('/api/subjects', status_code=201)
def create_subject(data: SubjectIn, db: DB, user: CurrentUser):
    s = Subject(user_id=user.id, name=data.name); db.add(s); db.commit()
    return {'id': s.id, 'name': s.name}

@app.delete('/api/subjects/{sid}')
def delete_subject(sid: int, db: DB, user: CurrentUser):
    db.delete(owned(db, user, sid)); db.commit(); return {'ok': True}

@app.get('/api/subjects/{sid}/cards')
def cards(sid: int, db: DB, user: CurrentUser):
    owned(db, user, sid)
    return [as_card(c) for c in db.scalars(select(Card).where(Card.subject_id == sid).order_by(Card.id))]

@app.post('/api/subjects/{sid}/cards', status_code=201)
def create_card(sid: int, data: CardIn, db: DB, user: CurrentUser):
    owned(db, user, sid)
    c = Card(subject_id=sid, **data.model_dump()); db.add(c); db.commit(); return as_card(c)

@app.delete('/api/cards/{cid}')
def delete_card(cid: int, db: DB, user: CurrentUser):
    db.delete(child(db, user, Card, cid)); db.commit(); return {'ok': True}

@app.post('/api/cards/{cid}/review')
def review(cid: int, data: ReviewIn, db: DB, user: CurrentUser):
    c = child(db, user, Card, cid)
    if c.due_at > int(time.time()):
        raise HTTPException(409, 'Карточка ещё не готова к повторению')
    c.reviews += 1
    c.streak = c.streak + 1 if data.remembered else 0
    intervals = [1, 3, 7, 14, 30]
    delay = intervals[min(c.streak - 1, 4)] * 86400 if data.remembered else 600
    c.due_at = int(time.time()) + delay
    db.commit(); return as_card(c)

@app.get('/api/subjects/{sid}/questions')
def questions(sid: int, db: DB, user: CurrentUser):
    owned(db, user, sid)
    return [as_question(q) for q in db.scalars(select(Question).where(Question.subject_id == sid).order_by(Question.id))]

@app.post('/api/subjects/{sid}/questions', status_code=201)
def create_question(sid: int, data: QuestionIn, db: DB, user: CurrentUser):
    owned(db, user, sid)
    existing = db.scalars(select(Question.id).where(Question.subject_id == sid)).all()
    if len(existing) >= 200:
        raise HTTPException(409, 'Максимум 200 вопросов на предмет')
    q = Question(subject_id=sid, prompt=data.prompt, option1=data.options[0], option2=data.options[1], option3=data.options[2], correct=data.correct)
    db.add(q); db.commit(); return as_question(q)

@app.delete('/api/questions/{qid}')
def delete_question(qid: int, db: DB, user: CurrentUser):
    db.delete(child(db, user, Question, qid)); db.commit(); return {'ok': True}

@app.post('/api/subjects/{sid}/submit')
def submit(sid: int, data: Submission, db: DB, user: CurrentUser):
    owned(db, user, sid)
    qs = {q.id:q for q in db.scalars(select(Question).where(Question.subject_id == sid))}
    ids = [a.question_id for a in data.answers]
    if len(ids) != len(set(ids)) or set(ids) != set(qs):
        raise HTTPException(422, 'Ответьте на каждый вопрос ровно один раз')
    score = sum(qs[a.question_id].correct == a.selected for a in data.answers)
    attempt = Attempt(subject_id=sid, score=score, total=len(qs), created_at=int(time.time()))
    db.add(attempt); db.commit()
    return {'score': score, 'total': len(qs), 'correct': {q.id:q.correct for q in qs.values()}}

@app.get('/api/stats')
def stats(db: DB, user: CurrentUser):
    ids = select(Subject.id).where(Subject.user_id == user.id)
    cards = list(db.scalars(select(Card).where(Card.subject_id.in_(ids))))
    attempts = list(db.scalars(select(Attempt).where(Attempt.subject_id.in_(ids)).order_by(Attempt.id.desc())))
    return {'subjects': len(list(db.scalars(ids))), 'cards': len(cards), 'due': sum(c.due_at <= int(time.time()) for c in cards), 'reviews': sum(c.reviews for c in cards), 'attempts': len(attempts), 'average': round(100 * sum(a.score/a.total for a in attempts)/len(attempts)) if attempts else None, 'recent': [{'score':a.score,'total':a.total,'created_at':a.created_at} for a in attempts[:10]]}

# One origin for both the React interface and API.
DIST = Path(__file__).resolve().parents[2] / 'frontend' / 'dist'
if (DIST / 'index.html').is_file():
    app.mount('/assets', StaticFiles(directory=DIST / 'assets'), name='assets')
    @app.get('/', include_in_schema=False)
    def home():
        return FileResponse(DIST / 'index.html', headers={'Cache-Control':'no-cache'})
else:
    @app.get('/', include_in_schema=False)
    def home():
        return {'message':'Build frontend: npm install && npm run build'}
