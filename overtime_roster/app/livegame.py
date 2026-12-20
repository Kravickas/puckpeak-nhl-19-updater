"""The score, period and clock of the player's own online match, read from NHL 19's memory (1.03 L1).

Facts: docs/notes/live-games.md ("L0 live facts"). NHL 19 keeps a named data catalog; each value is an attribute object
found by the FNV-1 hash of its name. The objects sit in one guest heap region, in two instances: one holds -1 / 0,
the live one has a non-zero pair of team abbreviations. Nothing here writes to the game: the reader opens the
emulator's process for reading only, the one the app started for a lobby match, and closes it when the match's game
closes, when a read fails or when a value is out of range (it does not try again for that game).

Windows only (ReadProcessMemory). Run by hand against a running lab game:

  python -m overtime_roster.app.livegame <shadPS4 pid> <shad_log.txt> [seconds]
"""
import ctypes
import math
import re
import struct
import sys
import threading
import time

from overtime_core import calendar

VTABLE = 0x57b69a8              # eboot offset of the attribute objects' vtable (CUSA11126 01.60)
HEAP = (0x7000000000, 0x7100000000)     # the guest region the catalog sat in on both lab launches
INSTANCE_SPAN = 0x1000000       # one instance's objects lie within this of each other (the two instances: ~1 GiB apart)
CHUNK = 1 << 24
# candidates kept per name (lab l3: Game_Clock's hash has 74 aligned hits in the heap, the live object the 72nd; a cap of
# 64 missed it). Each costs one 24-byte read to check
MAX_HITS = 4096
# seconds before each next scan while no live instance shows (the match may still be at team select or loading): six
# scans over about 5.5 minutes, then the reader stops for this game. A scan reads the guest heap (5-7 s on the lab PC)
SCAN_GAPS = (20.0, 40.0, 60.0, 90.0, 120.0)
MOVES = 3                       # catalogs that moved (a Next round) the reader follows with a fresh scan; then it stops
LOG_HEAD = 8 << 20              # the eboot line is near the log's start (shadPS4 writes a new log each launch)
EBOOT = re.compile(rb'Loading module eboot\.bin to (0x[0-9A-Fa-f]+)')
# name -> number of values ([home, away] for the team ones)
ATTRS = {'Team_Score': 2, 'Team_AbbrName': 2, 'Game_Clock': 1, 'Game_Period': 1, 'Game_GameTime': 1,
         'Game_IsGameOver': 1}
# what each read may be; anything else stops the reader (the memory is not what the facts say)
LIMITS = {'Team_Score': (0, 99), 'Game_Clock': (0, 3600), 'Game_Period': (0, 8), 'Game_GameTime': (0, 100000),
          'Game_IsGameOver': (0, 1)}
# read when found, never needed: a miss or a value out of range drops only that value, never the score (1.03: the
# shots, lab l1: [3, 6] at the 1st intermission matched the screen)
OPTIONAL = {'Team_TotalShots': 2, 'Team_Id': 2}
OPTIONAL_LIMITS = {'Team_TotalShots': (0, 199), 'Team_Id': (0, 100000)}
# 1.03 U8, the owner's pause screen in the live row: the team stats past the shots, read like them (a miss or a value
# out of range drops only that stat). Their names are NHL 19 eboot strings, the same 11 team stats NHL 27 keeps;
# Faceoff reads NHL 27's time on attack and penalty minutes as seconds (NHL 19's pause screen shows both as mm:ss).
# Not lab-checked in NHL 19 yet: only looked for near the live instance, so the heap scan stays as long as before.
# name -> the snapshot's key; every one a [home, away] pair
STATS = {'Team_Hits': 'hits', 'Team_PassAttempts': 'passes', 'Team_PassCompletions': 'passes_done',
         'Team_FaceoffsWon': 'faceoffs', 'Team_TimeOfPosession': 'attack', 'Team_PenaltyMin': 'pim',
         'Team_PPGoals': 'pp_goals', 'Team_PPChances': 'pp_chances'}
