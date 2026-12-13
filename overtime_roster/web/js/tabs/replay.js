// The replay window (a played online match, or an offline game recorded on this PC) and the "On this PC" list. The
// replay document (replaylocal.clean_replay): teams, score, start/end (ms; frames and goals share its base), goals
// [{ms, period, clock, side}], puck [[ms, x, z]], skaters [[ms, home, away]], heat (grids: 20 along Z x 9 across X).
// Period ticks are derived (the home goalie changes ends at each period change), so they are marked as derived.
import { html, cls, useEffect, useMemo, useRef, useState } from '../lib.js';
import { call, params } from '../bridge.js';
import { useSlice } from '../store.js';
import { Button, Modal, Segmented, Toggle } from '../ui.js';
import { Rink, StatCells, flashRink, frameAt, headText, periodLabel, placeRink, ftX, ftY, clockLabel } from './liverink.js';

const SPEEDS = [0.5, 1, 2, 4];
const PERIOD_GAP_MS = 20000;      // two end changes closer than this are not two periods
const GOAL_SEEK_MS = 5000;        // a goal mark seeks this long before the goal
const COLS = 20, ROWS = 9, HALF_X = 129.54, HALF_Z = 304.8;
const OFF = 400;

const mmss = (ms) => clockLabel(Math.max(0, Math.floor(ms / 1000)));

// the goalie of a side in a frame row: its (x, z) or null when he is not on the ice
function goalieOf(row, side) {
  const flat = row && row[side];
  if (!flat || flat.length < 2 || (flat[0] === OFF && flat[1] === OFF)) return null;
  return [flat[0], flat[1]];
}

// the replay as the page draws it: times relative to the start, goals with their net and team, derived ticks
export function prepare(doc) {
  const start = doc.start;
  const dur = Math.max(1, doc.end - doc.start);
  const goals = (doc.goals || []).map((g) => {
    const row = frameAt(doc.skaters || [], g.ms);
    const conceded = row ? goalieOf(row.a, g.side === 'home' ? 2 : 1) : null;   // the other side's goalie
    const side = g.side === 'away' ? 1 : 0;
    return { ...g, side, rel: g.ms - start, net: conceded ? (conceded[1] > 0 ? 1 : 0) : null,
      team: doc.teams[g.side] };
  }).sort((a, b) => a.rel - b.rel);
  // home's goalie changes ends at each period change: the flips of his z sign, far enough apart
  const ticks = [];
  let last = null, lastFlip = -Infinity;
  for (const row of doc.skaters || []) {
    const gz = goalieOf(row, 1);
    if (!gz) continue;
    const sign = gz[1] >= 0;
    if (last !== null && sign !== last && row[0] - lastFlip > PERIOD_GAP_MS) {
      ticks.push(row[0] - start);
      lastFlip = row[0];
    }
    last = sign;
  }
  return { ...doc, dur, goals, ticks };
}

function periodAt(p, rel) {
  let n = 1;
  for (const t of p.ticks) if (t <= rel) n += 1;
  return Math.min(n, 4);
}

function scoreAt(p, rel) {
  const s = [0, 0];
  for (const g of p.goals) if (g.rel <= rel) s[g.side] += 1;
  return s;
}

// the heat grid asked for: a side (0 home, 1 away, 2 both) and a period (0 all, 1-3, 4 OT)
export function heatGrid(heat, side, period) {
  const pick = (grids) => {
    const out = Array.from({ length: COLS }, () => new Array(ROWS).fill(0));
    for (const g of grids) if (g) g.forEach((col, c) => col.forEach((v, r) => { out[c][r] += v; }));
    return out;
  };
  const sides = side === 2 ? ['home', 'away'] : [side === 1 ? 'away' : 'home'];
  const grids = [];
  for (const sd of sides) {
    if (period === 0) grids.push(heat[sd]);
    else if (period === 4) Object.keys(heat.periods || {}).filter((k) => Number(k) >= 4)
      .forEach((k) => grids.push(heat.periods[k] && heat.periods[k][sd]));
    else grids.push(heat.periods && heat.periods[String(period)] && heat.periods[String(period)][sd]);
  }
  return pick(grids);
}

// share of time in each third of the rink along Z (the ends as drawn: the sides change ends each period)
export function thirds(grid) {
  const sums = [0, 0, 0];
  grid.forEach((col, c) => { const k = Math.min(2, Math.floor(c * 3 / COLS)); sums[k] += col.reduce((a, b) => a + b, 0); });
  const total = sums.reduce((a, b) => a + b, 0);
  return total ? sums.map((v) => Math.round((v / total) * 100)) : null;
}

