import json
import os
import threading
import types

import pytest

from overtime_core import art, overlay
from overtime_roster.app import boost, gamesetup, jobs, launch, patch, patch_ctl, setup_controller as SC

from test_gamesetup import world  # noqa: F401  (fixture)

SEATTLE_READY = SC.SetupController._seattle_ready


class FakeHost:
    def __init__(self):
        self.slices, self.changes, self.logs = {}, [], []

    def register(self, name, snap):
        self.slices[name] = snap

    def changed(self, *names):
        self.changes += names

    def log(self, text):
        self.logs.append(text)


class FakeCtl:
    def __init__(self, game_dir):
        self.host = FakeHost()
        self.lock = threading.RLock()
        self.busy = None
        self.prefs = {}
        self.game_dir = game_dir
        self.patch_want = {'text': True, 'names': False, 'league': False, 'roster': False}
        self.said = []

    def say(self, text, tone='info', progress=None, amount=None):
        self.said.append((text, tone))

    def changed(self, *names):
        self.host.changed(*names)

    def remember(self, **kv):
        self.prefs.update(kv)

    def set_game_dir(self, path, job=False):
        self.game_dir = path


@pytest.fixture
def sc(world, monkeypatch):  # noqa: F811
    def run_now(work, done=None, failed=None, expected=()):
        try:
            out = work()
        except expected as err:
            if failed:
                failed(str(err))
            return
        if done:
            done(out)
    monkeypatch.setattr(jobs, 'run', run_now)
    monkeypatch.setattr(overlay, 'emulator_running', lambda: False)
    monkeypatch.setattr(gamesetup, 'firewall_allows', lambda emu: None)
    monkeypatch.setattr(gamesetup, 'server_answers', lambda host, **kw: (True, ''))   # no network in the tests
    calls = {'apply': [], 'undo': []}
    calls['menus'] = []

    calls['art'] = []

    def apply(game_dir, layers, database=None, menus=None, art=None, lang=None, progress=None):
        calls['apply'].append(layers)
        calls['menus'].append(menus)
        calls['art'].append(art)
        return {'layers': layers}
    monkeypatch.setattr(overlay, 'apply', apply)
    monkeypatch.setattr(overlay, 'undo', lambda game_dir: calls['undo'].append(game_dir) or [])
    monkeypatch.setattr(overlay, 'status', lambda game_dir: {'applied': bool(calls['apply']), 'layers': {}, 'problems': []})
    monkeypatch.setattr(patch, 'art_packs', lambda cache_dir=None, game_dir=None, kits=True, photos=True, extras=None, progress=None: (list(getattr(patch, '_test_packs', [])), []))
    from overtime_roster.app import patch_ctl
    monkeypatch.setattr(patch_ctl, 'packs_here', lambda cache: list(getattr(
        patch, '_test_found', patch.ART_PACKS if getattr(patch, '_test_packs', None) else [])))
    monkeypatch.setattr(SC, 'patch_cache', lambda: None)
    monkeypatch.setattr(patch_ctl, 'game_text', lambda game_dir, log=None: 'eng_us')    # the fake game has no loc files
    monkeypatch.setattr(SC.SetupController, '_seattle_ready', lambda self, database: getattr(self, 'seattle', False))
    from overtime_roster.app import boost
    installed = []

    def install(build, cache_dir, progress=None, cancelled=None):     # the build's exe, no download
        exe = boost.exe_path(build)
        os.makedirs(os.path.dirname(exe), exist_ok=True)
        with open(exe, 'wb') as f:
            f.write(b'MZ ' + build.encode())
        installed.append(build)
        return exe, 'ab' * 32
    monkeypatch.setattr(boost, 'install', install)
    calls['installed'] = installed
    ctl = FakeCtl(str(world['game']))
    s = SC.SetupController(ctl)
    s.calls, s.world = calls, world
    return s


def test_scan_finds_everything(sc):
    sc.setup_refresh()
    snap = sc.snap_setup()
    assert snap['emulator'] == str(sc.world['emu']) and snap['game_ok']
    assert snap['users'] == [{'user_id': 1000, 'name': 'shadPS4', 'shadnet': True, 'npid': 'skater',
                              'password': True}]
    assert not snap['installed'] and not snap['network_ok']
    assert snap['server'] == SC.SERVER and snap['server_default']
    assert 'hunter2' not in json.dumps(snap)


def test_one_click_then_unpatch(sc):
    sc.setup_refresh()
    sc.setup_patch()
    assert sc.calls['apply'] == [['text']]
    snap = sc.snap_setup()
    assert snap['installed'] and snap['intact'] and snap['network_ok']
    assert snap['targets'] == {'redirector': 'ot.puckpeak.com', 'nucleus': [
        'https://ot.puckpeak.com/', 'https://91.98.195.150/', 'https://91.98.195.150/']}
    assert snap['clean'] and gamesetup.load_clean()['files']['eboot.bin'][1]
    assert sc.ctl.prefs['patched_by'] == SC.VERSION    # Update warns when an older Overtime patched (update_ctl)
    sc.setup_verify()
    assert sc.verify_result['diff'] == []
    sc.setup_unpatch()
    assert sc.calls['undo'] == [str(sc.world['game'])]
    snap = sc.snap_setup()
    assert not snap['installed'] and not (sc.world['user'] / 'patches' / 'Overtime').exists()
    assert sc.ctl.said[-1][1] == 'good'


def test_start_says_why_the_game_meets_only_its_own_kind_and_unpatch_takes_the_tag(sc, monkeypatch):
    from overtime_roster.app import onlinetag, patch_ctl
    from test_gamesetup import _versioninfo
    _versioninfo(sc.world['game'], 'na')
    sc.setup_refresh()
    sc.setup_patch()
    emu, gd = str(sc.world['emu']), str(sc.world['game'])
    monkeypatch.setattr(launch, 'start', lambda emu_exe, game_dir: types.SimpleNamespace(pid=7, poll=lambda: 0))
    monkeypatch.setattr(sc, '_watch_play', lambda emu_exe, proc: None)
    monkeypatch.setattr(gamesetup, 'cpu_vendor', lambda: 'amd')
    assert patch_ctl.start(sc) == {'ok': True}
    text, tone = sc.ctl.said[-1]
    # the fake eboot gets no Cross-CPU block; the test exe is no listed build, which on AMD plays online (0.99.0)
    assert tone == 'caution' and text.startswith('NHL 19 is starting in shadPS4... Online you meet only players')
    assert 'Boost performance' not in text and 'v1.60 eboot.bin' in text
    t, _inp = onlinetag.apply(emu, gd)
    assert t and gamesetup.online_version(gd) == ('na', t)
    sc.setup_unpatch()
    assert gamesetup.online_version(gd) == ('na', 'NHL19_1.60') and not os.path.exists(gd + '-mods')


def test_patch_refused_for_wrong_game_and_running(sc, monkeypatch):
    sc.setup_refresh()
    monkeypatch.setattr(overlay, 'emulator_running', lambda: True)
    sc.setup_patch()
    assert sc.ctl.said[-1] == ('NHL 19 is running. Close it, then press Patch again.', 'caution')
    assert not gamesetup.load_manifest()
    assert sc.ctl.busy is None


def test_server_override_and_reset(sc):
    assert 'error' in sc.setup_set_server('ot.puckpeak.com', 'https://ot.puckpeak.com/')  # 24 > 23 / 22
    assert sc.setup_set_server('192.168.1.15') == {'ok': True}
    # the test game's eboot.bin is not the v1.60 one: no cross-vendor block (xmlpatch.for_eboot); Apply everywhere is
    # on by default (0.92.0): the 60 FPS replays block enabled
    assert sc._xml() == SC.xmlpatch.with_replays60(
        SC.xmlpatch.build('192.168.1.15', features=SC.xmlpatch.NO_CROSSVENDOR), True)
    assert sc.ctl.prefs['setup']['server'] == {'host': '192.168.1.15', 'nucleus_url': None}
    sc.setup_set_server('')
    assert sc.server == SC.SERVER and sc.ctl.prefs['setup']['server'] == {}


def test_the_cross_vendor_block_follows_the_eboot(sc, monkeypatch):
    from overtime_core import crossvendor
    seen = []
    monkeypatch.setattr(gamesetup, 'eboot_sha', lambda game_dir: seen.append(game_dir) or crossvendor.EBOOT_SHA256[0])
    assert sc.features() == SC.xmlpatch.DEFAULT and SC.xmlpatch.has_crossvendor(sc._xml())
    assert seen[0] == sc.ctl.game_dir
    monkeypatch.setattr(gamesetup, 'eboot_sha', lambda game_dir: 'ab' * 32)          # another eboot
    assert sc.features() == SC.xmlpatch.NO_CROSSVENDOR and not SC.xmlpatch.has_crossvendor(sc._xml())
    monkeypatch.setattr(gamesetup, 'eboot_sha', lambda game_dir: None)               # no game found
    assert sc.features() == SC.xmlpatch.NO_CROSSVENDOR


def test_emulator_pick(sc, tmp_path):
    other = tmp_path / 'notes.exe'
    other.write_bytes(b'MZ')
    assert 'error' in sc.setup_set_emulator(str(other))
    assert sc.setup_set_emulator(str(sc.world['emu'])) == {'ok': True}
    assert sc.ctl.prefs['setup']['emulator'] == str(sc.world['emu'])


def test_find_game_takes_the_games_eboot(sc, tmp_path, monkeypatch):
    """Find game (owner 2026-11-07): NHL 19's eboot.bin sets the game folder and the shadPS4 the player runs."""
    game = sc.world['game']                         # a game read_game accepts (a broken one is not kept)
    sc.ctl.game_dir = ''
    monkeypatch.setattr(SC.gamesetup, 'find_emulators', lambda roots=None, depth=2, near=(): [str(sc.world['emu'])])
    assert sc.setup_set_emulator(str(game / 'eboot.bin')) == {'ok': True}
    assert sc.ctl.game_dir == str(game) and sc.ctl.prefs['setup']['emulator'] == str(sc.world['emu'])
    monkeypatch.setattr(SC.gamesetup, 'find_emulators', lambda roots=None, depth=2, near=(): [])
    assert sc.setup_set_emulator(str(game)) == {'ok': True}    # the folder works too; the shadPS4 in use stays
    assert sc.ctl.game_dir == str(game) and sc.known_emulator() == str(sc.world['emu'])


def _no_shadps4(sc, monkeypatch):
    """A PC that never had shadPS4: nothing found; boost.install (the fixture's) writes the chosen build's exe."""
    sc.emulator, sc.boost = '', {'emulator': '', 'sha': {}}
    monkeypatch.setattr(SC.gamesetup, 'find_emulators', lambda roots=None, depth=2, near=(): [])
    return sc.calls['installed']


def test_no_shadps4_gets_the_apps_own(sc, monkeypatch):
    """Owner 2026-11-10: a player without shadPS4 picks the game, the app sets up the chosen build (Overtime
    Native from the first start, owner 2026-11-13, 0.92.0)."""
    from overtime_roster.app import boost
    got = _no_shadps4(sc, monkeypatch)
    assert not sc.known_emulator() and 'Find game' in sc._state(True, [], False)['text']
    assert sc.setup_set_emulator(str(sc.world['game'] / 'eboot.bin')) == {'ok': True}
    d = boost.DEFAULT           # Overtime Native v3 on Windows from 0.99.0, v2 elsewhere
    assert got == [d] and sc.known_emulator() == boost.exe_path(d) and sc.standalone()
    assert sc.ctl.game_dir == str(sc.world['game']) and sc.ctl.prefs['setup']['build'] == d
    card = sc._boost_card(sc.known_emulator())
    assert card['build'] == d and card['playing'] == d
    assert card['text'] == f"{boost.BUILDS[d]['label']}: ready. Play NHL 19 starts it."
    # the player picks their own shadPS4 later: it is kept, and Play still starts the chosen build
    sc.setup_set_emulator(str(sc.world['emu']))
    assert not sc.standalone()


def test_find_game_installs_a_pkg_and_sets_up_shadps4(sc, monkeypatch, tmp_path):
    from overtime_roster.app import boost, pkginstall
    got = _no_shadps4(sc, monkeypatch)
    pkg = tmp_path / 'NHL19.pkg'
    pkg.write_bytes(b'x')
    calls = []

    def install(path, game_dir=None, progress=None, **kw):
        calls.append((path, game_dir))
        progress('extract', 1, 2)
        return str(sc.world['game']), pkginstall.BASE, {'ok': False, 'app_ver': '01.00', 'title_id': 'CUSA11126'}
    monkeypatch.setattr(pkginstall, 'install', install)
    assert sc.setup_set_emulator(str(pkg)) == {'ok': True}
    assert calls == [(str(pkg), sc.ctl.game_dir and calls[0][1])]
    assert sc.ctl.game_dir == str(sc.world['game']) and got and sc.known_emulator() == boost.exe_path(boost.DEFAULT)
    said = [t for t, _ in sc.ctl.said]
    assert any('Extracting the PKG... 50 %' in t for t in said)
    label = boost.BUILDS[boost.DEFAULT]['label']
    assert any('Now press Find game again and pick the update 1.60 PKG' in t and f'{label} build) is set up too' in t
               for t in said)


def test_a_pkg_refused_says_why(sc, monkeypatch, tmp_path):
    from overtime_roster.app import pkginstall
    pkg = tmp_path / 'other.pkg'
    pkg.write_bytes(b'x')

    def install(path, game_dir=None, progress=None, **kw):
        raise pkginstall.PkgError('This PKG is CUSA00001, not NHL 19 (CUSA11126 or CUSA11116).')
    monkeypatch.setattr(pkginstall, 'install', install)
    sc.setup_set_emulator(str(pkg))
    assert sc.ctl.said[-1] == ('This PKG is CUSA00001, not NHL 19 (CUSA11126 or CUSA11116).', 'bad')


def _game_pkg_then(sc, monkeypatch, tmp_path, found, others=(), update_fails=None):
    """Find game picks the game PKG; pkginstall.find_update answers `found` / `others`; install is the test's."""
    from overtime_roster.app import pkginstall
    game_pkg = tmp_path / 'NHL.19.PS4.pkg'
    game_pkg.write_bytes(b'x')
    game, calls = str(sc.world['game']), []

    def install(path, game_dir=None, progress=None, *a, want=None, **kw):
        calls.append((os.path.basename(path), game_dir, want))
        if path != str(game_pkg):
            if update_fails:
                raise pkginstall.PkgError(update_fails)
            progress('extract', 1, 4)
            return game, pkginstall.UPDATE, {'ok': True, 'app_ver': '01.60', 'title_id': 'CUSA11126', 'path': game}
        return game, pkginstall.BASE, {'ok': False, 'app_ver': '01.00', 'title_id': 'CUSA11126', 'path': game}
    monkeypatch.setattr(pkginstall, 'install', install)
    monkeypatch.setattr(pkginstall, 'find_update', lambda pkg, title: (found and str(tmp_path / found), list(others)))
    assert sc.setup_set_emulator(str(game_pkg)) == {'ok': True}
    return calls, [t for t, _ in sc.ctl.said]


def test_a_game_pkg_brings_its_update_from_the_same_folder(sc, monkeypatch, tmp_path):
    """Owner 2026-11-21: no second pick. The 1.60 update beside the game PKG installs right after it (as an update,
    into the new game), and the card names the file."""
    from overtime_roster.app import pkginstall
    name = 'NHL.19.Update.v1.60.PS4.pkg'
    calls, said = _game_pkg_then(sc, monkeypatch, tmp_path, name)
    game = str(sc.world['game'])
    assert calls == [('NHL.19.PS4.pkg', sc.ctl.game_dir and calls[0][1], None), (name, game, pkginstall.UPDATE)]
    assert any('Extracting the update 1.60 PKG... 25 %' in t for t in said)
    assert f'NHL 19 1.60 is ready in {game}. Update 1.60 came from {name}, found beside the game PKG.' in said[-1]
    assert any(f'Update PKG beside it: {name} -> installed, version 01.60' in x for x in sc.ctl.host.logs)
    checks = sc._checks(sc.found, False)
    tile = next(c for c in checks if c['key'] == 'game')
    assert tile['tone'] == 'good' and tile['text'].endswith(f'with update 1.60, installed from {name}.')
    note = f'Update 1.60 installed from {name}, found beside the game PKG.'
    assert sc._state(False, [], True)['note'] == note
    # also while another check is the card's line (a fresh PC: not signed in to ShadNet yet)
    shadnet = next(c for c in checks if c['key'] == 'shadnet')
    shadnet.update(tone='caution', text='Sign in to ShadNet on the Multiplayer tab to play online.')
    state = sc._state(False, checks, True)
    assert state['tone'] == 'caution' and state['text'].startswith('Sign in to ShadNet') and state['note'] == note


