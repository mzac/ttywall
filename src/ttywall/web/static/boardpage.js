// The form of a source page in the page editor (#742, graphics scenes of core/pagescenes.py): the source it shows and
// the page's few options, stored in the page's `graphics` option; keys the form does not show (tz, hour_format) are kept.
// The text preview shows what text displays get: the source's own widgets.
(function () {
  'use strict';
  // one entry per scene: the widgets a source must have, the title a page gets without one, extra fields
  var SCENES = {
    starlink: { name: 'Starlink page', widgets: ['status', 'outages'], title: 'Starlink' },
    hfprop: { name: 'HF propagation page', widgets: ['bands', 'solar'], title: 'HF propagation' },
    satellites: { name: 'satellites page', widgets: ['sky', 'passes', 'tiles'], title: 'Satellites', check: ['show_position', 'show your position on the world map (anybody who sees the display then sees roughly where you are)'] },
    transit: { name: 'departure board', widgets: ['board', 'alerts'], title: 'Departures', list: ['stops', 'Stops (stop ids, comma separated; empty: all)'] },
    observatory: { name: 'observatory page', widgets: ['status', 'guiding', 'equipment'], title: 'Observatory', check: ['stars', 'bright stars on the sky chart', true], select: ['east', 'East on the chart', [['left', 'left (the sky as you look up)'], ['right', 'right (as a map)']]] },
    energy: { name: 'energy', widgets: ['flow', 'today', 'power'], title: 'Energy', number: ['px_per_kw', 'Ribbon width in pixels per kW (empty: fitted to the installation)', 1, 200] },
  };

  function sources(scene, widgets) {
    var seen = {}, need = SCENES[scene].widgets;
    widgets.forEach(function (w) {
      if (!w.source) return;  // core widgets belong to no source
      var s = seen[w.source] = seen[w.source] || {};
      s[w.widget.slice(w.source.length + 1)] = true;
    });
    return Object.keys(seen).filter(function (s) { return need.every(function (n) { return seen[s][n]; }); }).sort();
  }

  function create(o) {
    var el = o.el, root = o.root, g = {}, scene = 'transit', locked = false, dom = {};

    function field(label, node) { return el('label', {}, [label + ' ', node]); }
    function build() {
      var spec = SCENES[scene];
      root.textContent = '';
      dom.source = el('select', { 'aria-label': 'page source', 'data-nodirty': true });
      dom.title = el('input', { type: 'text', maxlength: '40', 'aria-label': 'heading', placeholder: spec.title, 'data-nodirty': true });
      dom.list = spec.list ? el('input', { type: 'text', 'aria-label': spec.list[0], 'data-nodirty': true }) : null;
      dom.number = spec.number ? el('input', { type: 'number', min: String(spec.number[2]), max: String(spec.number[3]), step: 'any', 'aria-label': spec.number[0], 'data-nodirty': true }) : null;
      dom.check = spec.check ? el('input', { type: 'checkbox', 'aria-label': spec.check[0], 'data-nodirty': true }) : null;
      dom.select = spec.select ? el('select', { 'aria-label': spec.select[1], 'data-nodirty': true }) : null;
      if (dom.select) spec.select[2].forEach(function (v) { dom.select.appendChild(el('option', { value: v[0], text: v[1] })); });
      dom.alerts = el('input', { type: 'checkbox', 'aria-label': 'alert border', 'data-nodirty': true });
      [dom.source, dom.title, dom.list, dom.number, dom.check, dom.select, dom.alerts].forEach(function (n) { if (n) n.addEventListener('change', o.onChange); });
      root.appendChild(el('p', { class: 'actions' }, [field('Source', dom.source), field('Heading', dom.title)]));
      if (dom.list) root.appendChild(el('p', {}, [field(spec.list[1], dom.list)]));
      if (dom.number) root.appendChild(el('p', {}, [field(spec.number[1], dom.number)]));
      if (dom.check) root.appendChild(el('p', {}, [el('label', { class: 'inline' }, [dom.check, ' ' + spec.check[1]])]));
      if (dom.select) root.appendChild(el('p', {}, [field(spec.select[1], dom.select)]));
      root.appendChild(el('p', {}, [el('label', { class: 'inline' }, [dom.alerts, ' coloured border while there is a problem'])]));
      dom.note = el('p', { class: 'dim' });
      root.appendChild(dom.note);
      root.dataset.scene = scene;
    }

    return {
      scenes: function () { return Object.keys(SCENES); },
      // gfx: the page's graphics option or null for a new page; widgets: the editor's widget list
      show: function (name, gfx, widgets, isLocked) {
        scene = name; locked = !!isLocked;
        build();
        g = JSON.parse(JSON.stringify(gfx || { scene: scene }));
        var ids = sources(scene, widgets), spec = SCENES[scene];
        if (g.source && ids.indexOf(g.source) < 0) ids.push(g.source);
        ids.forEach(function (s) { dom.source.appendChild(el('option', { value: s, text: s })); });
        if (g.source) dom.source.value = g.source;
        dom.title.value = g.title || '';
        if (dom.list) dom.list.value = (g[spec.list[0]] || []).join(', ');
        if (dom.number) dom.number.value = typeof g[spec.number[0]] === 'number' ? g[spec.number[0]] : '';
        if (dom.check) dom.check.checked = typeof g[spec.check[0]] === 'boolean' ? g[spec.check[0]] : !!spec.check[2];
        if (dom.select) dom.select.value = g[spec.select[0]] || spec.select[2][0][0];
        dom.alerts.checked = g.alerts !== false;
        dom.note.textContent = (ids.length ? '' : 'There is no source for this page yet: add one under Sources first. ') +
          'A picture on graphics displays; text displays and the preview show the source\'s own boxes.';
        [dom.source, dom.title, dom.list, dom.number, dom.check, dom.select, dom.alerts].forEach(function (n) { if (n) n.disabled = locked; });
      },
      collect: function () {
        var out = JSON.parse(JSON.stringify(g)), spec = SCENES[scene];
        out.scene = scene;
        if (dom.source.value) out.source = dom.source.value; else delete out.source;
        var t = dom.title.value.trim();
        if (t) out.title = t; else delete out.title;
        if (dom.list) {
          var items = dom.list.value.split(',').map(function (x) { return x.trim(); }).filter(Boolean);
          if (items.length) out[spec.list[0]] = items; else delete out[spec.list[0]];
        }
        if (dom.number) {
          var v = dom.number.value.trim();
          if (v) out[spec.number[0]] = Number(v); else delete out[spec.number[0]];
        }
        if (dom.check) {  // only what differs from the default is stored
          if (dom.check.checked !== !!spec.check[2]) out[spec.check[0]] = dom.check.checked; else delete out[spec.check[0]];
        }
        if (dom.select) { if (dom.select.value !== spec.select[2][0][0]) out[spec.select[0]] = dom.select.value; else delete out[spec.select[0]]; }
        if (dom.alerts.checked && !('alerts' in g)) delete out.alerts; else out.alerts = dom.alerts.checked;
        return out;
      },
    };
  }
  window.TTYBoardPage = { create: create, scenes: Object.keys(SCENES) };
})();
