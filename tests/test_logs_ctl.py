"""The Logs window's Python side (overtime_roster/app/logs_ctl.py, 1.01 plan C3)."""
import gzip
import json
import os
import types
import zipfile

import pytest

from overtime_roster.app import crashreport as CR, gamelogs, logs_ctl as LC, paths

CRASH = '[Debug] <Critical> (SimThread) SignalHandler: Unhandled Exception code 0xc0000005 at 0x809a91a5\n'
NPID = 'SecretSkater9'


class FakeMp:
    def __init__(self, on=True, error=None):
        self.on, self.error, self.sent = on, error, []

    def reports_on(self):
        return self.on

    def ext(self):
        return 16349, 'log'

    def _known_match(self):
        return None

    def _send_report(self, reason, text, emu, game_dir, ext, match, more=None, files=None, extra=None, saves=None):
        if self.error:
            raise self.error
        self.extra, self.saves = extra, saves
        body = CR.build(reason, text, {'more': json.dumps(more)}, extra=CR.own_secrets(emu) if extra is None else extra,
                        files=files)
        self.sent.append(json.loads(gzip.decompress(body)))
        return 'rid42'


class FakeCtl:
    def __init__(self, emu, game_dir, mp):
        self.changes, self.opened, self.logged = [], [], []
        self.parts = {'multiplayer': mp}
        self.setup = types.SimpleNamespace(known_emulator=lambda: emu)
        self.game_dir = game_dir
        self.host = types.SimpleNamespace(open_path=self.opened.append, log=self.logged.append)

    def changed(self, *names):
        self.changes += names


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """A PC with a portable emulator (its user folder holds users.json and NHL 19's config), a game folder with a Patch
    state, the app's logs, and two kept games (the newest one crashed)."""
    home = tmp_path / 'home'
    monkeypatch.setattr(paths, 'app_home', lambda: str(home))
    monkeypatch.setattr(LC.gamesetup, 'appdata_dir', lambda: str(tmp_path / 'appdata'))    # never this PC's own
    games = home / 'logs' / 'games'
    games.mkdir(parents=True)
    monkeypatch.setattr(gamelogs, 'folder', lambda: str(games))
    emu_dir = tmp_path / 'emu'
    user = emu_dir / 'user'
    (user / 'log').mkdir(parents=True)
    (user / 'custom_configs').mkdir()
    emu = emu_dir / 'shadPS4.exe'
    emu.write_bytes(b'MZ fake')
    (user / 'users.json').write_text(json.dumps({'Users': {'user': [
        {'user_id': 1000, 'user_name': 'jdoe', 'shadnet_npid': NPID, 'shadnet_password': 'hunter2'}]}}), encoding='utf-8')
    (user / 'custom_configs' / 'CUSA11126.json').write_text(json.dumps({
        'General': {'neo_mode': True}, 'Keys': {'TrophyKey': 'ABCDEF0123'}}), encoding='utf-8')
    game = tmp_path / 'game'
    (game / 'overtime').mkdir(parents=True)
    from overtime_core import overlay
    os.makedirs(os.path.dirname(overlay.state_path(str(game))), exist_ok=True)
    with open(overlay.state_path(str(game)), 'w', encoding='utf-8') as f:
        f.write('{"files": {}}')
    (home / 'logs' / 'app.log').write_text(f'12:00:00  Patch: done for {NPID}\n', encoding='utf-8')
    (home / 'logs' / 'error.log').write_text('Traceback: C:\\Users\\jdoe\\x and jdoe@mail.com\n', encoding='utf-8')
    log = user / 'log' / 'shad_log.txt'
    for n, text in enumerate(['[Loader] <Info> fine\n', f'[Loader] signed in as {NPID}\n' + CRASH]):
        log.write_text(text, encoding='utf-8')
        os.utime(log, (1_800_000_000 + 60 * n, 1_800_000_000 + 60 * n))
        gamelogs.keep(str(log), text, CR.own_secrets(str(emu)), 'play')
    mp = FakeMp()
    ctl = FakeCtl(str(emu), str(game), mp)
    part = LC.LogsCtl(ctl)
    part.threads = False
    part.downloads = str(tmp_path / 'Downloads')
    os.makedirs(part.downloads)
    return types.SimpleNamespace(part=part, ctl=ctl, mp=mp, emu=str(emu), user=user, log=log, tmp=tmp_path)


