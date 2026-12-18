"""The Setup tab: where shadPS4 is and its checks, the server and the firewall (their card shows on the Multiplayer
tab), the picture packs (Downloads), this program's updates, and which roster you work on (rosters_ctl). docs/ui/setup.md.

The one click (setup_patch, the Game patch tab's Patch) = checks -> a clean-game record (first time) -> the data
overlay (the Game patch tab's layers, the default roster too when picked there) -> the eboot patch with the Overtime
server address and the network settings (gamesetup.install; the 32-team switch only when the roster served has an
active Seattle) -> status. Unpatch takes both away. The game folder is only ever read.

The checks (_scan, a job): shadPS4 is there (its version from the block in its exe), NHL 19 is CUSA11126 with update
1.60, a ShadNet user is set up in shadPS4 (and its last run signed in, from its log), the Overtime server answers the
game's first call (the redirector, a few seconds at most), the firewall rule, and the picture packs (packdownload).
A shadPS4 found there is remembered, and the game and saves folders follow it when the ones set are not there.

`SetupController(controller)` is one of the Controller's parts (registry.py): it shares its lock, busy flag, status
line and settings. Its slice `setup` is `view()`, with beta1's keys (snap_setup) that re/scripts/oneclick_run.py reads.
"""
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import webbrowser

from overtime_core import gamefiles, overlay, rosterupdate, tdb, xmlpatch

from .. import SITE, VERSION
from . import (boost, cachemove, cpucheck, crashreport, dlssfiles, emuinput, emusettings, emufile, gamesetup, gpuinfo,
               jobs, kravbuild, launch, packdownload, patch, patch_ctl, paths, pkginstall, preflight, selfupdate)
from .registry import Part
from .shell import friendly_date

# Where the community release sends the game (docs/notes/remaster-recon.md: the Nucleus slots hold 22-24 chars).
# The accounts slot (the login) gets https://ot.puckpeak.com/; nucleus_url only fills the slots the name doesn't fit.
SERVER = {'host': 'ot.puckpeak.com', 'nucleus_url': 'https://91.98.195.150/'}
HOST_ROOM = 29              # the game's redirector slot (xmlpatch FEATURES.redirector)
LOGIN_ROOM = min(room for _addr, room, _v in xmlpatch.FEATURES['nucleus'].lines) - len('https:///')
PLAY_WATCH_SECONDS = 180
FIREWALL_WAIT = 40          # seconds Let it through... waits for the rule (Windows asks first: UAC)
GAME_PORT = 'UDP 3659'      # the port NHL 19's online games use (docs/notes/beta-plan.md)
LABELS = {'emulator': 'Renderer', 'game': 'NHL 19', 'shadnet': 'ShadNet', 'network': 'Network'}
STEPS = ('Looking at shadPS4...', 'Looking at NHL 19...', 'Asking ShadNet...', 'Asking the Overtime server...')
# the picture packs: name -> (title, core: the one click fetches it)
PACKS = {name: (p['title'], p['core']) for name, p in packdownload.PACKS.items()}
KITS = patch.KITS_PACK
WANTED = ('missing', 'newer', 'offline')    # pack states Download all fetches
RESUME_POLL = 1.0       # seconds between looks at the busy flag while the first-look downloads wait (_resume_later)
RESUME_WAIT = 1800.0    # at most this long; then the next look or start
# the packs with their own switch (patch.EXTRA_PACKS, the Game patch tab's More jerseys and ice card): never by
# Download all or the Photos, logos card (several hundred MB each)
OPTIONAL = frozenset(patch.EXTRA_PACKS)
PACK_TITLE = 'Updated assets'     # the core packs as one (v0.10.0's card; v0.70.0: a switch each downloads its own)
PACK_SUB = ('Updated logos, menu jerseys, centre ice and 3D jerseys for all 32 teams, and NHL.com player photos. Kept '
            'on this PC.')
PACK_SIZE = 'about 150 MB'      # the four packs of 2026-10-21 (148 MB) when the server cannot say
CPU_IDLE = {'busy': False, 'stage': '', 'part': None, 'result': None, 'zip': '', 'output': '', 'sending': False,
            'note': '', 'error': ''}


def waiting(busy):
    """'Wait a moment: patching NHL 19 is still running.' for a job's busy text ('Patching NHL 19...')."""
    text = str(busy).rstrip('. ')
    if text[1:2].islower():
        text = text[0].lower() + text[1:]
    return f'Wait a moment: {text} is still running.'


def patch_cache():
    """The app's cache folder, where art packs fetched later go (patch.art_places looks there first)."""
    return paths.app_dir('cache')


# Find game's picker: the launcher, the emulator, the game itself or its PKG (pkginstall)
FIND_KINDS = 'shadPS4 or NHL 19 (*.exe;eboot.bin;*.pkg)'
# Setup's Folders list, in its order: key -> label
FOLDERS = {'emulator': 'Renderer', 'game': 'NHL 19', 'data': 'Renderer data', 'saves': 'Saves',
           'cache': 'Downloads and cache'}


def _game_of(path):
    """The NHL 19 folder when `path` is its eboot.bin (or a folder holding one), else ''."""
    if not path:
        return ''
    if os.path.isfile(path) and os.path.basename(path).lower() == 'eboot.bin':
        return os.path.dirname(os.path.abspath(path))
    if os.path.isdir(path) and os.path.isfile(os.path.join(path, 'eboot.bin')):
        return os.path.abspath(path)
    return ''


def _megabytes(n):
    return f'{n / 2**20:.0f} MB' if n else ''


def _gigabytes(n):
    return f'about {n / 2**30:.1f} GB' if n >= 2**30 else _megabytes(n)


BOOST_PACK = 'shadps4_nhl19.zip'
# the blue "!" beside the Updated assets size (owner 2026-11-07: testers thought it hung at 65%)
ASSETS_WAIT = ('Switching on every asset takes 20 to 40 minutes. The bar can stay on one number (often 65%) for a '
               'long time: it is still working. Keep Overtime open and wait for it to finish.')


def local_packs(cache_dir):
    """The packs as this PC has them, without the network: [{name, title, core, size, state ('here' | 'missing'),
    local_size, removable}] (removable: in the cache, where downloads go)."""
    out = []
    for name, (title, core) in PACKS.items():
        path = next((p for p in (os.path.join(d, name) for d in patch.art_places(cache_dir)) if os.path.isfile(p)),
                    None)
        local = os.path.getsize(path) if path else None
        out.append({'name': name, 'title': title, 'core': core, 'size': None, 'state': 'here' if path else 'missing',
                    'local_size': local, 'removable': bool(cache_dir and path
                                                           and os.path.dirname(path) == os.path.normpath(cache_dir))})
    return out


def pack_status(cache_dir, game_dir=None):
    """packdownload.status() (the published size and state of each pack: latest.json, up to 10 s; call it in a job),
    or local_packs() when OVERTIME_ART_PACKS names the only packs folder (the patch then reads nothing else, and
    nothing is asked of the server)."""
    if not cache_dir or os.environ.get(patch.ART_ENV):
        return local_packs(cache_dir)
    return [dict(r) for r in packdownload.status(cache_dir, game_dir=game_dir)]


def _pack_text(row):
    kits = row['name'] == KITS
    state, size = row['state'], _megabytes(row.get('size'))
    if state == 'here':
        return f"Downloaded ({_megabytes(row.get('local_size')) or 'ready'})." + (
            ' Patch the game to put them in.' if kits else '')
    if state == 'newer':
        return 'A newer version is out. Download it, then patch the game again.'
    if state == 'offline':
        return 'Not downloaded. The Overtime server does not answer: check your internet connection.'
    if state == 'wrong_roster':
        return 'Made for another roster, so not used. Update Overtime Roster, then download them again.'
    size = f' ({size})' if size else ''
    if kits:
        return f"Not downloaded{size}. Until then the teams wear the game's own kits."
    return f'Not downloaded{size}. Press Download.'


FPS_MOVE = 'fps60:'      # defaults_done entry of 0.91.1 (its 120 / 9999 -> 60 move; 0.91.0's 9999 -> 120 wrote 'fps120:')
FPS120_MOVE = 'fps120b:'    # defaults_done entry of 0.92.0's first build (its 60 -> 120 move); no longer written
UNLOCK_MOVE = 'fps9999b:'   # defaults_done entry: this data folder's frame rate -> Unlocked move of 1.00.0 is done
UNLOCK_MOVE_0 = 'fps9999:'  # the first one (owner 2026-11-13, 60 / 120 only); 1.00.0 moves every folder again
LOGSYNC_MOVE = 'logsync0:'  # defaults_done entry: this data folder's Log "Write at once" on -> off move is done
REBUILD = '0.92.0'      # setup pref 'rebuild': the 0.92.0 defaults (boost.DEFAULT build, Apply everywhere on) were put in once
DMEM_MOVE = 'dmem0:'     # defaults_done entry: this data folder's first-default DMem 3500 -> 0 at 1080p / 720p is done
V2_MOVE = 'v2_moved'     # setup pref: a player on Overtime Native v1 (the old default) was put on v2 once (2026-11-16)
V3_MOVE = 'v3_moved'     # setup pref: a player on Overtime Native v2 (the old default) was put on v3 once (0.99.0)
V1_MOVE = 'v1_moved'     # setup pref: a player on Overtime Native v1 (retired in 1.00.0) was put on the default once
# the Boost card's Picture block (Overtime Native v3, 0.99.0): the upscaler choices and the player's DLSS files
UPSCALERS = {'off': 'Off', 'fsr1': 'FSR 1', 'dlss': 'DLSS'}
# DLSS quality (owner 2026-11-22): NVIDIA's modes by render height / screen height (DLAA 1, Quality 0.667, Balanced
# 0.58, Performance 0.5, Ultra Performance 0.333), each ratio named by the first mode it reaches
DLSS_MODES = ((0.99, 'DLAA'), (0.62, 'Quality'), (0.54, 'Balanced'), (0.42, 'Performance'), (0.0, 'Ultra Performance'))


def dlss_quality(screen):
    """The Picture block's DLSS quality choices for a screen `screen` px high: [{value, label, title}] of the
    Resolution values (the game's render height) that fit it, named by the DLSS mode of their ratio (with the height
    when two share a mode); plain resolutions when `screen` is None. DLSS scales the render up to the window, so a
    pick is a Resolution pick (setup_resolution): no emulator key of its own. With no screen size, up to 1440 (the
    0.99.0 list): 2160 and up only when the screen is that high (DLAA on a 4K screen, 0.99.2)."""
    rows = []
    for h in xmlpatch.RESOLUTIONS:
        if h > (screen or 1440):
            continue
        size = f'{h * 16 // 9}x{h}'
        if screen:
            mode = next(name for at, name in DLSS_MODES if h / screen >= at)
            rows.append({'value': h, 'label': mode, 'title': f'Renders at {size}; DLSS scales it up to your screen'})
        else:
            rows.append({'value': h, 'label': f'{h}p', 'title': f'Renders at {size}; DLSS scales it up to your window'})
    names = [r['label'] for r in rows]
    for r in rows:
        if screen and names.count(r['label']) > 1:
            r['label'] = f"{r['label']} {r['value']}p"
    return rows


def dlss_above(resolution, screen):
    """Why DLSS does not run at `resolution` on a screen `screen` px high (owner 2026-11-25: "why i cant use DLSS when
    i change resolution?"): Native v3 runs DLSS only when the game's picture is no bigger than the window, since DLSS
    scales a smaller picture up (dlss_sr_pass: "not run"); above it the game uses FSR 1."""
    return (f'At {resolution}p the game draws a bigger picture than your screen ({screen} px high). DLSS only scales a '
            'smaller picture up, so at this size the game uses FSR 1. Pick a DLSS quality to use DLSS (the last one '
            'is the sharpest).')


DLSS_FILE_KINDS = {'dlss': ('DLSS file', 'nvngx_dlss.dll'), 'dlss5': ('DLSS 5 file', 'nvngx_dlssnr.dll')}
# the Picture block's Frame generation row (v1.00.0): Off, then the frames NVIDIA adds after each one the game draws, up
# to what the card takes (gpuinfo.framegen_max). One switch: Native v3 is a Windows build, and False takes the row out
# of a release that ships without frame generation.
FRAME_GEN = sys.platform == 'win32'
FRAME_GEN_LEVELS = {0: 'Off', 1: '2x', 2: '3x', 3: '4x'}
FRAME_GEN_NEEDS = 'Needs an NVIDIA RTX 40 or 50 card'
# DLSS 5 and frame generation (owner 2026-11-25, after a graphics driver reset with DLSS 5 and 4x frame generation
# on): off unless the player turns them on (emusettings' defaults), and the app says they can crash the game: on the
# Picture block, when one is turned on, and on Multiplayer's checks before online play (risky_picture)
PICTURE_RISK = 'can crash the game or reset your graphics driver on some PCs'


def risk_note(names):
    """The Picture note for the options on that can crash the game (['DLSS 5', 'frame generation'])."""
    both = ' and '.join(names)
    return (f"{both[0].upper()}{both[1:]} {PICTURE_RISK}. Turn {'them' if len(names) > 1 else 'it'} off before "
            'online games: a crash ends the match.')


FILE_LABELS = {**{k: v[0] for k, v in DLSS_FILE_KINDS.items()}, 'fg': dlssfiles.FG_LABEL}   # what _fetch_dlss gets


def os_name():
    """'windows', 'linux' or 'mac': the setup slice's `os`, for the help text's program and folder names (1.01 L7)."""
    return {'win32': 'windows', 'darwin': 'mac'}.get(sys.platform, 'linux')


