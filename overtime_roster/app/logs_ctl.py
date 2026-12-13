"""The Logs window (1.01, plan C3): every file that helps us fix a crash, in one list, opened from the Logs button
beside "Join our Discord" (shell.js SupportStrip) and from Multiplayer > Advanced > Reports.

What it lists, each file only when it is there:
- the last games' shadPS4 logs, kept by gamelogs.py (scrubbed and cut already), and shadPS4's log of now when it is
  not kept yet (a game running, or one that ended while the app was closed);
- on Linux and macOS, what shadPS4 printed in the last game (launch.output_path: loader, Vulkan, driver messages);
- the app's own logs: app.log (the Details log), error.log, start.log, startup.txt, selftest.txt;
- NHL 19's settings (the emulator's custom_configs/CUSA11126.json) and the Patch state (overtime-patch.json);
- system.txt, made here: app version, emulator, OS, CPU, GPU, RAM, the report meta;
- 1.03: NHL 19's save files the newest game used (crashreport.pick_saves of its mounts: DATA and INDEX of the career,
  roster and profile folders), ticked, sent to Overtime only (the report's attachment, crashreport.pack_saves), never
  in the zip, which may go to a public Discord channel.
Never users.json or anything else of the emulator's user folder.

Send to Overtime sends the picked files as one report (crashreport.build_report: scrubbed, the newest picked game log
as the report's log, the rest as `files`, dropped last-first when too big, the saves after them) and shows its id. Save
as one zip writes the same scrubbed files, without the saves, to Downloads. Both run in the background.
"""
import datetime
import json
import os
import platform
import re
import threading
import zipfile

from overtime_core import overlay

from . import careercheck, crashreport as CR, gamelogs, gamesetup, gpuinfo, jobs, launch, paths
from .registry import Part
from .. import VERSION

APP_FILES = ('app.log', 'error.log', 'start.log', 'startup.txt', 'selftest.txt')   # in logs/, in this order
START_WORDS = {'play': 'Play', 'lobby': 'lobby game', 'restart': 'stopped for a lobby'}    # gamelogs' source
GAMES_PICKED = 1    # the newest game logs ticked when the window opens (older ones are listed, not ticked)
SECRET_KEY = re.compile(r'(^keys$|trophy_?key|password|passwd|token|secret|user_?name|e_?mail)', re.I)


def clean_config(text):
    """An emulator config without what must never leave the PC: a `Keys` section (an older shadPS4's trophy key), and
    any password, token, secret, user name or e-mail field. Text that is not JSON keeps only lines without such a name."""
    def strip(v):
        if isinstance(v, dict):
            return {k: strip(x) for k, x in v.items() if not SECRET_KEY.search(str(k))}
        if isinstance(v, list):
            return [strip(x) for x in v]
        return v
    try:
        return json.dumps(strip(json.loads(text.lstrip(chr(0xFEFF)))), indent=4) + '\n'
    except ValueError:
        return ''.join(line for line in text.splitlines(True) if not SECRET_KEY.search(line))


def _ram_gb():
    """The PC's memory in GB (one decimal), or None. Never raises."""
    try:
        if os.name == 'nt':
            import ctypes

            class Status(ctypes.Structure):
                _fields_ = [('length', ctypes.c_ulong), ('load', ctypes.c_ulong), ('total', ctypes.c_ulonglong),
                            ('avail', ctypes.c_ulonglong), ('page_total', ctypes.c_ulonglong),
                            ('page_avail', ctypes.c_ulonglong), ('virt_total', ctypes.c_ulonglong),
                            ('virt_avail', ctypes.c_ulonglong), ('ext', ctypes.c_ulonglong)]
            s = Status()
            s.length = ctypes.sizeof(Status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(s)):
                return round(s.total / 1e9, 1)
            return None
        if os.path.exists('/proc/meminfo'):
            with open('/proc/meminfo', encoding='ascii', errors='replace') as f:
                for line in f:
                    if line.startswith('MemTotal:'):
                        return round(int(line.split()[1]) * 1024 / 1e9, 1)
        pages, size = os.sysconf('SC_PHYS_PAGES'), os.sysconf('SC_PAGE_SIZE')
        return round(pages * size / 1e9, 1)
    except Exception:   # noqa: BLE001 (a look must never stop the window)
        return None


def _when(ts):
    try:
        return datetime.datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M') if ts else ''
    except (TypeError, ValueError, OSError, OverflowError):
        return ''


