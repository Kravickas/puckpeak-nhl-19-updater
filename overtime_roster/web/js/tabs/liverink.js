// The rink: a top-down SVG with the players as dots, drawn from frames (positions in decimetres: X across the rink, Z
// along it, centre (0, 0); (400, 400) is an empty slot). Used by the Live view (one row per live match of the Online
// card, the server's frames delayed a little so the next position is always there to move towards; ported from the
// owner's Faceoff app, web/js/app.js) and by the replays (replay.js). Every server value goes in as text or as a number.
import { html, cls, useEffect, useRef, useState } from '../lib.js';
import { call } from '../bridge.js';

const POLL_MS = 1000;            // the live frames: at most once a second, only while the Live view shows
const DELAY_MIN = 800, DELAY_MAX = 6000, LAG_EXTRA = 1300;   // playback delay: the newest arrival lag + one poll + 0.3 s
const STALE_MS = 4000;           // no new frames for this long: the rink dims
const GOAL_MS = 5000;            // a goal flash: the scoring net lights and the label shows for this long
const JUMP_DM = 100, JUMP_SPEED = 0.6;   // more than 10 m and faster than 60 m/s (dm a ms): a faceoff reset, not movement
const CARRY_DM = 15;             // 1.03 step 3: the skater nearest the puck, within 1.5 m, wears the white ring
const OFF = 400;
const KEEP_MS = 15000;           // frames kept in a live rink
const LIVE_WINDOW_MS = 20000;    // the store's /live keeps the last 20 s: a game quiet longer does not set `since`
const SLOTS = 7;                 // pair 0 goalie, 1-5 skaters, 6 extra attacker
export const LIVE_MAX = 20;      // live rows with frames (the app asks the store for at most 20 ids: LIVE_FRAMES_IDS)
const LOCAL_ID = 'local';        // U7: this PC's offline game (mp_local_live), never a server match id

// feet on the rink drawing (viewBox -1 -1 202 87): Z along (left to right), X up the screen (positive X at the top)
export const ftX = (z) => 100 + z / 3.048;
export const ftY = (x) => 42.5 - x / 3.048;

export function periodLabel(n) {
  if (typeof n !== 'number' || n < 1) return '';
  return n >= 4 ? 'OT' : `P${n}`;
}
// the period as the match rows say it (history_view.period_name): 1st, 2nd, 3rd, OT, 2OT
export function periodName(n) {
  if (!Number.isInteger(n) || n < 1) return '';
  return ({ 1: '1st', 2: '2nd', 3: '3rd', 4: 'OT' })[n] || `${n - 3}OT`;
}
export function clockLabel(sec) {
  if (typeof sec !== 'number' || sec < 0) return '';
  return `${Math.floor(sec / 60)}:${String(Math.floor(sec % 60)).padStart(2, '0')}`;
}
export function headText(teams, score, period, clock) {
  const [a, b] = teams && teams.length === 2 ? teams : ['Home', 'Away'];
  const s = score && score.length === 2 ? `${score[0]}–${score[1]}` : 'vs';
  return [`${a} ${s} ${b}`, periodLabel(period), clockLabel(clock)].filter(Boolean).join(' · ');
}

// --- U8: the clubs' colours and the pause screen's stats --------------------------------------------------------------
// (owner 2026-12-13: "show the dots per team colors and show club icons on the live rinks"; "we need all these stats")

function hexRgb(hex) {
  const n = parseInt(String(hex || '').slice(1, 7), 16);
  return Number.isFinite(n) && /^#[0-9a-fA-F]{6}$/.test(String(hex)) ? [n >> 16, (n >> 8) & 255, n & 255] : null;
}
const luma = ([r, g, b]) => 0.299 * r + 0.587 * g + 0.114 * b;
// two dots told apart at a glance (110: over every pair of the default roster only LA-Vegas falls back to Home/Away)
const near = (a, b) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]) < 110;

// a club colour as a dot on the dark ice: its hue, lightness held between 45 % and 85 %, saturation at most 85 %;
// an all but colourless one is grey, or white when it is dark (black, charcoal: the away jersey's white)
function dotTone(rgb) {
  const [r, g, b] = rgb.map((v) => v / 255);
  const max = Math.max(r, g, b), min = Math.min(r, g, b), d = max - min;
  if (d < 0.1) {
    const v = (max + min) / 2 < 0.35 ? 217 : Math.round(Math.min(0.85, Math.max(0.45, (max + min) / 2)) * 255);
    return [v, v, v];
  }
  let h = 0;
  if (d) h = max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
  const l0 = (max + min) / 2;
  const s0 = d ? d / (1 - Math.abs(2 * l0 - 1)) : 0;
  const l = Math.min(0.85, Math.max(0.45, l0)), s = Math.min(0.85, s0);
  const c = (1 - Math.abs(2 * l - 1)) * s, x = c * (1 - Math.abs((h % 2 + 2) % 2 - 1)), m = l - c / 2;
  const k = Math.floor(((h % 6) + 6) % 6);
  const [a, bb, cc] = [[c, x, 0], [x, c, 0], [0, c, x], [0, x, c], [x, 0, c], [c, 0, x]][k];
  return [a, bb, cc].map((v) => Math.round((v + m) * 255));
}
const rgbHex = (rgb) => '#' + rgb.map((v) => v.toString(16).padStart(2, '0')).join('').toUpperCase();

