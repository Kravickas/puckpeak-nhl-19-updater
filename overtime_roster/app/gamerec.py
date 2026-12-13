"""1.03 A3: the offline games of one emulator run, recorded on this PC (owner: "Also offline, kept locally").

The Play watch (multiplayer_ctl) calls `poll(online)` every pass while the game runs and `close()` when it ends. Here a
score reader finds the game's catalog (the gate, the teams, the score) and a Sampler reads the positions; a Recorder
takes a tap while a game is on and writes it to the replays folder when the game is over (or quit). An online match
belongs to the replay store, so it records nothing here: the local reader closes while one is on. Nothing is sent.
"""
import threading
import time

from . import livegame, replaylocal

END_GRACE = 60.0        # seconds with no game on (quit to the menus) before a recording is written
MIN_MS = 60000          # ms: a recording shorter than this (a game started and quit) is not kept


class LocalGame:
    def __init__(self, pid, log_path, folder, log=None, clock=time.monotonic, make_reader=None, make_sampler=None,
                 make_recorder=None):
        self.pid, self.log_path, self.folder = pid, log_path, folder
        self.log = log or (lambda text: None)
        self.clock = clock
        self.make_reader = make_reader or (lambda: livegame.Reader(pid, log_path, log=self.log, patient=True))
        self.make_sampler = make_sampler or (lambda reader: livegame.Sampler(reader, log=self.log).start())
        self.make_recorder = make_recorder or (lambda tap: replaylocal.Recorder(tap, folder, min_ms=MIN_MS).start())
        self.reader = self.sampler = self.recorder = self.tap = None
        self.quiet_since = None
        self.held = False       # the reader or sampler gave up: nothing more in this run
        self.written = []
        self.closed = False     # closed (the game or the app ended): a late poll starts nothing
        self.lock = threading.Lock()    # the Play watch polls; the app's close may end it from its own thread

    def poll(self, online=False):
        with self.lock:
            if not self.closed:
                self._poll(online)

    def _poll(self, online):
        if online:
            self._end_game()
            self._close_parts()
            return
        if self.held:
            return
        if self.reader is None:
            try:
                self.reader = self.make_reader()
                self.sampler = self.make_sampler(self.reader)
            except Exception as err:    # noqa: BLE001 (no recording, never a broken watch)
                self.log(f'Offline replay off for this game: {err}')
                self.held = True
                self._close_parts()
                return
        if self.sampler.stopped:
            self._end_game()
            self.held = True
            self._close_parts()
            return
        live = self.sampler.live()
        if self.recorder is None:
            if live:
                self.tap = self.sampler.tap()
                self.recorder = self.make_recorder(self.tap)
                self.quiet_since = None
                self.log('Offline replay: recording this game')
            return
        if self.reader.ended:
            self._end_game()
        elif live:
            self.quiet_since = None
        elif self.quiet_since is None:
            self.quiet_since = self.clock()
        elif self.clock() - self.quiet_since > END_GRACE:
            self._end_game()

    def _end_game(self):
        rec, tap, self.recorder, self.tap, self.quiet_since = self.recorder, self.tap, None, None, None
        if rec is None:
            return
        if tap is not None and self.sampler is not None:
            self.sampler.untap(tap)
        try:
            name = rec.stop()
        except Exception as err:    # noqa: BLE001 (a write that failed loses this replay only)
            self.log(f'Offline replay not saved: {err}')
            return
        if name:
            self.written.append(name)
            self.log(f'Offline replay saved: {name}')
        else:
            read = getattr(rec, 'read_ms', None)
            secs = int(read() // 1000) if callable(read) else 0
            self.log(f'Offline replay not kept: {secs} s of play was read, a game needs a minute')

    def _close_parts(self):
        sampler, reader, self.sampler, self.reader = self.sampler, self.reader, None, None
        if sampler is not None:
            sampler.stop()
        if reader is not None:
            reader.close()

    def close(self):
        with self.lock:
            self.closed = True
            self._end_game()
            self._close_parts()
