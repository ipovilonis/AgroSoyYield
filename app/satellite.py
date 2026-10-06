"""Sentinel-2 surface-reflectance observations on the field interior, via public COGs.

No scene-wide cloud percentage is used to pretend that a field is cloud free.
Remote assets are restricted to the public dataset's hosts, never user URLs.
"""
from datetime import date, datetime, timezone
import hashlib
import json
import math
import uuid
from pathlib import Path
from urllib.parse import urlparse
import httpx
import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.features import geometry_mask
from rasterio.transform import from_origin
from rasterio.warp import reproject, transform_bounds
from rasterio.windows import Window, from_bounds
from scipy.ndimage import binary_dilation
from pyproj import Transformer
from shapely.geometry import shape, mapping
from shapely.ops import transform

EXTRACTOR_VERSION = 's2-interior-20m-v2'
COLLECTION = 'sentinel-2-l2a'
CATALOG = 'https://earth-search.aws.element84.com/v1/search'
BANDS = {'red': 'red', 'nir': 'nir', 'rededge': 'rededge1',
         'nir_narrow': 'nir08', 'swir': 'swir16', 'scl': 'scl'}
MIN_COVERAGE = .8
MIN_PIXELS = 50


class SatelliteError(Exception):
    pass


def fingerprint(items):
    # Product revisions and asset metadata are part of the observation identity.
    payload = [{k: i.get(k) for k in ('id', 'properties', 'assets')} for i in items]
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def grid_for(geometry, crs):
    project = Transformer.from_crs('EPSG:4326', crs, always_xy=True).transform
    metric = transform(project, shape(geometry))
    # Pixel support, not just its centre, must stay inside the 20m field interior.
    support = metric.buffer(-math.sqrt(2) * 10)
    if support.is_empty:
        raise SatelliteError('El interior del lote no tiene soporte suficiente para píxeles de 20 m.')
    left, bottom, right, top = metric.bounds
    left, bottom = math.floor(left/20)*20, math.floor(bottom/20)*20
    right, top = math.ceil(right/20)*20, math.ceil(top/20)*20
    width, height = int((right-left)/20), int((top-bottom)/20)
    if width * height > 4_000_000 or max(width, height) > 10000:
        raise SatelliteError('El lote supera el tamaño de procesamiento satelital de esta versión.')
    affine = from_origin(left, top, 20, 20)
    mask = geometry_mask([mapping(support)], out_shape=(height,width), transform=affine, invert=True)
    if mask.sum() < MIN_PIXELS:
        raise SatelliteError('No hay al menos 50 píxeles interiores de 20 m; se usa la rama climática.')
    return {'crs': crs, 'affine': affine, 'mask': mask, 'shape': (height,width),
            'bounds': (left,bottom,right,top)}


