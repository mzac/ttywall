// ttywall web: the "Add a source" picker (issue #93). A searchable, grouped list of source types in one dialog.
//
//   TTYSourcePicker.open({types, refused, counts, onPick(type)})
//     types    [{type, title, category, category_label, summary, keywords, requires: [{name, present, when: {field, pattern}|null}], external}]   (GET /api/v1/plugin-types)
//     refused  {type: reason}   types that could not be loaded: shown greyed, not pickable
//     counts   {type: n}        instances already configured
//   The search box has the focus on open and matches title, type, category, summary and keywords (every word must
//   match). Enter picks the first match; Down moves from the search box into the tiles, arrows move between them,
//   Enter or Space picks. Recently used types come first (localStorage `ttywall.recentSources`, per browser).
//   Text goes through textContent only.
(function () {
  'use strict';
  var RECENT_KEY = 'ttywall.recentSources', RECENT_MAX = 6;

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = String(text);
    return e;
  }
  function recent() {
    try { var r = JSON.parse(localStorage.getItem(RECENT_KEY) || '[]'); return Array.isArray(r) ? r.filter(function (x) { return typeof x === 'string'; }) : []; }
    catch (e) { return []; }
  }
  function remember(type) {
    try { localStorage.setItem(RECENT_KEY, JSON.stringify([type].concat(recent().filter(function (x) { return x !== type; })).slice(0, RECENT_MAX))); }
    catch (e) { /* storage blocked: no recent list */ }
  }

  function open(o) {
    var M = window.TTYModal;
    var counts = o.counts || {}, refused = o.refused || {};
    var items = (o.types || []).map(function (t) {
      return { type: t.type, title: t.title || t.type, cat: t.category || 'generic', catLabel: t.category_label || 'Generic',
               summary: t.summary || '', requires: t.requires || [], external: !!t.external, off: null,
               hay: [t.title, t.type, t.category_label, t.category, t.summary].concat(t.keywords || []).join(' ').toLowerCase() };
    });
    Object.keys(refused).forEach(function (n) {
      items.push({ type: n, title: n, cat: 'unavailable', catLabel: 'Unavailable', summary: '', external: false, requires: [], off: String(refused[n]),
                   hay: (n + ' unavailable ' + refused[n]).toLowerCase() });
    });
    items.sort(function (a, b) { return a.title.toLowerCase() < b.title.toLowerCase() ? -1 : a.title.toLowerCase() > b.title.toLowerCase() ? 1 : 0; });
    var byType = {}; items.forEach(function (i) { byType[i.type] = i; });
    var catOrder = [], catLabels = {};
    items.forEach(function (i) { if (!catLabels[i.cat]) { catLabels[i.cat] = i.catLabel; catOrder.push(i.cat); } });
    catOrder.sort(function (a, b) { return (a === 'unavailable') - (b === 'unavailable') || (a === 'builtin') - (b === 'builtin') || (catLabels[a] < catLabels[b] ? -1 : 1); });
    var cat = '';  // '' = all
    var order = catOrder;  // the order of the groups on show

    var q = el('input', 'sp-search'); q.type = 'search'; q.placeholder = 'search: name, type, category, ups, vpn...'; q.autocomplete = 'off';
    q.setAttribute('aria-label', 'Search source types'); q.setAttribute('aria-controls', 'sp-list');
    var nav = el('div', 'sp-cats'); nav.setAttribute('role', 'group'); nav.setAttribute('aria-label', 'Categories');
    var list = el('div', 'sp-list'); list.id = 'sp-list';
    var status = el('p', 'note sp-status'); status.setAttribute('role', 'status');
    var side = el('div', 'sp-side'); side.appendChild(nav);
    var main = el('div', 'sp-main'); main.appendChild(list);
    var body = el('div', 'sp');
    body.appendChild(q); body.appendChild(el('div', 'sp-cols')); body.lastChild.appendChild(side); body.lastChild.appendChild(main); body.appendChild(status);

    var m = null;
    function pick(i) {
      if (i.off) return;
      remember(i.type);
      M.close(m, true);  // the focus goes back to the opener; the form then opens from there
      o.onPick(i.type);
    }
    function matches() {
      var words = q.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
      return items.filter(function (i) {
        if (cat && i.cat !== cat) return false;
        return words.every(function (w) { return i.hay.indexOf(w) >= 0; });
      });
    }
    // how well a type matches the search text: the type or title itself first, then words in the text around them
    function score(i, text) {
      var t = text.toLowerCase(), ty = i.type.toLowerCase(), ti = i.title.toLowerCase();
      if (!t) return 5;
      if (ty === t || ti === t) return 0;
      if (ty.indexOf(t) === 0 || ti.indexOf(t) === 0) return 1;
      if (ty.indexOf(t) >= 0 || ti.indexOf(t) >= 0) return 2;
      return 3;
    }
    function tile(i) {
      var b = el('button', 'sp-tile'); b.type = 'button'; b.dataset.type = i.type;
      if (i.off) { b.setAttribute('aria-disabled', 'true'); b.classList.add('sp-off'); }
      b.appendChild(el('span', 'sp-title', i.title));
      b.appendChild(el('span', 'sp-type dim', i.type));
      if (i.summary) b.appendChild(el('span', 'sp-sum', i.summary));
      var badges = el('span', 'sp-badges');
      if (i.off) badges.appendChild(el('span', 'sp-badge sp-badge-off', 'unavailable: ' + i.off));
      if (counts[i.type]) badges.appendChild(el('span', 'sp-badge', 'added: ' + counts[i.type]));
      i.requires.forEach(function (r) {
        if (r.present) return;
        var bd = el('span', 'sp-badge sp-badge-need', 'needs ' + r.name + (r.when ? ' for some options' : ''));
        bd.title = r.name + ' was not found on the server\'s PATH' + (r.when ? '; only some options need it' : '') + '; you can still add the source';
        badges.appendChild(bd);
      });
      if (i.external) badges.appendChild(el('span', 'sp-badge', 'external plugin'));
      if (badges.childNodes.length) b.appendChild(badges);
      b.addEventListener('click', function () { pick(i); });
      return b;
    }
    function group(title, rows) {
      var g = el('section', 'sp-group'); g.appendChild(el('h3', null, title));
      var grid = el('div', 'sp-grid'); rows.forEach(function (i) { grid.appendChild(tile(i)); });
      g.appendChild(grid); list.appendChild(g);
    }
    function render() {
      var vis = matches(), text = q.value.trim().toLowerCase(), searching = !!text;
      if (searching) {  // the best match first, also across the groups
        var sc = {}; vis.forEach(function (i) { sc[i.type] = score(i, text); });
        vis = vis.slice().sort(function (a, b) { return sc[a.type] - sc[b.type]; });  // stable: ties stay by title
        var best = {}; vis.forEach(function (i) { if (best[i.cat] == null) best[i.cat] = sc[i.type]; });
        order = catOrder.slice().sort(function (a, b) { return (best[a] == null ? 9 : best[a]) - (best[b] == null ? 9 : best[b]); });
      } else order = catOrder;
      list.textContent = '';
      if (!searching && !cat) {
        var rec = recent().map(function (t) { return byType[t]; }).filter(function (i) { return i && !i.off; });
        if (rec.length) group('Recently used', rec);
      }
      order.forEach(function (c) {
        var rows = vis.filter(function (i) { return i.cat === c; });
        if (rows.length) group(catLabels[c], rows);
      });
      if (!vis.length) list.appendChild(el('p', 'dim', 'No source type matches.'));
      status.textContent = vis.length + ' of ' + items.length + ' source types' + (cat ? ' in ' + catLabels[cat] : '');
      Array.prototype.forEach.call(nav.querySelectorAll('button'), function (b) {
        var on = (b.dataset.cat || '') === cat; b.setAttribute('aria-pressed', on ? 'true' : 'false');
      });
    }
    function navButton(key, label, n) {
      var b = el('button', 'chip sp-cat'); b.type = 'button'; b.dataset.cat = key; b.setAttribute('aria-pressed', 'false');
      b.appendChild(document.createTextNode(label + ' ')); b.appendChild(el('span', 'chipn', n));
      b.addEventListener('click', function () { cat = key; render(); q.focus(); });
      nav.appendChild(b);
    }
    navButton('', 'All', items.length);
    catOrder.forEach(function (c) { navButton(c, catLabels[c], items.filter(function (i) { return i.cat === c; }).length); });

    function tiles() { return Array.prototype.slice.call(list.querySelectorAll('.sp-tile')); }
    function enabledFirst() { var t = tiles().filter(function (b) { return b.getAttribute('aria-disabled') !== 'true'; }); return t[0] || null; }
    q.addEventListener('input', render);
    q.addEventListener('keydown', function (ev) {
      if (ev.key === 'Enter') {
        ev.preventDefault(); var f = enabledFirst(); if (f) f.click();
      } else if (ev.key === 'ArrowDown') {
        ev.preventDefault(); var t = tiles()[0]; if (t) t.focus();
      }
    });
    // Up/Down go to the tile above/below on screen (nearest column), also across groups of different widths
    function vertical(t, cur, down) {
      var r = cur.getBoundingClientRect(), cx = r.left + r.width / 2, best = null, bestTop = null, bestDx = 0;
      t.forEach(function (b) {
        var s = b.getBoundingClientRect();
        if (down ? s.top <= r.top + 2 : s.top >= r.top - 2) return;
        var dx = Math.abs(s.left + s.width / 2 - cx);
        var nearer = bestTop == null || (down ? s.top < bestTop - 2 : s.top > bestTop + 2);
        if (nearer || (Math.abs(s.top - bestTop) <= 2 && dx < bestDx)) { best = b; bestTop = s.top; bestDx = dx; }
      });
      return best;
    }
    list.addEventListener('keydown', function (ev) {
      var t = tiles(), i = t.indexOf(document.activeElement);
      if (i < 0) return;
      var to = null;
      if (ev.key === 'ArrowRight') to = t[Math.min(i + 1, t.length - 1)];
      else if (ev.key === 'ArrowLeft') to = i > 0 ? t[i - 1] : q;
      else if (ev.key === 'ArrowDown') to = vertical(t, t[i], true) || t[i];
      else if (ev.key === 'ArrowUp') to = vertical(t, t[i], false) || q;
      else if (ev.key === 'Home') to = t[0];
      else if (ev.key === 'End') to = t[t.length - 1];
      else return;
      ev.preventDefault();
      to.focus();
    });
    m = M.open({ title: 'Add a source', body: body, wide: true, dirty: function () { return false; }, focus: q, cls: 'sp-modal' });
    render();
    return m;
  }
  window.TTYSourcePicker = { open: open, recent: recent };
})();
