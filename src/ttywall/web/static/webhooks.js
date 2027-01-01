// Webhooks page (#151): list, add/edit with presets, secret shown once, signing secret, test. Text from the server
// goes through textContent only.
(function () {
  'use strict';
  var data = document.getElementById('webhooks-data');
  if (!data) return;
  data = JSON.parse(data.textContent);
  var csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || '';
  var editing = null, testing = null;
  function $(id) { return document.getElementById(id); }
  function visible(s) {
    return String(s).replace(/[\u0000-\u0008\u000a-\u001f\u007f]/g, function (c) {
      return c === '\u007f' ? '\u2421' : String.fromCharCode(0x2400 + c.charCodeAt(0));
    }).replace(/[\u0080-\u009f]/g, '\ufffd');
  }
  function api(method, path, body) {
    var h = { 'Accept': 'application/json' }, o = { method: method, headers: h, credentials: 'same-origin' };
    if (body !== undefined) { h['Content-Type'] = 'application/json'; o.body = JSON.stringify(body); }
    if (method !== 'GET') h['X-CSRF-Token'] = csrf;
    return fetch('api/v1/' + path, o).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error((d.error && d.error.message) || ('HTTP ' + r.status));
        return d;
      });
    });
  }
  function err(e) { $('form-error').textContent = e ? visible(e.message || e) : ''; }
  function when(v) { return new Date(v * 1000).toISOString().slice(0, 19).replace('T', ' ') + ' UTC'; }
  function el(tag, text, cls) { var e = document.createElement(tag); if (text != null) e.textContent = visible(text); if (cls) e.className = cls; return e; }
  function cell(tr, label, node) { var td = document.createElement('td'); td.dataset.label = label; td.appendChild(typeof node === 'string' ? document.createTextNode(visible(node)) : node); tr.appendChild(td); return td; }
  function button(text, fn) { var b = el('button', text, 'cfg'); b.type = 'button'; b.addEventListener('click', fn); return b; }
  function fullUrl(path) { return new URL(path.replace(/^\//, ''), document.baseURI).href; }

  function showSecret(d) {
    $('secret-url').textContent = fullUrl(d.url);
    $('secret-box').hidden = false;
    $('secret-box').scrollIntoView({ block: 'nearest' });
  }

  function render(list) {
    data.webhooks = list;
    var tb = document.querySelector('#hooks-table tbody');
    tb.textContent = '';
    if (!list.length) {
      window.TTYForms.empty(tb, 5, 'no webhooks yet: another system calls one to show a page, a camera or a message', data.readonly ? '' : '#hook-new', 'Add a webhook');
    }
    list.forEach(function (h) {
      var tr = document.createElement('tr'), d = h.doc, last = h.deliveries[0];
      cell(tr, 'Id', h.id + (d.title ? ' (' + d.title + ')' : '') + (d.enabled === false ? ' [off]' : '') + (h.locked ? ' [file]' : ''));
      cell(tr, 'Rules', String((d.rules || []).length));
      cell(tr, 'Last delivery', last ? when(last.at) + ' ' + last.result : 'none yet');
      cell(tr, 'Security', 'secret URL' + (h.signing ? ', signed' : '') + ((d.allow_ips || []).length ? ', addresses' : ''));
      var td = el('td', null, 'acts-cell');
      td.appendChild(button('Test', function () { openTest(h); }));
      if (!data.readonly) {
        if (!h.locked) {
          td.appendChild(button('Edit', function () { openEdit(h); }));
          td.appendChild(button('New secret', function () {
            if (confirm('The old URL stops working. Continue?')) api('POST', 'webhooks/' + encodeURIComponent(h.id) + '/regenerate', {}).then(function (r) { showSecret(r); load(); }, err);
          }));
        }
        td.appendChild(button(h.signing ? 'Remove signing' : 'Sign', function () {
          if (h.signing) api('DELETE', 'webhooks/' + encodeURIComponent(h.id) + '/signing-secret').then(load, err);
          else api('PUT', 'webhooks/' + encodeURIComponent(h.id) + '/signing-secret', { generate: true }).then(function (r) {
            $('secret-url').textContent = 'Signing secret: ' + r.signing_secret + '   (header ' + data.limits.signature_header + ': sha256=HMAC-SHA256 of the body)';
            $('secret-box').hidden = false; load();
          }, err);
        }));
        if (!h.locked) td.appendChild(button('Delete', function () {
          if (confirm('Delete webhook ' + h.id + '?')) api('DELETE', 'webhooks/' + encodeURIComponent(h.id)).then(function () { if (testing === h.id) $('test-box').hidden = true; load(); }, err);
        }));
      }
      tr.appendChild(td);
      tb.appendChild(tr);
    });
  }
  function load() { err(null); return api('GET', 'webhooks').then(function (d) { render(d.webhooks); if (testing) { var h = d.webhooks.filter(function (x) { return x.id === testing; })[0]; if (h) deliveries(h); } }, err); }


  // ---- the guided rule editor (#547): the same rule data as the JSON, shown as a form ---------------------------------
  var OPS = [['==', 'equals'], ['!=', 'is not'], ['in', 'is one of'], ['not in', 'is none of'], ['exists', 'exists'], ['not exists', 'does not exist'],
             ['<', 'is below'], ['<=', 'is at most'], ['>', 'is above'], ['>=', 'is at least']];
  var ACTS = ['page', 'dashboard', 'screen', 'identify', 'camera', 'message', 'problem', 'clear', 'counter'];
  var SEVS = ['info', 'warn', 'crit'];
  var cameras = [], camerasLoaded = false, mode = 'form', ruleSeq = 0;
  function Unfit(why) { this.why = why; }
  function lit(t) {   // a value typed in the form -> JSON text: JSON literals stay, anything else is a string
    t = t.trim();
    try { JSON.parse(t); return t; } catch (e) { return JSON.stringify(t); }
  }
  function show(v) {  // a JSON value -> what the form shows (strings plain, unless plain text would read as another type)
    if (typeof v === 'string') { try { JSON.parse(v); return JSON.stringify(v); } catch (e) { return v; } }
    return JSON.stringify(v);
  }
  function parseCond(text) {
    var m = /^\s*((?:[^\s=!<>"\[\]]|\[[^\]"]*\])+)\s*(==|!=|>=|<=|>|<|not\s+in(?=\s)|not\s+exists|in(?=\s)|exists)\s*([\s\S]*?)\s*$/.exec(text);
    if (!m) throw new Unfit('the condition ' + text + ' needs the JSON editor');
    var op = m[2].replace(/\s+/g, ' '), v = m[3], c = { path: m[1], op: op, value: '' };
    if (op === 'exists' || op === 'not exists') { if (v) throw new Unfit('the condition ' + text + ' needs the JSON editor'); return c; }
    var j;
    try { j = JSON.parse(v); } catch (e) { throw new Unfit('the condition ' + text + ' needs the JSON editor'); }
    if (op === 'in' || op === 'not in') {
      if (!Array.isArray(j) || j.some(function (x) { return typeof x === 'string' && x.indexOf(',') >= 0; })) throw new Unfit('the list in ' + text + ' needs the JSON editor');
      c.value = j.map(show).join(', ');
    } else c.value = show(j);
    // the form must give back the same condition: same path and operator and the same value (not only similar text)
    var back = /^(\S+) (not in|in|==|!=|<=|>=|<|>) ([\s\S]*)$/.exec(buildCond(c)), jb;
    try { jb = back && JSON.parse(back[3]); } catch (e) { back = null; }
    if (!back || back[1] !== c.path || back[2] !== op || JSON.stringify(jb) !== JSON.stringify(j)) throw new Unfit('the condition ' + text + ' needs the JSON editor');
    return c;
  }
  function buildCond(c) {
    var p = c.path.trim(), op = c.op;
    if (!p) throw new Error('a condition needs a path');
    if (op === 'exists' || op === 'not exists') return p + ' ' + op;
    var v = c.value.trim();
    if (op === 'in' || op === 'not in') {
      var parts = v.split(',').map(function (x) { return x.trim(); }).filter(Boolean);
      if (!parts.length) throw new Error('give a value for ' + p);
      return p + ' ' + op + ' [' + parts.map(lit).join(', ') + ']';
    }
    if (!v) throw new Error('give a value for ' + p);
    return p + ' ' + op + ' ' + (['<', '<=', '>', '>='].indexOf(op) >= 0 ? v : lit(v));
  }
  function ruleToForm(r) {
    var allowed = { name: 1, when: 1, 'do': 1, displays: 1, 'for': 1, cooldown: 1 };
    if (!r || typeof r !== 'object' || Array.isArray(r)) throw new Unfit('a rule is not an object');
    Object.keys(r).forEach(function (k) { if (!allowed[k]) throw new Unfit('the rule field ' + k + ' needs the JSON editor'); });
    var w = typeof r.when === 'string' ? [r.when] : r.when || [];
    if (!Array.isArray(w)) throw new Unfit('when needs the JSON editor');
    var f = { name: r.name || '', when: w.map(parseCond), displays: r.displays == null || r.displays === 'all' ? 'all' : [].concat(r.displays),
              hold: r['for'] == null ? '' : String(r['for']), cooldown: r.cooldown == null ? '' : String(r.cooldown), act: {} };
    var d = r['do'] || {};
    Object.keys(d).forEach(function (k) {
      var v = d[k];
      if (ACTS.indexOf(k) < 0) throw new Unfit('the action ' + k + ' needs the JSON editor');
      if (k === 'page' || k === 'dashboard' || k === 'camera') { if (typeof v !== 'string') throw new Unfit(k + ' needs the JSON editor'); f.act[k] = v; }
      else if (k === 'screen') { f.act.screen = v === true || v === 'on' ? 'on' : v === false || v === 'off' ? 'off' : (function () { throw new Unfit('screen needs the JSON editor'); })(); }
      else if (k === 'identify') { if (v !== true) throw new Unfit('identify needs the JSON editor'); f.act.identify = true; }
      else if (k === 'message' || k === 'problem') {
        var o = typeof v === 'string' ? (k === 'message' ? { text: v } : { title: v }) : v;
        if (!o || typeof o !== 'object') throw new Unfit(k + ' needs the JSON editor');
        var ok = k === 'message' ? ['text', 'title', 'severity', 'key'] : ['title', 'key', 'severity', 'detail'];
        Object.keys(o).forEach(function (x) { if (ok.indexOf(x) < 0 || typeof o[x] !== 'string') throw new Unfit('the ' + k + ' field ' + x + ' needs the JSON editor'); });
        f.act[k] = o;
      } else if (k === 'clear') {
        var l = typeof v === 'string' ? [v] : v;
        if (!Array.isArray(l) || l.some(function (x) { return typeof x !== 'string' || x.indexOf(',') >= 0; })) throw new Unfit('clear needs the JSON editor');
        f.act.clear = l.join(', ');
      } else if (k === 'counter') {
        if (!v || typeof v !== 'object' || Object.keys(v).some(function (x) { return ['board', 'action', 'number'].indexOf(x) < 0 || (typeof v[x] !== 'string' && x !== 'number'); })) throw new Unfit('counter needs the JSON editor');
        f.act.counter = v;
      }
    });
    return f;
  }
  function rulesToForm(rules) {
    if (!Array.isArray(rules)) throw new Unfit('the rules are not a list');
    return rules.map(ruleToForm);
  }

  function opt(v, label, sel) { var o = el('option', label == null ? v : label); o.value = v; if (sel) o.selected = true; return o; }
  function field(label, node, cls) { var l = el('label', null, cls); l.appendChild(document.createTextNode(visible(label) + ' ')); l.appendChild(node); return l; }
  function inp(type, val, aria, size) { var i = document.createElement('input'); i.type = type; i.value = val || ''; i.setAttribute('aria-label', aria); if (size) i.size = size; return i; }
  function pick(list, cur, aria, blank) {
    var s = document.createElement('select'); s.setAttribute('aria-label', aria);
    s.appendChild(opt('', blank || '(choose)', !cur));
    var seen = {};
    list.forEach(function (x) { seen[x] = 1; s.appendChild(opt(x, x, x === cur)); });
    if (cur && !seen[cur]) s.appendChild(opt(cur, cur + ' (not found)', true));
    return s;
  }
  function condRow(box, c, n) {
    var row = el('div', null, 'wh-cond actions');
    var path = inp('text', c.path, 'condition ' + n + ' path', 22); path.placeholder = 'alarm.triggers[*].key';
    var op = document.createElement('select'); op.setAttribute('aria-label', 'condition ' + n + ' operator');
    OPS.forEach(function (o) { op.appendChild(opt(o[0], o[1], o[0] === c.op)); });
    var val = inp('text', c.value, 'condition ' + n + ' value', 22);
    var sync = function () { var none = op.value.indexOf('exists') >= 0; val.hidden = none; val.placeholder = op.value.indexOf('in') >= 0 ? 'person, vehicle' : 'firing'; };
    op.addEventListener('change', sync); sync();
    var rm = button('Remove', function () { row.remove(); }); rm.setAttribute('aria-label', 'remove condition ' + n);
    row.appendChild(path); row.appendChild(op); row.appendChild(val); row.appendChild(rm);
    row._get = function () { return { path: path.value, op: op.value, value: val.value }; };
    box.appendChild(row);
  }
  function actRow(parent, key, label, on, build) {
    var wrap = el('div', null, 'wh-act'), cb = document.createElement('input'); cb.type = 'checkbox'; cb.checked = on; cb.dataset.act = key;
    var lab = el('label', null, 'inline'); lab.appendChild(cb); lab.appendChild(document.createTextNode(label));
    var body = el('div', null, 'wh-act-body actions'); body.hidden = !on;
    cb.addEventListener('change', function () { body.hidden = !cb.checked; });
    wrap.appendChild(lab); wrap.appendChild(body); parent.appendChild(wrap);
    return { cb: cb, body: body };
  }
  function ruleCard(f, idx) {
    ruleSeq++;
    var card = el('fieldset', null, 'wh-rule'), n = idx + 1;
    var lg = el('legend', 'Rule ' + n); card.appendChild(lg);
    var name = inp('text', f.name, 'rule ' + n + ' name', 28);
    var top = el('p', null, 'actions'); top.appendChild(field('Name', name));
    top.appendChild(button('Remove rule', function () { card.remove(); renumber(); }));
    card.appendChild(top);
    card.appendChild(el('p', 'When all of these hold:', 'dim'));
    var conds = el('div', null, 'wh-conds'); card.appendChild(conds);
    f.when.forEach(function (c, i) { condRow(conds, c, i + 1); });
    card.appendChild(button('Add a condition', function () { condRow(conds, { path: '', op: '==', value: '' }, conds.children.length + 1); }));
    card.appendChild(el('p', 'Do:', 'dim'));
    var acts = el('div', null, 'wh-acts'), a = f.act, g = {};
    var r;
    r = actRow(acts, 'page', 'Show a page', 'page' in a); g.page = pick(data.pages || [], a.page, 'page'); r.body.appendChild(g.page);
    r = actRow(acts, 'dashboard', 'Switch dashboard', 'dashboard' in a); g.dashboard = pick(data.dashboards || [], a.dashboard, 'dashboard'); r.body.appendChild(g.dashboard);
    r = actRow(acts, 'screen', 'Screen on or off', 'screen' in a); g.screen = pick(['on', 'off'], a.screen || 'on', 'screen'); g.screen.firstChild.remove(); r.body.appendChild(g.screen);
    r = actRow(acts, 'identify', 'Show the display id', 'identify' in a);
    r = actRow(acts, 'camera', 'Show a camera', 'camera' in a); g.camera = inp('text', a.camera, 'camera', 28); g.camera.setAttribute('list', 'dl-cameras'); g.camera.placeholder = 'source/camera'; r.body.appendChild(g.camera);
    var m = a.message || {}; r = actRow(acts, 'message', 'Post a message', 'message' in a);
    g.mt = inp('text', m.text, 'message text', 30); g.mh = inp('text', m.title, 'message title', 18); g.mk = inp('text', m.key, 'message key', 18);
    g.ms = pick(SEVS, m.severity || 'info', 'message severity'); g.ms.firstChild.remove();
    [['Text', g.mt], ['Title', g.mh], ['Severity', g.ms], ['Key', g.mk]].forEach(function (x) { r.body.appendChild(field(x[0], x[1])); });
    var p = a.problem || {}; r = actRow(acts, 'problem', 'Raise a problem', 'problem' in a);
    g.pt = inp('text', p.title, 'problem title', 30); g.pd = inp('text', p.detail, 'problem detail', 24); g.pk = inp('text', p.key, 'problem key', 18);
    g.ps = pick(SEVS, p.severity || 'warn', 'problem severity'); g.ps.firstChild.remove();
    [['Title', g.pt], ['Detail', g.pd], ['Severity', g.ps], ['Key', g.pk]].forEach(function (x) { r.body.appendChild(field(x[0], x[1])); });
    r = actRow(acts, 'clear', 'Clear a message or problem', 'clear' in a); g.cl = inp('text', a.clear, 'keys to clear', 30); g.cl.placeholder = 'key, other key'; r.body.appendChild(g.cl);
    var co = a.counter || {}; r = actRow(acts, 'counter', 'Order counter', 'counter' in a);
    g.cboard = inp('text', co.board, 'counter board', 24); g.cboard.placeholder = 'source/board';
    g.caction = pick(['call', 'order', 'collect'], co.action || 'call', 'counter action'); g.caction.firstChild.remove();
    g.cnumber = inp('text', co.number == null ? '' : String(co.number), 'counter number', 18); g.cnumber.placeholder = '{order.number}';
    [['Board', g.cboard], ['Action', g.caction], ['Number', g.cnumber]].forEach(function (x) { r.body.appendChild(field(x[0], x[1])); });
    card.appendChild(acts);
    var opt2 = el('p', null, 'actions');
    var dl = el('span', null, 'wh-displays'); dl.setAttribute('role', 'group'); dl.setAttribute('aria-label', 'rule ' + n + ' displays');
    var all = document.createElement('input'); all.type = 'checkbox'; all.checked = f.displays === 'all'; all.setAttribute('aria-label', 'all displays');
    var al = el('label', null, 'inline'); al.appendChild(all); al.appendChild(document.createTextNode('all displays')); dl.appendChild(al);
    var ids = (data.displays || []).slice(); if (f.displays !== 'all') f.displays.forEach(function (x) { if (ids.indexOf(x) < 0) ids.push(x); });
    var boxes = ids.map(function (id) {
      var c = document.createElement('input'); c.type = 'checkbox'; c.value = id; c.checked = f.displays !== 'all' && f.displays.indexOf(id) >= 0; c.disabled = all.checked; c.setAttribute('aria-label', 'display ' + id);
      var l = el('label', null, 'inline'); l.appendChild(c); l.appendChild(document.createTextNode(id)); dl.appendChild(l); return c;
    });
    all.addEventListener('change', function () { boxes.forEach(function (c) { c.disabled = all.checked; if (all.checked) c.checked = false; }); });
    var hold = inp('text', f.hold, 'rule ' + n + ' for', 6), cd = inp('text', f.cooldown, 'rule ' + n + ' cooldown', 6);
    hold.placeholder = '3m'; cd.placeholder = '20s';
    card.appendChild(el('p', 'On which displays:', 'dim')); card.appendChild(dl);
    opt2.appendChild(field('For (then go back)', hold)); opt2.appendChild(field('Cooldown', cd));
    card.appendChild(opt2);
    card._get = function () {
      var r = {}, nm = name.value.trim();
      if (nm) r.name = nm;
      var cs = [].slice.call(conds.children).map(function (x) { return buildCond(x._get()); });
      if (!cs.length) throw new Error('rule ' + (cardIndex(card) + 1) + ': add at least one condition');
      r.when = cs.length === 1 ? cs[0] : cs;
      var d = {}, on = function (k) { return card.querySelector('input[data-act=' + k + ']').checked; };
      if (on('page')) { if (!g.page.value) throw new Error('choose a page'); d.page = g.page.value; }
      if (on('dashboard')) { if (!g.dashboard.value) throw new Error('choose a dashboard'); d.dashboard = g.dashboard.value; }
      if (on('screen')) d.screen = g.screen.value;
      if (on('identify')) d.identify = true;
      if (on('camera')) { if (!g.camera.value.trim()) throw new Error('name a camera'); d.camera = g.camera.value.trim(); }
      if (on('message')) { var mm = { text: g.mt.value }; if (g.mh.value) mm.title = g.mh.value; if (g.ms.value !== 'info') mm.severity = g.ms.value; if (g.mk.value) mm.key = g.mk.value; d.message = mm; }
      if (on('problem')) { var pp = { title: g.pt.value }; if (g.pd.value) pp.detail = g.pd.value; if (g.ps.value !== 'warn') pp.severity = g.ps.value; if (g.pk.value) pp.key = g.pk.value; d.problem = pp; }
      if (on('clear')) { var ks = g.cl.value.split(',').map(function (x) { return x.trim(); }).filter(Boolean); d.clear = ks.length === 1 ? ks[0] : ks; }
      if (on('counter')) { if (!g.cboard.value.trim()) throw new Error('name the counter board'); var cc = { board: g.cboard.value.trim(), action: g.caction.value }; if (g.cnumber.value.trim()) cc.number = g.cnumber.value.trim(); d.counter = cc; }
      if (!Object.keys(d).length) throw new Error('rule ' + (cardIndex(card) + 1) + ': pick at least one action');
      r['do'] = d;
      if (!all.checked) { var sel = boxes.filter(function (c) { return c.checked; }).map(function (c) { return c.value; }); if (!sel.length) throw new Error('rule ' + (cardIndex(card) + 1) + ': choose displays, or all'); r.displays = sel; }
      var num = function (t) { return /^\d+(\.\d+)?$/.test(t) ? Number(t) : t; };
      if (hold.value.trim()) r['for'] = num(hold.value.trim());
      if (cd.value.trim()) r.cooldown = num(cd.value.trim());
      return r;
    };
    return card;
  }
  function cardIndex(card) { return [].indexOf.call($('rules-list').children, card); }
  function renumber() { [].forEach.call($('rules-list').children, function (c, i) { c.firstChild.textContent = 'Rule ' + (i + 1); }); }
  function fillForm(rules) {
    var list = $('rules-list'); list.textContent = '';
    rulesToForm(rules).forEach(function (f, i) { list.appendChild(ruleCard(f, i)); });
  }
  function formRules() {
    return [].map.call($('rules-list').children, function (c) { return c._get(); });
  }
  function setMode(m) {
    mode = m;
    $('rules-form').hidden = m !== 'form'; $('rules-json').hidden = m !== 'json';
    $('mode-form').setAttribute('aria-pressed', String(m === 'form')); $('mode-json').setAttribute('aria-pressed', String(m === 'json'));
  }
  function toJson() {   // form -> JSON text
    $('f-rules').value = JSON.stringify(formRules(), null, 2);
    setMode('json');
  }
  function toForm(quiet) {  // JSON text -> form; false (and a message) when the form cannot show it
    var rules;
    try { rules = JSON.parse($('f-rules').value || '[]'); } catch (e) { err(new Error('the rules are not valid JSON: ' + e.message)); return false; }
    try { fillForm(rules); } catch (e) {
      if (e instanceof Unfit) { if (!quiet) err(new Error('The form cannot show these rules: ' + e.why + '.')); return false; }
      throw e;
    }
    setMode('form'); return true;
  }
  function currentRules() { return mode === 'form' ? formRules() : JSON.parse($('f-rules').value || '[]'); }
  function loadCameras() {
    if (camerasLoaded) return; camerasLoaded = true;
    api('GET', 'cameras').then(function (d) {
      var dl = $('dl-cameras'); dl.textContent = '';
      (d.cameras || []).forEach(function (c) { var o = el('option', c.label); o.value = c.source + '/' + c.camera; dl.appendChild(o); });
    }, function () { });
  }

  function openEdit(h) {
    editing = h ? h.id : null;
    var d = h ? h.doc : {};
    $('edit-title').textContent = h ? 'Edit ' + h.id : 'Add a webhook';
    $('f-id').value = h ? h.id : ''; $('f-id').disabled = !!h;
    $('f-title').value = d.title || '';
    $('f-ips').value = (d.allow_ips || []).join(', ');
    $('f-rate').value = d.rate || data.limits.rate_default;
    $('f-enabled').checked = d.enabled !== false;
    $('f-rules').value = JSON.stringify(d.rules || [], null, 2);
    $('f-preset').value = '';
    $('f-help').textContent = '';
    loadCameras();
    if (!toForm(true)) { setMode('json'); if ((d.rules || []).length) $('f-help').textContent = 'These rules use something the form cannot show, so they stay in the JSON editor.'; }
    var opened = typed();
    window.TTYModal.openBox($('edit-box'), { wide: true, focus: h ? $('f-title') : $('f-id'), dirty: function () { return typed() !== opened; } });
  }
  // what the editor holds, the same in the form and the JSON view: switching views is not a change
  function typed() {
    var rules;
    try { rules = JSON.stringify(currentRules()); } catch (e) { rules = $('f-rules').value + [].map.call($('rules-list').querySelectorAll('input,select,textarea'), function (n) { return n.value; }).join('\u0001'); }
    return [$('f-id').value, $('f-title').value, $('f-ips').value, $('f-rate').value, $('f-enabled').checked, rules].join('\u0001');
  }
  function openTest(h) {
    testing = h.id;
    $('test-box').hidden = false;
    $('test-hook').textContent = h.id;
    $('t-out').textContent = '';
    var p = data.presets[h.doc.preset];
    if ($('t-body').value.trim() === '{}' && p) $('t-body').value = JSON.stringify(p.sample, null, 2);
    deliveries(h);
  }
  function deliveries(h) {
    var tb = document.querySelector('#deliv-table tbody');
    tb.textContent = '';
    if (!h.deliveries.length) { var tr = el('tr'), td = el('td', 'no deliveries yet', 'empty'); td.colSpan = 5; tr.appendChild(td); tb.appendChild(tr); }
    h.deliveries.forEach(function (x) {
      var tr = document.createElement('tr');
      cell(tr, 'When', when(x.at)); cell(tr, 'From', x.ip); cell(tr, 'Result', x.result); cell(tr, 'Rules', x.rules.join(', ')); cell(tr, 'Actions', String(x.actions));
      tb.appendChild(tr);
    });
  }

  var sel = $('f-preset');
  Object.keys(data.presets).forEach(function (k) { var o = el('option', data.presets[k].title); o.value = k; sel.appendChild(o); });
  sel.addEventListener('change', function () {
    var p = data.presets[sel.value];
    if (!p) { $('f-help').textContent = ''; return; }
    $('f-rules').value = JSON.stringify(p.rules, null, 2);
    if (mode === 'form' && !toForm(true)) setMode('json');
    if (!$('f-title').value) $('f-title').value = p.title;
    $('f-help').textContent = p.help;
  });
  $('mode-form').addEventListener('click', function () { err(null); if (mode === 'json') toForm(false); });
  $('mode-json').addEventListener('click', function () { err(null); if (mode === 'form') { try { toJson(); } catch (e) { err(e); } } });
  $('rule-add').addEventListener('click', function () {
    var list = $('rules-list');
    list.appendChild(ruleCard({ name: '', when: [{ path: '', op: '==', value: '' }], displays: 'all', hold: '', cooldown: '', act: {} }, list.children.length));
  });
  var add = $('hook-new');
  if (add) add.addEventListener('click', function () { openEdit(null); });
  $('f-cancel').addEventListener('click', function () { window.TTYModal.close($('edit-box')); });
  $('secret-close').addEventListener('click', function () { $('secret-box').hidden = true; $('secret-url').textContent = ''; });
  $('secret-copy').addEventListener('click', function () { if (navigator.clipboard) navigator.clipboard.writeText($('secret-url').textContent.replace(/^Signing secret: /, '').split(' ')[0]); });
  $('hook-form').addEventListener('submit', function (ev) {
    ev.preventDefault(); err(null);
    var rules;
    try { rules = currentRules(); } catch (e) { err(new Error(mode === 'json' && e instanceof SyntaxError ? 'the rules are not valid JSON: ' + e.message : e.message)); return; }
    var doc = { rules: rules, enabled: $('f-enabled').checked, rate: Number($('f-rate').value) || data.limits.rate_default };
    if ($('f-title').value) doc.title = $('f-title').value;
    if (sel.value) doc.preset = sel.value; else if (editing) { var cur = data.webhooks.filter(function (x) { return x.id === editing; })[0]; if (cur && cur.doc.preset) doc.preset = cur.doc.preset; }
    var ips = $('f-ips').value.split(',').map(function (s) { return s.trim(); }).filter(Boolean);
    if (ips.length) doc.allow_ips = ips;
    var id = editing || $('f-id').value.trim();
    if (!id) { err(new Error('give the webhook an id')); return; }
    api('PUT', 'webhooks/' + encodeURIComponent(id), doc).then(function (r) {
      window.TTYModal.close($('edit-box'), true);
      if (r.secret) showSecret(r);
      load();
    }, err);
  });
  $('t-go').addEventListener('click', function () {
    err(null);
    var body;
    try { body = JSON.parse($('t-body').value); } catch (e) { err(new Error('the body is not valid JSON: ' + e.message)); return; }
    api('POST', 'webhooks/' + encodeURIComponent(testing) + '/test', { body: body, run: $('t-run').checked }).then(function (r) {
      var lines = [r.run ? 'Ran the actions.' : 'Dry run: nothing was commanded.'];
      if (!r.matched.length) lines.push('No rule matches this body.');
      r.matched.forEach(function (m) { lines.push('rule ' + m.rule + ' (' + m.name + ')' + (m.cooldown ? ' matched, cooling down' : ' matches') + ': ' + (m.actions.join('; ') || 'nothing')); });
      $('t-out').textContent = lines.map(visible).join('\n');
      load();
    }, err);
  });
  render(data.webhooks);
})();
