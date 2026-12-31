// ttywall web shell: the Control dialog of one display (#759). Everything here acts at once through
// POST api/v1/displays/{id}/command and says what happened; nothing is saved as a setting, so there is no Save button.
// The state shown is read again every two seconds while the dialog is open: keys on the display, MQTT and schedules
// change it too. No framework; text goes through textContent only.
(function () {
  'use strict';
  var meta = document.querySelector('meta[name="csrf-token"]');
  var csrf = meta ? meta.content : '';
  var POLL = 2000;
  // the commands the server also takes for a display that is away (they apply when it connects)
  var LATER = ['dashboard', 'theme', 'mode', 'night', 'brightness', 'screensaver', 'bell_quiet_clear'];
  var SAVERS = { off: 'off', rain: 'digital rain', starfield: 'starfield', wireframe: 'wireframe solids', flyby: 'flying hardware',
    bounce: 'bouncing logo', life: 'game of life', pipes: 'pipes', fire: 'fire (heavy)', plasma: 'plasma (heavy)', maze: 'maze',
    aquarium: 'aquarium', clock: 'big clock', fireworks: 'fireworks', snow: 'snow', boids: 'boids (flock)',
    polylines: 'bouncing polylines', ant: 'ant (Langton)', sort: 'sorting bars', scribe: 'scribe', orb: 'orb', random: 'random' };
  var WHY_NOT = { problem: 'something needs attention', message: 'a message is showing', key: 'the keyboard is in use',
    other: 'the display is busy or its screen is off', waiting: 'waiting for the quiet time', not_connected: 'not connected',
    failed: 'it failed on this session', not_installed: 'this saver is not installed on the server',
    no_page: 'there is no such page', page_unfit: 'this display cannot show the page' };
  function saverName(s) { return SAVERS[s] || (s.indexOf('page:') === 0 ? 'page: ' + s.slice(5) : s); }

  function visible(s) {
    return String(s).replace(/[\u0000-\u001f\u007f-\u009f]/g, '\ufffd').replace(/[\u202a-\u202e\u2066-\u2069\u200e\u200f]/g, '\u00b7');
  }
  function api(method, path, body) {
    var h = { 'Accept': 'application/json' };
    var o = { method: method, headers: h, credentials: 'same-origin' };
    if (body !== undefined) { h['Content-Type'] = 'application/json'; o.body = JSON.stringify(body); }
    if (method !== 'GET') h['X-CSRF-Token'] = csrf;
    return fetch('api/v1/' + path, o).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error((d.error && d.error.message) || ('HTTP ' + r.status));
        return d;
      });
    });
  }
  function el(tag, attrs, kids) {
    var e = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { if (k === 'text') e.textContent = visible(attrs[k]); else e.setAttribute(k, attrs[k]); });
    (kids || []).forEach(function (c) { e.appendChild(typeof c === 'string' ? document.createTextNode(c) : c); });
    return e;
  }
  function setText(e, t) { t = visible(t); if (e.textContent !== t) e.textContent = t; }

  var current = null;   // the one open dialog

  function open(id) {
    if (current) return;
    var path = 'displays/' + encodeURIComponent(id);
    var c = current = { id: id, doc: null, seq: 0, shown: 0, timer: null, busy: false, closed: false, controls: [], groups: [] };
    var body = el('div', { class: 'ctl' });
    var badge = el('span', { class: 'badge off', text: 'loading' });
    var offline = el('p', { class: 'warn', hidden: '', text: 'Offline. Dashboard, theme, mode, night look, brightness and screensaver can be set and apply when it connects. The rest needs a connected display.' });
    body.appendChild(el('p', {}, [badge, ' ', el('span', { class: 'dim', text: 'Each change applies at once; nothing here is saved as a setting.' })]));
    body.appendChild(offline);

    var statusLine = el('p', { class: 'ctl-ok', role: 'status' });
    var errorLine = el('p', { class: 'error', role: 'alert' });
    var closeBtn = el('button', { type: 'button', text: 'Close' });
    var foot = el('div', { class: 'ctl-foot' }, [el('div', { class: 'ctl-result' }, [statusLine, errorLine]), closeBtn]);

    function say(ok, bad) { setText(statusLine, ok || ''); setText(errorLine, bad || ''); }

    // a group of controls with its "now" line and, when they cannot be used, the reason
    function group(legend) {
      var n = c.groups.length, fs = el('fieldset', {}, [el('legend', { text: legend })]);
      var g = { box: fs, now: el('p', { class: 'ctl-now' }), why: el('p', { class: 'field-help ctl-why', id: 'ctl-why-' + n, hidden: '' }) };
      fs.appendChild(g.now); fs.appendChild(g.why);
      body.appendChild(fs); c.groups.push(g); return g;
    }
    function row(g, kids) { var r = el('div', { class: 'ctl-row' }, kids); g.box.appendChild(r); return r; }
    function control(node, cmd, g) { c.controls.push({ node: node, cmd: cmd, group: g }); if (g) node.setAttribute('aria-describedby', g.why.id); return node; }

    function send(cmd, extra, what, sel) {
      if (c.busy) return;
      c.busy = true; say(what + ' ...');
      var b = { command: cmd };
      Object.keys(extra || {}).forEach(function (k) { b[k] = extra[k]; });
      api('POST', path + '/command', b).then(function () {
        c.busy = false;
        if (sel) delete sel.dataset.touched;
        var later = c.doc && !c.doc.connected;
        say(what + ': done.' + (later ? ' It applies when the display connects.' : ''));
        refresh(); setTimeout(refresh, 700);   // the client reports its own part (screen) a moment later
      }, function (e) { c.busy = false; say('', what + ' failed: ' + e.message); refresh(); });
    }
    function button(g, label, cmd, extra, what, name) {
      var a = { type: 'button', text: label };
      if (name) a['aria-label'] = name;
      var b = el('button', a);
      b.addEventListener('click', function () { if (b.getAttribute('aria-disabled') !== 'true') send(cmd, extra, what); });
      return control(b, cmd, g);
    }
    function select(g, label, name) {
      var s = el('select', { 'aria-label': name });
      s.addEventListener('change', function () { s.dataset.touched = '1'; });
      var wrap = el('label', {}, [label, s]);
      return { wrap: wrap, sel: s };
    }
    // options rebuilt only when they change; the choice the user has not applied yet stays
    function fill(s, opts, now) {
      var key = JSON.stringify(opts), keep = s.value;
      if (s.dataset.key !== key) {
        s.textContent = '';
        opts.forEach(function (o) { s.appendChild(el('option', { value: o[0], text: o[1] })); });
        s.dataset.key = key;
      } else if (s.dataset.touched) return;
      var want = s.dataset.touched ? keep : now;
      s.value = opts.some(function (o) { return o[0] === want; }) ? want : (opts.length ? opts[0][0] : '');
    }
    // a select with its apply button: "" sends null = as assigned
    function picker(g, label, cmd, name, verb) {
      var p = select(g, label, name);
      var b = el('button', { type: 'button', text: verb, 'aria-label': verb + ': ' + name });
      b.addEventListener('click', function () {
        var extra = {}; extra[cmd] = p.sel.value || null;
        send(cmd, extra, label + ' ' + p.sel.options[p.sel.selectedIndex].textContent, p.sel);
      });
      control(p.sel, cmd, g); control(b, cmd, g);
      row(g, [p.wrap, b]);
      return p.sel;
    }

    var screen = group('Screen');
    var on = button(screen, 'On', 'screen', { on: true }, 'Screen on', 'Screen on');
    var off = button(screen, 'Off', 'screen', { on: false }, 'Screen off', 'Screen off');
    row(screen, [on, off, button(screen, 'Identify', 'identify', null, 'Identify')]);

    var turnG = group('Screen rotation');
    var turn = select(turnG, 'Rotation', 'screen rotation');
    var turnGo = el('button', { type: 'button', text: 'Turn', 'aria-label': 'Turn: screen rotation' });
    turnGo.addEventListener('click', function () {
      if (turn.sel.value !== '') send('console_rotate', { console_rotate: Number(turn.sel.value) }, 'Screen rotation ' + Number(turn.sel.value) * 90 + '\u00b0', turn.sel);
    });
    control(turn.sel, 'console_rotate', turnG); control(turnGo, 'console_rotate', turnG);
    row(turnG, [turn.wrap, turnGo]);
    turnG.box.appendChild(el('p', { class: 'field-help', text: 'Turns the console of the device clockwise. The device restarts its client and is back after a few seconds; it remembers the choice.' }));

    var content = group('Content');
    var dashSel = picker(content, 'Dashboard', 'dashboard', 'dashboard now', 'Show');
    var pageG = select(content, 'Page', 'page now');
    var pageGo = el('button', { type: 'button', text: 'Show', 'aria-label': 'Show: page now' });
    pageGo.addEventListener('click', function () { if (pageG.sel.value) send('page', { page: pageG.sel.value }, 'Page ' + pageG.sel.value, pageG.sel); });
    control(pageG.sel, 'page', content); control(pageGo, 'page', content);
    row(content, [pageG.wrap, pageGo]);
    row(content, [button(content, 'Previous page', 'prev_page', null, 'Previous page'), button(content, 'Next page', 'next_page', null, 'Next page')]);
    var rotOn = button(content, 'Rotate on', 'rotate', { on: true }, 'Rotation on');
    var rotOff = button(content, 'Rotate off', 'rotate', { on: false }, 'Rotation off');
    row(content, [rotOn, rotOff]);

    var look = group('Look');
    var themeSel = picker(look, 'Theme', 'theme', 'theme now', 'Use');
    var modeSel = picker(look, 'Mode', 'mode', 'mode now', 'Use');
    var nightSel = picker(look, 'Night look', 'night', 'night look now', 'Use');
    var bright = el('input', { type: 'number', min: '10', max: '100', step: '1', 'aria-label': 'brightness now' });
    var brightGo = el('button', { type: 'button', text: 'Use', 'aria-label': 'Use: brightness now' });
    function setBright() {
      var v = bright.value.trim();
      if (bright.validity.badInput) { say('', 'Brightness: a number from 10 to 100.'); return; }
      send('brightness', { brightness: v === '' ? null : Number(v) }, v === '' ? 'Brightness as assigned' : 'Brightness ' + v + ' %', bright);
    }
    brightGo.addEventListener('click', setBright);
    bright.addEventListener('input', function () { bright.dataset.touched = '1'; });
    bright.addEventListener('keydown', function (ev) { if (ev.key === 'Enter') { ev.preventDefault(); setBright(); } });
    control(bright, 'brightness', look); control(brightGo, 'brightness', look);
    row(look, [el('label', {}, ['Brightness (%)', bright]), brightGo]);

    var saver = group('Screensaver');
    var saverSel = picker(saver, 'Screensaver', 'screensaver', 'screensaver now', 'Use');

    var cam = group('Camera');
    var camG = select(cam, 'Camera', 'camera to show');
    var forSel = el('select', { 'aria-label': 'how long to show the camera' });
    [['', '2 minutes'], ['600', '10 minutes'], ['3600', '1 hour'], ['0', 'until cleared']].forEach(function (o) { forSel.appendChild(el('option', { value: o[0], text: o[1] })); });
    var camGo = el('button', { type: 'button', text: 'Show', 'aria-label': 'Show: camera' });
    camGo.addEventListener('click', function () {
      var extra = { camera: camG.sel.value };
      if (forSel.value !== '') extra.seconds = Number(forSel.value);
      if (camG.sel.value) send('camera', extra, 'Camera ' + camG.sel.value, camG.sel);
    });
    var camClear = button(cam, 'Clear', 'camera_clear', null, 'Camera cleared', 'Clear the camera');
    control(camG.sel, 'camera', cam); control(forSel, 'camera', cam); control(camGo, 'camera', cam);
    row(cam, [camG.wrap, el('label', {}, ['For', forSel]), camGo, camClear]);

    var quiet = group('Bell quiet hours');
    row(quiet, [button(quiet, 'Drop override', 'bell_quiet_clear', null, 'Quiet hours override dropped')]);
    quiet.box.hidden = true;

    var health = el('dl', { class: 'kv' });
    body.appendChild(el('details', {}, [el('summary', { tabindex: '0', text: 'Health the device reports' }),
      el('p', { class: 'field-help', text: 'As of its last status frame (every 30 seconds while connected). Read-only.' }), health]));
    body.appendChild(el('p', {}, [el('a', { href: 'schedules', text: 'Why is it in this state? (Schedules)' })]));

    function fillHealth(h) {
      var rows = [];
      function add(k, v) { if (v !== undefined && v !== null && v !== '') rows.push([k, String(v)]); }
      function mb(u, t) { return u === undefined ? undefined : (u >= 1024 ? (u / 1024).toFixed(1) + ' GB' : u + ' MB') + (t ? ' of ' + (t >= 1024 ? (t / 1024).toFixed(1) + ' GB' : t + ' MB') : ''); }
      function pct(v) { return v === undefined ? undefined : Math.round(v) + ' %'; }
      function dur(s) { if (s === undefined) return undefined; var d = Math.floor(s / 86400), hh = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60); return (d ? d + ' d ' : '') + hh + ' h ' + m + ' min'; }
      add('Temperature', h.temp_c === undefined ? undefined : h.temp_c + ' \u00b0C');
      add('CPU', pct(h.cpu_pct));
      add('Load (1/5/15 min)', h.load1 === undefined ? undefined : [h.load1, h.load5, h.load15].filter(function (x) { return x !== undefined; }).join(' / ') + (h.cores ? ' on ' + h.cores + ' cores' : ''));
      add('CPU clock', h.arm_mhz === undefined ? undefined : h.arm_mhz + ' MHz');
      add('Memory', h.mem_pct === undefined ? undefined : pct(h.mem_pct) + (h.mem_used_mb !== undefined ? ' (' + mb(h.mem_used_mb, h.mem_total_mb) + ')' : ''));
      add('Swap', h.swap_total_mb ? mb(h.swap_used_mb, h.swap_total_mb) : undefined);
      add('Disk', h.disk_pct === undefined ? undefined : pct(h.disk_pct) + (h.disk_used_mb !== undefined ? ' (' + mb(h.disk_used_mb, h.disk_total_mb) + ')' : ''));
      add('State directory disk', pct(h.state_disk_pct));
      add('Device uptime', dur(h.host_uptime));
      if (h.throttled !== undefined) add('Power', (h.throttled & 1) ? 'under-voltage now' : (h.throttled & 4) ? 'throttled now' : (h.under_voltage_seen || (h.throttled & 0x10000)) ? 'under-voltage since boot' : 'ok');
      add('Network', [h.iface, h.ip, h.wifi_dbm !== undefined ? h.wifi_dbm + ' dBm' : ''].filter(Boolean).join(', '));
      add('Model', h.model); add('System', [h.os, h.kernel].filter(Boolean).join(', ')); add('Client version', h.version);
      var key = JSON.stringify(rows);
      if (health.dataset.key === key) return;
      health.dataset.key = key; health.textContent = '';
      rows.forEach(function (r) { health.appendChild(el('dt', { text: r[0] })); health.appendChild(el('dd', { text: r[1] })); });
      if (!rows.length) health.appendChild(el('dd', { text: 'Nothing reported yet (not connected, or report_health = no on the device).' }));
    }

    function pressed(yes, no, value) {
      yes.setAttribute('aria-pressed', value === true ? 'true' : 'false');
      no.setAttribute('aria-pressed', value === false ? 'true' : 'false');
    }
    function named(list) { return list.map(function (n) { return [n, n]; }); }
    function show(d) {
      var x = d.control || {}, eff = d.effective || {}, cmd = x.commanded || {}, up = !!d.connected;
      setText(m.title, (d.name || id) + ': control');
      setText(badge, !d.enabled ? 'disabled' : up ? 'connected' : 'offline');
      badge.className = 'badge ' + (!d.enabled ? 'off' : up ? 'ok' : 'bad');
      offline.hidden = up;
      var by = function (k) { return cmd[k] !== undefined ? ' (set by a command or a schedule)' : ''; };

      setText(screen.now, 'Now: screen ' + (d.screen_on ? 'on' : 'off') + (up ? '' : ' (when last connected)'));
      pressed(on, off, up ? !!d.screen_on : null);

      setText(turnG.now, 'Now: ' + (up ? 'turned ' + (d.console_rotate || 0) * 90 + '\u00b0' : 'unknown while offline'));
      fill(turn.sel, [['0', '0\u00b0 (not turned)'], ['1', '90\u00b0 (portrait)'], ['2', '180\u00b0 (upside down)'], ['3', '270\u00b0 (portrait)']], String(d.console_rotate || 0));

      var page = up ? d.page : null, dash = eff.dashboard;
      setText(content.now, 'Now: ' + (dash ? 'dashboard ' + dash + by('dashboard') : 'its own pages') + (page ? ', page ' + page : '')
        + (up && eff.rotating !== null && eff.rotating !== undefined ? ', rotation ' + (eff.rotating ? 'on' : 'off') : ''));
      fill(dashSel, [['', '(as assigned: ' + (d.dashboard || 'its own pages') + ')']].concat(named(x.dashboards || [])), cmd.dashboard || '');
      fill(pageG.sel, named(x.pages || []), d.page || '');
      pressed(rotOn, rotOff, up ? !!eff.rotating : null);

      setText(look.now, 'Now: theme ' + eff.theme + by('theme') + ', mode ' + eff.mode + by('mode') + ', night look ' + eff.night + by('night')
        + ', brightness ' + eff.brightness + ' %' + by('brightness'));
      fill(themeSel, [['', '(as assigned)']].concat(named(x.themes || [])), cmd.theme || '');
      fill(modeSel, [['', '(as assigned: ' + (d.mode || 'text') + ')'], ['text', 'text'], ['graphics', 'graphics']], cmd.mode || '');
      fill(nightSel, [['', '(as assigned: ' + (d.night || 'off') + ')'], ['off', 'off'], ['red', 'red']], cmd.night || '');
      bright.placeholder = 'as assigned: ' + d.brightness;
      if (!bright.dataset.touched) bright.value = cmd.brightness === undefined ? '' : cmd.brightness;

      var ss = eff.screensaver || { style: 'off' };
      setText(saver.now, 'Now: ' + (ss.style === 'off' ? 'off' : saverName(ss.style) + ', '
        + (ss.showing ? 'showing' : 'not showing (' + (WHY_NOT[ss.reason] || ss.reason) + ')')) + by('screensaver'));
      fill(saverSel, [['', '(as set: ' + saverName((d.screensaver || {}).style || 'off') + ')']].concat((x.screensavers || []).map(function (s) { return [s, saverName(s)]; })), cmd.screensaver || '');

      var note = x.camera, cams = x.cameras || [];
      setText(cam.now, note ? 'Now: ' + note.name + (note.until ? ' until ' + note.until : ' until cleared') : 'Now: no camera shown by a command');
      fill(camG.sel, named(cams), note ? note.name : '');

      var ov = eff.bell_quiet_override || [];
      quiet.box.hidden = !ov.length;
      var q = eff.bell_quiet;
      setText(quiet.now, 'Now: ' + (q ? q.from + ' to ' + q.to : 'none') + '. Overridden by a command: ' + ov.join(', ') + '.');

      var gfx = d.graphics || {};
      var camWhy = !cams.length ? 'no source lists a camera' : !up ? 'the display is not connected'
        : eff.mode !== 'graphics' ? 'camera pictures need graphics mode (set Mode above)' : !gfx.capable ? 'this display cannot draw pixels' : '';
      var reasons = new Map();
      c.controls.forEach(function (k) {
        var why = '';
        if (k.group === cam) why = k.cmd === 'camera_clear' ? (!up ? 'the display is not connected' : note ? '' : 'no camera is shown') : camWhy;
        else if (!up && LATER.indexOf(k.cmd) < 0) why = 'the display is not connected';
        else if (k.cmd === 'console_rotate' && !d.console_rotate_supported) why = 'not supported by this device';
        // the control with the focus stays focusable: disabling it would drop the keyboard user out of the dialog
        var here = document.activeElement === k.node;
        k.node.disabled = !!why && !here;
        if (why && here) k.node.setAttribute('aria-disabled', 'true'); else k.node.removeAttribute('aria-disabled');
        if (why && !(k.cmd === 'camera_clear' && why === 'no camera is shown')) reasons.set(k.group, why);
      });
      c.groups.forEach(function (g) {
        var why = reasons.get(g);
        g.why.hidden = !why;
        setText(g.why, why ? (g === screen ? 'Screen and Identify: ' : g === content ? (up ? '' : 'Page and rotation: ') : '') + why + '.' : '');
      });
      fillHealth(d.health || {});
    }

    function refresh() {
      if (c.closed) return;
      clearTimeout(c.timer);
      var n = ++c.seq;
      api('GET', path).then(function (d) {
        if (c.closed || n < c.shown) return;
        var first = !c.doc;
        c.shown = n; c.doc = d; body.classList.remove('loading'); show(d);
        if (c.lost) { c.lost = false; say(''); }
        if (first && (document.activeElement === closeBtn || document.activeElement === x)) {
          var f = body.querySelector('button:not([disabled]), select:not([disabled])'); if (f) f.focus();
        }
      }, function (e) {
        if (c.closed) return;
        c.lost = true; say('', 'Cannot read the display: ' + e.message);
      }).then(function () {
        if (c.closed || n !== c.seq) return;
        clearTimeout(c.timer); c.timer = setTimeout(tick, POLL);
      });
    }
    function tick() { if (document.hidden) c.timer = setTimeout(tick, POLL); else refresh(); }

    body.classList.add('loading');
    var m = window.TTYModal.open({ title: 'Control', body: body, footer: foot, focus: closeBtn, dirty: function () { return false; },
      onClose: function () { c.closed = true; clearTimeout(c.timer); current = null; updateRow(id); } });
    var x = m.dlg.querySelector('.modal-x');
    closeBtn.addEventListener('click', function () { window.TTYModal.close(m, true); });
    refresh();
  }

  // the Displays table is drawn by the server: take the row's state and showing cells from a fresh copy of the page,
  // without a reload (the focus goes back to the Control button). The Overview table follows the event stream itself.
  function updateRow(id) {
    if (document.body.dataset.page !== 'displays' || !window.DOMParser) return;
    function find(doc) { return Array.prototype.filter.call(doc.querySelectorAll('#displays tr[data-id]'), function (r) { return r.dataset.id === id; })[0]; }
    setTimeout(function () {
      fetch('displays', { credentials: 'same-origin' }).then(function (r) { return r.ok ? r.text() : ''; }).then(function (html) {
        var mine = find(document), theirs = html && find(new DOMParser().parseFromString(html, 'text/html'));
        if (!mine || !theirs) return;
        ['state', 'showing'].forEach(function (k) { mine.dataset[k] = theirs.dataset[k]; });
        ['State', 'Showing'].forEach(function (label) {
          var a = mine.querySelector('td[data-label="' + label + '"]'), b = theirs.querySelector('td[data-label="' + label + '"]');
          if (a && b) a.replaceChildren.apply(a, Array.prototype.map.call(b.childNodes, function (n) { return document.importNode(n, true); }));
        });
      }, function () { /* the row stays as it was */ });
    }, 300);
  }

  document.addEventListener('click', function (ev) {
    var b = ev.target.closest && ev.target.closest('button[data-control]');
    if (b) open(b.dataset.control);
  });
  window.TTYControl = { open: open };
})();
