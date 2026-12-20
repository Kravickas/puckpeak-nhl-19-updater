"""Multiplayer: play one friend. Name and ShadNet id, a lobby (create, join by code or from the public list), Ready,
and the game starting by itself once both are ready. docs/ui/multiplayer.md, docs/plans/m3-multiplayer-tab.md.

The lobby is the service in overtime_server/lobby.py, spoken to through lobby_client. The player's ShadNet id is the
account id shadPS4's log prints when NHL 19 signs in (typed when there is no log yet): it is also the game's login
id, which is how the server knows who meets whom. The secret token of the lobby stays in this part, never in the slice.

Polling belongs to the lobby, not to the tab: a thread asks `state` every few seconds from create/join until leave, so
a match keeps going while the player is in the game. It also fills the public list while the tab shows.

The game start (`_launch_job`) is the M2 hook: refuse unless the patch is on and intact, bake the expiring hook
(overlay.set_menus), start shadPS4, press the title screen twice, watch until the game closes, take the hook off.
If NHL 19 already runs, nothing is baked (a rematch: the player presses PLAY in Online Versus).

The match rules (period length, ...) live in the lobby: the host picks them with `mp_set_rule` before Ready, the
partner sees them. At launch each app bakes the lobby's rules into its own game (overtime_core.rules, through the
same overlay as the hook), so both games search with the same ones; a lobby on the defaults bakes nothing.

The History card (recent matches, the players table, a player's pop-up, "Enter result") is the server's match history
(`/api/history`, overtime_server/matches.py) drawn by history_view.py; it is fetched when the tab shows, every
HISTORY_POLL seconds while it does, after the game closes and on every call that changes it.
"""
import os
import re
import threading
import time
import webbrowser

from overtime_core import history as H, overlay, rules as RU, xmlpatch

from .. import VERSION, hud
from . import (boost, crashreport as CR, crossplay, emusettings, firstrun, gamelogs, gamesetup, history_view as HV, hostroster, jobs, keypress, launch,
               livegame, lobby_client as LC, matchsetup, onlineemu, onlinetag, patch_ctl, paths, shadnet)
from . import careercheck
from . import gamerec, replaylocal as RLOC, replayup as RUP
from .registry import Part

POLL = 3.0              # seconds between `state` asks while in a lobby
LIST_POLL = 8.0         # seconds between public-list asks while the tab shows and there is no lobby
HISTORY_POLL = 20.0     # seconds between match-history asks while the tab shows
CHAT_POLL = 1.5         # seconds between `state` asks while a game runs (chat lines arrive with it)
GAME_POLL = 5.0         # ... while a game runs (the result card over the game waits for the server's confirmation)
IDLE_POLL = 1.0         # how often the poller looks at what to do
HOOK_SECONDS = 1800     # the hook the launch bakes works this long (the jump happens about 100 s after boot)
BOOT_WAIT = 60          # seconds from start to the first title press (docs/notes/zero-press.md)
TITLE_GAP = 20          # seconds between the two title presses
WATCH_POLL = 2.0
APP_STOP_WINDOW = 120.0  # a Play game's end this soon after the app stopped NHL 19 for a lobby is that stop, not a game end
EXIT_WAIT = 5.0         # seconds a closed lobby game's process gets to give its exit code (1.02 C6)
UNHOOK_WAIT = 900.0     # seconds the hook's removal waits for a job writing the overlay (a Patch after the match)
LIVE_POLL = 3.0         # seconds between live-score asks while a live row shows (1.03 L3; the server's `every` rules)
LIVE_FRAMES_GAP = 0.8   # seconds between the page's frame asks (1.03 A4)
LIVE_FRAMES_IDS = 20    # matches one frame ask carries at most
LOCAL_VIEW_MS = 12000   # U7: the offline game's frames the Live view's look keeps (ms)
LIVE_PACE = (2.0, 30.0)     # the bounds of a server's `every`
LINK_POLL = 2.0         # seconds between link asks for a game started from Play (watch_open_link)
LINK_STALE = 10.0       # ... figures older than this are an ended match's: no readout
LAG_POLL = 10.0         # ... and with no corner readout (off, or Linux/macOS): the lag line's figures only, 1.01 O2
# 1.03: seconds a Play game's score reader outlives its match's last fresh link figures (a gap in the game's reports, the
# menus after the match); then it closes, and the next match gets a new one
PLAY_LIVE_GRACE = 30.0
LAG_PING = 200          # ms: the lag line's floor, NHL 19's NETWORK_STATISTIC_YELLOW_PING_TIMES (hud/anim.py PING_YELLOW;
                        # the corner readout draws it 'bad'), 1.01 O2
WANT_ASKS, WANT_GAP = 4, 15  # after a game: how often the server is asked for an early end, seconds apart
READY_SETTLE = 3        # seconds from the app seeing stage 'setup' to the READY press (the screen draws first; a READY
                        # the second title press already gave shows up as 'searching' by then: CHAT_POLL < READY_SETTLE)
READY_GAP = 15          # seconds before READY is pressed again while no search started
READY_TRIES = 3
READY_BLIND = 45        # a server that never says 'setup' (before v0.10.0): READY this long after the title presses
READY_WAIT = 240        # then the card says to press READY
LAUNCHING = ('launching', 'matched')
# the quick phrases of the hotkeys (Ctrl+Shift+F1..F6 while the game window exists)
PHRASES = ('gg', 'Good game, rematch?', 'Nice one!', 'Unlucky', 'One sec', 'Ready?')
CHAT_MAX = 140
CHAT_SHOWN = 20
EXT = re.compile(r'^\d{1,12}$')
EMAIL = re.compile(r'[^\s@]+@[^\s@]+\.[^\s@]+')
NAME_MAX = 24
LOCAL = ('127.0.0.1', 'localhost', '::1')
DOWN_TEXT = 'The lobby service did not answer. Check your internet, then press Check again.'
CERT_TEXT = ("This PC could not check the server's certificate. Update Windows, then press Check again. If it stays, "
             'send us the error log.')
# 1.01 O3: a name lookup that failed (DNS) said only "did not answer"; the poller asks again every few seconds
DNS_TEXT = ("This PC could not look up the Overtime server's name (DNS), so nothing reached it. The app tries again "
            'every few seconds. If it stays: restart the router, or set another DNS server on this PC (1.1.1.1 or '
            '8.8.8.8).')
SIGNIN_MISSING = ('shadPS4 has no ShadNet sign-in for NHL 19. Sign in to ShadNet on the Multiplayer tab (with shadPS4 '
                  'and its launcher closed), then Ready again.')
EXPECTED = (LC.LobbyError, gamesetup.SetupError, launch.LaunchError, overlay.PatchError, matchsetup.MatchSetupError,
            onlineemu.OnlineEmuError)
CAPS = ('match_setup',      # 0.80: this app makes a match-only setup at Ready (docs/notes/lobby.md "Match recipe")
        'amd_math')         # 0.80.1: on an Intel PC that setup turns on shadPS4's AMD math (matchsetup.AMD_MATH_KEY)


def _ended(proc):
    """The process has ended (and is reaped: poll). Never raises."""
    try:
        return proc.poll() is not None
    except Exception:   # noqa: BLE001 (a stand-in or a closed handle)
        return False


def _exit_code(proc):
    """The exit code of the lobby's own start (1.02 C6: a lobby game's end is judged like Play's), None without one."""
    if proc is None:
        return None
    try:
        code = proc.wait(timeout=EXIT_WAIT)
    except Exception:   # noqa: BLE001 (TimeoutExpired, a stand-in)
        return None
    return code if isinstance(code, int) and not isinstance(code, bool) else None


def output_files():
    """{launch.OUTPUT: text} of the last game's emulator output for a report (Linux and macOS, plan L6), else None."""
    text = launch.read_output()
    return {launch.OUTPUT: text} if text.strip() else None


UNREAD = object()   # first_run's output not read yet (None: read, and the game printed nothing; 1.01 cross-row review)


def caps():
    """CAPS plus this PC's CPU maker (cpu_intel | cpu_amd | cpu_unknown): the server logs it at Ready, so each pair's
    makers show (docs/notes/cross-vendor-desync.md)."""
    return CAPS + ('cpu_' + {'intel': 'intel', 'amd': 'amd'}.get(gamesetup.cpu_vendor(), 'unknown'),)
RESTART_FAILED = 'NHL 19 did not close. Close it, then press Start again.'
RESTART_UNSUPPORTED = 'NHL 19 is running: close it, then press Start again.'

# the step list of the launch card (docs/ui/multiplayer.md)
STEPS = ('Online start set', 'NHL 19 started', 'Pressing the title screen', 'Game Setup: pressing READY',
         'Online {game}, searching for {{partner}}', 'Match found: pick your team')
GAME_NAMES = {RU.VERSUS: 'Versus', RU.SHOOTOUT: 'Shootout', RU.THREES: 'Threes'}
# 0.90.0 CHEL lobbies: the World of Chel modes a lobby can pick (the club ones come with club games), and the game's
# own path to each (the app serves the tile; the player walks it, docs/notes/woc.md)
CHEL_NAMES = {RU.CHEL_DROPIN: 'Drop-in 6s', RU.CHEL_DROPIN3: 'Drop-in 3s', RU.CHEL_GM3ON3: 'Drop-in Threes',
              RU.CHEL_ONES: 'Ones', RU.CHEL_PROAM: 'Pro-Am', RU.CHEL_CLUB: 'Club 6s', RU.CHEL_CLUB3: 'Club 3s',
              RU.CHEL_PLAYOFFS: 'Club playoffs 6s', RU.CHEL_PLAYOFFS3: 'Club playoffs 3s',
              RU.CHEL_OTP: 'Online Team Play'}
# 0.90.1 hid CHEL lobbies; 0.96.0 brings them back with the host's countdown and the server's Home/Away split (owner
# 2026-11-13: everyone in the lobby in one game). False hides them again (no host option, no rows, no join by code).
CHEL_LOBBIES = True
COUNTDOWNS = (60, 120, 180, 300)     # the host's countdown lengths (the server's lobby.COUNTDOWNS)
OLD_SERVER_COUNTDOWN = 'This server has no lobby countdown yet (it needs the 0.96.0 server update).'
# 0.97.0 (owner 2026-11-15): a lobby whose match was played closes when NHL 19 closes; it has no use after its game
CLOSED_AFTER_GAME = 'Your game is over. Create a new lobby to play again.'
CRASHED_AFTER_GAME = 'NHL 19 closed unexpectedly. Press Start the game again to rejoin, or leave the lobby.'
# what to press in NHL 19 for each mode a CHEL lobby plays (the drop-in modes walk it by themselves, CHEL_WALK; the
# card shows it for a walk that stops). The EASHL steps are the walk's own path (lab 2026-11-14, woc.md "auto-walk")
CHEL_PATHS = {RU.CHEL_DROPIN: ('World of Chel', 'Play', 'EASHL', 'Drop-in 6s'),
              RU.CHEL_DROPIN3: ('World of Chel', 'Play', 'EASHL', 'Drop-in 3s'),
              RU.CHEL_GM3ON3: ('World of Chel', 'Play', 'Drop-in Threes'),
              RU.CHEL_ONES: ('World of Chel', 'Play', 'Ones', 'Play Now')}
NO_CHEL_JOIN = 'That is a World of Chel lobby. CHEL lobbies are not available yet: join or host a Quick lobby.'
# no Pro-Am: the game keeps it locked (menus.PROAM_LOCK). Ones was out from 0.97.0 (game-server-hub.md game 69) and is
# back (owner 2026-11-24): the Ones walk reaches its room with the PLAY tile still hidden, and the server takes a Ones
# lobby only while its switch state/ones is on (lobby.ONES_OFF otherwise, shown as the server says it)
CHEL_PICK = (RU.CHEL_DROPIN, RU.CHEL_DROPIN3, RU.CHEL_GM3ON3, RU.CHEL_ONES)
# Ones only while the server says it is open (/api/lobbies/all `ones`, v1.00.0 servers): an older server would take a
# Ones lobby and the game would fail as in game 69
ONES_CLOSED = 'Ones is switched off on this server: it does not play online yet. Pick another World of Chel mode.'
# ... and only while this app's game patch has the Ones two-player block (xmlpatch.has_ones_two): a lobby match takes it
# from each player's own patch (LOCAL_ONLY), and a game without it fails a two-player Ones match with 21028
ONES_UNPATCHED = 'This app\'s game patch cannot start a two-player Ones match. Update Overtime Roster.'
CHEL_SPLIT = (RU.CHEL_DROPIN, RU.CHEL_DROPIN3, RU.CHEL_GM3ON3)      # the modes with Home and Away
CHEL_WALK = CHEL_SPLIT + (RU.CHEL_ONES,)   # 0.96.0: the modes NHL 19 walks to by itself (menus.CHEL_WALKS), up to the dressing room
OLD_SERVER_CHEL = ('This server has no CHEL lobbies yet: it needs the 0.90.0 server update. '
                   'Quick lobbies work as before.')
CHEL_STEPS = ('World of Chel tile on', 'NHL 19 started', 'Pressing the title screen',
              'NHL 19 walks to {game}: pick your position, press Play', 'Searching with your lobby', 'Match found')
ALL_NAMES = {**GAME_NAMES, **CHEL_NAMES}
PHASES = {'restarting': 0, 'hook': 0, 'starting': 1, 'title': 2, 'ready': 3, 'running': 4}
# a 0.80 match-setup launch: one step before (the restart, then the match setup), the rest one further on
MATCH_STEP = 'Match set up (your own setup comes back after)'
RESTART_STEP = 'Restarting NHL 19 for the match'
MATCH_PHASES = {**{k: v + 1 for k, v in PHASES.items()}, 'restarting': 0, 'setup': 0}
ONLINE_READY = 'Online ready: Ready sets up each match by itself'
CHEL_LEVEL_LABELS = {'stock': 'Stock (EA classes)', '99': '99 (max)'}   # 0.99.1: the Player stats choices


def _held_reason(reason):
    """An upload that ended this way is not tried again for the same match and seat (a refusal the store will repeat)."""
    return isinstance(reason, str) and (reason.startswith('refused') or reason == 'certificate')


def _ticket_key(ticket):
    """(url, match, side) of a ticket, or None when it is not a dict."""
    if not isinstance(ticket, dict):
        return None
    return (ticket.get('url'), ticket.get('match'), ticket.get('side'))


