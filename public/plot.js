/* Draws the figure for a problem from a short list of plotting instructions.

   The models never draw anything themselves. They write lines such as

       范围 x -3 5
       函数 x^3-3x^2-9x+2
       曲线 x^2/4+y^2/3=1
       点 1 0 F
       线段 0 0 2 1
       解 点 -1 7 极大值点        ("解" marks something found by solving; drawn in blue)

   and this file computes every curve from its formula, so a plotted curve is
   always the real one. Lines that do not parse are skipped.

   No DOM is used: TutorPlot.build(lines) returns SVG markup as a string, which
   also makes it testable with plain node (tests/test_plot.js). */
(function (root) {
  'use strict';

  var FUNCTIONS = {
    sqrt: Math.sqrt, sin: Math.sin, cos: Math.cos, tan: Math.tan, exp: Math.exp, abs: Math.abs,
    ln: Math.log, log: Math.log, lg: function (v) { return Math.log(v) / Math.LN10; }
  };
  var CONSTANTS = { pi: Math.PI };
  var NAMES = ['sqrt', 'sin', 'cos', 'tan', 'exp', 'abs', 'log', 'lg', 'ln', 'pi'];

  // Fallback colours, written into the SVG. On the page, the plot-* classes let
  // the stylesheet replace them so the figure follows light and dark mode.
  var INK = '#1d1d1f';
  var SOLVED = '#0071e3';
  var GRID = '#e5e5ea';
  var FAINT = '#86868b';

  // ------------------------------------------------------------- expressions

  // Accept the ways a formula is commonly typed, including stray LaTeX.
  function normalize(text) {
    var s = String(text).replace(/\$/g, '');
    var before;
    do {
      before = s;
      s = s.replace(/\\d?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}/g, '(($1)/($2))');
    } while (s !== before);
    s = s.replace(/\\(?:left|right)/g, '').replace(/\\cdot|\\times/g, '*').replace(/\\div/g, '/');
    s = s.replace(/\\([a-zA-Z]+)/g, '$1');
    s = s.replace(/[{\[（]/g, '(').replace(/[}\]）]/g, ')');
    s = s.replace(/[−–—]/g, '-').replace(/[×·]/g, '*').replace(/÷/g, '/').replace(/π/g, 'pi');
    s = s.replace(/\*\*/g, '^').replace(/²/g, '^2').replace(/³/g, '^3');
    return s.replace(/\s+/g, '');
  }

  function tokenize(s) {
    var tokens = [];
    var i = 0;
    while (i < s.length) {
      var c = s[i];
      if (/[0-9.]/.test(c)) {
        var j = i + 1;
        while (j < s.length && /[0-9.]/.test(s[j])) { j++; }
        var value = Number(s.slice(i, j));
        if (!isFinite(value)) { throw new Error('bad number'); }
        tokens.push({ t: 'num', v: value });
        i = j;
      } else if (/[a-zA-Z]/.test(c)) {
        var rest = s.slice(i).toLowerCase();
        var name = null;
        for (var k = 0; k < NAMES.length; k++) {
          if (rest.indexOf(NAMES[k]) === 0) { name = NAMES[k]; break; }
        }
        if (name) {
          tokens.push({ t: FUNCTIONS[name] ? 'fn' : 'const', v: name });
          i += name.length;
        } else {
          tokens.push({ t: 'var', v: c });
          i++;
        }
      } else if ('+-*/^()'.indexOf(c) !== -1) {
        tokens.push({ t: c });
        i++;
      } else {
        throw new Error('unexpected character ' + c);
      }
    }
    return tokens;
  }

  // Turns a formula into a function (x, y) -> number. `allowed` says which of
  // x and y may appear; any other letter (a parameter such as a or k) is an error.
  // Multiplication signs may be left out: 3x^2, 2(x+1), x sin(x).
  function parse(text, allowed) {
    var tokens = tokenize(normalize(text));
    var pos = 0;

    function take(type) {
      if (tokens[pos] && tokens[pos].t === type) { pos++; return true; }
      return false;
    }
    function startsAtom() {
      var tok = tokens[pos];
      return !!tok && (tok.t === 'num' || tok.t === 'var' || tok.t === 'fn' || tok.t === 'const' || tok.t === '(');
    }
    function expr() {
      var left = term();
      for (;;) {
        if (take('+')) { left = (function (a, b) { return function (x, y) { return a(x, y) + b(x, y); }; })(left, term()); }
        else if (take('-')) { left = (function (a, b) { return function (x, y) { return a(x, y) - b(x, y); }; })(left, term()); }
        else { return left; }
      }
    }
    function times(a, b) { return function (x, y) { return a(x, y) * b(x, y); }; }
    function term() {
      var left = unary();
      for (;;) {
        if (take('*')) { left = times(left, unary()); }
        else if (take('/')) { left = (function (a, b) { return function (x, y) { return a(x, y) / b(x, y); }; })(left, unary()); }
        else if (startsAtom()) { left = times(left, power()); }
        else { return left; }
      }
    }
    function unary() {
      if (take('-')) {
        var inner = unary();
        return function (x, y) { return -inner(x, y); };
      }
      if (take('+')) { return unary(); }
      return power();
    }
    function power() {
      var base = atom();
      if (take('^')) {
        var exponent = unary();
        return function (x, y) { return Math.pow(base(x, y), exponent(x, y)); };
      }
      return base;
    }
    function atom() {
      var tok = tokens[pos++];
      if (!tok) { throw new Error('formula ends too soon'); }
      if (tok.t === 'num') { return function () { return tok.v; }; }
      if (tok.t === 'const') { return function () { return CONSTANTS[tok.v]; }; }
      if (tok.t === 'var') {
        if (tok.v === 'x' && allowed.x) { return function (x) { return x; }; }
        if (tok.v === 'y' && allowed.y) { return function (x, y) { return y; }; }
        if (tok.v === 'e') { return function () { return Math.E; }; }
        throw new Error('unknown letter ' + tok.v);
      }
      if (tok.t === 'fn') {
        var f = FUNCTIONS[tok.v];
        var arg;
        if (take('(')) {
          arg = expr();
          if (!take(')')) { throw new Error('missing )'); }
        } else {
          arg = power();
        }
        return function (x, y) { return f(arg(x, y)); };
      }
      if (tok.t === '(') {
        var inside = expr();
        if (!take(')')) { throw new Error('missing )'); }
        return inside;
      }
      throw new Error('unexpected ' + tok.t);
    }

    var result = expr();
    if (pos !== tokens.length) { throw new Error('unexpected ' + tokens[pos].t); }
    return result;
  }

  function constant(text) {
    var value = parse(text, {})();
    if (!isFinite(value)) { throw new Error('not a number'); }
    return value;
  }

  // ------------------------------------------------------------ instructions

  function parseLines(lines) {
    var scene = { xRange: null, yRange: null, items: [], skipped: 0 };
    (lines || []).forEach(function (raw) {
      var line = String(raw).trim();
      var derived = false;
      var mark = /^解[\s:：]*/.exec(line);
      if (mark) { derived = true; line = line.slice(mark[0].length); }
      var gap = line.search(/\s/);
      if (gap === -1) { scene.skipped++; return; }
      var keyword = line.slice(0, gap);
      var rest = line.slice(gap + 1).trim();
      try {
        if (keyword === '范围') {
          var parts = rest.split(/\s+/);
          var low = constant(parts[1]);
          var high = constant(parts[2]);
          if (!(high > low)) { throw new Error('empty range'); }
          if (parts[0] === 'x') { scene.xRange = [low, high]; }
          else if (parts[0] === 'y') { scene.yRange = [low, high]; }
          else { throw new Error('unknown axis'); }
        } else if (keyword === '函数') {
          var body = rest.replace(/^(y|f\(x\)|g\(x\))\s*=/, '');
          scene.items.push({ kind: 'function', f: parse(body, { x: true }), derived: derived });
        } else if (keyword === '曲线') {
          var sides = rest.split('=');
          if (sides.length > 2) { throw new Error('too many = signs'); }
          var lhs = parse(sides[0], { x: true, y: true });
          var rhs = sides.length === 2 ? parse(sides[1], { x: true, y: true }) : function () { return 0; };
          scene.items.push({ kind: 'curve', f: (function (a, b) { return function (x, y) { return a(x, y) - b(x, y); }; })(lhs, rhs), derived: derived });
        } else if (keyword === '点') {
          var pair = /^\(([^,，]+)[,，]([^)]+)\)\s*(.*)$/.exec(rest.replace(/（/g, '(').replace(/）/g, ')'));
          var words = pair ? [pair[1], pair[2]].concat(pair[3] ? [pair[3]] : []) : rest.split(/\s+/);
          if (words.length < 2) { throw new Error('a point needs two coordinates'); }
          scene.items.push({ kind: 'point', x: constant(words[0]), y: constant(words[1]), label: words.slice(2).join(' '), derived: derived });
        } else if (keyword === '线段') {
          var nums = rest.split(/\s+/).map(constant);
          if (nums.length < 4) { throw new Error('a segment needs four numbers'); }
          scene.items.push({ kind: 'segment', x1: nums[0], y1: nums[1], x2: nums[2], y2: nums[3], derived: derived });
        } else {
          scene.skipped++;
        }
      } catch (e) {
        scene.skipped++;
      }
    });
    return scene;
  }

  // ----------------------------------------------------------------- drawing

  function niceStep(span, target) {
    var rough = span / target;
    var power = Math.pow(10, Math.floor(Math.log(rough) / Math.LN10));
    var unit = rough / power;
    return (unit < 1.5 ? 1 : unit < 3.5 ? 2 : unit < 7.5 ? 5 : 10) * power;
  }

  function label(value, step) {
    var decimals = Math.max(0, -Math.floor(Math.log(step) / Math.LN10 + 1e-9));
    var text = value.toFixed(Math.min(decimals, 6));
    return Number(text) === 0 ? '0' : text;
  }

  function escapeXml(text) {
    return String(text).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function n1(value) { return (Math.round(value * 10) / 10).toString(); }

  // lines: instruction strings. options.showDerived (default true) draws the "解" lines.
  // Returns { svg, width, height, counts } or null when there is nothing to draw.
  function build(lines, options) {
    options = options || {};
    var scene = parseLines(lines);
    var items = scene.items.filter(function (item) { return options.showDerived !== false || !item.derived; });
    if (!items.length) { return null; }

    var anchors = [];
    items.forEach(function (item) {
      if (item.kind === 'point') { anchors.push([item.x, item.y]); }
      if (item.kind === 'segment') { anchors.push([item.x1, item.y1], [item.x2, item.y2]); }
    });
    var functions = items.filter(function (item) { return item.kind === 'function'; });
    var shapes = items.some(function (item) { return item.kind === 'curve' || item.kind === 'segment'; });

    var xr = scene.xRange;
    if (!xr) {
      if (anchors.length) {
        var xs = anchors.map(function (p) { return p[0]; });
        var lo = Math.min.apply(null, xs), hi = Math.max.apply(null, xs);
        var pad = Math.max((hi - lo) * 0.25, 1.5);
        xr = [lo - pad, hi + pad];
      } else {
        xr = [-5, 5];
      }
    }
    var xSpan = xr[1] - xr[0];

    var yr = scene.yRange;
    if (!yr) {
      if (functions.length && !shapes) {
        // Fit the curves, ignoring the extreme 2% at each end (a blow-up near an asymptote).
        var ys = [];
        functions.forEach(function (item) {
          for (var i = 0; i <= 240; i++) {
            var value = item.f(xr[0] + xSpan * i / 240, 0);
            if (isFinite(value)) { ys.push(value); }
          }
        });
        ys.sort(function (a, b) { return a - b; });
        var bottomY = ys.length ? ys[Math.floor(ys.length * 0.02)] : -5;
        var topY = ys.length ? ys[Math.ceil(ys.length * 0.98) - 1] : 5;
        anchors.forEach(function (p) { bottomY = Math.min(bottomY, p[1]); topY = Math.max(topY, p[1]); });
        if (topY - bottomY < 1e-9) { bottomY -= 1; topY += 1; }
        var margin = (topY - bottomY) * 0.08;
        yr = [bottomY - margin, topY + margin];
      } else {
        // Conics and segments need equal units on both axes, or a circle looks like an ellipse.
        var centre = anchors.length ? anchors.reduce(function (sum, p) { return sum + p[1]; }, 0) / anchors.length : 0;
        yr = [centre - xSpan * 0.375, centre + xSpan * 0.375];
      }
    }
    var ySpan = yr[1] - yr[0];

    var width = 440, left = 38, right = 14, top = 14, bottom = 26;
    var plotW = width - left - right;
    var plotH = shapes ? Math.max(170, Math.min(520, plotW * ySpan / xSpan)) : 300;
    var height = top + plotH + bottom;
    function X(x) { return left + (x - xr[0]) / xSpan * plotW; }
    function Y(y) { return top + (yr[1] - y) / ySpan * plotH; }

    var out = [];
    out.push('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' + width + ' ' + n1(height) + '" width="' + width + '" height="' + n1(height) +
      '" role="img" aria-label="题目的图像" font-size="11">');
    out.push('<defs><clipPath id="plot-area"><rect x="' + left + '" y="' + top + '" width="' + plotW + '" height="' + n1(plotH) + '"/></clipPath></defs>');

    // Grid and tick labels.
    var xStep = niceStep(xSpan, 7), yStep = niceStep(ySpan, shapes ? Math.max(3, Math.round(7 * plotH / plotW)) : 6);
    var grid = '', ticks = '';
    var v;
    for (v = Math.ceil(xr[0] / xStep - 1e-9) * xStep; v <= xr[1] + 1e-9; v += xStep) {
      grid += 'M' + n1(X(v)) + ' ' + top + 'V' + n1(top + plotH);
      ticks += '<text class="plot-faint" x="' + n1(X(v)) + '" y="' + n1(top + plotH + 15) + '" text-anchor="middle" fill="' + FAINT + '">' + label(v, xStep) + '</text>';
    }
    for (v = Math.ceil(yr[0] / yStep - 1e-9) * yStep; v <= yr[1] + 1e-9; v += yStep) {
      grid += 'M' + left + ' ' + n1(Y(v)) + 'H' + (left + plotW);
      ticks += '<text class="plot-faint" x="' + (left - 6) + '" y="' + n1(Y(v) + 4) + '" text-anchor="end" fill="' + FAINT + '">' + label(v, yStep) + '</text>';
    }
    out.push('<path class="plot-grid" d="' + grid + '" stroke="' + GRID + '" stroke-width="1" fill="none"/>');
    out.push('<rect class="plot-grid" x="' + left + '" y="' + top + '" width="' + plotW + '" height="' + n1(plotH) + '" fill="none" stroke="' + GRID + '"/>');

    // Axes through the origin, where it is in view.
    var axes = '';
    if (yr[0] < 0 && yr[1] > 0) {
      axes += 'M' + left + ' ' + n1(Y(0)) + 'H' + (left + plotW);
      ticks += '<text class="plot-ink-fill" x="' + (left + plotW - 4) + '" y="' + n1(Y(0) - 5) + '" text-anchor="end" font-style="italic" fill="' + INK + '">x</text>';
    }
    if (xr[0] < 0 && xr[1] > 0) {
      axes += 'M' + n1(X(0)) + ' ' + top + 'V' + n1(top + plotH);
      ticks += '<text class="plot-ink-fill" x="' + n1(X(0) + 6) + '" y="' + (top + 11) + '" font-style="italic" fill="' + INK + '">y</text>';
    }
    if (axes) { out.push('<path class="plot-axis" d="' + axes + '" stroke="' + FAINT + '" stroke-width="1" fill="none"/>'); }
    out.push(ticks);

    out.push('<g clip-path="url(#plot-area)" fill="none" stroke-linecap="round" stroke-linejoin="round">');
    var counts = { function: 0, curve: 0, point: 0, segment: 0, derived: 0, skipped: scene.skipped, curveSegments: 0 };

    items.forEach(function (item) {
      var colour = item.derived ? SOLVED : INK;
      var cls = item.derived ? 'plot-solved' : 'plot-ink';
      counts[item.kind]++;
      if (item.derived) { counts.derived++; }
      var d = '';
      if (item.kind === 'function') {
        var pen = false, lastY = 0;
        for (var i = 0; i <= 480; i++) {
          var x = xr[0] + xSpan * i / 480;
          var y = item.f(x, 0);
          if (!isFinite(y)) { pen = false; continue; }
          var py = Math.max(-3000, Math.min(3000, Y(y)));
          if (pen && Math.abs(py - lastY) > plotH * 1.5) { pen = false; }  // a jump across an asymptote
          d += (pen ? 'L' : 'M') + n1(X(x)) + ' ' + n1(py);
          pen = true;
          lastY = py;
        }
        if (d) { out.push('<path class="' + cls + '" d="' + d + '" stroke="' + colour + '" stroke-width="1.7"/>'); }
      } else if (item.kind === 'curve') {
        // Marching squares: find where the formula changes sign across a fine grid.
        var cols = 132, rows = Math.max(40, Math.round(cols * plotH / plotW));
        var values = [];
        for (var r = 0; r <= rows; r++) {
          var rowValues = [];
          var gy = yr[1] - ySpan * r / rows;
          for (var c = 0; c <= cols; c++) { rowValues.push(item.f(xr[0] + xSpan * c / cols, gy)); }
          values.push(rowValues);
        }
        var cellW = plotW / cols, cellH = plotH / rows;
        var cross = function (a, b) { return a / (a - b); };
        for (r = 0; r < rows; r++) {
          for (c = 0; c < cols; c++) {
            var tl = values[r][c], tr = values[r][c + 1], bl = values[r + 1][c], br = values[r + 1][c + 1];
            if (!isFinite(tl) || !isFinite(tr) || !isFinite(bl) || !isFinite(br)) { continue; }
            var edge = [];
            var x0 = left + c * cellW, y0 = top + r * cellH;
            if ((tl > 0) !== (tr > 0)) { edge.push([x0 + cellW * cross(tl, tr), y0]); }
            if ((tr > 0) !== (br > 0)) { edge.push([x0 + cellW, y0 + cellH * cross(tr, br)]); }
            if ((bl > 0) !== (br > 0)) { edge.push([x0 + cellW * cross(bl, br), y0 + cellH]); }
            if ((tl > 0) !== (bl > 0)) { edge.push([x0, y0 + cellH * cross(tl, bl)]); }
            for (var e = 0; e + 1 < edge.length; e += 2) {
              d += 'M' + n1(edge[e][0]) + ' ' + n1(edge[e][1]) + 'L' + n1(edge[e + 1][0]) + ' ' + n1(edge[e + 1][1]);
              counts.curveSegments++;
            }
          }
        }
        if (d) { out.push('<path class="' + cls + '" d="' + d + '" stroke="' + colour + '" stroke-width="1.7"/>'); }
      } else if (item.kind === 'segment') {
        out.push('<path class="' + cls + '" d="M' + n1(X(item.x1)) + ' ' + n1(Y(item.y1)) + 'L' + n1(X(item.x2)) + ' ' + n1(Y(item.y2)) +
          '" stroke="' + colour + '" stroke-width="1.5"' + (item.derived ? ' stroke-dasharray="5 4"' : '') + '/>');
      }
    });
    out.push('</g>');

    // Points and their labels go on top, unclipped so a label at the edge stays readable.
    items.forEach(function (item) {
      if (item.kind !== 'point') { return; }
      var px = X(item.x), py = Y(item.y);
      if (px < left - 1 || px > left + plotW + 1 || py < top - 1 || py > top + plotH + 1) { return; }
      var colour = item.derived ? SOLVED : INK;
      var cls = item.derived ? 'plot-solved-fill' : 'plot-ink-fill';
      out.push('<circle class="' + cls + '" cx="' + n1(px) + '" cy="' + n1(py) + '" r="3.4" fill="' + colour + '"/>');
      if (item.label) {
        var toLeft = px > left + plotW - 70;
        var below = py < top + 18;
        out.push('<text class="' + cls + ' plot-halo" x="' + n1(px + (toLeft ? -7 : 7)) + '" y="' + n1(py + (below ? 15 : -7)) + '" font-size="12" text-anchor="' +
          (toLeft ? 'end' : 'start') + '" fill="' + colour + '" stroke="#fff" stroke-width="3" paint-order="stroke">' + escapeXml(item.label) + '</text>');
      }
    });

    out.push('</svg>');
    return { svg: out.join(''), width: width, height: height, counts: counts };
  }

  var api = { build: build, parse: parse, parseLines: parseLines, normalize: normalize };
  root.TutorPlot = api;
  if (typeof module !== 'undefined' && module.exports) { module.exports = api; }
})(typeof window !== 'undefined' ? window : globalThis);
