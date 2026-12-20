"""APSIM Next Generation (Models.exe) runner for real-time soybean yield prediction."""
import copy
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import subprocess
import uuid
from datetime import date, timedelta
from pathlib import Path
from statistics import mean, median

log = logging.getLogger('agrosoy.apsim')

MONTHS_EN = ('jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec')

CULTIVAR_LABELS = {
    'Generic_MG3': 'GM III (ciclo corto)',
    'Generic_MG4': 'GM IV (ciclo medio-corto)',
    'Generic_MG5': 'GM V (ciclo medio)',
    'Generic_MG6': 'GM VI (ciclo medio-largo)',
    'Generic_MG7': 'GM VII (ciclo largo)',
    'Generic_MG8': 'GM VIII (ciclo muy largo)',
}

STAGE_LABELS_ES = {
    'sowing': 'Siembra',
    'germination': 'Germinación',
    'emergence': 'Emergencia (VE)',
    'vegetative': 'Desarrollo vegetativo',
    'earlyflowering': 'Inicio de floración (R1–R2)',
    'startflowering': 'Floración (R1–R2)',
    'flowering': 'Floración (R1–R2)',
    'startpoddevelopment': 'Desarrollo de vainas (R3–R4)',
    'poddevelopment': 'Desarrollo de vainas (R3–R4)',
    'startgrainfilling': 'Inicio de llenado (R5)',
    'endcanopydevelopment': 'Llenado de grano (R5–R6)',
    'endpoddevelopment': 'Llenado pleno de grano (R6)',
    'grainfilling': 'Llenado de grano (R5–R6)',
    'endgrainfill': 'Fin de llenado (R6–R7)',
    'endgrainfilling': 'Fin de llenado (R6–R7)',
    'maturity': 'Madurez fisiológica (R7)',
    'harvestripe': 'Madurez de cosecha (R8)',
    'harvesting': 'Cosecha (R8)',
    'out': 'Fuera de cultivo',
}

NUMERIC_STAGE_ES = [
    (11.0, 'HarvestRipe', 'Madurez de cosecha (R8)'),
    (10.0, 'Maturity', 'Madurez fisiológica (R7)'),
    (9.0, 'EndGrainFill', 'Fin de llenado (R6–R7)'),
    (8.0, 'EndPodDevelopment', 'Llenado pleno de grano (R6)'),
    (7.0, 'EndCanopyDevelopment', 'Llenado de grano (R5–R6)'),
    (6.0, 'StartGrainFilling', 'Inicio de llenado (R5)'),
    (5.0, 'StartPodDevelopment', 'Desarrollo de vainas (R3–R4)'),
    (4.0, 'StartFlowering', 'Floración (R1–R2)'),
    (3.0, 'Emergence', 'Desarrollo vegetativo (VE–Vn)'),
    (2.0, 'Germination', 'Germinación'),
    (1.0, 'Sowing', 'Siembra'),
]


class ApsimError(Exception):
    pass


def format_apsim_date(d: date) -> str:
    """Format a date as d-mmm in English regardless of OS locale (e.g. 1-nov)."""
    return f'{d.day}-{MONTHS_EN[d.month - 1]}'


def stage_from_numeric(stage_num: float | None) -> tuple[str | None, str]:
    if stage_num is None or not math.isfinite(stage_num) or stage_num <= 0:
        return None, 'Sin etapa reportada'
    for threshold, raw_name, label_es in NUMERIC_STAGE_ES:
        if stage_num >= threshold:
            return raw_name, label_es
    return None, 'Antes de la siembra'


def translate_stage(stage_name: str | None, stage_num: float | None = None) -> str:
    if stage_name:
        key = re.sub(r'[^a-z]', '', stage_name.lower())
        if key:
            return STAGE_LABELS_ES.get(key, stage_name)
    if stage_num is not None:
        return stage_from_numeric(stage_num)[1]
    return 'Sin etapa reportada'


