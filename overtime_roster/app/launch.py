"""Play: start NHL 19 in shadPS4 and read back from the emulator's log whether the Overtime patch and ShadNet took.

The game starts from the folder whose `user\\` is the emulator's data folder (gamesetup.start_dir: the exe's own
folder for a portable `user\\` beside it or %APPDATA%, the parent of a `user` data folder set by hand), with the
patch from its patches folder (gamesetup.install), or with `-p <file>` when one is given (that skips the folder).

stop_emulator() closes a running NHL 19 (WM_CLOSE to its window, then terminate) so lobby Ready can restart it with the
match setup. It is only for lobby Ready; nothing else in the app stops shadPS4.
"""
import csv
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time

from overtime_core import gamefiles, overlay

from . import dlssfiles, emufile, gamesetup, jobs, onlinetag, paths, selfupdate

log = logging.getLogger(__name__)

HOST_OVERRIDES = 'host_overrides.json'      # shadPS4's HTTP host overrides (docs/notes/host-overrides.md)
HOST_OVERRIDES_ENV = 'SHADPS4_HTTP_HOST_OVERRIDES_JSON'     # names the file to read instead of that one
NO_OVERRIDES = '{}\n'

WINDOW_TITLE = 'NHL 19'     # the emulator's window title (docs/notes/window-title.md)
OUTPUT = 'emulator-output.txt'      # the last game's shadPS4 stderr outside Windows (1.01, plan L6)
OUTPUT_READ = 2 * 1024 * 1024       # read_output: at most this much from its start and as much from its end
TITLE_FOR = 15              # seconds from the start of the process during which the title is kept
TITLE_POLL = 0.5            # seconds between looks at the window's title


class LaunchError(RuntimeError):
    pass


def command(emu_exe, game_dir, patch_file=None):
    """shadPS4 starts the base game's eboot.bin and lays its `-UPDATE` / `-patch` and `-mods` folders over it."""
    program = emufile.program(os.path.abspath(emu_exe))[0]      # an unpacked AppImage: its AppRun
    cmd = [program, '-g', os.path.join(gamefiles.roots(game_dir)[0], 'eboot.bin')]
    if patch_file:
        cmd += ['-p', os.path.abspath(patch_file)]
    return cmd


