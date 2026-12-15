"""The shadPS4 builds the app plays with (Setup's Boost performance card, the header's Play NHL 19 button). Three builds,
each a pack pinned by its sha256 (the release host's latest.json; Kravickas's: his GitHub's), never in the exe (owner
2026-11-11, 0.90.2; order, default and packs from 0.92.0, owner 2026-11-13; v2 from 2026-11-16; v3 from 0.99.0):
- 'native3', shown as "Overtime Native v3" (Windows: the default, first in the dropdown; owner
  2026-11-21): v2 plus the Picture options, each off until the player turns it on: DLSS, DLSS 5, the motion inputs they
  read (Kravickas's DLSS branch; fork branch overtime-native-v3, docs/notes/native-v3.md) (packdownload.NATIVE3_PACK);
- 'native2', shown as "Overtime Native v2" (the default and lobby build from 0.95.0 to 0.98.0, and still on Linux and
  macOS): v1's commits on Kravickas's nhl-perf-test plus six speed items (fork branch overtime-native-v2,
  docs/notes/native-v2.md) (packdownload.NATIVE2_PACK);
- 'kravickas': Kravickas's own CI build of his NHL19-Build branch, the newest release his GitHub publishes
  (kravbuild.py: the API's sha256 of the file, no release host in between), with Kravickas's yes (owner, 2026-11-01)
  (packdownload.KRAVICKAS_PACK). Only the card's Get newest takes a newer one (owner 2026-11-21).
Retired in 1.00.0 (owner 2026-11-26): Overtime Native v1, id 'nightly' (0.92.0 to 0.97.0), is not in BUILDS and the
card does not offer it. A player on it moves to DEFAULT once (setup_controller); its own copy in boost\\nightly is
removed (remove_retired). Its branch label stays in BRANCH_LABELS for other players' lobby rows.
Each one's shadPS4.exe goes into the app's own folder (a player's own exe is never touched); every shadPS4 there uses
%APPDATA%\\shadPS4, so saves, patch and ShadNet login stay what they are. QtLauncher is not changed (0.90.2; the
"NHL 19 Boost" entry older apps added stays). Standard library only.
"""
import os
import re
import shutil
import sys

from overtime_core import overlay

from . import emufile, gamesetup, kravbuild, packdownload, paths

NATIVE3, NATIVE2, NIGHTLY, KRAVICKAS = 'native3', 'native2', 'nightly', 'kravickas'
RETIRED_FOLDER = ('boost', 'nightly')     # Overtime Native v1's folder: the app's own copy, removed once (1.00.0)
# 2026-11-21 (owner): Overtime Native v3 is the default and what every lobby plays on (v2 from 2026-11-16); Linux and
# macOS keep v2, the one build made for them
DEFAULT = NATIVE3 if sys.platform == 'win32' else NATIVE2
BUILDS = {      # GPL-2.0: each build's source code; the card's dropdown shows them in this order
    # Overtime Native v3 (docs/notes/native-v3.md): v2 + Kravickas's motion inputs and DLSS 5 pass + DLSS, all off by
    # default (the game runs as on v2 until a Picture option is on)
    NATIVE3: {'pack': packdownload.NATIVE3_PACK, 'label': 'Overtime Native v3', 'folder': ('boost', 'native3'),
              'source': 'https://github.com/MatusRiedl/shadPS4/tree/overtime-native-v3', 'picture': True},
    # Overtime Native v2 (docs/notes/native-v2.md): Kravickas's nhl-perf-test + Overtime's v1 commits + six speed
    # items, each with an OVERTIME_* off switch
    NATIVE2: {'pack': packdownload.NATIVE2_PACK, 'label': 'Overtime Native v2', 'folder': ('boost', 'native2'),
              'source': 'https://github.com/MatusRiedl/shadPS4/tree/overtime-native-v2'},
    KRAVICKAS: {'pack': packdownload.KRAVICKAS_PACK, 'label': 'Kravickas', 'folder': ('boost',),
                'source': f'https://github.com/{kravbuild.REPO}/tree/{kravbuild.BRANCH}'},
}
if sys.platform != 'win32':     # Linux and macOS (0.97.0): Overtime Native v2 is the one build made for them (v3 too)
    BUILDS = {NATIVE2: BUILDS[NATIVE2]}
