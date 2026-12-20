// Multiplayer: play one friend. Three columns (owner's mockup, v0.70.9): 1 you and the pre-flight checks; 2 the lobby
// (host / join tiles, the public list; then the two players, Ready, the rules and the game steps); 3 your rating and the
// history. Everything on the tab is the `multiplayer` slice (the Advanced row is Setup's Online lines); the lobby's secret
// never reaches the page. docs/ui/multiplayer.md.
import { html, cls, useState, useEffect } from '../lib.js';
import { useSlice } from '../store.js';
import { call, params } from '../bridge.js';
import { Button, Card, Modal, Segmented, Select, Tag, TextField, Toggle } from '../ui.js';
import { OnlineLines } from './setup.js';
import { onesPlaced } from './ones.js';     // Ones: each player's place after his name (1st, 2nd, 3rd)
import { LiveView } from './liverink.js';   // the Live view: the live matches' rinks
import { InlineReplay, LocalReplays, ReplayWindow } from './replay.js';   // replays: in my rows, the window, "On this PC"

export const tip = 'Create a lobby or join one from the list; everyone presses Ready and the game starts by itself.';

// a rank's icon (rankicons.js, a global: rankIcon(tier, size) gives an SVG string); nothing when there is no tier
function TierIcon({ tier, size = 18 }) {
  const svg = tier && typeof rankIcon === 'function' ? rankIcon(tier, size) : '';
  return svg ? html`<span class="mp-ico" aria-hidden="true" dangerouslySetInnerHTML=${{ __html: svg }}></span>` : null;
}

const STATE_CHIP = {
  open: { tone: 'info', text: 'waiting for a friend' },
  full: { tone: 'info', text: 'full: press Ready' },
  launching: { tone: 'good', text: 'both ready' },
  matched: { tone: 'good', text: 'matched' },
};
const STAGE_TEXT = { lobby: 'game starting', setup: 'Game Setup', searching: 'searching', matched: 'matched' };
const GO_TEXT = { setup: 'Setup', patch: 'Patch', update: 'Patch' };

function Fact({ label, tone, sub, children, action }) {
  return html`<div class=${cls('mp-fact', tone)}>
    <span class="mp-fact-label caps">${label}</span>
    <span class="mp-fact-value">${children}${sub && html`<span class="mp-fact-sub">${sub}</span>`}</span>
    ${action}
  </div>`;
}

function Name({ you }) {
  const [edit, setEdit] = useState(false);
  if (edit || !you.name) {
    return html`<div class="mp-fact"><span class="mp-fact-label caps">Name</span>
      <${TextField} value=${you.name} placeholder="Your name" onChange=${(v) => call('mp_set_name', v)}
        onEnter=${() => setEdit(false)}/>
      ${you.name && html`<${Button} small kind="ghost" onClick=${() => setEdit(false)}>Done<//>`}</div>`;
  }
  return html`<${Fact} label="Name" action=${html`<${Button} small kind="ghost" onClick=${() => setEdit(true)}>Change<//>`}>
    ${you.name}<//>`;
}

const FROM = { log: "from the game's sign-in", typed: 'typed by you', shadnet: 'checked with ShadNet' };

// ShadNet sign-in: the app signs in to ShadNet with the player's own Online ID and password (that gives the account
// id at once, no NHL 19 run) and writes them into shadPS4, keeping a copy of the old file. "New account" makes one
// through the ShadNet site's sign-up and signs in with it.
function SignIn({ sn, onDone }) {
  const [make, setMake] = useState(false);
  const [npid, setNpid] = useState(sn.npid || '');
  const [pw, setPw] = useState('');
  const [pw2, setPw2] = useState('');
  const [mail, setMail] = useState('');
  const [busy, setBusy] = useState(false);
  const id = npid.trim();
  const idOk = /^[A-Za-z0-9_-]{3,16}$/.test(id);
  const ok = make ? idOk && pw.length >= 6 && pw === pw2 && /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(mail.trim())
    : idOk && pw.length > 0;
  const go = async () => {
    if (!ok || busy) return;
    setBusy(true);
    try {
      const r = make ? await call('mp_shadnet_create', id, mail.trim(), pw) : await call('mp_shadnet_signin', id, pw);
      if (r && r.ok) { setPw(''); setPw2(''); onDone && onDone(); }
    } finally { setBusy(false); }
  };
  const enter = (e) => { if (e.key === 'Enter') go(); };
  const hint = make && pw2 && pw !== pw2 ? 'The passwords differ.' : make && pw && pw.length < 6 ? 'At least 6 characters.' : '';
  return html`<div class="mp-signin">
    <div class="mp-note">Each player needs their <b>own</b> ShadNet account. Never share one: two players on one account
      cannot play each other.</div>
    <div class="mp-row">
      <input class="field" placeholder="Online ID" value=${npid} spellcheck="false" autocomplete="username"
        aria-label="ShadNet Online ID" onInput=${(e) => setNpid(e.target.value)} onKeyDown=${enter}/>
      ${make && html`<input class="field" type="email" placeholder="E-mail" value=${mail} autocomplete="email"
        aria-label="E-mail" onInput=${(e) => setMail(e.target.value)} onKeyDown=${enter}/>`}
    </div>
    <div class="mp-row">
      <input class="field" type="password" placeholder="Password" value=${pw}
        autocomplete=${make ? 'new-password' : 'current-password'} aria-label="ShadNet password"
        onInput=${(e) => setPw(e.target.value)} onKeyDown=${enter}/>
      ${make && html`<input class="field" type="password" placeholder="Password again" value=${pw2}
        autocomplete="new-password" aria-label="Password again" onInput=${(e) => setPw2(e.target.value)} onKeyDown=${enter}/>`}
      <${Button} small disabled=${!ok || busy} onClick=${go}>${busy ? '...' : make ? 'Create' : 'Sign in'}<//>
    </div>
    ${hint && html`<div class="mp-note">${hint}</div>`}
    <div class="mp-note">${make
      ? html`Already have one? <a href="#" onClick=${(e) => { e.preventDefault(); setMake(false); }}>Sign in</a>.
          3 to 16 letters, digits, - or _. Free.`
      : html`No account yet? <a href="#" onClick=${(e) => { e.preventDefault(); setMake(true); setNpid(''); setPw(''); }}>Create one here</a>
          (free). Capitals count.`}
      <a href="#" class="mp-quiet" onClick=${(e) => { e.preventDefault(); call('mp_shadnet_register'); }}>ShadNet site</a></div>
  </div>`;
}

// --- 1 You and pre-flight: who you are, the checks, what the app does when the game starts, Advanced (Setup's Online) ---
function Mark({ tone }) {
  return html`<span class=${cls('mp-chk', tone)} aria-hidden="true">${tone === 'good'
    ? html`<svg width="12" height="12" viewBox="0 0 12 12"><path d="M2 6.4l2.6 2.6L10 3.5" fill="none" stroke="currentColor" stroke-width="2"/></svg>`
    : tone === 'bad'
      ? html`<svg width="12" height="12" viewBox="0 0 12 12"><path d="M3 3l6 6M9 3l-6 6" fill="none" stroke="currentColor" stroke-width="2"/></svg>`
      : '!'}</span>`;
}

// a small arrow pointing right; CSS turns it for open / closed
function Chevron() {
  return html`<svg class="mp-chev" width="12" height="12" viewBox="0 0 12 12" aria-hidden="true">
    <path d="M4 2l4 4-4 4" fill="none" stroke="currentColor" stroke-width="1.8"/></svg>`;
}

// the ShadNet account the server knows you by: a letter tile, the Online ID, the account number and where it came from
function Identity({ you }) {
  const [edit, setEdit] = useState(false);
  const sn = you.shadnet || {};
  const ok = !!you.ext && !edit;
  const name = sn.npid || you.name || (you.ext ? `#${you.ext}` : '');
  const sub = ok ? `ShadNet #${you.ext} · ${FROM[you.ext_from] || FROM.log}`
    : sn.npid ? 'Not signed in to ShadNet yet' : 'No ShadNet account yet';
  return html`<div class="mp-id">
    <div class="mp-id-head">
      <span class=${cls('mp-avatar', !ok && 'off')}>${(name.replace('#', '') || '?').charAt(0).toUpperCase()}</span>
      <div class="mp-id-main">
        <div class="mp-id-name">${name || 'Player'}</div>
        <div class=${cls('mp-id-sub', !ok && 'warn')}>${sub}</div>
      </div>
      ${ok ? html`<${Button} small onClick=${() => setEdit(true)}>Change<//>`
        : edit ? html`<${Button} small kind="ghost" onClick=${() => setEdit(false)}>Cancel<//>`
          : html`<${Button} small kind="ghost" onClick=${() => call('mp_refresh')}>Check again<//>`}
    </div>
    ${!ok && !edit && you.ext_why ? html`<div class="mp-note">${you.ext_why}</div>` : null}
    ${!ok && sn.ready ? html`<${SignIn} sn=${sn} onDone=${() => setEdit(false)}/>` : null}
  </div>`;
}

function Check({ c, action }) {
  return html`<div class=${cls('mp-check', c.tone)}>
    <${Mark} tone=${c.tone}/>
    <div class="mp-check-main"><div class="mp-check-label caps">${c.label}</div><div class="mp-check-value">${c.text}</div></div>
    ${action}
  </div>`;
}

// the controller's checks (roster, patch, server), one row each with what fixes it. No firewall row since 0.83.0:
// matches go through the Overtime relay, so the rule is optional (Advanced).
function checkRows(s, go) {
  return s.checks.map((c) => ({ ...c, action: c.go
    ? html`<${Button} small kind=${c.tone === 'bad' ? 'primary' : 'ghost'} onClick=${() => go && go(c.go)}>${GO_TEXT[c.go] || 'Open'}<//>`
    : html`<${Tag} tone=${c.tone}>${c.tone === 'good' ? (c.key === 'server' ? 'reachable' : 'ok') : 'check'}<//>` }));
}