def _extract_version(models_exe: Path) -> str | None:
    parent_name = models_exe.parent.parent.name
    match = re.search(r'(\d+\.\d+\.\d+\.\d+)', parent_name)
    if match:
        return match.group(1)
    try:
        proc = subprocess.run([str(models_exe), '--version'], capture_output=True, text=True, timeout=15)
        out = (proc.stdout or proc.stderr or '').strip()
        m = re.search(r'(\d+\.\d+\.\d+\.\d+)', out)
        return m.group(1) if m else (out.splitlines()[0] if out else None)
    except (OSError, subprocess.SubprocessError):
        return None


def discover_apsim() -> dict:
    """Locate APSIM Next Generation Models executable and Soybean.apsimx template."""
    candidates: list[Path] = []
    env_path = os.getenv('APSIM_MODELS_PATH')
    if env_path:
        candidates.append(Path(env_path))
    which_models = shutil.which('Models')
    if which_models:
        candidates.append(Path(which_models))
    win_root = Path('C:/Program Files')
    if win_root.exists():
        candidates.extend(sorted(win_root.glob('APSIM*/bin/Models.exe'), reverse=True))
    candidates.extend([Path('/usr/local/bin/Models'), Path('/opt/apsim/bin/Models')])

    for exe in candidates:
        if not exe.exists() or not exe.is_file():
            continue
        template = exe.parent.parent / 'Examples' / 'Soybean.apsimx'
        if not template.exists():
            alt = Path(os.getenv('APSIM_TEMPLATE_PATH', ''))
            if alt.is_file():
                template = alt
            else:
                continue
        return {
            'available': True,
            'models_exe': exe,
            'template': template,
            'version': _extract_version(exe),
        }
    return {'available': False, 'models_exe': None, 'template': None, 'version': None}


def _find_child(node: dict, name: str) -> dict | None:
    for child in node.get('Children') or []:
        if child.get('Name') == name:
            return child
    return None


def _find_all_type(node: dict, type_substr: str) -> list[dict]:
    found = []
    if type_substr in (node.get('$type') or ''):
        found.append(node)
    for child in node.get('Children') or []:
        found.extend(_find_all_type(child, type_substr))
    return found


def write_met_file(
    path: Path,
    lat: float,
    lon: float,
    tav: float,
    amp: float,
    start: date,
    end: date,
    day_map: dict[str, dict],
) -> None:
    """Write a sanitized APSIM .met weather file for [start, end]."""
    lines = [
        '!Generated by AgroSoyYield from NASA POWER API (community=AG)',
        f'Latitude = {round(lat, 5)}',
        f'Longitude = {round(lon, 5)}',
        f'tav = {round(float(tav), 2)} (oC)',
        f'amp = {round(max(2.0, float(amp)), 2)} (oC)',
        '',
        '  year    day     radn    maxt    mint    rain',
        '    ()     () (MJ/m^2)    (oC)    (oC)    (mm)',
    ]
    sorted_keys = sorted(day_map.keys())
    if not sorted_keys:
        raise ApsimError('No hay registros climáticos para escribir el archivo .met de APSIM.')
    fallback = day_map[sorted_keys[0]]
    current = start
    while current <= end:
        iso = current.isoformat()
        row = day_map.get(iso, fallback)
        fallback = row
        tmax = float(row.get('tmax', 25.0))
        tmin = float(row.get('tmin', 15.0))
        radn = float(row.get('radn', 18.0))
        rain = float(row.get('rain', 0.0))
        if not math.isfinite(tmax):
            tmax = 25.0
        if not math.isfinite(tmin):
            tmin = 15.0
        if tmax < tmin + 0.5:
            tmax = tmin + 0.5
        if not math.isfinite(radn) or radn < 0.5:
            radn = 15.0
        if not math.isfinite(rain) or rain < 0.0:
            rain = 0.0
        doy = current.timetuple().tm_yday
        lines.append(f'{current.year:6d} {doy:6d} {radn:8.2f} {tmax:7.2f} {tmin:7.2f} {rain:7.2f}')
        current += timedelta(days=1)
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