def start(emu_exe, game_dir, patch_file=None, running=None, popen=subprocess.Popen, exe=None):
    """Start the game; returns the process. Refuses while another shadPS4 runs (one emulator at a time: the caller
    stops it first, stop_emulator). `exe` starts another shadPS4 instead of the player's own `emu_exe` (the online copy
    for a lobby match). The start folder is always the player's own shadPS4's (gamesetup.start_dir(emu_exe)): shadPS4
    takes `user\\` in the folder it starts from, so the copy plays on the player's saves, sign-in and config
    (docs/notes/match-setup.md 0e)."""
    if (running or overlay.emulator_running)():
        raise LaunchError('shadPS4 is already running.')
    run = exe or emu_exe
    if not os.path.isfile(run):
        raise LaunchError(f'shadPS4 not found: {run}')
    game = gamesetup.read_game(game_dir)
    if not game['ok']:
        raise LaunchError(f'cannot start {game_dir}: {game["problem"]}')
    patch_file = backport_patch(emu_exe, game, patch_file)
    cwd = gamesetup.start_dir(emu_exe)
    if not cwd:
        raise LaunchError(f'shadPS4 cannot use the data folder {gamesetup.emu_user_dir(emu_exe)}: it reads the "user" '
                          f'folder inside the folder it starts from, or {gamesetup.data_label()}. Pick one of those in '
                          'Setup, Folders, shadPS4 data.')
    try:        # the matchmaking tag of this very start: only games that stay in step meet (onlinetag.py)
        onlinetag.apply(emu_exe, game_dir, patch_file, exe)
    except onlinetag.TagError as err:
        raise LaunchError(str(err)) from err
    dlssfiles.ready_for(run)    # Overtime Native v3: the player's DLSS file beside it (NGX looks there)
    flags = 0
    if sys.platform == 'win32':
        # above normal from its first instruction (owner 2026-11-13, docs/notes/native-port.md: the native port's own
        # process setup; steadier frame times with other programs running, timing-neutral, every build)
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | ABOVE_NORMAL
    env = selfupdate.clean_environment()
    env['OVERTIME_WINDOW_TITLE'] = WINDOW_TITLE     # a fork build may show it as the whole title (none does yet)
    env[HOST_OVERRIDES_ENV] = host_overrides_file()     # NHL 19 goes to our server, whatever the data folder holds
    _note_stray_overrides(emu_exe)
    env.update(emufile.program(os.path.abspath(run))[1])    # an AppImage where FUSE is missing unpacks itself
    more = {} if sys.platform == 'win32' else {'start_new_session': True}   # the game outlives the app, as on Windows
    out = _open_output() if sys.platform != 'win32' else None
    if out is not None:
        more.update(stdout=None if _terminal() else subprocess.DEVNULL, stderr=out)
    try:
        proc = popen(command(run, game_dir, patch_file), cwd=cwd,
                     creationflags=flags, close_fds=True, env=env, **more)
    finally:
        if out is not None:
            out.close()         # the game keeps its own copy of the file
    if popen is subprocess.Popen and sys.platform == 'win32':
        full_speed(proc.pid)
        from . import gameicon      # NHL 19's icon on the emulator's window, not shadPS4's (owner 2026-11-12)
        gameicon.watch(proc, game_dir)
        title_watch(proc)           # the window reads NHL 19, not shadPS4's long title (first 15 s)
    return proc


BACKPORT_XML = 'overtime-backport.xml'
_APP_VER_ATTR = re.compile(r'AppVer="%s"' % re.escape(gamesetup.APP_VER))


def backport_patch(emu_exe, game, patch_file=None):
    """The patch file this start passes with -p. shadPS4 applies a block only when its AppVer equals the APP_VER in the
    game's param.sfo, and Overtime's blocks say 01.60. A game read as 1.60 whose param.sfo says another APP_VER (the
    EU 5.05 backport: APP_VER 01.00, VERSION 01.60; gamesetup.sfo_version) would start with no patch at all, so it gets
    a copy of the patch it would load (`patch_file`, else the one in the emulator's patches folder) with that APP_VER,
    in the app's folder. Only AppVer changes: the lines, and so the lobby fingerprint and online tag, stay the same.
    Every other game, or no patch to copy: `patch_file` as given."""
    raw = game.get('sfo_app_ver')
    if not game.get('ok') or not raw or raw == gamesetup.APP_VER or not re.fullmatch(r'[0-9.]{1,8}', raw):
        return patch_file
    text = onlinetag.own_patch_text(emu_exe, patch_file)
    if not text or not _APP_VER_ATTR.search(text):
        return patch_file
    out = paths.app_dir('match', BACKPORT_XML)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, 'w', encoding='utf-8', newline='') as f:
        f.write(_APP_VER_ATTR.sub(f'AppVer="{raw}"', text))
    log.info('Backport game (APP_VER %s, version %s): the patch goes with AppVer %s as %s', raw, game.get('app_ver'),
             raw, out)
    return out


def host_overrides_file():
    """Overtime's own host_overrides.json, with no entries, for HOST_OVERRIDES_ENV. A shadPS4 with host overrides
    (Overtime Native v3 a2ed480) reads the file that variable names in place of the one in its data folder, and no
    entries means NHL 19 goes where it asks. A stray file from another emulator pack ("*" -> localhost) had sent every
    app start of a player's to localhost: "Overtime server unreachable" at each lobby match (1.02.1). Builds without
    the feature ignore the variable. Entries put in this file are wiped at the next start; a file that cannot be
    written is no entries too (shadPS4 reads nothing from a missing file)."""
    path = os.path.join(paths.app_home(), HOST_OVERRIDES)
    try:
        with open(path, encoding='utf-8') as f:
            if f.read() == NO_OVERRIDES:
                return path
    except OSError:
        pass
    try:
        with open(path, 'w', encoding='utf-8') as f:
            f.write(NO_OVERRIDES)
    except OSError as err:
        log.warning('host overrides: %s', err)
    return path


