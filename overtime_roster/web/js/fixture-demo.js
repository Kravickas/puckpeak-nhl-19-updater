// Fixture answers that move (fixture mode only, see bridge.js `__calls__`): live frames for the ids asked, and replay
// documents, both made here so the pictures show rinks in motion. Units as the app: decimetres, X across, Z along,
// (400, 400) is an empty slot. Not used in the app.
const T0 = 1765000000000;                       // a fixed server time for the replay documents
const HOME = 'PIT', AWAY = 'BOS';
const FRAME_MS = 100;
const started = new Map();                      // match id -> the time its demo began (ms, this page)

const off = 400;
// the goalies stand at their own ends; the sides swap ends at each period change (30 s and 60 s of the replay)
// positions in dm: the goalie at his end (z about +-270 dm, the rink is +-305 dm long, +-130 dm across)
function goalieZ(side, phaseSwap) {
  const z = side === 'home' ? -270 : 270;
  return phaseSwap ? -z : z;
}
function skaterFlat(side, tau, swap) {
  const flat = [0, goalieZ(side, swap)];
  for (let i = 0; i < 6; i++) {
    const a = tau * 0.6 + i * 1.1 + (side === 'home' ? 0 : Math.PI);
    flat.push(Math.round(90 * Math.sin(a)), Math.round(190 * Math.cos(a * 0.9 + i)));
  }
  // one home skater carries the puck (a little behind it), so the pictures show the white ring
  if (side === 'home') { const [x, z] = puckAt(tau); flat[2] = x + 6; flat[3] = z - 8; }
  return flat.slice(0, 14);
}
function puckAt(tau) {
  return [Math.round(60 * Math.sin(tau * 0.8)), Math.round(180 * Math.cos(tau * 0.5))];
}

// each live match its own teams and a later point of the same motion, so two rinks never look alike
const PAIRS = [[HOME, AWAY], ['TOR', 'MTL'], ['CHI', 'DET'], ['EDM', 'CGY']];
function pairOf(id) {
  let h = 0;
  for (const c of String(id)) h = (h * 31 + c.charCodeAt(0)) >>> 0;
  return h % PAIRS.length;
}

function liveFrames(id, since, now) {
  const k = pairOf(id);
  const first = (started.get(id) ?? (started.set(id, now - k * 23000), now - k * 23000));
  const elapsed = now - first - k * 23000;
  const from = since > 0 ? since + 1 : now - 10000;
  const puck = [], skaters = [];
  for (let ms = Math.max(from, now - 10000); ms <= now; ms += FRAME_MS) {
    const tau = (ms - first) / 1000;
    const swap = Math.floor(tau / 45) % 2 === 1;   // a change of ends every 45 s of the demo
    const [x, z] = puckAt(tau);
    puck.push([ms, x, z]);
    skaters.push([ms, skaterFlat('home', tau, swap), skaterFlat('away', tau, swap)]);
  }
  // home scores at 1.6 s of the demo: the flash shows while the away goalie stands at the +z end (the lit net)
  const scored = elapsed >= 1600;
  const clock = Math.max(0, 754 - Math.floor(elapsed / 1000));
  const base = [[2, 2], [0, 1], [1, 1], [4, 0]][k];
  const score = scored && k !== 2 ? [base[0] + 1, base[1]] : base;
  // shots as a 1.03 reporter sends them; the third pair has none (an older reporter): its row shows no Shots cell
  const shots = k === 2 ? undefined : [[14, 11], [7, 9], null, [22, 18]][k];
  return { teams: PAIRS[k], score, period: k === 1 ? 1 : 2, clock, ...(shots ? { shots } : {}), puck, skaters };
}

// a replay of 90 s: the first period 0-30 s, the second 30-60 s, the third 60-90 s
function replayDoc(id) {
  const start = T0, dur = 90000;
  const puck = [], skaters = [];
  const periodOf = (ms) => 1 + Math.min(2, Math.floor(ms / 30000));
  for (let ms = 0; ms <= dur; ms += FRAME_MS) {
    const tau = ms / 1000;
    const swap = periodOf(ms) === 2;
    const [x, z] = puckAt(tau);
    puck.push([start + ms, x, z]);
    skaters.push([start + ms, skaterFlat('home', tau, swap), skaterFlat('away', tau, swap)]);
  }
  const heat = { home: grid(), away: grid(), periods: {} };
  for (const p of [1, 2, 3]) heat.periods[p] = { home: grid(), away: grid() };
  skaters.forEach(([, home, away], i) => {
    const per = heat.periods[periodOf(i * FRAME_MS)];
    add(home, heat.home); add(home, per.home);
    add(away, heat.away); add(away, per.away);
  });
  const goals = [
    { ms: start + 21000, period: 1, clock: 1120, side: 'home' },
    { ms: start + 52000, period: 2, clock: 610, side: 'away' },
    { ms: start + 80000, period: 3, clock: 240, side: 'home' },
  ];
  return { v: 1, kind: 'online', teams: { home: HOME, away: AWAY }, score: [2, 1], start, end: start + dur,
    date: Math.round(start / 1000), goals, puck, skaters, heat, match: id };
}
function grid() {
  return Array.from({ length: 20 }, () => new Array(9).fill(0));
}
function add(flat, g) {
  for (let i = 2; i + 1 < flat.length; i += 2) {
    const x = flat[i], z = flat[i + 1];
    if (x === off && z === off) continue;
    const col = Math.min(19, Math.max(0, Math.floor((z + 304.8) / 609.6 * 20)));
    const row = Math.min(8, Math.max(0, Math.floor((x + 129.54) / 259.08 * 9)));
    g[col][row] += 1;
  }
}

export function demo(name, args) {
  const now = Date.now();
  if (name === 'mp_live_frames') {
    const since = typeof args[0] === 'number' ? args[0] : 0;
    const ids = Array.isArray(args[1]) ? args[1] : [];
    const matches = {};
    ids.forEach((id) => { matches[String(id)] = liveFrames(id, since, now); });
    return Promise.resolve({ ok: true, now, matches });
  }
  if (name === 'mp_local_live') {     // U7: an offline game on this PC (U8: with the pause screen's stats)
    const since = typeof args[0] === 'number' ? args[0] : 0;
    return Promise.resolve({ ok: true, on: true, now, match: { ...liveFrames('local', since, now), hits: [6, 9],
      passes: [41, 37], passes_done: [33, 26], faceoffs: [7, 5], attack: [222, 175], pim: [120, 0], pp_goals: [0, 1],
      pp_chances: [1, 2] } });
  }
  if (name === 'mp_club_colours') {   // U8: the clubs' colours as the open roster gives them (demo values)
    return Promise.resolve({ ok: true, colours: { TOR: ['#00205B', '#FFFFFF', '#000000'],
      MTL: ['#AF1E2D', '#192168', '#000000'], CHI: ['#CF0A2C', '#000000', '#000000'],
      DET: ['#CE1126', '#FFFFFF', '#000000'], EDM: ['#FF4C00', '#041E42', '#000000'],
      CGY: ['#C8102E', '#F1BE48', '#000000'], [HOME]: ['#003E7E', '#FFFFFF', '#000000'],
      [AWAY]: ['#FCB514', '#000000', '#000000'] } });
  }
  if (name === 'mp_replay_get' || name === 'mp_local_replay') {
    return Promise.resolve({ ok: true, replay: replayDoc(args[0]) });
  }
  return Promise.resolve({ ok: false });
}