// the two clubs' look on a live rink, from the open roster's colours ({code: [primary, secondary, ...]}): each side's
// dot colour (its primary; a clash with the other side's takes away's, then home's, second colour; still a clash: no
// dot colours, the rink's Home and Away ones) and its badge (primary fill, the second colour as ink when it shows on
// it, else white or black). null when a team or its colours are not known: no badges, the Home and Away colours.
export function clubLook(teams, colours) {
  if (!Array.isArray(teams) || teams.length !== 2 || !colours) return null;
  const sides = teams.map((code) => {
    const c = Array.isArray(colours[code]) ? colours[code].map(hexRgb) : [];
    return c[0] ? { code, c } : null;
  });
  if (!sides[0] || !sides[1]) return null;
  const dots = sides.map((s) => s.c.filter(Boolean).slice(0, 2).map(dotTone));
  let [h, a] = [dots[0][0], dots[1][0]];
  if (near(h, a) && dots[1][1] && !near(h, dots[1][1])) a = dots[1][1];
  else if (near(h, a) && dots[0][1] && !near(dots[0][1], a)) h = dots[0][1];
  const clash = near(h, a);
  const badge = (s) => {
    const fill = s.c[0], ink = s.c[1] && Math.abs(luma(s.c[1]) - luma(fill)) >= 60 ? s.c[1]
      : (luma(fill) > 150 ? [8, 10, 12] : [255, 255, 255]);
    return { code: s.code, fill: rgbHex(fill), ink: rgbHex(ink) };
  };
  return { home: { dot: clash ? null : rgbHex(h), ...badge(sides[0]) },
    away: { dot: clash ? null : rgbHex(a), ...badge(sides[1]) } };
}

// a [home, away] pair of counts the page can show (whole, not negative), else null
function pair(v) {
  return Array.isArray(v) && v.length === 2 && v.every((n) => Number.isInteger(n) && n >= 0) ? v : null;
}
export const STAT_KEYS = ['shots', 'hits', 'passes', 'passes_done', 'faceoffs', 'attack', 'pim', 'pp_goals', 'pp_chances'];
const mmss = (s) => `${String(Math.floor(s / 60)).padStart(2, '0')}:${String(s % 60).padStart(2, '0')}`;
const share = (a, b) => (a + b ? a / (a + b) : 0.5);

// the stat cells of an open live row, in the pause screen's order, each only when the game gave it ([home, away];
// time on attack and penalty minutes in seconds). `name`: the first cell's label names the teams (no colours to tell)
export function statCells(info, name) {
  if (!info) return [];
  const g = (k) => pair(info[k]);
  const out = [];
  const add = (label, v, text, part) => out.push({ label, me: text(v[0]), them: text(v[1]), part: part ?? share(v[0], v[1]) });
  if (g('shots')) add('Total shots', g('shots'), String);
  if (g('hits')) add('Hits', g('hits'), String);
  if (g('attack')) add('Time on attack', g('attack'), mmss);
  if (g('passes') && g('passes_done') && g('passes_done').every((n, i) => n <= g('passes')[i])) {
    const pct = [0, 1].map((i) => (g('passes')[i] ? Math.round((100 * g('passes_done')[i]) / g('passes')[i]) : 0));
    add('Passing', pct, (n) => `${n}%`);
  }
  if (g('faceoffs')) add('Faceoffs won', g('faceoffs'), String);
  if (g('pim')) add('Penalty minutes', g('pim'), mmss);
  if (g('pp_goals') && g('pp_chances')) {
    out.push({ label: 'Powerplays', me: `${g('pp_goals')[0]} | ${g('pp_chances')[0]}`,
      them: `${g('pp_goals')[1]} | ${g('pp_chances')[1]}`, part: share(g('pp_goals')[0], g('pp_goals')[1]) });
  }
  if (out.length && name) out[0].label = `${out[0].label} ${name}`;
  return out;
}

// --- the drawing ----------------------------------------------------------------------------------------------------

function isEmpty(x, z) { return x === OFF && z === OFF; }

