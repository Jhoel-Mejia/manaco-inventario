// Visualización del escenario guardado; los cálculos y valores exactos vienen del servidor.
const scenarioSource = document.getElementById('simulation-data');
const chart = document.getElementById('control-chart');
const dayControl = document.getElementById('simulation-day');
if (scenarioSource && chart && dayControl) {
  const rows = JSON.parse(scenarioSource.textContent);
  const ns = 'http://www.w3.org/2000/svg';
  const add = (tag, attributes, text) => {
    const element = document.createElementNS(ns, tag);
    for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, String(value));
    if (text !== undefined) element.textContent = text;
    chart.append(element);
    return element;
  };
  const series = [
    {policy:'q', field:'stock', color:'#283d32', dash:''},
    {policy:'s', field:'stock', color:'#657b62', dash:'7 4'},
    {policy:'q', field:'backlog', color:'#8b542e', dash:''},
    {policy:'s', field:'backlog', color:'#b07848', dash:'7 4'},
  ];
  const max = Math.max(1, ...rows.flatMap(row => series.map(item => Number(row[item.policy][item.field]))));
  const x = index => 64 + index * 632 / Math.max(1, rows.length - 1);
  const y = value => 224 - Number(value) * 200 / max;
  const formatter = new Intl.NumberFormat('es-BO', {maximumFractionDigits:4});
  const tickFormatter = new Intl.NumberFormat('es-BO', {notation:'compact', maximumFractionDigits:1});
  for (let i = 0; i <= 4; i++) {
    const value = max * i / 4;
    add('line', {x1:64, x2:696, y1:y(value), y2:y(value), stroke:'#cbd1c4', 'stroke-width':1});
    add('text', {x:57, y:y(value)+4, 'text-anchor':'end', fill:'#657168', 'font-size':11}, tickFormatter.format(value));
  }
  add('text', {x:64,y:249,fill:'#657168','font-size':12}, 'Día 1');
  add('text', {x:696,y:249,'text-anchor':'end',fill:'#657168','font-size':12}, `Día ${rows.length}`);
  for (const item of series) {
    add('polyline', {points:rows.map((row,index) => `${x(index)},${y(row[item.policy][item.field])}`).join(' '),
      fill:'none',stroke:item.color,'stroke-width':2,'stroke-dasharray':item.dash});
  }
  const indicator = add('line', {x1:x(0),x2:x(0),y1:20,y2:224,stroke:'#25322c','stroke-width':1,'stroke-dasharray':'2 3'});
  const output = document.getElementById('simulation-day-output');
  const showDay = () => {
    const index = Number(dayControl.value)-1;
    const row = rows[index];
    indicator.setAttribute('x1',x(index));
    indicator.setAttribute('x2',x(index));
    output.textContent = `Día ${row.day} · Demanda ${formatter.format(row.demand)} · Plazo ${row.lead} días. ` +
      `(s,Q): stock ${formatter.format(row.q.stock)}, pendiente ${formatter.format(row.q.backlog)}. ` +
      `(s,S): stock ${formatter.format(row.s.stock)}, pendiente ${formatter.format(row.s.backlog)}.`;
  };
  dayControl.addEventListener('input',showDay);
  showDay();
}
