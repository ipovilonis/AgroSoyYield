"""Production orchestration: historical labels + past weather + real Sentinel-2.

The existing water-scenario estimator remains an explicit fallback. No data
from other producers is silently pooled and no synthetic label enters training.
"""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import logging
from pathlib import Path
from .apsim import ApsimError
from .clock import argentina_today
from .domain import field_geometry
from .learned import train_and_predict, MIN_SEASONS, LEARNER_VERSION
from .model import predict as predict_reference
from .satellite import SatelliteError
from .weather import WeatherError

log = logging.getLogger('agrosoy.engine')


def past_weather(client,geometry,start,end,today):
    rows={}
    archive_end=min(end,today-timedelta(days=6))
    if start<=archive_end:
        rows.update(client.daily(geometry['latitude'],geometry['longitude'],start,archive_end))
    recent_start=max(start,today-timedelta(days=5))
    if recent_start<=end:
        rows.update(client.daily(geometry['latitude'],geometry['longitude'],recent_start,end,forecast=True))
    keys=[(start+timedelta(days=i)).isoformat() for i in range((end-start).days+1)]
    if not keys or any(k not in rows for k in keys):
        raise WeatherError('Faltan días de clima para reconstruir una campaña.')
    return [rows[k] for k in keys]


def climate_feature(rows,cycle_days,capacity,initial):
    storage=capacity*initial/100
    deficit=heat=weight_sum=0.
    for i,w in enumerate(rows):
        progress=i/cycle_days
        kc=.4 if progress<.15 else (.8 if progress<.35 else (1.15 if progress<.8 else .6))
        weight=2 if .4<=progress<.8 else 1
        demand=max(.1,kc*w['et0'])
        available=min(capacity,storage+.85*w['rain'])
        consumption=min(available,demand)
        storage=max(0,available-consumption)
        deficit+=weight*(1-consumption/demand)
        heat+=weight*min(1,max(0,w['tmax']-35)/10)
        weight_sum+=weight
    return max(.1,1-.85*deficit/weight_sum-.15*heat/weight_sum)


def observe(satellite,geometry,start,end):
    if satellite is None:
        return {'observations':[],'rejected':[],'error':'Satélite desactivado por configuración.'}
    try:
        return satellite.series(geometry['interior'],geometry['crs'],max(start,end-timedelta(days=29)),end)
    except SatelliteError as exc:
        return {'observations':[],'rejected':[],'error':str(exc)}


def latest_usable(report,end):
    candidates=[o for o in report['observations'] if o['date']<=end.isoformat()]
    latest=max(candidates,key=lambda o:(o['date'],o['scene_key']),default=None)
    return latest if latest and (end-date.fromisoformat(latest['date'])).days<=14 else None


