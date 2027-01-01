// Chart drawing for the dashboard. Colors come from the CSS variables, so a theme switch just redraws.
const cssVar = (n) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
function tokens() {
  return { s1: cssVar('--series-1'), s2: cssVar('--series-2'), text: cssVar('--text-primary'), text2: cssVar('--text-secondary'),
           muted: cssVar('--text-muted'), grid: cssVar('--grid'), surface: cssVar('--surface-1'), pos: cssVar('--pos'),
           neg: cssVar('--neg'), mid: cssVar('--mid'), dark: document.documentElement.dataset.theme !== 'light' };
}
const rgba = (hex, a) => { const h = hex.replace('#', ''); const n = parseInt(h, 16);
  return `rgba(${(n >> 16) & 255},${(n >> 8) & 255},${n & 255},${a})`; };
function layout(t, extra = {}) {
  return Object.assign({ paper_bgcolor: 'rgba(0,0,0,0)', plot_bgcolor: 'rgba(0,0,0,0)', margin: { l: 64, r: 24, t: 16, b: 44 },
    font: { color: t.text2, family: 'system-ui, sans-serif', size: 12 }, hovermode: 'x unified',
    xaxis: { gridcolor: t.grid, linecolor: t.grid, zeroline: false }, yaxis: { gridcolor: t.grid, linecolor: t.grid, zeroline: false },
    legend: { orientation: 'h', y: -0.18, font: { color: t.text2 } }, hoverlabel: { bgcolor: t.surface, font: { color: t.text } } }, extra);
}
const CFG = { displaylogo: false, responsive: true, modeBarButtonsToRemove: ['select2d', 'lasso2d'] };
const $ = (id) => document.getElementById(id);
const DATA = () => JSON.parse(document.getElementById('chart-data').textContent);
const endLabel = (x, y, text, color) => ({ x, y, text, showarrow: false, xanchor: 'right', yanchor: 'bottom', yshift: 6, font: { color: color, size: 12 } });
const fmtPct = (v) => (v == null ? 'n/a' : (v * 100).toFixed(1) + '%');

