"""Each game's shadPS4 log, kept after the game closed, and what became of it (1.01, plan C2).

shadPS4 writes one log, `user/log/shad_log.txt`, and the next start empties it: a crash's log was gone once the player
tried again. After every game (the lobby's watch and Setup's Play watch both call multiplayer_ctl.after_game) the log
is copied into app_dir('logs', 'games'), cut like crashreport.cap_log and scrubbed (crashreport.scrub with the
player's own ShadNet details), so the Logs window shows, sends and zips it as it is on disk.

index.json records each kept log, newest first: its source (path, mtime, size: two watchers of one game keep it once),
when it ended, whether it crashed (the crash line and the kind in words), the saves it mounted, how it was started,
the exit code, and the report sent for it (its id, or why it did not go). The newest KEEP logs stay, at most
MAX_BYTES in all. Nothing here raises on a disk error: a log must never stop the end of a game.
"""
import collections
import json
import os
import re
import threading
import time

from . import crashreport as CR, paths

KEEP, MAX_BYTES = 10, 50 << 20
PREFIX, SUFFIX, INDEX = 'shad_log-', '.txt', 'index.json'
NAME = re.compile(r'^shad_log-\d{8}-\d{6}(?:-\d+)?\.txt$')
_lock = threading.Lock()
_failed = collections.deque(maxlen=KEEP)  # sources whose copy failed this run: their game's end counts once all the same


def folder():
    return paths.app_dir('logs', 'games')


def _load(where):
    """The index rows. No index, or a broken one (not JSON, not a list): rebuilt from the kept logs on disk ([] when
    there are none), so a prune after it never deletes them (1.01 reviews). Any other read error (locked, a folder)
    raises OSError: the callers give up for now and nothing is pruned. The rebuild reads the kept logs (at most
    MAX_BYTES) under _lock; it only runs when the index is gone or broken."""
    try:
        with open(os.path.join(where, INDEX), encoding='utf-8') as f:
            rows = json.load(f)
    except (FileNotFoundError, ValueError):
        return _rebuild(where)
    if not isinstance(rows, list):
        return _rebuild(where)
    return [r for r in rows if isinstance(r, dict) and isinstance(r.get('name'), str) and NAME.match(r['name'])]


def _facts(text, exit_code=None):
    """The index facts read from a log's text and its exit code (1.02 C6: crashreport.crashed's rule): crash line,
    kind, saves (1.03: also their mounts, the last mounted last, for the Logs window's saves row), lines."""
    crashed = CR.crashed(text, exit_code)
    return {'crashed': crashed, 'line': CR.crash_line(text, exit_code) if crashed else '',
            'kind': CR.crash_kind(text, exit_code) if crashed else '', 'saves': CR.saves_in(text),
            'mounts': CR.mounts(text),
            'lines': text.count('\n') + (0 if text.endswith('\n') else 1)}


def _rebuild(where):
    """Index rows for the kept logs in `where`, read back from the files (already cut and scrubbed); source, exit code
    and report are not known any more."""
    rows = []
    for name in os.listdir(where):
        if not NAME.match(name):
            continue
        path = os.path.join(where, name)
        try:
            when = int(os.path.getmtime(path))
            with open(path, encoding='utf-8', errors='replace') as f:
                text = f.read()
        except OSError:
            continue
        rows.append({'name': name, 'src': None, 'when': when, 'source': '', 'exit_code': None, **_facts(text),
                     'report': '', 'error': ''})
    return sorted(rows, key=lambda r: r['when'], reverse=True)


def _write(path, text):
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)
    os.replace(tmp, path)


def _save(where, rows):
    _write(os.path.join(where, INDEX), json.dumps(rows, indent=1))


