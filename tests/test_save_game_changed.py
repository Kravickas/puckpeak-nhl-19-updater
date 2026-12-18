"""A save NHL 19 changed after the app opened it is never written over without the player's word (1.01 plan F1; a
1.00.0 report: Save replaced the game's moves with the app's older copy). No game data: fake parts around the real
rosters / save / update / trade parts."""
import pathlib
import threading
import types

import pytest

from overtime_roster.app import jobs, rosters_ctl, save_ctl, savegame, trade_ctl, update_ctl

FOLDER = savegame.slot_names()[0]


class FakeCtl:
    def __init__(self, save_dir):
        self.lock = threading.RLock()
        self.save_dir = str(save_dir)
        self.session = types.SimpleNamespace(history=[], source_name='My Roster', entry_row=[], team_entries=[])
        self.sources = [types.SimpleNamespace(id=f'save:{FOLDER}', kind='save', info={'folder': FOLDER},
                                              name='My Roster', usable=True, path=str(save_dir / FOLDER), meta='')]
        self.prefs, self.busy, self.selected = {}, None, None
        self.asked, self.said, self.logs, self.picked = [], [], [], []
        self.host = types.SimpleNamespace(log=self.logs.append)
        self.shell = types.SimpleNamespace(ask=lambda title, lines, buttons, answers=None, tone='':
                                           self.asked.append((title, lines, [b[1] for b in buttons], answers)))
        self.rail = types.SimpleNamespace(roster_changed=lambda: None)
        self.parts = {}
        self.parts['rosters'] = rosters_ctl.RostersCtl(self)
        self.parts['save'] = save_ctl.SaveCtl(self)
        self.parts['trade'] = types.SimpleNamespace(import_pick=self.picked.append)

    def say(self, *args):
        self.said.append(args)

    def changed(self, *names):
        pass

    def changed_all(self):
        pass

    def remember(self, **kw):
        self.prefs.update(kw)


def write_save(folder, data):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'INDEX').write_bytes(b'index')
    (folder / 'DATA').write_bytes(data)


@pytest.fixture
def c(tmp_path, monkeypatch):
    """The save RosterCustom00 opened through the real open job (run at once), its fingerprint taken."""
    write_save(tmp_path / FOLDER, b'the roster as the app read it')
    ctl = FakeCtl(tmp_path)

    def run_now(work, done=None, failed=None, expected=()):
        done(work())
    monkeypatch.setattr(jobs, 'run', run_now)
    monkeypatch.setattr(rosters_ctl.sources, 'load', lambda src, game: (object(), src.name))
    monkeypatch.setattr(rosters_ctl, 'RosterSession', lambda db, label: ctl.session)
    ctl.game = None
    ctl.parts['rosters'].load_source(f'save:{FOLDER}')
    starts = []
    monkeypatch.setattr(ctl.parts['save'], 'save_start', lambda then=None, name=None, reopen=False: starts.append(name))
    ctl.starts = starts
    return ctl


def game_saves_it(ctl):
    write_save(pathlib.Path(ctl.save_dir) / FOLDER, b'the roster after moves in the game')


def test_a_save_that_cannot_be_fingerprinted_does_not_open(tmp_path, monkeypatch):
    """1.01 round D: an unreadable INDEX/DATA when the save was opened left no print, and a print of '' never counts
    as changed, so a later game save was written over with no question. Now such a save does not open; it says so."""
    write_save(tmp_path / FOLDER, b'the roster')
    ctl = FakeCtl(tmp_path)
    errors = []

    def run_now(work, done=None, failed=None, expected=()):
        try:
            done(work())
        except expected as err:
            failed(str(err))
            errors.append(err)
    monkeypatch.setattr(jobs, 'run', run_now)
    monkeypatch.setattr(rosters_ctl.sources, 'load', lambda src, game: (object(), src.name))
    monkeypatch.setattr(rosters_ctl, 'RosterSession', lambda db, label: ctl.session)
    monkeypatch.setattr(rosters_ctl.savegame, 'fingerprint', lambda folder: '')
    ctl.game = None
    ctl.parts['rosters'].load_source(f'save:{FOLDER}')
    r = ctl.parts['rosters']
    assert errors and r.open_roster() is None and ctl.busy is None
    assert ctl.said[-1][1] == 'bad' and 'My Roster' in ctl.said[-1][0]


def _says_what_each_choice_covers(lines):
    """1.03 R2 (a 1.02.0 report): an in-game player edit gave "No moves" at Bring in game moves, which covers clubs
    only. The question says so, and Open the game's version brings every edit made in the game."""
    text = ' '.join(lines)
    assert "Open the game's version reads it again, with every edit made in the game" in text
    assert 'only the players who changed clubs' in text
    assert 'Ratings, names, numbers and lines edited in the game do not come over' in text


def _reads(c, monkeypatch):
    """Count the reads of the save from disk (the open job's load)."""
    reads = []
    monkeypatch.setattr(rosters_ctl.sources, 'load', lambda src, game: (reads.append(src.path), (object(), src.name))[1])
    return reads


