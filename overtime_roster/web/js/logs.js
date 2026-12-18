// The Logs window (1.01, plan C3; Python: overtime_roster/app/logs_ctl.py) and the one-time notice that crash reports
// are on (plan C1, owner 2026-12-03). Both sit at the window's root (main.js): the Logs button in the support strip
// and the Multiplayer tab's Reports row open the same window (call logs_open).
// logs: {open, busy: '' | 'send' | 'zip', note, error, rid, zip, reports_on,
//        last: {when, source, crashed, kind, line, report, error} | null,
//        files: [{id, label, group: 'game' | 'saves' | 'system' | 'app', size, when, pick}]}
// 1.03: the 'saves' row (id 'saves') is NHL 19's save files of the newest game: sent to Overtime only, never zipped.
import { html, cls, useState, useEffect, useRef } from './lib.js';
import { Button, Checkbox, Modal } from './ui.js';
import { call } from './bridge.js';
import { useSlice } from './store.js';

export function size(n) {
  if (n == null) return '';
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / 1024 / 1024).toFixed(1)} MB`;
}

// the clipboard, with the old copy command where the page may not use the clipboard API; resolves true when copied
export function copyText(text) {
  const old = () => {
    const box = document.createElement('textarea');
    box.value = text;
    box.style.position = 'fixed';
    box.style.opacity = '0';
    document.body.appendChild(box);
    box.select();
    const ok = document.execCommand('copy');
    box.remove();
    return ok;
  };
  if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text).then(() => true, old);
  return Promise.resolve(old());
}

// 1.04 (docs/release/v1.04.0-crashes.md, G2/G3c): what the player can do about a graphics crash
const TIPS = {
  'graphics device lost': 'The graphics driver stopped the game. Update your GPU driver. If it happens again, turn DLSS 5 and frame generation off and pick a lower Resolution in Setup.',
  'graphics error': 'The graphics driver refused the game. Update your GPU driver. If it happens again, turn DLSS 5 and frame generation off and pick a lower Resolution in Setup.',
  'stopped responding': 'The emulator stopped responding and Windows closed it. If Windows says "not responding" at start, choose Wait: the first start can take a minute. If it freezes every time, update your GPU driver from NVIDIA, AMD or Intel; on a laptop, set shadPS4 to the dedicated GPU in Windows graphics settings.',
  'graphics driver crash': 'Your graphics driver crashed inside its own code. Install the newest driver for your card from AMD, NVIDIA or Intel, then press Play again.',
  'divide by zero': 'The game stopped on a calculation error, most often in an old graphics driver. Install the newest driver for your card from AMD, NVIDIA or Intel, then press Play again.',
  'page file too small': 'Windows ran out of memory for the game: its page file is too small. In Windows, search "Advanced system settings", Performance Settings, Advanced, Virtual memory, and set "System managed size". Lower Additional DMem in Setup too.',
  'resolution without its memory': 'The game ran above 1080p without the extra memory that Resolution needs. Pick your Resolution again in Setup (it sets Additional DMem with it), or play at 1080p.',
};

// the newest game in words: what went wrong and what became of its report
function Last({ last, on }) {
  if (!last) return html`<p class="lg-last">No game was played since this update.</p>`;
  const sent = last.report && html` Report <b class="lg-rid">${last.report}</b> went to Overtime.`;
  if (!last.crashed) {
    return html`<p class="lg-last"><b>Last game, ${last.when}:</b> closed normally.${sent || ''}</p>`;
  }
  return html`<div class="lg-last bad">
    <p><b>Last game, ${last.when}: NHL 19 crashed (${last.kind || 'crash'}).</b>${sent || ''}
      ${!last.report && (last.error ? ` The report did not go (${last.error}).`
        : on ? ' No report of it reached Overtime yet: send it from here.' : ' Automatic reports are off: send it from here.')}</p>
    ${TIPS[last.kind] && html`<p class="lg-tip">${TIPS[last.kind]}</p>`}
    ${last.line && html`<code class="lg-line" title=${last.line}>${last.line}</code>`}
  </div>`;
}

export function LogsWindow() {
  const s = useSlice('logs');
  const [picked, setPicked] = useState(null);     // {id: bool} the player changed; null: the defaults
  const [ask, setAsk] = useState(false);
  const [copied, setCopied] = useState(false);
  const shown = !!(s && s.open);
  useEffect(() => { if (!shown) { setPicked(null); setAsk(false); } }, [shown]);
  if (!shown) return null;
  const files = s.files || [];
  const on = (f) => (picked && f.id in picked ? picked[f.id] : f.pick);
  const ids = files.filter(on).map((f) => f.id);
  const zipIds = ids.filter((id) => id !== 'saves');     // a zip may go to a public channel: never the saves
  const busy = s.busy;
  const close = () => call('logs_close');
  const copy = () => call('logs_summary').then((r) => r && r.text && copyText(r.text)).then((ok) => {
    if (ok) { setCopied(true); setTimeout(() => setCopied(false), 1600); }
  });
  if (ask) {      // in place of the window, not over it: two dialogs would both close on one Escape
    return html`<${Modal} title="Send these logs to Overtime?" onClose=${() => setAsk(false)}
      buttons=${html`<${Button} kind="ghost" onClick=${() => setAsk(false)}>Back<//>
        <${Button} kind="primary" onClick=${() => { setAsk(false); call('logs_send', ids); }}>Send<//>`}>
      <p class="lg-help">${zipIds.length} ${zipIds.length === 1 ? 'file' : 'files'}, with your folder path, user and
        computer names, Online ID, e-mail and IP addresses taken out, plus this PC's app and emulator versions, CPU and
        your ShadNet account number${ids.includes('saves') ? html`, and the save files that game used as they are (your
        roster and career, with the names of any players you created)` : ''}. The Overtime server keeps them for 30
        days at most.</p>
    <//>`;
  }
  const group = (g, title) => {
    const rows = files.filter((f) => f.group === g);
    return rows.length > 0 && html`<div class="lg-group">
      <div class="lg-gh caps">${title}</div>
      ${rows.map((f) => html`<div class="lg-file" key=${f.id}>
        <${Checkbox} on=${on(f)} disabled=${!!busy} onChange=${(v) => setPicked({ ...(picked || {}), [f.id]: v })}>
          <span class="lg-name">${f.label}</span><//>
        <span class="lg-meta">${[f.when, size(f.size)].filter(Boolean).join(' · ')}</span>
      </div>`)}
    </div>`;
  };
  return html`<${Modal} title="Logs" wide className="logs-win" onClose=${close}
    buttons=${html`
      <${Button} kind="ghost" onClick=${() => call('logs_folder', s.zip ? 'zip' : 'logs')}>Open folder<//>
      <${Button} kind="ghost" onClick=${copy}>${copied ? 'Copied' : 'Copy summary'}<//>
      <span class="sp"></span>
      <${Button} disabled=${!!busy || !zipIds.length} onClick=${() => call('logs_zip', zipIds)}>${busy === 'zip' ? 'Saving...' : 'Save as one zip'}<//>
      <${Button} kind="primary" disabled=${!!busy || !ids.length} onClick=${() => setAsk(true)}>${busy === 'send' ? 'Sending...' : 'Send to Overtime'}<//>
      <${Button} kind="ghost" onClick=${close}>Close<//>`}>
    <${Last} last=${s.last} on=${s.reports_on}/>
    ${(s.careers || []).map((line) => html`<p class="lg-last" key=${line}>${line}</p>`)}
    <p class="lg-help">Everything we ask for when something goes wrong, in one place. Send it to Overtime and post the
      report id in our Discord, or save it as one zip for a Discord post or a GitHub issue. Your folder path, user and
      computer names, Online ID, e-mail and IP addresses are taken out first.</p>
    ${s.note && html`<p class="lg-note good" role="status">${s.note}</p>`}
    ${s.error && html`<p class="lg-note bad" role="alert">${s.error}</p>`}
    <div class="lg-files">
      ${group('game', 'NHL 19')}
      ${group('saves', "NHL 19's saves")}
      ${files.some((f) => f.group === 'saves') && html`<p class="lg-help lg-saves">Sent to Overtime only, never in the
        zip: the roster, career and profile the game used, so we can find a crash in them without asking you.</p>`}
      ${group('system', 'This PC')}
      ${group('app', 'Overtime')}
      ${!files.length && html`<p class="lg-help">No logs yet.</p>`}
    </div>
  <//>`;
}