def test_closed_the_view_has_no_files_but_says_the_last_game(pc):
    v = pc.part.view()
    assert v['open'] is False and v['files'] == [] and v['reports_on'] is True
    assert v['last']['crashed'] is True and v['last']['kind'] == 'memory error' and v['last']['report'] == ''


def test_open_lists_every_file_newest_game_ticked_and_never_users_json(pc):
    assert pc.part.open() == {'ok': True} and 'logs' in pc.ctl.changes
    files = pc.part.view()['files']
    ids = [f['id'] for f in files]
    games = [i for i in ids if i.startswith('game:')]
    assert len(games) == 2 and ids[:2] == games                      # newest first, before the rest
    assert [f['pick'] for f in files[:2]] == [True, False]            # only the newest game is ticked
    assert ids[2:] == ['system', 'app:app.log', 'app:error.log', 'config', 'patch']    # only files that are there
    assert not any('users' in f['label'].lower() for f in files)
    assert all(f['size'] for f in files if f['id'] != 'system')


def test_what_the_emulator_printed_is_listed_and_sent_when_there_is_any(pc):
    """1.01, plan L6: Linux and macOS keep shadPS4's output of the last game (launch.output_path); an empty one or
    none (Windows) is not listed."""
    out = pc.tmp / 'home' / 'logs' / 'emulator-output.txt'
    pc.part.open()
    assert 'output' not in [f['id'] for f in pc.part.view()['files']]
    out.write_text('', encoding='utf-8')
    assert 'output' not in [f['id'] for f in pc.part.view()['files']]
    out.write_text(f'MESA: error: vkCreateInstance failed\nshadnet {NPID}\n', encoding='utf-8')
    files = pc.part.view()['files']
    f = next(f for f in files if f['id'] == 'output')
    assert f['pick'] and f['size'] and f['group'] == 'game' and 'shadPS4 printed' in f['label']
    assert pc.part.send([f['id'] for f in files if f['pick']]) == {'ok': True}
    text = pc.mp.sent[0]['files']['emulator-output.txt']
    assert 'vkCreateInstance failed' in text and NPID not in text


def test_the_log_of_now_shows_while_it_is_not_kept(pc):
    pc.part.open()
    assert 'now' not in [f['id'] for f in pc.part.view()['files']]   # the same file as the newest kept game
    pc.log.write_text('[Loader] a game running now\n', encoding='utf-8')
    files = pc.part.view()['files']
    assert files[0]['id'] == 'now' and files[0]['pick'] is True
    assert [f['pick'] for f in files if f['id'].startswith('game:')] == [False, False]


def test_send_goes_as_one_report_scrubbed_and_marks_the_game(pc):
    pc.part.open()
    ids = [f['id'] for f in pc.part.view()['files'] if f['pick']]
    assert pc.part.send(ids) == {'ok': True}
    doc = pc.mp.sent[0]
    assert doc['reason'] == 'manual' and CRASH.strip() in doc['log'] and NPID not in doc['log']
    assert list(doc['files']) == ['system.txt', 'app.log', 'error.log', 'CUSA11126.json', 'overtime-patch.json']
    assert NPID not in doc['files']['app.log']
    assert 'jdoe' not in doc['files']['error.log'] and '<email>' in doc['files']['error.log']
    assert 'ABCDEF0123' not in doc['files']['CUSA11126.json'] and 'neo_mode' in doc['files']['CUSA11126.json']
    assert json.loads(doc['meta']['more']) == {'start': 'logs', 'picked_files': 6}
    v = pc.part.view()
    assert v['rid'] == 'rid42' and 'rid42' in v['note'] and v['busy'] == '' and v['last']['report'] == 'rid42'