// the frame rows on either side of t and how far t is between them (rows sorted by ms; binary search)
export function frameAt(list, t) {
  if (!list.length) return null;
  const last = list.length - 1;
  if (t <= list[0][0]) return { a: list[0], b: list[0], f: 0 };
  if (t >= list[last][0]) return { a: list[last], b: list[last], f: 0 };
  let lo = 0, hi = last;
  while (hi - lo > 1) {
    const mid = (lo + hi) >> 1;
    if (list[mid][0] <= t) lo = mid; else hi = mid;
  }
  const a = list[lo], b = list[lo + 1];
  const span = b[0] - a[0];
  return { a, b, f: span > 0 ? (t - a[0]) / span : 0 };
}

// where a dot is between two frames: a jump (a faceoff reset) is not walked over
function between(ax, az, bx, bz, f, gap) {
  const dx = bx - ax, dz = bz - az, d = Math.hypot(dx, dz);
  if (d > JUMP_DM && d > JUMP_SPEED * Math.max(gap, 1)) return f < 1 ? [ax, az] : [bx, bz];
  return [ax + dx * f, az + dz * f];
}

function putDot(node, x, z) {
  node.setAttribute('cx', ftX(z).toFixed(2));
  node.setAttribute('cy', ftY(x).toFixed(2));
  node.setAttribute('visibility', 'visible');
}

// the drawing parts of a rink, found once in its DOM (see RinkSvg). `root` is the element that carries the goal and
// stale classes: the rink box, or a live row (then the goal label is the row's .lv-goal); head and msg may be absent.
export function bindRink(root) {
  if (!root) return null;
  const pick = (sel) => Array.from(root.querySelectorAll(sel));
  return {
    root,
    home: pick('.rk-home'),
    away: pick('.rk-away'),
    puck: root.querySelector('.rk-puck'),
    glow: root.querySelector('.rk-puck-glow'),
    ring: root.querySelector('.rk-hl'),       // the ring and halo around the skater who has the puck
    halo: root.querySelector('.rk-hl-glow'),
    nets: pick('.rk-net'),                 // [0] the -Z end (left), [1] the +Z end (right)
    badges: [root.querySelector('.rk-badge-h'), root.querySelector('.rk-badge-a')],   // U8: the live rows' only
    homeLeft: null,        // the end the home goalie was last seen at (the badges follow it)
    msg: root.querySelector('.lrink-msg, .lv-goal'),
    head: root.querySelector('.lrink-head'),
    carrier: null,         // the dot that wears the white ring now
    key: null,             // no state drawn yet: the first flashRink always writes the label (clears "Waiting")
  };
}

// one frame of positions: puck and skaters (frame rows [ms, home, away] / puck [ms, x, z]) at time t; the skater
// nearest the puck (within CARRY_DM) wears the white ring
export function placeRink(dom, puckRows, skaterRows, t) {
  const p = frameAt(puckRows, t);
  let puck = null;
  if (p) {
    puck = between(p.a[1], p.a[2], p.b[1], p.b[2], p.f, p.b[0] - p.a[0]);
    putDot(dom.puck, puck[0], puck[1]);
    if (dom.glow) putDot(dom.glow, puck[0], puck[1]);
  } else {
    dom.puck.setAttribute('visibility', 'hidden');
    if (dom.glow) dom.glow.setAttribute('visibility', 'hidden');
  }
  const s = frameAt(skaterRows, t);
  let near = null, nearD = CARRY_DM;
  [[dom.home, 1], [dom.away, 2]].forEach(([dots, side]) => {
    const a = s && s.a[side] ? s.a[side] : [];
    const b = s && s.b[side] ? s.b[side] : [];
    dots.forEach((dot, i) => {
      const k = 2 * i;
      if (k + 1 >= a.length || isEmpty(a[k], a[k + 1])) { dot.setAttribute('visibility', 'hidden'); return; }
      const ok = b.length > k + 1 && !isEmpty(b[k], b[k + 1]);
      const at = s.a !== s.b && ok
        ? between(a[k], a[k + 1], b[k], b[k + 1], s.f, s.b[0] - s.a[0])
        : [a[k], a[k + 1]];
      putDot(dot, at[0], at[1]);
      if (puck) {
        const d = Math.hypot(at[0] - puck[0], at[1] - puck[1]);
        if (d <= nearD) { near = dot; nearD = d; }
      }
    });
  });
  if (dom.carrier !== near) {
    if (dom.carrier) dom.carrier.classList.remove('rk-carrier');
    if (near) near.classList.add('rk-carrier');
    dom.carrier = near;
  }
  [dom.ring, dom.halo].forEach((c) => {
    if (!c) return;
    if (!near) { c.setAttribute('visibility', 'hidden'); return; }
    c.setAttribute('cx', near.getAttribute('cx'));
    c.setAttribute('cy', near.getAttribute('cy'));
    c.setAttribute('visibility', 'visible');
  });
}

