"""Transparent experimental water-balance scenarios, NOT a trained yield model."""
from datetime import date, timedelta
from statistics import mean, median
from .weather import WeatherError
from .clock import argentina_today

MODEL_VERSION = 'water-scenarios-0.1.0'


def shifted(d, years):
    try:
        return d.replace(year=d.year - years)
    except ValueError:
        return d.replace(year=d.year - years, day=28)


def water_score(days, capacity, initial):
    storage = capacity * initial / 100
    stress = heat = weights = 0.0
    for i, weather in enumerate(days):
        progress = i / len(days)
        kc = 0.4 if progress < 0.15 else (0.8 if progress < 0.35 else (1.15 if progress < 0.8 else 0.6))
        weight = 2 if 0.4 <= progress <= 0.8 else 1
        demand = max(0.1, kc * weather['et0'])
        available = min(capacity, storage + weather['rain'] * 0.85)
        actual = min(demand, available)
        storage = max(0, available - actual)
        stress += weight * (1 - actual / demand)
        heat += weight * min(1, max(0, weather['tmax'] - 35) / 10)
        weights += weight
    return max(0.1, 1 - 0.85 * stress / weights - 0.15 * heat / weights)


def predict(field, geometry, weather, today=None):
    today = today or argentina_today()
    start = field.sowing_date
    end = start + timedelta(days=field.cycle_days - 1)
    if start > today + timedelta(days=365):
        raise ValueError('La fecha de siembra no puede superar un año desde hoy.')
    timeline = [start + timedelta(days=i) for i in range(field.cycle_days)]
    lat, lon = geometry['latitude'], geometry['longitude']
    # Analog seasons must have ended before the recent archive window.
    first_offset = 1
    while shifted(end, first_offset) >= today - timedelta(days=7):
        first_offset += 1
    analogs, analog_years = [], []
    for offset in range(first_offset, first_offset + 5):
        data = weather.daily(lat, lon, shifted(start, offset), shifted(end, offset))
        keys = [shifted(d, offset).isoformat() for d in timeline]
        if any(k not in data for k in keys):
            raise WeatherError('Faltan datos en una campaña climática de referencia. No se generó una estimación.')
        analogs.append([data[k] for k in keys])
        analog_years.append(shifted(start, offset).year)
    known = {}
    archive_end = min(end, today - timedelta(days=6))
    if start <= archive_end:
        known.update(weather.daily(lat, lon, start, archive_end))
    recent_start = max(start, today - timedelta(days=5))
    recent_end = min(end, today + timedelta(days=13))
    if recent_start <= recent_end:
        known.update(weather.daily(lat, lon, recent_start, recent_end, forecast=True))
    past = [d for d in timeline if d < today]
    if any(d.isoformat() not in known for d in past):
        raise WeatherError('La serie climática transcurrida está incompleta. Se conserva la última estimación válida.')
    expected_known = [d for d in timeline if d <= today + timedelta(days=13)]
    if any(d.isoformat() not in known for d in expected_known):
        raise WeatherError('El pronóstico meteorológico está incompleto. Reintentá más tarde.')
    soy = [h.yield_t_ha for h in field.history if h.crop == 'soja']
    baseline = mean(soy) if soy else field.baseline_t_ha
    base_scores = [water_score(a, field.soil_capacity_mm, field.initial_water_pct) for a in analogs]
    reference = max(0.1, mean(base_scores))
    scenarios = []
    for analog in analogs:
        merged = [known.get(d.isoformat(), analog[i]) for i, d in enumerate(timeline)]
        score = water_score(merged, field.soil_capacity_mm, field.initial_water_pct)
        scenarios.append(max(0, min(10, baseline * min(1.5, max(0.2, score / reference)))))
    estimate = median(scenarios)
    # Structural uncertainty floor: never claim confidence from convergence alone.
    uncertainty = max(0.25, estimate * (0.18 if len(soy) >= 3 else 0.30))
    low, high = max(0, min(scenarios) - uncertainty), max(scenarios) + uncertainty
    elapsed = min(field.cycle_days, max(0, (today - start).days))
    fraction = elapsed / field.cycle_days
    stage = 'Antes de la siembra' if today < start else ('Ciclo estimado completo' if today > end else ('Desarrollo inicial' if fraction < .35 else ('Período reproductivo aproximado' if fraction < .8 else 'Maduración aproximada')))
    past_weather = [known[d.isoformat()] for d in past]
    campaign_year = start.year if start.month >= 7 else start.year - 1
    return {
        'as_of': today.isoformat(), 'model_version': MODEL_VERSION,
        'campaign': f'{campaign_year}/{str(campaign_year + 1)[-2:]}',
        'yield_t_ha': round(estimate, 2), 'low_t_ha': round(low, 2), 'high_t_ha': round(high, 2),
        'production_t': round(estimate * geometry['usable_ha'], 1),
        'baseline_t_ha': round(baseline, 2), 'baseline_source': 'Promedio de soja del lote' if soy else 'Referencia ingresada',
        'soy_history_count': len(soy), 'elapsed_days': elapsed, 'cycle_days': field.cycle_days,
        'stage': stage, 'expected_end': end.isoformat(),
        'past_days': len(past), 'rain_mm': round(sum(w['rain'] for w in past_weather), 1),
        'et0_mm': round(sum(w['et0'] for w in past_weather), 1),
        'analog_years': analog_years, 'scenario_yields': [round(s, 2) for s in scenarios],
        'historical_through': min(end, today - timedelta(days=1)).isoformat() if past else None,
        'forecast_through': recent_end.isoformat() if recent_start <= recent_end else None,
        'next_update': (today + timedelta(days=7)).isoformat() if today <= end else None,
        'warning': 'Modelo experimental sin validación local. El rango expresa escenarios y un margen heurístico; no es un intervalo de confianza. No incorpora satélites, plagas, nutrición ni anegamiento.',
    }
