// League: the leagues on the Overtime server, read-only (app/league_ctl.py, the server's public league views).
// 1 League: the league picker, its season and points, Standings or Leaders. 2 Games: newest first, by day.
// 3 Game center: the picked game's score, stars, team comparison, skaters and goalies. Manage opens the league admin
// page in the browser; the server decides who may change a league.
import { html, cls, useState } from '../lib.js';
import { useSlice } from '../store.js';
import { call } from '../bridge.js';
import { Button, Segmented, Select } from '../ui.js';

export const tip = 'Pick a league; click a game to see its box score. League admins change a league with Manage.';

const STANDINGS = '12px minmax(0,1fr) 22px 18px 18px 28px 30px';
const LEADER_COLS = '14px minmax(0,1fr) 40px 26px 22px 22px 26px';
const GOALIE_COLS = '14px minmax(0,1fr) 40px 26px 42px 40px';
const SKATER_COLS = 'minmax(0,1fr) 34px 20px 20px 20px 30px 34px 30px';
const GOALIES_COLS = 'minmax(0,1fr) 40px 30px 30px 42px 34px';
const sign = (n) => (n > 0 ? `+${n}` : n < 0 ? `−${-n}` : '0');

function Standings({ rows }) {
  if (!rows.length) return html`<div class="lg-note">No GMs in this league yet.</div>`;
  return html`<div class="tbl" style=${{ '--cols': STANDINGS, columnGap: '6px' }}>
    <div class="tbl-head"><span class="th">#</span><span class="th">Club · GM</span><span class="th r">GP</span>
      <span class="th r">W</span><span class="th r">L</span><span class="th r">OTL</span><span class="th r">PTS</span></div>
    <div class="tbl-body">${rows.map((r) => html`<div key=${r.club} class="tbl-row" title=${`Goal difference ${sign(r.diff)}`}>
      <span class="c">${r.rank}</span><span class="c"><span class="lg-club">${r.club}</span> <span class="lg-gm">${r.gm}</span></span>
      <span class="c r">${r.gp}</span><span class="c r">${r.w}</span><span class="c r">${r.l}</span><span class="c r">${r.ol}</span>
      <span class="c r lg-pts">${r.pts}</span></div>`)}</div>
  </div>`;
}

const KINDS = [{ value: 'points', label: 'Points' }, { value: 'goals', label: 'Goals' }, { value: 'assists', label: 'Assists' },
  { value: 'goalies', label: 'Goalies' }];

function Leaders({ leaders }) {
  const [kind, setKind] = useState('points');
  const rows = leaders[kind] || [];
  const body = kind === 'goalies'
    ? html`<div class="tbl" style=${{ '--cols': GOALIE_COLS }}>
        <div class="tbl-head"><span class="th">#</span><span class="th">Goalie</span><span class="th">Club</span>
          <span class="th r">GP</span><span class="th r">SV%</span><span class="th r">GAA</span></div>
        <div class="tbl-body">${rows.map((r) => html`<div key=${r.rank} class="tbl-row"><span class="c">${r.rank}</span>
          <span class="c" title=${r.name}>${r.name}</span><span class="c lg-club">${r.club}</span><span class="c r">${r.gp}</span>
          <span class="c r lg-pts">${r.sv_pct}</span><span class="c r">${r.gaa}</span></div>`)}</div></div>`
    : html`<div class="tbl" style=${{ '--cols': LEADER_COLS }}>
        <div class="tbl-head"><span class="th">#</span><span class="th">Player</span><span class="th">Club</span>
          <span class="th r">GP</span><span class="th r">G</span><span class="th r">A</span><span class="th r">P</span></div>
        <div class="tbl-body">${rows.map((r) => html`<div key=${r.rank} class="tbl-row"><span class="c">${r.rank}</span>
          <span class="c" title=${r.name}>${r.name}</span><span class="c lg-club">${r.club}</span><span class="c r">${r.gp}</span>
          <span class=${cls('c r', kind === 'goals' && 'lg-pts')}>${r.g}</span>
          <span class=${cls('c r', kind === 'assists' && 'lg-pts')}>${r.a}</span>
          <span class=${cls('c r', kind === 'points' && 'lg-pts')}>${r.pts}</span></div>`)}</div></div>`;
  return html`<${Segmented} value=${kind} options=${KINDS} onChange=${setKind}/>
    ${rows.length ? body : html`<div class="lg-note">No player stats yet.</div>`}
    <div class="lg-note">Player stats count from games where both apps sent the same box score.</div>`;
}