// U8: each club's badge at the end its goalie defends (the ends change each period). The ends are taken only from both
// goalies in their own end zones on opposite sides, so a goalie at the bench, a pulled one or a reset never moves the
// badges; they show once that has been seen
const BADGE_X = [24, 176];
export function placeBadges(dom) {
  const [bh, ba] = dom.badges || [];
  if (!bh || !ba) return;
  const at = (g) => (g && g.getAttribute('visibility') === 'visible' ? Number(g.getAttribute('cx')) : NaN);
  const h = at(dom.home && dom.home[0]), a = at(dom.away && dom.away[0]);
  const left = (x) => x < 60, right = (x) => x > 140;        // inside an end zone (the blue lines at 64 and 136)
  let homeLeft = null;
  if (left(h) && right(a)) homeLeft = true;
  else if (right(h) && left(a)) homeLeft = false;
  if (homeLeft === null || homeLeft === dom.homeLeft) return;
  dom.homeLeft = homeLeft;
  bh.setAttribute('transform', `translate(${BADGE_X[homeLeft ? 0 : 1]} 42.5)`);
  ba.setAttribute('transform', `translate(${BADGE_X[homeLeft ? 1 : 0]} 42.5)`);
  bh.setAttribute('visibility', 'visible');
  ba.setAttribute('visibility', 'visible');
}

// the goal flash at t: the goals list ({at, side, net, team}; at in the same ms as t). The lit net and the label.
export function flashRink(dom, goals, t, na) {
  let g = null;
  for (const x of goals) if (x.at <= t && t - x.at < GOAL_MS) g = x;
  const key = g ? `${g.at}:${g.side}` : (na ? 'na' : '');
  if (dom.key === key) return;
  dom.key = key;
  dom.root.classList.toggle('goal', !!g);
  dom.nets.forEach((n, i) => n.classList.toggle('lit', !!g && g.net === i));
  if (!dom.msg) return;
  if (g) dom.msg.textContent = g.team ? `Goal · ${g.team}` : 'Goal';
  else dom.msg.textContent = na ? 'Not available' : '';
}

// --- the rink markup -----------------------------------------------------------------------------------------------

// a side's dots: slot 0 is the goalie (a ring), the rest filled; hidden until a frame puts them on the ice
function dotsMarkup(side) {
  return Array.from({ length: SLOTS }, (_, i) => html`<circle key=${side + i} r=${i === 0 ? 2.9 : 2.3}
    class=${cls(side === 'h' ? 'rk-home' : 'rk-away', i === 0 && 'rk-goalie')} visibility="hidden"/>`);
}

// a club badge on the ice (U8): a disc in the club's colour with its code, under the players; hidden until placed
function Badge({ side, b }) {
  return html`<g class=${cls('rk-badge', `rk-badge-${side}`, !b && 'off')} visibility="hidden" aria-hidden="true">
    <circle r="9" style=${b ? { fill: b.fill, stroke: b.ink } : undefined}/>
    <text y="2.1" style=${b ? { fill: b.ink } : undefined}>${b ? b.code : ''}</text></g>`;
}

