from datetime import date, timedelta
import json
import math
from pathlib import Path
import httpx
import pytest
from app.apsim import (
    build_apsimx,
    calibrate_soil_node,
    discover_apsim,
    format_apsim_date,
    translate_stage,
    write_met_file,
)
from app.domain import FieldInput, field_geometry
from app.engine import predict
from app.weather import (
    NASA_POWER_ENDPOINT,
    WeatherClient,
    compute_tav_amp,
    extraterrestrial_radiation,
    fao56_et0,
    hargreaves_radiation,
)
from tests.test_app import rectangle


def _sample_nasa_payload(start: date, days: int, missing_radn_last: int = 1):
    params = {
        'T2M_MAX': {},
        'T2M_MIN': {},
        'PRECTOTCORR': {},
        'ALLSKY_SFC_SW_DWN': {},
        'WS2M': {},
        'RH2M': {},
    }
    for i in range(days):
        d = start + timedelta(days=i)
        k = d.strftime('%Y%m%d')
        params['T2M_MAX'][k] = 30.0
        params['T2M_MIN'][k] = 17.5
        params['PRECTOTCORR'][k] = 4.2 if i % 4 == 0 else 0.0
        params['ALLSKY_SFC_SW_DWN'][k] = -999.0 if i >= days - missing_radn_last else 22.5
        params['WS2M'][k] = 2.8
        params['RH2M'][k] = 58.0
    # Add an entirely missing day (-999) to ensure it is skipped cleanly
    miss = (start + timedelta(days=days)).strftime('%Y%m%d')
    for key in params:
        params[key][miss] = -999.0
    return {'properties': {'parameter': params}}


def test_fao56_and_hargreaves_physics():
    ra = extraterrestrial_radiation(-33.04, 355)
    assert 35.0 < ra < 46.0
    rs = hargreaves_radiation(-33.04, 355, 31.0, 17.0)
    assert 15.0 < rs < 30.0
    et0 = fao56_et0(-33.04, 355, 31.0, 17.0, rs, 2.5, 55.0)
    assert 3.0 < et0 < 9.0


def test_nasa_power_parsing_handles_fill_and_caches(tmp_path, monkeypatch):
    calls = []
    start = date(2024, 1, 1)
    payload = _sample_nasa_payload(start, 5, missing_radn_last=1)
    original = httpx.Client

    def handler(request):
        calls.append(str(request.url))
        assert str(request.url).startswith(NASA_POWER_ENDPOINT)
        return httpx.Response(200, json=payload)

    monkeypatch.setattr('app.weather.httpx.Client', lambda **kwargs: original(transport=httpx.MockTransport(handler)))
    client = WeatherClient(tmp_path)
    first = client.nasa_power_daily(-33.04, -61.42, start, start + timedelta(days=5))
    assert len(first) == 5
    # Last valid day had -999 radiation, so it falls back to Hargreaves
    last_day = (start + timedelta(days=4)).isoformat()
    assert first[last_day]['radn_source'] == 'hargreaves'
    assert first[last_day]['radn'] > 1.0
    assert first[last_day]['et0'] > 0.5
    assert first[start.isoformat()]['radn_source'] == 'nasa_power'
    # Historical request is cached on disk
    second = client.nasa_power_daily(-33.04, -61.42, start, start + timedelta(days=5))
    assert len(second) == 5
    assert len(calls) == 1


def test_compute_tav_amp():
    data = {
        '2024-01-15': {'tmax': 31.0, 'tmin': 19.0},
        '2024-07-15': {'tmax': 15.0, 'tmin': 5.0},
    }
    tav, amp = compute_tav_amp([data])
    assert tav == pytest.approx(17.5, abs=0.1)
    assert amp == pytest.approx(15.0, abs=0.1)


def test_format_apsim_date_is_english_and_stage_translation():
    assert format_apsim_date(date(2026, 1, 5)) == '5-jan'
    assert format_apsim_date(date(2026, 11, 1)) == '1-nov'
    assert format_apsim_date(date(2026, 12, 19)) == '19-dec'
    assert 'Floración' in translate_stage('Flowering')
    assert 'Madurez' in translate_stage('Maturity')
    assert 'vegetativo' in translate_stage('', 3.67).lower()
    assert 'R3–R4' in translate_stage(None, 5.2)


