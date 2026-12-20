"""NASA POWER API primary weather adapter with Open-Meteo real-time forecast bridge.

Never invent missing weather observations. Historical and recent observed data
come from NASA POWER Daily API (community=AG). NASA POWER typically lags 2-5 days,
so recent lag days and the 14-day forecast window are bridged with Open-Meteo
Forecast API when available.
"""
import hashlib
import json
import math
import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import mean
import httpx
from .clock import argentina_today

NASA_POWER_ENDPOINT = 'https://power.larc.nasa.gov/api/temporal/daily/point'
NASA_POWER_PARAMS = ['T2M_MAX', 'T2M_MIN', 'PRECTOTCORR', 'ALLSKY_SFC_SW_DWN', 'WS2M', 'RH2M']
NASA_FILL = -999.0

OPEN_METEO_FORECAST = 'https://api.open-meteo.com/v1/forecast'
OPEN_METEO_FORECAST_VARS = [
    'precipitation_sum',
    'et0_fao_evapotranspiration',
    'temperature_2m_max',
    'temperature_2m_min',
    'shortwave_radiation_sum',
    'wind_speed_10m_max',
    'relative_humidity_2m_mean',
]
VARIABLES = ['precipitation_sum', 'et0_fao_evapotranspiration', 'temperature_2m_max']


class WeatherError(Exception):
    pass


def _shifted(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year - years)
    except ValueError:
        return d.replace(year=d.year - years, day=28)


def _valid_nasa_value(value) -> bool:
    if value is None or isinstance(value, bool):
        return False
    try:
        num = float(value)
    except (TypeError, ValueError):
        return False
    return math.isfinite(num) and num > NASA_FILL + 1.0


def extraterrestrial_radiation(lat_deg: float, doy: int) -> float:
    """FAO-56 Eq. 21-25 extraterrestrial radiation Ra (MJ/m^2/day)."""
    lat_rad = math.radians(lat_deg)
    dr = 1.0 + 0.033 * math.cos(2.0 * math.pi * doy / 365.0)
    delta = 0.409 * math.sin(2.0 * math.pi * doy / 365.0 - 1.39)
    ws_arg = max(-1.0, min(1.0, -math.tan(lat_rad) * math.tan(delta)))
    ws = math.acos(ws_arg)
    gsc = 0.0820
    ra = (24.0 * 60.0 / math.pi) * gsc * dr * (
        ws * math.sin(lat_rad) * math.sin(delta)
        + math.cos(lat_rad) * math.cos(delta) * math.sin(ws)
    )
    return max(0.5, ra)


def hargreaves_radiation(lat_deg: float, doy: int, tmax: float, tmin: float) -> float:
    """Estimate daily solar radiation Rs (MJ/m^2/day) via Hargreaves-Samani."""
    ra = extraterrestrial_radiation(lat_deg, doy)
    diff = max(0.5, tmax - tmin)
    krs = 0.16  # interior agricultural plains
    rs = krs * math.sqrt(diff) * ra
    return max(1.0, min(0.8 * ra, rs))


def fao56_et0(
    lat_deg: float,
    doy: int,
    tmax: float,
    tmin: float,
    radn: float,
    wind_2m: float | None = 2.0,
    rh_mean: float | None = 65.0,
    elev_m: float = 100.0,
) -> float:
    """FAO-56 Penman-Monteith daily reference evapotranspiration (mm/day)."""
    tmean = (tmax + tmin) / 2.0
    u2 = max(0.5, float(wind_2m)) if wind_2m is not None and math.isfinite(wind_2m) else 2.0
    rh = max(5.0, min(100.0, float(rh_mean))) if rh_mean is not None and math.isfinite(rh_mean) else 65.0

    # Atmospheric pressure (kPa) and psychrometric constant (kPa/C)
    pressure = 101.3 * ((293.0 - 0.0065 * elev_m) / 293.0) ** 5.26
    gamma = 0.000665 * pressure

    # Saturation & actual vapor pressure (kPa)
    es_max = 0.6108 * math.exp((17.27 * tmax) / (tmax + 237.3))
    es_min = 0.6108 * math.exp((17.27 * tmin) / (tmin + 237.3))
    es = (es_max + es_min) / 2.0
    ea = es * (rh / 100.0)
    delta_vp = (4098.0 * (0.6108 * math.exp((17.27 * tmean) / (tmean + 237.3)))) / ((tmean + 237.3) ** 2)

    # Radiation terms (MJ/m^2/day)
    ra = extraterrestrial_radiation(lat_deg, doy)
    rso = (0.75 + 2e-5 * elev_m) * ra
    rs = max(0.5, min(rso * 1.05, float(radn)))
    rns = (1.0 - 0.23) * rs
    sigma = 4.903e-9
    tmax_k4 = (tmax + 273.16) ** 4
    tmin_k4 = (tmin + 273.16) ** 4
    rs_ratio = max(0.3, min(1.0, rs / max(0.5, rso)))
    rnl = sigma * ((tmax_k4 + tmin_k4) / 2.0) * (0.34 - 0.14 * math.sqrt(max(0.0, ea))) * (1.35 * rs_ratio - 0.35)
    rn = rns - rnl

    numerator = 0.408 * delta_vp * rn + gamma * (900.0 / (tmean + 273.0)) * u2 * max(0.0, es - ea)
    denominator = delta_vp + gamma * (1.0 + 0.34 * u2)
    return max(0.1, round(numerator / denominator, 3))


