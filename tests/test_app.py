from datetime import date, timedelta
import json
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from pyproj import Transformer
from shapely.geometry import box, mapping, Polygon, shape
from shapely.ops import transform
from app.domain import FieldInput, field_geometry
from app.model import predict, water_score
from app.weather import WeatherError
from app import main


def rectangle(width=1000, height=1000):
    project = Transformer.from_crs(32720, 4326, always_xy=True).transform
    return mapping(transform(project, box(500000, 6300000, 500000+width, 6300000+height)))


def field(**changes):
    return FieldInput(name='Lote de prueba',geometry=rectangle(),sowing_date=date(2026,11,1),**changes)


class FakeWeather:
    def __init__(self, dry=False, missing=False):
        self.dry, self.missing = dry, missing
    def daily(self, lat, lon, start, end, forecast=False):
        out={}
        for i in range((end-start).days+1):
            day=start+timedelta(days=i)
            if self.missing and day >= date(2026,11,1):
                continue
            out[day.isoformat()]={'rain':0 if self.dry and day>=date(2026,11,1) else 5,'et0':5,'tmax':27}
        return out


def test_buffer_is_twenty_metres_and_area():
    spatial=field_geometry(rectangle())
    assert spatial['area_ha']==pytest.approx(100,abs=.05)
    assert spatial['usable_ha']==pytest.approx(92.16,abs=.05)
    project=Transformer.from_crs(4326,32720,always_xy=True).transform
    border=transform(project,shape(spatial['boundary']))
    inner=transform(project,shape(spatial['interior']))
    assert border.boundary.distance(inner)==pytest.approx(20,abs=.01)
    assert border.contains(inner)


def test_narrow_field_rejected():
    with pytest.raises(ValueError,match='No queda'):
        field_geometry(rectangle(30,1000))


def test_crossing_polygon_rejected():
    with pytest.raises(ValueError,match='cruces'):
        field_geometry({'type':'Polygon','coordinates':[[[-61,-33],[-60,-34],[-61,-34],[-60,-33],[-61,-33]]]})


def test_split_interior_supported():
    polygon=Polygon([(0,0),(100,0),(100,40),(200,40),(200,0),(300,0),(300,100),(200,100),(200,60),(100,60),(100,100),(0,100)])
    project=Transformer.from_crs(32720,4326,always_xy=True).transform
    from shapely.affinity import translate
    spatial=field_geometry(mapping(transform(project,translate(polygon,500000,6300000))))
    assert spatial['interior']['type']=='MultiPolygon'


def test_history_dates_and_overlap():
    with pytest.raises(ValidationError,match='superponerse'):
        field(history=[{'crop':'soja','sowing_date':'2024-11-01','harvest_date':'2025-04-01','yield_t_ha':3}, {'crop':'trigo','sowing_date':'2025-03-01','harvest_date':'2025-12-01','yield_t_ha':4}])


def test_baseline_only_soy_and_zero_yields_preserved():
    f=field(history=[{'crop':'soja','sowing_date':'2024-11-01','harvest_date':'2025-04-01','yield_t_ha':0}, {'crop':'maiz','sowing_date':'2023-11-01','harvest_date':'2024-04-01','yield_t_ha':10}])
    p=predict(f,field_geometry(f.geometry),FakeWeather(),date(2026,10,1))
    assert p['baseline_t_ha']==0
    assert p['yield_t_ha']==0
    assert p['stage']=='Antes de la siembra'
    assert p['campaign']=='2026/27'


def test_drought_reduces_estimate_as_crop_progresses():
    f=field()
    spatial=field_geometry(f.geometry)
    before=predict(f,spatial,FakeWeather(dry=True),date(2026,10,1))
    after=predict(f,spatial,FakeWeather(dry=True),date(2027,2,1))
    assert after['yield_t_ha']<before['yield_t_ha']
    assert after['low_t_ha']<after['yield_t_ha']<after['high_t_ha']
    assert after['rain_mm']==0


def test_missing_data_is_never_zero_filled():
    f=field()
    with pytest.raises(WeatherError,match='incompleta'):
        predict(f,field_geometry(f.geometry),FakeWeather(missing=True),date(2027,1,1))


def test_completed_cycle_stops_schedule():
    f=field()
    p=predict(f,field_geometry(f.geometry),FakeWeather(),date(2027,6,1))
    assert p['next_update'] is None
    assert p['elapsed_days']==150
    assert p['low_t_ha'] < p['high_t_ha']


@pytest.fixture
def client(tmp_path,monkeypatch):
    monkeypatch.setattr(main,'DATA',tmp_path)
    monkeypatch.setattr(main,'DB',tmp_path/'test.sqlite')
    monkeypatch.setenv('AGROSOY_DISABLE_SCHEDULER','1')
    monkeypatch.setenv('AGROSOY_DISABLE_WORKER','1')
    monkeypatch.setenv('AGROSOY_DISABLE_SATELLITE','1')
    monkeypatch.setenv('AGROSOY_DISABLE_APSIM','1')
    monkeypatch.setattr(main,'WeatherClient',lambda path:FakeWeather())
    with TestClient(main.app) as client:
        yield client


def payload():
    p=field().model_dump(mode='json')
    p['sowing_date']=(date.today()-timedelta(days=30)).isoformat()
    return p


def test_full_create_refresh_export_persistence(client):
    created=client.post('/api/fields',json=payload())
    assert created.status_code==201
    field_id=created.json()['id']
    first=client.post(f'/api/fields/{field_id}/refresh')
    assert first.status_code==200
    assert first.json()['latest']['yield_t_ha']>=0
    second=client.post(f'/api/fields/{field_id}/refresh')
    assert len(second.json()['predictions'])==1
    assert client.get('/api/fields').json()[0]['id']==field_id
    assert client.get(f'/api/fields/{field_id}/export').json()['spatial']['buffer_m']==20


def test_failed_refresh_preserves_snapshot(client,monkeypatch):
    field_id=client.post('/api/fields',json=payload()).json()['id']
    assert client.post(f'/api/fields/{field_id}/refresh').status_code==200
    def fail(*args,**kwargs):raise WeatherError('Sin conexión')
    monkeypatch.setattr(main,'predict',fail)
    assert client.post(f'/api/fields/{field_id}/refresh').status_code==503
    stored=client.get('/api/fields').json()[0]
    assert len(stored['predictions'])==1
    assert stored['error']=='Sin conexión'


def test_cross_origin_write_rejected(client):
    assert client.post('/api/fields',json=payload(),headers={'origin':'https://malicious.example'}).status_code==403


def test_startup_recovers_due_updates(client,monkeypatch):
    field_id=client.post('/api/fields',json=payload()).json()['id']
    calls=[]
    monkeypatch.setattr(main,'enqueue',lambda identifier,cause:calls.append(identifier))
    main.refresh_due()
    assert calls==[field_id]


def test_scheduler_respects_recent_prediction(client,monkeypatch):
    field_id=client.post('/api/fields',json=payload()).json()['id']
    client.post(f'/api/fields/{field_id}/refresh')
    calls=[]
    monkeypatch.setattr(main,'enqueue',lambda identifier,cause:calls.append(identifier))
    main.refresh_due()
    assert calls==[]