def test_a_game_pkg_without_its_update_asks_for_it(sc, monkeypatch, tmp_path):
    calls, said = _game_pkg_then(sc, monkeypatch, tmp_path, None, [('NHL.19.Update.v1.05.pkg', '01.05')])
    assert len(calls) == 1 and sc.pkg_update['file'] is None
    assert said[-1].endswith('NHL.19.Update.v1.05.pkg beside it is update 1.05, not 1.60. Now press Find game again and '
                             'pick the update 1.60 PKG.')
    sc.ctl.said.clear()
    calls, said = _game_pkg_then(sc, monkeypatch, tmp_path, 'u.pkg', update_fails='Close the shadPS4 launcher first.')
    assert len(calls) == 2 and sc.pkg_update['file'] is None
    assert said[-1].endswith('The update u.pkg beside it did not install: Close the shadPS4 launcher first. Then press '
                             'Find game again and pick the update 1.60 PKG.')
    # the card keeps it while that game is still 1.00
    game = {'path': str(sc.world['game']), 'title_id': 'CUSA11126', 'app_ver': '01.00', 'ok': False}
    tile = sc._game_tile({'game': game}, lambda k, v, tone, text: {'tone': tone, 'text': text})
    assert tile == {'tone': 'bad', 'text': 'NHL 19 is version 1.00. The update u.pkg beside it did not install: Close '
                                           'the shadPS4 launcher first. Then press Find game again and pick the update '
                                           '1.60 PKG.'}


def test_assets_store_says_the_total_and_the_wait(sc):
    sc.packs = [{'name': 'people.zip', 'size': 2 * 2**30, 'local_size': 300 * 2**20, 'removable': True},
                {'name': 'photos.zip', 'size': 2**29, 'local_size': 0},
                {'name': SC.BOOST_PACK, 'size': 2**30, 'local_size': 0}]
    st = sc.assets_store()
    assert st['size'] == '300 MB' and st['total'] == 'about 2.5 GB' and '65%' in st['wait'] and st['can_remove']


def test_play_refusal_is_reported(sc, monkeypatch):
    def refuse(*a, **kw):
        raise launch.LaunchError('shadPS4 is already running.')
    monkeypatch.setattr(launch, 'start', refuse)
    sc.setup_refresh()
    assert sc.setup_play() == {'ok': True}                  # the default build downloads first (a job), then starts
    assert sc.calls['installed'] == [boost.DEFAULT] and sc.ctl.said[-1] == ('shadPS4 is already running.', 'bad')
    assert sc.setup_play() == {'error': 'shadPS4 is already running.'}     # here now: no download
    assert sc.calls['installed'] == [boost.DEFAULT]


def test_one_click_switch_off_takes_its_layer_away(sc, monkeypatch):
    monkeypatch.setattr(overlay, 'status', lambda game_dir: {'applied': True, 'problems': [],
                                                            'layers': {'text': {}, 'database': {'bytes': 1}}})
    sc.setup_refresh()
    sc.setup_patch()
    assert sc.calls['apply'] == [['text']]  # a switch that is off is off: the served default roster goes


def test_one_click_hides_modes_with_options(sc, monkeypatch):
    sc.ctl.patch_want.update(menus=True, chel=True)
    monkeypatch.setattr(overlay, 'status', lambda game_dir: {'applied': True, 'problems': [],
                                                            'layers': {'menus': {'options': {'chel': False}}}})
    sc.setup_refresh()
    sc.setup_patch()
    assert sc.calls['apply'] == [['text', 'menus']] and sc.calls['menus'] == [{'chel': True, 'news': True}]


def test_patch_brings_the_news_tile_back_over_a_beta1_patch(sc, monkeypatch):
    """news is not a switch: a beta1 patch served the hub without the news tile (news False), Patch serves it again."""
    sc.ctl.patch_want.update(menus=True, chel=False)
    monkeypatch.setattr(overlay, 'status', lambda game_dir: {'applied': True, 'problems': [], 'layers': {
        'menus': {'options': {'chel': False, 'news': False}, 'news': False}}})
    sc.setup_refresh()
    sc.setup_patch()
    assert sc.calls['menus'] == [{'chel': False, 'news': True}]


def test_one_click_menus_off_drops_served_menus(sc, monkeypatch):
    sc.ctl.patch_want.update(menus=False)
    monkeypatch.setattr(overlay, 'status', lambda game_dir: {'applied': True, 'problems': [],
                                                            'layers': {'text': {}, 'menus': {'options': {}}}})
    sc.setup_refresh()
    sc.setup_patch()
    assert sc.calls['apply'] == [['text']]  # switched off here: the served menus edit goes


def test_one_click_all_switches_off_removes_the_data_patch(sc, monkeypatch):
    sc.ctl.patch_want = {'text': False, 'names': False, 'league': False, 'roster': False, 'menus': False}
    monkeypatch.setattr(overlay, 'status', lambda game_dir: {'applied': True, 'problems': [],
                                                            'layers': {'text': {}, 'menus': {'options': {}}}})
    sc.setup_refresh()
    sc.setup_patch()
    assert sc.calls['apply'] == [] and sc.calls['undo'] == [sc.ctl.game_dir]  # as the Patch tab does it
    assert sc.ctl.said[-1][1] == 'good'


def test_play_hands_the_emulator_to_the_multiplayer_watch(sc, monkeypatch):
    """1.03 L6: the Play watch also reads the game's live score, so it gets the emulator (its log names the eboot
    base), not only the process."""
    proc = types.SimpleNamespace(pid=7, poll=lambda: None)
    monkeypatch.setattr(launch, 'start', lambda *a, **kw: proc)
    sc._watch_play = lambda emu, p: None
    seen = []
    sc.ctl.parts = {'multiplayer': types.SimpleNamespace(watch_open_link=lambda p, emu=None: seen.append((p, emu)))}
    sc.setup_refresh()
    sc.setup_play()
    assert seen and seen[-1] == (proc, sc.emulator) and sc.emulator


def test_play_double_click_starts_one_emulator(sc, monkeypatch):
    started = []
    monkeypatch.setattr(launch, 'start', lambda *a, **kw: started.append(a) or object())
    sc.emulator = str(sc.world['emu'])
    sc._launching = True  # the first click is still inside launch.start
    sc.setup_play()
    assert started == []


def test_one_click_keeps_31_teams_without_seattle(sc):
    """The 32-team switch only with a roster whose Seattle has players and is active (New Season crash, ws8 run7a)."""
    installed = sc.world['user'] / 'patches' / 'Overtime' / 'overtime.xml'
    sc.setup_refresh()
    sc.setup_patch()
    assert not SC.xmlpatch.expansion32(installed.read_text(encoding='utf-8'))
    assert '31 teams' in sc.ctl.said[-1][0] and sc.ctl.said[-1][1] == 'good'
    sc.seattle = True
    sc.setup_patch()
    assert SC.xmlpatch.expansion32(installed.read_text(encoding='utf-8')) and '31' not in sc.ctl.said[-1][0]


def test_one_click_seattle_in_be_a_pro_only_with_the_league_layer(sc):
    """bap32 offers Seattle in Choose Team; the league layer's Lua makes the career start there."""
    installed = sc.world['user'] / 'patches' / 'Overtime' / 'overtime.xml'
    sc.seattle = True
    sc.setup_refresh()
    sc.setup_patch()  # the fake's league switch is off
    text = installed.read_text(encoding='utf-8')
    assert SC.xmlpatch.expansion32(text) and not SC.xmlpatch.bap32(text)
    sc.ctl.patch_want = {**sc.ctl.patch_want, 'league': True}
    sc.setup_patch()
    text = installed.read_text(encoding='utf-8')
    assert SC.xmlpatch.expansion32(text) and SC.xmlpatch.bap32(text)


def test_seattle_ready_reads_the_roster_the_game_starts_from(sc, monkeypatch):
    parsed = []
    monkeypatch.setattr(SC, 'tdb', types.SimpleNamespace(Database=types.SimpleNamespace(
        parse=lambda raw, schema: parsed.append(raw) or raw)))
    monkeypatch.setattr(SC, 'rosterupdate', types.SimpleNamespace(seattle_ready=lambda db: db == b'filled'))
    sc.ctl.game = types.SimpleNamespace(schema=lambda: None)
    assert SEATTLE_READY(sc, b'filled') and not SEATTLE_READY(sc, b'empty')  # the default roster just built
    assert not SEATTLE_READY(sc, None)  # no database layer: the stock roster, Seattle empty
    monkeypatch.setattr(overlay, 'status', lambda game_dir: {'layers': {'database': {}}})
    monkeypatch.setattr(overlay, '_current_database', lambda game_dir, state: b'filled')
    assert SEATTLE_READY(sc, None) and parsed == [b'filled', b'empty', b'filled']  # the one served now


def test_refused_server_and_emulator_are_said(sc, tmp_path):
    sc.setup_set_server('my--pc.lan')
    assert sc.ctl.said[-1][1] == 'bad' and sc.server == SC.SERVER
    other = tmp_path / 'notes.exe'
    other.write_bytes(b'MZ')
    sc.setup_set_emulator(str(other))
    assert sc.ctl.said[-1][1] == 'bad'


def test_one_click_serves_the_art_packs_found(sc, monkeypatch):
    monkeypatch.setattr(patch, '_test_packs', ['looks', 'photos'], raising=False)
    sc.ctl.patch_want['art'] = True
    sc.setup_refresh()
    sc.setup_patch()
    assert sc.calls['apply'] == [['text', 'art']] and sc.calls['art'] == [['looks', 'photos']]


def test_one_click_art_off_drops_the_served_art(sc, monkeypatch):
    monkeypatch.setattr(patch, '_test_packs', ['looks'], raising=False)
    sc.ctl.patch_want['art'] = False
    monkeypatch.setattr(overlay, 'status', lambda game_dir: {'applied': True, 'problems': [],
                                                            'layers': {'text': {}, 'art': {'packs': []}}})
    sc.setup_refresh()
    sc.setup_patch()
    assert sc.calls['apply'] == [['text']] and sc.calls['art'] == [None]


def test_one_click_without_packs_takes_the_served_art_away(sc, monkeypatch):
    """v0.10.0: the art switch needs the Photos, logos pack here; without it the switch is off, so Patch takes a
    served art layer away (the game's own look)."""
    sc.ctl.patch_want['art'] = True
    monkeypatch.setattr(overlay, 'status', lambda game_dir: {'applied': True, 'problems': [],
                                                            'layers': {'text': {}, 'art': {'packs': []}}})
    sc.setup_refresh()
    sc.setup_patch()
    assert sc.calls['apply'] == [['text']] and sc.calls['art'] == [None]


# --- Downloads (packdownload) and This program's Check now (2026-10-21) --------------------------------------------
class FakeShell:
    def __init__(self):
        self.asked = []

    def ask(self, title, lines, buttons, answers=None, tone=''):
        self.asked.append((title, lines, [b[1] for b in buttons], dict(answers or {})))

    def ask_unsaved(self, what, go):
        return go()


def _packs_world(sc, monkeypatch, tmp_path):
    from overtime_roster.app import packdownload
    cache = tmp_path / 'cache'
    cache.mkdir()
    monkeypatch.setattr(SC, 'patch_cache', lambda: str(cache))
    monkeypatch.delenv('OVERTIME_ART_PACKS', raising=False)
    have = {'looks32.zip'}
    got = []

    def status(cache_dir, game_dir=None, **kw):
        return [{'name': n, 'title': p['title'], 'core': p['core'], 'size': 2 ** 20 * 5,
                 'state': 'here' if n in have else 'missing', 'local_size': 2 ** 20 * 5 if n in have else None,
                 'removable': n in have, 'text': ''} for n, p in packdownload.PACKS.items()]

    def download(names, cache_dir, progress=None, game_dir=None, **kw):
        out = []
        for n in names:
            progress(n, 1, 2)
            got.append(n)
            have.add(n)
            out.append((n, True, 'Downloaded.'))
        return out

    def remove(name, cache_dir):
        had = name in have
        have.discard(name)
        return had
    monkeypatch.setattr(packdownload, 'status', status)
    monkeypatch.setattr(packdownload, 'download', download)
    monkeypatch.setattr(packdownload, 'remove', remove)
    sc.ctl.shell = FakeShell()
    sc.ctl.parts = {}
    return have, got


def _downloads(sc):
    return sc._downloads(sc.known_emulator())


def test_downloads_list_every_pack_and_fetch_them(sc, monkeypatch, tmp_path):
    from overtime_roster.app import packdownload
    have, got = _packs_world(sc, monkeypatch, tmp_path)
    sc.packs = SC.pack_status(SC.patch_cache())
    d = _downloads(sc)
    assert [r['name'] for r in d['rows']] == list(packdownload.PACKS)
    assert d['all']['can'] is False and d['note']                   # shadPS4 not picked yet: nothing to fetch
    assert sc.pack_download('looks.zip') == {'error': d['note']} and got == []
    sc.setup_set_emulator(str(sc.world['emu']))
    d = _downloads(sc)
    assert d['all'] == {'can': True, 'count': 5, 'title': 'Download the 5 packs not on this PC'}
    row = {r['name']: r for r in d['rows']}
    assert row['looks32.zip']['can_remove'] and not row['looks32.zip']['can_download']
    assert row['looks.zip']['can_download'] and row['looks.zip']['size'] == '5 MB'
    assert sc.pack_download('nope.zip') == {'error': 'Overtime Roster does not know this pack.'}
    sc.pack_download('looks.zip')
    assert got == ['looks.zip'] and sc.ctl.busy is None and sc.dl is None
    assert sc.ctl.said[-1] == ('Downloaded: Utah and Seattle looks. Patch the game again to put them in.', 'good')
    sc.packs_download_all()
    assert got == ['looks.zip', 'photos.zip', 'people.zip', 'clubart.zip', 'kits.zip'] and _downloads(sc)['all']['count'] == 0
    sc.packs_download_all()
    assert sc.ctl.said[-1] == ('Every pack is downloaded already.', 'good')
    assert sc._kits(_downloads(sc))['state'] == 'ready'                    # beta1's kits row follows kits.zip


def test_a_switch_waits_while_download_all_runs(sc, monkeypatch, tmp_path):
    from overtime_roster.app import packdownload
    have, got = _packs_world(sc, monkeypatch, tmp_path)
    sc.setup_set_emulator(str(sc.world['emu']))
    sc.ctl.patch_want.update(art=True, photos=True)
    sc.packs = SC.pack_status(SC.patch_cache())
    seen = {}

    def download(names, cache_dir, progress=None, game_dir=None, cancelled=None, dropped=None, **kw):
        assert len(names) > 1
        progress(names[0], 1, 2)
        sc.pack_switch('photos', False)         # several packs in one run: the switches wait for it
        seen.update(want=sc.ctl.patch_want['photos'], dropped=[n for n in names if dropped(n)], stop=cancelled())
        return [(n, True, 'Downloaded.') for n in names]
    monkeypatch.setattr(packdownload, 'download', download)
    sc.packs_download_all()
    assert seen == {'want': True, 'dropped': [], 'stop': False} and sc.ctl.busy is None


def test_get_shadps4_opens_the_official_launcher(sc, monkeypatch):
    opened = []
    monkeypatch.setattr(SC.webbrowser, 'open', opened.append)
    sc.setup_emulator_page()
    assert opened == ['https://github.com/shadps4-emu/shadps4-qtlauncher/releases'] and 'QtLauncher' in sc.ctl.said[-1][0]