class LogsCtl(Part):
    SLICES = {'logs': 'view'}
    CALLS = {'logs_open': 'open', 'logs_close': 'close', 'logs_send': 'send', 'logs_zip': 'zip',
             'logs_folder': 'folder', 'logs_summary': 'summary'}

    def __init__(self, ctl):
        super().__init__(ctl)
        self.lock = threading.Lock()
        self.shown = False
        self.job = {'busy': '', 'note': '', 'error': '', 'rid': '', 'zip': ''}
        self.threads = True             # seam for tests: run the work inline
        self.downloads = None           # seam for tests: where the zip goes (None: the user's Downloads)
        self.mounts_seen = (None, [])   # (log path, mtime, size), its save mounts (_now_mounts)

    # --- what the page reads ----------------------------------------------------------------------------------------
    def view(self):
        with self.lock:
            job, shown = dict(self.job), self.shown
        out = {'open': shown, 'last': self._last(), **job, 'reports_on': self._reports_on(), 'files': []}
        if shown:
            out['files'] = [{k: f[k] for k in ('id', 'label', 'group', 'size', 'when', 'pick')} for f in self._files()]
            out['careers'] = self._careers()
        return out

    def _careers(self):
        """The Careers line(s): the career check's findings in plain words (read-only; the saves are never written)."""
        game_dir = getattr(self.ctl, 'game_dir', None)
        if not game_dir:
            return ['Careers: find NHL 19 in Setup to check the career saves.']
        return careercheck.logs_lines(careercheck.saves_for(self._emu()), game_dir)

    def _reports_on(self):
        mp = self._mp()
        try:
            return bool(mp and mp.reports_on())
        except Exception:   # noqa: BLE001
            return False

    @staticmethod
    def _last():
        """The newest kept game: when, how it started, whether it crashed (line and kind in words) and its report."""
        try:
            rows = gamelogs.entries()
        except Exception:   # noqa: BLE001
            return None
        if not rows:
            return None
        e = rows[0]
        return {'when': _when(e.get('when')), 'source': e.get('source', ''), 'crashed': bool(e.get('crashed')),
                'kind': e.get('kind', ''), 'line': e.get('line', ''), 'report': e.get('report', ''),
                'error': e.get('error', '')}

    def _mp(self):
        return (getattr(self.ctl, 'parts', None) or {}).get('multiplayer')

    def _emu(self):
        setup = getattr(self.ctl, 'setup', None)
        try:
            return setup.known_emulator() if setup is not None else None
        except Exception:   # noqa: BLE001
            return None

    def _files(self):
        """[{id, label, group, size, when, pick, name, path or make}] in the order they go into a report."""
        out = []

        def add(fid, label, group, name, path=None, make=None, pick=True, clean=None, when=None):
            if path is not None:
                try:
                    st = os.stat(path)
                except OSError:
                    return
                size, when = st.st_size, _when(when or st.st_mtime)     # a kept game: the game's time, not the copy's
            else:
                size, when = None, ''
            out.append({'id': fid, 'label': label, 'group': group, 'name': name, 'path': path, 'make': make,
                        'size': size, 'when': when, 'pick': pick, 'clean': clean})

        emu = self._emu()
        try:
            games = gamelogs.entries()
        except Exception:   # noqa: BLE001
            games = []
        newest = games[0]['src'] if games else None
        now = launch.log_path(emu) if emu else None
        if now and os.path.isfile(now) and not self._same(now, newest):
            add('now', "NHL 19's log now (not kept yet)", 'game', 'shad_log.txt', path=now)
        for n, e in enumerate(games):
            what = f"crashed: {e.get('kind') or 'crash'}" if e.get('crashed') else 'closed'
            start = START_WORDS.get(e.get('source'), e.get('source') or 'game')
            add('game:' + e['name'], f'Game log, {start}, {what}', 'game', e['name'], path=e['path'],
                pick=n < GAMES_PICKED and not any(f['id'] == 'now' for f in out), when=e.get('when'))
        try:        # Linux and macOS: what shadPS4 printed in the last game (plan L6); read from its start and end only
            output = launch.output_path()
            printed = os.path.getsize(output) > 0
        except OSError:
            printed = False
        if printed:
            add('output', 'What shadPS4 printed, newest game', 'game', launch.OUTPUT, path=output,
                make=launch.read_output)
        add('system', 'This PC and Overtime (made now)', 'system', 'system.txt', make=self._system)
        for name in APP_FILES:
            add('app:' + name, {'app.log': "Overtime's Details log", 'error.log': "Overtime's error log",
                                'start.log': "Overtime's start log", 'startup.txt': "Overtime's start times",
                                'selftest.txt': "Overtime's window check"}[name], 'app', name,
                path=paths.app_dir('logs', name))
        if emu:
            try:
                cfg = gamesetup.custom_config_path(gamesetup.emu_user_dir(emu))
            except Exception:   # noqa: BLE001
                cfg = None
            if cfg:
                add('config', "NHL 19's emulator settings", 'game', os.path.basename(cfg), path=cfg,
                    clean=clean_config)
        game_dir = getattr(self.ctl, 'game_dir', None)
        if game_dir:
            add('patch', 'Patch state', 'game', overlay.STATE_NAME, path=overlay.state_path(game_dir))
        saves = self._saves_row(emu, now if any(f['id'] == 'now' for f in out) else None, games)
        if saves:
            out.append(saves)
        return out

    def _saves_row(self, emu, now, games):
        """The row of NHL 19's save files of the newest listed game (shadPS4's log now, else the newest kept one: its
        index keeps the mounts of the whole log), or None when that game used none that are there."""
        if now:
            names = CR.pick_saves(self._now_mounts(now))
        else:
            e = games[0] if games else {}
            names = CR.pick_saves(e.get('mounts') or e.get('saves') or '')
        folder = careercheck.saves_for(emu) if names else None
        if not folder:
            return None
        size, there = 0, []
        for name in names:
            try:
                size += sum(os.path.getsize(os.path.join(folder, name, leaf)) for leaf in CR.SAVE_FILES
                            if os.path.isfile(os.path.join(folder, name, leaf)))
                if os.path.isfile(os.path.join(folder, name, 'DATA')):
                    there.append(name)
            except OSError:
                continue
        if not there:
            return None
        return {'id': 'saves', 'label': 'Save files of the newest game: ' + ', '.join(there), 'group': 'saves',
                'name': CR.SAVES_NAME, 'path': None, 'make': None, 'size': size, 'when': '', 'pick': True,
                'clean': None, 'saves': there}

    def _now_mounts(self, path):
        """CR.mounts of shadPS4's log now, read once per size and time (the window's view runs often)."""
        try:
            st = os.stat(path)
            key = (path, st.st_mtime_ns, st.st_size)
            if self.mounts_seen[0] != key:
                with open(path, encoding='utf-8', errors='replace') as f:
                    self.mounts_seen = (key, CR.mounts(f.read()))
            return self.mounts_seen[1]
        except OSError:
            return []

    @staticmethod
    def _same(path, src):
        """shadPS4's log is the newest kept game's (same file, time and size)."""
        if not src:
            return False
        try:
            st = os.stat(path)
        except OSError:
            return True
        return (os.path.normcase(os.path.abspath(path)) == src[0] and int(st.st_mtime * 1000) == src[1]
                and st.st_size == src[2])

    def _system(self):
        """system.txt: what we ask first in Discord, in one file."""
        emu = self._emu()
        lines = [f'Overtime Roster {VERSION}', f'OS: {platform.platform()}', f'Python: {platform.python_version()}']
        try:
            lines.append('GPU: ' + (', '.join(gpuinfo.adapter_names()) or '?'))
        except Exception:   # noqa: BLE001
            lines.append('GPU: ?')
        ram = _ram_gb()
        lines.append(f'RAM: {ram} GB' if ram else 'RAM: ?')
        lines.append(f'Emulator: {os.path.basename(emu) if emu else "(not found)"}')
        # no ShadNet account number here: a zip may go to a public Discord channel (a report's meta carries it)
        meta = CR.collect(emu, getattr(self.ctl, 'game_dir', None), '')
        lines += [f'{k}: {v}' for k, v in meta.items() if k not in ('ext', 'match')]
        lines.append(f'Automatic crash reports: {"on" if self._reports_on() else "off"}')
        return '\n'.join(lines) + '\n'

    def _read(self, f):
        if f['make'] is not None:
            return f['make']()
        try:
            with open(f['path'], encoding='utf-8', errors='replace') as fh:
                text = fh.read()
        except OSError:
            return None
        return f['clean'](text) if f['clean'] else text

    def _chosen(self, ids):
        """The listed files of the picked ids, in report order (nothing read yet: system.txt's look at the PC and the
        reading run in the job, never on the window's thread); None for a pick that is not a list of ids."""
        if not isinstance(ids, (list, tuple)) or not all(isinstance(i, str) for i in ids):
            return None
        want = set(ids)
        return [f for f in self._files() if f['id'] in want]

    def _texts(self, chosen):
        """[(file, text)] of the chosen files that can be read (in the job); the saves row is not a text."""
        out = []
        for f in chosen:
            if f['id'] == 'saves':
                continue
            text = self._read(f)
            if text is not None:
                out.append((f, text))
        return out

    @staticmethod
    def _secrets(emu):
        """own_secrets: the emulator found and shadPS4's own folder (appdata), so with no emulator found, or a portable
        one, the ShadNet details kept there still go (1.01 review). The automatic reports take out the same set."""
        return CR.own_secrets(emu)

    @staticmethod
    def _game_of(f):
        return f['id'] == 'now' or f['id'].startswith('game:')

    # --- the calls ------------------------------------------------------------------------------------------------
    def open(self):
        with self.lock:
            self.shown = True
            if not self.job['busy']:     # the last report id stays (Copy summary names it)
                self.job = {'busy': '', 'note': '', 'error': '', 'rid': self.job['rid'], 'zip': ''}
        self._changed()
        return {'ok': True}

    def close(self):
        with self.lock:
            self.shown = False
        self._changed()
        return {'ok': True}

    def folder(self, which='logs'):
        """Open the app's logs folder, or ('zip') the folder the last zip went to."""
        with self.lock:
            zipped = self.job['zip']
        path = os.path.dirname(zipped) if which == 'zip' and zipped else paths.app_dir('logs')
        self.ctl.host.open_path(path)
        return {'ok': True}

    def summary(self):
        """A few lines for a Discord post: version, emulator, PC, the last game and its report id."""
        emu = self._emu()
        lines = [f'Overtime {VERSION} on {platform.system()} {platform.release()}',
                 f'Emulator: {os.path.basename(emu) if emu else "not found"}']
        try:
            gpus = gpuinfo.adapter_names()
            if gpus:
                lines.append('GPU: ' + ', '.join(gpus))
        except Exception:   # noqa: BLE001
            pass
        try:
            cpu = gamesetup.cpu_name()
            if cpu:
                lines.append('CPU: ' + cpu)
        except Exception:   # noqa: BLE001
            pass
        last = self._last()
        if last:
            what = f"crashed ({last['kind'] or 'crash'})" if last['crashed'] else 'closed normally'
            lines.append(f"Last game: {last['when']}, {what}" + (f", report {last['report']}" if last['report'] else ''))
            if last['crashed'] and last['line']:
                lines.append('Crash line: ' + last['line'][:200])
        with self.lock:
            rid = self.job['rid']
        if rid and (not last or rid != last['report']):
            lines.append(f'Logs sent: report {rid}')
        return {'ok': True, 'text': CR.scrub('\n'.join(lines), self._secrets(emu))}

    def send(self, ids):
        """Send the picked files to the Overtime server as one report (the page asked first)."""
        chosen = self._chosen(ids)
        if chosen is None:
            return self._refuse('Pick the files to send.')
        if not chosen:
            return self._refuse('None of the picked files is there any more.')
        texts = [f for f in chosen if f['id'] != 'saves']
        if len(texts) - any(self._game_of(f) for f in texts) > CR.FILES_MAX:    # never dropped without a word
            return self._refuse(f'One report takes at most {CR.FILES_MAX + 1} files. Untick some, or save them as '
                                f'one zip.')
        mp = self._mp()
        if mp is None:
            return self._refuse('Reports cannot be sent from here.')
        if not self._start('send'):
            return {'error': 'Busy with the last one, a moment.'}
        self._run(lambda: self._send_job(mp, chosen))
        return {'ok': True}

    def zip(self, ids):
        """Save the picked files, scrubbed, as one zip in Downloads."""
        chosen = self._chosen(ids)
        if chosen is None:
            return self._refuse('Pick the files to save.')
        if not chosen:
            return self._refuse('None of the picked files is there any more.')
        if not self._start('zip'):
            return {'error': 'Busy with the last one, a moment.'}
        self._run(lambda: self._zip_job(chosen))
        return {'ok': True}

    # --- the work --------------------------------------------------------------------------------------------------
    def _send_job(self, mp, chosen):
        try:
            emu = self._emu()
            picked = self._texts(chosen)
            saves = next((f['saves'] for f in chosen if f['id'] == 'saves'), None)
            if not picked and not saves:
                self._done(error='None of the picked files could be read.')
                return
            game = next(((f, t) for f, t in picked if self._game_of(f)), None)      # the newest picked game log
            log = game[1] if game else '(no game log picked)\n'
            files = {}
            for f, text in picked:
                if game is not None and f is game[0]:
                    continue
                files[self._unique(files, f['name'])] = text
            more = {'start': 'logs', 'picked_files': len(picked)}     # build adds files_left_out if any go
            rid = mp._send_report('manual', log, emu, getattr(self.ctl, 'game_dir', None), mp.ext()[0],
                                  mp._known_match(), more, files, extra=self._secrets(emu), saves=saves)
        except CR.ReportError as err:
            self._done(error=str(err))
            return
        except Exception as err:    # noqa: BLE001
            self._done(error=jobs.log_unexpected(err, 'Send logs'))
            return
        if game is not None and game[0]['id'].startswith('game:'):
            try:
                gamelogs.mark(game[0]['name'], report=rid)
            except Exception as err:    # noqa: BLE001
                jobs.log_block(err, 'Marking the sent game log')
        self._done(note=f'Sent. Report id {rid}: post it in our Discord with what happened.', rid=rid)
        self.ctl.host.log(f'Logs: report sent ({rid}).')     # after _done: the buttons never stay on Sending...

    @staticmethod
    def _unique(taken, name):
        if name not in taken:
            return name
        stem, ext = os.path.splitext(name)
        n = 2
        while f'{stem}-{n}{ext}' in taken:
            n += 1
        return f'{stem}-{n}{ext}'

    @staticmethod
    def _zip_path(folder):
        """A new zip name in `folder`: two saves in one second never write over each other."""
        stem = f'Overtime-logs-{datetime.datetime.now():%Y%m%d-%H%M%S}'
        path, n = os.path.join(folder, stem + '.zip'), 2
        while os.path.exists(path):
            path, n = os.path.join(folder, f'{stem}-{n}.zip'), n + 1
        return path

    def _zip_job(self, chosen):
        tmp = None
        try:
            emu = self._emu()
            extra = self._secrets(emu)
            picked = self._texts(chosen)
            if not picked:
                self._done(error='None of the picked files could be read.')
                return
            folder = self.downloads or os.path.join(os.path.expanduser('~'), 'Downloads')
            if not os.path.isdir(folder):
                folder = paths.app_dir('logs')
            path = self._zip_path(folder)
            tmp = path + '.part'        # written whole first: a failed save leaves no broken zip behind
            names = {}
            with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as z:
                for f, text in picked:
                    name = self._unique(names, f['name'])
                    names[name] = True
                    z.writestr(name, CR.scrub(text, extra))
            os.replace(tmp, path)
        except OSError as err:
            self._drop(tmp)
            self._done(error=f'The zip could not be written ({err.strerror or err}).')
            return
        except Exception as err:    # noqa: BLE001
            self._drop(tmp)
            self._done(error=jobs.log_unexpected(err, 'Save logs as a zip'))
            return
        self._done(note=f'Saved {os.path.basename(path)} in {folder}. Add it to your Discord post or GitHub issue.',
                   zip=path)
        self.ctl.host.log(f'Logs: saved {path}')

    def _refuse(self, text):
        """A press that cannot go: said in the window (the page shows the slice's error, not a call's answer)."""
        with self.lock:
            if not self.job['busy']:
                self.job = {**self.job, 'note': '', 'error': text}
        self._changed()
        return {'error': text}

    @staticmethod
    def _drop(path):
        if path:
            try:
                os.remove(path)
            except OSError:
                pass

    def _start(self, what):
        with self.lock:
            if self.job['busy']:
                return False
            self.job = {'busy': what, 'note': '', 'error': '', 'rid': self.job['rid'], 'zip': ''}
        self._changed()
        return True

    def _done(self, note='', error='', rid='', zip=''):
        with self.lock:
            self.job = {'busy': '', 'note': note, 'error': error, 'rid': rid or self.job['rid'], 'zip': zip}
        self._changed()

    def _run(self, work):
        if not self.threads:
            work()
            return
        threading.Thread(target=work, daemon=True, name='logs-job').start()

    def _changed(self):
        self.ctl.changed('logs')
