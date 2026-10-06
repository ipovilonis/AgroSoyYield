"""Small-sample Bayesian regression, with forward-only evaluation by season.

Artifacts are portable JSON, not executable pickle files. A posterior prediction
range is explicitly uncalibrated until independently checked on real harvests.
"""
import hashlib
import json
from statistics import mean
import numpy as np
from sklearn.linear_model import BayesianRidge
from sklearn.preprocessing import StandardScaler

LEARNER_VERSION = 'bayesian-soy-local-v1'
MIN_SEASONS = 5


def fit(rows, feature_names):
    if len(rows) < 3:
        raise ValueError('Se necesitan al menos tres campañas para un ajuste interno.')
    x=np.array([[row['features'][name] for name in feature_names] for row in rows],dtype=float)
    y=np.array([row['yield_t_ha'] for row in rows],dtype=float)
    if not np.isfinite(x).all() or not np.isfinite(y).all() or (y<0).any():
        raise ValueError('Las entradas de entrenamiento no son válidas.')
    scaler=StandardScaler().fit(x)
    regression=BayesianRidge(fit_intercept=True).fit(scaler.transform(x),y)
    return scaler,regression


def evaluate_temporal(rows, feature_names):
    ordered=sorted(rows,key=lambda row:row['sowing_date'])
    validation=[]
    for i in range(3,len(ordered)):
        train=ordered[:i]
        held_out=ordered[i]
        # Labels only exist after harvest, not just after an earlier sowing.
        available=[r for r in train if r['harvest_date']<held_out['cutoff_date']]
        if len(available)<3:
            continue
        scaler,regression=fit(available,feature_names)
        x=np.array([[held_out['features'][n] for n in feature_names]],dtype=float)
        prediction=max(0,float(regression.predict(scaler.transform(x))[0]))
        baseline=mean(r['yield_t_ha'] for r in available)
        validation.append({'season':held_out['sowing_date'],'actual':held_out['yield_t_ha'],
                           'predicted':round(prediction,4),'baseline':round(baseline,4),
                           'error':prediction-held_out['yield_t_ha']})
    if not validation:
        return {'count':0,'mae_t_ha':None,'baseline_mae_t_ha':None,'rmse_t_ha':None,'bias_t_ha':None}
    errors=np.array([r['error'] for r in validation])
    baseline_errors=np.array([r['baseline']-r['actual'] for r in validation])
    return {'count':len(validation),'mae_t_ha':round(float(np.mean(np.abs(errors))),4),
            'baseline_mae_t_ha':round(float(np.mean(np.abs(baseline_errors))),4),
            'rmse_t_ha':round(float(np.sqrt(np.mean(errors**2))),4),
            'bias_t_ha':round(float(np.mean(errors)),4),
            'predictions':validation,'method':'expanding_window_seasons',
            'prospectively_validated':False}


def train_and_predict(rows, current, names):
    if len(rows)<MIN_SEASONS:
        raise ValueError(f'Se necesitan {MIN_SEASONS} campañas completas y utilizables.')
    if len({r['sowing_date'] for r in rows})!=len(rows):
        raise ValueError('Una campaña repetida no equivale a dos etiquetas independientes.')
    validation=evaluate_temporal(rows,names)
    scaler,regression=fit(rows,names)
    x=np.array([[current[name] for name in names]],dtype=float)
    standardized=scaler.transform(x)
    predicted,std=regression.predict(standardized,return_std=True)
    estimate=max(0,float(predicted[0]))
    # This is a conservative design floor, never reported as empirically calibrated.
    residual_floor=validation.get('rmse_t_ha') or 0
    spread=max(float(std[0]),residual_floor,.25,estimate*.15)
    training_x=np.array([[r['features'][n] for n in names] for r in rows])
    extrapolation=bool(np.any((x[0]<training_x.min(axis=0))|(x[0]>training_x.max(axis=0))))
    if extrapolation:
        spread*=1.5
    identity={'version':LEARNER_VERSION,'names':names,'rows':rows}
    model_id=hashlib.sha256(json.dumps(identity,sort_keys=True).encode()).hexdigest()
    artifact={'id':model_id,'version':LEARNER_VERSION,'feature_names':names,'training_rows':rows,
              'scaler_mean':scaler.mean_.tolist(),'scaler_scale':scaler.scale_.tolist(),
              'coefficients':regression.coef_.tolist(),'intercept':float(regression.intercept_),
              'noise_precision':float(regression.alpha_),'covariance':regression.sigma_.tolist(),
              'validation':validation,'extrapolation':extrapolation}
    return {'yield_t_ha':round(estimate,2),'low_t_ha':round(max(0,estimate-1.645*spread),2),
            'high_t_ha':round(estimate+1.645*spread,2),'artifact':artifact,
            'uncertainty':'Rango predictivo bayesiano nominal 90%, ampliado con márgenes heurísticos; cobertura no calibrada.'}