def test_any_build_of_shadps4_is_good(sc):
    tile = lambda key, value, tone, text: (value, tone, text)
    main = {'version': '0.21.1 WIP', 'rev': '8a66adab', 'branch': 'main', 'remote': ''}
    assert sc._emulator_tile({'build': main}, tile)[:2] == ('0.21.1 WIP', 'good')
    assert sc._emulator_tile({'build': None}, tile)[:2] == ('Found', 'good')
    # 1.02 C8: good, but said: a build Overtime does not make may crash on its own
    assert sc._emulator_tile({'build': main}, tile)[2].endswith("Not an Overtime build: crashes on it may be the "
                                                                  "build's own.")
    v3 = {**main, 'branch': 'overtime-native-v3-speed'}
    assert 'Not an Overtime build' not in sc._emulator_tile({'build': v3}, tile)[2]


def _extras(sc):
    from overtime_roster.app import patch_ctl
    with sc.ctl.lock:
        want = dict(sc.ctl.patch_want)
    found = patch_ctl.packs_here(SC.patch_cache())
    card = sc.extra_card(sc.known_emulator(), want, patch_ctl.switches(want, found), {}, False)
    return {r['key']: r for r in card['rows']}


def test_a_pack_switch_downloads_the_pack_and_off_keeps_it(sc, monkeypatch, tmp_path):
    from overtime_roster.app import patch_ctl
    have, got = _packs_world(sc, monkeypatch, tmp_path)
    monkeypatch.setattr(patch_ctl, 'packs_here', lambda cache: sorted(have))
    sc.packs = SC.pack_status(SC.patch_cache())
    sc.ctl.patch_want.update(art=False)
    assert _extras(sc)['ice_all']['disabled']                               # no shadPS4 yet, no team art
    sc.setup_set_emulator(str(sc.world['emu']))
    sc.pack_switch('ice_all', True)
    assert got == [] and not sc.ctl.patch_want.get('ice_all') and sc.ctl.said[-1][1] == 'caution'
    sc.ctl.patch_want.update(art=True)
    assert list(_extras(sc)) == list(patch_ctl.EXTRA_KEYS) and 'nothing is downloaded' in _extras(sc)['alts_intl']['text']
    sc.pack_switch('alts_intl', True)
    assert got == ['kitlayers_intl.zip'] and sc.ctl.busy is None and sc.dl is None and sc.ctl.patch_want['alts_intl']
    assert sc.ctl.said[-1][1] == 'good' and 'Press Patch' in sc.ctl.said[-1][0]
    assert _extras(sc)['alts_intl']['on'] and _extras(sc)['alts_intl']['text'] == 'Downloaded (5 MB).'
    assert patch_ctl.switches(sc.ctl.patch_want, sorted(have))['alts_intl']
    sc.pack_switch('alts_intl', False)
    assert 'kitlayers_intl.zip' in have and not sc.ctl.patch_want['alts_intl']   # kept on this PC
    assert 'Kept on this PC' in _extras(sc)['alts_intl']['text']
    picked, now = {'alts_intl': False}, {'alts_intl': True}
    rows = sc.extra_card(sc.known_emulator(), dict(sc.ctl.patch_want), picked, now, True)['rows']
    row = next(r for r in rows if r['key'] == 'alts_intl')
    assert row['tag']['text'] == 'Patch to take away' and 'Kept on this PC' in row['text']
    sc.pack_switch('alts_intl', True)
    assert got == ['kitlayers_intl.zip'] and sc.ctl.patch_want['alts_intl']      # here already: no second download
    assert sc.pack_switch('nope', True) == {'error': 'Overtime Roster does not know this pack.'}


def test_packs_switched_on_during_a_download_wait_their_turn_and_a_failure_goes_off(sc, monkeypatch, tmp_path):
    from overtime_roster.app import packdownload, patch_ctl
    have, got = _packs_world(sc, monkeypatch, tmp_path)
    monkeypatch.setattr(patch_ctl, 'packs_here', lambda cache: sorted(have))
    sc.setup_set_emulator(str(sc.world['emu']))
    sc.ctl.patch_want.update(art=True, ice_all=True, alts_intl=True)        # both on before the first job starts
    sc.packs = SC.pack_status(SC.patch_cache())
    sc._extras_next()
    assert got == ['ice_all.zip', 'kitlayers_intl.zip'] and sc.ctl.busy is None
    have.difference_update(patch.EXTRA_PACKS)
    sc.ctl.patch_want.update(ice_all=False, alts_intl=False)
    sc.packs = SC.pack_status(SC.patch_cache())

    def broken(names, cache_dir, **kw):
        return [(names[0], False, 'The disk said no.')]
    monkeypatch.setattr(packdownload, 'download', broken)
    sc.pack_switch('alts_intl', True)
    assert not sc.ctl.patch_want['alts_intl'] and sc.ctl.said[-1] == ('National team jerseys: The disk said no.', 'bad')

    def crashed(names, cache_dir, **kw):
        raise OSError('disk full')
    monkeypatch.setattr(packdownload, 'download', crashed)
    sc.pack_switch('ice_all', True)
    assert not sc.ctl.patch_want['ice_all'] and sc.ctl.busy is None         # one try, not a loop


def test_a_pack_switched_off_while_it_downloads_stops(sc, monkeypatch, tmp_path):
    from overtime_roster.app import packdownload, patch_ctl
    have, got = _packs_world(sc, monkeypatch, tmp_path)
    monkeypatch.setattr(patch_ctl, 'packs_here', lambda cache: sorted(have))
    sc.setup_set_emulator(str(sc.world['emu']))
    sc.ctl.patch_want.update(art=True)
    sc.packs = SC.pack_status(SC.patch_cache())

    def download(names, cache_dir, progress=None, game_dir=None, cancelled=None, dropped=None, **kw):
        progress(names[0], 1, 2)
        row = _extras(sc)['ice_all']
        assert row['progress'] == 0.5 and row['text'] == 'Downloading... 50 % of 5 MB' and not row['disabled']
        assert _extras(sc)['alts_intl']['disabled'] is False                # another can be switched on meanwhile
        assert not dropped(names[0])
        sc.pack_switch('ice_all', False)
        assert dropped(names[0]) and not cancelled()        # that pack stops; a run's other packs would go on
        return [(names[0], False, packdownload.STOPPED)]
    monkeypatch.setattr(packdownload, 'download', download)
    sc.pack_switch('ice_all', True)
    assert not sc.ctl.patch_want['ice_all'] and sc.ctl.busy is None and sc.dl is None
    assert 'ice_all.zip' not in have


def test_each_asset_switch_downloads_its_own_pack_and_a_group_switch_its_main_ones(sc, monkeypatch, tmp_path):
    """v0.70.0: no all-or-nothing pack. The team art, photos and 3D jerseys download like the jersey and ice packs, when
    switched on; Updated assets' own switch turns the three on (art first) and leaves the big downloads a choice."""
    from overtime_roster.app import patch_ctl
    have, got = _packs_world(sc, monkeypatch, tmp_path)
    have.clear()
    monkeypatch.setattr(patch_ctl, 'packs_here', lambda cache: sorted(have))
    sc.ctl.patch_want.update(roster=True, art=False, kits=False, photos=False)
    sc.packs = SC.pack_status(SC.patch_cache())
    sc.setup_set_emulator(str(sc.world['emu']))

    def rows():
        card = sc.extra_card(sc.known_emulator(), dict(sc.ctl.patch_want), {}, {}, False, keys=patch_ctl.ASSET_PACKS)
        return {r['key']: r for r in card['rows']}
    assert list(rows()) == list(patch_ctl.ASSET_PACKS)
    assert not rows()['art']['disabled'] and 'nothing is downloaded (15 MB' in rows()['art']['text']
    assert rows()['kits']['disabled'] and rows()['kits']['text'] == patch_ctl.ART_NEEDED
    sc.pack_switch('kits', True)                                            # needs the team art first
    assert got == [] and not sc.ctl.patch_want['kits']
    sc.pack_switch('art', True)
    assert got == ['looks32.zip', 'looks.zip', 'clubart.zip'] and sc.ctl.patch_want['art']
    assert patch_ctl.switches(sc.ctl.patch_want, sorted(have))['art'] and rows()['art']['quiet']
    sc.ctl.setup = sc
    group = lambda key, on: patch_ctl.PatchCtl.patch_group(types.SimpleNamespace(ctl=sc.ctl), key, on)
    group('assets', True)
    assert got[3:] == ['photos.zip', 'people.zip', 'kits.zip'] and all(sc.ctl.patch_want[k] for k in patch_ctl.PACK_KEYS)
    assert not any(sc.ctl.patch_want.get(k) for k in patch_ctl.EXTRA_KEYS)   # the big downloads stay a choice
    group('assets', False)
    assert not any(sc.ctl.patch_want.get(k) for k in patch_ctl.ASSET_PACKS) and 'kits.zip' in have   # kept on this PC
    group('menus', True)
    assert sc.ctl.patch_want['text'] and sc.ctl.patch_want['menus'] and not sc.ctl.patch_want.get('chel')
    group('league', False)
    assert not any(sc.ctl.patch_want[k] for k in ('names', 'roster', 'league'))
    assert group('nope', True) == {'error': 'no such group'}
    sc.ctl.busy = 'Patching NHL 19...'
    group('league', True)
    assert not sc.ctl.patch_want['roster'] and sc.ctl.said[-1] == ('Wait for the patch to finish.', 'caution')
    sc.ctl.busy = None


def test_the_pack_card_is_not_the_jersey_packs_download(sc, monkeypatch, tmp_path):
    have, _got = _packs_world(sc, monkeypatch, tmp_path)
    sc.setup_set_emulator(str(sc.world['emu']))
    sc.packs = SC.pack_status(SC.patch_cache())
    sc.dl = {'names': ['kitlayers_intl.zip'], 'name': 'kitlayers_intl.zip', 'part': 0.1, 'share': 0.1}
    sc.ctl.busy = 'Downloading'
    assert sc.pack_card(sc.known_emulator())['state'] != 'downloading'
    sc.ctl.busy, sc.dl = None, None


def test_only_the_packs_switched_on_are_served(monkeypatch, tmp_path):
    from overtime_core import kitcompose
    from overtime_roster.app import sources
    monkeypatch.delenv('OVERTIME_ART_PACKS', raising=False)
    monkeypatch.setattr(sources, 'BUILD_PACKS', str(tmp_path / 'exe-packs'))
    monkeypatch.setattr(sources, 'REPO_PACKS', str(tmp_path / 'repo-packs'))
    # the jerseys a family's layer pack made on this PC (patch.make_kits) are served as the family's switch says
    names = {'looks32.zip': 'looks32', patch.ICE_PACK: 'ice_all', patch.RINK_PACK: 'rink',
             **{kitcompose.local_pack(f): kitcompose.served_name(f) for f in kitcompose.FAMILIES}}
    for i, (name, served) in enumerate(names.items()):
        art.write_pack(str(tmp_path / name), served, {f'nhl/ui/kettle_assets/teamlogos/large/t{i}.gnf': b'GNF ' + bytes(60)})
    layers = []
    want = {'art': True, 'kits': False, 'photos': False, 'alts_intl': True, 'ice_all': True}
    packs = patch.art_layer(want, layers, str(tmp_path))
    assert [p.name for p in packs] == ['looks32', 'ice_all', 'alts-intl'] and layers == ['art']
    assert not set(patch.KITLAYER_PACKS) & set(patch.ART_PACKS)     # the layer packs are made into textures first
    assert [p.name for p in patch.art_layer({'art': True, 'kits': False, 'photos': False}, [], str(tmp_path))] == ['looks32']


def test_downloads_delete_asks_first(sc, monkeypatch, tmp_path):
    have, _got = _packs_world(sc, monkeypatch, tmp_path)
    sc.packs = SC.pack_status(SC.patch_cache())
    sc.pack_remove('looks.zip')                                     # not downloaded: nothing to ask
    assert sc.ctl.shell.asked == [] and 'nothing downloaded' in sc.ctl.said[-1][0]
    sc.pack_remove('looks32.zip')
    (title, _lines, buttons, answers), = sc.ctl.shell.asked
    assert title == 'Delete "Team art for all 32 teams"?' and buttons == ['delete', 'keep']
    assert 'looks32.zip' in have
    answers['delete']()
    assert 'looks32.zip' not in have and sc.ctl.said[-1][1] == 'good'
    assert not {r['name']: r for r in _downloads(sc)['rows']}['looks32.zip']['can_remove']


def test_check_now_asks_what_it_found(sc, monkeypatch):
    from overtime_roster.app import selfupdate
    sc.ctl.shell = FakeShell()
    marked = []
    monkeypatch.setattr(selfupdate, 'mark_checked', lambda *a: marked.append(1))
    monkeypatch.setattr(selfupdate, 'latest', lambda fetch_text=None, **kw: None)
    sc.check_now()
    assert sc.ctl.shell.asked[-1][0] == 'You have the newest version' and marked and sc.looked
    assert sc._program()['state'] == {'tone': 'good', 'text': 'This is the newest version.'}

    def offline(fetch_text=None, **kw):
        try:
            fetch_text('https://example.invalid/latest.json')
        except Exception:
            return None
    monkeypatch.setattr(selfupdate, 'http_text', lambda url, timeout=None: (_ for _ in ()).throw(OSError('down')))
    monkeypatch.setattr(selfupdate, 'latest', offline)
    marked.clear()
    sc.check_now()
    assert sc.ctl.shell.asked[-1][0] == 'The program could not look' and not marked
    release = types.SimpleNamespace(text='9.9.9', notes='- Faster\n- Better', page='', can_install=lambda: False)
    monkeypatch.setattr(selfupdate, 'latest', lambda fetch_text=None, **kw: release)
    sc.check_now()
    title, lines, buttons, answers = sc.ctl.shell.asked[-1]
    assert title == 'Version 9.9.9 is out' and 'Faster' in lines and buttons == ['page', 'later', 'skip']
    assert sc._program()['newer'] == {'version': '9.9.9', 'notes': ['Faster', 'Better']}
    answers['skip']()
    assert sc._program()['newer'] is None and sc.ctl.prefs['setup']['skipped'] == '9.9.9'
    sc.ctl.busy = 'Patching NHL 19...'
    assert sc.check_now() is None and sc.ctl.said[-1] == ('Wait a moment: patching NHL 19 is still running.', 'caution')


@pytest.mark.game
def test_rosters_delete_moves_the_save_to_the_recycle_bin(game_dir, default_roster, tmp_path, monkeypatch):
    """Through the Controller, on the game's roster and a throwaway saves folder: the game's roster cannot go,
    a save goes only after the question (and not while shadPS4 runs); the open one gone, the Overtime default opens."""
    import shutil
    from overtime_roster.app import controller as C, sources, trash
    from test_savebar_app import Host, _template_save
    monkeypatch.setenv('OVERTIME_ROSTER_HOME', str(tmp_path / 'home'))

    def inline(work, done=None, failed=None, expected=()):
        try:
            out = work()
        except expected as err:
            return failed and failed(str(err))
        return done and done(out)
    monkeypatch.setattr(jobs, 'run', inline)
    moved = []
    monkeypatch.setattr(trash, '_shell_delete', lambda op: moved.append(op.pFrom) or shutil.rmtree(op.pFrom) or 0)
    monkeypatch.setattr(trash.sys, 'platform', 'win32')
    running = [False]
    monkeypatch.setattr(overlay, 'emulator_running', lambda: running[0])
    saves = str(tmp_path / 'saves')
    _template_save(saves)
    c = C.Controller(Host(), game_dir=game_dir, save_dir=saves)
    c.load_source(sources.GAME_ID)
    assert c.calls['rosters_delete']('game') == {'error': 'The game roster and the Overtime default cannot be deleted.'}
    c.calls['save_name']('Gone soon')
    c.calls['save'](None)
    rosters = c.parts['rosters']
    ident = rosters.open_id
    assert ident == 'save:RosterCustom0' and os.path.isdir(os.path.join(saves, 'RosterCustom0'))
    running[0] = True
    c.calls['rosters_delete'](ident)
    assert c.host.snap('question')['title'] == 'Close shadPS4 first'
    running[0] = False
    c.calls['rosters_delete'](ident)
    q = c.host.snap('question')
    assert q['title'] == 'Move "Gone soon" to the Recycle Bin?' and [b['answer'] for b in q['buttons']] == ['delete', 'keep']
    assert any('Overtime default opens instead' in line for line in q['lines'])
    c.calls['answer'](q['id'], 'delete')
    assert moved == [os.path.join(saves, 'RosterCustom0')] and not os.path.exists(moved[0])
    assert rosters.open_id != ident and c.session is not None          # the Overtime default is open now
    assert 'is in the Recycle Bin' in c.status['text']