def calibrate_soil_node(soil_node: dict, soil_capacity_mm: float, initial_water_pct: float) -> None:
    """Scale APSIM soil profile PAWC to match soil_capacity_mm and set initial water."""
    physical = _find_child(soil_node, 'Physical')
    water = _find_child(soil_node, 'Water')
    if not physical or not water:
        raise ApsimError('El template de suelo APSIM no contiene nodos Physical/Water.')
    soy_soil = _find_child(physical, 'SoybeanSoil')
    if not soy_soil:
        raise ApsimError('El template de suelo APSIM no contiene el nodo SoybeanSoil.')

    thickness = [float(x) for x in physical['Thickness']]
    ll15 = [float(x) for x in physical['LL15']]
    dul = [float(x) for x in physical['DUL']]
    sat = [float(x) for x in physical['SAT']]
    air_dry = [float(x) for x in physical['AirDry']]
    ll_crop = [float(x) for x in soy_soil['LL']]

    raw_pawc = sum(max(0.01, dul[i] - ll_crop[i]) * thickness[i] for i in range(len(thickness)))
    scale = float(soil_capacity_mm) / max(1.0, raw_pawc)

    new_air_dry, new_ll15, new_ll, new_dul, new_sat = [], [], [], [], []
    for i in range(len(thickness)):
        # Keep baseline LL around template value, scaled PAWC adjusts DUL safely
        base_ll15 = max(0.05, min(0.45, ll15[i]))
        base_ll = max(base_ll15, min(0.48, ll_crop[i]))
        pawc_i = max(0.01, dul[i] - ll_crop[i]) * scale
        d = max(base_ll + 0.02, min(0.55, base_ll + pawc_i))
        # Ensure LL15 stays well below DUL
        l15 = min(base_ll15, d - 0.02)
        l15 = max(0.05, l15)
        l_crop = max(l15, min(base_ll, d - 0.015))
        ad = max(0.03, min(l15, air_dry[i]))
        s = min(0.62, max(d + 0.05, sat[i]))
        new_air_dry.append(round(ad, 4))
        new_ll15.append(round(l15, 4))
        new_ll.append(round(l_crop, 4))
        new_dul.append(round(d, 4))
        new_sat.append(round(s, 4))

    physical['AirDry'] = new_air_dry
    physical['LL15'] = new_ll15
    physical['DUL'] = new_dul
    physical['SAT'] = new_sat
    soy_soil['LL'] = new_ll

    frac = max(0.0, min(1.0, float(initial_water_pct) / 100.0))
    init_vals = [round(new_ll15[i] + (new_dul[i] - new_ll15[i]) * frac, 4) for i in range(len(thickness))]
    water['Thickness'] = thickness
    water['InitialValues'] = init_vals
    water['InitialPAWmm'] = round(
        sum(max(0.0, init_vals[i] - new_ll15[i]) * thickness[i] for i in range(len(thickness))), 2
    )
    water['RelativeTo'] = 'LL15'


def _set_manager_params(node: dict, updates: dict[str, str]) -> None:
    params = node.setdefault('Parameters', [])
    by_key = {p['Key']: p for p in params if isinstance(p, dict) and 'Key' in p}
    for key, val in updates.items():
        if key in by_key:
            by_key[key]['Value'] = str(val)
        else:
            params.append({'Key': key, 'Value': str(val)})