# 0.99.2: the lobby's player rows name each game's build by the branch its exe reports (gamesetup.emulator_identity,
# '<branch>.<rev7>'), every platform's, so a Linux row names a Windows player's v3 too. v3 ships from its speed branch
# (bf8d94851, the 0.99.0 exe 85c998cb)
BRANCH_LABELS = {'overtime-native-v3-speed': 'Overtime Native v3', 'overtime-native-v3': 'Overtime Native v3',
                 'overtime-native-v2': 'Overtime Native v2', 'overtime-nightly': 'Overtime Native v1',   # v1 retired 1.00.0
                 kravbuild.BRANCH: 'Kravickas', 'main': 'shadPS4'}
_BRANCH = re.compile(r'[A-Za-z0-9_+-]{1,40}')
# the card's Update button: Overtime Native comes with Overtime's releases (Play gets them)
UPDATABLE = tuple(b for b in (KRAVICKAS,) if b in BUILDS)
PACK = packdownload.KRAVICKAS_PACK      # the Kravickas pack (from GitHub)
LOBBY_PACK = BUILDS[DEFAULT]['pack']    # the lobby build when the server names none (onlineemu), online_boost's
SOURCE = BUILDS.get(KRAVICKAS, BUILDS[DEFAULT])['source']
ENTRY = 'NHL 19 Boost'      # its name in QtLauncher's Version Manager (apps before 0.90.2)


class BoostError(RuntimeError):
    pass


def name_of(build):
    return build if build in BUILDS else DEFAULT


def label_of(emu):
    """The build's name for an install's 'emu' text (from the server: checked here too): ours or Kravickas's by branch,
    'shadPS4 (<branch>)' for another, '' when the app could not read it ('?', a bare revision, nothing)."""
    branch = emu.rsplit('.', 1)[0] if isinstance(emu, str) and '.' in emu else ''
    if not _BRANCH.fullmatch(branch):
        return ''
    return BRANCH_LABELS.get(branch) or f'shadPS4 ({branch[:24]})'


OURS = ('Overtime Native v3', 'Overtime Native v2', 'Overtime Native v1', 'Kravickas')


def custom(emu):
    """1.02 C8: True for an install's 'emu' text ('<branch>.<rev7>') of a build Overtime neither makes nor ships (a
    player's own, upstream shadPS4's main): its crashes may be the build's own. False for ours and Kravickas's, None
    when the text cannot be read."""
    label = label_of(emu)
    return None if not label else label not in OURS


# 1.04 G5 (docs/release/v1.04.0-crashes.md): builds Overtime does not make that crashed NHL 19 at its start in every
# report they sent (17 reports, 3 PCs, 1.01-1.02: address_space.cpp:204 on main, controller.cpp:363 on nhl-test)
CRASHING = frozenset({'main.e771049', 'main.11557f2', 'nhl-test.d334436'})


def crashing(emu):
    """True for an install's 'emu' text ('<branch>.<rev7>') of a build that crashed NHL 19 at start (CRASHING)."""
    return isinstance(emu, str) and emu in CRASHING


def crashing_exe(exe):
    """The 'emu' text of a shadPS4 exe that is a CRASHING build, else ''."""
    build = gamesetup.emulator_build(exe) if exe else None
    emu = f"{build['branch']}.{build['rev'][:7]}" if build else ''
    return emu if crashing(emu) else ''


def exe_path(build=KRAVICKAS):
    if build == NIGHTLY:        # retired: no folder is made for it (app_dir would make one)
        return os.path.join(paths.app_home(), *RETIRED_FOLDER, packdownload.EMULATOR_EXE)
    return os.path.join(paths.app_dir(*BUILDS[name_of(build)]['folder']), packdownload.EMULATOR_EXE)


