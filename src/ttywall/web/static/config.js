// ttywall web shell, configuration pages (M10): sources, alerts, settings, history, display assignment, text mirror.
// No framework. Untrusted text goes through textContent only.
(function () {
  'use strict';
  var $ = function (id) { return document.getElementById(id); };
  var meta = document.querySelector('meta[name="csrf-token"]');
  var csrf = meta ? meta.content : '';
  var page = document.body.dataset.page;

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
        if (!r.ok) { var e = new Error((d.error && d.error.message) || ('HTTP ' + r.status)); e.status = r.status; e.code = d.error && d.error.code; throw e; }
        return d;
      });
    });
  }
  function err(e) { var el = $('form-error'); if (el) el.textContent = visible(e.message || e); window.scrollTo(0, 0); }
  function clearErr() { var el = $('form-error'); if (el) el.textContent = ''; }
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
  function lockAll(form) {
    if (form.dataset.locked === 'yes') form.querySelectorAll('input,select,textarea,button').forEach(function (n) { n.disabled = true; });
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

  // ================= sources =================
  if (page === 'sources') {
    var types = json('plugin-types') || [];
    var byType = {}; types.forEach(function (t) { byType[t.type] = t; });
    var form = $('source-form'), box = $('source-form-box');
    var current = null;  // {mode: 'add'|'edit', type, id, src}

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
    function field(name, s, value, required) {
      var ty = schemaTypes(s), id = 'f-' + name, input, en = enumOf(s);
      var label = s.title || name;
      if (en) {
        input = el('select', { id: id, 'data-name': name, 'data-kind': 'enum' }, [el('option', { value: '', text: required ? '' : '(default)' })].concat(en.map(function (v) { return el('option', { value: String(v), text: String(v) }); })));
        input.value = value == null ? '' : String(value);
      } else if (ty.indexOf('boolean') >= 0 && ty.length === 1) {
        input = el('select', { id: id, 'data-name': name, 'data-kind': 'bool' }, [el('option', { value: '', text: '(default)' }), el('option', { value: 'true', text: 'yes' }), el('option', { value: 'false', text: 'no' })]);
        input.value = value == null ? '' : String(value);
      } else if (ty.indexOf('array') >= 0 && ((s.items || {}).type === 'string' || !(s.items || {}).type)) {
        input = el('textarea', { id: id, 'data-name': name, 'data-kind': 'lines', rows: 3, placeholder: 'one per line' });
        input.value = Array.isArray(value) ? value.join('\n') : '';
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
      return el('label', {}, [label + (required ? ' *' : ''), input, s.description ? el('span', { 'class': 'field-help', text: s.description }) : null]);
    }
    function collect(root) {
      var out = {};
      root.querySelectorAll('[data-name]').forEach(function (n) {
        var k = n.dataset.name, kind = n.dataset.kind, v = n.value;
        if (v === '' || (kind === 'lines' && !v.trim())) return;
        if (kind === 'bool') out[k] = v === 'true';
        else if (kind === 'int') out[k] = parseInt(v, 10);
        else if (kind === 'num') out[k] = Number(v);
        else if (kind === 'mixed') out[k] = /^\s*-?\d+(\.\d+)?\s*$/.test(v) ? Number(v) : v;
        else if (kind === 'lines') out[k] = v.split('\n').map(function (x) { return x.trim(); }).filter(Boolean);
        else if (kind === 'json') { try { out[k] = JSON.parse(v); } catch (e) { throw new Error(k + ' is not valid JSON'); } }
        else out[k] = v;
      });
      return out;
    }
    function build(t, src) {
      form.textContent = '';
      var opts = (src && src.options) || {};
      var props = (t.config_schema || {}).properties || {}, req = (t.config_schema || {}).required || [];
      if (!src) form.appendChild(el('label', {}, ['Name of this source (letters, digits, - and _) *', el('input', { id: 'src-id', type: 'text', maxlength: 64, value: '', pattern: '[A-Za-z0-9_-]+' })]));
      var main = el('div', { id: 'src-options' });
      var keys = Object.keys(props).filter(function (k) { return (t.secrets || {})[k] === undefined; });
      keys = keys.filter(function (k) { return req.indexOf(k) >= 0; }).concat(keys.filter(function (k) { return req.indexOf(k) < 0; }));
      keys.forEach(function (k) { main.appendChild(field(k, props[k], opts[k], req.indexOf(k) >= 0)); });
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
      if (names.length) {
        var fs = el('fieldset', {}, [el('legend', { text: 'Secrets (write-only)' })]);
        names.forEach(function (n) {
          var stored = src && src.secrets.filter(function (s) { return s.name === n; })[0];
          var ref = src && src.secret_refs && src.secret_refs[n];
          var state = stored ? (stored.needs_reentry ? 'stored, but cannot be decrypted: enter it again' : 'stored (leave blank to keep it)') : ref ? 'read from a ' + ref + ' named in the configuration' : 'not set';
          var inp = el('input', { type: 'password', 'data-secret': n, autocomplete: 'new-password', placeholder: stored ? '********' : '' });
          var lab = el('label', {}, [t.secrets[n] + ' (' + n + ')', inp, el('span', { 'class': 'field-help', text: state })]);
          if (stored) {
            var clr = el('button', { type: 'button', 'class': 'clear-secret', 'data-name': n, text: 'Clear stored value' });
            lab.appendChild(clr);
          }
          fs.appendChild(lab);
        });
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
      form.querySelectorAll('input[data-secret]').forEach(function (n) { if (n.value) sec[n.dataset.secret] = n.value; });
      return { config: cfg, secrets: sec };
    }
    function open(mode, type, src) {
      var t = byType[type];
      if (!t) { err(new Error('unknown type')); return; }
      current = { mode: mode, type: type, id: src && src.id, src: src };
      $('source-form-title').textContent = visible((mode === 'add' ? 'New ' : 'Edit ') + (t.title || type) + (src ? ' - ' + src.id : ''));
      build(t, src); box.hidden = false; box.scrollIntoView();
    }
    $('new-source').addEventListener('click', function () {
      var t = $('new-type').value; if (!t) { err(new Error('choose a type first')); return; }
      clearErr(); open('add', t, null);
    });
    form.addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      var g; try { g = gather(); } catch (e) { err(e); return; }
      var p;
      if (current.mode === 'add') {
        var id = $('src-id').value.trim();
        p = api('POST', 'plugins', { id: id, type: current.type, config: g.config, secrets: g.secrets });
      } else p = api('PUT', 'plugins/' + encodeURIComponent(current.id), { config: g.config, secrets: g.secrets });
      p.then(reload, err);
    });
    form.addEventListener('click', function (ev) {
      var b = ev.target.closest && ev.target.closest('button');
      if (!b) return;
      if (b.id === 'src-cancel') { box.hidden = true; return; }
      if (b.classList.contains('clear-secret')) {
        if (confirm('Delete the stored value of ' + b.dataset.name + '?')) api('DELETE', 'plugins/' + encodeURIComponent(current.id) + '/secrets/' + b.dataset.name).then(reload, err);
        return;
      }
      if (b.id === 'src-test') {
        var g; try { g = gather(); } catch (e) { err(e); return; }
        var id = current.mode === 'add' ? ($('src-id').value.trim() || 'test') : current.id;
        note('test-result', 'testing...'); note('src-test-result', 'testing...');
        api('POST', 'plugins/' + encodeURIComponent(id) + '/test', { type: current.type, config: g.config, secrets: g.secrets }).then(function (d) {
          var msg = (d.ok ? 'OK: ' : 'Failed: ') + d.message;
          note('test-result', msg); note('src-test-result', msg);
        }, function (e) { note('src-test-result', ''); err(e); });
      }
    });
    document.addEventListener('click', function (ev) {
      var b = ev.target.closest && ev.target.closest('button.src');
      if (!b) return;
      var tr = b.closest('tr'), id = tr.dataset.id, act = b.dataset.act, eid = encodeURIComponent(id);
      clearErr();
      if (act === 'edit') api('GET', 'plugins/' + eid).then(function (d) { open('edit', d.type, d); }, err);
      else if (act === 'test') { note('test-result', 'testing ' + id + '...'); api('POST', 'plugins/' + eid + '/test', {}).then(function (d) { note('test-result', id + ': ' + (d.ok ? 'OK: ' : 'failed: ') + d.message); }, err); }
      else if (act === 'enable' || act === 'disable') api('PATCH', 'plugins/' + eid, { enabled: act === 'enable' }).then(reload, err);
      else if (act === 'delete' && confirm('Delete the source ' + id + ' and its stored secrets?')) api('DELETE', 'plugins/' + eid).then(reload, err);
    });
  }

  // ================= alerts =================
  var af = $('alerts-form');
  if (af) {
    var doc = attrJson(af, 'doc') || {}, srcs = attrJson(af, 'sources') || [], dsps = attrJson(af, 'displays') || [];
    var SEV = ['crit', 'warn', 'unknown'], DEFAULT_MODE = { crit: 'until_ack', warn: 'none', unknown: 'none' };
    function setMode(prefix, sev, spec) {
      var sel = $(prefix + sev), inp = $((prefix === 'flash-' ? 'calm-' : null) + sev);
      if (spec && typeof spec === 'object') { sel.value = 'calm_after'; if (inp) inp.value = minutesOf(spec.calm_after) || 5; }
      else sel.value = spec || DEFAULT_MODE[sev];
    }
    SEV.forEach(function (s) { setMode('flash-', s, (doc.flash || {})[s]); });
    // the minutes only mean something for "calm to solid after N minutes"
    function syncCalm(s) { var c = $('calm-' + s); c.disabled = $('flash-' + s).value !== 'calm_after' || af.dataset.locked === 'yes'; }
    SEV.forEach(function (s) { syncCalm(s); $('flash-' + s).addEventListener('change', function () { syncCalm(s); }); });
    $('screen-signal').value = doc.screen_signal || 'border';
    $('flash-rate').value = String(doc.flash_rate || 1);
    $('flashing-default').checked = doc.flashing !== false;
    var ack = minutesOf(doc.ack_ttl === undefined ? '24h' : doc.ack_ttl);
    $('ack-forever').checked = ack !== null && ack >= 3650 * 1440;
    $('ack-ttl').value = $('ack-forever').checked ? '' : ack;
    $('mute-default').value = minutesOf(doc.mute_default === undefined ? '30m' : doc.mute_default);
    $('mute-max').value = minutesOf(doc.mute_max === undefined ? '8h' : doc.mute_max);
    $('mute-break').value = doc.mute_breakthrough === undefined ? '' : minutesOf(doc.mute_breakthrough);

    function modeSelect(withGlobal) {
      var s = el('select', {}, (withGlobal ? [el('option', { value: '', text: '(global)' })] : []).concat([
        el('option', { value: 'until_ack', text: 'until acknowledged' }), el('option', { value: 'calm_after', text: 'calm after N min' }), el('option', { value: 'none', text: 'never' })]));
      return s;
    }
    function nameSelect(list, value, what) {
      var s = el('select', { 'aria-label': what }, list.map(function (x) { return el('option', { value: x, text: x }); }));
      if (value && list.indexOf(value) < 0) s.appendChild(el('option', { value: value, text: value }));
      s.value = value || (list[0] || ''); return s;
    }
    function removeBtn(tr) { var b = el('button', { type: 'button', text: 'Remove' }); b.addEventListener('click', function () { tr.remove(); }); return b; }
    function modeCell(sev, spec) {
      var sel = modeSelect(true), mins = el('input', { type: 'number', min: 1, step: 1, 'class': 'mins', placeholder: 'min' });
      if (spec && typeof spec === 'object') { sel.value = 'calm_after'; mins.value = minutesOf(spec.calm_after) || 5; } else sel.value = spec || '';
      sel.setAttribute('aria-label', 'flash ' + sev); mins.setAttribute('aria-label', sev + ': solid after minutes');
      function sync() { mins.disabled = sel.value !== 'calm_after'; }
      sync(); sel.addEventListener('change', sync);
      var td = el('td', {}, [sel, mins]); td.dataset.sev = sev; return td;
    }
    function addSourceRow(id, o) {
      o = o || {};
      var tr = el('tr', {}, [el('td', {}, [nameSelect(srcs, id, 'source')]), el('td', {}, [el('input', { type: 'checkbox', 'class': 'never', 'aria-label': 'never flash this source' })])]);
      tr.querySelector('.never').checked = !!o.never_flash;
      SEV.forEach(function (s) { tr.appendChild(modeCell(s, (o.flash || {})[s])); });
      tr.appendChild(el('td', {}, [removeBtn(tr)])); $('ov-sources').querySelector('tbody').appendChild(tr);
    }
    function addDisplayRow(id, o) {
      o = o || {};
      var sig = el('select', {}, [el('option', { value: '', text: '(global)' }), el('option', { value: 'border', text: 'border flash' }), el('option', { value: 'header', text: 'header only' }), el('option', { value: 'none', text: 'none' })]);
      sig.value = o.screen_signal || '';
      sig.setAttribute('aria-label', 'whole-screen signal on this display');
      var tr = el('tr', {}, [el('td', {}, [nameSelect(dsps, id, 'display')]), el('td', {}, [el('input', { type: 'checkbox', 'class': 'never', 'aria-label': 'never flash on this display' })]), el('td', {}, [sig]), el('td', {}, [])]);
      tr.querySelector('.never').checked = !!o.never_flash; tr.lastChild.appendChild(removeBtn(tr));
      $('ov-displays').querySelector('tbody').appendChild(tr);
    }
    Object.keys(doc.sources || {}).forEach(function (k) { addSourceRow(k, doc.sources[k]); });
    Object.keys(doc.displays || {}).forEach(function (k) { addDisplayRow(k, doc.displays[k]); });
    $('ov-source-add').addEventListener('click', function () { if (srcs.length) addSourceRow(srcs[0]); else err(new Error('there are no sources yet')); });
    $('ov-display-add').addEventListener('click', function () { if (dsps.length) addDisplayRow(dsps[0]); else err(new Error('there are no displays yet')); });
    function readMode(sel, mins) {
      if (sel.value === 'calm_after') { var n = Number(mins.value); if (!(n > 0)) throw new Error('give the minutes for "calm after N minutes"'); return { calm_after: durMinutes(n) }; }
      return sel.value || undefined;
    }
    lockAll(af);
    af.addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      try {
        var out = JSON.parse(JSON.stringify(doc));
        out.flash = {};
        SEV.forEach(function (s) { out.flash[s] = readMode($('flash-' + s), $('calm-' + s)); });
        out.screen_signal = $('screen-signal').value;
        out.flash_rate = Number($('flash-rate').value);
        out.flashing = $('flashing-default').checked;
        if ($('ack-forever').checked) out.ack_ttl = '3650d'; else { var a = numOrNull('ack-ttl'); if (!(a > 0)) throw new Error('give the acknowledge lifetime in minutes'); out.ack_ttl = durMinutes(a); }
        var md = numOrNull('mute-default'), mx = numOrNull('mute-max'), mb = numOrNull('mute-break');
        if (!(md > 0) || !(mx > 0)) throw new Error('give the mute default and maximum in minutes');
        out.mute_default = durMinutes(md); out.mute_max = durMinutes(mx);
        if (mb) out.mute_breakthrough = durMinutes(mb); else delete out.mute_breakthrough;
        var so = {}, dd = {};
        $('ov-sources').querySelectorAll('tbody tr').forEach(function (tr) {
          var o = {}, id = tr.querySelector('select').value;
          if (tr.querySelector('.never').checked) o.never_flash = true;
          var fl = {};
          tr.querySelectorAll('td[data-sev]').forEach(function (td) { var m = readMode(td.querySelector('select'), td.querySelector('.mins')); if (m) fl[td.dataset.sev] = m; });
          if (Object.keys(fl).length) o.flash = fl;
          if (Object.keys(o).length) so[id] = o;
        });
        $('ov-displays').querySelectorAll('tbody tr').forEach(function (tr) {
          var o = {}, sels = tr.querySelectorAll('select'), id = sels[0].value;
          if (tr.querySelector('.never').checked) o.never_flash = true;
          if (sels[1].value) o.screen_signal = sels[1].value;
          if (Object.keys(o).length) dd[id] = o;
        });
        if (Object.keys(so).length) out.sources = so; else delete out.sources;
        if (Object.keys(dd).length) out.displays = dd; else delete out.displays;
        delete out.flash_decay;
      } catch (e) { err(e); return; }
      api('PUT', 'settings/problems', { settings: out }).then(function () { note('save-result', 'Saved. The next render uses the new behaviour.'); doc = out; }, err);
    });
    $('flash-now').addEventListener('click', function () {
      var on = this.dataset.on !== 'yes';
      api('PUT', 'flashing', { on: on }).then(reload, err);
    });

    // rules
    var rf = $('rules-form'), rules = attrJson(rf, 'doc') || [];
    var SEVS = ['ok', 'info', 'warn', 'crit', 'unknown'];
    function sevSelect(v, what) {
      var s = el('select', { 'aria-label': what }, [el('option', { value: '', text: '-' })].concat(SEVS.map(function (x) { return el('option', { value: x, text: x }); }))); s.value = v || ''; return s;
    }
    function addRule(r) {
      r = r || { match: {} }; var m = r.match || {};
      var labels = Object.keys(m.labels || {}).map(function (k) { return k + '=' + m.labels[k]; }).join(', ');
      var tr = el('tr', {}, [
        el('td', {}, [el('input', { type: 'text', 'class': 'r-source', value: m.source || '', list: 'rule-sources', 'aria-label': 'rule: source' })]),
        el('td', {}, [el('input', { type: 'text', 'class': 'r-key', value: m.key || '', 'aria-label': 'rule: key (glob)' })]),
        el('td', {}, [el('input', { type: 'text', 'class': 'r-labels', value: labels, 'aria-label': 'rule: labels' })]),
        el('td', {}, [el('input', { type: 'checkbox', 'class': 'r-ignore', 'aria-label': 'rule: ignore' })]),
        el('td', {}, [sevSelect(r.cap, 'rule: cap at')]), el('td', {}, [sevSelect(r.raise, 'rule: raise to')]),
        el('td', {}, [el('input', { type: 'text', 'class': 'r-rename', value: r.rename || '', 'aria-label': 'rule: rename to' })]),
        el('td', {}, [el('input', { type: 'text', 'class': 'r-for', value: r['for'] == null ? '' : r['for'], placeholder: '5m', 'aria-label': 'rule: only after' })]),
        el('td', {}, [])]);
      tr.querySelector('.r-ignore').checked = r.action === 'ignore';
      tr.lastChild.appendChild(removeBtn(tr)); $('rule-rows').querySelector('tbody').appendChild(tr);
    }
    var dl = el('datalist', { id: 'rule-sources' }, (attrJson(rf, 'sources') || []).map(function (s) { return el('option', { value: s }); }));
    rf.appendChild(dl);
    rules.forEach(addRule);
    $('rule-add').addEventListener('click', function () { addRule(null); });
    lockAll(rf);
    rf.addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      try {
        var out = [];
        $('rule-rows').querySelectorAll('tbody tr').forEach(function (tr) {
          var r = { match: {} }, v;
          if ((v = tr.querySelector('.r-source').value.trim())) r.match.source = v;
          if ((v = tr.querySelector('.r-key').value.trim())) r.match.key = v;
          if ((v = tr.querySelector('.r-labels').value.trim())) {
            r.match.labels = {};
            v.split(',').forEach(function (kv) { var i = kv.indexOf('='); if (i < 1) throw new Error('labels are k=v, k=v'); r.match.labels[kv.slice(0, i).trim()] = kv.slice(i + 1).trim(); });
          }
          if (tr.querySelector('.r-ignore').checked) r.action = 'ignore';
          var sels = tr.querySelectorAll('select');
          if (sels[0].value) r.cap = sels[0].value;
          if (sels[1].value) r.raise = sels[1].value;
          if ((v = tr.querySelector('.r-rename').value)) r.rename = v;
          if ((v = tr.querySelector('.r-for').value.trim())) r['for'] = /^\d+$/.test(v) ? Number(v) : v;
          if (!(r.action || r.cap || r.raise || r.rename || r['for'] !== undefined)) throw new Error('every rule needs an effect: ignore, cap, raise, rename or only-after');
          out.push(r);
        });
      } catch (e) { err(e); return; }
      var p = out.length ? api('PUT', 'settings/rules', { settings: out }) : api('DELETE', 'settings/rules').catch(function (e) { if (e.status !== 404) throw e; });
      p.then(function () { note('save-result', 'Rules saved.'); }, err);
    });
  }

  // ================= settings: general, MQTT, export/import =================
  var gf = $('general-form');
  if (gf) {
    var g = attrJson(gf, 'doc') || {};
    $('g-instance').value = g.instance || ''; $('g-timezone').value = g.timezone || ''; $('g-plaintext').checked = !!g.allow_plaintext_displays;
    lockAll(gf);
    gf.addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      var out = JSON.parse(JSON.stringify(g));
      ['instance', 'timezone'].forEach(function (k) { var v = $('g-' + k).value.trim(); if (v) out[k] = v; else delete out[k]; });
      if ($('g-plaintext').checked) out.allow_plaintext_displays = true; else delete out.allow_plaintext_displays;
      var p = Object.keys(out).length ? api('PUT', 'settings/general', { settings: out }) : api('DELETE', 'settings/general').catch(function (e) { if (e.status !== 404) throw e; });
      p.then(function () { note('save-result', 'General settings saved.'); g = out; }, err);
    });
  }
  var mf = $('mqtt-form');
  if (mf) {
    var m = attrJson(mf, 'doc') || {}, msec = attrJson(mf, 'secrets') || [];
    ['host', 'port', 'ca_file', 'username', 'discovery_prefix', 'instance'].forEach(function (k) { $('m-' + k).value = m[k] == null ? '' : m[k]; });
    $('m-tls').checked = !!m.tls;
    var pwStored = msec.filter(function (s) { return s.name === 'password'; })[0];
    $('m-password-state').textContent = pwStored ? (pwStored.needs_reentry ? 'stored, cannot be decrypted: enter it again' : 'stored (leave blank to keep it)') : (m.password_file || m.password_env ? 'read from a file or environment variable' : 'not set');
    lockAll(mf);
    mf.addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      var out = {};
      ['host', 'ca_file', 'username', 'discovery_prefix', 'instance'].forEach(function (k) { var v = $('m-' + k).value.trim(); if (v) out[k] = v; });
      var port = $('m-port').value.trim(); if (port) out.port = Number(port);
      if ($('m-tls').checked) out.tls = true;
      var sec = {}; if ($('m-password').value) sec.password = $('m-password').value;
      api('PUT', 'settings/mqtt', { settings: out, secrets: sec }).then(function () { note('save-result', 'MQTT saved: it applies when ttywall restarts.'); $('m-password').value = ''; }, err);
    });
    $('mqtt-clear-password').addEventListener('click', function () {
      if (confirm('Delete the stored MQTT password?')) api('DELETE', 'settings/mqtt/secrets/password').then(reload, err);
    });
    $('mqtt-disable').addEventListener('click', function () { if (confirm('Remove the MQTT settings (and the stored password)?')) api('DELETE', 'settings/mqtt').then(reload, err); });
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
    $('import-apply').addEventListener('click', function () { if (confirm('Import this document now?')) runImport(false); });
  }

  // ================= settings: backup and restore =================
  var bl = $('backup-list');
  if (bl) {
    var bk = { min: 8 };
    var askPw = $('backup').getAttribute('data-ask-password') !== '0';
    var pwOf = function (id) { var i = $(id); return i ? i.value : ''; };
    var pwClear = function (id) { var i = $(id); if (i) i.value = ''; };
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
        .then(function (r) { return saveBlob(r, 'ttywall-backup.zip'); }).then(function () { pwClear('backup-password'); $('backup-passphrase').value = ''; note('save-result', 'Backup downloaded.'); }, err);
    };
    var loadBackups = function () {
      return api('GET', 'system/backups').then(function (d) {
        bk.min = d.min_passphrase || 8;
        var tb = bl.tBodies[0]; tb.textContent = '';
        d.backups.forEach(function (b) {
          var dl = el('button', { type: 'button', text: 'Download', 'aria-label': 'Download ' + b.name });
          dl.addEventListener('click', function () { download({ name: b.name, password: pwOf('backup-password') }); });
          var rm = el('button', { type: 'button', text: 'Delete', 'aria-label': 'Delete ' + b.name });
          rm.addEventListener('click', function () { if (confirm('Delete ' + b.name + '?')) api('DELETE', 'system/backups/' + encodeURIComponent(b.name)).then(loadBackups, err); });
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
          if (!dry) waitForRestart(out);
        }); }).catch(err);
    };
    $('restore-check').addEventListener('click', function () { restore(true); });
    $('restore-go').addEventListener('click', function () {
      if (confirm('Replace ALL settings, users, displays and secrets with this backup, and restart ttywall?')) restore(false);
    });
  }

  // ================= history: preview and revert =================
  var revs = $('revisions');
  if (revs) revs.addEventListener('click', function (ev) {
    var b = ev.target.closest && ev.target.closest('button.rev'); if (!b) return;
    clearErr();
    var rev = b.closest('tr').dataset.rev, dry = b.dataset.act === 'preview';
    if (!dry && !confirm('Restore revision ' + rev + '?')) return;
    api('POST', 'config/history/' + rev + '/revert', { dry_run: dry }).then(function (d) {
      if (!dry) { reload(); return; }
      var out = $('rev-result'); out.hidden = false;
      out.textContent = visibleLines('Restoring revision ' + rev + ' would change:\n' + ['added', 'updated', 'removed'].map(function (k) { return d[k].length ? k + ': ' + d[k].join(', ') : ''; }).filter(Boolean).join('\n') + (d.diff ? '\n\n' + d.diff : '\n(no differences)'));
    }, err);
  });

  // ================= displays: assign, rename, text mirror =================
  var dd = json('display-data');
  if (page === 'displays' && dd) {
    var assignFor = null, mirrorFor = null, timer = null;
    var PAL = 16;
    function renderMirror(d) {
      var pre = $('mirror'); pre.textContent = '';
      $('mirror-info').textContent = d.connected ? (d.cols ? visible(d.cols + 'x' + d.rows + ', page ' + (d.page || '-') + (d.screen_on === false ? ', screen off' : '')) : 'connected, waiting for the first frame') : 'this display is not connected';
      (d.lines || []).forEach(function (runs) {
        runs.forEach(function (r) {
          var s = document.createElement('span');
          s.className = 'f' + (r[1] % PAL) + ' b' + (r[2] % PAL) + (r[3] ? ' bold' : '');
          s.textContent = r[0]; pre.appendChild(s);
        });
        pre.appendChild(document.createTextNode('\n'));
      });
    }
    function pollMirror() {
      if (!mirrorFor) return;
      api('GET', 'displays/' + encodeURIComponent(mirrorFor) + '/screen').then(renderMirror, function (e) { $('mirror-info').textContent = visible(e.message); });
    }
    document.addEventListener('click', function (ev) {
      var b = ev.target.closest && ev.target.closest('button.act'); if (!b) return;
      var act = b.dataset.act, id = b.closest('tr').dataset.id, info = dd.displays[id] || {};
      if (act !== 'mirror' && act !== 'rename' && act !== 'assign') return;
      ev.stopImmediatePropagation();  // app.js handles the other buttons
      if (act === 'mirror') {
        mirrorFor = id; $('mirror-box').hidden = false; $('mirror-title').textContent = visible('Text mirror - ' + (info.name || id));
        pollMirror(); if (timer) clearInterval(timer); timer = setInterval(pollMirror, 2000); $('mirror-box').scrollIntoView();
      } else if (act === 'rename') {
        var n = prompt('New name for this display', info.name || id);
        if (n && n !== info.name) api('PATCH', 'displays/' + encodeURIComponent(id), { name: n }).then(reload, err);
      } else if (act === 'assign') {
        assignFor = id; var box = $('assign-pages'); box.textContent = '';
        dd.pages.forEach(function (p) {
          var cb = el('input', { type: 'checkbox', value: p }); cb.checked = (info.pages || []).indexOf(p) >= 0;
          box.appendChild(el('label', {}, [cb, p]));
        });
        if (!dd.pages.length) box.textContent = 'there are no pages yet';
        $('assign-rotate').value = info.rotate || '';
        $('assign-title').textContent = visible('Assign pages - ' + (info.name || id) + ' (none ticked = all pages)');
        $('assign-box').hidden = false; $('assign-box').scrollIntoView();
      }
    }, true);
    var asf = $('assign-form');
    asf.addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      var pages = Array.prototype.slice.call($('assign-pages').querySelectorAll('input:checked')).map(function (c) { return c.value; });
      var rot = $('assign-rotate').value.trim();
      api('PUT', 'displays/' + encodeURIComponent(assignFor) + '/assignment', { pages: pages, rotate: rot === '' ? 0 : Number(rot) }).then(reload, err);
    });
    $('assign-cancel').addEventListener('click', function () { $('assign-box').hidden = true; });
  }
})();