STATS_LIMITS = {'Team_Hits': (0, 999), 'Team_PassAttempts': (0, 9999), 'Team_PassCompletions': (0, 9999),
                'Team_FaceoffsWon': (0, 999), 'Team_TimeOfPosession': (0, 36000), 'Team_PenaltyMin': (0, 36000),
                'Team_PPGoals': (0, 99), 'Team_PPChances': (0, 99)}
STAT_KEYS = ('shots',) + tuple(STATS.values())      # the snapshot's stat keys, as the sampler's meta passes them on
START_CLOCK = 1200      # Game_Clock at a period's start, whatever the period length (labs l1-l6)
# read first: outside a game (lab l6: Game_Clock -1 at the pre-game screen) only these two must make sense
GATE = {'Game_GameTime': (-1000000, 100000), 'Game_IsGameOver': (0, 1)}
CODES = tuple(sorted(set(calendar.SLOTS) | {'ARI', 'PHX', 'ATL'}))     # the abbreviations the app can name


def fnv1(text):
    """NHL 19's 32-bit FNV-1 of a name (multiply, then xor), as its catalog hashes names."""
    h = 0x811c9dc5
    for c in text.encode():
        h = ((h * 0x01000193) & 0xffffffff) ^ c
    return h


TEAM_OF = {fnv1(c): c for c in CODES}
# the game's team ids of the 32 NHL clubs are the app's slots (lab l1/l2: Team_Id [23, 25] = PIT, SJS; [22, 25] = UTA,
# SJS). Owner 2026-12-13, TB at PIT: the abbreviation pair did not map (the score clock says "TB"), the ids do
CODE_OF_ID = {slot: code for code, slot in calendar.SLOTS.items()}


def available():
    return sys.platform == 'win32'


def eboot_base(log_path):
    """The eboot base of the newest launch the emulator log names, or None."""
    try:
        with open(log_path, 'rb') as f:
            head = f.read(LOG_HEAD)
    except OSError:
        return None
    found = EBOOT.findall(head)
    return int(found[-1], 16) if found else None


class WinMemory:
    """Read-only access to another process's memory (Windows)."""

    def __init__(self, pid):
        from ctypes import wintypes as wt
        k = ctypes.WinDLL('kernel32', use_last_error=True)
        k.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
        k.OpenProcess.restype = wt.HANDLE
        k.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t,
                                        ctypes.POINTER(ctypes.c_size_t)]
        k.ReadProcessMemory.restype = wt.BOOL
        k.VirtualQueryEx.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
        k.VirtualQueryEx.restype = ctypes.c_size_t
        k.CloseHandle.argtypes = [wt.HANDLE]
        self.k = k
        self.handle = k.OpenProcess(0x0010 | 0x0400, False, pid)    # PROCESS_VM_READ | PROCESS_QUERY_INFORMATION
        if not self.handle:
            raise OSError(f'cannot open the game for reading ({ctypes.get_last_error()})')

    def read(self, addr, size):
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t()
        if not self.handle or not self.k.ReadProcessMemory(self.handle, ctypes.c_void_p(addr), buf, size,
                                                           ctypes.byref(got)) or got.value != size:
            raise OSError(f'read of {size} bytes failed ({ctypes.get_last_error()})')
        return buf.raw

    def regions(self):
        """(start, size) of the committed, readable regions in HEAP."""
        class Info(ctypes.Structure):
            _fields_ = [('base', ctypes.c_ulonglong), ('alloc_base', ctypes.c_ulonglong),
                        ('alloc_protect', ctypes.c_ulong), ('partition', ctypes.c_ushort),
                        ('size', ctypes.c_ulonglong), ('state', ctypes.c_ulong), ('protect', ctypes.c_ulong),
                        ('type', ctypes.c_ulong)]
        info, addr, out = Info(), HEAP[0], []
        while addr < HEAP[1] and self.k.VirtualQueryEx(self.handle, ctypes.c_void_p(addr), ctypes.byref(info),
                                                       ctypes.sizeof(info)):
            if info.state == 0x1000 and not info.protect & (0x01 | 0x100):     # MEM_COMMIT; not NOACCESS / GUARD
                out.append((info.base, min(info.base + info.size, HEAP[1]) - info.base))
            addr = info.base + info.size
        return out

    def close(self):
        if self.handle:
            self.k.CloseHandle(self.handle)
            self.handle = None


