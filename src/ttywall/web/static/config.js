// ttywall web shell, configuration pages (M10): sources, alerts, settings, history, display assignment, text mirror.
// No framework. Untrusted text goes through textContent only.
(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };
  var meta = document.querySelector('meta[name="csrf-token"]');
  var csrf = meta ? meta.content : '';
  var page = document.body.dataset.page;

  // #89: a setting may name an external saver this server does not have (any more): keep it selectable, so that
  // saving something else does not drop it
  function dropKept(root) { Array.prototype.forEach.call(root.querySelectorAll('[data-kept]'), function (e) { e.remove(); }); }
  function keptLabel(v) {   // a page screensaver (#905) whose page is gone, or an external saver that is not installed
    return v.indexOf('page:') === 0 ? 'page: ' + v.slice(5) + ' (no such page)' : v + ' (not installed)';
  }
  function keepSaver(sel, v) {
    dropKept(sel);
    sel.value = v;
    if (sel.value !== v) { var o = document.createElement('option'); o.value = v; o.textContent = keptLabel(v); o.dataset.kept = '1'; sel.appendChild(o); sel.value = v; }
  }
  function keepPlaylist(before, list) {
    var box = before.parentNode;
    dropKept(box);
    list.forEach(function (v) {
      if (Array.prototype.some.call(box.querySelectorAll('.assign-ss-pl'), function (c) { return c.value === v; })) return;
      var l = document.createElement('label'), c = document.createElement('input');
      l.className = 'inline'; l.dataset.kept = '1';
      c.type = 'checkbox'; c.className = 'assign-ss-pl'; c.value = v;
      l.appendChild(c); l.appendChild(document.createTextNode(' ' + keptLabel(v)));
      box.insertBefore(l, before);
    });
  }
  function visible(s) {
    return String(s).replace(/[\u0000-\u0008\u000a-\u001f\u007f]/g, function (c) {
      return c === '\u007f' ? '\u2421' : String.fromCharCode(0x2400 + c.charCodeAt(0));
    }).replace(/[\u0080-\u009f]/g, '\ufffd').replace(/[\u202a-\u202e\u2066-\u2069\u200e\u200f]/g, '\u00b7');
  }
  // multi-line text (diffs, commands): each line made visible, the line breaks kept
  function visibleLines(s) { return String(s).split('\n').map(visible).join('\n'); }
  function api(method, path, body) {
    var h = { 'Accept': 'application/json' };
    var o = { method: method, headers: h, credentials: 'same-origin' };
    if (body !== undefined) { h['Content-Type'] = 'application/json'; o.body = JSON.stringify(body); }
    if (method !== 'GET') h['X-CSRF-Token'] = csrf;
    return fetch('api/v1/' + path, o).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) { var e = new Error((d.error && d.error.message) || ('HTTP ' + r.status)); e.status = r.status; e.code = d.error && d.error.code; e.field = d.error && d.error.field; throw e; }
        return d;
      });
    });
  }
  // the ⓘ next to a label: the field's description as a tooltip (hover, focus, tap; Esc closes); http(s) links in it are clickable
  // (it sits right after the label text; the label names its control with for=, else the info button would be the labelled element)
  var tipN = 0;
  function tip(text, label) {
    if (!text) return null;
    var id = 'tip-' + (++tipN), body = el('span', { 'class': 'info-tip', role: 'tooltip', id: id });
    String(text).split(/(https?:\/\/[^\s)'"]+)/).forEach(function (part, i) {
      if (i % 2) body.appendChild(el('a', { href: part, target: '_blank', rel: 'noopener noreferrer', text: part }));
      else if (part) body.appendChild(document.createTextNode(visible(part)));
    });
    return el('span', { 'class': 'info-wrap' }, [el('button', { type: 'button', 'class': 'info', 'aria-label': 'About ' + label, 'aria-describedby': id, text: 'i' }), body]);
  }
  var M = window.TTYModal;
  // #230: rename a source, dashboard, theme or schedule; the server says what would change before anything does
  function renameObj(kind, id, what) {
    var path = kind + '/' + encodeURIComponent(id) + '/rename';
    M.prompt({ title: 'Rename ' + what, label: 'New name (everything that uses it follows)', value: id, confirmText: 'Next', maxlength: kind === 'plugins' ? 64 : 40 }).then(function (n) {
      n = (n || '').trim(); if (!n || n === id) return;
      return api('POST', path, { to: n, dry_run: true }).then(function (d) {
        var msg = [visible(id) + ' becomes ' + visible(n) + '.', d.updated.length ? 'Also changed: ' + d.updated.map(visible).join(', ') + '.' : 'Nothing else names it.']
          .concat(d.warnings.map(visible));
        return M.confirm({ title: 'Rename ' + what, message: msg, confirmText: 'Rename' }).then(function (yes) { if (yes) return api('POST', path, { to: n }).then(reload); });
      });
    }).catch(err);
  }
  // a destructive step asks in a modal (never the browser's confirm()); fn runs only on "yes"
  function ask(title, message, confirmText, fn) {
    return M.confirm({ title: title, message: message, confirmText: confirmText || 'Delete', danger: true }).then(function (yes) { if (yes) return fn(); });
  }
  // The server names the setting a refusal is about (error.field): mark that input and put the cursor in it. The search
  // stays inside the open dialog (the users dialog and the MQTT form both have a password input on the Settings page).
  // where a refusal's text goes: after the input, or after its label when the label goes on past the input (a checkbox's
  // words, a unit), so the text does not split the label
  function msgAnchor(f) {
    var l = f.parentElement;
    if (!l || l.tagName !== 'LABEL') return f;
    for (var n = f.nextSibling; n; n = n.nextSibling) if (n.nodeType === 1 || /\S/.test(n.textContent)) return l;
    return f;
  }
  function markEl(f, msg) {
    if (!f) return;
    if (msg) {   // the refusal's text next to the input as well (a long dialog scrolls the top line out of sight)
      var m = document.createElement('span'); m.className = 'field-msg'; m.setAttribute('data-field-msg', ''); m.textContent = visible(msg);
      f._fieldMsg = m; msgAnchor(f).insertAdjacentElement('afterend', m);
    }
    for (var d = f.closest('details'); d; d = d.parentElement && d.parentElement.closest('details')) d.open = true;   // an option in a folded group
    f.setAttribute('aria-invalid', 'true'); f.setAttribute('data-field-err', '');
    f.addEventListener('input', function un() { f.removeEventListener('input', un); unmark(f); });
    try { f.focus(); } catch (x) { /* hidden */ }
  }
  function markField(e) {
    var n = e && e.field, M0 = window.TTYModal, t = M0 && M0.isOpen() && M0.top(), root = (t && t.body) || document, f = null;
    if (!n || typeof n !== 'string') return;
    var key = n.split('.')[0].replace(/[^A-Za-z0-9_-]/g, '');
    if (!key) return;
    ['src-', 'f-', 'g-', 'm-', 'nu-', ''].some(function (p) { f = root.querySelector('[id="' + p + key + '"]'); return f; });
    markEl(f, e.message);
  }
  function unmark(x) { if (x.hasAttribute('data-field-err')) { x.removeAttribute('data-field-err'); x.removeAttribute('aria-invalid'); if (x._fieldMsg) { x._fieldMsg.remove(); x._fieldMsg = null; } } }
  // only the marks set from error.field: a form's own checks keep theirs
  function unmarkFields() { [].forEach.call(document.querySelectorAll('[data-field-err]'), unmark); }
  function err(e) { var el = $('form-error'); unmarkFields(); if (el) el.textContent = visible(e.message || e); if (!M.isOpen()) window.scrollTo(0, 0); else if (el) el.scrollIntoView({ block: 'nearest' }); markField(e); }
  function clearErr() { var el = $('form-error'); if (el) el.textContent = ''; unmarkFields(); }
  function note(id, text) { var el = $(id); if (el) el.textContent = visible(text); }
  function el(tag, attrs, kids) {
    var e = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === 'text') e.textContent = visible(attrs[k]);
      else if (k === 'class') e.className = attrs[k];
      else if (attrs[k] !== false && attrs[k] != null) e.setAttribute(k, attrs[k] === true ? '' : attrs[k]);
    });
    (kids || []).forEach(function (c) { if (c) e.appendChild(typeof c === 'string' ? document.createTextNode(visible(c)) : c); });
    return e;
  }
  function json(id) { var n = $(id); return n ? JSON.parse(n.textContent) : null; }
  function attrJson(node, name) { try { return JSON.parse(node.dataset[name] || 'null'); } catch (e) { return null; } }
  function reload() { location.reload(); }
  // a locked form keeps its Cancel button, so a dialog showing it can still be closed the usual way
  function lockAll(form) {
    if (form.dataset.locked === 'yes') form.querySelectorAll('input,select,textarea,button').forEach(function (n) { if (!/-cancel$/.test(n.id) && !n.hasAttribute('data-view')) n.disabled = true; });
  }
  // durations: "5m", "30s", "2h", "1d", number = seconds; the forms use minutes
  function minutesOf(v) {
    if (v == null || v === '') return null;
    if (typeof v === 'number') return Math.round(v / 6) / 10;
    var m = /^\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*$/.exec(String(v));
    if (!m) return null;
    var mult = { '': 1, s: 1, m: 60, h: 3600, d: 86400 }[m[2]];
    return Math.round(parseFloat(m[1]) * mult / 6) / 10;
  }
  function durMinutes(n) { return n + 'm'; }
  function numOrNull(id) { var v = $(id).value.trim(); return v === '' ? null : Number(v); }


  // the 16 colours of a theme painted in a <pre>: bold makes slots 0-7 bright and a bright background folds, like the linux console
  function drawRuns(pre, lines, palette) {
    pre.textContent = '';
    pre.style.background = palette ? '#' + palette[0] : '';
    lines.forEach(function (runs) {
      runs.forEach(function (r) {
        var sp = document.createElement('span');
        if (palette) {
          var fg = r[3] && r[1] < 8 ? r[1] + 8 : r[1], bg = r[2] >= 8 ? r[2] - 8 : r[2];
          sp.style.color = '#' + palette[fg % 16]; sp.style.background = '#' + palette[bg % 16];
          if (r[3]) sp.style.fontWeight = 'bold';
        } else {
          sp.className = 'f' + (r[1] % 16) + ' b' + (r[2] % 16) + (r[3] ? ' bold' : '');
        }
        sp.textContent = r[0]; pre.appendChild(sp);
      });
      pre.appendChild(document.createTextNode('\n'));
    });
  }
  window.TTYDraw = { drawRuns: drawRuns };  // view.js (issue #10) draws the same runs
  function fillSelect(sel, opts, value) {
    sel.textContent = '';
    opts.forEach(function (o) {
      if (typeof o === 'string') o = { value: o, label: o };
      sel.appendChild(el('option', { value: o.value, text: o.label }));
    });
    sel.value = value == null ? '' : value;
    if (sel.value !== (value == null ? '' : String(value))) sel.value = opts.length ? (typeof opts[0] === 'string' ? opts[0] : opts[0].value) : '';
  }
  function tr(cells) { return el('tr', {}, cells.map(function (c) { return el('td', {}, c == null ? [] : [c instanceof Node ? c : String(c)]); })); }
  // issues #199, #229: lists sorted by name by default, sortable by header; rows carry their sort values
  function mark(row, o, vals) { row.dataset.id = o.id; Object.keys(vals).forEach(function (k) { row.dataset[k] = String(vals[k]); }); return row; }
  var listSorts = {};
  function rowText(tr, view, q) { return window.TTYSort.rowText(tr, view, q); }  // a list's filter field looks at the row's text (not its buttons)
  function sortList(name, tbl, opts) {
    if (listSorts[name]) listSorts[name].apply();
    else { opts.table = tbl; opts.key = name; opts.tab = opts.tab || ''; listSorts[name] = window.TTYSort.attach(opts); }
  }
  function btn(text, fn, cls) { var b = el('button', { type: 'button', text: text, 'class': cls || '' }); b.addEventListener('click', fn); return b; }
  function lockNote(o) { return o.locked ? ' (managed by the configuration file)' : ''; }
  // preview sizes: the grid a 1920x1080 console gets per Terminus size (17.4), plus 4K and small screens
  var SIZES = [['320x90', '320 x 90 (6x12 at 1080p, most detail)'], ['240x77', '240 x 77 (8x14 at 1080p)'],
    ['240x67', '240 x 67 (8x16 at 1080p, default)'], ['192x54', '192 x 54 (10x20 at 1080p)'],
    ['160x45', '160 x 45 (12x24 at 1080p)'], ['120x33', '120 x 33 (16x32 at 1080p)'],
    ['480x135', '480 x 135 (8x16 at 4K)'], ['135x120', '135 x 120 (portrait, 8x16 at 1080p)'],
    ['67x60', '67 x 60 (portrait, 16x32 at 1080p)']];
  function sizeOptions(displays) {
    var o = SIZES.map(function (x) { return { value: x[0], label: x[1] }; });
    (displays || []).forEach(function (d) { if (d.size) o.push({ value: 'display:' + d.id, label: (d.name || d.id) + ' (' + d.size[0] + 'x' + d.size[1] + ')' }); });
    return o;
  }
  function sizeBody(v) {
    if (v.indexOf('display:') === 0) return { display: v.slice(8) };
    var p = v.split('x'); return { cols: Number(p[0]), rows: Number(p[1]) };
  }
  var layout = json('layout-data');
  // issue #222/#359: today's windows of one display on a 24 hour axis (Schedules page and the display's settings)
  function setSummary(set) { return Object.keys(set || {}).map(function (k) { return k + ': ' + (set[k] === true ? 'on' : set[k] === false ? 'off' : set[k]); }).join(', '); }
  // times are shown in the server's time zone: the one schedules run in (a browser elsewhere would shift them)
  function tzOpt(o) { var z = layout && layout.timezone; if (!z) return o; try { new Date().toLocaleString([], { timeZone: z }); o.timeZone = z; } catch (e) { /* unknown zone: the browser's */ } return o; }
  function when(ts) { return ts ? new Date(ts * 1000).toLocaleString([], tzOpt({})) : '-'; }
  // issue #222: today's windows of one display on a 24 hour axis, one lane per schedule (read only)
  function hhmm(ts) { return new Date(ts * 1000).toLocaleTimeString([], tzOpt({ hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })); }
  // positions are set through the CSSOM: the page's CSP forbids style attributes
  function at(e, left, width) { e.style.left = left + '%'; if (width != null) e.style.width = width + '%'; return e; }
  function timelineEl(x, open) {   // open(id) -> {href} or {onclick}: the bars open that schedule's editor (issue #359)
    var tl = x.timeline, span = tl.to - tl.from, wrap = el('div', { 'class': 'tl', role: 'group', 'aria-label': 'Schedules today on ' + x.display });
    var axis = el('div', { 'class': 'tl-axis', 'aria-hidden': 'true' });
    (tl.hours || []).forEach(function (h) { axis.appendChild(at(el('span', { text: String(h[0]).padStart(2, '0') }), (h[1] - tl.from) / span * 100)); });
    wrap.appendChild(axis);
    if (!tl.lanes.length) { wrap.appendChild(el('p', { 'class': 'dim', text: 'No schedule applies to this display.' })); return wrap; }
    tl.lanes.forEach(function (ln) {
      var lane = el('div', { 'class': 'tl-lane' }), track = el('div', { 'class': 'tl-track' });
      ln.windows.forEach(function (w) {
        var l = (w.from - tl.from) / span * 100, wd = (w.to - w.from) / span * 100;
        var txt = hhmm(w.starts) + ' - ' + hhmm(w.ends) + ': ' + setSummary(ln.set);
        // a narrow bar (90 minutes at 1280 px is about 6% of the track) shows the start only, a very narrow one nothing; the tooltip has it all
        var label = wd < 3 ? '' : wd < 9 ? hhmm(w.starts) : hhmm(w.starts) + '-' + hhmm(w.ends);
        var o = open ? open(ln.schedule) : null;
        var attrs = { 'class': 'tl-win' + (o ? ' link' : '') + (ln.schedule && x.active.indexOf(ln.schedule) >= 0 && w.from <= tl.now && tl.now < w.to ? ' on' : ''), title: txt + (o ? ' (open the schedule)' : ''), text: label };
        if (o && o.href) attrs.href = o.href; else if (o) attrs.type = 'button';
        var b = el(o && o.href ? 'a' : o ? 'button' : 'span', attrs);
        if (o) b.setAttribute('aria-label', ln.schedule + ' ' + txt);
        if (o && o.onclick) b.addEventListener('click', o.onclick);
        at(b, l, wd);
        b.setAttribute('data-window', ln.schedule);
        track.appendChild(b);
      });
      if (!ln.windows.length) track.appendChild(el('span', { 'class': 'tl-none dim', text: 'does not act today' }));
      track.appendChild(at(el('i', { 'class': 'tl-now', title: 'now' }), (tl.now - tl.from) / span * 100));
      lane.appendChild(el('span', { 'class': 'tl-name', title: ln.title || ln.schedule, text: ln.schedule }));
      lane.appendChild(track);
      wrap.appendChild(lane);
    });
    return wrap;
  }

  // ---- custom keys (#155): a key / action / target table with inline validation ----
  var KEY_ACTIONS = [['page', 'go to page'], ['dashboard', 'switch dashboard'], ['screen', 'screen'], ['rotate', 'rotation'], ['identify', 'identify']];
  function keyDocOf(r) {  // the row as the setting's value: a page name is the shorthand
    if (r.kind === 'page') return r.arg;
    if (r.kind === 'identify') return { identify: true };
    var o = {}; o[r.kind] = r.arg; return o;
  }
  function normKey(k) { return /^[fF][0-9]+$/.test(k) ? k.toLowerCase() : k; }  // F6 = f6; a letter keeps its case
  function keyRowOf(k, v) {
    k = normKey(k);
    if (typeof v === 'string') return { key: k, kind: 'page', arg: v };
    var kind = Object.keys(v || {})[0] || 'page';
    return { key: k, kind: kind, arg: kind === 'identify' ? '' : String(v[kind]) };
  }
  // host: where the table goes; opts: {pages: fn -> names a page key may name, dashboards: [names]}
  function KeyTable(host, doc, opts) {
    var rules = (layout && layout.key_rules) || { reserved: {}, bindable: [] };
    var rows = Object.keys(doc || {}).map(function (k) { return keyRowOf(k, doc[k]); });
    var table = el('table', { 'class': 'form' }), body = el('tbody');
    table.appendChild(el('thead', {}, [el('tr', {}, ['Key', 'Action', 'Target', ''].map(function (t) { return el('th', { text: t }); }))]));
    table.appendChild(body);
    var addBtn = btn('Add key', function () { rows.push({ key: '', kind: 'page', arg: (opts.pages()[0] || '') }); render(); }, '');
    addBtn.id = (host.id || 'keys') + '-add';
    host.textContent = ''; host.appendChild(table); host.appendChild(el('p', {}, [addBtn]));
    host.appendChild(el('p', { 'class': 'field-help', text: 'Without a custom key, F12 identifies the display and F2-F4, F6-F11 pick camera 1-9 on camera pages and follow flight 1-9 on radar pages; a custom key on one of them replaces that.' }));
    function problem(r) {
      var k = r.key;
      if (!k) return 'give a key';
      if (rules.reserved[k]) return k + ' is built in (' + rules.reserved[k] + ')';
      if (rules.bindable.indexOf(k) < 0) return k + ' cannot be bound: use a letter or F2-F4, F6-F12';
      if (rows.some(function (o) { return o !== r && o.key === k; })) return k + ' is used twice';
      if (r.kind === 'page' && !r.arg) return 'choose a page';
      if (r.kind === 'page' && opts.pages().indexOf(r.arg) < 0) return 'page ' + r.arg + ' is not one of the pages shown here';
      if (r.kind === 'dashboard' && opts.dashboards.indexOf(r.arg) < 0) return 'unknown dashboard ' + r.arg;
      return '';
    }
    function showErr(r, input, msg) {
      msg.textContent = visible(problem(r));
      if (msg.textContent) input.setAttribute('aria-invalid', 'true'); else input.removeAttribute('aria-invalid');
    }
    function render() {
      body.textContent = '';
      rows.forEach(function (r, i) {
        var key = el('input', { type: 'text', 'class': 'key', maxlength: 3, 'aria-label': 'key ' + (i + 1), autocomplete: 'off', spellcheck: 'false' });
        key.value = r.key;
        var kind = el('select', { 'aria-label': 'action for key ' + (r.key || i + 1) });
        fillSelect(kind, KEY_ACTIONS.map(function (a) { return { value: a[0], label: a[1] }; }), r.kind);
        var msg = el('span', { 'class': 'kerr', role: 'alert' });
        var target = el('span', {});
        function drawTarget() {
          target.textContent = '';
          var names = r.kind === 'page' ? opts.pages() : r.kind === 'dashboard' ? opts.dashboards : r.kind === 'identify' ? [] : ['toggle', 'on', 'off'];
          if (r.kind === 'identify') { target.appendChild(el('span', { 'class': 'field-help', text: 'flash the display name' })); r.arg = ''; return; }
          if (names.indexOf(r.arg) < 0 && r.arg) names = names.concat([r.arg]);  // keep a stale value visible: the check flags it
          var sel = el('select', { 'aria-label': 'target for key ' + (r.key || i + 1) });
          fillSelect(sel, names, r.arg || names[0] || '');
          r.arg = sel.value;
          sel.addEventListener('change', function () { r.arg = sel.value; showErr(r, key, msg); });
          target.appendChild(sel);
        }
        drawTarget();
        key.addEventListener('input', function () { r.key = normKey(key.value.trim()); showErr(r, key, msg); });
        kind.addEventListener('change', function () { r.kind = kind.value; r.arg = ''; drawTarget(); showErr(r, key, msg); });
        var cell = el('td', {}, [target, msg]);
        body.appendChild(el('tr', {}, [el('td', {}, [key]), el('td', {}, [kind]), cell,
          el('td', {}, [btn('Remove', function () { rows.splice(i, 1); render(); })])]));
        if (r.key || r.arg) showErr(r, key, msg);
      });
      if (!rows.length) body.appendChild(el('tr', {}, [el('td', { colspan: 4, 'class': 'empty', text: 'no custom keys' })]));
    }
    render();
    return {
      // the keys as the setting's value (null: none); throws Error with the first problem
      get: function () {
        var out = {};
        rows.forEach(function (r) { var p = problem(r); if (p) throw new Error('custom key: ' + p); out[r.key] = keyDocOf(r); });
        return Object.keys(out).length ? out : null;
      },
      refresh: render,
      keys: function () { return rows.map(function (r) { return r.key; }).filter(Boolean); }
    };
  }
  // issue #388: a go-to key that is also a custom key of a display is not the go-to key there (the display wins): warn, never block
  function clashText(key, names) {
    return 'Key ' + key + ' is also a custom key on ' + (names.length === 1 ? 'display ' : 'displays ') + names.join(', ') + ': there it does that, not open the page list (G still does).';
  }
  function dashGotoClash(key, dashId) {
    var d = typeof dd !== 'undefined' && dd ? dd.displays || {} : {}, out = [];
    key = normKey(key || '');
    if (!key || !dashId) return out;
    Object.keys(d).forEach(function (id) {
      var i = d[id], kb = i.keyboard || {};
      if (i.dashboard === dashId && !kb.goto_key && Object.keys(kb.keys || {}).some(function (k) { return normKey(k) === key; })) out.push(i.name || id);
    });
    return out;
  }
  function saved(what) { note('save-result', what + ' saved.'); clearErr(); }
  function pretty(o) { return JSON.stringify(o); }

  // ================= form generator shared by the source forms and the page editor (#72) =================
  function schemaTypes(s) {
    var t = s.type, out = [];
    if (Array.isArray(t)) out = t.slice(); else if (t) out = [t];
    ['oneOf', 'anyOf'].forEach(function (k) { (s[k] || []).forEach(function (x) { out = out.concat(schemaTypes(x)); }); });
    return out;
  }
  function enumOf(s) {
    if (s.enum) return s.enum;
    var all = [];
    ['oneOf', 'anyOf'].forEach(function (k) { (s[k] || []).forEach(function (x) { if (x.enum) all = all.concat(x.enum); }); });
    return all.length ? all : null;
  }

  // an array of objects (items an object with simple properties, or a string or such an object): one row per entry
  function rowSchema(s) {
    var it = s.items || {};
    var o = it.type === 'object' ? it : (it.anyOf || []).filter(function (x) { return x.type === 'object'; })[0];
    if (!o || !o.properties || !Object.keys(o.properties).length) return null;
    // every column must be a simple value (enum, string, number, integer, boolean); anything else stays JSON
    var simple = Object.keys(o.properties).every(function (c) {
      var p = o.properties[c], ty = schemaTypes(p);
      return !!p.enum || (ty.length > 0 && ty.every(function (t) { return ['string', 'integer', 'number', 'boolean'].indexOf(t) >= 0; }));
    });
    return simple ? o : null;
  }
  // rs (optional): {prefix, first, names: [secret names], stored: {name: info}, refs: {name: kind}}: each row carries the
  // write-only address of its own secret (<prefix><first + row>); reordering or removing rows moves the stored secret along
  function rowsField(name, s, value, required, rs) {
    var os = rowSchema(s), cols = Object.keys(os.properties), need = os.required || [];
    var strFields = (s['x-ttywall'] || {}).string_fields || [];  // how an entry written as one string maps to the columns
    var label = s.title || name;
    function fromValue(v) {
      if (v && typeof v === 'object' && !Array.isArray(v)) return v;
      var r = {}, text = String(v == null ? '' : v);
      if (strFields.length === 2) {
        var i = text.lastIndexOf('|');
        if (i >= 0) { r[strFields[0]] = text.slice(0, i).trim(); r[strFields[1]] = text.slice(i + 1).trim(); } else r[strFields[1]] = text.trim();
      } else if (text.trim()) r[strFields[0] || cols[0]] = text.trim();
      return r;
    }
    var rows = (Array.isArray(value) ? value : []).map(fromValue);
    function sname(i) { return rs.prefix + (rs.first + i); }
    if (rs) {
      // a stored address past the last entry keeps a row of its own: it must stay visible and removable
      var top = -1; rs.names.forEach(function (n) { var k = Number(n.slice(rs.prefix.length)) - rs.first; if (rs.stored[n] || rs.refs[n]) top = Math.max(top, k); });
      while (rows.length <= top && rows.length < rs.max) rows.push({});
      rows.forEach(function (r, i) { r._origin = i; });
    }
    if (!rows.length) rows.push({});
    var head = el('tr', {}, cols.map(function (c) { var p = os.properties[c]; return el('th', { text: (p.title || c) + (need.indexOf(c) >= 0 ? ' *' : '') }); }).concat(rs ? [el('th', { text: 'Address (write-only)' })] : [], [el('th', { text: '' })]));
    var body = el('tbody', {});
    var table = el('table', { 'class': 'rows-table' }, [el('thead', {}, [head]), body]);
    var wrap = el('div', { id: 'f-' + name, 'data-name': name, 'data-kind': 'rows', 'class': 'rows-field', role: 'group', 'aria-label': label });
    function cell(r, c, i) {
      var p = os.properties[c], ty = schemaTypes(p), en = p.enum, inp, lab = (p.title || c) + ', row ' + (i + 1);
      var cur = r[c] == null ? '' : r[c];
      if (en) { inp = el('select', { 'aria-label': lab }, [el('option', { value: '', text: '' })].concat(en.map(function (v) { return el('option', { value: String(v), text: String(v) }); }))); inp.value = String(cur); }
      else if (ty.length && ty.every(function (t) { return t === 'boolean'; })) { inp = el('select', { 'aria-label': lab }, [el('option', { value: '', text: '' }), el('option', { value: 'true', text: 'yes' }), el('option', { value: 'false', text: 'no' })]); inp.value = String(cur); }
      else if (ty.length && ty.every(function (t) { return t === 'integer' || t === 'number'; })) { inp = el('input', { type: 'number', step: ty.indexOf('integer') >= 0 ? '1' : 'any', 'aria-label': lab, min: p.minimum, max: p.maximum }); inp.value = cur; }
      else { inp = el('input', { type: 'text', 'aria-label': lab, placeholder: p.description || '' }); inp.value = cur; }
      inp.dataset.col = c;
      var numText = !en && inp.type === 'text' && (ty.indexOf('integer') >= 0 || ty.indexOf('number') >= 0);  // number or text (90 or 25m)
      function upd() {
        var v = inp.value;
        if (v === '') r[c] = undefined;
        else if (inp.type === 'number') r[c] = Number(v);
        else if (numText) r[c] = /^\s*-?\d+(\.\d+)?\s*$/.test(v) ? Number(v) : v;
        else if (en) { var m = en.filter(function (x) { return String(x) === v; })[0]; r[c] = m === undefined ? v : m; }
        else if (inp.tagName === 'SELECT' && ty.indexOf('boolean') >= 0) r[c] = v === 'true';
        else r[c] = v;
      }
      inp.addEventListener('input', upd); inp.addEventListener('change', upd);
      return el('td', { 'data-label': p.title || c }, [inp]);
    }
    function addrCell(r, i) {
      // the address of this row: write-only; the stored state is the one of the row's own secret, wherever the row stands now
      // a _file/_env reference is a key of the configuration: it stays with the position, not with the row
      var on = r._origin == null ? null : sname(r._origin), st = on && rs.stored[on], ref = !st && rs.refs[sname(i)];
      var inp = el('input', { type: 'password', autocomplete: 'new-password', 'aria-label': 'Address, row ' + (i + 1), placeholder: st && !r._clear ? '********' : '' });
      inp.dataset.rowSecret = String(i); inp.value = r._typed || '';
      inp.addEventListener('input', function () { r._typed = inp.value; });
      var state = r._clear ? 'will be cleared when you save' : st ? (st.needs_reentry ? 'stored, but cannot be decrypted: enter it again' : 'stored (leave blank to keep it)') : ref ? 'read from a ' + ref + ' named in the configuration' : 'not set';
      var kids = [inp, el('span', { 'class': 'field-help', text: state })];
      if (st && !r._clear) kids.push(btn('Clear stored value', function () { r._clear = true; render(); }, 'row-clear-secret'));
      return el('td', { 'data-label': 'Address (write-only)', 'class': 'rows-secret' }, kids);
    }
    function render() {
      body.textContent = '';
      rows.forEach(function (r, i) {
        var tools = el('td', { 'class': 'rows-tools' }, [
          btn('Up', function () { if (i > 0) { rows.splice(i - 1, 0, rows.splice(i, 1)[0]); render(); } }, 'row-up'),
          btn('Down', function () { if (i < rows.length - 1) { rows.splice(i + 1, 0, rows.splice(i, 1)[0]); render(); } }, 'row-down'),
          btn('Remove', function () { rows.splice(i, 1); if (!rows.length) rows.push({}); render(); }, 'row-remove')]);
        tools.querySelector('.row-up').disabled = i === 0; tools.querySelector('.row-down').disabled = i === rows.length - 1;
        [].forEach.call(tools.querySelectorAll('button'), function (b) { b.setAttribute('aria-label', b.textContent + ' row ' + (i + 1)); });
        body.appendChild(el('tr', { 'class': 'row-entry' }, cols.map(function (c) { return cell(r, c, i); }).concat(rs ? [addrCell(r, i)] : [], [tools])));
      });
    }
    render();
    wrap.appendChild(el('div', { 'class': 'rows-scroll' }, [table]));
    wrap.appendChild(btn('Add row', function () { if (rs && rows.length >= rs.max) return; rows.push({}); render(); var l = body.lastChild.querySelector('input,select'); if (l) l.focus(); }, 'row-add'));
    // the entries as the option's value: rows with nothing in them are dropped, empty cells left out
    function kept(r) {
      if (cols.some(function (c) { return r[c] !== undefined && r[c] !== ''; })) return true;
      return !!rs && (!!r._typed || (r._origin != null && !r._clear && !!(rs.stored[sname(r._origin)] || rs.refs[sname(r._origin)])));
    }
    wrap._rows = function () {
      return rows.filter(kept).map(function (r) { var o = {}; cols.forEach(function (c) { if (r[c] !== undefined && r[c] !== '') o[c] = r[c]; }); return o; });
    };
    // the typed addresses by the secret name of the row's new place, and the stored ones to move there (null: delete)
    if (rs) wrap._secrets = function () {
      var out = {};
      rows.filter(kept).forEach(function (r, j) { if (r._typed) out[sname(j)] = r._typed; });
      return out;
    };
    if (rs) wrap._moves = function () {
      var k = rows.filter(kept), out = {};
      for (var j = 0; j < rs.max; j++) {
        var n = sname(j), r = k[j], from = null;
        if (r && r._origin != null && !r._clear && rs.stored[sname(r._origin)]) from = sname(r._origin);
        if (from !== n && (from !== null || rs.stored[n])) out[n] = from;
      }
      return out;
    };
    return el('div', { 'class': 'field-rows' }, [el('span', { 'class': 'rows-label', text: label + (required ? ' *' : '') }), tip(s.description, label), wrap]);
  }
  function field(name, s, value, required) {
    var ty = schemaTypes(s), id = 'f-' + name, input, en = enumOf(s);
    var label = s.title || name;
    // a word or a free value ({anyOf: [{enum: ['auto']}, {type: 'number'}]}): a text field, the words in the hint, so a
    // number is not lost to a select that only offers the words
    var freeAlt = !s.enum && en && ty.some(function (t) { return t === 'number' || t === 'integer' || t === 'string'; });
    if (freeAlt) {
      input = el('input', { id: id, 'data-name': name, 'data-kind': ty.indexOf('number') >= 0 || ty.indexOf('integer') >= 0 ? 'mixed' : 'str', type: 'text' });
      input.value = value == null ? '' : String(value);
      input.setAttribute('placeholder', en.map(String).join(', ') + ' or a ' + (ty.indexOf('string') >= 0 ? 'value' : 'number'));
      return el('label', { 'for': id }, [label + (required ? ' *' : ''), tip(s.description, label), input]);
    }
    var tzt = s.format === 'timezone' && document.getElementById('tz-template');
    if (tzt) {
      // an IANA time zone: the same grouped, filterable list as in Settings > General
      input = tzt.content.firstElementChild.cloneNode(true);
      input.id = id; input.dataset.name = name; input.dataset.kind = 'str';
      input.insertBefore(el('option', { value: '', text: required ? '' : '(default' + (s.default ? ': ' + s.default : '') + ')' }), input.firstChild);
      var cur = value == null ? '' : String(value);
      if (cur && ![].some.call(input.options, function (o) { return o.value === cur; })) input.appendChild(el('option', { value: cur, text: cur + ' (unknown zone)' }));
      input.value = cur;
      var filt = el('input', { type: 'search', placeholder: 'find a zone, e.g. Toronto', autocomplete: 'off', 'aria-label': label + ': find', 'aria-controls': id });
      filt.addEventListener('input', function () {
        var q = filt.value.trim().toLowerCase(), first = null;
        [].forEach.call(input.querySelectorAll('option'), function (o) {
          var hit = !q || !o.value || o.value.toLowerCase().indexOf(q) >= 0; o.hidden = !hit;
          if (hit && o.value && !first) first = o;
        });
        [].forEach.call(input.querySelectorAll('optgroup'), function (g) { g.hidden = ![].some.call(g.children, function (o) { return !o.hidden; }); });
        if (q && first) input.value = first.value;
      });
      filt.addEventListener('keydown', function (ev) { if (ev.key === 'Enter') { ev.preventDefault(); input.focus(); } });
      return el('label', { 'for': id }, [label + (required ? ' *' : ''), tip(s.description, label), filt, input]);
    } else if (en) {
      var numEnum = en.length && en.every(function (v) { return typeof v === 'number'; });
      input = el('select', { id: id, 'data-name': name, 'data-kind': numEnum ? 'num' : 'enum' }, [el('option', { value: '', text: required ? '' : '(default)' })].concat(en.map(function (v) { return el('option', { value: String(v), text: String(v) }); })));
      input.value = value == null ? '' : String(value);
      if (value != null && input.value !== String(value)) {  // a stored value the list does not offer: show it, never drop it unseen
        input.appendChild(el('option', { value: String(value), text: String(value) + ' (not allowed)' })); input.value = String(value);
      }
    } else if (ty.indexOf('boolean') >= 0 && ty.length === 1) {
      input = el('select', { id: id, 'data-name': name, 'data-kind': 'bool' }, [el('option', { value: '', text: '(default)' }), el('option', { value: 'true', text: 'yes' }), el('option', { value: 'false', text: 'no' })]);
      input.value = value == null ? '' : String(value);
    } else if (ty.indexOf('array') >= 0 && rowSchema(s)) {
      return rowsField(name, s, value, required);
    } else if (ty.indexOf('array') >= 0 && ((s.items || {}).type === 'string' || !(s.items || {}).type)) {
      input = el('textarea', { id: id, 'data-name': name, 'data-kind': 'lines', 'data-objects': (s.items || {}).type ? 'no' : 'yes', rows: 3, placeholder: 'one per line' });
      input.value = Array.isArray(value) ? value.map(function (x) { return x !== null && typeof x === 'object' ? JSON.stringify(x) : x; }).join('\n') : '';   // an entry that is an object (timeline sources: {source, label}) stays one JSON line
    } else if (ty.indexOf('object') >= 0 || ty.indexOf('array') >= 0) {
      input = el('textarea', { id: id, 'data-name': name, 'data-kind': 'json', rows: 4, placeholder: '{ } (JSON)' });
      input.value = value == null ? '' : JSON.stringify(value, null, 2);
    } else if ((ty.indexOf('integer') >= 0 || ty.indexOf('number') >= 0) && ty.indexOf('string') < 0) {
      input = el('input', { id: id, 'data-name': name, 'data-kind': ty.indexOf('integer') >= 0 ? 'int' : 'num', type: 'number', step: ty.indexOf('integer') >= 0 ? '1' : 'any', min: s.minimum, max: s.maximum });
      input.value = value == null ? '' : value;
    } else {
      input = el('input', { id: id, 'data-name': name, 'data-kind': ty.indexOf('number') >= 0 || ty.indexOf('integer') >= 0 ? 'mixed' : 'str', type: 'text' });
      input.value = value == null ? '' : value;
    }
    if (s.default !== undefined) input.setAttribute('placeholder', 'default: ' + JSON.stringify(s.default));
    var xt = s['x-ttywall'] || {}, pick = null;
    if (xt.choices && (input.tagName === 'INPUT' || input.dataset.kind === 'lines')) {
      // a list the source can read (entities, labels...): the typed value stays editable, the button picks from the list
      pick = el('button', { type: 'button', 'class': 'pick-choices', 'data-choices': xt.choices, 'data-for': id, 'data-multi': input.dataset.kind === 'lines' ? 'yes' : 'no', 'data-title': label, text: 'Choose from the list...' });
    }
    if (xt.source_types && (input.tagName === 'INPUT' || input.dataset.kind === 'lines')) {
      // the id of another source: the button lists the configured ones of these types; a typed id stays possible
      pick = el('button', { type: 'button', 'class': 'pick-source', 'data-types': xt.source_types.join(' '), 'data-for': id, 'data-multi': input.dataset.kind === 'lines' ? 'yes' : 'no', 'data-title': label, text: 'Choose a configured source...' });
    }
    if (xt.fact_refs && input.dataset.kind === 'lines') {
      // entries that point at another source's fact (endoflife): the button lists the facts the sources publish now
      pick = el('button', { type: 'button', 'class': 'pick-facts', 'data-for': id, 'data-template': xt.fact_refs, 'data-title': label, text: 'Add a fact reference...' });
    }
    var note = null;
    if (xt.notice) {  // something the user must read before choosing a value: shown in the form, not behind the tip
      note = el('p', { 'class': 'dim need-tool', text: xt.notice.text });
      var sync = function () { note.hidden = xt.notice.values.indexOf(input.value) < 0; };
      input.addEventListener('change', sync);
      sync();
    }
    return el('label', { 'for': id }, [label + (required ? ' *' : ''), tip(s.description, label), input, pick, note]);
  }
  function collect(root) {
    var out = {};
    root.querySelectorAll('[data-name]').forEach(function (n) {
      var k = n.dataset.name, kind = n.dataset.kind, v = n.value;
      if (kind === 'rows') { var rr = n._rows(); if (rr.length) out[k] = rr; return; }
      if (v === '' || (kind === 'lines' && !v.trim())) return;
      if (kind === 'bool') out[k] = v === 'true';
      else if (kind === 'int') out[k] = parseInt(v, 10);
      else if (kind === 'num') out[k] = Number(v);
      else if (kind === 'mixed') out[k] = /^\s*-?\d+(\.\d+)?\s*$/.test(v) ? Number(v) : v;
      else if (kind === 'lines') out[k] = v.split('\n').map(function (x) { return x.trim(); }).filter(Boolean).map(function (x) { if (n.dataset.objects === 'yes' && x.charAt(0) === '{') { try { return JSON.parse(x); } catch (e) { /* plain text */ } } return x; });
      else if (kind === 'json') { try { out[k] = JSON.parse(v); } catch (e) { throw new Error(k + ' is not valid JSON'); } }
      else out[k] = v;
    });
    return out;
  }

  // the source picker (x-ttywall.source_types), shared by the source forms and the page editor
  function pickSource(btn, fail) {
    var input = $(btn.dataset['for']), types = btn.dataset.types.split(' '), old = btn.textContent;
    btn.disabled = true; btn.textContent = 'reading the sources...';
    api('GET', 'plugins').then(function (d) {
      var opts = (d.plugins || []).filter(function (p) { return types.indexOf(p.type) >= 0; }).map(function (p) {
        return { value: p.id, label: p.id, detail: p.type + ', ' + (p.enabled ? p.state || 'not running' : 'disabled'), group: 'Configured sources', facets: {} };
      });
      showPicker(input, btn.dataset.multi === 'yes', btn.dataset.title, opts, false, null,
        'No ' + types.join(' or ') + ' source is configured yet. Close this and type the id of the one you will add.');
    }, fail).then(function () { btn.disabled = false; btn.textContent = old; });
  }
  // the picker dialog (sources and the page editor): shared
  function showPicker(input, multi, title, options, truncated, extra, none_text) {
    var chosen = {}, order = [];
    function setVals(list) { chosen = {}; order = []; list.forEach(function (v) { if (!chosen[v]) { chosen[v] = true; order.push(v); } }); }
    // with an extra step (the fact picker) the field's lines are not choices of the list: nothing is preselected
    var cur = extra ? [] : multi ? input.value.split('\n').map(function (x) { return x.trim(); }).filter(Boolean) : (input.value.trim() ? [input.value.trim()] : []);
    setVals(cur);
    var known = {}; options.forEach(function (o) { known[o.value] = true; });
    var unknown = cur.filter(function (v) { return !known[v]; });  // saved values the source does not list (globs, removed entities): kept
    var all = options.concat(unknown.map(function (v) { return { value: v, label: v, detail: '', group: 'Saved, not in the list', facets: {} }; }));
    var q = el('input', { type: 'search', 'class': 'pick-search', placeholder: 'search name or id', autocomplete: 'off', 'aria-label': 'search the list' });
    var facetNames = []; options.forEach(function (o) { Object.keys(o.facets || {}).forEach(function (k) { if (facetNames.indexOf(k) < 0) facetNames.push(k); }); });
    facetNames.sort(function (a, b) { return a === 'domain' ? -1 : b === 'domain' ? 1 : a < b ? -1 : 1; });
    var facetSel = {};
    var bar = el('div', { 'class': 'pick-bar' }, [q]);
    facetNames.forEach(function (k) {
      var vals = {}; options.forEach(function (o) { (o.facets[k] || []).forEach(function (v) { vals[v] = true; }); });
      var sel = el('select', { 'data-facet': k, 'aria-label': 'filter by ' + k }, [el('option', { value: '', text: 'any ' + k })].concat(Object.keys(vals).sort().map(function (v) { return el('option', { value: v, text: v }); })));
      sel.addEventListener('change', render); facetSel[k] = sel; bar.appendChild(sel);
    });
    var list = el('div', { 'class': 'pick-list', role: 'group', 'aria-label': 'choices' });
    var count = el('span', { 'class': 'note', role: 'status' });
    var LIMIT = 300;
    function visibleOpts() {
      var needle = q.value.trim().toLowerCase();
      return all.filter(function (o) {
        if (needle && (o.label + ' ' + o.value + ' ' + o.detail).toLowerCase().indexOf(needle) < 0) return false;
        for (var i = 0; i < facetNames.length; i++) { var f = facetSel[facetNames[i]].value; if (f && (o.facets[facetNames[i]] || []).indexOf(f) < 0) return false; }
        return true;
      });
    }
    function render() {
      var vis = visibleOpts(), shown = vis.slice(0, LIMIT), grp = null;
      list.textContent = '';
      shown.forEach(function (o) {
        if (o.group !== grp) { grp = o.group; list.appendChild(el('div', { 'class': 'pick-group', text: grp || 'Other' })); }
        var inp = el('input', { type: multi ? 'checkbox' : 'radio', name: 'pick', value: o.value, checked: !!chosen[o.value] });
        inp.addEventListener('change', function () {
          if (multi) { if (inp.checked) { if (!chosen[o.value]) { chosen[o.value] = true; order.push(o.value); } } else { delete chosen[o.value]; order = order.filter(function (v) { return v !== o.value; }); } } else { setVals([o.value]); }
          tally();
        });
        list.appendChild(el('label', { 'class': 'pick-row' }, [inp, el('span', { 'class': 'pick-name', text: o.label }), el('span', { 'class': 'pick-detail dim', text: o.detail || o.value })]));
      });
      if (!vis.length) list.appendChild(el('p', { 'class': 'dim', text: all.length ? 'Nothing matches.' : (none_text || (extra && extra.none) || 'The source lists nothing.') }));
      if (vis.length > shown.length) list.appendChild(el('p', { 'class': 'dim', text: (vis.length - shown.length) + ' more: narrow the search or the filters.' }));
      tally(vis.length);
    }
    var lastVis = 0;
    function tally(n) { if (typeof n === 'number') lastVis = n; count.textContent = order.length + ' selected, ' + lastVis + ' shown of ' + all.length + (truncated ? ' (list cut off)' : ''); }
    q.addEventListener('input', render);
    var body = el('div', { 'class': 'pick' }, [extra ? extra.node : null, bar, list]);
    var foot = el('div', { 'class': 'pick-foot' });
    var apply = el('button', { type: 'button', 'class': 'pick-apply', text: 'Use selection' });
    var cancel = el('button', { type: 'button', text: 'Cancel' });
    var m = M.open({ title: 'Choose: ' + title, body: body, footer: foot, wide: true, dirty: function () { return false; }, focus: q });
    if (multi) {
      var vis1 = el('button', { type: 'button', text: 'Select all matching' }), none = el('button', { type: 'button', text: 'Clear all' });
      vis1.addEventListener('click', function () { visibleOpts().forEach(function (o) { if (!chosen[o.value]) { chosen[o.value] = true; order.push(o.value); } }); render(); });
      none.addEventListener('click', function () { setVals([]); render(); });
      foot.appendChild(vis1); foot.appendChild(none);
    } else {
      var clr = el('button', { type: 'button', text: 'No value' }); clr.addEventListener('click', function () { setVals([]); render(); }); foot.appendChild(clr);
    }
    foot.appendChild(count); foot.appendChild(cancel); foot.appendChild(apply);
    cancel.addEventListener('click', function () { M.close(m, true); });
    apply.addEventListener('click', function () {
      if (extra) { if (extra.apply(order)) M.close(m, true); return; }
      input.value = multi ? order.join('\n') : (order[0] || '');
      input.dispatchEvent(new Event('input', { bubbles: true })); input.dispatchEvent(new Event('change', { bubbles: true }));
      M.close(m, true);
    });
    render();
  }

  // ================= sources =================
  if (page === 'sources') {
    var types = json('plugin-types') || [];
    var byType = {}; types.forEach(function (t) { byType[t.type] = t; });
    var form = $('source-form'), box = $('source-form-box');
    var current = null;  // {mode: 'add'|'edit', type, id, src}
    var editAtLoad = /^#(?:.*&)?edit=([^&]+)/.exec(location.hash || '');   // #edit=<id> (the Overview page's source dialog): read before the sort rewrites the hash

    // the fact picker: one fact of a configured source, plus the name the entry needs; the line is added to the field
    function openFactPicker(btn) {
      var input = $(btn.dataset.for), old = btn.textContent; btn.disabled = true; btn.textContent = 'reading the facts...'; clearErr();
      api('GET', 'facts').then(function (d) {
        var opts = [];
        (d.sources || []).forEach(function (src) {
          (src.facts || []).forEach(function (f) {
            opts.push({ value: src.source + '.' + f.key, label: f.key, detail: f.value, group: src.source + ' (' + src.type + ')', facets: { source: [src.source] } });
          });
        });
        var prodErr = el('span', { 'class': 'field-help pick-extra-err', id: 'pick-extra-err', text: 'Type the product name: letters, digits, . _ + - (as in endoflife.date/<product>).' });
        prodErr.hidden = true;
        var prod = el('input', { type: 'text', 'class': 'pick-extra', placeholder: 'product, e.g. kubernetes', autocomplete: 'off', 'aria-label': 'product name', 'aria-describedby': 'pick-extra-err', maxlength: 64 });
        prod.addEventListener('input', function () { prod.removeAttribute('aria-invalid'); prodErr.hidden = true; });
        showPicker(input, false, btn.dataset.title, opts, false, {
          node: el('label', { 'class': 'pick-extra-row' }, ['Product name (as on endoflife.date) ', prod, prodErr]),
          apply: function (vals) {
            var p = prod.value.trim().toLowerCase();
            if (!vals.length) return true;
            if (!/^[a-z0-9][a-z0-9._+-]{0,63}$/.test(p)) { prod.setAttribute('aria-invalid', 'true'); prodErr.hidden = false; prod.focus(); return false; }
            var line = btn.dataset.template.replace('{product}', p).replace('{ref}', vals[0]);
            var lines = input.value.split('\n').map(function (x) { return x.trim(); }).filter(Boolean);
            if (lines.indexOf(line) < 0) lines.push(line);
            input.value = lines.join('\n');
            input.dispatchEvent(new Event('input', { bubbles: true })); input.dispatchEvent(new Event('change', { bubbles: true }));
            return true;
          },
          none: 'No source publishes a fact yet: sources show their facts after the first collection.'
        });
      }, err).then(function () { btn.disabled = false; btn.textContent = old; });
    }
    // the picker: a searchable, filterable list with checkboxes (several values) or radio buttons (one), in its own dialog
    function openPicker(btn) {
      var input = $(btn.dataset.for), multi = btn.dataset.multi === 'yes', t = byType[current.type];
      var g; try { g = gather(); } catch (e) { err(e); return; }
      var id = current.mode === 'add' ? (($('src-id') && $('src-id').value.trim()) || 'test') : current.id;
      var old = btn.textContent; btn.disabled = true; btn.textContent = 'reading the list...'; clearErr();
      api('POST', 'plugins/' + encodeURIComponent(id) + '/choices', withMoves({ type: current.type, field: btn.dataset.choices, config: g.config, secrets: g.secrets }, g)).then(function (d) {
        showPicker(input, multi, btn.dataset.title || t.title, d.choices || [], !!d.truncated);
      }, err).then(function () { btn.disabled = false; btn.textContent = old; });
    }
    function build(t, src) {
      form.textContent = '';
      var opts = (src && src.options) || {};
      var props = (t.config_schema || {}).properties || {}, req = (t.config_schema || {}).required || [];
      if (!src) form.appendChild(el('label', {}, ['Name of this source (letters, digits, - and _) *', el('input', { id: 'src-id', type: 'text', maxlength: 64, value: '', pattern: '[A-Za-z0-9_-]+' })]));
      var main = el('div', { id: 'src-options' });
      var keys = Object.keys(props).filter(function (k) { return (t.secrets || {})[k] === undefined; });
      keys = keys.filter(function (k) { return req.indexOf(k) >= 0; }).concat(keys.filter(function (k) { return req.indexOf(k) < 0; }));
      var rowSecretNames = [];
      keys.forEach(function (k) {
        var rsh = (props[k]['x-ttywall'] || {}).row_secret;
        if (rsh && rowSchema(props[k])) {
          var rs = { prefix: rsh.prefix, first: rsh.first, max: props[k].maxItems || 10, names: [], stored: {}, refs: {} };
          Object.keys(t.secrets || {}).forEach(function (n) {
            if (n.indexOf(rs.prefix) === 0 && /^\d+$/.test(n.slice(rs.prefix.length)) && Number(n.slice(rs.prefix.length)) >= rs.first) {
              rs.names.push(n); rowSecretNames.push(n);
              var st = src && src.secrets.filter(function (x) { return x.name === n; })[0]; if (st) rs.stored[n] = st;
              if (src && src.secret_refs && src.secret_refs[n]) rs.refs[n] = src.secret_refs[n];
            }
          });
          main.appendChild(rowsField(k, props[k], opts[k], req.indexOf(k) >= 0, rs));
        } else main.appendChild(field(k, props[k], opts[k], req.indexOf(k) >= 0));
      });
      form.appendChild(main);
      var det = el('details', {}, [el('summary', { text: 'Connection options' })]);
      var common = el('div', { id: 'src-common' });
      common.appendChild(field('interval', { type: ['string', 'number'], description: 'how often the source is polled, e.g. 30s or 2m', default: t.default_interval ? t.default_interval + 's' : undefined }, opts.interval, false));
      common.appendChild(field('verify', { type: 'boolean', description: 'check the TLS certificate (leave on unless you pin a fingerprint)' }, opts.verify, false));
      common.appendChild(field('ca_file', { type: 'string', description: 'CA bundle file for a private CA' }, opts.ca_file, false));
      common.appendChild(field('fingerprint', { type: 'string', description: 'SHA-256 fingerprint of the server certificate' }, opts.fingerprint, false));
      common.appendChild(field('timeout', { type: 'number', description: 'request timeout in seconds' }, opts.timeout, false));
      det.appendChild(common); form.appendChild(det);
      var names = Object.keys(t.secrets || {});
      var multiNames = names.filter(function (n) { return (t.secrets_multiline || []).indexOf(n) >= 0; });
      var plainNames = names.filter(function (n) { return multiNames.indexOf(n) < 0 && rowSecretNames.indexOf(n) < 0; });
      function secretField(n) {
        var stored = src && src.secrets.filter(function (s) { return s.name === n; })[0];
        var ref = src && src.secret_refs && src.secret_refs[n];
        var state = stored ? (stored.needs_reentry ? 'stored, but cannot be decrypted: enter it again' : 'stored (leave blank to keep it)') : ref ? 'read from a ' + ref + ' named in the configuration' : 'not set';
        var multi = multiNames.indexOf(n) >= 0;
        var inp = multi
          ? el('textarea', { 'data-secret': n, rows: 8, autocomplete: 'off', spellcheck: 'false', wrap: 'off', 'class': 'secret-text', placeholder: stored ? '******** (stored)' : 'paste the file here' })
          : el('input', { type: 'password', 'data-secret': n, autocomplete: 'new-password', placeholder: stored ? '********' : '' });
        var lab = el('label', {}, [t.secrets[n] + ' (' + n + ')', inp, el('span', { 'class': 'field-help', text: state })]);
        if (multi && t.context_secret === n) {
          lab.appendChild(el('button', { type: 'button', 'class': 'read-contexts', 'data-secret-name': n, text: 'Read contexts from the file' }));
          inp.addEventListener('change', function () { if (inp.value) readContexts(t, inp, !!stored); });
        }
        if (stored) lab.appendChild(el('button', { type: 'button', 'class': 'clear-secret', 'data-name': n, text: 'Clear stored value' }));
        return lab;
      }
      if (multiNames.length) {
        // a pasted configuration file (kubeconfig, talosconfig) comes first: it decides most of what follows
        var top = el('fieldset', { id: 'src-files' }, [el('legend', { text: 'Configuration file (write-only)' })]);
        multiNames.forEach(function (n) { top.appendChild(secretField(n)); });
        form.insertBefore(top, main);
      }
      if (plainNames.length) {
        var fs = el('fieldset', {}, [el('legend', { text: 'Secrets (write-only)' })]);
        plainNames.forEach(function (n) { fs.appendChild(secretField(n)); });
        form.appendChild(fs);
      }
      form.appendChild(el('p', {}, [
        el('button', { type: 'submit', text: 'Save' }), ' ',
        t.has_test ? el('button', { type: 'button', id: 'src-test', text: 'Test' }) : el('span', { 'class': 'dim', text: 'this type has no Test' }), ' ',
        el('button', { type: 'button', id: 'src-cancel', text: 'Cancel' }), ' ',
        el('span', { id: 'src-test-result', 'class': 'note', role: 'status' })]));
    }
    function gather() {
      var cfg = collect($('src-options'));
      var c2 = collect($('src-common'));
      Object.keys(c2).forEach(function (k) { cfg[k] = c2[k]; });
      var sec = {};
      form.querySelectorAll('[data-secret]').forEach(function (n) { if (n.value) sec[n.dataset.secret] = n.value; });
      var moves = {};
      form.querySelectorAll('.rows-field').forEach(function (w) {
        if (!w._moves) return;
        Object.assign(sec, w._secrets()); Object.assign(moves, w._moves());
      });
      return { config: cfg, secrets: sec, moves: moves };
    }
    // the stored addresses of reordered rows (secret_moves): Save moves them, Test and the pickers read them where they will be
    function withMoves(body, g) {
      if (current.mode !== 'add' && g.moves && Object.keys(g.moves).length) body.secret_moves = g.moves;
      return body;
    }
    function contextSelect(names, current) {
      // the context field becomes a list of the names read from the file; the chosen value is kept
      var f = $('f-context');
      if (!f) return null;
      var keep = f.value;
      var sel = el('select', { id: 'f-context', 'data-name': 'context', 'data-kind': 'enum' }, [el('option', { value: '', text: '(default' + (current ? ': ' + current : '') + ')' })]);
      names.forEach(function (c) { sel.appendChild(el('option', { value: c, text: c })); });
      if (keep && names.indexOf(keep) < 0) sel.appendChild(el('option', { value: keep, text: keep + ' (not in the file)' }));
      sel.value = keep;
      f.parentNode.replaceChild(sel, f);
      return sel;
    }
    function readContexts(t, area, stored) {
      var text = area.value;
      if (!text && !stored) { err(new Error('paste the file first')); return Promise.resolve(); }
      if (area._reading && area._readingText === text) return area._reading;  // the blur (change) and the button click
      var body = text ? { text: text } : { id: current.id };
      note('src-test-result', 'reading contexts...');
      area._readingText = text;
      area._reading = api('POST', 'plugin-types/' + encodeURIComponent(t.type) + '/contexts', body).then(function (d) {
        var sel = contextSelect(d.contexts, d.current), lab = sel && sel.parentNode.firstChild;
        clearErr();
        note('src-test-result', d.contexts.length + ' context(s) found: choose one under "' + (lab && lab.nodeType === 3 ? lab.textContent : 'context') + '" above.');
      }, function (e) { note('src-test-result', ''); err(e); }).then(function () { area._reading = null; });
      return area._reading;
    }
    function open(mode, type, src) {
      var t = byType[type];
      if (!t) { err(new Error('unknown type')); return; }
      current = { mode: mode, type: type, id: src && src.id, src: src };
      $('source-form-title').textContent = visible((mode === 'add' ? 'New ' : 'Edit ') + (t.title || type) + (src ? ' - ' + src.id : ''));
      build(t, src);
      needSyncs = [];  // one listener pair on the form (below); each open replaces the notes it keeps in step
      (t.requires || []).forEach(function (r) {
        if (r.present) return;
        var p = el('p', { 'class': 'dim need-tool', text: 'Note: ' + r.name + ' was not found on the server\'s PATH. ' + (r.when ? 'The option "' + r.when.field + '" as set needs it.' : 'This type needs it.') });
        form.insertBefore(p, form.firstChild);
        if (!r.when) return;
        var re; try { re = new RegExp(r.when.pattern, 'i'); } catch (e) { return; }
        function sync() { var f = $('f-' + r.when.field); p.hidden = !(f && re.test(f.value)); }
        needSyncs.push(sync); sync();
      });
      var reading = null;
      if (t.context_secret && src && src.secrets.filter(function (x) { return x.name === t.context_secret; })[0]) {
        var ta = form.querySelector('[data-secret="' + t.context_secret + '"]');
        if (ta) reading = readContexts(t, ta, true);
      }
      // #796: the same example pictures as in the picker, for a new source whose type has a full-screen page
      if (mode === 'add' && (t.page_scenes || []).length) {
        var pv = window.TTYSourcePicker.preview(t.page_scenes);
        pv.classList.add('sp-formprev');
        form.insertBefore(pv, form.firstChild);
      }
      M.openBox(box);
      // the context list read on open fills a field: that is not a change by the user
      if (reading) reading.then(function () { M.rebase(box); });
    }
    var needSyncs = [];
    function runNeedSyncs() { needSyncs.forEach(function (f) { f(); }); }
    form.addEventListener('input', runNeedSyncs); form.addEventListener('change', runNeedSyncs);
    $('new-source').addEventListener('click', function () {
      var counts = {};
      document.querySelectorAll('#sources-body tr[data-type]').forEach(function (r) { counts[r.dataset.type] = (counts[r.dataset.type] || 0) + 1; });
      clearErr();
      window.TTYSourcePicker.open({ types: types, refused: json('plugin-refused') || {}, counts: counts, onPick: function (t) { open('add', t, null); } });
    });
    form.addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      var g; try { g = gather(); } catch (e) { err(e); return; }
      var p;
      if (current.mode === 'add') {
        var id = $('src-id').value.trim();
        p = api('POST', 'plugins', { id: id, type: current.type, config: g.config, secrets: g.secrets });
      } else p = api('PUT', 'plugins/' + encodeURIComponent(current.id), withMoves({ config: g.config, secrets: g.secrets }, g));
      p.then(reload, err);
    });
    form.addEventListener('click', function (ev) {
      var b = ev.target.closest && ev.target.closest('button');
      if (!b) return;
      if (b.id === 'src-cancel') { M.close(box); return; }
      if (b.classList.contains('pick-choices')) { openPicker(b); return; }
      if (b.classList.contains('pick-facts')) { openFactPicker(b); return; }
      if (b.classList.contains('pick-source')) { clearErr(); pickSource(b, err); return; }
      if (b.classList.contains('read-contexts')) {
        var ta2 = form.querySelector('[data-secret="' + b.dataset.secretName + '"]');
        readContexts(byType[current.type], ta2, !!(current.src && current.src.secrets.filter(function (x) { return x.name === b.dataset.secretName; })[0]));
        return;
      }
      if (b.classList.contains('clear-secret')) {
        ask('Delete stored value', 'Delete the stored value of ' + b.dataset.name + '? It cannot be read back.', 'Delete', function () { return api('DELETE', 'plugins/' + encodeURIComponent(current.id) + '/secrets/' + b.dataset.name).then(reload, err); });
        return;
      }
      if (b.id === 'src-test') {
        var g; try { g = gather(); } catch (e) { err(e); return; }
        var id = current.mode === 'add' ? ($('src-id').value.trim() || 'test') : current.id;
        note('test-result', 'testing...'); note('src-test-result', 'testing...');
        api('POST', 'plugins/' + encodeURIComponent(id) + '/test', withMoves({ type: current.type, config: g.config, secrets: g.secrets }, g)).then(function (d) {
          var msg = (d.ok ? 'OK: ' : 'Failed: ') + d.message;
          note('test-result', msg); note('src-test-result', msg);
          if (!d.ok && d.field) { unmarkFields(); markField({ field: d.field, message: d.message }); }   // a refusal about one option
        }, function (e) { note('src-test-result', ''); err(e); });
      }
    });
    // issue #142: sort by clicking (or Enter on) a header, filter by text; both are remembered (shared helper, issue #199)
    (function () {
      var tbl = $('sources-admin'), inp = $('src-filter');
      if (!tbl || !$('sources-body') || !inp) return;
      // state by meaning (worst first), not by spelling
      var RANK = { failed: 0, auth_failed: 1, stale: 2, 'not running': 3, disabled: 4, fresh: 5 };
      var CHIPS = ['all', 'problems', 'disabled', 'file'];
      function inChip(tr, c) {
        var st = tr.dataset.state;
        return c === 'all' || (c === 'problems' && (st === 'failed' || st === 'auth_failed' || st === 'stale')) || (c === 'disabled' && st === 'disabled') || (c === 'file' && tr.dataset.origin === 'file');
      }
      // #254: category chips, built from the categories the configured sources are in; kept like the other choices.
      // #795: the groups of "Add a source", in the same menu order (the server's, from the plugin types)
      var catRank = {};
      try { JSON.parse($('plugin-types').textContent).forEach(function (t) { catRank[t.category] = t.category_order; }); } catch (e) { /* no types: the order of the rows */ }
      var catKeys = ['all'], catLabels = {};
      Array.prototype.forEach.call(document.querySelectorAll('#sources-body tr[data-cat]'), function (r) {
        if (!catLabels[r.dataset.cat]) { catLabels[r.dataset.cat] = r.dataset.category; catKeys.push(r.dataset.cat); }
      });
      catKeys = ['all'].concat(catKeys.slice(1).sort(function (a, b) { return (catRank[a] || 0) - (catRank[b] || 0); }));
      var catBox = $('src-cats');
      if (catBox && catKeys.length > 2) {
        catBox.hidden = false;
        catKeys.forEach(function (k) {
          var b = el('button', { type: 'button', 'class': 'chip', 'aria-pressed': 'false' }, [(k === 'all' ? 'All categories' : catLabels[k]) + ' ', el('span', { 'class': 'chipn', 'data-catn': k })]);
          b.dataset.catchip = k; catBox.appendChild(b); catBox.appendChild(document.createTextNode(' '));
        });
      }
      var h = window.TTYSort.attach({
        table: tbl, key: 'sources', input: inp, select: $('src-sortsel'), num: { age: 1, items: 1 },
        cmp: { state: function (x, y) { var rx = x in RANK ? RANK[x] : 3.5, ry = y in RANK ? RANK[y] : 3.5; return rx - ry || x.localeCompare(y); } },
        params: { show: { def: 'all', values: CHIPS }, cat: { def: 'all', values: catKeys } },
        visible: function (tr, view, q) {
          return inChip(tr, view.show) && (view.cat === 'all' || tr.dataset.cat === view.cat) && (!q || [tr.dataset.id, tr.dataset.type, tr.dataset.category, tr.dataset.state, tr.dataset.error].some(function (v) { return (v || '').toLowerCase().indexOf(q) >= 0; }));
        },
        onApply: function (rows, n, q, view) {
          var cnt = {}; CHIPS.forEach(function (c) { cnt[c] = rows.filter(function (tr) { return inChip(tr, c); }).length; });
          Array.prototype.forEach.call(document.querySelectorAll('#src-chips [data-chip]'), function (b) {
            b.setAttribute('aria-pressed', b.dataset.chip === view.show ? 'true' : 'false');
            b.querySelector('[data-chipn]').textContent = '(' + cnt[b.dataset.chip] + ')';
          });
          Array.prototype.forEach.call(document.querySelectorAll('#src-cats [data-catchip]'), function (b) {
            b.setAttribute('aria-pressed', b.dataset.catchip === view.cat ? 'true' : 'false');
            b.querySelector('[data-catn]').textContent = '(' + rows.filter(function (tr) { return b.dataset.catchip === 'all' || tr.dataset.cat === b.dataset.catchip; }).length + ')';
          });
          $('src-count').textContent = rows.length ? (q || view.show !== 'all' || view.cat !== 'all' ? n + ' of ' + rows.length + ' sources' : rows.length + ' sources') : '';
          $('src-none').hidden = !(rows.length && !n);
        }
      });
      Array.prototype.forEach.call(document.querySelectorAll('#src-chips [data-chip]'), function (b) { b.addEventListener('click', function () { h.view.show = b.dataset.chip; h.apply(); }); });
      Array.prototype.forEach.call(document.querySelectorAll('#src-cats [data-catchip]'), function (b) { b.addEventListener('click', function () { h.view.cat = b.dataset.catchip; h.apply(); }); });
      $('src-clear').addEventListener('click', function () { inp.value = h.view.filter = ''; h.view.show = 'all'; h.view.cat = 'all'; h.apply(); inp.focus(); });
    })();
    // issue #140: a source that pages, dashboards or alert settings use cannot be deleted; say where
    function inUse(id, d, eid) {
      var refs = d.references;
      var ul = el('ul', { 'class': 'refs', id: 'in-use-list' }, refs.map(function (r) {
        return el('li', {}, [el('a', { href: r.link, text: r.text })]);
      }));
      var other = refs.some(function (r) { return !r.removable; });
      var kids = [el('p', { text: d.can_remove_boxes ? id + ' is still used by' : id + ' cannot be deleted: it is still used by' }), ul];
      var close = el('button', { type: 'button', 'class': 'primary', text: 'Close' });
      var acts = [close], rm = null;
      if (d.can_remove_boxes) {
        kids.push(el('p', { text: 'Either remove ' + (d.boxes === 1 ? 'that box' : 'those boxes') + ' yourself in the page editor and then delete the source, or let ttywall remove ' + (d.boxes === 1 ? 'it' : 'them') + ' and delete the source now. A page left without boxes stays as an empty page. This is one change in the history and can be reverted there (the source\'s stored secrets are not kept).' }));
        rm = el('button', { type: 'button', 'class': 'danger', id: 'src-del-boxes', text: 'Delete source and remove ' + (d.boxes === 1 ? 'that 1 box' : 'those ' + d.boxes + ' boxes') });
        acts.push(rm);
      } else {
        kids.push(el('p', { text: other ? 'Rules, alert overrides, graphics and camera settings that name the source, and pages managed by the configuration file, are not changed for you: edit them, then delete the source.' : 'Remove those boxes and settings first, then delete the source.' }));
      }
      var m = M.open({ title: 'Source in use', body: el('div', {}, kids), footer: el('div', { 'class': 'modal-actions' }, acts), small: true, alert: true, focus: close, dirty: function () { return false; } });
      close.addEventListener('click', function () { M.close(m); });
      if (rm) rm.addEventListener('click', function () {
        rm.disabled = true;
        api('DELETE', 'plugins/' + eid + '?remove_boxes=1').then(function () { M.close(m); reload(); }, function (e) { rm.disabled = false; M.close(m); err(e); });
      });
    }
    if (editAtLoad) {
      var wantId = decodeURIComponent(editAtLoad[1]);
      api('GET', 'plugins/' + encodeURIComponent(wantId)).then(function (d) { open('edit', d.type, d); }, function () { /* a built-in or removed source: no editor */ });
    }
    document.addEventListener('click', function (ev) {
      var b = ev.target.closest && ev.target.closest('button.src');
      if (!b) return;
      var tr = b.closest('tr'), id = tr.dataset.id, act = b.dataset.act, eid = encodeURIComponent(id);
      clearErr();
      if (act === 'builtin-edit') ask('Make editable', 'Store the built-in source self as an editable source with the same id and options? It then replaces the built-in one.', 'Make editable', function () { return api('POST', 'plugins', { id: 'self', type: 'self', config: { mqtt_alert: false } }).then(reload, err); });
      else if (act === 'builtin-off') ask('Disable', 'Disable the built-in source self? Boxes that show it say the source does not exist until it is enabled again.', 'Disable', function () { return api('PATCH', 'settings/general', { settings: { self_source: false } }).then(reload, err); });
      else if (act === 'builtin-on') api('PATCH', 'settings/general', { settings: { self_source: null } }).then(reload, err);
      else if (act === 'edit') api('GET', 'plugins/' + eid).then(function (d) { open('edit', d.type, d); }, err);
      else if (act === 'test') { note('test-result', 'testing ' + id + '...'); api('POST', 'plugins/' + eid + '/test', {}).then(function (d) { note('test-result', id + ': ' + (d.ok ? 'OK: ' : 'failed: ') + d.message); }, err); }
      else if (act === 'enable' || act === 'disable') api('PATCH', 'plugins/' + eid, { enabled: act === 'enable' }).then(reload, err);
      else if (act === 'rename') renameObj('plugins', id, 'source');
      else if (act === 'delete') api('GET', 'plugins/' + eid + '/references').then(function (d) {
        if (!d.references.length) return ask('Delete source', 'Delete the source ' + id + ' and its stored secrets?', 'Delete source', function () { return api('DELETE', 'plugins/' + eid).then(reload, err); });
        return inUse(id, d, eid);
      }, err);
    });
  }

  // ================= alerts =================
  var af = $('alerts-form');
  if (af) {
    var doc = attrJson(af, 'doc') || {}, srcs = attrJson(af, 'sources') || [], dsps = attrJson(af, 'displays') || [];
    var SEV = ['crit', 'warn', 'unknown'], DEFAULT_MODE = { crit: 'until_ack', warn: 'none', unknown: 'none' };
    var alertsLocked = af.dataset.locked === 'yes';
    function setMode(prefix, sev, spec) {
      var sel = $(prefix + sev), inp = $((prefix === 'flash-' ? 'calm-' : null) + sev);
      if (spec && typeof spec === 'object') { sel.value = 'calm_after'; if (inp) inp.value = minutesOf(spec.calm_after) || 5; }
      else sel.value = spec || DEFAULT_MODE[sev];
    }
    SEV.forEach(function (s) { setMode('flash-', s, (doc.flash || {})[s]); });
    // the minutes only mean something for "then solid after..."; otherwise the box is not shown at all
    function syncCalm(s) { var c = $('calm-' + s), off = $('flash-' + s).value !== 'calm_after'; c.hidden = off; c.disabled = off || alertsLocked; }
    SEV.forEach(function (s) { syncCalm(s); $('flash-' + s).addEventListener('change', function () { syncCalm(s); }); });
    $('screen-signal').value = doc.screen_signal || 'border';
    $('flash-rate').value = String(doc.flash_rate || 1);
    $('flashing-default').checked = doc.flashing !== false;
    var ack = minutesOf(doc.ack_ttl === undefined ? '24h' : doc.ack_ttl);
    $('ack-forever').checked = ack !== null && ack >= 3650 * 1440;
    $('ack-ttl').value = $('ack-forever').checked ? '' : ack;
    $('ack-ttl').disabled = $('ack-forever').checked;
    $('ack-forever').addEventListener('change', function () {
      var t = $('ack-ttl');
      if (this.checked) { t.value = ''; t.disabled = true; } else { t.disabled = false; t.value = 1440; }
    });
    $('mute-default').value = minutesOf(doc.mute_default === undefined ? '30m' : doc.mute_default);
    $('mute-max').value = minutesOf(doc.mute_max === undefined ? '8h' : doc.mute_max);
    $('mute-break').value = doc.mute_breakthrough === undefined ? '' : minutesOf(doc.mute_breakthrough);
    $('flash-now').setAttribute('data-view', '');   // runtime state, not a setting: stays usable when the settings are locked
    lockAll(af);
    if ($('ack-forever').checked) $('ack-ttl').disabled = true;

    // the Save bar belongs to two tabs; the dirty marker names both
    var dirty = false;
    function currentTab() { var h = (location.hash || '').replace(/^#/, '').split('&')[0]; return ['flashing', 'ack-mute', 'overrides', 'rules'].indexOf(h) >= 0 ? h : 'flashing'; }
    function syncSaveBar() { var t = currentTab(); $('alerts-savebar').hidden = alertsLocked || !(t === 'flashing' || t === 'ack-mute'); }
    window.addEventListener('hashchange', syncSaveBar); syncSaveBar();
    function setDirty(v) { dirty = v; $('alerts-dirty').hidden = !v; }
    af.addEventListener('input', function () { if (!alertsLocked) setDirty(true); });
    af.addEventListener('change', function () { if (!alertsLocked) setDirty(true); });
    window.addEventListener('beforeunload', function (ev) { if (dirty) { ev.preventDefault(); ev.returnValue = ''; } });

    function readMode(sel, mins, field) {
      if (sel.value === 'calm_after') { var n = Number(mins.value); if (!(n > 0)) throw Object.assign(new Error('give the minutes for "then solid after"'), { field: field || mins.id }); return { calm_after: durMinutes(n) }; }
      return sel.value || undefined;
    }
    // the server names a setting of the problems section (ack_ttl, flash.crit): the id of its input on this form
    function alertsId(field) {
      var seg = String(field || '').split('.'), id = seg[0] === 'flash' && seg[1] ? 'flash-' + seg[1]
        : ({ mute_breakthrough: 'mute-break', flashing: 'flashing-default' }[seg[0]] || seg[0].replace(/_/g, '-'));
      return $(id) ? id : field;
    }
    function toField(e) {   // a validation error on another tab: switch to it and focus the field
      var f = e.field && $(e.field);
      if (f) {
        var p = f.closest('[data-tabpanel]'), want = p && p.getAttribute('data-tabpanel');
        if (want && want !== currentTab()) {
          var once = function () { window.removeEventListener('hashchange', once); setTimeout(function () { f.focus(); }, 0); };
          window.addEventListener('hashchange', once); location.hash = want;
        } else f.focus();
      }
      err(e);
    }
    af.addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      if (alertsLocked) return;
      try {
        var out = JSON.parse(JSON.stringify(doc));
        out.flash = {};
        SEV.forEach(function (s) { out.flash[s] = readMode($('flash-' + s), $('calm-' + s)); });
        out.screen_signal = $('screen-signal').value;
        out.flash_rate = Number($('flash-rate').value);
        out.flashing = $('flashing-default').checked;
        if ($('ack-forever').checked) out.ack_ttl = '3650d'; else { var a = numOrNull('ack-ttl'); if (!(a > 0)) throw Object.assign(new Error("Acknowledge: give the minutes, or tick 'until the problem is resolved'"), { field: 'ack-ttl' }); out.ack_ttl = durMinutes(a); }
        var md = numOrNull('mute-default'), mx = numOrNull('mute-max'), mb = numOrNull('mute-break');
        if (!(md > 0)) throw Object.assign(new Error('Mute: give the default and the longest length in minutes'), { field: 'mute-default' });
        if (!(mx > 0)) throw Object.assign(new Error('Mute: give the default and the longest length in minutes'), { field: 'mute-max' });
        out.mute_default = durMinutes(md); out.mute_max = durMinutes(mx);
        if (mb) out.mute_breakthrough = durMinutes(mb); else delete out.mute_breakthrough;
        delete out.flash_decay;   // sources/displays overrides pass through untouched (they save in their own dialogs)
      } catch (e) { toField(e); return; }
      api('PUT', 'settings/problems', { settings: out }).then(function () { note('save-result', 'Saved.'); doc = out; setDirty(false); }, function (e) { e.field = alertsId(e.field); toField(e); });
    });
    $('flash-now').addEventListener('click', function () {
      var on = this.dataset.on !== 'yes';
      api('PUT', 'flashing', { on: on }).then(reload, err);
    });

    // ---- overrides: lists, edited in dialogs; each save or remove stores the stored document at once ----
    function modeText(sev, m) {
      if (m && typeof m === 'object') return sev + ': solid after ' + minutesOf(m.calm_after) + ' min';
      return sev + ': ' + ({ until_ack: 'until acknowledged', none: 'never', calm_after: 'then solid' }[m] || m);
    }
    var SIGNALS = { border: 'border (header and footer)', header: 'header bar only', none: 'none' };
    function sourceEffect(o) {
      if (o.never_flash) return 'never flashes';
      var parts = SEV.filter(function (s) { return (o.flash || {})[s] != null; }).map(function (s) { return modeText(s, o.flash[s]); });
      return parts.join(', ') || 'no effect';
    }
    function displayEffect(o) {
      var parts = [];
      if (o.never_flash) parts.push('never flashes');
      if (o.screen_signal) parts.push('whole-screen signal: ' + (SIGNALS[o.screen_signal] || o.screen_signal).replace(/ \(.*/, ''));
      return parts.join(', ') || 'no effect';
    }
    function cell(label, kids) { return el('td', { 'data-label': label }, kids); }
    // a count badge widens its tab: on a phone keep the chosen tab whole inside the tab row (the row scrolls, never the page)
    function tabInView() {
      var row = $('alerts-tabs'), a = row.querySelector('a.on'); if (!a) return;
      var r = a.getBoundingClientRect(), o = row.getBoundingClientRect();
      if (r.right > o.right) row.scrollLeft += r.right - o.right + 8;
    }
    function renderOverrides() {
      var spec = [['ov-sources', 'sources', 'Source', sourceEffect, srcs, 'source', 'Add a source first', 'no source overrides: every source follows the Flashing tab', 'ov-source-add'],
        ['ov-displays', 'displays', 'Display', displayEffect, dsps, 'display', 'Pair a display first', 'no display overrides: every display follows the Flashing tab', 'ov-display-add']];
      spec.forEach(function (s) {
        var tb = $(s[0]).querySelector('tbody'), map = doc[s[1]] || {}, ids = Object.keys(map).sort();
        tb.textContent = '';
        ids.forEach(function (id) {
          var acts = [btn(alertsLocked ? 'View' : 'Edit', function () { s[5] === 'source' ? openSourceOv(id) : openDisplayOv(id); }, 'act')];
          if (!alertsLocked) acts.push(btn('Remove', function () {
            ask('Remove override', 'Remove the override for ' + visible(id) + '?', 'Remove override', function () { return storeOverride(s[1], id, null, 'Override removed.'); });
          }, 'act'));
          var eff = s[3](map[id]), row = el('tr', { 'data-id': id }, [cell(s[2], [visible(id)]), cell('Behaviour', [eff]), el('td', { 'class': 'acts-cell' }, [el('span', { 'class': 'row-acts' }, acts)])]);
          row.dataset.behaviour = row.children[1].textContent; tb.appendChild(row);
        });
        if (!ids.length) tb.appendChild(el('tr', { 'class': 'none' }, [el('td', { colspan: 3, 'class': 'empty', text: s[7] })]));
        sortList(s[0], $(s[0]), { hash: false, filter: true, visible: rowText });  // #361: not in the URL, two tables share the panel
        var add = $(s[8]), free = s[4].filter(function (x) { return !map[x]; });
        add.disabled = alertsLocked || !free.length;
        if (!s[4].length) add.title = s[6]; else if (!free.length) add.title = 'Every ' + s[5] + ' already has an override'; else add.removeAttribute('title');
      });
      var n = Object.keys(doc.sources || {}).length + Object.keys(doc.displays || {}).length;
      $('ov-count').textContent = n; $('ov-count').hidden = !n; tabInView();
    }
    // the server names an override's setting as sources.<id>.flash.<sev> (ids may hold dots): the id of its input in the dialog
    function overrideId(field) {
      var m = /^(sources|displays)\.(.+?)\.(flash\.(\w+)(\.calm_after)?|screen_signal|never_flash)(?:\..*)?$/.exec(String(field || ''));
      if (!m) return field;
      var src = m[1] === 'sources';
      var id = m[4] ? 'ovs-' + m[4] + (m[5] ? '-min' : '') : m[3] === 'screen_signal' ? 'ovd-signal' : src ? 'ovs-never' : 'ovd-never';
      return $(id) ? id : field;
    }
    function storeOverride(kind, id, o, msg) {
      var out = JSON.parse(JSON.stringify(doc));
      out[kind] = out[kind] || {};
      if (o) out[kind][id] = o; else delete out[kind][id];
      if (!Object.keys(out[kind]).length) delete out[kind];
      delete out.flash_decay;
      return api('PUT', 'settings/problems', { settings: out }).then(function () {
        doc = out; renderOverrides();
        ['ov-source-box', 'ov-display-box'].forEach(function (b) { if (M.isOpen() && $(b) && !$(b).hidden) M.close($(b), true); });
        note('save-result', msg);
      }, function (e) { e.field = overrideId(e.field); err(e); });
    }
    function fillIds(sel, list, map, cur) {
      sel.textContent = '';
      list.filter(function (x) { return !map[x] || x === cur; }).forEach(function (x) { sel.appendChild(el('option', { value: x, text: x })); });
      if (cur) { sel.value = cur; sel.disabled = true; } else sel.disabled = false;
    }
    function syncOvSource() {
      var never = $('ovs-never').checked;
      $('ovs-modes').classList.toggle('muted', never);
      SEV.forEach(function (s) {
        var calm = $('ovs-' + s).value === 'calm_after';
        $('ovs-' + s).disabled = never || alertsLocked; $('ovs-' + s + '-wrap').hidden = !calm;
        $('ovs-' + s + '-min').disabled = never || alertsLocked;
      });
    }
    var ovAt = null;
    function openSourceOv(id) {
      clearErr(); ovAt = id;
      var o = id ? (doc.sources || {})[id] || {} : {};
      $('ov-source-title').textContent = id ? 'Override for ' + id : 'New source override';
      fillIds($('ovs-source'), srcs, doc.sources || {}, id);
      $('ovs-never').checked = !!o.never_flash;
      SEV.forEach(function (s) {
        var m = (o.flash || {})[s];
        if (m && typeof m === 'object') { $('ovs-' + s).value = 'calm_after'; $('ovs-' + s + '-min').value = minutesOf(m.calm_after) || 5; }
        else { $('ovs-' + s).value = m || ''; $('ovs-' + s + '-min').value = 5; }
      });
      var f = $('ov-source-form'); f.dataset.locked = alertsLocked ? 'yes' : 'no';
      syncOvSource(); lockAll(f); $('ovs-save').hidden = alertsLocked;
      M.openBox($('ov-source-box'));
    }
    $('ovs-never').addEventListener('change', syncOvSource);
    SEV.forEach(function (s) { $('ovs-' + s).addEventListener('change', syncOvSource); });
    $('ov-source-add').addEventListener('click', function () { openSourceOv(null); });
    $('ovs-cancel').addEventListener('click', function () { M.close($('ov-source-box')); });
    $('ov-source-form').addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      if (alertsLocked) return;
      var o = {}, id = ovAt || $('ovs-source').value;
      try {
        if ($('ovs-never').checked) o.never_flash = true;
        else {
          var fl = {};
          SEV.forEach(function (s) { var m = readMode($('ovs-' + s), $('ovs-' + s + '-min')); if (m) fl[s] = m; });
          if (Object.keys(fl).length) o.flash = fl;
        }
        if (!id) throw new Error('choose a source');
        if (!Object.keys(o).length) throw new Error("choose 'never flash' or change at least one severity");
      } catch (e) { err(e); return; }
      storeOverride('sources', id, o, 'Override saved.');
    });
    function openDisplayOv(id) {
      clearErr(); ovAt = id;
      var o = id ? (doc.displays || {})[id] || {} : {};
      $('ov-display-title').textContent = id ? 'Override for ' + id : 'New display override';
      fillIds($('ovd-display'), dsps, doc.displays || {}, id);
      $('ovd-never').checked = !!o.never_flash; $('ovd-signal').value = o.screen_signal || '';
      var f = $('ov-display-form'); f.dataset.locked = alertsLocked ? 'yes' : 'no';
      lockAll(f); $('ovd-save').hidden = alertsLocked;
      M.openBox($('ov-display-box'));
    }
    $('ov-display-add').addEventListener('click', function () { openDisplayOv(null); });
    $('ovd-cancel').addEventListener('click', function () { M.close($('ov-display-box')); });
    $('ov-display-form').addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      if (alertsLocked) return;
      var o = {}, id = ovAt || $('ovd-display').value;
      if ($('ovd-never').checked) o.never_flash = true;
      if ($('ovd-signal').value) o.screen_signal = $('ovd-signal').value;
      if (!id) { err(new Error('choose a display')); return; }
      if (!Object.keys(o).length) { err(new Error("choose 'never flash' or a whole-screen signal")); return; }
      storeOverride('displays', id, o, 'Override saved.');
    });
    renderOverrides();

    // ---- rules: a list on the page; add and edit in the shared modal; each save or delete stores the whole list ----
    var rf = $('rules-form'), rules = attrJson(rf, 'doc') || [], rulesRo = rf.dataset.locked === 'yes', ruleAt = -1;
    var SEVS = ['ok', 'info', 'warn', 'crit', 'unknown'];
    var sevOpts = [{ value: '', label: 'no change' }].concat(SEVS.map(function (x) { return { value: x, label: x }; }));
    fillSelect($('rule-cap'), sevOpts, ''); fillSelect($('rule-raise'), sevOpts, '');
    rf.appendChild(el('datalist', { id: 'rule-sources' }, (attrJson(rf, 'sources') || []).map(function (s) { return el('option', { value: s }); })));
    function ruleMatch(r) {
      var m = r.match || {}, parts = [];
      if (m.source) parts.push('source ' + m.source);
      if (m.key) parts.push('key ' + m.key);
      Object.keys(m.labels || {}).forEach(function (k) { parts.push(k + '=' + m.labels[k]); });
      return parts.join(', ') || 'everything';
    }
    function ruleEffect(r) {
      var parts = [];
      if (r.action === 'ignore') parts.push('ignore');
      if (r.cap) parts.push('cap at ' + r.cap);
      if (r.raise) parts.push('raise to ' + r.raise);
      if (r.rename) parts.push('rename to "' + r.rename + '"');
      if (r['for'] != null) parts.push('only after ' + r['for'] + (typeof r['for'] === 'number' ? 's' : ''));
      return parts.join(', ');
    }
    function renderRules() {
      var tb = $('rule-rows').querySelector('tbody'); tb.textContent = '';
      rules.forEach(function (r, i) {
        var acts = [btn(rulesRo ? 'View' : 'Edit', function () { editRule(i); }, 'act')];
        if (!rulesRo) acts.push(btn('Delete', function () { ask('Delete rule', 'Delete the rule for ' + visible(ruleMatch(r)) + '?', 'Delete rule', function () { return storeRules(rules.filter(function (_, j) { return j !== i; }), 'Rule deleted.'); }); }, 'act'));
        tb.appendChild(mark(el('tr', {}, [cell('#', [String(i + 1)]), cell('When', [visible(ruleMatch(r))]), cell('Then', [visible(ruleEffect(r))]), el('td', { 'class': 'acts-cell' }, [el('span', { 'class': 'row-acts' }, acts)])]), { id: i + 1 }, { when: ruleMatch(r), then: ruleEffect(r) }));
      });
      if (!rules.length) tb.appendChild(el('tr', { 'class': 'none' }, [el('td', { colspan: 4, 'class': 'empty', text: 'no rules: problems show as the sources report them' })]));
      sortList('rules', $('rule-rows'), { tab: 'rules', num: { id: 1 }, filter: true, visible: rowText });
      $('rule-add').disabled = rulesRo;
      $('rule-count').textContent = rules.length; $('rule-count').hidden = !rules.length; tabInView();
    }
    // the server names the rule's setting as <index>.<path> (0.cap, 0.match.source): the id of its input in the dialog
    function ruleId(field) {
      var p = String(field || '').replace(/^\d+\.?/, ''), id = { 'match.source': 'rule-source', 'match.key': 'rule-key', 'match.labels': 'rule-labels', action: 'rule-ignore' }[p] || 'rule-' + p.split('.')[0];
      return p && $(id) ? id : field;
    }
    function storeRules(list, msg) {
      var p = list.length ? api('PUT', 'settings/rules', { settings: list }) : api('DELETE', 'settings/rules').catch(function (e) { if (e.status !== 404) throw e; });
      return p.then(function () { rules = list; renderRules(); M.close($('rule-box'), true); note('save-result', msg); }, function (e) { e.field = ruleId(e.field); err(e); });
    }
    // "ignore" makes the other effects moot (core/rules.py returns at once)
    function syncIgnore() {
      var ig = $('rule-ignore').checked;
      ['rule-cap', 'rule-raise', 'rule-rename', 'rule-for'].forEach(function (id) { $(id).disabled = ig; $(id).closest('label').classList.toggle('dimmed', ig); });
    }
    $('rule-ignore').addEventListener('change', syncIgnore);
    function editRule(i) {
      clearErr(); ruleAt = i;
      var r = i < 0 ? { match: {} } : rules[i], m = r.match || {};
      $('rule-title').textContent = i < 0 ? 'New rule' : (rulesRo ? 'Rule ' : 'Edit rule ') + (i + 1);
      $('rule-source').value = m.source || ''; $('rule-key').value = m.key || '';
      $('rule-labels').value = Object.keys(m.labels || {}).map(function (k) { return k + '=' + m.labels[k]; }).join(', ');
      $('rule-ignore').checked = r.action === 'ignore';
      $('rule-cap').value = r.cap || ''; $('rule-raise').value = r.raise || '';
      $('rule-rename').value = r.rename || ''; $('rule-for').value = r['for'] == null ? '' : r['for'];
      syncIgnore();
      $('rule-form').dataset.locked = rulesRo ? 'yes' : 'no'; lockAll($('rule-form')); $('rule-save').hidden = rulesRo;
      M.openBox($('rule-box'));
    }
    $('rule-add').addEventListener('click', function () { editRule(-1); });
    $('rule-cancel').addEventListener('click', function () { M.close($('rule-box')); });
    $('rule-form').addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      if (rulesRo) return;
      var r = { match: {} }, v;
      try {
        if ((v = $('rule-source').value.trim())) r.match.source = v;
        if ((v = $('rule-key').value.trim())) r.match.key = v;
        if ((v = $('rule-labels').value.trim())) {
          r.match.labels = {};
          v.split(',').forEach(function (kv) { var k = kv.indexOf('='); if (k < 1) throw new Error('labels are k=v, k=v'); r.match.labels[kv.slice(0, k).trim()] = kv.slice(k + 1).trim(); });
        }
        if ($('rule-ignore').checked) r.action = 'ignore';
        else {
          if ($('rule-cap').value) r.cap = $('rule-cap').value;
          if ($('rule-raise').value) r.raise = $('rule-raise').value;
          if ((v = $('rule-rename').value)) r.rename = v;
          if ((v = $('rule-for').value.trim())) r['for'] = /^\d+$/.test(v) ? Number(v) : v;
        }
        if (!(r.action || r.cap || r.raise || r.rename || r['for'] !== undefined)) throw new Error('every rule needs an effect: ignore, cap, raise, rename or only-after');
      } catch (e) { err(e); return; }
      var list = rules.slice();
      if (ruleAt < 0) list.push(r); else list[ruleAt] = r;
      storeRules(list, 'Rules saved.');
    });
    renderRules();
  }

  function menuCount(key, n) {   // the number beside a side menu item (#756)
    [].forEach.call(document.querySelectorAll('nav.sidemenu [data-count="' + key + '"]'), function (c) { c.textContent = n; });
  }

  // ================= sub-tabs of settings, displays (displays, add), pages (pages, dashboards) and alerts (kept in the URL hash) =================
  // The menus come from templates/_sidenav.html.
  var st_tabs = $('settings-tabs') || $('displays-tabs') || $('pages-tabs') || $('alerts-tabs') || $('timers-tabs');
  if (st_tabs) {
    var st_menus = document.querySelectorAll('nav.sidemenu');
    var st_links = document.querySelectorAll('nav.sidemenu a[data-tab]');
    var st_panels = document.querySelectorAll('[data-tabpanel]');
    var st_names = [].map.call(st_links, function (a) { return a.getAttribute('data-tab'); });
    var st_showTab = function () {
      var want = (location.hash || '').replace(/^#/, '').split('&')[0];
      if (st_tabs.id === 'settings-tabs' && want && st_names.indexOf(want) < 0) {   // #757: a link to a field that moved
        if (want === 'g-selfsource') { location.replace('sources'); return; }
        var field = $(want), panel = field && field.closest('[data-tabpanel]');
        if (panel) {   // the address changes without a navigation, so the other listeners are told
          want = panel.getAttribute('data-tabpanel');
          history.replaceState(null, '', '#' + want);
          setTimeout(function () { window.dispatchEvent(new Event('hashchange')); }, 0);
        }
      }
      var cur = st_names.indexOf(want) >= 0 ? want : (st_names.indexOf(st_tabs.getAttribute('data-default')) >= 0 ? st_tabs.getAttribute('data-default') : st_names[0]);
      var menu = document.querySelector('nav.sidemenu a[data-tab="' + cur + '"]').closest('nav');
      [].forEach.call(st_panels, function (p) { p.hidden = p.getAttribute('data-tabpanel') !== cur; });
      [].forEach.call(st_links, function (a) {
        var on = a.getAttribute('data-tab') === cur;
        a.classList.toggle('on', on); a.setAttribute('aria-selected', on ? 'true' : 'false'); a.tabIndex = on ? 0 : -1;
        if (on && menu.scrollWidth > menu.clientWidth) {   // phones: scroll the tab row (never the page) so the chosen tab is in view
          var r = a.getBoundingClientRect(), b = menu.getBoundingClientRect();
          if (r.right > b.right) menu.scrollLeft += r.right - b.right + 8;
          else if (r.left < b.left) menu.scrollLeft -= b.left - r.left + 8;
        }
      });
    };
    // a tab name is also the id of the table in it (#displays, #dashboards, #pages): the browser would scroll to that
    // table and hide the heading and the tab bar, so after a hash change the page goes back to where the tabs show.
    // The side menu is sticky on wide screens and never leaves the view, so the check uses the layout around it, and
    // there a panel chosen while the page is scrolled down starts at its top (a shorter panel has already clamped the
    // scroll position by the time the hash changes, so "scrolled at all" is the test).
    var st_box = st_tabs.parentNode;   // the layout around the menus
    var st_mq = window.matchMedia ? window.matchMedia('(min-width:900px)') : null;   // same breakpoint as app.css
    var st_toTabs = function (switched) {
      if (st_box.getBoundingClientRect().top < 0 || (switched && st_mq && st_mq.matches && window.scrollY > 0)) window.scrollTo(0, 0);
    };
    window.addEventListener('hashchange', function () { st_showTab(); st_toTabs(true); });
    window.addEventListener('load', function () { setTimeout(function () { if (!document.querySelector('tr.fresh')) st_toTabs(); }, 0); });  // a just-approved display stays in view
    [].forEach.call(st_menus, function (menu) {   // arrows move between the sections; page links are reached with Tab
      var links = menu.querySelectorAll('a[data-tab]');
      menu.addEventListener('keydown', function (ev) {
        var i = [].indexOf.call(links, document.activeElement);
        if (i < 0 || ['ArrowRight', 'ArrowLeft', 'ArrowDown', 'ArrowUp', 'Home', 'End'].indexOf(ev.key) < 0) return;
        var n = ev.key === 'Home' ? 0 : ev.key === 'End' ? links.length - 1
          : (i + (ev.key === 'ArrowRight' || ev.key === 'ArrowDown' ? 1 : links.length - 1)) % links.length;
        ev.preventDefault(); location.hash = links[n].getAttribute('data-tab'); links[n].focus();
      });
    });
    if (st_mq) {   // vertical menu on wide screens, one row on phones
      var st_orient = function () {
        [].forEach.call(document.querySelectorAll('nav.sidemenu [role=tablist]'), function (l) { l.setAttribute('aria-orientation', st_mq.matches ? 'vertical' : 'horizontal'); });
      };
      st_orient(); if (st_mq.addEventListener) st_mq.addEventListener('change', st_orient);
    }
    st_showTab();
  }

  // ================= settings: general, MQTT, export/import =================
  function setTimezone(v) {
    var sel = $('g-timezone');
    var known = [].some.call(sel.options, function (o) { return o.value === v; });
    if (v && !known) {   // a stored name this server does not know: keep it visible
      var o = document.createElement('option'); o.value = v; o.textContent = v + ' (unknown here)'; sel.insertBefore(o, sel.options[1] || null);
    }
    sel.value = v;
  }
  if ($('g-tzfilter')) {
    var tzMatches = function () {   // options other than "server default" that match the filter
      var q = $('g-tzfilter').value.trim().toLowerCase().replace(/\s+/g, '_');
      return [].filter.call($('g-timezone').options, function (o) { return o.value && (!q || o.value.toLowerCase().indexOf(q) >= 0); });
    };
    $('g-tzfilter').addEventListener('input', function () {
      var sel = $('g-timezone'), q = this.value.trim(), hits = tzMatches();
      [].forEach.call(sel.options, function (o) { if (o.value) o.hidden = !!q && hits.indexOf(o) < 0 && o.value !== sel.value; });
      [].forEach.call(sel.querySelectorAll('optgroup'), function (gp) { gp.hidden = !gp.querySelector('option:not([hidden])'); });
      $('g-tzcount').textContent = q ? (hits.length ? hits.length + ' matching zone' + (hits.length === 1 ? '' : 's') + ' (Enter picks the first)' : 'no zone matches') : '';
    });
    $('g-tzfilter').addEventListener('keydown', function (ev) {
      if (ev.key !== 'Enter') return;
      ev.preventDefault();   // never submits the form
      var hits = tzMatches();
      if (hits.length) { $('g-timezone').value = hits[0].value; $('g-timezone').focus(); }
    });
  }
  // #757: several forms save into the one "general" settings section. Each sends only the keys it shows (PATCH, where
  // null removes a key), so saving one never touches what another form, another tab or the file set.
  var gdata = json('general-data');
  if (gdata) {
    var g = gdata.doc || {}, unsaved = [];
    var opt = function (id) { return $(id).value.trim() || null; };
    var lines = function (id) { return $(id).value.split('\n').map(function (x) { return x.trim(); }).filter(Boolean); };
    // an object of the fields that are set; null (the key goes) when none is
    var compact = function (o) {
      Object.keys(o).forEach(function (k) { var v = o[k]; if (v === null || v === '' || (Array.isArray(v) && !v.length)) delete o[k]; });
      return Object.keys(o).length ? o : null;
    };
    // a form with its bar: Save, how many fields differ from what is saved, Discard. collect() gives the request body
    var sectionForm = function (form, collect, done) {
      var fields = [].slice.call(form.querySelectorAll('input:not([type=search]),select,textarea'));
      var state = form.querySelector('.savebar-state'), undo = form.querySelector('.savebar-discard');
      var val = function (f) { return f.type === 'checkbox' ? f.checked : f.value; };
      var saved = fields.map(val);
      var changes = function () { return fields.filter(function (f, i) { return val(f) !== saved[i]; }).length; };
      var show = function (text) {
        var n = changes();
        state.textContent = text || (n ? n + ' unsaved change' + (n === 1 ? '' : 's') : '');
        undo.hidden = !n;
      };
      unsaved.push(changes);
      lockAll(form);
      form.addEventListener('input', function () { show(); });
      form.addEventListener('change', function () { show(); });
      undo.addEventListener('click', function () {
        fields.forEach(function (f, i) { if (f.type === 'checkbox') f.checked = saved[i]; else f.value = saved[i]; });
        clearErr(); show();
      });
      form.addEventListener('submit', function (ev) {
        ev.preventDefault(); clearErr();
        if (form.dataset.locked === 'yes') return;
        var body = collect(), sent = fields.map(val);
        if (!body) return show('Nothing to save.');
        api('PATCH', 'settings/general', body).then(function (d) {
          saved = sent.map(function (v, i) {   // a stored secret leaves its input: it is never shown again
            if (fields[i].type !== 'password') return v;
            if (fields[i].value === v) fields[i].value = '';
            return '';
          });
          if (done) done(d, body);
          show('Saved.');
        }, err);
      });
    };
    window.addEventListener('beforeunload', function (ev) {
      if (unsaved.some(function (n) { return n() > 0; })) { ev.preventDefault(); ev.returnValue = ''; }
    });

    $('g-instance').value = g.instance || ''; setTimezone(g.timezone || ''); $('g-time_format').value = g.time_format || '';
    sectionForm($('general-form'), function () {
      return { settings: { instance: opt('g-instance'), timezone: opt('g-timezone'), time_format: opt('g-time_format') } };
    });

    $('g-header_clock').value = g.header_clock || ''; $('g-header_date').checked = g.header_date !== false;
    $('g-header_seconds').checked = g.header_seconds !== false; $('g-header_spinner').checked = !!g.header_spinner;
    sectionForm($('display-defaults-form'), function () {
      return { settings: { header_clock: opt('g-header_clock'), header_date: $('g-header_date').checked ? null : false,
        header_seconds: $('g-header_seconds').checked ? null : false, header_spinner: $('g-header_spinner').checked || null } };
    });

    $('g-plaintext').checked = !!g.allow_plaintext_displays;
    sectionForm($('connection-form'), function () { return { settings: { allow_plaintext_displays: $('g-plaintext').checked || null } }; });

    // ---- sign-in: sessions, reverse proxy, OpenID Connect ----
    var PA = ['user_header', 'groups_header', 'groups_separator'], OI = ['issuer', 'client_id', 'scopes', 'groups_claim', 'redirect_url', 'button_label'];
    var GROUPS = ['admin_groups', 'viewer_groups'];
    var pa = g.proxy_signin || {}, oi = g.oidc || {};
    ['session_idle_days', 'session_absolute_days'].forEach(function (k) { $('g-' + k).value = g[k] == null ? '' : g[k]; });
    $('g-pa_enabled').checked = !!pa.enabled;
    PA.forEach(function (k) { $('g-pa_' + k).value = pa[k] || ''; });
    GROUPS.forEach(function (k) { $('g-pa_' + k).value = (pa[k] || []).join('\n'); $('g-oidc_' + k).value = (oi[k] || []).join('\n'); });
    $('g-oidc_enabled').checked = !!oi.enabled;
    $('g-oidc_create_users').checked = oi.create_users !== false;
    OI.forEach(function (k) { $('g-oidc_' + k).value = oi[k] || ''; });
    var redirectHint = function (url) { $('g-oidc_redirect_hint').textContent = url || (location.origin + location.pathname.replace(/[^\/]*$/, '') + 'api/v1/auth/oidc/callback'); };
    redirectHint(oi.redirect_url);

    // the two secrets of the section: only whether one is stored is ever shown
    var tokFrom = $('metrics-form').getAttribute('data-metrics-from');
    var secretStates = function (list) {
      var has = function (name) { return (list || []).some(function (x) { return x.name === name; }); };
      $('g-oidc_client_secret-state').textContent = has('oidc_client_secret') ? 'A client secret is stored (the value is never shown again).' : 'No client secret stored (fine for a public client; most providers want one).';
      var tok = has('metrics_token');
      $('g-metrics_token-state').textContent = tokFrom ? 'The token for /metrics comes from ' + tokFrom + ' on the server: /metrics needs "Authorization: Bearer <token>"' + (tok ? ' (the token stored here is not used while that is set).' : '.') : tok ? 'A token is stored: /metrics needs "Authorization: Bearer <token>" (the value is never shown again).' : 'No token: /metrics is open to anyone who can reach this port.';
      $('g-metrics-clear').hidden = !tok;
    };
    secretStates(gdata.secrets);
    var removeSecret = function (button, title, message, name) {
      $(button).addEventListener('click', function () {
        ask(title, message, 'Remove', function () { return api('DELETE', 'settings/general/secrets/' + name).then(function (d) { clearErr(); secretStates(d.secrets); }, err); });
      });
    };
    removeSecret('g-oidc-secret-clear', 'Remove the client secret', 'Remove the stored client secret? OIDC sign-in then sends none.', 'oidc_client_secret');
    removeSecret('g-metrics-clear', 'Remove the metrics token', 'Remove the token? /metrics is then open again.', 'metrics_token');

    sectionForm($('signin-form'), function () {
      var out = {};
      ['session_idle_days', 'session_absolute_days'].forEach(function (k) { var v = $('g-' + k).value.trim(); out[k] = v ? Number(v) : null; });
      var npa = { enabled: $('g-pa_enabled').checked || null };
      PA.forEach(function (k) { npa[k] = opt('g-pa_' + k); });
      var noi = { enabled: $('g-oidc_enabled').checked || null, create_users: $('g-oidc_create_users').checked ? null : false };
      OI.forEach(function (k) { noi[k] = opt('g-oidc_' + k); });
      GROUPS.forEach(function (k) { npa[k] = lines('g-pa_' + k); noi[k] = lines('g-oidc_' + k); });
      out.proxy_signin = compact(npa); out.oidc = compact(noi);
      var secret = $('g-oidc_client_secret').value;
      return secret ? { settings: out, secrets: { oidc_client_secret: secret } } : { settings: out };
    }, function (d, body) { secretStates(d.secrets); redirectHint((body.settings.oidc || {}).redirect_url); });

    $('g-mcp').checked = !!g.mcp;
    sectionForm($('mcp-form'), function () { return { settings: { mcp: $('g-mcp').checked || null } }; });

    sectionForm($('metrics-form'), function () {
      var tok = $('g-metrics_token').value;
      return tok ? { settings: {}, secrets: { metrics_token: tok } } : null;
    }, function (d) { secretStates(d.secrets); });
  }
  var mf = $('mqtt-form');
  if (mf) {
    var m = attrJson(mf, 'doc') || {}, msec = attrJson(mf, 'secrets') || [];
    ['host', 'port', 'ca_file', 'username', 'discovery_prefix', 'instance'].forEach(function (k) { $('m-' + k).value = m[k] == null ? '' : m[k]; });
    $('m-tls').checked = !!m.tls;
    var pwStored = msec.filter(function (s) { return s.name === 'password'; })[0];
    $('m-password-state').textContent = pwStored ? (pwStored.needs_reentry ? 'stored, cannot be decrypted: enter it again' : 'stored (leave blank to keep it)') : (m.password_file || m.password_env ? 'read from a file or environment variable' : 'not set');
    lockAll(mf);
    function mqttForm() {
      var out = {};
      ['host', 'ca_file', 'username', 'discovery_prefix', 'instance'].forEach(function (k) { var v = $('m-' + k).value.trim(); if (v) out[k] = v; });
      var port = $('m-port').value.trim(); if (port) out.port = Number(port);
      if ($('m-tls').checked) out.tls = true;
      var sec = {}; if ($('m-password').value) sec.password = $('m-password').value;
      return { settings: out, secrets: sec };
    }
    $('mqtt-test').addEventListener('click', function () {
      var b = $('mqtt-test'), res = $('mqtt-test-result'); b.disabled = true; res.textContent = 'connecting...'; res.className = 'note';
      api('POST', 'settings/mqtt/test', mqttForm()).then(function (r) {
        res.textContent = visible((r.ok ? 'OK: ' : 'Failed: ') + r.message); res.className = r.ok ? 'note ok-text' : 'note warn-text'; b.disabled = false;
      }, function (e) { res.textContent = visible('Failed: ' + e.message); res.className = 'note warn-text'; b.disabled = false; });
    });
    mf.addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      api('PUT', 'settings/mqtt', mqttForm()).then(function () { note('save-result', 'MQTT saved: ttywall reconnects with the new settings.'); $('m-password').value = ''; refreshMqttState(6); }, err);
    });
    function refreshMqttState(tries) {  // the bridge picks the change up within a few seconds: show where it got to
      setTimeout(function () {
        api('GET', 'settings/mqtt/status').then(function (r) {
          $('mqtt-state').textContent = visible(r.state);
          if (!r.connected && tries > 1) refreshMqttState(tries - 1);
        }, function () {});
      }, 1500);
    }
    $('mqtt-clear-password').addEventListener('click', function () {
      ask('Delete the MQTT password', 'Delete the stored MQTT password?', 'Delete password', function () { return api('DELETE', 'settings/mqtt/secrets/password').then(reload, err); });
    });
    $('mqtt-disable').addEventListener('click', function () { ask('Remove MQTT settings', 'Remove the MQTT settings (and the stored password)?', 'Remove', function () { return api('DELETE', 'settings/mqtt').then(reload, err); }); });
  }
  var ip = $('import-preview');
  if (ip) {
    $('import-file').addEventListener('change', function () {
      var f = this.files[0]; if (!f) return; var r = new FileReader(); r.onload = function () { $('import-text').value = r.result; }; r.readAsText(f);
    });
    function runImport(dry) {
      clearErr();
      var out = $('import-result');
      api('POST', 'config/import', { yaml: $('import-text').value, dry_run: dry, replace: $('import-replace').checked }).then(function (d) {
        var lines = [(dry ? 'DRY RUN - nothing was changed.' : 'Imported.')];
        ['added', 'updated', 'removed'].forEach(function (k) { if (d[k].length) lines.push(k + ': ' + d[k].join(', ')); });
        if (d.skipped_managed_by_file.length) lines.push('left alone (managed by the configuration file): ' + d.skipped_managed_by_file.join(', '));
        if (d.ignored.length) lines.push('ignored (process settings, not stored): ' + d.ignored.join(', '));
        if (d.reenter_secrets.length) lines.push('secrets to enter again (Sources page): ' + d.reenter_secrets.join(', '));
        if (lines.length === 1 && !d.diff) lines.push('no differences');
        if (d.diff) lines.push('', d.diff);
        out.hidden = false; out.textContent = visibleLines(lines.join('\n'));
      }, err);
    }
    ip.addEventListener('click', function () { runImport(true); });
    $('import-apply').addEventListener('click', function () { M.confirm({ title: 'Import', message: 'Import this document now?', confirmText: 'Import' }).then(function (y) { if (y) runImport(false); }); });
  }

  // ================= settings: backup and restore =================
  var bl = $('backup-list');
  if (bl) {
    var bk = { min: 8 };
    var askPw = $('tab-backup').getAttribute('data-ask-password') !== '0';
    var pwOf = function (id) { var i = $(id); return i ? i.value : ''; };
    var pwClear = function (id) { var i = $(id); if (i) i.value = ''; };
    // an OIDC confirmation is used up by the action: show the button again (a check of a restore file keeps it)
    var reauthSpent = function (action) {
      var p = $('confirm-' + action); if (!p) return;
      var ok = p.querySelector('.reauth-ok'), go = p.querySelector('.reauth-go');
      if (ok) ok.hidden = true; if (go) go.hidden = false;
    };
    var fmtSize = function (n) { return n > 1048576 ? (n / 1048576).toFixed(1) + ' MiB' : Math.max(1, Math.round(n / 1024)) + ' KiB'; };
    var saveBlob = function (r, fallback) {
      if (!r.ok) return r.json().catch(function () { return {}; }).then(function (d) { throw new Error((d.error && d.error.message) || ('HTTP ' + r.status)); });
      var m = /filename="([^"]+)"/.exec(r.headers.get('Content-Disposition') || '');
      return r.blob().then(function (b) {
        var a = document.createElement('a'); a.href = URL.createObjectURL(b); a.download = m ? m[1] : fallback;
        document.body.appendChild(a); a.click(); a.remove(); setTimeout(function () { URL.revokeObjectURL(a.href); }, 5000);
      });
    };
    var download = function (body) {
      clearErr();
      if (askPw && !body.password) { err(new Error('Enter your password to download a backup.')); return; }
      fetch('api/v1/system/backups/download', { method: 'POST', credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf }, body: JSON.stringify(body) })
        .then(function (r) { return saveBlob(r, 'ttywall-backup.zip'); }).then(function () { reauthSpent('backup_download'); pwClear('backup-password'); $('backup-passphrase').value = ''; note('save-result', 'Backup downloaded.'); },
          function (e) { reauthSpent('backup_download'); err(e); });
    };
    var loadBackups = function () {
      return api('GET', 'system/backups').then(function (d) {
        bk.min = d.min_passphrase || 8;
        var tb = bl.tBodies[0]; tb.textContent = '';
        d.backups.forEach(function (b) {
          var dl = el('button', { type: 'button', text: 'Download', 'aria-label': 'Download ' + b.name });
          dl.addEventListener('click', function () { download({ name: b.name, password: pwOf('backup-password') }); });
          var rm = el('button', { type: 'button', text: 'Delete', 'aria-label': 'Delete ' + b.name });
          rm.addEventListener('click', function () { ask('Delete backup', 'Delete ' + b.name + '?', 'Delete backup', function () { return api('DELETE', 'system/backups/' + encodeURIComponent(b.name)).then(loadBackups, err); }); });
          tb.appendChild(el('tr', {}, [el('td', { text: b.name }), el('td', { text: b.kind }), el('td', { text: fmtSize(b.size) }),
            el('td', { text: new Date(b.mtime * 1000).toISOString().replace('T', ' ').slice(0, 16) }),
            el('td', { text: b.keys ? 'yes (wrapped)' : 'no' }), el('td', {}, [dl, ' ', rm])]));
        });
        if (!d.backups.length) tb.appendChild(el('tr', {}, [el('td', { colspan: 6, class: 'empty', text: 'no backups yet' })]));
        var w = $('backup-warning'); w.hidden = !d.warning; w.textContent = d.warning ? visible(d.warning) : '';
        var s = d.schedule; $('bs-enabled').checked = !!s.enabled; $('bs-time').value = s.time; $('bs-keep').value = s.keep;
      }, err);
    };
    loadBackups();
    $('backup-now').addEventListener('click', function () {
      clearErr(); var pp = $('backup-passphrase').value;
      api('POST', 'system/backups', pp ? { passphrase: pp } : {}).then(function () { note('save-result', 'Backup made.'); return loadBackups(); }, err);
    });
    $('backup-download').addEventListener('click', function () {
      var body = { password: pwOf('backup-password') }; var pp = $('backup-passphrase').value; if (pp) body.passphrase = pp;
      download(body);
    });
    $('backup-schedule').addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      api('PUT', 'system/backups/schedule', { enabled: $('bs-enabled').checked, time: $('bs-time').value.trim(), keep: Number($('bs-keep').value) })
        .then(function () { note('save-result', 'Backup schedule saved.'); return loadBackups(); }, err);
    });
    var waitForRestart = function (out) {
      // the server stops (about 1 s after the answer), swaps the files and is started again: then the sign-in page
      // (sessions ended), or for a Home Assistant user the Status page of the new process
      var before = null, tries = 0;
      var poll = function () {
        tries++;
        fetch('api/v1/system/info', { credentials: 'same-origin', cache: 'no-store' }).then(function (r) {
          if (r.status === 401) { window.location.href = 'login'; return null; }
          return r.ok ? r.json() : null;
        }).then(function (d) {
          if (d && before === null) before = d.started;
          else if (d && d.started !== before) { window.location.href = './'; return; }
          setTimeout(poll, 1500);
        }, function () { setTimeout(poll, 1500); });
        if (tries === 40) out.textContent += '\nttywall has not come back yet: if it does not restart by itself, start it again.';
      };
      poll();
    };
    var restore = function (dry) {
      clearErr(); $('restore-result').hidden = true; $('restore-result').textContent = '';
      var f = $('restore-file').files[0];
      if (!f) { err(new Error('Choose a backup file first.')); return; }
      var fd = new FormData();
      fd.append('password', pwOf('restore-password'));
      if ($('restore-passphrase').value) fd.append('passphrase', $('restore-passphrase').value);
      if (dry) fd.append('dry_run', '1');
      fd.append('file', f, f.name);
      return fetch('api/v1/system/restore', { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRF-Token': csrf }, body: fd })
        .then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) {
          if (!r.ok) throw new Error((d.error && d.error.message) || ('HTTP ' + r.status));
          var lines = [dry ? 'The file is intact. Nothing was changed.' : 'Restore staged: ttywall is restarting. Sign in again in a moment.',
            'made: ' + d.created + ' by ttywall ' + d.app_version + ' (schema ' + d.schema + ', ' + d.kind + ')',
            'includes keys: ' + (d.includes_keys.length ? d.includes_keys.join(', ') : 'no')];
          if (d.key_note) lines.push('note: ' + d.key_note);
          if (d.safety_backup) lines.push('your previous state was saved as ' + d.safety_backup);
          var out = $('restore-result'); out.hidden = false; out.textContent = visibleLines(lines.join('\n'));
          pwClear('restore-password'); $('restore-passphrase').value = '';
          if (!dry) { reauthSpent('restore'); waitForRestart(out); }
        }); }).catch(function (e) { if (!dry) reauthSpent('restore'); err(e); });
    };
    $('restore-check').addEventListener('click', function () { restore(true); });
    $('restore-go').addEventListener('click', function () {
      ask('Restore backup', 'Replace ALL settings, users, displays and secrets with this backup, and restart ttywall?', 'Restore and restart', function () { return restore(false); });
    });
  }

  // ================= history: preview and revert =================
  var revs = $('revisions');
  if (revs) revs.addEventListener('click', function (ev) {
    var b = ev.target.closest && ev.target.closest('button.rev'); if (!b) return;
    clearErr();
    var rev = b.closest('tr').dataset.rev, dry = b.dataset.act === 'preview';
    var go = function () { return api('POST', 'config/history/' + rev + '/revert', { dry_run: dry }).then(function (d) {
      if (!dry) { reload(); return; }
      var out = $('rev-result'); out.hidden = false;
      out.textContent = visibleLines('Restoring revision ' + rev + ' would change:\n' + ['added', 'updated', 'removed'].map(function (k) { return d[k].length ? k + ': ' + d[k].join(', ') : ''; }).filter(Boolean).join('\n') + (d.diff ? '\n\n' + d.diff : '\n(no differences)'));
    }, err); };
    if (dry) go(); else ask('Restore revision', 'Restore revision ' + rev + '?', 'Restore', go);
  });


  // ================= dashboards and the page editor (M11) =================
  // #11: header clock overrides (clock/date/seconds/spinner); empty = inherit
  var HDR_KEYS = ['clock', 'date', 'seconds', 'spinner'];
  function hdrFill(pre, h) {
    h = h || {};
    HDR_KEYS.forEach(function (k) {
      var v = h[k]; $(pre + '-hdr-' + k).value = v === undefined ? '' : (typeof v === 'boolean' ? (v ? 'on' : 'off') : v);
    });
  }
  function hdrGet(pre) {
    var o = {};
    HDR_KEYS.forEach(function (k) {
      var v = $(pre + '-hdr-' + k).value; if (!v) return;
      o[k] = k === 'clock' ? v : v === 'on';
    });
    return o;
  }
  if (page === 'pages' && layout) {
    var ro = layout.readonly;
    var dashDoc = null, dashLocked = false, dashPages = [];  // [{name, rotates, dwell}]
    function themeOpts(withEmpty) {
      var o = layout.themes.map(function (t) { return { value: t.id, label: t.id + (t.builtin ? '' : ' (custom)') }; });
      return withEmpty ? [{ value: '', label: '(server default)' }].concat(o) : o;
    }
    // issue #10: the read-only browser view, in a new tab
    function openLink(kind, name) {
      var a = el('a', { href: 'view?' + kind + '=' + encodeURIComponent(name), target: '_blank', rel: 'noopener', 'class': 'button', text: 'Open' });
      a.setAttribute('aria-label', 'Open ' + name + ' in a new tab');
      return a;
    }
    // phones: the lists show as cards (as on the Displays tab), cells labelled with their column; tab counts follow
    function asCards(table, list, tab) {
      var heads = [].map.call(table.querySelectorAll('thead th'), function (th) { return th.textContent; });
      [].forEach.call(table.querySelectorAll('tbody tr'), function (row, i) {
        var cells = row.children;
        if (!list[i] || cells.length < 2) { row.classList.add('none'); return; }
        row.dataset.id = list[i].id;
        [].forEach.call(cells, function (td, j) { td.setAttribute('data-label', heads[j] || ''); });
        cells[0].classList.add('who-cell'); cells[cells.length - 1].classList.add('acts-cell');
        var acts = cells[cells.length - 1].firstChild; if (acts) acts.classList.add('row-acts');
      });
      menuCount(tab, list.length);
    }
    function renderDashList() {
      var tb = $('dashboards').querySelector('tbody'); tb.textContent = '';
      layout.dashboards.forEach(function (o) {
        var d = o.doc;
        tb.appendChild(mark(tr([o.id + lockNote(o), (d.pages || []).join(', '), d.every ? d.every + ' s' : 'no rotation',
          d.hold_on_problem === false ? 'no' : 'yes', d.theme || '-',
          el('span', {}, [openLink('dashboard', o.id), btn(o.locked || ro ? 'View' : 'Edit', function () { editDash(o); }, 'act')].concat(o.locked || ro ? [] : [btn('Rename', function () { renameObj('dashboards', o.id, 'dashboard'); }, 'act'), btn('Delete', function () { delObj('dashboards', o); }, 'act')]))]),
          o, { pages: (d.pages || []).length, every: d.every || 0, hold: d.hold_on_problem === false ? 'no' : 'yes', theme: d.theme || '' }));
      });
      if (!layout.dashboards.length) tb.appendChild(el('tr', {}, [el('td', { colspan: 6, 'class': 'empty', text: 'no dashboards yet: displays then show their own pages' })]));
      asCards($('dashboards'), layout.dashboards, 'dashboards');
      sortList('dashboards', $('dashboards'), { tab: 'dashboards', num: { pages: 1, every: 1 }, filter: true, visible: rowText });
    }
    function delObj(kind, o) {
      ask('Delete ' + o.id, 'Delete ' + o.id + '?', 'Delete', function () { return api('DELETE', kind + '/' + encodeURIComponent(o.id)).then(reload, err); });
    }
    var dashKeys = null;
    // #11: the KPI strip. A row keeps the stored cell (``o``) so keys the form does not show (digits, format, trend) stay.
    var KPI_MAX = 8, kpiRows = [], kpiData = {}, kpiSources = [], kpiTimer = null, kpiTick = null, kpiSeq = 0;
    function kpiRow(o) {
      o = o || {}; var th = o.thresholds || {};
      return { o: o, source: o.source || '', kind: o.item != null && o.fact == null ? 'item' : 'fact',
        key: (o.fact != null ? o.fact : o.item) || '', label: o.label || '', unit: o.unit || '',
        warn: th.warn == null ? '' : String(th.warn), crit: th.crit == null ? '' : String(th.crit), direction: th.direction || 'above' };
    }
    function kpiDoc(r, i) {
      if (!r.source || !r.key) throw new Error('KPI cell ' + (i + 1) + ': choose a source and a ' + r.kind);
      var d = Object.assign({}, r.o), th = {};
      ['fact', 'item', 'label', 'unit', 'thresholds'].forEach(function (k) { delete d[k]; });
      d.source = r.source; d[r.kind] = r.key;
      if (r.label.trim()) d.label = r.label.trim();
      if (r.unit.trim()) d.unit = r.unit.trim();
      ['warn', 'crit'].forEach(function (k) {
        if (!r[k].trim()) return;
        if (!isFinite(Number(r[k]))) throw new Error('KPI cell ' + (i + 1) + ': the ' + k + ' threshold is not a number');
        th[k] = Number(r[k]);
      });
      if (Object.keys(th).length) {
        if (r.direction === 'below' || (r.o.thresholds || {}).direction) th.direction = r.direction;
        d.thresholds = th;
      }
      return d;
    }
    function kpiLoad(sid) {   // what the source publishes now, for the key suggestions (once per editor)
      if (!sid || kpiData[sid]) return;
      kpiData[sid] = { fact: [], item: [] };
      api('GET', 'plugins/' + encodeURIComponent(sid) + '/data').then(function (d) {
        kpiData[sid] = {
          fact: (d.facts || []).filter(function (f) { return !/^[\[{]/.test(f.value); }).map(function (f) { return [f.key, f.value]; }),
          item: (d.items || []).map(function (x) { return [x.key, x.title + (x.detail ? ': ' + x.detail : '')]; }) };
        kpiSuggest();
      }, function () { delete kpiData[sid]; });
    }
    function kpiSuggest() {
      kpiRows.forEach(function (r, i) {
        var dl = $('dash-kpi-keys-' + i); if (!dl) return;
        dl.textContent = '';
        ((kpiData[r.source] || {})[r.kind] || []).forEach(function (p) { dl.appendChild(el('option', { value: p[0], label: p[1] })); });
      });
    }
    function kpiRender() {
      var host = $('dash-kpi-cells'); host.textContent = '';
      kpiRows.forEach(function (r, i) {
        var n = 'KPI cell ' + (i + 1);
        function field(prop, label, node) {
          node.value = r[prop]; node.dataset.kpi = prop; node.setAttribute('aria-label', n + ' ' + label);
          node.addEventListener(node.tagName === 'SELECT' ? 'change' : 'input', function () {
            r[prop] = node.value;
            if (prop === 'source' || prop === 'kind') { kpiLoad(r.source); kpiSuggest(); }
            kpiChanged();
          });
          return el('label', {}, [label, node]);
        }
        function select(prop, label, opts) {
          var s = el('select', {}); fillSelect(s, opts, r[prop]); return field(prop, label, s);
        }
        function input(prop, label, attrs) { return field(prop, label, el('input', Object.assign({ type: 'text', autocomplete: 'off' }, attrs || {}))); }
        var names = kpiSources.slice(); if (r.source && names.indexOf(r.source) < 0) names.push(r.source);
        var up = btn('Up', function () { kpiRows.splice(i - 1, 0, kpiRows.splice(i, 1)[0]); kpiRender(); kpiChanged(); });
        var down = btn('Down', function () { kpiRows.splice(i + 1, 0, kpiRows.splice(i, 1)[0]); kpiRender(); kpiChanged(); });
        var rm = btn('Remove', function () { kpiRows.splice(i, 1); kpiRender(); kpiChanged(); });
        up.disabled = !i; down.disabled = i === kpiRows.length - 1;
        [[up, 'move ' + n + ' up'], [down, 'move ' + n + ' down'], [rm, 'remove ' + n]].forEach(function (b) { b[0].setAttribute('aria-label', b[1]); });
        host.appendChild(el('div', { 'class': 'kpi-cell', role: 'group', 'aria-label': n }, [
          select('source', 'Source', [{ value: '', label: '(choose)' }].concat(names.map(function (s) { return { value: s, label: s }; }))),
          select('kind', 'Read', [{ value: 'fact', label: 'fact' }, { value: 'item', label: 'item' }]),
          input('key', 'Fact or item', { list: 'dash-kpi-keys-' + i }), el('datalist', { id: 'dash-kpi-keys-' + i }),
          input('label', 'Label', { maxlength: 24 }), input('unit', 'Unit', { maxlength: 8 }),
          input('warn', 'Warn at', { inputmode: 'decimal' }), input('crit', 'Critical at', { inputmode: 'decimal' }),
          select('direction', 'Alarm when', [{ value: 'above', label: 'at or above' }, { value: 'below', label: 'at or below' }]),
          el('p', { 'class': 'kpi-acts' }, [up, down, rm])]));
        kpiLoad(r.source);
      });
      kpiSuggest();
      $('dash-kpi-add').disabled = dashLocked || kpiRows.length >= KPI_MAX;
      if (dashLocked) lockAll($('dash-form'));
    }
    function kpiChanged() { if (kpiTimer) clearTimeout(kpiTimer); kpiTimer = setTimeout(kpiPreview, 300); }
    function kpiPreview() {
      var cells = [], open = 0, box = $('dash-kpi-preview').parentNode, info = $('dash-kpi-info'), seq = ++kpiSeq;
      kpiRows.forEach(function (r, i) { try { cells.push(kpiDoc(r, i)); } catch (e) { open++; } });
      var note = open ? open + ' cell' + (open === 1 ? ' is' : 's are') + ' not complete yet. ' : '';
      if (!cells.length) { box.hidden = true; info.textContent = note || 'No cells: no strip.'; return; }
      var cols = Number($('dash-kpi-cols').value), fit = Math.max(1, Math.floor(cols / 10));
      api('POST', 'pages/preview', { page: { grid: { cols: 1, rows: 1 }, boxes: [] }, kpi: cells, cols: cols, rows: 10,
        theme: $('dash-theme').value || null }).then(function (d) {
        if (seq !== kpiSeq) return;
        var pre = $('dash-kpi-preview'); box.hidden = false; drawRuns(pre, [d.lines[1]], d.palette);
        pre.style.fontSize = Math.min(14, Math.max(6, (box.clientWidth - 16) / (cols * 0.61))) + 'px';  // the row fills the width
        info.textContent = note + (cells.length > fit ? 'At ' + cols + ' columns the first ' + fit + ' of ' + cells.length + ' cells are shown.' : '');
      }, function (e) { if (seq === kpiSeq) { box.hidden = true; info.textContent = visible(e.message); } });
    }
    function kpiStop() { if (kpiTimer) clearTimeout(kpiTimer); if (kpiTick) clearInterval(kpiTick); kpiTimer = kpiTick = null; kpiSeq++; }
    function kpiOpen(cells) {
      kpiStop(); kpiData = {}; kpiSources = (layout.sources || []).slice();
      kpiRows = (cells || []).map(kpiRow);
      $('dash-kpi-cols').value = '80';  // all eight cells fit at 80
      kpiRender(); $('dash-kpi-preview').textContent = ''; $('dash-kpi-preview').parentNode.hidden = true;
      api('GET', 'facts').then(function (d) {   // the built-in sources too
        var more = (d.sources || []).map(function (s) { return s.source; }).filter(function (s) { return kpiSources.indexOf(s) < 0; });
        kpiSources = kpiSources.concat(more);
        // added to the open lists: drawing the rows again would take the focus from the field being typed in
        $('dash-kpi-cells').querySelectorAll('[data-kpi=source]').forEach(function (s) {
          var have = Array.prototype.map.call(s.options, function (o) { return o.value; });
          more.forEach(function (n) { if (have.indexOf(n) < 0) s.appendChild(el('option', { value: n, text: n })); });
        });
      }, function () {});
      kpiPreview();
      kpiTick = setInterval(function () { if (kpiRows.length && !document.hidden) kpiPreview(); }, 5000);  // the values are live
    }
    $('dash-kpi-add').addEventListener('click', function () {
      if (kpiRows.length >= KPI_MAX) return;
      kpiRows.push(kpiRow(null)); kpiRender(); kpiChanged();
      var f = $('dash-kpi-cells').lastChild; if (f) f.querySelector('select').focus();
    });
    $('dash-kpi-cols').addEventListener('change', kpiPreview);
    $('dash-theme').addEventListener('change', function () { kpiChanged(); });
    function renderDashPages() {
      var tb = $('dash-pages').querySelector('tbody'); tb.textContent = '';
      dashPages.forEach(function (p, i) {
        var rot = el('input', { type: 'checkbox', 'aria-label': 'rotates: ' + p.name }); rot.checked = p.rotates;
        rot.addEventListener('change', function () { p.rotates = rot.checked; });
        var dw = el('input', { type: 'number', min: 0, step: 1, 'aria-label': 'dwell seconds: ' + p.name }); dw.value = p.dwell == null ? '' : p.dwell;
        dw.addEventListener('input', function () { p.dwell = dw.value === '' ? null : Number(dw.value); });
        tb.appendChild(tr([p.name, rot, dw, el('span', {}, [
          btn('Up', function () { if (i) { dashPages.splice(i - 1, 0, dashPages.splice(i, 1)[0]); renderDashPages(); } }),
          btn('Down', function () { if (i < dashPages.length - 1) { dashPages.splice(i + 1, 0, dashPages.splice(i, 1)[0]); renderDashPages(); } }),
          btn('Remove', function () { dashPages.splice(i, 1); renderDashPages(); })])]));
      });
      if (dashKeys) dashKeys.refresh();
    }
    function editDash(o) {
      var d = o ? o.doc : {}; dashLocked = !!(o && o.locked) || ro;
      $('dash-title').textContent = visible(o ? 'Dashboard ' + o.id + lockNote(o) : 'New dashboard');
      $('dash-id').value = o ? o.id : ''; $('dash-id').disabled = !!o || dashLocked;
      $('dash-title-in').value = d.title || ''; $('dash-every').value = d.every == null ? 0 : d.every;
      fillSelect($('dash-theme'), themeOpts(true), d.theme || '');
      $('dash-hold').checked = d.hold_on_problem !== false; keepSaver($('dash-ss'), d.screensaver || '');
      var rp = d.rotate_pages || null;
      dashPages = (d.pages || []).map(function (n) { return { name: n, rotates: !rp || rp.indexOf(n) >= 0, dwell: (d.dwell || {})[n] == null ? null : d.dwell[n] }; });
      fillSelect($('dash-addpage'), layout.page_names, layout.page_names[0] || '');
      renderDashPages();
      $('dash-goto').value = d.goto_key || ''; dashGotoWarn();
      hdrFill('dash', d.header);
      dashKeys = KeyTable($('dash-keys'), d.keys, { pages: function () { return dashPages.map(function (p) { return p.name; }); },
        dashboards: layout.dashboards.map(function (x) { return x.id; }) });
      $('dash-form').dataset.locked = dashLocked ? 'yes' : 'no';
      kpiOpen(d.kpi); lockAll($('dash-form'));
      M.openBox($('dash-box'), { onClose: kpiStop });
    }
    function dashGotoWarn() {
      var n = dashGotoClash($('dash-goto').value.trim(), $('dash-id').value.trim());
      $('dash-goto-warn').textContent = visible(n.length ? clashText(normKey($('dash-goto').value.trim()), n) : '');
    }
    $('dash-goto').addEventListener('input', dashGotoWarn);
    $('dash-id').addEventListener('input', dashGotoWarn);
    function toSeconds(v) { return v === '' || v == null ? 0 : Number(v); }
    $('dash-new').addEventListener('click', function () { editDash(null); });
    $('dash-cancel').addEventListener('click', function () { M.close($('dash-box')); });
    $('dash-addbtn').addEventListener('click', function () {
      var n = $('dash-addpage').value; if (n) { dashPages.push({ name: n, rotates: true, dwell: null }); renderDashPages(); }
    });
    $('dash-form').addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      var id = $('dash-id').value.trim(); if (!id) return err(new Error('give the dashboard a name'));
      var doc = { pages: dashPages.map(function (p) { return p.name; }), every: toSeconds($('dash-every').value), hold_on_problem: $('dash-hold').checked };
      try { var keys = dashKeys && dashKeys.get(); if (keys) doc.keys = keys; } catch (e) { return err(e); }
      if ($('dash-goto').value.trim()) doc.goto_key = $('dash-goto').value.trim();
      var hd = hdrGet('dash'); if (Object.keys(hd).length) doc.header = hd;
      try { if (kpiRows.length) doc.kpi = kpiRows.map(kpiDoc); } catch (e) { return err(e); }
      if ($('dash-title-in').value.trim()) doc.title = $('dash-title-in').value.trim();
      if ($('dash-theme').value) doc.theme = $('dash-theme').value;
      if ($('dash-ss').value) doc.screensaver = $('dash-ss').value;
      var rot = dashPages.filter(function (p) { return p.rotates; }).map(function (p) { return p.name; });
      if (rot.length && rot.length < dashPages.length) doc.rotate_pages = rot;
      var dw = {}; dashPages.forEach(function (p) { if (p.dwell != null) dw[p.name] = p.dwell; });
      if (Object.keys(dw).length) doc.dwell = dw;
      api('PUT', 'dashboards/' + encodeURIComponent(id), doc).then(reload, err);
    });

    // ---- pages ----
    var pageLocked = false, pageTimer = null;
    function renamePage(o) {
      M.prompt({ title: 'Rename page', label: 'New name (dashboards, displays and schedules that use it follow)', value: o.id, confirmText: 'Rename', maxlength: 40 }).then(function (n) {
        n = (n || '').trim(); if (!n || n === o.id) return;
        api('POST', 'pages/' + encodeURIComponent(o.id) + '/rename', { to: n }).then(reload, err);
      });
    }
    // issue #220: what uses a page (server-computed ``used_by``: dashboards, displays, custom keys, schedules), as chips
    // that lead to the object's list; a muted "Not used" badge when nothing refers to the page
    // each chip opens the object itself: the dashboard's editor, the display's settings (at Content, or Keyboard for a
    // custom key), the schedule's editor (issue #299)
    function usedHref(r) {
      var id = encodeURIComponent(r.id);
      if (r.kind === 'schedule') return 'schedules#schedule=' + id;
      if (r.kind === 'webhook') return 'settings#webhooks';
      if (r.kind === 'display') return 'displays#display=' + id + '&section=content';
      if (r.kind === 'key' && / on display /.test(r.detail)) return 'displays#display=' + id + '&section=keyboard';
      return '#dashboards&edit=' + id;   // a dashboard, or a custom key on one
    }
    function usedCount(o) { return (o.used_by || []).length; }
    function usedBy(o) {
      var u = o.used_by || [];
      if (!u.length) return el('span', { 'class': 'badge off unused', title: 'No dashboard, display, custom key or schedule uses this page', text: 'Not used' });
      return el('span', { 'class': 'used-by' }, u.map(function (r) {
        var a = el('a', { 'class': 'badge used used-' + r.kind, href: usedHref(r), title: 'Open ' + r.detail, text: r.detail });
        // a chip in the page editor that leaves the page asks first when the form has unsaved changes
        a.addEventListener('click', function (ev) {
          if (a.getAttribute('href').charAt(0) === '#' || !a.closest('.modal') || ev.button !== 0 || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.altKey) return;
          ev.preventDefault();
          M.close($('page-box')).then(function (closed) { if (closed) location.href = a.href; });
        });
        return a;
      }));
    }
    var hashAtLoad = location.hash || '';   // the list sort rewrites the hash while the lists render: read the link first
    function hashEdit(h) {   // #dashboards&edit=<id>: open that dashboard's editor
      h = typeof h === 'string' ? h : (location.hash || '');
      if (h.replace(/^#/, '').split('&')[0] !== 'dashboards') return;
      var m = /&edit=([^&]+)/.exec(h); if (!m) return;
      var id; try { id = decodeURIComponent(m[1]); } catch (e) { return; }
      var o = layout.dashboards.filter(function (x) { return x.id === id; })[0];
      history.replaceState(null, '', location.pathname + location.search + '#dashboards');
      if (o && !M.isOpen()) editDash(o);
    }
    window.addEventListener('hashchange', hashEdit);
    var pageChipsOn = false;
    function delPage(o) {  // #220: a page still in use says where before it goes (the server refuses what would break the config)
      var u = o.used_by || [];
      if (!u.length) { delObj('pages', o); return; }
      ask('Delete ' + o.id, o.id + ' is still used by: ' + u.map(function (r) { return r.detail; }).join(', ') + '. Delete it anyway?', 'Delete',
        function () { return api('DELETE', 'pages/' + encodeURIComponent(o.id)).then(reload, err); });
    }
    var pagePick = {};   // #336: the unused pages ticked for the bulk delete (by id; survives a re-render)
    function pickRows(all) {   // the unused ui rows in view; the ticked ones unless all
      return Array.prototype.filter.call(document.querySelectorAll('#pages tbody tr[data-id]'), function (tr) {
        return !tr.hidden && tr.dataset.used === '0' && tr.dataset.origin === 'ui' && (all || pagePick[tr.dataset.id]);
      }).map(function (tr) { return tr.dataset.id; });
    }
    function delUnused() {   // #299, #336: the ticked unused pages, as one change (the server checks each again)
      var rows = pickRows(false);
      if (!rows.length) return;
      ask('Delete ' + rows.length + ' unused page' + (rows.length === 1 ? '' : 's'),
        'Delete ' + rows.join(', ') + '? It is one change in Settings > History: reverting it brings them all back.', 'Delete ' + rows.length,
        function () {
          return api('POST', 'pages/delete', { ids: rows }).then(function (r) {
            pagePick = {};
            var sk = Object.keys(r.skipped || {});
            if (!sk.length) return reload();
            return M.confirm({ title: 'Some pages were kept', message: r.deleted.length + ' deleted. Kept: ' + sk.map(function (k) { return k + ' (' + r.skipped[k] + ')'; }).join('; '), confirmText: 'OK' }).then(reload);
          }, err);
        });
    }
    function pageNameCell(o) {   // the name, with a tick box on an unused ui page (shown in the "Not used" view only)
      var name = o.id + lockNote(o);
      if (o.locked || ro || (o.used_by || []).length) return name;
      var cb = el('input', { type: 'checkbox', 'class': 'page-pick', 'aria-label': 'pick ' + o.id + ' for deletion', hidden: 'hidden' });
      cb.checked = !!pagePick[o.id];
      cb.addEventListener('change', function () { if (cb.checked) pagePick[o.id] = true; else delete pagePick[o.id]; listSorts.pages.apply(); });
      return el('span', { 'class': 'page-pickname' }, [cb, document.createTextNode(name)]);
    }
    function renderPageList() {
      var tb = $('pages').querySelector('tbody'); tb.textContent = '';
      layout.pages.forEach(function (o) {
        var g = o.doc.grid || {};
        tb.appendChild(mark(tr([pageNameCell(o), o.doc.title || '-', (g.cols || 12) + ' x ' + (g.rows || 12), (o.doc.boxes || []).length, usedBy(o), o.locked ? 'file' : 'ui',
          el('span', {}, [openLink('page', o.id), btn(o.locked || ro ? 'View' : 'Edit', function () { editPage(o); }, 'act')].concat(o.locked || ro ? [] : [btn('Rename', function () { renamePage(o); }, 'act'), btn('Delete', function () { delPage(o); }, 'act')]))]),
          o, { title: o.doc.title || '', grid: (g.cols || 12) * (g.rows || 12), boxes: (o.doc.boxes || []).length, used: usedCount(o), origin: o.locked ? 'file' : 'ui',
            usedtext: (o.used_by || []).map(function (r) { return r.detail; }).join(' ') || 'not used' }));
      });
      if (!layout.pages.length) tb.appendChild(el('tr', {}, [el('td', { colspan: 7, 'class': 'empty', text: 'no pages yet' })]));
      asCards($('pages'), layout.pages, 'pages');
      sortList('pages', $('pages'), { tab: 'pages', first: true, num: { grid: 1, boxes: 1, used: 1 }, filter: true, params: { show: { def: 'all', values: ['all', 'unused'] } },
        visible: function (tr, view, q) {
          return (view.show !== 'unused' || tr.dataset.used === '0') &&
            (!q || ['id', 'title', 'origin', 'usedtext'].some(function (k) { return (tr.dataset[k] || '').toLowerCase().indexOf(q) >= 0; }));
        },
        onApply: function (rows, n, q, view) {
          var cnt = { all: rows.length, unused: rows.filter(function (tr) { return tr.dataset.used === '0'; }).length };
          var del = $('page-delunused'), pk = $('page-pickall');
          var inView = rows.filter(function (tr) { return !tr.hidden && tr.dataset.used === '0' && tr.dataset.origin === 'ui'; });
          var shown = !ro && view.show === 'unused' && inView.length > 0;
          Array.prototype.forEach.call(document.querySelectorAll('#pages input.page-pick'), function (cb) { cb.hidden = !shown; });
          var n2 = pickRows(false).length;
          if (del) {
            del.hidden = !shown;
            del.disabled = !n2;
            del.textContent = n2 ? 'Delete ' + n2 + ' picked page' + (n2 === 1 ? '' : 's') + '...' : 'Delete picked pages...';
          }
          if (pk) {
            pk.hidden = !shown;
            pk.textContent = n2 === inView.length ? 'Pick none' : 'Pick all ' + inView.length;
          }
          Array.prototype.forEach.call(document.querySelectorAll('#page-chips [data-chip]'), function (b) {
            b.setAttribute('aria-pressed', b.dataset.chip === view.show ? 'true' : 'false');
            b.querySelector('[data-chipn]').textContent = '(' + cnt[b.dataset.chip] + ')';
          });
        } });
      if (!pageChipsOn) {
        pageChipsOn = true;
        if ($('page-delunused')) $('page-delunused').addEventListener('click', delUnused);
        if ($('page-pickall')) $('page-pickall').addEventListener('click', function () {
          var all = pickRows(true), on = pickRows(false).length !== all.length;
          all.forEach(function (id) { if (on) pagePick[id] = true; else delete pagePick[id]; });
          Array.prototype.forEach.call(document.querySelectorAll('#pages input.page-pick'), function (cb) { cb.checked = !!pagePick[cb.closest('tr').dataset.id]; });
          listSorts.pages.apply();
        });
        Array.prototype.forEach.call(document.querySelectorAll('#page-chips [data-chip]'), function (b) {
          b.addEventListener('click', function () { var h = listSorts.pages; h.view.show = b.dataset.chip; h.apply(); });
        });
      }
    }
    // ---- the page editor (issue #15): a model of boxes, the server-rendered preview with a grid overlay on it ----
    var pbox = [], psel = -1, pundo = [], pvCols = 240, pvRows = 67, pdrag = null, predo = [], pstatusT = null;
    var REF_COLS = 160, REF_ROWS = 43;  // the same reference as core/pagelayout.py
    // widgets in alphabetical order (case ignored), the way people look for them
    function widgetNames() { return layout.widgets.map(function (w) { return w.widget; }).sort(function (a, b) { return a.localeCompare(b, undefined, { sensitivity: 'base' }); }); }
    function widgetOptions(extra) {
      var known = widgetNames(); if (extra && known.indexOf(extra) < 0) known.push(extra); return known;
    }
    function minCells(widget, gc, gr) {
      var w = layout.widgets.filter(function (x) { return x.widget === widget; })[0], m = (w && w.min) || [24, 6];
      // characters of the widget -> cells of the grid, for the preview size the page is edited for (as the server does)
      return [Math.min(gc, Math.max(1, Math.ceil(m[0] * gc / pvCols))), Math.min(gr, Math.max(1, Math.ceil(m[1] * gr / Math.max(1, pvRows - 2))))];
    }
    function gridNow() {
      var c = parseInt($('page-cols').value, 10), r = parseInt($('page-rows').value, 10);
      return { c: c >= 1 ? Math.min(c, 60) : 12, r: r >= 1 ? Math.min(r, 60) : 12 };
    }
    function overlaps(a, b) { return a[0] < b[0] + b[2] && b[0] < a[0] + a[2] && a[1] < b[1] + b[3] && b[1] < a[1] + a[3]; }
    function inGrid(a, g) { return a[2] >= 1 && a[3] >= 1 && a[0] >= 0 && a[1] >= 0 && a[0] + a[2] <= g.c && a[1] + a[3] <= g.r; }
    function badBoxes() {
      var g = gridNow(), bad = {};
      pbox.forEach(function (b, i) {
        if (!inGrid(b.at, g)) bad[i] = true;
        pbox.forEach(function (o, j) { if (j !== i && overlaps(b.at, o.at)) bad[i] = true; });
      });
      return bad;
    }
    // ---- push and gravity: web/static/pagelayout.js, the same rules as core/pagelayout.py; the server decides at the end ----
    function floatOn() { return $('pe-float').checked; }
    (function () {
      var k = 'ttywall.pe.float', f = $('pe-float');
      try { f.checked = localStorage.getItem(k) === '1'; } catch (e) { /* storage off: stays unticked */ }
      f.addEventListener('change', function () { try { localStorage.setItem(k, f.checked ? '1' : '0'); } catch (e) { /* ignore */ } });
    })();
    function minsNow() { var g = gridNow(); return pbox.map(function (b) { return minCells(b.widget, g.c, g.r); }); }
    // box i to ``a`` with the boxes of ``base`` (a list of at) moved out of the way; null when it cannot be done
    function solveAt(base, i, a, edge) {
      var g = gridNow();
      return PageLayout.solve(base, minsNow(), i, a, g.c, g.r, { edge: edge || '', gravity: floatOn() });
    }
    var sameAt = function (p, q) { return p.join(',') === q.join(','); };
    function allAt() { return pbox.map(function (b) { return b.at.slice(); }); }
    function setAll(ats, live) {
      ats.forEach(function (a, k) {
        pbox[k].at = a.slice();
        var row = $('page-boxes').querySelectorAll('tbody tr.box')[k];
        if (row) { var n = row.querySelectorAll('input[type=number]'); a.forEach(function (v, c) { n[c].value = v; }); }
      });
      syncOverlay(); if (!live) schedulePreview(); infoLine();
    }
    // the server's answer for the same move wins when it differs (the browser's copy is only for the live view)
    function confirmMove(base, i, a, edge) {
      var doc; try { doc = collectPage(); } catch (e) { return; }
      doc.boxes.forEach(function (bx, k) { bx.at = base[k].slice(); });
      var body = curSize(); body.op = 'move'; body.page = doc; body.index = i; body.at = a; body.gravity = floatOn();
      if (edge) body.edge = edge;
      var mine = allAt().join('|'), seq = ++moveSeq, ul = pundo.length;
      api('POST', 'pages/layout', body).then(function (d) {
        if (seq !== moveSeq || allAt().join('|') !== mine) return;  // edited meanwhile
        if (d.at.join('|') !== mine) setAll(d.at);
        if (pageTimer) clearTimeout(pageTimer);
        preview();  // the one refresh after a drop
      }, function (e) {  // the server refused: back to where the boxes were, unless edited meanwhile
        if (seq !== moveSeq) return;
        if (allAt().join('|') === mine) { setAll(base); if (pundo.length === ul) { pundo.pop(); undoButtons(); } }
        say(e.message);
      });
    }
    var moveSeq = 0;
    function say(text) {
      var s = $('pe-status'); s.textContent = visible(text);
      if (pstatusT) clearTimeout(pstatusT);
      pstatusT = setTimeout(function () { s.textContent = ''; }, 6000);
    }
    function boxName(i) { return (i + 1) + ' ' + pbox[i].widget + (pbox[i].title ? ' "' + pbox[i].title + '"' : '') + (missingSource(pbox[i]) ? ' (source deleted)' : ''); }
    // issue #140: a box whose source no longer exists (deleted with force, or by a file); '' when it is fine
    function missingSource(b) {
      var have = layout.sources || [], names = [];
      if (b.widget === 'value') {
        var o; try { o = b.opt ? JSON.parse(b.opt) : {}; } catch (e) { o = {}; }
        var specs = o && Array.isArray(o.values) ? o.values : [o || {}];
        specs.forEach(function (v) { var s = (v && v.source) || (o && o.source) || ''; if (s) names.push(String(s)); });
      } else if (b.widget.indexOf('.') > 0) names.push(b.widget.split('.')[0]);
      for (var i = 0; i < names.length; i++) if (have.indexOf(names[i]) < 0) return names[i];
      return '';
    }
    // #217: box option collapse (off|auto) lives in the options JSON; it applies to problems and source widgets only
    function collapseApplies(w) { return !!w && ['value', 'note', 'template', 'messages', 'qr', 'backups', 'wind', 'trend', 'suntimes', 'forecast', 'history', 'wind_compass', 'thermometer', 'wind_sock', 'barometer', 'humidity', 'rain_gauge', 'uv_meter', 'anemometer', 'wind_rose', 'wind_trace', 'lightning', 'sun_arc', 'forecast_strip', 'light_gauge', 'sky_strip', 'precip', 'today', 'comfort', 'air_quality'].indexOf(w) < 0; }
    function optObject(b) { try { var o = b.opt && String(b.opt).trim() ? JSON.parse(b.opt) : {}; return o && typeof o === 'object' && !Array.isArray(o) ? o : null; } catch (e) { return null; } }
    function syncCollapse() {
      var b = psel >= 0 ? pbox[psel] : null, o = b ? optObject(b) : null, sel = $('pe-collapse');
      var ok = !!b && collapseApplies(b.widget);
      $('pe-collapse-l').classList.toggle('pe-invis', !ok);  // keeps its room: showing it must not re-wrap the tools and resize the preview (#242)
      sel.value = o && String(o.collapse).toLowerCase() === 'auto' ? 'auto' : 'off';
      sel.disabled = !ok || o === null || pageLocked;
      sel.title = ok && o === null ? 'the box options are not a JSON object: fix them in the Advanced table first' : '';
    }
    // #201: the note widget's options as a form; writes into the options JSON and keeps the other keys
    var NOTE_F = [['pe-note-text', 'text', 's'], ['pe-note-align', 'align', 's'], ['pe-note-valign', 'valign', 's'], ['pe-note-colour', 'colour', 's'], ['pe-note-bold', 'bold', 'b'], ['pe-note-big', 'big', 'b']];
    function syncNote() {
      var b = psel >= 0 ? pbox[psel] : null, o = b && b.widget === 'note' ? optObject(b) : null, ok = !!b && b.widget === 'note';
      $('pe-note').hidden = !ok; if (!ok) return;
      NOTE_F.forEach(function (f) {
        var n = $(f[0]), v = o ? o[f[1]] : undefined;
        // an explicit default (align left, valign top) shows as the empty choice that stands for it
        if (f[2] === 'b') n.checked = v === true; else n.value = v === undefined || v === null || (f[1] === 'align' && v === 'left') || (f[1] === 'valign' && v === 'top') || (f[1] === 'border' && v === 'quiet') ? '' : String(v);
        n.disabled = o === null || pageLocked;
      });
      $('pe-note').title = o === null ? 'the box options are not a JSON object: fix them in the Advanced table first' : '';
    }
    // the write-only Wi-Fi password of a qr box (#228): stored encrypted under the page, the box only names it
    var pageStored = false;
    function syncQr() {
      var b = psel >= 0 ? pbox[psel] : null, o = b && b.widget === 'qr' ? optObject(b) : null;
      $('pe-qrscale').hidden = !b || b.widget !== 'qr';
      if (b && b.widget === 'qr') { $('pe-qr-scale').value = o && o.scale != null && o.scale !== '' ? String(o.scale) : ''; $('pe-qr-scale').disabled = $('pe-qr-pixels').disabled = o === null || pageLocked; $('pe-qr-pixels').value = o && (o.pixels === 'off' || o.pixels === false) ? 'off' : ''; }
      var ok = !!o && (!o.type || o.type === 'wifi') && o.security !== 'nopass';
      $('pe-qr').hidden = !ok; if (!ok) return;
      var has = !!o.password_secret, ext = !!(o.password_file || o.password_env);
      $('pe-qr-state').textContent = visible(has ? 'stored (the page keeps it once saved; it is never shown again)' : ext ? 'read from a file or environment variable' : pageStored ? 'not set' : 'not set (kept on the server until the page is first saved)');
      $('pe-qr-pw').disabled = $('pe-qr-set').disabled = pageLocked || !$('page-id').value.trim();
      $('pe-qr-clear').disabled = pageLocked || !has;
    }
    $('page-id').addEventListener('input', syncQr);
    // a page not saved yet that is renamed after a password was typed: the server moves the pending password along
    // (the saves wait for the move: a click on Apply straight from the Name field fires 'change' first)
    var pwPageId = '', pwMove = Promise.resolve();  // the id a pending password was stored under (a page not saved yet)
    function movePending() {
      var now = $('page-id').value.trim();
      if (pageStored || !pwPageId || pwPageId === now || !now) return pwMove;
      var from = pwPageId; pwPageId = now;
      pwMove = pwMove.then(function () {
        return api('POST', 'pages/' + encodeURIComponent(from) + '/pending-secrets/move', { to: now });
      }).then(function () { schedulePreview(); }, function (e) { if (pwPageId === now) pwPageId = from; say(e.message); });
      return pwMove;
    }
    $('page-id').addEventListener('change', movePending);  // a new page's password can be typed once it has a name (#415)
    function qrOptions(fn) {
      if (psel < 0 || pageLocked) return; var o = optObject(pbox[psel]); if (o === null) return;
      fn(o);
      pbox[psel].opt = Object.keys(o).length ? pretty(o) : '';
      var r = $('page-boxes').querySelectorAll('tbody tr.box')[psel]; if (r) r.querySelector('input[aria-label="box options as JSON"]').value = pbox[psel].opt;
      syncQr(); schedulePreview();
    }
    $('pe-qr-scale').addEventListener('change', function () {
      var v = $('pe-qr-scale').value; pushUndo();
      qrOptions(function (oo) { if (v === '') delete oo.scale; else oo.scale = v === 'auto' ? 'auto' : parseInt(v, 10); });
    });
    $('pe-qr-pixels').addEventListener('change', function () {
      var v = $('pe-qr-pixels').value; pushUndo();
      qrOptions(function (oo) { if (v === '') delete oo.pixels; else oo.pixels = 'off'; });
    });
    $('pe-qr-set').addEventListener('click', function () {
      if (psel < 0) return; var o = optObject(pbox[psel]), v = $('pe-qr-pw').value;
      if (o === null || !v) { say('type the password first'); return; }
      var name = o.password_secret || 'qr_' + Array.prototype.map.call(crypto.getRandomValues(new Uint8Array(10)), function (x) { return 'abcdefghijklmnopqrstuvwxyz0123456789'.charAt(x % 36); }).join('');
      api('PUT', 'pages/' + encodeURIComponent($('page-id').value.trim()) + '/secrets/' + name, { value: v }).then(function () {
        pwPageId = $('page-id').value.trim();
        $('pe-qr-pw').value = ''; pushUndo();
        qrOptions(function (oo) { oo.password_secret = name; });
        say(pageStored ? 'password stored: save the page to use it' : 'password kept until you save the page');
      }, function (e) { say(e.message); });
    });
    $('pe-qr-clear').addEventListener('click', function () {
      if (psel < 0) return; var o = optObject(pbox[psel]); if (!o || !o.password_secret) return;
      var name = o.password_secret;
      api('DELETE', 'pages/' + encodeURIComponent($('page-id').value.trim()) + '/secrets/' + name).then(function () {
        pushUndo(); qrOptions(function (oo) { delete oo.password_secret; }); say('password removed');
      }, function (e) { say(e.message); });
    });
    NOTE_F.forEach(function (f) {
      $(f[0]).addEventListener(f[2] === 'b' || f[0] !== 'pe-note-text' ? 'change' : 'input', function () {
        if (psel < 0 || pageLocked) return; var o = optObject(pbox[psel]); if (o === null) return;
        var n = $(f[0]), v = f[2] === 'b' ? (n.checked ? true : null) : n.value;
        if (f[0] === 'pe-note-text') { if (!noteTyping) { pushUndo(); noteTyping = true; } o.text = v; }
        else { pushUndo(); if (v === null || v === '') delete o[f[1]]; else o[f[1]] = v; }
        pbox[psel].opt = JSON.stringify(o);
        var r = $('page-boxes').querySelectorAll('tbody tr.box')[psel]; if (r) r.querySelector('input[aria-label="box options as JSON"]').value = pbox[psel].opt;
        schedulePreview();
      });
    });
    var noteTyping = false;
    $('pe-note-text').addEventListener('blur', function () { noteTyping = false; });
    // #410: the template widget's options as a form, with the text filled from the live state next to it
    var TPL_F = [['pe-tpl-text', 'text', 's'], ['pe-tpl-align', 'align', 's'], ['pe-tpl-valign', 'valign', 's'], ['pe-tpl-colour', 'colour', 's'], ['pe-tpl-bold', 'bold', 'b'], ['pe-tpl-border', 'border', 's']];
    var tplTyping = false, tplTimer = null, tplSeq = 0, TPL_DEFAULT = "{{ count(problems, sev='crit') }} critical, {{ count(problems, sev='warn') }} warning";
    function tplPreview() {
      var t = $('pe-tpl-text').value, seq = ++tplSeq, out = $('pe-tpl-out'), ul = $('pe-tpl-errs');
      if (!t.trim()) { out.textContent = ''; ul.textContent = ''; return; }
      api('POST', 'pages/template-preview', { text: t }).then(function (d) {
        if (seq !== tplSeq) return;
        out.textContent = visible(d.text); ul.textContent = '';
        ((d.errors || []).length ? d.errors : (d.syntax || [])).slice(0, 6).forEach(function (m) { ul.appendChild(el('li', { text: visible(m) })); });
      }, function (e) { if (seq === tplSeq) { out.textContent = ''; ul.textContent = ''; ul.appendChild(el('li', { text: visible(e.message) })); } });
    }
    function schedTplPreview() { if (tplTimer) clearTimeout(tplTimer); tplTimer = setTimeout(tplPreview, 300); }
    function syncTpl() {
      var b = psel >= 0 ? pbox[psel] : null, ok = !!b && b.widget === 'template', o = ok ? optObject(b) : null;
      $('pe-tpl').hidden = !ok; if (!ok) return;
      TPL_F.forEach(function (f) {
        var n = $(f[0]), v = o ? o[f[1]] : undefined;
        if (f[2] === 'b') n.checked = v === true; else if (document.activeElement !== n || n.value !== String(v === undefined || v === null ? '' : v)) n.value = v === undefined || v === null || (f[1] === 'align' && v === 'left') || (f[1] === 'valign' && v === 'top') || (f[1] === 'border' && v === 'quiet') ? '' : String(v);
        n.disabled = o === null || pageLocked;
      });
      $('pe-tpl').title = o === null ? 'the box options are not a JSON object: fix them in the Advanced table first' : '';
      schedTplPreview();
    }
    TPL_F.forEach(function (f) {
      $(f[0]).addEventListener(f[2] === 'b' || f[0] !== 'pe-tpl-text' ? 'change' : 'input', function () {
        if (psel < 0 || pageLocked) return; var o = optObject(pbox[psel]); if (o === null) return;
        var n = $(f[0]), v = f[2] === 'b' ? (n.checked ? true : null) : n.value;
        if (f[0] === 'pe-tpl-text') { if (!tplTyping) { pushUndo(); tplTyping = true; } o.text = v; schedTplPreview(); }
        else { pushUndo(); if (v === null || v === '') delete o[f[1]]; else o[f[1]] = v; }
        pbox[psel].opt = JSON.stringify(o);
        var r = $('page-boxes').querySelectorAll('tbody tr.box')[psel]; if (r) r.querySelector('input[aria-label="box options as JSON"]').value = pbox[psel].opt;
        schedulePreview();
      });
    });
    $('pe-tpl-text').addEventListener('blur', function () { tplTyping = false; });
    // #330: the graph widget's options as a form (a text field holds its default until changed; the default is not written)
    var GRAPH_F = [['title', 'title', 's', 'INTERNET'], ['link', 'link', 's', 'WAN'], ['subtitle', 'subtitle', 's', ''], ['hours', 'hours', 'n', 24], ['pixels', 'pixels', 'p', 'auto'],
      ['stats', 'stats', 'b', true], ['strip', 'strip', 'b', true], ['ip', 'ip', 's', 'wan/ip,wan2/ip'],
      ['down', 'down', 's', 'wan.rx'], ['up', 'up', 's', 'wan.tx'], ['down_peak', 'down_peak', 's', 'wan.rx_max'], ['up_peak', 'up_peak', 's', 'wan.tx_max'],
      ['latency', 'latency', 's', 'wan.latency'], ['latency_max', 'latency_max', 's', 'wan.latency_max'], ['loss', 'loss', 's', 'wan.loss']];
    function isGraph(b) { return !!b && /(^|\.)graph$/.test(b.widget); }
    function syncGraph() {
      var b = psel >= 0 ? pbox[psel] : null, ok = isGraph(b), o = ok ? optObject(b) : null;
      $('pe-graph').hidden = !ok; if (!ok) return;
      GRAPH_F.forEach(function (f) {
        var n = $('pe-graph-' + f[0]), v = o ? o[f[1]] : undefined;
        if (f[2] === 'b') n.checked = v === undefined || v === null ? f[3] : v !== false;
        else if (f[2] === 'p') n.value = v === false || v === 'off' ? 'off' : '';
        else n.value = v === undefined || v === null ? String(f[3]) : String(v);
        n.disabled = o === null || pageLocked;
      });
      $('pe-graph').title = o === null ? 'the box options are not a JSON object: fix them in the Advanced table first' : '';
    }
    GRAPH_F.forEach(function (f) {
      $('pe-graph-' + f[0]).addEventListener('change', function () {
        if (psel < 0 || pageLocked) return; var o = optObject(pbox[psel]); if (o === null) return;
        var n = $('pe-graph-' + f[0]), v;
        if (f[2] === 'b') v = n.checked;
        else if (f[2] === 'n') { v = parseFloat(n.value); if (!isFinite(v)) v = f[3]; v = Math.min(168, Math.max(0.5, v)); n.value = String(v); }
        else v = n.value;
        pushUndo();
        if (v === f[3] || (f[2] === 'p' && v === '')) delete o[f[1]]; else o[f[1]] = v;
        pbox[psel].opt = JSON.stringify(o);
        var r = $('page-boxes').querySelectorAll('tbody tr.box')[psel]; if (r) r.querySelector('input[aria-label="box options as JSON"]').value = pbox[psel].opt;
        schedulePreview();
      });
    });
    // #270: the strip widget's options as a form (hide_ok, compact, sources); other keys and labels are kept
    function stripSid(s) { return s && typeof s === 'object' ? String(s.source || '') : String(s || ''); }
    function stripWrite(o) {
      pbox[psel].opt = Object.keys(o).length ? JSON.stringify(o) : '';
      var r = $('page-boxes').querySelectorAll('tbody tr.box')[psel]; if (r) r.querySelector('input[aria-label="box options as JSON"]').value = pbox[psel].opt;
      syncStrip(); schedulePreview();
    }
    function syncStrip() {
      var b = psel >= 0 ? pbox[psel] : null, ok = !!b && b.widget === 'strip', o = ok ? optObject(b) : null;
      $('pe-strip').hidden = !ok; if (!ok) return;
      var off = o === null || pageLocked, all = !o || !Array.isArray(o.sources);
      $('pe-strip-hideok').checked = !!(o && o.hide_ok === true); $('pe-strip-compact').checked = !!(o && o.compact === true);
      $('pe-strip-all').checked = all;
      ['pe-strip-hideok', 'pe-strip-compact', 'pe-strip-all'].forEach(function (id) { $(id).disabled = off; });
      var picked = all ? [] : o.sources.map(stripSid), have = (layout.sources || []).slice();
      picked.forEach(function (sid) { if (sid && have.indexOf(sid) < 0) have.push(sid); });
      var box = $('pe-strip-srcs'); box.textContent = '';
      if (!have.length) { var e = document.createElement('span'); e.className = 'dim'; e.textContent = 'no sources yet'; box.appendChild(e); }
      have.forEach(function (sid) {
        var l = document.createElement('label'), c = document.createElement('input'), n = picked.indexOf(sid);
        c.type = 'checkbox'; c.checked = all || n >= 0; c.disabled = off || all; c.dataset.sid = sid;
        c.setAttribute('aria-label', 'source ' + sid + ' on the strip');
        l.appendChild(c);
        l.appendChild(document.createTextNode(' ' + visible(sid) + (!all && n >= 0 ? ' (' + (n + 1) + ')' : '') + ((layout.sources || []).indexOf(sid) < 0 ? ' (missing)' : '')));
        box.appendChild(l); box.appendChild(document.createTextNode(' '));
      });
      var ol = $('pe-strip-order'); ol.textContent = ''; ol.hidden = all || !picked.length;
      picked.forEach(function (sid, i) {
        var li = document.createElement('li'), lab = document.createElement('input'), cur = o.sources[i];
        li.appendChild(document.createTextNode(visible(sid) + ' '));
        [['up', '\u2191', -1], ['down', '\u2193', 1]].forEach(function (d) {
          var bt = document.createElement('button'); bt.type = 'button'; bt.className = 'small'; bt.textContent = d[1];
          bt.dataset.move = d[2]; bt.dataset.i = i; bt.setAttribute('aria-label', 'move ' + sid + ' ' + d[0]);
          bt.disabled = off || i + d[2] < 0 || i + d[2] >= picked.length; li.appendChild(bt); li.appendChild(document.createTextNode(' '));
        });
        lab.type = 'text'; lab.maxLength = 16; lab.size = 10; lab.placeholder = 'label'; lab.disabled = off; lab.dataset.i = i;
        lab.value = cur && typeof cur === 'object' && cur.label ? String(cur.label) : '';
        lab.setAttribute('aria-label', 'label of ' + sid + ' on the strip');
        li.appendChild(lab); ol.appendChild(li);
      });
      $('pe-strip').title = o === null ? 'the box options are not a JSON object: fix them in the Advanced table first' : '';
    }
    // #72: the options of every other widget that declares an options_schema, as a form from the same generator as the
    // source forms; the JSON box is the fallback (and shows a box whose options are not an object)
    function hasOwnForm(w) { return ['note', 'template', 'qr', 'strip'].indexOf(w) >= 0 || /\.graph$/.test(w); }
    function genericSchema(b) {
      if (!b || !b.widget || hasOwnForm(b.widget)) return null;
      var w = layout.widgets.filter(function (x) { return x.widget === b.widget; })[0], sc = w && w.options_schema;
      return sc && sc.properties && Object.keys(sc.properties).length ? sc : null;
    }
    function plainSchema(sc) {  // the fact pickers of the source forms have no handler here: drop them, keep the rest
      var c = JSON.parse(JSON.stringify(sc));
      (function walk(n) {
        if (!n || typeof n !== 'object') return;
        if (n['x-ttywall']) { delete n['x-ttywall'].fact_refs; }  // the lists (choices) stay: a source's own, see pickChoices
        Object.keys(n).forEach(function (k) { walk(n[k]); });
      })(c);
      return c;
    }
    var optsBuilt = { key: null, opt: null }, optsTyping = false;
    function optsPush() { var r = $('page-boxes').querySelectorAll('tbody tr.box')[psel]; if (r) r.querySelector('input[aria-label="box options as JSON"]').value = pbox[psel].opt; }
    function syncOpts() {
      var b = psel >= 0 ? pbox[psel] : null, sc = genericSchema(b), fs = $('pe-opts');
      fs.hidden = !sc; if (!sc) { optsBuilt.key = null; return; }
      var o = optObject(b), asJson = $('pe-opts-json').checked || o === null, text = $('pe-opts-text'), form = $('pe-opts-form');
      $('pe-opts-json').disabled = o === null;
      $('pe-opts-json').title = o === null ? 'the box options are not a JSON object: fix them here first' : '';
      form.hidden = asJson; text.hidden = !asJson;
      if (asJson) { if (document.activeElement !== text) text.value = b.opt; text.disabled = pageLocked; return; }
      var key = psel + '|' + b.widget;
      if (optsBuilt.key === key && optsBuilt.opt === b.opt) return;
      optsBuilt = { key: key, opt: b.opt };
      var props = plainSchema(sc).properties;
      form.textContent = '';
      Object.keys(props).forEach(function (k) { form.appendChild(field(k, props[k], o[k], false)); });
      var extra = Object.keys(o).filter(function (k) { return !props[k] && k !== 'collapse'; });
      if (extra.length) form.appendChild(el('p', { 'class': 'dim', text: 'Kept as they are (not in this form): ' + extra.join(', ') }));
      [].forEach.call(form.querySelectorAll('input,select,textarea,button'), function (n) { n.disabled = pageLocked; });
    }
    // #92: how the box looks (border, accent, title, padding), from the server's schema; the form is the only editor
    var appBuilt = null;
    function syncApp() {
      var b = psel >= 0 ? pbox[psel] : null, sc = layout.appearance_schema, fs = $('pe-app'), form = $('pe-app-form');
      fs.hidden = !b || !sc || b.widget === 'strip'; if (fs.hidden) { appBuilt = null; return; }
      var key = psel + '|' + JSON.stringify(b.app || {});
      if (appBuilt === key) return;
      appBuilt = key; form.textContent = '';
      Object.keys(sc.properties).forEach(function (k) { form.appendChild(field('app-' + k, sc.properties[k], (b.app || {})[k], false)); });
      [].forEach.call(form.querySelectorAll('input,select,textarea,button'), function (n) { n.disabled = pageLocked; });
    }
    // #535: the default look of all boxes of the page (a box's own appearance wins)
    var pdef = {};
    function buildPdef() {
      var sc = layout.defaults_schema, form = $('pe-pdef-form'); if (!sc || !form) return;
      form.textContent = '';
      Object.keys(sc.properties).forEach(function (k) { form.appendChild(field('pdef-' + k, sc.properties[k], pdef[k], false)); });
      [].forEach.call(form.querySelectorAll('input,select,textarea,button'), function (n) { n.disabled = pageLocked; });
    }
    function pdefWrite() {
      if (pageLocked) return; var vals;
      try { vals = collect($('pe-pdef-form')); } catch (e) { say(e.message); return; }
      pushUndo(); pdef = {}; Object.keys(vals).forEach(function (k) { pdef[k.replace(/^pdef-/, '')] = vals[k]; }); schedulePreview();
    }
    if ($('pe-pdef-form')) $('pe-pdef-form').addEventListener('change', pdefWrite);
    function appWrite() {
      if (psel < 0 || pageLocked) return; var b = pbox[psel], vals;
      try { vals = collect($('pe-app-form')); } catch (e) { say(e.message); return; }
      var app = {}; Object.keys(vals).forEach(function (k) { app[k.replace(/^app-/, '')] = vals[k]; });
      pushUndo(); b.app = app; appBuilt = psel + '|' + JSON.stringify(app); schedulePreview();
    }
    $('pe-app-form').addEventListener('change', appWrite);
    function optsWrite(final) {
      if (psel < 0 || pageLocked) return; var b = pbox[psel], sc = genericSchema(b), o = optObject(b); if (!sc || o === null) return;
      var vals; try { vals = collect($('pe-opts-form')); } catch (e) { say(e.message); return; }
      if (!optsTyping) pushUndo();
      optsTyping = !final;
      Object.keys(sc.properties).forEach(function (k) { delete o[k]; });
      Object.keys(vals).forEach(function (k) { o[k] = vals[k]; });
      b.opt = Object.keys(o).length ? pretty(o) : ''; optsBuilt.opt = b.opt;
      optsPush(); syncCollapse(); schedulePreview();
    }
    $('pe-opts-form').addEventListener('input', function () { optsWrite(false); });
    $('pe-opts-form').addEventListener('change', function () { optsWrite(true); });
    $('pe-opts-form').addEventListener('focusout', function () { optsTyping = false; });
    // #284: a list the box's source can read (entities, areas, labels): the picker dialog of the source forms
    function pickChoices(b) {
      var bx = psel >= 0 ? pbox[psel] : null, w = bx && layout.widgets.filter(function (x) { return x.widget === bx.widget; })[0];
      if (!w || !w.source) return;
      var input = $(b.dataset['for']), old = b.textContent; b.disabled = true; b.textContent = 'reading the list...';
      api('POST', 'plugins/' + encodeURIComponent(w.source) + '/choices', { field: b.dataset.choices }).then(function (d) {
        showPicker(input, b.dataset.multi === 'yes', b.dataset.title || b.dataset.choices, d.choices || [], !!d.truncated);
      }, function (e) { say(e.message || String(e)); }).then(function () { b.disabled = pageLocked; b.textContent = old; });
    }
    $('pe-opts-form').addEventListener('click', function (ev) {  // rows added, moved or removed fire no input event
      var pc = ev.target.closest && ev.target.closest('button.pick-choices');
      if (pc) { pickChoices(pc); return; }
      var ps = ev.target.closest && ev.target.closest('button.pick-source');
      if (ps) { if (!pageLocked) pickSource(ps, function (e) { say(e.message || String(e)); }); return; }
      if (ev.target.tagName === 'BUTTON') setTimeout(function () { optsWrite(true); }, 0);
    });
    $('pe-opts-json').addEventListener('change', function () { optsBuilt.key = null; syncOpts(); });
    $('pe-opts-text').addEventListener('input', function () {
      if (psel < 0 || pageLocked) return;
      pbox[psel].opt = $('pe-opts-text').value; optsPush(); syncCollapse(); schedulePreview();
    });
    [['pe-strip-hideok', 'hide_ok'], ['pe-strip-compact', 'compact']].forEach(function (f) {
      $(f[0]).addEventListener('change', function () {
        if (psel < 0 || pageLocked) return; var o = optObject(pbox[psel]); if (o === null) return;
        pushUndo(); if ($(f[0]).checked) o[f[1]] = true; else delete o[f[1]]; stripWrite(o);
      });
    });
    $('pe-strip-all').addEventListener('change', function () {
      if (psel < 0 || pageLocked) return; var o = optObject(pbox[psel]); if (o === null) return;
      pushUndo();
      if ($('pe-strip-all').checked) delete o.sources; else o.sources = (layout.sources || []).slice(0, 40);
      stripWrite(o);
    });
    $('pe-strip-srcs').addEventListener('change', function (ev) {
      var sid = ev.target && ev.target.dataset ? ev.target.dataset.sid : '';
      if (!sid || psel < 0 || pageLocked) return; var o = optObject(pbox[psel]); if (o === null || !Array.isArray(o.sources)) return;
      pushUndo();
      if (ev.target.checked) { if (o.sources.length < 40) o.sources.push(sid); }
      else o.sources = o.sources.filter(function (s) { return stripSid(s) !== sid; });
      stripWrite(o);
    });
    $('pe-strip-order').addEventListener('click', function (ev) {
      var bt = ev.target && ev.target.closest ? ev.target.closest('button[data-move]') : null;
      if (!bt || psel < 0 || pageLocked) return; var o = optObject(pbox[psel]); if (o === null || !Array.isArray(o.sources)) return;
      var i = +bt.dataset.i, j = i + +bt.dataset.move; if (j < 0 || j >= o.sources.length) return;
      pushUndo(); var t = o.sources[i]; o.sources[i] = o.sources[j]; o.sources[j] = t; stripWrite(o);
    });
    $('pe-strip-order').addEventListener('change', function (ev) {
      var t = ev.target; if (!t || t.tagName !== 'INPUT' || psel < 0 || pageLocked) return;
      var o = optObject(pbox[psel]); if (o === null || !Array.isArray(o.sources)) return;
      var i = +t.dataset.i, sid = stripSid(o.sources[i]), lab = t.value.trim(); if (!sid) return;
      pushUndo(); var cur = o.sources[i], rest = cur && typeof cur === 'object' ? Object.assign({}, cur) : {};
      delete rest.source; delete rest.label;
      if (lab) o.sources[i] = Object.assign({ source: sid, label: lab }, rest);
      else o.sources[i] = Object.keys(rest).length ? Object.assign({ source: sid }, rest) : sid;
      stripWrite(o);
    });
    function atText(a) { return 'column ' + (a[0] + 1) + ', row ' + (a[1] + 1) + ', ' + a[2] + ' by ' + a[3] + ' cells'; }
    // the boxes and the page's default look (#535)
    function snapshot(ats) { return JSON.stringify({ b: pbox.map(function (b, k) { return { widget: b.widget, at: ats ? ats[k] : b.at, title: b.title, opt: b.opt, app: b.app }; }), d: pdef }); }
    function undoButtons() { $('pe-undo').disabled = !pundo.length || pageLocked; $('pe-redo').disabled = !predo.length || pageLocked; }
    function pushUndo(ats) { pundo.push(snapshot(ats)); if (pundo.length > 50) pundo.shift(); predo = []; undoButtons(); }
    function restore(snap, word) {
      moveSeq++;  // an answer to an earlier move must not undo this
      var sn = JSON.parse(snap); pbox = sn.b; if (psel >= pbox.length) psel = pbox.length - 1;
      if (JSON.stringify(sn.d) !== JSON.stringify(pdef)) { pdef = sn.d; buildPdef(); }
      renderBoxes(); schedulePreview(); say(word); undoButtons();
    }
    function undo() { if (pageLocked || !pundo.length) return; predo.push(snapshot()); restore(pundo.pop(), 'undone'); }
    function redo() { if (pageLocked || !predo.length) return; pundo.push(snapshot()); restore(predo.pop(), 'redone'); }

    // ---- the overlay: one element per box, positioned in percent of the preview ----
    function edge(i, n, total) { return Math.floor(i * total / n); }
    function place(div, at) {
      var g = gridNow(), ah = pvRows - 2;
      if (ah < 1) { div.hidden = true; return; }
      div.hidden = false;
      var x0 = edge(Math.min(at[0], g.c), g.c, pvCols), x1 = edge(Math.min(at[0] + at[2], g.c), g.c, pvCols);
      var y0 = 1 + edge(Math.min(at[1], g.r), g.r, ah), y1 = 1 + edge(Math.min(at[1] + at[3], g.r), g.r, ah);
      div.style.left = (100 * x0 / pvCols) + '%'; div.style.width = (100 * Math.max(0, x1 - x0) / pvCols) + '%';
      div.style.top = (100 * y0 / pvRows) + '%'; div.style.height = (100 * Math.max(0, y1 - y0) / pvRows) + '%';
    }
    function syncOverlay() {
      var ov = $('pe-overlay'), bad = badBoxes();
      while (ov.children.length > pbox.length) ov.removeChild(ov.lastChild);
      while (ov.children.length < pbox.length) ov.appendChild(makeBoxDiv(ov.children.length));
      pbox.forEach(function (b, i) {
        var d = ov.children[i], lifted = pdrag && pdrag.i === i;
        if (!lifted) place(d, b.at);
        d.className = 'pe-b' + (i === psel ? ' sel' : '') + (bad[i] ? ' bad' : '') + (missingSource(b) ? ' missing' : '') + (lifted ? ' lift' : '') + (pageLocked ? ' locked' : '');
        d.setAttribute('aria-label', 'box ' + boxName(i) + ', ' + atText(b.at) + (bad[i] ? ', overlaps or leaves the grid' : '') + (i === psel ? ', selected' : ''));
        d.setAttribute('aria-pressed', i === psel ? 'true' : 'false');
        d.firstChild.textContent = visible((i + 1) + ' ' + b.widget + (missingSource(b) ? ' - source deleted' : ''));
        setHandles(d, i === psel && !pageLocked);
      });
      var n = Object.keys(bad).length;
      $('pe-overlay').dataset.bad = n ? 'yes' : 'no';
    }
    // eight handles on the selected box (corners and edge middles): 12 px for a mouse, up to 28 px for a finger, never more
    // than a third of the box so that a small box can still be grabbed by its middle
    var HANDLES = ['nw', 'n', 'ne', 'e', 'se', 's', 'sw', 'w'];
    function setHandles(d, on) {
      var has = !!d.querySelector('.pe-h');
      if (on !== has) {
        if (on) HANDLES.forEach(function (z) { d.appendChild(el('i', { 'class': 'pe-h', 'data-z': z })); });
        else [].slice.call(d.querySelectorAll('.pe-h')).forEach(function (h) { h.remove(); });
      }
      if (on) {
        var coarse = window.matchMedia && window.matchMedia('(pointer: coarse)').matches;
        d.style.setProperty('--hs', Math.max(8, Math.min(coarse ? 28 : 12, Math.floor(Math.min(d.offsetWidth, d.offsetHeight) / 3))) + 'px');
      }
    }
    function makeBoxDiv() {
      var d = el('div', { 'class': 'pe-b', role: 'button', tabindex: '0' }, [el('span')]);
      var i = function () { return Array.prototype.indexOf.call($('pe-overlay').children, d); };
      d.addEventListener('pointerdown', function (ev) { onDown(ev, d, i()); });
      d.addEventListener('pointermove', function (ev) { onMove(ev, d, i()); });
      d.addEventListener('pointerup', function (ev) { if (pdrag && pdrag.id === ev.pointerId) endDrag(true); });
      d.addEventListener('pointercancel', function (ev) { if (pdrag && pdrag.id === ev.pointerId) endDrag(false); });
      d.addEventListener('lostpointercapture', function (ev) { if (pdrag && pdrag.id === ev.pointerId) endDrag(false); });
      d.addEventListener('focus', function () { if (i() !== psel && !pdrag) selectBox(i(), true); });
      d.addEventListener('keydown', function (ev) { onKey(ev, i()); });
      return d;
    }
    function zoneOf(ev, rc) {
      var t = Math.min(8, rc.width / 3, rc.height / 3), z = '';
      if (ev.clientY - rc.top < t) z += 'n'; else if (rc.bottom - ev.clientY < t) z += 's';
      if (ev.clientX - rc.left < t) z += 'w'; else if (rc.right - ev.clientX < t) z += 'e';
      return z || 'move';
    }
    var CURSORS = { n: 'ns-resize', s: 'ns-resize', e: 'ew-resize', w: 'ew-resize', ne: 'nesw-resize', sw: 'nesw-resize', nw: 'nwse-resize', se: 'nwse-resize', move: 'move' };
    function cellPx() {
      var rc = $('pe-stage').getBoundingClientRect(), g = gridNow();
      return { w: rc.width / g.c, h: rc.height * ((pvRows - 2) / pvRows) / g.r };
    }
    // the rect of box ``st`` after the pointer moved by (dx, dy) cells; ``z`` = 'move' or the dragged edges
    function candOf(z, st, dx, dy) {
      var a = st.slice();
      if (z === 'move') { a[0] += dx; a[1] += dy; return a; }
      if (z.indexOf('e') >= 0) a[2] += dx;
      if (z.indexOf('w') >= 0) { a[0] += dx; a[2] -= dx; }
      if (z.indexOf('s') >= 0) a[3] += dy;
      if (z.indexOf('n') >= 0) { a[1] += dy; a[3] -= dy; }
      return a;
    }
    // each axis on its own: the box stays inside the grid and above its minimum size
    function clampD(z, st, mc, dx, dy) {
      var g = gridNow(), lo = [-1e9, -1e9], hi = [1e9, 1e9], mw = Math.min(st[2], mc[0]), mh = Math.min(st[3], mc[1]);
      if (z === 'move') { lo = [-st[0], -st[1]]; hi = [g.c - st[2] - st[0], g.r - st[3] - st[1]]; }
      else {
        if (z.indexOf('e') >= 0) { lo[0] = mw - st[2]; hi[0] = g.c - st[0] - st[2]; }
        if (z.indexOf('w') >= 0) { lo[0] = -st[0]; hi[0] = st[2] - mw; }
        if (z.indexOf('s') >= 0) { lo[1] = mh - st[3]; hi[1] = g.r - st[1] - st[3]; }
        if (z.indexOf('n') >= 0) { lo[1] = -st[1]; hi[1] = st[3] - mh; }
      }
      return [Math.max(lo[0], Math.min(hi[0], dx)), Math.max(lo[1], Math.min(hi[1], dy))];
    }
    // the layout for a pointer offset of t = [dx, dy] cells; the box not moved at all leaves the page as it is
    function tryD(P, t) {
      var key = t.join(','); if (key in P.cache) return P.cache[key];
      var a = candOf(P.zone, P.start, t[0], t[1]), got = sameAt(a, P.start) ? P.base.map(function (x) { return x.slice(); }) : solveAt(P.base, P.i, a, P.edge);
      return (P.cache[key] = got ? { res: got, cand: a } : null);
    }
    // the nearest feasible layout to the pointer: the clamped target, else the closest one (in pixels) between the start
    // and the target; the start itself always works, so there is always an answer and it does not depend on the path
    function nearest(P, dx, dy, cp) {
      var want = clampD(P.zone, P.start, P.mc, dx, dy), key = want.join(','), got = tryD(P, want);
      if (got) { got.blocked = false; return got; }
      if (key in P.near) got = P.near[key];
      else {
        var list = [], sx = want[0] < 0 ? -1 : 1, sy = want[1] < 0 ? -1 : 1, x, y;
        for (x = 0; x <= Math.abs(want[0]); x++) for (y = 0; y <= Math.abs(want[1]); y++) {
          var ex = (Math.abs(want[0]) - x) * cp.w, ey = (Math.abs(want[1]) - y) * cp.h;
          list.push([ex * ex + ey * ey, x * sx, y * sy]);
        }
        list.sort(function (p, q) { return p[0] - q[0]; });
        for (x = 1; x < list.length && !got; x++) got = tryD(P, [list[x][1], list[x][2]]);
        P.near[key] = got;
      }
      if (got) got.blocked = true;
      return got;
    }
    function phEl() {
      var ph = $('pe-ph');
      if (!ph) { ph = el('div', { id: 'pe-ph', 'class': 'pe-ph', 'aria-hidden': 'true' }); $('pe-stage').insertBefore(ph, $('pe-overlay')); }
      return ph;
    }
    function onDown(ev, d, i) {
      if (ev.button > 0 || i < 0 || pdrag) return;
      var wasSel = i === psel, touch = ev.pointerType === 'touch';
      selectBox(i, true);
      if (pageLocked) return;
      if (touch && !wasSel) return;  // the first touch only selects (a swipe on an unselected box scrolls the page)
      var rc = d.getBoundingClientRect(), z = ev.target.dataset && ev.target.dataset.z ? ev.target.dataset.z : (touch ? 'move' : zoneOf(ev, rc));
      var g = gridNow(), mc = minCells(pbox[i].widget, g.c, g.r), base = allAt(), ov = $('pe-overlay');
      pdrag = { i: i, id: ev.pointerId, zone: z, edge: z === 'move' ? '' : z, x: ev.clientX, y: ev.clientY, start: pbox[i].at.slice(), base: base, mc: mc,
        cache: {}, near: {}, hint: false, cand: pbox[i].at.slice(), blocked: false, d: d,
        px: { l: d.offsetLeft, t: d.offsetTop, w: d.offsetWidth, h: d.offsetHeight, W: ov.clientWidth, H: ov.clientHeight } };
      try { d.setPointerCapture(ev.pointerId); } catch (e) { /* synthetic events */ }
      $('pe-stage').classList.add('dragging');
      d.className += ' lift'; var ph = phEl(); ph.style.transition = 'none'; ph.hidden = false; ph.classList.remove('blocked'); place(ph, pbox[i].at); void ph.offsetWidth; ph.style.transition = '';  // appears in place, moves smoothly after
      d.focus({ preventScroll: true }); ev.preventDefault();
    }
    // the lifted box follows the pointer pixel for pixel (moving) or has its dragged edges at the pointer (resizing), inside the stage
    function liftTo(P, dxp, dyp) {
      var q = P.px, z = P.zone, l = q.l, t = q.t, r = q.l + q.w, b = q.t + q.h, m = 10;
      if (z === 'move') {
        l = Math.max(0, Math.min(q.W - q.w, q.l + dxp)); t = Math.max(0, Math.min(q.H - q.h, q.t + dyp)); r = l + q.w; b = t + q.h;
      } else {
        if (z.indexOf('e') >= 0) r = Math.max(l + m, Math.min(q.W, r + dxp));
        if (z.indexOf('w') >= 0) l = Math.max(0, Math.min(r - m, l + dxp));
        if (z.indexOf('s') >= 0) b = Math.max(t + m, Math.min(q.H, b + dyp));
        if (z.indexOf('n') >= 0) t = Math.max(0, Math.min(b - m, t + dyp));
      }
      var s = P.d.style; s.left = l + 'px'; s.top = t + 'px'; s.width = (r - l) + 'px'; s.height = (b - t) + 'px';
    }
    function onMove(ev, d, i) {
      if (!pdrag || pdrag.i !== i) { if (!pageLocked && !ev.buttons && !pdrag) d.style.cursor = CURSORS[zoneOf(ev, d.getBoundingClientRect())]; return; }
      var P = pdrag;
      if (ev.pointerId !== P.id) return;
      if (ev.pointerType === 'mouse' && ev.buttons === 0) return endDrag(true);  // the button went up where we could not see it
      var cp = cellPx(), dxp = ev.clientX - P.x, dyp = ev.clientY - P.y;
      liftTo(P, dxp, dyp);
      var got = nearest(P, Math.round(dxp / cp.w), Math.round(dyp / cp.h), cp);
      if (!got) return;
      P.cand = got.cand;
      if (got.blocked !== P.blocked) {
        P.blocked = got.blocked; phEl().classList.toggle('blocked', got.blocked); $('pe-stage').classList.toggle('blocked', got.blocked);
        if (got.blocked) say('no room there: the box stays where it fits');
      }
      // gravity takes the box straight back: say so once, or the drag looks dead
      var back = !got.blocked && floatOn() && !sameAt(got.cand, P.start) && got.res.join('|') === P.base.join('|');
      if (back && !P.hint) say('box ' + boxName(i) + ' floats back up: "Float boxes up" is on (untick it to place boxes freely)');
      P.hint = back;
      if (got.res.join('|') !== allAt().join('|')) setAll(got.res, true);
      place(phEl(), pbox[i].at);
    }
    // commit = drop (the placeholder layout stands, the server confirms it), else Esc or a lost pointer (everything as it was)
    function endDrag(commit) {
      var P = pdrag; if (!P) return;
      pdrag = null;
      try { P.d.releasePointerCapture(P.id); } catch (e) { /* not captured */ }
      $('pe-stage').classList.remove('dragging', 'blocked'); phEl().hidden = true;
      if (fitLate) { fitLate = false; fit(); }
      var now = allAt();
      if (!commit) { setAll(P.base, true); say('move cancelled'); return; }
      if (now.join('|') === P.base.join('|')) { syncOverlay(); return; }  // nothing changed: no undo step, no request
      pushUndo(P.base); syncOverlay(); schedulePreview();
      say('box ' + boxName(P.i) + ' now at ' + atText(pbox[P.i].at));
      confirmMove(P.base, P.i, P.cand, P.edge);
    }
    function atChanged(i) {
      var row = $('page-boxes').querySelectorAll('tbody tr.box')[i];
      if (row) { var n = row.querySelectorAll('input[type=number]'); pbox[i].at.forEach(function (v, k) { n[k].value = v; }); }
      syncOverlay(); schedulePreview(); infoLine();
    }
    var KEYS = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
    function nudge(i, d, resize, step) {
      if (pageLocked || i < 0 || !pbox[i]) return false;
      var base = allAt(), g = gridNow(), mc = minCells(pbox[i].widget, g.c, g.r), edge = resize ? (d[0] ? 'e' : 's') : '', floated = false;
      // the biggest step that fits (a Shift move stops at the wall instead of failing); a move that finds no room then
      // tries further out, which on a full page is the trade with the neighbour
      var steps = [], s, seen = {};
      for (s = step; s >= 1; s--) steps.push(s);
      if (!resize) for (s = step + 1; s <= Math.max(g.c, g.r); s++) steps.push(s);
      for (var n = 0; n < steps.length; n++) {
        s = steps[n];
        var t = clampD(resize ? edge : 'move', base[i], mc, d[0] * s, d[1] * s);
        if (seen[t.join(',')]) continue;
        seen[t.join(',')] = true;
        if (!t[0] && !t[1]) continue;
        var a = candOf(resize ? edge : 'move', base[i], t[0], t[1]), got = solveAt(base, i, a, edge);
        if (got && got.join('|') === base.join('|')) { floated = true; continue; }  // gravity floats it straight back
        if (got) {
          pushUndo(); setAll(got); confirmMove(base, i, a, edge);
          say((resize ? 'resized: ' : 'moved: ') + 'box ' + boxName(i) + ' ' + atText(got[i]) + (got.join('|') !== base.map(function (x, k) { return k === i ? a : x; }).join('|') ? ' (other boxes moved)' : '')); return true;
        }
      }
      if (floated) { say('box ' + boxName(i) + ' floats back up: "Float boxes up" is on (untick it to place boxes freely)'); return false; }
      say('box ' + boxName(i) + ' cannot ' + (resize ? 'be resized' : 'move') + ' that way (grid edge, its minimum size, or no room: the page is full)');
      return false;
    }
    function onKey(ev, i) {
      var d = KEYS[ev.key]; if (!d || ev.target.tagName === 'INPUT') return;
      ev.preventDefault(); ev.stopPropagation();
      nudge(i, d, ev.altKey || ev.ctrlKey || ev.metaKey, ev.shiftKey ? 5 : 1);
    }
    function selectBox(i, noFocus) {
      psel = i;
      $('pe-pick').value = String(i);
      var has = i >= 0 && i < pbox.length;
      $('pe-nosel').hidden = has || !pbox.length; $('pe-deselect').disabled = !has;
      // the box tools stay in place (the preview does not jump) but only act on a selected box
      $('pe-sel').classList.toggle('pe-off', !has);
      $('pe-sel').querySelectorAll('button, input, select').forEach(function (n) { n.disabled = !has || pageLocked; });
      if (!has) { $('pe-widget').value = ''; $('pe-title').value = ''; }
      // a widget the list does not have (its source was deleted, #140) is shown as such, not as a blank choice
      var ws = $('pe-widget'), gone = ws.querySelector('option[data-gone]');
      if (gone) gone.remove();
      if (has && widgetNames().indexOf(pbox[i].widget) < 0) {
        ws.insertBefore(el('option', { value: pbox[i].widget, 'data-gone': '1', text: pbox[i].widget + (missingSource(pbox[i]) ? ' (source deleted)' : '') }), ws.firstChild);
      }
      if (has) { ws.value = pbox[i].widget; $('pe-title').value = pbox[i].title; }
      syncCollapse(); syncNote(); syncTpl(); syncQr(); syncGraph(); syncStrip(); syncOpts(); syncApp(); widgetHelp(); syncOverlay();
      if (has && !noFocus) { var d = $('pe-overlay').children[i]; if (d) d.focus(); }
    }
    function fillPick() {
      var sel = $('pe-pick'); sel.textContent = '';
      sel.appendChild(el('option', { value: '-1', text: pbox.length ? '(none)' : '(no boxes)' }));
      pbox.forEach(function (b, i) { sel.appendChild(el('option', { value: String(i), text: boxName(i) })); });
      sel.value = String(psel);
    }
    function renderBoxes() {
      if (psel >= pbox.length) psel = -1;
      renderTable(); fillPick(); selectBox(psel, true); infoLine();
    }
    // ---- the Advanced table: the same boxes as numbers and text ----
    function renderTable() {
      var tb = $('page-boxes').querySelector('tbody'); tb.textContent = '';
      pbox.forEach(function (b, i) {
        var row = el('tr', { 'class': 'box' + (missingSource(b) ? ' missing' : '') });
        function num(k, label) {
          var inp = el('input', { type: 'number', min: 0, step: 1, 'aria-label': label }); inp.value = b.at[k];
          inp.addEventListener('blur', function () { inp._u = false; });
          inp.addEventListener('input', function () { if (!inp._u) { inp._u = true; pushUndo(); } b.at[k] = Number(inp.value) || 0; syncOverlay(); schedulePreview(); infoLine(); });
          return inp;
        }
        var w = el('select', { 'aria-label': 'widget' });
        widgetOptions(b.widget).forEach(function (n) { w.appendChild(el('option', { value: n, text: n })); });
        w.value = b.widget;
        w.addEventListener('change', function () { b.widget = w.value; fillPick(); selectBox(psel, true); schedulePreview(); });
        var title = el('input', { type: 'text', 'aria-label': 'box title' }); title.value = b.title;
        title.addEventListener('input', function () { b.title = title.value; if (i === psel) $('pe-title').value = b.title; fillPick(); $('pe-pick').value = String(psel); syncOverlay(); schedulePreview(); });
        var opts = el('input', { type: 'text', 'aria-label': 'box options as JSON', placeholder: '{}' }); opts.value = b.opt;
        opts.addEventListener('input', function () { b.opt = opts.value; if (i === psel) { syncCollapse(); syncNote(); syncTpl(); syncQr(); syncGraph(); syncStrip(); syncOpts(); } schedulePreview(); });
        [w, num(0, 'x'), num(1, 'y'), num(2, 'width'), num(3, 'height'), title, opts, btn('Remove', function () { removeBox(i); })]
          .forEach(function (c) { row.appendChild(el('td', {}, [c])); });
        tb.appendChild(row);
      });
    }
    function removeBox(i) {
      if (pageLocked) return;
      pushUndo(); var gone = boxName(i); pbox.splice(i, 1);
      if (psel >= pbox.length) psel = pbox.length - 1;
      renderBoxes(); schedulePreview(); say('removed box ' + gone + '. Fill gaps grows its neighbours into the space, Auto-arrange lays all boxes out anew.');
    }
    function infoLine() {
      var n = Object.keys(badBoxes()).length;
      $('prev-info').dataset.layout = n ? 'bad' : 'ok';
      if (n) $('prev-info').textContent = visible(n + ' box' + (n > 1 ? 'es overlap or leave' : ' overlaps or leaves') + ' the grid (shown in red): the page cannot be saved like this');
      var m = pbox.filter(function (b) { return missingSource(b); }).length, mp = $('pe-missing');
      mp.hidden = !m;
      if (m) mp.textContent = visible(m + ' box' + (m > 1 ? 'es' : '') + ' point' + (m > 1 ? '' : 's') + ' at a source that was deleted (red, dashed): choose another widget or remove ' + (m > 1 ? 'them' : 'it'));
    }
    var pgfx = null, pkind = 'boxes', camUi = null, camSay = null, clockUi = null, boardUi = null;
    function clockForm() {
      if (!clockUi) clockUi = window.TTYClockPage.create({ root: $('pe-clockform'), el: el, api: api, onChange: schedulePreview });
      return clockUi;
    }
    function isBoard(k) { return window.TTYBoardPage.scenes.indexOf(k) >= 0; }  // source pages (boardpage.js)
    function boardForm() {
      if (!boardUi) boardUi = window.TTYBoardPage.create({ root: $('pe-boardform'), el: el, api: api, onChange: schedulePreview });
      return boardUi;
    }
    function otherScene() { return !!(pgfx && pgfx.scene !== 'cameras' && pgfx.scene !== 'clock' && !isBoard(pgfx.scene)); }  // radar: kept as it is
    function camForm() {
      if (!camUi) camUi = window.TTYCamPage.create({
        root: $('pe-camform'), stage: $('pe-stage'), el: el, visible: visible, api: api,
        confirm: function (title, message, fn) { return ask(title, message, 'Delete', fn); },
        upload: function (path, form) {       // multipart: uploaded pictures (#283)
          return fetch('api/v1/' + path, { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRF-Token': csrf }, body: form })
            .then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) {
              if (!r.ok) throw new Error((d.error && d.error.message) || ('HTTP ' + r.status));
              return d;
            }); });
        },
        displays: function () { return layout.displays || []; },
        onChange: schedulePreview,
        say: function (t) { var s = $('pe-camstatus'); s.hidden = false; s.textContent = visible(t); if (camSay) clearTimeout(camSay); camSay = setTimeout(function () { s.textContent = ''; }, 8000); },
        show: function (display, camera, seconds, button) {
          button.disabled = true;
          api('POST', 'displays/' + encodeURIComponent(display) + '/command', { command: 'camera', camera: camera, seconds: seconds }).then(function () {
            button.disabled = false; var s = $('pe-camstatus'); s.hidden = false; s.textContent = visible('showing ' + camera + ' on ' + display + ' for ' + seconds + ' s');
          }, function (e) { button.disabled = false; var s = $('pe-camstatus'); s.hidden = false; s.textContent = visible('could not show it: ' + e.message); });
        },
      });
      return camUi;
    }
    function setKind(k) {
      pkind = k; $('page-form').dataset.kind = k; $('page-kind').value = k;
      $('pe-camform').hidden = k !== 'cameras'; $('pe-camstatus').hidden = k !== 'cameras'; $('pe-clockform').hidden = k !== 'clock';
      if (k === 'cameras') {
        camForm().show(pgfx && pgfx.scene === 'cameras' ? pgfx : null, pageLocked);
      }
      if (k === 'clock') clockForm().show(pgfx && pgfx.scene === 'clock' ? pgfx : null, pageLocked);
      $('pe-boardform').hidden = !isBoard(k);
      if (isBoard(k)) boardForm().show(k, pgfx && pgfx.scene === k ? pgfx : null, layout.widgets, pageLocked);
    }
    $('page-kind').addEventListener('change', function () {
      var k = $('page-kind').value;
      if (k === 'cameras' || k === 'clock' || isBoard(k)) { if (pgfx && pgfx.scene !== k) { $('page-kind').value = pkind; return; } setKind(k); }
      else setKind('boxes');  // pgfx stays: switching back shows the saved cameras again; only Save drops them
      schedulePreview();
    });
    function collectPage() {
      var g = gridNow();
      var doc = { grid: { cols: Number($('page-cols').value) || g.c, rows: Number($('page-rows').value) || g.r }, boxes: [] };
      if ($('page-title-in').value.trim()) doc.title = $('page-title-in').value.trim();
      var mc = Number($('page-mincols').value) || 0, mr = Number($('page-minrows').value) || 0;
      if (mc || mr) doc.min_size = { cols: mc || 1, rows: mr || 1 };
      if (Object.keys(pdef).length) doc.appearance = pdef;
      if (pkind === 'cameras') doc.graphics = camForm().collect();  // the camera form (camerapage.js) keeps keys it does not know
      else if (pkind === 'clock') doc.graphics = clockForm().collect();  // the clock form (clockpage.js) keeps zones, lamps, countdown
      else if (isBoard(pkind)) doc.graphics = boardForm().collect();
      else if (otherScene()) doc.graphics = pgfx;  // other graphics options (radar, D26) are edited in the YAML/API, kept as they are
      pbox.forEach(function (b) {
        var box = { widget: b.widget, at: b.at.slice() };
        if (b.title.trim()) box.title = b.title.trim();
        if (b.app && Object.keys(b.app).length) box.appearance = b.app;
        if (String(b.opt || '').trim()) { try { box.options = JSON.parse(b.opt); } catch (e) { throw new Error('options of box "' + b.widget + '" are not valid JSON'); } }
        doc.boxes.push(box);
      });
      return doc;
    }
    // #243: the preview is the text a text display shows, or the picture a graphics display shows (drawn by the server)
    var SCREENS = ['1920x1080', '1280x720', '800x480'], pvGfx = null;  // pvGfx: the picture now shown (null = text)
    function gfxMode() { return $('prev-mode').value === 'graphics'; }
    function screenOptions() {
      return (layout.displays || []).filter(function (d) { return d.screen; }).map(function (d) {
        return { value: 'display:' + d.id, label: (d.name || d.id) + ' (' + d.screen[0] + 'x' + d.screen[1] + ')' };
      }).concat(SCREENS.map(function (s) { return { value: s, label: s.replace('x', ' x ') }; }));
    }
    function screenBody() {
      var v = $('prev-screen').value;
      if (v.indexOf('display:') === 0) return { display: v.slice(8) };
      var p = v.split('x'); return { width: Number(p[0]), height: Number(p[1]) };
    }
    // the grid the layout rules are asked for: the picture's own in graphics mode
    function curSize() { return gfxMode() ? { cols: pvCols, rows: pvRows } : sizeBody($('prev-size').value); }
    function syncMode() {
      var g = gfxMode();
      $('prev-size-l').hidden = g; $('prev-screen-l').hidden = !g; $('prev-live-l').hidden = !g;
    }
    function showPicture(d) {
      var st = $('pe-stage'), img = $('preview-img');
      pvGfx = d && d.image ? d : null;
      st.classList.toggle('gfx', !!pvGfx); $('preview').hidden = !!pvGfx;
      if (!pvGfx) { if (img) img.remove(); return; }
      if (!img) {  // only there in graphics mode: the text preview never holds a picture
        img = el('img', { id: 'preview-img', 'class': 'pe-img', alt: 'the page as a graphics display shows it' });
        st.insertBefore(img, $('preview').nextSibling);
      }
      img.src = d.image;
      // the stage is the text grid (what the boxes are laid out on); the picture's spare pixels reach beyond it
      img.style.width = (100 * d.width / (d.cols * d.cell[0])) + '%';
      img.style.height = (100 * d.height / (d.rows * d.cell[1])) + '%';
    }
    // where the camera boxes go: the page's area of the text preview, or the camera scene's area in the picture
    function pageArea(d) {
      var st = $('pe-stage').style, l = 0, r = 0, t = 1 / pvRows, b = 1 / pvRows;
      if (pvGfx) {
        var w = d.cols * d.cell[0], h = d.rows * d.cell[1], a = d.region;
        l = a[0] / w; t = a[1] / h; r = 1 - (a[0] + a[2]) / w; b = 1 - (a[1] + a[3]) / h;
      }
      st.setProperty('--pv-left', (100 * l) + '%'); st.setProperty('--pv-right', (100 * r) + '%');
      st.setProperty('--pv-top', (100 * t) + '%'); st.setProperty('--pv-bot', (100 * b) + '%');
    }
    var previewSeq = 0;
    // camera pages (#334): the preview's placeholder tiles stay dimmed from a change until the preview for it is drawn,
    // so they never show other places than the boxes over them (the 300 ms wait plus the round trip)
    function pvStale(on) { $('pe-stage').classList.toggle('pv-stale', on && pkind === 'cameras'); }
    function schedulePreview() { if (pdrag) return; pvStale(true); if (pageTimer) clearTimeout(pageTimer); pageTimer = setTimeout(preview, 300); }
    function preview() {
      if (pdrag) return;  // the preview does not change under a drag; one refresh follows the drop
      var doc;
      try { doc = collectPage(); } catch (e) { pvStale(false); $('prev-info').textContent = visible(e.message); return; }
      var body = gfxMode() ? screenBody() : sizeBody($('prev-size').value);
      if (gfxMode()) { body.mode = 'graphics'; body.cameras = $('prev-live').checked ? 'live' : 'placeholder'; }
      body.page = doc; body.theme = $('prev-theme').value || null; if ($('page-id').value.trim()) body.page_id = $('page-id').value.trim();
      var seq = ++previewSeq;
      api('POST', 'pages/preview', body).then(function (d) {
        if (seq !== previewSeq) return;  // an answer to an older layout: a newer request is on its way (no stale boxes)
        pvCols = d.cols; pvRows = d.rows;
        var what = d.image ? d.width + 'x' + d.height + ' pixels (' + (d.scene === 'text' ? 'this page shows as text' : d.scene === 'boxes' ? 'text with pixel boxes' : d.scene + ' scene') +
          (d.cameras === 'placeholder' ? ', camera placeholders' : d.cameras === 'live' ? ', live camera pictures' : '') + '), ' : '';
        $('prev-info').textContent = visible(what + d.cols + 'x' + d.rows + ', theme ' + d.theme + (d.layout_problems && d.layout_problems.length ? ' - ' + d.layout_problems.join('; ') : ''));
        drawRuns($('preview'), d.lines, d.palette);
        showPicture(d);
        // the page's area is the preview without its header and footer rows: the camera boxes (#173) use it too
        pageArea(d);
        fit(); syncOverlay(); pvStale(false);
      }, function (e) { if (seq === previewSeq) { pvStale(false); $('prev-info').textContent = visible(e.message); } });
    }
    // the preview takes the room there is: the biggest font that keeps the whole page inside the box (no scroll bars)
    var fitLate = false;
    function fit() {
      if (pdrag) { fitLate = true; return; }  // the stage must not change size under a drag (the lifted box is placed in pixels); refitted at the drop
      var area = $('pe-fit'), pre = $('preview'), stage = $('pe-stage');
      var narrow = window.matchMedia && window.matchMedia('(max-width: 900px)').matches;
      var pad = 2 * parseFloat(getComputedStyle(area).paddingLeft || 0), aw = area.clientWidth - pad, ah = (narrow ? Math.round(window.innerHeight * 0.6) : area.clientHeight) - pad;  // room for the handles
      if (pvGfx) {  // the whole picture fits; the stage is its text grid
        if (!aw || !ah) return;
        var s = Math.min(aw / pvGfx.width, ah / pvGfx.height);
        stage.style.width = (s * pvGfx.cols * pvGfx.cell[0]) + 'px'; stage.style.height = (s * pvGfx.rows * pvGfx.cell[1]) + 'px';
        return;
      }
      if (!aw || !ah || !pre.firstChild) return;
      var f = 8;
      pre.style.fontSize = f + 'px';
      var rc = pre.getBoundingClientRect();
      if (!rc.width || !rc.height) return;
      f = Math.min(f * aw / rc.width, f * ah / rc.height, 24);
      for (var k = 0; k < 8; k++) {
        pre.style.fontSize = f + 'px'; rc = pre.getBoundingClientRect();
        if (rc.width <= aw + 0.5 && rc.height <= ah + 0.5) break;
        f *= 0.97;
      }
      stage.style.width = rc.width + 'px'; stage.style.height = rc.height + 'px';
    }
    if (window.ResizeObserver) new ResizeObserver(function () { fit(); }).observe($('pe-fit'));
    window.addEventListener('resize', fit);

    function editPage(o, kind) {
      var d = o ? o.doc : kind === 'cameras' || kind === 'clock' || isBoard(kind) ? { grid: { cols: 12, rows: 12 }, boxes: [] } : { grid: { cols: 12, rows: 12 }, boxes: [{ widget: 'problems', at: [0, 0, 12, 12] }] };
      pageLocked = !!(o && o.locked) || ro; pageStored = !!o; pwPageId = '';
      // a file-managed page opened before left the form's controls disabled (lockAll): start from enabled, the code
      // below disables what this page needs
      $('page-form').querySelectorAll('input,select,textarea,button').forEach(function (n) { n.disabled = false; });
      pgfx = d.graphics || null;
      // a page with another graphics scene (radar) keeps it untouched: no kind choice
      $('pe-kindrow').hidden = otherScene();
      $('page-title').textContent = visible(o ? 'Page ' + o.id + lockNote(o) : 'New page');
      var pu = $('page-usedby'); if (pu) { pu.textContent = ''; pu.hidden = !o; if (o) { pu.appendChild(document.createTextNode('Used by: ')); pu.appendChild(usedBy(o)); } }
      $('page-id').value = o ? o.id : ''; $('page-id').disabled = !!o || pageLocked;
      $('page-title-in').value = d.title || ''; $('page-cols').value = (d.grid || {}).cols || 12; $('page-rows').value = (d.grid || {}).rows || 12;
      $('page-mincols').value = (d.min_size || {}).cols || ''; $('page-minrows').value = (d.min_size || {}).rows || '';
      pdef = d.appearance && typeof d.appearance === 'object' ? JSON.parse(JSON.stringify(d.appearance)) : {}; buildPdef();
      pbox = (d.boxes || []).map(function (b) {
        var at = (b.at || [0, 0, 1, 1]).slice(); while (at.length < 4) at.push(0);
        return { widget: b.widget, at: at.map(Number), title: b.title || '', opt: b.options && Object.keys(b.options).length ? pretty(b.options) : '', app: b.appearance && typeof b.appearance === 'object' ? b.appearance : {} };
      });
      pundo = []; predo = []; psel = -1; pdrag = null; fitLate = false; $('pe-status').textContent = '';
      fillSelect($('prev-size'), sizeOptions(layout.displays), '240x67'); syncPvSize();
      fillSelect($('prev-theme'), themeOpts(true), '');
      $('prev-mode').value = 'text'; fillSelect($('prev-screen'), screenOptions(), '1920x1080'); $('prev-live').checked = false;
      syncMode(); showPicture(null);
      fillSelect($('pe-widget'), widgetNames(), widgetNames()[0]);
      fillSelect($('pe-newwidget'), widgetNames(), 'problems');
      $('pe-adv').open = false; $('preview').textContent = '';
      renderBoxes();
      undoButtons();
      $('page-form').dataset.locked = pageLocked ? 'yes' : 'no';
      var scene = (pgfx && pgfx.scene) || kind;
      setKind(scene === 'cameras' || scene === 'clock' || isBoard(scene) ? scene : 'boxes');
      lockAll($('page-form'));
      M.openBox($('page-box'), { wide: true, cls: 'modal-editor', onClose: function () { if (pageTimer) clearTimeout(pageTimer); pdrag = null; moveSeq++; },
        focus: function () { return $('page-id'); }, onEscape: escDeselect });
      preview();
    }
    // "New page" opens the chooser (templates/_newpage.html, #761); a tile with data-kind opens the editor ("" = boxes).
    // The template tile has none: templates.js opens its dialog; the chooser closes first (this handler is older).
    function chooserFilter() {
      var words = $('new-search').value.trim().toLowerCase().split(/\s+/).filter(Boolean), any = false;
      Array.prototype.forEach.call(document.querySelectorAll('#new-box .np-group'), function (g) {
        var shown = 0;
        Array.prototype.forEach.call(g.querySelectorAll('.np-tile'), function (t) {
          var hay = (g.querySelector('h3').textContent + ' ' + t.textContent).toLowerCase();
          t.hidden = !words.every(function (w) { return hay.indexOf(w) >= 0; });
          if (!t.hidden) shown++;
        });
        g.hidden = !shown; any = any || !!shown;
      });
      $('new-none').hidden = any;
    }
    $('page-new').addEventListener('click', function () {
      $('new-search').value = ''; chooserFilter();
      M.openBox($('new-box'), { wide: true, cls: 'np-modal', noError: true, dirty: function () { return false; },
        focus: function () { return $('new-search'); } });
    });
    $('new-search').addEventListener('input', chooserFilter);
    $('new-search').addEventListener('keydown', function (ev) {
      if (ev.key !== 'Enter') return;
      ev.preventDefault();
      var first = document.querySelector('#new-box .np-tile:not([hidden])'); if (first) first.click();
    });
    Array.prototype.forEach.call(document.querySelectorAll('#new-box .np-tile'), function (t) {
      t.addEventListener('click', function () {
        M.close($('new-box'), true);
        if (t.dataset.kind !== undefined) editPage(null, t.dataset.kind || undefined);
      });
    });
    $('page-cancel').addEventListener('click', function () { M.close($('page-box')); });
    $('pe-pick').addEventListener('change', function () { selectBox(Number($('pe-pick').value), true); });
    $('pe-deselect').addEventListener('click', function () { selectBox(-1, true); });
    // Esc in the editor first deselects the box (the dialog asks it through onEscape); then it closes the editor
    function escDeselect(ev) {
      if (pdrag) { endDrag(false); return true; }  // Esc during a drag cancels it
      if (pkind === 'cameras' && camUi && camUi.escape(ev)) return true;  // placing, a camera box drag or selection (#448)
      if (psel < 0 || /^(INPUT|TEXTAREA|SELECT)$/.test(ev.target.tagName)) return false;
      var d0 = $('pe-overlay').children[psel]; selectBox(-1, true);
      if (d0 && document.activeElement === d0) d0.blur();
      say('no box selected'); return true;
    }
    // a click on an empty part of the preview deselects
    $('pe-overlay').addEventListener('pointerdown', function (ev) { if (ev.target === $('pe-overlay') && psel >= 0) selectBox(-1, true); });
    // #560: what the selected box's widget is, what it needs, its options and a small server-drawn preview
    function widgetHelp() {
      var b = psel >= 0 ? pbox[psel] : null, w = b && layout.widgets.filter(function (x) { return x.widget === b.widget; })[0];
      var d = $('pe-whelp'); d.hidden = !w; $('pe-whelp-pre').hidden = true; $('pe-whelp-pre').textContent = '';
      if (!w) return;
      $('pe-whelp-about').textContent = visible(w.title + (w.about ? '. ' + w.about : ''));
      var need = w.source ? 'Reads source "' + w.source + '".' : 'Needs no particular source.';
      if (w.min) need += ' Smallest ' + w.min[0] + 'x' + w.min[1] + ' characters' + (w.default ? ', usual ' + w.default[0] + 'x' + w.default[1] : '') + '.';
      $('pe-whelp-needs').textContent = visible(need);
      var dl = $('pe-whelp-opts'), props = (w.options_schema && w.options_schema.properties) || {}; dl.textContent = '';
      Object.keys(props).forEach(function (k) {
        var p = props[k] || {};
        dl.appendChild(el('dt', { text: k + (p.type ? ' (' + (Array.isArray(p.type) ? p.type.join('|') : p.type) + ')' : '') }));
        dl.appendChild(el('dd', { text: visible(p.description || p.title || '') }));
      });
      if (!Object.keys(props).length) dl.appendChild(el('dd', { 'class': 'dim', text: 'No options.' }));
    }
    $('pe-whelp-prev').addEventListener('click', function () {
      var b = psel >= 0 ? pbox[psel] : null; if (!b) return;
      var box = { widget: b.widget, at: [0, 0, 40, 12] };
      if (String(b.opt || '').trim()) { try { box.options = JSON.parse(b.opt); } catch (e) { /* the preview shows the defaults */ } }
      var pre = $('pe-whelp-pre'); pre.hidden = false; pre.textContent = 'drawing...';
      api('POST', 'pages/preview', { page: { grid: { cols: 40, rows: 12 }, boxes: [box] }, cols: 40, rows: 14, theme: $('prev-theme').value || null }).then(function (d) {
        drawRuns(pre, d.lines, d.palette);
      }, function (e) { pre.textContent = visible(e.message || String(e)); });
    });
    $('pe-widget').addEventListener('change', function () {
      if (psel < 0) return; pushUndo(); pbox[psel].widget = $('pe-widget').value;
      if (pbox[psel].widget === 'note' && !String(pbox[psel].opt || '').trim()) pbox[psel].opt = '{"text": "Your text here"}';
      if (pbox[psel].widget === 'template' && !String(pbox[psel].opt || '').trim()) pbox[psel].opt = JSON.stringify({ text: TPL_DEFAULT });
      if (pbox[psel].widget === 'qr' && !String(pbox[psel].opt || '').trim()) pbox[psel].opt = '{"type": "url", "url": "https://example.com/"}';
      renderBoxes(); schedulePreview(); syncNote(); syncTpl(); syncQr(); syncGraph(); syncStrip(); syncOpts(); widgetHelp();
    });
    $('pe-collapse').addEventListener('change', function () {
      if (psel < 0) return; var o = optObject(pbox[psel]); if (o === null) return;
      pushUndo();
      if ($('pe-collapse').value === 'auto') o.collapse = 'auto'; else delete o.collapse;
      pbox[psel].opt = Object.keys(o).length ? JSON.stringify(o) : '';
      var r = $('page-boxes').querySelectorAll('tbody tr.box')[psel]; if (r) r.querySelector('input[aria-label="box options as JSON"]').value = pbox[psel].opt;
      schedulePreview();
    });
    $('pe-title').addEventListener('input', function () {
      if (psel < 0) return; pbox[psel].title = $('pe-title').value;
      var r = $('page-boxes').querySelectorAll('tbody tr.box')[psel]; if (r) r.querySelector('input[aria-label="box title"]').value = pbox[psel].title;
      var pk = $('pe-pick'); pk.options[psel].textContent = visible(boxName(psel)); syncOverlay(); schedulePreview();
    });
    [['pe-up', [0, -1], false], ['pe-down', [0, 1], false], ['pe-left', [-1, 0], false], ['pe-right', [1, 0], false],
     ['pe-wider', [1, 0], true], ['pe-narrower', [-1, 0], true], ['pe-taller', [0, 1], true], ['pe-shorter', [0, -1], true]].forEach(function (c) {
      $(c[0]).addEventListener('click', function (ev) { nudge(psel, c[1], c[2], ev.shiftKey ? 5 : 1); });
    });
    $('pe-remove').addEventListener('click', function () { if (psel >= 0) removeBox(psel); });
    $('pe-undo').addEventListener('click', undo);
    $('pe-redo').addEventListener('click', redo);
    // Ctrl/Cmd+Z undoes, Ctrl/Cmd+Shift+Z and Ctrl+Y redo (not while typing in a field: it has its own undo)
    $('page-form').addEventListener('keydown', function (ev) {
      if (!(ev.ctrlKey || ev.metaKey) || ev.altKey || /^(TEXTAREA|SELECT)$/.test(ev.target.tagName) || (ev.target.tagName === 'INPUT' && ev.target.type !== 'checkbox' && ev.target.type !== 'button')) return;
      var k = ev.key.toLowerCase();
      if (k === 'z' && !ev.shiftKey) { ev.preventDefault(); undo(); }
      else if ((k === 'z' && ev.shiftKey) || k === 'y') { ev.preventDefault(); redo(); }
    });
    $('box-add').addEventListener('click', function () {
      clearErr(); var doc; try { doc = collectPage(); } catch (e) { return err(e); }
      var widget = $('pe-newwidget').value || 'problems';
      api('POST', 'pages/layout', { op: 'add', page: doc, widget: widget }).then(function (d) {
        pushUndo(); pbox.push({ widget: d.box.widget, at: d.box.at, title: '', app: {}, opt: d.box.widget === 'note' ? '{"text": "Your text here"}' : d.box.widget === 'template' ? JSON.stringify({ text: TPL_DEFAULT }) : d.box.widget === 'qr' ? '{"type": "url", "url": "https://example.com/"}' : '' });
        psel = pbox.length - 1; renderBoxes(); schedulePreview();
        say('added ' + boxName(psel) + ' at ' + atText(pbox[psel].at));
        var dv = $('pe-overlay').children[psel]; if (dv) dv.focus();
      }, function (e) { say(e.message); err(e); });
    });
    function relayout(op, done, extra) {
      clearErr(); var doc; try { doc = collectPage(); } catch (e) { return err(e); }
      var before = snapshot();
      var body = curSize(); body.op = op; body.page = doc;
      Object.keys(extra || {}).forEach(function (k) { body[k] = extra[k]; });
      api('POST', 'pages/layout', body).then(function (d) {
        if (snapshot() !== before || d.at.length !== pbox.length) return say('the boxes changed meanwhile: try again');
        pushUndo(); d.at.forEach(function (a, i) { pbox[i].at = a; });
        renderBoxes(); schedulePreview();
        say(done + (typeof d.leftover === 'number' ? ' (' + d.leftover + ' of ' + (doc.grid.cols * doc.grid.rows) + ' cells left free)' : ''));
      }, function (e) { say(e.message); err(e); });
    }
    var ARRANGE_DONE = { keep: 'boxes arranged to fill the page (Undo brings the old layout back)',
      natural: 'every box at the size its widget prefers, packed (Undo brings the old layout back)',
      fill: 'boxes at their preferred size, grown into the free space (Undo brings the old layout back)' };
    $('pe-arrange').addEventListener('click', function () { var m = $('pe-sizes').value; relayout('arrange', ARRANGE_DONE[m], { sizes: m }); });
    $('pe-pack').addEventListener('click', function () { relayout('pack', 'boxes floated up (Undo brings the old layout back)'); });
    $('pe-fill').addEventListener('click', function () { relayout('fill', 'boxes grown into the free space next to them (Undo brings the old layout back)'); });
    $('pe-sizefit').addEventListener('click', function () {
      if (psel < 0) return;
      relayout('fit', 'box ' + boxName(psel) + ' sized to fit (Undo brings the old layout back)', { index: psel, gravity: floatOn() });
    });
    ['page-cols', 'page-rows'].forEach(function (id) { $(id).addEventListener('input', function () { syncOverlay(); infoLine(); schedulePreview(); }); });
    // the size the preview is rendered for also decides the minimum sizes of the boxes: take it from the choice at once
    function syncPvSize() {
      var v = $('prev-size').value, m = /^(\d+)x(\d+)$/.exec(v), dsp = v.indexOf('display:') === 0 ? layout.displays.filter(function (x) { return x.id === v.slice(8); })[0] : null;
      if (m) { pvCols = Number(m[1]); pvRows = Number(m[2]); } else if (dsp && dsp.size) { pvCols = dsp.size[0]; pvRows = dsp.size[1]; }
    }
    $('prev-size').addEventListener('change', function () {
      var v = $('prev-size').value, d = (layout.displays || []).filter(function (x) { return 'display:' + x.id === v; })[0];
      if (d && d.screen && d.mode === 'graphics') {  // a graphics display: show what it shows
        $('prev-mode').value = 'graphics'; $('prev-screen').value = v; syncMode();
      }
      syncPvSize(); schedulePreview();
    });
    $('prev-mode').addEventListener('change', function () {
      syncMode(); if (!gfxMode()) { showPicture(null); syncPvSize(); fit(); }
      schedulePreview();
    });
    $('prev-screen').addEventListener('change', schedulePreview);
    $('prev-live').addEventListener('change', schedulePreview);
    $('prev-theme').addEventListener('change', schedulePreview);
    $('prev-go').addEventListener('click', preview);
    // the server names the refused setting as boxes.<n from 0>[.at|widget|title|options...]: select that box and mark its
    // input in the Advanced table (the x/y/width/height numbers, the widget, the title or the options JSON)
    function pageErr(e) {
      var m = /^boxes\.(\d+)(?:\.(\w+))?/.exec(String((e && e.field) || '')), row = m && $('page-boxes').querySelectorAll('tbody tr.box')[Number(m[1])];
      err(e);
      if (!row) return;
      selectBox(Number(m[1]), true);
      var det = $('page-boxes').closest('details'); if (det) det.open = true;
      var ins = row.querySelectorAll('input, select'), k = m[2];
      markEl(k === 'at' ? ins[1] : k === 'widget' ? ins[0] : k === 'title' ? ins[5] : k === 'options' ? ins[6] : ins[0]);
      if (/\.options\.text$/.test(String(e.field)) && !$('pe-tpl').hidden) markEl($('pe-tpl-text'), e.message);  // #410: the template's text too
    }
    $('page-form').addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      var id = $('page-id').value.trim(); if (!id) return err(new Error('give the page a name'));
      var doc; try { doc = collectPage(); } catch (e) { return err(e); }
      movePending().then(function () { return api('PUT', 'pages/' + encodeURIComponent(id), doc); }).then(reload, pageErr);
    });
    // Apply: save and keep editing (the dialog stays open; the page list behind it is brought up to date)
    $('page-apply').addEventListener('click', function () {
      clearErr();
      var id = $('page-id').value.trim(); if (!id) return err(new Error('give the page a name'));
      var doc; try { doc = collectPage(); } catch (e) { return err(e); }
      var b = $('page-apply'); b.disabled = true;
      movePending().then(function () { return api('PUT', 'pages/' + encodeURIComponent(id), doc); }).then(function () {
        b.disabled = false; $('page-id').disabled = true; pageStored = true; syncQr();  // saved: from now on this is an existing page
        var o = layout.pages.filter(function (x) { return x.id === id; })[0];
        if (o) o.doc = doc; else layout.pages.push({ id: id, doc: doc, locked: false, origin: 'ui' });
        renderPageList(); M.rebase($('page-box'));
        say('saved ' + new Date().toLocaleTimeString() + ': the displays show it now');
      }, function (e) { b.disabled = false; pageErr(e); });
    });
    renderDashList(); renderPageList(); hashEdit(hashAtLoad);
    // issue #140: /pages?page=<id>&box=<n>#pages (links of the references lists) opens that page in the editor
    (function () {
      var q = new URLSearchParams(location.search), want = q.get('page');
      if (!want) return;
      var o = layout.pages.filter(function (x) { return x.id === want; })[0];
      if (!o) return;
      if (location.hash.split('&')[0] !== '#pages') location.hash = 'pages';
      editPage(o);
      var n = parseInt(q.get('box') || '', 10);
      if (n >= 1 && n <= pbox.length) selectBox(n - 1, true);
    })();
  }

  // ================= themes (M11) =================
  if (page === 'themes' && layout) {
    var themeLocked = false, themeTimer = null, ROLE_NAMES = Object.keys(layout.roles);
    var SLOT_NAMES = ['black', 'red', 'green', 'brown', 'blue', 'magenta', 'cyan', 'grey', 'dark grey', 'bright red', 'bright green', 'yellow', 'bright blue', 'bright magenta', 'bright cyan', 'white'];
    function renderThemeList() {
      var tb = $('themes').querySelector('tbody'); tb.textContent = '';
      layout.themes.forEach(function (o) {
        var sw = el('span', {}, (o.doc.palette || []).map(function (c) { var s = el('span', { 'class': 'swatch', title: c }); s.style.background = '#' + c; return s; }));
        tb.appendChild(mark(tr([o.id + (o.builtin ? ' (built in)' : '') + lockNote(o.builtin ? {} : o), sw, o.doc.lines || 'default',
          el('span', {}, [btn('Preview', function () { editTheme(o, true); }, 'act'), btn(o.builtin || o.locked || layout.readonly ? 'Copy' : 'Edit', function () { editTheme(o, false); }, 'act')].concat(o.builtin || o.locked || layout.readonly ? [] : [btn('Rename', function () { renameObj('themes', o.id, 'theme'); }, 'act'), btn('Delete', function () { delTheme(o); }, 'act')]))]),
          o, { lines: o.doc.lines || 'default' }));
      });
      menuCount('themes', layout.themes.length);
      sortList('themes', $('themes'), { filter: true, visible: rowText });
    }
    function delTheme(o) { ask('Delete theme', 'Delete ' + o.id + '?', 'Delete theme', function () { return api('DELETE', 'themes/' + encodeURIComponent(o.id)).then(reload, err); }); }
    function paletteInputs() { return Array.prototype.slice.call($('theme-palette').querySelectorAll('input[type=color]')); }
    function setPalette(pal) {
      var box = $('theme-palette'); box.textContent = '';
      pal.forEach(function (c, i) {
        var inp = el('input', { type: 'color', 'aria-label': 'palette entry ' + i + ' (' + SLOT_NAMES[i] + ')' }); inp.value = '#' + c;
        inp.addEventListener('input', scheduleThemePreview);
        box.appendChild(el('label', { 'class': 'inline' }, [inp, i + ' ' + SLOT_NAMES[i]]));
      });
    }
    function setRoles(roles) {
      var box = $('theme-roles'); box.textContent = '';
      ROLE_NAMES.forEach(function (r) {
        var sel = el('select', { 'data-role': r, 'aria-label': 'palette entry for role ' + r });
        sel.appendChild(el('option', { value: '', text: '(own)' }));
        for (var i = 0; i < (r === 'fill' ? 8 : 16); i++) sel.appendChild(el('option', { value: String(i), text: i + ' ' + SLOT_NAMES[i] }));
        sel.value = roles && roles[r] != null ? String(roles[r]) : '';
        sel.addEventListener('change', scheduleThemePreview);
        box.appendChild(el('label', {}, [r, sel]));
      });
    }
    function collectTheme() {
      var doc = { palette: paletteInputs().map(function (i) { return i.value.replace('#', ''); }) };
      if ($('theme-title-in').value.trim()) doc.title = $('theme-title-in').value.trim();
      var roles = {};
      $('theme-roles').querySelectorAll('select').forEach(function (s) { if (s.value !== '') roles[s.dataset.role] = Number(s.value); });
      if (Object.keys(roles).length) doc.roles = roles;
      if ($('theme-lines').value !== 'default') doc.lines = $('theme-lines').value;
      var dv = collect($('theme-def-form')), ap = {};
      Object.keys(dv).forEach(function (k) { ap[k.replace(/^tdef-/, '')] = dv[k]; });
      if (Object.keys(ap).length) doc.appearance = ap;
      return doc;
    }
    function scheduleThemePreview() { if (themeTimer) clearTimeout(themeTimer); themeTimer = setTimeout(themePreview, 300); }
    function themePreview() {
      var body = sizeBody($('prev-size').value); body.theme_doc = collectTheme();
      if ($('prev-page').value) body.page = $('prev-page').value;
      api('POST', 'themes/preview', body).then(function (d) {
        $('prev-info').textContent = visible(d.cols + 'x' + d.rows); drawRuns($('preview'), d.lines, d.palette);
      }, function (e) { $('prev-info').textContent = visible(e.message); });
    }
    function setThemeDefaults(ap) {  // #535: default border / title / fill of the boxes
      var form = $('theme-def-form'), sc = layout.defaults_schema; form.textContent = '';
      Object.keys(sc.properties).forEach(function (k) { form.appendChild(field('tdef-' + k, sc.properties[k], (ap || {})[k], false)); });
    }
    $('theme-def-form').addEventListener('change', scheduleThemePreview);
    function editTheme(o, viewOnly) {
      var own = o && !o.builtin && !o.locked;
      themeLocked = ro || (viewOnly && false);
      $('theme-title').textContent = visible(own ? 'Theme ' + o.id : (o ? 'New theme from ' + o.id : 'New theme'));
      $('theme-id').value = own ? o.id : ''; $('theme-id').disabled = !!own || themeLocked;
      var doc = o ? o.doc : layout.themes[0].doc;
      $('theme-title-in').value = own ? (doc.title || '') : '';
      fillSelect($('theme-base'), layout.themes.map(function (t) { return { value: t.id, label: t.id }; }), o ? o.id : 'dark16');
      fillSelect($('theme-lines'), layout.lines, doc.lines || 'default');
      setPalette(doc.palette); setRoles(doc.roles || {}); setThemeDefaults(doc.appearance);
      fillSelect($('prev-page'), [{ value: '', label: '(first page)' }].concat(layout.page_names.map(function (n) { return { value: n, label: n }; })), '');
      fillSelect($('prev-size'), sizeOptions(layout.displays), '160x45');
      $('theme-form').dataset.locked = themeLocked ? 'yes' : 'no'; lockAll($('theme-form'));
      M.openBox($('theme-box'), { wide: true }); themePreview();
    }
    $('theme-base').addEventListener('change', function () {
      var t = layout.themes.filter(function (x) { return x.id === $('theme-base').value; })[0];
      if (t) { setPalette(t.doc.palette); setRoles(t.doc.roles || {}); setThemeDefaults(t.doc.appearance); fillSelect($('theme-lines'), layout.lines, t.doc.lines || 'default'); themePreview(); }
    });
    ['theme-lines', 'prev-page', 'prev-size'].forEach(function (id) { $(id).addEventListener('change', scheduleThemePreview); });
    $('prev-go').addEventListener('click', themePreview);
    $('theme-new').addEventListener('click', function () { editTheme(null, false); });
    $('theme-cancel').addEventListener('click', function () { M.close($('theme-box')); });
    $('theme-form').addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      var id = $('theme-id').value.trim(); if (!id) return err(new Error('give the theme a name'));
      api('PUT', 'themes/' + encodeURIComponent(id), collectTheme()).then(reload, err);
    });
    renderThemeList();
  }

  // ================= schedules (M11) =================
  if (page === 'schedules' && layout) {
    var DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'], ro2 = layout.readonly, schedLocked = false;
    $('tz').textContent = visible(layout.timezone);
    function renderSchedList() {
      var tb = $('schedules').querySelector('tbody'); tb.textContent = '';
      layout.schedules.forEach(function (o) {
        var d = o.doc;
        tb.appendChild(mark(tr([o.id + lockNote(o), (d.displays || []).join(', ') || 'all', (d.days || DAYS).join(' '), d.start, d.end, setSummary(d.set),
          el('span', {}, [btn(o.locked || ro2 ? 'View' : 'Edit', function () { editSched(o); }, 'act')].concat(o.locked || ro2 ? [] : [btn('Rename', function () { renameObj('schedules', o.id, 'schedule'); }, 'act'), btn('Delete', function () { ask('Delete schedule', 'Delete ' + o.id + '?', 'Delete schedule', function () { return api('DELETE', 'schedules/' + encodeURIComponent(o.id)).then(reload, err); }); }, 'act')]))]),
          o, { displays: (d.displays || []).join(', ') || 'all', start: d.start || '', end: d.end || '' }));
      });
      if (!layout.schedules.length) tb.appendChild(el('tr', {}, [el('td', { colspan: 7, 'class': 'empty', text: 'no schedules yet' })]));
      menuCount('schedules', layout.schedules.length);
      sortList('schedules', $('schedules'), { filter: true, visible: rowText });
    }
    function checks(box, names, labelOf, chosen) {
      box.textContent = '';
      names.forEach(function (n) {
        var cb = el('input', { type: 'checkbox', value: n, 'aria-label': labelOf(n) }); cb.checked = chosen.indexOf(n) >= 0;
        box.appendChild(el('label', {}, [cb, labelOf(n)]));
      });
    }
    function chosenOf(box) { return Array.prototype.slice.call(box.querySelectorAll('input:checked')).map(function (c) { return c.value; }); }
    function editSched(o) {
      var d = o ? o.doc : { start: '23:00', end: '07:00', set: { screen: 'off' } }, set = d.set || {};
      schedLocked = !!(o && o.locked) || ro2;
      $('sched-title').textContent = visible(o ? 'Schedule ' + o.id + lockNote(o) : 'New schedule');
      $('sched-id').value = o ? o.id : ''; $('sched-id').disabled = !!o || schedLocked;
      $('sched-title-in').value = d.title || ''; $('sched-start').value = d.start; $('sched-end').value = d.end;
      checks($('sched-displays'), layout.displays.map(function (x) { return x.id; }), function (n) { return n; }, d.displays || []);
      checks($('sched-days'), DAYS, function (n) { return n; }, d.days || DAYS);
      $('set-screen').value = set.screen === true || set.screen === 'on' ? 'on' : set.screen === false || set.screen === 'off' ? 'off' : '';
      fillSelect($('set-dashboard'), [{ value: '', label: '(unchanged)' }].concat(layout.dashboards.map(function (n) { return { value: n, label: n }; })), set.dashboard || '');
      fillSelect($('set-page'), [{ value: '', label: '(unchanged)' }].concat(layout.pages.map(function (n) { return { value: n, label: n }; })), set.page || '');
      fillSelect($('set-theme'), [{ value: '', label: '(unchanged)' }].concat(layout.themes.map(function (n) { return { value: n, label: n }; })), set.theme || '');
      $('set-rotate').value = set.rotate == null ? '' : String(set.rotate); $('set-flash').value = set.flash == null ? '' : String(set.flash); keepSaver($('set-screensaver'), set.screensaver || '');
      $('set-night').value = set.night || ''; $('set-brightness').value = set.brightness == null ? '' : set.brightness;
      $('sched-form').dataset.locked = schedLocked ? 'yes' : 'no'; lockAll($('sched-form'));
      M.openBox($('sched-box'));
    }
    $('sched-new').addEventListener('click', function () { editSched(null); });
    (function schedLink() {   // schedules#schedule=<id> (the chips of the Pages list): open that schedule's editor
      var m = /^#schedule=([^&]+)/.exec(location.hash || ''); if (!m) return;
      var id; try { id = decodeURIComponent(m[1]); } catch (e) { return; }
      var o = layout.schedules.filter(function (x) { return x.id === id; })[0];
      history.replaceState(null, '', location.pathname + location.search);
      if (o) editSched(o);
    })();
    $('sched-cancel').addEventListener('click', function () { M.close($('sched-box')); });
    $('sched-form').addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      var id = $('sched-id').value.trim(); if (!id) return err(new Error('give the schedule a name'));
      var set = {};
      if ($('set-screen').value) set.screen = $('set-screen').value;
      ['dashboard', 'page', 'theme'].forEach(function (k) { if ($('set-' + k).value) set[k] = $('set-' + k).value; });
      ['rotate', 'flash'].forEach(function (k) { if ($('set-' + k).value) set[k] = $('set-' + k).value === 'true'; });
      if ($('set-screensaver').value) set.screensaver = $('set-screensaver').value;
      if ($('set-night').value) set.night = $('set-night').value;
      if ($('set-brightness').value.trim()) set.brightness = Number($('set-brightness').value);
      if (!Object.keys(set).length) return err(new Error('choose at least one thing for the schedule to set (screen, dashboard, page, theme, rotation, flashing, screensaver, night look or brightness)'));
      var doc = { start: $('sched-start').value, end: $('sched-end').value, set: set };
      if ($('sched-title-in').value.trim()) doc.title = $('sched-title-in').value.trim();
      var ds = chosenOf($('sched-displays')); if (ds.length) doc.displays = ds;
      var days = chosenOf($('sched-days')); if (days.length && days.length < 7) doc.days = days;
      api('PUT', 'schedules/' + encodeURIComponent(id), doc).then(reload, err);
    });
    function renderWhy(d) {
      var box = $('why'); box.textContent = '';
      d.displays.forEach(function (x) {
        var rows = Object.keys(x.properties).map(function (k) {
          var p = x.properties[k], v = p.value === true ? 'on' : p.value === false ? 'off' : (p.value == null ? '(as assigned)' : p.value);
          return tr([k, v, p.set_by || 'baseline', p.at ? when(p.at) : '-']);
        });
        var t = el('table', {}, [el('thead', {}, [el('tr', {}, ['Property', 'Now', 'Set by', 'When'].map(function (h) { return el('th', { text: h }); }))]), el('tbody', {}, rows)]);
        var tl = (x.today || []).map(function (e) { return new Date(e.at * 1000).toLocaleTimeString([], tzOpt({ hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })) + ' ' + e.kind + ' ' + e.schedule + (e.kind === 'start' ? ' (' + setSummary(e.set) + ')' : ' (back to baseline)'); });
        box.appendChild(el('h3', { text: x.display + (x.schedules_on ? '' : ' (schedules switched off)') }));
        box.appendChild(timelineEl(x, function (id) { var o = layout.schedules.filter(function (z) { return z.id === id; })[0]; return o ? { onclick: function () { editSched(o); } } : null; }));
        box.appendChild(t);
        box.appendChild(el('p', { 'class': 'dim', text: 'Active now: ' + (x.active.join(', ') || 'none') + '. Today: ' + (tl.join('; ') || 'nothing') }));
      });
      if (!d.displays.length) box.textContent = 'no displays yet';
    }
    api('GET', 'schedules/status').then(renderWhy, function (e) { $('why').textContent = visible(e.message); });
    renderSchedList();
  }

  // ================= displays: assign, rename (Open = the browser view following the display) =================
  var dd = json('display-data');
  if (page === 'displays' && dd) {
    var assignFor = null;
    var PAL = 16;
    // the "More" menu of a row: one open at a time, closed by a click elsewhere or on one of its buttons
    document.addEventListener('click', function (ev) {
      document.querySelectorAll('#displays details.menu[open]').forEach(function (m) {
        if (!m.contains(ev.target) || (ev.target.closest && ev.target.closest('.menu-list button'))) m.open = false;
      });
    });
    document.addEventListener('keydown', function (ev) {
      if (ev.key !== 'Escape') return;
      document.querySelectorAll('#displays details.menu[open]').forEach(function (m) { m.open = false; m.querySelector('summary').focus(); });
    });
    // issue #146: a sample drawn on the cell grid of each font (letters approximated with DejaVu Sans Mono on the server)
    var fontOpts = [];
    function previewUrl(f) { return 'api/v1/fonts/' + encodeURIComponent(f) + '/preview.png?theme=' + encodeURIComponent($('assign-theme').value || ''); }
    function gridText(f) { var g = f.grids || {}; return Object.keys(g).map(function (k) { return k + ': ' + g[k][0] + 'x' + g[k][1]; }).join(', '); }
    function showPreview() {
      var f = $('assign-font').value, box = $('font-preview-box'), img = $('font-preview');
      var o = fontOpts.filter(function (x) { return x.file === f; })[0];
      box.hidden = !fontOpts.length; $('font-compare').hidden = !fontOpts.length;
      if (!f || !o) { img.hidden = true; $('font-preview-note').textContent = fontOpts.length ? 'Choose a font to see a sample.' : ''; return; }
      img.hidden = false; img.alt = 'Sample of console font ' + f;
      img.onload = function () { var z = Number($('font-zoom').value); img.style.width = img.naturalWidth * z + 'px'; img.style.height = img.naturalHeight * z + 'px'; };
      img.src = previewUrl(f);
      $('font-preview-note').textContent = visible('Cells ' + (o.cell ? o.cell[0] + 'x' + o.cell[1] : '?') + ' px, grid at ' + gridText(o) + (o.preview_exact ? '. Drawn from the font\'s own bitmaps (bundled Terminus), as the console shows it.' : '. Approximation: this font is not on the server, so the cell size, grid and colours are exact but the letter shapes are drawn with DejaVu Sans Mono.'));
    }
    // issue #359: today's schedule windows of this display; a bar opens the schedule in the editor on the Schedules page
    function showTimeline(id) {
      var box = $('assign-tl'); if (!box) return; box.textContent = '';
      api('GET', 'schedules/status').then(function (d) {
        if (assignFor !== id) return;
        var x = d.displays.filter(function (z) { return z.display === id; })[0]; box.textContent = '';
        // following the link leaves the page: the dialog asks first when its form has unsaved changes
        if (x) box.appendChild(timelineEl(x, function (sid) {
          var href = 'schedules#schedule=' + encodeURIComponent(sid);
          return { href: href, onclick: function (ev) {
            if (ev.button !== 0 || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.altKey) return;   // a new tab leaves the dialog alone
            ev.preventDefault();
            M.close($('assign-box')).then(function (closed) { if (closed) location.href = href; });
          } };
        }));
      }, function () { /* the timeline is a hint only */ });
    }
    $('assign-font').addEventListener('change', showPreview);
    $('assign-theme').addEventListener('change', showPreview);
    $('font-zoom').addEventListener('change', function () { var img = $('font-preview'); if (img.naturalWidth) { var z = Number(this.value); img.style.width = img.naturalWidth * z + 'px'; img.style.height = img.naturalHeight * z + 'px'; } });
    $('font-compare').addEventListener('click', function () {
      var grid = el('div', { class: 'font-compare' });
      fontOpts.forEach(function (o) {
        var img = el('img', { src: previewUrl(o.file), alt: 'Sample of ' + o.file });
        grid.appendChild(el('figure', {}, [el('div', {}, [img]), el('figcaption', { text: o.file + (o.cell ? ' (' + o.cell[0] + 'x' + o.cell[1] + ' px)' : '') + (o.grid ? ', ' + o.grid[0] + 'x' + o.grid[1] + ' on this display' : '') + ' - ' + gridText(o) + (o.preview_exact ? '' : ' (approximation)') })]));
      });
      var foot = el('div', {}, [el('button', { type: 'button', text: 'Close' })]);
      var m = M.open({ title: 'Console fonts compared', body: grid, footer: foot, wide: true, dirty: function () { return false; } });
      foot.querySelector('button').addEventListener('click', function () { M.close(m, true); });
    });
    $('font-try').addEventListener('click', function () {
      var f = $('assign-font').value;
      if (!f) { $('assign-font-info').textContent = 'choose a font first'; return; }
      $('font-try').disabled = true;
      api('POST', 'displays/' + encodeURIComponent(assignFor) + '/command', { command: 'font_test', font: f, seconds: 10 }).then(function () {
        $('assign-font-info').textContent = visible('showing ' + f + ' on the display for 10 seconds; Save keeps it');
        setTimeout(function () { $('font-try').disabled = false; }, 10000);
      }, function (e) { $('font-try').disabled = false; $('assign-font-info').textContent = visible(e.message); });
    });
    document.addEventListener('click', function (ev) {
      var b = ev.target.closest && ev.target.closest('#displays button.act'); if (!b) return;
      var act = b.dataset.act, id = b.closest('tr').dataset.id, info = dd.displays[id] || {};
      if (act !== 'rename' && act !== 'assign') return;
      ev.stopImmediatePropagation();  // app.js handles the other buttons
      if (act === 'rename') {
        M.prompt({ title: 'Rename display', label: 'New name for this display', value: info.name || id, confirmText: 'Rename', maxlength: 40 }).then(function (n) {
          if (n && n !== info.name) api('PATCH', 'displays/' + encodeURIComponent(id), { name: n }).then(reload, err);
        });
      } else if (act === 'assign') {
        assignFor = id; var box = $('assign-pages'); box.textContent = '';
        dd.pages.forEach(function (p) {
          var cb = el('input', { type: 'checkbox', value: p }); cb.checked = (info.pages || []).indexOf(p) >= 0;
          box.appendChild(el('label', {}, [cb, p]));
        });
        if (!dd.pages.length) box.textContent = 'there are no pages yet';
        $('assign-rotate').value = info.rotate || '';
        fillSelect($('assign-dashboard'), [{ value: '', label: '(none: its own pages)' }].concat(dd.dashboards.map(function (n) { return { value: n, label: n }; })), info.dashboard || '');
        fillSelect($('assign-theme'), [{ value: '', label: '(the dashboard\'s)' }].concat(dd.themes.map(function (n) { return { value: n, label: n }; })), info.theme || '');
        ownPagesState();
        $('assign-schedules').checked = info.schedules !== false;
        showTimeline(id);
        var fo = info.fonts || { options: [] }, fopts = [{ value: '', label: '(leave the device\'s font)' }];
        fo.options.forEach(function (f) { fopts.push({ value: f.file, label: f.file + (f.grid ? ' -> ' + f.grid[0] + 'x' + f.grid[1] : '') }); });
        fillSelect($('assign-font'), fopts, info.font || '');
        fontOpts = fo.options; showPreview();
        $('assign-font').disabled = !fo.can_change && !info.font;
        $('font-try').disabled = !fo.can_change || !info.connected;
        $('font-try').title = info.connected ? 'show this font on the display for 10 seconds, then go back' : 'the display is not connected';
        $('assign-font-info').textContent = visible(fo.options.length ? 'now ' + (fo.current || '?') + ' (the grid is for this display\'s resolution)' : 'the device has not reported fonts: connect it with the client of this version');
        var gx = info.graphics || {};
        $('assign-mode').value = info.mode === 'graphics' ? 'graphics' : 'text';
        $('assign-night').value = info.night === 'red' ? 'red' : 'off';
        $('assign-bright').value = info.brightness && info.brightness !== 100 ? info.brightness : '';
        ['assign-night', 'assign-bright'].forEach(function (k) { $(k).dataset.was = $(k).value; });
        var lk = info.effective || {}, lookNow = [];
        if (lk.night !== undefined && lk.night !== (info.night || 'off')) lookNow.push('night look ' + lk.night);
        if (lk.brightness !== undefined && lk.brightness !== (info.brightness || 100)) lookNow.push('brightness ' + lk.brightness + ' %');
        $('assign-look-info').textContent = visible(lookNow.length ? ' Now ' + lookNow.join(' and ') + ' by a command or a schedule; saving a change here replaces it.' : '');
        $('assign-messages').value = info.messages || 'banner';
        $('assign-bell').value = info.bell || 'off';
        var sv = info.screensaver || {};
        keepSaver($('assign-ss-style'), sv.style || 'off');
        ssOptBuild(sv.options);
        $('assign-ss-after').value = sv.style && sv.style !== 'off' ? sv.after : '';
        $('assign-ss-fps').value = sv.style && sv.style !== 'off' && sv.fps !== 5 ? sv.fps : '';
        $('assign-ss-kb').value = sv.style && sv.style !== 'off' && sv.max_kbytes !== 32 ? sv.max_kbytes : '';
        $('assign-ss-speed').value = sv.speed && sv.speed !== 'normal' ? sv.speed : '';
        $('assign-ss-speed').dataset.pixelFps = sv.pixel_fps && sv.pixel_fps !== 30 ? sv.pixel_fps : '';   // no field: kept as set
        ssPixelNote();
        var ssOn = sv.style && sv.style !== 'off', ssInt = sv.interrupt_on || ['problem', 'message', 'key'];
        $('assign-ss-resume').value = ssOn && sv.resume_after ? sv.resume_after : '';
        $('assign-ss-every').value = ssOn && sv.every ? sv.every : '';
        ['problem', 'message', 'key'].forEach(function (k) { $('assign-ss-int-' + k).checked = ssInt.indexOf(k) >= 0; });
        $('assign-ss-heavy').checked = !!sv.allow_heavy;
        $('assign-ss-with').checked = !!sv.with_problems;
        $('assign-ss-acked').checked = !!(sv.blocked_by && sv.blocked_by.indexOf('acked') >= 0);
        keepPlaylist($('assign-ss-heavy').parentNode, sv.playlist || []);
        Array.prototype.forEach.call(document.querySelectorAll('.assign-ss-pl'), function (c) { c.checked = !!(sv.playlist && sv.playlist.indexOf(c.value) >= 0); });
        $('assign-ss-preview').dataset.id = info.id;
        $('assign-ss-pic').hidden = true; $('assign-ss-pic').textContent = '';
        $('assign-ss-img').hidden = $('assign-ss-imgnote').hidden = true;
        delete $('assign-ss-pstyle').dataset.touched;
        if (sv.style && sv.style !== 'off' && sv.style !== 'random') keepSaver($('assign-ss-pstyle'), sv.style);
        var ssn = (info.effective && info.effective.screensaver) || null;
        $('assign-ss-info').textContent = visible('0 minutes = only by a schedule or a command (MQTT select, API). A problem, a message or any key ends it at once (unless unticked under Ends on). The time stays on a status line.' +
          (ssn && ssn.style !== 'off' ? ' Now: ' + (ssn.showing ? 'showing ' + ssn.style : 'not showing (' + ({ problem: 'something needs attention', message: 'a message is showing', key: 'the keyboard is in use', other: 'the display is busy or its screen is off', waiting: 'waiting for the quiet time', not_connected: 'not connected', failed: 'it failed on this session', not_installed: 'this saver is not installed on the server', no_page: 'there is no such page', page_unfit: 'this display cannot show the page' }[ssn.reason] || ssn.reason) + ')') + '.' : ''));
        var bp = info.bell_pattern || {}, bpDef = { count: 3, every: 60, max: 10 };
        ['count', 'every', 'max'].forEach(function (k) { $('assign-bp-' + k).value = bp[k] != null && bp[k] !== bpDef[k] ? bp[k] : ''; });
        var bq = info.bell_quiet || {};
        $('assign-bq-from').value = bq.from || ''; $('assign-bq-to').value = bq.to || ''; $('assign-bq-mode').value = bq.mode || 'off';
        var eq = (info.effective && info.effective.bell_quiet) || null, ov = (info.effective && info.effective.bell_quiet_override) || [];
        $('assign-bq-info').textContent = visible(ov.length
          ? 'Quiet hours in force now: ' + (eq ? eq.from + ' to ' + eq.to + ', ' + (eq.mode === 'once' ? 'once only' : 'no bell') : 'none')
            + '. Overridden by a command (MQTT): ' + ov.join(', ') + '. Drop the override under Control, or save a change here to replace it.'
          : (eq ? 'Quiet hours in force: ' + eq.from + ' to ' + eq.to + ' (server time zone).' : ''));
        var lockNow = !!(info.effective && info.effective.lock_vt !== undefined ? info.effective.lock_vt : info.lock_vt);
        $('assign-lockvt').checked = lockNow; $('assign-lockvt').dataset.was = lockNow ? '1' : '';
        var cl = info.console_lock || {}, lockTxt = 'Off (the default): Ctrl-Alt-F2 gives a login prompt for recovery at the device, Ctrl-Alt-F1 brings the dashboard back.';
        if (lockNow !== !!info.lock_vt) lockTxt += ' Now ' + (lockNow ? 'locked' : 'allowed') + ' by a command (MQTT); saving a change here replaces it.';
        if (cl.owned && !cl.supported) lockTxt += ' This client is older than the setting: it locks switching unless its client.conf says lock_vt = no (update it).';
        else if (cl.local) lockTxt += ' On the device: ' + (cl.locked ? 'locked' : 'allowed') + ' by lock_vt in its client.conf, which wins over this setting.';
        else if (cl.locked !== null && cl.locked !== undefined) lockTxt += ' On the device at its last report: ' + (cl.locked ? 'locked' : 'allowed') + '.';
        $('assign-lockvt-info').textContent = visible(lockTxt);
        var motNow = info.effective && info.effective.motion !== undefined ? !!info.effective.motion : info.motion !== false;
        $('assign-motion').checked = motNow; $('assign-motion').dataset.was = motNow ? '1' : '';
        $('assign-motion-info').textContent = visible('On (the default): pixel boxes that move (wind, rain) animate on a graphics display. Off: still pictures, less traffic.'
          + (motNow !== (info.motion !== false) ? ' Now ' + (motNow ? 'on' : 'off') + ' by a command (MQTT); saving a change here replaces it.' : ''));
        $('assign-jitter').checked = !!info.jitter;
        $('assign-games').checked = info.games === 'on';
        hdrFill('assign', info.header);
        $('assign-fps').value = info.fps && info.fps !== 15 ? info.fps : '';
        $('assign-bw').value = info.bandwidth && info.bandwidth !== 500 ? info.bandwidth : '';
        $('assign-gfx-info').textContent = visible(
          (gx.capable ? 'This display can draw pixels (' + gx.size[0] + 'x' + gx.size[1] + ', ' + gx.format + ').'
            : 'This display cannot draw pixels' + (gx.error ? ' (' + gx.error + ')' : ' (no framebuffer reported: connect it with the client of this version, group video)') + ': it keeps showing text.')
          + (gx.server_can === false ? ' This server has no Pillow: graphics pages stay text.' : '')
          + (gx.active && gx.stats ? ' Showing now: ' + gx.stats.fps + ' fps, ' + gx.stats.frames + ' pictures, ' + Math.round(gx.stats.bytes / 1000) + ' kB, ' + gx.stats.skipped + ' skipped.' : '')
          + (gx.active && gx.stats && gx.stats.slow ? ' The server could not keep up with the radar sweep and lowered the rate: turning the sweep off (s on the display, or sweep: false on the radar page) or a lower fps saves CPU.' : '')
          + ' About 450 kB/s (38 GB a day) while a graphics page shows at 15 fps.');
        var kb = info.keyboard || {};
        $('kb-mode').value = kb.mode || 'navigate'; $('kb-hints').value = kb.hints || 'auto';
        $('kb-idle').value = kb.idle && kb.idle !== 60 ? kb.idle : ''; $('kb-hold').value = kb.hold !== undefined && kb.hold !== 300 ? kb.hold : '';
        $('kb-wake-for').value = kb.wake_for !== undefined && kb.wake_for !== 600 ? kb.wake_for : '';
        $('kb-wake').checked = kb.wake !== false;
        fillSelect($('kb-dashboards'), dd.dashboards.map(function (n) { return { value: n, label: n }; }), '');
        Array.prototype.forEach.call($('kb-dashboards').options, function (o) { o.selected = (kb.dashboards || []).indexOf(o.value) >= 0; });
        $('kb-goto').value = kb.goto_key || '';
        kbKeys = KeyTable($('kb-keys'), kb.keys, { pages: kbPages, dashboards: dd.dashboards }); kbGotoWarn();
        $('kb-info').textContent = visible(
          (kb.client_known ? (kb.capable ? 'This display\'s client can send keys.' : 'Client too old for keyboard support: update the client on the device.') : 'The display has not connected yet.')
          + (kb.last_key ? ' Last key received ' + new Date(kb.last_key * 1000).toLocaleString() + '.' : ' No key received in this session.'));
        $('assign-title').textContent = visible((info.name || id) + ': settings' + (info.too_small && info.too_small.length ? ' (too small for: ' + info.too_small.map(function (t) { return t.page + ' ' + t.needs[0] + 'x' + t.needs[1]; }).join(', ') + ')' : ''));
        dlgOpen(id);
        M.openBox($('assign-box'), { wide: true, onClose: dlgClosed });
        dlgBase();
      }
    }, true);
    // the own pages count only without a dashboard: say so and dim them (they stay editable and are saved)
    function ownPagesState() {
      var dash = !!$('assign-dashboard').value;
      $('assign-own').classList.toggle('muted', dash); $('assign-own-note').hidden = !dash;
    }
    $('assign-dashboard').addEventListener('change', ownPagesState);
    // "New dashboard from a template" (#144): the pages and the dashboard are created at once, the choice is saved with
    // the dialog's Save; the page is reloaded when the dialog closes, so that the lists show them
    var tplCreated = false;
    if ($('assign-newtpl')) $('assign-newtpl').addEventListener('click', function () {
      window.TTYTemplates.open(function (made) {
        var name = made.dashboards[0];
        tplCreated = true;
        if (!dd.pages.length) $('assign-pages').textContent = '';   // was "there are no pages yet"
        made.pages.forEach(function (p) {
          dd.pages.push(p);
          $('assign-pages').appendChild(el('label', {}, [el('input', { type: 'checkbox', value: p }), p]));
        });
        dd.dashboards.push(name);
        layout.dashboards.push({ id: name, doc: { pages: made.pages } });
        [$('assign-dashboard'), $('kb-dashboards')].forEach(function (s) { s.appendChild(el('option', { value: name, text: name })); });
        $('assign-dashboard').value = name;
        $('assign-dashboard').dispatchEvent(new Event('change', { bubbles: true }));
        $('assign-newtpl-info').textContent = visible('Created ' + name + ' (' + made.pages.length + (made.pages.length === 1 ? ' page' : ' pages') + '). Save to show it on this display.');
      });
    });
    var ssPixelNote = function () {     // which styles a graphics display draws in pixels (#793)
      var st = $('assign-ss-style').value, px = ['rain', 'starfield', 'wireframe', 'bounce', 'clock', 'fireworks', 'snow',
        'life', 'pipes', 'maze', 'aquarium', 'flyby', 'boids', 'polylines', 'ant', 'sort', 'fire', 'plasma', 'scribe', 'orb'];
      $('assign-ss-pixels').textContent = st === 'off' ? '' : st.indexOf('page:') === 0 ? 'Shows that page, streamed like any page (in pixels where the page has graphics), with the time on a status line. Frame rate and bandwidth are those of the display; the fields above for text savers do not apply.' : st === 'random' ? 'In graphics mode the display draws all built-in styles in pixels; savers of your own stay text.' :
        px.indexOf(st) >= 0 ? 'A display in graphics mode draws this one in pixels (frame rate and bandwidth cap apply to text only).' : 'This one is always drawn as text.';
    };
    $('assign-ss-style').addEventListener('change', ssPixelNote);
    // #89: the options of external savers, a form made from each one's schema (the same generator as the source forms)
    var ssOptSchemas = JSON.parse(($('assign-ss-options') || { dataset: {} }).dataset.savers || '{}'), ssOptStored = {};
    function ssOptBuild(stored) {
      var host = $('assign-ss-options');
      ssOptStored = stored || {}; host.textContent = '';
      Object.keys(ssOptSchemas).forEach(function (style) {
        var sc = ssOptSchemas[style], has = ssOptStored[style] || {};
        var det = el('details', { 'data-saver': style }, [el('summary', { text: 'Options of ' + sc.title })]);
        Object.keys(sc.properties).forEach(function (k) {
          var spec = Object.assign({ title: k }, sc.properties[k]);
          det.appendChild(field('ss-' + style + '-' + k, spec, has[k], false));
        });
        det.open = style === $('assign-ss-style').value;
        host.appendChild(det);
      });
    }
    function ssOptOf(style) {   // what the form holds for one saver, under the option names
      var det = $('assign-ss-options').querySelector('details[data-saver="' + style + '"]');
      if (!det) return undefined;
      var got = collect(det), out = {}, cut = ('ss-' + style + '-').length;
      Object.keys(got).forEach(function (k) { out[k.slice(cut)] = got[k]; });
      return out;
    }
    function ssOptAll() {   // the stored options of savers that are not installed stay as they are
      var all = Object.assign({}, ssOptStored);
      Object.keys(ssOptSchemas).forEach(function (style) { all[style] = ssOptOf(style); });
      return all;
    }
    $('assign-ss-style').addEventListener('change', function () {
      var det = $('assign-ss-options').querySelector('details[data-saver="' + this.value + '"]');
      if (det) det.open = true;
    });
    $('assign-ss-preview').addEventListener('click', function () {
      var id = this.dataset.id, pic = $('assign-ss-pic'), st = $('assign-ss-style').value, ps = $('assign-ss-pstyle');
      if (st !== 'off' && st !== 'random' && !ps.dataset.touched) keepSaver(ps, st);  // follow the style until one is picked here
      var body = { style: ps.value, theme: $('assign-theme').value || null, display: id, options: ssOptOf(ps.value),
        mode: $('assign-mode').value };
      function draw(d) {   // a display in graphics mode draws most savers itself: show that picture, not the text (#89)
        var img = $('assign-ss-img'), note = $('assign-ss-imgnote'), px = d.pixel;
        pic.hidden = !!px; img.hidden = note.hidden = !px;
        if (!px) { img.removeAttribute('src'); drawRuns(pic, d.lines, d.palette); return; }
        img.src = px.src;
        note.textContent = 'A still of what the display draws in graphics mode.' +
          (px.exact ? '' : ' Shown in the default colours: the display uses those of its theme.');
      }
      api('POST', 'screensaver/preview', body).then(draw, function () {  // a display that has not reported a size: a usual one
        body.display = undefined; body.cols = 120; body.rows = 33;
        api('POST', 'screensaver/preview', body).then(draw, err);
      });
    });
    $('assign-ss-pstyle').addEventListener('change', function () { this.dataset.touched = '1'; });
    var kbKeys = null;
    // the key that opens the page list here: this display's own, else its dashboard's
    function kbGotoWarn() {
      var dash = $('assign-dashboard').value, o = dash ? layout.dashboards.filter(function (x) { return x.id === dash; })[0] : null;
      var own = normKey($('kb-goto').value.trim()), g = own || normKey((o && o.doc.goto_key) || '');
      var clash = g && g !== 'G' && kbKeys && kbKeys.keys().some(function (k) { return normKey(k) === g; });
      // the display's own go-to key on its own custom key is refused when saving; the dashboard's loses to it (keysession.goto_key)
      $('kb-goto-warn').textContent = visible(!clash ? '' : own
        ? 'Key ' + g + ' is also a custom key here: saving is refused, pick another go-to key or custom key.'
        : 'Key ' + g + ' (the go-to key of dashboard ' + dash + ') is also a custom key here: the custom key wins, so it does not open the page list (G still does).');
    }
    $('kb-goto').addEventListener('input', kbGotoWarn);
    $('kb-keys').addEventListener('input', kbGotoWarn);
    $('kb-keys').addEventListener('click', function () { setTimeout(kbGotoWarn, 0); });
    $('assign-dashboard').addEventListener('change', kbGotoWarn);
    // the pages a key of this display may name: those of its dashboard, else its own pages, else all
    function kbPages() {
      var d = $('assign-dashboard').value;
      if (d) { var o = layout.dashboards.filter(function (x) { return x.id === d; })[0]; return o ? (o.doc.pages || []) : []; }
      var own = Array.prototype.slice.call($('assign-pages').querySelectorAll('input:checked')).map(function (c) { return c.value; });
      return own.length ? own : dd.pages;
    }
    $('assign-dashboard').addEventListener('change', function () { if (kbKeys) kbKeys.refresh(); });
    $('assign-pages').addEventListener('change', function () { if (kbKeys) kbKeys.refresh(); });
    function kbDoc() {
      function num(id) { var v = $(id).value.trim(); return v === '' ? null : Number(v); }
      var kb = { mode: $('kb-mode').value === 'navigate' ? null : $('kb-mode').value, hints: $('kb-hints').value === 'auto' ? null : $('kb-hints').value,
        idle: num('kb-idle'), hold: num('kb-hold'), wake_for: num('kb-wake-for'), wake: $('kb-wake').checked ? null : false,
        dashboards: Array.prototype.filter.call($('kb-dashboards').options, function (o) { return o.selected; }).map(function (o) { return o.value; }) };
      if (!kb.dashboards.length) kb.dashboards = null;
      kb.keys = kbKeys ? kbKeys.get() : null;
      kb.goto_key = $('kb-goto').value.trim() || null;
      return kb;
    }
    // ---- sections of the settings dialog (issue #298): one form, one Save, a left menu; marks for unsaved changes and errors
    var SECS = ['content', 'screen', 'header', 'screensaver', 'messages', 'keyboard', 'update'];
    var secBase = {}, secBad = {}, secCur = 'content', secWant = null;
    function secPanel(n) { return $('asec-' + n); }
    function secFinger(n) {
      var out = [];
      secPanel(n).querySelectorAll('input, select, textarea').forEach(function (c) {
        out.push(c.type === 'checkbox' || c.type === 'radio' ? (c.checked ? '1' : '0') : c.value);
      });
      return out.join('\u0001');
    }
    function secMarks() {
      SECS.forEach(function (n) {
        var a = $('asec-tab-' + n), dirty = secBase[n] !== undefined && secFinger(n) !== secBase[n], bad = !!secBad[n];
        a.classList.toggle('dirty', dirty); a.classList.toggle('bad', bad);
        var m = a.querySelector('.sec-mark'); if (m) m.remove();
        if (dirty || bad) { m = el('span', { class: 'sec-mark', text: bad ? ' (has an error)' : ' (unsaved changes)' }); a.appendChild(m); }
        a.title = bad ? 'this section has an error' : dirty ? 'this section has unsaved changes' : '';
      });
    }
    function dlgBase() { SECS.forEach(function (n) { secBase[n] = secFinger(n); }); secBad = {}; secMarks(); }
    function secShow(n, focusTab) {
      if (SECS.indexOf(n) < 0) n = 'content';
      secCur = n;
      SECS.forEach(function (x) {
        var on = x === n, a = $('asec-tab-' + x);
        secPanel(x).hidden = !on; a.classList.toggle('on', on); a.setAttribute('aria-selected', on ? 'true' : 'false'); a.tabIndex = on ? 0 : -1;
      });
      try { localStorage.setItem('ttywall.displaySection', n); } catch (e) { /* private mode */ }
      if (assignFor) history.replaceState(null, '', '#display=' + encodeURIComponent(assignFor) + '&section=' + n);
      if (focusTab) $('asec-tab-' + n).focus();
      var a = $('asec-tab-' + n);   // phones: the tab row never scrolls the page sideways, it wraps
      if (a.scrollIntoView && $('assign-menu').scrollWidth > $('assign-menu').clientWidth) a.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }
    var dlgPrevHash = '#displays';
    function dlgOpen(id) {
      document.querySelectorAll('#asec-update [data-upd]').forEach(function (n) { n.hidden = n.getAttribute('data-upd') !== id; });
      var h = location.hash || '';   // the hash before the dialog (a tab with its sort) comes back on close
      dlgPrevHash = /^#display=/.test(h) || !h ? '#displays' : h;
      var s = secWant; secWant = null;
      if (!s) { try { s = localStorage.getItem('ttywall.displaySection'); } catch (e) { s = null; } }
      if (s === 'alerts') s = 'messages';   // the section's name before #759
      history.replaceState(null, '', '#display=' + encodeURIComponent(id) + '&section=' + (SECS.indexOf(s) >= 0 ? s : 'content'));
      secShow(SECS.indexOf(s) >= 0 ? s : 'content');
    }
    function dlgClosed() {
      history.replaceState(null, '', dlgPrevHash);
      $('assign-newtpl-info').textContent = '';
      if (tplCreated) { tplCreated = false; reload(); }
    }
    $('assign-menu').addEventListener('click', function (ev) {
      var a = ev.target.closest('a[data-sec]'); if (!a) return;
      ev.preventDefault(); secShow(a.getAttribute('data-sec'), true);
    });
    $('assign-menu').addEventListener('keydown', function (ev) {
      var i = SECS.indexOf(document.activeElement && document.activeElement.getAttribute('data-sec'));
      if (i < 0) return;
      if (ev.key === 'Enter' || ev.key === ' ') {   // focus moves into the section
        ev.preventDefault(); var f = secPanel(SECS[i]).querySelector('input:not([disabled]), select:not([disabled]), button:not([disabled])'); (f || secPanel(SECS[i])).focus(); return;
      }
      if (['ArrowRight', 'ArrowLeft', 'ArrowDown', 'ArrowUp', 'Home', 'End'].indexOf(ev.key) < 0) return;
      var n = ev.key === 'Home' ? 0 : ev.key === 'End' ? SECS.length - 1 : (i + (ev.key === 'ArrowRight' || ev.key === 'ArrowDown' ? 1 : SECS.length - 1)) % SECS.length;
      ev.preventDefault(); ev.stopPropagation(); secShow(SECS[n], true);
    });
    ['input', 'change'].forEach(function (t) { $('assign-form').addEventListener(t, secMarks); });
    $('assign-form').addEventListener('click', function () { setTimeout(secMarks, 0); });   // the key table adds and removes rows on click
    // which section a failed save belongs to: the server names the setting (field, e.g. keyboard.idle); the words of the
    // message are only the fallback for an answer without one
    var FIELD_SEC = { keyboard: 'keyboard', lock_vt: 'keyboard', messages: 'messages', bell: 'messages', bell_pattern: 'messages', bell_quiet: 'messages', mode: 'screen', screensaver: 'screensaver', motion: 'screen', jitter: 'screen', games: 'keyboard', header: 'header', night: 'screen', brightness: 'screen', fps: 'screen', bandwidth: 'screen', font: 'screen', theme: 'content' };
    function secOfError(e) {
      var f = e && e.field;
      if (f) return FIELD_SEC[String(f).split('.')[0]] || 'content';
      var msg = String((e && e.message) || e || '').toLowerCase();
      if (/keyboard|\bkeys?\b|hint|idle|hold|wake|lock_vt|console switching/.test(msg)) return 'keyboard';
      if (/screensaver/.test(msg)) return 'screensaver';
      if (/messages|bell/.test(msg)) return 'messages';
      if (/\bfps\b|bandwidth|font|\bmode\b|graphics/.test(msg)) return 'screen';
      return 'content';
    }
    function secFail(sec, msg) {
      secBad = {}; secBad[sec] = true; secMarks(); secShow(sec); err(msg);
    }
    // client-side range checks per field, so the error is marked on the section that holds it
    function secValidate() {
      for (var i = 0; i < SECS.length; i++) {
        var bad = Array.prototype.filter.call(secPanel(SECS[i]).querySelectorAll('input[type=number]'), function (c) { return c.validity.rangeUnderflow || c.validity.rangeOverflow || c.validity.badInput; })[0];
        if (bad) {
          var lab = bad.closest('label'), name = lab ? lab.textContent.replace(/\s+/g, ' ').trim() : bad.id;
          var folded = bad.closest('details'); if (folded) folded.open = true;
          secFail(SECS[i], name + ': ' + (bad.validationMessage || 'not a valid number')); bad.focus(); return false;
        }
      }
      secBad = {}; secMarks(); return true;
    }
    function hashLink() {   // #display=<id>&section=<name>: open that display's settings straight at a section
      var m = /^#display=([^&]+)(?:&section=(\w+))?/.exec(location.hash || ''); if (!m) return;
      var id; try { id = decodeURIComponent(m[1]); } catch (e) { return; }   // a malformed link opens nothing
      var tr = Array.prototype.filter.call(document.querySelectorAll('#displays tr[data-id]'), function (r) { return r.dataset.id === id; })[0];
      if (m[2] === 'now' || m[2] === 'health') {   // what used to be settings sections is the Control dialog (#759)
        history.replaceState(null, '', '#displays');
        var c = tr && tr.querySelector('button[data-control]'); if (c) { c.focus(); c.click(); }
        return;
      }
      var b = tr && tr.querySelector('button[data-act=assign]');
      if (b && !b.disabled) { secWant = m[2]; b.click(); }
    }
    window.addEventListener('load', function () { setTimeout(hashLink, 0); });
    window.addEventListener('hashchange', function () { if (!M.isOpen()) hashLink(); });   // a link followed on this page
    var asf = $('assign-form');
    asf.addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      if (!secValidate()) return;
      var kbd; try { kbd = kbDoc(); } catch (e) { return secFail('keyboard', e.message || e); }
      var pages = Array.prototype.slice.call($('assign-pages').querySelectorAll('input:checked')).map(function (c) { return c.value; });
      var rot = $('assign-rotate').value.trim();
      api('PUT', 'displays/' + encodeURIComponent(assignFor) + '/assignment', { pages: pages, rotate: rot === '' ? 0 : Number(rot),
        dashboard: $('assign-dashboard').value, theme: $('assign-theme').value, font: $('assign-font').value,
        schedules: $('assign-schedules').checked, mode: $('assign-mode').value, messages: $('assign-messages').value, bell: $('assign-bell').value,
        screensaver: { style: $('assign-ss-style').value, after: $('assign-ss-after').value.trim() === '' ? null : Number($('assign-ss-after').value),
          fps: $('assign-ss-fps').value.trim() === '' ? null : Number($('assign-ss-fps').value),
          max_kbytes: $('assign-ss-kb').value.trim() === '' ? null : Number($('assign-ss-kb').value),
          resume_after: $('assign-ss-resume').value.trim() === '' ? null : Number($('assign-ss-resume').value),
          every: $('assign-ss-every').value.trim() === '' ? null : Number($('assign-ss-every').value),
          speed: $('assign-ss-speed').value || null,
          pixel_fps: Number($('assign-ss-speed').dataset.pixelFps) || null,
          interrupt_on: ['problem', 'message', 'key'].filter(function (k) { return $('assign-ss-int-' + k).checked; }),
          blocked_by: $('assign-ss-acked').checked ? ['acked'] : null,
          with_problems: $('assign-ss-with').checked ? true : null,
          allow_heavy: $('assign-ss-heavy').checked ? true : null,
          options: ssOptAll(),
          playlist: Array.prototype.filter.call(document.querySelectorAll('.assign-ss-pl'), function (c) { return c.checked; }).map(function (c) { return c.value; }) },
        bell_pattern: (function () { var o = {}; ['count', 'every', 'max'].forEach(function (k) { var v = $('assign-bp-' + k).value.trim(); if (v !== '') o[k] = Number(v); }); return Object.keys(o).length ? o : null; })(),
        bell_quiet: { from: $('assign-bq-from').value, to: $('assign-bq-to').value, mode: $('assign-bq-mode').value },
        lock_vt: $('assign-lockvt').checked === !!$('assign-lockvt').dataset.was ? undefined : $('assign-lockvt').checked,
        motion: $('assign-motion').checked === !!$('assign-motion').dataset.was ? undefined : $('assign-motion').checked,
        jitter: $('assign-jitter').checked, games: $('assign-games').checked ? 'on' : 'off', header: hdrGet('assign'),
        night: $('assign-night').value === $('assign-night').dataset.was ? undefined : $('assign-night').value,
        brightness: $('assign-bright').value.trim() === $('assign-bright').dataset.was ? undefined
          : $('assign-bright').value.trim() === '' ? null : Number($('assign-bright').value),
        fps: $('assign-fps').value.trim() === '' ? null : Number($('assign-fps').value),
        bandwidth: $('assign-bw').value.trim() === '' ? null : Number($('assign-bw').value),
        keyboard: kbd }).then(function () { tplCreated = false; dlgClosed(); reload(); }, function (e) { secFail(secOfError(e), e); });
    });
    $('assign-cancel').addEventListener('click', function () { M.close($('assign-box')); });
  }
})();
