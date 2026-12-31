// The form of a weather page in the page editor (#587): style, the source with its fallbacks and forecast source, what
// the header shows, and a list of the cards with the sources that fill them. A card or a field that no chosen source can
// feed is greyed out with the reason (the sources' declared weather fields, layout.weather). Only what is changed here
// is written: every other key and value of a page made in YAML stays as it is.
(function () {
  'use strict';
  var STYLES = [['dashboard', 'dashboard: big cards'], ['pro', 'pro: instruments, meteogram, observation table']];
  var HOURS = [['inherit', 'as the server setting'], ['24h', '24 hours'], ['12h', '12 hours']];
  var SPANS = ['6', '12', '24', '48'];
  var PRESETS = [['', 'metric (°C, km/h, hPa, mm, km)'], ['metric', 'metric, set in this page'], ['imperial', 'imperial (°F, mph, inHg, in, mi)']];
  // one quantity of its own: empty follows "Units" above
  var UNITS = [['temperature_unit', 'Temperature', [['c', '°C'], ['f', '°F']]],
    ['wind_unit', 'Wind', [['kmh', 'km/h'], ['mph', 'mph'], ['kn', 'knots'], ['ms', 'm/s']]],
    ['pressure_unit', 'Pressure', [['hpa', 'hPa'], ['inhg', 'inHg'], ['mmhg', 'mmHg']]],
    ['rain_unit', 'Rain', [['mm', 'mm'], ['in', 'inches']]],
    ['distance_unit', 'Distance', [['km', 'km'], ['mi', 'miles']]]];
  var HISTORY = ['temp_history', 'pressure_history', 'wind_history'];
  var DEFAULTS = { style: 'dashboard', hour_format: 'inherit', hours: '24' };
  var NUMBERS = ['hours', 'wind_warn', 'wind_alarm', 'latitude', 'longitude'];
  function words(f) { return f.replace(/_/g, ' '); }

  function create(o) {
    var el = o.el, root = o.root, g = {}, data = { sources: [], panels: {} }, dom = {}, initial = {};

    function select(label, options) {
      var s = el('select', { 'aria-label': label });
      (options || []).forEach(function (v) { s.appendChild(el('option', { value: v[0], text: v[1] })); });
      return s;
    }
    function input(label, attrs) {
      var a = { 'aria-label': label };
      Object.keys(attrs).forEach(function (k) { a[k] = attrs[k]; });
      return el('input', a);
    }
    function field(label, node) { return el('label', {}, [label + ' ', node]); }
    function number(label, lo, hi) { return input(label, { type: 'number', min: String(lo), max: String(hi), step: 'any' }); }
    function row(nodes) { root.appendChild(el('p', { class: 'actions' }, nodes)); }
    function why(node) { var s = el('span', { class: 'dim' }); node.why = s; return s; }

    function build() {
      root.textContent = '';
      dom.style = select('weather style', STYLES);
      dom.source = select('weather source');
      dom.fallback = [1, 2, 3].map(function (n) { return select('fallback source ' + n); });
      dom.forecast = select('forecast source');
      dom.title = input('place name', { type: 'text', maxlength: '40', placeholder: 'Weather' });
      dom.forecast_label = input('forecast note', { type: 'text', maxlength: '24' });
      dom.hour_format = select('hour format', HOURS);
      dom.hours = select('graph span', SPANS.map(function (h) { return [h, h + ' hours']; }));
      dom.units = select('units', PRESETS);
      UNITS.forEach(function (u) { dom[u[0]] = select(u[1].toLowerCase() + ' unit', [['', 'as above']].concat(u[2])); });
      dom.wind_warn = number('wind warning km/h', 1, 500);
      dom.wind_alarm = number('wind alarm km/h', 1, 500);
      dom.latitude = number('latitude', -90, 90);
      dom.longitude = number('longitude', -180, 180);
      dom.alerts = input('alert border', { type: 'checkbox' });
      dom.note = el('p', { class: 'dim' });
      row([field('Style', dom.style), field('Source', dom.source)]);
      root.appendChild(el('h4', { text: 'Fallbacks: fill, in this order, what the source lacks' }));
      row(dom.fallback.map(function (s, i) { return field(String(i + 1), s); }));
      row([field('Forecast from', dom.forecast), field('Forecast note', dom.forecast_label), why(dom.forecast_label)]);
      row([field('Place name', dom.title), field('Hour format', dom.hour_format)]);
      row([field('Graph span', dom.hours), why(dom.hours)]);
      root.appendChild(el('h4', { text: 'Units of the picture' }));
      row([field('Units', dom.units)]);
      row(UNITS.map(function (u) { return field(u[1], dom[u[0]]); }));
      row([field('Wind warning (km/h)', dom.wind_warn), field('alarm', dom.wind_alarm), why(dom.wind_warn)]);
      dom.wind_alarm.why = dom.wind_warn.why;
      row([field('Latitude', dom.latitude), field('Longitude', dom.longitude), el('span', { class: 'dim', text: 'only for sunrise and sunset' })]);
      root.appendChild(el('p', {}, [el('label', { class: 'inline' }, [dom.alerts, ' coloured border while there is a problem'])]));
      root.appendChild(el('h4', { text: 'What the picture can show' }));
      dom.panels = el('ul', { class: 'wx-panels', 'aria-label': 'cards of the weather page' });
      root.appendChild(dom.panels);
      root.appendChild(el('p', { class: 'dim', text: 'The picture converts what the source gives to these units. The wind limits above are always km/h. A fallback in other units than the source is not mixed in.' }));
      root.appendChild(dom.note);
      controls().forEach(function (n) { n.addEventListener('change', function () { refresh(); o.onChange(); }); });
    }
    function controls() {
      return [dom.style, dom.source, dom.forecast, dom.title, dom.forecast_label, dom.hour_format, dom.hours, dom.wind_warn,
        dom.wind_alarm, dom.latitude, dom.longitude, dom.alerts, dom.units].concat(UNITS.map(function (u) { return dom[u[0]]; }), dom.fallback);
    }

    function info(id) { return data.sources.filter(function (s) { return s.id === id; })[0]; }
    function has(id, f) { var s = info(id); return !!s && s.fields.indexOf(f) >= 0; }
    function fill(s, ids, chosen, empty, need) {
      s.textContent = '';
      if (empty !== null) s.appendChild(el('option', { value: '', text: empty }));
      if (chosen && ids.indexOf(chosen) < 0) ids = ids.concat([chosen]);
      ids.forEach(function (id) {
        var text = id, off = false;
        if (!info(id)) text += ' (not a weather source)';
        else if (!info(id).fields.length) text += ' (no weather values set up)';
        else if (need && !has(id, need)) { text += ' (no forecast)'; off = id !== chosen; }
        var opt = el('option', { value: id, text: text });
        opt.disabled = off;
        s.appendChild(opt);
      });
      s.value = chosen || (empty !== null ? '' : ids.filter(function (id) { return info(id).fields.length; })[0] || ids[0] || '');
    }

    function fallbacks() { return dom.fallback.map(function (s) { return s.value; }).filter(Boolean); }
    function disable(node, reason) {
      node.disabled = locked || !!reason;
      if (node.why) node.why.textContent = reason || '';
    }
    var locked = false;
    function refresh() {
      var style = dom.style.value, main = dom.source.value, fc = dom.forecast.value;
      var chain = [main].concat(fallbacks()).filter(function (v, i, a) { return v && a.indexOf(v) === i; });
      var ahead = fc ? [fc] : chain;
      function feeders(key, f) {
        var from = key === 'forecast' ? ahead : key === 'header' && fc ? chain.concat([fc]) : f === 'obs_history' ? [main] : chain;
        return from.filter(function (id) { return has(id, f); })[0];
      }
      dom.panels.textContent = '';
      (data.panels[style] || []).forEach(function (p) {
        var key = p[0], needs = p[2], by = [], blank = [], text, off = false;
        needs.forEach(function (f) {
          var id = feeders(key, f);
          if (!id) blank.push(words(f)); else if (by.indexOf(id) < 0) by.push(id);
        });
        if (!needs.length) {
          var rise = (dom.latitude.value && dom.longitude.value) || chain.some(function (id) { return has(id, 'sunrise_ts'); });
          text = rise ? 'moon, sunrise and sunset' : 'moon only: sunrise and sunset need latitude and longitude';
          if (key === 'sky') {
            var uv = chain.filter(function (id) { return has(id, 'uv') || has(id, 'solar'); })[0];
            text += uv ? '; UV and solar filled by ' + uv : '; blank: uv, solar';
          }
        } else if (!by.length) {
          off = true;
          text = key === 'obs' ? 'the source keeps no observation history (never taken from a fallback)'
            : key === 'forecast' ? 'no chosen source has a forecast'
              : 'no chosen source provides ' + needs.map(words).join(', ');
        } else {
          text = 'filled by ' + by.join(', ') + (blank.length && key !== 'header' ? '; blank: ' + blank.join(', ') : '');
        }
        dom.panels.appendChild(el('li', { 'class': off ? 'off' : '', 'data-panel': key, 'aria-disabled': off ? 'true' : 'false' },
          [el('b', { text: p[1] }), ': ' + text]));
      });
      var history = chain.some(function (id) { return HISTORY.some(function (f) { return has(id, f); }); });
      var wind = chain.some(function (id) { return has(id, 'wind') || has(id, 'wind_gust'); });
      disable(dom.hours, history ? '' : 'no chosen source keeps a history');
      var limit = style !== 'pro' ? 'only the pro style draws wind limits' : wind ? '' : 'no chosen source provides wind';
      disable(dom.wind_warn, limit);
      disable(dom.wind_alarm, limit);
      disable(dom.forecast_label, ahead.some(function (id) { return has(id, 'daily'); }) ? '' : 'no chosen source has a forecast');
    }

    function values() {
      var v = {
        style: dom.style.value, source: dom.source.value, forecast: dom.forecast.value, fallback: fallbacks(),
        title: dom.title.value.trim(), forecast_label: dom.forecast_label.value.trim(), hour_format: dom.hour_format.value,
        hours: dom.hours.value, wind_warn: dom.wind_warn.value.trim(), wind_alarm: dom.wind_alarm.value.trim(),
        latitude: dom.latitude.value.trim(), longitude: dom.longitude.value.trim(), alerts: dom.alerts.checked,
        units: dom.units.value,
      };
      UNITS.forEach(function (u) { v[u[0]] = dom[u[0]].value; });
      return v;
    }

    return {
      // gfx: the page's graphics option or null for a new page; weather: layout.weather
      show: function (gfx, weather, isLocked) {
        g = JSON.parse(JSON.stringify(gfx || { scene: 'weather' }));
        data = weather || { sources: [], panels: {} };
        locked = !!isLocked;
        build();
        var ids = data.sources.map(function (s) { return s.id; });
        var fb = [].concat(g.fallback || []);
        fill(dom.source, ids, g.source, null);
        fill(dom.forecast, ids, g.forecast, 'the source (and fallbacks)', 'daily');
        dom.fallback.forEach(function (s, i) { fill(s, ids, fb[i], 'none'); });
        dom.style.value = g.style || DEFAULTS.style;
        dom.hour_format.value = g.hour_format || DEFAULTS.hour_format;
        dom.hours.value = String(g.hours || DEFAULTS.hours);
        ['title', 'forecast_label', 'wind_warn', 'wind_alarm', 'latitude', 'longitude'].forEach(function (k) {
          dom[k].value = g[k] === undefined || g[k] === null ? '' : String(g[k]);
        });
        dom.alerts.checked = g.alerts !== false;
        dom.units.value = g.units || '';
        UNITS.forEach(function (u) { dom[u[0]].value = g[u[0]] || ''; });
        controls().forEach(function (n) { n.disabled = locked; });
        initial = values();
        dom.note.textContent = (data.sources.length ? '' : 'There is no weather source yet: add one under Sources first. ') +
          'A picture on graphics displays. Text displays and the text preview show the boxes below, or a few lines when there are none.';
        refresh();
      },
      collect: function () {
        var out = JSON.parse(JSON.stringify(g)), now = values();
        out.scene = 'weather';
        Object.keys(now).forEach(function (k) {
          var v = now[k];
          if (JSON.stringify(v) === JSON.stringify(initial[k])) return;
          if (v === '' || (Array.isArray(v) && !v.length) || DEFAULTS[k] === v || (k === 'alerts' && v)) delete out[k];
          else out[k] = NUMBERS.indexOf(k) >= 0 ? Number(v) : v;
        });
        if (!out.source && now.source) out.source = now.source;
        return out;
      },
    };
  }
  window.TTYWeatherPage = { create: create };
})();