function LeagueCard({ s }) {
  const [view, setView] = useState('standings');
  const lg = s.league;
  const showLeaders = view === 'leaders' && s.leaders;
  return html`<section class="card"><header class="card-head"><span class="num">1</span><span class="title">League</span>
      <span class="aside"><${Button} small title="Opens the league admin page in your browser" onClick=${() => call('lg_manage')}>Manage ↗<//></span></header>
    <div class="lg-body">
      ${s.leagues.length > 1
        ? html`<${Select} className="lg-pick" value=${s.pick} options=${s.leagues} onChange=${(v) => call('lg_pick', v)}/>`
        : html`<div class="lg-pick">${lg ? lg.name : (s.leagues[0] || {}).label}</div>`}
      ${lg && html`<div class="lg-meta"><span><b>${lg.dates}</b></span>
        <span>Win <b>${lg.win}</b> · OT/SO loss <b>${lg.otl}</b> · Loss <b>${lg.loss}</b></span>
        <span><b>${lg.clubs}</b> clubs · <b>${lg.games}</b> games</span></div>`}
      ${lg && lg.lines && html`<${Segmented} value=${view} onChange=${setView}
        options=${[{ value: 'standings', label: 'Standings' }, { value: 'leaders', label: 'Leaders' }]}/>`}
      ${lg && (showLeaders ? html`<${Leaders} leaders=${s.leaders}/>` : html`<${Standings} rows=${s.standings}/>
        <div class="lg-note">Only league games played on the Overtime server count: both GMs, both clubs, in season.</div>`)}
    </div></section>`;
}

function GamesCard({ s }) {
  return html`<section class="card lg-games"><header class="card-head"><span class="num">2</span><span class="title">Games</span>
      <span class="aside">newest first</span></header>
    <div class="lg-body lg-list">
      ${!s.days.length && html`<div class="lg-note lg-pad">No league games yet.</div>`}
      ${s.days.map((d) => html`<div key=${d.label}><div class="lg-day">${d.label}</div>
        <div class="tbl" style=${{ '--cols': '1fr 34px' }}><div class="tbl-body">${d.games.map((g) => html`
          <div key=${g.id} role="button" tabindex="0" class=${cls('tbl-row', g.id === s.gid && 'sel')}
              onClick=${() => call('lg_game', g.id)}
              onKeyDown=${(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); call('lg_game', g.id); } }}>
            <span class="c lg-g"><span class=${g.winner === g.host ? 'w' : 'l'}>${g.host}</span>
              <span class="sc">${g.hg} – ${g.gg}</span><span class=${g.winner === g.guest ? 'w' : 'l'}>${g.guest}</span></span>
            <span class="c r">${g.ending && html`<span class=${cls('lg-end', g.ot && 'ot')}>${g.ending}</span>`}</span>
          </div>`)}</div></div></div>`)}
    </div></section>`;
}

const STARS = ['1ST STAR', '2ND STAR', '3RD STAR'];

