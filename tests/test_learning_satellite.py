from datetime import date,timedelta
import json
import httpx
import numpy as np
import pytest
from pyproj import Transformer
from shapely.geometry import box,mapping
from shapely.ops import transform
from rasterio.io import MemoryFile
from rasterio.transform import from_origin
from app.learned import train_and_predict, evaluate_temporal
from app.satellite import summarize,grid_for,read_band,SatelliteClient
from app.engine import predict
from app.domain import FieldInput,field_geometry
from app import main
from app.weather import WeatherClient
from tests.test_app import FakeWeather,client,payload,rectangle


def training_rows():
    return [{'sowing_date':f'{2018+i}-11-01','harvest_date':f'{2019+i}-04-01',
             'cutoff_date':f'{2019+i}-01-01','yield_t_ha':1+2*(i+1)/10,
             'features':{'water_score':(i+1)/10,'evi2':(i+1)/20}} for i in range(6)]


def test_learning_responds_to_predictors_and_json_artifact():
    rows=training_rows()
    low=train_and_predict(rows,{'water_score':.2},['water_score'])
    high=train_and_predict(rows,{'water_score':.5},['water_score'])
    assert high['yield_t_ha']>low['yield_t_ha']
    assert high['artifact']['validation']['count']==3
    assert high['low_t_ha']<high['yield_t_ha']<high['high_t_ha']
    json.dumps(high['artifact'],allow_nan=False)


def test_temporal_validation_does_not_fit_the_held_out_label():
    rows=training_rows()
    initial=evaluate_temporal(rows,['water_score'])
    rows[-1]['yield_t_ha']=9
    changed=evaluate_temporal(rows,['water_score'])
    assert changed['predictions'][-1]['predicted']==initial['predictions'][-1]['predicted']
    assert changed['mae_t_ha']>initial['mae_t_ha']


def test_zero_harvest_is_kept_and_duplicate_season_rejected():
    rows=training_rows();rows[0]['yield_t_ha']=0
    learned=train_and_predict(rows,{'water_score':.3},['water_score'])
    assert learned['artifact']['training_rows'][0]['yield_t_ha']==0
    rows[-1]['sowing_date']=rows[0]['sowing_date']
    with pytest.raises(ValueError,match='repetida'):
        train_and_predict(rows,{'water_score':.3},['water_score'])


def arrays():
    return {'red':np.full((20,20),.15),'nir':np.full((20,20),.45),
            'nir_narrow':np.full((20,20),.4),'rededge':np.full((20,20),.25),
            'swir':np.full((20,20),.3),'scl':np.full((20,20),4)}


def test_cloud_mask_rejects_scene_and_accepts_bare_soil():
    bands=arrays();inside=np.ones((20,20),dtype=bool)
    good=summarize(bands,inside)
    assert good['accepted'] and good['ndvi']==pytest.approx(.5)
    bands['scl'][:10]=9
    assert not summarize(bands,inside)['accepted']
    bands['scl'][:]=5;bands['nir'][:]=.16
    bare=summarize(bands,inside)
    assert bare['accepted'] and bare['ndvi']<.1


def test_boA_offset_is_applied_exactly_once(monkeypatch):
    affine=from_origin(600000,6400000,20,20)
    grid={'crs':'EPSG:32720','affine':affine,'shape':(4,4),
          'bounds':(600000,6399920,600080,6400000)}
    with MemoryFile() as memory:
        with memory.open(driver='GTiff',width=4,height=4,count=1,dtype='uint16',crs=grid['crs'],transform=affine,nodata=0) as dataset:
            dataset.write(np.full((4,4),2000,dtype='uint16'),1)
        monkeypatch.setattr('app.satellite.rasterio.open',lambda href:memory.open())
        asset={'href':'https://sentinel-cogs.s3.us-west-2.amazonaws.com/example.tif',
               'raster:bands':[{'scale':.0001,'offset':-.1}]}
        corrected=read_band(asset,grid,offset_applied=True)
        original=read_band(asset,grid,offset_applied=False)
        assert np.allclose(corrected,.2)
        assert np.allclose(original,.1)


