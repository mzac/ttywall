// Status page (#550): a source row opens a read-only dialog with what the source publishes now: state, last success,
// age, last error, interval, its items and facts (each with a filter) and series (sparkline). Data: GET api/v1/plugins/<id>/data.
// Text goes through textContent only; links are relative (Home Assistant ingress); the edit link only shows for admins.
(function () {
  'use strict';
  var M = window.TTYModal;
  if (document.body.dataset.page !== 'status') return;
  var REFRESH = 5000;

  function el(tag, cls, text) { var e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = String(text); return e; }
  function vis(s) { return String(s).replace(/[\u0000-\u001f\u007f]/g, function (c) { return c === '\u001b' ? '\u241b' : '\u2400'; }); }
  function ts(v) { return v == null ? '-' : new Date(v * 1000).toISOString().slice(0, 19).replace('T', ' ') + ' UTC'; }
  function age(v) {
    if (v == null) return '-';
    v = Math.max(0, Math.floor(v));
    var u = [['d', 86400], ['h', 3600], ['m', 60]];
    for (var i = 0; i < u.length; i++) if (v >= u[i][1]) return Math.floor(v / u[i][1]) + u[i][0];
    return v + 's';
  }
  function get(id) {
    return fetch('api/v1/plugins/' + encodeURIComponent(id) + '/data', { credentials: 'same-origin', headers: { 'Accept': 'application/json' } }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error((d.error && d.error.message) || ('HTTP ' + r.status));
        return d;
      });
    });
  }
  function num(v) { return Math.abs(v) >= 100 ? v.toFixed(0) : Math.abs(v) >= 1 ? v.toFixed(1) : v.toFixed(2); }

  // a small line of the values of a series: inline SVG, no script-supplied markup beyond numbers
  function spark(points) {
    var NS = 'http://www.w3.org/2000/svg', w = 120, h = 24, svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', '0 0 ' + w + ' ' + h); svg.setAttribute('class', 'spark'); svg.setAttribute('aria-hidden', 'true');
    if (points.length < 2) return svg;
    var lo = Math.min.apply(null, points), hi = Math.max.apply(null, points), span = hi - lo || 1, d = '';
    points.forEach(function (v, i) { d += (i ? 'L' : 'M') + (i * (w - 2) / (points.length - 1) + 1).toFixed(1) + ' ' + (h - 2 - (v - lo) / span * (h - 4)).toFixed(1); });
    var p = document.createElementNS(NS, 'path'); p.setAttribute('d', d); p.setAttribute('fill', 'none'); p.setAttribute('stroke', 'currentColor'); p.setAttribute('stroke-width', '1.5');
    svg.appendChild(p);
    return svg;
  }

  function section(title, id) {
    var s = el('section', 'srcdata-sec'), h = el('h3', null, title), count = el('span', 'dim');
    count.setAttribute('role', 'status');
    var f = el('input'); f.type = 'search'; f.autocomplete = 'off'; f.placeholder = 'Filter'; f.setAttribute('aria-label', 'Filter ' + title.toLowerCase());
    var bar = el('p', 'actions'); bar.appendChild(f); bar.appendChild(document.createTextNode(' ')); bar.appendChild(count);
    var wrap = el('div', 'srcdata-scroll'), tbl = el('table', 'srcdata-table'); tbl.id = id; wrap.appendChild(tbl);
    s.appendChild(h); s.appendChild(bar); s.appendChild(wrap);
    return { box: s, filter: f, count: count, table: tbl };
  }
  function match(q, parts) { q = q.trim().toLowerCase(); return !q || parts.join(' ').toLowerCase().indexOf(q) >= 0; }

  function open(id, opener) {
    var admin = document.body.dataset.role === 'admin';
    var body = el('div', 'srcdata'), facts = el('dl', 'srcdata-facts');
    var items = section('Items', 'srcdata-items'), vals = section('Facts', 'srcdata-values'), series = el('section', 'srcdata-sec');
    var links = el('p', 'srcdata-links'), err = el('p', 'warn'); err.hidden = true;
    body.appendChild(err); body.appendChild(facts); body.appendChild(items.box); body.appendChild(vals.box); body.appendChild(series); body.appendChild(links);
    var close = el('button', null, 'Close'); close.type = 'button';
    var foot = el('div', 'modal-actions'); foot.appendChild(close);
    var m = M.open({ title: 'Source ' + vis(id), body: body, footer: foot, wide: true, focus: items.filter, dirty: function () { return false; } });
    close.addEventListener('click', function () { M.close(m); });
    var data = null, timer = null, closed = false;

    function paint() {
      if (!data) return;
      facts.textContent = '';
      var st = el('span', 'st-' + data.state, data.state);
      [['State', st], ['Type', data.type || '-'], ['Last ok', ts(data.last_ok)], ['Age', age(data.age)], ['Interval', data.interval != null ? age(data.interval) : '-'],
       ['Last error', data.last_error || '-']].forEach(function (r) {
        var dt = el('dt', null, r[0]), dd = el('dd'); dd.appendChild(typeof r[1] === 'string' ? document.createTextNode(vis(r[1])) : r[1]); facts.appendChild(dt); facts.appendChild(dd);
      });
      // items
      var q = items.filter.value, tb = items.table; tb.textContent = '';
      var head = el('tr'); ['Key', 'Severity', 'Text', 'State'].forEach(function (h) { head.appendChild(el('th', null, h)); });
      var th = el('thead'); th.appendChild(head); tb.appendChild(th);
      var body1 = el('tbody'), n = 0;
      data.items.forEach(function (i) {
        if (!match(q, [i.key, i.severity, i.title, i.detail])) return;
        n++;
        var tr = el('tr', 'sev-' + i.severity);
        tr.appendChild(el('td', 'k', i.key)); tr.appendChild(el('td', null, i.severity)); tr.appendChild(el('td', null, i.title + (i.detail ? ' - ' + i.detail : '')));
        var flags = []; if (i.acked) flags.push('acknowledged'); if (data.muted_until && (i.severity === 'warn' || i.severity === 'crit')) flags.push('muted');
        tr.appendChild(el('td', 'dim', flags.join(', ') || '-')); body1.appendChild(tr);
      });
      if (!n) { var e1 = el('tr'), c1 = el('td', 'empty', data.items.length ? 'no match' : 'no items'); c1.colSpan = 4; e1.appendChild(c1); body1.appendChild(e1); }
      tb.appendChild(body1);
      items.count.textContent = n + ' of ' + data.items_total + (data.items_total > data.items.length ? ' (first ' + data.items.length + ' shown)' : '');
      // facts
      q = vals.filter.value; tb = vals.table; tb.textContent = '';
      head = el('tr'); ['Key', 'Value'].forEach(function (h) { head.appendChild(el('th', null, h)); });
      th = el('thead'); th.appendChild(head); tb.appendChild(th);
      var body2 = el('tbody'); n = 0;
      data.facts.forEach(function (f) {
        if (!match(q, [f.key, f.value])) return;
        n++; var tr = el('tr'); tr.appendChild(el('td', 'k', f.key)); tr.appendChild(el('td', 'v', f.value)); body2.appendChild(tr);
      });
      if (!n) { var e2 = el('tr'), c2 = el('td', 'empty', data.facts.length ? 'no match' : 'no facts'); c2.colSpan = 2; e2.appendChild(c2); body2.appendChild(e2); }
      tb.appendChild(body2);
      vals.count.textContent = n + ' of ' + data.facts_total + (data.facts_total > data.facts.length ? ' (first ' + data.facts.length + ' shown)' : '');
      // series: a sparkline and the latest value each
      series.textContent = '';
      if (data.series.length) {
        series.appendChild(el('h3', null, 'Series'));
        var ul = el('ul', 'srcdata-series');
        data.series.forEach(function (s) {
          var li = el('li'); li.appendChild(el('span', 'k', s.name)); li.appendChild(spark(s.points));
          li.appendChild(el('span', 'dim', (s.latest == null ? '-' : num(s.latest)) + (s.unit ? ' ' + s.unit : '') + ' (' + s.count + ' points)')); ul.appendChild(li);
        });
        series.appendChild(ul);
      }
      // links (relative: they work behind Home Assistant ingress)
      links.textContent = '';
      if (admin) { var a = el('a', null, 'Edit this source'); a.href = 'sources#edit=' + encodeURIComponent(id); links.appendChild(a); }
      links.appendChild(el('span', 'dim', (admin ? '  ' : '') + 'Pages using it: '));
      if (!data.pages.length) links.appendChild(el('span', 'dim', 'none'));
      data.pages.forEach(function (p, i) {
        if (i) links.appendChild(document.createTextNode(', '));
        if (admin) { var l = el('a', null, p); l.href = 'displays?page=' + encodeURIComponent(p) + '#pages'; links.appendChild(l); } else links.appendChild(el('span', null, p));
      });
    }
    function load() {
      get(id).then(function (d) { data = d; err.hidden = true; paint(); }, function (e) { err.textContent = 'Could not read this source: ' + e.message; err.hidden = false; })
        .then(function () { if (!closed) timer = setTimeout(load, REFRESH); });
    }
    items.filter.addEventListener('input', paint); vals.filter.addEventListener('input', paint);
    load();
    // stop polling once the dialog is gone (Escape, the x, Close)
    var watch = setInterval(function () { if (!document.body.contains(body)) { closed = true; clearTimeout(timer); clearInterval(watch); } }, 500);
  }

  document.addEventListener('click', function (ev) {
    var b = ev.target.closest && ev.target.closest('button.srcopen');
    if (b && M) open(b.dataset.source, b);
  });
})();