// the rink drawing itself: ice, lines, nets, an overlay (the heat map) under the players, the puck with its glow.
// badges (the live rows): [home, away] club badges or nulls; the markup is there either way (bound once)
export function RinkSvg({ overlay, badges }) {
  return html`<svg viewBox="-1 -1 202 87" role="img" aria-label="Rink seen from above" class="lrink-svg">
    <rect x="0" y="0" width="200" height="85" rx="28" class="rk-ice"/>
    <line x1="100" y1="0" x2="100" y2="85" class="rk-red"/>
    <line x1="75" y1="0" x2="75" y2="85" class="rk-blue"/>
    <line x1="125" y1="0" x2="125" y2="85" class="rk-blue"/>
    <circle cx="100" cy="42.5" r="15" class="rk-ring"/>
    <circle cx="100" cy="42.5" r=".8" class="rk-dot"/>
    <line x1="11" y1="4.5" x2="11" y2="80.5" class="rk-goal"/>
    <line x1="189" y1="4.5" x2="189" y2="80.5" class="rk-goal"/>
    <path d="M11 36.5 A6 6 0 0 1 11 48.5 Z" class="rk-crease"/>
    <path d="M189 36.5 A6 6 0 0 0 189 48.5 Z" class="rk-crease"/>
    <rect x="7.7" y="39.5" width="3.3" height="6" class="rk-net"/>
    <rect x="189" y="39.5" width="3.3" height="6" class="rk-net"/>
    ${[20.5, 64.5].map((y) => html`<g key=${'fo' + y}>
      <circle cx="31" cy=${y} r="15" class="rk-ring"/><circle cx="31" cy=${y} r=".8" class="rk-dot"/>
      <circle cx="169" cy=${y} r="15" class="rk-ring"/><circle cx="169" cy=${y} r=".8" class="rk-dot"/>
      <circle cx="80" cy=${y} r=".8" class="rk-dot"/><circle cx="120" cy=${y} r=".8" class="rk-dot"/></g>`)}
    ${overlay ? html`<clipPath id="rk-ice-clip"><rect x="0" y="0" width="200" height="85" rx="28"/></clipPath>
      <g clip-path="url(#rk-ice-clip)">${overlay}</g>` : null}
    ${badges ? html`<${Badge} side="h" b=${badges[0]}/><${Badge} side="a" b=${badges[1]}/>` : null}
    <g class="rk-players">
      <circle r="3.4" class="rk-puck-glow" visibility="hidden"/>
      <circle r="6.2" class="rk-hl-glow" visibility="hidden"/>
      <circle r="4.3" class="rk-hl" visibility="hidden"/>
      ${dotsMarkup('h')}
      ${dotsMarkup('a')}
      <circle r="1.3" class="rk-puck" visibility="hidden"/>
    </g>
  </svg>`;
}

const KEYS_NOTE = 'ring: goalie · white ring: has the puck';

// the rink in a box with its head line, its message and the colour keys (the replay window).
// bare: only the box with the drawing (.lv-rink), for a replay inside a match row. idle: the empty rink with a word.
export function Rink({ player, overlay, idle, bare }) {
  const root = useRef(null);
  useEffect(() => {
    if (!player) return undefined;
    player.dom = bindRink(root.current);
    return () => { if (player.dom && player.dom.root === root.current) player.dom = null; };
  }, [player]);
  if (bare) {
    return html`<div class=${cls('lv-rink', idle && 'idle')} ref=${root}><${RinkSvg} overlay=${overlay}/>
      <div class="lrink-msg">${idle ? idle : ''}</div></div>`;
  }
  return html`<div class=${cls('lrink', idle && 'idle')} ref=${root}>
    <div class="lrink-head"></div>
    <${RinkSvg} overlay=${overlay}/>
    <div class="lrink-msg">${idle ? idle : ''}</div>
    <div class="lrink-keys"><i class="k-home"></i>Home <i class="k-away"></i>Away <span class="mp-note">${KEYS_NOTE}</span></div>
  </div>`;
}

// numbers side by side with a bar (the live Shots, a replay's box score): cells [{label, me, them, part}], `part` the
// left side's share (0-1) or null. tone: '' left is home (the rink's colours), 'flip' left is away, 'flat' not known.
export function StatCells({ cells, tone }) {
  if (!cells || !cells.length) return null;
  return html`<div class=${cls('lv-stats', tone)}>${cells.map((c) => html`<div class="lv-stat" key=${c.label}>
    <span>${c.label}</span><b>${c.me}</b>
    <i>${typeof c.part === 'number' && html`<u style=${{ width: `${Math.round(Math.min(1, Math.max(0, c.part)) * 100)}%` }}></u>`}</i>
    <b>${c.them}</b></div>`)}</div>`;
}

// --- the Live view: one row per live match, a small rink in each; a press makes one rink big --------------------------

export function newPlayer(id) {
  return { id, dom: null, info: null, puck: [], skaters: [], goals: [], score: null, offset: 0, lags: [],
    target: DELAY_MIN, delay: 0, drawn: 0, newest: 0, na: false };
}

// merge rows sorted by ms (rows already seen are dropped); keeps the last KEEP_MS
function merge(list, incoming) {
  let last = list.length ? list[list.length - 1][0] : -Infinity;
  for (const row of incoming) if (row[0] > last) { list.push(row); last = row[0]; }
  const cutoff = last - KEEP_MS;
  while (list.length && list[0][0] < cutoff) list.shift();
}