def read_band(asset, grid, categorical=False, offset_applied=False):
    href = asset.get('href', '')
    parsed = urlparse(href)
    if parsed.scheme != 'https' or not (
        parsed.hostname == 'sentinel-cogs.s3.us-west-2.amazonaws.com'
        or parsed.hostname == 'e84-earth-search-sentinel-data.s3.us-west-2.amazonaws.com'
        or parsed.hostname == 'sentinel-cogs.s3.amazonaws.com'
    ):
        raise SatelliteError('La imagen no está en un origen público permitido de Sentinel-2.')
    target = np.full(grid['shape'], np.nan, dtype='float32')
    with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN='EMPTY_DIR', GDAL_HTTP_TIMEOUT='20',
                      GDAL_HTTP_CONNECTTIMEOUT='10', GDAL_HTTP_MAX_RETRY='1',
                      CPL_VSIL_CURL_ALLOWED_EXTENSIONS='.tif,.tiff'):
        with rasterio.open(href) as src:
            bounds = transform_bounds(grid['crs'], src.crs, *grid['bounds'], densify_pts=21)
            try:
                window = from_bounds(*bounds, transform=src.transform).round_offsets().round_lengths()
                window = Window(window.col_off-2,window.row_off-2,window.width+4,window.height+4)
                window = window.intersection(Window(0,0,src.width,src.height))
            except rasterio.errors.WindowError:
                return target
            if window.width * window.height > 16_000_000:
                raise SatelliteError('El recorte de la imagen supera el límite de memoria.')
            raw = src.read(1, window=window, masked=True).astype('float32')
            raster_band = (asset.get('raster:bands') or [{}])[0]
            scale = float(raster_band.get('scale', src.scales[0]))
            offset = float(raster_band.get('offset', src.offsets[0]))
            if offset_applied:
                # Earth Search COGs can already contain BOA-corrected pixels,
                # while the original product offset is still present in STAC.
                offset = 0.
            if categorical:
                scale, offset = 1., 0.
            elif scale == 1 and offset == 0:
                # Unknown radiometry must not be silently divided by a guessed factor.
                raise SatelliteError('Faltan escala/offset de reflectancia en la imagen.')
            data = raw.filled(np.nan) * scale + offset
            reproject(data, target, src_transform=src.window_transform(window), src_crs=src.crs,
                      dst_transform=grid['affine'], dst_crs=grid['crs'],
                      src_nodata=np.nan, dst_nodata=np.nan,
                      resampling=Resampling.nearest if categorical else Resampling.bilinear)
    return target


def summarize(arrays, inside):
    scl = arrays['scl']
    # Bare soil and water stay in the sample: low vegetation is not automatically bad data.
    classified = np.isin(scl, [4,5,6])
    cloudy = np.isin(scl, [2,3,7,8,9,10,11])
    valid = inside & classified & ~binary_dilation(cloudy, iterations=1)
    for key, band in arrays.items():
        valid &= np.isfinite(band)
        if key != 'scl':
            valid &= (band >= 0) & (band <= 1.5)
    nir, red = arrays['nir'], arrays['red']
    narrow, edge, swir = arrays['nir_narrow'], arrays['rededge'], arrays['swir']
    denominators = [nir+red, nir+2.4*red+1, narrow+edge, narrow+swir]
    for denominator in denominators:
        valid &= np.abs(denominator) > 1e-6
    count = int(valid.sum())
    coverage = count / int(inside.sum())
    if coverage < MIN_COVERAGE or count < MIN_PIXELS:
        return {'accepted':False,'coverage':round(coverage,4),'valid_pixels':count,
                'reason':'Cobertura válida insuficiente (mínimo 80% y 50 píxeles de 20 m).'}
    indices = {'ndvi':(nir[valid]-red[valid])/(nir[valid]+red[valid]),
               'evi2':2.5*(nir[valid]-red[valid])/(nir[valid]+2.4*red[valid]+1),
               'ndre':(narrow[valid]-edge[valid])/(narrow[valid]+edge[valid]),
               'ndmi':(narrow[valid]-swir[valid])/(narrow[valid]+swir[valid])}
    result = {'accepted':True,'coverage':round(coverage,4),'valid_pixels':count,
              'resolution_m':20,'water_fraction':round(float(np.mean(scl[valid]==6)),4)}
    for key, values in indices.items():
        result[key] = round(float(np.mean(values)),5)
        result[f'{key}_p10'] = round(float(np.percentile(values,10)),5)
        result[f'{key}_p90'] = round(float(np.percentile(values,90)),5)
    return result


