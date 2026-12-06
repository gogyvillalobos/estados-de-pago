/* Ayudas comunes para gráficos interactivos (Chart.js) */
(function () {
  const css = getComputedStyle(document.documentElement);
  const v = n => css.getPropertyValue(n).trim();
  window.SERIES = [1, 2, 3, 4, 5, 6, 7, 8].map(i => v('--series-' + i));
  window.SUPERFICIE = v('--surface') || '#fff';
  window.OSCURO = document.documentElement.getAttribute('data-bs-theme') === 'dark';
  window.fmtPesos = x => (x < 0 ? '-$' : '$') + Math.round(Math.abs(x)).toLocaleString('es-CL');
  window.fmtM = x => { const a = Math.abs(x); return a >= 1e9 ? (x / 1e9).toLocaleString('es-CL', { maximumFractionDigits: 2 }) + ' MM' : a >= 1e6 ? (x / 1e6).toLocaleString('es-CL', { maximumFractionDigits: 1 }) + 'M' : Math.round(x).toLocaleString('es-CL'); };
  window.fmtPct = x => (x == null ? '—' : x.toLocaleString('es-CL', { maximumFractionDigits: 1 }) + '%');
  if (!window.Chart) return;
  Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
  Chart.defaults.font.size = 12;
  Chart.defaults.color = v('--muted') || '#667085';
  Chart.defaults.maintainAspectRatio = false;
  Chart.defaults.interaction = { mode: 'nearest', intersect: false, axis: 'x' };
  Chart.defaults.plugins.legend.labels.usePointStyle = true;
  Chart.defaults.plugins.legend.labels.boxWidth = 8;
  Chart.defaults.plugins.legend.position = 'bottom';
  Object.assign(Chart.defaults.plugins.tooltip, { backgroundColor: OSCURO ? '#2a3140' : '#191919', padding: 10, cornerRadius: 8, titleFont: { weight: '600' }, boxPadding: 4, usePointStyle: true });
  Chart.defaults.elements.bar.borderRadius = 4;
  Chart.defaults.elements.bar.borderSkipped = 'start';
  Chart.defaults.elements.line.borderWidth = 2;
  Chart.defaults.elements.point.radius = 3;
  Chart.defaults.elements.point.hoverRadius = 6;
  Chart.defaults.scale.grid.color = v('--grid') || '#eef1f5';
  Chart.defaults.scale.border = { display: false };
  // Cursor de mano cuando el gráfico permite hacer clic
  window.clicable = (handler) => ({
    onHover: (e, els) => { e.native.target.style.cursor = els.length ? 'pointer' : 'default'; },
    onClick: (e, els, chart) => { if (els.length) handler(els[0], chart); },
  });
})();