// one answer for one match: the frames, the meta, and a goal when the score rose since the last answer
export function ingest(p, m, now, offset) {
  merge(p.puck, Array.isArray(m.puck) ? m.puck : []);
  merge(p.skaters, Array.isArray(m.skaters) ? m.skaters : []);
  if (p.puck.length) {
    p.newest = p.puck[p.puck.length - 1][0];
    p.lags.push(Date.now() - offset - p.newest);
    if (p.lags.length > 20) p.lags.shift();
    p.target = Math.min(DELAY_MAX, Math.max(DELAY_MIN, Math.max(...p.lags) + LAG_EXTRA));
  }
  const teams = Array.isArray(m.teams) && m.teams.length === 2 ? m.teams : (p.info && p.info.teams) || null;
  // shots: a 1.03 reporter's [home, away]; none from an older one (then no Shots cell, never 0-0)
  const shots = pair(m.shots);
  p.info = { teams, period: m.period, clock: m.clock, score: m.score || null, shots };
  for (const k of STAT_KEYS.slice(1)) if (pair(m[k])) p.info[k] = m[k];     // U8: this PC's game gives them all
  if (Array.isArray(m.score) && m.score.length === 2) {
    if (p.score) {
      for (let side = 0; side < 2; side++) {
        if (m.score[side] > p.score[side]) {
          // the conceding side's goalie (pair 0) at the other end: the net he stands at is the one the goal went in
          const frame = p.skaters.length ? p.skaters[p.skaters.length - 1] : null;
          const conceded = frame ? frame[2 - side] : null;      // side 0 (home) scored: away (frame index 2) conceded
          const gx = conceded && conceded.length >= 2 ? conceded[0] : OFF, gz = conceded && conceded.length >= 2 ? conceded[1] : OFF;
          const net = isEmpty(gx, gz) ? null : (gz > 0 ? 1 : 0);
          p.goals.push({ at: now, side, net, team: teams ? teams[side] : '' });
        }
      }
      p.goals = p.goals.slice(-6);
    }
    p.score = m.score.slice();
  }
  p.offset = offset;
  p.seen = Date.now();
}

// one frame of one live rink (the playback behind the newest frame by p.delay). Only the dots, the lit net and the
// goal label are drawn here; the row's words (score, period, clock, shots) come from the page at each answer.
export function drawLive(p, nowLocal) {
  const dom = p.dom;
  if (!dom) return;
  if (!p.info) {
    if (dom.msg && !dom.msg.textContent && p.na) dom.msg.textContent = 'Not available';
    return;
  }
  const step = p.drawn ? Math.min(nowLocal - p.drawn, 250) : 0;
  p.drawn = nowLocal;
  p.delay = p.delay ? p.delay + (p.target - p.delay) * Math.min(1, step / 2000) : p.target;   // eases: no time jumps
  const t = nowLocal - p.offset - p.delay;
  dom.root.classList.toggle('stale', nowLocal - p.offset - p.newest > STALE_MS + p.delay);
  placeRink(dom, p.puck, p.skaters, t);
  placeBadges(dom);
  const info = p.info;
  if (dom.head) {
    const text = headText(info.teams, info.score, info.period, info.clock);
    if (dom.head.textContent !== text) dom.head.textContent = text;
  }
  flashRink(dom, p.goals, t, p.na);
}

// The two sides of a live row as the rink sees them. The frames' score, teams and shots are [home, away]; the match row
// lists me first and its players rarely have a team before the result, so a player is called home or away only when
// both team codes tie exactly. Otherwise the names stay as listed, with no colour dot, and the score names the teams.
export function liveSides(m, info) {
  const [a, b] = m.players || [];
  const teams = info && info.teams;
  if (teams && a && b && a.team && b.team) {
    if (a.team === teams[0] && b.team === teams[1]) return { tied: true, left: a, right: b };
    if (a.team === teams[1] && b.team === teams[0]) return { tied: true, left: b, right: a };
  }
  return { tied: false, left: a, right: b };
}

function LiveSide({ p, dot }) {
  if (!p) return html`<span class="mp-side"></span>`;
  return html`<span class=${cls('mp-side', p.you && 'you')}>${dot && html`<i class=${dot}></i>`}
    <span class="mp-side-name">${p.name}</span>${p.team && html`<span class="mp-team">${p.team}</span>`}</span>`;
}

const MODE_TEXT = { versus: 'Versus', shootout: 'Shootout', threes: 'Threes' };

