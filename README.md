# AgroSoyYield

Aplicación web en español para delimitar un lote de soja en Argentina y seguir una **estimación experimental del rendimiento medio** durante la campaña. El productor dibuja el alambrado o importa un GeoJSON; la app excluye una franja interior de **20 metros**, registra la historia agrícola y conserva los cálculos sucesivos.

> Versión funcional inicial, no un predictor agronómico validado. No hay un modelo entrenado con rendimientos de Argentina ni datos satelitales. La cifra mostrada es un escenario orientativo basado en antecedentes y un balance hídrico simplificado. Se necesita validación independiente antes de utilizarla para decisiones productivas o comerciales.

## Ejecutar

Python 3.12 o posterior. No requiere Node ni una clave de mapas.

```bash
python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1
pip install -r requirements.lock.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Abrir **http://127.0.0.1:8000**. Alternativa sin activar el entorno en Windows:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

### Docker

```bash
docker compose up --build -d
```

La aplicación queda disponible solo en el equipo local, en el puerto 8000. El volumen `agrosoy-data` conserva lotes, clima y estimaciones. **No publicar este servidor directamente en Internet**: esta versión es para un productor en un servidor privado, sin cuentas ni aislamiento entre usuarios. Para un servicio multiusuario se necesitan autenticación, autorización por lote, copias de respaldo y un proxy HTTPS. No ejecutar múltiples workers: el planificador y su bloqueo son de un solo proceso.

## Flujo

1. Ubicar el campo mediante latitud/longitud y acercar el mapa satelital. También hay una capa OpenStreetMap.
2. Dibujar los vértices del alambrado y cerrar el polígono, o importar un GeoJSON `Polygon`, `Feature` o `FeatureCollection` con un único lote. Orden de coordenadas: longitud, latitud; WGS84.
3. Revisar el área total, la franja de borde y la superficie interior. Se rechazan cruces, huecos y lotes sin al menos 0,01 ha interiores. Una geometría cóncava puede producir varios sectores interiores.
4. Ingresar nombre, siembra y duración estimada (100–200 días). La campaña deriva de la fecha de siembra, con corte en julio. Se aceptan siembras hasta un año antes/después de hoy.
5. Agregar cultivos anteriores con fechas y rendimiento en **t/ha** (1 t/ha = 10 qq/ha). Solo soja interviene en la referencia de rendimiento; los demás antecedentes quedan registrados, sin asignarles un efecto causal artificial.
6. Revisar agua útil del perfil y porcentaje a la siembra. Los valores predeterminados son **supuestos editables**, no mediciones.
7. Guardar y estimar. Los cálculos permanecen en SQLite y se pueden exportar como JSON. Para otro escenario o corregir entradas, crear un nuevo registro de lote; las entradas de una campaña guardada son inmutables en esta versión.

## Actualizaciones semanales

El servidor revisa cada hora los lotes y vuelve a calcular cuando la última estimación tiene siete días. Recupera pendientes al iniciarse y reintenta fallas cada seis horas. Debe permanecer encendido para actualizar con la app cerrada; no hay un servicio en la nube activado por crear el repositorio. El botón **Actualizar ahora** permite recalcular manualmente. Se conserva un resultado por día, con versión del modelo y fuentes; una repetición en la misma fecha reemplaza ese resultado. Al terminar el ciclo estimado se cierra el seguimiento automático. Las actualizaciones perdidas durante una interrupción no se inventan retrospectivamente.

Si falla Open-Meteo o falta un día del período transcurrido, no se emite un número nuevo: se conserva el anterior y se informa el error. La primera consulta puede demorar uno o dos minutos; las campañas históricas completas se cachean en disco.

## Metodología y límites

Ver [docs/MODEL.md](docs/MODEL.md) para ecuaciones, supuestos, límites y plan de validación.

La [estrategia del próximo modelo](docs/ESTRATEGIA_MODELO.md) desarrolla cómo aprender de campañas del productor, incorporar Sentinel-2 y actualizar el rendimiento con cada imagen utilizable, junto con el clima semanal. Es un diseño pendiente de implementación y validación.

- Retiro métrico de 20 m con Shapely y proyección UTM local del hemisferio sur. Es una ayuda de delimitación, no una mensura. La validación territorial usa un rectángulo aproximado de Argentina, no una frontera administrativa: el productor debe verificar la ubicación.
- Clima del centroide del lote, no un promedio espacial ni datos a 20 m. El retiro afecta la superficie de evaluación; no mejora la resolución meteorológica.
- Archivo histórico modelado/reanálisis, últimos días modelados y pronóstico de hasta 14 días de Open-Meteo. Para el resto del ciclo, cinco campañas climáticas pasadas como escenarios; no se presenta un pronóstico estacional como si fuera conocido.
- Referencia: media de cosechas de soja cargadas o rendimiento de referencia ingresado. No se atribuye a maíz/trigo un rendimiento de soja.
- Balance hídrico y calor heurísticos. Intervalo de escenarios con un margen estructural, **sin cobertura estadística declarada**. No se garantiza que el rango se estreche con el tiempo.
- No incorpora cultivar, fotoperíodo, grupo de madurez, radiación, nutrientes, riego, plagas, malezas, granizo, heladas ni anegamiento. La etapa es una aproximación por calendario.

## Datos, privacidad y servicios

`data/agrosoy.sqlite` almacena geometrías, fechas, rendimientos y estimaciones. `data/weather/` cachea clima histórico. Ambos se excluyen de Git. Hacer copias de la carpeta de datos con el servidor detenido o mediante la API de backup de SQLite.

Se transmite a Open-Meteo el centroide redondeado a cinco decimales y las fechas para solicitar clima; no se envían nombres ni rendimientos. Esri/OpenStreetMap reciben solicitudes de teselas para el área visible. Google Fonts sirve las tipografías y puede recibir la IP del visitante. Las dependencias Leaflet están incluidas localmente con su licencia.

La API gratuita Open-Meteo es para uso no comercial bajo sus [condiciones](https://open-meteo.com/en/terms). Para uso comercial contratar su servicio y configurar `OPEN_METEO_API_KEY`; el adaptador cambia a los endpoints de clientes. No se contrató ningún servicio pago. Datos meteorológicos atribuidos a [Open-Meteo](https://open-meteo.com/) bajo CC BY 4.0. Los mapas conservan atribución en pantalla.

Variables opcionales:

| Variable | Uso |
| --- | --- |
| `AGROSOY_DATA_DIR` | Carpeta de datos persistentes; por defecto `data/` |
| `AGROSOY_DISABLE_SCHEDULER=1` | Desactiva el planificador para pruebas |
| `OPEN_METEO_API_KEY` | Clave comercial, solo del lado del servidor |

No guardar claves en el repositorio.

## Verificación

```bash
python -m pytest -q
```

Pruebas de retiro métrico, geometrías inválidas/angostas/cóncavas, fechas, preservación de pérdidas de cosecha, respuesta ante sequía, ausencia de datos, persistencia, idempotencia diaria y planificación semanal. Las pruebas son determinísticas y no consumen la API. La integración meteorológica real se verifica por separado; la validación del software **no demuestra precisión agronómica**.

Documentación de API en `/docs`; salud en `/api/health`. La interfaz usa JavaScript simple y Leaflet 1.9.4, el backend FastAPI, y SQLite como almacenamiento.

## Fuentes técnicas

- [Open-Meteo Historical Weather API](https://open-meteo.com/en/docs/historical-weather-api)
- [Open-Meteo Forecast API](https://open-meteo.com/en/docs)
- [Shapely buffer](https://shapely.readthedocs.io/en/stable/reference/shapely.buffer.html)
- [FAO 56: evapotranspiración de cultivos](https://www.fao.org/4/x0490e/x0490e00.htm), contexto general del método; los coeficientes de esta app no constituyen una calibración FAO/INTA.