class Moved(ValueError):
    """An object is no longer the attribute it was (the game freed or rebuilt its catalog)."""


def _object_ok(mem, obj, name, base):
    head = mem.read(obj, 0x18)
    vt, name_at, h = struct.unpack_from('<QQI', head)
    return vt == base + VTABLE and h == fnv1(name) and mem.read(name_at, len(name) + 1) == name.encode() + b'\0'


def _check(got, limits):
    for name, (low, high) in limits.items():
        if not all(low <= v <= high for v in got[name]):
            raise ValueError(f'{name} reads {got[name]}')


def _values(mem, obj, name, base, count):
    """The object's int32 values, re-resolved from the object on every read (the getters' way: the range object's first
    and last index, element size and align, the storage's u16 offset). ValueError when the object is not what it was."""
    head = mem.read(obj, 0x68)
    vt, _, h = struct.unpack_from('<QQI', head)
    rng, = struct.unpack_from('<Q', head, 0x20)
    size, align = struct.unpack_from('<II', head, 0x58)
    storage, = struct.unpack_from('<Q', head, 0x60)
    if vt != base + VTABLE or h != fnv1(name) or size != 4:
        raise Moved(f'{name}: the object changed')
    first, last = struct.unpack('<II', mem.read(rng + 0x24, 8))
    d, = struct.unpack('<H', mem.read(storage + 0x1c, 2))
    if last + 1 - first != count or not d:
        raise ValueError(f'{name}: {last + 1 - first} values' if d else f'{name}: no storage')
    stride = (size + align - 1) // align * align if align else size
    raw = mem.read(storage + d, stride * (count - 1) + size)
    return [struct.unpack_from('<i', raw, stride * i)[0] for i in range(count)]


def _objects(mem, base, names, span):
    """{name: [object]} of the named attribute objects in the memory `span(start, size)` gives for each region: a
    (from, to) range to read, or None."""
    needles = {struct.pack('<I', fnv1(n)): n for n in names}
    hits = {n: [] for n in names}
    for start, size in mem.regions():
        part = span(start, size)
        if part is None:
            continue
        lo, hi = part
        for at in range(lo, hi, CHUNK):
            try:
                data = mem.read(at, min(CHUNK, hi - at))
            except OSError:
                continue
            for needle, name in needles.items():
                i = data.find(needle)
                while i != -1:
                    obj = at + i - 0x10
                    if obj % 8 == 0 and len(hits[name]) < MAX_HITS:
                        hits[name].append(obj)
                    i = data.find(needle, i + 1)
    objs = {}
    for name, cands in hits.items():
        good = []
        for obj in cands:
            try:
                if _object_ok(mem, obj, name, base):
                    good.append(obj)
            except OSError:
                continue
        objs[name] = good
    return objs


def _heap(start, size):
    return (start, start + size) if HEAP[0] <= start < HEAP[1] else None


def find(mem, base, counts=None):
    """{name: object} of the live instance, or None (no live instance, or more than one). `counts` (a dict) gets how
    many objects each team stat name has near the live instance (1 = read; 0 or more = not read)."""
    objs = _objects(mem, base, {**ATTRS, **OPTIONAL}, _heap)
    live = []
    for obj in objs['Team_AbbrName']:
        try:
            if all(_values(mem, obj, 'Team_AbbrName', base, 2)):     # both teams set (a half-set pair: not yet)
                live.append(obj)
        except (OSError, ValueError):
            continue
    if len(live) != 1:
        return None
    anchor, out = live[0], {}
    for name in ATTRS:
        near = [o for o in objs[name] if abs(o - anchor) < INSTANCE_SPAN]
        if len(near) != 1:
            return None
        out[name] = near[0]
    for name in OPTIONAL:
        near = [o for o in objs[name] if abs(o - anchor) < INSTANCE_SPAN]
        if len(near) == 1:
            out[name] = near[0]
    # the team stats: only the live instance's own span is read for them (U8)
    lo, hi = anchor - INSTANCE_SPAN, anchor + INSTANCE_SPAN

    def near_anchor(start, size):
        a, b = max(start, lo), min(start + size, hi)
        return (a, b) if a < b else None

    for name, cands in _objects(mem, base, STATS, near_anchor).items():
        near = [o for o in cands if abs(o - anchor) < INSTANCE_SPAN]
        if counts is not None:
            counts[name] = len(near)
        if len(near) == 1:
            out[name] = near[0]
    return out