def test_a_send_that_fails_says_why(pc):
    pc.mp.error = CR.ReportError('Too many reports from this PC lately. Try again later.')
    pc.part.open()
    pc.part.send(['system'])
    v = pc.part.view()
    assert v['error'].startswith('Too many reports') and v['busy'] == '' and v['rid'] == ''


def test_without_a_game_log_the_report_says_so(pc):
    pc.part.open()
    pc.part.send(['system', 'app:app.log'])
    assert pc.mp.sent[0]['log'].startswith('(no game log picked)') and list(pc.mp.sent[0]['files']) == ['system.txt',
                                                                                                         'app.log']


@pytest.mark.parametrize('ids', [None, 'system', [1, 2]])
def test_bad_picks_are_refused(pc, ids):
    assert 'error' in pc.part.send(ids) and 'error' in pc.part.zip(ids)
    assert pc.mp.sent == []


def test_picks_that_are_gone_are_refused(pc):
    assert pc.part.send(['game:nope.txt']) == {'error': 'None of the picked files is there any more.'}


def test_zip_holds_the_same_files_scrubbed(pc):
    pc.part.open()
    ids = [f['id'] for f in pc.part.view()['files']]
    assert pc.part.zip(ids) == {'ok': True}
    v = pc.part.view()
    assert v['zip'].startswith(pc.part.downloads) and v['zip'].endswith('.zip') and 'Saved' in v['note']
    with zipfile.ZipFile(v['zip']) as z:
        names = z.namelist()
        texts = {n: z.read(n).decode('utf-8') for n in names}
    assert len([n for n in names if n.startswith('shad_log-')]) == 2
    assert {'system.txt', 'app.log', 'error.log', 'CUSA11126.json', 'overtime-patch.json'} <= set(names)
    assert 'users.json' not in names
    blob = '\n'.join(texts.values())
    for secret in (NPID, 'hunter2', 'jdoe', 'ABCDEF0123', '16349'):
        assert secret not in blob, secret
    pc.part.folder('zip')
    assert pc.ctl.opened[-1] == pc.part.downloads


def test_folder_opens_the_logs_folder(pc):
    pc.part.folder()
    assert pc.ctl.opened == [paths.app_dir('logs')]


def test_summary_is_short_and_scrubbed(pc):
    r = pc.part.summary()
    lines = r['text'].splitlines()
    assert lines[0].startswith('Overtime ') and len(lines) <= 7
    assert any(line.startswith('Last game: ') and 'crashed (memory error)' in line for line in lines)
    assert NPID not in r['text']


def test_close_hides_the_files(pc):
    pc.part.open()
    pc.part.close()
    assert pc.part.view()['open'] is False and pc.part.view()['files'] == []


def test_a_busy_job_refuses_a_second(pc):
    pc.part.open()
    pc.part.job['busy'] = 'zip'
    assert pc.part.send(['system']) == {'error': 'Busy with the last one, a moment.'}


@pytest.mark.parametrize('text, gone, kept', [
    ('{"Keys": {"TrophyKey": "k"}, "General": {"userName": "j", "neo_mode": true}}', ['TrophyKey', '"j"'], ['neo_mode']),
    ('{"Network": {"shadnet_password": "p", "shadnet_server": "s"}}', ['"p"'], ['shadnet_server']),
    ('not json\ntrophyKey = abc\nneo = 1\n', ['abc'], ['neo = 1']),
])
def test_the_config_loses_keys_and_names(text, gone, kept):
    out = LC.clean_config(text)
    assert all(g not in out for g in gone) and all(k in out for k in kept)


def test_the_logs_part_is_registered():
    from overtime_roster.app import registry
    assert ('logs', 'logs_ctl', 'LogsCtl') in registry.PARTS
    assert set(LC.LogsCtl.CALLS) == {'logs_open', 'logs_close', 'logs_send', 'logs_zip', 'logs_folder', 'logs_summary'}