def build_apsimx(template_path: Path, scenarios: list[dict], field, output_path: Path) -> None:
    """Build a multi-simulation .apsimx file cloning the base Soybean simulation."""
    root = json.loads(template_path.read_text(encoding='utf-8'))
    children = root.get('Children') or []
    base_sim = next((c for c in children if 'Models.Core.Simulation' in (c.get('$type') or '')), None)
    datastore = next((c for c in children if 'DataStore' in (c.get('$type') or '')), None)
    if base_sim is None:
        raise ApsimError('El archivo Soybean.apsimx no contiene una simulación base.')

    sow_str = format_apsim_date(field.sowing_date)
    new_simulations: list[dict] = []
    for scenario in scenarios:
        sim = copy.deepcopy(base_sim)
        sim['Name'] = f"Analog_{scenario['year']}"
        # Remove unused Graph nodes for faster headless runs
        sim['Children'] = [c for c in (sim.get('Children') or []) if 'Graph' not in (c.get('$type') or '')]

        clock = _find_child(sim, 'Clock')
        weather = _find_child(sim, 'Weather')
        paddock = _find_child(sim, 'Field')
        if not clock or not weather or not paddock:
            raise ApsimError('La simulación base de APSIM carece de Clock, Weather o Field.')

        clock['Start'] = f"{scenario['sim_start'].isoformat()}T00:00:00"
        clock['End'] = f"{scenario['sim_end'].isoformat()}T00:00:00"
        weather['FileName'] = str(Path(scenario['met_path']).resolve())

        soil = _find_child(paddock, 'Soil')
        if not soil:
            raise ApsimError('No se encontró el nodo Soil dentro de Field.')
        calibrate_soil_node(soil, field.soil_capacity_mm, field.initial_water_pct)

        sow_node = _find_child(paddock, 'Sow using a variable rule')
        if not sow_node:
            raise ApsimError('No se encontró la regla de siembra en Soybean.apsimx.')
        _set_manager_params(
            sow_node,
            {
                'Crop': 'Soybean',
                'StartDate': sow_str,
                'EndDate': sow_str,
                'MinESW': '-1.0',
                'MinRain': '-1.0',
                'RainDays': '1',
                'CultivarName': field.cultivar,
                'SowingDepth': '40.0',
                'RowSpacing': str(float(field.row_spacing_mm)),
                'Population': str(float(field.plant_density)),
            },
        )

        # Ensure harvest Report outputs key metrics
        report = _find_child(paddock, 'Report')
        if report:
            report['VariableNames'] = [
                '[Clock].Today',
                '[Soybean].Phenology.Stage',
                '[Soybean].Phenology.CurrentStageName',
                '[Soybean].AboveGround.Wt',
                '[Soybean].Grain.Total.Wt*10 as Yield',
                '[Soybean].Grain.Number',
                '[Soybean].Grain.Size',
            ]
            report['EventNames'] = ['[Soybean].Harvesting']
            report['Enabled'] = True

        # Add DailyReport for real-time phenology, LAI, and biomass
        paddock['Children'] = [c for c in (paddock.get('Children') or []) if c.get('Name') != 'DailyReport']
        paddock['Children'].append(
            {
                '$type': 'Models.Report, Models',
                'VariableNames': [
                    '[Clock].Today',
                    '[Soybean].Phenology.Stage',
                    '[Soybean].Phenology.CurrentStageName',
                    '[Soybean].Leaf.LAI',
                    '[Soybean].AboveGround.Wt',
                    '[Soybean].Grain.Total.Wt*10 as GrainKgHa',
                ],
                'EventNames': ['[Clock].EndOfDay'],
                'GroupByVariableName': None,
                'Name': 'DailyReport',
                'ResourceName': None,
                'Enabled': True,
                'ReadOnly': False,
            }
        )
        new_simulations.append(sim)

    root['Children'] = new_simulations + ([datastore] if datastore else [])
    output_path.write_text(json.dumps(root, ensure_ascii=False), encoding='utf-8')


def _parse_iso_date(raw) -> str | None:
    if raw is None:
        return None
    s = str(raw).strip()
    return s[:10] if len(s) >= 10 else None