// Resolution of the growth and drawdown charts: bars, daily, weekly or monthly, as the run's data allows. The reader's
// choice is kept while they move between runs in the same page; each view opens at a sensible zoom.
let chartView = null;
function activeView(d) {
  if (!d.views) return d;                                  // a run saved before the views existed: one resolution
  if (!chartView || !d.views[chartView]) chartView = d.default_view;
  return d.views[chartView];
}
function renderViewButtons(d) {
  const box = $('chart-views');
  if (!box || !d.view_order) return;
  if (!chartView || !d.views[chartView]) chartView = d.default_view;
  box.replaceChildren(...d.view_order.map((o) => {
    const b = el('button', { type: 'button', 'aria-pressed': String(o.key === chartView), text: o.label });
    if (o.key === chartView) b.classList.add('on');
    b.addEventListener('click', () => { chartView = o.key; draw(); });
    return b;
  }));
}
function xaxisFor(t, v) {
  const ax = { type: 'date', gridcolor: t.grid, linecolor: t.grid, zeroline: false };
  if (v.buttons) ax.rangeselector = { bgcolor: t.surface, bordercolor: t.grid, borderwidth: 1, activecolor: rgba(t.s1, 0.25), font: { color: t.text2 },
    buttons: v.buttons.map((b) => ({ count: b.count, label: b.label, step: b.step, stepmode: 'backward' })).concat([{ step: 'all', label: 'All' }]) };
  const x = (v.equity || v.drawdown || {}).x;
  if (x && x.length && v.default_range !== 'all') {
    const end = x.at(-1);
    const from = new Date(new Date(end.replace(' ', 'T')).getTime() - (v.default_range === '5d' ? 7 : 365) * 86400000);
    const start = x.find((s) => new Date(s.replace(' ', 'T')) >= from);
    if (start) ax.range = [start, end];                    // five sessions fit in seven calendar days; a year otherwise
  }
  return ax;
}
function drawEquity(d, t) {
  const v = activeView(d);
  if (!$('equity') || !v || !v.equity) return;
  const log = $('log-scale') && $('log-scale').checked;
  const traces = [{ x: v.equity.x, y: v.equity.y, name: d.strategy_name, mode: 'lines', line: { color: t.s1, width: 2 }, hovertemplate: '$%{y:,.0f}' }];
  const ann = [endLabel(v.equity.x.at(-1), v.equity.y.at(-1), d.strategy_name, t.s1)];
  if (v.benchmark) {
    traces.push({ x: v.benchmark.x, y: v.benchmark.y, name: (d.benchmark_name || 'Benchmark') + ' (buy and hold)', mode: 'lines',
      line: { color: t.s2, width: 2 }, hovertemplate: '$%{y:,.0f}' });
    ann.push(endLabel(v.benchmark.x.at(-1), v.benchmark.y.at(-1), d.benchmark_name || 'Benchmark', t.s2));
  }
  Plotly.react('equity', traces, layout(t, { xaxis: xaxisFor(t, v), yaxis: { gridcolor: t.grid, linecolor: t.grid, tickprefix: '$', tickformat: ',.0f', type: log ? 'log' : 'linear' },
    annotations: ann, margin: { l: 72, r: 24, t: 24, b: 56 } }), CFG);
}
function drawDrawdown(d, t) {
  const v = activeView(d);
  if (!$('drawdown') || !v || !v.drawdown) return;
  const traces = [{ x: v.drawdown.x, y: v.drawdown.y, name: d.strategy_name, mode: 'lines', fill: 'tozeroy', fillcolor: rgba(t.s1, 0.25),
    line: { color: t.s1, width: 2 }, hovertemplate: '%{y:.1f}%' }];
  if (v.bench_drawdown) traces.push({ x: v.bench_drawdown.x, y: v.bench_drawdown.y, name: (d.benchmark_name || 'Benchmark'), mode: 'lines',
    line: { color: t.s2, width: 2 }, hovertemplate: '%{y:.1f}%' });
  Plotly.react('drawdown', traces, layout(t, { xaxis: xaxisFor(t, v), yaxis: { gridcolor: t.grid, linecolor: t.grid, ticksuffix: '%', title: { text: 'Fall from peak' } },
    legend: { orientation: 'h', y: -0.42, font: { color: t.text2 } }, margin: { l: 64, r: 24, t: 16, b: 76 } }), CFG);
}
// Zooming or using the range buttons on the growth chart moves the drawdown chart's time axis too, and back.
let zoomLock = false;
function linkZoom(a, b) {
  const ea = $(a), eb = $(b);
  if (!ea || !eb || !ea.on || !eb.on || ea.dataset.zoomLinked) return;
  ea.dataset.zoomLinked = '1';
  const follow = (src, dst) => (ev) => {
    if (zoomLock) return;
    let update = null;
    if (ev['xaxis.autorange'] === true || ev['xaxis.autorange']) update = { 'xaxis.autorange': true };
    else if (ev['xaxis.range[0]'] !== undefined && ev['xaxis.range[1]'] !== undefined) update = { 'xaxis.range': [ev['xaxis.range[0]'], ev['xaxis.range[1]']] };
    else if (Array.isArray(ev['xaxis.range']) && ev['xaxis.range'].length === 2) update = { 'xaxis.range': ev['xaxis.range'] };
    if (!update) return;
    zoomLock = true;
    Promise.resolve(Plotly.relayout(dst, update)).finally(() => { zoomLock = false; });
  };
  ea.on('plotly_relayout', follow(ea, eb));
  eb.on('plotly_relayout', follow(eb, ea));
}
function drawWalkforward(d, t) {
  if (!$('walkforward') || !d.walkforward.length) return;
  const x = d.walkforward.map((w) => w.window);
  Plotly.react('walkforward', [
    { type: 'bar', x, y: d.walkforward.map((w) => w.is), name: 'In-sample', marker: { color: t.s2 }, hovertemplate: 'Sharpe %{y:.2f}' },
    { type: 'bar', x, y: d.walkforward.map((w) => w.oos), name: 'Out-of-sample', marker: { color: t.s1 }, hovertemplate: 'Sharpe %{y:.2f}' }],
    layout(t, { barmode: 'group', bargap: 0.25, yaxis: { gridcolor: t.grid, linecolor: t.grid, title: { text: 'Sharpe ratio' }, zeroline: true, zerolinecolor: t.muted },
      xaxis: { title: { text: 'Start of the out-of-sample window' }, type: 'category', gridcolor: t.grid } }), CFG);
}
function niceTicks(lo, hi) {
  return [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500].filter((v) => v >= lo * 0.85 && v <= hi * 1.15);
}
function drawFan(d, t) {
  if (!$('fan') || !d.fan) return;
  const f = d.fan, n = f.p50.length, x = f.p50.map((_, i) => Math.round(i * (d.fan_days || n) / (n - 1)));
  const line = (y, name, extra) => Object.assign({ x, y, name, mode: 'lines', line: { width: 0 }, hoverinfo: 'y', showlegend: false }, extra);
  Plotly.react('fan', [
    line(f.p5, '5th'), line(f.p95, '5th to 95th percentile', { fill: 'tonexty', fillcolor: rgba(t.s1, 0.16), showlegend: true }),
    line(f.p25, '25th'), line(f.p75, '25th to 75th percentile', { fill: 'tonexty', fillcolor: rgba(t.s1, 0.32), showlegend: true }),
    { x, y: f.p50, name: 'Median', mode: 'lines', line: { color: t.s1, width: 2 }, hovertemplate: '%{y:.2f}x' }],
    layout(t, { yaxis: { gridcolor: t.grid, linecolor: t.grid, ticksuffix: 'x', title: { text: 'Growth of 1' }, type: 'log',
        tickmode: 'array', tickvals: niceTicks(Math.min(...f.p5), Math.max(...f.p95)), minor: { showgrid: false } },
      xaxis: { title: { text: 'Trading days' }, gridcolor: t.grid } }), CFG);
}
function drawKelly(d, t) {
  if (!$('kelly') || !d.kelly) return;
  const c = d.kelly, pt = d.kelly_point, g = d.kelly_at || {};
  const marks = [['quarter_kelly', 0.25 * pt, 'Quarter Kelly'], ['half_kelly', 0.5 * pt, 'Half Kelly'], ['full_kelly', pt, 'Full Kelly'], ['as_backtested', 1, 'As backtested']]
    .filter((m) => g[m[0]] != null);
  Plotly.react('kelly', [
    { x: c.multiple, y: c.annual_log_growth.map((v) => v * 100), mode: 'lines', name: 'Growth rate', line: { color: t.s1, width: 2 }, hovertemplate: '%{y:.1f}% a year at %{x:.2f}x' },
    { x: marks.map((m) => m[1]), y: marks.map((m) => g[m[0]] * 100), mode: 'markers+text', name: 'Sizing choices', text: marks.map((m) => m[2]),
      textposition: marks.map((m) => ({ quarter_kelly: 'top left', as_backtested: 'bottom right' }[m[0]] || 'top center')),
      textfont: { color: t.text2 }, marker: { size: 10, color: t.s1, line: { color: t.surface, width: 2 } }, hoverinfo: 'skip', showlegend: false }],
    layout(t, { hovermode: 'closest', xaxis: { title: { text: 'Position size, as a multiple of the size backtested' }, gridcolor: t.grid, ticksuffix: 'x' },
      yaxis: { gridcolor: t.grid, ticksuffix: '%', title: { text: 'Long-run growth a year (log)' }, zeroline: true, zerolinecolor: t.muted }, showlegend: false }), CFG);
}
function drawBars(id, labels, values, t, ytitle) {
  if (!$(id)) return;
  Plotly.react(id, [{ type: 'bar', x: labels, y: values.map((v) => v * 100), marker: { color: t.s1 }, text: values.map(fmtPct), textposition: 'outside',
    textfont: { color: t.text2 }, hoverinfo: 'skip', cliponaxis: false }],
    layout(t, { hovermode: false, bargap: 0.4, showlegend: false, yaxis: { gridcolor: t.grid, ticksuffix: '%', title: { text: ytitle }, rangemode: 'tozero' },
      margin: { l: 72, r: 24, t: 32, b: 56 } }), CFG);
}
function drawCosts(d, t) {
  if (!d.costs) return;
  const lv = d.costs.levels;
  drawBars('costs', lv.map((r) => r.cost_multiplier + 'x costs').concat(['1 bar late']), lv.map((r) => r.total_return).concat([d.costs.delayed_fill.total_return]), t, 'Total return');
}
function drawPricing(d, t) {
  if (!d.pricing) return;
  drawBars('pricing', d.pricing.cases.map((c) => c.case), d.pricing.cases.map((c) => c.total_return), t, 'Total return');
}
function drawCompare(t) {
  const el = $('compare'); if (!el) return;
  const d = DATA();
  Plotly.react('compare', [
    { x: d.a.x, y: d.a.y, name: d.a.name, mode: 'lines', line: { color: t.s1, width: 2 }, hovertemplate: '%{y:.2f}x' },
    { x: d.b.x, y: d.b.y, name: d.b.name, mode: 'lines', line: { color: t.s2, width: 2 }, hovertemplate: '%{y:.2f}x' }],
    layout(t, { yaxis: { gridcolor: t.grid, ticksuffix: 'x', title: { text: 'Growth of 1' }, type: $('log-scale') && $('log-scale').checked ? 'log' : 'linear' },
      annotations: [endLabel(d.a.x.at(-1), d.a.y.at(-1), d.a.short, t.s1), endLabel(d.b.x.at(-1), d.b.y.at(-1), d.b.short, t.s2)] }), CFG);
}
function drawForward(t) {
  const el = $('forward-chart'); if (!el) return;
  const d = JSON.parse($('forward-data').textContent), c = d.chart;
  const line = (y, name, color) => ({ x: c.x, y, name, mode: c.x.length > 1 ? 'lines' : 'markers', line: { color, width: 2 }, marker: { color, size: 8 }, hovertemplate: '%{y:.3f}x' });
  Plotly.react('forward-chart', [line(c.y, d.name, t.s1), line(c.expected, 'Backtest average pace', t.s2)],
    layout(t, { xaxis: { type: 'date', gridcolor: t.grid }, yaxis: { gridcolor: t.grid, ticksuffix: 'x', title: { text: 'Growth of 1' } } }), CFG);
}
function drawRadar(t) {
  const el = $('radar'); if (!el) return;
  const shapes = DATA().radar; if (!shapes) return;
  const narrow = el.clientWidth < 520;
  const short = { predictive: 'Skill', temporal: 'Stable', perturbation: 'Noise', parameters: 'Settings', independence: 'Differs' };
  const labels = shapes[0].axes.map((a) => narrow ? short[a.key] : a.label);   // the table below carries the full names
  const ring = (v) => v.concat(v[0]);
  const traces = shapes.map((s, i) => {
    const color = i ? t.s2 : t.s1;
    // a point that was not measured is left out of the outline rather than drawn at zero
    const keep = s.axes.map((a, k) => [a.score, labels[k]]).filter((p) => p[0] != null);
    return { type: 'scatterpolar', r: ring(keep.map((p) => p[0])), theta: ring(keep.map((p) => p[1])), name: s.name,
      mode: 'lines+markers', fill: 'toself', fillcolor: rgba(color, 0.15), line: { color, width: 2 }, hovertemplate: '%{theta}: %{r:.0%}' };
  });
  traces.unshift({ type: 'scatterpolar', r: ring(shapes[0].axes.map((a) => a.line)), theta: ring(labels), name: 'Line to reach',
    mode: 'lines', line: { color: t.muted, width: 1.5, dash: 'dash' }, hoverinfo: 'skip' });
  Plotly.react('radar', traces, layout(t, { hovermode: 'closest', margin: { l: narrow ? 60 : 90, r: narrow ? 60 : 90, t: 30, b: 60 },
    polar: { bgcolor: 'rgba(0,0,0,0)', angularaxis: { rotation: 90, direction: 'clockwise', gridcolor: t.grid, linecolor: t.grid, categoryorder: 'array', categoryarray: labels },
      radialaxis: { range: [0, 1], tickformat: '.0%', gridcolor: t.grid, linecolor: t.grid, angle: 54, tickangle: 0, tickfont: { size: 10 } } } }), CFG);
}
async function drawSurface(t) {
  const sel = $('surf-kind'); if (!sel) return;
  const [kind, what] = sel.value.split(':');
  const qs = new URLSearchParams({ kind, what, date: $('surf-date').value, right: $('surf-right').value });
  const box = $('surface'), msg = $('surf-msg');
  const r = await fetch(`/api/run/${window.RUN_ID}/surface?${qs}`);
  if (!r.ok) { msg.textContent = (await r.json()).detail || 'Could not draw this surface.'; Plotly.purge('surface'); return; }
  const s = await r.json();
  msg.textContent = (s.legs ? 'Legs: ' + s.legs.join(', ') + '. ' : '') + (s.note || '') + ' Prices are modelled, not quotes.';
  const blues = t.dark ? [[0, '#0d366b'], [0.5, '#2a78d6'], [1, '#cde2fb']] : [[0, '#cde2fb'], [0.5, '#3987e5'], [1, '#0d366b']];
  const div = [[0, t.neg], [0.5, t.mid], [1, t.pos]];
  const ax = (title) => ({ title: { text: title, font: { color: t.text2 } }, gridcolor: t.grid, color: t.text2, backgroundcolor: 'rgba(0,0,0,0)', showbackground: false });
  Plotly.react('surface', [{ type: 'surface', x: s.x, y: s.y, z: s.z, colorscale: s.scale === 'diverging' ? div : blues,
    cmid: s.scale === 'diverging' ? 0 : undefined, colorbar: { title: { text: s.z_label, font: { color: t.text2 } }, tickfont: { color: t.text2 } },
    hovertemplate: s.x_label + ' %{x:.1f}<br>' + s.y_label + ' %{y:.1f}<br>' + s.z_label + ' %{z:.4f}<extra></extra>' }],
    { paper_bgcolor: 'rgba(0,0,0,0)', margin: { l: 0, r: 0, t: 36, b: 0 }, title: { text: s.title, font: { color: t.text2, size: 13 } },
      scene: { xaxis: ax(s.x_label), yaxis: ax(s.y_label), zaxis: ax(s.z_label), camera: { eye: { x: 1.6, y: -1.6, z: 0.9 } } } }, CFG);
}
function draw() {
  const t = tokens();
  if ($('chart-data') && !$('compare')) {
    const d = DATA();
    renderViewButtons(d);
    drawEquity(d, t); drawDrawdown(d, t); linkZoom('equity', 'drawdown'); drawWalkforward(d, t); drawFan(d, t); drawKelly(d, t); drawCosts(d, t); drawPricing(d, t);
  }
  drawCompare(t);
  drawRadar(t);
  drawForward(t);
  drawSurface(t);
}
// Result page tabs. Without this script every section simply shows, one after another.
function setupTabs() {
  const tabs = [...document.querySelectorAll('[data-tab]')], panels = [...document.querySelectorAll('[data-panel]')];
  if (!tabs.length) return;
  const show = (name) => {
    tabs.forEach((a) => a.setAttribute('aria-selected', String(a.dataset.tab === name)));
    panels.forEach((p) => { p.hidden = p.dataset.panel !== name; });
    // a chart drawn while its tab was hidden has the wrong width until it is resized
    panels.filter((p) => !p.hidden).forEach((p) => p.querySelectorAll('.js-plotly-plot').forEach((c) => Plotly.Plots.resize(c)));
  };
  const fromHash = () => {
    const h = location.hash.slice(1), named = tabs.find((a) => a.dataset.tab === h || 'tab-' + a.dataset.tab === h);
    if (named) return named.dataset.tab;
    const target = h && document.getElementById(h), panel = target && target.closest('[data-panel]');
    return panel ? panel.dataset.panel : tabs[0].dataset.tab;
  };
  document.querySelectorAll('[data-tab], [data-goto]').forEach((a) => a.addEventListener('click', (e) => {
    e.preventDefault();
    const name = a.dataset.tab || a.dataset.goto;
    history.replaceState(null, '', '#' + name);
    show(name);
  }));
  window.addEventListener('hashchange', () => show(fromHash()));
  show(fromHash());
}
function setTheme(mode) {
  if (mode) document.documentElement.dataset.theme = mode; else delete document.documentElement.dataset.theme;
  try { localStorage.setItem('theme', mode || ''); } catch (e) {}
  draw();
}
document.addEventListener('DOMContentLoaded', () => {
  try { const m = localStorage.getItem('theme'); if (m) document.documentElement.dataset.theme = m; } catch (e) {}
  const tb = $('theme-toggle');
  if (tb) tb.addEventListener('click', () => { const dark = tokens().dark; setTheme(dark ? 'light' : 'dark'); });
  document.querySelectorAll('[data-redraw]').forEach((el) => el.addEventListener('change', draw));
  const f = $('run-filter');
  if (f) f.addEventListener('input', () => { const q = f.value.toLowerCase();
    document.querySelectorAll('#runs-table tbody tr').forEach((tr) => { tr.hidden = !tr.textContent.toLowerCase().includes(q); }); });
  draw();
  setupTabs();
});