def test_pixel_support_stays_within_interior():
    geometry=field_geometry(rectangle())
    grid=grid_for(geometry['interior'],geometry['crs'])
    assert grid['mask'].sum()>50
    assert grid['affine'].a==20


class FakeSatellite:
    def __init__(self,key='scene-1'):
        self.key=key
        self.cutoffs=[]
    def series(self,geometry,crs,start,end):
        self.cutoffs.append((start,end))
        return {'observations':[{'date':end.isoformat(),'scene_key':self.key+'-'+end.isoformat(),
                 'evi2':.5,'ndvi':.6,'ndre':.3,'ndmi':.2,'coverage':1.,'valid_pixels':100}],
                'rejected':[],'checked_at':'2026-10-05T12:00:00+00:00'}


def test_engine_uses_only_elapsed_history_and_real_labels(tmp_path):
    current_sowing=date(2026,11,1)
    history=[{'crop':'soja','sowing_date':f'{y}-11-01','harvest_date':f'{y+1}-04-01',
              'yield_t_ha':3} for y in range(2019,2025)]
    field=FieldInput(name='Test',geometry=rectangle(),sowing_date=current_sowing,
                     history=history,history_same_geometry=True)
    satellite=FakeSatellite()
    result=predict(field,field_geometry(field.geometry),FakeWeather(),date(2027,1,1),
                   satellite=satellite,model_dir=tmp_path)
    assert result['trained']
    assert result['prediction_mode']=='learned_satellite'
    assert result['training']['used_seasons']==6
    for start,end in satellite.cutoffs:
        assert (end-start).days<=29
    artifact=json.loads(next(tmp_path.glob('*.json')).read_text(encoding='utf-8'))
    assert all(r['yield_t_ha']==3 for r in artifact['training_rows'])
    assert all(date.fromisoformat(r['cutoff_date'])<date.fromisoformat(r['harvest_date']) for r in artifact['training_rows'])


def test_unconfirmed_historical_geometry_cannot_train():
    history=[{'crop':'soja','sowing_date':f'{y}-11-01','harvest_date':f'{y+1}-04-01','yield_t_ha':3} for y in range(2019,2025)]
    field=FieldInput(name='Test',geometry=rectangle(),sowing_date=date(2026,11,1),history=history)
    result=predict(field,field_geometry(field.geometry),FakeWeather(),date(2027,1,1),satellite=FakeSatellite())
    assert not result['trained']
    assert len(result['training']['skipped'])==6


def test_missing_satellite_keeps_a_learned_weather_branch():
    history=[{'crop':'soja','sowing_date':f'{y}-11-01','harvest_date':f'{y+1}-04-01','yield_t_ha':3} for y in range(2019,2025)]
    field=FieldInput(name='Test',geometry=rectangle(),sowing_date=date(2026,11,1),history=history,history_same_geometry=True)
    result=predict(field,field_geometry(field.geometry),FakeWeather(),date(2027,1,1))
    assert result['trained'] and result['prediction_mode']=='learned_weather'
    assert result['feature_names']==['water_score']


def test_worse_temporal_model_cannot_replace_the_reference(monkeypatch):
    history=[{'crop':'soja','sowing_date':f'{y}-11-01','harvest_date':f'{y+1}-04-01','yield_t_ha':3} for y in range(2019,2025)]
    field=FieldInput(name='Test',geometry=rectangle(),sowing_date=date(2026,11,1),history=history,history_same_geometry=True)
    def worse(rows,current,names):
        return {'yield_t_ha':9.,'low_t_ha':8.,'high_t_ha':10.,
                'artifact':{'id':'bad-model','validation':{'count':2,'mae_t_ha':2.,'baseline_mae_t_ha':.5}}}
    monkeypatch.setattr('app.engine.train_and_predict',worse)
    result=predict(field,field_geometry(field.geometry),FakeWeather(),date(2027,1,1))
    assert not result['trained'] and result['prediction_mode']=='reference'
    assert result['yield_t_ha']!=9.
    assert result['trained_model_id']=='bad-model'


