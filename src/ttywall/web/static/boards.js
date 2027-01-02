// Boards page (#812): operate every board (large buttons), import a list with a preview, and for administrators edit
// the boards (the `boards` and `fields` options of board sources). Text goes through textContent only.
(function () {
  'use strict';
  if (document.body.dataset.page !== 'boards') return;
  var $ = function (id) { return document.getElementById(id); };
  var data = JSON.parse($('boards-data').textContent);
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  var csrf = csrfMeta ? csrfMeta.content : '';
  var M = window.TTYModal;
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
        if (!r.ok) throw new Error((d.error && d.error.message) || ('HTTP ' + r.status));
        return d;
      });
    });
  }
  function err(e) { $('form-error').textContent = visible(e.message || e); }
  function clearErr() { $('form-error').textContent = ''; $('save-result').textContent = ''; }
  function el(tag, attrs, kids) {
    var n = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) { if (k === 'text') n.textContent = visible(attrs[k]); else if (attrs[k] != null) n.setAttribute(k, attrs[k]); });
    (kids || []).forEach(function (c) { if (c) n.appendChild(typeof c === 'string' ? document.createTextNode(visible(c)) : c); });
    return n;
  }
  function btn(label, fn, cls, name) { var b = el('button', { type: 'button', 'class': cls, text: label, 'aria-label': name }); b.addEventListener('click', fn); return b; }

  // ---- operating ------------------------------------------------------------------------------------------------
  var openMore = {};  // scoreboards whose field list is open
  var boards = [], sig = null, typed = {};  // typed: what stands in an input, kept across a redraw
  function path(b, action) { return 'boards/' + encodeURIComponent(b.source) + '/' + encodeURIComponent(b.id) + '/' + action; }
  function act(b, action, body) {
    clearErr();
    return api('POST', path(b, action), body || {}).then(function () { return refresh(true); }, function (e) { err(e); return refresh(true); });
  }
  function input(key, attrs) {
    var i = el('input', attrs);
    i.value = typed[key] || '';
    i.dataset.key = key;
    i.addEventListener('input', function () { typed[key] = i.value; });
    return i;
  }
  function fieldBlock(b, f) {
    var id = b.key + '/' + f.id, label = f.label;
    var box = el('div', { 'class': 'board-field', 'data-field': f.id }, [el('h3', { text: label })]);
    var can = data.can_control;
    function op(action, text, cls, body, name, n) {  // n: what tells the button from its neighbours (focus after a redraw)
      var x = btn(text, function () { act(b, action, body); }, cls, name);
      x.dataset.act = f.id + ':' + action + (n !== undefined ? ':' + n : '');
      return x;
    }
    if (f.type === 'number') {
      var val = el('output', { 'class': 'board-value', text: f.value == null ? '-' : String(f.value), 'aria-label': label + ' value' });
      box.appendChild(el('div', { 'class': 'board-number' }, [
        can ? op('dec', '\u2212' + f.step, 'big', { field: f.id }, label + ': subtract ' + f.step) : null, val,
        can ? op('inc', '+' + f.step, 'big', { field: f.id }, label + ': add ' + f.step) : null]));
    } else if (f.type === 'choice') {
      box.appendChild(el('div', { 'class': 'board-choices', role: 'group', 'aria-label': label }, f.choices.map(function (c, n) {
        var x = op('set', c, 'big', { field: f.id, value: c }, label + ': ' + c, n);
        x.setAttribute('aria-pressed', f.value === c ? 'true' : 'false');
        x.disabled = !can;
        return x;
      })));
    } else if (f.type === 'text') {
      box.appendChild(el('p', { 'class': 'board-text', text: f.value || '-' }));
    } else {
      var rows = f.value || [];
      var tb = el('tbody', {}, rows.map(function (r, i) {
        var tds = r.map(function (c, n) { return el('td', { 'data-label': f.columns[n], text: c }); });
        if (can) tds.push(el('td', { 'class': 'acts-cell' }, [op('remove', 'Remove', '', { field: f.id, value: r }, 'Remove row ' + (i + 1) + ' of ' + label, i)]));
        return el('tr', {}, tds);
      }));
      if (!rows.length) tb.appendChild(el('tr', { 'class': 'none' }, [el('td', { 'class': 'empty', colspan: f.columns.length + 1, text: 'empty' })]));
      box.appendChild(el('div', { 'class': 'board-rows' }, [el('table', { 'class': 'cards' }, [
        el('thead', {}, [el('tr', {}, f.columns.map(function (c) { return el('th', { text: c }); }).concat(can ? [el('th', {}, [el('span', { 'class': 'sr', text: 'Actions' })])] : []))]), tb])]));
    }
    if (!can) return box;
    if (f.type === 'text' || f.type === 'number') {
      var inp = input(id, { type: f.type === 'number' ? 'number' : 'text', step: 'any', maxlength: f.max_length, 'aria-label': 'New value of ' + label });
      var form = el('form', { 'class': 'board-set' }, [inp, el('button', { type: 'submit', text: 'Set' }),
        btn('Clear', function () { act(b, 'clear', { field: f.id }); }, '', 'Clear ' + label)]);
      form.addEventListener('submit', function (ev) {
        ev.preventDefault();
        if (inp.value === '') return;
        var v = f.type === 'number' ? Number(inp.value) : inp.value;
        delete typed[id];
        act(b, 'set', { field: f.id, value: v });
      });
      box.appendChild(form);
    } else if (f.type === 'choice') {
      box.appendChild(el('p', {}, [btn('Clear', function () { act(b, 'clear', { field: f.id }); }, '', 'Clear ' + label)]));
    } else {
      var cells = f.columns.map(function (c, n) { return input(id + '/' + n, { type: 'text', maxlength: data.max_cell, placeholder: c, 'aria-label': 'New row of ' + label + ': ' + c }); });
      var add = el('form', { 'class': 'board-set' }, cells.concat([el('button', { type: 'submit', text: 'Add row' }),
        btn('Import...', function () { openImport(b, f); }, '', 'Import rows into ' + label)]));
      add.addEventListener('submit', function (ev) {
        ev.preventDefault();
        var row = cells.map(function (c) { return c.value; });
        if (!row.join('').trim()) return;
        f.columns.forEach(function (c, n) { delete typed[id + '/' + n]; });
        act(b, 'add', { field: f.id, value: row });
      });
      box.appendChild(add);
    }
    return box;
  }
  // ---- scoreboards (#813): large buttons per side, the clock, the period; the plain fields stay below for corrections
  var skew = 0;  // server time minus this browser's, in seconds
  function faceText(b) {
    var r = b.score.rules, c = b.score.clock || {};
    var el_ = (c.accum || 0) + (c.state === 'running' ? Math.max(0, Date.now() / 1000 + skew - c.since) : 0);
    var s = r.clock === 'down' ? Math.ceil(Math.max(0, r.minutes * 60 - el_) - 1e-6) : Math.floor(el_);
    var m = Math.floor(s / 60), h = Math.floor(m / 60), two = function (n) { return (n < 10 ? '0' : '') + n; };
    var word = r.clock === 'down' && s <= 0 ? 'time is up' : c.state === 'running' ? 'running' : c.state === 'paused' ? 'stopped' : 'ready';
    return { text: (h ? h + ':' + two(m % 60) : two(m)) + ':' + two(s % 60), word: word };
  }
  function tick() {
    boards.forEach(function (b) {
      if (!b.score || b.score.rules.clock === 'none') return;
      var n = document.querySelector('article[data-key="' + b.key + '"] .score-clock');
      if (!n) return;
      var f = faceText(b);
      if (n.textContent !== f.text + ' ' + f.word) { n.firstChild.textContent = f.text; n.lastChild.textContent = f.word; }
    });
  }
  setInterval(tick, 250);
  function scoreBlock(b) {
    var r = b.score.rules, v = {}, can = data.can_control;
    b.fields.forEach(function (f) { v[f.id] = f.value; });
    function op(action, text, body, name, id) {
      var x = btn(text, function () { act(b, action, body); }, 'big', name);
      x.dataset.act = id || action + ':' + text;
      return x;
    }
    function sideName(s) { return v[s] || (s === 'home' ? 'Home' : 'Guests'); }
    function side(s) {
      var name = sideName(s), f = s + '_score';
      var kids = [el('h3', { text: name + (v.serving === s ? ' (serving)' : '') }),
        el('output', { 'class': 'board-value', text: String(v[f] || 0), 'aria-label': name + ' score' })];
      if (can) {
        var row = r.points.map(function (p) { return op('inc', '+' + p, { field: f, value: p }, name + ': add ' + p, f + '+' + p); });
        row.push(op('dec', '\u22121', { field: f, value: 1 }, name + ': take 1 away', f + '-'));
        kids.push(el('div', { 'class': 'score-keys' }, row));
        var more = [];
        if (r.fouls) more.push(op('inc', 'Foul', { field: s + '_fouls' }, name + ': foul', s + '_fouls'));
        if (r.timeouts) more.push(op('inc', 'Timeout', { field: s + '_timeouts' }, name + ': timeout', s + '_timeouts'));
        if (r.serving) more.push(op('set', 'Serves', { field: 'serving', value: s }, name + ' serves', s + '_serve'));
        if (more.length) kids.push(el('div', { 'class': 'score-keys' }, more));
      }
      var counts = [];
      if (r.set_points) counts.push(r.period.toLowerCase() + 's ' + (v[s + '_sets'] || 0));
      if (r.fouls) counts.push('fouls ' + (v[s + '_fouls'] || 0));
      if (r.timeouts) counts.push('timeouts left ' + Math.max(0, r.timeouts - (v[s + '_timeouts'] || 0)));
      if (counts.length) kids.push(el('p', { 'class': 'dim', text: counts.join(', ') }));
      return el('div', { 'class': 'score-side', role: 'group', 'aria-label': name }, kids);
    }
    var mid = [el('h3', { text: r.period + ' ' + (v.period || 1) })];
    if (r.clock !== 'none') {
      var face = faceText(b);
      mid.push(el('output', { 'class': 'board-value score-clock', 'aria-label': 'match clock' },
        [el('span', { text: face.text }), ' ', el('small', { text: face.word })]));
      if (can) {
        mid.push(el('div', { 'class': 'score-keys' }, [op('clock', 'Start', { value: 'start' }, 'Start the clock', 'clock_start'),
          op('clock', 'Stop', { value: 'stop' }, 'Stop the clock', 'clock_stop'),
          op('clock', 'Reset clock', { value: 'reset' }, 'Reset the clock', 'clock_reset')]));
        var inp = input(b.key + '/clock', { type: 'text', maxlength: 8, placeholder: 'mm:ss', 'aria-label': 'Set the clock to' });
        var form = el('form', { 'class': 'board-set' }, [inp, el('button', { type: 'submit', text: 'Set clock' })]);
        form.addEventListener('submit', function (ev) {
          ev.preventDefault();
          var t = inp.value.trim();
          if (!t) return;
          delete typed[b.key + '/clock'];
          act(b, 'clock', { value: t });
        });
        mid.push(form);
      }
    }
    if (can) mid.push(el('div', { 'class': 'score-keys' }, [op('next_period', 'Next ' + r.period.toLowerCase(), {}, 'Next ' + r.period.toLowerCase(), 'next_period')]));
    if (b.score.last) mid.push(el('p', { 'class': 'dim', text: 'last entry: ' + b.score.last }));
    return el('div', { 'class': 'score' }, [side('home'), el('div', { 'class': 'score-mid' }, mid), side('away')]);
  }
  // ---- counters (#818): a new order, ready, collected; the specials and hours are in the fields below
  function counterBlock(b) {
    var v = {}, can = data.can_control;
    b.fields.forEach(function (f) { v[f.id] = f.value; });
    function numbers(id) { return (v[id] || []).map(function (r) { return r[0]; }); }
    function op(action, text, body, name, id) {
      var x = btn(text, function () { act(b, action, body); }, 'big', name);
      x.dataset.act = id || action;
      return x;
    }
    function column(title, list, action, word, id) {
      var kids = [el('h3', { text: title })];
      if (!list.length) kids.push(el('p', { 'class': 'dim', text: 'none' }));
      else if (!can) kids.push(el('p', { 'class': 'board-value', text: list.map(function (n) { return (b.counter.prefix || '') + n; }).join(', ') }));
      else kids.push(el('div', { 'class': 'score-keys' }, list.map(function (n) {
        return op(action, (b.counter.prefix || '') + n, { value: n }, 'Number ' + n + ': ' + word, id + ':' + n);
      })));
      if (can && list.length) kids.push(el('p', { 'class': 'dim', text: 'press a number when it is ' + word }));
      return el('div', { 'class': 'counter-col', role: 'group', 'aria-label': title }, kids);
    }
    var kids = [];
    if (can) {
      var key = b.key + '/number';
      var inp = input(key, { type: 'text', inputmode: 'numeric', pattern: '[0-9]*', maxlength: 4, placeholder: 'next', 'aria-label': 'Order number' });
      var form = el('form', { 'class': 'board-set counter-new' }, [inp, el('button', { type: 'submit', 'class': 'big', text: 'New order' }),
        btn('Ready now', function () {
          var n = inp.value.trim();
          delete typed[key];
          act(b, 'call', n ? { value: n } : {});
        }, 'big', 'Mark as ready: the typed number, or the one waiting longest')]);
      form.addEventListener('submit', function (ev) {
        ev.preventDefault();
        var n = inp.value.trim();
        delete typed[key];
        act(b, 'order', n ? { value: n } : {});
      });
      kids.push(form);
    }
    kids.push(el('div', { 'class': 'counter' }, [column('Preparing', numbers('preparing'), 'call', 'ready', 'call'),
      column('Ready to collect', numbers('ready').slice().reverse(), 'collect', 'collected', 'collect')]));
    if (b.counter.last) kids.push(el('p', { 'class': 'dim', text: 'last entry: ' + b.counter.last }));
    return el('div', {}, kids);
  }
  // ---- households (#825): done and swap per turn; the privacy level and the dinners are the fields below
  function householdBlock(b) {
    var can = data.can_control, h = b.household;
    var rows = h.turns.map(function (t, i) {
      var who = t.who || (h.privacy === 'hidden' ? 'name hidden' : '');
      var kids = [el('span', { 'class': 'turn-task', text: (i + 1) + '. ' + t.task + (who ? ': ' + who : '') + (t.done ? ' (done)' : '') })];
      if (can) {
        [['done', t.done ? 'Not done' : 'Done'], ['swap', t.swapped ? 'Swap back' : 'Swap']].forEach(function (a) {
          var x = btn(a[1], function () { act(b, a[0], { value: i + 1 }); }, 'big', t.task + ': ' + a[1]);
          x.dataset.act = a[0] + ':' + i;
          kids.push(x);
        });
      }
      return el('li', {}, kids);
    });
    return el('div', {}, [el('h3', { text: 'Whose turn today' }),
      rows.length ? el('ul', { 'class': 'turns' }, rows) : el('p', { 'class': 'dim', text: 'no turns in the source' })]);
  }
  // ---- due dates (#993): every date, nearest first, each with "done"; the pasted list is the field below
  function dueBlock(b) {
    var can = data.can_control;
    var rows = b.due.rows.map(function (r) {
      var left = r.done ? 'done' : r.days === 0 ? 'today' : r.days === 1 ? 'tomorrow' : r.days > 1 ? 'in ' + r.days + ' days' : -r.days + (r.days === -1 ? ' day' : ' days') + ' overdue';
      var word = r.level === 'crit' ? 'CRIT ' : r.level === 'warn' ? 'WARN ' : '';
      var kids = [el('span', { 'class': 'turn-task' + (word ? ' due-' + r.level : ''), text: word + r.name + ': ' + left + ' (' + r.due + (r.repeat ? ', ' + r.repeat : '') + ')' })];
      if (can) {
        var x = btn(r.done ? 'Not done' : 'Done', function () { act(b, 'done', { value: r.id }); }, 'big', r.name + ': ' + (r.done ? 'Not done' : 'Done'));
        x.dataset.act = 'done:' + r.id;
        kids.push(x);
      }
      return el('li', {}, kids);
    });
    return el('div', {}, [rows.length ? el('ul', { 'class': 'turns' }, rows) : el('p', { 'class': 'dim', text: 'no dates yet: type them in the source, or import a list below' })]);
  }
  function card(b) {
    var head = [el('h2', { text: b.label })];
    var acts = [];
    if (data.can_control) {
      var undo = btn('Undo', function () { act(b, 'undo'); }, 'big', 'Undo the last change of ' + b.label);
      undo.dataset.act = 'undo'; undo.disabled = !b.undo;
      var reset = btn('Reset', function () {
        M.confirm({ title: 'Reset board', message: b.score ? 'Reset the score, the clock and the periods of "' + visible(b.label) + '"? Names and colours stay. Undo brings it back.' : b.counter ? 'Take all numbers off "' + visible(b.label) + '" and start counting again? Specials and hours stay. Undo brings it back.' : b.due ? 'Take every done mark off "' + visible(b.label) + '"? Each row shows its own date again; the list stays. Undo brings the marks back.' : b.household ? 'Take the done and swapped marks off "' + visible(b.label) + '"? The dinners and the names setting stay. Undo brings them back.' : b.kind === 'outoforder' ? 'Mark everything as in order again? Undo brings the marks back.' : b.kind === 'schoolday' ? 'Take today\'s plan and notice away? The pasted timetable stays. Undo brings them back.' : 'Empty every field of "' + visible(b.label) + '"? Undo brings it back.', confirmText: 'Reset', danger: true }).then(function (yes) { if (yes) act(b, 'reset'); });
      }, '', 'Reset ' + b.label);
      acts.push(undo, reset);
    }
    if (data.can_admin && writable(b.source) && !b.household && !b.due && b.kind !== 'outoforder') {
      acts.push(btn('Edit', function () { edit(b); }, 'cfg', 'Edit ' + b.label), btn('Delete', function () { remove(b); }, 'cfg danger', 'Delete ' + b.label));
    }
    head.push(el('span', { 'class': 'head-acts' }, acts));
    var fields = el('div', { 'class': 'board-fields' }, b.fields.map(function (f) { return fieldBlock(b, f); }));
    var body = [fields];
    if (b.score || b.counter) {
      var more = el('details', { 'class': 'score-more' }, [el('summary', { text: b.score ? 'Names, colours and corrections' : 'Specials, opening hours and corrections' }), fields]);
      more.open = !!openMore[b.key];
      more.addEventListener('toggle', function () { openMore[b.key] = more.open; });
      body = [b.score ? scoreBlock(b) : counterBlock(b), more];
    }
    if (b.household) body = [householdBlock(b), fields];
    if (b.due) { fields.classList.add('wide'); body = [dueBlock(b), fields]; }  // the list has five columns
    return el('article', { 'class': 'board', 'data-key': b.key }, [el('div', { 'class': 'sec-head' }, head),
      el('p', { 'class': 'dim', text: 'source ' + b.source + (b.kind !== 'generic' ? ', ' + b.kind : '') + (b.by ? ', last change: ' + b.by : '') })].concat(body));
  }
  function render() {
    var now = JSON.stringify([boards, Object.keys(sources).map(function (s) { return [s, writable(s)]; })]);
    if (now === sig) return;  // a button must not be replaced under the pointer
    sig = now;
    var host = $('boards'), a = document.activeElement, was = null;
    if (a && host.contains(a)) was = { key: a.closest('[data-key]:not(input)').dataset.key, act: a.dataset.act, input: a.tagName === 'INPUT' ? a.dataset.key : null };
    host.textContent = '';
    boards.forEach(function (b) { host.appendChild(card(b)); });
    if (was) {
      var c = host.querySelector('article[data-key="' + was.key + '"]');
      var f = was.input ? host.querySelector('input[data-key="' + was.input + '"]') : c && was.act && c.querySelector('[data-act="' + was.act + '"]');
      if (f && !f.disabled) f.focus();
    }
    $('board-empty').hidden = !!boards.length;
  }
  var busy = null, wanted = false;
  function refresh() {
    if (busy) { wanted = true; return busy; }
    busy = api('GET', 'boards').then(function (d) {
      busy = null; boards = d.boards; data.max_cell = d.limits.max_cell; skew = d.now - Date.now() / 1000; render(); tick();
      if (wanted) { wanted = false; return refresh(); }
    }, function (e) { busy = null; err(e); });
    return busy;
  }
  setInterval(function () { if (!document.hidden && !M.isOpen()) refresh(); }, 2000);

  // ---- import ---------------------------------------------------------------------------------------------------
  var importing = null;
  function openImport(b, f) {
    clearErr();
    importing = { board: b, field: f };
    $('rows-title').textContent = visible('Import rows: ' + b.label + ', ' + f.label);
    $('rows-help').textContent = visible(f.columns.length > 1
      ? 'One row per line: ' + f.columns.join(', ') + '. Separate the cells with commas, semicolons or tabs; a first line with these names is skipped.'
      : 'One row per line.');
    $('rows-file').value = ''; $('rows-text').value = ''; $('rows-mode').value = 'replace';
    stale();
    M.openBox($('rows-box'), { focus: $('rows-text') });
  }
  var previews = 0;  // an answer for lines that were edited meanwhile is dropped
  function stale() { previews++; $('rows-preview').textContent = ''; $('rows-go').disabled = true; }
  function importBody(dry) { return { field: importing.field.id, text: $('rows-text').value, mode: $('rows-mode').value, dry_run: dry }; }
  function preview() {
    stale();
    var mine = previews;
    api('POST', path(importing.board, 'import'), importBody(true)).then(function (d) {
      if (mine !== previews) return;
      var out = $('rows-preview');
      out.textContent = '';
      out.appendChild(el('p', { text: d.read + ' row(s) read; the list goes from ' + d.before + ' to ' + d.after + '. Nothing is changed yet.' }));
      d.notes.forEach(function (n) { out.appendChild(el('p', { 'class': 'warn', text: n })); });
      out.appendChild(el('div', { 'class': 'board-rows' }, [el('table', {}, [
        el('thead', {}, [el('tr', {}, d.columns.map(function (c) { return el('th', { text: c }); }))]),
        el('tbody', {}, d.rows.slice(0, 10).map(function (r) { return el('tr', {}, r.map(function (c) { return el('td', { text: c }); })); }))])]));
      if (d.rows.length > 10) out.appendChild(el('p', { 'class': 'dim', text: 'the first 10 are shown' }));
      $('rows-go').disabled = false;
    }, function (e) { if (mine === previews) $('rows-preview').appendChild(el('p', { 'class': 'error', text: e.message })); });
  }
  if (data.can_control) {
    $('rows-check').addEventListener('click', preview);
    $('rows-text').addEventListener('input', stale);
    $('rows-mode').addEventListener('change', stale);
    $('rows-file').addEventListener('change', function () {
      var file = $('rows-file').files[0];
      if (!file) return;
      var r = new FileReader();
      r.onload = function () { $('rows-text').value = r.result; preview(); };
      r.readAsText(file);
    });
    $('rows-form').addEventListener('submit', function (ev) {
      ev.preventDefault();
      if ($('rows-go').disabled) return;
      $('rows-go').disabled = true;
      api('POST', path(importing.board, 'import'), importBody(false)).then(function () {
        M.close($('rows-box'), true); refresh();
      }, function (e) { $('rows-preview').textContent = visible(e.message); });
    });
    $('rows-cancel').addEventListener('click', function () { M.close($('rows-box')); });
  }

  // ---- definitions (administrators): the options of board sources -------------------------------------------------
  var sources = {}, editing = null;
  function writable(sid) { var s = sources[sid]; return !!s && !s.locked && !data.readonly; }
  function writableIds() { return Object.keys(sources).filter(writable).sort(); }
  function loadSources() {
    return api('GET', 'plugins').then(function (d) {
      sources = {};
      d.plugins.filter(function (p) { return p.type === 'board'; }).forEach(function (p) { sources[p.id] = p; });
      $('board-add').disabled = data.readonly || (!!Object.keys(sources).length && !writableIds().length);
      $('board-add').title = data.readonly ? 'the configuration is read only' : $('board-add').disabled ? 'set in the configuration file' : '';
      window.TTYForms.syncEmpty();
      render();
    }, err);
  }
  function save(sid, boardList, fields) {
    var src = sources[sid];
    var cfg = JSON.parse(JSON.stringify(src.config || {})); delete cfg.id; delete cfg.type;
    cfg.boards = boardList; cfg.fields = fields;
    return api('PUT', 'plugins/' + encodeURIComponent(sid), { config: cfg, enabled: src.enabled }).then(function () {
      $('save-result').textContent = 'Saved';
      return loadSources().then(function () { setTimeout(refresh, 300); refresh(); });  // the source restarts
    });
  }
  function listOf(sid, key) { return (((sources[sid] || {}).config || {})[key] || []).slice(); }
  function remove(b) {
    M.confirm({ title: 'Delete board', message: 'Delete "' + visible(b.label) + '" and its values? Home Assistant loses its entities too.', confirmText: 'Delete', danger: true }).then(function (yes) {
      if (!yes) return;
      clearErr();
      save(b.source, listOf(b.source, 'boards').filter(function (x) { return x.id !== b.id; }),
        listOf(b.source, 'fields').filter(function (x) { return x.board !== b.id; })).catch(err);
    });
  }

  var TYPES = [['number', 'Number'], ['text', 'Text'], ['choice', 'Choice'], ['list', 'List']];
  var rowsOfForm = [];  // {orig, type, label, id, node, get()}
  function fieldRow(orig) {
    var t = orig || { type: 'number' };
    function inp(text, type, value, attrs) {
      var i = el('input', Object.assign({ type: type }, attrs || {}));
      i.value = value == null ? '' : value;
      return { input: i, label: el('label', {}, [text + ' ', i]) };
    }
    var name = inp('Name', 'text', t.label, { maxlength: 60 }), id = inp('Id', 'text', t.id, { maxlength: 40, placeholder: 'made from the name' });
    id.input.disabled = !!orig;
    var type = el('select', {}, TYPES.map(function (x) { return el('option', { value: x[0], text: x[1] }); }));
    type.value = t.type || 'number';
    var min = inp('Smallest', 'number', t.min, { step: 'any' }), max = inp('Largest', 'number', t.max, { step: 'any' }), step = inp('Step', 'number', t.step, { step: 'any', min: 0, placeholder: '1' });
    var len = inp('Most characters', 'number', t.max_length, { min: 1, max: 200 });
    var choices = inp('Choices, separated by commas', 'text', t.choices);
    var cols = inp('Columns, separated by commas', 'text', t.columns, { placeholder: 'one column' });
    var num = el('div', { 'class': 'now-row' }, [min.label, max.label, step.label]);
    function shown() {
      num.hidden = type.value !== 'number'; len.label.hidden = type.value !== 'text';
      choices.label.hidden = type.value !== 'choice'; cols.label.hidden = type.value !== 'list';
    }
    type.addEventListener('change', shown); shown();
    var row = {};
    var node = el('fieldset', { 'class': 'board-def' }, [el('legend', { text: 'Field' }), name.label, el('label', {}, ['Type ', type]),
      num, len.label, choices.label, cols.label, id.label,
      el('p', {}, [btn('Up', function () { move(row, -1); }, '', 'Move field up'), ' ', btn('Down', function () { move(row, 1); }, '', 'Move field down'), ' ',
        btn('Remove field', function () { rowsOfForm.splice(rowsOfForm.indexOf(row), 1); drawRows(); }, 'danger')])]);
    row.node = node;
    row.focus = function () { name.input.focus(); };
    row.get = function (board, taken) {
      var label = name.input.value.trim(), fid = id.input.value.trim();
      if (!label && !fid) throw new Error('every field needs a name');
      var f = { board: board, id: fid || slug(label, taken, 'field'), type: type.value };
      if (label) f.label = label;
      if (type.value === 'number') [['min', min], ['max', max], ['step', step]].forEach(function (p) { if (p[1].input.value !== '') f[p[0]] = Number(p[1].input.value); });
      if (type.value === 'text' && len.input.value !== '') f.max_length = Number(len.input.value);
      if (type.value === 'choice') f.choices = choices.input.value;
      if (type.value === 'list' && cols.input.value.trim()) f.columns = cols.input.value;
      return f;
    };
    return row;
  }
  function move(row, d) {
    var i = rowsOfForm.indexOf(row), j = i + d;
    if (j < 0 || j >= rowsOfForm.length) return;
    rowsOfForm.splice(i, 1); rowsOfForm.splice(j, 0, row); drawRows();
  }
  function drawRows() { var h = $('b-fields'); h.textContent = ''; rowsOfForm.forEach(function (r) { h.appendChild(r.node); }); }
  function slug(name, taken, fallback) {
    var base = name.toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g, '').replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 36) || fallback;
    var id = base, n = 1;
    while (taken.indexOf(id) >= 0 || id === 'undo' || id === 'reset') id = base + '-' + (++n);
    return id;
  }
  function edit(b) {
    clearErr();
    editing = b;
    var open = writableIds();
    $('board-title').textContent = visible(b ? 'Edit board: ' + b.label : 'Add a board');
    var sel = $('b-source'); sel.textContent = '';
    open.forEach(function (s) { sel.appendChild(el('option', { value: s, text: s })); });
    if (b) sel.value = b.source;
    $('b-source-wrap').hidden = !!b || open.length < 2;
    var def = b ? listOf(b.source, 'boards').filter(function (x) { return x.id === b.id; })[0] || {} : {};
    $('b-label').value = def.label || ''; $('b-id').value = def.id || ''; $('b-id').disabled = !!b;
    $('b-kind').value = def.kind === 'scoreboard' || def.kind === 'counter' ? def.kind : 'generic'; $('b-kind').disabled = !!b;
    $('b-sport').value = def.sport || 'generic';
    $('b-minutes').value = def.period_minutes == null ? '' : def.period_minutes;
    $('b-horn').checked = !!def.horn;
    $('b-keep').value = def.ready_keep_minutes || ''; $('b-prefix').value = def.number_prefix || ''; $('b-bell').checked = !!def.bell;
    kindShown();
    var fields = b ? listOf(b.source, 'fields').filter(function (f) { return f.board === b.id; }) : [];
    rowsOfForm = (fields.length ? fields : [null]).map(fieldRow);
    drawRows();
    M.openBox($('board-box'), { focus: $('b-label') });
  }
  function kindShown() {
    var sb = $('b-kind').value === 'scoreboard', own = $('b-kind').value !== 'generic';  // own: the kind brings its fields
    $('b-counter').hidden = $('b-kind').value !== 'counter';
    $('b-score').hidden = !sb; $('b-fields').hidden = own; $('b-add-field').hidden = own;
  }
  if (data.can_admin) {
    $('b-kind').addEventListener('change', kindShown);
    $('board-add').addEventListener('click', function () { edit(null); });
    $('board-cancel').addEventListener('click', function () { M.close($('board-box')); });
    $('b-add-field').addEventListener('click', function () { var r = fieldRow(null); rowsOfForm.push(r); drawRows(); r.focus(); });
    $('board-form').addEventListener('submit', function (ev) {
      ev.preventDefault(); clearErr();
      var sid = editing ? editing.source : $('b-source').value || writableIds()[0];
      var boardList = listOf(sid, 'boards'), all = listOf(sid, 'fields'), label = $('b-label').value.trim(), id = $('b-id').value.trim();
      var def, fields = [];
      try {
        if (editing) { def = Object.assign({}, boardList.filter(function (x) { return x.id === editing.id; })[0]); id = editing.id; }
        else {
          if (!label && !id) throw new Error('give the board a name');
          id = id || slug(label, boardList.map(function (x) { return x.id; }), 'board');
          if (boardList.some(function (x) { return x.id === id; })) throw new Error('there is a board with this id already');
          def = { id: id };
        }
        if (label) def.label = label; else delete def.label;
        if ($('b-kind').value === 'scoreboard') {  // its fields come with the sport
          def.kind = 'scoreboard'; def.sport = $('b-sport').value;
          if ($('b-minutes').value !== '') def.period_minutes = Number($('b-minutes').value); else delete def.period_minutes;
          if ($('b-horn').checked) def.horn = true; else delete def.horn;
        } else if ($('b-kind').value === 'counter') {
          def.kind = 'counter';
          if ($('b-keep').value !== '') def.ready_keep_minutes = Number($('b-keep').value); else delete def.ready_keep_minutes;
          if ($('b-prefix').value.trim()) def.number_prefix = $('b-prefix').value.trim(); else delete def.number_prefix;
          if ($('b-bell').checked) def.bell = true; else delete def.bell;
        } else {
          if (!rowsOfForm.length) throw new Error('a board needs at least one field');
          var taken = [];
          rowsOfForm.forEach(function (r) { var f = r.get(id, taken); taken.push(f.id); fields.push(f); });
        }
      } catch (e) { return err(e); }
      $('board-save').disabled = true;
      var target = sid || 'boards';
      (sid ? Promise.resolve() : api('POST', 'plugins', { id: target, type: 'board', config: {} }).then(loadSources)).then(function () {
        var list = listOf(target, 'boards'), at = list.map(function (x) { return x.id; }).indexOf(id);
        if (at < 0) list.push(def); else list[at] = def;
        return save(target, list, listOf(target, 'fields').filter(function (f) { return f.board !== id; }).concat(fields));
      }).then(function () { M.close($('board-box'), true); }).catch(err).then(function () { $('board-save').disabled = false; });
    });
    loadSources();
  }
  refresh();
})();