def test_one_click_never_downloads_packs(sc, monkeypatch, tmp_path):
    """v0.10.0: Patch uses only the packs here; downloading is the Photos, logos pack card's."""
    from overtime_roster.app import packdownload, patch_ctl
    monkeypatch.setattr(patch_ctl, 'cache_dir', lambda: str(tmp_path / 'cache'))
    monkeypatch.setattr(packdownload, 'missing_core', lambda cache, game_dir=None: ['looks32.zip', 'photos.zip'])
    monkeypatch.setattr(packdownload, 'download', lambda *a, **kw: pytest.fail('the patch downloaded a pack'))
    monkeypatch.setattr(SC.SetupController, '_default_roster', lambda self: object())
    ice = []
    monkeypatch.setattr(patch, 'seattle_ice', lambda raw, schema, own, log=None: ice.append(own) or raw)
    sc.ctl.game = types.SimpleNamespace(ok=True, schema=lambda: None)
    sc.ctl.patch_want.update(art=True, roster=True, photos=True)
    sc.setup_refresh()
    sc.setup_patch()
    assert sc.calls['apply'] and 'art' not in sc.calls['apply'][0]     # no pack here: the art switch is off
    assert ice == [False]       # v0.97.0: so Seattle's centre ice is not its own (no picture of it is served)
    text, tone = next((t, tone) for t, tone in reversed(sc.ctl.said) if t.startswith('Patched'))
    assert tone == 'good' and 'not downloaded' not in text


def test_pack_switches_need_the_pack():
    from overtime_roster.app import patch_ctl
    everything = list(patch.ART_PACKS)
    assert not any(patch_ctl.switches({'roster': True}, everything)[k] for k in patch_ctl.PACK_KEYS)   # off by default
    on = {'roster': True, 'art': True, 'photos': True, 'kits': True}
    assert all(patch_ctl.switches(on, everything)[k] for k in patch_ctl.PACK_KEYS)
    assert not any(patch_ctl.switches(on, [])[k] for k in patch_ctl.PACK_KEYS)
    assert patch_ctl.why(on, 'art', []) == patch_ctl.NO_PACK and 'Utah' in patch_ctl.NO_PACK and 'Seattle' in patch_ctl.NO_PACK
    assert patch_ctl.why(on, 'art', ['looks.zip']) is None                       # either looks pack is the art
    assert patch_ctl.why(on, 'kits', ['looks.zip']) == patch_ctl.NO_PACK         # the kits need kits.zip
    assert patch_ctl.why(dict(on, roster=False), 'photos', everything) == \
        f'Needs the {patch_ctl.SEASON_LABEL} default roster.'
    assert patch_ctl.why(dict(on, art=False), 'photos', everything) == 'Needs "Team art".'
    served = patch_ctl.served({'layers': {'art': {'packs': [{'name': 'looks'}, {'name': 'photos'}]}}})
    assert served['photos'] and served['art'] and not served['kits']


def test_an_all_on_patch_with_the_people_pack_is_not_changed():
    """1.00.0 real-exe check (2026-11-27): with people.zip here Patch serves it instead of photos.zip, and the tab said
    "You changed the switches: press Patch again" for ever. The art packs as that Patch recorded them."""
    from overtime_roster.app import patch_ctl
    names = ['looks', 'ice-all', 'rink', 'kits', 'kits-pants', 'alts-nhl', 'alts-intl', 'alts-clubs', 'people', 'looks',
             'alts-hometown', 'people_local', 'clubart_local']
    st = {'layers': {'names': {}, 'text': {}, 'database': {}, 'league': {}, 'menus': {'options': {'chel': True}},
                     'art': {'packs': [{'name': n} for n in names]}}}
    served = patch_ctl.served(st)
    assert all(served.values()), [k for k, on in served.items() if not on]
    assert not patch_ctl.served({'layers': {'art': {'packs': [{'name': 'looks'}, {'name': 'clubart_local'}]}}})['photos']
    chips = {c['key']: c['text'] for c in patch_ctl.chips(st, True)}
    assert chips['photos'] == 'NHL.com player photos' and chips['art'] == '4 art packs'   # looks x2, rink, clubart_local


def _card(sc):
    return sc.pack_card(sc.known_emulator())


def test_pack_card_downloads_all_and_switches_on(sc, monkeypatch, tmp_path):
    from overtime_roster.app import patch_ctl
    have, got = _packs_world(sc, monkeypatch, tmp_path)
    monkeypatch.setattr(patch_ctl, 'packs_here', lambda cache: sorted(have))
    sc.ctl.patch_want.update(roster=True)
    sc.packs = SC.pack_status(SC.patch_cache())
    card = _card(sc)
    assert card['title'] == SC.PACK_TITLE and not card['can_download'] and 'Find NHL 19' in card['text']
    sc.setup_set_emulator(str(sc.world['emu']))
    card = _card(sc)
    assert card['state'] == 'partial' and card['can_download'] and card['size'] == '25 MB'   # the 5 missing
    assert card['text'] == '1 of 6 packs downloaded. Download the rest (25 MB).' and card['can_remove']
    sc.packs_get()
    assert got == ['looks.zip', 'photos.zip', 'people.zip', 'clubart.zip', 'kits.zip'] and sc.dl is None
    assert sc.ctl.said[-1] == (f'{SC.PACK_TITLE} downloaded and switched on. Press Patch to put it in the game.',
                               'good')
    assert all(sc.ctl.patch_want[k] for k in patch_ctl.PACK_KEYS)
    assert sc.ctl.prefs['patch']['art'] and sc.ctl.prefs['patch']['kits']
    card = _card(sc)
    assert card['state'] == 'here' and card['tone'] == 'good' and card['size'] == '30 MB'


def test_pack_card_photos_wait_for_the_roster_switch(sc, monkeypatch, tmp_path):
    from overtime_roster.app import patch_ctl
    have, _got = _packs_world(sc, monkeypatch, tmp_path)
    monkeypatch.setattr(patch_ctl, 'packs_here', lambda cache: sorted(have))
    sc.ctl.patch_want.update(roster=False)
    sc.setup_set_emulator(str(sc.world['emu']))
    sc.packs = SC.pack_status(SC.patch_cache())
    sc.packs_get()
    assert sc.ctl.patch_want['art'] and sc.ctl.patch_want['kits'] and not sc.ctl.patch_want['photos']


def test_pack_card_delete_asks_then_switches_off(sc, monkeypatch, tmp_path):
    from overtime_roster.app import patch_ctl
    have, _got = _packs_world(sc, monkeypatch, tmp_path)
    have.update(n for n in patch.ART_PACKS if n not in patch.EXTRA_PACKS)   # the switched packs are not the card's
    monkeypatch.setattr(patch_ctl, 'packs_here', lambda cache: sorted(have))
    sc.ctl.patch_want.update(art=True, photos=True, kits=True, roster=True)
    sc.packs = SC.pack_status(SC.patch_cache())
    sc.packs_drop()
    (title, lines, buttons, answers), = sc.ctl.shell.asked
    assert title == 'Delete the downloaded assets?' and buttons == ['delete', 'keep'] and '25 MB' in lines[0]
    assert have == set(patch.ART_PACKS) - set(patch.EXTRA_PACKS)         # nothing gone before the answer
    answers['delete']()
    assert not have and not any(sc.ctl.patch_want[k] for k in patch_ctl.PACK_KEYS)
    assert sc.ctl.said[-1] == ('The downloaded assets are deleted. Patch the game again to take them out.', 'good')
    card = _card(sc)
    assert card['state'] == 'missing' and not card['can_remove']
    sc.setup_set_emulator(str(sc.world['emu']))
    assert patch_ctl.NO_PACK in _card(sc)['text']


def test_pack_switches_migrate_once(tmp_path, monkeypatch):
    """v0.10.0: a fresh install has the pack switches off; an older install keeps them when it has a pack in the
    cache or the game is served art; after the marker the settings are taken as they are."""
    from overtime_roster.app import controller as C, paths
    monkeypatch.setattr(paths, 'app_dir', lambda name: str(tmp_path / name))
    game = tmp_path / 'game'
    old = {'patch': {'text': False, 'kits': False}}
    assert C.packs_migrate({}, str(game)) == {}                               # fresh: the defaults (off)
    assert C.packs_migrate(old, str(game)) == {'text': False}                 # no pack: the pack switches go off
    (tmp_path / 'cache').mkdir()
    (tmp_path / 'cache' / 'looks.zip').write_bytes(b'PK')
    assert C.packs_migrate(old, str(game)) == {'text': False, 'art': True, 'photos': True, 'kits': False}
    (tmp_path / 'cache' / 'looks.zip').unlink()
    monkeypatch.setattr(overlay, '_load_state', lambda game_dir: {'layers': {'art': {'packs': []}}})
    assert C.packs_migrate(old, str(game))['art'] is True                     # served art counts too
    marked = {'patch': {'art': False, 'photos': True}, 'packs_default': C.PACKS_DEFAULT}
    assert C.packs_migrate(marked, str(game)) == {'art': False, 'photos': True}


def test_a_new_server_and_switched_off_network_need_no_patch(sc, monkeypatch):
    """Owner, 2026-11-03: "the app doesnt need a patch each time we edit network settings"."""
    from overtime_roster.app import patch_ctl
    sc.setup_set_server('192.168.1.15')                 # not patched yet: Patch puts it in
    assert sc.ctl.said[-1] == ('Server set to 192.168.1.15. Patch the game to use it.', 'good')
    sc.setup_set_server('')
    sc.setup_refresh()
    sc.setup_patch()
    emu = str(sc.world['emu'])
    sc.setup_set_server('192.168.1.15')
    st = gamesetup.status(emu)
    assert st['intact'] and st['targets']['redirector'] == '192.168.1.15'
    assert sc.ctl.said[-1] == ('Server set to 192.168.1.15. NHL 19 uses it from its next start.', 'good')
    cfg_path = sc.world['user'] / 'custom_configs' / 'CUSA11126.json'
    cfg = json.loads(cfg_path.read_text())
    cfg['GPU'] = {'full_screen': False}                 # the player's own shadPS4 setting: still patched
    cfg_path.write_text(json.dumps(cfg))
    assert gamesetup.status(emu)['intact']
    cfg['General']['shad_net_enabled'] = False          # a network switch off: Play turns it on again
    cfg_path.write_text(json.dumps(cfg))
    assert gamesetup.status(emu)['problems'] == [f'network switched off: {cfg_path}']
    monkeypatch.setattr(overlay, 'emulator_running', lambda: True)
    sc.setup_set_server('')                             # shadPS4 runs: the next start does it
    assert sc.ctl.said[-1] == ('The Overtime server is set again. NHL 19 uses it from its next start.', 'good')
    assert gamesetup.status(emu)['targets']['redirector'] == '192.168.1.15'
    monkeypatch.setattr(overlay, 'emulator_running', lambda: False)
    at_start = []
    monkeypatch.setattr(launch, 'start', lambda emu_exe, game_dir: at_start.append(gamesetup.status(emu)) or
                        types.SimpleNamespace(pid=7, poll=lambda: 0))
    monkeypatch.setattr(sc, '_watch_play', lambda emu_exe, proc: None)
    assert patch_ctl.start(sc) == {'ok': True}
    assert at_start[0]['intact'] and at_start[0]['targets']['redirector'] == 'ot.puckpeak.com'
    after = json.loads(cfg_path.read_text())
    # readbacks back to Precise too, and the display mode the app holds (borderless by default) over a hand edit
    assert after['GPU'] == {'full_screen': True, 'full_screen_mode': 'Fullscreen (Borderless)', **gamesetup.GPU_SETTINGS}
    assert after['General']['shad_net_enabled'] is True
    assert patch_ctl.refresh_network(sc) == 'same'
    sc.setup_unpatch()                                  # the player's own settings come back as they were
    general = json.loads(cfg_path.read_text())['General']
    assert general['connected_to_network'] is False and 'shad_net_enabled' not in general


def test_a_patch_file_of_another_version_still_asks_for_patch(sc):
    from overtime_roster.app import patch_ctl
    sc.setup_refresh()
    sc.setup_patch()
    path = sc.world['user'] / 'patches' / 'Overtime' / gamesetup.PATCH_FILE
    path.write_bytes(path.read_bytes().replace(b'82104380', b'82104381'))
    assert patch_ctl.refresh_network(sc) is None
    sc.setup_set_server('192.168.1.15')
    assert sc.ctl.said[-1] == ('Server set to 192.168.1.15. Patch the game again to use it.', 'good')


def test_a_money_table_patch_does_not_know_is_named_and_the_patch_goes_on(sc, monkeypatch):
    """1.01, P1 (a 1.00.0 report: "capdefs.brk is not the capdefs.brk this patch knows" stopped the whole Patch)."""
    from overtime_roster.app import patch_ctl
    logged = []
    monkeypatch.setattr(sc.ctl.host, 'log', lambda *a: logged.append(' '.join(map(str, a))))
    monkeypatch.setattr(overlay, 'apply', lambda game_dir, layers, **kw: {'layers': {
        'league': {'alignment': 'SEA Pacific, UTA Central', 'money_skipped': 'databigs/boot.big'}}})
    sc.ctl.patch_want.update(league=True)
    sc.setup_refresh()
    sc.setup_patch()
    text, tone = sc.ctl.said[-1]
    assert tone == 'good' and text.endswith(patch_ctl.MONEY_SKIPPED)
    assert any('databigs/boot.big' in line and 'kept as it is' in line for line in logged)


def test_a_game_without_english_text_is_patched_without_the_text_layers(sc, monkeypatch):
    """CUSA11116 (2026-11-03): no English text file leaves the text layers out with a line; the rest goes in."""
    from overtime_roster.app import patch_ctl
    monkeypatch.setattr(patch_ctl, 'game_text', lambda game_dir, log=None: None)
    sc.ctl.patch_want.update(names=True, league=True)
    sc.setup_refresh()
    sc.setup_patch()
    assert sc.calls['apply'] == [['league']]
    assert sc.ctl.prefs['left_out'] == ['text', 'names']
    text, tone = sc.ctl.said[-1]
    assert tone == 'good' and text.endswith("The Overtime texts and the new team names stay the game's own: this NHL 19 "
                                            'has no English text file.')
    monkeypatch.setattr(patch_ctl, 'game_text', lambda game_dir, log=None: 'eng_gb')
    monkeypatch.setattr(overlay, 'layer_fits', lambda game_dir, layer, lang: layer == 'text')
    sc.setup_patch()
    assert sc.calls['apply'][-1] == ['text', 'league'] and sc.ctl.prefs['left_out'] == ['names']
    assert sc.ctl.said[-1][0].endswith("The new team names stay the game's own: its English text file (eng_gb) is not "
                                       'the one the patch knows.')


def test_an_update_folder_alone_is_refused_in_plain_words(tmp_path):
    from overtime_roster.app import patch_ctl
    from test_textpack import make_eb
    (tmp_path / 'databigs').mkdir()
    make_eb(str(tmp_path / 'databigs' / 'patch_inxp_56.big'), [('nhl/data/kettle/loc', 'eng_us.db', b'x')])
    with pytest.raises(patch_ctl.Refused, match='update but not the game itself'):
        patch_ctl.game_text(str(tmp_path))
    make_eb(str(tmp_path / 'databigs' / 'inxp_00.big'), [('nhl/data/common/gamemodes/database/t3db', 'nhl_game-meta.xml', b'x'),
                                                         ('nhl/data/kettle/loc', 'ger_de-meta.xml', b'x')])
    said = []
    assert patch_ctl.game_text(str(tmp_path), log=said.append) == 'eng_us'
    assert said == ['Text files: eng_us; metas: ger_de. The patch edits eng_us (read with the ger_de meta).']


# --- v0.50.1: Patch makes the club logos of the roster NHL 19 plays, never the shipped default's 2018 names ----------
def _moved_save(raw, schema):
    """The shipped default as Update leaves its AHL: the four clubs that moved under their 2026 names."""
    from overtime_core import rosterupdate as R, tdb, teams as T
    db = tdb.Database.parse(raw, schema)
    rows = db[T.TEAMS]
    for i, r in enumerate(rows.rows()):
        if r['teamname'].rstrip('\x00 ') in R.AHL_MOVED and r['league'] == R.AHL_LEAGUE:
            rows.set(i, 'teamname', R.AHL_MOVED[r['teamname'].rstrip('\x00 ')])
    return db.to_bytes()


