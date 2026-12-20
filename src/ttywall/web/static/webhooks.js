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
      var tr0 = el('tr', null, 'none'), td0 = el('td', 'no webhooks yet', 'empty'); td0.colSpan = 5; tr0.appendChild(td0); tb.appendChild(tr0);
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

  function openEdit(h) {
    editing = h ? h.id : null;
    var d = h ? h.doc : {};
    $('edit-box').hidden = false;
    $('edit-title').textContent = h ? 'Edit ' + h.id : 'Add a webhook';
    $('f-id').value = h ? h.id : ''; $('f-id').disabled = !!h;
    $('f-title').value = d.title || '';
    $('f-ips').value = (d.allow_ips || []).join(', ');
    $('f-rate').value = d.rate || data.limits.rate_default;
    $('f-enabled').checked = d.enabled !== false;
    $('f-rules').value = JSON.stringify(d.rules || [], null, 2);
    $('f-preset').value = '';
    $('f-help').textContent = '';
    $('edit-box').scrollIntoView({ block: 'nearest' });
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
    if (!$('f-title').value) $('f-title').value = p.title;
    $('f-help').textContent = p.help;
  });
  var add = $('hook-new');
  if (add) add.addEventListener('click', function () { openEdit(null); });
  $('f-cancel').addEventListener('click', function () { $('edit-box').hidden = true; });
  $('secret-close').addEventListener('click', function () { $('secret-box').hidden = true; $('secret-url').textContent = ''; });
  $('secret-copy').addEventListener('click', function () { if (navigator.clipboard) navigator.clipboard.writeText($('secret-url').textContent.replace(/^Signing secret: /, '').split(' ')[0]); });
  $('hook-form').addEventListener('submit', function (ev) {
    ev.preventDefault(); err(null);
    var rules;
    try { rules = JSON.parse($('f-rules').value || '[]'); } catch (e) { err(new Error('the rules are not valid JSON: ' + e.message)); return; }
    var doc = { rules: rules, enabled: $('f-enabled').checked, rate: Number($('f-rate').value) || data.limits.rate_default };
    if ($('f-title').value) doc.title = $('f-title').value;
    if (sel.value) doc.preset = sel.value; else if (editing) { var cur = data.webhooks.filter(function (x) { return x.id === editing; })[0]; if (cur && cur.doc.preset) doc.preset = cur.doc.preset; }
    var ips = $('f-ips').value.split(',').map(function (s) { return s.trim(); }).filter(Boolean);
    if (ips.length) doc.allow_ips = ips;
    var id = editing || $('f-id').value.trim();
    if (!id) { err(new Error('give the webhook an id')); return; }
    api('PUT', 'webhooks/' + encodeURIComponent(id), doc).then(function (r) {
      $('edit-box').hidden = true;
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
