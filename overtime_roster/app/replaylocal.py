"""1.03 A3: offline games recorded on this PC, kept in the app's replays folder. Nothing here is sent.

A `Recorder` pulls a frame source (see replayup.FrameSource) while a game runs; `stop()` writes the game as
<YYYYMMDD-HHMM>-<HOME>-<AWAY>.json.gz (replayfmt.pack: a gzip JSON document) and then keeps the folder under its cap
by dropping the oldest files. Goals come from the score changes in the meta.

The document (the online store writes the same shape, with kind 'online'):
  {v: 1, kind, teams: {home, away}, score: [h, a], start, end, date, goals: [{ms, period, clock, side}],
   puck: [[ms, x, z]], skaters: [[ms, home, away]], heat: {...}}
The file is overtime_core/replayfmt.py: pack(header, puck, skaters) -> bytes, unpack(bytes) -> dict (v, header
keys, puck, skaters), heat_report(samples) -> {home, away, periods} with samples (period, home, away) per frame.
"""
import os
import re
import threading
import time

from overtime_core import replayfmt

from . import replayup as RU

FOLDER_CAP = 2 * 1024 ** 3          # bytes: the oldest local replays drop past this
MAX_ROWS = 400000                   # frames a kind a game keeps in memory (about 3.7 h at 30/s)
MAX_GOALS = 200
ID = re.compile(r'^\d{8}-\d{4}-[A-Z]{2,4}-[A-Z]{2,4}(?:-\d{1,3})?$')
SUFFIX = '.json.gz'
GRID_KEYS = 16
GRID_ROWS = 64
GRID_VALUE = 10 ** 7
GRID_DEPTH = 6
MAX_INFLATED = 96 * 1024 ** 2    # bytes a replay file may inflate to (MAX_ROWS of both kinds fit)
_LISTED = {}                     # path -> ((mtime_ns, size), list row): the list does not inflate a file twice


def _team(code):
    return code if isinstance(code, str) and RU.TEAM.fullmatch(code) else None


def _grid(obj, depth=0):
    """A heat grid re-checked: dicts (at most GRID_KEYS keys), lists (at most GRID_ROWS), ints in 0..GRID_VALUE."""
    if depth > GRID_DEPTH:
        return None
    if isinstance(obj, dict):
        if len(obj) > GRID_KEYS or not all(isinstance(k, str) and len(k) <= 16 for k in obj):
            return None
        out = {k: _grid(v, depth + 1) for k, v in obj.items()}
        return None if any(v is None for v in out.values()) else out
    if isinstance(obj, list):
        if len(obj) > GRID_ROWS:
            return None
        out = [_grid(v, depth + 1) for v in obj]
        return None if any(v is None for v in out) else out
    if RU.valid_int(obj, 0, GRID_VALUE):
        return obj
    return None


def clean_replay(doc):
    """A replay document re-checked (every value the page or the app reads): version 1, kind, teams, score, times,
    goals, frames and the heat grid. Raises ReplayError on anything else; returns a fresh dict."""
    if not isinstance(doc, dict) or doc.get('v') != 1 or doc.get('kind') not in ('local', 'online'):
        raise RU.ReplayError('not a replay')
    teams = doc.get('teams')
    if not isinstance(teams, dict) or _team(teams.get('home')) is None or _team(teams.get('away')) is None:
        raise RU.ReplayError('teams')
    score = doc.get('score')
    if not isinstance(score, list) or len(score) != 2 or not all(RU.valid_int(s, 0, 99) for s in score):
        raise RU.ReplayError('score')
    for key in ('start', 'end', 'date'):
        if not RU.valid_int(doc.get(key), 0, 10 ** 15):
            raise RU.ReplayError(key)
    goals = []
    for g in (doc.get('goals') or [])[:MAX_GOALS]:
        if not isinstance(g, dict) or not RU.valid_int(g.get('ms'), 0, 10 ** 15) or g.get('side') not in RU.SIDES:
            continue
        if not RU.valid_int(g.get('period'), 0, 8) or not RU.valid_int(g.get('clock'), 0, 3600):
            continue
        goals.append({'ms': g['ms'], 'period': g['period'], 'clock': g['clock'], 'side': g['side']})
    heat = _grid(doc.get('heat'))
    if not isinstance(heat, dict) or not _heat_ok(heat):
        raise RU.ReplayError('heat')
    return {'v': 1, 'kind': doc['kind'], 'teams': {'home': teams['home'], 'away': teams['away']},
            'score': list(score), 'start': doc['start'], 'end': doc['end'], 'date': doc['date'], 'goals': goals,
            'puck': RU.clean_puck(doc.get('puck'), limit=MAX_ROWS), 'skaters': RU.clean_skaters(doc.get('skaters'),
                                                                                             limit=MAX_ROWS),
            'heat': heat}


def _shape_ok(grid):
    return (isinstance(grid, list) and len(grid) == replayfmt.COLS
            and all(isinstance(col, list) and len(col) == replayfmt.ROWS for col in grid))