def override_entries(path):
    """How many host overrides shadPS4 takes from the file at `path` (its rules: a JSON object; keys that start with
    '_' are comments; only non-empty string values count). 0 when there is no file or it does not parse."""
    try:
        with open(path, encoding='utf-8-sig') as f:
            data = json.load(f)
    except (OSError, ValueError):
        return 0
    if not isinstance(data, dict):
        return 0
    return sum(1 for key, value in data.items() if not key.startswith('_') and isinstance(value, str) and value)


def stray_overrides(emu_exe):
    """[(path, entries)] for the host override files with entries in the data folder `emu_exe` plays on: the shared
    host_overrides.json, which Overtime's starts ignore (host_overrides_file), and the per-game
    host_overrides/<title id>.json. A shadPS4 with per-game overrides (upstream PR 5722; no Overtime build has it yet)
    reads that one in place of the variable's, so it would still send NHL 19 elsewhere."""
    user = gamesetup.emu_user_dir(emu_exe)
    paths_ = [os.path.join(user, HOST_OVERRIDES)]
    paths_ += [os.path.join(user, 'host_overrides', title + '.json') for title in gamesetup.TITLE_IDS]
    return [(path, n) for path, n in ((p, override_entries(p)) for p in paths_) if n]


def _note_stray_overrides(emu_exe):
    """A line in the app's log for each stray host override file (stray_overrides), so a report says so. Never raises:
    a note never stops a start."""
    try:
        found = stray_overrides(emu_exe)
    except Exception:   # noqa: BLE001
        log.warning('host overrides: no look at the data folder', exc_info=True)
        return
    lines = []
    for path, n in found:
        if os.path.basename(os.path.dirname(path)) == 'host_overrides':
            lines.append(f"shadPS4's {path} has {n} host override(s): a shadPS4 that reads per-game overrides would "
                         "send NHL 19 to another server instead of Overtime's. Rename the file if online fails.")
        else:
            lines.append(f"shadPS4's {path} has {n} host override(s) that would send NHL 19 to another server; "
                         "Overtime's starts ignore it.")
    if lines:
        stamp = time.strftime('%H:%M:%S')
        jobs.app_log([f'{stamp}  {line}' for line in lines])


ABOVE_NORMAL = 0x8000       # ABOVE_NORMAL_PRIORITY_CLASS


def full_speed(pid, kernel32=None):
    """Windows' execution-speed power throttling off for the emulator (the other half of the native port's process
    setup: Windows may otherwise run a window that is not in front on the slow cores or at a lower clock). True when
    it was set; never raises: the game runs without it too."""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = kernel32 if kernel32 is not None else ctypes.WinDLL('kernel32', use_last_error=True)
        if kernel32 is None:
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
            k32.SetProcessInformation.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]

        class PowerThrottling(ctypes.Structure):
            _fields_ = [('Version', wintypes.ULONG), ('ControlMask', wintypes.ULONG), ('StateMask', wintypes.ULONG)]

        handle = k32.OpenProcess(0x0200, False, pid)        # PROCESS_SET_INFORMATION
        if not handle:
            return False
        try:
            state = PowerThrottling(1, 0x1, 0)      # PROCESS_POWER_THROTTLING_EXECUTION_SPEED: controlled, off
            return bool(k32.SetProcessInformation(handle, 4, ctypes.byref(state), ctypes.sizeof(state)))  # ProcessPowerThrottling
        finally:
            k32.CloseHandle(handle)
    except Exception:
        return False


