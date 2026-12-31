// Timers page (#105, redesigned in #204): what runs now with one-click controls, the quick timer, a form per kind of
// timer (kept in the options of timer sources), where each is shown, and Home Assistant's own timers (read only).
(function () {
  'use strict';
  if (document.body.dataset.page !== 'timers') return;
  var $ = function (id) { return document.getElementById(id); };
  var data = JSON.parse($('timers-data').textContent);
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  var csrf = csrfMeta ? csrfMeta.content : '';
  var M = window.TTYModal;
  var DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];
  var DAY = { mon: 'Mon', tue: 'Tue', wed: 'Wed', thu: 'Thu', fri: 'Fri', sat: 'Sat', sun: 'Sun' };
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
  function said(text) { $('save-result').textContent = visible(text); }
  function el(tag, attrs, kids) {
    var n = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { if (k === 'text') n.textContent = visible(attrs[k]); else if (attrs[k] != null) n.setAttribute(k, attrs[k]); });
    (kids || []).forEach(function (c) { if (c) n.appendChild(typeof c === 'string' ? document.createTextNode(visible(c)) : c); });
    return n;
  }
  function btn(label, fn, cls, name) { var b = el('button', { type: 'button', 'class': cls, text: label, 'aria-label': name }); b.addEventListener('click', fn); return b; }
  function cell(label, kids, cls) { return el('td', { 'data-label': label, 'class': cls }, kids); }
  function emptyRow(tb, cols, text, add, label) { window.TTYForms.empty(tb, cols, text, add, label); }

  // ---- times ------------------------------------------------------------------------------------------------
  var skew = 0;  // server clock minus this browser's, seconds
  function now() { return Date.now() / 1000 + skew; }
  function span(sec) {  // "2 h 15 min"
    var s = Math.max(0, Math.round(sec));
    if (s < 60) return s + ' s';
    var m = Math.round(s / 60), d = Math.floor(m / 1440), h = Math.floor(m % 1440 / 60), o = [];
    m %= 60;
    if (d) o.push(d + ' d');
    if (h) o.push(h + ' h');
    if (m && !(d > 6)) o.push(m + ' min');
    return o.join(' ');
  }
  function localTime(epoch) {  // in the browser's zone: "18:00", with the day when it is not today
    var t = new Date(epoch * 1000), today = new Date(now() * 1000);
    var opts = { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' };
    if (t.toDateString() !== today.toDateString()) {
      opts.weekday = 'short';
      if (Math.abs(t - today) > 6 * 86400000) { opts.day = 'numeric'; opts.month = 'short'; if (t.getFullYear() !== today.getFullYear()) opts.year = 'numeric'; }
    }
    return t.toLocaleString('en-GB', opts);
  }
  function endsText(t) { return localTime(t.end) + ' (in ' + span(t.end - now()) + ')'; }
  // the instant of a wall-clock date and time in an IANA zone (the browser's zone when it does not know the name)
  function zoned(date, time, tz) {
    var d = date.split('-').map(Number), c = time.split(':').map(Number);
    var want = Date.UTC(d[0], d[1] - 1, d[2], c[0], c[1], c[2] || 0);
    var fmt;
    try { fmt = new Intl.DateTimeFormat('en-GB', { timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }); }
    catch (e) { return new Date(d[0], d[1] - 1, d[2], c[0], c[1], c[2] || 0).getTime() / 1000; }
    var at = want;
    for (var i = 0; i < 2; i++) {
      var p = {};
      fmt.formatToParts(new Date(at)).forEach(function (x) { p[x.type] = Number(x.value); });
      at += want - Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second);
    }
    return at / 1000;
  }
  function today(tz) {
    try { return new Intl.DateTimeFormat('en-CA', { timeZone: tz, year: 'numeric', month: '2-digit', day: '2-digit' }).format(new Date(now() * 1000)); }
    catch (e) { return new Date(now() * 1000).toISOString().slice(0, 10); }
  }
  function seconds(v) {  // the engine's duration formats: 90, "25m", "1h30m", "1:30:00"
    if (typeof v === 'number') return v;
    var s = String(v == null ? '' : v).trim(), m;
    if (/^\d+(\.\d+)?$/.test(s)) return Number(s);
    if ((m = /^(?:(\d+):)?(\d{1,2}):(\d{2})$/.exec(s))) return Number(m[1] || 0) * 3600 + Number(m[2]) * 60 + Number(m[3]);
    m = /^(?:(\d+(?:\.\d+)?)\s*d)?\s*(?:(\d+(?:\.\d+)?)\s*h)?\s*(?:(\d+(?:\.\d+)?)\s*m)?\s*(?:(\d+(?:\.\d+)?)\s*s)?$/i.exec(s);
    return m ? Number(m[1] || 0) * 86400 + Number(m[2] || 0) * 3600 + Number(m[3] || 0) * 60 + Number(m[4] || 0) : 0;
  }
  function durationText(sec) {  // "1h30m", as the option is written
    var h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
    return (h ? h + 'h' : '') + (m ? m + 'm' : '') + (s ? s + 's' : '');
  }

  // ---- where a timer is shown -------------------------------------------------------------------------------
  function boxesFor(t) {  // t: {source, id, kind}; own timers only
    return data.boxes.filter(function (b) {
      return b.source === t.source && b.own && (!b.timers.length || b.timers.indexOf(t.id) >= 0 || b.timers.indexOf(t.source + '/' + t.id) >= 0)
        && (!b.kinds.length || b.kinds.indexOf(t.kind) >= 0);
    });
  }
  function boxWhere(boxes) {
    var seen = {}, out = [];
    boxes.forEach(function (b) {
      var s = 'page ' + b.page + (b.displays.length ? ' (' + b.displays.join(', ') + ')' : ' (no display)');
      if (!seen[s]) { seen[s] = 1; out.push(s); }
    });
    return out.join('; ');
  }
  function shownOn(t) {
    var w = boxWhere(boxesFor(t));
    if (w) return el('span', { text: w });
    return data.can_admin ? el('a', { href: '#show', text: 'not on any page' }) : el('span', { 'class': 'dim', text: 'not on any page' });
  }

  // ---- running now ------------------------------------------------------------------------------------------
  var rows = [], sources = [], liveSig = null;
  var STATE = { idle: 'ready', running: 'running', paused: 'paused', finished: 'finished' };
  function act(t, action, body) {
    clearErr();
    return api('POST', 'timers/' + t.key + '/' + action, body || {}).then(refresh, function (e) { err(e); refresh(); });
  }
  function controls(t) {
    var out = [];
    if (!data.can_control) return out;
    var add = function (action, label, cls, body) {
      var b = btn(label, function () { act(t, action, body); }, cls, label + ' ' + t.label);
      b.dataset.act = action; out.push(b);
    };
    var has = function (a) { return t.actions.indexOf(a) >= 0; };
    if (has('start') && (t.state === 'idle' || t.state === 'finished')) add('start', t.state === 'idle' ? 'Start' : 'Start again', 'primary');
    if (has('pause') && t.state === 'running') add('pause', 'Pause');
    if (has('resume') && t.state === 'paused') add('resume', 'Resume', 'primary');
    if (has('add') && t.state !== 'idle') add('add', '+1 min', null, { seconds: 60 });
    if (has('cancel') && t.state !== 'idle') add('cancel', t.quick ? 'Remove' : 'Reset');
    return out;
  }
  function subtitle(t) {
    if (t.state === 'running' && t.kind !== 'stopwatch' && t.end) return 'ends ' + endsText(t);
    if (t.state === 'finished' && t.kind === 'countdown') return 'reached';
    if (t.state === 'idle' && t.kind === 'timer') return 'not started';
    if (t.state === 'idle') return 'counts up when started';
    if (t.state === 'paused') return t.kind === 'stopwatch' ? 'stopped for now' : 'time left is kept';
    return t.kind === 'stopwatch' ? 'counting up' : '';
  }
  function card(t) {
    var c = el('article', { 'class': 'live-card', 'data-key': t.key }, [
      el('h3', {}, [el('span', { 'class': 'live-name' }), el('span', { 'class': 'badge live-state' })]),
      el('div', { 'class': 'dim live-kind' }),
      el('div', { 'class': 'live-time' }),
      el('div', { 'class': 'live-sub' }),
      el('progress', { max: 1, value: 0 }),
      el('p', { 'class': 'live-acts' }, controls(t)),
      el('div', { 'class': 'dim live-where' }, ['Shown on: ', shownOn(t)])]);
    return c;
  }
  function fill(c, t) {
    var q = function (s) { return c.querySelector(s); };
    q('.live-name').textContent = visible(t.label);
    var badge = q('.live-state');
    badge.textContent = STATE[t.state] || t.state;
    badge.className = 'badge live-state' + (t.state === 'running' ? ' ok' : t.state === 'finished' ? ' bad' : t.state === 'paused' ? ' warn' : ' off');
    q('.live-kind').textContent = (t.quick ? 'quick timer' : t.kind) + (t.by ? ' \u00b7 last command: ' + visible(t.by) : '');
    q('.live-time').textContent = t.text;
    q('.live-sub').textContent = subtitle(t);
    var bar = q('progress');
    bar.hidden = t.progress == null || t.state === 'idle';
    bar.value = t.progress || 0;
    bar.setAttribute('aria-label', 'progress of ' + visible(t.label));
  }
  var ORDER = { finished: 0, running: 1, paused: 2, idle: 3 };
  function renderLive() {
    var box = $('live');
    var list = rows.slice().sort(function (a, b) { return (ORDER[a.state] - ORDER[b.state]) || a.label.localeCompare(b.label); });
    var sig = JSON.stringify(list.map(function (t) { return [t.key, t.state, t.kind, t.quick]; }));
    if (sig !== liveSig) {  // only then: a button must not be replaced under the pointer or lose the focus every second
      var a = document.activeElement, was = a && box.contains(a) ? [a.closest('[data-key]').dataset.key, a.dataset.act] : null;
      box.textContent = '';
      list.forEach(function (t) { box.appendChild(card(t)); });
      liveSig = sig;
      if (was) {
        var c = box.querySelector('[data-key="' + was[0] + '"]');
        var f = c && (c.querySelector('[data-act="' + was[1] + '"]') || c.querySelector('button'));
        if (f) f.focus();
      }
    }
    list.forEach(function (t) { fill(box.querySelector('[data-key="' + t.key + '"]'), t); });
    $('timer-empty').hidden = !(!list.length && (data.can_control || data.can_admin) && (sources.length || data.can_admin));
    $('timer-none').hidden = !(!list.length && $('timer-empty').hidden);
  }
  var busy = null, lost = '';
  function refresh() {
    if (busy) return busy.then(refresh);
    busy = api('GET', 'timers').then(function (d) {
      busy = null; rows = d.timers; sources = d.sources; skew = d.now - Date.now() / 1000;
      if (lost && $('form-error').textContent === lost) $('form-error').textContent = '';  // the server answers again
      lost = '';
      renderLive(); renderNext();
    }, function (e) { busy = null; err(e); lost = $('form-error').textContent; });
    return busy;
  }
  var polling = false;
  setInterval(function () { if (!document.hidden && !polling) { polling = true; refresh().then(function () { polling = false; renderHa(); }); } }, 1000);

  function wait(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  // with no timer source yet an administrator gets one; it reaches the timer engine within a couple of seconds
  function quick(label, minutes, tries) {
    var make = !sources.length && data.can_admin
      ? api('POST', 'plugins', { id: 'timers', type: 'timer', config: { timers: [] } }).then(function () { sources = ['timers']; }, function (x) { if (x.status !== 409) throw x; sources = ['timers']; })
      : Promise.resolve();
    return make.then(function () { return api('POST', 'timers/quick', { label: label, minutes: minutes }); }).catch(function (e) {
      if (e.status !== 404 || !data.can_admin || tries <= 0) throw e;
      return wait(400).then(function () { return quick(label, minutes, tries - 1); });
    });
  }
  function startQuick(label, minutes) {
    clearErr();
    if (!(minutes >= 1)) return err(new Error('give the number of minutes (1 or more)'));
    return quick(label, minutes, 15).then(function () {
      return refresh().then(function () { location.hash = 'running'; if (data.can_admin) loadSources(); });
    }, err);
  }
  if (data.can_control) {
    [1, 5, 10, 15, 30, 60].forEach(function (n) {
      $('quick-presets').appendChild(btn(n + ' min', function () { $('quick-minutes').value = n; startQuick($('quick-label').value, n); }, 'chip'));
    });
    $('quick-form').addEventListener('submit', function (ev) {
      ev.preventDefault(); startQuick($('quick-label').value, Number($('quick-minutes').value));
    });
    $('empty-quick').addEventListener('click', function () { startQuick('Timer', 5); });
  }

  // ---- Home Assistant's timers (as the page was loaded) -------------------------------------------------------
  function renderHa() {
    var tb = $('ha-rows').querySelector('tbody'); tb.textContent = '';
    var any = false;
    data.ha.forEach(function (s) {
      s.rows.forEach(function (r) {
        any = true;
        var left = r.state === 'running' && r.end ? span(r.end - now()) + ', ends ' + localTime(r.end)
          : r.state === 'paused' && r.remaining != null ? span(r.remaining) : '';
        if (r.state === 'running' && r.end && r.end <= now()) left = 'reached';
        var where = boxWhere(data.boxes.filter(function (b) { return b.from.indexOf(s.source) >= 0 && (!b.timers.length || b.timers.indexOf(r.id) >= 0); }));
        tb.appendChild(el('tr', {}, [cell('Name', [r.label]), cell('Source', [s.source]), cell('State', [r.state || 'unknown']),
          cell('Time left', [left || '-']), cell('Shown on', [where || 'not on any page'])]));
      });
    });
    if (!any) emptyRow(tb, 5, data.ha.length ? 'no timer entities are selected in ' + data.ha.map(function (s) { return s.source; }).join(', ') : 'no homeassistant source is set up');
  }
  renderHa();

  if (!data.can_admin) { refresh(); return; }

  // ---- definitions (administrators): the options of timer sources ---------------------------------------------
  var plugins = {}, editing = null, kind = 'timer', original = {}, shown = {};
  function ids() { return Object.keys(plugins).sort(); }
  function timersOf(src) { return ((src.config || {}).timers || []).slice(); }
  function zoneOf(src, t) { return (t && t.timezone) || (src && (src.config || {}).timezone) || data.timezone; }
  function writable(src) { return !src.locked && !data.readonly; }
  function loadSources() {
    return api('GET', 'plugins').then(function (d) {
      plugins = {};
      d.plugins.filter(function (p) { return p.type === 'timer'; }).forEach(function (p) { plugins[p.id] = p; });
      renderDefs();
    }, err);
  }
  function save(src, list) {
    var cfg = JSON.parse(JSON.stringify(src.config || {})); delete cfg.id; delete cfg.type; cfg.timers = list;
    return api('PUT', 'plugins/' + encodeURIComponent(src.id), { config: cfg, enabled: src.enabled }).then(function () {
      said('Saved'); return loadSources().then(refresh).then(function () { return true; });
    });
  }
  function dayList(t) {
    if (t.repeat === 'daily') {
      var given = String(t.days || '').toLowerCase().split(/[\s,]+/);
      return t.days ? DAYS.filter(function (d) { return given.indexOf(d) >= 0; }) : DAYS.slice();
    }
    var m = /^\s*([a-z]{3})[a-z]*\s/i.exec(t.target || '');
    if (m) return [m[1].toLowerCase()];
    var dm = /^\s*(\d{4}-\d{2}-\d{2})/.exec(t.target || '');
    return dm ? [DAYS[(new Date(dm[1] + 'T12:00:00Z').getUTCDay() + 6) % 7]] : [];
  }
  function parts(target) {  // "2026-12-24 18:00+01:00", "mon 18:00", "18:00" -> {date, time, offset}
    var m = /(?:(\d{4}-\d{2}-\d{2})[T ])?\s*(\d{1,2}):(\d{2})(?::\d{2})?\s*(Z|[+-]\d{2}:?\d{2})?\s*$/.exec(target || '');
    return m ? { date: m[1] || '', time: ('0' + m[2]).slice(-2) + ':' + m[3], offset: m[4] || '' } : { date: '', time: '', offset: '' };
  }
  function when(t) {
    var p = parts(t.target);
    if (!t.repeat || t.repeat === 'none') return 'once, ' + p.date + ' ' + p.time + (p.offset ? ' ' + p.offset : '');
    var d = dayList(t), k = d.join();
    var days = d.length === 7 ? 'every day' : k === 'mon,tue,wed,thu,fri' ? 'weekdays' : k === 'sat,sun' ? 'weekends' : d.map(function (x) { return DAY[x]; }).join(', ');
    return days + ' at ' + p.time + (p.offset ? ' ' + p.offset : '') + (p.date ? ', from ' + p.date : '');
  }
  function acts(src, list, i) {
    var t = list[i], name = t.label || t.id;
    if (!writable(src)) return [el('span', { 'class': 'dim', text: src.locked ? 'set in the configuration file' : 'read only' })];
    return [btn('Edit', function () { edit(src.id, i); }, null, 'Edit ' + name), ' ', btn('Delete', function () {
      M.confirm({ title: 'Delete ' + (t.kind || 'timer'), message: 'Delete "' + visible(name) + '"? Home Assistant loses its entities too.', confirmText: 'Delete', danger: true }).then(function (yes) {
        if (!yes) return;
        clearErr(); var l = timersOf(src); l.splice(i, 1); save(src, l).catch(err);
      });
    }, 'danger', 'Delete ' + name)];
  }
  function renderDefs() {
    var cd = $('countdowns').querySelector('tbody'), du = $('durations').querySelector('tbody');
    cd.textContent = ''; du.textContent = '';
    var many = ids().length > 1;
    ids().forEach(function (sid) {
      var src = plugins[sid], list = timersOf(src);
      list.forEach(function (t, i) {
        var k = t.kind || 'timer', ref = { source: sid, id: t.id, kind: k };
        var name = [el('span', { 'class': 'what', text: t.label || t.id }), many || src.enabled === false ? el('span', { 'class': 'sub', text: 'source ' + sid + (src.enabled === false ? ' (disabled)' : '') }) : null];
        if (k === 'countdown') cd.appendChild(el('tr', { 'data-key': sid + '/' + t.id }, [cell('Name', name, 'who-cell'), cell('When', [when(t)]), cell('Next', ['-'], 'next'), cell('Shown on', [shownOn(ref)]), cell('', acts(src, list, i), 'acts-cell')]));
        else du.appendChild(el('tr', { 'data-key': sid + '/' + t.id }, [cell('Name', name, 'who-cell'), cell('Kind', [k]), cell('Length', [k === 'timer' ? span(seconds(t.duration)) : 'counts up']), cell('Shown on', [shownOn(ref)]), cell('', acts(src, list, i), 'acts-cell')]));
      });
    });
    if (!cd.firstChild) emptyRow(cd, 5, 'no countdowns yet: a countdown runs to a moment, once or every week', '#countdown-add', 'Add a countdown');
    if (!du.firstChild) emptyRow(du, 5, 'no timers or stopwatches yet: they are started under Running now', '#timer-add', 'Add a timer');
    var can = !data.readonly && (!ids().length || ids().some(function (i) { return writable(plugins[i]); }));
    [].forEach.call(document.querySelectorAll('.def-add, #src-new'), function (b) { b.disabled = b.id === 'src-new' ? data.readonly : !can; });
    [].forEach.call(document.querySelectorAll('.tz'), function (n) { n.textContent = visible(zoneOf(plugins[ids()[0]])); });
    renderNext();
  }
  function renderNext() {
    var by = {};
    rows.forEach(function (t) { by[t.key] = t; });
    [].forEach.call(document.querySelectorAll('#countdowns tr[data-key] td.next'), function (td) {
      var t = by[td.parentNode.dataset.key];
      td.textContent = !t || !t.end ? '-' : t.end <= now() ? 'reached ' + localTime(t.end) : endsText(t);
    });
  }

  // where each timer box is: the page "Show on a display"
  (function () {
    var tb = $('boxes').querySelector('tbody');
    data.boxes.forEach(function (b) {
      var shows = b.own ? (b.timers.length ? 'timers ' + b.timers.join(', ') : 'all of ' + b.source) : '';
      if (b.kinds.length) shows += ' (' + b.kinds.join(', ') + ' only)';
      if (b.from.length) shows += (shows ? ' and ' : '') + 'from ' + b.from.join(', ');
      tb.appendChild(el('tr', {}, [cell('Page', [el('a', { href: 'pages', text: b.page })]), cell('Box', [b.source + '.' + b.widget]),
        cell('Shows', [shows]), cell('Displays', [b.displays.join(', ') || 'none'])]));
    });
    if (!data.boxes.length) emptyRow(tb, 4, 'no page has a timer box yet');
  })();

  // ---- the form ----------------------------------------------------------------------------------------------
  DAYS.forEach(function (d) {
    var b = btn(DAY[d], function () { b.setAttribute('aria-pressed', b.getAttribute('aria-pressed') === 'true' ? 'false' : 'true'); preview(); }, 'chip');
    b.dataset.day = d; b.setAttribute('aria-pressed', 'false'); $('d-days').appendChild(b);
  });
  function pick(days) { [].forEach.call($('d-days').children, function (b) { b.setAttribute('aria-pressed', days.indexOf(b.dataset.day) >= 0 ? 'true' : 'false'); }); }
  function picked() { return [].filter.call($('d-days').children, function (b) { return b.getAttribute('aria-pressed') === 'true'; }).map(function (b) { return b.dataset.day; }); }
  $('d-all').addEventListener('click', function () { pick(DAYS); preview(); });
  $('d-weekdays').addEventListener('click', function () { pick(DAYS.slice(0, 5)); preview(); });
  function modeShown() {
    var week = $('d-mode').value === 'week';
    $('d-days-wrap').hidden = !week;
    $('d-date-label').textContent = week ? 'Not before (optional)' : 'Date';
    $('d-start-wrap').hidden = week || kind !== 'countdown';
  }
  // the next moment the form describes, as an instant (null: not complete)
  function nextMoment() {
    var tz = zoneOf(plugins[$('d-source').value], original), time = $('d-time').value;
    if (!time) return null;
    var off = parts(original.target).offset;
    if (off && $('d-mode').value === 'once' && $('d-date').value === shown.date && time === shown.time) return Date.parse(original.target.trim().replace(' ', 'T').replace(/ /g, '')) / 1000 || null;
    if ($('d-mode').value === 'once') return $('d-date').value ? zoned($('d-date').value, time, tz) : null;
    var days = picked(), first = $('d-date').value, start = today(tz);
    if (first > start) start = first;
    for (var i = 0; i < 9 && days.length; i++) {
      var day = new Date(Date.parse(start + 'T12:00:00Z') + i * 86400000);
      if (days.indexOf(DAYS[(day.getUTCDay() + 6) % 7]) < 0) continue;
      var at = zoned(day.toISOString().slice(0, 10), time, tz);
      if (at > now()) return at;
    }
    return null;
  }
  function preview() {
    if (kind !== 'countdown') return;
    var at = nextMoment(), tz = zoneOf(plugins[$('d-source').value], original);
    var text = at == null ? 'Times are in ' + tz + '.' : at <= now() ? 'That moment is past: the countdown shows as finished.'
      : 'Ends ' + localTime(at) + ' your time, in ' + span(at - now()) + '. Times are entered in ' + tz + '.';
    if (parts(original.target).offset) text += ' The stored moment has the offset ' + parts(original.target).offset + '; it is kept unless you change date or time.';
    $('d-preview').textContent = visible(text);
  }
  ['d-date', 'd-time', 'd-source'].forEach(function (i) { $(i).addEventListener('input', preview); });
  $('d-mode').addEventListener('change', function () {
    if ($('d-mode').value === 'week' && !picked().length) pick(DAYS);
    $('d-date').value = $('d-mode').value === 'week' ? '' : today(zoneOf(plugins[$('d-source').value], original));
    modeShown(); preview();
  });

  var TITLE = { countdown: 'countdown', timer: 'timer', stopwatch: 'stopwatch' };
  var EXAMPLE = { countdown: 'e.g. Stand-up', timer: 'e.g. Tea', stopwatch: 'e.g. Test run' };
  function edit(sid, i, newKind) {
    clearErr();
    var open = ids().filter(function (s) { return writable(plugins[s]); });
    var src = plugins[sid || open[0]];
    original = i == null ? {} : timersOf(src)[i];
    editing = i; kind = i == null ? newKind : original.kind || 'timer';
    var t = original;
    $('def-title').textContent = i == null ? 'Add a ' + TITLE[kind] : 'Edit ' + TITLE[kind] + ': ' + visible(t.label || t.id);
    var sel = $('d-source'); sel.textContent = '';
    open.forEach(function (s) { sel.appendChild(el('option', { value: s, text: s })); });
    if (src) sel.value = src.id;
    $('d-source-wrap').hidden = i != null || open.length < 2;
    [].forEach.call(document.querySelectorAll('#def-form [data-for]'), function (n) { n.hidden = n.dataset['for'].split(' ').indexOf(kind) < 0; });
    $('d-label').value = t.label || ''; $('d-label').placeholder = EXAMPLE[kind];
    $('d-id').value = t.id || ''; $('d-id').disabled = i != null; $('d-more').open = false;
    var secs = i == null ? 300 : seconds(t.duration || 0);
    $('d-hours').value = Math.floor(secs / 3600); $('d-min').value = Math.floor(secs % 3600 / 60); $('d-sec').value = secs % 60;
    var p = parts(t.target), week = !!t.repeat && t.repeat !== 'none';
    $('d-mode').value = week ? 'week' : 'once'; pick(week ? dayList(t) : []);
    $('d-date').value = p.date || (kind === 'countdown' && i == null ? today(zoneOf(src)) : ''); $('d-time').value = p.time;
    var sp = parts(t.start);
    $('d-start').value = sp.date ? sp.date + 'T' + sp.time : '';
    $('d-role').value = t.role || 'accent'; $('d-seconds').checked = t.seconds !== false; $('d-bell').checked = t.bell === true;
    $('d-finish').value = t.finish_item || 'off'; $('d-hold').value = t.finish_hold == null ? 10 : t.finish_hold;
    $('d-last').value = t.last_minutes || 0; $('d-last-sev').value = t.last_severity || 'info';
    modeShown();
    shown = { date: $('d-date').value, time: $('d-time').value, start: $('d-start').value, days: picked().join(), mode: $('d-mode').value, secs: secs };
    preview();
    M.openBox($('def-box'), { focus: $('d-label') });
  }
  function slug(name, list) {
    var base = name.toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g, '').replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 36) || kind;
    var id = base, n = 1;
    while (list.some(function (x) { return x.id === id; })) id = base + '-' + (++n);
    return id;
  }
  function entry(list) {  // the form as an entry of the `timers` option; throws with what is missing
    var name = $('d-label').value.trim(), id = $('d-id').value.trim();
    if (!name && !id) throw new Error('give it a name');
    var t = { id: id || slug(name, list), kind: kind };
    if (name) t.label = name;
    if (original.timezone) t.timezone = original.timezone;  // a zone set in YAML stays
    if ($('d-role').value !== 'accent') t.role = $('d-role').value;
    if (!$('d-seconds').checked) t.seconds = false;
    if (kind === 'timer') {
      var secs = Number($('d-hours').value) * 3600 + Number($('d-min').value) * 60 + Number($('d-sec').value);
      if (!(secs > 0)) throw new Error('give the length (more than zero)');
      t.duration = editing != null && secs === shown.secs ? original.duration : durationText(Math.round(secs));
    }
    if (kind === 'countdown') {
      var date = $('d-date').value, time = $('d-time').value, week = $('d-mode').value === 'week';
      if (!time) throw new Error('give the time');
      if (!week && !date) throw new Error('give the date');
      var same = editing != null && date === shown.date && time === shown.time && $('d-mode').value === shown.mode && picked().join() === shown.days;
      if (week) {
        var days = picked();
        if (!days.length) throw new Error('pick at least one day');
        if (days.length === 1 && !date) { t.repeat = 'weekly'; t.target = days[0] + ' ' + time; }
        else { t.repeat = 'daily'; t.target = date ? date + ' ' + time : time; if (days.length < 7) t.days = days.join(','); }
      } else {
        t.target = date + ' ' + time;
        if ($('d-start').value) t.start = $('d-start').value === shown.start ? original.start : $('d-start').value.replace('T', ' ');
      }
      if (same) {  // nothing about the moment was touched: keep it as written (offset, seconds, first date)
        t.target = original.target; delete t.repeat; delete t.days;
        if (original.repeat) t.repeat = original.repeat;
        if (original.days) t.days = original.days;
      }
    }
    if (kind !== 'stopwatch') {
      if ($('d-bell').checked) t.bell = true;
      if ($('d-finish').value !== 'off') { t.finish_item = $('d-finish').value; t.finish_hold = Number($('d-hold').value); }
      if (Number($('d-last').value) > 0) { t.last_minutes = Number($('d-last').value); t.last_severity = $('d-last-sev').value; }
    }
    return t;
  }
  function newSource(id) { return api('POST', 'plugins', { id: id, type: 'timer', config: { timers: [] } }).then(loadSources); }
  $('def-form').addEventListener('submit', function (ev) {
    ev.preventDefault(); clearErr();
    // no source when the form was opened: one may have been made by a first try whose timer was refused
    var sid = $('d-source').value || ids().filter(function (s) { return writable(plugins[s]); })[0], src = plugins[sid], list = src ? timersOf(src) : [], t;
    try { t = entry(list); } catch (e) { return err(e); }
    if (editing == null && list.some(function (x) { return x.id === t.id; })) return err(new Error('there is a timer with this id already'));
    $('def-save').disabled = true;
    (src ? Promise.resolve() : newSource('timers')).then(function () {
      var s = src ? plugins[sid] : plugins.timers, l = timersOf(s);
      if (editing == null) l.push(t); else l[editing] = t;
      return save(s, l);
    }).then(function () { M.close($('def-box'), true); }).catch(err).then(function () { $('def-save').disabled = false; });
  });
  $('def-cancel').addEventListener('click', function () { M.close($('def-box')); });
  [].forEach.call(document.querySelectorAll('.def-add'), function (b) {
    b.addEventListener('click', function () { edit(null, null, b.dataset.kind); });
  });
  $('empty-countdown').addEventListener('click', function () { edit(null, null, 'countdown'); });
  $('src-new').addEventListener('click', function () {
    clearErr();
    M.prompt({ title: 'Add a timer source', label: 'Name of the new source', value: 'timers', confirmText: 'Add', maxlength: 64 }).then(function (id) {
      if (id && id.trim()) newSource(id.trim()).then(function () { said('Source created'); refresh(); }, err);
    });
  });
  loadSources().then(refresh);
})();
