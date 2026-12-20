import asyncio
from contextlib import asynccontextmanager, contextmanager
from datetime import date, datetime, timedelta, timezone
import json
import hashlib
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
from .apsim import ApsimRunner, discover_apsim
from .engine import predict
from .satellite import SatelliteClient, SatelliteError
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
        CREATE TABLE IF NOT EXISTS prediction_events (
          id INTEGER PRIMARY KEY, field_id TEXT NOT NULL, signature TEXT NOT NULL,
          payload TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(field_id,signature)
        );
        CREATE TABLE IF NOT EXISTS analysis_jobs (
          id TEXT PRIMARY KEY, field_id TEXT NOT NULL, cause TEXT NOT NULL,
          status TEXT NOT NULL, created_at TEXT NOT NULL, finished_at TEXT, error TEXT
        );
        CREATE UNIQUE INDEX IF NOT EXISTS active_analysis_job ON analysis_jobs(field_id)
          WHERE status IN ('queued','running');
        CREATE TABLE IF NOT EXISTS satellite_checks (
          field_id TEXT PRIMARY KEY, checked_at TEXT NOT NULL, report TEXT NOT NULL
        );
        ''')
        # Keep the legacy table intact and migrate each old result once.
        for row in db.execute('SELECT * FROM predictions').fetchall():
            db.execute('INSERT OR IGNORE INTO prediction_events(field_id,signature,payload,created_at) VALUES(?,?,?,?)',
                       (row['field_id'],f'legacy-{row["id"]}',row['payload'],row['created_at']))
        db.execute("UPDATE analysis_jobs SET status='queued' WHERE status='running'")


def get_field(field_id):
    with connect() as db:
        row = db.execute('SELECT * FROM fields WHERE id=?', (field_id,)).fetchone()
    if row is None:
        raise HTTPException(404, 'No se encontró el lote.')
    return row


def serialize(row):
    with connect() as db:
        predictions = db.execute('SELECT payload FROM prediction_events WHERE field_id=? ORDER BY created_at,id', (row['id'],)).fetchall()
        check=db.execute('SELECT checked_at,report FROM satellite_checks WHERE field_id=?',(row['id'],)).fetchone()
        job=db.execute('SELECT * FROM analysis_jobs WHERE field_id=? ORDER BY created_at DESC LIMIT 1',(row['id'],)).fetchone()
    snapshots = [json.loads(p['payload']) for p in predictions]
    return dict(id=row['id'], **json.loads(row['payload']), spatial=json.loads(row['geometry']),
                predictions=snapshots, latest=snapshots[-1] if snapshots else None,
                error=row['error'], last_attempt=row['last_attempt'],
                satellite_check=json.loads(check['report']) if check else None,
                analysis_job=dict(job) if job else None)


def satellite_client():
    return None if os.getenv('AGROSOY_DISABLE_SATELLITE')=='1' else SatelliteClient(DATA/'satellite')


def apsim_runner():
    if os.getenv('AGROSOY_DISABLE_APSIM')=='1':
        return None
    runner=ApsimRunner(DATA/'apsim_runs')
    return runner if runner.available else None


def refresh(field_id,cause='manual'):
    if not UPDATE_LOCK.acquire(blocking=False):
        raise HTTPException(409, 'Hay una actualización en curso. Reintentá en unos minutos.')
    try:
        row = get_field(field_id)
        now = datetime.now(timezone.utc).isoformat()
        try:
            result = predict(FieldInput.model_validate_json(row['payload']), json.loads(row['geometry']),
                             WeatherClient(DATA / 'weather'), satellite=satellite_client(),
                             model_dir=DATA/'models'/field_id, apsim=apsim_runner())
        except (WeatherError, ValueError) as exc:
            with connect() as db:
                db.execute('UPDATE fields SET last_attempt=?,error=? WHERE id=?', (now, str(exc), field_id))
            raise HTTPException(503, str(exc)) from exc
        with connect() as db:
            signature=hashlib.sha256(json.dumps({k:result.get(k) for k in
                ['as_of','satellite_key','nasa_power_through','weather_snapshots','trained_model_id','model_version','prediction_mode','yield_t_ha','low_t_ha','high_t_ha']},sort_keys=True).encode()).hexdigest()
            result['update_cause']=cause
            db.execute('INSERT OR IGNORE INTO prediction_events(field_id,signature,payload,created_at) VALUES(?,?,?,?)',
                       (field_id, signature, json.dumps(result,allow_nan=False), now))
            db.execute('UPDATE fields SET last_attempt=?,error=NULL WHERE id=?', (now, field_id))
        return serialize(get_field(field_id))
    finally:
        UPDATE_LOCK.release()


def enqueue(field_id,cause='manual'):
    get_field(field_id)
    with connect() as db:
        existing=db.execute("SELECT * FROM analysis_jobs WHERE field_id=? AND status IN ('queued','running')",(field_id,)).fetchone()
        if existing:
            return dict(existing)
        job_id=str(uuid.uuid4())
        try:
            db.execute('INSERT INTO analysis_jobs(id,field_id,cause,status,created_at) VALUES(?,?,?,?,?)',
                       (job_id,field_id,cause,'queued',datetime.now(timezone.utc).isoformat()))
        except sqlite3.IntegrityError:
            return dict(db.execute("SELECT * FROM analysis_jobs WHERE field_id=? AND status IN ('queued','running')",(field_id,)).fetchone())
        return dict(db.execute('SELECT * FROM analysis_jobs WHERE id=?',(job_id,)).fetchone())


def run_next_job():
    with connect() as db:
        job=db.execute("SELECT * FROM analysis_jobs WHERE status='queued' ORDER BY created_at LIMIT 1").fetchone()
        if not job:
            return False
        changed=db.execute("UPDATE analysis_jobs SET status='running' WHERE id=? AND status='queued'",(job['id'],)).rowcount
        if not changed:
            return False
    error=None
    try:
        refresh(job['field_id'],cause=job['cause'])
    except HTTPException as exc:
        error=str(exc.detail)
    except Exception:
        log.exception('Falló el trabajo de análisis %s',job['id'])
        error='No se pudo completar el análisis. Se conserva la última estimación.'
    with connect() as db:
        db.execute('UPDATE analysis_jobs SET status=?,finished_at=?,error=? WHERE id=?',
                   ('failed' if error else 'completed',datetime.now(timezone.utc).isoformat(),error,job['id']))
    return True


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
            enqueue(row['id'],'weather')
        except HTTPException:
            log.warning('Actualización pendiente para el lote %s', row['id'])
        except Exception:
            log.exception('Error inesperado durante actualización semanal')


def check_satellite_due():
    satellite=satellite_client()
    if satellite is None:
        return
    with connect() as db:
        rows=db.execute('SELECT * FROM fields').fetchall()
    now=datetime.now(timezone.utc)
    for row in rows:
        field=FieldInput.model_validate_json(row['payload'])
        today=argentina_today()
        end=min(today,field.sowing_date+timedelta(days=field.cycle_days-1))
        if field.sowing_date>today:
            continue
        stored=serialize(row)
        if stored['latest'] and stored['latest'].get('next_update') is None:
            continue
        with connect() as db:
            last=db.execute('SELECT checked_at FROM satellite_checks WHERE field_id=?',(row['id'],)).fetchone()
        if last and datetime.fromisoformat(last['checked_at'])>now-timedelta(hours=6):
            continue
        try:
            report=satellite.series(json.loads(row['geometry'])['interior'],json.loads(row['geometry'])['crs'],
                                    max(field.sowing_date,end-timedelta(days=29)),end)
        except SatelliteError as exc:
            report={'observations':[],'rejected':[],'error':str(exc)}
        report['checked_at']=now.isoformat()
        with connect() as db:
            db.execute('INSERT INTO satellite_checks(field_id,checked_at,report) VALUES(?,?,?) ON CONFLICT(field_id) DO UPDATE SET checked_at=excluded.checked_at,report=excluded.report',
                       (row['id'],now.isoformat(),json.dumps(report)))
        latest=max(report['observations'],key=lambda o:(o['date'],o['scene_key']),default=None)
        if latest and (not stored['latest'] or latest['scene_key']!=stored['latest'].get('satellite_key')):
            enqueue(row['id'],'satellite')


async def scheduler():
    while True:
        try:
            await asyncio.to_thread(refresh_due)
            await asyncio.to_thread(check_satellite_due)
        except Exception:
            log.exception('No se pudo revisar la agenda de actualizaciones; se reintentará en una hora')
        await asyncio.sleep(3600)


async def job_worker():
    while True:
        try:
            worked=await asyncio.to_thread(run_next_job)
        except Exception:
            log.exception('No se pudo ejecutar la cola de análisis; se reintentará')
            worked=False
        await asyncio.sleep(1 if worked else 3)


@asynccontextmanager
async def lifespan(app):
    init_db()
    task = asyncio.create_task(scheduler()) if os.getenv('AGROSOY_DISABLE_SCHEDULER') != '1' else None
    worker=asyncio.create_task(job_worker()) if os.getenv('AGROSOY_DISABLE_WORKER')!='1' else None
    yield
    for running in (task,worker):
        if running is None:
            continue
        running.cancel()
        try:
            await running
        except asyncio.CancelledError:
            pass


app = FastAPI(title='AgroSoyYield', version='0.2.0', lifespan=lifespan)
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
    disabled=os.getenv('AGROSOY_DISABLE_APSIM')=='1'
    info={'available':False,'version':None} if disabled else discover_apsim()
    return {
        'status': 'ok',
        'model': 'apsim-ng+nasa-power' if info['available'] else 'experimental',
        'weather_source': 'NASA POWER API',
        'apsim': {'available': bool(info['available']), 'version': info['version']},
        'scheduler': os.getenv('AGROSOY_DISABLE_SCHEDULER') != '1',
    }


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


@app.post('/api/fields/{field_id}/analyze',status_code=202)
def analyze(field_id:str):
    return enqueue(field_id)


@app.get('/api/jobs/{job_id}')
def job_status(job_id:str):
    with connect() as db:
        job=db.execute('SELECT * FROM analysis_jobs WHERE id=?',(job_id,)).fetchone()
    if job is None:
        raise HTTPException(404,'No se encontró el análisis.')
    return dict(job)


@app.put('/api/fields/{field_id}/history')
def replace_history(field_id:str, body:dict):
    """Explicit user edits update input history; existing prediction events remain intact."""
    row=get_field(field_id)
    payload=json.loads(row['payload'])
    payload['history']=body.get('history',payload['history'])
    payload['history_same_geometry']=body.get('history_same_geometry',payload.get('history_same_geometry',False))
    try:
        validated=FieldInput.model_validate(payload)
        for crop in validated.history:
            if crop.geometry:
                field_geometry(crop.geometry)
    except ValueError as exc:
        raise HTTPException(422,str(exc)) from exc
    with connect() as db:
        active=db.execute("SELECT id FROM analysis_jobs WHERE field_id=? AND status IN ('queued','running')",(field_id,)).fetchone()
        if active:
            raise HTTPException(409,'Esperá a que termine el análisis antes de editar los antecedentes.')
        db.execute('UPDATE fields SET payload=? WHERE id=?',(validated.model_dump_json(),field_id))
    return serialize(get_field(field_id))


@app.get('/api/fields/{field_id}/export')
def export(field_id: str):
    return serialize(get_field(field_id))


app.mount('/static', StaticFiles(directory=ROOT / 'static'), name='static')


@app.get('/')
def index():
    return FileResponse(ROOT / 'static' / 'index.html')