// one live match: a small rink and the match row; open, the rink is big with its keys and the Shots under it
function LiveRow({ m, p, open, onToggle, clubs }) {
  const row = useRef(null);
  useEffect(() => {
    p.dom = bindRink(row.current);
    return () => { if (p.dom && p.dom.root === row.current) p.dom = null; };
  }, [p]);
  const info = p.info;
  const { tied, left, right } = liveSides(m, info);
  const score = info && Array.isArray(info.score) && info.score.length === 2 ? info.score : null;
  const teams = info && info.teams;
  const scoreText = score && (tied || (m.local && !teams)) ? `${score[0]}–${score[1]}`
    : score && teams ? `${teams[0]} ${score[0]}–${score[1]} ${teams[1]}` : 'LIVE';
  // the frames' own words; else the server's line as before. This PC's game has no server line: its score, period
  // and clock show even when the teams are not known (an international or custom team; Home is first)
  const framed = !!(score && (tied || teams || m.local));
  const when = info ? periodName(info.period) : '';
  const clock = info ? clockLabel(info.clock) : '';
  const mode = m.local ? 'Offline, on this PC (recording)' : (MODE_TEXT[m.mode] || '');
  const look = clubLook(teams, clubs);
  const dots = !!(look && look.home.dot);
  const vars = dots ? { '--th': look.home.dot, '--ta': look.away.dot } : undefined;   // React sets custom properties
  // the stats: [home, away]; club colours or a home/away tie tell the sides apart, else the first label names them
  const cells = statCells(info, !dots && !tied && teams ? `${teams[0]} · ${teams[1]}` : '');
  // a press toggles; a drag that selected text (a name, the score) does not
  const toggle = () => { const sel = window.getSelection && window.getSelection(); if (!sel || !String(sel)) onToggle(m.id); };
  const name = [left, right].map((x) => (x && (x.name || x.team)) || '?').join(' vs ');
  const parts = framed ? [when, clock && html`<b>${clock}</b>`, mode].filter(Boolean) : [m.live_text, mode].filter(Boolean);
  return html`<div class=${cls('lv-row', open && 'open', dots && 'clubs')} style=${vars} ref=${row} role="button" tabIndex="0" aria-expanded=${open}
      aria-label=${`${name}, live. ${open ? 'Make the rink small' : 'Make the rink big'}`}
      title=${open ? 'Press to make the rink small' : 'Press to make the rink big'}
      onClick=${toggle} onKeyDown=${(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); toggle(); } }}>
    <div class="lv-rink"><${RinkSvg} badges=${look ? [look.home, look.away] : [null, null]}/></div>
    <div class="mp-match live">
      <div class="mp-match-a">
        <${LiveSide} p=${left} dot=${tied && 'k-home'}/>
        <div class="mp-match-sub">
          <span class="mp-live"><span class="mp-live-dot"></span>Live</span>
          <span class="mp-ago">${parts.map((x, i) => html`${i ? ' · ' : ''}${x}`)}</span>
        </div>
      </div>
      <span class=${cls('mp-score', framed && !tied && 'lv-score-teams')}
        title=${framed && !tied ? 'Home team first' : (m.live_note || null)}>${framed ? scoreText : 'LIVE'}</span>
      <div class="mp-match-b">
        <${LiveSide} p=${right} dot=${tied && 'k-away'}/>
        <div class="mp-match-sub"><span class="lv-goal"></span></div>
      </div>
    </div>
    <div class="lrink-keys"><i class="k-home"></i> Home <i class="k-away"></i> Away <span class="mp-note">${KEYS_NOTE}</span>
      <span class="sp"></span><span class="mp-note">Press again to make it small</span></div>
    <${StatCells} tone=${dots ? 'clubs' : (tied ? '' : 'flat')} cells=${cells}/>
  </div>`;
}

// U7: the offline game row's two sides, from its frames' teams (the game does not say which side is the player's)
function localMatch(p) {
  const t = (p && p.info && p.info.teams) || [];
  return { id: LOCAL_ID, local: true, live_text: 'Offline game',
    players: [{ name: 'Home', team: t[0] || null }, { name: 'Away', team: t[1] || null }] };
}