def predict(field,geometry,weather,today=None,*,satellite=None,model_dir:Path|None=None,apsim=None):
    today=today or argentina_today()
    apsim_error=None
    if apsim is not None and getattr(apsim,'available',False) and hasattr(weather,'build_season_weather'):
        sim_end=field.sowing_date+timedelta(days=max(field.cycle_days+30,210))
        try:
            bundle=weather.build_season_weather(geometry['latitude'],geometry['longitude'],field.sowing_date,sim_end,today=today)
            result=apsim.run_ensemble(field,geometry,bundle,today)
            result.update(
                calculated_at=datetime.now(timezone.utc).isoformat(),
                prediction_mode='apsim_nasa_power',
                weather_source='NASA POWER API',
                trained=False,
                model_status=(
                    f'Simulación biofísica en tiempo real con APSIM Next Generation ({apsim.version or "local"}) '
                    'y clima diario de NASA POWER API.'
                ),
                training={'required_seasons':MIN_SEASONS,'used_seasons':0,'skipped':[]},
                interval_calibrated=False,
                weather_snapshots=list(getattr(weather,'evidence',[])),
            )
            elapsed=min(field.cycle_days,max(0,(today-field.sowing_date).days))
            if elapsed<=0:
                result['satellite']={'observations':[],'rejected':[],'error':None,'latest':None}
                result['latest_satellite_date']=None
                result['satellite_key']=None
            else:
                observation_end=min(today,field.sowing_date+timedelta(days=field.cycle_days-1))
                report=observe(satellite,geometry,field.sowing_date,observation_end)
                report['latest']=max(report['observations'],key=lambda o:(o['date'],o['scene_key']),default=None)
                result['satellite']=report
                result['latest_satellite_date']=report['latest']['date'] if report['latest'] else None
                result['satellite_key']=report['latest']['scene_key'] if report['latest'] else None
            return result
        except (ApsimError,WeatherError) as exc:
            apsim_error=str(exc)
            log.warning('APSIM/NASA POWER falló, usando respaldo experimental: %s',apsim_error)
    # First compute a reference so missing satellite data cannot erase the climate result.
    result=predict_reference(field,geometry,weather,today)
    result.update(calculated_at=datetime.now(timezone.utc).isoformat(),
                  prediction_mode='reference',trained=False,
                  model_status='Referencia experimental; pendiente de antecedentes utilizables.',
                  training={'required_seasons':MIN_SEASONS,'used_seasons':0,'skipped':[]},
                  interval_calibrated=False)
    if apsim_error:
        result['apsim_error']=apsim_error
        result['model_status']=f'Respaldo experimental (APSIM no pudo completarse: {apsim_error})'
    result['weather_snapshots']=list(getattr(weather,'evidence',[]))
    elapsed=min(field.cycle_days,max(0,(today-field.sowing_date).days))
    end=field.sowing_date+timedelta(days=elapsed-1)
    if elapsed<=0:
        result['satellite']={'observations':[],'rejected':[],'error':None,'latest':None}
        result['model_status']='Antes de la siembra: referencia climática; todavía no hay dosel observado.'
        return result
    observation_end=min(today,field.sowing_date+timedelta(days=field.cycle_days-1))
    report=observe(satellite,geometry,field.sowing_date,observation_end)
    latest=latest_usable(report,observation_end)
    report['latest']=max(report['observations'],key=lambda o:(o['date'],o['scene_key']),default=None)
    result['satellite']=report
    result['latest_satellite_date']=report['latest']['date'] if report['latest'] else None
    result['satellite_key']=report['latest']['scene_key'] if report['latest'] else None
    if elapsed<21:
        result['model_status']='Desarrollo inicial: el aprendizaje por campaña comienza desde el día 21.'
        return result
    soy=sorted([h for h in field.history if h.crop=='soja' and h.harvest_date<today],key=lambda h:h.sowing_date)
    if len(soy)<MIN_SEASONS:
        result['model_status']=f'Hay {len(soy)} campañas de soja; se requieren al menos {MIN_SEASONS} para entrenar este modelo local.'
        return result
    rows=[]
    for h in soy:
        cutoff=h.sowing_date+timedelta(days=elapsed-1)
        # All covariates use the same elapsed age, never the future real harvest date
        # to normalize phenology. Post-harvest samples are excluded, not interpolated.
        if cutoff>=h.harvest_date:
            result['training']['skipped'].append({'sowing_date':h.sowing_date.isoformat(),'reason':'Ya estaba cosechado a esta altura del ciclo.'})
            continue
        if h.geometry is None and not field.history_same_geometry:
            result['training']['skipped'].append({'sowing_date':h.sowing_date.isoformat(),'reason':'Falta confirmar el contorno histórico del lote.'})
            continue
        try:
            spatial=field_geometry(h.geometry) if h.geometry is not None else geometry
            daily=past_weather(weather,spatial,h.sowing_date,cutoff,today)
            climate=climate_feature(daily,field.cycle_days,field.soil_capacity_mm,field.initial_water_pct)
        except (WeatherError,ValueError) as exc:
            result['training']['skipped'].append({'sowing_date':h.sowing_date.isoformat(),'reason':str(exc)})
            continue
        satellite_cutoff=min(h.harvest_date-timedelta(days=1),h.sowing_date+(observation_end-field.sowing_date))
        historical=observe(satellite,spatial,h.sowing_date,satellite_cutoff) if latest else {'observations':[],'rejected':[]}
        observation=latest_usable(historical,satellite_cutoff)
        features={'water_score':climate}
        if observation:
            features['evi2']=observation['evi2']
        rows.append({'sowing_date':h.sowing_date.isoformat(),'harvest_date':h.harvest_date.isoformat(),
                     'cutoff_date':cutoff.isoformat(),'yield_t_ha':h.yield_t_ha,'features':features,
                     'satellite_key':observation['scene_key'] if observation else None,
                     'geometry_crs':spatial['crs'],
                     'geometry_hash':hashlib.sha256(json.dumps(spatial['interior'],sort_keys=True).encode()).hexdigest(),
                     'cycle_days':field.cycle_days,'soil_capacity_mm':field.soil_capacity_mm,
                     'initial_water_pct':field.initial_water_pct,
                     'soil_parameters_source':'Supuestos actuales aplicados a antecedentes'})
    current_days=past_weather(weather,geometry,field.sowing_date,end,today)
    current={'water_score':climate_feature(current_days,field.cycle_days,field.soil_capacity_mm,field.initial_water_pct)}
    satellite_rows=[r for r in rows if 'evi2' in r['features']]
    names=['water_score']
    if latest and len(satellite_rows)>=MIN_SEASONS:
        rows=satellite_rows
        current['evi2']=latest['evi2']
        names.append('evi2')
    result['training']['used_seasons']=len(rows)
    result['training']['satellite_seasons']=len(satellite_rows)
    result['weather_snapshots']=list(getattr(weather,'evidence',[]))
    if len(rows)<MIN_SEASONS:
        result['model_status']=f'Solo {len(rows)} campañas utilizables a los {elapsed} días. Se mantiene la referencia experimental.'
        return result
    learned=train_and_predict(rows,current,names)
    artifact=learned.pop('artifact')
    result['current_features']=current
    # A worse temporal benchmark must not silently replace the reference estimator.
    validation=artifact['validation']
    result['validation']=validation
    result['trained_model_id']=artifact['id']
    if model_dir:
        model_dir.mkdir(parents=True,exist_ok=True)
        saved={**artifact,'elapsed_days':elapsed,
               'created_at':result['calculated_at'],'source':'producer_harvests'}
        target=model_dir/f'{artifact["id"]}.json'
        if not target.exists():
            temporary=target.with_suffix('.tmp')
            temporary.write_text(json.dumps(saved,allow_nan=False),encoding='utf-8')
            temporary.replace(target)
    if validation['count']>=2 and validation['mae_t_ha']>validation['baseline_mae_t_ha']:
        result['model_status']='Modelo entrenado, pero no mejora la media histórica en la evaluación temporal; se mantiene la referencia.'
        return result
    result.update(learned,model_version=LEARNER_VERSION,trained=True,
                  prediction_mode='learned_satellite' if len(names)==2 else 'learned_weather',
                  model_status='Modelo local entrenado con cosechas ingresadas; validación prospectiva pendiente.',
                  feature_names=names,
                  production_t=round(learned['yield_t_ha']*geometry['usable_ha'],1),
                  warning='Modelo local experimental. El rango predictivo no tiene cobertura calibrada. Las cosechas declaradas y los supuestos de suelo necesitan verificación; falta validación prospectiva.')
    return result