function Option({ on, title, sub, onChange, disabled }) {
  return html`<div class="mp-opt">
    <${Toggle} on=${on} disabled=${disabled} label=${title} onChange=${onChange}/>
    <div class="mp-opt-text"><div class="mp-opt-t">${title}</div><div class="mp-opt-d">${sub}</div></div>
  </div>`;
}

// the reports (crashreport.py): the automatic switch, and the Logs window (logs.js, the same one the support strip's
// Logs button opens) to send logs by hand. Rows of the Advanced grid (OnlineLines), laid out like the CPU line:
// label | what the button does | button, the switch under it. 1.01: on unless the player turns them off (owner 2026-12-03).
function Reports({ r }) {
  return html`
    <span class="field-label">Reports</span>
    <span class="su-fw"><span class="su-fwt">Every log, in one place</span></span>
    <${Button} small onClick=${() => call('logs_open')}>Logs<//>
    <${Option} on=${r.on} title="Send reports by itself"
      sub="After a crash, or a match that ended early, send the game's log and the save files it used to the Overtime server. On unless you turn it off."
      onChange=${(v) => call('mp_set_reports', v)}/>
    ${r.note && html`<span class="mp-note su-row-note">${r.note}</span>`}
    ${r.error && html`<span class="mp-note bad su-row-note" role="alert">${r.error}</span>`}`;
}

function Advanced({ setup, reports }) {
  const [open, setOpen] = useState(false);
  return html`<div class=${cls('mp-adv', open && 'open')}>
    <button type="button" class="mp-adv-head" aria-expanded=${open} onClick=${() => setOpen(!open)}>
      <span class="mp-adv-main"><span class="mp-lbl caps">Advanced</span><span class="mp-adv-d">Server address, CPU check, reports, ${setup.online && setup.online.firewall ? 'firewall (optional), ' : ''}what the server keeps</span></span>
      <${Chevron}/>
    </button>
    ${open && html`<div class="mp-adv-body"><${OnlineLines} s=${setup}><${Reports} r=${reports}/><//><${Privacy}/></div>`}
  </div>`;
}

// 1.03 (owner's step 1): column 1 folds to a slim rail (the choice is remembered by the app: mp_set_you_hidden); the
// rail shows whether anything needs fixing and a press on it opens the column again
function Rail({ fix }) {
  const show = () => call('mp_set_you_hidden', false);
  return html`<div class="mp-rail" role="button" tabIndex="0" aria-expanded="false" title="Show You and pre-flight" onClick=${show}
      onKeyDown=${(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); show(); } }}>
    <span class="btn ghost small" aria-hidden="true">›</span>
    <span class="mp-rail-t">You and pre-flight</span>
    <span class="sp"></span>
    <span title=${fix ? `${fix} ${fix === 1 ? 'thing' : 'things'} to fix` : 'Ready'}><${Mark} tone=${fix ? 'bad' : 'good'}/></span>
  </div>`;
}

function You({ s, setup, go, board }) {
  const lobbyOpen = !!s.lobby;
  const rows = checkRows(s, go);
  const fix = rows.filter((c) => c.tone === 'bad').length;
  const hud = s.you.hud;
  return html`<${Rail} fix=${fix}/><${Card} n=${1} title="You and pre-flight" className="mp-card-fill"
      aside=${html`<${Button} small kind="ghost" title="Hide this column" onClick=${() => call('mp_set_you_hidden', true)}>‹ Hide<//>`}>
    <div class="mp-body mp-fill">
      ${!s.you.shadnet?.npid && !s.you.ext && html`<${Name} you=${s.you}/>`}
      <${Identity} you=${s.you}/>
      ${fix > 0 && html`<div class="mp-notice bad"><b>${fix} ${fix === 1 ? 'thing' : 'things'} to fix</b>
        <span>before a lobby can start the game.</span></div>`}
      ${s.lag && html`<div class="mp-note warn">${lagNote(s.lag)}</div>`}
      <div class="mp-checks">${rows.map((c) => html`<${Check} key=${c.key} c=${c} action=${c.action}/>`)}</div>
      ${s.error && html`<div class="mp-note bad" role="alert">${s.error}</div>`}
      ${s.error && !lobbyOpen && html`<div class="mp-row"><${Button} small onClick=${() => call('mp_refresh')}>Check again<//></div>`}
      <div class="mp-hl"></div>
      <div class="mp-lbl caps">When the game starts</div>
      <${Option} on=${s.you.press && s.you.presses !== false} disabled=${s.you.presses === false}
        title="App skips the title screen"
        sub=${s.you.presses === false ? 'Windows only: press ✕ on the title screen yourself.' : 'Presses ✕ for you, twice.'}
        onChange=${(v) => call('mp_set_press', v)}/>
      ${hud && html`<${Option} on=${hud.on && hud.available} disabled=${!hud.available} title="Chat and results in game"
        sub=${hud.available ? 'Toasts and the result card, only over the game window.' : 'Windows only.'}
        onChange=${(v) => call('mp_set_hud', v)}/>`}
      ${hud && hud.link !== undefined && html`<${Option} on=${hud.link && hud.available} disabled=${!hud.available}
        title="Connection in the corner"
        sub=${hud.available ? 'Ping and packet loss, top right of the game window, while a match runs.' : 'Windows only.'}
        onChange=${(v) => call('mp_set_link', v)}/>`}
      ${hud && hud.live !== undefined && html`<${Option} on=${hud.live && hud.live_available}
        disabled=${!hud.live_available} title="Share my online games live"
        sub=${hud.live_available ? 'Score, period and clock of your online matches, for the Online card.' : 'Windows only.'}
        onChange=${(v) => call('mp_set_live', v)}/>`}
      ${hud && hud.record !== undefined && html`<${Option} on=${hud.record && hud.live_available}
        disabled=${!hud.live_available} title="Record my offline games"
        sub=${hud.live_available ? 'Keeps each game you play offline (no server) as a replay on this PC.' : 'Windows only.'}
        onChange=${(v) => call('mp_set_record', v)}/>`}
      ${board && html`<${Option} on=${!board.hidden} title="Show me on the web board"
        sub='Off: the public web board shows you as "Hidden player".' onChange=${(v) => call('mp_set_hidden', !v)}/>`}
      <div class="mp-spacer"></div>
      ${setup && setup.online && html`<${Advanced} setup=${setup} reports=${s.reports || {}}/>`}
    </div>
  </${Card}>`;
}

// --- 2 Lobby, none open yet: the host row, the public list, how a match comes about ------------------------------------
// 0.97.0 (owner 2026-11-15): no join-by-code row and no code on the lobby: every lobby is in the public list, joined
// from there; the three steps are titles only
const HOWTO = ['Create or join', 'Everyone presses Ready', 'NHL 19 starts by itself'];

function HowTo() {
  return html`<div class="mp-howto">${HOWTO.map((t, i) => html`<div class="mp-howto-step" key=${i}>
    <span class="mp-ftag">${i + 1}</span><b>${t}</b></div>`)}</div>`;
}

// the lobby closed by itself after its game (0.97.0): a lobby has no use once its match is over
function Closed({ text }) {
  return html`<div class="mp-notice info mp-closed" role="status"><span class="sp"><b>Lobby closed.</b> ${text}</span>
    <${Button} small kind="ghost" onClick=${() => call('mp_dismiss_closed')}>OK<//></div>`;
}

function Pick({ s, go }) {
  const [kind, setKind] = useState('quick');   // 0.90.0: a quick pair, or a CHEL (World of Chel) party
  const chelModes = s.chel_modes || [];
  const [chelMode, setChelMode] = useState(chelModes.length ? chelModes[0].mode : 'chel_dropin');
  // 0.97.0: every lobby is public (nobody could join a private one without its code); everyone picks Home or Away in
  // the lobby (the old split flag stays off)
  const create = () => (kind === 'chel' ? call('mp_create_chel', chelMode, true, false) : call('mp_create', true));
  const idle = !s.busy;
  const patch = s.checks.find((c) => c.key === 'patch');
  return html`<div class="mp-body mp-fill mp-pick">
    ${s.closed && html`<${Closed} text=${s.closed}/>`}
    ${patch && patch.tone === 'bad' && html`<div class="mp-notice caution">
      <svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true" class="mp-warn"><path d="M10 2l9 16H1z" fill="none" stroke="currentColor" stroke-width="2"/>
        <path d="M10 8v5M10 15v1" stroke="currentColor" stroke-width="2"/></svg>
      <span class="sp"><b>${patch.go === 'setup' ? 'Find NHL 19 in Setup first.' : 'Patch the game first.'}</b>${' '}Patch: ${patch.text},
        so a lobby cannot start NHL 19.</span>
      ${patch.go && html`<${Button} small kind="caution" onClick=${() => go && go(patch.go)}>Open ${GO_TEXT[patch.go] || 'it'}<//>`}
    </div>`}
    <div class="mp-tile host mp-host">
      <div class="mp-tile-t caps">Host a lobby</div>
      <div class="mp-host-row">
        ${chelModes.length > 0 && html`<${Segmented} options=${KIND_OPTIONS} value=${kind} onChange=${setKind}/>`}
        ${kind === 'chel' && html`<div class="mp-chel-pick">
          <${Select} value=${chelMode} options=${chelModes.map((m) => ({ value: m.mode, label: m.name }))} onChange=${setChelMode}/></div>`}
        <${Button} kind="gold" big disabled=${!idle} onClick=${create}>${kind === 'chel' ? 'Create CHEL lobby' : 'Create lobby'}<//>
      </div>
    </div>
    <div class="mp-public">
      <div class="mp-row"><span class="mp-lbl caps">Public lobbies</span><span class="sp"></span>
        <${Button} small kind="ghost" disabled=${!idle} onClick=${() => call('mp_refresh')}>Refresh<//></div>
      ${s.lobbies.length
        ? html`<div class="mp-list">${s.lobbies.map((l) => html`<div class="mp-lobby-row" key=${l.code}>
            <span class="who">${l.host}</span>
            <${Tag} tone=${l.kind === 'chel' ? 'accent' : 'info'}>${l.kind === 'chel' ? 'CHEL' : 'Quick'} · ${l.game}<//>
            <span class="age">${l.players}/${l.cap}${l.split ? ' · Home/Away' : ''} · ${l.age}</span>
            <${Button} small disabled=${!idle} onClick=${() => call('mp_join', l.code)}>Join<//></div>`)}</div>`
        : html`<div class="mp-public-empty"><div><div class="mp-public-t">No public lobbies right now</div>
            <div class="mp-public-d">Create one above: it shows here for your friends.</div></div></div>`}
    </div>
    <${HowTo}/>
  </div>`;
}

