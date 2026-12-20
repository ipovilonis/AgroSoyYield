"""Validated producer inputs and metric geometry. Coordinates are GeoJSON lon/lat."""
from datetime import date
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator
from pyproj import Transformer
from shapely.geometry import shape, mapping
from shapely.ops import transform


class PreviousCrop(BaseModel):
    crop: Literal['soja', 'maiz', 'trigo', 'girasol', 'otro']
    sowing_date: date
    harvest_date: date
    yield_t_ha: float = Field(ge=0, le=25)
    geometry: dict | None = None

    @model_validator(mode='after')
    def dates(self):
        if not self.sowing_date < self.harvest_date:
            raise ValueError('La cosecha debe ser posterior a la siembra.')
        if (self.harvest_date - self.sowing_date).days > 730:
            raise ValueError('Revisá las fechas del cultivo anterior.')
        return self


class FieldInput(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)
    name: str = Field(min_length=1, max_length=80)
    geometry: dict
    sowing_date: date
    cycle_days: int = Field(default=150, ge=100, le=200)
    baseline_t_ha: float = Field(default=3, gt=0, le=10)
    soil_capacity_mm: float = Field(default=150, ge=50, le=300)
    initial_water_pct: float = Field(default=60, ge=0, le=100)
    cultivar: Literal[
        'Generic_MG3', 'Generic_MG4', 'Generic_MG5',
        'Generic_MG6', 'Generic_MG7', 'Generic_MG8',
    ] = 'Generic_MG4'
    row_spacing_mm: float = Field(default=520, ge=175, le=1000)
    plant_density: float = Field(default=35, ge=15, le=60)
    history: list[PreviousCrop] = Field(default_factory=list, max_length=30)
    history_same_geometry: bool = False

    @model_validator(mode='after')
    def history_valid(self):
        if not self.name.strip():
            raise ValueError('Ingresá un nombre para el lote.')
        self.name = self.name.strip()
        if self.sowing_date.year < 2000:
            raise ValueError('La siembra debe ser posterior al año 1999.')
        ordered = sorted(self.history, key=lambda h: h.sowing_date)
        for i, h in enumerate(ordered):
            if h.harvest_date >= self.sowing_date:
                raise ValueError('Los cultivos anteriores deben finalizar antes de la nueva siembra.')
            if i and ordered[i - 1].harvest_date >= h.sowing_date:
                raise ValueError('Los cultivos anteriores no pueden superponerse.')
        return self


def field_geometry(geojson):
    if geojson.get('type') != 'Polygon':
        raise ValueError('Dibujá un único polígono para el alambrado.')
    rings = geojson.get('coordinates', [])
    if len(rings) != 1 or not 4 <= len(rings[0]) <= 1000:
        raise ValueError('El lote debe tener entre 3 y 999 vértices, sin huecos.')
    for point in rings[0]:
        if len(point) != 2 or not (-74 <= point[0] <= -53 and -56 <= point[1] <= -21):
            raise ValueError('Ubicá el lote en Argentina (coordenadas longitud, latitud).')
    polygon = shape(geojson)
    if not polygon.is_valid or polygon.is_empty:
        raise ValueError('El alambrado tiene cruces o una geometría inválida.')
    center = polygon.centroid
    zone = int((center.x + 180) / 6) + 1
    crs = f'EPSG:{32700 + zone}'
    project = Transformer.from_crs('EPSG:4326', crs, always_xy=True).transform
    unproject = Transformer.from_crs(crs, 'EPSG:4326', always_xy=True).transform
    metric = transform(project, polygon)
    if not 100 <= metric.area <= 1_000_000_000:
        raise ValueError('El área debe estar entre 0,01 y 100.000 hectáreas.')
    interior = metric.buffer(-20)
    if interior.is_empty or interior.area < 100:
        raise ValueError('No queda un área útil de al menos 0,01 ha al excluir 20 metros.')
    return {
        'boundary': mapping(polygon), 'interior': mapping(transform(unproject, interior)),
        'area_ha': round(metric.area / 10000, 4),
        'usable_ha': round(interior.area / 10000, 4),
        'excluded_ha': round((metric.area - interior.area) / 10000, 4),
        'latitude': center.y, 'longitude': center.x, 'crs': crs, 'buffer_m': 20,
    }
