/* The page editor's layout rules (issue #15), the same code step for step as src/ttywall/core/pagelayout.py (solve,
   _resolve, _steal, _swap, compact). The browser uses it for the live view of a drag, the server decides at the end;
   tests/fixtures/pagelayout_vectors.json runs through both. Boxes are [x, y, w, h] in grid cells. */
(function (root) {
  'use strict';
  var DIRS = ['down', 'right', 'left', 'up'], EDGE_DIR = { e: 'right', w: 'left', s: 'down', n: 'up' };

  function copy(at) { return at.map(function (a) { return a.slice(); }); }
  function overlaps(a, b) { return a[0] < b[0] + b[2] && b[0] < a[0] + a[2] && a[1] < b[1] + b[3] && b[1] < a[1] + a[3]; }
  function inGrid(a, gc, gr) { return a[2] >= 1 && a[3] >= 1 && a[0] >= 0 && a[1] >= 0 && a[0] + a[2] <= gc && a[1] + a[3] <= gr; }

  function resolve(at, i, d, gc, gr, swap) {
    at = copy(at);
    var queue = [i];
    while (queue.length) {
      var m = queue.shift();
      for (var j = 0; j < at.length; j++) {
        if (j === m || !overlaps(at[m], at[j])) continue;
        if (j === i) return null;
        if (swap && m === i) {   // a box hit by the dragged one first tries the free space on its other side
          var c = at[j].slice();
          if (d === 'down') c[1] = at[i][1] - c[3];
          else if (d === 'right') c[0] = at[i][0] - c[2];
          else if (d === 'left') c[0] = at[i][0] + at[i][2];
          else c[1] = at[i][1] + at[i][3];
          if (c[0] >= 0 && c[1] >= 0 && c[0] + c[2] <= gc && c[1] + c[3] <= gr &&
              !at.some(function (o, k) { return k !== j && overlaps(c, o); })) { at[j] = c; continue; }
        }
        if (d === 'down') at[j][1] = at[m][1] + at[m][3];
        else if (d === 'right') at[j][0] = at[m][0] + at[m][2];
        else if (d === 'left') at[j][0] = at[m][0] - at[j][2];
        else at[j][1] = at[m][1] - at[j][3];
        if (at[j][0] < 0 || at[j][1] < 0 || at[j][0] + at[j][2] > gc || at[j][1] + at[j][3] > gr) return null;
        queue.push(j);
      }
    }
    return at;
  }

  function shrunk(a, b, d, mn) {
    b = b.slice();
    if (d === 'right' && b[0] >= a[0]) { var nx = a[0] + a[2]; b[2] = b[0] + b[2] - nx; b[0] = nx; }
    else if (d === 'left' && b[0] + b[2] <= a[0] + a[2]) b[2] = a[0] - b[0];
    else if (d === 'down' && b[1] >= a[1]) { var ny = a[1] + a[3]; b[3] = b[1] + b[3] - ny; b[1] = ny; }
    else if (d === 'up' && b[1] + b[3] <= a[1] + a[3]) b[3] = a[1] - b[1];
    else return null;
    if (b[2] < Math.max(1, mn[0]) || b[3] < Math.max(1, mn[1])) return null;
    return b;
  }

  // each box in the way gives up space in the first direction of dirs that works for it (a corner drag has two)
  function steal(at, mins, i, dirs) {
    at = copy(at);
    var a = at[i];
    for (var j = 0; j < at.length; j++) {
      if (j === i || !overlaps(a, at[j])) continue;
      var got = null;
      for (var k = 0; k < dirs.length && !got; k++) got = shrunk(a, at[j], dirs[k], mins[j]);
      if (!got) return null;
      at[j] = got;
    }
    return at;
  }

  function swapBoxes(at, i, a, gc, gr) {
    for (var j = 0; j < at.length; j++) {
      var b = at[j];
      if (j === i || !(2 * b[0] <= 2 * a[0] + a[2] && 2 * a[0] + a[2] < 2 * (b[0] + b[2]) &&
                       2 * b[1] <= 2 * a[1] + a[3] && 2 * a[1] + a[3] < 2 * (b[1] + b[3]))) continue;
      var out = copy(at);
      out[i] = [b[0], b[1], a[2], a[3]];
      out[j] = [at[i][0], at[i][1], b[2], b[3]];
      if (!inGrid(out[i], gc, gr) || !inGrid(out[j], gc, gr)) return null;
      for (var p = 0; p < out.length; p++) {
        if (p !== i && overlaps(out[i], out[p])) return null;
        if (p !== j && p !== i && overlaps(out[j], out[p])) return null;
      }
      return out;
    }
    return null;
  }

  function compact(at, fixed) {
    at = copy(at); fixed = fixed || [];
    var order = at.map(function (a, k) { return k; }).sort(function (p, q) { return (at[p][1] - at[q][1]) || (at[p][0] - at[q][0]) || (p - q); });
    order.forEach(function (k) {
      if (fixed.indexOf(k) >= 0) return;
      while (at[k][1] > 0) {
        var up = [at[k][0], at[k][1] - 1, at[k][2], at[k][3]], hit = false;
        for (var j = 0; j < at.length; j++) if (j !== k && overlaps(up, at[j])) { hit = true; break; }
        if (hit) break;
        at[k][1]--;
      }
    });
    return at;
  }

  // opt: { edge: 'se', direction: 'auto', gravity: true, shrinkOk: false }
  function solve(at, mins, i, a, gc, gr, opt) {
    opt = opt || {};
    var edge = opt.edge || '', direction = opt.direction || 'auto', gravity = opt.gravity !== false, cur = at[i];
    if (!inGrid(a, gc, gr)) return null;
    if (!opt.shrinkOk && ((a[2] < mins[i][0] && a[2] < cur[2]) || (a[3] < mins[i][1] && a[3] < cur[3]))) return null;
    var dx = a[0] - cur[0], dy = a[1] - cur[1], dw = a[2] - cur[2], dh = a[3] - cur[3], move = dw === 0 && dh === 0;
    var base = copy(at); base[i] = a.slice();
    var forced = DIRS.indexOf(direction) >= 0, steals = [], pre, rest = [];
    function others(list) { return DIRS.filter(function (d) { return list.indexOf(d) < 0; }); }
    if (forced) pre = [direction];
    else if (edge && !move) {
      var horiz = ['e', 'w'].filter(function (c) { return edge.indexOf(c) >= 0; }).map(function (c) { return EDGE_DIR[c]; });
      var vert = ['s', 'n'].filter(function (c) { return edge.indexOf(c) >= 0; }).map(function (c) { return EDGE_DIR[c]; });
      steals = Math.abs(dw) >= Math.abs(dh) ? horiz.concat(vert) : vert.concat(horiz);
      pre = steals; rest = others(steals);
    } else {
      var primary = (Math.abs(dx) + Math.abs(dw) > Math.abs(dy) + Math.abs(dh)) ? (dx < 0 ? 'left' : 'right') : 'down';
      pre = [primary].concat(others([primary]));
    }
    function fin(got) { return gravity ? compact(got) : got; }
    var got, k;
    for (k = 0; k < pre.length; k++) if ((got = resolve(base, i, pre[k], gc, gr, move))) return fin(got);
    for (k = 0; k < steals.length; k++) if ((got = steal(base, mins, i, [steals[k]]))) return fin(got);
    if (steals.length > 1 && (got = steal(base, mins, i, steals))) return fin(got);
    for (k = 0; k < rest.length; k++) if ((got = resolve(base, i, rest[k], gc, gr, move))) return fin(got);
    if (move && !forced && (got = swapBoxes(at, i, a, gc, gr))) return fin(got);
    return null;
  }

  var api = { solve: solve, resolve: resolve, compact: compact, overlaps: overlaps, inGrid: inGrid };
  if (typeof module === 'object' && module.exports) module.exports = api; else root.PageLayout = api;
})(typeof window !== 'undefined' ? window : this);
