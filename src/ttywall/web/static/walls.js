// Walls page (#134): the walls with their members and commands, an editor for the grid, and a preview of the whole wall.
(function () {
  'use strict';
  if (document.body.dataset.page !== 'walls') return;
  var $ = function (id) { return document.getElementById(id); };
  var data = JSON.parse($('walls-data').textContent);
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  var csrf = csrfMeta ? csrfMeta.content : '';
  var state = { walls: [], displays: [], pages: [] }, editing = null, busy = false;
  function visible(s) {
    return String(s).replace(/[\u0000-\u0008\u000a-\u001f\u007f]/g, function (c) {
      return c === '\u007f' ? '\u2421' : String.fromCharCode(0x2400 + c.charCodeAt(0));
    }).replace(/[\u0080-\u009f]/g, '\ufffd').replace(/[\u202a-\u202e\u2066-\u2069\u200e\u200f]/g, '\u00b7');
  }
  function api(method, path, body) {
    var h = { 'Accept': 'application/json' }, o = { method: method, headers: h, credentials: 'same-origin' };
    if (body !== undefined) { h['Content-Type'] = 'application/json'; o.body = JSON.stringify(body); }
    if (method !== 'GET') h['X-CSRF-Token'] = csrf;
    return fetch('api/v1/' + path, o).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) { var e = new Error((d.error && d.error.message) || ('HTTP ' + r.status)); e.status = r.status; throw e; }
        return d;
      });
    });
  }
  function err(e) { $('form-error').textContent = visible(e.message || e); }
  function clearErr() { $('form-error').textContent = ''; $('save-result').textContent = ''; }
  function el(tag, attrs, kids) {
    var n = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { if (k === 'text') n.textContent = visible(attrs[k]); else if (attrs[k] != null) n.setAttribute(k, attrs[k]); });
    (kids || []).forEach(function (c) { n.appendChild(typeof c === 'string' ? document.createTextNode(visible(c)) : c); });
    return n;
  }
  function btn(label, fn) { var b = el('button', { type: 'button', 'class': 'act', text: label }); b.addEventListener('click', fn); return b; }

  // ---- the list
  function command(w, body) { clearErr(); api('POST', 'walls/' + encodeURIComponent(w.id) + '/command', body).then(load, err); }
  function renderList() {
    var tb = $('walls').querySelector('tbody'); tb.textContent = '';
    [].forEach.call(document.querySelectorAll('nav.sidemenu [data-count=walls]'), function (c) { c.textContent = state.walls.length; });
    if (!state.walls.length) window.TTYForms.empty(tb, 6, 'no walls yet: a wall shows one page across several displays; until then every display shows its own page', '#wall-new', 'New wall');
    state.walls.forEach(function (w) {
      var acts = [btn('Preview', function () { preview({ id: w.id }); })];
      if (!data.locked && !data.readonly) acts.push(btn('Edit', function () { edit(w); }));
      if (!data.locked && !data.readonly) acts.push(btn('Delete', function () {
        if (!window.confirm('Delete wall ' + w.id + '? The displays show their own pages again.')) return;
        clearErr(); var all = allDocs(); delete all[w.id]; save(all, 'Deleted wall ' + w.id);
      }));
      if (w.enabled) {
        acts.push(btn('Screen on', function () { command(w, { command: 'screen', on: true }); }));
        acts.push(btn('Screen off', function () { command(w, { command: 'screen', on: false }); }));
        acts.push(btn('Identify', function () { command(w, { command: 'identify' }); }));
        if (!w.page) { acts.push(btn('Rotation on', function () { command(w, { command: 'rotate', on: true }); })); acts.push(btn('Rotation off', function () { command(w, { command: 'rotate', on: false }); })); }
        if (!w.page) { acts.push(btn('Previous page', function () { command(w, { command: 'prev_page' }); })); acts.push(btn('Next page', function () { command(w, { command: 'next_page' }); })); }
      }
      var cells = w.grid.length + ' x ' + w.grid[0].length;
      tb.appendChild(el('tr', {}, [el('td', { text: w.id + (w.enabled ? '' : ' (off)') }), el('td', { text: cells }),
        el('td', { text: (w.shown_page || '-') + (w.page ? ' (fixed)' : '') }),
        el('td', { text: w.connected + ' of ' + w.members.length + ' connected' }),
        el('td', { text: w.size ? w.size.cols + 'x' + w.size.rows : '-' }), el('td', {}, [el('div', { 'class': 'wall-acts' }, acts)])]));
    });
  }
  function load() {
    if (busy) return Promise.resolve(); busy = true;
    return api('GET', 'walls').then(function (d) { busy = false; state = d; renderList(); }, function (e) { busy = false; err(e); });
  }

  // ---- the editor
  function cur() { return { rows: Math.max(1, Math.min(8, +$('w-rows').value || 1)), cols: Math.max(1, Math.min(8, +$('w-cols').value || 1)) }; }
  function drawGrid(grid) {
    var c = cur(), box = $('w-grid'); box.textContent = '';
    box.style.gridTemplateColumns = 'repeat(' + c.cols + ', minmax(0, 1fr))';
    for (var r = 0; r < c.rows; r++) for (var k = 0; k < c.cols; k++) {
      var sel = el('select', { 'aria-label': 'display at row ' + (r + 1) + ', column ' + (k + 1) + (r === 0 && k === 0 ? ' (lead)' : '') });
      sel.dataset.r = r; sel.dataset.k = k;
      sel.appendChild(el('option', { value: '', text: '(choose)' }));
      state.displays.forEach(function (d) { sel.appendChild(el('option', { value: d, text: d })); });
      var v = grid && grid[r] && grid[r][k]; if (v) sel.value = v;
      box.appendChild(sel);
    }
  }
  function readGrid() {
    var c = cur(), g = [];
    for (var r = 0; r < c.rows; r++) g.push([]);
    Array.prototype.forEach.call($('w-grid').querySelectorAll('select'), function (s) { g[+s.dataset.r][+s.dataset.k] = s.value; });
    return g;
  }
  function readDoc() {
    var doc = { grid: readGrid(), enabled: $('w-enabled').checked };
    if ($('w-page').value) doc.page = $('w-page').value;
    var bc = +$('w-bz-cols').value || 0, br = +$('w-bz-rows').value || 0;
    if (bc || br) doc.bezel = { cols: bc, rows: br };
    return doc;
  }
  function edit(w) {
    editing = w ? w.id : null; clearErr();
    $('wall-prev').hidden = true;
    $('wall-title').textContent = w ? 'Edit wall ' + w.id : 'New wall';
    $('w-id').value = w ? w.id : ''; $('w-id').disabled = !!w;
    $('w-rows').value = w ? w.grid.length : 1; $('w-cols').value = w ? w.grid[0].length : 2;
    $('w-enabled').checked = w ? w.enabled : true;
    var ps = $('w-page'); ps.textContent = '';
    ps.appendChild(el('option', { value: '', text: 'follow the lead' }));
    state.pages.forEach(function (p) { ps.appendChild(el('option', { value: p, text: p })); });
    ps.value = w && w.page ? w.page : '';
    $('w-bz-cols').value = w ? w.bezel.cols : 0; $('w-bz-rows').value = w ? w.bezel.rows : 0;
    drawGrid(w ? w.grid : null);
    $('wall-edit').appendChild($('wall-prev'));   // the preview belongs to the dialog while it is open
    window.TTYModal.openBox($('wall-edit'), { wide: true, focus: w ? $('w-rows') : $('w-id'), onClose: function () { editing = null; prevHome(); } });
  }
  var prevParent = $('wall-prev').parentNode;   // taken before the dialog moves anything
  function prevHome() { $('wall-prev').hidden = true; prevParent.appendChild($('wall-prev')); }
  function closeEdit() { window.TTYModal.close($('wall-edit'), true); }
  function allDocs() {
    var out = {};
    state.walls.forEach(function (w) {
      var d = { grid: w.grid, enabled: w.enabled }; if (w.page) d.page = w.page;
      if (w.bezel.cols || w.bezel.rows) d.bezel = w.bezel;
      out[w.id] = d;
    });
    return out;
  }
  function save(walls, done) {
    return api('PUT', 'settings/walls', { settings: walls }).then(function () { $('save-result').textContent = done; return load(); }, err);
  }
  if (data.locked || data.readonly) {   // the server refuses the change: no dialog, and the empty list says why
    $('wall-new').disabled = true;
    $('wall-new').title = data.readonly ? 'read-only: TTYWALL_CONFIG_READONLY' : 'managed by the configuration file';
  }
  $('wall-new').addEventListener('click', function () { edit(null); });
  $('wall-cancel').addEventListener('click', function () { window.TTYModal.close($('wall-edit')); });
  Array.prototype.forEach.call(['w-rows', 'w-cols'], function (id) { $(id).addEventListener('change', function () { drawGrid(readGrid()); }); });
  $('wall-form').addEventListener('submit', function (ev) {
    ev.preventDefault(); clearErr();
    var id = editing || $('w-id').value.trim();
    if (!id) { err('Give the wall an id'); return; }
    if (!editing && state.walls.some(function (w) { return w.id === id; })) { err('A wall ' + id + ' exists already: use its Edit button'); return; }
    var doc = readDoc();
    if (doc.grid.some(function (r) { return r.some(function (d) { return !d; }); })) { err('Choose a display for every place'); return; }
    var all = allDocs(); all[id] = doc;
    save(all, 'Saved wall ' + id).then(function () { if (!$('form-error').textContent) closeEdit(); });
  });
  $('wall-preview-btn').addEventListener('click', function () { clearErr(); preview({ wall: readDoc() }); });

  // ---- the whole-wall preview: the combined canvas with every member's slice outlined
  var BASE = 12;
  function preview(body) {
    api('POST', 'walls/preview', body).then(function (d) {
      $('wall-prev').hidden = false;
      var pre = $('wall-screen'), fit = $('wall-fit');
      window.TTYDraw.drawRuns(pre, d.lines, d.palette);
      var m = $('wall-meter').getBoundingClientRect(), cw = m.width / 10;
      var k = Math.min(1.0, Math.max(0.2, (fit.clientWidth || 800) / (d.cols * cw)));
      pre.style.fontSize = (BASE * k).toFixed(2) + 'px';
      var m2 = $('wall-meter'); m2.style.fontSize = (BASE * k).toFixed(2) + 'px';
      var r2 = m2.getBoundingClientRect(), w1 = r2.width / 10, h1 = r2.height;
      var sl = $('wall-slices'); sl.textContent = '';
      d.members.forEach(function (mb) {
        var b = el('div', { 'class': 'wall-slice' + (mb.connected ? '' : ' off') }, [el('span', { text: mb.id + ' ' + mb.cols + 'x' + mb.rows + (mb.connected ? '' : ' (not connected)') })]);
        b.style.left = (mb.x * w1) + 'px'; b.style.top = (mb.y * h1) + 'px';
        b.style.width = (mb.cols * w1) + 'px'; b.style.height = (mb.rows * h1) + 'px';
        sl.appendChild(b);
      });
      $('wall-prev-info').textContent = d.cols + 'x' + d.rows + ' cells, page ' + d.page + '. Dashed outlines: the part each display gets; a dotted one is a display that is not connected (drawn at the size it last reported, else 160x45).';
    }, err);
  }
  load(); setInterval(function () { if (!document.hidden && $('wall-edit').hidden) load(); }, 5000);
})();
