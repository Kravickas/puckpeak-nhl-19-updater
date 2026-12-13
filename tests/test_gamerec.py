"""1.03 A3: offline games recorded on this PC (overtime_roster/app/gamerec.py), with fake parts."""
from overtime_roster.app import gamerec as GR


class Reader:
    def __init__(self):
        self.ended = False
        self.closed = False

    def close(self):
        self.closed = True


class Sampler:
    def __init__(self, reader):
        self.reader = reader
        self.on = False
        self.stopped = ''
        self.taps = []

    def live(self):
        return self.on

    def tap(self):
        t = object()
        self.taps.append(t)
        return t

    def untap(self, t):
        self.taps.remove(t)

    def stop(self, why='closed'):
        self.stopped = why


class Recorder:
    def __init__(self, tap, name):
        self.tap, self.name, self.stopped = tap, name, False

    def stop(self):
        self.stopped = True
        return self.name


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def game(names=('g1', 'g2')):
    made = {'readers': [], 'samplers': [], 'recorders': []}
    names = list(names)
    clock = Clock()

    def reader():
        made['readers'].append(Reader())
        return made['readers'][-1]

    def sampler(r):
        made['samplers'].append(Sampler(r))
        return made['samplers'][-1]

    def recorder(tap):
        made['recorders'].append(Recorder(tap, names.pop(0) if names else None))
        return made['recorders'][-1]

    g = GR.LocalGame(1, 'log', 'folder', clock=clock, make_reader=reader, make_sampler=sampler, make_recorder=recorder)
    return g, made, clock


def test_a_game_is_recorded_from_its_start_to_its_end():
    g, made, clock = game()
    g.poll()
    assert len(made['readers']) == 1 and not made['recorders']      # the menus: a reader, no recording yet
    made['samplers'][0].on = True
    g.poll()
    assert len(made['recorders']) == 1 and made['samplers'][0].taps
    made['readers'][0].ended = True                                   # game over
    g.poll()
    assert made['recorders'][0].stopped and g.written == ['g1'] and not made['samplers'][0].taps


def test_two_games_in_one_run_give_two_files():
    g, made, clock = game()
    g.poll()
    s, r = made['samplers'][0], made['readers'][0]
    s.on = True
    g.poll()
    r.ended = True
    g.poll()
    r.ended = False
    g.poll()
    assert len(made['recorders']) == 2
    r.ended = True
    g.poll()
    assert g.written == ['g1', 'g2']


def test_a_game_quit_to_the_menus_is_written_after_the_grace():
    g, made, clock = game()
    g.poll()
    made['samplers'][0].on = True
    g.poll()
    made['samplers'][0].on = False
    g.poll()
    clock.t += GR.END_GRACE - 1
    g.poll()
    assert not made['recorders'][0].stopped                           # a long pause is not the end
    made['samplers'][0].on = True
    g.poll()
    made['samplers'][0].on = False
    g.poll()
    clock.t += GR.END_GRACE + 1
    g.poll()
    assert made['recorders'][0].stopped and g.written == ['g1']


def test_an_online_match_records_nothing_here_and_closes_the_local_reader():
    g, made, clock = game()
    g.poll()
    made['samplers'][0].on = True
    g.poll()
    g.poll(online=True)
    assert made['recorders'][0].stopped and made['readers'][0].closed and made['samplers'][0].stopped
    g.poll(online=True)
    assert len(made['readers']) == 1
    g.poll()                                                          # back offline: a fresh reader
    assert len(made['readers']) == 2


def test_a_sampler_that_gave_up_holds_the_run_and_close_writes_what_is_there():
    g, made, clock = game()
    g.poll()
    made['samplers'][0].on = True
    g.poll()
    made['samplers'][0].stopped = 'read failed'
    g.poll()
    assert g.held and made['recorders'][0].stopped and made['readers'][0].closed
    g.poll()
    assert len(made['readers']) == 1
    g2, made2, _ = game()
    g2.poll()
    made2['samplers'][0].on = True
    g2.poll()
    g2.close()
    assert made2['recorders'][0].stopped and g2.written == ['g1'] and made2['readers'][0].closed


def test_a_reader_that_cannot_be_made_holds_the_run():
    def bad():
        raise OSError('no access')
    logs = []
    g = GR.LocalGame(1, 'log', 'folder', log=logs.append, make_reader=bad)
    g.poll()
    g.poll()
    assert g.held and logs and 'no access' in logs[0]


def test_the_offline_reader_is_patient(monkeypatch):
    """Made at the emulator's start, it must outlast a slow Play start (owner's 2026-12-13 run): it never gives up."""
    made = []
    monkeypatch.setattr(GR.livegame, 'Reader', lambda *a, **kw: made.append(kw) or Reader())
    g = GR.LocalGame(1, 'log', 'folder', make_sampler=Sampler, make_recorder=lambda tap: None)
    g.poll()
    assert made and made[0].get('patient') is True


def test_each_step_of_a_recording_is_in_the_app_log_and_a_closed_game_starts_nothing_more():
    """Owner 2026-12-13: a game played, no replay, and the log could not say why. The log now names the recording's
    start and its end (saved, or not kept); after close() a late poll from the Play watch starts no new reader."""
    logs = []
    g, made, clock = game(names=(None,))
    g.log = logs.append
    g.poll()
    made['samplers'][0].on = True
    g.poll()
    assert logs == ['Offline replay: recording this game']
    g.close()
    assert logs[-1] == 'Offline replay not kept: 0 s of play was read, a game needs a minute' and g.closed
    g.poll()
    g.poll()
    assert len(made['readers']) == 1 and len(made['recorders']) == 1


def test_closing_mid_game_writes_the_game_recorded_so_far():
    logs = []
    g, made, clock = game()
    g.log = logs.append
    g.poll()
    made['samplers'][0].on = True
    g.poll()
    g.close()       # the app closed while the game was on
    assert made['recorders'][0].stopped and g.written == ['g1'] and logs[-1] == 'Offline replay saved: g1'