def _name(where, stamp, taken):
    name = f'{PREFIX}{time.strftime("%Y%m%d-%H%M%S", time.localtime(stamp))}{SUFFIX}'
    n = 2
    while name in taken or os.path.exists(os.path.join(where, name)):
        name = f'{PREFIX}{time.strftime("%Y%m%d-%H%M%S", time.localtime(stamp))}-{n}{SUFFIX}'
        n += 1
    return name


def keep(src, text=None, extra=(), source='', exit_code=None, where=None):
    """(entry, new): shadPS4's log at `src` kept as shad_log-<its time>.txt (text: the log as already read, else read
    here). new is False when this same log (path, mtime, size) was kept already (entry: that one) or there is no
    log to keep (entry None: no file, or an empty one from a start that failed at once). (None, True): a game ended
    but its log could not be written here (the reports still read `text`); the same log again after that is never new
    (the second watcher of one game, 1.01 review), even when its copy works then."""
    try:
        st = os.stat(src)
        if text is None:
            with open(src, encoding='utf-8', errors='replace') as f:
                text = f.read()
    except (OSError, TypeError, ValueError):
        return None, False
    if not (text or '').strip():
        return None, False
    key = [os.path.normcase(os.path.abspath(src)), int(st.st_mtime * 1000), st.st_size]
    try:
        where = where or folder()
        with _lock:
            rows = _load(where)
            for row in rows:
                if row.get('src') == key and os.path.isfile(os.path.join(where, row['name'])):
                    return row, False
            name = _name(where, st.st_mtime, {r['name'] for r in rows})
            # 1.02 C6: judged with its exit code (0 = a normal close, as the 1.01 reports showed); the app's own stop of
            # shadPS4 comes here as 'restart' without one
            facts = _facts(text, exit_code if source != 'restart' else None)
            facts['line'] = CR.scrub(facts['line'], extra)   # shown in the window and in Copy summary, like the file
            entry = {'name': name, 'src': key, 'when': int(st.st_mtime), 'source': source or '',
                     'exit_code': exit_code if isinstance(exit_code, int) and not isinstance(exit_code, bool) else None,
                     **facts, 'report': '', 'error': ''}
            _write(os.path.join(where, name), CR.scrub(CR.cap_log(text), extra))
            rows = [entry] + [r for r in rows if r['name'] != name]
            rows = _prune(where, rows)
            _save(where, rows)
            again = key in _failed          # its first copy failed: that end was handled (reported) already
        return entry, not again
    except OSError:
        with _lock:
            if key in _failed:
                return None, False
            _failed.append(key)
        return None, True


def _prune(where, rows):
    """The rows kept (newest KEEP whose file is there, at most MAX_BYTES in all); the other kept logs are deleted."""
    rows = sorted(rows, key=lambda r: r.get('when') or 0, reverse=True)
    kept, total = [], 0
    for row in rows:
        path = os.path.join(where, row['name'])
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        if len(kept) < KEEP and (not kept or total + size <= MAX_BYTES):
            kept.append(row)
            total += size
    names = {r['name'] for r in kept}
    for name in os.listdir(where):
        if NAME.match(name) and name not in names:
            try:
                os.remove(os.path.join(where, name))
            except OSError:
                pass
    return kept


def entries(where=None):
    """The kept logs, newest first: each index row with its 'path' and 'size' (only those whose file is there)."""
    try:
        where = where or folder()
        with _lock:
            rows = _load(where)
    except OSError:
        return []
    out = []
    for row in rows:
        path = os.path.join(where, row['name'])
        try:
            size = os.path.getsize(path)
        except OSError:
            continue
        out.append({**row, 'path': path, 'size': size})
    return out


def mark(name, report='', error='', where=None):
    """Record the report sent for kept log `name` (its id), or why it did not go. False when there is no such log."""
    try:
        where = where or folder()
        with _lock:
            rows = _load(where)
            for row in rows:
                if row['name'] == name:
                    row['report'], row['error'] = str(report or ''), str(error or '')[:300]
                    _save(where, rows)
                    return True
    except OSError:
        pass
    return False
