'use strict';
const $ = id => document.getElementById(id);
const number = (n, digits=1) => Number(n).toLocaleString('es-AR', {minimumFractionDigits:digits, maximumFractionDigits:digits});
const formattedDate = value => new Date(value+'T12:00:00').toLocaleDateString('es-AR', {day:'2-digit',month:'short',year:'numeric'});
const escapeHtml = text => String(text).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let map, boundaryLayer, innerLayer, draftLayer, points=[], drawing=false, currentGeometry=null, selectedField=null, allFields=[], busy=false;

function notify(message, error=false) { $('notice').textContent=message; $('notice').classList.toggle('error', error); $('notice').hidden=false; }
async function api(url, options={}) {
  const response=await fetch(url, {...options, headers:{'Content-Type':'application/json', ...options.headers}});
  const body=await response.json();
  if(!response.ok) {const detail=body.detail; throw new Error(Array.isArray(detail) ? detail.map(d=>d.msg.replace('Value error, ','')).join(' · ') : detail || 'No se pudo completar la operación.');}
  return body;
}
function setBusy(value) {busy=value; ['save','refresh','new-field','field-select'].forEach(id=>$(id).disabled=value); $('save').textContent=value?'Consultando clima…':'Guardar lote y estimar ↗'; $('refresh').textContent=value?'Actualizando…':'↻ Actualizar ahora';}
function clearLayers(){[boundaryLayer,innerLayer,draftLayer].forEach(layer=>layer && map.removeLayer(layer));boundaryLayer=innerLayer=draftLayer=null;}
function setDrawing(value){drawing=value;$('map').classList.toggle('drawing',value);$('finish').disabled=!value||points.length<3;$('undo').disabled=!value||!points.length;}
function displayGeometry(spatial){
  clearLayers();currentGeometry=spatial.boundary;
  boundaryLayer=L.geoJSON(spatial.boundary,{style:{color:'#e7b564',weight:2,fillColor:'#dfae63',fillOpacity:.12}}).addTo(map);
  innerLayer=L.geoJSON(spatial.interior,{style:{color:'#dcebb3',weight:2,fillColor:'#90b06a',fillOpacity:.35}}).addTo(map);
  map.fitBounds(boundaryLayer.getBounds(),{padding:[35,35],maxZoom:17});
  $('total-area').innerHTML=`${number(spatial.area_ha,2)} <small>ha</small>`;
  $('usable-area').innerHTML=`${number(spatial.usable_ha,2)} <small>ha</small>`;
  $('excluded-area').innerHTML=`${number(spatial.excluded_ha,2)} <small>ha · 20 m</small>`;
  $('map-status').textContent='Lote delimitado';
  $('map-instruction').textContent='El contorno dorado es el alambrado. El área verde es la superficie de evaluación, a 20 metros del borde.';
}
async function validateGeometry(geometry){const spatial=await api('/api/geometry',{method:'POST',body:JSON.stringify(geometry)});displayGeometry(spatial);setDrawing(false);}
function draft(){if(draftLayer)map.removeLayer(draftLayer);draftLayer=L.featureGroup([L.polyline(points,{color:'#ffe6a8',weight:3}),...points.map(p=>L.circleMarker(p,{radius:5,color:'#fff1cf',fillOpacity:1}))]).addTo(map);setDrawing(true);}
function initMap(){
  map=L.map('map',{doubleClickZoom:false}).setView([-33.04,-61.42],13);
  const satellite=L.tileLayer('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',{maxZoom:19,attribution:'Tiles © Esri — Source: Esri, Maxar, Earthstar Geographics, and the GIS User Community'});
  const streets=L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:19,attribution:'© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'});
  satellite.addTo(map);L.control.layers({'Satélite':satellite,'Calles':streets},null,{position:'topright'}).addTo(map);
  let tileErrorShown=false;satellite.on('tileerror',()=>{if(!tileErrorShown){tileErrorShown=true;notify('No se pudieron cargar algunas imágenes satelitales. Podés cambiar a Calles o importar un GeoJSON.',true);}});
  map.on('click',event=>{if(!drawing||selectedField)return;points.push(event.latlng);draft();});
  $('draw').onclick=()=>{if(selectedField)return;$('clear').click();setDrawing(true);$('map-instruction').textContent='Marcá al menos 3 esquinas sobre el alambrado. Luego elegí «Cerrar polígono».';};
  $('finish').onclick=async()=>{if(points.length<3)return;const ring=points.map(p=>[p.lng,p.lat]);ring.push(ring[0]);try{await validateGeometry({type:'Polygon',coordinates:[ring]});}catch(e){notify(e.message,true);}};
  $('undo').onclick=()=>{points.pop();draft();};
  $('clear').onclick=()=>{if(selectedField)return;clearLayers();points=[];currentGeometry=null;setDrawing(false);$('map-status').textContent='Sin delimitar';$('total-area').textContent='— ha';$('usable-area').textContent='— ha';$('excluded-area').textContent='20 metros';$('map-instruction').textContent='Acercá el mapa y marcá las esquinas sobre el alambrado. La franja interior de 20 m se excluye automáticamente.';};
  $('go-location').onclick=()=>{const lat=Number($('latitude').value),lon=Number($('longitude').value);if(lat < -56||lat > -21||lon < -74||lon > -53||!Number.isFinite(lat+lon)){notify('Ingresá coordenadas de un lugar en Argentina.',true);return;}map.setView([lat,lon],15);};
  $('geojson').onchange=async event=>{const file=event.target.files[0];if(!file)return;try{if(file.size>200000)throw new Error('El GeoJSON supera 200 KB. Importá solo el contorno de un lote.');let geo=JSON.parse(await file.text());if(geo.type==='FeatureCollection'){if(geo.features.length!==1)throw new Error('Importá un archivo con un solo lote.');geo=geo.features[0];}if(geo.type==='Feature')geo=geo.geometry;await validateGeometry(geo);}catch(e){notify(e.message,true);}finally{event.target.value='';}};
}
function addHistory(){
  const row=document.createElement('div');row.className='history-row';
  row.innerHTML='<div class="history-row-head"><select aria-label="Cultivo anterior" class="crop"><option value="soja">Soja</option><option value="maiz">Maíz</option><option value="trigo">Trigo</option><option value="girasol">Girasol</option><option value="otro">Otro cultivo</option></select><button class="remove-history" type="button" aria-label="Quitar cultivo">×</button></div><div class="form-row"><label>Siembra anterior<input class="past-sowing" type="date" required></label><label>Cosecha anterior<input class="past-harvest" type="date" required></label></div><label>Rendimiento (t/ha)<input class="past-yield" type="number" min="0" max="25" step="0.01" placeholder="Ej. 3,20" required></label>';
  row.querySelector('button').onclick=()=>row.remove();$('history-rows').appendChild(row);
}
function getPayload(){return {name:$('name').value,geometry:currentGeometry,sowing_date:$('sowing').value,cycle_days:Number($('cycle').value),baseline_t_ha:Number($('baseline').value),soil_capacity_mm:Number($('capacity').value),initial_water_pct:Number($('water').value),history:[...document.querySelectorAll('.history-row')].map(row=>({crop:row.querySelector('.crop').value,sowing_date:row.querySelector('.past-sowing').value,harvest_date:row.querySelector('.past-harvest').value,yield_t_ha:Number(row.querySelector('.past-yield').value)}))};}
async function loadFields(){allFields=await api('/api/fields');$('field-select').innerHTML='<option value="">Mis lotes guardados</option>'+allFields.map(f=>`<option value="${f.id}">${escapeHtml(f.name)}</option>`).join('');if(selectedField)$('field-select').value=selectedField.id;}
function newField(){selectedField=null;$('field-select').value='';$('field-form').reset();$('history-rows').replaceChildren();$('field-form').hidden=false;$('saved-info').hidden=true;$('results').hidden=true;$('welcome').hidden=false;$('notice').hidden=true;['draw','clear','geojson'].forEach(id=>$(id).disabled=false);$('geojson').parentElement.hidden=false;$('clear').click();$('new-field').classList.add('active');}
function showField(field){
  selectedField=field;displayGeometry(field.spatial);setDrawing(false);['draw','clear','geojson'].forEach(id=>$(id).disabled=true);$('geojson').parentElement.hidden=true;$('new-field').classList.remove('active');
  $('field-form').hidden=true;$('saved-info').hidden=false;
  $('saved-info').innerHTML=`<h3>${escapeHtml(field.name)}</h3><dl><dt>Fecha de siembra</dt><dd>${formattedDate(field.sowing_date)}</dd><dt>Duración de referencia</dt><dd>${field.cycle_days} días</dd><dt>Antecedentes registrados</dt><dd>${field.history.length} cultivos · ${field.history.filter(h=>h.crop==='soja').length} de soja</dd><dt>Supuestos de suelo</dt><dd>${field.soil_capacity_mm} mm de capacidad útil · ${field.initial_water_pct}% a la siembra</dd></dl><p class="help">Los datos de esta campaña quedan conservados con sus estimaciones. Para evaluar otro escenario, creá un nuevo lote.</p>`;
  $('results').hidden=false;$('welcome').hidden=true;$('export').href=`/api/fields/${field.id}/export`;
  $('prediction-content').hidden=!field.latest;$('empty-result').hidden=!!field.latest;
  $('empty-result').textContent=field.error||'El lote está guardado. Elegí «Actualizar ahora» para consultar el clima y calcular su primera estimación.';
  if(field.error)notify(field.error+' Los datos del lote están guardados.',true);
  if(!field.latest)return;
  const p=field.latest;$('campaign-label').textContent=`CAMPAÑA ${p.campaign} · ${field.name.toUpperCase()}`;
  $('yield').textContent=number(p.yield_t_ha,2);$('yield-range').textContent=`Rango orientativo: ${number(p.low_t_ha,2)}–${number(p.high_t_ha,2)} t/ha`;
  $('production').textContent=number(p.production_t)+' t';$('production-area').textContent=`Sobre ${number(field.spatial.usable_ha,2)} ha interiores`;
  $('rain').textContent=p.past_days?number(p.rain_mm)+' mm':'—';$('progress').textContent=`${p.elapsed_days} / ${p.cycle_days} días`;$('stage').textContent=p.stage;$('progress-bar').style.width=100*p.elapsed_days/p.cycle_days+'%';
  $('updated').textContent=`Clima transcurrido hasta ${p.historical_through?formattedDate(p.historical_through):'antes de la siembra'} · Cálculo: ${formattedDate(p.as_of)}`;
  $('next-update').textContent=p.next_update?`Próxima actualización: ${formattedDate(p.next_update)}`:'Ciclo estimado finalizado · seguimiento automático cerrado';
  $('model-warning').textContent=p.warning;$('model-details').textContent=`Referencia: ${number(p.baseline_t_ha,2)} t/ha (${p.baseline_source}). Campañas climáticas usadas: ${p.analog_years.join(', ')}. Versión: ${p.model_version}.`;
  $('snapshot-rows').innerHTML=[...field.predictions].reverse().map(p=>`<tr><td>${formattedDate(p.as_of)}</td><td><strong>${number(p.yield_t_ha,2)} t/ha</strong></td><td>${number(p.low_t_ha,2)}–${number(p.high_t_ha,2)} t/ha</td><td>${escapeHtml(p.stage)}</td></tr>`).join('');
  renderChart(field.predictions);
  if(p.next_update&&p.next_update<new Date().toLocaleDateString('en-CA',{timeZone:'America/Argentina/Buenos_Aires'}))notify('La estimación está pendiente de actualización. El servidor recupera los cálculos vencidos al iniciarse.',true);
}
function renderChart(predictions){
  const width=900,height=190,pad=35,max=Math.max(...predictions.map(p=>p.high_t_ha))*1.15||1;
  const x=i=>predictions.length===1?width/2:pad+(width-2*pad)*i/(predictions.length-1);const y=v=>height-pad-v/max*(height-2*pad);
  const line=predictions.map((p,i)=>`${x(i)},${y(p.yield_t_ha)}`).join(' ');
  const band=[...predictions.map((p,i)=>`${x(i)},${y(p.high_t_ha)}`),...predictions.map((p,i)=>`${x(i)},${y(p.low_t_ha)}`).reverse()].join(' ');
  const grid=[0,1,2,3].map(i=>{const v=max*i/3;return `<line x1="${pad}" y1="${y(v)}" x2="${width-pad}" y2="${y(v)}" stroke="#e7ebdf"/><text x="0" y="${y(v)+4}" fill="#79856e" font-size="10">${number(v,1)}</text>`;}).join('');
  $('chart').innerHTML=`<svg viewBox="0 0 ${width} ${height}" role="img" aria-label="Rendimiento estimado y rango orientativo, en toneladas por hectárea">${grid}<polygon points="${band}" fill="#e1ebcc"/><polyline points="${line}" fill="none" stroke="#315b40" stroke-width="2.5"/>${predictions.map((p,i)=>`<line x1="${x(i)}" x2="${x(i)}" y1="${y(p.low_t_ha)}" y2="${y(p.high_t_ha)}" stroke="#b0c28c" stroke-width="3"/><circle cx="${x(i)}" cy="${y(p.yield_t_ha)}" r="5" fill="#315b40"><title>${formattedDate(p.as_of)}: ${number(p.yield_t_ha,2)} t/ha</title></circle>`).join('')}<text x="${pad}" y="${height-4}" font-size="10" fill="#79856e">${formattedDate(predictions[0].as_of)}</text><text x="${width-pad}" y="${height-4}" text-anchor="end" font-size="10" fill="#79856e">${predictions.length===1?'Primera estimación':formattedDate(predictions.at(-1).as_of)}</text></svg>`;
}
async function updateCurrent(){
  if(busy||!selectedField)return;setBusy(true);notify('Consultando campañas climáticas y datos recientes. La primera consulta puede demorar unos minutos.');
  try{const field=await api(`/api/fields/${selectedField.id}/refresh`,{method:'POST'});showField(field);await loadFields();notify(field.latest.next_update?'Estimación actualizada. El próximo cálculo automático será dentro de siete días.':'Estimación actualizada. El ciclo estimado terminó y el seguimiento automático quedó cerrado.');}
  catch(e){notify(e.message,true);try{await loadFields();const stored=allFields.find(f=>f.id===selectedField.id);if(stored)showField(stored);}catch{notify('Se perdió la conexión con el servidor. El último resultado visible se conserva; reintentá más tarde.',true);}}
  finally{setBusy(false);}
}
$('add-history').onclick=addHistory;$('new-field').onclick=newField;$('refresh').onclick=updateCurrent;
$('field-select').onchange=event=>{if(!event.target.value){newField();return;}$('notice').hidden=true;showField(allFields.find(f=>f.id===event.target.value));};
$('field-form').onsubmit=async event=>{
  event.preventDefault();if(busy)return;if(!currentGeometry){notify('Primero delimitá el alambrado del lote o importá su GeoJSON.',true);return;}
  setBusy(true);
  try{const field=await api('/api/fields',{method:'POST',body:JSON.stringify(getPayload())});showField(field);await loadFields();setBusy(false);await updateCurrent();$('results').scrollIntoView({behavior:'smooth',block:'start'});}
  catch(e){notify(e.message,true);setBusy(false);}
};
try{initMap();loadFields().catch(e=>notify('No se pudieron recuperar los lotes: '+e.message,true));}catch(e){notify('No se pudo iniciar el mapa. Revisá que las dependencias estén instaladas.',true);}
