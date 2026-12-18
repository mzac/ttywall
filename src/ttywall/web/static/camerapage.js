// The camera page form of the page editor (docs/plugins/camera.md "Camera pages"). It edits the page's `graphics`
// option (scene: cameras) and writes the structure the scene reads; keys it does not know are kept as they are.
// PRIVACY (docs/design/cameras.md): the browser never gets a picture. The list shows names and a status; "Show on
// display" sends the camera command so the framing is checked on the real screen. Untrusted text via textContent only.
(function () {
  'use strict';
  var LAYOUTS = ['auto', '1', '2x2', '3x3', '1+3'];
  var LAYOUT_LABEL = { auto: 'auto (by number of cameras)', '1': '1 (one camera)', '2x2': '2 x 2', '3x3': '3 x 3', '1+3': '1 large + 3 small' };
  var MAX = 9;

  function create(o) {
    var el = o.el, visible = o.visible, root = o.root;
    var sel = [], pageGfx = {}, locked = false, listed = [], loaded = false, filter = '', dragFrom = -1;
    var dom = {};

    function key(c) { return c.source + '/' + c.camera; }
    function find(c) { return listed.filter(function (x) { return x.source === c.source && x.camera === c.camera; })[0]; }
    function changed() { if (o.onChange) o.onChange(); }

    function ago(t, now) {
      var s = Math.max(0, Math.round(now - t));
      return s < 90 ? s + ' s ago' : s < 5400 ? Math.round(s / 60) + ' min ago' : Math.round(s / 3600) + ' h ago';
    }
    function statusOf(c, now) {
      var st = c && c.state;
      if (!st || st.ok === null) return ['unknown', 'not fetched now'];
      if (st.ok) return ['ok', 'last picture ' + ago(st.last_picture_at, now) + ', ' + st.width + 'x' + st.height];
      return ['bad', st.error ? 'no picture: ' + st.error : 'no picture yet'];
    }
    function dot(kind, text) { return el('span', { 'class': 'cam-dot cam-' + kind, title: text, 'aria-hidden': 'true' }); }

    // ---- the list of cameras the sources have -----------------------------------------------------------
    var now = Date.now() / 1000;
    function drawAvailable() {
      var box = dom.avail; box.textContent = '';
      if (!loaded) { box.appendChild(el('p', { 'class': 'dim', text: 'Loading cameras...' })); return; }
      if (!listed.length) { box.appendChild(el('p', { 'class': 'dim', text: 'No source lists a camera yet. Add a camera, protect or homeassistant source (with camera entities) under Sources.' })); return; }
      var f = filter.toLowerCase(), groups = {}, shown = 0;
      listed.forEach(function (c) {
        if (f && (c.label + ' ' + c.source + ' ' + c.camera).toLowerCase().indexOf(f) < 0) return;
        (groups[c.source] = groups[c.source] || []).push(c); shown++;
      });
      if (!shown) { box.appendChild(el('p', { 'class': 'dim', text: 'No camera matches "' + filter + '".' })); return; }
      Object.keys(groups).sort(function (a, b) { return a.localeCompare(b, undefined, { sensitivity: 'base' }); }).forEach(function (sid) {
        var g = el('div', { 'class': 'cam-group', role: 'group', 'aria-label': 'cameras of source ' + sid }, [el('h4', { text: sid })]);
        groups[sid].forEach(function (c) {
          var on = sel.some(function (s) { return key(s) === key(c); });
          var cb = el('input', { type: 'checkbox', 'data-nodirty': true, 'aria-label': 'use camera ' + c.label });
          cb.checked = on; cb.disabled = locked || (!on && sel.length >= MAX);
          cb.addEventListener('change', function () { toggle(c, cb.checked); });
          var st = statusOf(c, now);
          g.appendChild(el('label', { 'class': 'cam-row' }, [cb, dot(st[0], st[1]), el('span', { 'class': 'cam-name', text: c.label }),
            el('span', { 'class': 'dim cam-meta', title: 'cameras are fetched only while a display shows them', text: c.kind + ' - ' + st[1] })]));
        });
        box.appendChild(g);
      });
    }
    function toggle(c, on) {
      if (locked) return;
      if (on) { if (sel.length < MAX) sel.push({ source: c.source, camera: c.camera, settings: {} }); }
      else sel = sel.filter(function (s) { return key(s) !== key(c); });
      drawAll(); changed();
    }

    // ---- the chosen cameras, in order ---------------------------------------------------------------------
    function num(v) { return v === '' || v == null ? null : Number(v); }
    function field(label, ctl) { return el('label', { 'class': 'cam-f' }, [el('span', { text: label }), ctl]); }
    function selectOf(opts, value, aria) {
      var s = el('select', { 'aria-label': aria });
      opts.forEach(function (p) { s.appendChild(el('option', { value: p[0], text: p[1] })); });
      s.value = value; return s;
    }
    function move(i, d) {
      var j = i + d; if (locked || j < 0 || j >= sel.length) return;
      var t = sel[i]; sel[i] = sel[j]; sel[j] = t; drawSelected(); changed();
      var b = dom.sel.querySelectorAll('li')[j]; if (b) { var k = b.querySelector(d < 0 ? '.cam-up' : '.cam-down'); if (k && !k.disabled) k.focus(); else b.querySelector('summary').focus(); }
      o.say('moved ' + label(sel[j]) + ' to position ' + (j + 1));
    }
    function label(s) { var c = find(s); return s.settings.label || (c && c.label) || s.camera; }
    function drawSelected() {
      var ul = dom.sel; ul.textContent = '';
      dom.none.hidden = sel.length > 0;
      sel.forEach(function (s, i) {
        var c = find(s), st = c ? statusOf(c, now) : ['unknown', 'not listed by its source right now'];
        var set = s.settings;
        var li = el('li', { 'class': 'cam-sel', 'data-i': i });
        var handle = el('span', { 'class': 'cam-handle', title: 'drag to reorder', 'aria-hidden': 'true', text: '\u2261' });
        handle.addEventListener('pointerdown', function () { if (!locked) li.draggable = true; });
        li.addEventListener('dragstart', function (ev) { dragFrom = i; ev.dataTransfer.effectAllowed = 'move'; try { ev.dataTransfer.setData('text/plain', String(i)); } catch (e) { /* ignore */ } li.classList.add('drag'); });
        li.addEventListener('dragend', function () { li.draggable = false; li.classList.remove('drag'); });
        li.addEventListener('dragover', function (ev) { if (dragFrom >= 0) { ev.preventDefault(); ev.dataTransfer.dropEffect = 'move'; } });
        li.addEventListener('drop', function (ev) {
          ev.preventDefault(); if (dragFrom < 0 || dragFrom === i || locked) return;
          var m = sel.splice(dragFrom, 1)[0]; sel.splice(i, 0, m); dragFrom = -1; drawSelected(); changed();
        });
        var up = el('button', { type: 'button', 'class': 'cam-up', 'aria-label': 'move ' + label(s) + ' up', text: '\u2191' });
        var down = el('button', { type: 'button', 'class': 'cam-down', 'aria-label': 'move ' + label(s) + ' down', text: '\u2193' });
        up.disabled = locked || i === 0; down.disabled = locked || i === sel.length - 1;
        up.addEventListener('click', function () { move(i, -1); }); down.addEventListener('click', function () { move(i, 1); });
        var rm = el('button', { type: 'button', 'aria-label': 'remove ' + label(s), text: 'Remove' }); rm.disabled = locked;
        rm.addEventListener('click', function () { sel.splice(i, 1); drawAll(); changed(); o.say('removed ' + label(s)); });
        var head = el('div', { 'class': 'cam-head' }, [handle, el('span', { 'class': 'cam-pos', text: String(i + 1) }), dot(st[0], st[1]),
          el('span', { 'class': 'cam-name', text: label(s) }), el('span', { 'class': 'dim cam-meta', text: key(s) + (c ? '' : ' (not listed)') }), el('span', { 'class': 'cam-btns' }, [up, down, rm])]);
        // settings of this camera (core/camentry.py): empty = the page's value
        var lab = el('input', { type: 'text', maxlength: 60, 'aria-label': 'label of ' + label(s), 'data-nodirty': true, placeholder: c ? c.label : '' }); lab.value = set.label || '';
        lab.addEventListener('input', function () { set.label = lab.value; changed(); });
        var iv = el('input', { type: 'number', min: 0.5, max: 60, step: 0.5, 'aria-label': 'interval of ' + label(s), placeholder: 'page' }); iv.value = set.interval == null ? '' : set.interval;
        iv.addEventListener('input', function () { set.interval = num(iv.value); changed(); });
        var fit = selectOf([['', 'as the page'], ['fit', 'fit'], ['fill', 'fill']], set.fit || '', 'fit of ' + label(s));
        fit.addEventListener('change', function () { set.fit = fit.value || null; changed(); });
        var rot = selectOf([['0', '0'], ['90', '90'], ['180', '180'], ['270', '270']], String(set.rotate || 0), 'rotate ' + label(s));
        rot.addEventListener('change', function () { set.rotate = Number(rot.value); changed(); });
        var crop = set.crop || ['', '', '', ''];
        var cin = ['x', 'y', 'width', 'height'].map(function (n, k) {
          var inp = el('input', { type: 'number', min: 0, max: 100, step: 1, 'aria-label': 'crop ' + n + ' percent of ' + label(s), 'class': 'cam-crop' }); inp.value = crop[k];
          inp.addEventListener('input', function () {
            var v = cin.map(function (q) { return q.value; });
            set.crop = v.every(function (q) { return q === ''; }) ? null : v.map(num); changed();
          });
          return inp;
        });
        function tri(k, what) {
          var s2 = selectOf([['', 'as the page'], ['true', 'yes'], ['false', 'no']], set[k] == null ? '' : String(set[k]), what + ' ' + label(s));
          s2.addEventListener('change', function () { set[k] = s2.value === '' ? null : s2.value === 'true'; changed(); }); return s2;
        }
        var dsp = selectOf((o.displays() || []).map(function (d) { return [d.id, d.name || d.id]; }), (o.displays()[0] || {}).id || '', 'display to show ' + label(s) + ' on');
        var show = el('button', { type: 'button', text: 'Show on display (30 s)', title: 'checks the framing on the real screen; no picture is sent to the browser' });
        show.addEventListener('click', function () { o.show(dsp.value, key(s), 30, show); });
        show.disabled = !dsp.value;
        var det = el('details', { 'class': 'cam-set' }, [el('summary', { text: 'Settings' }),
          el('div', { 'class': 'cam-grid' }, [field('Label', lab), field('Interval (s)', iv), field('Fit', fit), field('Rotate (degrees)', rot),
            field('Sharpen', tri('sharpen', 'sharpen')), field('Caption', tri('caption', 'caption')),
            el('fieldset', { 'class': 'cam-cropset' }, [el('legend', { text: 'Crop (percent of the turned picture: x, y, width, height)' })].concat(cin)),
            el('p', { 'class': 'actions cam-showrow' }, [el('label', {}, [el('span', { text: 'Display ' }), dsp]), show])])]);
        li.appendChild(head); li.appendChild(det);
        if (locked) li.querySelectorAll('input,select,button:not(.cam-up):not(.cam-down)').forEach(function (n) { if (!n.closest('.cam-showrow')) n.disabled = true; });
        ul.appendChild(li);
      });
    }
    function drawAll() { drawAvailable(); drawSelected(); }

    // ---- build -----------------------------------------------------------------------------------------------
    var fl = el('input', { type: 'search', 'aria-label': 'filter cameras', placeholder: 'Filter cameras', 'data-nodirty': true });
    fl.addEventListener('input', function () { filter = fl.value.trim(); drawAvailable(); });
    dom.avail = el('div', { 'class': 'cam-avail' });
    dom.sel = el('ol', { 'class': 'cam-selected', 'aria-label': 'cameras on the page, in order' });
    dom.none = el('p', { 'class': 'dim', text: 'No camera chosen: tick cameras above (up to ' + MAX + ').' });
    dom.layout = selectOf(LAYOUTS.map(function (l) { return [l, LAYOUT_LABEL[l]]; }), 'auto', 'camera page layout');
    dom.fit = selectOf([['fit', 'fit (whole picture, black bars)'], ['fill', 'fill (centre crop)']], 'fit', 'page fit');
    dom.interval = el('input', { type: 'number', min: 0.5, max: 3600, step: 0.5, 'aria-label': 'seconds between pictures', placeholder: '2' });
    dom.captions = el('input', { type: 'checkbox', 'aria-label': 'captions' }); dom.captions.checked = true;
    dom.sharpen = el('input', { type: 'checkbox', 'aria-label': 'sharpen' });
    [dom.layout, dom.fit, dom.interval, dom.captions, dom.sharpen].forEach(function (n) { n.addEventListener('input', changed); n.addEventListener('change', changed); });
    root.textContent = '';
    root.appendChild(el('h3', { text: 'Cameras' }));
    root.appendChild(el('p', { 'class': 'dim pe-help', text: 'Pictures are fetched only while a display shows them, and are never sent to the browser: the preview draws labelled tiles. Use "Show on display" to check the framing on the real screen.' }));
    root.appendChild(el('fieldset', { 'class': 'pe-group' }, [el('legend', { text: 'Page' }), el('p', { 'class': 'actions' }, [
      field('Layout', dom.layout), field('Fit', dom.fit), field('Interval (s)', dom.interval),
      el('label', {}, [dom.captions, ' captions']), el('label', {}, [dom.sharpen, ' sharpen'])])]));
    root.appendChild(el('fieldset', { 'class': 'pe-group' }, [el('legend', { text: 'Available cameras' }), el('p', {}, [fl]), dom.avail]));
    root.appendChild(el('fieldset', { 'class': 'pe-group' }, [el('legend', { text: 'On this page, in order' }), dom.none, dom.sel]));

    function entryOf(s) {
      var set = s.settings, e = {}, any = false;
      if (set.label) { e.label = set.label; any = true; }
      if (set.interval != null) { e.interval = set.interval; any = true; }
      if (set.fit) { e.fit = set.fit; any = true; }
      if (set.rotate) { e.rotate = set.rotate; any = true; }
      if (set.crop && set.crop.every(function (q) { return q !== null && !isNaN(q); })) { e.crop = set.crop; any = true; }
      if (set.sharpen != null) { e.sharpen = set.sharpen; any = true; }
      if (set.caption != null) { e.caption = set.caption; any = true; }
      if (!any) return key(s);
      var out = { camera: key(s) };
      Object.keys(e).forEach(function (k) { out[k] = e[k]; });
      return out;
    }
    function entryIn(raw) {
      if (typeof raw === 'string') raw = { camera: raw };
      var source = raw.source || '', camera = raw.camera || '';
      if (!source) { var k = camera.indexOf('/'); source = k < 0 ? '' : camera.slice(0, k); camera = k < 0 ? camera : camera.slice(k + 1); }
      var set = {};
      ['label', 'interval', 'fit', 'rotate', 'crop', 'sharpen', 'caption'].forEach(function (k2) { if (raw[k2] !== undefined) set[k2] = raw[k2]; });
      return { source: source, camera: camera, settings: set };
    }

    var api = {
      // gfx: the page's graphics option (scene cameras) or null for a new camera page
      show: function (gfx, isLocked) {
        pageGfx = JSON.parse(JSON.stringify(gfx || {})); locked = !!isLocked; filter = ''; fl.value = '';
        sel = (pageGfx.cameras || []).map(entryIn);
        dom.layout.value = pageGfx.layout || 'auto'; dom.fit.value = pageGfx.fit || 'fit';
        dom.interval.value = pageGfx.interval == null ? '' : pageGfx.interval;
        dom.captions.checked = pageGfx.captions !== false; dom.sharpen.checked = !!pageGfx.sharpen;
        [dom.layout, dom.fit, dom.interval, dom.captions, dom.sharpen, fl].forEach(function (n) { n.disabled = locked && n !== fl; });
        now = Date.now() / 1000; drawAll();
        o.api('GET', 'cameras').then(function (d) { listed = d.cameras || []; now = d.now || now; loaded = true; drawAll(); },
          function (e) { loaded = true; listed = []; dom.avail.textContent = ''; dom.avail.appendChild(el('p', { 'class': 'dim', text: 'Cannot list cameras: ' + e.message })); });
      },
      // the graphics option to save: unknown keys kept, known ones from the form
      collect: function () {
        var g = JSON.parse(JSON.stringify(pageGfx)); g.scene = 'cameras';
        if (!sel.length) throw new Error('choose at least one camera for the camera page');
        g.cameras = sel.map(entryOf);
        g.layout = dom.layout.value;
        function opt(k, v, dflt) { if (v === dflt && !(k in pageGfx)) delete g[k]; else g[k] = v; }
        opt('fit', dom.fit.value, 'fit');
        var iv = dom.interval.value.trim();
        if (iv === '') delete g.interval; else g.interval = Number(iv);
        opt('captions', dom.captions.checked, true);
        opt('sharpen', dom.sharpen.checked, false);
        return g;
      },
    };
    return api;
  }
  window.TTYCamPage = { create: create };
})();