def _safe_float(val, default: float = 0.0) -> float:
    try:
        f = float(val)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _parse_apsim_db(db_path: Path, today: date, analog_years: list[int]) -> tuple[list[dict], dict]:
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        tables = {r['name'] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        if 'Report' not in tables or '_Simulations' not in tables:
            raise ApsimError('La base de resultados de APSIM no contiene las tablas Report/_Simulations.')

        sim_map = {r['ID']: r['Name'] for r in conn.execute('SELECT ID, Name FROM _Simulations').fetchall()}
        harvest_rows = conn.execute('SELECT * FROM Report').fetchall()
        daily_rows = conn.execute('SELECT * FROM DailyReport').fetchall() if 'DailyReport' in tables else []
    finally:
        conn.close()

    # Harvest results per simulation
    harvest_by_year: dict[int, dict] = {}
    for row in harvest_rows:
        sim_name = sim_map.get(row['SimulationID'], '')
        match = re.search(r'(\d{4})', sim_name)
        year = int(match.group(1)) if match else None
        if year is None:
            continue
        keys = row.keys()
        yield_kg_ha = _safe_float(row['Yield']) if 'Yield' in keys else 0.0
        ag_wt_gm2 = _safe_float(row['Soybean.AboveGround.Wt']) if 'Soybean.AboveGround.Wt' in keys else 0.0
        grain_num = _safe_float(row['Soybean.Grain.Number']) if 'Soybean.Grain.Number' in keys else 0.0
        grain_size = _safe_float(row['Soybean.Grain.Size']) if 'Soybean.Grain.Size' in keys else 0.0
        h_date = _parse_iso_date(row['Clock.Today']) if 'Clock.Today' in keys else None
        harvest_by_year[year] = {
            'year': year,
            'yield_t_ha': round(max(0.0, yield_kg_ha / 1000.0), 3),
            'harvest_biomass_t_ha': round(max(0.0, ag_wt_gm2 / 100.0), 2),
            'grain_number': round(grain_num, 1),
            'grain_size_g': round(grain_size, 4),
            'harvest_date': h_date,
        }

    # If a scenario did not trigger Harvesting (e.g. cycle still filling at sim_end),
    # fall back to the latest DailyReport grain weight for that scenario.
    daily_by_year: dict[int, list[dict]] = {}
    for row in daily_rows:
        sim_name = sim_map.get(row['SimulationID'], '')
        match = re.search(r'(\d{4})', sim_name)
        year = int(match.group(1)) if match else None
        if year is None:
            continue
        keys = row.keys()
        d_str = _parse_iso_date(row['Clock.Today']) if 'Clock.Today' in keys else None
        if not d_str:
            continue
        daily_by_year.setdefault(year, []).append(
            {
                'date': d_str,
                'stage': row['Soybean.Phenology.CurrentStageName'] if 'Soybean.Phenology.CurrentStageName' in keys else None,
                'stage_num': _safe_float(row['Soybean.Phenology.Stage']) if 'Soybean.Phenology.Stage' in keys else 0.0,
                'lai': max(0.0, _safe_float(row['Soybean.Leaf.LAI']) if 'Soybean.Leaf.LAI' in keys else 0.0),
                'biomass_t_ha': max(0.0, (_safe_float(row['Soybean.AboveGround.Wt']) if 'Soybean.AboveGround.Wt' in keys else 0.0) / 100.0),
                'grain_t_ha': max(0.0, (_safe_float(row['GrainKgHa']) if 'GrainKgHa' in keys else 0.0) / 1000.0),
            }
        )

    scenario_results: list[dict] = []
    for year in analog_years:
        if year in harvest_by_year:
            scenario_results.append(harvest_by_year[year])
        elif daily_by_year.get(year):
            last = max(daily_by_year[year], key=lambda r: r['date'])
            scenario_results.append(
                {
                    'year': year,
                    'yield_t_ha': round(last['grain_t_ha'], 3),
                    'harvest_biomass_t_ha': round(last['biomass_t_ha'], 2),
                    'grain_number': 0.0,
                    'grain_size_g': 0.0,
                    'harvest_date': last['date'],
                }
            )

    if not scenario_results:
        raise ApsimError('APSIM no generó resultados de rendimiento para ningún escenario climático.')

    # Real-time biophysical snapshot at today (or closest date <= today)
    today_iso = today.isoformat()
    snapshots = []
    for year in analog_years:
        candidates = [r for r in daily_by_year.get(year, []) if r['date'] <= today_iso]
        if candidates:
            snapshots.append(max(candidates, key=lambda r: r['date']))
    if snapshots:
        lead = max(snapshots, key=lambda r: r['stage_num'])
        raw_stage = (lead['stage'] or '').strip()
        stage_num = lead['stage_num']
        if not raw_stage:
            raw_stage, stage_label = stage_from_numeric(stage_num)
        else:
            stage_label = translate_stage(raw_stage, stage_num)
        rt = {
            'phenology_stage_raw': raw_stage,
            'phenology_stage_num': round(stage_num, 2),
            'stage': stage_label,
            'lai': round(median(s['lai'] for s in snapshots), 2),
            'biomass_t_ha': round(median(s['biomass_t_ha'] for s in snapshots), 2),
            'grain_t_ha': round(median(s['grain_t_ha'] for s in snapshots), 2),
        }
    else:
        rt = {
            'phenology_stage_raw': None,
            'phenology_stage_num': 0.0,
            'stage': 'Antes de la siembra',
            'lai': 0.0,
            'biomass_t_ha': 0.0,
            'grain_t_ha': 0.0,
        }
    return scenario_results, rt


class ApsimRunner:
    def __init__(self, work_dir: Path, models_exe: Path | None = None, template: Path | None = None, version: str | None = None):
        self.work_dir = Path(work_dir)
        if models_exe is None or template is None:
            info = discover_apsim()
            self.available = bool(info['available'])
            self.models_exe = info['models_exe']
            self.template = info['template']
            self.version = info['version']
        else:
            self.models_exe = Path(models_exe)
            self.template = Path(template)
            self.version = version
            self.available = self.models_exe.is_file() and self.template.is_file()

    def run_ensemble(self, field, geometry: dict, weather_bundle: dict, today: date) -> dict:
        if not self.available or not self.models_exe or not self.template:
            raise ApsimError('APSIM Next Generation no está disponible en este servidor.')

        sim_start: date = weather_bundle['sim_start']
        # Give APSIM enough horizon to reach physiological maturity even for longer maturity groups
        sim_end: date = weather_bundle['sim_end']
        lat = float(geometry['latitude'])
        lon = float(geometry['longitude'])
        tav = float(weather_bundle['tav'])
        amp = float(weather_bundle['amp'])
        analogs: list[tuple[int, dict]] = weather_bundle['analogs']

        run_dir = self.work_dir / str(uuid.uuid4())
        run_dir.mkdir(parents=True, exist_ok=True)
        try:
            scenarios = []
            analog_years = []
            for year, day_map in analogs:
                met_path = run_dir / f'analog_{year}.met'
                write_met_file(met_path, lat, lon, tav, amp, sim_start, sim_end, day_map)
                scenarios.append(
                    {
                        'year': year,
                        'sim_start': sim_start,
                        'sim_end': sim_end,
                        'met_path': met_path,
                    }
                )
                analog_years.append(year)

            apsimx_path = run_dir / 'run.apsimx'
            build_apsimx(self.template, scenarios, field, apsimx_path)

            try:
                proc = subprocess.run(
                    [str(self.models_exe), str(apsimx_path)],
                    capture_output=True,
                    text=True,
                    timeout=180,
                    cwd=str(run_dir),
                )
            except subprocess.TimeoutExpired as exc:
                raise ApsimError('La simulación APSIM superó el tiempo máximo (180 s).') from exc
            except OSError as exc:
                raise ApsimError(f'No se pudo ejecutar Models.exe: {exc}') from exc

            db_path = apsimx_path.with_suffix('.db')
            if proc.returncode != 0 or not db_path.exists():
                detail = (proc.stderr or proc.stdout or '').strip()
                snippet = detail[-400:] if detail else f'código de salida {proc.returncode}'
                raise ApsimError(f'APSIM falló al ejecutar la simulación: {snippet}')

            scenario_results, rt = _parse_apsim_db(db_path, today, analog_years)
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)

        yields = [s['yield_t_ha'] for s in scenario_results]
        estimate = median(yields)
        spread = max(0.25, (max(yields) - min(yields)) * 0.5)
        low = max(0.0, min(yields) - max(0.2, estimate * 0.08))
        high = max(yields) + max(0.2, estimate * 0.08)

        soy_history = [h.yield_t_ha for h in field.history if h.crop == 'soja']
        baseline = mean(soy_history) if soy_history else field.baseline_t_ha
        expected_end = field.sowing_date + timedelta(days=field.cycle_days - 1)
        elapsed = min(field.cycle_days, max(0, (today - field.sowing_date).days))
        campaign_year = field.sowing_date.year if field.sowing_date.month >= 7 else field.sowing_date.year - 1

        # Accumulate past weather metrics from sowing through yesterday (or today if available)
        known = weather_bundle.get('known', {})
        past_end = min(expected_end, today - timedelta(days=1))
        rain_mm = et0_mm = radn_mj_m2 = 0.0
        past_days = 0
        if field.sowing_date <= past_end:
            cursor = field.sowing_date
            while cursor <= past_end:
                w = known.get(cursor.isoformat())
                if w:
                    rain_mm += float(w.get('rain', 0.0))
                    et0_mm += float(w.get('et0', 0.0))
                    radn_mj_m2 += float(w.get('radn', 0.0))
                    past_days += 1
                cursor += timedelta(days=1)

        # Simulated harvest date (median across scenarios that have one)
        h_dates = sorted(s['harvest_date'] for s in scenario_results if s.get('harvest_date'))
        sim_harvest_date = h_dates[len(h_dates) // 2] if h_dates else expected_end.isoformat()
        harvest_biomass = median(s['harvest_biomass_t_ha'] for s in scenario_results)

        stage = rt['stage']
        if today < field.sowing_date:
            stage = 'Antes de la siembra'
        elif today > expected_end and (not h_dates or today.isoformat() >= sim_harvest_date):
            stage = 'Ciclo completado (cosecha)'

        return {
            'as_of': today.isoformat(),
            'model_version': f'apsim-ng-{self.version or "unknown"}',
            'campaign': f'{campaign_year}/{str(campaign_year + 1)[-2:]}',
            'yield_t_ha': round(estimate, 2),
            'low_t_ha': round(low, 2),
            'high_t_ha': round(high, 2),
            'production_t': round(estimate * geometry['usable_ha'], 1),
            'baseline_t_ha': round(baseline, 2),
            'baseline_source': 'Promedio de soja del lote' if soy_history else 'Referencia ingresada',
            'soy_history_count': len(soy_history),
            'elapsed_days': elapsed,
            'cycle_days': field.cycle_days,
            'stage': stage,
            'expected_end': sim_harvest_date,
            'past_days': past_days,
            'rain_mm': round(rain_mm, 1),
            'et0_mm': round(et0_mm, 1),
            'radn_mj_m2': round(radn_mj_m2, 1),
            'analog_years': analog_years,
            'scenario_yields': [round(y, 2) for y in yields],
            'historical_through': weather_bundle.get('nasa_power_through'),
            'nasa_power_through': weather_bundle.get('nasa_power_through'),
            'forecast_through': weather_bundle.get('forecast_through'),
            'next_update': (today + timedelta(days=1)).isoformat() if today <= date.fromisoformat(sim_harvest_date) else None,
            'warning': (
                f'Simulación biofísica APSIM Next Generation ({self.version or "local"}) con clima diario '
                'de NASA POWER API y escenarios climáticos históricos. El rango refleja la variabilidad '
                f'entre campañas análogas (±{spread:.2f} t/ha) y no incluye daño por plagas, enfermedades, '
                'granizo, anegamiento ni deficiencias nutricionales fuera del modelo estándar.'
            ),
            'apsim': {
                'version': self.version,
                'cultivar': field.cultivar,
                'cultivar_label': CULTIVAR_LABELS.get(field.cultivar, field.cultivar),
                'row_spacing_mm': field.row_spacing_mm,
                'plant_density': field.plant_density,
                'lai': rt['lai'],
                'biomass_t_ha': rt['biomass_t_ha'],
                'grain_t_ha': rt['grain_t_ha'],
                'harvest_biomass_t_ha': round(harvest_biomass, 2),
                'simulated_harvest_date': sim_harvest_date,
                'phenology_stage_raw': rt['phenology_stage_raw'],
                'phenology_stage_num': rt.get('phenology_stage_num', 0.0),
                'scenarios': scenario_results,
            },
        }