function heatOverlay(grid, side) {
  let max = 0;
  grid.forEach((col) => col.forEach((v) => { if (v > max) max = v; }));
  if (!max) return null;
  const cw = (2 * HALF_Z / COLS) / 3.048, rh = (2 * HALF_X / ROWS) / 3.048;
  const rects = [];
  grid.forEach((col, c) => col.forEach((v, r) => {
    if (!v) return;
    const zLo = -HALF_Z + c * (2 * HALF_Z / COLS), xLo = -HALF_X + r * (2 * HALF_X / ROWS);
    rects.push(html`<rect key=${c + ':' + r} x=${ftX(zLo).toFixed(2)} y=${ftY(xLo + 2 * HALF_X / ROWS).toFixed(2)}
      width=${cw.toFixed(2)} height=${rh.toFixed(2)} fill-opacity=${(0.08 + 0.72 * (v / max)).toFixed(2)}
      class=${cls('rk-heat', side === 0 ? 'h-home' : side === 1 ? 'h-away' : 'h-both')}/>`);
  }));
  return html`<g class="rk-heats">${rects}</g>`;
}

// The replay body: the rink, play, speed, the timeline with the goal marks and ticks, the heat overlay. inline (1.03,
// owner's step 3: a replay inside my own match row): its parts are the row's own children (the row's CSS lays them out),
// the rink is the bare box and `cells` (my box score from My games, me/them) go under the timeline; `myTeam` ties the
// cells' colours to the rink's home and away only when it is one of the replay's two teams.
export function ReplayBody({ doc, inline, cells, myTeam }) {
  const p = useMemo(() => prepare(doc), [doc]);
  const player = useRef({ dom: null }).current;
  const tRef = useRef(0);
  const fillRef = useRef(null), knobRef = useRef(null), timeRef = useRef(null), headRef = useRef(null);
  const barRef = useRef(null);
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState(1);
  const [heat, setHeat] = useState(params.get('heat') === '1');
  const [side, setSide] = useState(2);
  const [period, setPeriod] = useState(0);

  // one frame of the replay at t (ms from the start)
  const show = (t) => {
    tRef.current = t;
    const dom = player.dom;
    const pct = (t / p.dur) * 100;
    if (fillRef.current) fillRef.current.style.width = pct.toFixed(3) + '%';
    if (knobRef.current) knobRef.current.style.left = pct.toFixed(3) + '%';
    if (timeRef.current) timeRef.current.textContent = `${mmss(t)} / ${mmss(p.dur)}`;
    if (!dom) return;
    const abs = doc.start + t;
    placeRink(dom, doc.puck || [], doc.skaters || [], abs);
    const goals = p.goals.map((g) => ({ at: doc.start + g.rel, side: g.side, net: g.net, team: g.team }));
    flashRink(dom, goals, abs, false);
    const s = scoreAt(p, t);
    const text = headText(doc.teams ? [doc.teams.home, doc.teams.away] : null, s, periodAt(p, t), null);
    if (headRef.current) headRef.current.textContent = `${text} · ${mmss(t)} of ${mmss(p.dur)}`;
  };

  useEffect(() => { show(0); }, [p]);            // the first frame, and again when another replay opens

  useEffect(() => {
    if (!playing) return undefined;
    let frame = 0, last = performance.now(), t = tRef.current;
    const step = (now) => {
      t = Math.min(p.dur, t + (now - last) * speed);
      last = now;
      show(t);
      if (t >= p.dur) { setPlaying(false); return; }
      frame = requestAnimationFrame(step);
    };
    frame = requestAnimationFrame(step);
    return () => cancelAnimationFrame(frame);
  }, [playing, speed, p]);

  const seek = (t) => {
    const at = Math.max(0, Math.min(p.dur, t));
    show(at);
  };
  const fromBar = (e) => {
    const box = barRef.current.getBoundingClientRect();
    seek(((e.clientX - box.left) / box.width) * p.dur);
  };
  const onBarDown = (e) => {
    fromBar(e);
    const move = (ev) => fromBar(ev);
    const up = () => { window.removeEventListener('pointermove', move); window.removeEventListener('pointerup', up); };
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', up);
  };

  const grid = useMemo(() => heatGrid(doc.heat || { home: [], away: [], periods: {} }, side, period), [doc, side, period]);
  const share = useMemo(() => thirds(grid), [grid]);
  const overlay = heat ? heatOverlay(grid, side) : null;
  const sideName = ['Home', 'Away', 'Both'][side];
  const periodName = period ? (period === 4 ? 'OT' : `P${period}`) : 'All periods';
  const ticks = [...new Set(p.ticks.map((t) => Math.round(t)))];
  const teams = doc.teams || {};
  const tone = myTeam && myTeam === teams.home ? '' : myTeam && myTeam === teams.away ? 'flip' : 'flat';

  const parts = html`
    <div class="rp-head caps" ref=${headRef}></div>
    <${Rink} player=${player} overlay=${overlay} bare=${inline}/>
    <div class="rp-controls">
      <${Button} small onClick=${() => { if (tRef.current >= p.dur) seek(0); setPlaying(!playing); }}>${playing ? 'Pause' : 'Play'}<//>
      <${Segmented} value=${speed} onChange=${setSpeed}
        options=${SPEEDS.map((v) => ({ value: v, label: `${v}x` }))}/>
      <span class="rp-time mp-note" ref=${timeRef}></span>
      <span class="rp-grow"></span>
      <${Toggle} on=${heat} onChange=${setHeat}>Heat map<//>
    </div>
    <div class="rp-bar" ref=${barRef} onPointerDown=${onBarDown} role="slider" aria-label="Replay position"
        aria-valuemin="0" aria-valuemax=${Math.round(p.dur / 1000)}>
      <div class="rp-rail"></div>
      <div class="rp-fill" ref=${fillRef}></div>
      <div class="rp-knob" ref=${knobRef}></div>
      ${ticks.map((t) => html`<span key=${'t' + t} class="rp-tick" style=${{ left: ((t / p.dur) * 100).toFixed(3) + '%' }}
        title=${`Period change (derived): ${periodLabel(periodAt(p, t + 1))}`}></span>`)}
      ${p.goals.map((g, i) => html`<button key=${'g' + i} type="button" class=${cls('rp-goal', g.side === 1 ? 'side-away' : 'side-home')}
        style=${{ left: ((g.rel / p.dur) * 100).toFixed(3) + '%' }}
        title=${`${periodLabel(g.period)} ${clockLabel(g.clock)} ${g.side === 1 ? 'AWAY' : 'HOME'}`}
        aria-label=${`Goal ${g.side === 1 ? 'away' : 'home'}, seek 5 seconds before`}
        onPointerDown=${(e) => e.stopPropagation()}
        onClick=${(e) => { e.stopPropagation(); seek(g.rel - GOAL_SEEK_MS); }}/>`)}
    </div>
    ${!inline && html`<div class="rp-ticks mp-note">${ticks.length ? `Period changes (from the ends the goalies stand at): ${ticks.map((t, i) => periodLabel(i + 2) + ' ' + mmss(t)).join(', ')}` : 'No period change seen in the goalies’ ends.'}</div>`}
    ${heat && html`<div class="rp-heat">
      <${Segmented} value=${side} onChange=${setSide} options=${[{ value: 0, label: 'Home' }, { value: 1, label: 'Away' }, { value: 2, label: 'Both' }]}/>
      <${Segmented} value=${period} onChange=${setPeriod} options=${[{ value: 0, label: 'All' }, { value: 1, label: 'P1' }, { value: 2, label: 'P2' },
        { value: 3, label: 'P3' }, { value: 4, label: 'OT' }]}/>
      <div class="rp-analysis mp-note">${share
        ? `${sideName} ${periodName}: ${share[0]}% / ${share[1]}% / ${share[2]}% of the time on the ice in the three thirds of the rink (ends as drawn; the sides change ends each period).`
        : `No skater frames for ${sideName}, ${periodName}.`}</div>
    </div>`}
    ${inline && html`<${StatCells} cells=${cells} tone=${tone}/>`}`;
  return inline ? parts : html`<div class="rp-body">${parts}</div>`;
}