def test_open_takes_the_fingerprint_and_nothing_changed_is_no_reason(c):
    r = c.parts['rosters']
    assert r.open_roster()['id'] == FOLDER and r.file_print == savegame.fingerprint(c.sources[0].path)
    assert not r.game_changed(FOLDER)
    c.parts['save'].write()
    assert c.starts == ['My Roster'] and c.asked == []


def test_a_save_the_game_changed_asks_first_and_each_answer_does_its_part(c):
    game_saves_it(c)
    assert c.parts['rosters'].game_changed(FOLDER)
    assert c.parts['save'].write() is None
    assert c.starts == [] and len(c.asked) == 1
    title, lines, buttons, answers = c.asked[0]
    assert title == 'NHL 19 changed this roster' and buttons == ['game', 'moves', 'save', 'back']
    assert any('My Roster was saved in NHL 19' in line for line in lines)
    _says_what_each_choice_covers(lines)
    answers['moves']()
    assert c.picked == [FOLDER] and c.starts == []
    answers['save']()
    assert c.starts == ['My Roster']
    assert any('asked before writing over it' in m for m in c.logs)


def test_after_the_app_writes_it_the_new_file_is_the_one_compared(c):
    game_saves_it(c)
    c.parts['rosters'].saved_as(FOLDER)          # what Save's and Update's done() call after a good save
    assert not c.parts['rosters'].game_changed(FOLDER)


@pytest.mark.parametrize('case', ['start', 'other folder', 'gone', 'new roster'])
def test_no_question_where_nothing_of_the_game_is_replaced(c, case):
    r, save = c.parts['rosters'], c.parts['save']
    game_saves_it(c)
    if case == 'start':
        r.file_print = None                      # the game roster or the Overtime default is open
        assert not r.game_changed(FOLDER)
    elif case == 'other folder':
        assert not r.game_changed(savegame.slot_names()[1])
    elif case == 'gone':
        for name in ('INDEX', 'DATA'):
            (pathlib.Path(c.save_dir) / FOLDER / name).unlink()
        assert not r.game_changed(FOLDER)        # install.run then says the folder is not there
    else:
        save.mode = 'new'                        # Save as a new roster writes a new folder
        c.save_name_text = 'Fresh'
        save.write()
        assert c.asked == [] and c.starts == [None]


def test_update_and_the_patch_buttons_ask_the_same_way(c):
    up = update_ctl.UpdateCtl(c)
    up.save_view = lambda roster: {'mode': 'update', 'block': None}
    went = []
    roster = c.parts['rosters'].open_roster()
    up.over_game_changes(roster, lambda: went.append(1))
    assert went == [1] and c.asked == []
    game_saves_it(c)
    assert up.over_game_changes(roster, lambda: went.append(2)) is None
    title, lines, buttons, answers = c.asked[0]
    assert title == 'NHL 19 changed this roster' and buttons == ['game', 'moves', 'go', 'back'] and went == [1]
    _says_what_each_choice_covers(lines)
    answers['go']()
    assert went == [1, 2]
    up.save_view = lambda roster: {'mode': 'new', 'block': None}      # a new save: nothing is written over
    up.over_game_changes(roster, lambda: went.append(3))
    assert went == [1, 2, 3] and len(c.asked) == 1


def _with_unsaved_edits(c, monkeypatch):
    """The real Update part and the shell's real unsaved question, one edit not saved; a good save marks its file
    (saved_as) and goes on, as Save's done() does."""
    from overtime_roster.app import shell
    up = c.parts['update'] = update_ctl.UpdateCtl(c)
    up.save_view = lambda roster: {'mode': 'update', 'block': None}
    save = c.parts['save']
    monkeypatch.setattr(save, 'pending', lambda: [object()])
    c.shell.ctl = c
    c.shell.ask_unsaved = types.MethodType(shell.Shell.ask_unsaved, c.shell)
    went = []
    monkeypatch.setattr(up, '_go_on', lambda: went.append('update'))

    def started(then=None, name=None, reopen=False):
        c.starts.append(name)
        c.parts['rosters'].saved_as(FOLDER)
        if then:
            then()
    monkeypatch.setattr(save, 'save_start', started)
    return up, went


def test_unsaved_edits_and_a_game_change_ask_each_question_once(c, monkeypatch):
    """1.01 round C review: with unsaved edits, Update asked "NHL 19 changed this roster" first, and after "Update over
    it" the unsaved question's Save first asked it again (the Save checks it too). Now the unsaved question comes first;
    Save first asks the game question once, as a Save, and the update goes on after that save without asking again."""
    up, went = _with_unsaved_edits(c, monkeypatch)
    game_saves_it(c)
    up.update_go()
    assert [a[0] for a in c.asked] == ['Your edits are not saved']
    c.asked[-1][3]['save']()                                     # Save first
    assert [a[0] for a in c.asked] == ['Your edits are not saved', 'NHL 19 changed this roster']
    assert c.asked[-1][2] == ['game', 'moves', 'save', 'back'] and c.starts == [] and went == []
    c.asked[-1][3]['save']()                                     # Save over it
    assert c.starts == ['My Roster'] and went == ['update'] and len(c.asked) == 2