// Once, on the first start after the update (owner 2026-12-03): crash reports are on unless the player turns them off.
// A player who answered the old question keeps the answer and never sees this. Drawing it tells Python it was seen
// (mp_reports_seen); OK or closing keeps reports on, Turn off turns them off. 1.03: a report also carries the save files
// the game used, so a player with reports on sees it once more (told), with that line marked new.
export function ReportsNotice() {
  const mp = useSlice('multiplayer');
  const r = mp && mp.reports;
  const [show, setShow] = useState(false);
  const [fresh, setNew] = useState(false);       // shown again for 1.03: the saves line is new
  const told = useRef(false);
  useEffect(() => {
    if (r && ((!r.asked && !r.seen) || (r.on && !r.told)) && !told.current) {
      told.current = true;
      setNew(!!(r.asked || r.seen));
      setShow(true);
      call('mp_reports_seen');
    }
  }, [r && r.asked, r && r.seen, r && r.on, r && r.told]);
  if (!show) return null;
  const answer = (v) => { setShow(false); call('mp_set_reports', v); };
  return html`<${Modal} title="Crash reports are on" onClose=${() => answer(true)}
    buttons=${html`<${Button} kind="ghost" onClick=${() => answer(false)}>Turn off<//>
      <${Button} kind="primary" onClick=${() => answer(true)}>OK<//>`}>
    <p class="lg-help">When NHL 19 crashes, Overtime sends the game's log (on Linux and macOS also what the emulator
      printed), this PC's app and emulator versions and CPU,
      and your ShadNet account number to the Overtime server so we can fix it. Your folder path, user and computer
      names, Online ID, e-mail and IP addresses are taken out first. Never a password. Kept for 30 days at most.</p>
    <p class="lg-help">${fresh && html`<b>New in 1.03:</b> `}A report also carries the save files the game used (your
      roster, career and profile as the game saved them, with the names of any players you created), so we can find a
      crash in them without asking you. A save already sent in the last two weeks is not sent again.</p>
    <p class="lg-help">Turn it off here or any time in Multiplayer, Advanced, Reports. The Logs button beside Join our
      Discord shows every log in one place.</p>
  <//>`;
}

// the Logs button of the support strip: a red dot while the newest game crashed and no report of it went
export function LogsButton() {
  const s = useSlice('logs');
  const last = s && s.last;
  const alert = !!(last && last.crashed && !last.report);
  return html`<button type="button" class=${cls('logs', alert && 'alert')} title="Every log in one place, to send us"
      onClick=${() => call('logs_open')}>
    <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 2h9l5 5v15H6zM14 3.5V8h4.5M9 12h8M9 15.5h8M9 19h5"
      fill="none" stroke="currentColor" stroke-width="1.8" stroke-linejoin="round"/></svg>
    <span class="t">Logs</span>${alert && html`<span class="dot" aria-label="the last game crashed"></span>`}</button>`;
}