function Player({ p, launching, chel, ones }) {
  // 0.97.0 (owner): no "roster ok" or "game differs" tags; a roster that differs still says so (it blocks the start)
  const roster = p.roster === 'mismatch' ? html`<${Tag} tone="bad">roster differs<//>` : null;
  return html`<div class=${cls('mp-player', p.ready && 'ready')}>
    <span class="mp-player-name">${p.name}${p.you && html`<span class="you caps">you</span>`}</span>
    <div class="mp-marks">
      ${launching && chel && p.bench ? html`<${Tag} tone="caution">next match<//>`
        : launching ? html`<${Tag} tone="info">${STAGE_TEXT[p.stage] || p.stage}<//>`
        : html`<${Tag} tone=${p.ready ? 'good' : 'caution'}>${p.ready ? 'ready' : 'not ready'}<//>`}
      ${launching && chel && !p.bench && !ones && html`<${Tag} tone="accent">${SIDE_NAMES[p.side] || 'Home'}<//>`}
      ${p.build && html`<${Tag} title="The shadPS4 build this player's game plays on (from their last Ready): each player picks their own">${p.build}<//>`}
      ${roster}
    </div>
    ${launching && p.screen && html`<div class=${cls('mp-screen', 'tone-' + p.screen.tone)}
      title="Where this player's NHL 19 is, from what it sends the server">In game: ${p.screen.text}</div>`}
  </div>`;
}

// 0.90.0 CHEL lobbies: a World of Chel party of 1 up to the mode's cap, open or split into Home and Away
const KIND_OPTIONS = [
  { value: 'quick', label: 'QUICK' },
  { value: 'chel', label: 'CHEL' },
];
const SIDE_NAMES = ['Home', 'Away'];
const CHEL_MODE_NAMES = {
  chel_dropin: 'Drop-in 6s', chel_dropin3: 'Drop-in 3s', chel_gm3on3: 'Drop-in 3-on-3', chel_ones: 'Ones',
  chel_proam: 'Pro-Am', chel_club: 'Club 6s', chel_club3: 'Club 3s', chel_playoffs: 'Club playoffs 6s',
  chel_playoffs3: 'Club playoffs 3s', chel_otp: 'Online Team Play',
};

function ChelPlayers({ l, launching }) {
  const room = Math.max(0, l.cap - l.players.length);
  if (!l.split && !l.picks) {
    return html`<div class="mp-players">
      ${l.players.map((p) => html`<${Player} key=${p.name + p.you} p=${p} launching=${launching} chel ones=${l.mode === 'chel_ones'}/>`)}
      ${room > 0 && html`<div class="mp-player empty">Room for ${room} more${launching ? ' (next match)' : ''}</div>`}
    </div>`;
  }
  const pick = l.side_pick;
  // both sides line up (owner 2026-11-15): the same header height whether or not it has the switch button, and an
  // empty side is one tile as tall as a player's
  return html`<div class="mp-sides">${[0, 1].map((side) => {
    const on = l.players.filter((p) => p.side === side);
    return html`<div key=${side} class="mp-players mp-chel-side">
      <div class="mp-side-head"><span class="mp-lbl caps">${SIDE_NAMES[side]}</span>
        <span class="mp-side-n">${on.length}/${l.cap / 2}</span><span class="sp"></span>
        ${pick && pick.edit && pick.mine !== side && on.length < l.cap / 2
          && html`<${Button} small kind="primary" onClick=${() => call('mp_side', side)}>Play ${SIDE_NAMES[side]}<//>`}</div>
      ${on.map((p) => html`<${Player} key=${p.name + p.you} p=${p} launching=${launching} chel/>`)}
      ${!on.length && html`<div class="mp-player empty">CPU</div>`}
    </div>`;
  })}</div>`;
}

// the CHEL lobby's mode (the host picks it before Ready); World of Chel takes its other settings in the game
// 0.98.0: a drop-in lobby's match settings. The server puts them on the lobby's game (nothing is baked); only the
// period length is seen working in a CHEL match so far, so the card says the rest are not yet confirmed.
function ChelRules({ r, host, hostName }) {
  const edit = r.can_edit;
  if (!r.on) return html`<div class="mp-note">This mode takes its settings in the game. Drop-in 6s and 3s take the lobby's.</div>`;
  return html`
    <div class="mp-rules">${r.rows.map((row) => {
      const picked = row.options.find((o) => o.value === row.value);
      return html`<label key=${row.key} class=${cls('mp-rule', row.value !== '' && 'changed')}
          title=${row.proven ? 'Seen working in a World of Chel match' : 'Not yet confirmed in a World of Chel match'}>
        <span class="mp-rule-label caps">${row.label}${row.proven ? '' : ' *'}</span>
        ${edit
          ? html`<${Select} value=${row.value} options=${row.options} onChange=${(v) => call('mp_set_chel_rule', row.key, v)}/>`
          : html`<span class="mp-rule-value">${picked ? picked.label : row.value}</span>`}
      </label>`;
    })}</div>
    <div class="mp-note">The server puts these on your lobby's game. If it meets another lobby, the game plays one
      lobby's settings. * Not yet confirmed in a World of Chel match: only the period length is seen working so far.</div>
    ${edit && html`<div class="mp-row"><span class="mp-note">Changing a setting clears Ready for everyone.</span><span class="sp"></span>
      <${Button} small kind="ghost" disabled=${r.is_default} onClick=${() => call('mp_reset_chel_rules')}>Reset to default<//></div>`}
    ${!host && html`<div class="mp-note">${hostName || 'The host'} picks the settings for your lobby's game.</div>`}
    ${host && !edit && html`<div class="mp-note">The game is starting: the settings are fixed now.</div>`}`;
}

// 0.99.1 (owner 2026-11-23): the stat level of every created player in the lobby's game. It rides in the host's match
// setup, so every member's game plays it; players the game brings in from outside the lobby keep their own 99.
function ChelStats({ s, hostName }) {
  const picked = s.options.find((o) => o.value === s.level);
  const shown = picked ? picked.label : s.level === 'custom' ? 'Custom' : '99 (max)';
  return html`
    <div class=${cls('mp-rule', s.level && s.level !== '99' && 'changed')}>
      <span class="mp-rule-label caps">Player stats</span>
      ${s.can_edit
        ? html`<${Select} value=${s.level || '99'} options=${s.options} onChange=${(v) => call('mp_set_chel_stats', v)}/>`
        : html`<span class="mp-rule-value">${shown}</span>`}
    </div>
    <div class="mp-note">Every created player in your lobby's game, on both teams, plays at this level. Players the game
      brings in from outside your lobby keep 99.${s.can_edit ? ' Changing it clears Ready for everyone.' : ''}
      ${s.applied ? '' : ' Not applied: a player in the lobby has an app too old for match setups.'}</div>
    ${!s.can_edit && html`<div class="mp-note">${hostName || 'The host'} picks the player stats.</div>`}`;
}

function ChelCard({ l, modes }) {
  const options = (modes || []).map((m) => ({ value: m.mode, label: m.name }));
  const r = l.chel_rules, lv = l.chel_stats && l.chel_stats.level;
  const stats = lv && lv !== '99' ? (lv === 'stock' ? ' · stock stats' : lv === 'custom' ? ' · custom stats' : ` · stats ${lv}`) : '';
  return html`<${Card} n=${3} title="World of Chel"
      aside=${r && r.on ? html`<${Tag} tone=${r.is_default && !stats ? 'info' : 'accent'}>${r.summary}${stats}<//>` : null}>
    <div class="mp-body mp-rules-body">
      <div class="mp-rule mp-mode-pick"><span class="mp-rule-label caps">Mode</span>
        ${l.mode_pick && l.mode_pick.edit && options.length
          ? html`<${Select} value=${l.chel_mode} options=${options} onChange=${(v) => call('mp_set_mode', v)}/>`
          : html`<span class="mp-rule-value">${l.game}</span>`}</div>
      ${l.chel_stats && html`<${ChelStats} s=${l.chel_stats} hostName=${l.host_name}/>`}
      ${r && html`<${ChelRules} r=${r} host=${l.host} hostName=${l.host_name}/>`}
    </div>
  </${Card}>`;
}

// 0.96.0: the host's countdown. The server sends the seconds left on each poll (3 s); the page counts in between.
// 0.97.0 (owner): the app no longer offers one (everyone ready starts the game); a countdown a host on an older app
// started still shows its clock, and the host can cancel a start.
function useLeft(left) {
  const [base, setBase] = useState({ left, at: Date.now() });
  const [, tick] = useState(0);
  useEffect(() => { setBase({ left, at: Date.now() }); }, [left]);
  useEffect(() => {
    if (left == null) return undefined;
    const id = setInterval(() => tick((n) => n + 1), 500);
    return () => clearInterval(id);
  }, [left]);
  if (base.left == null) return null;
  return Math.max(0, base.left - Math.floor((Date.now() - base.at) / 1000));
}

const clockText = (sec) => `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, '0')}`;

function Countdown({ l }) {
  const c = l.countdown;
  const left = useLeft(c ? c.left : null);
  if (!c) return null;
  const starting = l.state === 'launching';
  const cancel = c.edit && (left != null || starting);
  if (left == null && !cancel) return null;
  return html`<div class="mp-countdown">
    ${left != null && html`<span class="mp-countdown-big" aria-live="polite">${clockText(left)}</span>`}
    <span class="mp-countdown-d">${left != null ? (left > 0 ? 'until the ready players start' : 'Starting...')
      : 'The game is starting.'}</span>
    <span class="sp"></span>
    ${cancel && html`<${Button} small kind="ghost" onClick=${() => call('mp_start', 0)}>Cancel start<//>`}
  </div>`;
}

function ChelPath({ l }) {
  if (!l.path || !l.path.length) return null;
  return html`<div class="mp-path"><span class="mp-path-t caps">In NHL 19</span>
    ${l.path.map((step, i) => html`<span key=${i} class=${cls('mp-path-step', i === l.path.length - 1 && 'pick')}>${step}</span>${i < l.path.length - 1 && html`<span class="mp-path-arrow" aria-hidden="true">→</span>`}`)}
  </div>`;
}

const HOTKEY_HINT = 'Ctrl+Shift+F1 to F6 sends a phrase while you play';

// lobby chat: the last lines, a box, and the quick phrases; the same lines show over the game when the HUD is on
function Chat({ chat, hud }) {
  const [text, setText] = useState('');
  const send = (t) => { const v = t.trim(); if (v) call('mp_say', v); };
  const sendBox = () => { send(text); setText(''); };
  const phrases = (hud && hud.phrases) || [];
  return html`<div class="mp-chat">
    <div class="caps mp-sub">Chat</div>
    <div class="mp-chat-log" role="log" aria-live="polite">
      ${chat.length ? chat.map((c) => html`<div key=${c.n} class=${cls('mp-chat-line', c.mine && 'mine')}>
          <b>${c.mine ? 'You' : c.name}</b><span>${c.text}</span></div>`)
        : html`<div class="mp-chat-empty">Say hi. Lines are not saved: they go when the lobby closes.</div>`}
    </div>
    <div class="mp-chat-in">
      <input class="field" placeholder="Message" maxlength="140" value=${text} spellcheck="false"
        onInput=${(e) => setText(e.target.value)} onKeyDown=${(e) => { if (e.key === 'Enter') sendBox(); }}/>
      <${Button} small disabled=${!text.trim()} onClick=${sendBox}>Send<//>
    </div>
    ${phrases.length > 0 && html`<div class="mp-chat-quick">${phrases.map((p, i) => html`<button key=${i} type="button"
        class="mp-chat-chip" title=${`Ctrl+Shift+F${i + 1}`} onClick=${() => send(p)}>${p}</button>`)}</div>`}
    ${hud && hud.on && hud.available && html`<div class="mp-note">${HOTKEY_HINT}.</div>`}
  </div>`;
}

// 1.01 O2: the last match's worst ping at 200 ms or more (NHL 19's NETWORK_STATISTIC_YELLOW_PING_TIMES; the server's
// copy of the game's link reports, so it shows on Linux too, where the corner readout cannot). A VPN is the cause a
// player can change.
export function lagNote(lag) {
  return `Your last match ran at up to ${lag.ping} ms ping, which is high for NHL 19. A VPN on either PC adds lag: `
    + 'turn it off for online games.';
}

// 1.01 O1: the pair searched on different rosters (the lobby's waiting "criteria differ (ROSTERCRC)"). The game gets the
// match's roster when Online Versus opens and PLAY finds its CRC out of date (docs/notes/lobby.md "Host roster"), so the
// cure is to open the mode again, not the Roster tab's Update. Whose roster: the server's online one, or the host's own
// (sent at Ready).
export function rosterDiffer(l) {
  const mode = l.roster_mode && l.roster_mode.mode;
  const host = l.host ? 'your roster' : `${l.host_name || 'the host'}'s roster`;
  const whose = mode === 'host' ? `${host} (sent at Ready)`
    : mode === 'server' ? "the Overtime server's online roster" : "the match's roster";
  return `You and ${l.partner || 'your friend'} searched on different rosters. On both PCs, back out of Online Versus to `
    + `the main menu, open it again and press PLAY: the game then downloads ${whose}.`;
}