class SatelliteClient:
    def __init__(self, cache:Path):
        self.cache=cache
        cache.mkdir(parents=True,exist_ok=True)

    def search(self, geometry, start:date, end:date):
        if start > end:
            return []
        body={'collections':[COLLECTION],'intersects':geometry,
              'datetime':f'{start.isoformat()}T00:00:00Z/{end.isoformat()}T23:59:59Z', 'limit':100}
        features=[]
        try:
            with httpx.Client(timeout=30) as client:
                response=client.post(CATALOG,json=body)
                for page in range(10):
                    response.raise_for_status()
                    payload=response.json()
                    features.extend(payload.get('features',[]))
                    next_link=next((l for l in payload.get('links',[]) if l.get('rel')=='next'),None)
                    if not next_link:
                        break
                    href=next_link['href']
                    if not href.startswith('https://earth-search.aws.element84.com/v1/'):
                        raise SatelliteError('Paginación del catálogo no permitida.')
                    response=client.request(next_link.get('method','GET'),href,
                                            json=next_link.get('body') if next_link.get('method')=='POST' else None)
                else:
                    raise SatelliteError('La consulta satelital requiere demasiadas páginas.')
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise SatelliteError('No se pudo consultar el catálogo Sentinel-2. Se conserva el cálculo climático.') from exc
        now=datetime.now(timezone.utc)
        return [f for f in features if start.isoformat() <= f['properties']['datetime'][:10] <= end.isoformat()
                and datetime.fromisoformat(f['properties']['datetime'].replace('Z','+00:00'))<=now]

    def series(self, geometry, crs, start:date, end:date):
        grid=grid_for(geometry,crs)
        items=self.search(geometry,start,end)
        groups={}
        for item in items:
            props=item['properties']
            # Tiles in one overpass have close sensing times. Group by UTC date and orbit.
            orbit=props.get('sat:relative_orbit',props.get('s2:datatake_id','').split('_N')[0])
            key=(props['datetime'][:10],str(orbit))
            groups.setdefault(key,[]).append(item)
        geometry_key=hashlib.sha256(json.dumps([geometry,crs,EXTRACTOR_VERSION],sort_keys=True).encode()).hexdigest()
        observations,rejected=[],[]
        for (day,_),group in sorted(groups.items()):
            # Prefer the most recent processing per tile/platform.
            unique={}
            for item in sorted(group,key=lambda i:i['properties'].get('updated',i['id'])):
                tile=(item['properties'].get('grid:code',item['properties'].get('s2:mgrs_tile',item['id'])),item['properties'].get('platform',''))
                unique[tile]=item
            group=list(unique.values())
            scene_key=fingerprint(group)
            path=self.cache / f'{geometry_key[:20]}-{scene_key}.json'
            result=None
            if path.exists():
                try:
                    result=json.loads(path.read_text(encoding='utf-8'))
                except (OSError,ValueError):
                    pass
            if result is None:
                try:
                    arrays={key:np.full(grid['shape'],np.nan,dtype='float32') for key in BANDS}
                    for item in group:
                        tile_arrays={}
                        for name,asset_name in BANDS.items():
                            if asset_name not in item.get('assets',{}):
                                raise SatelliteError(f'La escena no tiene la banda requerida {asset_name}.')
                            tile_arrays[name]=read_band(item['assets'][asset_name],grid,name=='scl',
                                           item['properties'].get('earthsearch:boa_offset_applied',False))
                        # All bands at a pixel must come from the same tile.
                        fill=~np.isfinite(arrays['scl'])
                        for band in tile_arrays.values():
                            fill &= np.isfinite(band)
                        for name,band in tile_arrays.items():
                            arrays[name][fill]=band[fill]
                    result=summarize(arrays,grid['mask'])
                    result.update(date=day,scene_key=scene_key,scene_ids=[i['id'] for i in group],
                                  extractor_version=EXTRACTOR_VERSION,
                                  retrieved_at=datetime.now(timezone.utc).isoformat())
                    temporary=path.with_suffix(f'.{uuid.uuid4().hex}.tmp')
                    temporary.write_text(json.dumps(result,allow_nan=False),encoding='utf-8')
                    temporary.replace(path)
                except (SatelliteError, rasterio.errors.RasterioError, OSError,ValueError) as exc:
                    rejected.append({'date':day,'accepted':False,'scene_key':scene_key,'reason':str(exc),'retryable':True})
                    continue
            (observations if result['accepted'] else rejected).append(result)
        return {'observations':observations,'rejected':rejected,'checked_at':datetime.now(timezone.utc).isoformat(),
                'extractor_version':EXTRACTOR_VERSION}