// a replay inside my own match row (1.03 step 3): loads the match's replay once when the row opens
export function InlineReplay({ id, cells, myTeam }) {
  const [doc, setDoc] = useState(null);
  const [state, setState] = useState('loading');
  useEffect(() => {
    let alive = true;
    setDoc(null);
    setState('loading');
    Promise.resolve(call('mp_replay_get', id)).then((r) => {
      if (!alive) return;
      if (r && r.ok && r.replay) { setDoc(r.replay); setState('ok'); } else { setState('none'); }
    });
    return () => { alive = false; };
  }, [id]);
  if (state === 'loading') return html`<div class="mp-empty">Loading the replay...</div>`;
  if (state === 'none' || !doc) return html`<div class="mp-empty">No replay for this match.</div>`;
  return html`<${ReplayBody} doc=${doc} inline cells=${cells} myTeam=${myTeam}/>`;
}

// the replay window: `load` gives the reply ({ok, replay}); a failure says there is no replay for it
// (one window per opened replay: the caller keys it, so the load runs once when it opens)
export function ReplayWindow({ title, load, onClose }) {
  const [doc, setDoc] = useState(null);
  const [state, setState] = useState('loading');
  const loadRef = useRef(load);
  useEffect(() => {
    let alive = true;
    Promise.resolve(loadRef.current()).then((r) => {
      if (!alive) return;
      if (r && r.ok && r.replay) { setDoc(r.replay); setState('ok'); } else { setState('none'); }
    });
    return () => { alive = false; };
  }, []);
  const close = () => onClose && onClose();
  return html`<${Modal} wide title=${title} onClose=${close}
      buttons=${html`<${Button} kind="primary" onClick=${close}>Close<//>`}>
    <div class="rp">
      ${state === 'loading' && html`<div class="mp-empty">Loading the replay...</div>`}
      ${state === 'none' && html`<div class="mp-empty">No replay for this match.</div>`}
      ${state === 'ok' && doc && html`<${ReplayBody} doc=${doc}/>`}
    </div>
  <//>`;
}

