#!/usr/bin/env node
/* Checks for the figure plotter (public/plot.js). Needs only node:

       node tests/test_plot.js
*/
'use strict';
const path = require('path');
const plot = require(path.join(__dirname, '..', 'public', 'plot.js'));

let checks = 0;
function check(condition, label) {
  checks++;
  if (!condition) { console.log('FAIL  ' + label); process.exit(1); }
  console.log('ok    ' + label);
}
const near = (a, b, eps) => Math.abs(a - b) < (eps || 1e-9);
const fx = (text) => plot.parse(text, { x: true });
const fxy = (text) => plot.parse(text, { x: true, y: true });
const fails = (fn) => { try { fn(); return false; } catch (e) { return true; } };

// --- formulas
check(near(fx('x^3-3x^2-9x+2')(-1), 7) && near(fx('x^3-3x^2-9x+2')(2), -20), 'a polynomial with the multiplication signs left out');
check(near(fx('-x^2')(3), -9) && near(fx('2^-x')(1), 0.5) && near(fx('(x+1)(x-3)')(2), -3), 'signs, powers and bracketed products');
check(near(fx('1/2x')(4), 2) && near(fx('x^2x')(2), 8), 'left-to-right division and a power followed by a factor');
check(near(fx('ln x - x/e')(Math.E), 0) && near(fx('lg(100x)')(1), 2) && near(fx('e^x')(1), Math.E), 'ln, lg and e');
check(near(fx('2sin(x)+cos(2x)')(Math.PI / 2), 1) && near(fx('sqrt(x)')(9), 3) && near(fx('abs(x-2)')(-1), 3), 'trigonometry, sqrt and abs');
check(near(fx('x sin x')(Math.PI / 2), Math.PI / 2) && near(fx('pi x')(2), 2 * Math.PI), 'a function applied without brackets, and pi');
check(near(fx('$\\dfrac{x^2}{4}+\\sqrt{x}$')(4), 6) && near(fx('x² − 3×x')(5), 10) && near(fx('\\frac{1}{x}')(4), 0.25), 'stray LaTeX and typographic symbols are tolerated');
check(near(fxy('x^2/4+y^2/3')(2, 0), 1) && near(fxy('xy')(3, 4), 12), 'two variables');
check(fails(() => fx('a x^2')) && fails(() => fx('x+')) && fails(() => fx('(x+1')) && fails(() => fx('y')), 'parameters, unfinished formulas and a stray y are rejected');

// --- instructions
let scene = plot.parseLines(['范围 x -3 5', '范围 y -30 12', '函数 y=x^3-3x^2-9x+2', '曲线 x^2/4+y^2/3=1', '点 1 0 F',
  '点 (sqrt(3)/2, 1/2) P', '线段 0 0 2 1', '解 点 -1 7 极大值点', '解：函数 2x+1', '函数 a x', '画个图', '范围 x 5 1']);
check(scene.xRange[0] === -3 && scene.xRange[1] === 5 && scene.yRange[1] === 12, 'ranges are read; an empty range is ignored');
check(scene.items.length === 7 && scene.skipped === 3, 'lines that do not parse are skipped, the rest are kept');
check(scene.items.filter((i) => i.derived).length === 2 && scene.items[2].label === 'F' && near(scene.items[3].x, Math.sqrt(3) / 2)
  && scene.items[3].label === 'P', 'derived lines are marked; a point may be written as a pair, with formulas for coordinates');

// --- drawing
let figure = plot.build(['范围 x -3 5', '函数 x^3-3x^2-9x+2', '解 点 -1 7 极大值点', '解 点 3 -25 极小值点']);
check(figure && figure.svg.startsWith('<svg') && figure.svg.endsWith('</svg>') && figure.counts.function === 1 && figure.counts.point === 2,
  'a cubic with its two extrema');
check(figure.svg.includes('极大值点') && figure.svg.includes('plot-solved-fill') && figure.svg.includes('#0071e3'), 'solved points are labelled and drawn in the accent colour');
let hidden = plot.build(['范围 x -3 5', '函数 x^3-3x^2-9x+2', '解 点 -1 7 极大值点'], { showDerived: false });
check(hidden.counts.point === 0 && !hidden.svg.includes('极大值点'), 'derived items can be left out');
check(plot.build(['解 点 -1 7'], { showDerived: false }) === null && plot.build([]) === null && plot.build(['无']) === null, 'nothing to draw gives null');

// A circle must come out round: equal units on both axes, and points on the curve.
let circle = plot.build(['范围 x -2 2', '曲线 x^2+y^2=1']);
const match = /viewBox="0 0 (\d+) ([\d.]+)"/.exec(circle.svg);
const plotW = 440 - 38 - 14, plotH = Number(match[2]) - 14 - 26;
check(near(plotW / 4, plotH / 3, 0.5), 'a conic gets equal units on both axes');
const d = / d="(M[^"]+)" stroke="#1d1d1f" stroke-width="1.7"/.exec(circle.svg)[1];
const pts = d.split('M').filter(Boolean).map((s) => s.split('L')[0].split(' ').map(Number));
const worst = Math.max(...pts.map(([px, py]) => {
  const x = -2 + (px - 38) / plotW * 4, y = 1.5 - (py - 14) / plotH * 3;
  return Math.abs(Math.hypot(x, y) - 1);
}));
check(circle.counts.curveSegments > 100 && worst < 0.01, 'the traced circle lies on x^2+y^2=1 (worst error ' + worst.toFixed(4) + ')');

let ellipse = plot.build(['范围 x -3 3', '曲线 x^2/4+y^2/3=1', '曲线 y=x-1', '点 1 0 F', '解 线段 -0.686 -1.686 1.829 0.829']);
check(ellipse.counts.curve === 2 && ellipse.counts.segment === 1 && ellipse.svg.includes('stroke-dasharray'), 'an ellipse, a line and a derived chord');
let hyperbola = plot.build(['范围 x -4 4', '函数 1/x']);
check(hyperbola && (hyperbola.svg.match(/M/g) || []).length > 3 && !hyperbola.svg.includes('NaN') && !hyperbola.svg.includes('Infinity'),
  'a curve with an asymptote is drawn in separate branches');
check(plot.build(['点 1 2 <b>A</b>']).svg.includes('&lt;b&gt;A&lt;/b&gt;'), 'labels are escaped');

// Descriptions exactly as the live models wrote them (2026-12-05).
let liveEllipse = plot.build(['范围 x -3 3', '范围 y -2 2', '曲线 x^2/4+y^2/3=1', '函数 x-1', '点 1 0 F',
  '点 (4+6sqrt(2))/7 (-3+6sqrt(2))/7 A', '点 (4-6sqrt(2))/7 (-3-6sqrt(2))/7 B',
  '线段 (4+6sqrt(2))/7 (-3+6sqrt(2))/7 (4-6sqrt(2))/7 (-3-6sqrt(2))/7']);
check(liveEllipse.counts.skipped === 0 && liveEllipse.counts.point === 3 && liveEllipse.counts.segment === 1,
  'a real solver description (formula coordinates, 6sqrt(2)) is read completely');
let liveCircle = plot.build(['范围 x -3 3', '范围 y -3 3', '曲线 x^2+y^2=4', '解 曲线 y=x+sqrt(2)', '解 曲线 y=x+2sqrt(2)', '解 曲线 y=x-2sqrt(2)']);
check(liveCircle.counts.skipped === 0 && liveCircle.counts.curve === 4 && liveCircle.counts.derived === 3, 'a real circle-and-lines description is read completely');

console.log('\nAll ' + checks + ' plot checks passed.');