def _logo_clubs():
    from overtime_core import rosterupdate as R
    return [{'key': R._team_key(n), 'name': n, 'league': R.AHL_LEAGUE, 'art': 900 + i, 'logos': {'large': 'x'},
             'ice': None} for i, n in enumerate(sorted(R.AHL_MOVED.values()))]


def _patch_with_logos(sc, monkeypatch, tmp_path, database, came, schema):
    from overtime_roster.app import patch_ctl
    made = []
    monkeypatch.setattr(patch_ctl, 'cache_dir', lambda: str(tmp_path / 'cache'))
    monkeypatch.setattr(patch, '_test_found', patch.ART_PACKS, raising=False)
    monkeypatch.setattr(patch, 'clubart_source', lambda cache_dir=None: str(tmp_path / 'clubart.zip'))
    monkeypatch.setattr(patch, 'make_kits', lambda *a, **kw: {})
    monkeypatch.setattr(patch, 'make_clubart', lambda teams, game_dir, cache, log=None, **kw: made.append(teams) or {
        'clubs': 4, 'files': 8, 'drawn': 0, 'missing': ['Somebody'], 'kept': False})

    def default(self):
        self.default_came = came
        return database
    monkeypatch.setattr(SC.SetupController, '_default_roster', default)
    sc.ctl.game = types.SimpleNamespace(schema=lambda: schema, ok=True)
    sc.ctl.patch_want.update(art=True, roster=True)
    sc.setup_refresh()
    sc.setup_patch()
    return made


@pytest.mark.game
def test_patch_without_update_makes_the_logos_of_the_active_save(sc, monkeypatch, tmp_path, game_db):
    """The owner's v0.50.0 game: Update saved RosterCustom0 (the active roster) before clubart.zip was here; a Patch in
    a later app session (no default_roster.db: the shipped default, 2018 AHL names) made the logos of that default, so
    Abbotsford, Henderson, Hamilton and Calgary kept their 2018 logos. Fails on v0.50.0."""
    from overtime_core import clubart
    from overtime_roster.app import savegame
    raw, schema = game_db
    saves = tmp_path / 'saves'
    (saves / 'RosterCustom0').mkdir(parents=True)
    (saves / 'Profile0').mkdir()
    sc.ctl.save_dir = str(saves)
    moved = _moved_save(raw, schema)
    monkeypatch.setattr(savegame, 'active_roster', lambda save_dir: 'RosterCustom0')
    monkeypatch.setattr(savegame, 'read', lambda folder: types.SimpleNamespace(db_bytes=moved))
    made = _patch_with_logos(sc, monkeypatch, tmp_path, raw, 'embedded', schema)
    assert len(made) == 1
    found, _missing = clubart.matches(made[0], _logo_clubs())
    assert sorted(c['name'] for c in found.values()) == ['Abbotsford Canucks', 'Calgary Wranglers',
                                                         'Hamilton Hammers', 'Henderson Silver Knights']
    text, _tone = next((t, tone) for t, tone in reversed(sc.ctl.said) if t.startswith('Patched'))
    assert "Club logos: 4 clubs matched, 1 slot kept NHL 19's own logo (the update has no club for it)." in text
    assert any('club logos of roster RosterCustom0: 4 clubs matched' in line for line in sc.ctl.host.logs)


@pytest.mark.game
def test_patch_on_the_shipped_default_says_so(sc, monkeypatch, tmp_path, game_db):
    """No save and no Update: the logos follow the shipped default, and the result says the moved clubs keep their
    2018 logos until an Update."""
    from overtime_roster.app import patch_ctl
    raw, schema = game_db
    sc.ctl.save_dir = str(tmp_path / 'no-saves')
    made = _patch_with_logos(sc, monkeypatch, tmp_path, raw, 'embedded', schema)
    assert len(made) == 1
    text, _tone = next((t, tone) for t, tone in reversed(sc.ctl.said) if t.startswith('Patched'))
    assert patch_ctl.SHIPPED_LOGOS in text


def test_clubart_roster_order(monkeypatch, tmp_path):
    """Which roster the club logos follow: the active save, the rebuilt default, the default NHL 19 plays (the profile
    says its own roster), the last Update's save, the shipped default."""
    from overtime_core import tdb
    from overtime_roster.app import patch_ctl, savegame
    monkeypatch.setattr(tdb.Database, 'parse', classmethod(lambda cls, raw, schema=None, verify=True: {
        'teams': types.SimpleNamespace(rows=lambda: [raw])}))
    monkeypatch.setattr(patch_ctl.T, 'TEAMS', 'teams')
    monkeypatch.setattr(savegame, 'read', lambda folder: types.SimpleNamespace(db_bytes=os.path.basename(folder)))
    active = [None]
    monkeypatch.setattr(savegame, 'active_roster', lambda save_dir: active[0])
    saves = tmp_path / 'saves'
    for name in ('RosterCustom0', 'RosterCustom1'):
        (saves / name).mkdir(parents=True)
    ctl = types.SimpleNamespace(game=types.SimpleNamespace(schema=lambda: None), save_dir=str(saves),
                                host=FakeHost(), prefs={'update_saved': {
                                    'RosterCustom0': {'when': '2026-11-03 20:44'},
                                    'RosterCustom1': {'when': '2026-11-01 10:00'},
                                    'RosterCustom2': {'when': '2026-11-04 09:00'}}})   # gone: skipped

    def pick(database, came):
        rows, origin, where = patch_ctl.clubart_roster(ctl, database, came)
        return rows and rows[0], origin, where
    active[0] = 'RosterCustom1'
    assert pick('DB', 'cache') == ('RosterCustom1', 'save', 'RosterCustom1')
    active[0] = None
    assert pick('DB', 'cache') == ('DB', 'default', None)
    assert pick('DB', 'update') == ('DB', 'default', None)
    assert pick('DB', 'embedded') == ('RosterCustom0', 'save', 'RosterCustom0')      # no profile: the last Update's
    assert pick(None, None) == ('RosterCustom0', 'save', 'RosterCustom0')
    (saves / 'Profile0').mkdir()                                                    # NHL 19 plays its own roster
    assert pick('DB', 'embedded') == ('DB', 'shipped', None)
    ctl.save_dir = None
    assert pick(None, None) == (None, None, None)


# --- Folders list: found, or set by hand (owner 2026-11-07: "either find the shadps4 paths or pick a custom path") ---
def _portable(tmp_path):
    """A portable shadPS4 elsewhere, its data in V/ShadPS4/user (a tester's layout)."""
    data = tmp_path / 'V' / 'ShadPS4' / 'user'
    (data / 'home' / '1000' / 'savedata' / 'CUSA11126').mkdir(parents=True)
    (data / 'config.json').write_text(json.dumps({'General': {'install_dirs': []}}), encoding='utf-8')
    return data


def test_folders_list_shows_what_was_found(sc):
    sc.setup_refresh()
    rows = {r['key']: r for r in sc._folders()}
    assert list(rows) == ['emulator', 'game', 'data', 'saves', 'cache']
    assert rows['emulator']['path'] == str(sc.world['emu']) and not rows['emulator']['custom']
    assert rows['game']['ok'] and rows['data']['path'] == str(sc.world['user']) and rows['data']['ok']


def test_a_found_game_on_1_00_is_not_called_not_found(sc):
    # audit 2026-12-07: the Folders row said "not found" for a found NHL 19 that is still on 1.00
    sc.setup_refresh()
    problem = f'NHL 19 version 01.00; Overtime needs update {gamesetup.APP_VER}'
    sc.found['game'] = dict(sc.found['game'], ok=False, title_id='CUSA11126', app_ver='01.00', problem=problem)
    row = {r['key']: r for r in sc._folders()}['game']
    assert not row['ok'] and row['tag'] == 'needs update' and row['why'] == problem
    sc.found['game'] = dict(sc.found['game'], title_id='CUSA00001', problem='this is CUSA00001, not NHL 19')
    row = {r['key']: r for r in sc._folders()}['game']
    assert row['tag'] == 'not NHL 19' and row['why'] == 'this is CUSA00001, not NHL 19'


def test_data_folder_set_by_hand_is_used_and_kept(sc, tmp_path):
    data = _portable(tmp_path)
    assert 'error' in sc.folder_set('data', str(tmp_path))                  # no config.json there
    assert sc.folder_set('data', str(data)) == {'ok': True}
    assert gamesetup.emu_user_dir(str(sc.world['emu'])) == str(data)        # patch, config, log all go there
    assert sc.ctl.prefs['setup']['custom'] == {'data': str(data)}
    rows = {r['key']: r for r in sc._folders()}
    assert rows['data']['path'] == str(data) and rows['data']['custom']
    again = SC.SetupController(sc.ctl)                                      # the next start keeps it
    assert again.custom == {'data': str(data)} and gamesetup.custom_data() == str(data)
    sc.folder_auto('data')
    assert gamesetup.emu_user_dir(str(sc.world['emu'])) == str(sc.world['user']) and 'data' not in sc.custom


def test_data_folder_shadps4_cannot_reach_is_refused(sc, tmp_path):
    """shadPS4 only uses `user` inside its start folder or %APPDATA%\\shadPS4: another name is refused at once."""
    other = tmp_path / 'V' / 'emudata'
    other.mkdir(parents=True)
    (other / 'config.json').write_text('{}', encoding='utf-8')
    assert 'error' in sc.folder_set('data', str(other)) and not gamesetup.custom_data()


def test_boost_exe_keeps_appdata_with_a_custom_data_folder(sc, tmp_path):
    from overtime_roster.app import boost
    sc.folder_set('data', str(_portable(tmp_path)))
    assert gamesetup.emu_user_dir(boost.exe_path()) != gamesetup.custom_data()


def test_game_set_by_hand_is_not_replaced_by_a_look(sc, tmp_path):
    other = tmp_path / 'Other'
    other.mkdir()
    assert 'error' in sc.folder_set('game', str(other))                     # no NHL 19 there
    broken = tmp_path / 'Mine' / 'NHL 19'
    (broken / 'sce_sys').mkdir(parents=True)
    from test_gamesetup import _sfo
    (broken / 'sce_sys' / 'param.sfo').write_bytes(_sfo(app_ver='01.00'))  # NHL 19, but not 1.60
    assert sc.folder_set('game', str(broken)) == {'ok': True}
    sc.setup_refresh()                                                      # a good NHL 19 is found: not taken
    assert sc.ctl.game_dir == str(broken)
    sc.folder_auto('game')
    assert sc.ctl.game_dir == str(sc.world['game'])


def test_saves_set_by_hand_and_auto(sc, tmp_path, monkeypatch):
    monkeypatch.delenv('OVERTIME_SAVE_DIR', raising=False)
    sc.ctl.save_dir = ''
    sc.ctl.set_save_dir = lambda p: setattr(sc.ctl, 'save_dir', p)
    savedata = tmp_path / 'S' / 'savedata'
    (savedata / 'CUSA11126').mkdir(parents=True)
    assert sc.folder_set('saves', str(savedata)) == {'ok': True}            # the savedata folder: its CUSA11126
    assert sc.ctl.save_dir == str(savedata / 'CUSA11126') and sc.custom['saves']
    found = gamesetup.save_dir(str(sc.world['user']))
    os.makedirs(found)
    sc.setup_refresh()
    assert sc.ctl.save_dir == str(savedata / 'CUSA11126')                   # kept
    sc.folder_auto('saves')
    assert sc.ctl.save_dir == found


def test_shadps4_picked_by_hand_is_marked_and_auto_finds_it_again(sc):
    sc.setup_set_emulator(str(sc.world['emu']))
    assert sc.custom.get('emulator')
    sc.folder_auto('emulator')
    assert not sc.custom.get('emulator') and sc.known_emulator() == str(sc.world['emu'])


def test_custom_data_folder_refused_while_boost_is_on(sc, tmp_path, monkeypatch):
    """The Boost exe reads %APPDATA%: another data folder would be shown as "yours" and not used."""
    from overtime_roster.app import boost
    exe = boost.exe_path()
    with open(exe, 'wb') as f:
        f.write(b'MZ')
    sc.emulator = exe
    out = sc.folder_set('data', str(_portable(tmp_path)))
    assert 'pick your own shadPS4' in out['error'] and 'data' not in sc.custom


def test_saves_pick_of_shadps4s_home_folder_finds_the_games_saves(sc, tmp_path):
    sc.ctl.save_dir = ''
    sc.ctl.set_save_dir = lambda p: setattr(sc.ctl, 'save_dir', p)
    data = _portable(tmp_path)
    sc.folder_set('saves', str(data / 'home'))                              # Paths tab, Home Folder Location
    assert sc.ctl.save_dir == str(data / 'home' / '1000' / 'savedata' / 'CUSA11126')


def test_the_online_minimum_writes_only_the_eboot_patch_and_the_online_start(sc):
    # owner 2026-11-08: Ready patches a bare game by itself, "only the bare minimum for online"
    from overtime_roster.app import patch_ctl
    installed = sc.world['user'] / 'patches' / 'Overtime' / 'overtime.xml'
    sc.setup_refresh()
    patch_ctl.online_minimum(sc)
    assert sc.calls['apply'] == [('menus',)]                    # no roster, text, art
    text = installed.read_text(encoding='utf-8')
    assert SC.xmlpatch.targets(text)['redirector'] == 'ot.puckpeak.com'
    assert gamesetup.status(sc.known_emulator())['intact'] and gamesetup.load_clean() is None   # no clean-game hashing
    # the lobby hash equals a fully patched game's (Overtime roster, Seattle active): no "patch differs" dead end
    sc.seattle = True
    sc.setup_patch()
    assert SC.xmlpatch.netplay_fingerprint(installed.read_text(encoding='utf-8')) == SC.xmlpatch.netplay_fingerprint(text)


def test_patch_writes_wait_while_a_lobby_match_setup_is_in_place(sc, monkeypatch):
    # 0.80.0: the match plays on its own setup; the player's patch, config and -mods are put back after it
    from overtime_roster.app import matchsetup, patch_ctl
    installed = sc.world['user'] / 'patches' / 'Overtime' / 'overtime.xml'
    sc.setup_refresh()
    monkeypatch.setattr(matchsetup, 'active', lambda: True)
    with pytest.raises(gamesetup.SetupError):
        patch_ctl.online_minimum(sc)
    assert sc.calls['apply'] == [] and not installed.exists()
    assert patch_ctl.refresh_network(sc) in (None, 'later')
    assert patch_ctl.look(sc)['match_setup'] is True


def test_a_look_rewrites_a_menus_layer_an_older_overtime_wrote(monkeypatch):
    """Owner 2026-11-25: 1.00.0 opened on a game 0.99.2 patched said Patched while its PLAY menu had no Ones."""
    from overtime_roster.app import matchsetup, patch_ctl
    calls, logs, stale = [], [], {'v': True}
    ctl = types.SimpleNamespace(host=types.SimpleNamespace(log=logs.append))
    monkeypatch.setattr(overlay, 'menus_stale', lambda game_dir: stale['v'])
    monkeypatch.setattr(overlay, 'set_menus', lambda game_dir, launch: calls.append((game_dir, launch)))
    monkeypatch.setattr(overlay, 'emulator_running', lambda: False)
    monkeypatch.setattr(matchsetup, 'active', lambda: False)
    assert patch_ctl.refresh_menus(ctl, 'G') is True and calls == [('G', None)] and 'older Overtime' in logs[-1]
    stale['v'] = False
    assert patch_ctl.refresh_menus(ctl, 'G') is False and len(calls) == 1
    stale['v'] = True
    for running, match in ((True, False), (False, True)):          # NHL 19 running, a lobby match set up: later
        monkeypatch.setattr(overlay, 'emulator_running', lambda r=running: r)
        monkeypatch.setattr(matchsetup, 'active', lambda m=match: m)
        assert patch_ctl.refresh_menus(ctl, 'G') is False and len(calls) == 1
    monkeypatch.setattr(overlay, 'emulator_running', lambda: False)
    monkeypatch.setattr(matchsetup, 'active', lambda: False)

    def changed(game_dir, launch):
        raise overlay.PatchError('boot.big changed since the patch wrote it')
    monkeypatch.setattr(overlay, 'set_menus', changed)
    assert patch_ctl.refresh_menus(ctl, 'G') is False and 'changed since' in logs[-1]   # only the log: the patch stays