def _heat_ok(heat):
    """The heat's grids are COLS x ROWS (the page indexes them so): home, away, and each period's home and away. An
    empty heat (a game with no skater frames) is fine."""
    if not heat:
        return True
    if not _shape_ok(heat.get('home')) or not _shape_ok(heat.get('away')):
        return False
    periods = heat.get('periods', {})
    return isinstance(periods, dict) and all(
        isinstance(p, dict) and _shape_ok(p.get('home')) and _shape_ok(p.get('away')) for p in periods.values())


def _shifted(rows, base):
    return [[r[0] + base] + list(r[1:]) for r in rows if isinstance(r, list) and r and RU.valid_int(r[0], 0, 10 ** 15)]


def from_store(doc):
    """The replay store's file (overtime_core/replayfmt.py: teams a list or null, goals as lists, no kind, score or
    date) as the app's replay document; the score is the goals counted. A document already in the app's shape (a
    local replay: it has `kind`) is returned as it is. clean_replay checks the result."""
    if not isinstance(doc, dict) or 'kind' in doc:
        return doc
    teams = doc.get('teams')
    home, away = teams if isinstance(teams, list) and len(teams) == 2 else ('HOME', 'AWAY')
    # the store rebases frame and goal ms to 0 at `start` (replayfmt); the app's documents are absolute, as the page
    # draws at start + t (review: store replays drew frozen, goal marks before the start)
    base = doc.get('start') if RU.valid_int(doc.get('start'), 0, 10 ** 15) else 0
    goals = []
    for g in doc.get('goals') or []:
        if isinstance(g, list) and len(g) == 4 and RU.valid_int(g[0], 0, 10 ** 15):
            goals.append({'ms': g[0] + base, 'period': g[1], 'clock': g[2] if g[2] is not None else 0, 'side': g[3]})
    score = [sum(1 for g in goals if g['side'] == side) for side in RU.SIDES]
    return {'v': doc.get('v'), 'kind': 'online', 'teams': {'home': home, 'away': away}, 'score': score,
            'start': doc.get('start'), 'end': doc.get('end'), 'date': doc.get('start'), 'goals': goals,
            'puck': _shifted(doc.get('puck') or [], base), 'skaters': _shifted(doc.get('skaters') or [], base),
            'heat': doc.get('heat')}


def replay_bytes(raw):
    """A replay file's bytes (gzip JSON) read and re-checked."""
    if not isinstance(raw, (bytes, bytearray)) or len(raw) > RU.MAX_REPLAY:
        raise RU.ReplayError('replay bytes')
    try:
        doc = replayfmt.unpack(bytes(raw), limit=MAX_INFLATED)
    except Exception as err:    # noqa: BLE001 - any unreadable file is a bad replay, nothing more
        raise RU.ReplayError('unreadable replay') from err
    return clean_replay(from_store(doc))


def _valid_id(replay_id):
    if not isinstance(replay_id, str) or not ID.fullmatch(replay_id):
        raise RU.ReplayError('replay id')
    return replay_id


def list_replays(folder):
    """The local replays, newest first: [{id, size, teams: {home, away}, score, date (epoch s)}]. A file that cannot be
    read is skipped."""
    if not os.path.isdir(folder):
        return []
    rows = []
    for name in os.listdir(folder):
        if not name.endswith(SUFFIX) or not ID.fullmatch(name[:-len(SUFFIX)]):
            continue
        path = os.path.join(folder, name)
        try:
            st = os.stat(path)
            stamp = (st.st_mtime_ns, st.st_size)
            known = _LISTED.get(path)
            if known is not None and known[0] == stamp:
                rows.append(dict(known[1]))
                continue
            with open(path, 'rb') as fh:
                doc = replay_bytes(fh.read())
        except (OSError, RU.ReplayError):
            continue
        row = {'id': name[:-len(SUFFIX)], 'size': st.st_size, 'teams': doc['teams'], 'score': doc['score'],
               'date': doc['date']}
        _LISTED[path] = (stamp, row)
        rows.append(dict(row))
    rows.sort(key=lambda r: r['id'], reverse=True)      # the id starts with the local time: newest first
    return rows


def load_replay(folder, replay_id):
    """One local replay (clean_replay's dict). ReplayError when the id is not one or the file is not readable."""
    path = os.path.join(folder, _valid_id(replay_id) + SUFFIX)
    try:
        with open(path, 'rb') as fh:
            return replay_bytes(fh.read())
    except OSError:
        raise RU.ReplayError('no such replay') from None


def delete_replay(folder, replay_id):
    """Delete one local replay. True when it was there."""
    path = os.path.join(folder, _valid_id(replay_id) + SUFFIX)
    try:
        os.remove(path)
        return True
    except FileNotFoundError:
        return False


def _enforce_cap(folder, cap, keep):
    """Drop the oldest files while the folder is over `cap` bytes (never `keep`)."""
    rows = list_sizes(folder)
    total = sum(size for _, size in rows)
    for name, size in sorted(rows):                     # the id starts with the time: oldest first
        if total <= cap or len(rows) <= 1:
            break
        if name == keep:
            continue
        try:
            os.remove(os.path.join(folder, name))
            total -= size
        except OSError:
            pass