def teams_of(abbr_hashes, ids=None):
    """[home, away] app codes: by the abbreviation hashes (lab-proven), else by the game's team ids (the NHL clubs; a
    pair of one id twice is a bad read, refused), else None (a team the app has no code for: an international or
    custom one). Never a half pair."""
    by_name = [TEAM_OF.get(h & 0xffffffff) for h in abbr_hashes]
    if all(by_name):
        return by_name
    if ids and len(ids) == 2 and ids[0] != ids[1]:
        by_id = [CODE_OF_ID.get(i) for i in ids]
        if all(by_id):
            return by_id
    return None


class Reader:
    """The live score of one game process. snapshot() gives the lobby `state` ask's `live` ({score: [home, away],
    period (from 1), clock (seconds left), teams?}) or None. The first snapshot starts a scan (in `spawn`, a thread by
    default); a failed read or a value out of range stops the reader for good and closes the process handle. A catalog
    that moved (a Next round may rebuild it) gets a fresh scan, MOVES times."""

    def __init__(self, pid, log_path, open_memory=None, spawn=None, clock=time.monotonic, log=None, patient=False,
                 sleep=time.sleep):
        self.pid, self.log_path = pid, log_path
        # patient: never give up looking (the offline recorder's reader is made at the emulator's start, and a Play
        # start can take longer than the scan window to reach a game); it keeps the last gap between scans
        self.patient = patient
        self.open_memory = open_memory or WinMemory
        self.spawn = spawn or (lambda f: threading.Thread(target=f, daemon=True, name='live-scan').start())
        self.clock, self.sleep = clock, sleep
        self.log = log or (lambda text: None)
        self.lock = threading.RLock()
        self.mem = self.base = self.objs = None
        self.stopped = ''
        self.scans = 0
        self.moves = 0
        self.scanning = False
        self.last_scan = None
        self.ended = False          # a game over was read: hold until the next game's clock runs
        self.unnamed = set()        # the (abbreviations, ids) pairs already logged as not named
        self.last_out = None        # the last snapshot given: logged when the game ends (the stats to check)
        # (box, problems) -> None: called once per game, in its own thread, with the box score read at the game's end
        # (boxscore.py; box None when it could not be read). None = no box score read.
        self.on_end = None

    def snapshot(self):
        with self.lock:
            if self.stopped:
                return None
            if self.objs is None:
                self._maybe_scan()
            if self.objs is None or self.stopped:
                return None
            try:
                got = {name: _values(self.mem, obj, name, self.base, ATTRS[name]) for name, obj in self.objs.items()
                       if name in ATTRS}
                _check(got, GATE)
                if got['Game_IsGameOver'][0]:
                    if not self.ended:
                        self._log_last('the game ended')
                        if self.on_end is not None:
                            self.spawn(lambda score=list(got['Team_Score']), abbr=list(got['Team_AbbrName']):
                                       self._read_box(score, abbr))
                    self.ended = True
                if got['Game_GameTime'][0] <= 0 or got['Game_IsGameOver'][0]:
                    return None     # before the opening faceoff (the clock reads -1 there) or after the end
                _check(got, LIMITS)
                if self.ended and got['Game_Period'][0] == 0 and got['Game_Clock'][0] >= START_CLOCK:
                    return None     # lab l6: quitting a finished game read 0-0, 1st, 20:00 for 2 s
                self.ended = False
                extra = self._optional()
            except Moved as err:
                self.moves += 1
                if self.moves > MOVES:
                    self._stop(f'live score off for this game: {err}')
                else:
                    self.objs, self.scans, self.last_scan = None, 0, None     # the next snapshot scans again
                    self.log(f'live score: {err}; looking again')
                return None
            except (OSError, ValueError) as err:
                self._stop(f'live score off for this game: {err}')
                return None
        out = {'score': got['Team_Score'], 'period': got['Game_Period'][0] + 1, 'clock': got['Game_Clock'][0]}
        ids = extra.get('Team_Id')
        out_teams = teams_of(got['Team_AbbrName'], ids)
        if out_teams:
            out['teams'] = out_teams
        else:
            self._log_unnamed(got['Team_AbbrName'], ids)
        if 'Team_TotalShots' in extra:
            out['shots'] = extra['Team_TotalShots']
        for name, key in STATS.items():
            if name in extra:
                out[key] = extra[name]
        self.last_out = out
        return out

    def _log_last(self, why):
        """The last read of a game in the app log, once: its stats beside the game's own end screen tell whether the
        names read what they say (U8: only the shots are lab-checked)."""
        last, self.last_out = self.last_out, None
        if last:
            self.log(f'live score: last read before {why}: '
                     + ', '.join(f'{k} {v}' for k, v in last.items() if k != 'teams'))

    def _log_unnamed(self, abbr, ids):
        """One line per pair of teams not named, with what was read, so a game saved as HOME-AWAY says why."""
        key = (tuple(h & 0xffffffff for h in abbr), tuple(ids) if ids else None)
        with self.lock:
            if key in self.unnamed:
                return
            self.unnamed.add(key)
        self.log('live score: teams not named (abbreviation hashes %s, team ids %s)'
                 % (' '.join(f'{h:08x}' for h in key[0]), list(ids) if ids else 'not read'))

    def _optional(self):
        """(under the lock) {name: values} of the OPTIONAL objects found; one that fails a read or its limits is
        dropped for this game (logged once) and the score reads on."""
        out = {}
        for name in [n for n in (*OPTIONAL, *STATS) if n in self.objs]:
            try:
                got = _values(self.mem, self.objs[name], name, self.base, OPTIONAL.get(name, 2))
                low, high = OPTIONAL_LIMITS.get(name) or STATS_LIMITS[name]
                if not all(low <= v <= high for v in got):
                    raise ValueError(f'{name} reads {got}')
                out[name] = got
            except (OSError, ValueError) as err:
                del self.objs[name]
                self.log(f'live score: {name} not read any more ({err})')
        return out

    def _read_box(self, score, abbr):
        """The box score of the game that just ended (boxscore.py), handed to on_end. Like _scan it reads without the
        lock (snapshot() answers meanwhile) and holds `scanning`, so a close() leaves the handle open to its end; any
        failure hands on None."""
        from . import boxscore
        box, problems = None, ['not read']
        with self.lock:
            if self.stopped or self.objs is None or self.scanning:
                return
            self.scanning = True
            mem, base, objs = self.mem, self.base, dict(self.objs)
        try:
            ids = shots = None
            if 'Team_Id' in objs:
                ids = _values(mem, objs['Team_Id'], 'Team_Id', base, 2)
            if 'Team_TotalShots' in objs:
                shots = _values(mem, objs['Team_TotalShots'], 'Team_TotalShots', base, 2)
            found = boxscore.find(mem, base, objs['Team_AbbrName'])
            raw = boxscore.read(mem, base, objs['Team_AbbrName'], found)
            box, problems = boxscore.build(raw, score, shots, teams_of(abbr, ids))
            if problems:
                self.log('box score not kept: ' + '; '.join(problems))
                self.log('box score arrays: ' + boxscore.describe(raw))
                box = None
            else:
                self.log(f'box score read: {len(box["skaters"])} skaters, {len(box["goalies"])} goalies, '
                         f'{box["ending"]}')
                box['stars'] = self._wait_stars(mem, base, found, raw)
        except Exception as err:    # noqa: BLE001 (no box score is a missing line in a league file, never a crash)
            self.log(f'box score not read: {err}')
            box, problems = None, [str(err)]
        finally:
            with self.lock:
                self.scanning = False
                if self.stopped:
                    self._close_memory()
        try:
            self.on_end(box, problems)
        except Exception as err:    # noqa: BLE001
            self.log(f'box score not sent: {err}')

    def _wait_stars(self, mem, base, found, raw):
        """The three stars once the game has set them (boxscore.stars): watched until they change from the game-over
        values and name three dressed players, for STAR_WAIT seconds. Unchanged values are kept when both readings
        agree (boxscore.settled); else [] (the lines go without)."""
        from . import boxscore
        if not all(n in found for n in boxscore.STARS):
            return []
        first = [(raw.get(n) or [None])[0] for n in boxscore.STARS]
        for _ in range(int(boxscore.STAR_WAIT / boxscore.STAR_GAP)):
            self.sleep(boxscore.STAR_GAP)
            try:
                now = [boxscore.array(mem, found[n], n, base)[0] for n in boxscore.STARS]
            except (OSError, ValueError, IndexError) as err:
                self.log(f'three stars not read: {err}')
                return []
            if now != first:
                got = boxscore.stars(raw, now)
                if got is not None:
                    self.log(f'three stars read: {now}')
                    return got
        got = boxscore.settled(raw, first)
        if got is not None:
            self.log(f'three stars read (unchanged): {first}')
            return got
        self.log(f'three stars not set in {boxscore.STAR_WAIT} s: {first}')
        return []

    def _maybe_scan(self):
        if self.scanning or (self.last_scan is not None and
                             self.clock() - self.last_scan < SCAN_GAPS[min(self.scans, len(SCAN_GAPS)) - 1]):
            return
        self.scanning = True
        self.scans += 1
        self.last_scan = self.clock()
        self.spawn(self._scan)

    def _scan(self):
        """One scan. The lock is not held while it reads (snapshot() answers None meanwhile); a close() during it
        leaves the handle to the scan's end."""
        try:
            with self.lock:
                if self.stopped:
                    return
                # Read the base again at every scan until the game is found. The emulator writes its log in
                # chunks, so early in a start the line is not there yet (owner's Play start 2026-12-13: the offline
                # recorder asked 2 s after launch and stopped for the whole run), and a log read that early could
                # still be the last launch's. No base yet = look again at the next gap, like a scan that finds nothing.
                base = eboot_base(self.log_path)
                if base is None:
                    if self.scans > len(SCAN_GAPS) and not self.patient:
                        self._stop('live score off: the emulator log names no eboot base')
                    return
                self.base = base
                if self.mem is None:
                    self.mem = self.open_memory(self.pid)
                mem, base = self.mem, self.base
            counts = {}
            found = find(mem, base, counts)
            with self.lock:
                if self.stopped:
                    return
                if found:
                    self.objs = found
                    odd = ', '.join(f'{STATS[n]} {c}' for n, c in counts.items() if c != 1)
                    self.log(f'live score: reading the game (scan {self.scans}); team stats found '
                             f'{sum(c == 1 for c in counts.values())} of {len(STATS)}' + (f' (not read: {odd})' if odd else ''))
                elif self.scans > len(SCAN_GAPS) and not self.patient:
                    self._stop('live score off: no live game data found')
        except Exception as err:    # noqa: BLE001 (an OSError, or a bug: either way no live score, never a crash)
            self._stop(f'live score off: {err}')
        finally:
            with self.lock:
                self.scanning = False
                if self.stopped:
                    self._close_memory()

    def _stop(self, why):
        """Stop for good; the handle closes now, or at the end of a scan that is reading."""
        with self.lock:
            if not self.stopped:
                self._log_last('the reader stopped')      # the game closed mid-game: what it read last
                self.stopped = why
                if why != 'closed':
                    self.log(why)
            self.objs = None
            if not self.scanning:
                self._close_memory()

    def _close_memory(self):
        if self.mem is not None:
            try:
                self.mem.close()
            finally:
                self.mem = None

    def close(self):
        self._stop('closed')


