// QA gate for sleep_pod_dashboard.html: static structure checks, plus the page's pure helpers (escaping, data
// freshness) executed in node. No browser, no visual QA.
// Usage: node test_dashboard.js [path/to/dashboard.html]
// Exit code 0 = all checks pass, 1 = at least one check failed.
'use strict';
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { execFileSync } = require('node:child_process');

const file = process.argv[2] || path.join(__dirname, 'sleep_pod_dashboard.html');
const html = fs.readFileSync(file, 'utf8');
const results = [];
const check = (name, ok, detail = '') => results.push({ name, ok, detail });
const lineOf = idx => html.slice(0, idx).split('\n').length;

// ---- 1. Scripts ---------------------------------------------------------
const scripts = [...html.matchAll(/<script([^>]*)>([\s\S]*?)<\/script>/g)]
  .map(m => ({ attrs: m[1], body: m[2], start: m.index, end: m.index + m[0].length }));

const importmap = scripts.find(s => /type=["']importmap["']/.test(s.attrs));
if (importmap) {
  try {
    const map = JSON.parse(importmap.body);
    const bad = Object.values(map.imports || {}).filter(u => !/@\d+\.\d+\.\d+/.test(u));
    check('importmap is valid JSON with pinned versions', bad.length === 0, bad.join(', '));
  } catch (e) { check('importmap is valid JSON with pinned versions', false, e.message); }
}

const inline = scripts.filter(s => !/\bsrc=/.test(s.attrs) && !/importmap/.test(s.attrs));
inline.forEach((s, i) => {
  const ext = /type=["']module["']/.test(s.attrs) ? '.mjs' : '.js';
  const tmp = path.join(os.tmpdir(), `qa_dashboard_script_${process.pid}_${i}${ext}`);
  fs.writeFileSync(tmp, s.body);
  try {
    execFileSync(process.execPath, ['--check', tmp], { stdio: 'pipe' });
    check(`inline script #${i} (line ${lineOf(s.start)}) parses`, true);
  } catch (e) {
    check(`inline script #${i} (line ${lineOf(s.start)}) parses`, false,
      String(e.stderr || e.message).split('\n').slice(0, 5).join(' | '));
  } finally { fs.rmSync(tmp, { force: true }); }
});

// ---- 2. IDs -------------------------------------------------------------
// Static markup = the document with script and style bodies removed.
let staticHtml = html;
for (const s of [...scripts].reverse()) staticHtml = staticHtml.slice(0, s.start) + staticHtml.slice(s.end);
staticHtml = staticHtml.replace(/<style[\s\S]*?<\/style>/g, '');
const idsIn = txt => [...txt.matchAll(/\bid=["']([^"'${}]+)["']/g)].map(m => m[1]);
const dupes = arr => [...new Set(arr.filter((x, i) => arr.indexOf(x) !== i))];

const staticIds = idsIn(staticHtml);
const staticDupes = dupes(staticIds);
check('no duplicate ids in static markup', staticDupes.length === 0, staticDupes.join(', '));

// Each template literal renders as one unit, so a repeated id inside one literal is a real bug.
// The same id in two alternative templates (e.g. the check-in forms) is allowed.
const tplDupes = [];
for (const s of inline) {
  for (const m of s.body.matchAll(/`((?:\\[\s\S]|[^`\\])*)`/g)) {
    const d = dupes(idsIn(m[1]));
    if (d.length) tplDupes.push(`line ${lineOf(s.start + m.index)}: ${d.join(',')}`);
  }
}
check('no duplicate ids inside a single template literal', tplDupes.length === 0, tplDupes.join(' ; '));

// A template id must not also exist in the static markup (both would be in the DOM at once).
const tplIds = new Set(inline.flatMap(s => idsIn(s.body)));
const clash = [...tplIds].filter(id => staticIds.includes(id));
check('template ids do not clash with static ids', clash.length === 0, clash.join(', '));

// Every literal id lookup in JS must resolve to an id defined somewhere in the file.
const allIds = new Set([...staticIds, ...tplIds,
  ...[...html.matchAll(/\.id\s*=\s*["']([^"']+)["']/g)].map(m => m[1])]);
const lookups = new Set(inline.flatMap(s =>
  [...s.body.matchAll(/(?:getElementById|\$)\(\s*["']([^"']+)["']\s*\)/g)].map(m => m[1])));
const missing = [...lookups].filter(id => !allIds.has(id));
check('every literal id lookup resolves to a defined id', missing.length === 0, missing.join(', '));

// label for= in static markup must point at a static id.
const badFor = [...staticHtml.matchAll(/<label[^>]*\bfor=["']([^"']+)["']/g)]
  .map(m => m[1]).filter(id => !staticIds.includes(id));
check('static <label for> targets exist', badFor.length === 0, badFor.join(', '));

// ---- 3. CSS (task 6 design acceptance) ---------------------------------
const cssBlocks = [...html.matchAll(/<style>([\s\S]*?)<\/style>/g)].map(m => m[1]);
const css = cssBlocks.join('\n').replace(/\/\*[\s\S]*?\*\//g, '');

// Small brace parser: collect selector rules keyed by their at-rule context.
const rules = []; // {ctx, sel, body}
(function parse(text, ctx) {
  let i = 0;
  while (i < text.length) {
    const open = text.indexOf('{', i);
    if (open < 0) break;
    const head = text.slice(i, open).trim();
    let depth = 1, j = open + 1;
    while (j < text.length && depth) { if (text[j] === '{') depth++; else if (text[j] === '}') depth--; j++; }
    const body = text.slice(open + 1, j - 1);
    if (head.startsWith('@media') || head.startsWith('@supports') || head.startsWith('@layer')) parse(body, ctx + head + ' ');
    else if (!head.startsWith('@')) rules.push({ ctx, sel: head.replace(/\s+/g, ' '), body });
    i = j;
  }
})(css, '');

const counts = new Map();
for (const r of rules) { const k = (r.ctx ? `[${r.ctx.trim()}] ` : '') + r.sel; counts.set(k, (counts.get(k) || 0) + 1); }
const dupSel = [...counts].filter(([, n]) => n > 1);
check('no duplicated CSS selector within the same @media context', dupSel.length === 0,
  `${dupSel.length} duplicated: ` + dupSel.slice(0, 12).map(([k, n]) => `${k} x${n}`).join(' | ') + (dupSel.length > 12 ? ' ...' : ''));

const rootCount = rules.filter(r => r.sel === ':root' && !r.ctx).length;
check('a single top-level :root token block', rootCount <= 1, `found ${rootCount}`);

const hexOutside = rules.filter(r => !/^:root\b/.test(r.sel) && !/data-theme/.test(r.sel))
  .flatMap(r => (r.body.match(/#[0-9a-fA-F]{3,8}\b/g) || []).map(h => `${r.sel}: ${h}`));
check('no raw hex colours outside token blocks', hexOutside.length === 0,
  `${hexOutside.length} found: ` + hexOutside.slice(0, 8).join(' | ') + (hexOutside.length > 8 ? ' ...' : ''));

const undefinedVars = (() => {
  const defined = new Set([...css.matchAll(/(--[\w-]+)\s*:/g)].map(m => m[1]));
  const used = new Set([...css.matchAll(/var\(\s*(--[\w-]+)\s*\)/g)].map(m => m[1])); // var() without fallback only
  return [...used].filter(v => !defined.has(v));
})();
check('every var(--token) without a fallback is defined', undefinedVars.length === 0, undefinedVars.join(', '));

// ---- 4. Page basics -----------------------------------------------------
check('viewport meta present', /<meta[^>]+name=["']viewport["']/.test(html));
check('html lang set', /<html[^>]+lang=["'][a-z]{2}/.test(html));
check('has a mobile breakpoint (<=767px)', /@media\s*\(max-width:\s*(?:7[0-6]\d|[1-6]\d\d)px\)/.test(css));

// ---- 5. Offline, stale data, escaping ----------------------------------
const moduleScripts = inline.filter(s => /type=["']module["']/.test(s.attrs));

// A static import makes the whole console wait on (and die with) a CDN fetch; three.js must load via import().
const staticImports = moduleScripts.flatMap(s => [...s.body.matchAll(/^\s*import\s+(?!\()[^;]*;/gm)]
  .map(m => `line ${lineOf(s.start + m.index)}: ${m[0].trim()}`));
check('no static import in module scripts (console runs without the CDN)', staticImports.length === 0, staticImports.join(' ; '));
check('three.js is loaded with dynamic import()', moduleScripts.some(s => /import\(\s*['"]three['"]\s*\)/.test(s.body)));

// Server strings must never be parsed as JS: no ${...} inside an inline on*="..." handler.
const inlineInterp = inline.flatMap(s => [...s.body.matchAll(/\son[a-z]+="[^"]*\$\{[^"]*"/g)]
  .map(m => `line ${lineOf(s.start + m.index)}: ${m[0].trim().slice(0, 80)}`));
check('no ${} interpolation inside inline event handlers', inlineInterp.length === 0, inlineInterp.join(' ; '));

// Before the profile arrives the page must not claim to be any one deployment.
const profilesPy = path.join(path.dirname(file), 'deployment_profiles.py');
if (fs.existsSync(profilesPy)) {
  const titles = [...fs.readFileSync(profilesPy, 'utf8').matchAll(/"console_title":\s*"([^"]+)"/g)].map(m => m[1]);
  const shown = [(html.match(/<title>([^<]*)<\/title>/) || [])[1] || '',
    (staticHtml.match(/id="brand-title">([^<]*)</) || [])[1] || ''];
  const named = titles.filter(t => shown.some(s => s.includes(t)));
  check('static title and brand name no deployment profile', titles.length > 0 && named.length === 0,
    titles.length ? named.join(', ') : 'no console_title found in deployment_profiles.py');
}

// The pure helpers run here for real: the block between the PURE markers must stay DOM-free.
const pureSrc = (html.match(/\/\* PURE:BEGIN[^\n]*\n([\s\S]*?)\/\* PURE:END \*\//) || [])[1];
if (!pureSrc) check('PURE:BEGIN/END block present', false);
else {
  const vm = require('node:vm');
  let pure = null;
  try { pure = vm.runInNewContext(`${pureSrc}\n;({ escHtml, dataFreshness, staleAgeText, STALE_AFTER_MS })`, {}); }
  catch (e) { check('pure block evaluates without a DOM', false, e.message); }
  if (pure) {
    const { escHtml, dataFreshness, staleAgeText, STALE_AFTER_MS } = pure;
    const attack = `x');alert(1);//"<img src=x onerror=alert(2)>&`;
    const out = escHtml(attack);
    check('escHtml leaves no raw & < > " \' in its output',
      !/[<>"']/.test(out) && !/&(?!amp;|lt;|gt;|quot;|#39;)/.test(out), out);
    check('escHtml round-trips through entity decoding', out
      .replace(/&#39;/g, "'").replace(/&quot;/g, '"').replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&amp;/g, '&') === attack);
    check('escHtml maps null/undefined to empty and stringifies numbers',
      escHtml(null) === '' && escHtml(undefined) === '' && escHtml(0) === '0');

    const t0 = 1_000_000, S = STALE_AFTER_MS;
    const cases = [
      ['no data yet, just under the limit: not stale', dataFreshness(t0 + S - 1, null, t0), { stale: false, ageS: null }],
      ['no data ever, at the limit: stale', dataFreshness(t0 + S, null, t0), { stale: true, ageS: null }],
      ['last ok just under the limit: fresh', dataFreshness(t0 + 5000 + S - 1, t0 + 5000, t0), { stale: false, ageS: Math.floor((S - 1) / 1000) }],
      ['last ok at the limit: stale', dataFreshness(t0 + 5000 + S, t0 + 5000, t0), { stale: true, ageS: S / 1000 }],
      ['hung request, 60 s with no success: stale, age 60', dataFreshness(t0 + 60_000, t0, t0), { stale: true, ageS: 60 }],
      ['clock stepped backwards: fresh, age 0', dataFreshness(t0, t0 + 2000, t0), { stale: false, ageS: 0 }],
    ];
    for (const [name, got, want] of cases)
      check(`dataFreshness: ${name}`, got.stale === want.stale && got.ageS === want.ageS, JSON.stringify(got));
    check('stale limit is a few missed 1 s polls (2-10 s)', S >= 2000 && S <= 10000, String(S));
    check('staleAgeText names the age in seconds, then minutes, and the never-connected case',
      staleAgeText(7).includes('7 วินาที') && staleAgeText(125).includes('2 นาที') && !/\d/.test(staleAgeText(null)),
      [staleAgeText(7), staleAgeText(125), staleAgeText(null)].join(' | '));
  }
}

// ---- Report -------------------------------------------------------------
let failed = 0;
for (const r of results) {
  if (!r.ok) failed++;
  console.log(`${r.ok ? 'PASS' : 'FAIL'}  ${r.name}${r.ok || !r.detail ? '' : '\n      ' + r.detail}`);
}
console.log(`\n${results.length - failed}/${results.length} checks passed (${path.basename(file)}; no browser, no visual QA)`);
process.exit(failed ? 1 : 0);