def test_write_met_file_sanitizes_values(tmp_path):
    met_path = tmp_path / 'test.met'
    day_map = {
        '2026-11-01': {'tmax': 20.0, 'tmin': 21.0, 'radn': -1.0, 'rain': -5.0},
        '2026-11-02': {'tmax': 28.5, 'tmin': 15.0, 'radn': 22.3, 'rain': 12.4},
    }
    write_met_file(met_path, -33.04, -61.42, 17.5, 13.0, date(2026, 11, 1), date(2026, 11, 2), day_map)
    text = met_path.read_text(encoding='utf-8')
    assert 'Latitude = -33.04' in text
    assert 'tav = 17.5 (oC)' in text
    lines = [l.strip() for l in text.splitlines() if l.strip().startswith('2026')]
    assert len(lines) == 2
    parts0 = [float(x) for x in lines[0].split()]
    # Sanitized: radn >= 0.5, maxt >= mint + 0.5, rain >= 0
    assert parts0[2] >= 0.5
    assert parts0[3] >= parts0[4] + 0.5
    assert parts0[5] >= 0.0


def test_calibrate_soil_and_build_apsimx(tmp_path):
    info = discover_apsim()
    if not info['available']:
        pytest.skip('APSIM Next Generation not installed in this environment')
    field = FieldInput(
        name='Lote Test',
        geometry=rectangle(),
        sowing_date=date(2026, 11, 1),
        cultivar='Generic_MG5',
        row_spacing_mm=520,
        plant_density=34,
        soil_capacity_mm=180,
        initial_water_pct=70,
    )
    met1 = tmp_path / 'a1.met'
    met1.write_text('dummy', encoding='utf-8')
    out = tmp_path / 'run.apsimx'
    build_apsimx(
        info['template'],
        [{'year': 2021, 'sim_start': date(2026, 10, 25), 'sim_end': date(2027, 5, 15), 'met_path': met1}],
        field,
        out,
    )
    data = json.loads(out.read_text(encoding='utf-8'))
    sims = [c for c in data['Children'] if 'Simulation' in c.get('$type', '')]
    assert len(sims) == 1
    assert sims[0]['Name'] == 'Analog_2021'
    paddock = next(c for c in sims[0]['Children'] if c['Name'] == 'Field')
    sow = next(c for c in paddock['Children'] if c['Name'] == 'Sow using a variable rule')
    params = {p['Key']: p['Value'] for p in sow['Parameters']}
    assert params['CultivarName'] == 'Generic_MG5'
    assert params['StartDate'] == '1-nov'
    assert params['Population'] == '34.0'
    assert params['RowSpacing'] == '520.0'
    daily_report = next(c for c in paddock['Children'] if c['Name'] == 'DailyReport')
    assert '[Clock].EndOfDay' in daily_report['EventNames']


def test_engine_uses_apsim_nasa_power_mode():
    class MockWeather:
        evidence = ['snap-1']
        def build_season_weather(self, lat, lon, sowing_date, sim_end, today=None, n_analogs=5):
            return {
                'sim_start': sowing_date - timedelta(days=7),
                'sim_end': sim_end,
                'known': {},
                'nasa_power_through': '2026-12-16',
                'forecast_through': '2026-12-30',
                'analogs': [(2021, {})],
                'tav': 17.5,
                'amp': 13.0,
            }

    class MockApsim:
        available = True
        version = '2026.12.8148.0'
        def run_ensemble(self, field, geometry, bundle, today):
            return {
                'as_of': today.isoformat(),
                'model_version': 'apsim-ng-2026.12.8148.0',
                'campaign': '2026/27',
                'yield_t_ha': 3.85,
                'low_t_ha': 3.2,
                'high_t_ha': 4.4,
                'production_t': 354.8,
                'baseline_t_ha': 3.0,
                'baseline_source': 'Referencia ingresada',
                'soy_history_count': 0,
                'elapsed_days': 48,
                'cycle_days': 150,
                'stage': 'Desarrollo vegetativo',
                'expected_end': '2027-03-31',
                'past_days': 48,
                'rain_mm': 180.0,
                'et0_mm': 210.0,
                'radn_mj_m2': 980.0,
                'analog_years': [2021],
                'scenario_yields': [3.85],
                'historical_through': '2026-12-16',
                'nasa_power_through': '2026-12-16',
                'forecast_through': '2026-12-30',
                'next_update': '2026-12-20',
                'warning': 'Test warning',
                'apsim': {'version': '2026.12.8148.0', 'lai': 2.4},
            }

    f = FieldInput(name='Lote Real', geometry=rectangle(), sowing_date=date(2026, 11, 1))
    res = predict(f, field_geometry(f.geometry), MockWeather(), date(2026, 12, 19), apsim=MockApsim())
    assert res['prediction_mode'] == 'apsim_nasa_power'
    assert res['weather_source'] == 'NASA POWER API'
    assert res['yield_t_ha'] == 3.85
    assert res['apsim']['lai'] == 2.4
    assert res['weather_snapshots'] == ['snap-1']