# --- 1.03 A1: the moving rink's positions (docs/notes/live-games.md "P1 positions", labs p1 and p2) ---------------------
PUCK = 0x6061160                # eboot offset: the puck's x, y, z (float32, metres; X across, Y up, Z along)
SLOTS = 0x60e3050               # eboot offset: 14 player records; record k starts at SLOTS + k * SLOT_SIZE (x, y, z first)
SLOT_SIZE = 0x750
SIDE_SLOTS = 7                  # slots 0-6 home, 7-13 away; slot 0 / 7 the goalie
HALF_X, HALF_Z = 13.5, 31.0     # metres: a value past these (the boards plus a margin) is not a position on the ice
OFF = 400                       # decimetres: an empty slot's x and z (overtime_core/replayfmt.py OFF)
SAMPLE_GAP = 1 / 30             # seconds between reads
KEEP_GAP = 0.25                 # seconds: an unchanged frame is still kept this often (while the game is on)
TAP_ROWS = 120                  # frames a tap keeps per kind until its consumer pulls them (oldest dropped)
LIVE_EVERY = 0.5                # seconds between the sampler's looks at the score reader (the gate and the meta)
LIVE_HOLD = 2.0                 # seconds a last good look keeps the gate open


def _dm(value):
    return int(round(value * 10))