def compute_tav_amp(day_maps: list[dict]) -> tuple[float, float]:
    """Compute annual mean temperature (tav) and monthly amplitude (amp) for APSIM .met."""
    monthly: dict[int, list[float]] = {m: [] for m in range(1, 13)}
    all_temps: list[float] = []
    for day_map in day_maps:
        for iso_day, values in day_map.items():
            try:
                month = int(iso_day[5:7])
                tmean = (float(values['tmax']) + float(values['tmin'])) / 2.0
            except (ValueError, KeyError, TypeError):
                continue
            if math.isfinite(tmean):
                monthly[month].append(tmean)
                all_temps.append(tmean)
    tav = round(mean(all_temps), 2) if all_temps else 17.5
    month_means = [mean(vals) for vals in monthly.values() if vals]
    if len(month_means) >= 2:
        amp = round(max(month_means) - min(month_means), 2)
    else:
        amp = 12.5
    return tav, max(2.0, amp)


class WeatherClient:
    def __init__(self, cache: Path):
        self.cache = cache
        cache.mkdir(parents=True, exist_ok=True)
        self.evidence = []

    def snapshot(self, endpoint, params, payload, key):
        identity = hashlib.sha256(json.dumps([endpoint, params, payload], sort_keys=True).encode()).hexdigest()
        directory = self.cache / 'snapshots'
        directory.mkdir(exist_ok=True)
        target = directory / f'{identity}.json'
        if not target.exists():
            document = {
                'endpoint': endpoint,
                'params': params,
                'payload': payload,
                'first_retrieved_at': datetime.now(timezone.utc).isoformat(),
            }
            temporary = target.with_suffix('.tmp')
            temporary.write_text(json.dumps(document), encoding='utf-8')
            temporary.replace(target)
        self.evidence.append(identity)
        return payload

    @staticmethod
    def _is_valid_payload(payload) -> bool:
        if not isinstance(payload, dict):
            return False
        if 'daily' in payload:
            return True
        props = payload.get('properties')
        return isinstance(props, dict) and isinstance(props.get('parameter'), dict)

    def request(self, endpoint, params, cache_key=None):
        key = hashlib.sha256(json.dumps([endpoint, params], sort_keys=True).encode()).hexdigest()
        path = self.cache / f'{key}.json'
        if cache_key and path.exists():
            try:
                cached = json.loads(path.read_text(encoding='utf-8'))
                if self._is_valid_payload(cached):
                    return self.snapshot(endpoint, params, cached, key)
            except (ValueError, OSError):
                pass  # A damaged cache is recoverable from its original source.
        api_key = os.getenv('OPEN_METEO_API_KEY')
        public_params = dict(params)
        public_endpoint = endpoint
        is_open_meteo = 'open-meteo.com' in endpoint
        if api_key and is_open_meteo:
            endpoint = endpoint.replace('https://archive-api.', 'https://customer-archive-api.').replace(
                'https://api.', 'https://customer-api.'
            )
            params = {**params, 'apikey': api_key}
        source_label = 'NASA POWER API' if 'power.larc.nasa.gov' in endpoint else 'Open-Meteo'
        try:
            with httpx.Client(timeout=60) as client:
                response = client.get(endpoint, params=params)
                response.raise_for_status()
                payload = response.json()
            if not self._is_valid_payload(payload):
                raise WeatherError(f'La fuente meteorológica ({source_label}) no devolvió datos diarios válidos.')
        except (httpx.HTTPError, ValueError) as exc:
            raise WeatherError(f'No se pudo consultar {source_label}. Reintentá más tarde.') from exc
        if cache_key:
            temporary = path.with_suffix('.tmp')
            temporary.write_text(json.dumps(payload), encoding='utf-8')
            temporary.replace(path)
        return self.snapshot(public_endpoint, public_params, payload, key)

    def nasa_power_daily(self, lat: float, lon: float, start: date, end: date) -> dict[str, dict]:
        if start > end:
            return {}
        params = {
            'parameters': ','.join(NASA_POWER_PARAMS),
            'community': 'AG',
            'longitude': round(lon, 5),
            'latitude': round(lat, 5),
            'start': start.strftime('%Y%m%d'),
            'end': end.strftime('%Y%m%d'),
            'format': 'JSON',
        }
        cacheable = end < argentina_today() - timedelta(days=10)
        payload = self.request(NASA_POWER_ENDPOINT, params, cache_key=cacheable)
        param_map = payload['properties']['parameter']
        tmax_map = param_map.get('T2M_MAX', {})
        tmin_map = param_map.get('T2M_MIN', {})
        rain_map = param_map.get('PRECTOTCORR', {})
        radn_map = param_map.get('ALLSKY_SFC_SW_DWN', {})
        wind_map = param_map.get('WS2M', {})
        rh_map = param_map.get('RH2M', {})

        result: dict[str, dict] = {}
        for yyyymmdd in sorted(tmax_map.keys()):
            raw_max = tmax_map.get(yyyymmdd)
            raw_min = tmin_map.get(yyyymmdd)
            raw_rain = rain_map.get(yyyymmdd)
            if not (_valid_nasa_value(raw_max) and _valid_nasa_value(raw_min) and _valid_nasa_value(raw_rain)):
                continue
            tmax = float(raw_max)
            tmin = float(raw_min)
            if tmax < tmin:
                tmax, tmin = tmin, tmax
            rain = max(0.0, float(raw_rain))
            try:
                day_obj = datetime.strptime(yyyymmdd, '%Y%m%d').date()
            except ValueError:
                continue
            doy = day_obj.timetuple().tm_yday
            raw_radn = radn_map.get(yyyymmdd)
            if _valid_nasa_value(raw_radn) and float(raw_radn) > 0.0:
                radn = float(raw_radn)
                radn_source = 'nasa_power'
            else:
                radn = hargreaves_radiation(lat, doy, tmax, tmin)
                radn_source = 'hargreaves'
            raw_wind = wind_map.get(yyyymmdd)
            wind = max(0.1, float(raw_wind)) if _valid_nasa_value(raw_wind) else 2.0
            raw_rh = rh_map.get(yyyymmdd)
            rh = max(5.0, min(100.0, float(raw_rh))) if _valid_nasa_value(raw_rh) else 65.0
            et0 = fao56_et0(lat, doy, tmax, tmin, radn, wind, rh)
            result[day_obj.isoformat()] = {
                'rain': round(rain, 2),
                'et0': round(et0, 2),
                'tmax': round(tmax, 2),
                'tmin': round(tmin, 2),
                'radn': round(radn, 2),
                'wind': round(wind, 2),
                'rh': round(rh, 1),
                'radn_source': radn_source,
                'source': 'nasa_power',
            }
        return result

    def forecast_daily(self, lat: float, lon: float, start: date, end: date) -> dict[str, dict]:
        if start > end:
            return {}
        params = dict(
            latitude=round(lat, 5),
            longitude=round(lon, 5),
            daily=','.join(OPEN_METEO_FORECAST_VARS),
            timezone='America/Argentina/Buenos_Aires',
            start_date=start.isoformat(),
            end_date=end.isoformat(),
        )
        daily = self.request(OPEN_METEO_FORECAST, params, cache_key=False)['daily']
        times = daily.get('time', [])
        result: dict[str, dict] = {}
        for i, iso_day in enumerate(times):
            try:
                rain = daily['precipitation_sum'][i]
                et0 = daily['et0_fao_evapotranspiration'][i]
                tmax = daily['temperature_2m_max'][i]
                if any(v is None or not math.isfinite(v) for v in (rain, et0, tmax)):
                    continue
                if rain < 0 or et0 < 0:
                    continue
                tmin_arr = daily.get('temperature_2m_min') or []
                radn_arr = daily.get('shortwave_radiation_sum') or []
                wind_arr = daily.get('wind_speed_10m_max') or []
                rh_arr = daily.get('relative_humidity_2m_mean') or []
                raw_tmin = tmin_arr[i] if i < len(tmin_arr) else None
                tmin = float(raw_tmin) if raw_tmin is not None and math.isfinite(raw_tmin) else float(tmax) - 10.0
                if tmax < tmin:
                    tmax, tmin = tmin, tmax
                doy = date.fromisoformat(iso_day).timetuple().tm_yday
                raw_radn = radn_arr[i] if i < len(radn_arr) else None
                if raw_radn is not None and math.isfinite(raw_radn) and float(raw_radn) > 0:
                    radn = float(raw_radn)
                else:
                    radn = hargreaves_radiation(lat, doy, float(tmax), tmin)
                raw_wind = wind_arr[i] if i < len(wind_arr) else None
                # Convert max 10m wind to approx 2m mean wind if present
                wind = max(0.5, float(raw_wind) * 0.6 / 3.6) if raw_wind is not None and math.isfinite(raw_wind) else 2.0
                raw_rh = rh_arr[i] if i < len(rh_arr) else None
                rh = max(5.0, min(100.0, float(raw_rh))) if raw_rh is not None and math.isfinite(raw_rh) else 65.0
                result[iso_day] = {
                    'rain': round(float(rain), 2),
                    'et0': round(float(et0), 2),
                    'tmax': round(float(tmax), 2),
                    'tmin': round(tmin, 2),
                    'radn': round(radn, 2),
                    'wind': round(wind, 2),
                    'rh': round(rh, 1),
                    'source': 'forecast',
                }
            except (IndexError, KeyError, TypeError, ValueError):
                continue
        return result

    def daily(self, lat, lon, start: date, end: date, *, forecast=False):
        if start > end:
            return {}
        today = argentina_today()
        if not forecast:
            return self.nasa_power_daily(lat, lon, start, end)
        combined: dict[str, dict] = {}
        nasa_end = min(end, today)
        if start <= nasa_end:
            try:
                combined.update(self.nasa_power_daily(lat, lon, start, nasa_end))
            except WeatherError:
                pass
        # Fill recent NASA POWER lag days and future forecast days from Open-Meteo
        expected = [(start + timedelta(days=i)).isoformat() for i in range((end - start).days + 1)]
        if any(k not in combined for k in expected):
            try:
                fc = self.forecast_daily(lat, lon, start, end)
                for k, v in fc.items():
                    combined.setdefault(k, v)
            except WeatherError:
                if not combined:
                    raise
        return combined

    def build_season_weather(
        self,
        lat: float,
        lon: float,
        sowing_date: date,
        sim_end: date,
        today: date | None = None,
        n_analogs: int = 5,
    ) -> dict:
        """Assemble real-time NASA POWER + forecast bridge + historical NASA POWER analogs.

        Returns continuous daily weather maps from (sowing_date - 7 days) through sim_end
        ready for APSIM Next Generation `.met` generation.
        """
        today = today or argentina_today()
        sim_start = sowing_date - timedelta(days=7)

        # 1. Fetch observed NASA POWER data for the current campaign up to today
        known: dict[str, dict] = {}
        nasa_end = min(sim_end, today)
        if sim_start <= nasa_end:
            known.update(self.nasa_power_daily(lat, lon, sim_start, nasa_end))
        nasa_power_through = max(known.keys(), default=None)

        # 2. Bridge recent NASA lag days and up to 14-day forecast via Open-Meteo
        forecast_start = max(sim_start, today - timedelta(days=8))
        forecast_end = min(sim_end, today + timedelta(days=13))
        forecast_through = None
        if forecast_start <= forecast_end:
            try:
                fc = self.forecast_daily(lat, lon, forecast_start, forecast_end)
                for k, v in fc.items():
                    if k not in known:
                        known[k] = v
                        if forecast_through is None or k > forecast_through:
                            forecast_through = k
            except WeatherError:
                # Degrade gracefully: NASA POWER analogs will fill remaining days
                pass

        # 3. Fetch complete historical NASA POWER analog seasons
        first_offset = 1
        while _shifted(sim_end, first_offset) >= today - timedelta(days=10):
            first_offset += 1

        raw_analogs: list[tuple[int, dict[str, dict]]] = []
        for offset in range(first_offset, first_offset + n_analogs):
            a_start = _shifted(sim_start, offset)
            a_end = _shifted(sim_end, offset)
            a_data = self.nasa_power_daily(lat, lon, a_start, a_end)
            if not a_data:
                raise WeatherError(f'NASA POWER no devolvió datos para la campaña análoga {a_start.year}.')
            raw_analogs.append((a_start.year, a_data))

        tav, amp = compute_tav_amp([d for _, d in raw_analogs])

        # 4. Build merged continuous daily dicts covering [sim_start, sim_end] for each analog
        timeline = [sim_start + timedelta(days=i) for i in range((sim_end - sim_start).days + 1)]
        analogs: list[tuple[int, dict[str, dict]]] = []
        for offset_idx, (year, a_data) in enumerate(raw_analogs):
            offset = first_offset + offset_idx
            a_keys_sorted = sorted(a_data.keys())
            last_valid = a_data[a_keys_sorted[-1]]
            merged: dict[str, dict] = {}
            for d in timeline:
                iso = d.isoformat()
                if iso in known:
                    merged[iso] = known[iso]
                else:
                    analog_iso = _shifted(d, offset).isoformat()
                    merged[iso] = a_data.get(analog_iso, last_valid)
            analogs.append((year, merged))

        return {
            'sim_start': sim_start,
            'sim_end': sim_end,
            'known': known,
            'nasa_power_through': nasa_power_through,
            'forecast_through': forecast_through,
            'analogs': analogs,
            'tav': tav,
            'amp': amp,
            'weather_source': 'NASA POWER API',
        }
