// The studio clock form of the page editor (#164, docs/display-device.md "Studio clock"). It edits the page's
// `graphics` option (scene: clock): style, face, the colour preset and a colour picker per part, seconds, date and
// the other switches; keys it does not show (zones, lamps, countdown) are kept as they are. A picture of the clock as
// a graphics display shows it comes from the server (POST pages/clock-preview); the text preview shows the text version.
(function () {
  'use strict';
  // the same names and presets as core/clockopts.py (NAMED, preset(): unlit = 16 % of the ring colour)
  var NAMED = { red: [255, 40, 30], amber: [255, 176, 0], orange: [255, 110, 0], yellow: [255, 230, 40], green: [40, 240, 80],
    cyan: [40, 220, 255], blue: [50, 120, 255], magenta: [255, 60, 220], white: [245, 245, 235], black: [0, 0, 0], grey: [110, 110, 110] };
  var PRESETS = ['red', 'amber', 'green', 'blue', 'white'];
  var PARTS = [['digits', 'Digits'], ['seconds_ring', 'Seconds ring'], ['hour_markers', 'Hour markers'],
    ['seconds_digits', 'Seconds digits'], ['unlit', 'Unlit ticks'], ['background', 'Background'], ['ampm', 'AM / PM']];
  var AMPM_ACCENT = { red: 'green', amber: 'green', green: 'amber', blue: 'green', white: 'green' };  // clockopts.AMPM_ACCENT

  function hex(c) { return '#' + c.map(function (v) { return ('0' + Math.round(v).toString(16)).slice(-2); }).join(''); }
  function rgb(v) {
    if (typeof v !== 'string') return null;
    var s = v.trim().toLowerCase();
    if (NAMED[s]) return NAMED[s].slice();
    var m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/.exec(s);
    if (!m) return null;
    var h = m[1].length === 3 ? m[1].replace(/./g, '$&$&') : m[1];
    return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
  }
  function scale(c, k) { return c.map(function (v) { return Math.round(v * k); }); }

  function create(o) {
    var el = o.el, root = o.root;
    var g = {}, locked = false, dom = {}, timer = null, seq = 0;

    function sel(label, values, aria) {
      var s = el('select', { 'aria-label': aria, 'data-nodirty': true });
      values.forEach(function (v) { s.appendChild(el('option', { value: v[0], text: v[1] })); });
      s.addEventListener('change', changed);
      return { row: el('label', {}, [label + ' ', s]), input: s };
    }
    function check(label, aria) {
      var c = el('input', { type: 'checkbox', 'aria-label': aria, 'data-nodirty': true });
      c.addEventListener('change', changed);
      return { row: el('label', {}, [c, ' ' + label]), input: c };
    }
    function presetColours() {
      var base = NAMED[dom.colour.value] || NAMED.red;
      var p = { digits: base, seconds_ring: base, hour_markers: base, seconds_digits: base, unlit: scale(base, 0.16), background: [0, 0, 0],
        ampm: NAMED[AMPM_ACCENT[dom.colour.value] || 'green'] };
      var ring = dom.parts.seconds_ring;
      if (ring.own.checked && !dom.parts.unlit.own.checked) p.unlit = scale(rgb(ring.pick.value) || base, 0.16);  // the dim tick follows the ring
      return p;
    }
    function syncPickers() {
      var p = presetColours();
      PARTS.forEach(function (k) {
        var part = dom.parts[k[0]];
        part.pick.disabled = locked || (k[0] === 'seconds_digits' && !dom.sdig.checked);
        part.own.disabled = locked || (k[0] === 'seconds_digits' && !dom.sdig.checked);
        if (!part.own.checked) part.pick.value = hex(p[k[0]]);
      });
    }
    function changed() {
      syncPickers();
      if (o.onChange) o.onChange();
      schedulePicture();
    }

    function build() {
      root.textContent = '';
      var look = el('fieldset', { 'class': 'pe-group' }, [el('legend', { text: 'Clock' })]);
      var style = sel('Style', [['studio', 'studio (segment digits)'], ['analog', 'analog (dial and hands)']], 'clock style');
      var face = sel('Face', [['round', 'round'], ['square', 'square']], 'clock face');
      var secs = sel('Seconds', [['ring', 'ring of ticks'], ['hand', 'a gliding mark'], ['off', 'off']], 'seconds display');
      var hf = sel('Hours', [['inherit', 'as in General'], ['24h', '24 h'], ['12h', '12 h']], 'hour format');
      dom.style = style.input; dom.face = face.input; dom.seconds = secs.input; dom.hf = hf.input;
      dom.tz = el('input', { type: 'text', size: 18, maxlength: 64, 'aria-label': 'time zone', placeholder: 'as in General', 'data-nodirty': true });
      dom.tz.addEventListener('change', changed);
      look.appendChild(el('p', { 'class': 'actions' }, [style.row, face.row, secs.row, hf.row, el('label', {}, ['Time zone ', dom.tz])]));
      var sw = [check('seconds digits', 'show the seconds digits'), check('date', 'show the date'), check('time zone under the date (EST UTC-5)', 'time zone'),
        check('unlit segments faintly visible', 'ghost segments'), check('glow', 'glow'), check('alert border', 'alert border')];
      dom.sdig = sw[0].input; dom.date = sw[1].input; dom.tzl = sw[2].input; dom.ghost = sw[3].input; dom.glow = sw[4].input; dom.alerts = sw[5].input;
      look.appendChild(el('p', { 'class': 'actions' }, sw.map(function (x) { return x.row; })));
      root.appendChild(look);

      var cols = el('fieldset', { 'class': 'pe-group' }, [el('legend', { text: 'Colours' })]);
      var pre = sel('Preset', PRESETS.map(function (p) { return [p, p]; }), 'colour preset');
      dom.colour = pre.input;
      // a preset sets every part: choosing one drops the parts' own colours (a picker touched earlier kept them, and the
      // preset then seemed to do nothing)
      dom.colour.addEventListener('change', function () {
        PARTS.forEach(function (k) { dom.parts[k[0]].own.checked = false; });
        changed();
      });
      cols.appendChild(el('p', { 'class': 'actions' }, [pre.row, el('span', { 'class': 'dim', text: 'sets every part (and clears their own colours); then pick a colour to give one part its own' })]));
      var grid = el('div', { 'class': 'clk-colours' });
      dom.parts = {};
      PARTS.forEach(function (k) {
        var own = el('input', { type: 'checkbox', 'aria-label': 'own colour for ' + k[1].toLowerCase(), 'data-nodirty': true });
        var pick = el('input', { type: 'color', 'aria-label': k[1].toLowerCase() + ' colour', 'data-nodirty': true });
        own.addEventListener('change', changed);
        pick.addEventListener('input', function () { own.checked = true; changed(); });  // picking a colour makes it the part's own
        dom.parts[k[0]] = { own: own, pick: pick, orig: null };
        grid.appendChild(el('label', { 'class': 'clk-part' }, [own, ' ' + k[1] + ' ', pick]));
      });
      cols.appendChild(grid);
      root.appendChild(cols);

      dom.kept = el('p', { 'class': 'dim' });
      root.appendChild(dom.kept);
      dom.pic = el('img', { 'class': 'clk-pic', alt: 'the clock as a graphics display shows it', width: 640, height: 360 });
      dom.picnote = el('p', { 'class': 'dim', role: 'status', 'aria-live': 'polite' });
      root.appendChild(el('div', { 'class': 'pe-group' }, [el('h4', { text: 'On a graphics display' }), dom.pic, dom.picnote]));
    }

    function schedulePicture() { if (timer) clearTimeout(timer); timer = setTimeout(picture, 250); }
    function picture() {
      var gfx;
      try { gfx = api.collect(); } catch (e) { dom.picnote.textContent = e.message; return; }
      var n = ++seq;
      o.api('POST', 'pages/clock-preview', { graphics: gfx, width: 640 }).then(function (d) {
        if (n !== seq) return;
        dom.pic.src = d.png; dom.pic.hidden = false;
        dom.picnote.textContent = 'Now, at 640 x 360. The text version (text displays, the mirror) is the preview on the left.';
      }, function (e) { if (n === seq) { dom.pic.hidden = true; dom.picnote.textContent = 'No picture: ' + e.message; } });
    }

    var api = {
      // gfx: the page's graphics option (scene clock) or null for a new clock page
      show: function (gfx, isLocked) {
        if (!dom.style) build();
        g = JSON.parse(JSON.stringify(gfx || { scene: 'clock' })); locked = !!isLocked;
        dom.style.value = g.style || 'studio'; dom.face.value = g.face || 'round';
        dom.seconds.value = g.seconds === false ? 'off' : (g.seconds || 'ring');
        dom.hf.value = g.hour_format || 'inherit'; dom.tz.value = g.tz || '';
        var base = g.colour || g.color || 'red';
        dom.colour.value = PRESETS.indexOf(base) >= 0 ? base : 'red';
        var sd = g.seconds_digits;
        dom.sdig.checked = !(sd === false || (typeof sd === 'string' && sd.trim().toLowerCase() === 'off'));
        dom.date.checked = g.date !== false; dom.tzl.checked = g.tz_label !== false; dom.ghost.checked = !!g.ghost; dom.glow.checked = g.glow !== false; dom.alerts.checked = g.alerts !== false;
        PARTS.forEach(function (k) {
          var part = dom.parts[k[0]], v = g[k[0]], c = rgb(v);
          part.orig = c ? v : null; part.own.checked = !!c;
          if (c) part.pick.value = hex(c);
        });
        var kept = [];
        if ((g.zones || []).length) kept.push(g.zones.length + ' zone' + (g.zones.length > 1 ? 's' : ''));
        if ((g.lamps || []).length) kept.push(g.lamps.length + ' lamp' + (g.lamps.length > 1 ? 's' : ''));
        if (g.countdown) kept.push('a countdown');
        dom.kept.textContent = (kept.length ? 'This page also has ' + kept.join(', ') + ' (kept as they are). ' : '') +
          'Zones, lamps and a countdown are set in the YAML (Settings > Backup and import/export, or the API): docs/display-device.md.';
        [dom.style, dom.face, dom.seconds, dom.hf, dom.tz, dom.colour, dom.sdig, dom.date, dom.tzl, dom.ghost, dom.glow, dom.alerts].forEach(function (n) { n.disabled = locked; });
        syncPickers();
        schedulePicture();
      },
      // the graphics option to save: keys the form does not show are kept; a default the page did not have stays out
      collect: function () {
        var out = JSON.parse(JSON.stringify(g)); out.scene = 'clock';
        function opt(k, v, dflt) { if (v === dflt && !(k in g)) delete out[k]; else out[k] = v; }
        opt('style', dom.style.value, 'studio'); opt('face', dom.face.value, 'round');
        if (dom.seconds.value === 'ring' && !('seconds' in g)) delete out.seconds; else out.seconds = dom.seconds.value;
        opt('hour_format', dom.hf.value, 'inherit');
        var tz = dom.tz.value.trim();
        if (tz) out.tz = tz; else delete out.tz;
        delete out.color; opt('colour', dom.colour.value, 'red');
        opt('date', dom.date.checked, true); opt('tz_label', dom.tzl.checked, true); opt('ghost', dom.ghost.checked, false); opt('glow', dom.glow.checked, true); opt('alerts', dom.alerts.checked, true);
        PARTS.forEach(function (k) {
          var part = dom.parts[k[0]];
          if (part.own.checked && !(k[0] === 'seconds_digits' && !dom.sdig.checked)) {
            var same = part.orig && hex(rgb(part.orig)) === part.pick.value.toLowerCase();
            out[k[0]] = same ? part.orig : part.pick.value.toLowerCase();  // a name the page had stays a name
          } else delete out[k[0]];
        });
        if (!dom.sdig.checked) out.seconds_digits = 'off';
        return out;
      },
    };
    return api;
  }
  window.TTYClockPage = { create: create };
})();