def positions(block, puck):
    """(puck [x, z] or None, home flat list, away flat list) in decimetres from the raw slot block and puck bytes. A
    puck past the bounds (over the glass) gives None; an empty or out-of-bounds slot gives (OFF, OFF)."""
    x, _, z = struct.unpack_from('<3f', puck)
    pk = [_dm(x), _dm(z)] if math.isfinite(x) and math.isfinite(z) and abs(x) <= HALF_X and abs(z) <= HALF_Z else None
    sides = ([], [])
    for k in range(2 * SIDE_SLOTS):
        sx, sy, sz = struct.unpack_from('<3f', block, k * SLOT_SIZE)
        on = (all(math.isfinite(v) for v in (sx, sy, sz)) and (sx, sy, sz) != (0.0, 0.0, 0.0)
              and abs(sx) <= HALF_X and abs(sz) <= HALF_Z)
        sides[k // SIDE_SLOTS].extend((_dm(sx), _dm(sz)) if on else (OFF, OFF))
    return pk, sides[0], sides[1]


class Tap:
    """One consumer's view of a Sampler (replayup.FrameSource): frames() gives the frames since its last call."""

    def __init__(self, sampler):
        self.sampler = sampler
        self.puck, self.skaters = [], []

    def _put(self, puck, skaters):
        if puck is not None:
            self.puck = (self.puck + [puck])[-TAP_ROWS:]
        if skaters is not None:
            self.skaters = (self.skaters + [skaters])[-TAP_ROWS:]

    def _clear(self):
        self.puck, self.skaters = [], []

    def frames(self):
        with self.sampler.lock:
            got = {'puck': self.puck, 'skaters': self.skaters}
            self.puck, self.skaters = [], []
        return got

    def meta(self):
        return self.sampler.meta()


class Sampler:
    """The puck and the 14 player slots of one game, read every SAMPLE_GAP seconds on a low-priority thread, only while
    the score reader sees a game on (its snapshot, looked at every LIVE_EVERY seconds, is also the frames' meta). A
    frame is kept when it changed or KEEP_GAP after the last kept one, in decimetres, on epoch milliseconds. A failed
    read stops it for good (the game closed); it never writes. Consumers take a tap() each."""

    def __init__(self, reader, open_memory=None, clock=time.time, sleep=time.sleep, log=None):
        self.reader = reader
        self.open_memory = open_memory or WinMemory
        self.clock, self.sleep = clock, sleep
        self.log = log or (lambda text: None)
        self.lock = threading.Lock()
        self.taps = []
        self.mem = self.base = None
        self.stopped = ''
        self.last_live = None       # (clock, snapshot) of the reader's last good answer
        self.looked = None
        self.kept = None            # (clock, puck, home, away) of the last kept frame
        self.thread = None

    def tap(self):
        t = Tap(self)
        with self.lock:
            self.taps.append(t)
        return t

    def untap(self, t):
        with self.lock:
            if t in self.taps:
                self.taps.remove(t)

    def meta(self):
        with self.lock:
            live = self.last_live[1] if self.last_live else None
        if not live:
            return None
        out = {'period': live['period'], 'clock': live['clock'], 'score': list(live['score'])}
        if live.get('teams'):
            out['teams'] = list(live['teams'])
        for key in STAT_KEYS:
            if live.get(key):
                out[key] = list(live[key])
        return out

    def start(self):
        with self.lock:
            if self.thread is None and not self.stopped:
                self.thread = threading.Thread(target=self._run, daemon=True, name='live-sampler')
                self.thread.start()
        return self

    def stop(self, why='closed'):
        with self.lock:
            if not self.stopped:
                self.stopped = why
        if self.thread is None:
            self._close()

    def live(self):
        """The reader saw a game on within LIVE_HOLD seconds."""
        with self.lock:
            return self.last_live is not None and self.clock() - self.last_live[0] <= LIVE_HOLD

    def _close(self):
        if self.mem is not None:
            try:
                self.mem.close()
            finally:
                self.mem = None

    def _run(self):
        try:
            while not self.stopped:
                try:
                    self.step()
                except Exception as err:    # noqa: BLE001 - a bug ends the positions for this game, never quietly
                    self.log('Live positions stopped: %s' % type(err).__name__)
                    self.stopped = 'error'
                    break
                self.sleep(SAMPLE_GAP)
        finally:
            self._close()

    def _look(self, now):
        if self.looked is not None and now - self.looked < LIVE_EVERY:
            return
        self.looked = now
        try:
            live = self.reader.snapshot()
        except Exception:   # noqa: BLE001 (a reader bug: no gate, no frames; the reader's owner logs it)
            live = None
        if live:
            with self.lock:
                self.last_live = (now, live)

    def step(self):
        """One read (tests call it). Returns True when a frame was kept."""
        now = self.clock()
        self._look(now)
        if self.reader.stopped and self.reader.stopped != 'closed':
            self.stop('the score reader gave up')
        if self.stopped:
            return False
        if not self.live():
            with self.lock:
                for t in self.taps:
                    t._clear()      # out of a match: nothing old is sent when the next one starts
                self.kept = None
            return False
        try:
            if self.mem is None:
                self.base = self.reader.base if self.reader.base is not None else eboot_base(self.reader.log_path)
                if self.base is None:
                    raise OSError('no eboot base')
                self.mem = self.open_memory(self.reader.pid)
            block = self.mem.read(self.base + SLOTS, 2 * SIDE_SLOTS * SLOT_SIZE)
            puck = self.mem.read(self.base + PUCK, 12)
        except OSError as err:
            self.log(f'live positions off for this game: {err}')
            self.stop('read failed')
            return False
        pk, home, away = positions(block, puck)
        if self.kept is not None and now - self.kept[0] < KEEP_GAP and self.kept[1:] == (pk, home, away):
            return False
        ms = int(now * 1000)
        with self.lock:
            self.kept = (now, pk, home, away)
            for t in self.taps:
                t._put([ms] + pk if pk is not None else None, [ms, home, away])
        return True


def main(argv):
    pid, log_path = int(argv[0]), argv[1]
    seconds = float(argv[2]) if len(argv) > 2 else 60.0
    reader = Reader(pid, log_path, spawn=lambda f: f(), log=print)
    end = time.monotonic() + seconds
    try:
        while time.monotonic() < end and not reader.stopped:
            print(time.strftime('%H:%M:%S'), reader.snapshot(), flush=True)
            time.sleep(0.25)
    finally:
        reader.close()
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