function Lines({ g }) {
  const clubs = Object.keys(g.skaters);
  const [club, setClub] = useState(null);
  const shown = clubs.includes(club) ? club : clubs[0];
  if (g.lines === 'off') return html`<div class="lg-note">Player stats are off for this league.</div>`;
  if (g.lines === 'loading') return html`<div class="lg-note">Loading the box score…</div>`;
  if (g.lines === 'missing') return html`<div class="lg-note">No box score for this game: both apps must send the same one (Overtime 1.06 or newer).</div>`;
  return html`
    <div class="lg-stars">${g.stars.map((x) => html`<div key=${x.star} class="lg-star"><div class="n">★ ${STARS[x.star - 1]}</div>
      <div class="p" title=${x.name}>${x.name}</div><div class="s">${x.club}${x.line ? ` · ${x.line}` : ''}</div></div>`)}</div>
    ${clubs.length > 0 && html`<div class="lg-lbl"><span class="lg-h caps">Skaters</span><span class="sp"></span>
      <${Segmented} value=${shown} options=${clubs.map((c) => ({ value: c, label: c }))} onChange=${setClub}/></div>
    <div class="tbl" style=${{ '--cols': SKATER_COLS }}>
      <div class="tbl-head"><span class="th">Player</span><span class="th">Pos</span><span class="th r">G</span><span class="th r">A</span>
        <span class="th r">P</span><span class="th r">+/−</span><span class="th r">SOG</span><span class="th r">Hit</span></div>
      <div class="tbl-body">${(g.skaters[shown] || []).map((r, i) => html`<div key=${i} class="tbl-row">
        <span class="c" title=${r.name}>${r.name}</span><span class="c">${r.pos}</span><span class="c r">${r.g}</span>
        <span class="c r">${r.a}</span><span class="c r lg-pts">${r.pts}</span><span class="c r">${sign(r.pm)}</span>
        <span class="c r">${r.sog}</span><span class="c r">${r.hits}</span></div>`)}</div></div>`}
    ${g.goalies.length > 0 && html`<div class="lg-lbl"><span class="lg-h caps">Goalies</span></div>
    <div class="tbl" style=${{ '--cols': GOALIES_COLS }}>
      <div class="tbl-head"><span class="th">Goalie</span><span class="th">Club</span><span class="th r">SA</span>
        <span class="th r">SV</span><span class="th r">SV%</span><span class="th r">Dec</span></div>
      <div class="tbl-body">${g.goalies.map((r, i) => html`<div key=${i} class="tbl-row">
        <span class="c" title=${r.name}>${r.name}</span><span class="c lg-club">${r.club}</span><span class="c r">${r.sa}</span>
        <span class="c r">${r.sv}</span><span class="c r">${r.sv_pct}</span><span class="c r">${r.dec}</span></div>`)}</div></div>`}`;
}

function GameCard({ g }) {
  return html`<section class="card"><header class="card-head"><span class="num">3</span><span class="title">Game center</span>
      <span class="aside">${g ? g.when : ''}</span></header>
    <div class="lg-body">${!g ? html`<div class="lg-note">Pick a game.</div>` : html`
      <div class="lg-score">
        <div class="lg-team"><span class="c">${g.host}</span><span class="g">${g.host_gm}</span></div>
        <div class="lg-big"><span class=${g.winner === g.host ? '' : 'lose'}>${g.hg}</span><span class="dash">–</span>
          <span class=${g.winner === g.guest ? '' : 'lose'}>${g.gg}</span></div>
        <div class="lg-team r"><span class="c">${g.guest}</span><span class="g">${g.guest_gm}</span></div>
      </div>
      <div class="lg-sub">${g.ending && html`<span class=${cls('lg-end', g.ot && 'ot')}>${g.ending}</span>`}Final</div>
      ${g.compare.length > 0 && html`<div class="lg-cmp">${g.compare.map((x) => html`<div key=${x.label} class="lg-cmp-row">
        <span class="v">${x.a}</span><div class="lg-cmp-mid"><span class="t">${x.label}</span>
          <div class="lg-bar"><span class="a" style=${{ flex: x.wa || (x.wb ? 0 : 1) }}></span>
            <span class="b" style=${{ flex: x.wb || (x.wa ? 0 : 1) }}></span></div></div>
        <span class="v r">${x.b}</span></div>`)}</div>`}
      <${Lines} key=${g.id} g=${g}/>`}
    </div></section>`;
}

export default function League() {
  const s = useSlice('league');
  if (!s) return null;
  if (!s.league) {
    const text = s.state === 'down' ? s.error
      : s.state === 'ok' ? `No leagues on ${s.server} yet. A league admin makes one with Manage.` : 'Reading the leagues…';
    return html`<div class="lg-empty"><p>${text}</p>
      <div class="lg-empty-btns">${s.state === 'down' && html`<${Button} small onClick=${() => call('lg_refresh')}>Try again<//>`}
        <${Button} small onClick=${() => call('lg_manage')}>Manage ↗<//></div></div>`;
  }
  return html`<div class="lg-wrap"><div class="lg">
    <${LeagueCard} s=${s}/><${GamesCard} s=${s}/><${GameCard} g=${s.game}/>
  </div>
  <div class="lg-foot">${s.state === 'down' ? s.error
    : `League data from ${s.server}${s.updated ? ` · updated ${s.updated}` : ''} · refreshes every minute while this tab is open`}</div></div>`;
}