function Lobby({ s }) {
  const l = s.lobby;
  const launching = l.state === 'launching' || l.state === 'matched';
  const chip = STATE_CHIP[l.state] || { tone: 'info', text: l.state };
  const differ = l.waiting && /ROSTERCRC/.test(l.waiting);
  const chel = l.kind === 'chel';
  const canReady = l.state === 'full' || (chel && l.state === 'open');   // a CHEL party may be one player
  return html`<${Card} n=${2} title=${chel ? 'Lobby · CHEL' : 'Lobby'} className="mp-stage"
      aside=${html`<${Tag} tone=${chip.tone}>${chip.text}<//>${l.waiting && html` <${Tag} tone="caution">${l.waiting}<//>`}`}>
    <div class="mp-body">
      ${chel && l.wrong_mode && html`<div class="mp-notice bad"><b>Wrong mode</b><span>${l.waiting}</span></div>`}
      ${chel && l.bench && launching && html`<div class="mp-notice info"><span class="sp"><b>The others started without you.</b></span></div>`}
      ${chel && html`<${ChelPath} l=${l}/>`}
      ${chel && html`<${Countdown} l=${l}/>`}
      ${chel ? html`<${ChelPlayers} l=${l} launching=${launching}/>` : html`<div class="mp-players">
        ${l.players.map((p) => html`<${Player} key=${p.name + p.you} p=${p} launching=${launching}/>`)}
        ${l.players.length < 2 && html`<div class="mp-player empty">Waiting for a friend</div>`}
      </div>`}
      ${differ && html`<div class="mp-note warn">${rosterDiffer(l)}</div>`}
      ${!launching && html`<div class="mp-row">
        ${l.state === 'open' && !chel && html`<${Button} kind="gold" big disabled>Waiting for a friend<//>`}
        ${canReady && !l.me_ready && html`<${Button} kind="gold" big disabled=${!!s.busy}
          onClick=${() => call('mp_ready', true)}>${s.prep ? 'Getting ready...' : 'Ready'}<//>`}
        ${canReady && l.me_ready && html`<${Button} kind="gold" big disabled>${chel ? (l.split ? 'Waiting for both sides' : l.players.length < 2 ? 'Waiting for friends' : 'Waiting for the others') : `Waiting for ${l.partner}`}<//>
          <${Button} small kind="ghost" onClick=${() => call('mp_ready', false)}>Not ready<//>`}
        <span class="sp"></span>
        <${Button} small kind="ghost" onClick=${() => call('mp_leave')}>Leave<//>
      </div>`}
      ${s.prep && html`<div class="mp-note">${s.prep}</div>`}
      ${launching && chel && html`<div class="mp-note">In the dressing room pick your position and press Play.</div>`}
      ${launching && html`<div class="mp-row">
        ${chel && l.bench && l.state === 'launching' && (l.me_ready
          ? html`<${Button} small kind="ghost" onClick=${() => call('mp_ready', false)}>Not ready<//>`
          : html`<${Button} kind="gold" disabled=${!!s.busy} onClick=${() => call('mp_ready', true)}>${s.prep ? 'Getting ready...' : 'Ready: come along'}<//>`)}
        <span class="sp"></span><${Button} small kind="ghost" onClick=${() => call('mp_leave')}>Leave<//></div>`}
      ${l.players.length > 1 && l.chat && html`<${Chat} chat=${l.chat} hud=${s.you.hud}/>`}
    </div>
  </${Card}>`;
}

// the match rules: the host picks them before Ready, the partner sees them; both games then play these
const ROSTER_OPTIONS = [
  { value: 'server', label: 'Server roster' },
  { value: 'host', label: "Host's own roster" },
];

// whose roster the match plays on: the server's online roster, or the host's own (its app uploads it at Ready and the
// guest's game downloads it, as a shared roster in the PS3 legacy app)
// one compact tile among the rules; its note (host's own roster) goes under the grid
function RosterRule({ roster }) {
  const own = roster.mode === 'host';
  const picked = ROSTER_OPTIONS.find((o) => o.value === roster.mode);
  return html`<label class=${cls('mp-rule', own && 'changed')}>
    <span class="mp-rule-label caps">Roster</span>
    ${roster.edit
      ? html`<${Select} value=${roster.mode} options=${ROSTER_OPTIONS} onChange=${(v) => call('mp_roster_mode', v)}/>`
      : html`<span class="mp-rule-value">${picked ? picked.label : roster.mode}</span>`}
  </label>`;
}

// 1.00.0 (owner: a toggle for players far from the server): how the match connects. Through the server (the relay,
// default) or Direct P2P (experimental): each game is told the other's internet address. The host picks; the guest's
// Ready agrees. A direct game that never connects puts the lobby back on the server (Python, lobby.direct_failed).
const NET_OPTIONS = [
  { value: 'server', label: 'Server (default)' },
  { value: 'p2p', label: 'Direct P2P (test)' },
];

function NetRule({ net }) {
  const p2p = net.mode === 'p2p';
  const options = net.open ? NET_OPTIONS : NET_OPTIONS.filter((o) => o.value === 'server' || o.value === net.mode);
  const picked = NET_OPTIONS.find((o) => o.value === net.mode);
  return html`<label class=${cls('mp-rule', p2p && 'changed')}
      title="How the two games connect: through the Overtime server, or straight to each other (experimental)">
    <span class="mp-rule-label caps">Connection</span>
    ${net.edit
      ? html`<${Select} value=${net.mode} options=${options} onChange=${(v) => call('mp_net', v)}/>`
      : html`<span class="mp-rule-value">${picked ? picked.label : net.mode}</span>`}
  </label>`;
}

function NetNote({ net, host, hostName }) {
  if (net.mode !== 'p2p') return null;
  const who = host ? 'You picked it' : `${hostName || 'The host'} picked it`;
  const text = `${who}: the two games connect straight to each other, not through the Overtime server. It can lower `
    + "the ping for players far from Europe. Each game gets the other player's internet address."
    + (host ? '' : ' Pressing Ready agrees to it.')
    + ' Some home routers need UDP port 3659 forwarded to this PC. If the games cannot reach each other, the next game'
    + ' goes through the server.';
  return html`<div class="mp-note warn"><b>Direct P2P (experimental).</b>${' ' + text}${!net.open
    && html`${' '}<b>Direct P2P is switched off on the server now, so the game goes through the server.</b>`}</div>`;
}

// 0.98.0 (a tester: the host's changes did not reach the match): the host sees what Ready sent (or will send) and its
// CRC; a change after Ready un-readies them (Python), so the match never plays an older roster than the one open here
function RosterNote({ roster, host, hostName }) {
  if (roster.mode !== 'host') return null;
  const crc = roster.crc ? ` (CRC ${roster.crc})` : '';
  if (!host) {
    return html`<div class="mp-note">${hostName || 'The host'} plays their own roster.
      ${roster.uploaded ? `Your game downloads it when you press PLAY${crc}.` : 'It is sent when they press Ready.'}</div>`;
  }
  const what = roster.note && !roster.late ? ''     // changed after Ready: the next Ready sends it (the note says so)
    : roster.sent
    ? `Sent at Ready: ${roster.sent}${crc}. Both games download it when you press PLAY.`
    : roster.none_open
      ? `No roster is open here, so Ready sends ${roster.will}. To play your own players, lines and positions, open your roster on the Setup tab first.`
      : `Ready sends ${roster.will}, with your players, lines and positions (saved or not). Both games download it.`;
  return html`<div class=${cls('mp-note', (roster.note || (roster.none_open && !roster.sent)) && 'warn')}>
    ${roster.note && html`<b>${roster.note}</b> `}${what}
    ${!roster.note && !roster.late && ' A change after Ready un-readies you, so it goes with your next Ready.'}</div>`;
}

// the game the lobby plays: Online Versus, Shootout or Threes (the host picks; the others grey out the rules they have not)
const MODE_OPTIONS = [
  { value: 'versus', label: 'VERSUS' },
  { value: 'shootout', label: 'SHOOTOUT' },
  { value: 'threes', label: 'THREES' },
];

function ModePick({ mode, pick }) {
  return html`<div class="mp-rule mp-mode-pick">
    <span class="mp-rule-label caps">Game</span>
    <${Segmented} options=${MODE_OPTIONS} value=${mode} disabled=${!pick.edit} onChange=${(v) => call('mp_set_mode', v)}/>
  </div>`;
}

function Rules({ rules, host, hostName, roster, net, mode, modePick }) {
  const edit = rules.can_edit;
  return html`<${Card} n=${3} title="Match rules"
      aside=${html`<${Tag} tone=${rules.is_default ? 'info' : 'accent'}>${rules.summary}<//>`}>
    <div class="mp-body mp-rules-body">
      ${modePick && html`<${ModePick} mode=${mode} pick=${modePick}/>`}
      ${mode === 'shootout' && html`<div class="mp-note">Shootout: 1 against 1 penalty shots; the greyed rules do not apply. Counts in the same rating.</div>`}
      ${mode === 'threes' && html`<div class="mp-note">Threes: 3 on 3 with its own rules, so every rule is greyed. Counts in the same rating.</div>`}
      <div class="mp-rules">${roster && html`<${RosterRule} roster=${roster}/>`}${net && html`<${NetRule} net=${net}/>`}${rules.rows.map((r) => {
        const picked = r.options.find((o) => o.value === r.value);
        return html`<label key=${r.key} class=${cls('mp-rule', r.value !== r.default && 'changed', r.off && 'off')}
            title=${r.off ? 'Does not apply to ' + (mode === 'threes' ? 'Threes' : 'Shootout') : null}>
          <span class="mp-rule-label caps">${r.label}</span>
          ${edit && !r.off
            ? html`<${Select} value=${r.value} options=${r.options} onChange=${(v) => call('mp_set_rule', r.key, v)}/>`
            : html`<span class="mp-rule-value">${picked ? picked.label : r.value}</span>`}
        </label>`;
      })}</div>
      ${roster && html`<${RosterNote} roster=${roster} host=${host} hostName=${hostName}/>`}
      ${net && html`<${NetNote} net=${net} host=${host} hostName=${hostName}/>`}
      ${edit && html`<div class="mp-row"><span class="mp-note">Changing a rule clears Ready for both of you.</span><span class="sp"></span>
        <${Button} small kind="ghost" disabled=${rules.is_default} onClick=${() => call('mp_reset_rules')}>Reset to default<//></div>`}
      ${!host && html`<div class="mp-note">${hostName || 'The host'} picks the rules. Both games play them.</div>`}
      ${host && !edit && html`<div class="mp-note">The game is starting: the rules are fixed now.</div>`}
    </div>
  </${Card}>`;
}

function Game({ game }) {
  const failed = game.phase === 'failed';
  return html`<${Card} n=${4} title="Game" aside=${game.steps.length ? 'About 2 minutes' : null}>
    <div class="mp-body">
      ${game.steps.length > 0 && html`<div class="mp-steps">${game.steps.map((st, i) => html`<div key=${i}
          class=${cls('mp-step', st.state)}><span class="n">${st.state === 'done' ? '✓' : i + 1}</span>${st.text}
          <span class="sp"></span>${st.state === 'now' && html`<${Tag} tone="accent">now<//>`}</div>`)}</div>`}
      ${failed && html`<div class="mp-steps"><div class="mp-step fail"><span class="n">!</span>${game.note}</div></div>`}
      ${!failed && game.note && html`<div class="mp-note">${game.note}</div>`}
      ${game.warn && html`<div class="mp-note"><b>${game.warn}</b></div>`}
      ${game.manual && !failed && html`<div class="mp-manual">Not moving? Press <b>✕</b> on the title screen (twice if the
        first only wakes the window). The game then goes to Online ${game.game || 'Versus'} by itself.</div>`}
      ${game.again && html`<div class="mp-row"><${Button} small onClick=${() => call('mp_launch_now')}>Start the game again<//></div>`}
    </div>
  </${Card}>`;
}

// --- History: recent matches and the players table; a click on a player opens the pop-up; "Enter result" the form ------
const STATUS_TONE = { good: 'good', bad: 'bad', caution: 'caution', info: 'info' };

function Side({ p }) {
  return html`<span class=${cls('mp-side', p.won && 'won', p.you && 'you')}>
    <span class="mp-side-name">${p.name}</span>${p.team && html`<span class="mp-team">${p.team}</span>`}</span>`;
}

const signed = (n) => (n > 0 ? '+' : '') + n;

// a team match (World of Chel): each side is its players' names, my side first
const teamSide = (x) => ({ name: x.names.join(', '), won: x.won, you: x.you, score: x.score, team: null });

// Ones (2-4 players, each for himself): my side against the rest, each with his goals; the score is mine against the best
const restSide = (rest) => ({
  name: rest.map((x) => `${x.names.join(', ')}${x.score != null ? ` (${x.score})` : ''}`).join(' · '),
  won: rest.some((x) => x.won), you: false, team: null,
  score: rest.every((x) => x.score != null) ? Math.max(...rest.map((x) => x.score)) : null,
});

// v1.00.0: under a World of Chel match, each player's own line from the game's report (a goalie's saves, a skater's
// goals, assists and +/-), my side first
function MatchLines({ sides }) {
  const shown = (sides || []).filter((x) => (x.lines || []).length > 0);
  if (!shown.length) return null;
  return html`<div class="mp-match-lines">${shown.map((x, i) => html`<div key=${i} class=${cls('mp-lines', x.you && 'you')}>
    ${x.lines.map((p) => html`<span class="mp-line" key=${p.name}><${PosTag} pos=${p.pos}/><b>${p.name}</b> ${p.line}</span>`)}</div>`)}</div>`;
}

const PosTag = ({ pos }) => (pos ? html`<span class=${cls('mp-pos', pos === 'G' && 'goalie')} title=${pos === 'G' ? 'Goalie' : 'Skater'}>${pos}</span>` : null);

// My World of Chel numbers: "As skater" and "As goalie" apart (owner 2026-11-24: goalies get their own metrics)
function WocPart({ title, p }) {
  return html`<div class="mp-woc-part">
    <div class="mp-woc-head"><span class="caps">${title}</span><span class="mp-note">${p.games} ${p.games === 1 ? 'game' : 'games'} · ${p.record}</span></div>
    <div class="mp-woc-cells">${p.cells.map((c) => html`<div class="mp-woc-cell" key=${c.label}><b>${c.value}</b><span>${c.label}</span></div>`)}</div>
    ${p.extra.length > 0 && html`<div class="mp-rates">${p.extra.map((r) => html`<span key=${r.label}><b>${r.value}</b> <span class="mp-note">${r.label}</span></span>`)}</div>`}
  </div>`;
}

function Woc({ w }) {
  if (!w) return null;
  return html`<div class="mp-woc"><div class="caps mp-sub">World of Chel <span class="mp-note">(from the game's own report of each game)</span></div>
    ${w.skater && html`<${WocPart} title="As skater" p=${w.skater}/>`}
    ${w.goalie && html`<${WocPart} title="As goalie" p=${w.goalie}/>`}</div>`;
}

const chelText = (mode) => (mode && mode.startsWith('chel_') ? `CHEL ${CHEL_MODE_NAMES[mode] || ''}`.trim() : '');

function MatchRow({ m, onReplay, replayOpen }) {
  const sides = m.team && m.sides && m.mode === 'chel_ones' ? onesPlaced(m.sides) : m.sides;
  const [a, b] = m.team && sides && sides.length === 2 ? sides.map(teamSide)
    : m.team && sides && sides.length > 2 ? [teamSide(sides[0]), restSide(sides.slice(1))] : m.players;
  const chelName = m.mode && m.mode.startsWith('chel_') ? ` · CHEL ${(CHEL_MODE_NAMES[m.mode] || '')}` : '';
  const shown = a.score != null && b.score != null;
  const score = shown ? `${a.score}–${b.score}` : (a.score != null ? `${a.score}–${b.score}?` : '–');
  const modeText = m.mode === 'shootout' ? ' · Shootout' : m.mode === 'threes' ? ' · Threes'
    : m.mode === 'versus' ? ' · Versus' : chelName;     // owner 2026-11-12: every row names its game
  // three parts (mockup): the first player with the match's state, the score, the second player with the buttons.
  // A confirmed match needs no tag (0.90.2, owner: the score says it); a live one has the red dot instead of a score.
  return html`<div class=${cls('mp-match', m.status, m.live && 'live')}>
    <div class="mp-match-a">
      <${Side} p=${a}/>
      <div class="mp-match-sub">
        ${m.live ? html`<span class="mp-live"><span class="mp-live-dot"></span>Live</span>`
          : m.status !== 'confirmed' && html`<${Tag} tone=${STATUS_TONE[m.tone] || 'info'}>${m.text}<//>`}
        <span class="mp-ago">${m.live ? m.live_text : m.ago}${modeText}${m.rules && m.rules !== 'Default rules' ? ` · ${m.rules}` : ''}</span>
        ${m.delta != null && html`<span class=${cls('mp-delta', m.delta > 0 && 'plus', m.delta < 0 && 'minus')}>${signed(m.delta)}</span>`}
      </div>
    </div>
    <span class=${cls('mp-score', m.status !== 'confirmed' && 'tentative', m.live && 'live')}
      title=${m.live ? (m.live_note || 'The game sends its score only at the end') : null}>${m.live ? 'LIVE' : score}</span>
    <div class="mp-match-b">
      <${Side} p=${b}/>
      <div class="mp-match-sub">
        ${m.mine && m.status === 'confirmed' && html`<${Button} small onClick=${() => call('mp_review_open', m.id)}>Review<//>`}
        ${m.entry && !m.live && html`<${Button} small kind=${m.entry.again ? 'ghost' : 'primary'} onClick=${() => call('mp_result_open', m.id)}>
          ${m.entry.again ? 'Change my result' : 'Enter result'}<//>`}
        ${m.replay && !m.live && onReplay && html`<${Button} small onClick=${() => onReplay(m.id, [a, b].map((x) => (x && (x.name || x.team)) || '?').join(' vs '))}>
          ${replayOpen ? 'Close replay' : 'Replay'}<//>`}
      </div>
    </div>
    ${m.team && html`<${MatchLines} sides=${m.sides}/>`}
  </div>`;
}

// one game in My games or the player window: a World of Chel game has no teams, so its score, then its mode
function GameMain({ m }) {
  if (m.for == null || m.status !== 'confirmed') return html`Against ${m.opponent}`;
  const chel = chelText(m.mode);
  return chel
    ? html`${m.for}–${m.against}<span class="mp-note"> against ${m.opponent}</span>`
    : html`${m.team || '?'} ${m.for}–${m.against} ${m.opp_team || '?'}<span class="mp-note"> against ${m.opponent}</span>`;
}

const gameMode = (m) => (m.mode === 'shootout' ? ' · Shootout' : m.mode === 'threes' ? ' · Threes' : chelText(m.mode) ? ` · ${chelText(m.mode)}` : '');

function PlayerRow({ p }) {
  return html`<button type="button" class=${cls('mp-prow', p.you && 'you')} onClick=${() => call('mp_history_player', p.pid)}>
    <span class="mp-prow-name">${p.name}${p.you && html`<span class="you caps">you</span>`}</span>
    <span class="mp-prow-tier"><${TierIcon} tier=${p.rank != null ? p.tier : p.rating != null ? 'Unranked' : null} size=${16}/>${p.rank != null ? p.tier : p.rating != null ? 'Placing' : ''}</span>
    <span class="mp-prow-n mp-rk">${p.rank != null ? '#' + p.rank : p.rating != null ? '\u2026' : ''}</span>
    <span class="mp-prow-n mp-rt" title=${p.tier || ''}>${p.rating != null ? p.rating : ''}</span>
    <span class="mp-prow-n">${p.w}</span><span class="mp-prow-n">${p.l}</span><span class="mp-prow-n">${p.played}</span>
    <span class=${cls('mp-prow-n', p.diff > 0 && 'plus', p.diff < 0 && 'minus')}>${p.diff > 0 ? '+' : ''}${p.diff}</span>
  </button>`;
}

// ranked players by rank, then those still placing by rating; the rest (an older server) as sent
const byRating = (a, b) => (a.rank != null ? a.rank : 1e6) - (b.rank != null ? b.rank : 1e6) || (b.rating || 0) - (a.rating || 0);

// Your rating (1.03, owner's step 1: the first row of the one Online card; its web-board switch is in column 1): the
// number, the tier (or the placing games), the last change, the record, a bar to the next tier (or to the rank), the
// record per game (Versus / Shootout / Threes)
function RateRow({ r }) {
  const placed = 5 - r.placing;
  const bar = r.ranked ? (r.next ? r.next.progress || 0 : 1) : placed / 5;
  const streak = Math.abs(r.streak) >= 2 ? `${Math.abs(r.streak)} ${r.streak > 0 ? 'wins' : 'losses'} in a row` : '';
  const extra = [...(r.modes || []).map((m) => `${m.name} ${m.record}`), streak].filter(Boolean);
  return html`<div class="mp-rate">
    <div class="mp-rate-top">
      <div class="mp-rating-n">${r.rating}</div>
      <${TierIcon} tier=${r.ranked ? r.tier : 'Unranked'} size=${34}/>
      <${Tag} tone=${r.ranked ? 'good' : 'info'}>${r.ranked ? r.tier : `Placing ${placed}/5`}<//>
      ${r.change != null && html`<span class=${cls('mp-delta', r.change > 0 && 'plus', r.change < 0 && 'minus')}>${signed(r.change)} last game</span>`}
      <span class="mp-rating-rec">Record ${r.record}</span>
    </div>
    <div class="mp-rate-bar">
      <div class="mp-progress" title=${r.ranked && r.next ? `${r.next.to_go} to ${r.next.name}` : null}>
        <span style=${{ width: `${Math.round(Math.min(1, Math.max(0, bar)) * 100)}%` }}></span></div>
      <div class="mp-rating-note">${r.ranked
        ? `#${r.rank} of ${r.of}${r.next ? ` · ${r.next.to_go} to ${r.next.name} (${r.next.at})` : ''}`
        : `${r.placing} more rated ${r.placing === 1 ? 'game' : 'games'} to get your rank`}</div>
    </div>
    ${extra.length > 0 && html`<div class="mp-rating-note">${extra.join(' · ')}</div>`}
  </div>`;
}

// My games (0.90.2, owner: compact, with charts, and a big view in its own window): the record with the form of the last
// games, a goals chart, my numbers per game against my opponents' as bars, the rates as meters, then each game.
const FORM = 10;        // results in the form strip

function GoalsChart({ rows, big }) {
  if (rows.length < 2) return null;
  const shown = rows.slice(-(big ? 40 : 20));
  const top = Math.max(1, ...shown.map((r) => Math.max(r.for, r.against)));
  const w = 100 / shown.length;
  const h = big ? 70 : 44;          // half height (for above the line, against below), in viewBox units
  return html`<div class=${cls('mp-chart', big && 'big')}>
    <div class="mp-chart-head"><span class="caps">Goals per game</span>
      <span class="mp-note"><i class="mp-key me"></i>scored <i class="mp-key them"></i>allowed · oldest left</span></div>
    <svg viewBox=${`0 0 100 ${h * 2 + 2}`} preserveAspectRatio="none" role="img"
        aria-label=${`Goals in my last ${shown.length} games`}>
      <line x1="0" x2="100" y1=${h + 1} y2=${h + 1} class="mp-chart-axis"/>
      ${shown.map((r, i) => {
        const up = (r.for / top) * h, down = (r.against / top) * h;
        return html`<g key=${r.id}><title>${`${r.result === 'W' ? 'Won' : 'Lost'} ${r.for}–${r.against}`}</title>
          <rect x=${i * w + w * 0.18} width=${w * 0.64} y=${h + 1 - up} height=${up} class=${cls('mp-bar-for', r.result === 'W' && 'won')}/>
          <rect x=${i * w + w * 0.18} width=${w * 0.64} y=${h + 1} height=${down} class="mp-bar-against"/></g>`;
      })}
    </svg>
  </div>`;
}

function VsRow({ a }) {
  const mineWins = a.share != null && (a.better === 'low' ? a.share < 0.5 : a.share > 0.5);
  return html`<div class="mp-vs" title=${`Total ${a.total}`}>
    <span class="mp-vs-label">${a.label}</span>
    <b class=${cls('mp-vs-me', mineWins && 'ahead')}>${a.value}</b>
    ${a.share != null
      ? html`<span class=${cls('mp-vs-bar', a.better === 'low' && 'low')}><span style=${{ width: `${Math.round(a.share * 100)}%` }}></span></span>`
      : html`<span class="mp-vs-bar none"></span>`}
    <span class="mp-vs-them">${a.them != null ? a.them : ''}</span>
  </div>`;
}

function MyGames({ g, big }) {
  const [open, setOpen] = useState(false);
  const o = g.overall;
  const form = g.games.filter((m) => m.result).slice(0, FORM).reverse();
  const diff = g.gf - g.ga;
  const vs = o && o.avg.some((a) => a.them != null);
  return html`<div class=${cls('mp-games', big && 'big')}>
    <div class="mp-gtop">
      <div class="mp-gsum">
        <span class="mp-tally-n">${g.w}–${g.l}</span>
        <span class="mp-gfacts"><span><b>${g.played}</b> ${g.played === 1 ? 'game' : 'games'}</span>
          <span>goals <b>${g.gf}–${g.ga}</b></span>
          <span class=${cls(diff > 0 && 'plus', diff < 0 && 'minus')}>${diff > 0 ? '+' : ''}${diff}</span></span>
      </div>
      ${form.length > 0 && html`<div class="mp-form-strip" title="The last games, newest right">
        ${form.map((m) => html`<span key=${m.id} class=${cls('mp-pill', m.result)}>${m.result}</span>`)}</div>`}
      ${!big && html`<${Button} small kind="ghost" title="My games in a big window" onClick=${() => setOpen(true)}>⤢ Big view<//>`}
    </div>
    ${open && html`<${Modal} full title="My games" onClose=${() => setOpen(false)}
        buttons=${html`<${Button} kind="primary" onClick=${() => setOpen(false)}>Close<//>`}>
      <${MyGames} g=${g} big/><//>`}
    <div class="mp-gcols">
      <div class="mp-gcol">
        <${GoalsChart} rows=${g.chart || []} big=${big}/>
        ${o && o.rates.length > 0 && html`<div class="mp-meters">${o.rates.map((r) => html`<div class="mp-meter" key=${r.label}>
          <span class="mp-meter-label">${r.label}</span><span class="mp-meter-bar"><span style=${{ width: `${Math.round(r.share * 100)}%` }}></span></span>
          <b>${r.value}</b></div>`)}</div>`}
      </div>
      <div class="mp-gcol">
        ${o
          ? html`<div class="mp-vs-head"><span class="caps">Per game</span>
              <span class="mp-note">over ${o.games} Versus ${o.games === 1 ? 'game' : 'games'} with the game's numbers</span>
              ${vs && html`<span class="mp-vs-legend caps"><span>Me</span><span>Them</span></span>`}</div>
            <div class="mp-vs-list">${o.avg.map((a) => html`<${VsRow} key=${a.key} a=${a}/>`)}</div>`
          : !g.shootout && !g.woc && html`<div class="mp-empty">No numbers yet. They come from the game's own match report after an
            online game; a result typed in the app has no numbers.</div>`}
      </div>
    </div>
    ${g.shootout && html`<div class="caps mp-sub">Shootout over ${g.shootout.games} ${g.shootout.games === 1 ? 'game' : 'games'}</div>
      <div class="mp-note">${g.shootout.line}</div>
      ${g.shootout.rates.length > 0 && html`<div class="mp-rates">${g.shootout.rates.map((r) => html`<span key=${r.label}><b>${r.value}</b> <span class="mp-note">${r.label}</span></span>`)}</div>`}`}
    <${Woc} w=${g.woc}/>
    <div class="caps mp-sub">Each game <span class="mp-note">(open one for its box score)</span></div>
    <div class="mp-recent">${g.games.map((m) => html`<details class=${cls('mp-game', m.result)} key=${m.id}>
      <summary class=${cls('mp-recent-row', m.result)}>
        <span class="mp-res">${m.result || '–'}</span>
        <span class="mp-recent-main"><${PosTag} pos=${m.pos}/><${GameMain} m=${m}/></span>
        <span class="mp-ago">${m.status === 'confirmed' ? '' : m.status + ' · '}${m.ago}${gameMode(m)}</span></summary>
      ${m.box.length
        ? html`<div class="mp-box"><div class="mp-box-row head caps"><span></span><span>Me</span><span>Them</span></div>
            ${m.box.map((r) => html`<div class="mp-box-row" key=${r.label}><span>${r.label}</span><b>${r.me}</b><span>${r.them}</span></div>`)}</div>`
        : m.line ? html`<div class="mp-note mp-box-none">${m.pos === 'G' ? 'As goalie' : 'As skater'}: <b>${m.line}</b></div>`
        : html`<div class="mp-note mp-box-none">No numbers for this game.</div>`}
    </details>`)}</div>
  </div>`;
}

// The Online card's line (1.02, owner's pick "one line, smaller"): players online now, players, games played. Hidden when
// the server sends no totals (before 1.02); the online part is hidden when the server could not count it.
const count = (n) => n.toLocaleString('en-US');
function StatLine({ t }) {
  return html`<div class="mp-statline">
    ${t.online != null && html`<span><span class=${'mp-on-dot' + (t.online ? ' on' : '')}></span><b>${count(t.online)}</b> online now</span>`}
    <span><b>${count(t.players)}</b> ${t.players === 1 ? 'player' : 'players'}</span>
    <span><b>${count(t.games)}</b> ${t.games === 1 ? 'game' : 'games'} played</span>
  </div>`;
}

// Online (0.90.2, owner: was "History"): Matches (the live ones first), My games, Leaderboard, Ranks. The "Match review
// ready" strip is gone: a match's Review button is on its row in Matches.
// a replay window's request: the reply's replay for the match (mp_replay_get: the store's copy, or no replay)
const onlineReplay = (id, title) => ({ key: 'o' + id, title: 'Replay \u00b7 ' + title, load: () => call('mp_replay_get', id) });

// 1.03 (owner's step 3): my own finished match with a replay plays it inside its row, with that game's box score from
// My games (joined by match id) under the timeline. Others' matches and team (World of Chel) games keep the window.
const inlineReplay = (m) => !!(m && m.mine && m.replay && !m.live && !m.team);

function ReplayRow({ m, cells, startOpen }) {
  const [open, setOpen] = useState(!!startOpen);
  const me = (m.players || []).find((p) => p.you);
  return html`<div class=${cls('rp-row', open && 'open')}>
    <${MatchRow} m=${m} replayOpen=${open} onReplay=${() => setOpen(!open)}/>
    ${open && html`<${InlineReplay} id=${m.id} cells=${cells} myTeam=${me && me.team}/>`}
  </div>`;
}

function History({ h }) {
  const live = h.matches.filter((m) => m.live);
  // ?view= and ?open=replay are for the pictures (fixture mode): the view shown first, and a replay opened at once.
  // Live is always the first view (owner 2026-12-12: "make sure the LIVE tab is by default selected so people see
  // that"); with no game on it says so over an empty rink.
  const [view, setView] = useState(() => params.get('view') || 'live');
  const [sort, setSort] = useState('rating');
  const first = params.get('open') === 'replay' ? h.matches.find((x) => x.replay && !x.live) : null;
  const [replay, setReplay] = useState(() => (first && !inlineReplay(first)
    ? onlineReplay(first.id, first.players.map((p) => p.name).join(' vs ')) : null));
  const cellsOf = (id) => {
    const g = h.games && h.games.games.find((x) => x.id === id);
    return g ? g.cells || [] : [];
  };
  const done = h.matches.filter((m) => !m.live);
  // Matches lists finished games only; a live game is in Live, once (owner 2026-12-13: "why do we have the same info
  // twice now")
  const empty = h.loaded && !done.length;
  const players = sort === 'rating' && h.players.some((p) => p.rating != null) ? [...h.players].sort(byRating) : h.players;
  const openReplay = (id, title) => setReplay(onlineReplay(id, title));
  return html`<${Card} n=${3} title="Online" className="mp-card-fill"
      aside=${html`<${Button} small kind="ghost" onClick=${() => call('mp_history_refresh')}>Refresh<//>`}>
    <div class="mp-body mp-fill mp-hist">
      ${h.rating && html`<${RateRow} r=${h.rating}/><div class="mp-hl"></div>`}
      ${h.totals && html`<${StatLine} t=${h.totals}/>`}
      <${Segmented} value=${view} onChange=${setView}
        options=${[{ value: 'live', label: live.length ? html`Live <span class="mp-live-dot" title="A match is live"></span>` : 'Live' },
          { value: 'matches', label: 'Matches' },
          ...(h.games ? [{ value: 'games', label: 'My games' }] : []),
          { value: 'players', label: 'Leaderboard' }, ...(h.ladder.length ? [{ value: 'ranks', label: 'Ranks' }] : [])]}/>
      ${h.error && html`<div class="mp-note warn" role="alert">${h.error}</div>`}
      <div class="mp-hist-scroll">
        ${!h.loaded && !h.error && html`<div class="mp-empty">Loading...</div>`}
        ${view === 'matches' && empty && html`<div class="mp-empty">No finished matches yet. Every game two players start from a lobby shows up
          here when it ends; both enter the result and it counts. A game being played is in Live.</div>`}
        ${view === 'live' && html`<${LiveView} live=${live}/>
          <${LocalReplays} onOpen=${setReplay}/>`}
        ${view === 'games' && h.games && html`<${MyGames} g=${h.games}/>`}
        ${view === 'matches' && done.length > 0 && html`<div class="mp-matches">${done.map((m) => (inlineReplay(m)
          ? html`<${ReplayRow} key=${m.id} m=${m} cells=${cellsOf(m.id)} startOpen=${first && first.id === m.id}/>`
          : html`<${MatchRow} key=${m.id} m=${m} onReplay=${openReplay}/>`))}</div>`}
        ${view === 'players' && h.players.some((p) => p.rating != null) && html`<${Segmented} value=${sort} onChange=${setSort}
          options=${[{ value: 'rating', label: 'By rating' }, { value: 'wins', label: 'By wins' }]}/>`}
        ${view === 'players' && html`${h.players.length
          ? html`<div class="mp-players-table">
              <div class="mp-prow head caps"><span class="mp-prow-name">Player</span><span class="mp-prow-tier">Tier</span><span class="mp-prow-n mp-rk">Rank</span>
                <span class="mp-prow-n mp-rt">Rating</span><span class="mp-prow-n">W</span>
                <span class="mp-prow-n">L</span><span class="mp-prow-n">GP</span><span class="mp-prow-n">+/-</span></div>
              ${players.map((p) => html`<${PlayerRow} key=${p.pid} p=${p}/>`)}</div>`
          : h.loaded && html`<div class="mp-empty">Nobody has a confirmed match yet.</div>`}`}
        ${view === 'ranks' && html`<div class="mp-note mp-ranks-note">A rank shows after 5 rated games.</div>
          <div class="mp-ladder">${h.ladder.map((t) => html`<div key=${t.name} class=${cls('mp-ladder-row', t.you && 'you')}>
            <${TierIcon} tier=${t.name} size=${30}/><b>${t.name}</b><span class="mp-note">${t.min ? t.min + '+' : 'under 1000'}</span><span class="mp-note mp-ladder-b">${t.blurb}</span></div>`)}</div>`}
      </div>
    </div>
    ${replay && html`<${ReplayWindow} key=${replay.key} title=${replay.title} load=${replay.load} onClose=${() => setReplay(null)}/>`}
  </${Card}>`;
}

// draft for the owner to approve (v0.10.0); the web board's footer says the same (overtime_server/http/web/board.html)
function Privacy() {
  return html`<details class="mp-privacy">
    <summary class="caps"><${Chevron}/>What the Overtime server keeps</summary>
    <ul class="mp-note">
      <li>The name you enter here and your ShadNet account number. Other players never see the number, only your name.</li>
      <li>Every match two players start from a lobby: both names, the teams, the scores, the match rules and when it was
        played. Matches are kept so the history and the ratings add up; the server's operator can remove one.</li>
      <li>At the end of an online Versus game, the game's box score: the teams' stats and each player's line (the roster's
        player numbers, not names), with your ShadNet account number. If you are in a league, everyone can see your GM
        name, club, results and those player stats in the League tab; your account number and ShadNet name stay private.</li>
      <li>Other Overtime players see your name, results and rating on their Online card. The public web board shows the same;
        with "Show me on the web board" off it shows you as "Hidden player" (your place and rating stay, so the others'
        numbers still add up).</li>
      <li>Lobby chat lasts only as long as the lobby and is never written down.</li>
      <li>While NHL 19 runs, the app asks the server for your connection figures (the ping and loss the game reports in an
        online match) every few seconds, with your ShadNet account number. The server holds those figures in memory only
        and forgets them about 10 minutes after the game stops reporting.</li>
      <li>Reports, after NHL 19 crashes or a match ends early, unless you turn them off (Reports, above), and the logs you
        send from the Logs window: the game's log (the first 3,000 lines and the last 20,000, with your folder path, user and
        computer names, Online ID, IP and e-mail addresses taken out), the app and emulator versions, the emulator's file
        hash, your CPU and its maker, the Cross-CPU check, the game's online version, your ShadNet account number, the
        match id and how the game was started, on Linux and macOS what the emulator printed (scrubbed the same way), the
        save files the game used as the game saved them (roster, career and profile, with the names of any players you
        created; one already sent in the last two weeks is named, not sent again), and from the Logs window only the
        files you tick (scrubbed the same way; the save files go only when their row is ticked). On Linux and macOS also once after the first
        game on a new emulator build: the log's first and last 1,500 lines and what the emulator printed, scrubbed.
        Never a password. Kept for 30 days at most.</li>
      <li>A CPU check result, only when you send it: what your CPU's two estimate instructions return, its name and maker,
        and the app and emulator details a report holds (no game log, no account number). Kept for 30 days at most.</li>
      ${/* 1.03 line on the live rink and replays (owner 2026-12-11: "privacy wording is ok") */ ''}
      <li>With "Share my online games live" on, during an online match the app sends the score, period, clock, shots and
        where the puck and the skaters are on the ice, about once a second, with the match's number (no names, no account
        number). Anyone in the app can watch the match live and replay it from the history afterwards. Recordings are kept
        until the replay store fills up, then the oldest go first. Games you play offline are recorded only on this PC
        ("Record my offline games") and never sent.</li>
    </ul>
  </details>`;
}

function Record({ rows, empty, label }) {
  if (!rows.length) return html`<div class="mp-empty">${empty}</div>`;
  return html`<div class="mp-rec">${rows.map((r) => html`<div class="mp-rec-row" key=${r.pid || r.team}>
    <span class="mp-rec-name">${r.name || r.team}</span><span class="mp-rec-wl">${r.w}\u2013${r.l}</span></div>`)}</div>`;
}

function PlayerWindow({ d }) {
  const close = () => call('mp_history_close');
  return html`<${Modal} wide title=${d.name + (d.you ? ' (you)' : '')} onClose=${close}
      buttons=${html`<${Button} kind="primary" onClick=${close}>Close<//>`}>
    <div class="mp-detail">
      <div class="mp-tally"><span class="mp-tally-n">${d.w}\u2013${d.l}</span>
        <span class="mp-note">${d.played} confirmed ${d.played === 1 ? 'game' : 'games'}, goals ${d.gf}\u2013${d.ga}</span></div>
      <div class="mp-detail-cols">
        <div><div class="caps mp-sub">Played against</div><${Record} rows=${d.opponents} empty="Nobody yet."/></div>
        <div><div class="caps mp-sub">Teams played with</div><${Record} rows=${d.teams} empty="No teams yet."/></div>
        <div><div class="caps mp-sub">Teams played against</div><${Record} rows=${d.against} empty="No teams yet."/></div>
      </div>
      <${Woc} w=${d.woc}/>
      <div class="caps mp-sub">Latest matches</div>
      <div class="mp-recent">${d.recent.map((m) => html`<div class=${cls('mp-recent-row', m.result)} key=${m.id}>
        <span class="mp-res">${m.result || '\u2013'}</span>
        <span class="mp-recent-main"><${PosTag} pos=${m.pos}/><${GameMain} m=${m}/>${m.line && html`<span class="mp-note"> \u00b7 ${m.line}</span>`}</span>
        <span class="mp-ago">${m.status === 'confirmed' ? '' : m.status + ' \u00b7 '}${m.ago}${gameMode(m)}</span></div>`)}</div>
    </div>
  <//>`;
}