def test_times_are_words_and_a_game_shows_when_it_was_played(pc):
    import datetime
    pc.part.open()
    v = pc.part.view()
    played = datetime.datetime.fromtimestamp(1_800_000_060).strftime('%Y-%m-%d %H:%M')
    assert v['last']['when'] == played and v['files'][0]['when'] == played


# --- the 1.01 review's findings ------------------------------------------------------------------------------------
def _all(pc):
    pc.part.open()
    return [f['id'] for f in pc.part.view()['files']]


def test_with_no_emulator_found_shadps4s_own_folder_is_scrubbed_too(pc):
    """own_secrets of no emulator is empty: the app's logs went out with the Online ID kept in shadPS4's folder."""
    appdata = pc.tmp / 'appdata'
    appdata.mkdir()
    (appdata / 'users.json').write_text(json.dumps({'Users': {'user': [
        {'user_id': 1000, 'user_name': 'shadPS4', 'shadnet_npid': 'OtherSkater7'}]}}), encoding='utf-8')
    (pc.tmp / 'home' / 'logs' / 'app.log').write_text('12:00:00  signed in as OtherSkater7\n', encoding='utf-8')
    pc.ctl.setup.known_emulator = lambda: None
    assert pc.part.zip(_all(pc)) == {'ok': True}
    with zipfile.ZipFile(pc.part.view()['zip']) as z:
        blob = '\n'.join(z.read(n).decode('utf-8') for n in z.namelist())
    assert 'OtherSkater7' not in blob and '<npid>' in blob
    assert pc.part.send(['app:app.log']) == {'ok': True}
    assert 'OtherSkater7' not in json.dumps(pc.mp.sent[-1]) and ('OtherSkater7', '<npid>') in pc.mp.extra


def test_opening_the_window_again_keeps_the_last_report_id(pc):
    pc.part.send(_all(pc))
    pc.part.close()
    pc.part.open()
    v = pc.part.view()
    assert v['rid'] == 'rid42' and v['note'] == '' and 'report rid42' in pc.part.summary()['text']


def test_more_files_than_one_report_takes_are_refused_with_a_word(pc, monkeypatch):
    monkeypatch.setattr(CR, 'FILES_MAX', 2)
    ids = _all(pc)
    assert pc.part.send(ids) == {'error': 'One report takes at most 3 files. Untick some, or save them as one zip.'}
    assert pc.mp.sent == [] and pc.part.view()['busy'] == '' and pc.part.view()['error'].startswith('One report')
    assert pc.part.send(ids[:3]) == {'ok': True}           # the newest game log and two more
    assert len(pc.mp.sent[0]['files']) == 2


def test_two_zips_in_one_second_get_two_names(pc):
    first = LC.LogsCtl._zip_path(pc.part.downloads)
    open(first, 'wb').close()
    second = LC.LogsCtl._zip_path(pc.part.downloads)
    assert second != first and not os.path.exists(second)
    if os.path.basename(second)[:28] == os.path.basename(first)[:28]:      # the same second
        assert second.endswith('-2.zip')


def test_a_zip_that_fails_leaves_no_broken_file(pc, monkeypatch):
    def full(self, name, data, *a, **k):
        raise OSError(28, 'No space left on device')
    monkeypatch.setattr(LC.zipfile.ZipFile, 'writestr', full)
    pc.part.zip(_all(pc))
    v = pc.part.view()
    assert v['error'] == 'The zip could not be written (No space left on device).' and v['zip'] == ''
    assert os.listdir(pc.part.downloads) == []


def test_the_pc_look_and_the_reading_run_in_the_job(pc, monkeypatch):
    """system.txt runs CR.collect (it hashes the emulator): never on the window's thread."""
    jobs, looked = [], []
    monkeypatch.setattr(pc.part, '_run', jobs.append)
    real = CR.collect
    monkeypatch.setattr(LC.CR, 'collect', lambda *a, **k: looked.append(1) or real(*a, **k))
    ids = _all(pc)
    assert pc.part.send(ids) == {'ok': True} and looked == []
    jobs.pop()()
    assert looked and pc.mp.sent
    assert pc.part.zip(['system']) == {'ok': True} and len(looked) == 1
    jobs.pop()()
    assert len(looked) == 2 and pc.part.view()['zip']