WM_CLOSE = 0x0010
POLL = 0.5          # seconds between process checks while waiting
KILL_WAIT = 5       # seconds a terminated shadPS4 gets to disappear


def _no_window():
    return getattr(subprocess, 'CREATE_NO_WINDOW', 0)


def parse_tasklist(text):
    """[(pid, lower-case name)] of the shadPS4 game processes in `tasklist /FO CSV /NH` output. The name rule is
    overlay.emulator_running's: names starting with shadps4, not the Qt launcher."""
    found = []
    for row in csv.reader(text.splitlines()):
        if len(row) < 2:
            continue                                    # blank or "INFO: No tasks ..." lines
        name = row[0].strip().lower()
        if not name.startswith('shadps4') or 'launcher' in name:
            continue
        try:
            found.append((int(row[1].strip()), name))
        except ValueError:
            continue
    return found


def parse_ps(text):
    """[(pid, lower-case name)] of the shadPS4 game processes in `ps -A -o pid=,comm=` output (Linux, macOS). macOS
    prints the whole path as the name, so the last part counts. Linux cuts a name to 15 characters, so QtLauncher is
    listed as shadPS4QtLaunch: "launch" marks it, else the name rule is parse_tasklist's."""
    found = []
    for line in text.splitlines():
        pid, _, name = line.strip().partition(' ')
        name = os.path.basename(name.strip()).lower()
        if not name.startswith('shadps4') or overlay.launcher_process(name):
            continue
        try:
            found.append((int(pid), name))
        except ValueError:
            continue
    return found


def game_processes(run=subprocess.run):
    """[(pid, name)] of the running shadPS4 game processes, or None when the process list could not be read
    (tasklist on Windows, ps elsewhere)."""
    try:
        if sys.platform == 'win32':
            out = run(['tasklist', '/FO', 'CSV', '/NH'], capture_output=True, text=True, timeout=30,
                      creationflags=_no_window()).stdout
            return parse_tasklist(out or '')
        out = run(['ps', '-A', '-o', 'pid=,comm='], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_ps(out or '')


class Windows:
    """Top-level windows through a private user32 handle (ctypes), with argtypes set so 64-bit HWNDs pass intact."""

    def __init__(self, user32=None):
        import ctypes
        from ctypes import wintypes
        self._ctypes, self._wt = ctypes, wintypes
        self._enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        self.user32 = user32 if user32 is not None else self._load()

    def _load(self):
        ct, wt = self._ctypes, self._wt
        u = ct.WinDLL('user32', use_last_error=True)       # private: these argtypes never touch ctypes.windll.user32
        u.EnumWindows.argtypes = [self._enum_proc, wt.LPARAM]
        u.EnumWindows.restype = wt.BOOL
        u.GetWindowThreadProcessId.argtypes = [wt.HWND, ct.POINTER(wt.DWORD)]
        u.GetWindowThreadProcessId.restype = wt.DWORD
        u.IsWindowVisible.argtypes = [wt.HWND]
        u.IsWindowVisible.restype = wt.BOOL
        u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
        u.PostMessageW.restype = wt.BOOL
        u.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ct.c_int]
        u.GetWindowTextW.restype = ct.c_int
        u.SetWindowTextW.argtypes = [wt.HWND, wt.LPCWSTR]
        u.SetWindowTextW.restype = wt.BOOL
        return u

    def visible_of(self, pids):
        """Handles of the visible top-level windows owned by `pids`."""
        pids, found = set(pids), []

        def each(hwnd, _lparam):
            try:
                pid = self._wt.DWORD()
                if not self.user32.GetWindowThreadProcessId(hwnd, self._ctypes.pointer(pid)):
                    return 1                            # the window went away meanwhile
                if pid.value in pids and self.user32.IsWindowVisible(hwnd):
                    found.append(hwnd)
            except Exception:                           # a callback must not raise: ctypes would only print it
                pass
            return 1

        callback = self._enum_proc(each)                # kept referenced for the whole EnumWindows call
        self.user32.EnumWindows(callback, 0)
        return found

    def close(self, hwnd):
        """Ask a window to close (WM_CLOSE, posted: never waits on the window)."""
        return bool(self.user32.PostMessageW(hwnd, WM_CLOSE, 0, 0))

    def title(self, hwnd):
        buf = self._ctypes.create_unicode_buffer(1024)
        self.user32.GetWindowTextW(hwnd, buf, 1024)
        return buf.value

    def set_title(self, hwnd, text):
        return bool(self.user32.SetWindowTextW(hwnd, text))