def _repatch_ctl(question=None):
    """A controller for offer_repatch: prefs, a shell that records its question, a Setup whose Patch is counted."""
    asked, patched, sent = [], [], []

    class Shell:
        def question(self):
            return question

        def ask(self, title, lines, buttons, answers=None, tone=''):
            asked.append({'title': title, 'lines': lines, 'buttons': buttons, 'answers': answers or {}})

    ctl = types.SimpleNamespace(prefs={}, lock=threading.RLock(), busy=None, shell=Shell(),
                                setup=types.SimpleNamespace(setup_patch=lambda: patched.append(1)),
                                host=types.SimpleNamespace(log=lambda m: None, send=lambda e, p=None: sent.append(e)))
    ctl.remember = lambda **kv: ctl.prefs.update(kv)
    return ctl, asked, patched, sent


def test_an_older_overtimes_patch_is_asked_about_once_and_never_patched_without_the_answer(monkeypatch):
    """Owner 2026-11-26: when players update the app, ask them to re-patch (overlay.outdated: an older level)."""
    from overtime_roster import VERSION
    from overtime_roster.app import matchsetup, patch_ctl
    monkeypatch.setattr(matchsetup, 'active', lambda: False)
    old = {'applied': True, 'layers': {'database': {}, 'menus': {}}, 'outdated': ['database']}
    for st in (None, {'applied': False}, dict(old, outdated=[])):      # no patch, or this version's: nothing to ask
        ctl, asked, patched, _sent = _repatch_ctl()
        assert patch_ctl.offer_repatch(ctl, st) is False and asked == [] and 'repatch_asked' not in ctl.prefs
    ctl, asked, patched, sent = _repatch_ctl()
    assert patch_ctl.offer_repatch(ctl, old, running=True) is False and asked == []      # NHL 19 runs: a later look
    ctl.busy = 'Patching...'
    assert patch_ctl.offer_repatch(ctl, old, wait=False) is False and asked == []
    ctl.busy = None
    monkeypatch.setattr(matchsetup, 'active', lambda: True)
    assert patch_ctl.offer_repatch(ctl, old) is False and asked == []
    monkeypatch.setattr(matchsetup, 'active', lambda: False)
    busy_ctl, busy_asked, _p, _s = _repatch_ctl(question={'id': 1})         # another question is open
    assert patch_ctl.offer_repatch(busy_ctl, old) is False and busy_asked == []
    assert patch_ctl.offer_repatch(ctl, old) is True and patched == []          # asked, nothing patched yet
    q = asked[0]
    assert q['title'] == 'Patch NHL 19 again?' and [b[1] for b in q['buttons']] == ['patch', 'later']
    assert 'older Overtime' in q['lines'][0] and ctl.prefs['repatch_asked'] == VERSION
    assert patch_ctl.offer_repatch(ctl, old) is False and len(asked) == 1     # once per version
    q['answers']['patch']()                                                    # Patch now: Game patch, the one click
    assert sent == ['goto'] and patched == [1]
    ctl.prefs['repatch_asked'] = '0.99.3'                                      # the next update asks again
    assert patch_ctl.offer_repatch(ctl, old) is True and len(asked) == 2


def test_the_question_waits_for_the_roster_opening_at_the_start(monkeypatch):
    """Setup's first look can end while the last roster opens (busy): the question comes once that job is done, on a
    fresh look at the patch (a Patch that ran meanwhile made it this version's: nothing to ask then)."""
    import time
    from overtime_roster.app import matchsetup, patch_ctl
    monkeypatch.setattr(matchsetup, 'active', lambda: False)
    monkeypatch.setattr(patch_ctl, 'REPATCH_POLL', 0.01)
    monkeypatch.setattr(overlay, 'emulator_running', lambda: False)
    served = {'st': {'applied': True, 'layers': {'database': {}}, 'outdated': ['database']}}
    monkeypatch.setattr(overlay, 'status', lambda game_dir: served['st'])
    for st, want in ((served['st'], 1), ({'applied': True, 'layers': {'database': {}}, 'outdated': []}, 0)):
        ctl, asked, patched, _sent = _repatch_ctl()
        ctl.game_dir, ctl.busy = 'G', 'Opening Old roster...'
        old = {'applied': True, 'layers': {'database': {}}, 'outdated': ['database']}
        served['st'] = st
        assert patch_ctl.offer_repatch(ctl, old) is False and asked == []
        assert patch_ctl.offer_repatch(ctl, old) is False          # one waiter
        time.sleep(0.05)
        assert asked == []                                          # still busy
        ctl.busy = None
        end = time.monotonic() + 3
        while time.monotonic() < end and (len(asked) < want or ctl.repatch_waiting):
            time.sleep(0.01)
        assert len(asked) == want and patched == [] and not ctl.repatch_waiting


def test_the_game_patch_card_says_an_older_overtime_made_the_patch():
    from overtime_roster.app import patch_ctl
    f = {'busy': '', 'checked': True, 'running': False, 'match_setup': False, 'error': '', 'patched': True,
         'problems': [], 'online': True, 'outdated': ['database'], 'changed': True}
    assert patch_ctl.state_line(f) == {'text': patch_ctl.OUTDATED, 'tone': 'caution'}
    f['outdated'] = []
    assert 'switches' in patch_ctl.state_line(f)['text']


def test_the_game_patch_card_says_a_match_setup_is_in_place():
    from overtime_roster.app import patch_ctl
    f = {'busy': '', 'checked': True, 'running': False, 'match_setup': True, 'error': '', 'patched': False,
         'problems': []}
    assert patch_ctl.state_line(f) == {'text': patch_ctl.MATCH_LOCKED, 'tone': 'caution'}


def _cpu_result(cpucheck):
    return {'verdict': cpucheck.INTEL, 'cpu': 'Intel Test', 'vendor': 'GenuineIntel', 'identifier': 'Family 6',
            'seconds': 30.0, 'core_types_agree': True,
            'runs': [{'label': 'cpu', 'efficiency_class': None, 'like': 'intel', 'differs': {'amd': 1516, 'intel': 0},
                      'prints': {'vrcpps': 'af5ba6bccbe0ffc2'}}]}


def test_check_my_cpu_runs_the_tool_judges_and_sends_after_a_yes(sc, monkeypatch, tmp_path):
    import base64
    import gzip
    from overtime_roster.app import cpucheck, crashreport
    zip_path = tmp_path / 'cpu-estimates-Intel-Test.zip'
    zip_path.write_bytes(b'PK the result')
    steps = []

    def ensure(cache, progress=None):
        progress(cpucheck.PACK, 50, 100)
        steps.append(sc._cpu_card()['text'])
        return 'tool.exe'

    def run(exe, progress=None):
        progress(0.5)
        steps.append(sc._cpu_card()['text'])
        return str(zip_path), 'CPU: Intel Test\nDone.'
    monkeypatch.setattr(cpucheck, 'ensure', ensure)
    monkeypatch.setattr(cpucheck, 'run', run)
    monkeypatch.setattr(cpucheck, 'judge', lambda path: _cpu_result(cpucheck))
    sc.found, sc.boost_table = {}, {cpucheck.PACK: object()}
    card = sc._cpu_card()
    assert card['can_check'] and not card['can_send'] and card['text'].startswith('Not checked')
    assert sc.cpu_check() == {'ok': True}
    assert steps == ['Downloading the CPU check... 50 %',
                     'Checking... 50 % (about a minute; a CPU with two core types takes two)']
    card = sc._cpu_card()
    assert card['tone'] == 'good' and 'proven' in card['text'] and card['can_send'] and card['can_check']
    assert sc.ctl.said[-1][1] == 'good' and sc.ctl.said[-1][0].startswith('CPU check: Matches the tested Intel')
    sent = {}

    def send(base, body):
        sent.update(base=base, doc=json.loads(gzip.decompress(body)))
        return 'abc123defg'
    monkeypatch.setattr(crashreport, 'send', send)
    assert sc.cpu_send() == {'ok': True}
    doc = sent['doc']
    assert sent['base'] == 'https://' + sc.server['host'] and doc['reason'] == 'cpu'
    assert base64.b64decode(doc['attach']['b64']) == b'PK the result'
    assert doc['meta']['cpu_verdict'] == cpucheck.INTEL and doc['meta']['app_version'] and 'Done.' in doc['log']
    assert doc['meta']['ext'] is None and doc['meta']['match'] is None      # the page says: no account goes
    assert sc._cpu_card()['note'] == 'Result sent (id abc123defg). Thank you.'


def test_check_my_cpu_waits_for_shadps4_and_for_the_pack(sc, monkeypatch):
    from overtime_roster.app import cpucheck
    sc.found, sc.boost_table = {}, {}
    card = sc._cpu_card()
    assert not card['can_check'] and card['text'] == 'The CPU check is not available for download yet.'
    assert sc.cpu_send() == {'error': 'Check the CPU first.'}
    monkeypatch.setattr(overlay, 'emulator_running', lambda: True)
    assert sc.cpu_check()['error'].startswith('Close NHL 19 first')
    assert sc._cpu_card()['error'].startswith('Close NHL 19 first')
    monkeypatch.setattr(overlay, 'emulator_running', lambda: False)

    def offline(cache, progress=None):
        raise cpucheck.CheckError('The Overtime server does not answer.')
    monkeypatch.setattr(cpucheck, 'ensure', offline)
    sc.boost_table = {cpucheck.PACK: object()}
    assert sc.cpu_check() == {'ok': True}
    card = sc._cpu_card()
    assert card['error'] == 'The Overtime server does not answer.' and not card['busy'] and card['can_check']


def test_resolution_choice_takes_720_1080_1440_and_is_kept(sc):
    """The Resolution choice: 720p and 1440p each turn their block on (never both), 1080p neither; anything else is
    1080p; the next start keeps it; the patch file the Setup tab writes renders at it."""
    for value, want in (('720', 720), (1440, 1440), (720, 720), (1080, 1080), ('bad', 1080), (900, 1080), (None, 1080)):
        assert sc.setup_resolution(value)['ok']
        assert sc.resolution == want and SC.xmlpatch.resolution(sc._xml()) == want
    sc.setup_resolution(720)
    assert sc.ctl.prefs['setup']['resolution'] == 720 and SC.SetupController(sc.ctl).resolution == 720


def test_apply_everywhere_switch_writes_the_patch_file_and_is_kept(sc):
    """owner 2026-11-13 (0.91.1): Apply everywhere, right of Frame rate; on by default with no warning from 0.92.0
    (owner 2026-11-13); off keeps the 60 FPS replays block disabled in the patch file the Setup tab writes and in the
    patched game's (no Patch), on puts it back; the next start keeps it."""
    from overtime_roster.app import patch_ctl
    assert sc.replays60 and SC.xmlpatch.replays60(sc._xml())           # on by default
    assert sc.setup_everywhere(False) == {'ok': True}
    assert sc.setup_everywhere(True) == {'ok': True}                   # not patched yet: Patch puts it in
    assert sc.replays60 and SC.xmlpatch.replays60(sc._xml())
    assert sc.ctl.said[-1] == ('Apply everywhere on: replays, cutscenes and menus follow the frame rate. '
                               'Patch the game to use it.', 'good')
    assert sc.ctl.prefs['setup']['replays60'] is True and SC.SetupController(sc.ctl).replays60
    assert sc.setup_everywhere(False) == {'ok': True}
    assert sc.ctl.said[-1] == ("Apply everywhere off: replays, cutscenes and menus keep the game's own pace. "
                               'Patch the game to use it.', 'good')
    assert sc.ctl.prefs['setup']['replays60'] is False and not SC.SetupController(sc.ctl).replays60
    sc.setup_refresh()
    sc.setup_patch()
    emu = str(sc.world['emu'])
    assert gamesetup.status(emu)['intact'] and not SC.xmlpatch.replays60(gamesetup.installed_patch())
    assert sc.setup_everywhere(True) == {'ok': True}
    assert gamesetup.status(emu)['intact'] and SC.xmlpatch.replays60(gamesetup.installed_patch())
    assert sc.ctl.said[-1][0].endswith('NHL 19 uses it from its next start.') and sc.ctl.said[-1][1] == 'good'
    sc.setup_everywhere(False)
    assert gamesetup.status(emu)['intact'] and not SC.xmlpatch.replays60(gamesetup.installed_patch())
    assert patch_ctl.refresh_network(sc) == 'same'
    said = len(sc.ctl.said)
    assert sc.setup_everywhere(False) == {'ok': True} and len(sc.ctl.said) == said     # no change: nothing said


def test_apply_everywhere_on_reaches_a_0911_patch_file_at_the_next_start(sc):
    """A 0.91.1 player (the switch off: the 60 FPS replays block off in the patched game) updates to 0.92.0: the
    switch reads on once, and the next start's refresh (Play, a lobby or matchmaking start:
    patch_ctl._refresh_before_start) switches the block on in the patch file, without Patch."""
    from overtime_roster.app import patch_ctl
    sc.setup_everywhere(False)
    sc.setup_refresh()
    sc.setup_patch()
    emu = str(sc.world['emu'])
    assert not SC.xmlpatch.replays60(gamesetup.installed_patch())
    sc.ctl.prefs['setup'].pop('rebuild', None)      # 0.91.1 never saved the key
    new = SC.SetupController(sc.ctl)
    assert new.replays60
    assert patch_ctl._refresh_before_start(new) == 'written'
    assert gamesetup.status(emu)['intact'] and SC.xmlpatch.replays60(gamesetup.installed_patch())
    assert patch_ctl.refresh_network(new) == 'same'


def test_frame_rate_choice_saves_the_vblank(sc, monkeypatch):
    """owner 2026-11-12 (0.91.0): Frame rate 60 / 120 / Unlocked under Resolution writes shadPS4's vblank."""
    saved = []
    monkeypatch.setattr(sc, '_emu_user', lambda: 'U')
    monkeypatch.setattr(SC.emusettings, 'save', lambda user, changes, res: saved.append((user, changes)) or ['x'])
    assert sc.setup_framerate(120) == {'ok': True}
    assert saved == [('U', {'GPU.vblank_frequency': 120})]

    def bad(user, changes, res):
        raise SC.emusettings.SettingsError('Frame rate: not one of the choices')
    monkeypatch.setattr(SC.emusettings, 'save', bad)
    assert 'error' in sc.setup_framerate(144)
    monkeypatch.setattr(sc, '_emu_user', lambda: '')
    assert 'error' in sc.setup_framerate(60)


def test_every_rate_moves_to_unlocked_once_per_data_folder(sc, monkeypatch):
    """owner 2026-11-13 ("make the app default into ... unlocked frame rate") moved 60 and 120 once; 1.00.0 (owner
    2026-11-26: "make sure the unlimited FPS is selected by default by everyone") moves every folder once more, any
    rate (a hand-set one too, and folders the first move marked). Picked again after that, a rate stays."""
    assert SC.UNLOCK_MOVE not in (SC.FPS_MOVE, SC.FPS120_MOVE, 'fps120:', SC.UNLOCK_MOVE_0)   # a new mark: all move
    rate, saved = {'v': 60}, []
    monkeypatch.setattr(SC.emusettings, 'frame_rate', lambda user: rate['v'])
    monkeypatch.setattr(SC.emusettings, 'save', lambda user, ch, res: saved.append(ch) or rate.update(v=ch[SC.emusettings.FPS_ID]))

    def refused(user, ch, res):
        raise SC.emusettings.SettingsError('Close NHL 19 first')
    monkeypatch.setattr(SC.emusettings, 'save', refused)
    sc._fps_move('U', 'k')
    assert SC.UNLOCK_MOVE + 'k' not in sc.defaults_done                  # the game ran: the next look does it
    monkeypatch.setattr(SC.emusettings, 'save', lambda user, ch, res: saved.append(ch) or rate.update(v=ch[SC.emusettings.FPS_ID]))
    sc._fps_move('U', 'k')
    assert saved == [{'GPU.vblank_frequency': 9999}] and SC.UNLOCK_MOVE + 'k' in sc.defaults_done
    assert SC.UNLOCK_MOVE + 'k' in sc.ctl.prefs['setup']['defaults_done']
    for again in (60, 120):                                             # the player picks 60 or 120 again
        rate['v'] = again
        sc._fps_move('U', 'k')
        assert len(saved) == 1
    rate['v'] = 120                                                     # a folder the first move marked, on 120 since
    sc.defaults_done.append(SC.UNLOCK_MOVE_0 + 'was120')
    sc._fps_move('U', 'was120')
    assert saved[1:] == [{'GPU.vblank_frequency': 9999}] and SC.UNLOCK_MOVE + 'was120' in sc.defaults_done
    rate['v'] = 144                                                     # a hand-set rate moves too
    sc._fps_move('U', 'hand')
    assert saved[2:] == [{'GPU.vblank_frequency': 9999}] and SC.UNLOCK_MOVE + 'hand' in sc.defaults_done
    rate['v'] = 9999                                                    # Unlocked already: nothing written
    sc._fps_move('U', 'unlocked')
    assert len(saved) == 3 and SC.UNLOCK_MOVE + 'unlocked' in sc.defaults_done