# --- 1.03: the save files of the newest game (owner 2026-12-09) -----------------------------------------------------

MOUNT = "[Kernel.Fs] <Info> (Loading Job 0) fs.cpp:160 Mount: Mounted '/savedata0' -> '{}'\n"


def _saves_game(pc, names, make=('Profile0', 'RosterCustom0')):
    """The newest kept game mounted `names`; the save folders `make` are there (synthetic bytes)."""
    folder = LC.careercheck.saves_for(pc.emu)
    for name in make:
        os.makedirs(os.path.join(folder, name, 'sce_sys'), exist_ok=True)
        with open(os.path.join(folder, name, 'DATA'), 'wb') as f:
            f.write(name.encode() * 100)
        with open(os.path.join(folder, name, 'INDEX'), 'wb') as f:
            f.write(b'I' * 10)
    text = ''.join(MOUNT.format(os.path.join(folder, n)) for n in names) + CRASH
    pc.log.write_text(text, encoding='utf-8')
    os.utime(pc.log, (1_800_000_600, 1_800_000_600))
    gamelogs.keep(str(pc.log), text, CR.own_secrets(pc.emu), 'play')
    return folder


def test_the_newest_games_saves_are_listed_ticked_and_sent_to_overtime_only(pc):
    _saves_game(pc, ['Profile0', 'RosterCustom0', 'Profile0'])
    pc.part.open()
    files = pc.part.view()['files']
    row = next(f for f in files if f['id'] == 'saves')
    assert row['pick'] and row['group'] == 'saves' and row['label'] == 'Save files of the newest game: RosterCustom0, Profile0'
    assert row['size'] == len(b'RosterCustom0') * 100 + len(b'Profile0') * 100 + 20     # DATA and INDEX
    picked = [f['id'] for f in files if f['pick']]
    assert pc.part.send(picked) == {'ok': True}
    assert pc.mp.saves == ['RosterCustom0', 'Profile0']
    assert pc.part.zip(picked) == {'ok': True}
    with zipfile.ZipFile(pc.part.job['zip']) as z:
        assert not any('DATA' in n or n.endswith('.zip') for n in z.namelist())    # never in the zip
    assert pc.part.zip(['saves']) == {'ok': True} and 'could be read' in pc.part.job['error']


def test_only_the_saves_can_be_sent_and_unticked_they_stay_home(pc):
    _saves_game(pc, ['RosterCustom0'])
    pc.part.open()
    assert pc.part.send(['saves']) == {'ok': True}
    assert pc.mp.saves == ['RosterCustom0'] and pc.mp.sent[-1]['log'] == '(no game log picked)\n'
    assert pc.part.send(['system']) == {'ok': True} and pc.mp.saves is None


def test_no_saves_row_when_the_game_used_none_that_are_there(pc):
    pc.part.open()
    assert 'saves' not in [f['id'] for f in pc.part.view()['files']]        # the fixture's games mounted nothing
    _saves_game(pc, ['BeAGM3', '..'], make=())
    assert 'saves' not in [f['id'] for f in pc.part.view()['files']]


def test_the_log_of_now_names_its_own_saves(pc):
    folder = _saves_game(pc, ['RosterCustom0'], make=('RosterCustom0', 'RosterOnline0'))
    pc.log.write_text(MOUNT.format(os.path.join(folder, 'RosterOnline0')) + 'still playing\n', encoding='utf-8')
    pc.part.open()
    files = pc.part.view()['files']
    assert 'now' in [f['id'] for f in files]
    assert next(f for f in files if f['id'] == 'saves')['label'].endswith(': RosterOnline0')