// The Live view: one row per live match (up to LIVE_MAX, then a count), or one row that says none is on. Polls
// mp_live_frames only while it is shown and a match is live; ok:false (not early) shows "Not available" on the rows.
// U7: an offline game played on this PC (Play, recording on) is the first row, from mp_local_live (read on this PC).
export function LiveView({ live }) {
  const games = useRef(new Map());
  const offsets = useRef([]);
  const [na, setNa] = useState(false);
  const [, setAnswers] = useState(0);         // one re-draw of the rows' words per answer
  const [open, setOpen] = useState(null);     // the one match whose rink is big
  const [localOn, setLocalOn] = useState(false);   // U7: an offline game is on here
  const [clubs, setClubs] = useState(null);         // U8: the open roster's club colours, asked once
  const shown = live.slice(0, LIVE_MAX);
  const ids = shown.map((m) => m.id);
  const key = ids.join(',');
  const players = shown.map((m) => {
    let p = games.current.get(m.id);
    if (!p) { p = newPlayer(m.id); games.current.set(m.id, p); }
    p.na = na;
    return p;
  });
  // matches that ended lose their rink (and an open one closes)
  for (const id of [...games.current.keys()]) if (id !== LOCAL_ID && !ids.includes(id)) games.current.delete(id);
  useEffect(() => {
    if (open != null && !ids.includes(open) && !(open === LOCAL_ID && localOn)) setOpen(null);
  }, [key, open, localOn]);

  useEffect(() => {      // asked again every 10 s until a roster is open (the app may start on this card)
    let alive = true, timer = null;
    const again = () => { if (alive) timer = setTimeout(ask, 10000); };
    const ask = () => Promise.resolve(call('mp_club_colours')).then((d) => {
      const got = d && d.ok && d.colours && typeof d.colours === 'object' ? d.colours : null;
      if (got && Object.keys(got).length) { if (alive) setClubs(got); } else again();
    }, again);
    ask();
    return () => { alive = false; clearTimeout(timer); };
  }, []);

  // U7 (owner 2026-12-13: "show live offline game so i know it works"): this PC's offline game, asked once a second
  // while the Live view shows; its clock is this PC's, so the offset is next to nothing
  useEffect(() => {
    let alive = true, busy = false, since = 0;
    const tick = async () => {
      if (busy) return;
      busy = true;
      try {
        const d = await call('mp_local_live', since);
        if (!alive || !d || !d.ok) return;
        if (!d.on || !d.match || typeof d.now !== 'number') {
          games.current.delete(LOCAL_ID);
          since = 0;
          setLocalOn(false);
          return;
        }
        let p = games.current.get(LOCAL_ID);
        if (!p) { p = newPlayer(LOCAL_ID); games.current.set(LOCAL_ID, p); }
        ingest(p, d.match, d.now, Date.now() - d.now);
        if (Number.isFinite(p.newest)) since = Math.max(since, Math.floor(p.newest));   // the app takes whole ms only
        setLocalOn(true);
        setAnswers((n) => n + 1);
      } finally {
        busy = false;
      }
    };
    tick();
    const timer = setInterval(tick, POLL_MS);
    return () => { alive = false; clearInterval(timer); };
  }, []);

  useEffect(() => {
    if (!ids.length) return undefined;
    let alive = true, busy = 0;
    const tick = async () => {
      if (busy && Date.now() - busy < 15000) return;    // a call that never answers frees the poll after 15 s
      busy = Date.now();
      try {
        // since: the oldest newest frame of the games that have frames (a game with none yet must not pull the whole
        // window again for every game)
        const serverNow = offsets.current.length ? Date.now() - Math.min(...offsets.current) : 0;
        const known = ids.map((id) => games.current.get(id))
          .filter((p) => p && p.newest > 0 && (!serverNow || serverNow - p.newest < LIVE_WINDOW_MS));
        const since = known.length ? Math.floor(Math.min(...known.map((p) => p.newest))) : 0;
        const d = await call('mp_live_frames', since, ids);
        if (!alive || (d && d.early)) return;
        if (!d || !d.ok || typeof d.now !== 'number') { setNa(true); return; }
        setNa(false);
        offsets.current.push(Date.now() - d.now);
        if (offsets.current.length > 20) offsets.current.shift();
        const offset = Math.min(...offsets.current);      // this page's clock minus the server's: the smallest is the truest
        for (const id of ids) {
          const m = d.matches && d.matches[String(id)];
          const p = games.current.get(id);
          if (m && p) ingest(p, m, d.now, offset);
        }
        setAnswers((n) => n + 1);
      } finally {
        busy = 0;
      }
    };
    tick();
    const timer = setInterval(tick, POLL_MS);
    return () => { alive = false; clearInterval(timer); };
  }, [key]);

  useEffect(() => {
    if (!ids.length && !localOn) return undefined;
    let frame = 0;
    const loop = () => {
      const now = Date.now();
      for (const p of games.current.values()) drawLive(p, now);
      frame = requestAnimationFrame(loop);
    };
    frame = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(frame);
  }, [key, localOn]);

  const local = localOn ? games.current.get(LOCAL_ID) : null;
  if (!shown.length && !local) {
    return html`<div class="lv-rows"><div class="lv-row lv-none">
      <div class="lv-rink"><${RinkSvg}/></div>
      <div class="lv-none-t"><b>No live games right now</b>
        <span>A game shows here with its rink as soon as two players start one.</span></div>
    </div></div>`;
  }
  const toggle = (id) => setOpen((now) => (now === id ? null : id));
  return html`<div class="lv-rows">
    ${local && html`<${LiveRow} key=${LOCAL_ID} m=${localMatch(local)} p=${local} open=${open === LOCAL_ID} onToggle=${toggle} clubs=${clubs}/>`}
    ${shown.map((m, i) => html`<${LiveRow} key=${m.id} m=${m} p=${players[i]} open=${open === m.id} onToggle=${toggle} clubs=${clubs}/>`)}
    ${live.length > shown.length && html`<div class="lv-more">+${live.length - shown.length} more live</div>`}
  </div>`;
}