def test_write_at_once_goes_off_once_per_data_folder(sc, monkeypatch):
    """owner 2026-11-13: synchronous logging off outside troubleshooting; turned on again later it stays."""
    sync, saved = {'v': True}, []
    monkeypatch.setattr(SC.emusettings, 'log_sync', lambda user: sync['v'])

    def refused(user, ch, res):
        raise SC.emusettings.SettingsError('Close NHL 19 first')
    monkeypatch.setattr(SC.emusettings, 'save', refused)
    sc._logsync_move('U', 'k')
    assert SC.LOGSYNC_MOVE + 'k' not in sc.defaults_done                 # the game ran: the next look does it
    monkeypatch.setattr(SC.emusettings, 'save', lambda user, ch, res: saved.append(ch) or sync.update(v=ch['Log.sync']))
    sc._logsync_move('U', 'k')
    assert saved == [{'Log.sync': False}] and SC.LOGSYNC_MOVE + 'k' in sc.ctl.prefs['setup']['defaults_done']
    sync['v'] = True                                                    # on again for a crash report: stays
    sc._logsync_move('U', 'k')
    sync['v'] = False                                                   # off already: only the mark
    sc._logsync_move('U', 'off')
    assert len(saved) == 1 and SC.LOGSYNC_MOVE + 'off' in sc.defaults_done


def test_first_default_dmem_3500_moves_to_0_once_per_data_folder_below_1440p(sc, monkeypatch):
    """2026-11-13 (docs/notes/perf-ram.md): NHL 19 maps all the direct memory there is, so the 0.90.2 first default
    3500 MB goes back to 0 once at 1080p / 720p; 1440p keeps it, a hand-set other value stays."""
    mem, saved = {'v': 3500}, []
    monkeypatch.setattr(SC.emusettings, 'dmem', lambda user: mem['v'])

    def refused(user, ch, res):
        raise SC.emusettings.SettingsError('Close NHL 19 first')
    monkeypatch.setattr(SC.emusettings, 'save', refused)
    sc.resolution = 1080
    sc._dmem_move('U', 'k')
    assert SC.DMEM_MOVE + 'k' not in sc.defaults_done                    # the game ran: the next look does it
    monkeypatch.setattr(SC.emusettings, 'save', lambda user, ch, res: saved.append((ch, res)) or mem.update(v=0))
    sc._dmem_move('U', 'k')
    assert saved == [({'General.extra_dmem_in_mbytes': 0}, 1080)] and SC.DMEM_MOVE + 'k' in sc.defaults_done
    assert SC.DMEM_MOVE + 'k' in sc.ctl.prefs['setup']['defaults_done']
    mem['v'] = 3500                                                     # set again later (1440p and back, by hand)
    sc._dmem_move('U', 'k')
    assert len(saved) == 1
    sc.resolution = 1440
    sc._dmem_move('U', 'hd')                                            # 1440p: its patch needs it, stays
    assert len(saved) == 1 and SC.DMEM_MOVE + 'hd' in sc.defaults_done
    sc.resolution = 720
    for value, folder in ((0, 'zero'), (5000, 'hand')):
        mem['v'] = value
        sc._dmem_move('U', folder)
        assert len(saved) == 1 and SC.DMEM_MOVE + folder in sc.defaults_done


def test_downloads_folder_set_by_hand_moves_the_cache_and_auto_moves_it_back(sc, tmp_path, monkeypatch):
    monkeypatch.setenv('OVERTIME_ROSTER_HOME', str(tmp_path / 'home'))
    from overtime_roster.app import paths
    old = paths.cache_dir()
    os.makedirs(old, exist_ok=True)
    with open(os.path.join(old, 'photos.zip'), 'wb') as f:
        f.write(b'p' * 10)
    inside = os.path.join(str(sc.world['game']), 'cache')
    assert 'error' in sc.folder_set('cache', inside)                    # never inside NHL 19
    mine = str(tmp_path / 'D' / 'OvertimeCache')
    os.makedirs(tmp_path / 'D')
    assert sc.folder_set('cache', mine) is None                         # a job: moves, then says so
    assert paths.cache_dir() == mine and os.path.isfile(os.path.join(mine, 'photos.zip'))
    assert not os.path.exists(os.path.join(old, 'photos.zip'))
    assert sc.ctl.prefs['setup']['custom']['cache'] == mine
    rows = {r['key']: r for r in sc._folders()}
    assert rows['cache']['path'] == mine and rows['cache']['custom'] and rows['cache']['ok']
    sc.folder_auto('cache')
    assert paths.cache_dir() == paths.default_cache_dir() and 'cache' not in sc.custom
    assert os.path.isfile(os.path.join(paths.default_cache_dir(), 'photos.zip'))


def test_a_new_installs_first_look_downloads_its_three_asset_switches_once(sc, monkeypatch, tmp_path):
    """0.90.2: a new install starts with team art, 3D jerseys and player photos on (controller `first_assets`); the
    first look that finds NHL 19, shadPS4 and the published packs downloads theirs, once, and nothing else."""
    from overtime_roster.app import patch_ctl
    have, got = _packs_world(sc, monkeypatch, tmp_path)
    monkeypatch.setattr(patch_ctl, 'packs_here', lambda cache: sorted(have))
    sc.packs = SC.pack_status(SC.patch_cache())
    sc.ctl.patch_want.update(roster=True, art=True, photos=True, kits=True)   # a new install's (photos need the roster)
    sc.first_assets = True
    sc._first_assets({'game': {'ok': True}})
    assert got == [] and sc.first_assets                                    # no shadPS4 yet: the next look
    sc._first_assets({'game': {'ok': False}})
    assert got == [] and sc.first_assets                                    # no NHL 19 found: the next look
    sc.setup_set_emulator(str(sc.world['emu']))                             # its look finds both: the downloads
    assert got == ['looks.zip', 'clubart.zip', 'photos.zip', 'people.zip', 'kits.zip']   # looks32 was here already
    assert sc.ctl.busy is None and not any(sc.ctl.patch_want.get(k) for k in patch_ctl.EXTRA_KEYS)
    got.clear()
    sc._first_assets({'game': {'ok': True}})
    assert got == [] and not sc.first_assets and sc.ctl.prefs['first_assets'] is False   # all here: the mark goes


def test_a_new_installs_downloads_cut_short_try_again_at_the_next_look(sc, monkeypatch, tmp_path):
    from overtime_roster.app import patch_ctl
    have, got = _packs_world(sc, monkeypatch, tmp_path)
    monkeypatch.setattr(patch_ctl, 'packs_here', lambda cache: sorted(have))
    sc.packs = SC.pack_status(SC.patch_cache())
    sc.setup_set_emulator(str(sc.world['emu']))
    sc.ctl.patch_want.update(roster=True, art=True, photos=False, kits=True)
    sc.first_assets = True
    sc.ctl.busy = 'Patching'                                                # busy: nothing now, the mark stays
    sc._first_assets({'game': {'ok': True}})
    assert got == [] and sc.first_assets
    sc.ctl.busy = None
    sc._first_assets({'game': {'ok': True}})
    assert got == ['looks.zip', 'clubart.zip', 'kits.zip']
    sc._first_assets({'game': {'ok': True}})
    assert not sc.first_assets and sc.ctl.prefs['first_assets'] is False   # all here: the mark goes


def test_a_new_install_switched_an_asset_off_before_the_first_look_gets_only_the_others(sc, monkeypatch, tmp_path):
    from overtime_roster.app import patch_ctl
    have, got = _packs_world(sc, monkeypatch, tmp_path)
    monkeypatch.setattr(patch_ctl, 'packs_here', lambda cache: sorted(have))
    sc.packs = SC.pack_status(SC.patch_cache())
    sc.setup_set_emulator(str(sc.world['emu']))
    sc.ctl.patch_want.update(art=True, photos=False, kits=False)
    sc.first_assets = True
    sc._first_assets({'game': {'ok': True}})
    assert got == ['looks.zip', 'clubart.zip']


def test_play_names_why_the_game_found_cannot_start(sc):
    """1.02: a game the scan found with a problem (here the update missing) greys Play with that problem, not "Find
    NHL 19 first"."""
    sc.found = {'game': {'ok': False, 'problem': 'NHL 19 version 01.00; Overtime needs update 01.60'}}
    state = sc.play_state()
    assert not state['can'] and state['why'] == 'NHL 19 cannot start: NHL 19 version 01.00; Overtime needs update 01.60.'
    sc.found = {'game': {'ok': False, 'problem': None}}
    assert sc.play_state()['why'] == 'Find NHL 19 first: press Find game in Setup.'


def _unpatched_play(sc, monkeypatch, mixed):
    started = []
    monkeypatch.setattr(launch, 'start', lambda *a, **kw: started.append(a) or object())
    monkeypatch.setattr(gamesetup, 'load_manifest', lambda *a, **kw: None)
    sc.emulator = str(sc.world['emu'])
    sc.ctl.shell = FakeShell()
    sc.found = {'game': {'ok': True, 'problem': None, 'mixed': mixed}}
    assert patch_ctl.play(sc) is None and started == []         # the Question first, nothing started yet
    return sc.ctl.shell.asked[-1]


def test_unpatched_play_offers_play_as_it_is(sc, monkeypatch):
    title, lines, buttons, answers = _unpatched_play(sc, monkeypatch, '')
    assert title == 'NHL 19 is not patched' and buttons == ['patch', 'play', 'cancel'] and 'play' in answers


def test_unpatched_mixed_pair_offers_patch_first_or_cancel_only(sc, monkeypatch):
    """1.03 R1: unpatched, a game and update of two regions went black at boot (PC5's four 1.02 starts, all "Play as
    it is"); patched, the same pair plays. So that pair gets Patch first or Cancel."""
    why = 'the game is the European NHL 19 (CUSA11116) and its update the North American one (CUSA11126)'
    title, lines, buttons, answers = _unpatched_play(sc, monkeypatch, why)
    assert title == 'NHL 19 is not patched' and buttons == ['patch', 'cancel'] and 'play' not in answers
    assert any('European NHL 19 (CUSA11116)' in line for line in lines)
    assert any('goes black' in line for line in lines)


def test_play_comes_back_when_the_game_closes_after_the_log_window(sc, monkeypatch):
    """A game longer than PLAY_WATCH_SECONDS: the watch keeps going until the process exits, then the Play button and
    the patch tab's "shadPS4 runs" come back (owner 2026-11-12: greyed until the app restarted)."""
    clock = {'t': 0.0}
    monkeypatch.setattr(SC.time, 'monotonic', lambda: clock['t'])
    monkeypatch.setattr(SC.time, 'sleep', lambda s: clock.__setitem__('t', clock['t'] + s))
    checks = []
    monkeypatch.setattr(launch, 'check', lambda emu: checks.append(clock['t']) or {'patched': True})
    proc = types.SimpleNamespace(pid=7, poll=lambda: 0 if clock['t'] >= SC.PLAY_WATCH_SECONDS + 600 else None)
    sc.setup_refresh()
    sc.play = {'state': 'starting', 'pid': 7, 'log': None}
    sc.ctl.patch_running = True
    assert sc.play_state()['text'] == 'NHL 19 is running'
    sc._watch_play(str(sc.world['emu']), proc)
    assert sc.play['state'] == 'ended' and sc.play['log'] == {'patched': True} and not sc.ctl.patch_running
    assert sc.play_state()['text'] == 'Play NHL 19'
    assert max(checks) < SC.PLAY_WATCH_SECONDS + 5   # the log is read in the first window only


def test_the_end_of_a_game_started_from_play_goes_to_the_multiplayer_part(sc, monkeypatch):
    """1.01 (plan C1): the Play watch hands the game's end to multiplayer_ctl.after_game with the exit code (the kept
    log, the crash report). Before, it looked up `ctl.multiplayer`, which the Controller never had."""
    monkeypatch.setattr(SC.time, 'sleep', lambda s: None)
    monkeypatch.setattr(launch, 'check', lambda emu: {})
    seen = []
    sc.ctl.parts = {'multiplayer': types.SimpleNamespace(after_game=lambda emu, source, exit_code=None:
                                                         seen.append((emu, source, exit_code)))}
    proc = types.SimpleNamespace(pid=7, poll=lambda: 1, returncode=1)
    sc._watch_play('emu.exe', proc)
    assert seen == [('emu.exe', 'play', 1)]
    assert not hasattr(sc.ctl, 'multiplayer')


def test_a_launcher_that_ends_while_the_game_runs_gives_no_exit_code(sc, monkeypatch):
    """1.02 review: since C6 an exit code decides a crash, so a launcher's own code (an AppImage that hands over and
    ends) must not be taken for the game's. The watch then waits for NHL 19 itself and the log decides."""
    monkeypatch.setattr(SC.time, 'sleep', lambda s: None)
    monkeypatch.setattr(launch, 'check', lambda emu: {})
    runs = iter([True, True, True, False])
    monkeypatch.setattr(overlay, 'emulator_running', lambda: next(runs))
    seen = []
    sc.ctl.parts = {'multiplayer': types.SimpleNamespace(after_game=lambda emu, source, exit_code=None:
                                                         seen.append((emu, source, exit_code)))}
    proc = types.SimpleNamespace(pid=7, poll=lambda: 1, returncode=1)
    sc._watch_play('emu.exe', proc)
    assert seen == [('emu.exe', 'play', None)] and sc.play['state'] == 'ended'


def test_patch_makes_the_roster_on_its_own_thread():
    """patch_ctl.in_background: fn runs on another thread (with its own cached archive tables); result() hands back its
    value, or raises what it raised."""
    import threading
    from overtime_core import eb
    from overtime_roster.app import patch_ctl
    seen = {}

    def fn():
        seen['thread'] = threading.current_thread().name
        seen['cached'] = getattr(eb._tocs, 'cache', None) is not None
        return 42
    assert patch_ctl.in_background(fn).result(timeout=10) == 42
    assert seen == {'thread': 'patch-roster', 'cached': True}

    def bad():
        raise ValueError('no roster')
    with pytest.raises(ValueError, match='no roster'):
        patch_ctl.in_background(bad).result(timeout=10)


def test_patch_serves_the_roster_made_beside_the_other_steps(sc, monkeypatch):
    """The default roster is made on its own thread while the texts and the clean record run; the database layer gets
    what it made."""
    import threading
    from overtime_roster.app import patch_ctl
    made = []

    def roster(self):
        made.append(threading.current_thread().name)
        return b'DB'
    monkeypatch.setattr(SC.SetupController, '_default_roster', roster)
    got = []
    monkeypatch.setattr(SC.SetupController, '_seattle_ready', lambda self, database: got.append(database) or False)
    monkeypatch.setattr(patch, 'seattle_ice', lambda raw, schema, own, log=None: raw)     # b'DB' is no database
    sc.ctl.game = types.SimpleNamespace(ok=True, schema=lambda: None)
    sc.ctl.patch_want = {**sc.ctl.patch_want, 'roster': True}
    sc.setup_refresh()
    sc.setup_patch()
    assert made == ['patch-roster'] and got == [b'DB']
    assert 'database' in sc.calls['apply'][-1] and sc.ctl.said[-1][1] == 'good'
    assert patch_ctl  # imported for the fixture's patches


