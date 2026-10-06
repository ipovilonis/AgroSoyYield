"""Open-Meteo adapter; never invent missing weather observations."""
import json
import hashlib
import math
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import httpx
from .clock import argentina_today

VARIABLES = ['precipitation_sum', 'et0_fao_evapotranspiration', 'temperature_2m_max']


class WeatherError(Exception):
    pass


class WeatherClient:
    def __init__(self, cache: Path):
        self.cache = cache
        cache.mkdir(parents=True, exist_ok=True)
        self.evidence = []

    def snapshot(self, endpoint, params, payload, key):
        identity=hashlib.sha256(json.dumps([endpoint,params,payload],sort_keys=True).encode()).hexdigest()
        directory=self.cache/'snapshots'
        directory.mkdir(exist_ok=True)
        target=directory/f'{identity}.json'
        if not target.exists():
            document={'endpoint':endpoint,'params':params,'payload':payload,
                      'first_retrieved_at':datetime.now(timezone.utc).isoformat()}
            temporary=target.with_suffix('.tmp')
            temporary.write_text(json.dumps(document),encoding='utf-8')
            temporary.replace(target)
        self.evidence.append(identity)
        return payload

    def request(self, endpoint, params, cache_key=None):
        key = hashlib.sha256(json.dumps([endpoint, params], sort_keys=True).encode()).hexdigest()
        path = self.cache / f'{key}.json'
        if cache_key and path.exists():
            try:
                cached = json.loads(path.read_text(encoding='utf-8'))
                if isinstance(cached, dict) and 'daily' in cached:
                    return self.snapshot(endpoint,params,cached,key)
            except (ValueError, OSError):
                pass  # A damaged cache is recoverable from its original source.
        api_key = os.getenv('OPEN_METEO_API_KEY')
        public_params=dict(params)
        public_endpoint=endpoint
        if api_key:
            endpoint = endpoint.replace('https://archive-api.', 'https://customer-archive-api.').replace('https://api.', 'https://customer-api.')
            params = {**params, 'apikey': api_key}
        try:
            with httpx.Client(timeout=60) as client:
                response = client.get(endpoint, params=params)
                response.raise_for_status()
                payload = response.json()
            if 'daily' not in payload:
                raise WeatherError('La fuente meteorológica no devolvió datos diarios.')
        except (httpx.HTTPError, ValueError) as exc:
            raise WeatherError('No se pudo consultar Open-Meteo. Reintentá más tarde.') from exc
        if cache_key:
            temporary = path.with_suffix('.tmp')
            temporary.write_text(json.dumps(payload), encoding='utf-8')
            temporary.replace(path)
        return self.snapshot(public_endpoint,public_params,payload,key)

    def daily(self, lat, lon, start: date, end: date, *, forecast=False):
        params = dict(latitude=round(lat, 5), longitude=round(lon, 5),
                      daily=','.join(VARIABLES), timezone='America/Argentina/Buenos_Aires',
                      start_date=start.isoformat(), end_date=end.isoformat())
        endpoint = 'https://api.open-meteo.com/v1/forecast' if forecast else 'https://archive-api.open-meteo.com/v1/archive'
        # Cache only settled historical periods, not the changing recent past.
        cacheable = not forecast and end < argentina_today() - timedelta(days=30)
        daily = self.request(endpoint, params, cacheable)['daily']
        result = {}
        for i, day in enumerate(daily.get('time', [])):
            try:
                values = [daily[key][i] for key in VARIABLES]
                if any(v is None or not math.isfinite(v) for v in values):
                    continue
                if values[0] < 0 or values[1] < 0:
                    continue
                result[day] = dict(zip(['rain', 'et0', 'tmax'], values))
            except (IndexError, KeyError, TypeError):
                continue
        return result
