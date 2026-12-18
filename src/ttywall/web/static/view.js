// issue #10: the read-only browser view of a dashboard or page. The server renders it (the text mirror); this page asks
// every 2 s, rotates the pages of a dashboard like a display does, and picks a size that fits the window.
(function () {
  'use strict';
  var pre = document.getElementById('view-screen');
  if (!pre || !window.TTYDraw) return;
  var $ = function (id) { return document.getElementById(id); };
  var fit = $('view-fit'), meter = $('view-meter');
  if (pre.dataset.display) { followDisplay(pre.dataset.display); return; }
  var SIZES = ['320x90', '240x67', '192x54', '160x45', '120x34', '80x24', '40x12'];
  var sel = $('view-size');
  SIZES.forEach(function (v) { var o = document.createElement('option'); o.value = v; o.textContent = v.replace('x', ' x '); sel.appendChild(o); });
  // a size asked for in the address (Displays > Open gives the display's own size), selected and listed first
  var asked = /^\d{2,3}x\d{1,3}$/.test(pre.dataset.size || '') ? pre.dataset.size : '';
  if (asked) {
    var o = sel.querySelector('option[value="' + asked + '"]');
    if (!o) { o = document.createElement('option'); o.value = asked; o.textContent = asked.replace('x', ' x ') + ' (display)'; sel.insertBefore(o, sel.options[1]); }
    sel.value = asked;
  }
  var zoomSel = $('view-zoom');
  function zoom() { return sel.value === 'auto' ? (+zoomSel.value || 1) : 1; }
  var dash = pre.dataset.dashboard, pageName = pre.dataset.page;
  var index = 0, meta = null, shownAt = Date.now(), busy = false, size = { cols: 0, rows: 0 };
  var BASE = 12; // px: the font size the cell measure is taken at

  function cell() { var r = meter.getBoundingClientRect(); return { w: r.width / 10, h: r.height }; }
  function wanted() {
    var v = sel.value, c = cell();
    if (v !== 'auto') { var p = v.split('x'); return { cols: +p[0], rows: +p[1] }; }
    var w = fit.clientWidth, h = Math.max(120, window.innerHeight - fit.getBoundingClientRect().top - 70);
    var z = zoom();  // fit the window: a bigger font gives fewer cells
    return { cols: Math.max(40, Math.min(500, Math.floor(w / (c.w * z)))), rows: Math.max(8, Math.min(200, Math.floor(h / (c.h * z)))) };
  }
  // fixed sizes shrink (or grow) the font until the whole screen is inside the window
  function scale(cols, rows) {
    var c = cell(), w = fit.clientWidth, h = Math.max(120, window.innerHeight - fit.getBoundingClientRect().top - 70);
    var k = Math.min(w / (cols * c.w), h / (rows * c.h));
    pre.style.fontSize = (sel.value === 'auto' ? BASE * Math.min(zoom(), k) : BASE * k).toFixed(2) + 'px';
  }
  function url() {
    var s = wanted(), q = [dash ? 'dashboard=' + encodeURIComponent(dash) : 'page=' + encodeURIComponent(pageName),
      'index=' + index, 'cols=' + s.cols, 'rows=' + s.rows];
    if ($('view-theme').value) q.push('theme=' + encodeURIComponent($('view-theme').value));
    return 'api/v1/view?' + q.join('&');
  }
  // the next page that rotates after the current one (dwell 0 = on command only); stays when nothing follows
  function advance() {
    if (!meta || !$('view-rotate').checked || meta.pages.length < 2) return;
    var cur = meta.dwell[index] || 0;
    if (!cur || Date.now() - shownAt < cur * 1000) return;
    for (var i = 1; i < meta.pages.length; i++) {
      var j = (index + i) % meta.pages.length;
      if (meta.dwell[j] > 0) { index = j; shownAt = Date.now(); return; }
    }
    shownAt = Date.now();
  }
  function refresh() {
    if (busy || document.hidden) return;
    busy = true;
    fetch(url(), { credentials: 'same-origin', headers: { Accept: 'application/json' } }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (d) {
        if (!r.ok) throw new Error((d.error && d.error.message) || ('HTTP ' + r.status));
        return d;
      });
    }).then(function (d) {
      meta = d; size = { cols: d.cols, rows: d.rows };
      window.TTYDraw.drawRuns(pre, d.lines, d.palette);
      scale(d.cols, d.rows);
      $('view-info').textContent = d.cols + 'x' + d.rows + ', page ' + d.page + ' (' + (d.index + 1) + '/' + d.pages.length + ')';
      $('form-error').textContent = '';
    }).catch(function (e) {
      $('form-error').textContent = String(e.message || e).replace(/[\u0000-\u001f]/g, ' ');
    }).then(function () { busy = false; });
  }
  function tick() { advance(); refresh(); }
  sel.addEventListener('change', function () { zoomSel.disabled = sel.value !== 'auto'; refresh(); });
  zoomSel.disabled = sel.value !== 'auto';
  zoomSel.addEventListener('change', refresh);
  $('view-theme').addEventListener('change', refresh);
  var rt = null;
  window.addEventListener('resize', function () { clearTimeout(rt); rt = setTimeout(refresh, 250); });
  setInterval(tick, 2000);
  refresh();

  // ?display=ID: exactly what that display shows right now (the server's last frame for it), every second
  function followDisplay(id) {
    var BASE_PX = 12, zs = $('view-zoom'), busyD = false;
    function fitTo(cols, rows) {
      var r = meter.getBoundingClientRect(), cw = r.width / 10, chh = r.height;
      var w = fit.clientWidth, h = Math.max(120, window.innerHeight - fit.getBoundingClientRect().top - 40);
      var k = Math.min(w / (cols * cw), h / (rows * chh)) * (+(zs && zs.value) || 1);
      pre.style.fontSize = (BASE_PX * Math.min(k, 3)).toFixed(2) + 'px';
    }
    function poll() {
      if (busyD || document.hidden) return;
      busyD = true;
      fetch('api/v1/displays/' + encodeURIComponent(id) + '/screen', { credentials: 'same-origin', headers: { Accept: 'application/json' } }).then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (d) {
          if (!r.ok) throw new Error((d.error && d.error.message) || ('HTTP ' + r.status));
          return d;
        });
      }).then(function (d) {
        var info = !d.connected ? 'not connected' : (d.screen_on === false ? 'connected, screen off' : (d.cols ? d.cols + 'x' + d.rows + ', page ' + (d.page || '-') : 'connected, waiting for the first frame'));
        if (d.camera) {
          var left = d.camera.seconds_left, until = '';
          if (left) { var t = new Date(Date.now() + left * 1000); until = ' (until ' + ('0' + t.getHours()).slice(-2) + ':' + ('0' + t.getMinutes()).slice(-2) + ')'; }
          info = 'CAMERA: ' + d.camera.name + until + ' - ' + info;
        }
        $('view-info').textContent = info.replace(/[\u0000-\u001f]/g, ' ');
        if (d.cols) { window.TTYDraw.drawRuns(pre, d.lines || [], d.palette); fitTo(d.cols, d.rows); }
        else { pre.textContent = ''; }
        $('form-error').textContent = '';
      }).catch(function (e) {
        $('form-error').textContent = String(e.message || e).replace(/[\u0000-\u001f]/g, ' ');
      }).then(function () { busyD = false; });
    }
    if (zs) zs.addEventListener('change', poll);
    window.addEventListener('resize', poll);
    setInterval(poll, 1000);
    poll();
  }
})();