def test_patch_that_fails_ends_only_after_its_roster_thread(sc, monkeypatch):
    """A step after the roster's start fails: the job still waits for the roster thread, so no other job builds or
    reads the cached default beside it."""
    import threading
    import time
    from overtime_roster.app import patch_ctl
    done = threading.Event()

    def roster(self):
        time.sleep(0.5)
        done.set()
        return b'DB'
    monkeypatch.setattr(SC.SetupController, '_default_roster', roster)

    def no_text(game_dir, log=None):
        raise patch_ctl.Refused('no text file')
    monkeypatch.setattr(patch_ctl, 'game_text', no_text)
    sc.ctl.patch_want = {**sc.ctl.patch_want, 'roster': True}
    sc.setup_refresh()
    sc.setup_patch()
    assert done.is_set()                                    # the roster had finished when the job ended
    assert 'no text file' in sc.ctl.said[-1][0] and not sc.calls['apply']
    assert not any(t.name == 'patch-roster' for t in threading.enumerate())


def test_patch_file_writes_wait_for_a_job_that_writes_them(sc):
    """A page call (the server field, the Resolution, Ready's bare patch) while Patch or Unpatch runs: the patch file
    and the overlay are not written beside it. The server change goes in at the next start ('later'); Ready's bare
    patch says to wait. Once the job is done they write, and the flag is let go."""
    from overtime_roster.app import patch_ctl
    installed = sc.world['user'] / 'patches' / 'Overtime' / 'overtime.xml'
    sc.setup_refresh()
    sc.setup_patch()
    before = installed.read_bytes()
    sc.ctl.busy = patch_ctl.PATCHING
    sc.setup_set_server('192.168.1.15')
    assert installed.read_bytes() == before and 'next start' in sc.ctl.said[-1][0]
    applied = list(sc.calls['apply'])
    with pytest.raises(gamesetup.SetupError, match='still running'):
        patch_ctl.online_minimum(sc)
    assert sc.calls['apply'] == applied and installed.read_bytes() == before
    assert sc.ctl.busy == patch_ctl.PATCHING
    sc.ctl.busy = None
    assert patch_ctl.refresh_network(sc) == 'written' and sc.ctl.busy is None
    assert SC.xmlpatch.targets(installed.read_text(encoding='utf-8'))['redirector'] == '192.168.1.15'


def test_game_writes_nests_in_the_thread_that_holds_it(sc):
    """Ready holds the flag and refreshes the patch file inside it: the same thread comes in again; another job's
    flag is refused."""
    from overtime_roster.app import patch_ctl
    with patch_ctl.game_writes(sc.ctl, 'Getting ready...'):
        with patch_ctl.game_writes(sc.ctl):
            assert sc.ctl.busy == 'Getting ready...'
        assert sc.ctl.busy == 'Getting ready...'
    assert sc.ctl.busy is None
    sc.ctl.busy = 'Saving...'
    with pytest.raises(gamesetup.SetupError, match='saving is still running'):
        with patch_ctl.game_writes(sc.ctl):
            pass
    assert sc.ctl.busy == 'Saving...'


def test_patch_waits_while_play_starts_the_game(sc):
    """Play writes the patch file and starts shadPS4 under its own flag (_launching): Patch does not start beside it."""
    sc.setup_refresh()
    sc._launching = True
    sc.setup_patch()
    assert sc.calls['apply'] == [] and 'still running' in sc.ctl.said[-1][0]
    sc._launching = False
    sc.setup_patch()
    assert sc.calls['apply']


def test_packs_coming_down_together_each_show_their_own_share(sc, monkeypatch, tmp_path):
    """packdownload.download runs the packs at the same time: each row shows its own share (no "Waiting for its
    turn"), the message the share of all of them."""
    from overtime_roster.app import packdownload
    _packs_world(sc, monkeypatch, tmp_path)
    sc.setup_set_emulator(str(sc.world['emu']))
    seen = {}

    def together(names, cache_dir, progress=None, game_dir=None, **kw):
        progress('photos.zip', 1, 4)
        progress('looks.zip', 3, 4)
        progress('photos.zip', 2, 4)
        seen['rows'] = {r['name']: r for r in _downloads(sc)['rows']}
        seen['said'] = list(sc.ctl.said[-1])
        return [(n, True, 'Downloaded.') for n in names]
    monkeypatch.setattr(packdownload, 'download', together)
    sc._download(['looks.zip', 'photos.zip'])
    rows = seen['rows']
    assert rows['looks.zip']['progress'] == 0.75 and rows['photos.zip']['progress'] == 0.5
    assert all(rows[n]['state'] == 'downloading' and 'turn' not in rows[n]['text'] for n in ('looks.zip', 'photos.zip'))
    assert seen['said'][0] == 'Downloading 2 packs... 62 %'


def test_compute_off_switch_writes_the_patch_file_and_is_kept(sc):
    """Kravickas 2026-11-22: Compute off beside Resolution, off by default; on enables his Compute features off block
    in the patch file the Setup tab writes and in the patched game's (no Patch), off puts the game's own back; the
    next start keeps it."""
    from overtime_roster.app import patch_ctl
    assert not sc.compute_off and not SC.xmlpatch.compute_off(sc._xml())       # off by default
    assert sc.setup_compute(True) == {'ok': True}                              # not patched yet: Patch puts it in
    assert sc.compute_off and SC.xmlpatch.compute_off(sc._xml())
    assert sc.ctl.said[-1] == ("Compute off: cloth physics and compute blend shapes are off, offline only (app lobby "
                               "matches play with the game's own). Patch the game to use it.", 'good')
    assert sc.ctl.prefs['setup']['compute_off'] is True and SC.SetupController(sc.ctl).compute_off
    assert sc.setup_resolution(4320) == {'ok': True}
    assert sc.ctl.said[-1][0].startswith('Resolution set to 4320p (8K, the newest: it may not run on every PC).')
    sc.setup_refresh()
    sc.setup_patch()
    emu = str(sc.world['emu'])
    patched = gamesetup.installed_patch()
    assert gamesetup.status(emu)['intact'] and SC.xmlpatch.compute_off(patched) and SC.xmlpatch.resolution(patched) == 4320
    assert sc.setup_compute(False) == {'ok': True}
    assert gamesetup.status(emu)['intact'] and not SC.xmlpatch.compute_off(gamesetup.installed_patch())
    assert sc.ctl.said[-1][0].endswith('NHL 19 uses it from its next start.')
    assert patch_ctl.refresh_network(sc) == 'same'
    assert sc.ctl.prefs['setup']['compute_off'] is False and not SC.SetupController(sc.ctl).compute_off
    said = len(sc.ctl.said)
    assert sc.setup_compute(False) == {'ok': True} and len(sc.ctl.said) == said       # no change: nothing said
    assert sc._boost_card(emu)['compute_off'] is False and sc._boost_card(emu)['resolution'] == 4320


def test_patch_serves_the_leagues_my_edits_keeps(sc, monkeypatch):
    from overtime_roster.app import patch_ctl
    khl, got = {'name': 'KHL', 'slot': 'del', 'clubs': []}, []
    monkeypatch.setattr(patch_ctl, 'kept_leagues', lambda ctl: [khl])
    monkeypatch.setattr(overlay, 'apply', lambda game_dir, layers, leagues=None, **kw: got.append(leagues) or {'layers': layers})
    sc.setup_refresh()
    sc.setup_patch()
    assert got == [[khl]]


def test_a_run_as_another_user_is_named_on_the_shadnet_tile_and_after_play(sc, monkeypatch):
    """1.01 plan F3: the pad in slot 2 (NHL 19 played as user 1001): the ShadNet tile says so until users.json changes,
    and Play's watch says it once on the Help bar."""
    from test_gamesetup import PAD_LOG
    user = sc.world['user']
    (user / 'log').mkdir(exist_ok=True)
    (user / 'log' / 'shad_log.txt').write_bytes(PAD_LOG)
    os.utime(user / 'users.json', (1_700_000_000, 1_700_000_000))
    sc.setup_refresh()
    tile = next(c for c in sc._checks(sc.found, False) if c['key'] == 'shadnet')
    assert tile['tone'] == 'caution' and tile['value'] == 'Wrong user' and 'user 1001, not as your user 1000' in tile['text']
    os.utime(user / 'users.json', None)                     # the player changed users.json since: no old warning
    sc.found['users_time'] = os.path.getmtime(user / 'users.json') + 1
    tile = next(c for c in sc._checks(sc.found, False) if c['key'] == 'shadnet')
    assert tile['value'] != 'Wrong user'
    monkeypatch.setattr(SC.time, 'sleep', lambda s: None)
    monkeypatch.setattr(launch, 'check', lambda emu: {})
    polls = iter([None, None, None, 0])
    proc = types.SimpleNamespace(pid=7, poll=lambda: next(polls), returncode=0)
    sc.ctl.said.clear()
    sc._watch_play(str(sc.world['emu']), proc)
    told = [t for t, tone in sc.ctl.said if 'played as user 1001' in t]
    assert len(told) == 1 and ('Play: ' + told[0]) in sc.ctl.host.logs


def test_off_windows_there_is_no_firewall_row_and_the_help_names_that_system(monkeypatch):
    """1.01 L7: the Firewall row's Allow... asked Windows' firewall; on Linux it said "Find NHL 19 first." with the game
    found. No row there now, and the help text names the system's own program and folders (the slice's os)."""
    monkeypatch.setattr(SC.sys, 'platform', 'linux')
    assert SC.SetupController._firewall('/games/shadps4', None) is None
    assert SC.os_name() == 'linux'
    monkeypatch.setattr(SC.sys, 'platform', 'darwin')
    assert SC.os_name() == 'mac' and SC.SetupController._firewall('/games/shadps4', None) is None
    monkeypatch.setattr(SC.sys, 'platform', 'win32')
    assert SC.os_name() == 'windows' and SC.SetupController._firewall('C:/emu/shadPS4.exe', None)['can_fix']
    import pathlib
    page = (pathlib.Path(SC.__file__).parents[1] / 'web' / 'js' / 'tabs' / 'setup.js').read_text(encoding='utf-8')
    assert '${fw && html`<span class="field-label">Firewall</span>' in page
    assert 'where.os = s.os' in page and 'where.data = s.data_label' in page
    assert page.count('shadPS4QtLauncher.exe or shadPS4.exe') == 1      # in emuNames() alone
    assert 'sections=${boostInfo(' in page and 'sections=${BOOST_INFO}' not in page


def test_a_server_name_that_does_not_resolve_is_named_in_the_network_check(monkeypatch):
    """1.01 O3: the Network check said "does not answer. Check your internet" for a failed DNS lookup too."""
    import http.client
    import socket

    def no_name(self, *a, **kw):
        raise socket.gaierror(11001, 'getaddrinfo failed')
    monkeypatch.setattr(http.client.HTTPSConnection, 'request', no_name)
    assert gamesetup.server_answers('ot.example') == (False, gamesetup.NAME_FAILED)
    me = types.SimpleNamespace(server=dict(SC.SERVER))
    tile = SC.SetupController._network_tile(me, {'server': (False, gamesetup.NAME_FAILED), 'host': 'ot.example'},
                                            lambda key, title, tone, text: (title, tone, text))
    assert tile[:2] == ('Name not found', 'bad') and 'could not look up ot.example (DNS)' in tile[2]
    other = SC.SetupController._network_tile(me, {'server': (False, 'timed out'), 'host': SC.SERVER['host']},
                                             lambda key, title, tone, text: (title, tone, text))
    assert other[:2] == ('No answer', 'bad')


def test_find_game_on_an_extracted_update_folder_pairs_it_with_the_game(sc, tmp_path, monkeypatch):
    """A player 2026-12-12: the NHL 19 PC port takes the update 1.60 as a folder; Overtime asked for its PKG. Find game
    on eboot.bin in that folder moves it beside the game in use (`<game>-patch`) and says so once."""
    from test_gamesetup import _game, _update
    base = _game(tmp_path / 'g', 'CUSA11126', app_ver='01.00')
    sc.folder_set('game', str(base))
    upd = _update(tmp_path / 'dl', 'game-UPDATE')
    monkeypatch.setattr(SC.gamesetup, 'find_emulators', lambda roots=None, depth=2, near=(): [str(sc.world['emu'])])
    assert sc.setup_set_emulator(str(upd / 'eboot.bin')) == {'ok': True}
    assert sc.ctl.game_dir == str(base) and (tmp_path / 'g' / 'CUSA11126-patch').is_dir() and not upd.exists()
    assert sc.ctl.said[-1][0].startswith(f'Update 1.60 from {upd} is now in {base}-patch')
    sc.setup_refresh()
    assert not sc.ctl.said[-1][0].startswith('Update 1.60 from')        # said once


def test_find_game_on_an_update_with_no_game_for_it_keeps_the_game_in_use(sc, tmp_path, monkeypatch):
    """Nothing to pair it with: the game in use stays (the update folder is not taken as the game) and the Help bar
    says why; with no game yet the update folder is kept, and the game picked next pairs with it."""
    from test_gamesetup import _game, _update
    monkeypatch.setattr(SC.gamesetup, 'find_emulators', lambda roots=None, depth=2, near=(): [str(sc.world['emu'])])
    ready = _game(tmp_path / 'g', 'NHL 19 ready')
    sc.folder_set('game', str(ready))
    upd = _update(tmp_path / 'dl', 'game-UPDATE')
    assert sc.setup_set_emulator(str(upd / 'eboot.bin')) == {'ok': True}
    assert sc.ctl.game_dir == str(ready) and upd.is_dir()
    assert sc.ctl.said[-1][0].startswith(f'{upd} holds the update 1.60 alone, and no NHL 19 game below 1.60 is '
                                         f'beside it. NHL 19 stays on {ready}.')
    sc.ctl.game_dir = ''
    assert sc.setup_set_emulator(str(upd / 'eboot.bin')) == {'ok': True}
    assert sc.ctl.game_dir == str(upd) and 'Press Find game again' in sc.ctl.said[-1][0]
    base = _game(tmp_path / 'g2', 'CUSA11126', app_ver='01.00')
    assert sc.setup_set_emulator(str(base / 'eboot.bin')) == {'ok': True}
    assert sc.ctl.game_dir == str(base) and (tmp_path / 'g2' / 'CUSA11126-patch').is_dir() and not upd.exists()


def test_folders_game_pick_takes_the_ports_merged_folder(sc, tmp_path):
    from test_gamesetup import _game
    base = _game(tmp_path, 'CUSA11116', title_id='CUSA11116', app_ver='01.00')
    merged = _game(tmp_path, 'CUSA11116-merged', title_id='CUSA11116')
    assert sc.folder_set('game', str(base)) == {'ok': True}
    assert sc.ctl.game_dir == str(merged) and 'beside the folder you picked' in sc.ctl.said[-1][0]


def test_the_version_tile_names_the_update_folder_too(sc, tmp_path):
    from test_gamesetup import _game
    base = _game(tmp_path, 'NHL 19', app_ver='01.00')
    sc.folder_set('game', str(base))
    assert 'eboot.bin in the extracted update 1.60 folder' in sc.ctl.said[-1][0]


def test_start_sets_a_starter_profile_aside_and_says_so(sc, monkeypatch):
    """1.05.0 G4: NHL 19 crashes at every start on the starter profile; Play moves it to the backups first."""
    from overtime_roster.app import careercheck, patch_ctl, paths, starter
    save = sc.world['user'] / 'savedata'
    save.mkdir(parents=True, exist_ok=True)
    starter.write(str(save))
    monkeypatch.setattr(careercheck, 'saves_for', lambda emu: str(save))
    backups = sc.world['user'] / 'bk'
    monkeypatch.setattr(paths, 'app_dir', lambda *parts: str(backups.joinpath(*parts)))
    monkeypatch.setattr(launch, 'start', lambda emu_exe, game_dir: types.SimpleNamespace(pid=7, poll=lambda: 0))
    monkeypatch.setattr(sc, '_watch_play', lambda emu_exe, proc: None)
    sc.setup_refresh()
    assert patch_ctl.start(sc) == {'ok': True}
    assert starter.missing(str(save)) and len(os.listdir(backups / 'backups' / 'starter')) == 1
    assert any('starter one Overtime made' in text and tone == 'caution' for text, tone in sc.ctl.said)
    assert patch_ctl.start(sc) == {'ok': True}      # the next start: nothing more to move
    assert len(os.listdir(backups / 'backups' / 'starter')) == 1
