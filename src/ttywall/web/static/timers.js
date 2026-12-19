// Timers page (#105): live list with commands, quick timer, and the definitions kept in the options of timer sources.
(function () {
  'use strict';
  if (document.body.dataset.page !== 'timers') return;
  var $ = function (id) { return document.getElementById(id); };
  var data = JSON.parse($('timers-data').textContent);
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  var csrf = csrfMeta ? csrfMeta.content : '';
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
  function btn(label, fn, cls) { var b = el('button', { type: 'button', 'class': cls || 'act', text: label }); b.addEventListener('click', fn); return b; }
  function act(key, action, body) { clearErr(); return api('POST', 'timers/' + key + '/' + action, body || {}).then(refresh, function (e) { err(e); refresh(); }); }

  // ---- live list
  function renderNow(d) {
    var tb = $('timers').querySelector('tbody'); tb.textContent = '';
    if (!d.timers.length) tb.appendChild(el('tr', {}, [el('td', { colspan: 7, 'class': 'empty', text: d.sources.length ? 'no timers defined yet' : 'no timer source yet: ' + (data.can_admin ? 'create one under Definitions' : 'ask an administrator') })]));
    d.timers.forEach(function (t) {
      var acts = [];
      if (data.can_control) {
        var has = function (a) { return t.actions.indexOf(a) >= 0; };
        if (has('start') && (t.state === 'idle' || t.state === 'finished')) acts.push(btn('Start', function () { act(t.key, 'start'); }));
        if (has('pause') && t.state === 'running') acts.push(btn('Pause', function () { act(t.key, 'pause'); }));
        if (has('resume') && t.state === 'paused') acts.push(btn('Resume', function () { act(t.key, 'resume'); }));
        if (has('add') && t.kind === 'timer' && t.state !== 'idle') acts.push(btn('+1 min', function () { act(t.key, 'add', { seconds: 60 }); }));
        if (has('cancel') && t.state !== 'idle') acts.push(btn(t.kind === 'stopwatch' ? 'Reset' : 'Cancel', function () { act(t.key, 'cancel'); }));
      }
      var prog = t.progress == null ? '' : Math.round(t.progress * 100) + '%';
      tb.appendChild(el('tr', {}, [el('td', { text: t.label + (t.quick ? ' (quick)' : '') }), el('td', { text: t.kind }), el('td', { text: t.state }),
        el('td', { text: t.text, 'class': 'num' }), el('td', { text: prog }), el('td', { text: t.by ? t.by : '' }), el('td', {}, acts)]));
    });
  }
  var busy = false;
  function refresh() {
    if (busy) return Promise.resolve(); busy = true;
    return api('GET', 'timers').then(function (d) { busy = false; renderNow(d); }, function (e) { busy = false; err(e); });
  }
  refresh(); setInterval(function () { if (!document.hidden) refresh(); }, 1000);

  $('quick-form').addEventListener('submit', function (ev) {
    ev.preventDefault(); clearErr();
    api('POST', 'timers/quick', { label: $('quick-label').value, minutes: Number($('quick-minutes').value) }).then(refresh, err);
  });
  if (!data.can_control) $('quick-box').hidden = true;

  // ---- definitions (administrators): the options of a timer source
  if (!data.can_admin) return;
  $('defs-box').hidden = false; $('tz').textContent = visible(data.timezone);
  var sources = {}, current = null, editing = null;
  function loadSources() {
    return api('GET', 'plugins').then(function (d) {
      sources = {};
      d.plugins.filter(function (p) { return p.type === 'timer'; }).forEach(function (p) { sources[p.id] = p; });
      var sel = $('def-source'); var keep = sel.value; sel.textContent = '';
      Object.keys(sources).sort().forEach(function (id) { sel.appendChild(el('option', { value: id, text: id + (sources[id].locked ? ' (file)' : '') })); });
      if (keep && sources[keep]) sel.value = keep;
      current = sel.value || null;
      renderDefs();
    }, err);
  }
  function summary(t) {
    var kind = t.kind || 'timer';  // kind is optional in the options: a timer
    if (kind === 'timer') return String(t.duration);
    if (kind === 'countdown') return (t.target || '') + (t.repeat && t.repeat !== 'none' ? ' (' + t.repeat + ')' : '');
    return 'counts up';
  }
  function items(t) { var o = []; if (t.finish_item && t.finish_item !== 'off') o.push('finished: ' + t.finish_item); if (t.last_minutes) o.push('last ' + t.last_minutes + ' min'); return o.join(', '); }
  function timersOf(src) { return ((src.config || {}).timers || []).slice(); }
  function save(src, list) {
    var cfg = JSON.parse(JSON.stringify(src.config || {})); delete cfg.id; delete cfg.type; cfg.timers = list;
    return api('PUT', 'plugins/' + encodeURIComponent(src.id), { config: cfg, enabled: src.enabled }).then(function () { $('save-result').textContent = 'Saved'; return loadSources().then(refresh).then(function () { return true; }); }, function (e) { err(e); return false; });
  }
  function renderDefs() {
    var tb = $('defs').querySelector('tbody'); tb.textContent = '';
    var src = current && sources[current];
    $('def-new').disabled = !src || src.locked || data.readonly;
    if (!src) { tb.appendChild(el('tr', {}, [el('td', { colspan: 6, 'class': 'empty', text: 'no timer source yet' })])); return; }
    $('tz').textContent = visible((src.config || {}).timezone || data.timezone);
    var list = timersOf(src);
    if (!list.length) tb.appendChild(el('tr', {}, [el('td', { colspan: 6, 'class': 'empty', text: 'no timers defined' })]));
    list.forEach(function (t, i) {
      var locked = src.locked || data.readonly;
      tb.appendChild(el('tr', {}, [el('td', { text: t.id }), el('td', { text: t.label || '' }), el('td', { text: t.kind || 'timer' }), el('td', { text: summary(t) }), el('td', { text: items(t) }),
        el('td', {}, locked ? [] : [btn('Edit', function () { edit(i); }), btn('Delete', function () { if (!confirm('Delete timer ' + t.id + '?')) return; list.splice(i, 1); save(src, list); })])]));
    });
  }
  function kindShown() { var k = $('d-kind').value; document.querySelectorAll('#def-form [data-for]').forEach(function (p) { p.hidden = p.dataset['for'] !== k; }); }
  $('d-kind').addEventListener('change', kindShown);
  function edit(i) {
    var src = sources[current], list = timersOf(src), t = i == null ? { kind: 'timer', duration: '25m' } : list[i];
    editing = i; clearErr();
    $('def-title').textContent = i == null ? 'New timer' : 'Timer ' + visible(t.id);
    $('d-id').value = t.id || ''; $('d-id').disabled = i != null; $('d-label').value = t.label || ''; $('d-kind').value = t.kind || 'timer';
    $('d-duration').value = t.duration == null ? '' : t.duration; $('d-target').value = t.target || ''; $('d-start').value = t.start || '';
    $('d-repeat').value = t.repeat || 'none'; $('d-role').value = t.role || 'accent'; $('d-seconds').checked = t.seconds !== false; $('d-bell').checked = t.bell === true;
    $('d-finish').value = t.finish_item || 'off'; $('d-hold').value = t.finish_hold == null ? 10 : t.finish_hold;
    $('d-last').value = t.last_minutes || 0; $('d-last-sev').value = t.last_severity || 'info';
    kindShown(); $('def-edit').hidden = false; $('def-edit').scrollIntoView({ block: 'nearest' });
  }
  $('def-new').addEventListener('click', function () { edit(null); });
  $('def-cancel').addEventListener('click', function () { $('def-edit').hidden = true; });
  $('def-source').addEventListener('change', function () { current = $('def-source').value; renderDefs(); });
  $('def-form').addEventListener('submit', function (ev) {
    ev.preventDefault(); clearErr();
    var src = sources[current], list = timersOf(src), kind = $('d-kind').value;
    var t = { id: $('d-id').value.trim(), kind: kind, role: $('d-role').value, seconds: $('d-seconds').checked };
    if (!t.id) return err(new Error('give the timer an id'));
    if ($('d-label').value) t.label = $('d-label').value;
    if (kind === 'timer') t.duration = $('d-duration').value.trim() || '5m';
    if (kind === 'countdown') {
      t.target = $('d-target').value.trim(); if ($('d-start').value.trim()) t.start = $('d-start').value.trim();
      if ($('d-repeat').value !== 'none') t.repeat = $('d-repeat').value;
    }
    if ($('d-bell').checked) t.bell = true;
    if ($('d-finish').value !== 'off') { t.finish_item = $('d-finish').value; t.finish_hold = Number($('d-hold').value); }
    if (Number($('d-last').value) > 0) { t.last_minutes = Number($('d-last').value); t.last_severity = $('d-last-sev').value; }
    if (editing == null) { if (list.some(function (x) { return x.id === t.id; })) return err(new Error('there is a timer with this id already')); list.push(t); }
    else { if (list[editing].timezone) t.timezone = list[editing].timezone; list[editing] = t; }  // a zone set in YAML stays
    save(src, list).then(function (ok) { if (ok) $('def-edit').hidden = true; });
  });
  $('src-new').addEventListener('click', function () {
    var id = prompt('Name of the new timer source', 'timers'); if (!id) return;
    api('POST', 'plugins', { id: id.trim(), type: 'timer', config: { timers: [] } }).then(function () { $('save-result').textContent = 'Source created'; return loadSources(); }, err);
  });
  loadSources();
})();
