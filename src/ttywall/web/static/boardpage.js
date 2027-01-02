// The form of a source page in the page editor (#742, graphics scenes of core/pagescenes.py): the source it shows and
// the page's few options, stored in the page's `graphics` option; keys the form does not show (tz, hour_format) are kept.
// The text preview shows what text displays get: the source's own widgets.
(function () {
  'use strict';
  // one entry per scene: the widgets a source must have, the title a page gets without one, extra fields
  var SCENES = {
    photos: { name: 'photo page', widgets: [], photos: true, title: 'Photos', number: ['duration', 'Seconds per photo (empty: 30, at least 10)', 10, 3600],
      selects: [['layout', 'Layout', [['auto', 'auto: fill, two side by side or whole, by the photo'], ['fit', 'fit: the whole photo'], ['fill', 'fill: cropped to the screen'], ['pair', 'pair: two upright photos side by side'], ['frame', 'frame: photo with clock, date and weather'], ['collage', 'collage: three to five photos, one tile changes at a time'], ['polaroids', 'polaroids: prints on a dark table'], ['filmstrip', 'filmstrip: one large and the next five small']]],
        ['background', 'Around a whole photo', [['blur', 'a blurred copy'], ['black', 'black'], ['mat', 'a light mat with a frame line'], ['mat-dark', 'a dark mat with a frame line']]],
        ['order', 'Order', [['shuffle', 'shuffle'], ['newest', 'newest first'], ['oldest', 'oldest first'], ['chronological', 'by date taken']]], ['caption', 'Caption', [['none', 'none'], ['date', 'month and year']]],
        ['hour_format', 'Clock (layout frame)', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]],
      companions: [['weather', 'Weather source (layout frame), optional', null, 'weather']],
      times: [['night_from', 'Dim the picture from (optional)'], ['night_to', 'until']] },
    picture: { name: 'picture page', widgets: ['info'], title: '',
      selects: [['layout', 'Layout', [['auto', 'auto: the disc and its times for the Earth, else the picture alone'], ['earth', 'earth: picture with times beside it'], ['full', 'full: the picture alone with a caption line']]],
        ['fit', 'Fit', [['fit', 'fit: the whole picture'], ['fill', 'fill: cropped to the space']]],
        ['background', 'Around the picture (layout full)', [['black', 'black'], ['blur', 'a blurred copy']]],
        ['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    museum: { name: 'museum page', widgets: ['label'], title: '', noTitle: true,
      selects: [['fit', 'Fit', [['fit', 'fit: the whole work'], ['fill', 'fill: cropped to the frame']]],
        ['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    quakes: { name: 'earthquake map', widgets: ['quakes'], title: 'Earthquakes', select: ['region', 'Region on the map', [['world', 'World'], ['pacific', 'World, Pacific in the middle'], ['north-america', 'North America'], ['south-america', 'South America'], ['europe', 'Europe'], ['africa', 'Africa'], ['west-asia', 'Western Asia'], ['east-asia', 'East Asia'], ['southeast-asia', 'Southeast Asia'], ['oceania', 'Oceania'], ['alaska', 'Alaska and Aleutians']]] },
    starlink: { name: 'Starlink page', widgets: ['status', 'outages'], title: 'Starlink' },
    hfprop: { name: 'HF propagation page', widgets: ['bands', 'solar'], title: 'HF propagation' },
    satellites: { name: 'satellites page', widgets: ['sky', 'passes', 'tiles'], title: 'Satellites', check: ['show_position', 'show your position on the world map (anybody who sees the display then sees roughly where you are)'] },
    transit: { name: 'departure board', widgets: ['board', 'alerts'], title: 'Departures', list: ['stops', 'Stops (stop ids, comma separated; empty: all)'] },
    observatory: { name: 'observatory page', widgets: ['status', 'guiding', 'equipment'], title: 'Observatory', check: ['stars', 'bright stars on the sky chart', true], select: ['east', 'East on the chart', [['left', 'left (the sky as you look up)'], ['right', 'right (as a map)']]],
      companions: [['sky', 'Night sky (sky), optional: planets, Moon and the name of the nearest object', ['altitude']]] },
    tonight: { name: 'Tonight page', widgets: ['night', 'targets', 'altitude'], title: 'Tonight', pinned: true,
      companions: [['conditions', 'Sky forecast (skycast), optional', ['hours']], ['satellites', 'Satellites, optional', ['passes']], ['space', 'Hazards (Kp index), optional', ['space']]] },
    onthisday: { name: 'on this day page', widgets: ['today', 'one'], title: 'On this day' },
    bikeshare: { name: 'bike share page', widgets: ['stations'], title: 'Bikes nearby',
      selects: [['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    nowplaying: { name: 'now playing page', widgets: ['now', 'queue', 'history'], title: 'Now playing',
      selects: [['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    birds: { name: 'birds page', widgets: ['latest', 'today', 'chorus'], title: 'Birds heard today',
      selects: [['hour_format', 'Clock', [['inherit', 'as the source says'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    launches: { name: 'rocket launches page', widgets: ['next', 'list'], title: 'Rocket launches',
      selects: [['hour_format', 'Clock', [['inherit', 'as the source says'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    prayer: { name: 'prayer times page', widgets: ['today', 'next'], title: 'Prayer times',
      selects: [['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    news: { name: 'news page', widgets: ['feature', 'headlines', 'ticker'], title: 'News',
      number: ['turn', 'Seconds each story leads (empty: 20)', 5, 120],
      selects: [['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    rooms: { name: 'rooms page', widgets: ['rooms', 'now_next'], title: 'Rooms', number: ['turn', 'Seconds per page when the rooms do not fit on one (empty: 10)', 5, 120],
      selects: [['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    seismo: { name: 'seismograph page', widgets: ['trace', 'activity'], title: 'Seismograph',
      companions: [['hazards', 'Earthquake list (hazards), optional', null, 'quakes']],
      number: ['gain', 'Counts per line height (empty: automatic)', 0, 2000000000],
      selects: [['hours', 'Drum', [['12', 'last 12 hours'], ['6', 'last 6 hours'], ['24', 'last 24 hours']], true],
        ['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    makerspace: { name: 'makerspace page', widgets: ['state', 'events'], title: 'the name of the space',
      texts: [['subtitle', 'Line beside the sign word (optional)', 40], ['welcome', 'Line at the foot of the sign card (optional)', 90]],
      companions: [['calendar', 'Calendar (coming up), optional', ['agenda']], ['printer', '3D printer (job card), optional', ['job']]],
      rows: ['machines', 'Machines', 24, [['name', 'Name', 40], ['source', 'Source id', 64], ['fact', 'Fact', 200], ['item', 'or item', 200],
        ['room', 'or booked room', 40], ['free', 'Values: free', 200], ['busy', 'Values: in use', 200], ['out', 'Values: out of order', 200],
        ['note', 'Note when out of order', 60], ['note_fact', 'Note from fact', 200], ['note_item', 'Note from item', 200]]],
      selects: [['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    wordwall: { name: 'word wall page', widgets: ['card'], title: 'Word wall', titleHint: 'such as Greek for beginners',
      selects: [['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    schoolday: { name: 'school day page', widgets: ['now', 'day'], title: 'School day', titleHint: 'the name of the school',
      selects: [['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    daypicture: { name: 'day picture page', widgets: [], byType: true, title: 'Today as a picture',
      texts: [['temp_min', 'Temperature of the shortest stroke, \u00b0C (empty: -10)', 6], ['temp_max', 'Temperature of the longest stroke, \u00b0C (empty: 35)', 6],
        ['power_max', 'Power of the longest bar inside, kW (empty: 7)', 6]], numeric: ['temp_min', 'temp_max', 'power_max'],
      refs: [['solar', 'Solar power: source.fact, such as roof.pv_w (optional)'], ['load', 'What the house uses: source.fact (optional)'],
        ['temperature', 'Temperature from elsewhere: source.fact (optional)'], ['wind', 'Wind from elsewhere: source.fact (optional)'],
        ['cloud', 'Cloud cover from elsewhere: source.fact (optional)'], ['rain', 'Rain from elsewhere: source.fact (optional)']],
      selects: [['day', 'Show', [['0', 'today, with yesterday and the days before'], ['1', 'yesterday alone'], ['2', 'two days ago'], ['3', 'three days ago'], ['4', 'four days ago'], ['5', 'five days ago'], ['6', 'six days ago'], ['7', 'seven days ago']], true],
        ['keep_days', 'Days kept', [['6', '6'], ['1', '1'], ['2', '2'], ['3', '3'], ['4', '4'], ['5', '5'], ['7', '7']], true],
        ['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    household: { name: 'household page', widgets: ['bins', 'turns', 'dinner'], title: 'the name of the board', titleHint: 'such as Our week',
      companions: [['weather', 'Weather source (a word about the weather), optional', null, 'weather'], ['transit', 'Transit source (when to leave), optional', ['board']]],
      number: ['walk', 'Minutes to walk to the stop (empty: 5)', 0, 90],
      selects: [['privacy', 'Names on this page', [['source', 'as the source and its board say'], ['initials', 'initials at most'], ['hidden', 'hidden']]],
        ['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    scoreboard: { name: 'scoreboard page', widgets: ['score', 'line'], title: 'Scoreboard',
      texts: [['board', 'Board id (empty: the first scoreboard of the source)', 40]],
      checks: [['operator', 'operator strip: last entry and keys (off for a screen only the public sees)', true],
        ['hold', 'a running match keeps this page: no rotation, no jump to a problem', true]],
      selects: [['hour_format', 'Time of day', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    counter: { name: 'counter page', widgets: ['numbers', 'specials'], title: 'Counter', titleHint: 'the name of the board',
      texts: [['board', 'Board id (empty: the first counter of the source)', 40]],
      selects: [['hour_format', 'Time of day', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    icinga: { name: 'Icinga page', widgets: ['status', 'summary'], title: 'Icinga', check: ['comments', 'show the comments of acknowledgements and downtimes', true],
      selects: [['hours', 'Chart', [['12', 'last 12 hours'], ['6', 'last 6 hours'], ['24', 'last 24 hours']], true]] },
    garden: { name: 'Field and garden page', widgets: ['today', 'week', 'windows'], title: 'Field and garden',
      selects: [['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    rivers: { name: 'River levels page', widgets: ['levels', 'gauge'], title: 'River levels',
      texts: [['gauge', 'Large gauge: its name or station (empty: the first)', 64]],
      selects: [['days', 'Curve', [['5', 'last 5 days'], ['3', 'last 3 days'], ['7', 'last 7 days']], true],
        ['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    gridmix: { name: 'Grid now page', widgets: ['now', 'share', 'day'], title: 'Grid now',
      selects: [['hero', 'Big number', [['renewable', 'renewable share'], ['wind_solar', 'wind and solar only'], ['carbon', 'carbon intensity (where the provider gives it)']]],
        ['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]] },
    tides: { name: 'tide and surf page', widgets: ['next', 'curve', 'table', 'sun_moon'], title: 'the station\'s name',
      texts: [['subtitle', 'Second heading (optional)', 40]],
      companions: [['marine', 'Waves and swell (marine), optional', ['swell', 'outlook']], ['weather', 'Weather source (wind, air temperature), optional', null, 'weather']],
      selects: [['hours', 'Tide curve', [['48', '48 hours'], ['36', '36 hours'], ['24', '24 hours']], true],
        ['units', 'Units', [['inherit', 'as the tide source'], ['metric', 'metric (m, \u00b0C)'], ['imperial', 'imperial (ft, \u00b0F)']]],
        ['wind_unit', 'Wind speed', [['kn', 'knots'], ['kmh', 'km/h'], ['mph', 'mph'], ['ms', 'm/s']]],
        ['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]],
      number: ['beach_facing', 'Beach looks out to, degrees (empty: as the marine source says)', 0, 359], compass: true },
    ships: { name: 'ships page', widgets: ['chart', 'list', 'movements'], title: 'North up (the name of the water on the chart)',
      texts: [['offset', 'Chart centre from you: bearing and distance, e.g. 135 2.5 (empty: you)', 32]],
      selects: [['range', 'Range (nm or km, by the source\'s units)', [['1', '1'], ['0.5', '0.5'], ['2', '2'], ['5', '5'], ['10', '10'], ['20', '20'], ['40', '40'], ['auto', 'auto: 90 % of the vessels']], true],
        ['map', 'Map', [['detailed', 'detailed (OpenStreetMap, downloaded once)'], ['coarse', 'coarse (bundled coast, no download)'], ['none', 'none']]],
        ['labels', 'Names on the chart', [['all', 'all'], ['moving', 'moving vessels'], ['watch', 'watch list only'], ['off', 'none']]],
        ['panel', 'Side panel', [['right', 'on the right'], ['off', 'off: the chart takes the page']]],
        ['hour_format', 'Clock', [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']]]],
      check: ['rings', 'range rings', true],
      checks: [['legend', 'legend under the chart', true], ['show_observer', 'mark your position on the chart (anybody who sees the display then sees where you are)', false]] },
    energy: { name: 'energy', widgets: ['flow', 'today', 'power'], title: 'Energy', number: ['px_per_kw', 'Ribbon width in pixels per kW (empty: fitted to the installation)', 1, 200] },
  };

  function sources(need, widgets) {
    var seen = {};
    widgets.forEach(function (w) {
      if (!w.source) return;  // core widgets belong to no source
      var s = seen[w.source] = seen[w.source] || {};
      s[w.widget.slice(w.source.length + 1)] = true;
    });
    return Object.keys(seen).filter(function (s) { return need.every(function (n) { return seen[s][n]; }); }).sort();
  }

  function create(o) {
    var el = o.el, root = o.root, g = {}, scene = 'transit', locked = false, dom = {}, seq = 0, pins = 0;

    function field(label, node) { return el('label', {}, [label + ' ', node]); }
    function build() {
      var spec = SCENES[scene];
      root.textContent = '';
      dom.source = el('select', { 'aria-label': 'page source', 'data-nodirty': true });
      dom.title = el('input', { type: 'text', maxlength: '40', 'aria-label': 'heading', placeholder: spec.title, 'data-nodirty': true });
      dom.list = spec.list ? el('input', { type: 'text', 'aria-label': spec.list[0], 'data-nodirty': true }) : null;
      dom.number = spec.number ? el('input', { type: 'number', min: String(spec.number[2]), max: String(spec.number[3]), step: 'any', 'aria-label': spec.number[0], 'data-nodirty': true }) : null;
      dom.check = spec.check ? el('input', { type: 'checkbox', 'aria-label': spec.check[0], 'data-nodirty': true }) : null;
      dom.texts = (spec.texts || []).map(function (d) {
        var i = el('input', { type: 'text', maxlength: String(d[2]), 'aria-label': d[1], 'data-nodirty': true });
        i.addEventListener('change', o.onChange);
        return { key: d[0], label: d[1], node: i };
      });
      dom.refs = (spec.refs || []).map(function (d) {  // options.inputs: role -> source.fact
        var i = el('input', { type: 'text', maxlength: '128', 'aria-label': d[1], 'data-nodirty': true });
        i.addEventListener('change', o.onChange);
        return { key: d[0], label: d[1], node: i };
      });
      dom.compass = null;
      if (spec.compass) {
        dom.compass = el('select', { 'aria-label': 'compass point the beach looks to', 'data-nodirty': true });
        dom.compass.appendChild(el('option', { value: '', text: 'compass point' }));
        ['N', 'NNE', 'NE', 'ENE', 'E', 'ESE', 'SE', 'SSE', 'S', 'SSW', 'SW', 'WSW', 'W', 'WNW', 'NW', 'NNW'].forEach(function (p, i) {
          dom.compass.appendChild(el('option', { value: String(Math.round(i * 22.5)), text: p }));
        });
        dom.compass.addEventListener('change', function () { dom.number.value = dom.compass.value; o.onChange(); });
        dom.number.addEventListener('input', function () { compassOf(); });
      }
      dom.checks = (spec.checks || []).map(function (d) {
        var i = el('input', { type: 'checkbox', 'aria-label': d[0], 'data-nodirty': true });
        i.addEventListener('change', o.onChange);
        return { key: d[0], label: d[1], def: d[2], node: i };
      });
      dom.select = spec.select ? el('select', { 'aria-label': spec.select[1], 'data-nodirty': true }) : null;
      if (dom.select) spec.select[2].forEach(function (v) { dom.select.appendChild(el('option', { value: v[0], text: v[1] })); });
      dom.selects = (spec.selects || []).map(function (d) {
        var s = el('select', { 'aria-label': d[1], 'data-nodirty': true });
        d[2].forEach(function (v) { s.appendChild(el('option', { value: v[0], text: v[1] })); });
        s.addEventListener('change', o.onChange);
        return { key: d[0], label: d[1], options: d[2], numeric: d[3], node: s };
      });
      dom.times = (spec.times || []).map(function (d) {
        var i = el('input', { type: 'time', 'aria-label': d[1], 'data-nodirty': true });
        i.addEventListener('change', o.onChange);
        return { key: d[0], label: d[1], node: i };
      });
      dom.rows = spec.rows ? el('div') : null;
      dom.alerts = el('input', { type: 'checkbox', 'aria-label': 'alert border', 'data-nodirty': true });
      dom.companions = (spec.companions || []).map(function (c) {
        var s = el('select', { 'aria-label': c[0] + ' source', 'data-nodirty': true });
        s.addEventListener('change', o.onChange);
        return { key: c[0], label: c[1], widgets: c[2], scene: c[3], node: s };
      });
      dom.pinned = spec.pinned ? el('div', { class: 'actions', role: 'group', 'aria-label': 'curves on the chart' }) : null;
      [dom.source, dom.title, dom.list, dom.number, dom.check, dom.select, dom.alerts].forEach(function (n) { if (n) n.addEventListener('change', o.onChange); });
      root.appendChild(el('p', { class: 'actions' }, [field('Source', dom.source), spec.noTitle ? null : field('Heading', dom.title)].filter(Boolean)));
      dom.texts.forEach(function (d) { root.appendChild(el('p', {}, [field(d.label, d.node)])); });
      dom.companions.forEach(function (c) { root.appendChild(el('p', {}, [field(c.label, c.node)])); });
      dom.refs.forEach(function (d) { root.appendChild(el('p', {}, [field(d.label, d.node)])); });
      if (dom.pinned) {
        root.appendChild(el('p', {}, ['Curves on the chart (at most 5; none ticked: the first of the source\'s list)']));
        root.appendChild(dom.pinned);
        dom.source.addEventListener('change', function () { targetBoxes(picked()); });
      }
      if (dom.list) root.appendChild(el('p', {}, [field(spec.list[1], dom.list)]));
      if (dom.number) root.appendChild(el('p', { class: 'actions' }, [field(spec.number[1], dom.number), dom.compass]));
      if (dom.check) root.appendChild(el('p', {}, [el('label', { class: 'inline' }, [dom.check, ' ' + spec.check[1]])]));
      dom.checks.forEach(function (d) { root.appendChild(el('p', {}, [el('label', { class: 'inline' }, [d.node, ' ' + d.label])])); });
      if (dom.select) root.appendChild(el('p', {}, [field(spec.select[1], dom.select)]));
      dom.selects.forEach(function (d) { root.appendChild(el('p', {}, [field(d.label, d.node)])); });
      if (dom.rows) {
        root.appendChild(el('p', {}, [spec.rows[1] + ': each row reads one fact, item or booked room of a source. Empty values mean the usual words (on and off, printing and idle, ...).']));
        root.appendChild(dom.rows);
        var add = el('button', { type: 'button', text: 'Add machine' });
        add.disabled = locked;
        add.addEventListener('click', function () {
          if (dom.rows.children.length < spec.rows[2]) addRow({});
        });
        root.appendChild(el('p', { class: 'actions' }, [add]));
      }
      if (dom.times.length) root.appendChild(el('p', { class: 'actions' }, dom.times.map(function (d) { return field(d.label, d.node); })));
      root.appendChild(el('p', {}, [el('label', { class: 'inline' }, [dom.alerts, ' coloured border while there is a problem'])]));
      dom.note = el('p', { class: 'dim' });
      root.appendChild(dom.note);
      root.dataset.scene = scene;
    }

    // one machine of a page with rows: the usual fields, the rest folded away
    function addRow(data) {
      var spec = SCENES[scene], n = dom.rows.children.length + 1;
      var box = el('fieldset', {}, [el('legend', { text: 'Machine ' + n })]);
      var more = el('details', {}, [el('summary', { text: 'Values and notes' })]);
      spec.rows[3].forEach(function (d, i) {
        var input = el('input', { type: 'text', maxlength: String(d[2]), 'aria-label': 'machine ' + n + ' ' + d[0], 'data-nodirty': true });
        input.value = data[d[0]] || '';
        input.dataset.key = d[0];
        input.disabled = locked;
        input.addEventListener('change', o.onChange);
        (i < 5 ? box : more).appendChild(el('label', { class: 'inline' }, [d[1] + ' ', input]));
      });
      box.appendChild(more);
      var remove = el('button', { type: 'button', text: 'Remove', 'aria-label': 'remove machine ' + n });
      remove.disabled = locked;
      remove.addEventListener('click', function () { box.remove(); o.onChange(); });
      box.appendChild(remove);
      dom.rows.appendChild(box);
    }
    function rowValues() {
      return Array.prototype.map.call(dom.rows.children, function (box) {
        var row = {};
        Array.prototype.forEach.call(box.querySelectorAll('input'), function (i) {
          var v = i.value.trim();
          if (v) row[i.dataset.key] = v;
        });
        return row;
      }).filter(function (row) { return Object.keys(row).length; });
    }

    function compassOf() {  // the compass point of the degrees, when they are one
      if (!dom.compass) return;
      var v = dom.number.value.trim();
      dom.compass.value = v;
      if (dom.compass.value !== v) dom.compass.value = '';
    }

    // add to `select` the sources whose type shows the scene `name` (they need no widget), then call done(ids)
    function typed(name, select, chosen, done) {
      var my = seq;
      Promise.all([o.api('GET', 'plugins'), o.api('GET', 'plugin-types')]).then(function (r) {
        if (my !== seq) return;
        var types = (r[1].types || []).filter(function (t) { return (t.page_scenes || []).some(function (s) { return s.scene === name; }); })
          .map(function (t) { return t.type; });
        var ids = (r[0].plugins || []).filter(function (p) { return types.indexOf(p.type) >= 0; }).map(function (p) { return p.id; });
        if (chosen && ids.indexOf(chosen) < 0) ids.push(chosen);
        ids.sort().forEach(function (s) { if (s !== chosen) select.appendChild(el('option', { value: s, text: s })); });
        done(ids);
      }).catch(function () {});
    }

    // the ids of the sky source's targets, as tick boxes; `chosen` keeps ids the list no longer has
    function picked() {
      return Array.prototype.filter.call(dom.pinned.querySelectorAll('input'), function (b) { return b.checked; })
        .map(function (b) { return b.value; });
    }
    function targetBoxes(chosen) {
      var my = ++pins, box = dom.pinned, source = dom.source.value;
      function fill(ids) {
        if (my !== pins || box !== dom.pinned) return;
        box.textContent = '';
        chosen.forEach(function (c) { if (ids.indexOf(c) < 0) ids.push(c); });
        ids.forEach(function (id) {
          var b = el('input', { type: 'checkbox', value: id, 'aria-label': 'curve ' + id, 'data-nodirty': true });
          b.checked = chosen.indexOf(id) >= 0;
          b.disabled = locked;
          b.addEventListener('change', function () {
            if (picked().length > 5) b.checked = false;
            o.onChange();
          });
          box.appendChild(el('label', { class: 'inline' }, [b, ' ' + id]));
        });
      }
      fill(chosen.slice());
      if (!source) return;
      o.api('GET', 'plugins/' + encodeURIComponent(source) + '/data').then(function (d) {
        var f = (d.facts || []).filter(function (x) { return x.key === 'target_list'; })[0];
        fill(f ? f.value.split(', ').filter(Boolean) : []);
      }).catch(function () {});  // not collected yet: the stored ids stay
    }

    return {
      scenes: function () { return Object.keys(SCENES); },
      // gfx: the page's graphics option or null for a new page; widgets: the editor's widget list
      show: function (name, gfx, widgets, isLocked) {
        scene = name; locked = !!isLocked;
        seq++;                                  // answers for the form shown before are dropped
        build();
        g = JSON.parse(JSON.stringify(gfx || { scene: scene }));
        var spec = SCENES[scene], ids = spec.photos || spec.byType ? [] : sources(spec.widgets, widgets);
        if (g.source && ids.indexOf(g.source) < 0) ids.push(g.source);
        ids.forEach(function (s) { dom.source.appendChild(el('option', { value: s, text: s })); });
        if (g.source) dom.source.value = g.source;
        dom.companions.forEach(function (c) {
          var others = c.scene ? [] : sources(c.widgets, widgets);
          if (g[c.key] && others.indexOf(g[c.key]) < 0) others.push(g[c.key]);
          c.node.appendChild(el('option', { value: '', text: 'none' }));
          others.forEach(function (s) { c.node.appendChild(el('option', { value: s, text: s })); });
          c.node.value = g[c.key] || '';
          c.node.disabled = locked;
          if (c.scene) typed(c.scene, c.node, g[c.key], function () {});
        });
        if (dom.pinned) targetBoxes((g.pinned || []).slice());
        if (dom.rows) (g[spec.rows[0]] || []).forEach(addRow);
        dom.title.value = g.title || '';
        if (dom.list) dom.list.value = (g[spec.list[0]] || []).join(', ');
        if (dom.number) dom.number.value = typeof g[spec.number[0]] === 'number' ? g[spec.number[0]] : '';
        compassOf();
        dom.texts.forEach(function (d) { d.node.value = g[d.key] == null ? '' : String(g[d.key]); d.node.disabled = locked; });
        dom.refs.forEach(function (d) { d.node.value = (g.inputs || {})[d.key] || ''; d.node.disabled = locked; });
        if (dom.compass) dom.compass.disabled = locked;
        if (dom.check) dom.check.checked = typeof g[spec.check[0]] === 'boolean' ? g[spec.check[0]] : !!spec.check[2];
        if (dom.select) dom.select.value = g[spec.select[0]] || spec.select[2][0][0];
        dom.selects.forEach(function (d) { d.node.value = (g[d.key] === false ? 'off' : g[d.key]) || d.options[0][0]; if (d.node.selectedIndex < 0) d.node.value = d.options[0][0]; d.node.disabled = locked; });
        dom.checks.forEach(function (d) { d.node.checked = typeof g[d.key] === 'boolean' ? g[d.key] : d.def; d.node.disabled = locked; });
        dom.times.forEach(function (d) { d.node.value = g[d.key] || ''; d.node.disabled = locked; });
        dom.alerts.checked = g.alerts !== false;
        dom.note.textContent = (ids.length ? '' : 'There is no source for this page yet: add one under Sources first. ') +
          'A picture on graphics displays; text displays and the preview show the source\'s own boxes.';
        if (spec.photos) { dom.note.textContent = 'There is no source with photos yet: add one under Sources first.'; typed('photos', dom.source, g.source, function (found) {
          if (found.length) { dom.note.textContent = 'A picture on graphics displays; text displays and the preview show one line, never a photo.'; o.onChange(); }
        }); }
        if (spec.byType) typed(scene, dom.source, g.source, function (found) {   // every type that names this scene
          if (found.length) { dom.note.textContent = 'A picture on graphics displays; text displays and the preview show the incidents and values of the day.'; o.onChange(); }
        });
        [dom.source, dom.title, dom.list, dom.number, dom.check, dom.select, dom.alerts].forEach(function (n) { if (n) n.disabled = locked; });
      },
      collect: function () {
        var out = JSON.parse(JSON.stringify(g)), spec = SCENES[scene];
        out.scene = scene;
        if (dom.source.value) out.source = dom.source.value; else delete out.source;
        var t = dom.title.value.trim();
        if (t) out.title = t; else delete out.title;
        dom.texts.forEach(function (d) {
          var v = d.node.value.trim();
          if (v) out[d.key] = (spec.numeric || []).indexOf(d.key) >= 0 && !isNaN(Number(v)) ? Number(v) : v; else delete out[d.key];
        });
        if (dom.refs.length) {
          var refs = {};
          dom.refs.forEach(function (d) { var v = d.node.value.trim(); if (v) refs[d.key] = v; });
          if (Object.keys(refs).length) out.inputs = refs; else delete out.inputs;
        }
        dom.companions.forEach(function (c) { if (c.node.value) out[c.key] = c.node.value; else delete out[c.key]; });
        if (dom.pinned) { var pins = picked(); if (pins.length) out.pinned = pins; else delete out.pinned; }
        if (dom.rows) { var rows = rowValues(); if (rows.length) out[spec.rows[0]] = rows; else delete out[spec.rows[0]]; }
        if (dom.list) {
          var items = dom.list.value.split(',').map(function (x) { return x.trim(); }).filter(Boolean);
          if (items.length) out[spec.list[0]] = items; else delete out[spec.list[0]];
        }
        if (dom.number) {
          var v = dom.number.value.trim();
          if (v) out[spec.number[0]] = Number(v); else delete out[spec.number[0]];
        }
        if (dom.check) {  // only what differs from the default is stored
          if (dom.check.checked !== !!spec.check[2]) out[spec.check[0]] = dom.check.checked; else delete out[spec.check[0]];
        }
        if (dom.select) { if (dom.select.value !== spec.select[2][0][0]) out[spec.select[0]] = dom.select.value; else delete out[spec.select[0]]; }
        dom.selects.forEach(function (d) { if (d.node.value !== d.options[0][0]) out[d.key] = d.numeric && !isNaN(Number(d.node.value)) ? Number(d.node.value) : d.node.value; else delete out[d.key]; });
        dom.checks.forEach(function (d) { if (d.node.checked !== d.def) out[d.key] = d.node.checked; else delete out[d.key]; });
        dom.times.forEach(function (d) { if (d.node.value) out[d.key] = d.node.value; else delete out[d.key]; });
        if (dom.alerts.checked && !('alerts' in g)) delete out.alerts; else out.alerts = dom.alerts.checked;
        return out;
      },
    };
  }
  window.TTYBoardPage = { create: create, scenes: Object.keys(SCENES) };
})();
