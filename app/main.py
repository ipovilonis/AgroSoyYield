import asyncio
from contextlib import asynccontextmanager, contextmanager
from datetime import date, datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import sqlite3
import threading
import uuid
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import JSONResponse
from .domain import FieldInput, field_geometry
from .weather import WeatherClient, WeatherError
from .model import predict
from .clock import argentina_today

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.getenv('AGROSOY_DATA_DIR', str(ROOT / 'data')))
DB = DATA / 'agrosoy.sqlite'
UPDATE_LOCK = threading.Lock()
log = logging.getLogger('agrosoy')


@contextmanager
def connect():
    DATA.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA journal_mode=WAL')
    try:
        with db:
            yield db
    finally:
        db.close()


def init_db():
    with connect() as db:
        db.executescript('''
        CREATE TABLE IF NOT EXISTS fields (
          id TEXT PRIMARY KEY, payload TEXT NOT NULL, geometry TEXT NOT NULL,
          created_at TEXT NOT NULL, last_attempt TEXT, error TEXT
        );
        CREATE TABLE IF NOT EXISTS predictions (
          id INTEGER PRIMARY KEY, field_id TEXT NOT NULL,
          as_of TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL,
          UNIQUE(field_id, as_of)
        );
        ''')


def get_field(field_id):
    with connect() as db:
        row = db.execute('SELECT * FROM fields WHERE id=?', (field_id,)).fetchone()
    if row is None:
        raise HTTPException(404, 'No se encontró el lote.')
    return row


def serialize(row):
    with connect() as db:
        predictions = db.execute('SELECT payload FROM predictions WHERE field_id=? ORDER BY as_of', (row['id'],)).fetchall()
    snapshots = [json.loads(p['payload']) for p in predictions]
    return dict(id=row['id'], **json.loads(row['payload']), spatial=json.loads(row['geometry']),
                predictions=snapshots, latest=snapshots[-1] if snapshots else None,
                error=row['error'], last_attempt=row['last_attempt'])


def refresh(field_id):
    if not UPDATE_LOCK.acquire(blocking=False):
        raise HTTPException(409, 'Hay una actualización en curso. Reintentá en unos minutos.')
    try:
        row = get_field(field_id)
        now = datetime.now(timezone.utc).isoformat()
        try:
            result = predict(FieldInput.model_validate_json(row['payload']), json.loads(row['geometry']), WeatherClient(DATA / 'weather'))
        except (WeatherError, ValueError) as exc:
            with connect() as db:
                db.execute('UPDATE fields SET last_attempt=?,error=? WHERE id=?', (now, str(exc), field_id))
            raise HTTPException(503, str(exc)) from exc
        with connect() as db:
            db.execute('INSERT INTO predictions(field_id,as_of,payload,created_at) VALUES(?,?,?,?) ON CONFLICT(field_id,as_of) DO UPDATE SET payload=excluded.payload,created_at=excluded.created_at',
                       (field_id, result['as_of'], json.dumps(result), now))
            db.execute('UPDATE fields SET last_attempt=?,error=NULL WHERE id=?', (now, field_id))
        return serialize(get_field(field_id))
    finally:
        UPDATE_LOCK.release()


def refresh_due():
    with connect() as db:
        rows = db.execute('SELECT * FROM fields').fetchall()
    for row in rows:
        field = serialize(row)
        latest = field['latest']
        if latest and latest['next_update'] is None:
            continue
        if latest and date.fromisoformat(latest['as_of']) > argentina_today() - timedelta(days=7):
            continue
        if row['last_attempt'] and datetime.fromisoformat(row['last_attempt']) > datetime.now(timezone.utc) - timedelta(hours=6):
            continue
        try:
            refresh(row['id'])
        except HTTPException:
            log.warning('Actualización pendiente para el lote %s', row['id'])
        except Exception:
            log.exception('Error inesperado durante actualización semanal')


async def scheduler():
    while True:
        try:
            await asyncio.to_thread(refresh_due)
        except Exception:
            log.exception('No se pudo revisar la agenda de actualizaciones; se reintentará en una hora')
        await asyncio.sleep(3600)


@asynccontextmanager
async def lifespan(app):
    init_db()
    task = asyncio.create_task(scheduler()) if os.getenv('AGROSOY_DISABLE_SCHEDULER') != '1' else None
    yield
    if task:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title='AgroSoyYield', version='0.1.0', lifespan=lifespan)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=['localhost', '127.0.0.1', '[::1]', 'testserver'])


@app.middleware('http')
async def local_security(request: Request, call_next):
    # No cross-origin writes to the private, unauthenticated local service.
    if request.method not in ('GET', 'HEAD', 'OPTIONS'):
        origin = request.headers.get('origin')
        expected = f'{request.url.scheme}://{request.headers.get("host", "")}'
        if origin and origin != expected:
            return JSONResponse({'detail': 'Origen no permitido.'}, status_code=403)
        if request.headers.get('sec-fetch-site') == 'cross-site':
            return JSONResponse({'detail': 'Origen no permitido.'}, status_code=403)
    response = await call_next(request)
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response


@app.get('/api/health')
def health():
    return {'status': 'ok', 'model': 'experimental', 'scheduler': os.getenv('AGROSOY_DISABLE_SCHEDULER') != '1'}


@app.post('/api/geometry')
def geometry(body: dict):
    try:
        return field_geometry(body)
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        raise HTTPException(422, str(exc)) from exc


@app.get('/api/fields')
def fields():
    with connect() as db:
        rows = db.execute('SELECT * FROM fields ORDER BY created_at DESC').fetchall()
    return [serialize(row) for row in rows]


@app.post('/api/fields', status_code=201)
def create_field(field: FieldInput):
    if not argentina_today() - timedelta(days=365) <= field.sowing_date <= argentina_today() + timedelta(days=365):
        raise HTTPException(422, 'La siembra actual debe estar dentro de un año antes o después de hoy.')
    try:
        spatial = field_geometry(field.geometry)
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        raise HTTPException(422, str(exc)) from exc
    field_id = str(uuid.uuid4())
    with connect() as db:
        db.execute('INSERT INTO fields(id,payload,geometry,created_at) VALUES(?,?,?,?)',
                   (field_id, field.model_dump_json(), json.dumps(spatial), datetime.now(timezone.utc).isoformat()))
    return serialize(get_field(field_id))


@app.post('/api/fields/{field_id}/refresh')
def update(field_id: str):
    return refresh(field_id)


@app.get('/api/fields/{field_id}/export')
def export(field_id: str):
    return serialize(get_field(field_id))


app.mount('/static', StaticFiles(directory=ROOT / 'static'), name='static')


@app.get('/')
def index():
    return FileResponse(ROOT / 'static' / 'index.html')