def list_sizes(folder):
    out = []
    for name in os.listdir(folder) if os.path.isdir(folder) else []:
        if name.endswith(SUFFIX) and ID.match(name[:-len(SUFFIX)]):
            try:
                out.append((name, os.path.getsize(os.path.join(folder, name))))
            except OSError:
                pass
    return out


class Recorder:
    """Records one offline game from `source`. `start()` pulls on a thread every `tick` seconds; `stop()` ends it and
    writes the file. `pump()` does one pull (tests call it). Nothing is sent."""

    def __init__(self, source, folder, clock=time.time, cap=FOLDER_CAP, tick=0.5, min_ms=0):
        self.source = source
        self.folder = folder
        self.clock = clock
        self.cap = cap
        self.tick = tick
        self.min_ms = min_ms     # a game shorter than this is not written (stop() returns None)
        self.lock = threading.Lock()
        self.started = clock()
        self.puck, self.skaters = [], []
        self.teams = None
        self.score = None
        self.period, self.clk = 0, 0
        self.goals = []
        self.samples = []       # (period, home, away) per skater frame: heat_report's input
        self.truncated = False
        self.thread = None
        self.written = None
        self._stop = threading.Event()

    def start(self):
        with self.lock:
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, daemon=True, name='replay-record')
                self.thread.start()
        return self

    def _run(self):
        while not self._stop.wait(self.tick):
            self.pump()

    def pump(self):
        try:
            got = self.source.frames()
            meta = RU.clean_meta(self.source.meta())
        except Exception:  # noqa: BLE001 - a source bug ends nothing here; the game's file still gets written
            return
        with self.lock:
            if meta is not None:
                self._meta(meta)    # first: the frames of this pump belong to the period the meta names
            if isinstance(got, dict):
                self._add(self.puck, RU.clean_puck(got.get('puck'), limit=MAX_ROWS))
                before = len(self.skaters)
                self._add(self.skaters, RU.clean_skaters(got.get('skaters'), limit=MAX_ROWS))
                period = max(self.period, 1)    # lab a1: frames before the first meta made a period "0" heat grid
                self.samples.extend((period, row[1], row[2]) for row in self.skaters[before:])

    def _add(self, rows, new):
        room = MAX_ROWS - len(rows)
        if len(new) > room:
            self.truncated = True
        rows.extend(new[:max(room, 0)])

    def _meta(self, meta):
        if 'teams' in meta:
            self.teams = meta['teams']
        if 'period' in meta:
            self.period = meta['period']
        if 'clock' in meta:
            self.clk = meta['clock']
        score = meta.get('score')
        if score is None:
            return
        if self.score is not None and len(self.goals) < MAX_GOALS:
            for side, before, now in (('home', self.score[0], score[0]), ('away', self.score[1], score[1])):
                for _ in range(max(0, now - before)):
                    if len(self.goals) < MAX_GOALS:
                        self.goals.append({'ms': int(self.clock() * 1000), 'period': self.period, 'clock': self.clk,
                                           'side': side})
        self.score = list(score)

    def stop(self):
        """End the recording and write it. Returns the replay id, or None when no frames came."""
        self._stop.set()
        thread = self.thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)
        self.pump()
        return self.finish()

    def read_ms(self):
        """How much play the frames so far cover, in ms (0 with none): the app log's reason for a game not kept."""
        with self.lock:
            rows = [r for r in (self.puck, self.skaters) if r]
            return max(r[-1][0] for r in rows) - min(r[0][0] for r in rows) if rows else 0

    def finish(self):
        with self.lock:
            if not self.puck and not self.skaters:
                return None
            firsts = [rows[0][0] for rows in (self.puck, self.skaters) if rows]
            lasts = [rows[-1][0] for rows in (self.puck, self.skaters) if rows]
            if max(lasts) - min(firsts) < self.min_ms:
                return None
            home, away = self.teams or ('HOME', 'AWAY')
            header = {'kind': 'local', 'teams': {'home': home, 'away': away},
                      'score': list(self.score or [0, 0]), 'start': min(firsts), 'end': max(lasts),
                      'date': int(self.started), 'goals': list(self.goals),
                      'heat': replayfmt.heat_report(self.samples)}
            clean_replay({**header, 'v': 1, 'puck': self.puck, 'skaters': self.skaters})    # the file is what it says
            raw = replayfmt.pack(header, self.puck, self.skaters)
            stamp = time.strftime('%Y%m%d-%H%M', time.localtime(self.started))
            name = _unique(self.folder, '%s-%s-%s' % (stamp, home, away))
            os.makedirs(self.folder, exist_ok=True)
            path = os.path.join(self.folder, name + SUFFIX)
            tmp = path + '.part'
            with open(tmp, 'wb') as fh:
                fh.write(raw)
            os.replace(tmp, path)
            self.written = name
        _enforce_cap(self.folder, self.cap, name)
        return name


def _unique(folder, base):
    name, n = base, 1
    while os.path.exists(os.path.join(folder, name + SUFFIX)):
        n += 1
        name = '%s-%d' % (base, n)
    return name