def test_unsaved_edits_lost_still_ask_before_the_update_writes_over_the_game(c, monkeypatch):
    up, went = _with_unsaved_edits(c, monkeypatch)
    game_saves_it(c)
    up.update_go()
    c.asked[-1][3]['lose']()                                     # Lose them: nothing saved, the game question next
    assert [a[0] for a in c.asked] == ['Your edits are not saved', 'NHL 19 changed this roster']
    assert c.asked[-1][2] == ['game', 'moves', 'go', 'back'] and went == [] and c.starts == []
    c.asked[-1][3]['go']()
    assert went == ['update'] and c.starts == []


def test_bringing_in_the_open_saves_game_moves_takes_its_file_as_the_base(c, monkeypatch):
    t = trade_ctl.TradeCtl(c)
    c.parts['trade'] = t
    game_saves_it(c)
    now = savegame.fingerprint(c.sources[0].path)
    c.session.bulk = lambda label, work: (types.SimpleNamespace(tab=None, team=None), types.SimpleNamespace(moves=()))
    monkeypatch.setattr(t, '_lines_waiting', lambda s, teams: None)
    t.importing = {'folder': FOLDER, 'error': '', 'problems': [], 'print': now, 'on': {7: True},
                   'cmp': types.SimpleNamespace(different=False, moves=[(7, 'A', 'B', 1, 2)])}
    assert t.import_apply() == {'ok': True}
    assert c.parts['rosters'].file_print == now and not c.parts['rosters'].game_changed(FOLDER)


# --- 1.03 R2: Open the game's version ----------------------------------------------------------------------------------
def test_open_the_games_version_reads_the_save_again_and_saves_nothing(c, monkeypatch):
    reads = _reads(c, monkeypatch)
    game_saves_it(c)
    c.parts['save'].write()
    c.asked[-1][3]['game']()
    r = c.parts['rosters']
    assert reads == [c.sources[0].path] and c.starts == [] and len(c.asked) == 1
    assert r.file_print == savegame.fingerprint(c.sources[0].path) and not r.game_changed(FOLDER)
    assert "the game's version is open" in c.said[-1][0] and c.said[-1][1] == 'good'
    assert any("Opening the game's version" in m for m in c.logs)


def test_open_the_games_version_with_unsaved_edits_asks_first(c, monkeypatch):
    reads = _reads(c, monkeypatch)
    monkeypatch.setattr(c.parts['save'], 'pending', lambda: [object(), object()])
    game_saves_it(c)
    c.parts['save'].write()
    c.asked[-1][3]['game']()
    title, lines, buttons, answers = c.asked[-1]
    assert title == "Open the game's version?" and buttons == ['open', 'back'] and reads == []
    assert any('2 edits in My Roster are not saved yet' in line for line in lines)
    assert any('lost' in line for line in lines)
    assert 'back' not in answers                                 # Go back only closes the question
    answers['open']()
    assert reads == [c.sources[0].path] and c.starts == []


def test_the_update_opens_the_games_version_without_a_second_unsaved_question(c, monkeypatch):
    """The update asked the unsaved question first (Lose them here): Open the game's version reads the save at once
    and the update does not run on its own; the player runs it again on the game's version."""
    up, went = _with_unsaved_edits(c, monkeypatch)
    reads = _reads(c, monkeypatch)
    game_saves_it(c)
    up.update_go()
    c.asked[-1][3]['lose']()
    c.asked[-1][3]['game']()
    assert [a[0] for a in c.asked] == ['Your edits are not saved', 'NHL 19 changed this roster']
    assert reads == [c.sources[0].path] and went == [] and c.starts == []
    assert 'Run the update again' in c.said[-1][0]


def test_a_click_on_the_open_roster_reads_it_again_only_after_the_game_saved_it(c, monkeypatch):
    reads = _reads(c, monkeypatch)
    r = c.parts['rosters']
    assert r.open(f'save:{FOLDER}') is None
    assert reads == [] and c.said[-1] == ('My Roster is open already.', 'info')
    game_saves_it(c)
    r.open(FOLDER)
    assert reads == [c.sources[0].path] and not r.game_changed(FOLDER) and c.asked == []
    assert "the game's version is open" in c.said[-1][0]


def test_a_click_on_the_open_roster_the_game_saved_asks_about_unsaved_edits(c, monkeypatch):
    reads = _reads(c, monkeypatch)
    monkeypatch.setattr(c.parts['save'], 'pending', lambda: [object()])
    game_saves_it(c)
    c.parts['rosters'].open(FOLDER)
    title, lines, buttons, answers = c.asked[-1]
    assert title == "Open the game's version?" and buttons == ['open', 'back'] and reads == []
    assert any('1 edit in My Roster is not saved yet' in line for line in lines)
    answers['open']()
    assert reads == [c.sources[0].path]


def test_a_click_on_the_open_roster_waits_while_a_job_runs(c, monkeypatch):
    reads = _reads(c, monkeypatch)
    game_saves_it(c)
    c.busy = 'Saving'
    assert c.parts['rosters'].open(FOLDER) is None
    assert reads == [] and c.said[-1][1] == 'caution' and 'Saving' in c.said[-1][0]