def _keep_title(proc, win, sleep=time.sleep, clock=time.monotonic):
    """Until TITLE_FOR seconds pass or proc ends: title proc's visible windows WINDOW_TITLE, looking every TITLE_POLL
    (a window that has not shown yet is simply not in the list)."""
    start = clock()
    while clock() - start < TITLE_FOR and proc.poll() is None:
        for hwnd in win.visible_of([proc.pid]):
            if win.title(hwnd) != WINDOW_TITLE:
                win.set_title(hwnd, WINDOW_TITLE)
        sleep(TITLE_POLL)


def title_watch(proc, windows=None, sleep=time.sleep, clock=time.monotonic):
    """A daemon thread that keeps the emulator's window titled WINDOW_TITLE for the first TITLE_FOR seconds (the
    emulator sets its long title itself at start). -> the thread, or None when it could not start. Never raises: a
    failure is logged and the watch stops; a window that never shows does not hold Play up."""
    def run():
        try:
            _keep_title(proc, windows if windows is not None else Windows(), sleep, clock)
        except Exception:               # noqa: BLE001 (a cosmetic step: never in the way of the game)
            log.warning('window title: stopped', exc_info=True)

    try:
        t = threading.Thread(target=run, daemon=True, name='window-title')
        t.start()
        return t
    except Exception:                   # noqa: BLE001
        log.warning('window title: no watch thread', exc_info=True)
        return None


def _taskkill(pid, run=subprocess.run):
    try:
        run(['taskkill', '/PID', str(pid), '/T', '/F'], capture_output=True, text=True, timeout=30,
            creationflags=_no_window())
    except (OSError, subprocess.SubprocessError):
        pass                                            # the process list after it decides


class Signals:
    """Linux and macOS: no window handles to post WM_CLOSE to, so a process is asked to end by SIGTERM (SDL turns it
    into its quit event: shadPS4 shuts down as if its window was closed). The "windows" are the pids themselves, so
    stop_emulator runs the same steps as with Windows."""

    def visible_of(self, pids):
        return sorted(pids)

    def close(self, pid):
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            return False                                # gone already, or not ours: the process list decides
        return True


def _sigkill(pid):
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass                                            # the process list after it decides


def _wait_gone(pids, seconds, processes, sleep, clock):
    """Poll until none of `pids` runs or `seconds` pass; returns the pids still running (an unreadable list keeps
    the last known ones)."""
    left, end = set(pids), clock() + seconds
    while True:
        now = processes()
        if now is not None:
            left = set(pids) & {pid for pid, _ in now}
            if not left:
                return left
        if clock() >= end:
            return left
        sleep(POLL)