class MultiplayerCtl(Part):
    SLICES = {'multiplayer': 'view'}
    CALLS = {'mp_set_name': 'set_name', 'mp_set_ext': 'set_ext', 'mp_set_press': 'set_press', 'mp_refresh': 'refresh',
             'mp_create': 'create', 'mp_join': 'join', 'mp_ready': 'ready', 'mp_leave': 'leave',
             'mp_launch_now': 'launch_now', 'mp_set_rule': 'set_rule', 'mp_roster_mode': 'set_roster_mode', 'mp_net': 'set_net',
             'mp_reset_rules': 'reset_rules', 'mp_set_chel_rule': 'set_chel_rule',
             'mp_reset_chel_rules': 'reset_chel_rules', 'mp_set_chel_stats': 'set_chel_stats', 'mp_set_mode': 'set_mode', 'mp_history_refresh': 'history_refresh',
             'mp_history_player': 'history_player', 'mp_history_close': 'history_close',
             'mp_result_open': 'result_open', 'mp_result_close': 'result_close', 'mp_result': 'send_result',
             'mp_review_open': 'review_open', 'mp_review_close': 'review_close', 'mp_set_hidden': 'set_hidden',
             'mp_set_hud': 'set_hud', 'mp_set_link': 'set_link', 'mp_set_live': 'set_live', 'mp_set_record': 'set_record',
             'mp_set_you_hidden': 'set_you_hidden', 'mp_say': 'say', 'mp_shadnet_signin': 'shadnet_signin',
             'mp_shadnet_register': 'shadnet_register', 'mp_shadnet_create': 'shadnet_create',
             'mp_set_reports': 'set_reports', 'mp_reports_seen': 'notice_seen', 'mp_send_report': 'send_report',
             'mp_create_chel': 'create_chel',
             'mp_side': 'set_side', 'mp_start': 'start_countdown', 'mp_dismiss_closed': 'dismiss_closed',
             'mp_live_frames': 'live_frames', 'mp_replay_get': 'replay_get', 'mp_local_replays': 'local_replays',
             'mp_local_replay': 'local_replay', 'mp_local_replay_delete': 'local_replay_delete',
             'mp_local_live': 'local_live', 'mp_club_colours': 'club_colours'}
    TAB = 'multiplayer'

    def __init__(self, ctl):
        super().__init__(ctl)
        self.mlock = threading.RLock()
        prefs = ctl.prefs.get('multiplayer') or {}
        self.name = str(prefs.get('name') or '')[:NAME_MAX]
        self.typed_ext = prefs.get('ext') if isinstance(prefs.get('ext'), int) else None
        checked = prefs.get('shadnet') if isinstance(prefs.get('shadnet'), dict) else {}
        # the Online ID and account id the app's own ShadNet sign-in proved (never the password)
        self.checked = ({'npid': checked['npid'], 'account': checked['account']}
                        if isinstance(checked.get('npid'), str) and isinstance(checked.get('account'), int) else None)
        self.sn_login = shadnet.login           # seams for tests
        self.sn_register = shadnet.register
        self.press_title = prefs.get('press', True) is not False
        self.show_hud = prefs.get('hud', True) is not False     # the card and the chat over the game
        self.show_link = prefs.get('link', True) is not False   # the connection readout in the game's corner
        self.share_live = prefs.get('live', True) is not False  # 1.03 L5: my online matches' live score goes to the server
        self.record_local = prefs.get('record', True) is not False  # 1.03 A3: my offline games recorded on this PC
        self.you_hidden = prefs.get('you_hidden') is True   # 1.03: column 1 folded to a rail (the window keeps no storage)
        self.own_sampler = self.own_tap = None     # 1.03 A1: the sampler this app made for an upload (_own_frames)
        self.live_reader = None     # 1.03 L1: the score reader of the lobby game this app started (livegame.Reader)
        self.frame_source = None    # 1.03 A1: the positions source (livegame's sampler); None: no frames, no uploads
        self.uploader = None        # 1.03 A2: the running online uploader (replayup.Uploader), if any
        self.replay_held = None     # 1.03 A2: (url, match, side) a store refused for good: no new upload for it
        self.replay_store = None    # 1.03 A4: the store's {url, pin} from the last live answer (`replay`)
        self.live_frames_at = 0.0   # 1.03 A4: when the page last asked for frames (once per LIVE_FRAMES_GAP)
        self.replay_dir = None      # 1.03 A3: the local replays folder (None: the app's replays folder)
        self.local_game = None      # U7: the Play watch's offline recording (gamerec.LocalGame), for the Live view
        self.local_view = None      # U7: {sampler, tap, puck, skaters}: the Live view's look at that game
        self.replay_cache = None    # 1.03 A4: the online replays' cache folder (None: the app's cache folder)
        self.live_for = None        # (code, token) of the lobby that started that game
        self.live_matched = False   # the lobby's last answer says my match is on (the reader reads only then)
        self.play_reader = None     # 1.03: the score reader of the current match of a game started from Play
        self.reports = prefs.get('reports') is True             # the player's answer: crash and early-end reports, yes or no
        self.reports_asked = prefs.get('reports_asked') is True  # the one-time question has been answered
        self.reports_seen = prefs.get('reports_seen') is True    # 1.01: the notice that reports are on was shown (reports_on)
        self.saves_told = prefs.get('saves_told') is True        # 1.03: the notice that names the saves was shown
        self.report = {'busy': False, 'note': '', 'error': ''}  # the last report (manual, or automatic when it went)
        self.saves_sent = None      # seam for tests: the file of the saves sent lately (None: the app's reports folder)
        self.hud = None
        self.link_shown = False     # the corner readout got figures (it gets None once the game stops running)
        self.open_link = None       # the thread showing the readout for a game started from Play (no lobby), 0.90.2
        self.open_link_proc = None  # the game it watches (1.01 O2: a watch whose game ended gives way to the next)
        self.peak_ping = 0          # the worst ping of the last game's match (1.01 O2: the lag line), 0 for none yet
        self.chat_mark = {}         # (code, token) -> the newest chat number already shown
        self.url_override = str(prefs.get('url') or '')
        self.logged = {'npid': '', 'account': None, 'why': ''}   # what shadPS4's log said at the last look
        self.checks = None          # [{key, label, text, tone, go}] of the last look
        self.lobbies = []           # the public list
        self.ones_open = False      # the server takes Ones lobbies now (its lobby list says `ones`)
        self.ones_patched = False   # this app's game patch has the Ones two-player block (looked at with the list)
        self.error = ''             # the last thing that went wrong, in words
        self.closed = ''            # why my lobby closed by itself (after its game), until I dismiss it or enter another
        self.played_in = None       # (code, token) of the lobby whose match I reached (it closes when NHL 19 closes)
        self.busy = ''              # a call in flight ('create', 'join', ...)
        self.prep = ''              # what Ready does before it tells the lobby (the shadPS4 build, the patch), for the card
        self.auto_patched = None    # the lobby code Ready patched the game for (once per lobby)
        self.prep_why = ''          # why Ready's preparation could not do its part here (said with a lobby refusal)
        # 0.98.0 (a tester: the host's edits did not reach the match): the host roster the last Ready sent here
        # ({code, crc, label, fp}) and what changed since (('ready' | 'late', text) or None), see _roster_watch
        self.sent_roster = None
        self.roster_note = None
        self.shown_now = False
        self.looked = False
        self.code = self.token = None
        self.lobby = None           # the server's view of my lobby
        self.me = 0                 # my index in lobby['players']
        self.down = 0               # polls in a row the service did not answer
        self.game = None            # the launch card: {phase, note, manual, failed}
        self.rules = None           # lab override of the rules the launch bakes ({rule: value}); else the lobby's
        self.launched_for = None    # (code, token) the launch was started for
        self.job = None
        self.poller = None
        # seams for tests
        self.threads = True
        self.make_client = LC.LobbyClient
        self.press = keypress.press
        self.sleep = time.sleep
        self.now = time.time
        self.app_stopped = -APP_STOP_WINDOW     # when the app last stopped NHL 19 for a lobby (_restart_for_hook)
        self.game_proc = None   # the process of the lobby's own start (launch.start): its exit code judges the end
        self.running = overlay.emulator_running
        self.stop_emulator = launch.stop_emulator
        self.make_hud = lambda: hud.Hud(hud.emulator_rect, on_hotkey=self._hotkey, hotkeys=hud.PHRASE_KEYS)
        self.hud_ok = hud.available
        self.service_down = False   # the last ask of the service got no answer
        self.down_logged = ''       # the reason of the last "did not answer" written to the error log (once per reason)
        self.hist = {'raw': None, 'who': None, 'entering': None, 'form_error': '', 'error': '', 'supported': True,
                     'busy': False, 'review': None, 'seen': None, 'carded': None}   # the match history: the server's last answer, the
        # opened player, the open form, the opened review, and the newest confirmed match of mine already looked at
        # (`carded`: the newest one the HUD card was shown for)
        self.live_feed = {'supported': True, 'every': LIVE_POLL}    # GET /api/lobbies/live (1.03 L3)

    # --- who I am ------------------------------------------------------------------------------------------------
    def ext(self):
        """(ShadNet id, where it came from): the game's own sign-in wins (live 2026-11-07: a typed id that was not the
        player's own made two players one); a typed one only while the log has none; (None, '') when neither."""
        if self.logged.get('account'):
            return self.logged['account'], self.logged.get('from') or 'log'
        if self.typed_ext and self.logged.get('state') != 'stale':
            return self.typed_ext, 'typed'
        return None, ''

    def my_name(self):
        """The name friends see: the ShadNet Online ID (one name per player, owner 2026-11-07); a typed name only
        while there is none."""
        return self.logged.get('npid') or self.name or ''

    def _remember(self):
        self.ctl.remember(multiplayer={'name': self.name, 'ext': self.typed_ext, 'press': self.press_title,
                                       'url': self.url_override, 'hud': self.show_hud,
                                       'link': self.show_link, 'live': self.share_live, 'record': self.record_local,
                                       'you_hidden': self.you_hidden, 'shadnet': self.checked,
                                       'reports': self.reports, 'reports_asked': self.reports_asked,
                                       'reports_seen': self.reports_seen, 'saves_told': self.saves_told})

    def set_name(self, name):
        name = ' '.join(str(name or '').split())[:NAME_MAX]
        with self.mlock:
            self.name = name
            self._remember()
        self._changed()
        return {'ok': True}

    def set_ext(self, text):
        """The typed ShadNet id; '' puts the log's back."""
        text = str(text or '').strip()
        if text and not (EXT.match(text) and int(text) > 0):
            return self._fail('The ShadNet id is a number: copy it from the log line, after accountId=.')
        with self.mlock:
            self.typed_ext = int(text) if text else None
            self._remember()
            self.error = ''
        self._changed()
        return {'ok': True}

    def shadnet_signin(self, npid, password, new=False):
        """The player's own ShadNet account into shadPS4 (gamesetup.shadnet_signin). The app signs in to ShadNet
        first: a wrong password never reaches the game, and the account id is known at once (no NHL 19 run needed).
        When ShadNet does not answer it is saved anyway and the id comes from the game's next sign-in."""
        try:
            npid, password = self._can_save(npid, password)
        except gamesetup.SetupError as err:
            return self._fail(str(err))
        account = None
        why = f'Saved, but ShadNet did not answer. Start NHL 19 once so it signs in as {npid}, then press Check again.'
        try:
            account = self.sn_login(npid, password)
        except shadnet.ShadNetDown as err:
            self.ctl.host.log(f"Multiplayer: ShadNet check of npid='{npid}' got no usable answer ({err}); saved unchecked.")
        except shadnet.ShadNetError as err:
            if not (new and err.code == 8):
                return self._fail(str(err))
            # a brand-new account the server does not take yet (e-mail not confirmed): the password is right
            why = f'Account {npid} made. Confirm the e-mail ShadNet sent, then press Check again.'
        return self._save_signin(npid, password, account, why)

    def _can_save(self, npid, password):
        """(npid, password) cleaned when they can be written now, else SetupError."""
        if not self.logged.get('user_dir'):
            raise gamesetup.SetupError('Find NHL 19 in Setup first.')
        npid, password = gamesetup.shadnet_check(npid, password)
        if overlay.emulator_running():
            raise gamesetup.SetupError('NHL 19 is running. Close the game first, then try again.')
        if overlay.launcher_running():
            raise gamesetup.SetupError("shadPS4's launcher is open: it keeps its own copy of the users and can write "
                                       'over the sign-in. Close it, then try again.')
        return npid, password

    def _save_signin(self, npid, password, account, why):
        user = self.logged.get('user_dir') or ''
        try:
            npid = gamesetup.shadnet_signin(user, npid, password)
        except gamesetup.SetupError as err:
            return self._fail(str(err))
        with self.mlock:
            self.typed_ext = None
            self.checked = {'npid': npid, 'account': account} if account else None
            self._remember()
            self.error = ''
            if account:
                self.logged = dict(self.logged, npid=npid, account=account, state='signed_in', why='',
                                   **{'from': 'shadnet'})
            else:
                self.logged = dict(self.logged, npid=npid, account=None, state='stale', why=why)
        # npid='...' as shadPS4 logs it: the scrub takes it out of a Logs send even after the ID changed (1.01 round D)
        self.ctl.host.log(f"Multiplayer: ShadNet sign-in set to npid='{npid}'" + (f' (account {account}).' if account else '.'))
        self.refresh()
        return {'ok': True, 'npid': npid, 'account': account}

    def shadnet_create(self, npid, email, password):
        """Make a new ShadNet account (the site's sign-up, from the app) and sign in with it."""
        try:
            npid, password = self._can_save(npid, password)     # before the account exists: nothing left half done
        except gamesetup.SetupError as err:
            return self._fail(str(err))
        email = str(email or '').strip()
        if len(password) < 6:
            return self._fail('The password needs at least 6 characters.')
        if not EMAIL.fullmatch(email) or len(email) > 120:
            return self._fail('Type a real e-mail address (ShadNet may send a confirmation).')
        try:
            self.sn_register(npid, password, email, agent=f'OvertimeRoster/{VERSION}')
        except shadnet.ShadNetDown as err:
            return self._fail(f'{err} Or make the account on the ShadNet site.')
        except shadnet.ShadNetError as err:
            return self._fail(str(err))
        self.ctl.host.log(f"Multiplayer: made ShadNet account npid='{npid}'.")
        out = self.shadnet_signin(npid, password, new=True)
        if not out.get('ok'):
            return dict(out, created=True, error=f'Account {npid} made. ' + out.get('error', ''))
        return dict(out, created=True)

    @staticmethod
    def shadnet_register():
        webbrowser.open(gamesetup.SHADNET_REGISTER)
        return {'ok': True}

    def set_press(self, on):
        with self.mlock:
            self.press_title = bool(on)
            self._remember()
        self._changed()
        return {'ok': True}

    # --- the lobby service ---------------------------------------------------------------------------------------
    def url(self):
        """The lobby service's address: the server Setup patches the game to (https://<host>); a typed override only
        for the lab (this PC's server), because the lobby and the game's login must be the same server."""
        host = self.ctl.setup.server['host']
        base = f'https://{host}'
        if self.url_override and self.url_override.rstrip('/') != base:
            if LC.lab_url(self.url_override) and host in LOCAL:
                return self.url_override
            raise LC.LobbyRefused(0, f'The lobby address must be the server Setup uses ({host}).')
        return base

    def client(self):
        return self.make_client(self.url())

    # --- reading the PC ------------------------------------------------------------------------------------------
    def look(self):
        """The log and the patch (files are hashed: not under any lock)."""
        c = self.ctl
        setup = c.setup
        emu = setup.known_emulator()
        user = gamesetup.emu_user_dir(emu) if emu else ''
        log = gamesetup.shadnet_log(user) if user else None
        who = gamesetup.shadnet_identity(user, log) if user else {'npid': '', 'account': None, 'state': None}
        if who['state'] == 'stale':
            why = (f'The ShadNet account changed to {who["npid"]}. Start NHL 19 once so it signs in as '
                   f'{who["npid"]}, then press Check again.')
        elif user and not who['npid']:
            why = 'Sign in to ShadNet below, or create your own account here.'
        else:
            why = gamesetup.shadnet_why(log) if user else ''
        logged = {'npid': who['npid'], 'account': who['account'], 'state': who['state'], 'why': why,
                  'user_dir': user}
        checked = self.checked
        if (not who['account'] and checked and who['npid'] and (log or {}).get('state') != 'rejected'
                and checked['npid'].casefold() == who['npid'].casefold()):
            # the app's own ShadNet sign-in proved this Online ID's account id: no NHL 19 run needed
            logged.update(account=checked['account'], state='signed_in', why='', **{'from': 'shadnet'})
        checks = self._checks(emu)
        with self.mlock:
            self.logged, self.checks = logged, checks
        return checks

    def _checks(self, emu):
        c = self.ctl
        game_dir = c.game_dir
        if not emu:
            patch = ('bad', 'shadPS4 not set up', 'setup')
            roster = ('caution', 'not known yet', 'setup')
        else:
            try:
                patch_ctl.adopt_patch(c.setup)
                eboot = gamesetup.status(emu)
                st = overlay.status(game_dir) if game_dir and c.game.ok else None
            except (OSError, ValueError, gamesetup.SetupError, overlay.PatchError) as err:
                eboot, st = None, None
                c.host.log(f'Multiplayer: the patch could not be read ({err!r}).')
            layers = (st or {}).get('layers') or {}
            problems = list((eboot or {}).get('problems') or ())
            keys_only = bool(eboot) and eboot.get('installed') and bool(problems) and all(
                str(p).startswith('network switched off') for p in problems)
            if keys_only and not eboot.get('intact'):
                patch = ('caution', 'network switched off: the game start turns it on', None)
            elif not eboot or not eboot.get('installed') or not eboot.get('intact'):
                patch = ('bad', 'not patched', 'patch')
            elif not st or 'menus' not in layers:
                patch = ('bad', 'online start missing', 'patch')
            elif st.get('problems'):
                patch = ('caution', 'changed since applied', 'patch')
            else:
                patch = ('good', 'on and intact', None)
            if 'database' in layers:
                roster = ('good', 'Overtime roster', None)
            elif layers:
                roster = ('caution', 'not the Overtime roster', 'update')
            else:
                roster = ('caution', 'game not patched', 'patch')
        return [{'key': 'roster', 'label': 'Roster', 'tone': roster[0], 'text': roster[1], 'go': roster[2]},
                {'key': 'patch', 'label': 'Patch', 'tone': patch[0], 'text': patch[1], 'go': patch[2]}]

    def shown(self):
        """The tab shows: look at the PC and the service, clear a hook an earlier run left."""
        with self.mlock:
            self.shown_now = True
            first, self.looked = not self.looked, True
        self.refresh()
        if first:
            self._spawn(self._clear_stale_hook, 'mp-hook')
        self._ensure_poller()

    def hide(self):
        with self.mlock:
            self.shown_now = False

    def refresh(self):
        """Look at the PC and the service again (a job: files are hashed and the service may be slow)."""
        self._spawn(self._refresh_job, 'mp-look')
        return {'ok': True}

    def _refresh_job(self):
        try:
            self.look()
            self._lobbies()
            self._history()
        except EXPECTED as err:
            self._set_error(str(err))
        self._changed()

    def _lobbies(self):
        try:
            rows = self.client().lobbies()
        except LC.LobbyDown as err:
            self._server_down(True, err)
            return
        except LC.LobbyRefused as err:
            self._set_error(err.text)
            return
        self._server_down(False)
        ones = isinstance(rows, dict) and rows.get('ones') is True
        patched = ones and self._ones_patched()
        rows = rows.get('lobbies') if isinstance(rows, dict) else rows
        with self.mlock:
            self.lobbies = [r for r in rows or [] if isinstance(r, dict) and r.get('code')]
            self.ones_open = ones
            self.ones_patched = patched

    def _ones_patched(self):
        """Whether the patch this app's lobby matches take their local blocks from (Setup's, _own_text) has the Ones
        two-player block (ONES_UNPATCHED)."""
        try:
            return xmlpatch.has_ones_two(self.ctl.setup._xml())
        except (xmlpatch.PatchError, gamesetup.SetupError, AttributeError, KeyError, TypeError, ValueError):
            return False

    def _ones_refused(self):
        """Why this app cannot pick Ones now (ONES_CLOSED, ONES_UNPATCHED), or None."""
        if not self.ones_open:
            return ONES_CLOSED
        return None if self.ones_patched else ONES_UNPATCHED

    def _list_job(self):
        self._lobbies()
        self._changed()

    def _server_down(self, down, err=None):
        """The service answered or not. Why it did not goes to the error log once per reason (a tester's "SERVER not
        reachable" left nothing to read, 2026-11-03); a certificate this PC cannot check gets its own words."""
        with self.mlock:
            self.service_down = down
            if down:
                self.error = (CERT_TEXT if getattr(err, 'certificate', False) else
                              DNS_TEXT if getattr(err, 'name', False) else DOWN_TEXT)
                log = err is not None and str(err) != self.down_logged
                if log:
                    self.down_logged = str(err)
            else:
                log = False
                self.down_logged = ''
                if _down_text(self.error):
                    self.error = ''
        if log:
            try:
                where = self.url()
            except LC.LobbyError:
                where = ''
            jobs.log_block(err, f'Lobby service {where}'.rstrip())

    # --- lobby calls ---------------------------------------------------------------------------------------------
    def create(self, public=True):
        return self._enter('create', lambda ext, name: self.client().create(name, ext, bool(public)))

    def create_chel(self, mode=RU.CHEL_DROPIN, public=True, split=False):
        """A CHEL lobby (0.90.0): a World of Chel party of 1 or more in `mode`; `split` into Home and Away (the members
        play each other, the CPU fills the rest), else the party plays another party or solo players."""
        if not CHEL_LOBBIES:
            return self._fail('CHEL lobbies are not available yet. Host a Quick lobby.')
        if mode not in CHEL_PICK:
            return self._fail('Pick a World of Chel mode.')
        if mode == RU.CHEL_ONES and self._ones_refused():
            return self._fail(self._ones_refused())
        def make(ext, name):
            try:
                return self.client().create(name, ext, bool(public), mode=mode, kind='chel',
                                            split=bool(split) and mode in CHEL_SPLIT)
            except LC.LobbyRefused as err:
                if err.status == 422 and 'versus, shootout or threes' in (err.text or ''):
                    # a server before 0.90.0 knows Quick modes only
                    raise LC.LobbyRefused(422, OLD_SERVER_CHEL) from None
                raise
        return self._enter('create', make)

    def set_side(self, side):
        """A member of a CHEL lobby with sides (split, or 0.97.0 team picks) moves to Home (0) or Away (1)."""
        if side not in (0, 1):
            return {'ok': False}
        with self.mlock:
            code, token = self.code, self.token
        if not code:
            return {'ok': False}
        try:
            lobby = self.client().side(code, token, side)
        except LC.LobbyError as err:
            return self._lobby_error(err)
        self._apply(lobby)
        return {'ok': True}

    def start_countdown(self, seconds):
        """The host of a CHEL lobby starts the countdown (0.96.0): everyone ready launches early, at 0:00 the ready
        players launch and the rest wait for the next match. 0 cancels; on a lobby whose game is on, the next round."""
        try:
            seconds = int(seconds or 0)
        except (TypeError, ValueError):
            return {'ok': False}
        if seconds and seconds not in COUNTDOWNS:
            return {'ok': False}
        with self.mlock:
            code, token = self.code, self.token
        if not code:
            return {'ok': False}
        try:
            lobby = self.client().start(code, token, seconds)
        except LC.LobbyRefused as err:
            if err.status == 404 and not (err.text or '').startswith('no such lobby'):
                return self._fail(OLD_SERVER_COUNTDOWN)     # a server before 0.96.0 has no such route
            return self._lobby_error(err)
        except LC.LobbyError as err:
            return self._lobby_error(err)
        self._apply(lobby)
        return {'ok': True}

    def _benched(self, lobby):
        """I wait on the bench of a launching or matched CHEL lobby (0.96.0 servers say so per player)."""
        players = lobby.get('players') or []
        mine = players[self.me] if 0 <= self.me < len(players) and isinstance(players[self.me], dict) else {}
        return bool(mine.get('bench'))

    def _chel(self):
        with self.mlock:
            return (self.lobby or {}).get('kind') == 'chel'

    def _game_name(self):
        with self.mlock:
            mode = (self.lobby or {}).get('mode')
        return ALL_NAMES.get(mode) or GAME_NAMES[RU.VERSUS]

    def join(self, code):
        try:
            code = LC._code(code)
        except LC.LobbyRefused as err:
            return self._fail(err.text)
        with self.mlock:
            ones = any(r.get('code') == code and r.get('mode') == RU.CHEL_ONES for r in self.lobbies)
        if ones and self.ones_open and not self.ones_patched:     # a listed Ones lobby; ONES_CLOSED is the server's call
            return self._fail(ONES_UNPATCHED)
        def enter(ext, name):
            try:
                return self.client().join(code, name, ext, chel=CHEL_LOBBIES)
            except LC.LobbyRefused as err:
                if not CHEL_LOBBIES and err.status == 409 and 'World of Chel' in (err.text or ''):
                    raise LC.LobbyRefused(409, NO_CHEL_JOIN) from None   # the server's words ask for an app update
                raise
        return self._enter('join', enter)

    def _enter(self, what, call):
        ext, _from = self.ext()
        name = self.my_name()
        if not ext:
            return self._fail('Set your ShadNet id first: a lobby is tied to your game\'s sign-in.')
        if not name:
            return self._fail('Type your name first.')
        with self.mlock:
            if self.code:
                return self._fail('Leave your lobby first.')
            if self.busy:
                return {'ok': False}
            self.busy = what
        try:
            got = call(ext, name)
        except LC.LobbyError as err:
            return self._lobby_error(err)
        finally:
            with self.mlock:
                self.busy = ''
        self._joined(got)
        return {'ok': True}

    def _joined(self, got):
        lobby = got['lobby']
        with self.mlock:
            self.code, self.token = lobby['code'], got['token']
            self.lobby, self.me = lobby, int(got.get('you', 0))
            self.error, self.down, self.game, self.launched_for = '', 0, None, None
            self.closed, self.played_in, self.live_matched = '', None, False
        self._changed()
        self._announce(lobby['code'], got['token'])
        self._ensure_poller()

    def _announce(self, code, token):
        """Right after create/join (0.80): the host sets its match recipe, then this app tells its caps (the server
        cannot tell "not ready yet" from a 0.70 app until it hears them). A server that does not know them: logged."""
        client = self.client()
        try:
            if self.me == 0 and hasattr(client, 'match'):
                self._apply(client.match(code, token, matchsetup.recipe(self.ctl.setup._xml())))
            self._apply(client.ready(code, token, False, caps=caps()))
        except (LC.LobbyError, matchsetup.MatchSetupError, xmlpatch.PatchError, AttributeError, TypeError) as err:
            self.ctl.host.log(f'Multiplayer: the match setup was not announced ({err}).')

    # --- the match-only setup (0.80, docs/plans/mellow-crunching-hippo.md) --------------------------------------
    def _match_plan(self):
        """The lobby's match setup when both apps make one: {'recipe', 'id', 'emu_sha'}; None otherwise (a 0.70 partner,
        or no recipe: today's flow)."""
        with self.mlock:
            lobby = self.lobby or {}
        r = lobby.get('match')
        if not (lobby.get('match_setup') and isinstance(r, dict)):
            return None
        emu = lobby.get('online_emu') if isinstance(lobby.get('online_emu'), dict) else {}
        return {'recipe': r, 'id': lobby.get('match_id') or '', 'emu_sha': emu.get('sha256') or None}

    def _own_text(self):
        """This player's own patch text for the local-only blocks: this version's patch for Setup's server and
        resolution (never the installed file: it may name another server), Seattle in Be a Pro only with the league
        layer (as online_minimum)."""
        text = self.ctl.setup._xml()
        game_dir = self.ctl.game_dir
        layers = ((overlay.status(game_dir) or {}).get('layers') or {}) if game_dir else {}
        return text if 'league' in layers else xmlpatch.bap32_off(text)

    def _match_fingerprint(self, plan):
        return xmlpatch.netplay_fingerprint(matchsetup.match_xml(plan['recipe'], self._own_text()))

    def _tag_inputs(self, plan, emu):
        """onlinetag inputs of the next start (launch.start writes the tag of the same inputs). A lobby match: the match
        patch, the chosen build (_ready_job brought it up to date before Ready), the key the match config gets."""
        game_dir = self.ctl.game_dir
        if plan is None:
            return onlinetag.start_inputs(emu, game_dir)
        run = self._lobby_exe() or emu
        text = matchsetup.match_xml(plan['recipe'], self._own_text())
        return onlinetag.match_inputs(emu, game_dir, text, run)

    def _lobby_exe(self):
        """The shadPS4 a lobby match starts: what Play would start (Setup._play_exe: the player's own portable
        shadPS4, else the build chosen on the Boost card) when it is on this PC, else None (the app's shadPS4 starts).
        Any build plays online from 0.99.0 (owner 2026-11-22: the tag holds no exe sha, onlinetag); before, every lobby
        played boost.DEFAULT, and before 2026-11-16 the copy the server pinned (onlineemu; the pin is not read)."""
        play = getattr(self.ctl.setup, '_play_exe', None)
        if play is None:            # a bare Setup (tests)
            return None
        try:
            return play()[0] or None
        except Exception as err:    # noqa: BLE001
            jobs.log_block(err, 'The shadPS4 for a lobby match')
            return None

    @staticmethod
    def _fallback_note(why, exe, emu):
        """What the Game card says when a match cannot start the build chosen on the Boost card (`why`, from
        _lobby_build) and starts on the shadPS4 Setup found instead (launch.start with no exe), '' when the chosen build
        or the player's own portable shadPS4 starts. 0.99.2 (owner 2026-11-23, after an online player found matches
        uglier than offline): no quiet fallback, since DLSS and the Picture options come only with the v3 build."""
        if exe or not why:
            return ''
        label = boost.BUILDS.get(boost.build_of(emu) or '', {}).get('label') if emu else None
        on = f'the {label} build' if label else 'the shadPS4 Setup found'
        return f'This match plays on {on}: {why.rstrip(".")}.'

    def _lobby_build(self, note=None):
        """The chosen build switched on and up to date (Setup.online_boost, waits for a download). '' or why not."""
        setup = self.ctl.setup
        if not hasattr(setup, 'online_boost'):      # a bare Setup (tests): nothing to prepare
            return ''
        try:
            got = setup.online_boost(note)
        except Exception as err:    # noqa: BLE001
            jobs.log_block(err, 'Lobby build before an online Ready')
            got = 'it did not install'
        if got == 'none published':
            return 'the shadPS4 build chosen on the Boost card is not on its server right now'
        if got not in ('on', 'already'):
            return f'the shadPS4 build chosen on the Boost card could not be switched on ({str(got).rstrip(".")})'
        return ''

    def _restore(self, note_on_fail=True, only=None):
        """The player's own setup back (the game has closed). '' or why it could not (logged, said on the card).
        `only`: that match setup alone (matchsetup.identity), not a newer one a start made meanwhile."""
        try:
            got = matchsetup.restore(running=self.running, log=self.ctl.host.log, only=only)
        except (matchsetup.MatchSetupError, OSError) as err:
            self.ctl.host.log(f'Multiplayer: your own setup could not be put back yet ({err}).')
            if note_on_fail:
                with self.mlock:
                    if self.game:
                        self.game = dict(self.game, note=f'{self.game.get("note") or ""} Your own setup comes back at '
                                                         'the next start of the app.'.strip())
                self._changed()
            return str(err)
        return '' if got in ('done', 'none') else got

    def ready(self, value=True):
        """Ready: first the game is made fit for online play with no click (owner 2026-11-08: "we just handle all
        things for him"): the shadPS4 build chosen on the Boost card, up to date (Setup.online_boost; any build plays
        online from 0.99.0), the patch file of this version (patch_ctl.refresh_network) and, for a game without the patch, the eboot
        patch alone (patch_ctl.online_minimum). Then the lobby is told. A job: the card shows what it does (`prep`)."""
        with self.mlock:
            code, token = self.code, self.token
        if not code:
            return {'ok': False}
        if not value:
            return self._send_ready(code, token, False)
        with self.mlock:
            if self.busy:
                return {'ok': False}
            self.busy, self.prep = 'ready', 'Getting your game ready for online play...'
        self._changed()
        if self._spawn(lambda: self._ready_job(code, token), 'mp-ready') is None:
            return self._ready_job(code, token)     # no threads (tests): at once
        return {'ok': True}

    def _prep_note(self, text):
        with self.mlock:
            self.prep = text
        self._changed()

    def _ready_job(self, code, token):
        try:
            plan = self._match_plan()
            if plan is not None:            # 0.80 pair: the lobby build; nothing else of the player's own setup changes
                self._prep_note('Getting your shadPS4 build ready...')
                # not under a running game (a Next round): the match start switches it on once the game is closed
                self.prep_why = '' if self.running() else self._lobby_build(self._prep_note)
                return self._send_ready(code, token, True)
            try:
                # 0.96.0: Ready again with NHL 19 on (Next round): no build switch or patch under a running game
                self.prep_why = '' if self.running() else self._prepare_online(code) or ''
            except Exception as err:    # noqa: BLE001 (Ready goes on: the lobby compares what is there)
                jobs.log_block(err, 'Preparing the game for an online Ready')
                self.prep_why = ''
            return self._send_ready(code, token, True)
        finally:
            with self.mlock:
                self.busy, self.prep = '', ''
            self._changed()

    def _prepare_online(self, code):
        """The build, then the patch. Returns why a part could not be done here ('' when all went in)."""
        setup = self.ctl.setup
        if not hasattr(setup, 'online_boost'):      # a bare Setup (tests): nothing to prepare
            return ''
        built = self._lobby_build(self._prep_note)
        why = [built] if built else []
        patch_ctl._refresh_before_start(setup)      # the patch file of this version and server, network keys on
        emu = setup.known_emulator()
        game_dir = self.ctl.game_dir
        if not emu or not game_dir:
            return '; '.join(why)
        if gamesetup.patch_fingerprint(emu) != 'none' and (overlay.status(game_dir) or {}).get('layers'):
            return '; '.join(why)
        with self.mlock:
            again, self.auto_patched = self.auto_patched == code, code
        if not again:                               # once per lobby
            self._prep_note('Patching your game for online play...')
            try:
                patch_ctl.online_minimum(setup)     # the eboot patch, network keys, online start: about a second
            except (gamesetup.SetupError, overlay.PatchError, xmlpatch.PatchError, OSError, ValueError) as err:
                self.ctl.host.log(f'Multiplayer: the patch for online play did not go in ({err}).')
                why.append(f'the patch for online play could not go in ({str(err).rstrip(".")})')
        return '; '.join(why)

    def _send_ready(self, code, token, value):
        patch = game = None
        tag_why = ''
        if value:
            emu = self.ctl.setup.known_emulator()
            plan = self._match_plan()
            try:
                if plan is not None:        # what the game will play with: the match patch (the server logs both)
                    patch = self._match_fingerprint(plan)
                else:
                    patch = gamesetup.patch_fingerprint(emu) if emu else 'none'
            except (OSError, ValueError, gamesetup.SetupError, matchsetup.MatchSetupError, xmlpatch.PatchError) as err:
                self.ctl.host.log(f'Multiplayer: the patch could not be read ({err!r}).')
            try:
                plays = (self._lobby_exe() or emu) if plan is not None else emu
                game = dict(gamesetup.game_identity(self.ctl.game_dir) if self.ctl.game_dir else {},
                            **gamesetup.emulator_identity(plays), app=VERSION, cpu=gamesetup.cpu_tag())
            except Exception as err:   # the identity is for the log: Ready goes on without it
                self.ctl.host.log(f'Multiplayer: the game could not be read ({err!r}).')
                game = {}               # the tag still goes: the lobby compares it
            if self.ctl.game_dir:
                try:    # the value the start will send (the lobby refuses another before launch)
                    inp = self._tag_inputs(plan, emu)
                    game['online'], tag_why = onlinetag.sent(inp), onlinetag.why(inp)
                except Exception as err:   # noqa: BLE001 (the game's own value stays)
                    self.ctl.host.log(f'Multiplayer: the matchmaking tag could not be made ({err!r}).')
            game = game or None
        if value and self._hosts_own_roster():
            try:
                self._upload_roster(code, token)
            except hostroster.HostRosterError as err:
                return self._fail(str(err))
            except LC.LobbyError as err:
                return self._lobby_error(err)
        try:
            lobby = self.client().ready(code, token, bool(value), patch, game, caps=caps())
        except LC.LobbyRefused as err:
            here = '; '.join(x.rstrip('.') for x in (self.prep_why, tag_why) if x) if value else ''
            if here:                                # say what went wrong here, not only the lobby's general advice
                return self._fail(f'{err.text} (here: {here})')
            return self._lobby_error(err)
        except LC.LobbyError as err:
            return self._lobby_error(err)
        self._apply(lobby)
        return {'ok': True}

    def _hosts_own_roster(self):
        with self.mlock:
            return self.me == 0 and (self.lobby or {}).get('roster_mode') == 'host'

    def _upload_roster(self, code, token):
        """Build the roster this host's game serves and give it to the lobby (at every Ready, so edits made since
        are in). The guest's game, and this one, download it by its CRC in Online Versus."""
        c = self.ctl
        if not c.game_dir or not c.game.ok:
            raise hostroster.HostRosterError('Pick your NHL 19 folder in Setup first.')
        try:
            with c.lock:
                s = c.session
                db, schema = (s.db if s is not None else None), c.game.schema()
                blob, crc, came = hostroster.host_roster(c.game_dir, schema, db)
                fp = hostroster.fingerprint(db, schema)     # after the build (it packs typed names): what went
                label = _roster_label(s, came)
        except (OSError, ValueError, KeyError, overlay.PatchError) as err:
            raise hostroster.HostRosterError(f'Your roster could not be read ({err}).') from None
        c.host.log(f'Multiplayer: uploading {label} ({len(blob)} bytes, CRC {crc[:12]}...).')
        self.client().upload_roster(code, token, blob)
        with self.mlock:
            self.sent_roster = {'code': code, 'crc': crc, 'label': label, 'fp': fp}
            self.roster_note = None

    def _roster_now(self):
        """hostroster.fingerprint of what Ready would send now (None when it cannot be told)."""
        c = self.ctl
        try:
            with c.lock:
                s = c.session
                return hostroster.fingerprint(s.db if s is not None else None, c.game.schema())
        except Exception:   # noqa: BLE001 (no game folder, a schema that does not read: Ready says so itself)
            return None

    def _roster_watch(self):
        """0.98.0 (a tester: "the host's roster changes did not reach the online game"). The host's roster goes at
        Ready, so a change made after it (a line, a position, a player, Undo, another roster opened) un-readies the
        host while the lobby has not launched: the next Ready sends the new one. Once launched the roster is fixed (the
        lobby refuses another): the host is told the match plays the one sent. A few ms per poll (no file built)."""
        with self.mlock:
            lobby, sent, code, token = self.lobby or {}, self.sent_roster, self.code, self.token
            players = lobby.get('players') or []
            mine = players[0] if players and isinstance(players[0], dict) else {}
            launched = lobby.get('state') in LAUNCHING
            watch = (bool(sent) and sent['code'] == code and self.me == 0 and lobby.get('roster_mode') == 'host'
                     and (launched or bool(mine.get('ready'))))
            if not watch:
                if self.roster_note and self.roster_note[0] == 'late' and not launched:
                    self.roster_note = None     # that match is over: the next Ready sends what is open then
                return
        now = self._roster_now()
        if now is None or now == sent['fp']:
            return
        if launched:
            with self.mlock:
                news = not self.roster_note
                self.roster_note = ('late', 'You changed your roster after the match started: this match plays the '
                                            'one you sent at Ready. Your changes go with your next Ready.')
            if news:
                self.ctl.host.log('Multiplayer: the roster changed after the launch (this match plays the one sent).')
                self._changed()
            return
        self.ctl.host.log('Multiplayer: the roster changed after Ready: not ready until Ready sends it again.')
        with self.mlock:
            self.roster_note = ('ready', 'Your roster changed after you pressed Ready, so you are not ready now. '
                                         'Press Ready again to send it.')
        self._send_ready(code, token, False)

    def set_roster_mode(self, mode):
        """The host picks whose roster the match plays on: 'server' (the online roster) or 'host' (the host's own
        roster and lines, uploaded at Ready; the guest's game adopts it)."""
        if mode not in ('server', 'host'):
            return self._fail('Pick the server roster or your own.')
        with self.mlock:
            code, token, me = self.code, self.token, self.me
            state = (self.lobby or {}).get('state')
        if not code:
            return {'ok': False}
        if me != 0:
            return self._fail('Only the host picks the roster.')
        if state in LAUNCHING:
            return self._fail('The game is starting: the roster is fixed now.')
        try:
            lobby = self.client().roster_mode(code, token, mode)
        except LC.LobbyError as err:
            return self._lobby_error(err)
        with self.mlock:
            self.roster_note = None         # both ready flags cleared: the next Ready sends it
        self._apply(lobby)
        return {'ok': True}

    def set_net(self, mode):
        """The host picks how the match connects (1.00.0 servers): 'server' (through the Overtime server, the default)
        or 'p2p' (Direct P2P, experimental: each game is told the other's internet address). The guest's Ready agrees."""
        if mode not in ('server', 'p2p'):
            return self._fail('Pick the server or Direct P2P.')
        with self.mlock:
            code, token, me = self.code, self.token, self.me
            state = (self.lobby or {}).get('state')
        if not code:
            return {'ok': False}
        if me != 0:
            return self._fail('Only the host picks the connection.')
        if state in LAUNCHING:
            return self._fail('The game is starting: the connection is fixed now.')
        try:
            lobby = self.client().net(code, token, mode)
        except LC.LobbyError as err:
            return self._lobby_error(err)
        self._apply(lobby)
        return {'ok': True}

    def _mode(self):
        """The game the lobby plays: 'versus' (also for a server before 0.71, which has no choice) 'shootout' or 'threes'."""
        with self.mlock:
            mode = (self.lobby or {}).get('mode')
        return mode if mode in RU.MODES else RU.VERSUS

    def set_mode(self, mode):
        """The host picks the game, Versus, Shootout or Threes (before Ready; the rules go back to that game's defaults);
        in a CHEL lobby one of CHEL_PICK."""
        if mode not in (CHEL_PICK if self._chel() else RU.MODES):
            return self._fail('Pick a World of Chel mode.' if self._chel() else 'Pick Versus, Shootout or Threes.')
        if mode == RU.CHEL_ONES and self._ones_refused():
            return self._fail(self._ones_refused())
        with self.mlock:
            code, token, me = self.code, self.token, self.me
            state = (self.lobby or {}).get('state')
        if not code:
            return {'ok': False}
        if me != 0:
            return self._fail('Only the host picks the game.')
        if state in LAUNCHING:
            return self._fail('The game is starting: the game is fixed now.')
        try:
            lobby = self.client().mode(code, token, mode)
        except LC.LobbyRefused as err:
            if err.status == 404:
                return self._fail('This server does not offer Online %s yet.' % ALL_NAMES[mode])
            return self._lobby_error(err)
        except LC.LobbyError as err:
            return self._lobby_error(err)
        self._apply(lobby)
        return {'ok': True}

    def set_rule(self, key, value):
        """The host picks one match rule (before Ready; the server clears both ready flags on a change)."""
        try:
            wanted = RU.validate({key: value}, partial=True, mode=self._mode())
        except RU.RulesError as err:
            return self._fail(str(err))
        return self._send_rules(wanted)

    def reset_rules(self):
        """The host puts every match rule back to the game's own."""
        return self._send_rules(RU.defaults(self._mode()))

    def set_chel_rule(self, key, value):
        """0.98.0: the host of a drop-in CHEL lobby picks one match setting ('' = the game's own); the server serves it
        onto the party's game and clears every ready flag on a change. Nothing is baked into the game."""
        try:
            wanted = RU.chel_validate({key: value})
        except RU.RulesError as err:
            return self._fail(str(err))
        return self._send_rules(wanted)

    def reset_chel_rules(self):
        """The host leaves every CHEL match setting to the game."""
        return self._send_rules({key: None for key in RU.CHEL_RULE_KEYS})

    def set_chel_stats(self, level):
        """0.99.1 (owner 2026-11-23): the host of a CHEL lobby picks the level every created player plays at
        (xmlpatch.CHEL_LEVELS). It goes in the host's match recipe, so every member's match patch carries it (apps
        before 0.99.1 too: they play the recipe's blocks); the server clears every ready flag on a change."""
        level = str(level or '')
        if level not in xmlpatch.CHEL_LEVELS:
            return self._fail('Pick one of the stat levels.')
        with self.mlock:
            code, token, me = self.code, self.token, self.me
            state = (self.lobby or {}).get('state')
        if not code:
            return {'ok': False}
        if not self._chel():
            return self._fail('Only a World of Chel lobby has a stat level.')
        if me != 0:
            return self._fail('Only the host picks the stat level.')
        if state in LAUNCHING:
            return self._fail('The game is starting: the stat level is fixed now.')
        try:
            lobby = self.client().match(code, token, matchsetup.recipe(self.ctl.setup._xml(), chel_level=level))
        except LC.LobbyError as err:
            return self._lobby_error(err)
        except (matchsetup.MatchSetupError, xmlpatch.PatchError) as err:
            return self._fail(f'The stat level was not set ({err}).')
        self._apply(lobby)
        return {'ok': True}

    def _send_rules(self, wanted):
        with self.mlock:
            code, token, me = self.code, self.token, self.me
            state = (self.lobby or {}).get('state')
        if not code:
            return {'ok': False}
        if me != 0:
            return self._fail('Only the host picks the match rules.')
        if state in LAUNCHING:
            return self._fail('The game is starting: the rules are fixed now.')
        try:
            lobby = self.client().settings(code, token, wanted)
        except LC.LobbyError as err:
            return self._lobby_error(err)
        self._apply(lobby)
        return {'ok': True}

    # --- the match history ---------------------------------------------------------------------------------------
    def history_refresh(self):
        self._spawn(self._history_job, 'mp-history')
        return {'ok': True}

    def _history_job(self):
        self._history()
        self._changed()

    def _history(self):
        """Ask the service for the history (and the opened player's detail); keep the old answer when it fails."""
        ext, _from = self.ext()
        with self.mlock:
            who = self.hist['who']
        try:
            raw = self.client().history(ext, who)
        except LC.LobbyDown:
            return self._history_note('The history did not load: the server did not answer.')
        except LC.LobbyRefused as err:
            if err.status == 404:       # a server from before the match history
                with self.mlock:
                    self.hist.update(raw=None, supported=False, error='')
                return None
            return self._history_note(err.text)
        if not isinstance(raw, dict) or not isinstance(raw.get('matches'), list):
            return self._history_note('The history did not load: the server sent something else.')
        with self.mlock:
            self.hist.update(raw=raw, supported=True, error='')
            if any('live_score' in m for m in raw['matches'] if isinstance(m, dict)):
                self.live_feed['supported'] = True      # the server has the feed now (updated while the app ran)
            if self.hist['seen'] is None:           # the first look only sets the mark: old matches are not news
                self.hist['seen'] = HV.latest_mine(raw)
            card = None
            if self.hist['carded'] is None:
                self.hist['carded'] = HV.latest_mine(raw)
            else:
                card = HV.result_card(raw)
                if card and card['match'] > self.hist['carded']:
                    self.hist['carded'] = card['match']
                else:
                    card = None
        if card:
            self._hud_call('result', card)
        return None

    def _live_wanted(self, playing):
        """Ask for live scores now (1.03 L3)? The Online card shows, its history has a match on the ice, the server
        has the feed, and no game of mine runs: not my lobby's game (`playing`) and no shadPS4 at all."""
        with self.mlock:
            raw = self.hist['raw']
            wanted = (self.shown_now and not playing and self.hist['supported'] and self.live_feed['supported']
                      and isinstance(raw, dict)
                      and any(isinstance(m, dict) and 'live' in m for m in raw.get('matches') or ()))
        return wanted and not self.running()

    def _live_job(self):
        """Ask for the live scores and put them on the history's live rows (`live_score`, as a 1.03 server's history
        carries them). A failed ask keeps the rows as they were; a server without the feed (404) is asked no more
        until its history carries a score."""
        try:
            got = self.client().live()
        except LC.LobbyDown:
            return None
        except LC.LobbyRefused as err:
            if err.status == 404:
                with self.mlock:
                    self.live_feed['supported'] = False
            return None
        rows = got.get('live') if isinstance(got, dict) else None
        if not isinstance(rows, list):
            return None
        every = got.get('every')
        scores = {r['match']: {k: v for k, v in r.items() if k != 'match'} for r in rows
                  if isinstance(r, dict) and isinstance(r.get('match'), int)}
        with self.mlock:
            if isinstance(every, (int, float)) and not isinstance(every, bool) and LIVE_PACE[0] <= every <= LIVE_PACE[1]:
                self.live_feed['every'] = float(every)
            self._store_remember(got.get('replay') if isinstance(got, dict) else None)
            raw = self.hist['raw']
            if not isinstance(raw, dict) or not isinstance(raw.get('matches'), list):
                return None
            matches = []
            for m in raw['matches']:
                if isinstance(m, dict) and 'live' in m:
                    m = {k: v for k, v in m.items() if k != 'live_score'}
                    if m.get('id') in scores:
                        m['live_score'] = scores[m['id']]
                matches.append(m)
            self.hist['raw'] = dict(raw, matches=matches)
        self._changed()
        return None

    # --- 1.03 A: the moving rink's frames -------------------------------------------------------------------------------
    def attach_frame_source(self, source):
        """A1: the positions source (livegame's sampler, see replayup.FrameSource). None: no frames, no uploads."""
        with self.mlock:
            self.frame_source = source
        if source is None:
            self._replay_stop()

    def _store_remember(self, store):
        """A4: the replay store's {url, pin} from a live answer (`replay`), checked. Anything else forgets it."""
        ok = (isinstance(store, dict) and isinstance(store.get('url'), str) and store['url'].startswith('https://')
              and isinstance(store.get('pin'), str) and RUP.PIN.match(store['pin']))
        self.replay_store = {'url': store['url'], 'pin': store['pin'].lower()} if ok else None

    def _store_now(self):
        """The replay store's {url, pin}. The live poll learns it, but that poll runs only while a game is on the ice, so
        a replay opened with no game live (1.03.0: "No replay for this match" for everyone but the owner) asks the live
        answer once for it here. None when the server does not say."""
        with self.mlock:
            store = self.replay_store
        if store is not None:
            return store
        try:
            got = self.client().live()
        except Exception:   # noqa: BLE001 - server down, refused, old server: no store this time
            return None
        with self.mlock:
            self._store_remember(got.get('replay') if isinstance(got, dict) else None)
            return self.replay_store

    def _replay_ticket(self, ticket):
        """A2: a live match's frames ticket (the state or link answer's `replay_ticket`) starts the uploader while
        sharing is on and a frame source exists. No ticket (the match is over), sharing off or no source stops it; the
        same ticket keeps the running upload. Runs on its own thread: nothing here depends on the tab showing."""
        sampler = None
        with self.mlock:
            up = self.uploader
            if up is not None and not up.alive() and _held_reason(up.reason):
                self.replay_held = _ticket_key(up.ticket)
            if ticket is None:
                self.replay_held = None
            # the store refused this match and seat for good (403, 413, its cert): held like "no source", so the own
            # sampler stops too, until an answer without a ticket (the match is over)
            held = ticket is not None and self.replay_held is not None and _ticket_key(ticket) == self.replay_held
            usable = ticket is not None and self.share_live and not held
            source = (self.frame_source or self._own_frames()) if usable else None
            if source is None:
                self.uploader, stop = None, up
                sampler, self.own_sampler, self.own_tap = self.own_sampler, None, None
            elif up is not None and up.alive() and up.source is source and up.renew(ticket):
                return                      # the same match and seat: a fresh exp, the same upload
            else:
                self.uploader, stop = None, up
                try:
                    self.uploader = RUP.Uploader(ticket, source).start()
                except RUP.ReplayError:
                    self.ctl.host.log('Multiplayer: a live match came with a frames ticket this app could not use.')
        if stop is not None:
            stop.stop('replaced' if ticket is not None else 'stopped')
        if sampler is not None:
            sampler.stop()

    def _own_frames(self):
        """A1 (under mlock): the positions of the game this app reads the live score of (the lobby game's reader, else
        the Play game's): a Sampler on that reader and its tap, made once per reader. None without a reader."""
        reader = self.live_reader or self.play_reader
        if reader is None or reader.stopped or not livegame.available():
            return None
        if self.own_sampler is not None and self.own_sampler.reader is reader and not self.own_sampler.stopped:
            return self.own_tap
        if self.own_sampler is not None:
            self.own_sampler.stop()
        try:
            self.own_sampler = livegame.Sampler(reader, log=self.ctl.host.log).start()
        except Exception as err:    # noqa: BLE001 (no positions is no rink, never a broken watch)
            jobs.log_block(err, 'Live positions')
            self.own_sampler = self.own_tap = None
            return None
        self.own_tap = self.own_sampler.tap()
        return self.own_tap

    def _replay_stop(self):
        self._replay_ticket(None)

    def live_frames(self, since=0, ids=()):
        """A4 (the page, at most once per LIVE_FRAMES_GAP seconds, only while a rink shows): the store's frames since
        `since` (ms) for the given match ids, re-checked. {ok: false} on any failure; {ok: false, early: true} inside the
        gap. Frames never go through the multiplayer slice."""
        now = self.now()
        with self.mlock:
            if now - self.live_frames_at < LIVE_FRAMES_GAP:
                return {'ok': False, 'early': True}
            self.live_frames_at = now
            phase = (self.game or {}).get('phase')
            playing = bool(self.code) and (self.show_hud or self.show_link) and phase in ('running', 'rematch')
            store = self.replay_store
        if store is None or not self._live_wanted(playing):
            return {'ok': False}
        if not isinstance(since, int) or isinstance(since, bool) or not 0 <= since <= 10 ** 15:
            return {'ok': False}
        ids = [i for i in (ids if isinstance(ids, (list, tuple)) else ())
               if RUP.valid_int(i, 1, 10 ** 12)][:LIVE_FRAMES_IDS]
        if not ids:
            return {'ok': False}
        try:
            return self._live_answer(RUP.fetch_live(store['url'], store['pin'], since, ids))
        except Exception as err:    # noqa: BLE001 - the store down, a refusal, a bad answer: the page draws without frames
            self.ctl.host.log('Multiplayer: live frames not read (%s).' % type(err).__name__)
            return {'ok': False}

    @staticmethod
    def _live_answer(got):
        if not isinstance(got, dict) or not RUP.valid_int(got.get('now'), 0, 10 ** 15):
            raise RUP.ReplayError('live answer')
        matches = got.get('matches')
        if not isinstance(matches, dict):
            raise RUP.ReplayError('live matches')
        out = {}
        for key, row in list(matches.items())[:LIVE_FRAMES_IDS]:
            if not isinstance(key, str) or not key.isdigit() or not isinstance(row, dict):
                continue
            meta = RUP.clean_meta(row) or {}
            out[str(int(key))] = dict(meta, puck=RUP.clean_puck(row.get('puck'), limit=600),
                                      skaters=RUP.clean_skaters(row.get('skaters'), limit=600))
        return {'ok': True, 'now': got['now'], 'matches': out}

    def _replay_folder(self):
        return self.replay_dir or paths.app_dir('replays')

    def replay_get(self, match=None):
        """A4: one online match's replay (the store's GET /replay/<match>), cached in the app's cache folder and
        re-checked. {ok: false} when it cannot be had."""
        if not RUP.valid_int(match, 1, 10 ** 12):
            return {'ok': False}
        folder = self.replay_cache or paths.app_dir(paths.CACHE, 'replays')
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, '%d.json.gz' % match)
        if os.path.isfile(path):
            try:
                with open(path, 'rb') as fh:
                    return {'ok': True, 'replay': RLOC.replay_bytes(fh.read())}
            except (OSError, RUP.ReplayError):
                try:
                    os.remove(path)
                except OSError:
                    pass
        store = self._store_now()
        if store is None:
            return {'ok': False}
        try:
            status, raw = RUP.pinned_call(store['url'], store['pin'], 'GET', '/replay/%d' % match,
                                          limit=RUP.MAX_REPLAY)
            if status != 200:
                return {'ok': False}
            doc = RLOC.replay_bytes(raw)
        except Exception:   # noqa: BLE001 - network, refusal, bad file: no replay this time
            return {'ok': False}
        tmp = path + '.part'
        try:
            with open(tmp, 'wb') as fh:
                fh.write(raw)
            os.replace(tmp, path)
        except OSError:
            pass
        return {'ok': True, 'replay': doc}

    def _local_gone(self, local):
        """U7: the Play watch let its offline recording go: the Live view's look at it goes too."""
        with self.mlock:
            if self.local_game is local:
                self.local_game = None
                self._local_view_drop()

    def finish_local(self):
        """The app is closing (its window): write the offline game being recorded now, as the end of the game would.
        Without this the half-played game was lost with the process (owner 2026-12-13: a game played, no replay)."""
        with self.mlock:
            local = self.local_game
        if local is not None:
            self._local_gone(local)
            local.close()

    def _local_view_drop(self):
        """(under mlock) The Live view's tap off the offline game's sampler."""
        view, self.local_view = self.local_view, None
        if view is not None:
            view['sampler'].untap(view['tap'])

    def club_colours(self):
        """U8 (the page, once when the Live view opens; owner: "show the dots per team colors and show club icons on the
        live rinks"): {ok, colours: {code: [primary, secondary, tertiary]}} from the open roster; {} without one (the
        rinks keep the Home and Away colours)."""
        rail = self.ctl.parts.get('rail') if isinstance(getattr(self.ctl, 'parts', None), dict) else None
        try:
            return {'ok': True, 'colours': rail.club_colours() if rail is not None else {}}
        except (AttributeError, KeyError, IndexError, TypeError, ValueError):
            return {'ok': True, 'colours': {}}

    def local_live(self, since=0):
        """U7 (the page, about once a second while the Live view shows; owner 2026-12-13: "show live offline game so i
        know it works"): this PC's offline game while it is played, from the offline recording's sampler. Nothing goes
        to a server. {ok, on: false} when no offline game is on; else {ok, on, now (ms), match}, the match as one of
        live_frames' (meta, puck and skater frames after `since`, re-checked)."""
        if not isinstance(since, int) or isinstance(since, bool) or not 0 <= since <= 10 ** 15:
            return {'ok': False}
        with self.mlock:
            game = self.local_game
            sampler = game.sampler if game is not None else None
            if sampler is None or sampler.stopped or not sampler.live():
                self._local_view_drop()
                return {'ok': True, 'on': False}
            view = self.local_view
            if view is None or view['sampler'] is not sampler:
                self._local_view_drop()
                view = self.local_view = {'sampler': sampler, 'tap': sampler.tap(), 'puck': [], 'skaters': []}
            got = view['tap'].frames()
            now = int(self.now() * 1000)
            for kind in ('puck', 'skaters'):
                view[kind] = [r for r in view[kind] + list(got.get(kind) or []) if r[0] > now - LOCAL_VIEW_MS]
            puck = [r for r in view['puck'] if r[0] > since]
            skaters = [r for r in view['skaters'] if r[0] > since]
            meta = RUP.clean_meta(sampler.meta()) or {}
        return {'ok': True, 'on': True, 'now': now,
                'match': dict(meta, puck=RUP.clean_puck(puck, limit=600), skaters=RUP.clean_skaters(skaters, limit=600))}

    def local_replays(self):
        """A3: the offline replays on this PC, newest first ([{id, size, teams, score, date}])."""
        try:
            return {'ok': True, 'replays': RLOC.list_replays(self._replay_folder())}
        except OSError:
            return {'ok': False, 'replays': []}

    def local_replay(self, replay_id=None):
        try:
            return {'ok': True, 'replay': RLOC.load_replay(self._replay_folder(), replay_id)}
        except (OSError, RUP.ReplayError):
            return {'ok': False}

    def local_replay_delete(self, replay_id=None):
        try:
            return {'ok': RLOC.delete_replay(self._replay_folder(), replay_id)}
        except (OSError, RUP.ReplayError):
            return {'ok': False}

    def set_hud(self, on):
        """The card and the chat over the game on or off (the game's window only; nothing is ever drawn on the desktop)."""
        with self.mlock:
            self.show_hud = bool(on)
            self._remember()
        self._changed()
        return {'ok': True}

    def set_link(self, on):
        """The connection readout (ping, loss) in the game's corner on or off."""
        with self.mlock:
            self.show_link = bool(on)
            self._remember()
        if not on:
            self._hud_call('link', None, force=True)
        self._changed()
        return {'ok': True}

    def set_live(self, on):
        """1.03 L5: my online matches' live score (score, period, clock, the teams) shared with the server, or not.
        Off closes a running reader at once."""
        with self.mlock:
            self.share_live = bool(on)
            self._remember()
        if not on:
            self._live_stop()
            self._replay_stop()
            with self.mlock:
                reader, self.play_reader = self.play_reader, None
            if reader is not None:
                reader.close()      # the Play watch sees it closed and makes no new one while sharing is off
        self._changed()
        return {'ok': True}

    def set_you_hidden(self, on):
        """1.03: column 1 (You and pre-flight) folded to a slim rail, or shown; remembered with the other choices."""
        with self.mlock:
            self.you_hidden = bool(on)
            self._remember()
        self._changed()
        return {'ok': True}

    def set_record(self, on):
        """1.03 A3: my offline games recorded on this PC, or not. Off ends a running recording (the Play watch writes
        what it has and closes its reader on its next pass)."""
        with self.mlock:
            self.record_local = bool(on)
            self._remember()
        self._changed()
        return {'ok': True}

    def _live_stop(self, reader=None):
        """Close the score reader (the given one only: a newer game's reader stays)."""
        with self.mlock:
            if reader is None or self.live_reader is reader:
                reader, self.live_reader, self.live_for = self.live_reader, None, None
        if reader is not None:
            reader.close()

    def _live_value(self, key):
        """1.03 L1: (reader, my match's live score) for this state ask; the score is None while there is nothing to
        send: sharing off, no reader (a game this app did not start, or not Windows), the lobby not matched (in the
        last answer) or not the one that started the game, the game in its menus. The read runs outside the lock (a first look starts the reader's scan in its own thread)."""
        with self.mlock:
            on = self.share_live and self.live_matched and self.live_for == key
            reader = self.live_reader if on else None
        if reader is None:
            return None, None
        try:
            live = reader.snapshot()
        except Exception as err:    # noqa: BLE001 (a reader bug must never stop the lobby's own asks)
            jobs.log_block(err, 'Live score reader')
            self._live_stop(reader)
            return None, None
        if reader.stopped:          # it gave up (a failed read, nothing found): no quick asks for it any more
            self._live_stop(reader)
        return reader, live

    def watch_open_link(self, proc, emu=None):
        """A game started from Play, not from a lobby (0.90.2, owner 2026-11-11): while it runs, the corner readout
        (ping, loss) of a match the game found itself, from the server's copy of the game's own link reports
        (POST /api/lobbies/link). Nothing shows outside a match: the server has no figures then. A lobby's own
        readout takes over while I am in one. 1.01 O2: the same figures feed the lag line, so it also runs with the
        readout off and where the corner cannot show (Linux, macOS), asking every LAG_POLL then. A watch still asleep
        after its game ended (up to LAG_POLL) gives way: the new game gets its own, and the old one stops unseen.
        1.03: the same asks carry the live score of the game's match (emu: the emulator, whose log names the eboot base)."""
        with self.mlock:
            old = self.open_link
            if old is not None and old.is_alive() and self.open_link_proc is not None \
                    and self.open_link_proc.poll() is None:
                return
            replacing = old is not None and old.is_alive()
            self.open_link = threading.Thread(target=self._open_link_loop, args=(proc, replacing, emu), daemon=True,
                                              name='mp-link')
            self.open_link_proc = proc
            thread = self.open_link
        self._new_game_link()
        thread.start()

    def _lobby_game(self):
        """True while a lobby's own start runs (its launch job watches the game it started). 1.03.4: in a lobby whose
        start failed, a game started from Play is the player's own: its link asks carry the live score and the replay
        (live 2026-12-14: no live rink for it). Called under mlock."""
        return bool(self.code) and self.job is not None and self.job.is_alive()

    def _new_game_link(self):
        """A game starts: the lag line waits for its own match's figures."""
        with self.mlock:
            self.peak_ping = 0

    def _note_link(self, link):
        """Keep the worst ping of this game's match (the server's copy of the game's own link reports)."""
        ping = link.get('ping') if isinstance(link, dict) else None
        if isinstance(link, dict) and float(link.get('age') or 0) > LINK_STALE:
            return                  # an earlier match's last figures (the server keeps them a while)
        if isinstance(ping, (int, float)) and not isinstance(ping, bool) and ping > 0:
            with self.mlock:
                self.peak_ping = max(self.peak_ping, int(ping))

    def _open_link_loop(self, proc, replacing=False, emu=None):
        shown = replacing           # an older watch may have left its game's figures in the corner: the first None hides
        st = {'reader': None, 'last': None, 'held': False, 'off': False}     # 1.03: this game's live score (_play_live)
        local = None                # 1.03 A3: this run's offline games, recorded here (gamerec.LocalGame)
        try:
            while proc.poll() is None:
                with self.mlock:
                    readout = self.show_link and self.hud_ok()
                self.sleep(LINK_POLL if readout or st['reader'] is not None else LAG_POLL)
                with self.mlock:
                    if self.open_link is not None and self.open_link is not threading.current_thread():
                        return      # a newer game's watch took over while this one slept: its corner, its figures
                    readout = self.show_link and self.hud_ok()
                    mine = not self._lobby_game()                # a lobby's poll shows (and notes) its own figures
                ext = self.ext()[0] if mine else None
                live = self._play_live_value(st) if ext else None
                link, sent, kept = None, False, None
                if ext:
                    try:
                        if live is None:
                            link = self.client().link(ext)
                            if st['reader'] is None:
                                self._replay_ticket(None)    # 1.03 A2: the match is over (its reader went): no upload
                        else:
                            got = self.client().link_live(ext, live)
                            link, sent, kept = got.get('link'), True, got.get('live_ok')
                            self._replay_ticket(got.get('replay_ticket'))    # 1.03 A2
                    except Exception:   # noqa: BLE001 - offline, an older server (404): no readout, try again
                        link = None
                if isinstance(link, dict) and float(link.get('age') or 0) > LINK_STALE:
                    link = None     # an earlier match's last figures (the server keeps them a while): back in the menus
                self._note_link(link)
                self._play_live(st, proc, emu, link is not None, sent, kept)
                local = self._play_local(local, proc, emu, online=link is not None)
                if readout and (link is not None or (shown and mine)):
                    self._hud_call('link', link)
                shown = readout and link is not None    # turned off mid-game: set_link already hid the corner
        finally:
            self._play_live_stop(st)
            if local is not None:
                self._local_gone(local)
                local.close()
        if shown:
            self._hud_call('link', None, force=True)

    def _play_live_value(self, st):
        """1.03: the live score of a Play game's match for this link ask, or None: no reader (no match on, not Windows),
        sharing off (set_live closed it), the reader gave up, or the game is in its menus."""
        reader = st['reader']
        with self.mlock:
            if reader is None or self.play_reader is not reader or not self.share_live or reader.stopped:
                return None
        try:
            return reader.snapshot()
        except Exception as err:    # noqa: BLE001 (a reader bug must never stop the link asks)
            jobs.log_block(err, 'Live score reader')
            st['held'] = True       # not again in this match
            self._play_live_stop(st)
            return None

    def _play_live(self, st, proc, emu, fresh, sent, kept):
        """1.03 (owner: "what about the games not run from lobby"): the score reader of a game started from Play lives
        per match. It is made when the server has fresh link figures of the game (a match is on: offline games have
        none) and goes PLAY_LIVE_GRACE after the last ones, so the next match in the same emulator run gets a fresh
        scan. One that gave up (nothing found, a failed read, a bug) is not made again until its match is over; an
        older server (no `live_ok` in its answer) gets no score for the rest of the game."""
        now = self.now()
        if sent and kept is None:
            self.ctl.host.log('Multiplayer: the server takes no live scores; no live score for this game.')
            st['off'] = True
            self._play_live_stop(st)
            return
        if fresh:
            st['last'] = now
        over = st['last'] is None or now - st['last'] > PLAY_LIVE_GRACE
        reader = st['reader']
        with self.mlock:
            dropped = reader is not None and (not self.share_live or self.play_reader is not reader)
        if reader is not None and reader.stopped:
            if reader.stopped != 'closed':
                st['held'] = True   # it gave up: each scan reads the guest heap, so not again in this match
            self._play_live_stop(st)
        elif reader is not None and (over or dropped):
            self._play_live_stop(st)
        if st['held'] and over:
            st['held'] = False
        if st['reader'] is None and fresh and not st['held'] and not st['off']:
            self._play_live_start(st, proc, emu)

    def _play_local(self, local, proc, emu, online):
        """1.03 A3 (owner: offline games "also offline, kept locally"): one pass of this run's offline recording.
        Made when recording is on and the live reader works here (Windows); the switch turned off closes it (what it
        recorded is written). Returns the LocalGame to keep, or None."""
        with self.mlock:
            on = self.record_local and emu is not None and self._current_watch()
        if not on or not livegame.available():
            if local is not None:
                self._local_gone(local)
                local.close()
            return None
        if local is None:
            local = gamerec.LocalGame(proc.pid, launch.log_path(emu), self._replay_folder(), log=self.ctl.host.log)
            with self.mlock:
                self.local_game = local
        try:
            local.poll(online=online)
        except Exception as err:    # noqa: BLE001 (a recording bug must never stop the Play watch)
            jobs.log_block(err, 'Offline replay')
            local.held = True
        return local

    def _current_watch(self):
        """This thread is the Play watch of the game now (a newer game's watch replaces an older one). Under mlock."""
        return self.open_link is None or self.open_link is threading.current_thread()

    def _play_live_start(self, st, proc, emu):
        with self.mlock:
            if not self.share_live or emu is None or not livegame.available() or not self._current_watch():
                return
        try:
            reader = livegame.Reader(proc.pid, launch.log_path(emu), log=self.ctl.host.log)
        except Exception as err:    # noqa: BLE001 (no reader is no live score, never a broken watch)
            jobs.log_block(err, 'Live score reader')
            st['held'] = True
            return
        reader.on_end = self._send_box
        with self.mlock:
            # checked again where the reader takes its place: the switch may have gone off, or a newer game's watch
            # replaced this one, while it was made (review of 05f98a6)
            keep = self.share_live and self._current_watch()
            old = self.play_reader if keep else None
            if keep:
                self.play_reader = reader
        if not keep:
            reader.close()
            return
        st['reader'] = reader
        if old is not None:
            old.close()             # an older game's watch that did not get to close its own

    def _send_box(self, box, problems):
        """Leagues (1.06): the score reader of an online match hands the box score it read at the game's end here
        (in the reader's own thread; None when it could not be read or did not add up, already logged). It goes to
        the server, filed under my latest match there; leagues export the player lines when both copies agree."""
        if box is None:
            return
        ext = self.ext()[0]
        if not ext:
            return
        try:
            got = self.client().box(ext, box)
            self.ctl.host.log(f'Multiplayer: box score sent (match {got.get("match")}).')
        except Exception as err:    # noqa: BLE001 (offline, an older server (404), no recent match: never a broken game)
            self.ctl.host.log(f'Multiplayer: box score not sent ({err}).')

    def _play_live_stop(self, st):
        reader, st['reader'] = st['reader'], None
        if reader is None:
            return
        with self.mlock:
            if self.play_reader is reader:
                self.play_reader = None
        reader.close()

    def _hud_call(self, what, *args, force=False):
        """Hand something to the HUD (started on first use); a machine that cannot draw it, or an off switch, drops it.
        The corner readout ('link') has its own switch; `force` hands it over anyway to a HUD that already runs."""
        with self.mlock:
            on = self.show_link if what == 'link' else self.show_hud
            if force and what == 'link':
                on = self.hud is not None
            if not (on and self.hud_ok()):
                return False
            if self.hud is None:
                self.hud = self.make_hud()
                self.hud.start()
            target = self.hud
        getattr(target, what)(*args)
        return True

    def _history_note(self, text):
        with self.mlock:
            self.hist['error'] = text
        return None

    def history_player(self, pid):
        """Open a player's pop-up (the server sends that player's detail with the next history)."""
        if not isinstance(pid, str) or not re.match(r'^[0-9a-f]{10}$', pid):
            return {'error': 'That is not a player.'}
        with self.mlock:
            self.hist['who'] = pid
        return self.history_refresh()

    def history_close(self):
        with self.mlock:
            self.hist['who'] = None
            if self.hist['raw']:
                self.hist['raw'] = dict(self.hist['raw'], detail=None)
        self._changed()
        return {'ok': True}

    def review_open(self, match_id=None):
        """Open how I did in my latest (or the given) confirmed match; asking is quick, so the answer comes back at once."""
        ext, _from = self.ext()
        if not ext:
            return {'error': 'Set your ShadNet id first.'}
        if match_id is not None and (not isinstance(match_id, int) or isinstance(match_id, bool)):
            return {'error': 'That is not a match.'}
        try:
            got = self.client().review(ext, match_id)
        except LC.LobbyDown:
            return self._history_note('The review did not load: the server did not answer.') or {'error': 'The server did not answer.'}
        except LC.LobbyRefused as err:
            text = 'This server cannot review matches yet.' if err.status == 404 else err.text
            return self._history_note(text) or {'error': text}
        review = got.get('review') if isinstance(got, dict) else None
        if not isinstance(review, dict):
            self._history_note('No confirmed match to review yet.')
            self._changed()
            return {'error': 'No confirmed match to review yet.'}
        with self.mlock:
            self.hist.update(review=review, error='')
            self.hist['seen'] = max(self.hist['seen'] or 0, review.get('match') or 0)
        self._changed()
        return {'ok': True}

    def home(self):
        return paths.app_home()

    def review_close(self):
        with self.mlock:
            self.hist['review'] = None
        self._changed()
        return {'ok': True}

    def set_hidden(self, hidden):
        """Show me on (False) or hide me from (True) the public web board; the games still rate."""
        ext, _from = self.ext()
        if not ext:
            return {'error': 'Set your ShadNet id first.'}
        if not isinstance(hidden, bool):
            return {'error': 'Pick show or hide.'}
        try:
            self.client().privacy(ext, hidden)
        except LC.LobbyDown:
            return {'error': 'The server did not answer. Try again.'}
        except LC.LobbyRefused as err:
            return {'error': 'This server cannot hide you yet.' if err.status == 404 else err.text}
        self._history()
        self._changed()
        return {'ok': True}

    def result_open(self, match_id):
        with self.mlock:
            self.hist.update(entering=match_id if isinstance(match_id, int) else None, form_error='')
        self._changed()
        return {'ok': True}

    def result_close(self):
        with self.mlock:
            self.hist.update(entering=None, form_error='')
        self._changed()
        return {'ok': True}

    def send_result(self, match_id, team, score_for, score_against):
        """I say how my match ended; the match is confirmed once the other player says the mirror of it."""
        ext, _from = self.ext()
        team, sf, sa = H.team_code(team), H.score(score_for), H.score(score_against)
        if not ext:
            problem = 'Set your ShadNet id first: the result is filed under it.'
        elif not isinstance(match_id, int) or isinstance(match_id, bool):
            problem = 'That is not a match.'
        elif team is None:
            problem = 'Pick the team you played with.'
        elif sf is None or sa is None:
            problem = 'The scores are numbers from 0 to 99.'
        elif sf == sa:
            problem = 'A game has a winner: the scores must differ (overtime and shootout count).'
        else:
            problem = ''
        if not problem:
            try:
                self.client().result(ext, match_id, team, sf, sa)
            except LC.LobbyDown:
                problem = 'The server did not answer. Try again.'
            except LC.LobbyRefused as err:
                problem = err.text
        with self.mlock:
            self.hist['form_error'] = problem
            if not problem:
                self.hist['entering'] = None
        if problem:
            self._changed()
            return {'error': problem}
        self._history()
        self._changed()
        return {'ok': True}

    def leave(self):
        with self.mlock:
            code, token = self.code, self.token
        if not code:
            return {'ok': True}
        try:
            self.client().leave(code, token)
        except LC.LobbyDown:
            pass            # gone from the service's side soon enough (the lobby expires), gone from ours now
        except LC.LobbyRefused:
            pass            # already gone
        self._left('')
        return {'ok': True}

    def _left(self, note):
        with self.mlock:
            self.code = self.token = self.lobby = None
            self.live_matched = False
            self.sent_roster = self.roster_note = None
            self.launched_for = None
            if self.game and self.game.get('phase') in ('failed', 'ended', 'rematch'):
                self.game = None
            self.error = note
        self._changed()
        self._spawn(self._list_job, 'mp-list')

    def _lobby_error(self, err):
        if isinstance(err, LC.LobbyDown):
            self._server_down(True, err)
            return {'error': self.error}
        return self._fail(err.text if isinstance(err, LC.LobbyRefused) else str(err))

    # --- polling -------------------------------------------------------------------------------------------------
    def _ensure_poller(self):
        if not self.threads:
            return
        with self.mlock:
            if self.poller is not None and self.poller.is_alive():
                return
            self.poller = threading.Thread(target=self._poll_loop, daemon=True, name='mp-poll')
            self.poller.start()

    def _poll_loop(self):
        last = last_history = last_live = 0.0
        while True:
            with self.mlock:
                in_lobby, shown, history_on = bool(self.code), self.shown_now, self.hist['supported']
                phase = (self.game or {}).get('phase')
                playing = in_lobby and (self.show_hud or self.show_link) and phase in ('running', 'rematch')
                sharing = in_lobby and self.live_reader is not None and phase in ('running', 'rematch')
                quick = playing or sharing or phase == 'ready'     # _ready waits on my stage; the score rides along
            if not in_lobby and not shown:
                return
            if (shown or playing) and history_on and self.now() - last_history >= (HISTORY_POLL if shown else GAME_POLL):
                last_history = self.now()
                self._history_job()
            if shown and self.now() - last_live >= self.live_feed['every'] and self._live_wanted(playing):
                last_live = self.now()
                self._live_job()
            every = (CHAT_POLL if quick else POLL) if in_lobby else LIST_POLL
            if self.now() - last >= every:
                last = self.now()
                try:
                    self.poll_once()
                except Exception as err:    # noqa: BLE001 (the poller must not die; the block is for a bug report)
                    jobs.log_block(err, 'Multiplayer poll')
            self.sleep(IDLE_POLL)

    def poll_once(self):
        """One look at the service: my lobby's state, or the public list."""
        with self.mlock:
            code, token = self.code, self.token
        if not code:
            self._lobbies()
            self._changed()
            return
        reader, live = self._live_value((code, token))
        try:
            lobby = (self.client().state(code, token) if live is None else
                     self.client().state(code, token, live=live))
        except LC.LobbyDown as err:
            with self.mlock:
                self.down += 1
                if self.down >= 2:          # 1.01 O3: certificate and DNS named here too, as in the list's _server_down
                    self.error = (CERT_TEXT if getattr(err, 'certificate', False) else
                                  DNS_TEXT if getattr(err, 'name', False) else
                                  'The lobby service did not answer. Still trying.')
            self._changed()
            return
        except LC.LobbyRefused as err:
            if err.status in (403, 404):
                self._left('The lobby closed (nobody joined it for 30 minutes, or it was idle too long). Make a new one.')
            else:
                self._set_error(err.text)
            return
        with self.mlock:
            self.down = 0
            if _down_text(self.error):
                self.error = ''
        self._apply(lobby)
        if live is not None and 'live_ok' not in lobby:     # a server older than 1.03 takes no live score
            self.ctl.host.log('Multiplayer: the server takes no live scores; the reader stops for this game.')
            self._live_stop(reader)
        self._roster_watch()

    def _apply(self, lobby):
        """Take the server's view; both ready starts the game once."""
        start = False
        with self.mlock:
            if not self.code:
                return
            self.lobby = lobby
            self.me = int(lobby.get('you', self.me))
            self._replay_ticket(lobby.get('replay_ticket'))    # 1.03 A2: no ticket in this answer: no upload
            key = (self.code, self.token)
            news = self._chat_news(key, lobby)
            # the server's live link figures (0.83.0 servers, while launching or matched); an older one sends none
            playing = (self.game or {}).get('phase') in ('running', 'rematch')
            link = lobby['link'] if 'link' in lobby and playing else None if self.link_shown and not playing else False
            self.link_shown = link not in (None, False)
            players = lobby.get('players') or []
            mine = players[self.me] if 0 <= self.me < len(players) and isinstance(players[self.me], dict) else {}
            self.live_matched = (mine.get('stage') == 'matched' or
                                 (lobby.get('state') == 'matched' and not self._benched(lobby)))
            if self.live_matched:
                self.played_in = key
            if lobby.get('state') in LAUNCHING and not self._benched(lobby):
                if self.launched_for != key:
                    # 0.96.0: a game that is on already (the host's Next round) plays this launch: marked, not started
                    # again, so closing NHL 19 later does not start it once more
                    self.launched_for = key
                    start = not (self.job and self.job.is_alive())
                    self.peak_ping = 0      # 1.01 O2: a Next round in the open game is a new match for the lag line
            else:
                self.launched_for = None
                if self.game and self.game.get('phase') in ('failed', 'ended', 'rematch'):
                    self.game = None
        self._changed()
        for line in news:
            self._hud_call('chat', line['name'], line['text'])
        if link is not False:
            self._note_link(link)
            self._hud_call('link', link)
        if start:
            self._start_job()

    def _chat_news(self, key, lobby):
        """The partner's lines I have not shown yet (the first look at a lobby only sets the mark: old lines are not news)."""
        lines = [c for c in lobby.get('chat') or [] if isinstance(c, dict) and isinstance(c.get('n'), int)]
        top = max((c['n'] for c in lines), default=0)
        mark = self.chat_mark.get(key)
        self.chat_mark[key] = max(top, mark or 0)
        if mark is None:
            return []
        return [c for c in lines if c['n'] > mark and c.get('who') != self.me]

    def say(self, text):
        """A chat line to my partner (their app shows it in the tab and over the game)."""
        text = ' '.join(str(text or '').split())[:CHAT_MAX]
        with self.mlock:
            code, token = self.code, self.token
        if not code or not text:
            return {'ok': False}
        try:
            lobby = self.client().say(code, token, text)
        except LC.LobbyRefused as err:
            if err.status == 429:
                return {'ok': False, 'note': 'slow down'}
            return self._lobby_error(err)
        except LC.LobbyError as err:
            return self._lobby_error(err)
        self._apply(lobby)
        self._hud_call('chat', 'You', text)
        return {'ok': True}

    def _hotkey(self, index):
        """A quick-phrase hotkey pressed in the game (on the HUD thread: the send goes to its own)."""
        if 0 <= index < len(PHRASES) and self.show_hud:    # the HUD may run for the corner readout alone
            self._spawn(lambda: self.say(PHRASES[index]), 'mp-say')

    def launch_now(self):
        """Start the game again (it closed, or the first start failed), for a lobby that is launching."""
        with self.mlock:
            state = (self.lobby or {}).get('state')
            if state not in LAUNCHING:
                return self._fail('Both players have to be ready first.')
            if self._benched(self.lobby or {}):
                return self._fail('You wait for the next match: the host starts the next countdown.')
            if self.job and self.job.is_alive():
                return self._fail('The game is starting already.')
            self.launched_for = (self.code, self.token)
        self._start_job()
        return {'ok': True}

    # --- the game start ------------------------------------------------------------------------------------------
    def _start_job(self):
        if not self.threads:
            return
        self._new_game_link()
        with self.mlock:
            self.game = {'phase': 'hook', 'note': '', 'manual': False}
            self.job = self._spawn(self._launch_job, 'mp-launch')
        self._changed()

    def _phase(self, phase, note='', **extra):
        with self.mlock:
            was = self.game or {}
            self.game = {'phase': phase, 'note': note, 'manual': was.get('manual', False),
                         'ready_manual': was.get('ready_manual', False), 'warn': was.get('warn', ''), **extra}
        self._changed()

    def _launch_job(self):
        """Hook on, game on, title pressed, then watch the game; the hook is always taken off once it closed."""
        try:
            self._launch()
        except EXPECTED as err:
            self.ctl.host.log(f'Multiplayer: the match did not start ({err}).')     # 1.03.4: not on the card alone
            self._phase('failed', str(err))
        except Exception as err:    # noqa: BLE001
            self._phase('failed', jobs.log_unexpected(err, 'Multiplayer launch'))

    def _launch(self):
        plan = self._match_plan()
        if plan is not None:
            return self._launch_match(plan)
        c = self.ctl
        emu, game_dir = c.setup.known_emulator(), c.game_dir
        patch_ctl._refresh_before_start(c.setup)    # the server field and the network keys, no Patch needed
        checks = self.look()
        bad = next((k for k in checks if k['key'] == 'patch' and k['tone'] != 'good'), None)
        if bad:
            raise gamesetup.SetupError(f'Patch the game first ({bad["text"]}): open the Patch tab and press Patch.')
        user = gamesetup.emu_user_dir(emu)
        self._signin_ready(user)
        rules = self._launch_rules()
        if self.running():
            if self._same_game():   # Next round: the game this lobby started, in its mode, plays on
                note = self._rematch_note()
                if rules:
                    note += ' It keeps the rules it started with: close the game and Ready again to play the lobby\'s.'
                self._phase('rematch', note)
                self._hud_call('ping')
                try:
                    self._watch(emu, hooked=False)
                finally:
                    self.hooked = None
                return
            self._restart_for_hook()
        self._phase('hook')
        with patch_ctl.game_writes(c, 'Starting NHL 19 for the lobby...'):   # not beside a Patch (SetupError)
            overlay.set_menus(game_dir, self._hook_opts(rules, user))
            before = (gamesetup.shadnet_log(user) or {}).get('when')
            try:
                self._phase('starting')
                self._starter_aside(emu)
                self.game_proc = None
                self.game_proc = launch.start(emu, game_dir)
            except BaseException:
                self._unhook(game_dir)
                raise
        try:
            self.hooked = self._hook_key()
            self._titles(emu, lambda: self._signed_in(user, before))
            self._ready(emu)
            self._watch(emu, hooked=True)
        finally:
            self.hooked = None
            self._unhook(game_dir)

    def _hook_key(self):
        with self.mlock:
            lobby = self.lobby or {}
            return self.code, lobby.get('kind') or 'quick', lobby.get('mode')

    def _same_game(self):
        """The running NHL 19 is the one this app started hooked for this lobby in its mode (a Next round). Any other
        (started by hand, or for another lobby or mode) never had this lobby's hook: it is restarted with it."""
        return self.hooked is not None and self.hooked == self._hook_key()

    def _starter_aside(self, emu):
        """1.05.0 G4: a starter Profile0 crashes NHL 19 at the start; it is set aside first (patch_ctl.starter_aside)."""
        words = patch_ctl.starter_aside(self.ctl, emu)
        if words:
            self.ctl.say(words, 'caution')

    def _restart_for_hook(self, note=None):
        self._phase('restarting', note or 'Restarting NHL 19 so it goes to %s by itself...' % self._game_name())
        self.app_stopped = self.now()   # Setup's Play watch sees this stop as its game's end (after_game skips it)
        try:
            got = self.stop_emulator()
            if got == 'unsupported':
                raise gamesetup.SetupError(RESTART_UNSUPPORTED)
            if got == 'failed' or self.running():
                raise gamesetup.SetupError(RESTART_FAILED)
        except Exception:
            # no stop (1.01 cross-row review): the game still running ends on its own later, and that end counts
            self.app_stopped = -APP_STOP_WINDOW
            raise
        # 1.01 review: the stopped game's log is kept now, before the next start empties it (a stop the app made: its
        # exit is not a crash; only crash lines in the log would be). Never stops the restart (1.01 review).
        try:
            emu = self.ctl.setup.known_emulator()
        except Exception as err:    # noqa: BLE001
            jobs.log_block(err, 'Keeping the stopped game log')
        else:
            self.after_game(emu, 'restart')

    def _rematch_note(self):
        if self._chel():
            return ('NHL 19 is already running. Open World of Chel, pick %s and press Play: the server seats your lobby '
                    'together.' % self._game_name())
        return 'NHL 19 is already running. Press PLAY in Online %s to meet your friend.' % GAME_NAMES[self._mode()]

    def _hook_opts(self, rules, user=None):
        opts = {'until': int(self.now()) + HOOK_SECONDS}
        if self._chel():   # the World of Chel tile, whatever the player's switch (menus.CHEL_LAUNCH); 0.96.0: and the
            with self.mlock:   # walk to the lobby's mode (drop-in modes; any other mode: the tile only)
                mode = (self.lobby or {}).get('mode')
            if mode not in CHEL_WALK:
                return {**opts, 'mode': 'chel'}
            # 0.97.0 (owner 2026-11-15: a laptop runs NULL GPU, nobody sees its screen): the dressing room picks a
            # position, readies and searches by itself
            auto = bool(user) and emusettings.null_gpu(user)
            return {**opts, 'mode': 'chel', 'chel': mode, **({'auto_ready': True} if auto else {})}
        if self._mode() != RU.VERSUS:
            opts['mode'] = self._mode()
        if rules:
            opts['rules'] = rules
        return opts

    def _launch_match(self, plan):
        """A 0.80 lobby match: the game restarts when it runs with anything but this match's setup, plays on the
        match setup (the lobby build, the match patch with -p, the match -mods view and config), and the player's own
        setup comes back once it closed. The player's own patch, data and settings are never changed."""
        c = self.ctl
        emu, game_dir = c.setup.known_emulator(), c.game_dir
        if not emu or not game_dir:
            raise gamesetup.SetupError('Find NHL 19 in Setup first.')
        user = gamesetup.emu_user_dir(emu)
        self._signin_ready(user)
        rules = self._launch_rules()
        if self.running():
            # started for this very match setup by this lobby in its mode: keep it (a Next round). 0.96.0: a game left
            # open from another lobby or mode never had this lobby's hook (the same setup is not enough): it restarts
            if matchsetup.tag() == plan['id'] and self._same_game():
                self._phase('rematch', self._rematch_note())
                self._hud_call('ping')
                try:
                    self._watch(emu, hooked=False)
                finally:
                    self.hooked = None
                    self._restore()
                return
            self._restart_for_hook('Restarting NHL 19 for the match...')
        setup_note = 'Setting up the match (your own setup comes back after)...'
        self._phase('setup', setup_note)
        why = self._lobby_build()   # NHL 19 is closed now: the chosen build (Ready skipped it under a running game)
        exe = self._lobby_exe()
        warn = self._fallback_note(why, exe, emu)
        if warn:
            c.host.log(f'Multiplayer: {warn}')
            self._phase('setup', setup_note, warn=warn)
        try:
            with patch_ctl.game_writes(c, 'Setting up the match...'):   # not beside a Patch (SetupError)
                got = matchsetup.apply(game_dir, user, plan['recipe'], self._own_text(), running=self.running,
                                       log=c.host.log, tag=plan['id'])
                self._phase('hook')
                overlay.set_menus(game_dir, self._hook_opts(rules, user))     # on the match view: the player's files stay
                before = (gamesetup.shadnet_log(user) or {}).get('when')
                self._phase('starting')
                self._starter_aside(emu)
                self.game_proc = None
                self.game_proc = launch.start(emu, game_dir, patch_file=got['patch'], exe=exe)
            self.hooked = self._hook_key()
            # the key map, sign-in log and config are the player's own data folder's (the copy runs on it)
            self._titles(emu, lambda: self._signed_in(user, before))
            self._ready(emu)
            self._watch(emu, hooked=True)
        finally:
            self.hooked = None
            self._unhook(game_dir)
            self._restore()

    def _launch_rules(self):
        """The rules to bake: the lab override, else the lobby's when they differ from the game's own file (rules.stock:
        a lobby at its 3-minute default still bakes), else None."""
        with self.mlock:
            lobby = (self.lobby or {}).get('rules')
        if self._chel():
            return None             # World of Chel takes its settings in the game
        if self.rules:
            return self.rules
        if not isinstance(lobby, dict):
            return None
        mode = self._mode()
        try:
            picked = RU.validate(lobby, mode=mode)
        except RU.RulesError:
            return None             # a server speaking other rules than this app knows: the game's own
        return picked if picked != RU.stock(mode) else None

    @staticmethod
    def _signin_ready(user):
        """Before a start: the user NHL 19 plays as has a ShadNet sign-in in users.json (else the game stops at SIGN IN
        REQUIRED while the friend waits, live 2026-11-07)."""
        one = gamesetup.shadnet_player(user) or {}
        if not (one.get('shadnet') and one.get('npid') and one.get('password')):
            raise gamesetup.SetupError(SIGNIN_MISSING)

    @staticmethod
    def _signed_in(user, before):
        """After the boot wait: shadPS4's log of this start (newer than `before`) says ShadNet signed in, or SetupError
        with the reason. A log that says nothing yet passes (an early look proves nothing)."""
        log = gamesetup.shadnet_log(user)
        if not log or (before is not None and log.get('when', 0) <= before):
            return
        off = log.get('shadnet_on') is False or log.get('network_on') is False or log.get('disabled_globally')
        if off or log.get('state') in ('signed_out', 'rejected'):
            why = gamesetup.shadnet_why(log) or SIGNIN_MISSING
            raise gamesetup.SetupError(f'NHL 19 did not sign in to ShadNet, so it stops at SIGN IN REQUIRED. {why} '
                                       'Close NHL 19 first.')

    def _presses(self):
        """The app presses the title and READY keys: the player's switch, on a system where it can (1.01 L7: off
        Windows the switch is off and the card says what to press from the start, without the 80 s of waits)."""
        return self.press_title and keypress.works()

    def _titles(self, emu, signed_in=None):
        """The two title presses (the first only focuses the window); without them the card says what to press.
        `signed_in` runs after the boot wait and raises when the game did not sign in to ShadNet."""
        if not self._presses():
            self._phase('title', manual=True)
            return
        key = keypress.cross_key(emu)
        self._phase('title')
        self.sleep(BOOT_WAIT)
        if signed_in:
            signed_in()
        sent = self.press(key)
        self.sleep(TITLE_GAP)
        sent = self.press(key) and sent
        if not sent:
            self._phase('title', manual=True)

    def _my_stage(self):
        """My stage in the server's view of the lobby (lobby, setup, searching, matched), or None."""
        with self.mlock:
            players = (self.lobby or {}).get('players') or []
            return players[self.me].get('stage') if self.me < len(players) else None

    def _ready(self, emu):
        """READY on purpose: ✕ once the server says this game is in Versus Game Setup (stage 'setup', from
        createOrJoinGame), or READY_BLIND s after the title presses from a server that does not say it; again every
        READY_GAP s while no search starts (READY_SETTLE s after 'setup' when it comes after a press), READY_TRIES
        presses at most. Without presses, or when none starts a search,
        the card says to press READY."""
        with self.mlock:
            manual = (self.game or {}).get('manual', False)
        if manual or not self._presses() or self._chel():
            # a CHEL lobby: no Game Setup stage ever comes, and a blind ✕ would land on World of Chel's screens
            self._phase('ready', ready_manual=True)
            return
        self._phase('ready')
        key = keypress.cross_key(emu)
        start, seen, last, tries = self.now(), None, None, 0
        while self.running():
            now, stage = self.now(), self._my_stage()
            if stage in ('searching', 'matched'):       # the second title press may have been READY already
                return
            if now - start >= READY_WAIT or (tries >= READY_TRIES and now - last >= READY_GAP):
                break
            if stage == 'setup' and seen is None:
                seen = now
            if seen is not None and (last is None or last < seen):  # Game Setup came after the last press (a blind
                due = now - seen >= READY_SETTLE                    # one can land on the title screen): READY now
            elif last is None:
                due = now - start >= READY_BLIND
            else:
                due = now - last >= READY_GAP
            if due and tries < READY_TRIES:
                if not self.press(key):
                    break
                last, tries = self.now(), tries + 1
            self.sleep(WATCH_POLL)
        self._phase('ready', ready_manual=True)

    def _watch(self, emu, hooked):
        """Until the game closes. The card moves on by itself with the lobby's stages."""
        if hooked:
            with self.mlock:
                manual = (self.game or {}).get('manual', False)
            self._phase('running', manual=manual)
            self._hud_call('ping')
        proc, own = self.game_proc, True
        reader = self._live_start(emu, proc) if hooked else None
        try:
            while self.running():
                # each look also reaps it (Linux/macOS list an unreaped process as running)
                if proc is not None and _ended(proc) and own and self.running():
                    own = False     # it ended while NHL 19 runs on: a launcher (an AppImage unpacking itself), not the game
                self.sleep(WATCH_POLL)
        finally:
            if reader is not None:
                self._live_stop(reader)
        self._phase('ended', 'NHL 19 closed.')
        self._spawn(self._history_job, 'mp-history')    # a result may have arrived while the game ran
        code = _exit_code(proc) if own else None
        if self.game_proc is proc:
            self.game_proc = None
        crashed = self.after_game(emu, 'lobby', exit_code=code)
        self._close_after_game(crashed=bool(crashed))

    def _live_start(self, emu, proc):
        """1.03 L1: a score reader for the lobby game this app just started (Windows, sharing on); it reads nothing
        until the lobby says matched (_live_value). None when there is none."""
        with self.mlock:
            if not self.share_live or proc is None or not livegame.available():
                return None
            key = (self.code, self.token)
        try:
            reader = livegame.Reader(proc.pid, launch.log_path(emu), log=self.ctl.host.log)
        except Exception as err:    # noqa: BLE001 (no reader is no live score, never a failed start)
            jobs.log_block(err, 'Live score reader')
            return None
        reader.on_end = self._send_box
        with self.mlock:
            old, self.live_reader, self.live_for = self.live_reader, reader, key
        if old is not None:
            old.close()
        return reader

    def _close_after_game(self, crashed=False):
        """NHL 19 closed after this lobby's match was on (0.97.0, owner): the lobby has no use any more, so the app
        leaves it and says to create a new one. A start that failed or a game closed before the match keeps it (Start
        the game again). The reports (after_game) read the history, not the lobby, so they still find the match.
        1.02 B2 (a tester: "the winner gets booted back to the overtime app and isnt able to return into the lobby",
        a Ones game that closed by itself after the result): a game that crashed keeps the lobby too, so its player
        can start the game again and rejoin while the others play on."""
        with self.mlock:
            code, token = self.code, self.token
            if not code or self.played_in != (code, token):
                return
            if not crashed:
                self.closed = CLOSED_AFTER_GAME
        if crashed:
            self._phase('ended', CRASHED_AFTER_GAME)
            return
        try:
            self.client().leave(code, token)
        except LC.LobbyError:
            pass            # gone already, or the service is down (the lobby expires there)
        self._left('')

    def dismiss_closed(self):
        with self.mlock:
            self.closed = ''
        self._changed()
        return {'ok': True}

    def _unhook(self, game_dir):
        """The hook comes off once the game is closed (set_menus refuses while it runs). A job that writes the overlay
        (a Patch pressed once the game closed) is waited for; after UNHOOK_WAIT the next look takes it off."""
        for _ in range(3):
            try:
                with patch_ctl.game_writes(self.ctl, 'Taking the online start off...', wait=UNHOOK_WAIT,
                                           sleep=self.sleep):
                    overlay.set_menus(game_dir, None, running=self.running)
                return
            except gamesetup.SetupError as err:
                self.ctl.host.log(f'Multiplayer: the online start is taken off later ({err}).')
                return
            except overlay.PatchError as err:
                if self.running():
                    self.sleep(WATCH_POLL)
                    continue
                self.ctl.host.log(f'Multiplayer: the online start could not be taken off ({err}).')
                return

    def _clear_stale_hook(self):
        """An earlier run left the hook on (a crash, the app closed during a game): take it off while the game is off.
        It expires by itself anyway."""
        c = self.ctl
        if self.running() or not (c.game_dir and c.game.ok):
            return
        seen = matchsetup.identity()                # first: a start after this look makes another one
        with self.mlock:
            launching = bool(self.job and self.job.is_alive())
        if seen is not None and not launching:      # a match setup left by a crash: the player's own setup back
            self._restore(note_on_fail=False, only=seen)
        try:
            layer = ((overlay.status(c.game_dir) or {}).get('layers') or {}).get('menus') or {}
            if layer.get('autoplay_until'):
                with patch_ctl.game_writes(c, 'Taking the online start off...'):   # a job runs: the next look
                    overlay.set_menus(c.game_dir, None, running=self.running)
        except gamesetup.SetupError:
            pass
        except (overlay.PatchError, OSError, ValueError) as err:
            c.host.log(f'Multiplayer: a leftover online start could not be taken off ({err}).')

    # --- helpers -------------------------------------------------------------------------------------------------
    def _spawn(self, work, name):
        if not self.threads:
            return None
        t = threading.Thread(target=self._guard, args=(work,), daemon=True, name=name)
        t.start()
        return t

    def _guard(self, work):
        try:
            work()
        except Exception as err:    # noqa: BLE001
            jobs.log_block(err, 'Multiplayer')

    # --- crash and early-end reports (crashreport.py, docs/notes/reports.md) ------------------------------------
    def reports_on(self):
        """Automatic reports go: the player said yes, or never answered and the notice that they are on was shown
        (1.01, owner 2026-12-03: on unless the player turns them off; a player who said no before keeps no)."""
        with self.mlock:
            return self.reports if self.reports_asked else self.reports_seen

    def set_reports(self, on):
        """Automatic reports on (True) or off (False). Either answer ends the one-time question (the notice)."""
        if not isinstance(on, bool):
            return {'error': 'Pick yes or no.'}
        with self.mlock:
            self.reports, self.reports_asked = on, True
            self.saves_told = self.saves_told or on     # the switch's text names the save files a report carries
            self._remember()
        self._changed()
        self._logs_changed()
        return {'ok': True}

    def notice_seen(self):
        """The page drew the notice that reports are on (once, on any tab): from now on they go for a player who never
        answered, until they turn them off. 1.03: the notice names the save files a report carries; a player with
        reports on sees it once more (saves_told)."""
        with self.mlock:
            if self.reports_seen and self.saves_told:
                return {'ok': True}
            self.reports_seen = self.saves_told = True
            self._remember()
        self._changed()
        self._logs_changed()
        return {'ok': True}

    def send_report(self):
        """The manual button: a report now, of this PC and the last game's log. Sent also with the automatic reports
        off (the player asked for it; the page asks first every time)."""
        with self.mlock:
            if self.report['busy']:
                return {'error': 'A report is being sent already.'}
            self.report = {'busy': True, 'note': '', 'error': ''}
        self._changed()
        self._run_report(self._manual_job)
        return {'ok': True}

    def after_game(self, emu, source='lobby', exit_code=None):
        """Every game's end (1.01, plan C1-C2): from the lobby's watch (source 'lobby') and from Setup's Play watch
        ('play'), each with shadPS4's exit code when the app started it (1.02 C6: the lobby keeps launch.start's
        process; None when it is unknown or a launcher ended first, and then the log's end decides). The log is read and kept here (gamelogs), before the next start empties it,
        and a crash is told on the Help bar. With reports on (reports_on): a crash report, else after a lobby game an
        early-end report, and the Linux / macOS first-run report; the sending runs in the background. One game's end
        seen by both watchers is handled once. Never raises. Returns whether the game crashed (1.02 B2), None when
        this end was not looked at (handled already, or the app stopped it)."""
        if not emu:
            return None
        if source == 'play' and 0 <= self.now() - self.app_stopped < APP_STOP_WINDOW:
            return None     # the app stopped that game for a lobby (kept then as 'restart'); the log now is the next game's
        try:
            text = self._game_log(emu)
            entry, new = gamelogs.keep(launch.log_path(emu), text, CR.own_secrets(emu), source, exit_code)
        except Exception as err:    # noqa: BLE001 (a kept log must never break the end of a game)
            jobs.log_block(err, 'Keeping the game log')
            return None
        if not new:
            return None
        on = self.reports_on()
        crashed = CR.crashed(text, exit_code)
        if crashed:
            self._say_crash(entry, 'sending' if on else 'off')
        self._logs_changed()
        if not on:
            return crashed
        game_dir, ext = self.ctl.game_dir, self.ext()[0]
        output = output_files()     # now: the reports run in the background, and the next start empties the file
        self._run_report(lambda: (self.first_run(emu, game_dir, text, output),
                                  self._auto_job(emu, game_dir, text, ext, source, exit_code, entry, output)))
        return crashed

    def _say_crash(self, entry, state, rid='', err=''):
        """The Help bar after a crash: what it was in words, and what became of its report."""
        kind = (entry or {}).get('kind') or ''
        head = f'NHL 19 crashed ({kind}).' if kind not in ('', 'crash') else 'NHL 19 crashed.'
        why = str(err or '').strip().rstrip('. ')
        text = {'sending': f'{head} Sending its log to the Overtime server...',
                'sent': f'{head} Report sent: {rid}. Post the id in our Discord if you want an answer.',
                'failed': f'{head} The report did not go{": " + why if why else ""}. Press Logs to send it.',
                'off': f'{head} Press Logs to send its log to Overtime.'}[state]
        say = getattr(self.ctl, 'say', None)
        if say is not None:
            say(text, 'good' if state == 'sent' else 'bad')

    def _logs_changed(self):
        if 'logs' in (getattr(self.ctl, 'parts', None) or {}):
            self.ctl.changed('logs')

    def first_run(self, emu, game_dir, text=None, output=UNREAD):
        """Linux and macOS, reports on (reports_on: a yes, or never answered and the notice seen): the one report of
        the first game on this shadPS4 build (firstrun.py). Called after a lobby game and after Setup's Play; never
        raises."""
        if not self.reports_on() or not emu or not crossplay.pool():
            return
        try:
            rid = firstrun.run(emu, game_dir, self._game_log(emu) if text is None else text, self.url(),
                               files=output_files() if output is UNREAD else output)
            if rid:
                self.ctl.host.log(f'First-run report sent ({rid}). Thank you.')
        except (CR.ReportError, LC.LobbyRefused) as err:
            self.ctl.host.log(f'The first-run report was not sent ({err})')
        except Exception as err:    # noqa: BLE001 (a report must never break the end of a game)
            jobs.log_block(err, 'First-run report')

    def _auto_job(self, emu, game_dir, text, ext, source='lobby', exit_code=None, entry=None, output=None):
        """The automatic report of one game's end: a crash report (any start), or an early-end report the server asks
        for (lobby games only)."""
        reason = rid = None
        try:
            if CR.crashed(text, exit_code):
                reason = 'crash'    # set before the match lookup: a raise there still tells the Help bar (review)
                match = self._known_match() if source == 'lobby' else None
            elif source != 'lobby':
                return
            else:
                reason = 'early_end'
                ok, match = self._early_end(ext)
                if not ok:
                    return
            more = {'start': source, 'exit_code': exit_code, 'saves': CR.saves_in(text)}
            rid = self._send_report(reason, text, emu, game_dir, ext, match, more,
                                    files=output if reason == 'crash' else None, saves=CR.mounts(text) if self.saves_told else None)
            self.ctl.host.log(f'Multiplayer: {reason} report sent ({rid}).')
            self._report_done(note=f'Report sent (id {rid}).')
            if reason == 'crash':   # with no kept log (entry None: its copy failed) the Help bar is still told
                if entry:
                    gamelogs.mark(entry['name'], report=rid)
                self._say_crash(entry, 'sent', rid=rid)
                self._logs_changed()
        except CR.ReportError as err:
            self.ctl.host.log(f'Multiplayer: the {reason or "automatic"} report was not sent ({err})')
            if reason == 'crash':
                if entry:
                    gamelogs.mark(entry['name'], error=str(err))
                self._say_crash(entry, 'failed', err=str(err))
                self._logs_changed()
        except Exception as err:    # noqa: BLE001 (a report must never break the end of a game)
            jobs.log_block(err, 'Early-end report' if reason == 'early_end' else 'Crash report')
            if reason == 'crash':   # the Help bar never stays on "Sending..."
                why = f'{type(err).__name__}.'
                try:
                    if entry:
                        gamelogs.mark(entry['name'], **({'report': rid} if rid else {'error': why}))
                except Exception:   # noqa: BLE001
                    pass
                # a raise after the report went (rid) still says it went (review)
                self._say_crash(entry, 'sent' if rid else 'failed', rid=rid or '', err=why)
                self._logs_changed()

    def _manual_job(self):
        emu, game_dir = self.ctl.setup.known_emulator(), self.ctl.game_dir
        try:
            text = self._game_log(emu)
            rid = self._send_report('manual', text, emu, game_dir, self.ext()[0], self._known_match(),
                                    saves=CR.mounts(text) if self.saves_told else None)
            self._report_done(note=f'Report sent (id {rid}).')
        except CR.ReportError as err:
            self._report_done(error=str(err))
        except Exception as err:    # noqa: BLE001
            self._report_done(error=jobs.log_unexpected(err, 'Send a report'))

    def _send_report(self, reason, text, emu, game_dir, ext, match, more=None, files=None, extra=None, saves=None):
        """extra: what scrub takes out (own_secrets of `emu` when None: its user folder and shadPS4's own folder).
        saves: the save folders the game used (CR.mounts; 1.03): the ones not sent lately go in the report
        (CR.pack_saves). A server before 1.03 says 413 to a body past its 2 MiB, before reading it, and closes, so
        the sender sees the 413 (CR.TooBig) or only the closed connection (CR.Unreachable): a report with saves goes
        again once without them (also on a 5xx: a proxy in front may say 502 for the 413). One without saves is
        not tried again."""
        meta = CR.collect(emu, game_dir, text, ext=ext, match=match, more=more)
        extra = CR.own_secrets(emu) if extra is None else extra
        base = self.url()
        pack = {'zip': None, 'sent': {}}
        if saves:
            try:
                pack = CR.pack_saves(careercheck.saves_for(emu), saves, CR.load_sent(self._saves_sent()))
                meta.update(pack['meta'])
            except Exception as err:    # noqa: BLE001 (a save must never stop a report)
                jobs.log_block(err, 'Packing the saves of a report')
        body, kept = CR.build_report(reason, text, meta, extra=extra, files=files, saves=pack['zip'])
        try:
            rid = CR.send(base, body)
        except (CR.TooBig, CR.Unreachable, CR.ServerError) as err:
            if not kept:
                raise
            why = ('server before 1.03' if isinstance(err, CR.TooBig) else
                   f'server error {err.code}' if isinstance(err, CR.ServerError) else
                   'connection closed while sending them')
            meta = CR.saves_not_sent(meta, why)
            rid, kept = CR.send(base, CR.build(reason, text, meta, extra=extra, files=files)), False
            self.ctl.host.log(f'Multiplayer: report {rid} went without the saves ({why}).')
        if kept:
            CR.remember_sent(self._saves_sent(), pack['sent'], rid)
            self.ctl.host.log(f"Multiplayer: report {rid} has the saves {', '.join(pack['sent'].values())}.")
        return rid

    def _saves_sent(self):
        """The file of the saves sent lately (CR.remember_sent): one save is not sent with every crash of a day."""
        return self.saves_sent or paths.app_dir('reports', 'saves-sent.json')

    def _early_end(self, ext):
        """(True, match id) when the server says this ShadNet id's last match ended early and it is the match just
        played (the player's newest confirmed match in the history). The server marks a leave a moment after the game
        closes, so it is asked a few times. A wanted answer with no match id (no row for the pair) counts once: the
        server has nothing else to tie it to."""
        if not ext:
            return False, None
        try:
            base = self.url()
        except LC.LobbyRefused:
            return False, None
        for n in range(WANT_ASKS):
            if n:
                self.sleep(WANT_GAP)
            wanted, match = CR.wanted(base, ext)
            if wanted:
                if match is None:
                    return True, None
                return match == self._newest_match(ext), match
        return False, None

    def _newest_match(self, ext):
        """The player's newest confirmed match from the server now (0 when it cannot be had)."""
        try:
            raw = self.client().history(ext)
            return HV.latest_mine(raw) if isinstance(raw, dict) else 0
        except (LC.LobbyError, KeyError, TypeError):
            return 0

    def _known_match(self):
        """The newest confirmed match of the player that the history last showed (None when there is none)."""
        with self.mlock:
            raw = self.hist['raw']
        if not isinstance(raw, dict):
            return None
        try:
            return HV.latest_mine(raw) or None
        except (KeyError, TypeError):
            return None

    @staticmethod
    def _game_log(emu):
        """The text of shadPS4's log for the game that ran last ('' when there is none)."""
        if not emu:
            return ''
        try:
            with open(launch.log_path(emu), encoding='utf-8', errors='replace') as f:
                return f.read()
        except OSError:
            return ''

    def _report_done(self, note='', error=''):
        with self.mlock:
            self.report = {'busy': False, 'note': note, 'error': error}
        self._changed()

    def _run_report(self, work):
        """work() in a thread of its own (inline when the controller has no threads: tests)."""
        if not self.threads:
            work()
            return
        threading.Thread(target=work, daemon=True, name='mp-report').start()

    def _changed(self):
        self.ctl.changed('multiplayer')

    def _set_error(self, text):
        with self.mlock:
            self.error = text
        self._changed()

    def _fail(self, text):
        self._set_error(text)
        return {'error': text}

    # --- the slice -----------------------------------------------------------------------------------------------
    def view(self):
        with self.mlock:
            ext, source = self.ext()
            lobby = self._lobby_view()
            return {
                'you': {'name': self.my_name(), 'name_from': 'typed' if self.name else 'game' if self.logged['npid'] else '',
                        'ext': ext, 'ext_from': source, 'ext_why': self.logged.get('why', ''), 'press': self.press_title,
                        'hidden': self.you_hidden,
                        'presses': keypress.works(),
                        'shadnet': {'npid': self.logged.get('npid') or '', 'state': self.logged.get('state'),
                                    'ready': bool(self.logged.get('user_dir'))},
                        'hud': {'on': self.show_hud, 'link': self.show_link, 'available': self.hud_ok(),
                                'live': self.share_live, 'live_available': livegame.available(),
                                'record': self.record_local,
                                'phrases': list(PHRASES)}},
                'checks': self._checks_view(),
                'lag': {'ping': self.peak_ping} if self.peak_ping >= LAG_PING else None,
                'lobby': lobby,
                'lobbies': [{'code': str(r['code']), 'host': str(r.get('host') or ''), 'players': r.get('players'),
                             'age': _age(r.get('age')), 'kind': 'chel' if r.get('kind') == 'chel' else 'quick',
                             'game': ALL_NAMES.get(r.get('mode')) or GAME_NAMES[RU.VERSUS],
                             'cap': r.get('cap') if isinstance(r.get('cap'), int) else 2,
                             'split': bool(r.get('split'))} for r in self.lobbies
                            if CHEL_LOBBIES or r.get('kind') != 'chel'],
                'chel_modes': [{'mode': m, 'name': CHEL_NAMES[m], 'split': m in CHEL_SPLIT} for m in CHEL_PICK
                               if m != RU.CHEL_ONES or not self._ones_refused()] if CHEL_LOBBIES else [],
                'game': self._game_view(lobby),
                'history': self._history_view(),
                'reports': {'on': self.reports_on(), 'asked': self.reports_asked, 'seen': self.reports_seen,
                            'told': self.saves_told,
                            'busy': self.report['busy'], 'note': self.report['note'], 'error': self.report['error']},
                'error': self.error,
                'closed': self.closed,
                'busy': self.busy,
                'prep': self.prep,
                'quoted': 'signed in ... accountId=16349',
            }

    def _history_view(self):
        h = self.hist
        return HV.build(h['raw'], self.now(), supported=h['supported'], error=h['error'], busy=h['busy'],
                        entering=h['entering'], form_error=h['form_error'], seen=h['seen'], review=h['review'])

    def _checks_view(self):
        rows = [dict(r) for r in self.checks or []]
        for r in rows:      # 0.80: Ready sets up each match (and patches a 0.70 lobby's game), so no patch blocks online
            if r.get('key') == 'patch' and r.get('tone') != 'good' and r.get('go') == 'patch':
                r.update(tone='good', text=ONLINE_READY)
        rows.append({'key': 'server', 'label': 'Server', 'tone': 'bad' if self.service_down else 'good',
                     'text': ('not reachable' if self.service_down else self.ctl.setup.server['host']), 'go': None})
        # v1.00.0 (owner 2026-11-25): DLSS 5 and frame generation can crash the game; turn them off before online play
        risky = getattr(self.ctl.setup, 'risky_picture', None)
        try:
            on = risky() if risky else []
        except Exception as err:    # noqa: BLE001 (a check, never a reason the tab fails)
            jobs.log_block(err, 'The Picture check')
            on = []
        if on:
            rows.append({'key': 'picture', 'label': 'Picture', 'tone': 'caution', 'go': 'setup',
                         'text': f"{' and '.join(on)} on: can crash the game. Turn "
                                 f"{'them' if len(on) > 1 else 'it'} off before online play"})
        return rows

    def _roster_sent_view(self, lobby, host):
        """0.98.0: which roster the match plays. The host: what Ready sent (name, CRC) or what it will send, and what
        changed since; a guest: the CRC its game downloads (a 0.98.0 server says it)."""
        crc = lobby.get('host_roster_crc') if isinstance(lobby.get('host_roster_crc'), str) else ''
        if not host:
            return {'crc': crc[:8]}
        sent = self.sent_roster if self.sent_roster and self.sent_roster['code'] == self.code else None
        c = self.ctl
        s = c.session
        try:    # a part roster (not every rosterupdate table) sends the patched game's, as host_roster does
            came = 'open' if s is not None and hostroster.complete(s.db, c.game.schema()) else 'patch'
        except Exception:   # noqa: BLE001 (no game folder yet: Ready says so)
            came = 'patch'
        return {'crc': (sent['crc'] if sent else crc)[:8], 'sent': sent['label'] if sent and lobby.get('host_roster') else '',
                'will': _roster_label(s, came), 'none_open': came != 'open',
                'note': self.roster_note[1] if self.roster_note else '',
                'late': bool(self.roster_note and self.roster_note[0] == 'late')}

    def _lobby_view(self):
        lobby = self.lobby
        if not lobby:
            return None
        chel = lobby.get('kind') == 'chel'
        players = [{'name': str(p.get('name') or ''), 'you': i == self.me, 'ready': bool(p.get('ready')),
                    'roster': p.get('roster') or 'unknown', 'stage': p.get('stage') or 'lobby',
                    'bench': bool(p.get('bench')), 'screen': _screen_view(p.get('screen'), lobby.get('mode')),
                    'side': p.get('side') if p.get('side') in (0, 1) else 0,
                    'game': [str(k) for k in p.get('game') or () if isinstance(k, str)][:5],
                    'build': boost.label_of(p.get('emu'))}     # 0.99.2 servers: the build the game plays on
                   for i, p in enumerate(lobby.get('players') or [])]
        mine = players[self.me] if self.me < len(players) else None
        other = next((p for p in players if not p['you']), None)
        host = self.me == 0
        cap = lobby.get('cap') if isinstance(lobby.get('cap'), int) else 2
        rules = (None if chel else   # None: a CHEL lobby (settings in the game) or a server before M3b
                 self._rules_view(lobby, host) if isinstance(lobby.get('rules'), dict) else None)
        return {'code': lobby.get('code'), 'public': bool(lobby.get('public')), 'state': lobby.get('state'),
                'kind': 'chel' if chel else 'quick', 'cap': cap, 'split': bool(lobby.get('split')),
                # 0.97.0: the server lets members pick Home or Away (a drop-in lobby on a 0.97.0 server)
                'picks': bool(chel and (lobby.get('split') or lobby.get('picks'))),
                'chel_mode': lobby.get('mode') if chel else None,
                'side_pick': ({'edit': lobby.get('state') not in LAUNCHING, 'mine': mine['side'] if mine else 0}
                              if chel and (lobby.get('split') or lobby.get('picks')) else None),
                'mode': lobby.get('mode') if chel else self._mode(), 'game': self._game_name(), 'mode_pick': (
                    {'edit': host and lobby.get('state') not in LAUNCHING} if 'mode' in lobby else None),
                'waiting': lobby.get('waiting'), 'players': players, 'rules': rules,
                # 0.98.0: a drop-in CHEL lobby's served settings (None: not a CHEL lobby, or a server without them)
                'chel_rules': (self._chel_rules_view(lobby, host)
                               if chel and isinstance(lobby.get('chel_rules'), dict) else None),
                # 0.99.1: the created-player stat level (every CHEL mode)
                'chel_stats': self._chel_stats_view(lobby, host) if chel else None,
                'roster_mode': (None if 'roster_mode' not in lobby else
                                {'mode': lobby.get('roster_mode'), 'uploaded': bool(lobby.get('host_roster')),
                                 'edit': host and lobby.get('state') not in LAUNCHING,
                                 **self._roster_sent_view(lobby, host)}),
                # 1.00.0: how the match connects (None: a CHEL lobby, or a server without the choice); Direct P2P is
                # offered while the server's switch is on, and shown while the lobby is still on it
                'net': (None if chel or 'net' not in lobby or not (lobby.get('p2p_open') or lobby.get('net') == 'p2p')
                        else {'mode': 'p2p' if lobby.get('net') == 'p2p' else 'server',
                              'edit': host and lobby.get('state') not in LAUNCHING, 'open': bool(lobby.get('p2p_open'))}),
                'chat': [{'n': c['n'], 'name': str(c.get('name') or ''), 'text': str(c.get('text') or ''),
                          'mine': c.get('who') == self.me}
                         for c in (lobby.get('chat') or [])[-CHAT_SHOWN:] if isinstance(c, dict) and isinstance(c.get('n'), int)],
                'host': host, 'host_name': players[0]['name'] if players else '',
                'me_ready': bool(mine and mine['ready']), 'partner': other['name'] if other else '',
                'full': len(players) >= cap,
                # 0.96.0: the host's countdown (None: a server without it), my bench, the game's path to the mode
                'countdown': ({'left': lobby.get('deadline_in'), 'lengths': list(COUNTDOWNS),
                               'edit': host}
                              if chel and 'countdowns' in lobby else None),
                'bench': bool(mine and mine['bench']),
                'path': list(CHEL_PATHS.get(lobby.get('mode'), ())) if chel else [],
                'wrong_mode': chel and 'this lobby plays' in str(lobby.get('waiting') or '')}

    @staticmethod
    def _chel_stats_view(lobby, host):
        """0.99.1: the Player stats row of the World of Chel card. `level` is read back from the lobby's match recipe
        ('' with no recipe: each game plays its own patch, 99; 'custom' for bytes no level makes); `applied` False
        when the lobby's games do not play the recipe (a member's app is too old for match setups)."""
        r = lobby.get('match')
        level = (matchsetup.chel_level(r) or '') if isinstance(r, dict) else ''
        return {'level': level, 'applied': bool(lobby.get('match_setup')),
                'can_edit': bool(host and lobby.get('state') not in LAUNCHING),
                'options': [{'value': v, 'label': CHEL_LEVEL_LABELS.get(v, v)} for v in xmlpatch.CHEL_LEVELS]}

    @staticmethod
    def _chel_rules_view(lobby, host):
        """0.98.0: the match settings rows of the World of Chel card: the plain values as on the Versus card, the
        game's own one (RU.CHEL_OWN, the default) with value '' (the server serves nothing for it), the lobby's pick,
        whether a CHEL match has shown it working (`proven`: only the period length). `on` False: this mode takes its
        settings in the game (the card says so, no rows)."""
        picked = {k: str(v) for k, v in lobby['chel_rules'].items() if k in RU.CHEL_RULE_KEYS}
        on = bool(lobby.get('chel_rules_on'))
        edit = host and on and lobby.get('state') not in LAUNCHING

        def row(key, name, options):
            own, value = RU.CHEL_OWN[key], picked.get(key, '')
            return {'key': key, 'label': name, 'value': '' if value == own else value, 'proven': key in RU.CHEL_PROVEN,
                    'options': [{'value': '' if v == own else v, 'label': text} for v, text in options]}
        rows = [row(key, name, options) for key, name, options, _default in RU.CHEL_RULES] if on else []
        return {'rows': rows, 'on': on, 'can_edit': edit, 'is_default': not picked,
                'summary': RU.chel_summary(picked) if on else RU.CHEL_OWN_TEXT}

    @staticmethod
    def _rules_view(lobby, host):
        """The Match rules card: one row per rule with the choices, the lobby's pick, and whether this player may change
        it (the host, until the game is starting); `summary` names what differs from the defaults. In Shootout and Threes
        the rules that game has not are listed greyed out (`off`), at their defaults and not editable."""
        mode = lobby.get('mode') if lobby.get('mode') in RU.MODES else RU.VERSUS
        try:
            picked = RU.validate(lobby.get('rules') or {}, mode=mode)
        except RU.RulesError:
            picked = RU.defaults(mode)
        edit = host and lobby.get('state') not in LAUNCHING
        used = {row[0] for row in RU.table(mode)}
        rows = [{'key': key, 'label': name, 'value': picked.get(key, default), 'default': default,
                 'can_edit': edit and key in used, 'off': key not in used,
                 'options': [{'value': v, 'label': text} for v, text in options]}
                for key, name, options, default in RU.RULES]
        return {'rows': rows, 'summary': RU.summary(picked, mode), 'is_default': picked == RU.defaults(mode),
                'can_edit': edit}

    def _game_view(self, lobby):
        game = self.game
        if not game:
            return None
        phase = game['phase']
        partner = (lobby or {}).get('partner') or 'your friend'
        matched = bool(lobby) and (lobby['state'] == 'matched' or any(p['you'] and p['stage'] == 'matched'
                                                                      for p in lobby['players']))
        steps = []
        match = self._match_plan() is not None
        chel = bool(lobby) and lobby.get('kind') == 'chel'
        base = CHEL_STEPS if chel else STEPS
        phases, names = (MATCH_PHASES, (RESTART_STEP if phase == 'restarting' else MATCH_STEP,) + base) if match             else (PHASES, base)
        searching = bool(lobby) and any(p['you'] and p['stage'] == 'searching' for p in lobby['players'])
        if phase in phases:
            at = 1 if match else 0
            if chel and phase == 'running':   # the player walks to Play: the server's stages move the card on
                now = at + 5 if matched else at + 4 if searching else at + 3
            else:
                now = (at + 5 if matched else at + 4) if phase == 'running' else phases[phase]
            for i, text in enumerate(names):
                text = text.format(game=self._game_name()).format(partner=partner)
                if i == at + 2 and (game.get('manual') or not self._presses()):
                    text = 'Press ✕ on the title screen'
                if i == at + 3 and not chel and (game.get('ready_manual') or not self._presses()):
                    text = 'Press ✕ (READY) on Game Setup'
                steps.append({'text': text, 'state': 'done' if i < now else 'now' if i == now else 'todo'})
        return {'phase': phase, 'game': self._game_name(), 'note': game.get('note') or '',
                'warn': game.get('warn') or '', 'manual': bool(game.get('manual')), 'steps': steps,
                'again': phase in ('failed', 'ended') and bool(lobby) and lobby['state'] in LAUNCHING}