class SetupController(Part):
    SLICES = {'setup': 'view'}
    CALLS = {'setup_refresh': 'setup_refresh', 'setup_pick_emulator': 'pick_emulator',
             'setup_set_emulator': 'setup_set_emulator', 'setup_set_game': 'setup_set_game',
             'setup_emulator_page': 'setup_emulator_page', 'setup_set_server': 'setup_set_server',
             'setup_firewall': 'setup_firewall', 'setup_kits_download': 'kits_download',
             'setup_kits_remove': 'kits_remove', 'setup_pack_download': 'pack_download',
             'setup_pack_remove': 'pack_remove', 'setup_packs_download_all': 'packs_download_all',
             'setup_packs_get': 'packs_get', 'setup_packs_drop': 'packs_drop', 'setup_pack_switch': 'pack_switch',
             'setup_check_updates': 'check_updates', 'setup_check_updates_now': 'check_now',
             'setup_patch': 'setup_patch', 'setup_unpatch': 'setup_unpatch', 'setup_verify': 'setup_verify',
             'setup_play': 'setup_play', 'setup_build': 'setup_build', 'setup_build_update': 'setup_build_update',
             'setup_boost': 'setup_boost',
             'setup_boost_source': 'setup_boost_source', 'setup_resolution': 'setup_resolution',
             'setup_framerate': 'setup_framerate', 'setup_everywhere': 'setup_everywhere',
             'setup_compute': 'setup_compute',
             'setup_pkg_source': 'setup_pkg_source',
             'setup_emu_settings': 'emu_settings', 'setup_emu_settings_save': 'emu_settings_save',
             'setup_emu_input': 'emu_input', 'setup_emu_input_save': 'emu_input_save',
             'setup_cpu_check': 'cpu_check', 'setup_cpu_send': 'cpu_send',
             'setup_folder_pick': 'folder_pick', 'setup_folder_set': 'folder_set', 'setup_folder_auto': 'folder_auto',
             'setup_upscaler': 'setup_upscaler', 'setup_dlss5': 'setup_dlss5', 'setup_dlss_file': 'setup_dlss_file',
             'setup_dlss_file_set': 'setup_dlss_file_set', 'setup_dlss_file_remove': 'setup_dlss_file_remove',
             'setup_dlss_file_get': 'setup_dlss_file_get', 'setup_frame_gen': 'setup_frame_gen',
             'setup_frame_gen_get': 'setup_frame_gen_get', 'setup_frame_gen_remove': 'setup_frame_gen_remove'}
    TAB = 'setup'

    def __init__(self, ctl):
        super().__init__(ctl)
        prefs = ctl.prefs.get('setup') or {}
        self.emulator = prefs.get('emulator') or ''
        self.server = {**SERVER, **(prefs.get('server') or {})}
        self.skipped = prefs.get('skipped') or ''     # "Skip this version": not offered again
        self.server_error = None    # why the typed server address was refused
        self.found = None  # the last look: emulators, build, games, status, network, users, firewall, server, ...
        self.verify_result = None
        self.play = None  # {'state', 'pid', 'log'} while / after Play
        self.pkg_update = None  # the last game PKG's own update step: {'game', 'file', 'note'} for the card (this session)
        self.paired = None      # an update folder or a whole 1.60 Find game paired with the pick: the Help bar says it once
        self._launching = False  # a Play click is starting the emulator (a second click must not start another)
        self.checking = False   # a look (_scan) runs
        self._looks = 0         # the newest look's number (an older one that ends later is dropped)
        self.newer = None       # {version, notes} when a newer version is out (window.main's look, or Check now)
        self.looked = False     # Check now looked in this session
        self.packs = None       # pack_status() of the last look
        self.boost_table = None     # packdownload.published() of the last look
        self.krav_table = None      # kravbuild.table() of the last look: the Kravickas build on GitHub
        self.dl = None          # {names, name, part, share} while packs download
        self.dl_stop = False    # a pack switched off while it downloads
        self.dl_dropped = set()     # the packs of the run no switch wants any more (the others come down)
        self.asked = set()      # the core asset switches (patch_ctl.PACK_KEYS) switched on here: their packs download
        self.first_assets = bool(ctl.prefs.get('first_assets'))  # a new install's asset packs still to download
        self.first_started = False      # _first_assets started its download chain in this run (resume_assets)
        self.resume_waiting = False     # a _resume_later waiter runs
        # the shadPS4 builds (boost.py): the one chosen on the Boost performance card (Overtime Native from the first start
        # and, once, for every app before 0.92.0: owner 2026-11-13), and {emulator: the player's own shadPS4, sha: {build:
        # sha256 of the pack in place}}
        rebuilt = prefs.get('rebuild') == REBUILD
        self.build = boost.name_of(prefs.get('build')) if rebuilt else boost.DEFAULT
        # v1 is retired (1.00.0): a player on it goes to the default once (logged in _retire_v1)
        self.v1_moved = rebuilt and prefs.get('build') == boost.NIGHTLY and not prefs.get(V1_MOVE)
        if self.v1_moved:
            self.build = boost.DEFAULT
        if self.build == boost.NATIVE2 and boost.DEFAULT == boost.NATIVE3 and not prefs.get(V3_MOVE):
            self.build = boost.NATIVE3      # v2, the default before v3 (owner 2026-11-21): on v3 once
        self._gpu = None        # gpuinfo.info(), read once
        old = prefs.get('boost') or {}
        sha = {b: s for b, s in (old.get('sha') or {}).items() if b in boost.BUILDS and isinstance(s, str)}
        if isinstance(old.get('sha256'), str):      # apps before 0.90.2: the Kravickas build's
            sha.setdefault(boost.KRAVICKAS, old['sha256'])
        self.boost = {'emulator': old.get('emulator') or '', 'sha': sha}
        self.boost_part = None  # how far a build's download is (0..1)
        self.boost_getting = ''     # the label of the build downloading
        self.dlss_getting = ''      # the DLSS file downloading from the Overtime server ('dlss', 'dlss5'), and how far
        self.dlss_part = None
        # the data folders (normcased) that got PS4 Pro mode and Shader cache once (emusettings.apply_defaults)
        self.defaults_done = [d for d in prefs.get('defaults_done') or [] if isinstance(d, str)]
        self.cpu = dict(CPU_IDLE)   # Check my CPU (cpucheck.py): the run and its last result, this session only
        self.resolution = prefs.get('resolution') if prefs.get('resolution') in xmlpatch.RESOLUTIONS else 1080
        # Apply everywhere (60 FPS replays block): on by default from 0.92.0, and on once for apps before it (0.91.1 had
        # it off by default)
        self.replays60 = prefs.get('replays60') is not False if rebuilt else True
        self.compute_off = prefs.get('compute_off') is True    # Compute off (Kravickas's block): off by default
        gamesetup.set_display(prefs.get('display'))     # Game settings' display mode (default borderless)
        # Folders list: what the player set by hand ({'emulator': bool, 'game': bool, 'saves': bool, 'data': path,
        # 'cache': path (paths.cache_dir reads it from the settings itself)}); a
        # folder set here is never replaced by what a look finds (a tester's portable shadPS4, 2026-11-07)
        self.custom = {k: v for k, v in (prefs.get('custom') or {}).items() if k in FOLDERS and v}
        gamesetup.set_custom_data(self.custom.get('data') or '')
        self._retire_v1()

    # --- helpers -------------------------------------------------------------------------------------------
    def _retire_v1(self):
        """Overtime Native v1 is retired (1.00.0): the move to the default is logged once (see __init__), and the app's
        own copy in boost\\nightly is removed when no shadPS4 runs (else at the next start). Never fails the start."""
        if self.v1_moved:
            self.ctl.host.log(f'Overtime Native v1 is retired: this player moves to the {self._build_label()} build, once.')
        try:
            gone = boost.remove_retired()
            if gone == 'removed':
                self.ctl.host.log('Overtime Native v1 removed from the app folder boost\\nightly (retired in 1.00.0).')
            elif gone == 'kept':
                self.ctl.host.log('Overtime Native v1 is retired, but boost\\nightly holds a user folder (saves and '
                                  'sign-in): kept as it is.')
        except Exception as err:    # log only: the app starts anyway
            self.ctl.host.log(f'Overtime Native v1 folder not removed now: {err}')

    def _remember(self):
        self.ctl.remember(setup={'emulator': self.emulator, 'skipped': self.skipped, 'boost': self.boost,
                                 'build': self.build, 'defaults_done': list(self.defaults_done),
                                 'resolution': self.resolution, 'replays60': self.replays60,
                                 'compute_off': self.compute_off, 'rebuild': REBUILD,
                                 V2_MOVE: True, V3_MOVE: True, V1_MOVE: True, 'display': gamesetup.display_mode(),
                                 'custom': dict(self.custom),
                                 'server': {k: v for k, v in self.server.items() if v != SERVER.get(k)}})

    def features(self):
        """The eboot patch's features for this game: the one place that picks them, for a new patch file (_xml) and for
        the next start's refresh (patch_ctl.refresh_network). The cross-vendor block only for the eboot it was made
        for (xmlpatch.for_eboot)."""
        return xmlpatch.for_eboot(gamesetup.eboot_sha(getattr(self.ctl, 'game_dir', None)))

    def _xml(self):
        return xmlpatch.with_compute_off(xmlpatch.with_replays60(xmlpatch.with_resolution(
            xmlpatch.build(self.server['host'], self.server.get('nucleus_url'), self.features()), self.resolution),
            self.replays60), self.compute_off)

    def _wait(self):
        """True (and the Help bar says so) while another job runs."""
        busy = self.ctl.busy
        if busy:
            self.ctl.say(waiting(busy), 'caution')
        return bool(busy)

    def _job(self, busy, work, said, expected=(), rescan=True, after=None):
        """work() in a job holding the busy flag; then said(out) -> (text, tone) for the Help bar. After it (also
        when it failed): after(), then a new look when `rescan`."""
        ctl = self.ctl
        with ctl.lock:
            if ctl.busy:
                return None
            ctl.busy = busy
        ctl.say(busy, 'info', -1)
        ctl.changed('setup', 'patch', 'app')

        def end():
            if after:
                after()
            if rescan:
                self._scan()
            else:
                ctl.changed('setup', 'patch', 'app')

        def done(out):
            with ctl.lock:
                ctl.busy = None
            text, tone = said(out)
            if text:
                ctl.say(text, tone)
            end()

        def failed(message):
            with ctl.lock:
                ctl.busy = None
            ctl.host.log(message)
            ctl.say(message, 'bad')
            end()
        jobs.run(work, done, failed, expected=(gamesetup.SetupError, launch.LaunchError, overlay.PatchError,
                                               patch.PatchFailed, xmlpatch.PatchError, OSError, ValueError) + expected)
        return None

    # --- the look ------------------------------------------------------------------------------------------
    def _scan(self, announce=False, picked=False, auto=None):
        """Look at everything again (a job: the firewall check takes a second or two, the server a few). announce:
        the Help bar walks through the steps and ends with the first thing still wrong (Check again, a pick);
        picked: shadPS4 was just picked (the saves folder follows it); auto: 'game' / 'saves' was put back to Auto
        in the Folders list (it takes what this look finds)."""
        ctl = self.ctl
        with ctl.lock:
            self._looks += 1
            look = self._looks
            self.checking = True
            emulator, host, game_dir, chosen = self.emulator, self.server['host'], ctl.game_dir, self.build
            custom_game = bool(self.custom.get('game'))
            announce = announce and not ctl.busy

        def step(n):
            if announce:
                ctl.say(STEPS[n], 'info', (n + 1) / (len(STEPS) + 1))

        def work():
            packs, cache = {}, patch_cache()

            def look_packs():           # latest.json, meanwhile (a pack look that fails keeps the last one)
                try:
                    packs['rows'] = pack_status(cache, game_dir)
                    packs['published'] = None if os.environ.get(patch.ART_ENV) else packdownload.published()
                except Exception as err:  # noqa: BLE001
                    ctl.host.log(f'The picture packs could not be looked at: {err}')

            def look_krav():            # Kravickas's GitHub, beside latest.json (each waits up to its own timeout)
                packs['krav'] = None if os.environ.get(patch.ART_ENV) else kravbuild.table()
            worker = threading.Thread(target=look_packs, daemon=True, name='packs-look')
            worker.start()
            krav = threading.Thread(target=look_krav, daemon=True, name='krav-look')
            krav.start()
            step(0)
            emus = gamesetup.find_emulators(near=gamesetup.around(game_dir, 2) if game_dir else ())
            if emulator and os.path.isfile(emulator):
                emu = emulator
                user = gamesetup.emu_user_dir(emu)
            elif emulator and boost.build_of(emulator) is not None:
                # one of the app's builds that is gone (Native v1's folder, removed in 1.00.0): the chosen build, here
                # or got at Play, with its data folder; never another shadPS4 found on this PC, whose own user folder
                # would look like lost saves and sign-in (1.00.0 report)
                emu = boost.here(chosen)
                user = gamesetup.emu_user_dir(emu) if emu else gamesetup.appdata_dir()   # the builds' data folder
            else:
                emu = emus[0] if emus else ''
                user = gamesetup.emu_user_dir(emu) if emu else ''
            build = gamesetup.emulator_build(emu) if emu else None
            step(1)
            # NHL 19 beside the folder set and beside shadPS4 too, not only in the folders shadPS4's config lists
            extra = ([os.path.dirname(game_dir)] if game_dir else []) + (gamesetup.around(emu) if emu else [])
            games = gamesetup.find_games(user, extra=extra) if user else []
            game = gamesetup.read_game(game_dir) if game_dir else None
            follow = None
            if not (game and game['ok']) and 'OVERTIME_GAME_DIR' not in os.environ and not custom_game:
                ok = [g for g in games if g['ok']]
                if ok:
                    follow, game = ok[0]['path'], ok[0]
            step(2)
            users = gamesetup.shadnet_users(user) if user else []
            log = gamesetup.shadnet_log(user) if user else None
            try:
                users_time = os.path.getmtime(os.path.join(user, 'users.json')) if user else None
            except OSError:
                users_time = None
            firewall = gamesetup.firewall_allows(emu) if emu else None
            step(3)
            answers = gamesetup.server_answers(host) if emu else (None, '')
            worker.join(15)
            krav.join(15)
            status = gamesetup.status(emu or None)
            return {
                'emulators': emus, 'emulator': emu, 'build': build, 'user_dir': user, 'games': games, 'game': game,
                'follow_game': follow, 'saves': gamesetup.save_dir(user) if user else '',
                'status': status, 'teams32': patch_ctl.installed_teams32(status),
                'overlay': overlay.status(follow or game_dir) if game and game['ok'] else None,
                'network': gamesetup.network_settings(user) if user else {},
                'users': users, 'log': log, 'users_time': users_time,
                'commit': gamesetup.commit_gb(), 'dmem': emusettings.dmem(user) if user else 0,
                'pad': gamesetup.pad_warning(log, (gamesetup.shadnet_player(user) or {}).get('user_id')) if user else '',
                'firewall': firewall, 'host': host, 'server': answers,
                'running': overlay.emulator_running(),
                'clean': gamesetup.load_clean(),
                'packs': packs.get('rows'), 'published': packs.get('published'),
                **({'krav': packs['krav']} if 'krav' in packs else {}),     # not read in time: the last look's stays
            }

        def done(found):
            with ctl.lock:
                if look != self._looks:
                    return              # a newer look runs: it tells
                self.found = found
                self.checking = False
                if found['packs'] is not None:
                    self.packs = found['packs']
                    self.boost_table = found.get('published')
                if 'krav' in found:
                    self.krav_table = found['krav']
                if not self.known_emulator() and found['emulator']:
                    self.emulator = found['emulator']   # found: remembered
                    self._remember()
            self._follow(found, picked, auto)
            self._defaults(found)
            self._first_assets(found)
            patch_ctl.offer_repatch(ctl, found.get('overlay'), found.get('running'))   # an older Overtime's patch
            if announce:
                text, tone = self._outcome()
                ctl.say(text, tone, 1)
            ctl.changed('setup', 'app', 'patch')

        def failed(message):
            with ctl.lock:
                if look == self._looks:
                    self.checking = False
            ctl.say(message, 'bad')
            ctl.changed('setup')
        ctl.changed('setup')
        jobs.run(work, done, failed)

    def _follow(self, found, picked, auto=None):
        """The game and saves folders follow shadPS4: NHL 19 found in its game folders when the folder set does not
        hold it; its saves folder when the one set is not there, or shadPS4 was just picked and no roster is open.
        A folder the player set in the Folders list is never overruled, nor OVERTIME_GAME_DIR and OVERTIME_SAVE_DIR
        (tests, the owner's runs). `auto` ('game' / 'saves', just put back to Auto) takes what was found."""
        c = self.ctl
        if c.busy:      # a job reads the folders: the next look (after it) follows
            return
        follow = found.get('follow_game')
        if auto == 'game' and not follow and 'OVERTIME_GAME_DIR' not in os.environ:
            ok = [g['path'] for g in found.get('games') or [] if g.get('ok')]
            follow = ok[0] if ok and os.path.normcase(ok[0]) != os.path.normcase(c.game_dir or '') else None
        if follow and not self.custom.get('game') and callable(getattr(c, 'set_game_dir', None)):
            c.host.log(f"NHL 19 found in {follow}: the game folder follows shadPS4.")
            c.set_game_dir(follow)
        saves, now = found.get('saves') or '', getattr(c, 'save_dir', None)
        if not saves or now is None or 'OVERTIME_SAVE_DIR' in os.environ or self.custom.get('saves'):
            return
        if not os.path.isdir(saves) and auto != 'saves':
            return
        if os.path.normcase(os.path.normpath(saves)) == os.path.normcase(os.path.normpath(now or '.')):
            return
        if auto == 'saves' or not os.path.isdir(now or '') or (picked and getattr(c, 'session', None) is None):
            if callable(getattr(c, 'set_save_dir', None)):
                c.host.log(f'Saves folder: {saves} (shadPS4\'s).')
                c.set_save_dir(saves)

    def _defaults(self, found=None):
        """Game settings without Patch, once a game is found (owner 2026-11-11, 0.90.2): Readbacks Precise and Readback
        linear images every time; PS4 Pro mode, Shader cache, Direct memory access, Frame rate Unlocked and Log "Write
        at once" off once per data folder (emusettings.apply_defaults, FIRST_DEFAULTS).
        While the game runs or a match is set up, the next look does it."""
        f = found if found is not None else (self.found or {})
        emu = self.known_emulator()
        user, game = f.get('user_dir') or (gamesetup.emu_user_dir(emu) if emu else ''), f.get('game') or {}
        if not user or not game.get('ok'):
            return
        key = os.path.normcase(os.path.abspath(user))
        first = key not in self.defaults_done
        try:
            wrote = emusettings.apply_defaults(user, first)
        except emusettings.SettingsError as err:
            self.ctl.host.log(f'Game settings not set now: {err}')
            return
        if first:
            with self.ctl.lock:
                self.defaults_done.append(key)
                self.defaults_done.append(UNLOCK_MOVE + key)    # a new folder starts Unlocked already
                self.defaults_done.append(LOGSYNC_MOVE + key)   # with "Write at once" off
                self.defaults_done.append(DMEM_MOVE + key)  # and without the 3500 DMem
                self._remember()
        if wrote:
            self.ctl.host.log(f"Game settings set without Patch: {', '.join(wrote)} ({user})")
        self._fps_move(user, key)
        self._logsync_move(user, key)
        self._dmem_move(user, key)

    def _dmem_move(self, user, key):
        """Once per data folder (2026-11-13, docs/notes/perf-ram.md): Additional DMem 3500, the first default of 0.90.2
        to 0.91.1, becomes 0 when the resolution is not 1440p. NHL 19 maps all the direct memory there is, so 3500 MB it
        does not need cost that much RAM commit. Another value stays (set by hand); 1440p keeps 3500 (its patch needs
        it), and a later switch to 1080p puts the value from before 1440p back as always. Refused while the game runs
        or a match is set up: the next look does it."""
        if DMEM_MOVE + key in self.defaults_done:
            return
        moved = False
        if self.resolution not in gamesetup.DMEM_FOR:
            try:
                moved = emusettings.dmem(user) == gamesetup.DMEM_1440
                if moved:
                    emusettings.save(user, {'General.' + gamesetup.DMEM_KEY: 0}, self.resolution)
            except emusettings.SettingsError as err:
                self.ctl.host.log(f'Additional DMem not moved to 0 now: {err}')
                return
        with self.ctl.lock:
            self.defaults_done.append(DMEM_MOVE + key)
            self._remember()
        if moved:
            self.ctl.host.log(f'Additional DMem is now 0 MB at {self.resolution}p, once ({user}): saves 3.5 GB of RAM commit.')

    def _fps_move(self, user, key):
        """Once per data folder (owner 2026-11-13: "make the app default into ... unlocked frame rate"): Frame rate 60
        (0.91.1's default) or 120 (0.91.0's, and 0.92.0's first build) becomes Unlocked. At 60 / 120 a frame that
        misses a tick waits a whole one (docs/notes/native-port.md); both builds carry Kravickas's fix of the Out of
        order flip IRQ race that 0.91.0 left Unlocked for. 1.00.0 (owner 2026-11-26: "make sure the unlimited FPS is
        selected by default by everyone, it drastically reduces lag overall") does it once more for every folder, and
        for any rate (a hand-set one too, and 60 or 120 picked since the first move). Picked again after this, a rate
        stays. Refused while the game runs or a match is set up: the next look does it."""
        if UNLOCK_MOVE + key in self.defaults_done:
            return
        try:
            was = emusettings.frame_rate(user)
            moved = was != 9999
            if moved:
                emusettings.save(user, {emusettings.FPS_ID: 9999}, self.resolution)
        except emusettings.SettingsError as err:
            self.ctl.host.log(f'Frame rate not moved to Unlocked now: {err}')
            return
        with self.ctl.lock:
            self.defaults_done.append(UNLOCK_MOVE + key)
            self._remember()
        if moved:
            self.ctl.host.log(f'Frame rate is now Unlocked (was {was} fps), once ({user}). Setup, Boost changes it.')

    def _logsync_move(self, user, key):
        """Once per data folder (owner 2026-11-13): Log "Write at once" (shadPS4's default, on) goes off: synchronous
        logging causes most of the long hitches (docs/notes/smooth-motion.md). Turned on again later it stays.
        Refused while the game runs or a match is set up: the next look does it."""
        if LOGSYNC_MOVE + key in self.defaults_done:
            return
        try:
            moved = emusettings.log_sync(user) is not False
            if moved:
                emusettings.save(user, {emusettings.LOG_SYNC_ID: False}, self.resolution)
        except emusettings.SettingsError as err:
            self.ctl.host.log(f'Log "Write at once" not turned off now: {err}')
            return
        with self.ctl.lock:
            self.defaults_done.append(LOGSYNC_MOVE + key)
            self._remember()
        if moved:
            self.ctl.host.log(f'Log "Write at once" is now off, once ({user}): fewer hitches. Game settings, Log turns it on.')

    def _first_assets(self, found):
        """A new install's first look that finds NHL 19 and the published packs (0.90.2, owner 2026-11-11): the team
        art, 3D jerseys and player photos it starts with switched on (controller: `first_assets`) download now, in turn,
        The mark goes only once nothing is left to fetch (all here, or switched off, or a failed pack's switch went off):
        offline or an app closed mid-download, the next look (or start) tries again; busy, once the job is over
        (_resume_later). 1.00.0 sets the mark once for every install too, with every Updated assets switch on
        (controller.full_migrate)."""
        c = self.ctl
        if not self.first_assets or self.packs is None or not (found.get('game') or {}).get('ok') \
                or not self.known_emulator():
            return
        rows = {r['name']: r for r in self.packs}
        names = {n for k in patch_ctl.PACK_KEYS for n in patch_ctl.ASSET_PACKS[k]}
        if any(rows.get(n, {}).get('state') == 'offline' for n in names):
            return
        with c.lock:
            self.asked.update(k for k in patch_ctl.PACK_KEYS if c.patch_want.get(k))   # assets_pending counts them now
        if c.busy:
            self._resume_later()        # the last roster opening at the start: no look follows its end
            return
        if not self._extras_wanted():
            with c.lock:
                self.first_assets = False
                c.remember(first_assets=False)
            return
        c.host.log('Downloading the Updated assets switched on: ' + ', '.join(self._extras_wanted()) + '.')
        self.first_started = True
        self._extras_next()

    def assets_pending(self):
        """The first-look downloads (_first_assets) are not done: a pack switched on is still to come. The question
        "Patch NHL 19 again?" waits for them (patch_ctl.offer_repatch), so one Patch puts everything in. Offline, or
        before the published packs are read, nothing is coming: not pending."""
        if not self.first_assets or not self.known_emulator() or self.packs is None:
            return False
        if self.dl is not None:
            return True
        rows = {r['name']: r for r in self.packs}
        return any(rows.get(n, {}).get('state') != 'offline' for n in self._extras_wanted())

    def _resume_later(self, limit=RESUME_WAIT):
        """The look that found NHL 19 found a job running too (the last roster opening at the app's start: not
        Setup's, so no look follows its end): resume_assets once nothing runs (at most `limit` seconds; then the next
        look or start). One waiter at a time."""
        c = self.ctl
        with c.lock:
            if self.resume_waiting:
                return
            self.resume_waiting = True

        def wait():
            try:
                end = time.monotonic() + limit
                while c.busy and time.monotonic() < end:
                    time.sleep(RESUME_POLL)
            finally:
                self.resume_waiting = False     # before the resume: busy again there, it waits anew
            self.resume_assets()
        threading.Thread(target=wait, daemon=True, name='first-assets-wait').start()

    def resume_assets(self):
        """_first_assets again for the look it skipped (_resume_later), unless a download chain started since (a Setup
        job's look did it): that chain's own end starts the next pack."""
        c = self.ctl
        with c.lock:
            go = self.first_assets and not self.first_started and self.dl is None and not c.busy and self.found
        if go:
            self._first_assets(self.found)

    def find_at_start(self):
        """At the app's start (rosters_ctl.start): with no shadPS4 picked yet, look for one (no network, no
        questions), so the app knows it from now on (app.emulator_known)."""
        if self.known_emulator():
            return

        def done(emus):
            with self.ctl.lock:
                if self.known_emulator() or not emus:
                    return
                self.emulator = emus[0]
                self._remember()
            self.ctl.changed('setup', 'app')
        jobs.run(gamesetup.find_emulators, done, lambda message: None)

    def _outcome(self):
        """The Help bar's line after a look: the first thing still wrong in its tone, else what to do next."""
        text, tone = self._outcome_line()
        with self.ctl.lock:
            lead, self.paired = self.paired, None      # said once, before the rest
        return (f'{lead} {text}', tone) if lead else (text, tone)

    def _outcome_line(self):
        f = self.found or {}
        if not self.known_emulator():
            return 'Press Find game and pick NHL 19 (its eboot.bin or PKG). No shadPS4 needed.', 'info'
        checks = self._checks(f, False)
        for tone in ('bad', 'caution'):
            bad = next((c for c in checks if c['tone'] == tone), None)
            if bad:
                return bad['text'], tone
        rosters = self.ctl.parts.get('rosters') if hasattr(self.ctl, 'parts') else None
        if rosters is not None and rosters.open_roster() is not None:
            return 'Everything is ready.', 'good'
        return 'shadPS4 and NHL 19 are ready. Now pick the roster you work on.', 'good'

    # --- buttons -------------------------------------------------------------------------------------------
    def setup_refresh(self):
        self._scan(announce=True)
        return {'ok': True}

    def setup_set_emulator(self, path):
        picked = (path or '').strip().strip('"')
        if picked.lower().endswith('.pkg') and os.path.isfile(picked):
            return self.setup_install_pkg(picked)
        game = _game_of(picked)
        by_hand = bool(picked) and not game      # shadPS4 itself picked (not found from the game)
        if game and self._wait():       # the game folder follows: not under a job that reads it
            return None
        if game:
            game = self._paired(game)
            # NHL 19 itself: the game folder is that one, and shadPS4 is the one the player runs (QtLauncher's
            # selected version, else the newest found where the emulator keeps its games)
            self.ctl.set_game_dir(game)
            found = gamesetup.find_emulators(near=gamesetup.around(game, 2))
            if not found and self.known_emulator():
                self._scan(announce=True, picked=True)     # the shadPS4 in use stays (the app's own, or one picked)
                return {'ok': True}
            if not found:
                # no shadPS4 on this PC: the app's own (owner 2026-11-10: players need not install one)
                return self._standalone('Found NHL 19. No shadPS4 on this PC, so Overtime gets its own...')
            picked = found[0]
        path = gamesetup.resolve_emulator(picked) if picked else ''
        if picked and not path:
            name = os.path.basename(picked.rstrip('\\/')) or picked
            text = (f'No shadPS4 found in {name}. Point Find game at NHL 19\'s eboot.bin or its PKG (Overtime gets '
                    f'shadPS4 by itself), or at {gamesetup.LAUNCHER_FILE} or {emufile.name()}.')
            self.ctl.say(text, 'bad')
            return {'error': text}
        with self.ctl.lock:
            self.emulator = path
            if by_hand:
                self.custom['emulator'] = True
            self._remember()
        if path:
            self.ctl.host.log(f'shadPS4: {path}')
        self._scan(announce=True, picked=True)
        return {'ok': True}

    def _paired(self, game):
        """The game folder to use for a pick (Find game, Folders): `game`, or after gamesetup.pairing the whole 1.60
        beside it (the NHL 19 PC port's `<game>-merged`) or its base with the update folder moved beside it
        (`<base>-patch`). A player 2026-12-12: the port takes the update as a folder, Overtime asked for a PKG. What
        happened is logged and said once with the look's outcome (self.paired); a move that fails is said instead."""
        c = self.ctl
        try:
            plan = gamesetup.pairing(game, c.game_dir)
        except OSError as err:
            c.host.log(f'Update folder not looked for beside {game}: {err}')
            return game
        if not plan:
            return game
        needed = gamesetup.APP_VER.lstrip('0')
        if plan[0] == 'keep':
            # the update alone, no single game for it: a game already in use stays; with none, the update folder is
            # kept for now and the next game picked pairs with it (pairing looks at the game in use)
            stay = c.game_dir if c.game_dir and not gamesetup.update_folder(gamefiles.roots(c.game_dir)[0]) else ''
            c.host.log(f'Update folder picked, no game paired: {game} ({plan[1]}); game {stay or game}.')
            note = f'{game} holds the update {needed} alone, and {plan[1]}. '
            note += (f'NHL 19 stays on {stay}. To pair them, press Find game and pick eboot.bin in the game\'s own '
                     'folder.' if stay else 'Press Find game again and pick eboot.bin in the game\'s own folder: the '
                     'update then moves beside it.')
            with c.lock:
                self.paired = note
            return stay or game
        if plan[0] == 'use':
            c.host.log(f'NHL 19 {needed} beside the picked game: {plan[1]} (picked {game}).')
            note = f'NHL 19 {needed} is in {plan[1]}, beside the folder you picked: Overtime uses that one.'
            use = plan[1]
        else:
            _, update, base = plan
            try:
                moved = gamesetup.pair_update(update, base)
            except gamesetup.SetupError as err:
                c.host.log(f'Update folder not paired: {err}')
                note = str(err)
                use = game
            else:
                c.host.log(f'Update folder paired: {update} -> {moved} (game {base}).')
                note = (f'Update {needed} from {update} is now in {moved}, beside the game, where shadPS4 looks for '
                        'it.')
                use = base
        with c.lock:
            self.paired = note
        return use

    def setup_set_game(self, path):
        if self._wait():
            return None
        self.ctl.set_game_dir(path)
        self._scan()
        return {'ok': True}

    # --- no shadPS4 on this PC: the app's own (owner 2026-11-10, docs/notes/standalone.md) ---------------------------
    def standalone(self):
        """True when NHL 19 plays on a build the app set up with no shadPS4 of the player's on this PC."""
        own = self.boost.get('emulator') or ''
        return self._boosted() and not os.path.isfile(own)

    def _build_label(self, build=None):
        return boost.BUILDS[boost.name_of(build or self.build)]['label']

    def _install_build(self, build=None):
        """boost.install of the chosen build with the card's progress (in a job)."""
        build = boost.name_of(build or self.build)
        with self.ctl.lock:
            self.boost_getting = self._build_label(build)
        return build, boost.install(build, patch_cache(), self._boost_progress)

    def _standalone(self, intro):
        """The chosen build as this PC's shadPS4 (boost.install), a job."""
        if self._wait():
            return None
        self.ctl.say(intro, 'info')

        def said(out):
            self._boost_applied(*out)
            return (f'NHL 19 plays on the {self._build_label(out[0])} build of shadPS4, which Overtime set up for you. '
                    'Sign in to ShadNet on the Multiplayer tab to play online.', 'good')
        self._job(f'Getting shadPS4 (the {self._build_label()} build) for NHL 19...', self._install_build, said,
                  expected=(boost.BoostError,), after=self._boost_done)
        return {'ok': True}

    def setup_install_pkg(self, path):
        """Find game picked a .pkg: install it (pkginstall.install, a job; the base beside the PKG, the update beside
        the game), the game folder follows, and with no shadPS4 on this PC the chosen build is set up in the same
        job. A game PKG brings its update along when the 1.60 one is in the same folder (pkginstall.add_update, owner
        2026-11-21: no second pick); without it the player is asked for it as before."""
        if self._wait():
            return None
        c = self.ctl
        with c.lock:
            self.pkg_update = None      # a new pick: the card's note on the last one goes
        game_dir, emu = c.game_dir, self.known_emulator()
        needed = gamesetup.APP_VER.lstrip('0')

        def progress(stage, done, total):
            part = min(1.0, done / total) if total else 0.0
            what = f'the update {needed} PKG' if stage == 'update' else 'the PKG'
            c.say('Downloading the PKG tool...' if stage == 'tool' else
                  f'Extracting {what}... {round(part * 100)} % of {_gigabytes(total)}', 'info', part)

        def work():
            # 1.05 B2: the update PKG picked first, the game PKG beside it: the game goes in first, then this update
            first = pkginstall.game_beside(path, game_dir)
            use, kind, game = pkginstall.install(first or path, game_dir, progress)
            c.set_game_dir(use, job=True)  # this job holds the busy flag
            picked, auto = game.get('app_ver'), None
            if kind == pkginstall.BASE and not game.get('ok'):
                use, game, auto = pkginstall.add_update(path, use, game, progress)
                if auto['installed']:
                    c.set_game_dir(use, job=True)  # the game's files now include the update folder
            got = None if emu else self._install_build()
            return use, kind, picked, game, auto, got

        def said(out):
            use, kind, picked, game, auto, got = out
            c.host.log(f"PKG installed: {path} -> {use} ({'update' if kind == pkginstall.UPDATE else 'game'}, "
                       f"version {picked})")
            if auto and auto['file']:
                c.host.log(f"Update PKG beside it: {auto['file']} -> "
                           + (f"installed, version {game.get('app_ver')}" if auto['installed'] else
                              f"not installed: {auto['error']}"))
            if got is not None:
                self._boost_applied(*got)
            also = f' shadPS4 (the {self._build_label(got[0])} build) is set up too.' if got is not None else ''
            version = (game.get('app_ver') or '').lstrip('0') or '?'
            note = self._pkg_note(auto)
            with c.lock:        # the card keeps what the update step met (the Help bar line is easy to miss)
                self.pkg_update = {'game': use, 'file': auto['file'] if auto['installed'] else None,
                                   'note': note} if auto and (auto['file'] or auto['others']) else None
            if game.get('ok'):
                came = f" Update {needed} came from {auto['file']}, found beside the game PKG." if auto and \
                    auto['installed'] else ''
                return f'NHL 19 {version} is ready in {use}.{came}{also}', 'good'
            if kind == pkginstall.BASE:
                return f'NHL 19 is in {use}.{also} {note}', 'caution'
            return (f'Update {version} is installed, but Overtime needs {needed}: pick that update PKG with Find '
                    f'game.{also}', 'caution')
        self._job(f'Installing {os.path.basename(path)}...', work, said,
                  expected=(pkginstall.PkgError, boost.BoostError), after=self._boost_done)
        return {'ok': True}

    @staticmethod
    def _pkg_note(auto):
        """While the update is still missing after a game PKG: what its own update step (pkginstall.add_update's dict)
        met in the PKG's folder, then the ask for the update PKG."""
        needed = gamesetup.APP_VER.lstrip('0')
        ask = f'press Find game again and pick the update {needed} PKG'
        if auto and auto['file'] and auto['error']:
            return f"The update {auto['file']} beside it did not install: {auto['error'].rstrip('.')}. Then {ask}."
        if auto and auto['file'] and auto['installed']:
            return f"The update {auto['file']} beside it went in, but NHL 19 is still not {needed}: {ask}."
        if auto and auto['others']:
            name, version = auto['others'][0]
            more = f" (and {len(auto['others']) - 1} more)" if len(auto['others']) > 1 else ''
            return f"{name} beside it is update {version.lstrip('0') or '?'}{more}, not {needed}. Now {ask}."
        return f'Now {ask}.'

    def _pkg_done(self, game):
        """The last game PKG's update step (pkg_update) when it was for this game folder, else None."""
        done = self.pkg_update
        path = (game or {}).get('path')
        if not done or not path:
            return None
        same = os.path.normcase(os.path.abspath(done['game'])) == os.path.normcase(os.path.abspath(path))
        return done if same else None

    def setup_pkg_source(self):
        webbrowser.open(pkginstall.SOURCE)
        return {'ok': True}

    def setup_set_server(self, host, nucleus_url=None):
        """The address for a LAN or private server; empty puts back the community server."""
        host, nucleus_url = (host or '').strip(), (nucleus_url or '').strip() or None
        server = dict(SERVER) if host in ('', SERVER['host']) and not nucleus_url else {'host': host,
                                                                                       'nucleus_url': nucleus_url}
        try:
            xmlpatch.build(server['host'], server['nucleus_url'])
        except xmlpatch.PatchError as err:
            text = self._server_refused(server['host'], err)
            self.server_error = text
            self.ctl.host.log(f'Server address refused: {err}')
            self.ctl.say(f'Server address refused. {text}', 'bad')
            self.ctl.changed('setup')
            return {'error': text}
        with self.ctl.lock:
            changed = server != self.server
            self.server, self.server_error = server, None
            self._remember()
        if changed:
            self.ctl.host.log(f"Server: {server['host']}")
            try:
                put = patch_ctl.refresh_network(self)   # a patched game takes it now: no Patch (owner, 2026-11-03)
            except (gamesetup.SetupError, OSError, ValueError) as err:
                self.ctl.host.log(f'The server was not put into the game: {err}')
                put = None
            name = 'The Overtime server is set again.' if server == SERVER else f"Server set to {server['host']}."
            if put:
                then = 'NHL 19 uses it from its next start.'
            elif gamesetup.load_manifest() is None:
                then = 'Patch the game to use it.'
            else:
                then = 'Patch the game again to use it.'
            self.ctl.say(f'{name} {then}', 'good')
            if put == 'written':
                self.ctl.changed('patch')
        self.ctl.changed('setup')
        return {'ok': True}

    @staticmethod
    def _server_refused(host, err):
        """Why an address does not go into the game, in player words (xmlpatch says it in its own)."""
        if not xmlpatch._HOST.match(host or '') or '--' in host:
            return 'Use letters, digits, dots and dashes only, like ot.puckpeak.com.'
        if len(host) > HOST_ROOM:
            return f'That address is too long: the game holds {HOST_ROOM} characters at most.'
        if 'Nucleus' in str(err) or 'slot' in str(err):
            return (f'That address is too long for the game\'s sign-in: use {LOGIN_ROOM} characters at most, '
                    'or the server\'s IP address.')
        return 'The game cannot take that address. Use the server\'s name or IP address.'

    def setup_patch(self):
        """The one click (patch_ctl.one_click: the Game patch tab's Patch is the same)."""
        return patch_ctl.one_click(self)

    def _seattle_ready(self, database):
        """Whether the roster the game starts from takes the 32-team switch (rosterupdate.seattle_ready): `database`
        (the default roster just built, or None to keep the one the overlay serves); none served is the stock roster,
        whose Seattle is empty. Without it New Season would crash with the switch on (ws8 run7a), so the patch then
        keeps 31 teams."""
        game_dir = self.ctl.game_dir
        raw = database
        if raw is None:
            state = overlay.status(game_dir)
            if 'database' in (state.get('layers') or {}):
                raw = overlay._current_database(game_dir, state)
        return raw is not None and rosterupdate.seattle_ready(tdb.Database.parse(raw, self.ctl.game.schema()))

    def _default_roster(self):
        """The verified default the exe carries (the bytes the in-game tests ran), unless Update was run in this
        app: then the default rebuilt from it, kept in the cache for later patches (defaultdb.pick). Without a
        verified default (a source run without the capture) it is built fresh, as before."""
        ctl = self.ctl
        from overtime_core import nhlcom
        from . import defaultdb, paths, update
        with ctl.lock:
            gathered, season, per32, offline = ctl.upd_gathered, ctl.upd_season, ctl.upd_per32, ctl.upd_offline
        g = gathered if gathered is not None and gathered.season == season else None
        rebuild = (lambda: patch.updated_default(ctl.game, g, per32, log=ctl.host.log)[0]) if g is not None else None
        database, came = defaultdb.pick(paths.app_dir('cache'), rebuild, season)
        self.default_came = came        # Patch's club logos ask where it came from (patch_ctl.clubart_roster)
        if database is not None:
            ctl.host.log({'update': 'Default roster: rebuilt from the Update tab\'s data (kept for later patches).',
                          'cache': 'Default roster: the one rebuilt after your last Update.',
                          'embedded': 'Default roster: the verified default this version ships.'}[came])
            return database
        client = nhlcom.Client(cache_dir=paths.app_dir('cache'))
        g = update.gather(client, season, paths.app_dir('cache'), fetch=update.fetch, offline=offline,
                          log=ctl.host.log)
        database, _rep = patch.updated_default(ctl.game, g, per32, log=ctl.host.log)
        return database

    def setup_unpatch(self):
        return patch_ctl.one_unpatch(self)

    def setup_verify(self, full=False):
        """Compare the game folder with the clean record (made at the first patch, or now)."""
        return patch_ctl.verify(self, full)

    def play_state(self):
        """The header's Play NHL 19 button (shell.app): {can, text, why, progress}. It can once a game is found and
        nothing else runs."""
        c = self.ctl
        if self.found is None:      # before the first look: the game and shadPS4 the app remembers
            game_ok = bool(c.game_dir and self.known_emulator())
        else:
            game_ok = bool((self.found.get('game') or {}).get('ok'))
        part = self.boost_part
        running = (self.play or {}).get('state') in ('starting', 'running') or self._launching
        if part is not None:
            return {'can': False, 'text': f'Getting {self.boost_getting or self._build_label()} {round(part * 100)}%',
                    'why': 'Downloading the shadPS4 build.', 'progress': part}
        if running:
            return {'can': False, 'text': 'NHL 19 is running', 'why': 'NHL 19 is running.', 'progress': None,
                    'running': True}       # 1.03 look: the page stills its moving background while the game runs
        if not game_ok:
            problem = ((self.found or {}).get('game') or {}).get('problem')
            why = f'NHL 19 cannot start: {problem}.' if problem else 'Find NHL 19 first: press Find game in Setup.'
            return {'can': False, 'text': 'Play NHL 19', 'why': why, 'progress': None}
        if c.busy:
            return {'can': False, 'text': 'Play NHL 19', 'why': waiting(c.busy), 'progress': None}
        return {'can': True, 'text': 'Play NHL 19', 'why': f'Starts NHL 19 on the {self._build_label()} build.',
                'progress': None}

    def _play_exe(self):
        """(exe to play on, build or None, why it is the player's own or '') without downloading. exe '' = the chosen
        build must download first."""
        current = self.known_emulator()
        own = current if current and boost.build_of(current) is None else (self.boost.get('emulator') or '')
        if own and os.path.isfile(own) and boost.own_portable(own) and not boost.crashing_exe(own):    # 1.04 G5
            return own, None, ('Your shadPS4 keeps its saves in its own user folder, so NHL 19 starts on it, not on the '
                               f'{self._build_label()} build.')
        build = self.build
        exe = boost.here(build)
        pub = self._published(build)
        if exe and pub is not None and pub.digest != self.boost['sha'].get(build) and build not in boost.UPDATABLE:
            exe = ''                    # a newer Overtime build is published: Play gets it first
        # Kravickas's newest GitHub build is taken only on Get newest (owner 2026-11-21): one that is here stays
        return exe, build, ''

    def setup_play(self):
        """Play NHL 19 (the header button, Game patch's Play): the chosen build, downloaded first when it is not here or
        a newer one is published (offline with it here: plays as it is); then patch_ctl.play (not patched: the
        Question first)."""
        if self._wait():
            return None
        if overlay.emulator_running():
            self.ctl.say('NHL 19 is already running.', 'caution')
            return {'error': 'NHL 19 is already running.'}
        exe, build, why = self._play_exe()
        if exe:
            if build is None:
                self._use_own(exe)
            else:
                self._use_build(build, exe)
            if why:
                self.ctl.say(why, 'caution')
            self._defaults()
            return patch_ctl.play(self)

        def said(out):
            self._boost_applied(*out)
            self._defaults()
            patch_ctl.play(self)
            return '', ''

        def work():
            try:
                return self._install_build(build)
            except boost.BoostError:
                old = boost.here(build)
                if old and self.boost['sha'].get(build):
                    return build, (old, self.boost['sha'][build])   # offline: the build here plays as it is
                raise
        self._job(f'Getting the {self._build_label(build)} build of shadPS4...', work, said,
                  expected=(boost.BoostError,), after=self._boost_done)
        self.ctl.changed('app')
        return {'ok': True}

    def _table_of(self, build):
        """Where `build` is published, as the last look read it: Kravickas's GitHub (kravbuild) or the release host
        (latest.json). None: it could not be read."""
        return self.krav_table if boost.name_of(build) == boost.KRAVICKAS else self.boost_table

    def _published(self, build):
        """The Release of `build`'s pack the last look found, or None."""
        return (self._table_of(build) or {}).get(boost.BUILDS[boost.name_of(build)]['pack'])

    def _use_own(self, exe):
        with self.ctl.lock:
            if not boost.same(self.emulator, exe):
                self.emulator = exe
                self._remember()

    def _use_build(self, build, exe):
        """`exe` (a build here) is the shadPS4 the app plays with; the player's own is kept."""
        with self.ctl.lock:
            current = self.known_emulator()
            if current and boost.build_of(current) is None:
                self.boost['emulator'] = current
            if not boost.same(self.emulator, exe):
                self.emulator = exe
                self.ctl.host.log(f'shadPS4: the {self._build_label(build)} build ({exe})')
            self._remember()

    def _pad_hint(self, emu):
        """The Help bar once a game started from Play plays as another user than the player's own (1.01 plan F3).
        True once said. Never raises."""
        try:
            user = gamesetup.emu_user_dir(emu)
            own = (gamesetup.shadnet_player(user) or {}).get('user_id')
            text = gamesetup.pad_warning(gamesetup.shadnet_log(user), own)
        except Exception:   # noqa: BLE001 (a hint must never stop the watch)
            return False
        if not text:
            return False
        self.ctl.host.log(f'Play: {text}')
        self.ctl.say(text, 'caution')
        return True

    def _watch_play(self, emu, proc):
        """Until NHL 19 closes: the emulator log for the first PLAY_WATCH_SECONDS (did the patch apply, is ShadNet
        signed in?), then only whether it still runs. Its exit ends 'running', so the Play button and the patch tab's
        "shadPS4 runs" come back (they stayed greyed after a game longer than the log window)."""
        end = time.monotonic() + PLAY_WATCH_SECONDS
        info, pad_told, own = None, False, True
        while True:
            time.sleep(5)
            reading = time.monotonic() < end
            if reading:
                info = launch.check(emu)
                pad_told = pad_told or self._pad_hint(emu)
            exited = proc.poll() is not None
            if exited and own and overlay.emulator_running():
                own = False     # 1.02: it ended while NHL 19 runs on (a launcher): its exit code is not the game's
            if not own:
                exited = not overlay.emulator_running()
            with self.ctl.lock:
                was = (self.play or {}).get('state')
                self.play = {'state': 'ended' if exited else 'running', 'pid': proc.pid, 'log': info}
                if exited:
                    self.ctl.patch_running = False
            if exited:
                self.ctl.changed('setup', 'patch', 'app')
                # 1.01 (plan C1): the log kept, a crash told and reported (reports on), the Linux / macOS first-run
                # report. Before 1.01 this looked up `ctl.multiplayer`, which the Controller never had (its parts
                # are in ctl.parts): no report ever went after Play, the first-run one on Linux included.
                mp = (getattr(self.ctl, 'parts', None) or {}).get('multiplayer')
                if mp is not None:
                    mp.after_game(emu, 'play', exit_code=getattr(proc, 'returncode', None) if own else None)
                return
            if reading or was != 'running':
                self.ctl.changed('setup', 'app')

    def setup_firewall(self):
        """Ask Windows (UAC) to let shadPS4 in; only ever on the player's click. Then waits (a job) until the rule
        is there, up to FIREWALL_WAIT seconds."""
        emu = self.known_emulator()
        if not emu or sys.platform != 'win32':
            self.ctl.say('Find NHL 19 first.', 'caution')
            return {'error': 'Find NHL 19 first.'}
        if (self.found or {}).get('firewall') is True:
            self.ctl.say('Windows already lets NHL 19 through.', 'good')
            return {'ok': True}
        if self._wait():
            return None
        import ctypes
        args = subprocess.list2cmdline(gamesetup.firewall_rule_args(emu))
        rc = ctypes.windll.shell32.ShellExecuteW(None, 'runas', 'netsh', args, None, 0)
        if rc <= 32:
            self.ctl.say('Windows did not add the rule (the question was answered No). Press Let it through... '
                         'again and answer Yes.', 'caution')
            return {'ok': False}

        def work():
            end = time.monotonic() + FIREWALL_WAIT
            while time.monotonic() < end:
                if gamesetup.firewall_allows(emu):
                    return True
                time.sleep(2)
            return False
        self._job('Letting NHL 19 through the firewall...', work,
                  lambda ok: ('Windows lets NHL 19 through now. Online games can connect.', 'good') if ok else
                  ('NHL 19 is not let through yet. Press Let it through... again and answer Yes when Windows asks.',
                   'caution'))
        return {'ok': True}

    def setup_emulator_page(self):
        """Kept for old pages: shadPS4 is no longer needed (the app sets up its own)."""
        webbrowser.open(gamesetup.EMULATOR_URL)
        self.ctl.say('Opened the shadPS4 QtLauncher page. Install it, download a version in it, then pick its folder.',
                     'info')
        return {'ok': True}

    # --- shadPS4 ---------------------------------------------------------------------------------------------------
    def known_emulator(self):
        """The shadPS4.exe picked (or found), when it is still there; '' before the first pick."""
        return self.emulator if self.emulator and os.path.isfile(self.emulator) else ''

    def pick_emulator(self, folder=False):
        """Find game: Windows' picker for shadPS4QtLauncher.exe, shadPS4.exe or NHL 19's eboot.bin (one button, owner
        2026-11-07), then as setup_set_emulator. `folder` picks a folder instead (kept for old pages). {type: true}
        in browser mode (no window to show it in: the page asks for the path instead)."""
        if self._wait():
            return None
        pick = getattr(self.ctl.host, 'pick', None)
        start = os.path.dirname(self.emulator) if self.emulator else ''
        path = (pick(True, start) if folder else pick(False, start, (FIND_KINDS,))) if pick else None
        if path is None:
            return {'type': True}
        if not path:
            return {'cancelled': True}
        return self.setup_set_emulator(path)

    # --- Folders: each one found, or set by hand (Change...), and back to found (Auto) ---------------------------------
    def _folder_now(self, key):
        f = self.found or {}
        emu = self.known_emulator()
        data = (gamesetup.emu_user_dir(emu) if emu else gamesetup.custom_data()) or f.get('user_dir') or ''
        return {'emulator': emu, 'game': self.ctl.game_dir or '', 'data': data,
                'saves': getattr(self.ctl, 'save_dir', '') or '',
                'cache': paths.chosen_cache_dir() or paths.default_cache_dir()}[key]

    def _boosted(self):
        emu = self.known_emulator()
        return boost.build_of(emu) is not None

    def folder_pick(self, key):
        """Change...: Windows' picker (a file for shadPS4, a folder for the rest), then folder_set. {type: true} in
        browser mode (the page asks for the path)."""
        if key not in FOLDERS:
            return {'error': f'no folder {key}'}
        if key == 'emulator':
            return self.pick_emulator()
        if self._wait():
            return None
        pick = getattr(self.ctl.host, 'pick', None)
        now = self._folder_now(key)
        path = pick(True, now if os.path.isdir(now) else os.path.dirname(now)) if pick else None
        if path is None:
            return {'type': True}
        if not path:
            return {'cancelled': True}
        return self.folder_set(key, path)

    def _check_folder(self, key, path):
        """(folder to use, None) or (None, why not) for a folder the player picked."""
        if key == 'game':
            game = _game_of(path) or path
            info = gamesetup.read_game(game) if os.path.isdir(game) else None
            if not info or info['title_id'] not in gamesetup.TITLE_IDS:
                return None, (f'No NHL 19 in {path}. Pick the game folder: the one holding eboot.bin and sce_sys.')
            return os.path.abspath(game), None
        if key == 'data':
            own = gamesetup.data_label()
            if not gamesetup.is_data_dir(path):
                return None, (f'No config.json in {path}. Pick shadPS4\'s data folder: "user" beside shadPS4, or '
                              f'{own}.')
            if not gamesetup.reachable_data_dir(path):
                return None, (f'shadPS4 cannot use {path}: it reads the "user" folder inside the folder it starts '
                              f'from, or {own}. Pick a folder named "user", or {own}.')
            if self._boosted() and os.path.normcase(os.path.abspath(path)) != os.path.normcase(
                    gamesetup.emu_user_dir(boost.exe_path())):
                return None, (f"Overtime's shadPS4 builds use {own}. To use another data folder, pick "
                              'your own shadPS4 with Find game first.')
            return os.path.abspath(path), None
        if key == 'cache':
            return self._check_cache(path)
        if not os.path.isdir(path):           # saves: the game's save folder, or a folder above it
            return None, f'{path} is not a folder.'
        title = gamesetup.active_title()      # shadPS4's Home folder, home, savedata or the game's folder itself
        for inner in (os.path.join(path, 'home', '1000', 'savedata', title), os.path.join(path, '1000', 'savedata', title),
                      os.path.join(path, title)):
            if os.path.isdir(inner):
                return os.path.abspath(inner), None
        return os.path.abspath(path), None

    def folder_set(self, key, path):
        """A folder of the Folders list set by hand: checked, remembered, never replaced by a look until Auto."""
        path = (path or '').strip().strip('"')
        if key == 'emulator':
            return self.setup_set_emulator(path)
        if key in ('game', 'saves') and self._wait():  # not under a job that reads them (before anything is kept)
            return None
        if key not in FOLDERS or not path:
            return {'error': 'Pick a folder.'}
        use, why = self._check_folder(key, path)
        if why:
            self.ctl.say(why, 'bad')
            return {'error': why}
        if key == 'cache':
            return self._cache_move(use)
        if key == 'game':
            use = self._paired(use)
        with self.ctl.lock:
            self.custom[key] = use if key == 'data' else True
            if key == 'data':
                gamesetup.set_custom_data(use)
            self._remember()
        self.ctl.host.log(f'{FOLDERS[key]} folder set by hand: {use}')
        if key == 'game':
            self.ctl.set_game_dir(use)
        elif key == 'saves':
            self.ctl.set_save_dir(use)
        self._scan(announce=True, picked=key == 'data')
        return {'ok': True}

    def folder_auto(self, key):
        """Auto: the folder is found again (shadPS4: the one QtLauncher selects, else the newest found)."""
        if key not in FOLDERS:
            return {'error': f'no folder {key}'}
        if key == 'cache':
            return self._cache_move(None)
        if key in ('game', 'saves') and self._wait():
            return None
        with self.ctl.lock:
            self.custom.pop(key, None)
            if key == 'data':
                gamesetup.set_custom_data('')
            if key == 'emulator':
                self.emulator = ''
            self._remember()
        self._scan(announce=True, picked=key in ('emulator', 'data'), auto=key if key in ('game', 'saves') else None)
        return {'ok': True}

    def _folders(self):
        """The Folders list: each row's path, whether the player set it, and whether it is all right."""
        rows = []
        for key, label in FOLDERS.items():
            path = self._folder_now(key)
            ok = {'emulator': bool(path), 'game': bool(((self.found or {}).get('game') or {}).get('ok')),
                  'data': gamesetup.is_data_dir(path), 'saves': os.path.isdir(path),
                  'cache': not self.custom.get('cache') or os.path.isdir(path)}[key]
            row = {'key': key, 'label': label, 'path': path, 'custom': bool(self.custom.get(key)), 'ok': ok}
            game = (self.found or {}).get('game') or {}
            if key == 'game' and not ok and path and game.get('problem'):
                # a folder that is there but has a problem is not "not found" (a found game still on 1.00: audit
                # 2026-12-07); the tag names the problem, its tooltip says it in full
                nhl = game.get('title_id') in gamesetup.TITLE_IDS
                row['tag'] = ('needs update' if nhl and game.get('app_ver') not in (None, gamesetup.APP_VER)
                              else 'not NHL 19' if game.get('title_id') and not nhl else 'not usable')
                row['why'] = game['problem']
            rows.append(row)
        return rows

    def _check_cache(self, path):
        """(folder to use, None) or (None, why not) for the cache folder the player picked: a folder of its own on a
        drive that is there (a picked folder that holds other files gets one inside it: cachemove.pick, since a later
        move takes every file of the cache folder), never inside the game, its update or mods folder, shadPS4's data or
        the saves (the game would see the files, or Patch and Unpatch would meet them), and one this program may write
        to."""
        path = os.path.abspath(path)
        if os.path.dirname(path) == path:
            return None, f'Pick a folder on {path}, not the drive itself: the cache puts its files in that folder.'
        if not os.path.isdir(os.path.dirname(path)):
            return None, f'{os.path.dirname(path)} is not there. Pick a folder on a drive this PC has.'
        if not cachemove.same(path, paths.default_cache_dir()):
            try:
                path = cachemove.pick(path)
            except cachemove.CacheMoveError as err:
                return None, str(err)
        game = self.ctl.game_dir
        keep_out = []
        if game:
            base, update = gamefiles.roots(game)
            keep_out += [(base, 'NHL 19'), (update, "NHL 19's update"), (gamefiles.mods_dir(game), "NHL 19's mods")]
        keep_out += [(self._folder_now('data'), "shadPS4's data"), (self._folder_now('saves'), 'the saves')]
        for folder, what in keep_out:
            if folder and (cachemove.inside(path, folder) or cachemove.inside(folder, path)):
                return None, f'Pick a folder outside {what} ({folder}): the cache must not mix with it.'
        try:
            os.makedirs(path, exist_ok=True)
            probe = os.path.join(path, '.overtime-write-test')
            with open(probe, 'wb') as f:
                f.write(b'ok')
            os.remove(probe)
        except OSError as err:
            return None, f'This program cannot write to {path} ({err}).'
        return path, None

    def _cache_move(self, dst):
        """Downloads and cache: Change... (`dst`) or Auto (None, the default folder). The files move in a job
        (cachemove: on another drive copied first, the setting changes once all are there, then the old ones go)."""
        if self._wait():
            return None
        c = self.ctl
        src, target = paths.cache_dir(), dst or paths.default_cache_dir()

        def switch():
            with c.lock:
                if dst:
                    self.custom['cache'] = dst
                else:
                    self.custom.pop('cache', None)
                self._remember()
            paths.set_cache_dir(dst)
            c.host.log(f'Downloads and cache: {target}')

        def progress(done, total):
            share = done / total if total else -1
            c.say(f'Moving the downloads and cache to {target}... {round(share * 100) if total else 0} %', 'info',
                  share)

        def work():
            return cachemove.move(src, target, switch, progress, log=c.host.log, default=paths.default_cache_dir())

        def said(out):
            if out.get('kept'):
                return (f"Downloads and cache: {target}. The files in {out['kept']} stay there: that folder may hold "
                        'files that are not the cache, so the program does not move them. Download the packs again, or '
                        'move them by hand.'), 'caution'
            if not out['files']:
                return f'Downloads and cache: {target}.', 'good'
            text = f"Downloads and cache moved to {target}: {out['files']} files, {out['bytes'] / 2**20:.0f} MB."
            if out['left']:
                text += f" {out['left']} old file(s) were in use and stay in {src}; they can be deleted."
            return text, 'good'
        return self._job('Moving the downloads and cache...', work, said, expected=(cachemove.CacheMoveError,))

    # --- Downloads: the picture packs --------------------------------------------------------------------------------
    def _pack_row(self, name):
        rows = self.packs if self.packs is not None else local_packs(patch_cache())
        return next((r for r in rows if r['name'] == name), None)

    def pack_download(self, name):
        """Download one pack into the cache (a job; the Help bar and its row show how far)."""
        if name not in PACKS:
            return {'error': 'Overtime Roster does not know this pack.'}
        return self._download([name])

    def packs_download_all(self):
        """Download every pack this PC lacks, or has an older version of (a job)."""
        with self.ctl.lock:
            rows = self.packs if self.packs is not None else local_packs(patch_cache())
            names = [r['name'] for r in rows if r['state'] in WANTED and r['name'] not in OPTIONAL]
        if not names:
            self.ctl.say('Every pack is downloaded already.', 'good')
            return None
        return self._download(names)

    def kits_download(self):
        return self.pack_download(KITS)

    def _download(self, names, busy=None, after_ok=None, not_got=None, then=None, switch=False):
        """A job downloading `names`. after_ok(): when all came, says the outcome. not_got(name): each that did not.
        then(): when the job is over."""
        c = self.ctl
        if not self.known_emulator():
            text = 'Find NHL 19 first: the packs go in when you patch the game.'
            c.say(text, 'caution')
            return {'error': text}
        if self._wait():
            return None
        titles = PACKS
        cache, game_dir = patch_cache(), c.game_dir
        with c.lock:
            self.dl = {'names': list(names), 'name': names[0], 'part': 0.0, 'share': 0.0, 'switch': switch, 'parts': {}}

        parts = {}      # the packs come down at the same time (packdownload.download): each one's share so far

        def progress(name, done, total):
            part = min(1.0, done / total) if total else 0.0
            with c.lock:
                parts[name] = part
                share = sum(parts.get(n, 0.0) for n in names) / len(names) if name in names else part
                self.dl = {'names': list(names), 'name': name, 'part': part, 'share': share, 'switch': switch,
                           'parts': dict(parts)}
            what = titles.get(name, (name,))[0] if len(names) == 1 else f'{len(names)} packs'
            c.say(f'Downloading {what}... {round((part if len(names) == 1 else share) * 100)} %', 'info', share)
            c.changed('setup', 'patch')

        def work():
            results = packdownload.download(names, cache, progress=progress, game_dir=game_dir,
                                            cancelled=lambda: self.dl_stop, dropped=self.dl_dropped.__contains__)
            return results, pack_status(cache, game_dir)

        def said(out):
            results, rows = out
            with c.lock:
                self.packs = rows
            for name, ok, message in results:
                c.host.log(f"{name}: {'downloaded' if ok else 'not downloaded'} ({message})")
                if not_got is not None and not ok:
                    not_got(name)
            if after_ok is not None and all(ok for _n, ok, _m in results):
                return after_ok()
            return self._summary(results, titles)

        def after():
            with c.lock:
                self.dl = None
            if then is not None:
                then()
        self.dl_stop = False
        self.dl_dropped = set()
        busy = busy or ('Downloading the picture packs...' if len(names) > 1 else
                        f'Downloading {titles.get(names[0], (names[0],))[0]}...')
        return self._job(busy, work, said, rescan=False, after=after)

    def _dl_part(self, names):
        """The share downloaded so far of the first of `names` in the pack download running now (0.0 before its first
        bytes); None when none of them is downloading."""
        dl = self.dl
        if dl is None or not self.ctl.busy:
            return None
        for n in names:
            if n in dl['names']:
                return (dl.get('parts') or {}).get(n, 0.0)
        return None

    @staticmethod
    def _summary(results, titles):
        failed = [(titles.get(n, (n,))[0], msg) for n, ok, msg in results if not ok]
        if not failed:
            if all(msg == 'Already downloaded.' for _n, _ok, msg in results):
                return 'Every pack is downloaded already.', 'good'
            got = ', '.join(titles.get(n, (n,))[0] for n, _ok, _m in results)
            return f'Downloaded: {got}. Patch the game again to put them in.', 'good'
        title, why = failed[0]
        more = f' ({len(failed) - 1} more not downloaded.)' if len(failed) > 1 else ''
        return f'{title}: {why}{more}', 'bad' if len(failed) == len(results) else 'caution'

    def pack_remove(self, name):
        """Asks first; Delete then takes the pack out of the cache (a job)."""
        c = self.ctl
        row = self._pack_row(name)
        title = PACKS.get(name, (name,))[0]
        if row is None or not row.get('removable'):
            c.say(f'{title}: nothing downloaded to delete.', 'info')
            return None
        if self._wait():
            return None
        size = _megabytes(row.get('local_size'))
        size = f' ({size})' if size else ''
        if name == KITS:
            question = ('Delete the downloaded kits?', [f'The {title} are taken off this PC{size}.',
                                                       'Patch the game again to take them out of NHL 19 too. You can '
                                                       'download them again any time.'],
                        [('Delete the kits', 'delete', 'danger'), ('Keep them', 'keep', 'plain')])
        else:
            question = (f'Delete "{title}"?', [f'The pack is taken off this PC{size}.',
                                               'Patch the game again to take it out of NHL 19 too. You can download '
                                               'it again any time.'],
                        [('Delete it', 'delete', 'danger'), ('Keep it', 'keep', 'plain')])
        c.shell.ask(*question, {'delete': lambda: self._remove(name, title)})
        return None

    def kits_remove(self):
        return self.pack_remove(KITS)

    def _remove(self, name, title):
        cache, game_dir = patch_cache(), self.ctl.game_dir

        def work():
            had = packdownload.remove(name, cache)
            return had, pack_status(cache, game_dir)

        def said(out):
            had, rows = out
            with self.ctl.lock:
                self.packs = rows
            if not had:
                return f'{title}: nothing downloaded to delete.', 'info'
            if any(name in names for names in patch_ctl.ASSET_PACKS.values()):
                self._extra_off(name)
            if name == KITS:
                return 'The kits are deleted. Patch the game again to take them out.', 'good'
            return f'{title} is deleted. Patch the game again to take it out.', 'good'
        return self._job(f'Deleting {title}...', work, said, expected=(packdownload.PackError,), rescan=False)

    # --- Boost performance: the shadPS4 build Play starts, Overtime Native or Kravickas (boost.py) ------------------
    def setup_boost_source(self, build=None):
        """A build's source code (GPL-2.0): Kravickas's button on the card, Overtime Native's link in the card's Info
        (0.92.0); none = the chosen one."""
        webbrowser.open(boost.BUILDS[boost.name_of(build or self.build)]['source'])
        return {'ok': True}

    def setup_boost(self, on=True):
        """The pre-0.90.2 name (Boost on/off), kept for old pages: on = Kravickas (what Boost was), off = the other
        build (Overtime Native v2 from 2026-11-16)."""
        return self.setup_build(boost.KRAVICKAS if on else boost.DEFAULT)

    def setup_build(self, name):
        """Overtime Native / Kravickas on the Boost performance card: remembered (it stays until another click), and
        when that build is here and shadPS4 is closed, the app plays with it from now on. Play downloads it when it is
        not."""
        if name not in boost.BUILDS:
            return {'error': f'no build {name}'}
        c = self.ctl
        with c.lock:
            self.build = name
            self._remember()
        exe, build, _why = self._play_exe()
        if exe and build and not overlay.emulator_running():
            self._use_build(build, exe)
            text = f'NHL 19 plays on the {self._build_label()} build of shadPS4.'
        else:
            text = f'{self._build_label()} chosen: Play NHL 19 gets it first.'
        c.say(text, 'good')
        c.changed('setup', 'app', 'patch')
        return {'ok': True}

    def setup_build_update(self):
        """Get newest on the Boost performance card: the published Kravickas build, now (a job). Only for
        boost.UPDATABLE (owner 2026-11-13): Overtime Native comes with Overtime's releases, and Play gets a new one by
        itself. Play never takes a newer Kravickas build when one is here (owner 2026-11-21): only this does."""
        c = self.ctl
        if self._wait():
            return None
        no = boost.refused(None)
        if self.build not in boost.UPDATABLE:
            no = f'{self._build_label()} comes with Overtime releases: Play NHL 19 gets a new one by itself.'
        if no:
            c.say(no, 'caution')
            return {'error': no}

        def said(out):
            build, got = out
            self._boost_applied(build, got)
            return f'The {self._build_label(build)} build of shadPS4 is up to date.', 'good'
        self._job(f'Getting the {self._build_label()} build of shadPS4...', self._install_build, said,
                  expected=(boost.BoostError,), after=self._boost_done)
        return {'ok': True}

    def _boost_progress(self, _name, done, total):
        c = self.ctl
        part = min(1.0, done / total) if total else 0.0
        with c.lock:
            self.boost_part = part
        c.say(f'Downloading the {self.boost_getting or self._build_label()} build... {round(part * 100)} %', 'info',
              part)
        c.changed('setup', 'app')

    def _boost_done(self):
        with self.ctl.lock:
            self.boost_part, self.boost_getting = None, ''

    def _boost_applied(self, build, got):
        """A build put in place (boost.install's (exe, sha)): remembered, and the shadPS4 the app plays with."""
        exe, sha = got
        with self.ctl.lock:
            self.boost['sha'][build] = sha
        self._use_build(build, exe)

    def online_boost(self, note=None):
        """Before every online Ready in a lobby (multiplayer_ctl): NHL 19 on what Play would start (_play_exe): the
        build chosen on the card, switched on or brought up to date with no click (owner 2026-11-08: "we just handle
        all things for him"), or the player's own portable shadPS4 as it is. Any build plays online from 0.99.0 (owner
        2026-11-22: the tag holds no exe sha, onlinetag); before, every lobby switched to boost.DEFAULT. Kravickas's
        build that is here plays as it is (its newest only on Get newest). Waits for a download. Returns what it did:
        'on', 'already', or why not ('none published', a refusal); the lobby compares the tags either way."""
        c = self.ctl
        exe, k, _why = self._play_exe()
        if k is None:                   # the player's own portable shadPS4
            return 'already'
        current = self.known_emulator()
        if exe and boost.build_of(current) == k:    # here, on, and nothing newer to get
            return 'already'
        pub = self._published(k)
        if not exe and pub is None:
            return 'none published'
        no = boost.refused(current, True)
        with c.lock:
            if not no and c.busy:
                no = waiting(c.busy)
            if not no and not exe:
                c.busy = f'Getting the {self._build_label(k)} build of shadPS4 for online play...'
                self.boost_getting = self._build_label(k)
        if no:
            c.host.log(f'Online: the {self._build_label(k)} build not switched on ({no})')
            return no
        if exe:                         # here and current: only switched on
            self._use_build(k, exe)
            return 'on'

        def progress(_name, done, total):
            part = min(1.0, done / total) if total else 0.0
            with c.lock:
                self.boost_part = part
            if note:
                note(f'Getting the {self._build_label(k)} build of shadPS4 for online play... {round(part * 100)} %')
            c.changed('setup', 'app')
        try:
            self._boost_applied(k, boost.install(k, patch_cache(), progress))
            return 'on'
        except (boost.BoostError, OSError, ValueError) as err:
            c.host.log(f'Online: the {self._build_label(k)} build did not download ({err})')
            return str(err) or 'download failed'
        finally:
            with c.lock:
                c.busy, self.boost_part, self.boost_getting = None, None, ''
            c.changed('setup', 'app')

    def _boost_card(self, emulator):
        """The Boost performance card: the build choice (the chosen one lit), what Play starts, Update."""
        c = self.ctl
        builds = []
        for b, info in boost.BUILDS.items():
            pub = self._published(b)
            here = bool(boost.here(b))
            builds.append({'id': b, 'label': info['label'], 'here': here, 'published': pub is not None,
                           'updatable': b in boost.UPDATABLE,
                           'newer': here and pub is not None and pub.digest != self.boost['sha'].get(b),
                           'size': _megabytes(pub.size) if pub else ''})
        cur = next(x for x in builds if x['id'] == self.build)
        label = cur['label']
        part = self.boost_part
        own, _build, why = self._play_exe() if self.found is not None else ('', None, '')
        if part is not None:
            text, tone = f'Downloading the {self.boost_getting or label} build... {round(part * 100)} %', 'info'
        elif why:
            text, tone = why, 'caution'
        elif cur['newer'] and cur['updatable']:
            text, tone = f'{label}: a newer build is out. Press Get newest to take it.', 'info'
        elif cur['newer']:
            text, tone = f'{label}: a newer build is out. Play NHL 19 gets it.', 'info'
        elif cur['here']:
            text, tone = f'{label}: ready. Play NHL 19 starts it.', 'good'
        elif cur['published']:
            size = f' ({cur["size"]})' if cur['size'] else ''
            text, tone = f'{label}: Play NHL 19 downloads it first{size}.', ''
        elif self.found is None:
            text, tone = 'Looking...', ''
        elif self._table_of(self.build) is None:
            text = (kravbuild.OFFLINE if self.build == boost.KRAVICKAS
                    else 'The Overtime server does not answer: check your internet connection.')
            tone = 'caution'
        elif self.build == boost.KRAVICKAS:
            text, tone = f'{label}: {kravbuild.NONE}', 'caution'
        else:
            text, tone = f'{label}: not available for download yet.', 'caution'
        news, upstream = self._emulator_news() if self.build == boost.KRAVICKAS else ('', '')
        return {'build': self.build, 'builds': builds, 'playing': boost.build_of(emulator) or '',
                'text': text, 'tone': tone, 'progress': part, 'can': not c.busy,
                'updatable': cur['updatable'],
                'can_update': cur['updatable'] and cur['published'] and not c.busy and part is None,
                'resolution': self.resolution, 'framerate': self._frame_rate(emulator), 'everywhere': self.replays60,
                'compute_off': self.compute_off,
                'news': '' if part is not None else news, 'upstream': upstream,
                'picture': self._picture(emulator) if boost.BUILDS[self.build].get('picture') else None}

    def _dlss_screen(self):
        """The screen's height when NHL 19 plays with DLSS (a Picture build, the DLSS upscaler, an RTX card), else None."""
        if not boost.BUILDS[self.build].get('picture'):
            return None
        emulator = self.known_emulator()
        user = gamesetup.emu_user_dir(emulator) if emulator else ''
        if not user or emusettings.value(user, 'GPU.upscaler') != 'dlss' or not self._gpu_info()['dlss']:
            return None
        return gpuinfo.screen_height()

    def _gpu_info(self):
        if self._gpu is None:
            self._gpu = gpuinfo.info()
        return self._gpu

    def _picture(self, emulator):
        """The Boost card's Picture block (Overtime Native v3): the card, the choices and the player's DLSS files."""
        gpu = self._gpu_info()
        user = gamesetup.emu_user_dir(emulator) if emulator else ''
        if user:
            chosen = emusettings.value(user, 'GPU.upscaler')
            fsr = emusettings.value(user, 'GPU.fsr_enabled')
            dlss5 = bool(emusettings.value(user, 'GPU.dlss_nr'))
        else:
            chosen, fsr, dlss5 = '', False, False
        upscaler = chosen if chosen in UPSCALERS else ('fsr1' if fsr else 'off')
        files = {k: bool(dlssfiles.here(k)) for k in DLSS_FILE_KINDS}
        offered = {k: self._dlss_offered(k) is not None for k in DLSS_FILE_KINDS}
        with self.ctl.lock:
            getting, part = self.dlss_getting, self.dlss_part
        screen = gpuinfo.screen_height() if upscaler == 'dlss' and gpu['dlss'] else None
        notes = []
        if upscaler == 'dlss' and not gpu['dlss']:
            notes.append('DLSS needs an NVIDIA RTX card: the game uses FSR 1 on this PC.')
        elif upscaler == 'dlss' and not files['dlss'] and getting != 'dlss':
            notes.append('DLSS needs nvngx_dlss.dll: press Download beside it, or add your own. Until then the game '
                         'uses FSR 1.' if offered['dlss'] else
                         'DLSS needs nvngx_dlss.dll: add your own, or the game uses FSR 1.')
        if dlss5 and not files['dlss5']:
            notes.append('DLSS 5 needs nvngx_dlssnr.dll: add your own, or DLSS 5 stays off.')
        if dlss5 and gpu['dlss5_compat'] and files['dlss5'] and not dlssfiles.downloaded('dlss5'):
            notes.append(f"On an RTX {gpu['rtx']} card DLSS 5 needs the compat build of nvngx_dlssnr.dll.")
        if upscaler == 'dlss' and gpu['dlss'] and screen and self.resolution > screen:
            notes.append(dlss_above(self.resolution, screen))
        framegen = self._framegen(user, gpu, getting, notes) if FRAME_GEN else None
        risky = (['DLSS 5'] if dlss5 else []) + (['frame generation'] if framegen and framegen['level'] else [])
        if risky:
            notes.append(risk_note(risky))
        return {'gpu': gpu['name'], 'rtx': gpu['rtx'], 'can_dlss': gpu['dlss'], 'can_dlss5': gpu['dlss5'],
                'dlss5_compat': gpu['dlss5_compat'], 'upscaler': upscaler,
                'upscalers': [{'id': k, 'label': v} for k, v in UPSCALERS.items()],
                'dlss5': dlss5, 'files': files, 'offered': offered, 'notes': notes, 'ready': bool(user),
                'framegen': framegen,
                'getting': getting, 'getting_label': FILE_LABELS.get(getting, ''),
                'progress': part, 'screen': screen or 0,
                'quality': dlss_quality(screen) if upscaler == 'dlss' and gpu['dlss'] else [],
                'resolution': self.resolution}

    def _framegen(self, user, gpu, getting, notes):
        """The Picture block's Frame generation row (v1.00.0): {can (the card runs it), why (when not), level (0 off,
        1..3 frames added), choices [{value, label, disabled, title}]: Off and 2x, 3x and 4x on RTX 50, here (the
        files), offered (by the Overtime server)}; what stops it goes in `notes`."""
        most = gpu.get('framegen_max', 0)
        level = 0
        if user and emusettings.value(user, 'GPU.frame_gen') == 'dlss':
            try:
                level = int(emusettings.value(user, 'GPU.frame_gen_frames') or 1)
            except (TypeError, ValueError):
                level = 1
            level = max(1, min(level, most or 1))      # the driver caps it the same way at the game's start
        here = dlssfiles.fg_here()
        offered = (self.boost_table or {}).get(dlssfiles.FG_PACK) is not None
        choices = []
        for value, label in FRAME_GEN_LEVELS.items():
            if value > max(most, 1):
                continue
            if not value:
                choices.append({'value': 0, 'label': label, 'title': 'No frame generation (the default)'})
                continue
            title = f"NVIDIA adds {value} frame{'s' if value > 1 else ''} after each one the game draws"
            if not most:
                title = FRAME_GEN_NEEDS
            elif not here:
                title += (': its files download from the Overtime server first' if offered else
                          ': the Overtime server does not offer its files now')
            choices.append({'value': value, 'label': label, 'title': title,
                            'disabled': not most or not (here or offered)})
        if level and not most:
            notes.append('Frame generation needs an NVIDIA RTX 40 or 50 card: it stays off on this PC.')
        elif level and not here and getting != 'fg':
            notes.append('Frame generation needs its files: press Download beside it, or it stays off.' if offered else
                         'Frame generation needs its files, and the Overtime server does not offer them now: it stays '
                         'off.')
        return {'can': most > 0, 'why': '' if most else FRAME_GEN_NEEDS, 'level': level, 'choices': choices,
                'here': here, 'offered': offered}

    def _dlss_offered(self, kind):
        """The Overtime server's DLSS file of `kind` (its packdownload Release, from the last look), or None: the
        server has none now (never uploaded, or taken off: owner 2026-11-22), or it did not answer."""
        return (self.boost_table or {}).get(dlssfiles.FILES[kind]['name'])

    def _dlss_download(self, kind):
        """True when switching on `kind` downloads its file first: an RTX card that can run it, no file here, and the
        Overtime server offers one."""
        can = self._gpu_info()['dlss' if kind == 'dlss' else 'dlss5']
        return bool(can) and not dlssfiles.here(kind) and self._dlss_offered(kind) is not None

    def _fetch_dlss(self, kind, save, always=False):
        """Download the DLSS file of `kind` ('fg': the frame generation files, v1.00.0) from the Overtime server in a
        job (the Help bar and the Picture block say how far), then save() -> {'ok'} / {'error'} stores the choice that
        needs it. `always`: also when the download failed (the upscaler: the game uses FSR 1 until the file is here, as
        with no file before)."""
        c, label = self.ctl, FILE_LABELS[kind]
        head = label[:1].upper() + label[1:]
        if self._wait():
            return {'error': waiting(c.busy)}
        table = self.boost_table

        def progress(_name, done, total):
            part = min(1.0, done / total) if total else 0.0
            with c.lock:
                self.dlss_part = part
            c.say(f'Downloading the {label}... {round(part * 100)} %', 'info', part)
            c.changed('setup')

        def work():
            with c.lock:
                self.dlss_getting, self.dlss_part = kind, 0.0
            try:
                kept = dlssfiles.fg_fetch(progress, table) if kind == 'fg' else dlssfiles.fetch(kind, progress, table)
            except dlssfiles.DlssFileError as err:
                if not always:
                    raise
                return str(err)
            c.host.log(f'{head} downloaded: {kept}')
            if kind == 'dlss':
                dlssfiles.place_beside(boost.exe_path(boost.NATIVE3))
            elif kind == 'fg':
                dlssfiles.fg_place_beside(boost.exe_path(boost.NATIVE3))
            return ''

        def said(why):
            out = save()
            if why:
                c.host.log(f'{head} not downloaded: {why}')
                return f'{head} not downloaded: {why}', 'caution'
            return ('', '') if out.get('ok') else (out.get('error') or '', 'caution')

        def after():
            with c.lock:
                self.dlss_getting, self.dlss_part = '', None
        self._job(f'Downloading the {label} from the Overtime server...', work, said,
                  expected=(dlssfiles.DlssFileError,), rescan=False, after=after)
        return {'ok': True, 'downloading': kind}

    def _save_picture(self, changes, said, warn=''):
        user = self._emu_user()
        if not user:
            return {'error': 'Find NHL 19 in Setup first.'}
        try:
            emusettings.save(user, changes, self.resolution)
        except emusettings.SettingsError as err:
            self.ctl.say(str(err), 'caution')
            return {'error': str(err)}
        except OSError as err:
            self.ctl.say(f'The picture setting was not saved: {err}', 'caution')
            return {'error': str(err)}
        self.ctl.host.log(said)
        self.ctl.say(f'{said}. NHL 19 uses it from its next start.{" " + warn if warn else ""}',
                     'caution' if warn else 'good')
        self.ctl.changed('setup')
        return {'ok': True}

    def setup_upscaler(self, value):
        """The Picture block's Upscaler (Overtime Native v3): Off, FSR 1 or DLSS, in the game's own config. The FSR switch
        follows (on for FSR 1), so the other builds keep the same choice where they can."""
        if value not in UPSCALERS:
            return {'error': f'no upscaler {value}'}
        changes, said = {'GPU.upscaler': value, 'GPU.fsr_enabled': value == 'fsr1'}, f'Upscaler: {UPSCALERS[value]}'
        warn = ''
        if value == 'dlss' and boost.BUILDS[self.build].get('picture') and self._gpu_info()['dlss']:
            screen = gpuinfo.screen_height()        # DLSS picked at a Resolution above the screen: it does not run there
            if screen and self.resolution > screen:
                warn = dlss_above(self.resolution, screen)
        if value == 'dlss' and self._dlss_download('dlss'):     # its file from the Overtime server first (0.99.0)
            return self._fetch_dlss('dlss', lambda: self._save_picture(changes, said, warn), always=True)
        return self._save_picture(changes, said, warn)

    def setup_dlss5(self, on):
        """The Picture block's DLSS 5 switch: on only with a DLSS 5 file here (its path goes in the config). Turned on
        with none, it downloads the Overtime server's first (0.99.0), else the player adds their own."""
        on = bool(on)
        if on and self._dlss_download('dlss5'):
            return self._fetch_dlss('dlss5', lambda: self.setup_dlss5(True))
        kept = dlssfiles.here('dlss5')
        if on and not kept:
            return {'error': 'Add your DLSS 5 file (nvngx_dlssnr.dll) first.'}
        return self._save_picture({'GPU.dlss_nr': on, 'GPU.dlss_nr_dll': kept if on else ''},
                                  f"DLSS 5: {'on' if on else 'off'}",
                                  f'It {PICTURE_RISK}: turn it off before online games.' if on else '')

    def setup_dlss_file(self, kind):
        """Add DLSS file / Add DLSS 5 file: Windows' picker, then the player's own file is copied into the app's folder
        (in place of the Overtime server's download). {type: true} in browser mode (the page asks for the path)."""
        if kind not in DLSS_FILE_KINDS:
            return {'error': f'no DLSS file {kind}'}
        label, name = DLSS_FILE_KINDS[kind]
        pick = getattr(self.ctl.host, 'pick', None)
        path = pick(False, '', (f'{label} ({name})',)) if pick else None
        if path is None:
            return {'type': True}
        if not path:
            return {'cancelled': True}
        return self.setup_dlss_file_set(kind, path)

    def setup_dlss_file_get(self, kind):
        """Download beside Add DLSS file: the Overtime server's copy now (after a first try that failed, or once the
        server offers one). The choice that needs it was saved already; it takes the file from NHL 19's next start."""
        if kind not in DLSS_FILE_KINDS:
            return {'error': f'no DLSS file {kind}'}
        label, name = DLSS_FILE_KINDS[kind]
        if dlssfiles.here(kind):
            return {'ok': True}
        if self._dlss_offered(kind) is None:
            text = f'The Overtime server does not offer {name} now. Add your own copy.'
            self.ctl.say(text, 'caution')
            return {'error': text}

        def saved():
            self.ctl.say(f'{label} downloaded. NHL 19 uses it from its next start.', 'good')
            self.ctl.changed('setup')
            return {'ok': True}
        return self._fetch_dlss(kind, saved)

    def setup_dlss_file_set(self, kind, path):
        """The DLSS file of `kind` from `path` (the picker's, or typed in browser mode)."""
        if kind not in DLSS_FILE_KINDS:
            return {'error': f'no DLSS file {kind}'}
        if self._wait():                # a download of it may be writing the same file
            return {'error': waiting(self.ctl.busy)}
        label = DLSS_FILE_KINDS[kind][0]
        try:
            kept = dlssfiles.add(kind, str(path or '').strip().strip('"'))
        except dlssfiles.DlssFileError as err:
            self.ctl.say(str(err), 'caution')
            return {'error': str(err)}
        if kind == 'dlss':
            dlssfiles.place_beside(boost.exe_path(boost.NATIVE3))
        else:
            user = self._emu_user()
            if user and emusettings.value(user, 'GPU.dlss_nr'):
                try:
                    emusettings.save(user, {'GPU.dlss_nr_dll': kept}, self.resolution)
                except (emusettings.SettingsError, OSError) as err:
                    self.ctl.host.log(f'DLSS 5 file path not saved: {err}')
        self.ctl.host.log(f'{label} added: {kept}')
        self.ctl.say(f'{label} added. Overtime keeps its own copy.', 'good')
        self.ctl.changed('setup')
        return {'ok': True}

    def setup_dlss_file_remove(self, kind):
        """Remove beside an added DLSS file: the app's copy goes (DLSS falls back to FSR 1, DLSS 5 goes off)."""
        if kind not in DLSS_FILE_KINDS:
            return {'error': f'no DLSS file {kind}'}
        if self._wait():
            return {'error': waiting(self.ctl.busy)}
        label = DLSS_FILE_KINDS[kind][0]
        try:
            dlssfiles.remove(kind, (boost.exe_path(boost.NATIVE3),) if kind == 'dlss' else ())
        except dlssfiles.DlssFileError as err:
            self.ctl.say(str(err), 'caution')
            return {'error': str(err)}
        if kind == 'dlss5':
            user = self._emu_user()
            if user and emusettings.value(user, 'GPU.dlss_nr'):
                try:
                    emusettings.save(user, {'GPU.dlss_nr': False, 'GPU.dlss_nr_dll': ''}, self.resolution)
                except (emusettings.SettingsError, OSError) as err:
                    self.ctl.host.log(f'DLSS 5 not switched off: {err}')
        self.ctl.host.log(f'{label} removed')
        self.ctl.say(f'{label} removed.', 'good')
        self.ctl.changed('setup')
        return {'ok': True}

    def setup_frame_gen(self, level):
        """The Picture block's Frame generation (v1.00.0): 0 off, 1..3 the frames NVIDIA adds after each one the game
        draws (2x..4x), up to what the card takes. Turned on with no files here, it downloads the Overtime server's
        first; the choice is saved once they are here (without them the game would only pay for the motion passes)."""
        if not FRAME_GEN:
            return {'error': 'Frame generation is not in this version of Overtime.'}
        try:
            level = int(level)
        except (TypeError, ValueError):
            return {'error': f'no frame generation level {level}'}
        if level not in FRAME_GEN_LEVELS:
            return {'error': f'no frame generation level {level}'}
        if not level:
            return self._save_picture({'GPU.frame_gen': 'off'}, 'Frame generation: off')
        most = self._gpu_info().get('framegen_max', 0)
        if level > most:
            text = (f'{FRAME_GEN_NEEDS}.' if not most else
                    f'{FRAME_GEN_LEVELS[level]} frame generation needs an NVIDIA RTX 50 card.')
            self.ctl.say(text, 'caution')
            return {'error': text}
        changes = {'GPU.frame_gen': 'dlss', 'GPU.frame_gen_frames': level}
        said = f'Frame generation: {FRAME_GEN_LEVELS[level]}'
        warn = f'It {PICTURE_RISK}: turn it off before online games.'
        if dlssfiles.fg_here():
            return self._save_picture(changes, said, warn)
        if (self.boost_table or {}).get(dlssfiles.FG_PACK) is None:
            text = f'The Overtime server does not offer the {dlssfiles.FG_LABEL} now. Try again later.'
            self.ctl.say(text, 'caution')
            return {'error': text}
        return self._fetch_dlss('fg', lambda: self._save_picture(changes, said, warn))

    def setup_frame_gen_get(self):
        """Download beside Frame generation: the Overtime server's files now (after a first try that failed)."""
        if not FRAME_GEN:
            return {'error': 'Frame generation is not in this version of Overtime.'}
        if dlssfiles.fg_here():
            return {'ok': True}
        if (self.boost_table or {}).get(dlssfiles.FG_PACK) is None:
            text = f'The Overtime server does not offer the {dlssfiles.FG_LABEL} now. Try again later.'
            self.ctl.say(text, 'caution')
            return {'error': text}

        def saved():
            self.ctl.say('Frame generation files downloaded. NHL 19 uses them from its next start.', 'good')
            self.ctl.changed('setup')
            return {'ok': True}
        return self._fetch_dlss('fg', saved)

    def setup_frame_gen_remove(self):
        """Remove beside Frame generation: the app's copy and the copies beside Overtime Native v3 go, and frame
        generation goes off."""
        if self._wait():
            return {'error': waiting(self.ctl.busy)}
        try:
            dlssfiles.fg_remove((boost.exe_path(boost.NATIVE3),))
        except dlssfiles.DlssFileError as err:
            self.ctl.say(str(err), 'caution')
            return {'error': str(err)}
        user = self._emu_user()
        if user and emusettings.value(user, 'GPU.frame_gen') == 'dlss':
            try:
                emusettings.save(user, {'GPU.frame_gen': 'off'}, self.resolution)
            except (emusettings.SettingsError, OSError) as err:
                self.ctl.host.log(f'Frame generation not switched off: {err}')
        self.ctl.host.log('Frame generation files removed')
        self.ctl.say('Frame generation files removed.', 'good')
        self.ctl.changed('setup')
        return {'ok': True}

    @staticmethod
    def _frame_rate(emulator):
        user = gamesetup.emu_user_dir(emulator) if emulator else ''
        return emusettings.frame_rate(user) if user else emusettings.FIRST_DEFAULTS[('GPU', 'vblank_frequency')]

    @staticmethod
    def _emulator_news():
        """(line, tooltip) about the newest Kravickas build on his GitHub (kravbuild's last read): the one Get newest
        takes (Play takes it only when no Kravickas build is here)."""
        news = kravbuild.info()
        if not news:
            return '', ''
        return (f"Newest on Kravickas's GitHub: {kravbuild.BRANCH} {news['commit']} ({news['date']}).",
                f"{news['tag']}: {news['page']}" if news['page'] else news['tag'])

    # --- Check my CPU (cpucheck.py; the page shows it in Multiplayer > Advanced) ----------------------------------------
    def _cpu_set(self, **changes):
        with self.ctl.lock:
            self.cpu = {**self.cpu, **changes}
        self.ctl.changed('setup')

    def cpu_check(self):
        """The Check my CPU button: the tool's pack downloaded (the first time), run, and its result judged. A job of
        its own, so the rest of the app stays free; refused while shadPS4 runs (the check keeps a core busy)."""
        c = self.ctl
        if overlay.emulator_running():
            no = 'Close NHL 19 first: the CPU check keeps one CPU core busy for about a minute.'
            self._cpu_set(error=no, note='')
            return {'error': no}
        with c.lock:
            if self.cpu['busy'] or self.cpu['sending']:
                return {'error': 'The CPU check runs already.'}
            self.cpu = {**self.cpu, 'busy': True, 'stage': 'download', 'part': 0.0, 'note': '', 'error': ''}
        c.changed('setup')

        def got(_name, done, total):
            self._cpu_set(stage='download', part=min(1.0, done / total) if total else 0.0)

        def work():
            exe = cpucheck.ensure(patch_cache(), got)
            self._cpu_set(stage='run', part=0.0)
            path, output = cpucheck.run(exe, progress=lambda part: self._cpu_set(part=part))
            return path, output, cpucheck.judge(path)

        def done(out):
            path, output, result = out
            self._cpu_set(**{**CPU_IDLE, 'result': result, 'zip': path, 'output': output})
            line, tone, _title = cpucheck.text(result)
            c.host.log(f"Check my CPU: {result['verdict']} ({result['cpu']}, {len(result['runs'])} core types)")
            c.say(f'CPU check: {line}', tone)

        def failed(message):
            self._cpu_set(busy=False, stage='', part=None, error=message)
            c.host.log(f'Check my CPU: {message}')
        jobs.run(work, done, failed, expected=(cpucheck.CheckError, packdownload.PackError, OSError, ValueError))
        return {'ok': True}

    def cpu_send(self):
        """Send the last check's result (the page asked first): a 'cpu' report with the result zip attached and the
        usual facts of this PC (crashreport.collect), to the server Setup uses."""
        c = self.ctl
        with c.lock:
            cpu = dict(self.cpu)
            if cpu['busy'] or cpu['sending']:
                return {'error': 'Wait for the CPU check to end.'}
            if cpu['result'] is None or not cpu['zip']:
                return {'error': 'Check the CPU first.'}
            self.cpu = {**self.cpu, 'sending': True, 'note': '', 'error': ''}
        c.changed('setup')
        emu, game_dir, base = self.known_emulator(), c.game_dir, f"https://{self.server['host']}"

        def work():
            with open(cpu['zip'], 'rb') as f:
                data = f.read()
            meta = {**crashreport.collect(emu, game_dir), **cpucheck.report_meta(cpu['result'])}
            body = crashreport.build('cpu', cpu['output'], meta, extra=crashreport.own_secrets(emu),
                                     attach=(os.path.basename(cpu['zip']), data))
            return crashreport.send(base, body)

        def done(rid):
            self._cpu_set(sending=False, note=f'Result sent (id {rid}). Thank you.')
            c.host.log(f'Check my CPU: result sent ({rid})')

        def failed(message):
            self._cpu_set(sending=False, error=message)
        jobs.run(work, done, failed, expected=(crashreport.ReportError, OSError, ValueError))
        return {'ok': True}

    def _cpu_card(self):
        """The CPU line (Multiplayer > Advanced): this PC's CPU, the check's state or verdict, what the buttons do."""
        s = self.cpu
        pub = (self.boost_table or {}).get(cpucheck.PACK)
        here = os.path.isfile(cpucheck.tool_exe())
        title = ''
        if s['busy']:
            pct = round((s['part'] or 0) * 100)
            text, tone = ((f'Downloading the CPU check... {pct} %', 'info') if s['stage'] == 'download' else
                          (f'Checking... {pct} % (about a minute; a CPU with two core types takes two)', 'info'))
        elif s['result'] is not None:
            text, tone, title = cpucheck.text(s['result'])
        elif pub is not None or here:
            text, tone = 'Not checked. The check takes about a minute; it sends nothing by itself.', ''
        elif self.found is None:
            text, tone = 'Looking...', ''
        elif self.boost_table is None:
            text, tone = 'The Overtime server does not answer: check your internet connection.', 'caution'
        else:
            text, tone = 'The CPU check is not available for download yet.', 'caution'
        free = not s['busy'] and not s['sending']
        full = gamesetup.cpu_name()
        name = ' '.join(re.sub(r'\((?:R|TM|tm)\)|\bCPU\b|@.*$|\b\d+-Core\b|\bProcessor\b', ' ', full).split())
        return {'name': name, 'full_name': full, 'text': text, 'tone': tone, 'title': title, 'busy': s['busy'],
                'sending': s['sending'], 'note': s['note'], 'error': s['error'],
                'can_check': free and (pub is not None or here), 'can_send': free and s['result'] is not None}

    def setup_resolution(self, value):
        """The Resolution choice (Boost performance card): 1080 (the game's own) or one of Kravickas's blocks, 720, 1440,
        2160, 2880 or 4320 (xmlpatch.RESOLUTIONS; 1440 and up with their Additional DMem, gamesetup.DMEM_FOR). A patched
        game takes it now, or at its next Play while shadPS4 runs; no Patch."""
        try:
            value = int(value or 0)
        except (TypeError, ValueError):
            value = 1080
        value = value if value in xmlpatch.RESOLUTIONS else 1080
        with self.ctl.lock:
            changed = value != self.resolution
            self.resolution = value
            self._remember()
        if not changed:
            return {'ok': True}
        self.ctl.host.log(f'Resolution: {value}p')
        try:
            put = patch_ctl.refresh_network(self)
        except (gamesetup.SetupError, OSError, ValueError) as err:
            self.ctl.host.log(f'The resolution was not put into the game: {err}')
            put = None
        if put in ('written', 'later', 'same'):
            then = 'NHL 19 uses it from its next start.'
        elif gamesetup.load_manifest() is None:
            then = 'Patch the game to use it.'
        else:
            then = 'Patch the game again to use it.'
        note = ' (8K, the newest: it may not run on every PC)' if value == 4320 else ''
        screen = self._dlss_screen()
        above = bool(screen) and value > screen
        if above:
            then += (f' DLSS does not run at this size: the picture is bigger than your screen ({screen} px high), so '
                     'the game uses FSR 1.')
        self.ctl.say(f'Resolution set to {value}p{note}. {then}'.strip(), 'caution' if above else 'good')
        self.ctl.changed('setup')
        return {'ok': True}

    def setup_framerate(self, value):
        """The Frame rate choice under Resolution (owner 2026-11-12, 0.91.0): 60, 120 or Unlocked (9999), shadPS4's vblank
        in the game's own config file; with Apply everywhere on (setup_everywhere) replays, celebrations, cutscenes and
        menus follow it too. No Patch."""
        user = self._emu_user()
        if not user:
            return {'error': 'Find NHL 19 in Setup first.'}
        try:
            emusettings.save(user, {emusettings.FPS_ID: value}, self.resolution)
        except emusettings.SettingsError as err:
            self.ctl.say(str(err), 'caution')
            return {'error': str(err)}
        except OSError as err:
            self.ctl.say(f'The frame rate was not saved: {err}', 'caution')
            return {'error': str(err)}
        shown = next(o['label'] for o in emusettings.BY_ID[emusettings.FPS_ID]['options'] if str(o['value']) == str(value))
        self.ctl.host.log(f'Frame rate: {shown}')
        self.ctl.say(f'Frame rate set to {shown}. NHL 19 uses it from its next start.', 'good')
        self.ctl.changed('setup')
        return {'ok': True}

    def setup_everywhere(self, on):
        """Apply everywhere, right of Frame rate (owner 2026-11-13, 0.91.1; on by default from 0.92.0, when both builds got
        Kravickas's fix of the Out of order flip IRQ race): on, Kravickas's 60 FPS replays block is enabled and replays,
        celebrations, cutscenes and menus follow the frame rate; off, the patch file keeps it disabled and they keep the
        game's own pace. Each player's own (xmlpatch.LOCAL_ONLY_TITLES). Like Resolution: a patched game
        takes it now, or at its next Play while shadPS4 runs; no Patch."""
        on = bool(on)
        with self.ctl.lock:
            changed = on != self.replays60
            self.replays60 = on
            self._remember()
        if not changed:
            return {'ok': True}
        self.ctl.host.log(f"Apply everywhere: {'on' if on else 'off'}")
        try:
            put = patch_ctl.refresh_network(self)
        except (gamesetup.SetupError, OSError, ValueError) as err:
            self.ctl.host.log(f'Apply everywhere was not put into the game: {err}')
            put = None
        if put in ('written', 'later', 'same'):
            then = 'NHL 19 uses it from its next start.'
        elif gamesetup.load_manifest() is None:
            then = 'Patch the game to use it.'
        else:
            then = 'Patch the game again to use it.'
        if on:
            self.ctl.say(f'Apply everywhere on: replays, cutscenes and menus follow the frame rate. {then}', 'good')
        else:
            self.ctl.say(f"Apply everywhere off: replays, cutscenes and menus keep the game's own pace. {then}", 'good')
        self.ctl.changed('setup')
        return {'ok': True}

    def setup_compute(self, on):
        """Compute off, beside Resolution (Kravickas 2026-11-22): on, Kravickas's Compute features off block is enabled
        (ren_compute_enabled false: cloth physics, compute blend shapes and the dynamic mesh output off, a slight speed
        gain); off (the default), the game's own. Each player's own (xmlpatch.LOCAL_ONLY_TITLES) and offline only: an
        app-lobby match leaves it out (xmlpatch.OFFLINE_ONLY_TITLES, owner 2026-11-23). Like Resolution: a patched game
        takes it now, or at its next Play while shadPS4 runs; no Patch."""
        on = bool(on)
        with self.ctl.lock:
            changed = on != self.compute_off
            self.compute_off = on
            self._remember()
        if not changed:
            return {'ok': True}
        self.ctl.host.log(f"Compute off: {'on' if on else 'off'}")
        try:
            put = patch_ctl.refresh_network(self)
        except (gamesetup.SetupError, OSError, ValueError) as err:
            self.ctl.host.log(f'Compute off was not put into the game: {err}')
            put = None
        if put in ('written', 'later', 'same'):
            then = 'NHL 19 uses it from its next start.'
        elif gamesetup.load_manifest() is None:
            then = 'Patch the game to use it.'
        else:
            then = 'Patch the game again to use it.'
        if on:
            self.ctl.say(f"Compute off: cloth physics and compute blend shapes are off, offline only (app lobby "
                         f"matches play with the game's own). {then}", 'good')
        else:
            self.ctl.say(f"Compute on: the game's own compute features are back. {then}", 'good')
        self.ctl.changed('setup')
        return {'ok': True}

    # --- Game settings, Controllers, Keyboard (Boost card; emusettings.py, emuinput.py) ----------------------------
    def risky_picture(self):
        """The Picture options turned on that can crash the game, by name (DLSS 5, frame generation), when NHL 19
        plays on a Picture build (Overtime Native v3); [] otherwise. Multiplayer's checks warn with it."""
        if not boost.BUILDS[self.build].get('picture'):
            return []
        user = self._emu_user()
        if not user:
            return []
        on = ['DLSS 5'] if emusettings.value(user, 'GPU.dlss_nr') else []
        if FRAME_GEN and emusettings.value(user, 'GPU.frame_gen') == 'dlss':
            on.append('frame generation')
        return on

    def _emu_user(self):
        emu = self.known_emulator()
        return gamesetup.emu_user_dir(emu) if emu else ''

    def emu_settings(self):
        """The Game settings view: shadPS4's per-game settings for NHL 19 with their values and locks."""
        user = self._emu_user()
        if not user:
            return {'error': 'Find NHL 19 in Setup first.'}
        return emusettings.view(user, self.resolution)

    def emu_settings_save(self, changes):
        """Save and Apply: the changed fields into the game's config file. Returns the view again, or {'error'}."""
        user = self._emu_user()
        if not user:
            return {'error': 'Find NHL 19 in Setup first.'}
        try:
            done = emusettings.save(user, changes, self.resolution)
        except emusettings.SettingsError as err:
            return {'error': str(err)}
        except OSError as err:
            return {'error': f'The settings were not saved: {err}'}
        if emusettings.DISPLAY_ID in done:
            with self.ctl.lock:
                self._remember()
        self.ctl.host.log(f"Game settings saved: {', '.join(done)}")
        self.ctl.say('Game settings saved. NHL 19 uses them from its next start.', 'good')
        return {'ok': True, **emusettings.view(user, self.resolution)}

    def emu_input(self, kind):
        """The Controllers ('pad') or Keyboard ('keys') view: the bindings of the input file shadPS4 uses."""
        user = self._emu_user()
        if not user:
            return {'error': 'Find NHL 19 in Setup first.'}
        try:
            return emuinput.view(user, kind)
        except emuinput.InputError as err:
            return {'error': str(err)}

    def emu_input_save(self, kind, model):
        """Save the Controllers or Keyboard view into the input file; the rest of the file stays as it is."""
        user = self._emu_user()
        if not user:
            return {'error': 'Find NHL 19 in Setup first.'}
        try:
            path = emuinput.save(user, kind, model)
        except emuinput.InputError as err:
            return {'error': str(err)}
        except OSError as err:
            return {'error': f'Not saved: {err}'}
        what = 'Controller' if kind == 'pad' else 'Keyboard'
        self.ctl.host.log(f'{what} bindings saved: {path}')
        then = ('Press F8 in NHL 19 to use them now.' if overlay.emulator_running()
                else 'NHL 19 uses them from its next start.')
        self.ctl.say(f'{what} bindings saved. {then}', 'good')
        return {'ok': True, **emuinput.view(user, kind)}

    # --- Updated assets: a switch per pack, as in Legacy (v0.70.0: the team art, photos and 3D jerseys too) -----------
    def _extra_off(self, name):
        """A pack did not come (or was deleted): every switch that needs it and has nothing else to use goes off."""
        c = self.ctl
        found = patch_ctl.packs_here(patch_cache())
        with c.lock:
            for key, names in patch_ctl.ASSET_PACKS.items():
                if name in names and patch_ctl.why(dict(c.patch_want, **{key: True}), key, found) is not None:
                    c.patch_want[key] = False
                    self.asked.discard(key)
            c.remember(patch=dict(c.patch_want))

    def _extras_running(self):
        return self.dl is not None and bool(self.dl.get('switch') or self.dl['names'][0] in OPTIONAL)

    def pack_switch(self, key, on):
        """One asset switch: on downloads its packs when they are not here, in turn with the others switched on; off
        stops its download and keeps what is on this PC. The next Patch puts the pack in or takes it out."""
        c = self.ctl
        names = patch_ctl.ASSET_PACKS.get(key)
        if names is None:
            return {'error': 'Overtime Roster does not know this pack.'}
        with c.lock:
            want = dict(c.patch_want, **{key: True})
            taken = bool(c.busy) and not self._extras_running()
        no = patch_ctl.why(want, key, patch_ctl.packs_here(patch_cache()), missing_ok=True) if on else None
        if on and not no and not self.known_emulator():
            no = 'Find NHL 19 first: the packs go in when you patch the game.'
        if taken or no:
            c.say(no or waiting(c.busy), 'caution')
            c.changed('patch')  # the switch goes back
            return None
        with c.lock:
            c.patch_want[key] = bool(on)
            c.remember(patch=dict(c.patch_want))
            (self.asked.add if on else self.asked.discard)(key)
            dl = self.dl        # the packs come down together: a pack no switch on needs any more stops, the rest go on
            if not on and dl is not None:
                for n in names:
                    if n in dl['names'] and not any(c.patch_want.get(k) for k, v in patch_ctl.ASSET_PACKS.items()
                                                    if n in v):
                        self.dl_dropped.add(n)
        c.changed('patch')
        if on and self._extras_wanted():
            return self._extras_next()
        if on:
            c.say('Switched on. Press Patch to put it in the game.', 'good')
        return None

    def _extras_wanted(self):
        """The packs of the asset switches that are on (and can be) and are not here, in the page's order."""
        with self.ctl.lock:
            rows = {r['name']: r for r in (self.packs if self.packs is not None else local_packs(patch_cache()))}
            want = dict(self.ctl.patch_want)
        found = patch_ctl.packs_here(patch_cache())
        out = []
        for key, names in patch_ctl.ASSET_PACKS.items():
            if not want.get(key) or patch_ctl.why(want, key, found, missing_ok=True):
                continue
            if key in patch_ctl.PACK_KEYS and key not in self.asked:
                continue        # switched on before (or by Download): no download the player did not ask for now
            out += [n for n in names if n not in out and rows.get(n, {}).get('state') in WANTED]
        return out

    def _extras_next(self, tried=()):
        """Download the next pack switched on and not here; a job that runs already picks it up when it ends. A pack
        that was tried and is still not here turns its switch off (the job failed): no second try by itself."""
        names = []
        for name in self._extras_wanted():
            if name in tried:
                self._extra_off(name)
            else:
                names.append(name)
        if not names or self.ctl.busy:
            self.ctl.changed('patch')
            return None
        name, title = names[0], PACKS[names[0]][0]

        def got():
            return f'{title} downloaded. Press Patch to put it in the game.', 'good'
        return self._download([name], busy=f'Downloading {title}...', after_ok=got, not_got=self._extra_off,
                              then=lambda: self._extras_next((*tried, name)), switch=True)

    @staticmethod
    def _asset_row(rows, names, found, key):
        """One switch's packs as one pack row: here when the switch can use what is here (the team art needs one of
        its looks packs), else what is left to do, with the size of what it downloads."""
        rs = [rows.get(n, {'name': n, 'state': 'missing'}) for n in names]
        rs = [r for r in rs if r['state'] != 'not_served'] or rs
        usable = patch_ctl.why({'art': True, 'roster': True, key: True}, key, found) is None
        newer = [r for r in rs if r['state'] == 'newer']
        todo = [r for r in rs if r['state'] in WANTED]
        if usable:
            state = 'newer' if newer else 'here'
        else:
            state = next((s for s in ('offline', 'missing') if any(r['state'] == s for r in rs)), rs[0]['state'])
        size = sum(r.get('size') or 0 for r in todo) if state != 'here' else sum(r.get('local_size') or 0 for r in rs)
        first = next((r for r in rs if r['state'] == state), rs[0])
        return {'name': names[0], 'state': state, 'size': size, 'local_size': sum(r.get('local_size') or 0 for r in rs),
                'removable': len(names) == 1 and bool(first.get('removable')), 'text': first.get('text', ''),
                'title': first.get('title')}

    def extra_card(self, emulator, want, picked, now, patched, keys=None):
        """The asset switches (Game patch, Updated assets): one row per switch with its download state. `keys`: the
        switches (default: the jersey and ice packs, v0.30's More jerseys and ice card)."""
        c = self.ctl
        rows = {r['name']: r for r in (self.packs if self.packs is not None else local_packs(patch_cache()))}
        found = patch_ctl.packs_here(patch_cache())
        out = []
        busy = bool(c.busy) and not self._extras_running()
        titles = {key: (title, sub) for key, title, sub, _info in patch_ctl.LAYERS}
        infos = {key: info for key, _title, _sub, info in patch_ctl.LAYERS}
        for key in (keys or patch_ctl.EXTRA_KEYS):
            names = patch_ctl.ASSET_PACKS[key]
            r = self._asset_row(rows, names, found, key)
            title, sub = patch_ctl.EXTRA_TITLES.get(key) or titles[key]
            size = _megabytes(r['size'] or r['local_size'])
            state, wanted = r['state'], bool(want.get(key))
            row = {'key': key, 'name': names[0], 'title': title, 'sub': sub, 'size': size, 'on': wanted,
                   'progress': None, 'tag': None, 'tone': '', 'quiet': False,
                   'info': {'title': title, 'text': infos.get(key) or patch_ctl.EXTRA_INFOS.get(key) or sub},
                   'can_remove': bool(r.get('removable')) and not c.busy, 'can_update': False}
            part = self._dl_part(names)
            if part is not None:
                row.update(tone='info', progress=part, text=f"Downloading... {round(part * 100)} %"
                                                            f"{f' of {size}' if size else ''}")
            elif wanted and state in WANTED and self._extras_running():
                row['text'] = 'Waiting for its turn...'
            elif state == 'here' or state == 'newer':
                row.update(text=f'Downloaded ({size}).' if size else 'Downloaded.', quiet=True)
                if state == 'newer':
                    row.update(text='A newer version is out.', quiet=False,
                               can_update=bool(emulator) and not c.busy)
                if patched:
                    on, there = bool(picked.get(key)), bool(now.get(key))
                    row['tag'] = {'text': 'In the game', 'tone': 'good'} if on and there else \
                        {'text': 'Patch to add', 'tone': 'caution'} if on else \
                        {'text': 'Patch to take away', 'tone': 'caution'} if there else None
                if not wanted and state == 'here':
                    row['text'] = f'Off. Kept on this PC{f" ({size})" if size else ""}.'
            elif state == 'offline':
                row['text'] = 'The Overtime server does not answer: check your internet connection.'
            elif state == 'missing' and wanted:
                row['text'] = 'Not downloaded yet. Switch it off and on to try again.'
            elif state == 'missing':
                row['text'] = f'Off: nothing is downloaded{f" ({size} when you switch it on)" if size else ""}.'
            else:
                row['text'] = r.get('text') or _pack_text(r)
            dep = patch_ctl.why(dict(want, **{key: True}), key, found, missing_ok=True)
            can = state in ('here', 'newer', *WANTED) and bool(emulator) and (wanted or not dep)
            row['disabled'] = busy or not can
            if not wanted and dep:
                row.update(text=dep, quiet=False)
            out.append(row)
        return {'title': 'More jerseys and ice', 'rows': out,
                'sub': 'Switch on what you want: it downloads by itself, and Patch puts it in the game.'}

    def assets_store(self):
        """The Updated assets group's corner: how much is on this PC, how much all of them are (the server's sizes,
        not the emulator pack), the wait hint, and Delete for all of it."""
        every = self.packs if self.packs is not None else local_packs(patch_cache())
        rows = [r for r in every if r.get('removable')]
        total = sum(r.get('size') or 0 for r in every if r['name'] != BOOST_PACK)
        return {'size': _megabytes(sum(r.get('local_size') or 0 for r in rows)), 'total': _gigabytes(total),
                'wait': ASSETS_WAIT, 'can_remove': bool(rows) and not self.ctl.busy}

    # --- The Photos, logos pack (v0.10.0): the four picture packs as one card on Game patch ---------------------------
    def _pack_rows(self):
        rows = self.packs if self.packs is not None else local_packs(patch_cache())
        return [r for r in rows if r['name'] not in OPTIONAL]

    def pack_card(self, emulator):
        """The Photos, logos pack card (Game patch): the four packs as one, with the share done while they download."""
        c = self.ctl
        rows = self._pack_rows()
        states = {r['name']: r['state'] for r in rows}
        wanted = [r['name'] for r in rows if r['state'] in WANTED]
        removable = [r['name'] for r in rows if r.get('removable')]
        here = all(state == 'here' for state in states.values())
        if here:
            size = _megabytes(sum(r.get('local_size') or 0 for r in rows))
        else:
            size = _megabytes(sum(r.get('size') or 0 for r in rows if r['name'] in wanted)) or PACK_SIZE
        card = {'title': PACK_TITLE, 'sub': PACK_SUB, 'size': size, 'progress': None, 'state': 'missing',
                'tone': 'caution', 'can_download': bool(emulator and wanted) and not c.busy,
                'can_remove': bool(removable) and not c.busy, 'download_text': 'Download'}
        dl = self.dl
        if dl is not None and c.busy and not self._extras_running():
            card.update(state='downloading', tone='info', progress=dl['share'], can_download=False, can_remove=False,
                        text=f"Downloading... {round(dl['share'] * 100)} %")
        elif here:
            card.update(state='here', tone='good', text=f'Downloaded ({size}). Press Patch to put it in the game.'
                        if size else 'Downloaded. Press Patch to put it in the game.')
        elif any(state == 'newer' for state in states.values()):
            card.update(state='newer', tone='info', download_text='Download the new version',
                        text='A newer version is out. Download it, then patch the game again.')
        elif any(state == 'offline' for state in states.values()):
            card.update(state='offline', text='Not downloaded. The Overtime server does not answer: check your '
                                              'internet connection.')
        elif not wanted:    # what is missing cannot be had now (not offered yet, photos for another roster)
            row = next(r for r in rows if r['state'] != 'here')
            card.update(state=row['state'], text=row.get('text') or _pack_text(row))
        elif any(state == 'here' for state in states.values()):
            got = sum(1 for state in states.values() if state == 'here')
            rest = _megabytes(sum(r.get('size') or 0 for r in rows if r['name'] in wanted))
            card.update(state='partial', size=rest, download_text='Download the rest',
                        text=f"{got} of {len(rows)} packs downloaded. Download the rest{f' ({rest})' if rest else ''}.")
        else:
            card.update(text=f'Not downloaded ({size}). {patch_ctl.NO_PACK}')
        if not emulator and card['state'] not in ('here', 'downloading'):
            card['text'] = 'Find NHL 19 in Setup first: the pack goes in when you patch the game.'
        return card

    def _packs_switch(self, on):
        """The pack switches on (each that can be: the photos need the default roster) or off, remembered."""
        c = self.ctl
        found = patch_ctl.packs_here(patch_cache())
        with c.lock:
            for key in patch_ctl.PACK_KEYS:     # art first: the photos and the kits need it
                c.patch_want[key] = bool(on) and not patch_ctl.why(dict(c.patch_want, **{key: True}), key, found)
            c.remember(patch=dict(c.patch_want))
        c.changed('patch')

    def packs_get(self):
        """Download the Photos, logos pack (every pack missing or older; a job), then switch art, photos and kits on."""
        def switched():
            self._packs_switch(True)
            return f'{PACK_TITLE} downloaded and switched on. Press Patch to put it in the game.', 'good'
        with self.ctl.lock:
            rows = self._pack_rows()
            names = [r['name'] for r in rows if r['state'] in WANTED]
        if not names:
            if all(r['state'] == 'here' for r in rows):
                text, tone = switched()
                self.ctl.say(text, tone)
            else:
                self.ctl.say('The pack cannot be downloaded now. Try again later.', 'caution')
            return None
        return self._download(names, busy=f'Downloading the {PACK_TITLE}...', after_ok=switched)

    def packs_drop(self):
        """Asks first; Delete then takes the four packs out of the cache (a job) and switches art, photos, kits off."""
        c = self.ctl
        rows = [r for r in self._pack_rows() if r.get('removable')]
        if not rows:
            self._packs_switch(False)
            c.say(f'{PACK_TITLE}: nothing downloaded to delete.', 'info')
            return None
        if self._wait():
            return None
        size = _megabytes(sum(r.get('local_size') or 0 for r in rows))
        size = f' ({size})' if size else ''
        c.shell.ask('Delete the downloaded assets?',
                    [f'The team art, jerseys, centre ice and player photos are taken off this PC{size}.',
                     'Patch the game again to take them out of NHL 19 too. You can download them again any time.'],
                    [('Delete it', 'delete', 'danger'), ('Keep it', 'keep', 'plain')],
                    {'delete': lambda: self._drop([r['name'] for r in rows])})
        return None

    def _drop(self, names):
        cache, game_dir = patch_cache(), self.ctl.game_dir

        def work():
            had = [name for name in names if packdownload.remove(name, cache)]
            return had, pack_status(cache, game_dir)

        def said(out):
            _had, rows = out
            with self.ctl.lock:
                self.packs = rows
            self._packs_switch(False)
            return 'The downloaded assets are deleted. Patch the game again to take them out.', 'good'
        return self._job('Deleting the downloaded assets...', work, said, expected=(packdownload.PackError,),
                         rescan=False)

    # --- This program --------------------------------------------------------------------------------------------
    def check_updates(self, on):
        """Look for a newer version at every start, or not (selfupdate.json, read by window.main's update ticks)."""
        selfupdate.set_check_updates(bool(on))
        self.ctl.say('The program looks for a newer version every time it starts.' if on else
                     'The program no longer looks by itself. Press Check now to look.', 'info')
        self.ctl.changed('setup')
        return {'ok': True}

    def check_now(self):
        """Look now (a job), then ask: the newest version, or "Version X is out" (Update now, Later, Skip this
        version). A version skipped before is offered here too: the player asked."""
        c = self.ctl
        with c.lock:
            if c.busy:
                busy = c.busy
            else:
                busy = None
                c.busy = 'Looking for a newer version...'
        if busy:
            c.say(waiting(busy), 'caution')
            return None
        c.say(c.busy, 'info', -1)
        c.changed('setup')

        def work():
            seen = []

            def fetch(url):
                try:
                    return selfupdate.http_text(url, timeout=15)
                except urllib.error.HTTPError:
                    seen.append('answered')     # the server answered: nothing published there
                    raise
                except Exception:
                    seen.append('offline')
                    raise
            release = selfupdate.latest(fetch_text=fetch)
            offline = release is None and seen[:1] == ['offline']
            if not offline:
                selfupdate.mark_checked()
            return release, offline

        def done(out):
            release, offline = out
            with c.lock:
                c.busy = None
                self.looked = not offline
                if release is not None:
                    self.newer = {'version': release.text, 'notes': self._notes(release)}
            c.say('Done looking.', 'info')
            c.changed('setup')
            if release is not None:
                self._ask_newer(release)
            elif offline:
                c.shell.ask('The program could not look', [
                    'The Overtime server does not answer.', 'Check your internet, then press Check now again.'],
                    [('OK', 'ok', 'plain')])
            else:
                c.shell.ask('You have the newest version', [
                    f'Version {VERSION} is the latest one.',
                    'If you are offline, the program cannot look: try again in a moment.'], [('OK', 'ok', 'plain')])

        def failed(message):
            with c.lock:
                c.busy = None
            c.say(message, 'bad')
            c.changed('setup')
        jobs.run(work, done, failed)
        return None

    @staticmethod
    def _notes(release):
        lines = [x.strip(' -*\t') for x in (release.notes or '').splitlines()]
        return [x[:200] for x in lines if x][:4]

    def _ask_newer(self, release):
        c = self.ctl
        can = bool(selfupdate.running_exe()) and release.can_install()
        lines = [f'You have version {VERSION}.', *self._notes(release),
                 'The program downloads the new version, restarts and keeps all your settings and rosters.' if can
                 else 'This copy cannot replace itself: get the new version from the Overtime page.']
        first = ('Update now', 'update', 'primary') if can else ('Open the page', 'page', 'primary')
        c.shell.ask(f'Version {release.text} is out', lines,
                    [first, ('Later', 'later', 'plain'), ('Skip this version', 'skip', 'plain')],
                    {'update': lambda: self._update(release), 'skip': lambda: self._skip(release.text),
                     'page': lambda: webbrowser.open(release.page or SITE)})

    def _skip(self, version):
        with self.ctl.lock:
            self.skipped = version
            self._remember()
        self.ctl.say(f'Skipped version {version}. The program tells you again when the next one is out.', 'info')
        self.ctl.changed('setup')

    def _update(self, release):
        c = self.ctl
        if overlay.emulator_running():
            c.shell.ask('Close shadPS4 first', ['The program cannot update while shadPS4 runs.',
                                               'Close shadPS4, then press Check now again.'], [('OK', 'ok', 'plain')])
            return None
        return c.shell.ask_unsaved('update the program', go=lambda: self._install(release))

    def _install(self, release):
        c = self.ctl
        version = release.text

        def work():
            def progress(share):
                c.say(f'Downloading version {version}... {round(share * 100)} %', 'info', share)
            return selfupdate.install(release, progress=progress)

        def quit_now():
            closing = getattr(c, 'quit', None)      # window.main's Quit (Needs from the integrator)
            if callable(closing):
                closing()
            elif selfupdate.running_exe():
                os._exit(0)                         # the new exe is starting: this one goes

        def said(_exe):
            threading.Timer(1.5, quit_now).start()  # the Help bar shows the line first
            return f'Version {version} is ready. The program restarts with it.', 'good'
        return self._job(f'Updating the program to {version}...', work, said, expected=(selfupdate.Refused,),
                         rescan=False)

    # --- the slice -----------------------------------------------------------------------------------------
    def snap_setup(self):
        with self.ctl.lock:
            f = self.found or {}
            st = f.get('status') or {}
            game = f.get('game') or {}
            ov = f.get('overlay') or {}
            clean = f.get('clean')
            return {
                'scanned': self.found is not None, 'busy': bool(self.ctl.busy), 'running': bool(f.get('running')),
                'emulator': self.emulator or f.get('emulator') or '', 'emulators': f.get('emulators') or [],
                'emulator_url': gamesetup.EMULATOR_URL, 'user_dir': f.get('user_dir') or '',
                'game_dir': self.ctl.game_dir, 'game_ok': bool(game.get('ok')), 'game_problem': game.get('problem'),
                'games': [g['path'] for g in f.get('games') or []],
                'installed': bool(st.get('installed')), 'intact': bool(st.get('intact')),
                'problems': list(st.get('problems') or []) + list(ov.get('problems') or []),
                'targets': st.get('targets'), 'layers': sorted((ov.get('layers') or {}).keys()),
                'data_patched': bool(ov.get('applied')),
                'network': f.get('network') or {}, 'network_ok': all(
                    (f.get('network') or {}).get(k) == v for k, v in gamesetup.NETWORK.items()),
                'users': f.get('users') or [], 'firewall': f.get('firewall'),
                'server': dict(self.server), 'server_default': self.server == SERVER,
                'clean': {'made': clean.get('made'), 'full': clean.get('full')} if clean else None,
                'verify': self.verify_result, 'play': self.play,
            }

    # --- the new slice (docs/ui/setup.md) ----------------------------------------------------------------------------
    def _checks(self, f, first):
        """The four tiles: shadPS4, NHL 19, ShadNet, Network (from the last look, `found`)."""
        def tile(key, value, tone, text):
            return {'key': key, 'label': LABELS[key], 'value': value, 'tone': tone, 'text': text}
        if first:
            return [tile(k, 'Not checked', '', 'Find NHL 19 first.') for k in LABELS]
        if self.checking or self.found is None:
            return [tile(k, 'Checking...', '', 'Checking...') for k in LABELS]
        return [self._emulator_tile(f, tile), self._game_tile(f, tile), self._shadnet_tile(f, tile),
                self._network_tile(f, tile)]

    @staticmethod
    def _emulator_tile(f, tile):
        build = f.get('build')
        if f.get('running'):
            return tile('emulator', 'Running', 'caution',
                        'NHL 19 is running. Close it before you save or delete a roster.')
        if build is None:
            return tile('emulator', 'Found', 'good', 'Found shadPS4. It does not say which version it is.')
        emu = f"{build['branch']}.{build['rev'][:7]}"
        if boost.crashing(emu):         # 1.04 G5
            return tile('emulator', build['version'], 'bad',
                        f"Found shadPS4 {build['version']} ({build['branch']}, {build['rev'][:7]}). This build crashes "
                        "NHL 19 at start (players' crash reports), so Play starts the Overtime build chosen below. "
                        "Your shadPS4 and its saves stay as they are.")
        theirs = boost.custom(emu)      # 1.02 C8
        note = " Not an Overtime build: crashes on it may be the build's own." if theirs else ''
        driver = ' '.join(w for w in (gamesetup.driver_warning(f.get('log')),          # 1.05: warn, never stop Play
                                      gamesetup.pagefile_warning(f.get('commit'), f.get('dmem') or 0)) if w)
        return tile('emulator', build['version'], 'caution' if driver else 'good',
                    f"Found shadPS4 {build['version']} ({build['branch']}, {build['rev'][:7]}).{note}"
                    + (f' {driver}' if driver else ''))

    def _game_tile(self, f, tile):
        game = f.get('game') or {}
        version = (game.get('app_ver') or '').lstrip('0') or '?'
        needed = gamesetup.APP_VER.lstrip('0')
        done = self._pkg_done(game)      # a game PKG's own update step for this folder (setup_install_pkg)
        if game.get('ok'):
            came = f", installed from {done['file']}" if done and done['file'] else ''
            return tile('game', f"{version} · {game['title_id']}", 'good',
                        f"NHL 19 ({game['title_id']}) with update {version}{came}.")
        if game.get('title_id') in gamesetup.TITLE_IDS and game.get('app_ver') != gamesetup.APP_VER:
            return tile('game', f'Version {version}', 'bad',
                        f"NHL 19 is version {version}. {done['note']}" if done else
                        f'NHL 19 is version {version}. Install update {needed}: press Find game and pick its PKG, or '
                        f'eboot.bin in the extracted update {needed} folder.')
        if game.get('title_id') in gamesetup.TITLE_IDS:
            return tile('game', 'Not complete', 'bad',
                        'NHL 19 is not complete. Install it again from its PKG with Find game.')
        return tile('game', 'Not found', 'bad', 'NHL 19 was not found. Press Find game and pick its eboot.bin '
                                                 'or its PKG.')

    @staticmethod
    def _shadnet_tile(f, tile):
        """As deep as shadPS4's files go: users.json (ShadNet on, an Online ID, a password filled in) and its log
        of the last run (signed in, or refused). The tooltip says what was checked. A last run that played as another
        user than the player's own (the pad in slot 2, 1.01 plan F3) comes first, until users.json changes."""
        pad, last = f.get('pad') or '', (f.get('log') or {}).get('when')
        if pad and last is not None and (f.get('users_time') is None or last >= f['users_time']):
            return tile('shadnet', 'Wrong user', 'caution', pad)
        on = [u for u in f.get('users') or [] if u.get('shadnet')]
        if not on:
            return tile('shadnet', 'Not signed in', 'caution',
                        'Sign in to ShadNet on the Multiplayer tab to play online.')
        user = on[0]
        who = user.get('npid') or user.get('name') or 'you'
        if not user.get('npid') or not user.get('password', True):
            return tile('shadnet', 'Not signed in', 'caution',
                        'ShadNet is on, but the Online ID or password is missing. Sign in again on the '
                        'Multiplayer tab.')
        log = f.get('log') or {}
        fresh = log.get('when') is not None and (f.get('users_time') is None or log['when'] >= f['users_time'])
        when = friendly_date(log['when']) if log.get('when') else ''
        if fresh and log.get('state') == 'rejected':
            return tile('shadnet', 'Sign-in refused', 'bad',
                        f'ShadNet refused the sign-in when shadPS4 last ran ({when}). Sign in again on the Multiplayer '
                        'tab: the Online ID (capitals count) and the password.')
        if fresh and log.get('state') == 'signed_in':
            return tile('shadnet', who, 'good', f'Signed in to ShadNet as {who}. Checked: the shadPS4 settings, '
                                                f'and its last run signed in ({when}).')
        return tile('shadnet', who, 'good', f'Signed in to ShadNet as {who}. Checked: the shadPS4 settings (ShadNet '
                                            'on, Online ID and password set); the sign-in itself shows when the game '
                                            'starts.')

    def _network_tile(self, f, tile):
        ok, why = f.get('server') or (None, '')
        host = f.get('host') or self.server['host']
        if ok:
            return tile('network', 'Server answers', 'good', f'The Overtime server ({host}) answers.')
        if why == gamesetup.NAME_FAILED:        # 1.01 O3: DNS, named
            return tile('network', 'Name not found', 'bad', f'This PC could not look up {host} (DNS), so nothing '
                        'reached the server. Check your internet; if it stays, restart the router or set another DNS '
                        'server on this PC (1.1.1.1 or 8.8.8.8), then check again.')
        if host != SERVER['host']:
            return tile('network', 'No answer', 'bad', f'The server you set ({host}) does not answer. Check the '
                                                       'address under Online, then check again.')
        return tile('network', 'No answer', 'bad', 'The Overtime server does not answer. Check your internet, then '
                                                   'check again.')

    def _state(self, first, checks, roster_open):
        """The line under the tiles: what is wrong, or what to do next."""
        missing = preflight.worst(preflight.cached())       # Linux, macOS: what this computer lacks comes first
        if missing:
            return {'tone': 'bad', 'text': missing['text'], 'get': False, 'fix': missing['fix']}
        if first:
            return {'tone': 'info', 'get': False,
                    'text': 'Press Find game and pick NHL 19: its eboot.bin, or its PKG files to install it. No shadPS4? '
                            f'Overtime gets it by itself. Have one? Pick {emufile.name()} or QtLauncher instead.'}
        if self.checking or self.found is None:
            return {'tone': 'info', 'text': 'Checking shadPS4, NHL 19, ShadNet and the Overtime server...',
                    'get': False}
        # the update a game PKG brought along (setup_install_pkg): named on its own line under the card's state, also
        # while another check (ShadNet sign-in, say) is the line
        game = (self.found or {}).get('game') or {}
        done = self._pkg_done(game)
        note = (f"Update {gamesetup.APP_VER.lstrip('0')} installed from {done['file']}, found beside the game PKG."
                if done and done['file'] and game.get('ok') else '')
        for tone in ('bad', 'caution'):
            bad = next((c for c in checks if c['tone'] == tone), None)
            if bad:
                return {'tone': tone, 'text': bad['text'], 'get': False, 'note': note}
        # the firewall no longer gates "ready" (0.83.0): matches go through the Overtime relay, which the game reaches
        # first, so Windows lets the replies in without a rule. The rule stays optional, for a direct link.
        if not roster_open:
            return {'tone': 'good', 'text': 'Ready. Now pick the roster you work on.', 'get': False, 'note': note}
        return {'tone': 'good', 'text': 'Everything is ready. Go to Patch.', 'get': False, 'note': note}

    @staticmethod
    def _firewall(emulator, allows):
        if sys.platform != 'win32':         # 1.01 L7: Windows' own firewall; elsewhere no row (nothing to allow there)
            return None
        if not emulator:
            return {'tone': '', 'text': 'Find NHL 19 first.', 'can_fix': False}
        # Optional since 0.83.0: matches run through the Overtime relay. A rule only matters for a direct link (the
        # relay full or down) and stops Windows asking over the game the first time.
        hint = ('Matches go through the Overtime server. The rule only helps a direct link, used when the server cannot '
                'carry a match.')
        if allows is True:
            return {'tone': 'good', 'text': f'Allowed ({GAME_PORT})', 'hint': hint, 'can_fix': False}
        return {'tone': '', 'text': 'Optional', 'hint': hint, 'can_fix': True}

    def _downloads(self, emulator):
        """Downloads: one row per pack, and Download all."""
        c = self.ctl
        rows = self.packs if self.packs is not None else local_packs(patch_cache())
        part = c.parts.get('patch') if hasattr(c, 'parts') else None
        beta1 = part.kits_progress if part is not None and c.busy == getattr(part, 'KITS_BUSY', None) else None
        out = []
        for r in rows:
            name, size = r['name'], _megabytes(r.get('size') or r.get('local_size'))
            row = {'name': name, 'title': r.get('title') or PACKS.get(name, (name,))[0], 'core': bool(r.get('core')),
                   'size': size, 'state': r['state'], 'progress': None, 'can_remove': bool(r.get('removable')),
                   'can_download': r['state'] in WANTED and bool(emulator),
                   'tone': {'here': 'good', 'newer': 'info'}.get(r['state'], 'caution'),
                   'text': r.get('text') or _pack_text(r)}
            part = self._dl_part([name])        # every pack of the run comes down at the same time
            if (part is not None and part < 1.0) or (part is None and name == KITS and beta1 is not None):
                share = part if part is not None else beta1
                row.update(state='downloading', tone='info', progress=share, can_download=False, can_remove=False,
                           text=f"Downloading... {round(share * 100)} %{f' of {size}' if size else ''}")
            elif part is not None:      # downloaded in this run: its row shows it once the run ends
                row.update(can_download=False, can_remove=False, tone='good', text='Downloaded.')
            out.append(row)
        wanted = [r['name'] for r in rows if r['state'] in WANTED and r['name'] not in OPTIONAL]
        return {
            'rows': out,
            'all': {'can': bool(emulator and wanted) and not c.busy, 'count': len(wanted),
                    'title': ('Find NHL 19 first: the packs go in when you patch the game.' if not emulator else
                              f"Download the {len(wanted)} pack{'s' if len(wanted) != 1 else ''} not on this PC"
                              if wanted else 'Every pack is downloaded.')},
            'note': None if emulator else 'Find NHL 19 first: the packs go in when you patch the game.',
        }

    def _kits(self, downloads):
        """beta1's kits row (the slice's `kits`), from the Downloads row of kits.zip."""
        row = next((r for r in downloads['rows'] if r['name'] == KITS), None)
        if row is None:
            return {'name': PACKS[KITS][0], 'size': '', 'state': 'none', 'progress': None, 'tone': 'caution',
                    'text': "Not downloaded. Until then the teams wear the game's own kits."}
        state = {'here': 'ready', 'downloading': 'downloading'}.get(row['state'], 'none')
        return {'name': row['title'], 'size': row['size'], 'state': state, 'progress': row['progress'],
                'tone': row['tone'], 'text': row['text']}

    def _program(self):
        state = selfupdate._state()
        on = state.get('check_updates', True) is not False
        newer = self.newer if self.newer and self.newer.get('version') != self.skipped else None
        if newer:
            line = {'tone': 'caution', 'text': f"Version {newer['version']} is out."}
        elif self.looked or (on and state.get('checked')):
            line = {'tone': 'good', 'text': 'This is the newest version.'}
        else:
            line = {'tone': '', 'text': 'Press Check now to look for a newer version.'}
        return {'version': VERSION, 'check_on_start': on, 'newer': dict(newer) if newer else None, 'state': line,
                'skipped': self.skipped or None, 'ai': self._ai()}

    def _ai(self):
        """Connect an AI (owner 2026-11-25): what an MCP client (Claude Desktop, Claude Code) needs to start this copy
        as its roster server (overtime_roster/mcp, `--mcp`). Made once: the program's path does not change."""
        if getattr(self, '_ai_card', None) is None:
            from .. import mcp
            cfg = mcp.config()
            if sys.platform == 'win32':
                where = os.path.join(os.environ.get('APPDATA', '~'), 'Claude', 'claude_desktop_config.json')
            elif sys.platform == 'darwin':
                where = '~/Library/Application Support/Claude/claude_desktop_config.json'
            else:
                where = '~/.config/Claude/claude_desktop_config.json'
            self._ai_card = {'desktop': cfg['desktop'], 'code': cfg['code'], 'config_file': where}
        return dict(self._ai_card)

    def view(self):
        c = self.ctl
        with c.lock:
            f = self.found or {}
            emulator = self.known_emulator()
            first = not emulator
            running = bool(f.get('running'))
            checks = self._checks(f, first)
            rosters = c.parts['rosters']
            build = f.get('build') if f.get('emulator') == emulator else None
            downloads = self._downloads(emulator)
            beta1 = self.snap_setup()       # the lock is re-entrant (re/scripts/oneclick_run.py reads these keys)
            return dict(beta1, **{
                'first': first,
                'os': os_name(), 'data_label': gamesetup.data_label(),     # 1.01 L7: the help text names this system's
                'emulator': {'path': emulator, 'build': (f"{build['branch']} · {build['version']}" if build else
                                                         'shadPS4' if emulator else '')},
                'checks': checks,
                'folders': self._folders(),
                'state': self._state(first, checks, rosters.open_roster() is not None),
                'checking': bool(self.checking),
                'running': running,
                'online': {'server': self.server['host'], 'server_default': SERVER['host'],
                           'is_default': self.server == SERVER, 'error': self.server_error, 'port': GAME_PORT,
                           'firewall': self._firewall(emulator, f.get('firewall')), 'cpu': self._cpu_card()},
                'downloads': downloads,
                'boost': self._boost_card(emulator),
                'kits': self._kits(downloads),
                'program': self._program(),
                'rosters': rosters.view(not first, running, f.get('teams32')),
                'busy': bool(c.busy),
            })