function ReviewWindow({ r }) {
  const close = () => call('mp_review_close');
  const n = r.rating;
  return html`<${Modal} wide title=${r.headline} onClose=${close}
      buttons=${html`<${Button} kind="primary" onClick=${close}>Close<//>`}>
    <div class="mp-review">
      <div class="mp-tally"><span class=${cls('mp-tally-n', r.won ? 'plus' : 'minus')}>${r.for}\u2013${r.against}</span>
        <span class="mp-note">${r.team || '?'} against ${r.opp_team || '?'} \u00b7 ${n.before} \u2192 ${n.after} (${signed(n.delta)}) \u00b7 ${n.chance}% chance to win</span></div>
      ${r.tags.length > 0 && html`<div class="mp-tags">${r.tags.map((t) => html`<${Tag} key=${t} tone="info">${t}<//>`)}</div>`}
      <div class="caps mp-sub">How it went</div>
      <ul class="mp-facts">${r.facts.map((f, i) => html`<li key=${i}>${f}</li>`)}</ul>
      <div class="caps mp-sub">What to work on</div>
      ${r.tips.length
        ? html`<ul class="mp-facts">${r.tips.map((t, i) => html`<li key=${i}>${t}</li>`)}</ul>`
        : html`<div class="mp-empty">${r.has_stats ? 'Nothing stood out in the numbers of this game.'
          : 'Detailed tips need the game\u2019s own match report (shots, penalties, faceoffs). This server has not received one for this match.'}</div>`}
    </div>
  <//>`;
}

function ResultWindow({ f }) {
  const [team, setTeam] = useState(f.team);
  const [mine, setMine] = useState(f.score_for == null ? '' : String(f.score_for));
  const [theirs, setTheirs] = useState(f.score_against == null ? '' : String(f.score_against));
  const close = () => call('mp_result_close');
  const send = () => call('mp_result', f.match, team, mine === '' ? null : Number(mine), theirs === '' ? null : Number(theirs));
  const teams = [{ value: '', label: 'Pick your team' }, ...f.teams.map((t) => ({ value: t, label: t }))];
  if (team && !f.teams.includes(team)) teams.push({ value: team, label: team });
  const num = (value, set, label) => html`<input class="field mp-num" inputmode="numeric" maxlength="2" value=${value} aria-label=${label}
    onInput=${(e) => set(e.target.value.replace(/\D/g, ''))} onKeyDown=${(e) => { if (e.key === 'Enter') send(); }}/>`;
  return html`<${Modal} title=${'Result against ' + f.opponent} onClose=${close}
      buttons=${html`<${Button} kind="ghost" onClick=${close}>Cancel<//><${Button} kind="primary" onClick=${send}>Send result<//>`}>
    <div class="mp-form">
      <label class="mp-form-row"><span class="caps">Your team</span>
        <${Select} value=${team} options=${teams} onChange=${setTeam}/></label>
      <div class="mp-form-row"><span class="caps">Final score (overtime and shootout count)</span>
        <div class="mp-score-in">${num(mine, setMine, 'Your goals')}<span>\u2013</span>${num(theirs, setTheirs, 'Their goals')}
          <span class="mp-note">you \u2013 ${f.opponent}</span></div></div>
      ${f.error && html`<div class="mp-note bad" role="alert">${f.error}</div>`}
      <div class="mp-note">The result counts once ${f.opponent} enters the same score from their side.</div>
    </div>
  <//>`;
}

export function Modals() {
  const s = useSlice('multiplayer');
  const h = s && s.history;
  if (!h) return null;
  return html`${h.detail && html`<${PlayerWindow} d=${h.detail}/>`}${h.form && html`<${ResultWindow} key=${h.form.match} f=${h.form}/>`}
    ${h.review && html`<${ReviewWindow} key=${h.review.match} r=${h.review}/>`}`;
}

export default function Multiplayer({ go }) {
  const s = useSlice('multiplayer');
  const setup = useSlice('setup');       // the Advanced row (server address, firewall) and the firewall check are Setup's
  if (!s) return null;
  const h = s.history && s.history.supported ? s.history : null;
  return html`<div class=${cls('mp', !h && 'no-side', s.you.hidden && 'you-hidden')}>
    <div class="mp-col mp-col-you"><${You} s=${s} setup=${setup} go=${go} board=${h && h.rating}/></div>
    <div class="mp-col mp-col-lobby">
      ${s.lobby
        ? html`<${Lobby} s=${s}/>`
        : html`<${Card} n=${2} title="Lobby" className="mp-card-fill mp-stage">
            ${s.you.ext ? html`<${Pick} s=${s} go=${go}/>`
              : html`<div class="mp-body mp-fill"><div class="mp-empty">Sign in to ShadNet first (left): a lobby is tied to your game's own sign-in.</div>
                  <div class="mp-spacer"></div><${HowTo}/></div>`}
          </${Card}>`}
      ${s.lobby && s.lobby.rules && html`<${Rules} rules=${s.lobby.rules} host=${s.lobby.host} hostName=${s.lobby.host_name}
          roster=${s.lobby.roster_mode} net=${s.lobby.net} mode=${s.lobby.mode} modePick=${s.lobby.mode_pick}/>`}
      ${s.lobby && s.lobby.kind === 'chel' && html`<${ChelCard} l=${s.lobby} modes=${s.chel_modes}/>`}
      ${s.game && html`<${Game} game=${s.game}/>`}
    </div>
    ${h && html`<div class="mp-col mp-col-side">
      <${History} h=${h}/>
    </div>`}
  </div>`;
}
