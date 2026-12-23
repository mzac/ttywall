// ttywall web: the "Add a source" picker (issue #93). A searchable, grouped list of source types in one dialog.
// The groups and their small headings (#795) come from the server; the menu looks like the side menu of the pages
// (#756) and is a drop-down on a phone. A group without a type does not show.
//
//   TTYSourcePicker.open({types, refused, counts, onPick(type)})
//     types    [{type, title, category, category_label, category_heading, category_order, summary, keywords, requires: [{name, present, when: {field, pattern}|null}], external,
//                page_scenes: [{scene, name, text}]}]   (GET /api/v1/plugin-types)
//     refused  {type: reason}   types that could not be loaded: shown greyed, not pickable
//     counts   {type: n}        instances already configured
//   The search box has the focus on open and matches title, type, category, summary and keywords (every word must
//   match). Enter picks the first match; Down moves from the search box into the tiles, arrows move between them,
//   Enter or Space picks. Recently used types come first (localStorage `ttywall.recentSources`, per browser).
//   A type with full-screen graphics pages (#796) has a badge and a card with an example picture of each page
//   (static/preview-<scene>.webp, loaded only when shown): on hover and on keyboard focus after a short delay, and on
//   touch screens with a "Preview" button on the tile. The card stays while the pointer is on it and Esc closes it
//   (WCAG 1.4.13). TTYSourcePicker.preview(page_scenes) is the same content for the source form.
//   Text goes through textContent only.
(function () {
  'use strict';
  var RECENT_KEY = 'ttywall.recentSources', RECENT_MAX = 6;
  var SHOW_MS = 400, HIDE_MS = 250, GAP = 6, EDGE = 8;
  // the version of the static files; the picture URLs are relative to the page like the others (ingress path)
  var ASSET = document.currentScript ? (document.currentScript.getAttribute('src').split('?')[1] || '') : '';
  var NOTE = 'Graphics are an option per display; text displays show the text version.';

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

  // the pictures of a type's full-screen pages, each with the page name and one line, and the note
  function preview(scenes) {
    var box = el('div', 'sp-prev');
    scenes.forEach(function (s) {
      var f = el('figure'), img = el('img');
      img.width = 480; img.height = 270; img.alt = 'Example of the ' + s.name + ' page';
      img.src = 'static/preview-' + encodeURIComponent(s.scene) + '.webp' + (ASSET ? '?' + ASSET : '');
      var cap = el('figcaption'); cap.appendChild(el('strong', null, s.name)); cap.appendChild(document.createTextNode(' - ' + s.text));
      f.appendChild(img); f.appendChild(cap); box.appendChild(f);
    });
    box.appendChild(el('p', 'sp-prevnote dim', NOTE));
    return box;
  }
  function screenIcon() {
    var NS = 'http://www.w3.org/2000/svg';
    var svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', '0 0 16 14'); svg.setAttribute('aria-hidden', 'true'); svg.setAttribute('focusable', 'false');
    svg.setAttribute('class', 'sp-screen');
    var path = document.createElementNS(NS, 'path'); path.setAttribute('d', 'M1 1h14v9H1z M8 10v3 M4 13h8');
    svg.appendChild(path);
    return svg;
  }

  // the one card of a picker: how = 'hover' | 'focus' | 'button'
  function cards() {
    var host = null, card = null, cur = null, showT = 0, hideT = 0;
    function cancel() { clearTimeout(showT); clearTimeout(hideT); showT = hideT = 0; }
    function hide() {
      cancel();
      if (!card) return;
      card.remove(); card = null;
      cur.tile.removeAttribute('aria-describedby');
      if (cur.button) cur.button.setAttribute('aria-expanded', 'false');
      cur = null;
    }
    function place() {
      var r = cur.tile.getBoundingClientRect(), vw = document.documentElement.clientWidth, vh = window.innerHeight;
      var w = card.offsetWidth, h = card.offsetHeight, x, y;
      function clamp(v, max) { return Math.max(EDGE, Math.min(v, max - EDGE)); }
      if (r.right + GAP + w <= vw - EDGE) { x = r.right + GAP; y = clamp(r.top, vh - h); }
      else if (r.left - GAP - w >= EDGE) { x = r.left - GAP - w; y = clamp(r.top, vh - h); }
      else {  // below or above, whichever has the room
        x = clamp(r.left, vw - w);
        y = clamp(r.bottom + GAP + h <= vh - EDGE || r.top < vh - r.bottom ? r.bottom + GAP : r.top - GAP - h, vh - h);
      }
      card.style.left = x + 'px'; card.style.top = y + 'px';
    }
    function show(what) {
      hide();
      if (!what.tile.isConnected || !host || !host.isConnected) return;
      cur = what;
      card = el('div', 'sp-card' + (what.scenes.length > 1 ? ' sp-card-multi' : ''));
      card.id = 'sp-card';
      card.setAttribute('role', what.how === 'button' ? 'group' : 'tooltip');
      card.setAttribute('aria-label', 'Full-screen page of ' + what.title);
      var close = null;
      if (what.how === 'button') {
        close = el('button', 'sp-card-close', 'Close preview'); close.type = 'button';
        close.addEventListener('click', function () { var b = cur.button; hide(); b.focus(); });
        card.appendChild(close);
      }
      card.appendChild(preview(what.scenes));
      card.addEventListener('pointerenter', function () { clearTimeout(hideT); });
      card.addEventListener('pointerleave', function (ev) { if (ev.pointerType !== 'touch') leave(what.tile); });
      host.appendChild(card);
      place();
      what.tile.setAttribute('aria-describedby', card.id);
      if (what.button) what.button.setAttribute('aria-expanded', 'true');
      if (close) close.focus();
    }
    function later(what) {
      clearTimeout(hideT);
      if (cur && cur.tile === what.tile) return;
      clearTimeout(showT);
      showT = setTimeout(function () { show(what); }, SHOW_MS);
    }
    function leave(tile) {
      clearTimeout(showT);
      if (!cur || cur.tile !== tile || cur.how === 'button') return;
      clearTimeout(hideT);
      hideT = setTimeout(hide, HIDE_MS);
    }
    function key(ev) {  // Esc closes the card only, not the dialog (the window hears it before modal.js)
      if (ev.key !== 'Escape') return;
      if (!card) { cancel(); return; }
      ev.preventDefault(); ev.stopImmediatePropagation();
      var b = cur.how === 'button' ? cur.button : null;
      hide();
      if (b) b.focus();
    }
    function press(ev) { if (card && !card.contains(ev.target) && ev.target !== cur.button) hide(); }
    function scrolled(ev) {  // the card follows its tile and goes when the tile leaves the screen
      if (!card || card.contains(ev.target)) return;
      var r = cur.tile.getBoundingClientRect();
      if (r.bottom < 0 || r.top > window.innerHeight) hide(); else place();
    }
    window.addEventListener('keydown', key, true);
    document.addEventListener('pointerdown', press, true);
    window.addEventListener('scroll', scrolled, true);
    window.addEventListener('resize', hide);
    return {
      attach: function (node) { host = node; },
      hide: hide,
      // a tile with scenes and its Preview button
      bind: function (cell, tile, button, title, scenes) {
        function what(how) { return { tile: tile, button: button, title: title, scenes: scenes, how: how }; }
        cell.addEventListener('pointerenter', function (ev) { if (ev.pointerType !== 'touch') later(what('hover')); });
        cell.addEventListener('pointerleave', function (ev) { if (ev.pointerType !== 'touch') leave(tile); });
        tile.addEventListener('focus', function () { if (tile.matches(':focus-visible')) later(what('focus')); });
        tile.addEventListener('blur', function () { leave(tile); });
        button.addEventListener('click', function () {
          if (cur && cur.button === button && cur.how === 'button') hide(); else show(what('button'));
        });
      },
      destroy: function () {
        hide();
        window.removeEventListener('keydown', key, true);
        document.removeEventListener('pointerdown', press, true);
        window.removeEventListener('scroll', scrolled, true);
        window.removeEventListener('resize', hide);
      },
    };
  }

  function open(o) {
    var M = window.TTYModal;
    var counts = o.counts || {}, refused = o.refused || {};
    var items = (o.types || []).map(function (t) {
      return { type: t.type, title: t.title || t.type, cat: t.category || 'generic', catLabel: t.category_label || 'Generic',
               heading: t.category_heading || '', rank: t.category_order == null ? 998 : t.category_order,
               summary: t.summary || '', requires: t.requires || [], external: !!t.external, off: null,
               scenes: t.page_scenes || [],
               hay: [t.title, t.type, t.category_label, t.category, t.summary].concat(t.keywords || [],
                     (t.page_scenes || []).length ? ['graphics full screen full-screen page'].concat(t.page_scenes.map(function (s) { return s.name; })) : []).join(' ').toLowerCase() };
    });
    Object.keys(refused).forEach(function (n) {
      items.push({ type: n, title: n, cat: 'unavailable', catLabel: 'Unavailable', heading: '', rank: 999, summary: '', external: false, requires: [], scenes: [], off: String(refused[n]),
                   hay: (n + ' unavailable ' + refused[n]).toLowerCase() });
    });
    items.sort(function (a, b) { return a.title.toLowerCase() < b.title.toLowerCase() ? -1 : a.title.toLowerCase() > b.title.toLowerCase() ? 1 : 0; });
    var byType = {}; items.forEach(function (i) { byType[i.type] = i; });
    var catOrder = [], catLabels = {}, catHeadings = {}, catRank = {}, catCount = {};
    items.forEach(function (i) {
      if (!catLabels[i.cat]) { catLabels[i.cat] = i.catLabel; catHeadings[i.cat] = i.heading; catRank[i.cat] = i.rank; catOrder.push(i.cat); }
      catCount[i.cat] = (catCount[i.cat] || 0) + 1;
    });
    catOrder.sort(function (a, b) { return catRank[a] - catRank[b]; });  // menu order
    var cat = '';  // '' = all
    var order = catOrder;  // the order of the groups on show

    var q = el('input', 'sp-search'); q.type = 'search'; q.placeholder = 'search: name, type, category, ups, vpn...'; q.autocomplete = 'off';
    q.setAttribute('aria-label', 'Search source types'); q.setAttribute('aria-controls', 'sp-list');
    var nav = el('div', 'sp-cats'); nav.setAttribute('role', 'group'); nav.setAttribute('aria-label', 'Categories');
    var list = el('div', 'sp-list'); list.id = 'sp-list';
    var status = el('p', 'note sp-status'); status.setAttribute('role', 'status');
    var sel = el('select', 'sp-catsel'); sel.setAttribute('aria-label', 'Categories'); sel.setAttribute('aria-controls', 'sp-list');
    var only = el('input'); only.type = 'checkbox'; only.setAttribute('data-nodirty', '');
    var onlyLabel = el('label', 'sp-only'); onlyLabel.appendChild(only); onlyLabel.appendChild(document.createTextNode(' With full-screen page'));
    var bar = el('div', 'sp-bar'); bar.appendChild(q); bar.appendChild(onlyLabel);
    var card = cards();
    var side = el('div', 'sp-side'); side.appendChild(nav); side.appendChild(sel);
    var main = el('div', 'sp-main'); main.appendChild(list);
    var body = el('div', 'sp');
    body.appendChild(bar); body.appendChild(el('div', 'sp-cols')); body.lastChild.appendChild(side); body.lastChild.appendChild(main); body.appendChild(status);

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
        if (only.checked && !i.scenes.length) return false;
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
      if (i.scenes.length) {
        var pb = el('span', 'sp-badge sp-badge-page'); pb.appendChild(screenIcon()); pb.appendChild(document.createTextNode('Full-screen page'));
        badges.appendChild(pb);
      }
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
      var cell = el('div', 'sp-cell'); cell.appendChild(b);
      if (i.scenes.length) {
        var pv = el('button', 'sp-preview', 'Preview'); pv.type = 'button';
        pv.setAttribute('aria-label', 'Preview the full-screen page of ' + i.title); pv.setAttribute('aria-expanded', 'false');
        cell.classList.add('sp-has-preview'); cell.appendChild(pv);
        card.bind(cell, b, pv, i.title, i.scenes);
      }
      return cell;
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
      card.hide();
      list.textContent = '';
      if (!searching && !cat) {
        var rec = recent().map(function (t) { return byType[t]; }).filter(function (i) { return i && !i.off && (!only.checked || i.scenes.length); });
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
      sel.value = cat;
    }
    function choose(key) { cat = key; render(); list.scrollTop = 0; }
    // one entry of the menu: a button (wide screens) and the same as an option of the drop-down (phones)
    function entry(key, label, n, optParent) {
      var b = el('button', 'sp-cat'); b.type = 'button'; b.dataset.cat = key; b.setAttribute('aria-pressed', 'false');
      b.appendChild(el('span', 'sp-catname', label)); b.appendChild(document.createTextNode(' ')); b.appendChild(el('span', 'count', n));
      b.addEventListener('click', function () { choose(key); q.focus(); });
      nav.appendChild(b);
      var op = el('option', null, label + ' (' + n + ')'); op.value = key; optParent.appendChild(op);
    }
    entry('', 'All', items.length, sel);
    var heading = null, optgroup = sel;
    catOrder.forEach(function (c) {
      if (catHeadings[c] !== heading) {
        heading = catHeadings[c]; optgroup = sel;
        if (heading) {
          var h = el('span', 'sidegrp', heading); h.setAttribute('role', 'presentation'); nav.appendChild(h);
          optgroup = el('optgroup'); optgroup.label = heading; sel.appendChild(optgroup);
        }
      }
      entry(c, catLabels[c], catCount[c], heading ? optgroup : sel);
    });
    sel.addEventListener('change', function () { choose(sel.value); });

    function tiles() { return Array.prototype.slice.call(list.querySelectorAll('.sp-tile')); }
    function enabledFirst() { var t = tiles().filter(function (b) { return b.getAttribute('aria-disabled') !== 'true'; }); return t[0] || null; }
    q.addEventListener('input', render);
    only.addEventListener('change', render);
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
    m = M.open({ title: 'Add a source', body: body, wide: true, dirty: function () { return false; }, focus: q, cls: 'sp-modal', onClose: card.destroy });
    card.attach(m.dlg);
    render();
    return m;
  }
  window.TTYSourcePicker = { open: open, recent: recent, preview: preview };
})();