// "On this PC": the offline games recorded here (mp_local_replays); a row opens its replay, Delete asks first
function fmtSize(n) {
  if (typeof n !== 'number') return '';
  return n >= 1 << 20 ? `${(n / (1 << 20)).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`;
}
function fmtDate(sec) {
  if (typeof sec !== 'number') return '';
  return new Date(sec * 1000).toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}

const LOCAL_LIST_MS = 15000;     // the list is read again this often while it shows: a game just written shows up

// the empty list's words follow the "Record my offline games" switch (card 1, When the game starts)
function emptyText(hud) {
  if (hud && hud.live_available === false) return 'Offline games are recorded on Windows only.';
  if (hud && hud.record === false) {
    return 'Recording is off. Turn on "Record my offline games" (card 1, When the game starts) to keep your offline games.';
  }
  return 'No offline games recorded yet. Start NHL 19 with Play and play a game against the computer: it shows up here when the game ends.';
}

export function LocalReplays({ onOpen }) {
  const [list, setList] = useState(null);
  const [ask, setAsk] = useState(null);
  const s = useSlice('multiplayer');
  const hud = s && s.you && s.you.hud;
  const load = () => call('mp_local_replays').then((r) => setList(r && r.ok ? r.replays : []));
  useEffect(() => {
    load();
    const timer = setInterval(load, LOCAL_LIST_MS);
    return () => clearInterval(timer);
  }, []);
  const remove = () => {
    const row = ask;
    setAsk(null);
    if (row) call('mp_local_replay_delete', row.id).then(load);
  };
  return html`<div class="lv-local">
    <div class="caps mp-sub">On this PC <span class="mp-note">(offline games recorded here)</span></div>
    ${list === null ? html`<div class="mp-empty">Loading...</div>`
      : list.length === 0 ? html`<div class="mp-empty">${emptyText(hud)}</div>`
      : html`<div class="lv-local-list">${list.map((r) => html`<div class="lv-local-row" key=${r.id}>
          <button type="button" class="lv-local-open" onClick=${() => onOpen({ key: 'l' + r.id, title: `${r.teams.home} ${r.score[0]}–${r.score[1]} ${r.teams.away} · offline`,
            load: () => call('mp_local_replay', r.id) })}>
            <span class="lv-local-main">${r.teams.home} ${r.score[0]}–${r.score[1]} ${r.teams.away}</span>
            <span class="mp-note">${fmtDate(r.date)} · ${fmtSize(r.size)}</span></button>
          <${Button} small kind="ghost" onClick=${() => setAsk(r)}>Delete<//>
        </div>`)}</div>`}
    ${ask && html`<${Modal} title="Delete this replay?" onClose=${() => setAsk(null)}
        buttons=${html`<${Button} kind="ghost" onClick=${() => setAsk(null)}>Cancel<//><${Button} kind="primary" onClick=${remove}>Delete<//>`}>
      <div class="mp-note">${ask.teams.home} ${ask.score[0]}–${ask.score[1]} ${ask.teams.away} from this PC will be deleted. It cannot be undone.</div>
    <//>`}
  </div>`;
}