def _down_text(text):
    """True for the words a service that did not answer left (cleared once it answers again)."""
    return text in (CERT_TEXT, DNS_TEXT) or text.startswith('The lobby service did not answer')


# 0.97.0 (owner 2026-11-15, a NULL GPU laptop shows no picture): which screen each player's NHL 19 is on, from the
# server (overtime_server/screens.py). gameSetupMode -> name; a lobby mode -> the setup mode its players should be in.
SETUP_MODE_NAMES = {1: 'Versus', 2: 'Shootout', 18: 'Threes', 19: 'Threes', 50: 'Drop-in 6s', 51: 'Drop-in 3s',
                    53: 'Ones', 55: 'Drop-in Threes'}
LOBBY_SETUP_MODES = {'chel_dropin': 50, 'chel_dropin3': 51, 'chel_ones': 53, 'chel_gm3on3': 55}
SCREEN_TEXT = {'online': 'logged in, main menu', 'chel': 'World of Chel hub', 'ones': 'Ones hub',
               'room': '%s dressing room', 'position': '%s dressing room, position taken',
               'searching': 'searching %s', 'closed': 'game closed'}
SCREEN_STUCK = 90   # seconds on one screen before the walk (not the search) counts as stuck


def _screen_view(s, lobby_mode=None):
    """{'text', 'tone', 'for'} for the server's {'id', 'mode', 'for'}, or None. Tone 'bad' for a mode the lobby does
    not play, 'caution' for a walk screen held SCREEN_STUCK seconds (a popup, a stall), 'good' while searching."""
    if not isinstance(s, dict) or s.get('id') not in SCREEN_TEXT:
        return None
    sid, mode = s['id'], s.get('mode')
    try:
        held = max(0, int(s.get('for') or 0))
    except (TypeError, ValueError):
        held = 0
    name = SETUP_MODE_NAMES.get(mode, 'game setup' if mode is None else 'mode %s' % mode)
    text = SCREEN_TEXT[sid] % name if '%s' in SCREEN_TEXT[sid] else SCREEN_TEXT[sid]
    want = LOBBY_SETUP_MODES.get(lobby_mode)
    if want is not None and isinstance(mode, int) and sid in ('room', 'position', 'searching') and mode != want:
        return {'text': text + ': wrong mode, this lobby plays ' + SETUP_MODE_NAMES[want], 'tone': 'bad', 'for': held}
    if sid == 'ones' and want is not None and want != 53:
        return {'text': text + ': wrong mode, this lobby plays ' + SETUP_MODE_NAMES[want], 'tone': 'bad', 'for': held}
    if sid == 'searching':
        return {'text': text, 'tone': 'good', 'for': held}
    if sid == 'closed':
        return {'text': text, 'tone': 'bad', 'for': held}
    if held >= SCREEN_STUCK and sid != 'position':
        return {'text': '%s for %s: stuck?' % (text, _age(held) if held >= 45 else '%d s' % held), 'tone': 'caution',
                'for': held}
    return {'text': text, 'tone': 'info', 'for': held}


def _roster_label(s, came):
    """The host roster in words: the roster open here (by its name), or the patched game's."""
    if came != 'open':
        return 'the roster Patch put on your game'
    name = (getattr(s, 'source_name', '') or '').strip()
    return f'"{name}", the roster open here' if name else 'the roster open here'


def _age(seconds):
    """'2 min' for a lobby that is `seconds` old."""
    try:
        s = int(seconds)
    except (TypeError, ValueError):
        return ''
    return 'now' if s < 45 else f'{max(1, round(s / 60))} min'