def same(a, b):
    return bool(a and b) and os.path.normcase(os.path.normpath(a)) == os.path.normcase(os.path.normpath(b))


def build_of(exe):
    """'nightly' / 'kravickas' when `exe` is one of the app's builds (v1's folder included), else None."""
    if same(exe, exe_path(NIGHTLY)):
        return NIGHTLY
    return next((b for b in BUILDS if same(exe, exe_path(b))), None)


def remove_retired():
    """Remove Overtime Native v1's folder (the app's own copy) once no shadPS4 runs. Returns 'removed', 'running' (tried
    again at the next start), 'kept' (a `user` folder is in it: a player's portable saves and sign-in, never deleted;
    1.00.0 report) or '' (nothing there). Raises OSError: the caller logs it and the start goes on."""
    folder = os.path.join(paths.app_home(), *RETIRED_FOLDER)
    if not os.path.isdir(folder):
        return ''
    if os.path.exists(os.path.join(folder, 'user')):
        return 'kept'
    if overlay.emulator_running():
        return 'running'
    shutil.rmtree(folder)
    return 'removed'


def here(build):
    """The build's exe when it is on this PC, else ''."""
    exe = exe_path(build)
    return exe if os.path.isfile(exe) else ''


def own_portable(own):
    """True when the player's own shadPS4 keeps its data in another folder than the app's builds would use (a portable
    one with `user\\` beside it, or a data folder set by hand): the builds would not find its saves and sign-in."""
    return bool(own) and gamesetup.emu_user_dir(own) != gamesetup.emu_user_dir(exe_path(DEFAULT))


def refused(current, on=True):
    """Why the build cannot change now, or None. `current`: the shadPS4 the app uses."""
    if overlay.emulator_running():
        return 'Close shadPS4 first.'
    if on and current and build_of(current) is None and own_portable(current) and not crashing_exe(current):
        return ('Your shadPS4 keeps its saves and settings in its own user folder, so the Overtime build would not '
                'find them.')
    return None


def unpack(pack, target):
    """pack's shadPS4 as `target`, in one step (Windows: the exe; Linux: the AppImage, then unpacked beside itself;
    macOS: the program and its libraries, emufile.unpack)."""
    try:
        emufile.unpack(pack, target)
    except emufile.EmuFileError as err:
        raise BoostError(str(err)) from err


def published(build, max_age=kravbuild.REMEMBER):
    """Where `build` is published: the release host's latest.json (None: read it) or, for Kravickas, his GitHub's
    newest release ({PACK: Release}, {} when there is none). BoostError when GitHub cannot be read or has none."""
    if name_of(build) != KRAVICKAS:
        return None
    table = kravbuild.table(max_age)
    if table is None:
        raise BoostError(kravbuild.OFFLINE)
    if PACK not in table:
        raise BoostError(kravbuild.NONE)
    return table


def install(build, cache_dir, progress=None, cancelled=None):
    """Download the published `build` (when not in the cache yet) and put its exe in place. Returns (exe, sha256 of
    its pack)."""
    pack_name = BUILDS[name_of(build)]['pack']
    release = published(build, max_age=0)
    (_name, ok, message), = packdownload.download([pack_name], cache_dir, progress, release=release,
                                                  cancelled=cancelled)
    if not ok:
        raise BoostError(message)
    found = packdownload.located(pack_name, cache_dir)
    if not found:
        raise BoostError('The shadPS4 build did not download.')
    pack, sha = found
    exe = exe_path(build)
    unpack(pack, exe)
    return exe, sha


def enable(cache_dir, progress=None, cancelled=None):
    """The Kravickas build (lobby play before 0.80 pairs): install(KRAVICKAS). Returns (exe, sha256 of its pack)."""
    return install(KRAVICKAS, cache_dir, progress, cancelled)
