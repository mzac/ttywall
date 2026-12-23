// The camera page form of the page editor (docs/plugins/camera.md "Camera pages"). It edits the page's `graphics`
// option (scene: cameras) and writes the structure the scene reads; keys it does not know are kept as they are.
// PRIVACY (docs/design/cameras.md): the browser never gets a picture. The list shows names and a status; "Show on
// display" sends the camera command so the framing is checked on the real screen. Untrusted text via textContent only.
(function () {
  'use strict';
  var LAYOUTS = ['auto', '1', '2x2', '3x3', '1+3', 'custom'];
  var LAYOUT_LABEL = { auto: 'auto (by number of cameras)', '1': '1 (one camera)', '2x2': '2 x 2', '3x3': '3 x 3', '1+3': '1 large + 3 small', custom: 'Custom (drag and resize)' };
  var GRID_MAX = 24, GRID_DEFAULT = [12, 8], PL = window.PageLayout;
  var MAX = 9, VIDEO_MAX = 4, PICTURES = 'ttywall.picture';

  function create(o) {
    var el = o.el, visible = o.visible, root = o.root;
    var sel = [], pageGfx = {}, locked = false, listed = [], loaded = false, filter = '', dragFrom = -1, dragCam = null, placing = null;
    var dom = {}, grid = GRID_DEFAULT.slice(), lastLayout = 'auto', csel = -1, cdrag = null, cmeta = {}, hist = [], redoStack = [], HIST_MAX = 50;

    function key(c) { return c.source + '/' + c.camera; }
    function find(c) { return listed.filter(function (x) { return x.source === c.source && x.camera === c.camera; })[0]; }
    function changed() { if (o.onChange) o.onChange(); }

    // ---- undo and redo ---------------------------------------------------------------------------------------
    // A snapshot is the structure of the page (which cameras, in which order, at which places, the grid and layout), not
    // the typed settings: those keep the field's own undo. Cameras that come back keep the settings they have now.
    function snap() {
      return { layout: dom.layout.value, last: lastLayout, grid: grid.slice(),
        cams: sel.map(function (s) { return { s: s, at: s.at ? s.at.slice() : null }; }) };
    }
    function same(a, b) { return JSON.stringify([a.layout, a.grid, a.cams.map(function (c) { return [key(c.s), c.at]; })]) === JSON.stringify([b.layout, b.grid, b.cams.map(function (c) { return [key(c.s), c.at]; })]); }
    // ``s``: the state before the change (taken before a change that may still be refused), else the state now
    function remember(s) {
      if (locked) return;
      s = s || snap(); if (hist.length && same(hist[hist.length - 1], s)) return;
      hist.push(s); if (hist.length > HIST_MAX) hist.shift(); redoStack = []; histButtons();
    }
    function restore(s, what) {
      var cur = {}; sel.forEach(function (c) { cur[key(c)] = c; });
      sel = s.cams.map(function (c) { var e = cur[key(c.s)] || c.s; if (c.at) e.at = c.at.slice(); else delete e.at; return e; });
      grid = s.grid.slice(); dom.layout.value = s.layout; lastLayout = s.last; csel = -1; setGridInputs();
      showCanvasUi(); drawAll(); histButtons(); changed(); o.say(what);
    }
    function undo() { if (locked || !hist.length) return; redoStack.push(snap()); restore(hist.pop(), 'undone'); }
    function redo() { if (locked || !redoStack.length) return; hist.push(snap()); restore(redoStack.pop(), 'redone'); }
    function histButtons() { if (!dom.undo) return; dom.undo.disabled = locked || !hist.length; dom.redo.disabled = locked || !redoStack.length; }
    // Ctrl/Cmd+Z undoes, Ctrl/Cmd+Shift+Z and Ctrl/Cmd+Y redo (not while typing in a field: it has its own undo)
    function histKey(ev) {
      if (!(ev.ctrlKey || ev.metaKey) || ev.altKey || cdrag || /^(TEXTAREA|SELECT)$/.test(ev.target.tagName) ||
          (ev.target.tagName === 'INPUT' && ev.target.type !== 'checkbox' && ev.target.type !== 'button')) return;
      var k = ev.key.toLowerCase();
      if (k === 'z' && !ev.shiftKey) { ev.preventDefault(); ev.stopPropagation(); undo(); }
      else if ((k === 'z' && ev.shiftKey) || k === 'y') { ev.preventDefault(); ev.stopPropagation(); redo(); }
    }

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
      if (placing) stopPlacing();             // the Place button that started it is about to be replaced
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
        var still = sid === PICTURES;
        var g = el('div', { 'class': 'cam-group', role: 'group', 'aria-label': still ? 'uploaded pictures' : 'cameras of source ' + sid }, [el('h4', { text: still ? 'Uploaded pictures (' + PICTURES + ')' : sid })]);
        groups[sid].forEach(function (c) {
          var on = sel.some(function (s) { return key(s) === key(c); });
          var cb = el('input', { type: 'checkbox', 'data-nodirty': true, 'aria-label': 'use camera ' + c.label });
          cb.checked = on; cb.disabled = locked || (!on && sel.length >= MAX);
          cb.addEventListener('change', function () { toggle(c, cb.checked); });
          var st = statusOf(c, now);
          var row = el('label', { 'class': 'cam-row' }, [cb, dot(st[0], st[1]), el('span', { 'class': 'cam-name', text: c.label }),
            el('span', { 'class': 'dim cam-meta', title: 'cameras are fetched only while a display shows them', text: c.kind + ' - ' + (still ? c.state.width + 'x' + c.state.height : st[1]) })]);
          if (isCustom() && !on && !locked && sel.length < MAX) {
            row.draggable = true; row.classList.add('cam-drag'); row.title = 'Drag onto the grid to place ' + c.label;
            row.addEventListener('dragstart', function (ev) { dragCam = c; dimTiles(true); ev.dataTransfer.effectAllowed = 'copy'; try { ev.dataTransfer.setData('text/plain', key(c)); } catch (e) { /* ignore */ } });
            row.addEventListener('dragend', function () { var was = dragCam; dragCam = null; dimTiles(false); hidePh(); if (was) drawCanvas(); });
            row.appendChild(placeButton(c));
          }
          g.appendChild(row);
        });
        box.appendChild(g);
      });
    }
    // ---- uploaded still pictures (#283): upload and delete; the server keeps the pixels only, no picture comes back ----
    function picStatus(t) { dom.picMsg.textContent = t; }
    function loadCameras() {
      return o.api('GET', 'cameras').then(function (d) { listed = d.cameras || []; now = d.now || now; loaded = true; drawAll(); drawPictures(); },
        function (e) { loaded = true; listed = []; dom.avail.textContent = ''; dom.avail.appendChild(el('p', { 'class': 'dim', text: 'Cannot list cameras: ' + e.message })); });
    }
    function drawPictures() {
      var ul = dom.picList; ul.textContent = '';
      listed.filter(function (c) { return c.source === PICTURES; }).forEach(function (c) {
        var rm = el('button', { type: 'button', 'aria-label': 'delete picture ' + c.label, text: 'Delete' });
        rm.disabled = locked;
        rm.addEventListener('click', function () {
          o.confirm('Delete picture', 'Delete the picture "' + c.label + '"? Camera pages that show it show "no picture" instead.', function () {
            return o.api('DELETE', 'pictures/' + encodeURIComponent(c.camera)).then(function () {
              var left = sel.filter(function (s) { return key(s) !== key(c); });
              if (left.length !== sel.length) { sel = left; csel = -1; changed(); }     // else the page did not change
              picStatus('deleted ' + c.label); return loadCameras();
            }, function (e) { picStatus('could not delete it: ' + e.message); });
          });
        });
        ul.appendChild(el('li', {}, [el('span', { 'class': 'cam-name', text: c.label }), ' ', el('span', { 'class': 'dim', text: c.state.width + 'x' + c.state.height }), ' ', rm]));
      });
    }
    function uploadPicture() {
      var f = dom.picFile.files[0], name = dom.picName.value.trim();
      if (!f) { picStatus('choose a JPEG or PNG file first'); return; }
      if (f.size > 8 * 1024 * 1024) { picStatus('the picture is larger than 8 MiB'); return; }
      if (!name) name = f.name.replace(/\.[^.]*$/, '').replace(/[^A-Za-z0-9 ._-]+/g, '-').replace(/^[^A-Za-z0-9]+/, '').slice(0, 40).trim() || 'picture';
      var fd = new FormData(); fd.append('name', name); fd.append('file', f, f.name);
      dom.picGo.disabled = true; picStatus('uploading ' + name);
      o.upload('pictures', fd).then(function () { dom.picFile.value = ''; dom.picName.value = ''; picStatus('uploaded ' + name + ': tick it under Available cameras'); return loadCameras(); },
        function (e) { picStatus('could not upload it: ' + e.message); }).then(function () { dom.picGo.disabled = locked; });
    }

    // ---- dropping a new camera on a chosen place (#252) -----------------------------------------------------
    // The new box is as big as a third of the grid (smaller when it does not fit), its top left on the chosen cell; the
    // other boxes make room by the page editor's rules (PageLayout.solve). A box that leaves no room shrinks until it fits.
    function dropPlan(x, y) {
      var w = Math.max(1, Math.min(grid[0], Math.floor(grid[0] / 3))), h = Math.max(1, Math.min(grid[1], Math.floor(grid[1] / 3)));
      var base = allAt(), n = base.length;
      for (;;) {
        var a = [Math.max(0, Math.min(grid[0] - w, x)), Math.max(0, Math.min(grid[1] - h, y)), w, h];
        var ats = base.concat([[0, 0, 0, 0]]), mins = minsAll().concat([[1, 1]]);
        // first by pushing the others aside, then by letting them give up the cells they share with the new box (a box
        // below or right of the new one shrinks from the side the new box is on)
        var hz = a[0] * 2 + a[2] > grid[0] ? 'w' : 'e', vt = a[1] * 2 + a[3] > grid[1] ? 'n' : 's', got = null;
        for (var k = 0, edges = ['', vt, hz, hz + vt]; k < edges.length && !got; k++)
          got = PL.solve(ats, mins, n, a, grid[0], grid[1], { edge: edges[k], gravity: false, shrinkOk: true });
        if (got) return { ats: got, at: got[n] };
        if (w === 1 && h === 1) break;
        if (w >= h && w > 1) w--; else if (h > 1) h--; else w--;
      }
      // no way to push or shrink the others: the box under the cell gives up the half the cell is in
      var hit = -1; base.forEach(function (b, k) { if (b[2] > 0 && x >= b[0] && x < b[0] + b[2] && y >= b[1] && y < b[1] + b[3]) hit = k; });
      if (hit < 0) return null;
      for (var tries = 0; tries < 2; tries++) {
        var ats2 = base.map(function (b) { return b.slice(); });
        if (splitLargest(ats2, hit, tries === 1) < 0) return null;
        var nb = ats2[n]; if (x >= nb[0] && x < nb[0] + nb[2] && y >= nb[1] && y < nb[1] + nb[3]) return { ats: ats2, at: nb };
      }
      return null;
    }
    function cellAt(ev) {
      var rc = dom.ov.getBoundingClientRect();
      return [Math.max(0, Math.min(grid[0] - 1, Math.floor((ev.clientX - rc.left) / rc.width * grid[0]))), Math.max(0, Math.min(grid[1] - 1, Math.floor((ev.clientY - rc.top) / rc.height * grid[1])))];
    }
    function showPh(plan, x, y) {
      var ph = phEl(); ph.hidden = false; ph.classList.toggle('blocked', !plan);
      placeAt(ph, plan ? plan.at : [x, y, 1, 1]);   // no room: the red outline marks the cell itself
    }
    // while a camera is dragged in from the list the preview's tiles are dimmed (as during a box drag): they only catch up after the drop
    function dimTiles(on) { if (dom.stage) dom.stage.classList.toggle('dragging', on || !!cdrag || !!placing); }
    function hidePh() { var ph = dom.stage.querySelector('.pe-ph'); if (ph && !cdrag) ph.hidden = true; }
    function dropCamera(c, x, y) {
      if (locked || !isCustom() || sel.length >= MAX || sel.some(function (s) { return key(s) === key(c); })) return false;
      var plan = dropPlan(x, y);
      if (!plan) { o.say('no room for ' + c.label + ' there: make the grid larger, or make a camera smaller or remove one'); return false; }
      remember();
      plan.ats.forEach(function (a, k) { if (k < sel.length) sel[k].at = a.slice(); });
      sel.push({ source: c.source, camera: c.camera, settings: {}, at: plan.at.slice() });
      var added = sel[sel.length - 1]; drawAll(); csel = sel.indexOf(added); drawCanvas(); changed();
      o.say(c.label + ' placed: ' + atText(plan.at));
      return true;
    }
    // kept = the camera is about to be dropped: the boxes stay where the plan put them (the drop redraws them)
    function stopPlacing(kept) { placing = null; hidePh(); dimTiles(false); if (!kept) drawCanvas(); }
    // drop the camera being placed; when the drop is refused (no room there) the boxes go back to their places
    function placeDrop(c, x, y) { stopPlacing(true); if (!dropCamera(c, x, y)) drawCanvas(); }
    // keyboard (and touch) alternative: "Place" starts a ghost box on the grid, arrow keys move it, Enter drops it
    function placeButton(c) {
      var b = el('button', { type: 'button', 'class': 'cam-place', 'aria-label': 'place ' + c.label + ' on the grid', title: 'Place on the grid: arrow keys choose the cell, Enter drops it, Escape cancels', text: 'Place' });
      function look() {
        var plan = dropPlan(placing.x, placing.y); showPh(plan, placing.x, placing.y);
        followPlan(plan); dimTiles(true);        // the boxes make room live, as during a drag (#448)
        o.say('place ' + c.label + ' at column ' + (placing.x + 1) + ', row ' + (placing.y + 1) + (plan ? '' : ': no room'));
      }
      b.addEventListener('click', function (ev) {
        ev.preventDefault();
        if (placing && placing.c === c) {
          placeDrop(c, placing.x, placing.y);
        } else { placing = { c: c, x: 0, y: 0 }; look(); o.say('arrow keys choose the cell and Enter drops ' + c.label + ', or click or tap a cell of the grid'); }
      });
      b.addEventListener('keydown', function (ev) {
        if (!placing || placing.c !== c) return;
        if (ev.key === 'Escape') { ev.stopPropagation(); stopPlacing(); o.say('placing cancelled'); return; }
        var dir = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[ev.key];
        if (!dir) return;
        ev.preventDefault(); ev.stopPropagation();
        placing.x = Math.max(0, Math.min(grid[0] - 1, placing.x + dir[0])); placing.y = Math.max(0, Math.min(grid[1] - 1, placing.y + dir[1])); look();
      });
      b.addEventListener('blur', function () { if (placing && placing.c === c) setTimeout(function () { if (placing && placing.c === c && document.activeElement !== b) stopPlacing(); }, 0); });
      return b;
    }

    function toggle(c, on) {
      if (locked) return;
      var before = snap();
      if (on) {
        if (sel.length >= MAX) { drawAll(); return; }   // at most MAX cameras (the other tick boxes are disabled)
        {
          var ne = { source: c.source, camera: c.camera, settings: {} };
          if (isCustom()) {
            var ats = allAt(), first = dom.half.value === 'first', pick = dom.where.value === 'selected' && csel >= 0 ? csel : -1;
            var spot = pick < 0 ? freeSpot(ats) : null, split = spot ? -1 : splitLargest(ats, pick, first);
            if (split >= 0) { sel[split].at = ats[split]; spot = ats[sel.length]; }
            if (!spot) { drawAll(); o.say('no free place for ' + c.label + ' in the ' + grid[0] + 'x' + grid[1] + ' grid: make the grid larger, or make a camera smaller or remove one'); return; }
            ne.at = spot;
            if (split >= 0) o.say(c.label + ' takes half of the place of ' + cname(split));
          }
          sel.push(ne);
        }
      }
      else sel = sel.filter(function (s) { return key(s) !== key(c); });
      remember(before); drawAll(); changed();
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
      remember(); var t = sel[i]; sel[i] = sel[j]; sel[j] = t; drawSelected(); changed();
      var b = dom.sel.querySelectorAll('li')[j]; if (b) { var k = b.querySelector(d < 0 ? '.cam-up' : '.cam-down'); if (k && !k.disabled) k.focus(); else b.querySelector('summary').focus(); }
      o.say('moved ' + label(sel[j]) + ' to position ' + (j + 1));
    }
    function label(s) { var c = find(s); return s.settings.label || (c && c.label) || s.camera; }
    function drawSelected() {
      var ul = dom.sel, open = {};
      // a redraw (layout change, a box moved) keeps the settings that were open open
      [].forEach.call(ul.querySelectorAll('li.cam-sel'), function (li) { var d = li.querySelector('details'); if (d && d.open) open[li.dataset.k] = true; });
      ul.textContent = '';
      dom.none.hidden = sel.length > 0;
      sel.forEach(function (s, i) {
        var c = find(s), st = c ? statusOf(c, now) : ['unknown', 'not listed by its source right now'];
        var set = s.settings;
        var li = el('li', { 'class': 'cam-sel', 'data-i': i, 'data-k': key(s) });
        var handle = el('span', { 'class': 'cam-handle', title: 'drag to reorder', 'aria-hidden': 'true', text: '\u2261' });
        handle.addEventListener('pointerdown', function () { if (!locked && !isCustom()) li.draggable = true; });
        handle.hidden = isCustom();
        li.addEventListener('dragstart', function (ev) { dragFrom = i; ev.dataTransfer.effectAllowed = 'move'; try { ev.dataTransfer.setData('text/plain', String(i)); } catch (e) { /* ignore */ } li.classList.add('drag'); });
        li.addEventListener('dragend', function () { li.draggable = false; li.classList.remove('drag'); });
        li.addEventListener('dragover', function (ev) { if (dragFrom >= 0) { ev.preventDefault(); ev.dataTransfer.dropEffect = 'move'; } });
        li.addEventListener('drop', function (ev) {
          ev.preventDefault(); if (dragFrom < 0 || dragFrom === i || locked) return;
          remember(); var m = sel.splice(dragFrom, 1)[0]; sel.splice(i, 0, m); dragFrom = -1; drawSelected(); changed();
        });
        var up = el('button', { type: 'button', 'class': 'cam-up', 'aria-label': 'move ' + label(s) + ' up', text: '\u2191' });
        var down = el('button', { type: 'button', 'class': 'cam-down', 'aria-label': 'move ' + label(s) + ' down', text: '\u2193' });
        up.disabled = locked || i === 0; down.disabled = locked || i === sel.length - 1;
        up.hidden = down.hidden = isCustom();   // custom: the order is the places' (row by row), as on the display
        up.addEventListener('click', function () { move(i, -1); }); down.addEventListener('click', function () { move(i, 1); });
        var rm = el('button', { type: 'button', 'aria-label': 'remove ' + label(s), text: 'Remove' }); rm.disabled = locked;
        rm.addEventListener('click', function () { remember(); sel.splice(i, 1); csel = -1; drawAll(); changed(); o.say('removed ' + label(s)); });
        var head = el('div', { 'class': 'cam-head' }, [handle, el('span', { 'class': 'cam-pos', text: String(i + 1) }), dot(st[0], st[1]),
          el('span', { 'class': 'cam-name', text: label(s) }), el('span', { 'class': 'dim cam-meta', text: key(s) + (c ? '' : ' (not listed)') }), el('span', { 'class': 'cam-btns' }, [up, down, rm])]);
        // settings of this camera (core/camentry.py): empty = the page's value
        var lab = el('input', { type: 'text', maxlength: 60, 'aria-label': 'label of ' + label(s), 'data-nodirty': true, placeholder: c ? c.label : '' }); lab.value = set.label || '';
        lab.addEventListener('input', function () { set.label = lab.value; changed(); });
        var iv = el('input', { type: 'number', min: pageGfx.video ? 0.1 : 0.5, max: 60, step: pageGfx.video ? 0.1 : 0.5, 'aria-label': 'interval of ' + label(s), placeholder: 'page' }); iv.value = set.interval == null ? '' : set.interval;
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
        det.open = !!open[key(s)];
        li.appendChild(head); li.appendChild(det);
        if (locked) li.querySelectorAll('input,select,button:not(.cam-up):not(.cam-down)').forEach(function (n) { if (!n.closest('.cam-showrow')) n.disabled = true; });
        ul.appendChild(li);
      });
    }
    function drawAll() { readingOrder(); drawAvailable(); drawSelected(); drawCanvas(); }
    // layout custom: the cameras in the order the display numbers and picks them (row, then column of the place;
    // core/camentry.py reading_order), so the list, the preview's numbers and the saved YAML agree
    function readingOrder() {
      if (!isCustom() || cdrag) return;
      var cur = csel >= 0 ? sel[csel] : null;
      sel = sel.map(function (s, k) { return [s, k]; }).sort(function (p, q) {
        var a = p[0].at || [0, 0], b = q[0].at || [0, 0];
        return (a[1] - b[1]) || (a[0] - b[0]) || (p[1] - q[1]);
      }).map(function (p) { return p[0]; });
      csel = cur ? sel.indexOf(cur) : -1;
    }
    function setLegend() { dom.legend.textContent = isCustom() ? 'On this page (numbered row by row, as the display picks them)' : 'On this page, in order'; }


    // ---- layout custom: the grid canvas -----------------------------------------------------------------------
    // The same rules as the page editor's boxes (pagelayout.js: drag to move, edges and corners to resize, the boxes in
    // the way make room); boxes show the camera's label and status, never a picture (docs/design/cameras.md).
    function isCustom() { return dom.layout.value === 'custom'; }
    function allAt() { return sel.map(function (s) { return s.at ? s.at.slice() : [0, 0, 0, 0]; }); }
    function minsAll() { return sel.map(function () { return [1, 1]; }); }
    function free(ats, a, skip) {
      if (!PL.inGrid(a, grid[0], grid[1])) return false;
      return !ats.some(function (b, k) { return k !== skip && b[2] > 0 && PL.overlaps(a, b); });
    }
    // the first free place for a new camera: as big as a third of the grid, smaller when there is no room
    function freeSpot(ats) {
      for (var w = Math.max(1, Math.floor(grid[0] / 3)), h = Math.max(1, Math.floor(grid[1] / 3)); ; ) {
        for (var y = 0; y + h <= grid[1]; y++) for (var x = 0; x + w <= grid[0]; x++) if (free(ats, [x, y, w, h])) return [x, y, w, h];
        if (w === 1 && h === 1) return null;
        if (w >= h && w > 1) w--; else if (h > 1) h--; else w--;
      }
    }
    // no free place: the largest box gives up half of itself (along its longer side on the screen); the new place is
    // pushed to ``ats``. -1 when every box is a single cell.
    function splitLargest(ats, pick, first) {
      var best = -1;
      if (pick >= 0 && pick < ats.length && (ats[pick][2] > 1 || ats[pick][3] > 1)) best = pick;
      else ats.forEach(function (a, k) { if ((a[2] > 1 || a[3] > 1) && (best < 0 || a[2] * a[3] > ats[best][2] * ats[best][3])) best = k; });
      if (best < 0) return -1;
      var a = ats[best], wide = a[3] < 2 || (a[2] > 1 && a[2] * 16 / grid[0] >= a[3] * 9 / grid[1]), b;
      if (wide) { var w1 = Math.ceil(a[2] / 2); b = [a[0] + w1, a[1], a[2] - w1, a[3]]; ats[best] = [a[0], a[1], w1, a[3]]; }
      else { var h1 = Math.ceil(a[3] / 2); b = [a[0], a[1] + h1, a[2], a[3] - h1]; ats[best] = [a[0], a[1], a[2], h1]; }
      if (first) { var t = ats[best]; ats[best] = b; b = t; }   // the new camera takes the left or upper half
      ats.push(b);
      return best;
    }
    // the preset's tiles in cells (what the display draws for it), so that choosing custom moves nothing
    function presetCells(layout, n) {
      var cols, rows, slots;
      function even(c, r) { var gr = r === 3 ? 9 : 8, out = []; for (var i = 0; i < c * r; i++) out.push([(i % c) * (12 / c), Math.floor(i / c) * (gr / r), 12 / c, gr / r]); return { grid: [12, gr], at: out }; }
      if (layout === '1+3') {
        slots = [[0, 0, 8, 9], [8, 0, 4, 3], [8, 3, 4, 3], [8, 6, 4, 3]];
        return n <= 4 ? { grid: [12, 9], at: slots.slice(0, n) } : null;
      }
      if (layout === '1') return n <= 1 ? { grid: [12, 8], at: [[0, 0, 12, 8]] } : null;
      if (layout === '2x2') return n <= 4 ? even(2, 2) : null;
      if (layout === '3x3') return even(3, 3);
      return null;
    }
    function autoCells(n) {
      var c = n <= 1 ? 1 : n === 2 ? 2 : n <= 4 ? 2 : n <= 6 ? 3 : 3, r = n <= 1 ? 1 : n === 2 ? 1 : n <= 4 ? 2 : n <= 6 ? 2 : 3;
      var gr = r === 3 ? 9 : 8, out = [];
      for (var i = 0; i < c * r; i++) out.push([(i % c) * (12 / c), Math.floor(i / c) * (gr / r), 12 / c, gr / r]);
      return { grid: [12, gr], at: out };
    }
    function convertFrom(layout) {
      var n = sel.length, cells = layout === 'auto' ? autoCells(n) : presetCells(layout, n), note = '';
      if (!cells) { cells = autoCells(n); note = ' (the ' + layout + ' layout shows only some of the cameras: all are laid out automatically)'; }
      grid = cells.grid.slice();
      sel.forEach(function (s, k) { s.at = cells.at[k].slice(); });
      return note;
    }
    // a saved custom page: keep the places that are valid, give the others (hand-edited YAML) the first free spot
    function placeAll() {
      var placed = [];
      sel.forEach(function (s) {
        if (s.at && free(placed, s.at, -1)) { placed.push(s.at); return; }
        var spot = freeSpot(placed);
        if (spot) { placed.push(spot); return; }
        if (splitLargest(placed) < 0) placed.push([0, 0, 1, 1]);   // a full grid of single cells: the save says what is wrong
      });
      sel.forEach(function (s, k) { s.at = placed[k]; });
    }
    function setGridInputs() { dom.gc.value = grid[0]; dom.gr.value = grid[1]; }
    function layoutChanged() {
      var now2 = dom.layout.value, note = '';
      if (now2 !== lastLayout) { var b = snap(); b.layout = lastLayout; remember(b); }
      if (now2 === 'custom' && lastLayout !== 'custom') { note = convertFrom(lastLayout); setGridInputs(); csel = -1; }
      lastLayout = now2; showCanvasUi(); drawAll();
      if (note) o.say('cameras placed as the ' + dom.layout.options[dom.layout.selectedIndex].text + ' layout shows them; now drag and resize them' + note);
      drawCanvas();
    }
    function showCanvasUi() {
      var on = isCustom();
      dom.custom.hidden = !on; dom.ov.hidden = !on; setLegend();
    }
    function gridChanged() {
      var c = Math.round(Number(dom.gc.value)), r = Math.round(Number(dom.gr.value));
      if (!(c >= 1 && r >= 1)) { setGridInputs(); return; }
      c = Math.min(GRID_MAX, c); r = Math.min(GRID_MAX, r); dom.gc.value = c; dom.gr.value = r;
      if (c === grid[0] && r === grid[1]) return;
      var old = grid, before = snap(); grid = [c, r];
      var ats = scaled(allAt(), old, grid), mins = minsAll();
      for (var i = 0; i < ats.length; i++) {      // boxes outside the new grid are brought in (and push others aside)
        if (PL.inGrid(ats[i], c, r)) continue;
        var a = [Math.max(0, Math.min(ats[i][0], c - 1)), Math.max(0, Math.min(ats[i][1], r - 1)), 1, 1];
        a[2] = Math.max(1, Math.min(ats[i][2], c - a[0])); a[3] = Math.max(1, Math.min(ats[i][3], r - a[1]));
        a[0] = Math.max(0, Math.min(a[0], c - a[2])); a[1] = Math.max(0, Math.min(a[1], r - a[3]));
        var got = PL.solve(ats, mins, i, a, c, r, { gravity: false, shrinkOk: true });
        if (!got) { grid = old; setGridInputs(); o.say('the cameras do not fit a ' + c + 'x' + r + ' grid: make some smaller or remove one first'); return; }
        ats = got;
      }
      ats.forEach(function (a, k) { sel[k].at = a; });
      remember(before); drawAll(); changed(); o.say('grid is now ' + c + ' columns by ' + r + ' rows');
    }
    // the boxes keep their share of the screen in the new grid (edges scaled and rounded, so boxes that touched still
    // touch); where rounding would make two overlap or a box empty, the box keeps its cells (and is brought in below)
    function scaled(ats, from, to) {
      function e(v, a, b) { return Math.round(v * b / a); }
      var out = ats.map(function (a) {
        var x0 = e(a[0], from[0], to[0]), x1 = e(a[0] + a[2], from[0], to[0]), y0 = e(a[1], from[1], to[1]), y1 = e(a[1] + a[3], from[1], to[1]);
        return [x0, y0, x1 - x0, y1 - y0];
      });
      var ok = out.every(function (a, k) { return a[2] >= 1 && a[3] >= 1 && out.every(function (b, j) { return j <= k || !PL.overlaps(a, b); }); });
      return ok ? out : ats;
    }
    function cname(i) { return label(sel[i]); }
    function atText(a) { return 'column ' + (a[0] + 1) + ', row ' + (a[1] + 1) + ', ' + a[2] + ' by ' + a[3] + ' cells'; }
    function placeAt(div, a) {
      div.style.left = (100 * a[0] / grid[0]) + '%'; div.style.width = (100 * a[2] / grid[0]) + '%';
      div.style.top = (100 * a[1] / grid[1]) + '%'; div.style.height = (100 * a[3] / grid[1]) + '%';
    }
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
    function drawCanvas() {
      var ov = dom.ov; if (!ov) return;
      if (!isCustom()) { ov.textContent = ''; return; }
      dom.ov.style.setProperty('--gc', grid[0]); dom.ov.style.setProperty('--gr', grid[1]);
      while (ov.children.length > sel.length) ov.removeChild(ov.lastChild);
      while (ov.children.length < sel.length) ov.appendChild(makeBox());
      if (csel >= sel.length) csel = -1;
      sel.forEach(function (s, i) {
        var d = ov.children[i], c = find(s), st = c ? statusOf(c, now) : ['unknown', 'not listed by its source right now'], lifted = cdrag && cdrag.i === i;
        if (!lifted) {
          if (d.dataset.k !== key(s)) {     // the box now shows another camera (the order changed): no slide from the old place
            d.dataset.k = key(s); d.style.transition = 'none'; placeAt(d, s.at || [0, 0, 1, 1]); void d.offsetWidth; d.style.transition = '';
          } else placeAt(d, s.at || [0, 0, 1, 1]);
        }
        d.className = 'pe-b cam-b' + (i === csel ? ' sel' : '') + (lifted ? ' lift' : '') + (locked ? ' locked' : '');
        d.setAttribute('aria-label', 'camera ' + cname(i) + ', ' + atText(s.at || [0, 0, 1, 1]) + (i === csel ? ', selected' : '') + (locked ? '' : '. Arrow keys move it, Shift and arrow keys resize it'));
        d.setAttribute('aria-pressed', i === csel ? 'true' : 'false');
        var sp = d.firstChild; sp.textContent = '';
        sp.appendChild(dot(st[0], st[1])); sp.appendChild(document.createTextNode(' ' + visible(cname(i))));
        setHandles(d, i === csel && !locked);
      });
    }
    function selectBox(i, focus) { csel = i; drawCanvas(); if (focus && dom.ov.children[i]) dom.ov.children[i].focus({ preventScroll: true }); }
    function makeBox() {
      var d = el('div', { 'class': 'pe-b cam-b', role: 'button', tabindex: '0' }, [el('span')]);
      var idx = function () { return Array.prototype.indexOf.call(dom.ov.children, d); };
      d.addEventListener('pointerdown', function (ev) { onDown(ev, d, idx()); });
      d.addEventListener('pointermove', function (ev) { onMove(ev, d, idx()); });
      d.addEventListener('pointerup', function (ev) { if (cdrag && cdrag.id === ev.pointerId) endDrag(true); });
      d.addEventListener('pointercancel', function (ev) { if (cdrag && cdrag.id === ev.pointerId) endDrag(false); });
      d.addEventListener('lostpointercapture', function (ev) { if (cdrag && cdrag.id === ev.pointerId) endDrag(false); });
      d.addEventListener('focus', function () { var i = idx(); if (i !== csel && !cdrag) { csel = i; drawCanvas(); } });
      d.addEventListener('keydown', function (ev) { onKey(ev, idx()); });
      return d;
    }
    function zoneOf(ev, rc) {
      var t = Math.min(8, rc.width / 3, rc.height / 3), z = '';
      if (ev.clientY - rc.top < t) z += 'n'; else if (rc.bottom - ev.clientY < t) z += 's';
      if (ev.clientX - rc.left < t) z += 'w'; else if (rc.right - ev.clientX < t) z += 'e';
      return z || 'move';
    }
    var CURSORS = { n: 'ns-resize', s: 'ns-resize', e: 'ew-resize', w: 'ew-resize', ne: 'nesw-resize', sw: 'nesw-resize', nw: 'nwse-resize', se: 'nwse-resize', move: 'move' };
    function candOf(z, st, dx, dy) {
      var a = st.slice();
      if (z === 'move') { a[0] += dx; a[1] += dy; return a; }
      if (z.indexOf('e') >= 0) a[2] += dx;
      if (z.indexOf('w') >= 0) { a[0] += dx; a[2] -= dx; }
      if (z.indexOf('s') >= 0) a[3] += dy;
      if (z.indexOf('n') >= 0) { a[1] += dy; a[3] -= dy; }
      return a;
    }
    function clampD(z, st, dx, dy) {
      var lo = [-1e9, -1e9], hi = [1e9, 1e9];
      if (z === 'move') { lo = [-st[0], -st[1]]; hi = [grid[0] - st[2] - st[0], grid[1] - st[3] - st[1]]; }
      else {
        if (z.indexOf('e') >= 0) { lo[0] = 1 - st[2]; hi[0] = grid[0] - st[0] - st[2]; }
        if (z.indexOf('w') >= 0) { lo[0] = -st[0]; hi[0] = st[2] - 1; }
        if (z.indexOf('s') >= 0) { lo[1] = 1 - st[3]; hi[1] = grid[1] - st[1] - st[3]; }
        if (z.indexOf('n') >= 0) { lo[1] = -st[1]; hi[1] = st[3] - 1; }
      }
      return [Math.max(lo[0], Math.min(hi[0], dx)), Math.max(lo[1], Math.min(hi[1], dy))];
    }
    function tryD(P, t) {
      var k = t.join(','); if (k in P.cache) return P.cache[k];
      var a = candOf(P.zone, P.start, t[0], t[1]);
      var got = a.join(',') === P.start.join(',') ? P.base.map(function (x) { return x.slice(); })
        : PL.solve(P.base, minsAll(), P.i, a, grid[0], grid[1], { edge: P.zone === 'move' ? '' : P.zone, gravity: false });
      return (P.cache[k] = got ? { res: got, cand: a } : null);
    }
    // the layout nearest to the pointer that the rules allow (the start itself always works)
    function nearest(P, dx, dy, cp) {
      var want = clampD(P.zone, P.start, dx, dy), k = want.join(','), got = tryD(P, want);
      if (got) { got.blocked = false; return got; }
      if (k in P.near) got = P.near[k];
      else {
        var list = [], sx = want[0] < 0 ? -1 : 1, sy = want[1] < 0 ? -1 : 1, x, y;
        for (x = 0; x <= Math.abs(want[0]); x++) for (y = 0; y <= Math.abs(want[1]); y++) {
          var ex = (Math.abs(want[0]) - x) * cp.w, ey = (Math.abs(want[1]) - y) * cp.h;
          list.push([ex * ex + ey * ey, x * sx, y * sy]);
        }
        list.sort(function (p, q) { return p[0] - q[0]; });
        for (x = 1; x < list.length && !got; x++) got = tryD(P, [list[x][1], list[x][2]]);
        P.near[k] = got;
      }
      if (got) got.blocked = true;
      return got;
    }
    function phEl() {
      var ph = dom.stage.querySelector('.pe-ph');
      if (!ph) { ph = el('div', { 'class': 'pe-ph', 'aria-hidden': 'true' }); dom.stage.insertBefore(ph, dom.ov); }
      return ph;
    }
    function onDown(ev, d, i) {
      if (ev.button > 0 || i < 0 || cdrag) return;
      var wasSel = i === csel, touch = ev.pointerType === 'touch';
      selectBox(i, false); d = dom.ov.children[i];
      if (locked) return;
      if (touch && !wasSel) return;           // the first touch only selects (a swipe on an unselected box scrolls the page)
      var z = ev.target.dataset && ev.target.dataset.z ? ev.target.dataset.z : (touch ? 'move' : zoneOf(ev, d.getBoundingClientRect()));
      var ov = dom.ov;
      cdrag = { i: i, id: ev.pointerId, zone: z, x: ev.clientX, y: ev.clientY, start: sel[i].at.slice(), base: allAt(), cache: {}, near: {}, d: d, res: null,
        px: { l: d.offsetLeft, t: d.offsetTop, w: d.offsetWidth, h: d.offsetHeight, W: ov.clientWidth, H: ov.clientHeight } };
      try { d.setPointerCapture(ev.pointerId); } catch (e) { /* synthetic events */ }
      dom.stage.classList.add('dragging'); d.className += ' lift';
      var ph = phEl(); ph.style.transition = 'none'; ph.hidden = false; ph.classList.remove('blocked'); placeAt(ph, sel[i].at); void ph.offsetWidth; ph.style.transition = '';
      d.focus({ preventScroll: true }); ev.preventDefault();
    }
    function liftTo(P, dxp, dyp) {
      var q = P.px, z = P.zone, l = q.l, t = q.t, r = q.l + q.w, b = q.t + q.h, m = 10;
      if (z === 'move') { l = Math.max(0, Math.min(q.W - q.w, q.l + dxp)); t = Math.max(0, Math.min(q.H - q.h, q.t + dyp)); r = l + q.w; b = t + q.h; }
      else {
        if (z.indexOf('e') >= 0) r = Math.max(l + m, Math.min(q.W, r + dxp));
        if (z.indexOf('w') >= 0) l = Math.max(0, Math.min(r - m, l + dxp));
        if (z.indexOf('s') >= 0) b = Math.max(t + m, Math.min(q.H, b + dyp));
        if (z.indexOf('n') >= 0) t = Math.max(0, Math.min(b - m, t + dyp));
      }
      var s = P.d.style; s.left = l + 'px'; s.top = t + 'px'; s.width = (r - l) + 'px'; s.height = (b - t) + 'px';
    }
    function onMove(ev, d, i) {
      if (!cdrag || cdrag.i !== i) { if (!locked && !ev.buttons && !cdrag) d.style.cursor = CURSORS[zoneOf(ev, d.getBoundingClientRect())]; return; }
      var P = cdrag; if (ev.pointerId !== P.id) return;
      if (ev.pointerType === 'mouse' && ev.buttons === 0) return endDrag(true);
      var rc = dom.stage.getBoundingClientRect(), cp = { w: rc.width / grid[0], h: rc.height / grid[1] }, dxp = ev.clientX - P.x, dyp = ev.clientY - P.y;
      liftTo(P, dxp, dyp);
      var got = nearest(P, Math.round(dxp / cp.w), Math.round(dyp / cp.h), cp);
      if (!got) return;
      P.res = got.res; followTiles(P);
      var ph = phEl(); placeAt(ph, got.res[P.i]); ph.classList.toggle('blocked', !!got.blocked);
    }
    // the other boxes are the tiles: they follow the drag live (the server's tiles below are covered), the server preview only catches up after the drop
    function followTiles(P) {
      sel.forEach(function (s, k) { var d = dom.ov.children[k]; if (k !== P.i && d && P.res[k]) placeAt(d, P.res[k]); });
    }
    // a camera dragged in from the list: the boxes already on the grid take the places the drop would give them
    // (no room: they stay where they are; drawCanvas puts them back when the drag leaves the grid or ends)
    function followPlan(plan) {
      sel.forEach(function (s, k) { var d = dom.ov.children[k]; if (d) placeAt(d, plan && plan.ats[k] ? plan.ats[k] : (s.at || [0, 0, 1, 1])); });
    }
    function endDrag(commit) {
      var P = cdrag; if (!P) return; cdrag = null;
      dom.stage.classList.remove('dragging');
      var ph = dom.stage.querySelector('.pe-ph'); if (ph) ph.hidden = true;
      try { P.d.releasePointerCapture(P.id); } catch (e) { /* not captured */ }
      var d = P.d; d.style.cssText = '';
      if (commit && P.res && P.res.join('|') !== P.base.join('|')) { apply(P.res, P.i); }
      else drawCanvas();
    }
    function apply(ats, i) {
      remember();
      ats.forEach(function (a, k) { sel[k].at = a.slice(); });
      var moved = sel[i]; csel = i; drawAll(); i = sel.indexOf(moved);
      changed(); o.say(cname(i) + ': ' + atText(sel[i].at));
      var d = dom.ov.children[i]; if (d && document.activeElement !== d) d.focus({ preventScroll: true });
    }
    function onKey(ev, i) {
      if (i < 0 || locked) return;
      if (ev.key === 'Escape') { if (cdrag) { endDrag(false); } else if (csel >= 0) { csel = -1; drawCanvas(); } ev.stopPropagation(); return; }
      var dir = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[ev.key];
      if (!dir || cdrag) return;
      ev.preventDefault(); ev.stopPropagation();
      var cur = sel[i].at, a = cur.slice(), edge = '';
      if (ev.shiftKey) { a[2] += dir[0]; a[3] += dir[1]; edge = dir[0] ? 'e' : 's'; }
      else { a[0] += dir[0]; a[1] += dir[1]; }
      if (!PL.inGrid(a, grid[0], grid[1])) { o.say(cname(i) + ' is at the edge of the grid'); return; }
      var got = PL.solve(allAt(), minsAll(), i, a, grid[0], grid[1], { edge: edge, gravity: false });
      if (!got) { o.say(cname(i) + ' cannot go there: the other cameras are in the way'); return; }
      apply(got, i);
    }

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
    dom.thumb = el('input', { type: 'checkbox', 'aria-label': 'thumbnails on text displays' });
    dom.picFile = el('input', { type: 'file', accept: 'image/jpeg,image/png', 'aria-label': 'picture file', 'data-nodirty': true });
    dom.picName = el('input', { type: 'text', maxlength: 40, 'aria-label': 'picture name', placeholder: 'from the file name', 'data-nodirty': true });
    dom.picGo = el('button', { type: 'button', text: 'Upload picture' }); dom.picGo.addEventListener('click', uploadPicture);
    dom.picList = el('ul', { 'class': 'cam-pictures', 'aria-label': 'uploaded pictures' });
    dom.picMsg = el('p', { 'class': 'dim', role: 'status' });
    dom.video = el('input', { type: 'checkbox', 'aria-label': 'smooth video' });
    dom.video.addEventListener('change', function () { pageGfx.video = dom.video.checked; setIntervalLimits(); drawSelected(); });  // the cameras' own interval fields follow
    function setIntervalLimits() { var v = dom.video.checked; dom.interval.min = v ? '0.1' : '0.5'; dom.interval.step = v ? '0.1' : '0.5'; }
    [dom.fit, dom.interval, dom.captions, dom.sharpen, dom.video, dom.thumb].forEach(function (n) { n.addEventListener('input', changed); n.addEventListener('change', changed); });
    dom.layout.addEventListener('change', function () { layoutChanged(); changed(); });
    dom.gc = el('input', { type: 'number', min: 1, max: GRID_MAX, step: 1, 'aria-label': 'camera grid columns', 'data-nodirty': true });
    dom.gr = el('input', { type: 'number', min: 1, max: GRID_MAX, step: 1, 'aria-label': 'camera grid rows', 'data-nodirty': true });
    dom.gc.addEventListener('change', gridChanged); dom.gr.addEventListener('change', gridChanged);
    dom.where = selectOf([['free', 'a free place, else half of the largest camera'], ['selected', 'half of the selected camera']], 'free', 'where a new camera goes');
    dom.half = selectOf([['second', 'the right or lower half'], ['first', 'the left or upper half']], 'second', 'which half the new camera takes');
    dom.custom = el('fieldset', { 'class': 'pe-group', hidden: true }, [el('legend', { text: 'Custom layout' }),
      el('p', { 'class': 'dim pe-help', text: 'Drag a camera box to move it, drag its edges or corners to resize it, as on other pages; the other boxes make room. With the keyboard: Tab to a box, arrow keys move it, Shift + arrow keys resize it. Drag a camera from the list onto the grid to place it there, or press its Place button, then choose the cell with the arrow keys and Enter, or click or tap the cell. Empty cells stay black. On the display the keyboard picks cameras by row, then column.' }),
      el('p', { 'class': 'actions' }, [field('Grid columns', dom.gc), field('Grid rows', dom.gr)]),
      el('p', { 'class': 'actions' }, [field('A new camera goes to', dom.where), field('and takes', dom.half)])]);
    // the boxes are drawn over the server's preview (the page editor's stage), which shows labelled tiles only
    dom.ov = el('div', { 'class': 'pe-overlay cam-ov', role: 'group', 'aria-label': 'cameras on the page', hidden: true });
    dom.stage = o.stage || el('div', { 'class': 'pe-stage' });
    dom.stage.appendChild(dom.ov);
    dom.ov.addEventListener('keydown', histKey);
    dom.ov.addEventListener('dragover', function (ev) {
      if (!dragCam || locked) return;
      ev.preventDefault(); ev.dataTransfer.dropEffect = 'copy'; var cl = cellAt(ev), plan = dropPlan(cl[0], cl[1]); showPh(plan, cl[0], cl[1]);
      followPlan(plan);                      // the boxes already there make room live, as during a box drag (#358)
    });
    // while a Place button is active, a click or tap on the grid drops the camera on that cell (the way on a phone);
    // capture, so that it runs before the button's blur and before a box starts a drag
    dom.ov.addEventListener('pointerdown', function (ev) {
      if (!placing || ev.button > 0) return;
      ev.preventDefault(); ev.stopPropagation();
      var cl = cellAt(ev); placeDrop(placing.c, cl[0], cl[1]);
    }, true);
    dom.ov.addEventListener('dragleave', function (ev) { if (dragCam && !dom.ov.contains(ev.relatedTarget)) { hidePh(); drawCanvas(); } });
    dom.ov.addEventListener('drop', function (ev) {
      if (!dragCam) return;
      ev.preventDefault(); var c = dragCam, cl = cellAt(ev); dragCam = null; dimTiles(false); hidePh(); dropCamera(c, cl[0], cl[1]);
    });
    dom.undo = el('button', { type: 'button', title: 'Ctrl+Z', text: 'Undo', disabled: true }); dom.undo.addEventListener('click', undo);
    dom.redo = el('button', { type: 'button', title: 'Ctrl+Shift+Z or Ctrl+Y', text: 'Redo', disabled: true }); dom.redo.addEventListener('click', redo);
    root.addEventListener('keydown', histKey);
    root.textContent = '';
    root.appendChild(el('h3', { text: 'Cameras' }));
    root.appendChild(el('p', { 'class': 'actions' }, [dom.undo, ' ', dom.redo]));
    root.appendChild(el('p', { 'class': 'dim pe-help', text: 'Pictures are fetched only while a display shows them. The preview draws labelled tiles; only the Graphics preview with "Live camera pictures" ticked shows real ones (nothing is stored). "Show on display" checks the framing on the real screen.' }));
    root.appendChild(el('fieldset', { 'class': 'pe-group' }, [el('legend', { text: 'Page' }), el('p', { 'class': 'actions' }, [
      field('Layout', dom.layout), field('Fit', dom.fit), field('Interval (s)', dom.interval),
      el('label', {}, [dom.captions, ' captions']), el('label', {}, [dom.sharpen, ' sharpen']),
      el('label', { title: 'Up to 4 cameras: allows an interval from 0.1 s (up to 10 pictures a second). Raise the display fps and bandwidth to use it.' }, [dom.video, ' smooth video']),
      el('label', { title: 'Text displays with block glyphs draw a small picture of every camera in text cells. They then fetch the pictures too.' }, [dom.thumb, ' thumbnails on text displays'])])]));
    root.appendChild(dom.custom);
    root.appendChild(el('fieldset', { 'class': 'pe-group' }, [el('legend', { text: 'Available cameras' }), el('p', {}, [fl]), dom.avail]));
    root.appendChild(el('fieldset', { 'class': 'pe-group' }, [el('legend', { text: 'Uploaded pictures' }),
      el('p', { 'class': 'dim pe-help', text: 'A still picture (a floor plan, a map) can be put on a camera page like a camera. JPEG or PNG, at most 8 MiB; it is scaled to 1920x1080 at most and saved without its metadata. A name that exists replaces that picture.' }),
      el('p', { 'class': 'actions' }, [field('File', dom.picFile), field('Name', dom.picName), dom.picGo]), dom.picMsg, dom.picList]));
    dom.legend = el('legend', { text: 'On this page, in order' });
    root.appendChild(el('fieldset', { 'class': 'pe-group' }, [dom.legend, dom.none, dom.sel]));

    function entryOf(s) {
      var set = s.settings, e = {}, any = false;
      if (set.label) { e.label = set.label; any = true; }
      if (set.interval != null) { e.interval = set.interval; any = true; }
      if (set.fit) { e.fit = set.fit; any = true; }
      if (set.rotate) { e.rotate = set.rotate; any = true; }
      if (set.crop && set.crop.every(function (q) { return q !== null && !isNaN(q); })) { e.crop = set.crop; any = true; }
      if (set.sharpen != null) { e.sharpen = set.sharpen; any = true; }
      if (set.caption != null) { e.caption = set.caption; any = true; }
      var custom = isCustom() && s.at;
      if (custom) any = true;
      if (!any) return key(s);
      var out = { camera: key(s) };
      Object.keys(e).forEach(function (k) { out[k] = e[k]; });
      if (custom) out.at = s.at.slice();
      return out;
    }
    function entryIn(raw) {
      if (typeof raw === 'string') raw = { camera: raw };
      var source = raw.source || '', camera = raw.camera || '';
      if (!source) { var k = camera.indexOf('/'); source = k < 0 ? '' : camera.slice(0, k); camera = k < 0 ? camera : camera.slice(k + 1); }
      var set = {};
      ['label', 'interval', 'fit', 'rotate', 'crop', 'sharpen', 'caption'].forEach(function (k2) { if (raw[k2] !== undefined) set[k2] = raw[k2]; });
      return { source: source, camera: camera, settings: set, at: Array.isArray(raw.at) && raw.at.length === 4 ? raw.at.slice() : null };
    }

    var api = {
      // gfx: the page's graphics option (scene cameras) or null for a new camera page
      show: function (gfx, isLocked) {
        pageGfx = JSON.parse(JSON.stringify(gfx || {})); locked = !!isLocked; filter = ''; fl.value = '';
        sel = (pageGfx.cameras || []).map(entryIn);
        dom.layout.value = pageGfx.layout || 'auto'; lastLayout = dom.layout.value;
        grid = Array.isArray(pageGfx.grid) && pageGfx.grid.length === 2 ? pageGfx.grid.slice() : GRID_DEFAULT.slice(); setGridInputs(); csel = -1; cdrag = null; hist = []; redoStack = []; histButtons();
        if (isCustom()) placeAll();
        dom.fit.value = pageGfx.fit || 'fit';
        dom.interval.value = pageGfx.interval == null ? '' : pageGfx.interval;
        // #283: a page with video: true (YAML/import) may go down to 0.1 s
        dom.video.checked = !!pageGfx.video; setIntervalLimits();
        dom.captions.checked = pageGfx.captions !== false; dom.sharpen.checked = !!pageGfx.sharpen; dom.thumb.checked = !!pageGfx.thumbnail;
        picStatus('');
        [dom.layout, dom.fit, dom.interval, dom.captions, dom.sharpen, dom.video, dom.thumb, dom.picFile, dom.picName, dom.picGo, dom.gc, dom.gr, dom.where, dom.half, fl].forEach(function (n) { n.disabled = locked && n !== fl; });
        histButtons();
        now = Date.now() / 1000; showCanvasUi(); drawAll();
        loadCameras();
      },
      // Esc in the page editor (the dialog sees it first, in the capture phase): true when the form used it, else the
      // editor closes. It cancels placing with the Place button, cancels a box drag, then deselects the selected box.
      escape: function (ev) {
        if (placing) { stopPlacing(); o.say('placing cancelled'); return true; }
        if (cdrag) { endDrag(false); return true; }
        if (csel >= 0 && isCustom() && !(ev && /^(INPUT|TEXTAREA|SELECT)$/.test(ev.target.tagName))) { csel = -1; drawCanvas(); return true; }
        return false;
      },
      // the graphics option to save: unknown keys kept, known ones from the form
      collect: function () {
        var g = JSON.parse(JSON.stringify(pageGfx)); g.scene = 'cameras';
        if (!sel.length) throw new Error('choose at least one camera for the camera page');
        if (dom.video.checked && sel.length > VIDEO_MAX) throw new Error('smooth video is for at most ' + VIDEO_MAX + ' cameras on the page');
        g.cameras = sel.map(entryOf);
        g.layout = dom.layout.value;
        if (isCustom()) g.grid = grid.slice(); else delete g.grid;
        function opt(k, v, dflt) { if (v === dflt && !(k in pageGfx)) delete g[k]; else g[k] = v; }
        opt('fit', dom.fit.value, 'fit');
        var iv = dom.interval.value.trim();
        if (iv === '') delete g.interval; else g.interval = Number(iv);
        opt('captions', dom.captions.checked, true);
        opt('sharpen', dom.sharpen.checked, false);
        if (dom.video.checked) g.video = true; else delete g.video;
        if (dom.thumb.checked) g.thumbnail = true; else delete g.thumbnail;
        return g;
      },
    };
    return api;
  }
  window.TTYCamPage = { create: create };
})();