def test_mosaic_keeps_all_bands_from_one_tile(tmp_path,monkeypatch):
    grid={'shape':(20,20),'mask':np.ones((20,20),dtype=bool)}
    monkeypatch.setattr('app.satellite.grid_for',lambda *args:grid)
    items=[{'id':str(i),'properties':{'datetime':'2026-01-01T12:00:00Z','sat:relative_orbit':1,'grid:code':str(i)},
            'assets':{name:{'href':str(i)+':'+name} for name in ['red','nir','rededge1','nir08','swir16','scl']}} for i in [1,2]]
    def read(asset,grid,categorical,offset):
        tile,name=asset['href'].split(':')
        values={'red':.1 if tile=='1' else .2,'nir':.4 if tile=='1' else .3,
                'rededge1':.2,'nir08':.3,'swir16':.2,'scl':np.nan if tile=='1' else 4}
        return np.full(grid['shape'],values[name])
    monkeypatch.setattr('app.satellite.read_band',read)
    client=SatelliteClient(tmp_path)
    monkeypatch.setattr(client,'search',lambda *args:items)
    report=client.series(rectangle(),'EPSG:32720',date(2026,1,1),date(2026,1,1))
    assert report['observations'][0]['ndvi']==pytest.approx(.2)


def test_weather_evidence_never_stores_commercial_api_key(tmp_path,monkeypatch):
    monkeypatch.setenv('OPEN_METEO_API_KEY','test-private-key')
    original=httpx.Client
    def respond(request):
        assert request.url.params['apikey']=='test-private-key'
        return httpx.Response(200,json={'daily':{'time':['2026-01-01']}})
    monkeypatch.setattr('app.weather.httpx.Client',lambda **kwargs:original(transport=httpx.MockTransport(respond)))
    weather=WeatherClient(tmp_path)
    weather.request('https://api.open-meteo.com/v1/forecast',{'latitude':-33.04})
    snapshot=next((tmp_path/'snapshots').glob('*.json')).read_text(encoding='utf-8')
    assert 'test-private-key' not in snapshot and 'apikey' not in snapshot
    assert len(weather.evidence)==1


def test_async_job_is_durable_and_idempotent(client):
    field_id=client.post('/api/fields',json=payload()).json()['id']
    first=client.post(f'/api/fields/{field_id}/analyze')
    assert first.status_code==202
    again=client.post(f'/api/fields/{field_id}/analyze').json()
    assert again['id']==first.json()['id']
    assert main.run_next_job()
    job=client.get('/api/jobs/'+again['id']).json()
    assert job['status']=='completed'


def test_satellite_revision_keeps_two_events_in_same_day(client,monkeypatch):
    field_id=client.post('/api/fields',json=payload()).json()['id']
    fake=FakeSatellite('first')
    monkeypatch.setattr(main,'satellite_client',lambda:fake)
    client.post(f'/api/fields/{field_id}/refresh')
    fake.key='reprocessed'
    client.post(f'/api/fields/{field_id}/refresh')
    events=client.get('/api/fields').json()[0]['predictions']
    assert len(events)==2
    assert events[0]['as_of']==events[1]['as_of']


def test_new_satellite_enqueues_without_waiting_for_week(client,monkeypatch):
    field_id=client.post('/api/fields',json=payload()).json()['id']
    client.post(f'/api/fields/{field_id}/refresh')
    fake=FakeSatellite('new')
    monkeypatch.setattr(main,'satellite_client',lambda:fake)
    main.check_satellite_due()
    stored=client.get('/api/fields').json()[0]
    assert stored['analysis_job']['status']=='queued'
    assert stored['analysis_job']['cause']=='satellite'


def test_legacy_prediction_migration_preserves_original(client):
    field_id=client.post('/api/fields',json=payload()).json()['id']
    snapshot={'as_of':'2026-09-30','yield_t_ha':3.2}
    with main.connect() as db:
        db.execute('INSERT INTO predictions(field_id,as_of,payload,created_at) VALUES(?,?,?,?)',
                   (field_id,snapshot['as_of'],json.dumps(snapshot),'2026-09-30T12:00:00+00:00'))
    main.init_db();main.init_db()
    stored=client.get('/api/fields').json()[0]
    assert stored['predictions']==[snapshot]