def stop_emulator(grace=10, *, processes=None, windows=None, kill=None, sleep=time.sleep, clock=time.monotonic):
    """Close the running shadPS4 game so lobby Ready can restart NHL 19 with the match setup. It is asked to close
    first so the game can shut down cleanly (Windows: WM_CLOSE to its windows; Linux and macOS: SIGTERM), up to `grace`
    seconds, then what is left is terminated (taskkill /T /F; SIGKILL). Returns 'none' (nothing ran), 'closed',
    'killed', or 'failed' (still running, or the process list was unreadable)."""
    win32 = sys.platform == 'win32'
    processes = processes or game_processes
    found = processes()
    if found is None:
        return 'failed'
    pids = {pid for pid, _ in found}
    if not pids:
        return 'none'
    asked = 0
    try:
        win = windows if windows is not None else Windows() if win32 else Signals()
        for hwnd in win.visible_of(pids):
            asked += bool(win.close(hwnd))
    except Exception:                                   # no window API: terminating is the fallback
        asked = 0
    left = _wait_gone(pids, grace if asked else 0, processes, sleep, clock)
    if not left:
        return 'closed'
    for pid in sorted(left):
        (kill or (_taskkill if win32 else _sigkill))(pid)
    return 'failed' if _wait_gone(left, KILL_WAIT, processes, sleep, clock) else 'killed'


def output_path():
    """The last game's shadPS4 stderr on Linux and macOS (1.01, plan L6): what the loader, Vulkan, the graphics driver
    and the AppImage say, which never reaches shad_log.txt. Its stdout is the log again (spdlog's console sink: every
    line, coloured, with no size limit), so that one is not kept."""
    return paths.app_dir('logs', OUTPUT)


def _open_output():
    """A new, empty output_path() open for the emulator to write; None when it cannot be (the game starts as before,
    its stderr where the app's goes). A new file put in place, not the old one emptied: a game the running-check
    missed keeps writing to its own (now nameless) file instead of into the new game's."""
    try:
        path = output_path()
        open(path + '.new', 'wb').close()
        os.replace(path + '.new', path)
        return open(path, 'ab')
    except OSError as err:
        log.warning('cannot keep the emulator output: %s', err)
        return None


def _terminal():
    """The app runs in a terminal: shadPS4's console log stays on it (a tester's view); otherwise it goes nowhere."""
    try:
        return bool(sys.stdout and sys.stdout.isatty())
    except (AttributeError, OSError, ValueError):
        return False


def read_output():
    """The last game's emulator output as text ('' when there is none: Windows, or nothing printed). A large one is
    read from its start and its end (OUTPUT_READ each), never whole."""
    try:
        with open(output_path(), 'rb') as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(0)
            if size <= 2 * OUTPUT_READ:
                data = f.read()
            else:
                first = f.read(OUTPUT_READ)
                f.seek(size - OUTPUT_READ)
                data = first + f'\n--- {size - 2 * OUTPUT_READ} bytes left out ---\n'.encode() + f.read()
    except OSError:
        return ''
    return data.decode('utf-8', errors='replace')


def log_path(emu_exe):
    return os.path.join(gamesetup.emu_user_dir(emu_exe), 'log', 'shad_log.txt')


APPLIED = re.compile(r'Applied patch: (?P<name>.+?), Offset: (?P<addr>0x[0-9a-fA-F]+)')
CRITICAL = re.compile(r'.*<Critical>.*')


def read_log(text):
    """{'patches': {block name: lines applied}, 'shadnet': True | False | None, 'crash': first critical line or None}.
    ShadNet is None when the log never reached NP (an early stop proves nothing)."""
    patches = {}
    for m in APPLIED.finditer(text):
        patches[m.group('name')] = patches.get(m.group('name'), 0) + 1
    if re.search(r'no users connected to shadNet', text, re.I):
        shadnet = False
    elif re.search(r'Lib\.Np', text):
        shadnet = True
    else:
        shadnet = None
    crash = CRITICAL.search(text)
    return {'patches': patches, 'shadnet': shadnet, 'crash': crash.group(0).strip() if crash else None}


def check(emu_exe):
    """read_log() of the emulator's current log, or None when there is none."""
    try:
        with open(log_path(emu_exe), encoding='utf-8', errors='replace') as f:
            return read_log(f.read())
    except OSError:
        return None
