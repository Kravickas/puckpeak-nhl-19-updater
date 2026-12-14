"""Match-only setup (overtime_roster/app/matchsetup.py): recipe, apply, restore after a crash at every step."""
import hashlib
import json
import os

import pytest

from overtime_core import overlay, xmlpatch
from overtime_roster.app import gamesetup, matchsetup as MS


def _tree(folder):
    """{relative path: sha256} of every file under folder (None when it does not exist)."""
    if not os.path.isdir(folder):
        return None
    out = {}
    for root, _dirs, files in os.walk(folder):
        for n in files:
            p = os.path.join(root, n)
            with open(p, 'rb') as f:
                out[os.path.relpath(p, folder)] = hashlib.sha256(f.read()).hexdigest()
    return out


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv('OVERTIME_ROSTER_HOME', str(tmp_path / 'apphome'))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'appdata'))
    game = tmp_path / 'games' / 'NHL 19'
    (game / 'databigs').mkdir(parents=True)
    (game / 'eboot.bin').write_bytes(b'eboot')
    mods = tmp_path / 'games' / 'NHL 19-mods'
    (mods / 'databigs').mkdir(parents=True)
    (mods / 'databigs' / 'boot.big').write_bytes(b'players boot')
    (mods / 'databigs' / 'patch_inxp_57.big').write_bytes(b'players art')
    (mods / overlay.STATE_NAME).write_text('{"layers": {}}', encoding='utf-8')
    user = tmp_path / 'appdata' / 'shadPS4'
    (user / 'custom_configs').mkdir(parents=True)
    cfg_path = gamesetup.custom_config_path(str(user))
    with open(cfg_path, 'w', encoding='utf-8', newline='') as f:   # odd spacing: must come back byte for byte
        f.write('{"General": {"connected_to_network": false},  "GPU": {"vblank_frequency": 9999}}\r\n')
    host_text = xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/')
    monkeypatch.setattr(overlay, 'status', lambda gd, **kw: {'layers': {}})
    added = []

    def add_layers(gd, layers):
        added.append(list(layers))
        # an overlay write: temp file + os.replace, as overlay.py does
        target = os.path.join(str(mods), 'databigs', 'boot.big')
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target + '.tmp', 'wb') as f:
            f.write(b'menus boot with hook')
        os.replace(target + '.tmp', target)

    return {'game': str(game), 'mods': str(mods), 'user': str(user), 'cfg': cfg_path, 'host': host_text,
            'add': add_layers, 'added': added, 'off': lambda: False}


def _snapshot(w):
    with open(w['cfg'], 'rb') as f:
        cfg = f.read()
    return _tree(w['mods']), cfg


def test_match_patch_carries_the_host_netplay_bytes_and_my_local_blocks():
    host = xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/')
    mine = xmlpatch.with_resolution(xmlpatch.build('ot.example.org', 'https://10.0.0.2/'), 1440)
    r = MS.recipe(host)
    text = MS.match_xml(r, mine)
    assert xmlpatch.netplay_fingerprint(text) == xmlpatch.netplay_fingerprint(host)
    assert xmlpatch.res1440(text)                                   # my picture size
    assert xmlpatch.targets(text)['redirector'] == 'ot.example.org'   # my server name
    assert not xmlpatch.res1440(MS.match_xml(r, host))              # the host's 1080p stays the host's
    low = MS.match_xml(MS.recipe(xmlpatch.with_resolution(host, 720)), xmlpatch.with_resolution(host, 720))
    assert xmlpatch.resolution(low) == 720                          # 720p is a picture size too: local, carried
    assert xmlpatch.netplay_fingerprint(low) == xmlpatch.netplay_fingerprint(host)
    assert xmlpatch.resolution(MS.match_xml(MS.recipe(xmlpatch.with_resolution(host, 720)), host)) == 1080


def test_match_patch_keeps_my_apply_everywhere_switch(monkeypatch):
    """0.91.1: 60 FPS replays is each player's own (Setup's Apply everywhere): the recipe leaves it out and my match patch
    has it as my own file has it, whatever the host's; a 0.91.0 host's recipe still carries it and does not turn mine
    on (nor twice)."""
    host = xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/')
    off = xmlpatch.with_replays60(host, False)
    fp = xmlpatch.netplay_fingerprint(host)

    def count(text):
        return sum(b['name'] == xmlpatch.REPLAYS60_TITLE for b in xmlpatch.parse(text))

    for r in (MS.recipe(host), MS.recipe(off)):
        assert all(b['name'] != xmlpatch.REPLAYS60_TITLE for b in MS.blocks_of(r))
        assert not xmlpatch.replays60(MS.match_xml(r, off)) and count(MS.match_xml(r, off)) == 0
        assert xmlpatch.replays60(MS.match_xml(r, host)) and count(MS.match_xml(r, host)) == 1
        assert xmlpatch.netplay_fingerprint(MS.match_xml(r, off)) == fp == xmlpatch.netplay_fingerprint(MS.match_xml(r, host))
    with monkeypatch.context() as m:                    # a 0.91.0 host: the block was not local-only then
        m.setattr(xmlpatch, 'LOCAL_ONLY_TITLES', tuple(t for t in xmlpatch.LOCAL_ONLY_TITLES
                                                       if t != xmlpatch.REPLAYS60_TITLE))
        old = MS.recipe(host)
    assert any(b['name'] == xmlpatch.REPLAYS60_TITLE for b in MS.blocks_of(old))
    assert not xmlpatch.replays60(MS.match_xml(old, off)) and count(MS.match_xml(old, host)) == 1


def test_recipe_check_refuses_what_does_not_read():
    good = MS.recipe(xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/'))
    MS.check(good)
    assert all(isinstance(t, str) for t in good['xml_blocks'])     # the server keeps patch texts (lobby.md)
    assert json.loads(json.dumps(good)) == good
    zz = MS.render([{'name': 'a', 'lines': [['0x1', 'zz']]}])
    for bad in ({'v': 99}, dict(good, xml_blocks='x'), dict(good, xml_blocks=['<not xml']),
                dict(good, xml_blocks=[{'name': 'a', 'lines': [['0x1', '00']]}]), dict(good, xml_blocks=[zz]),
                dict(good, xml_blocks=['x' * (MS.MAX_TEXT + 1)]),
                dict(good, layers=[{'id': 'roster'}]), dict(good, timing={'vblank_frequency': 9999}),
                dict(good, timing={'speed': 2})):
        with pytest.raises(MS.MatchSetupError):
            MS.check(bad)


def test_apply_then_restore_gives_the_players_files_back_byte_for_byte(world):
    w = world
    before = _snapshot(w)
    got = MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'])
    assert MS.active()
    assert w['added'] == [['menus']]
    with open(os.path.join(w['mods'], 'databigs', 'boot.big'), 'rb') as f:
        assert f.read() == b'menus boot with hook'                  # the game sees the match view
    with open(os.path.join(w['mods'] + MS.OWN_SUFFIX, 'databigs', 'boot.big'), 'rb') as f:
        assert f.read() == b'players boot'                          # the hardlink was replaced, not written through
    cfg = json.load(open(w['cfg'], encoding='utf-8'))
    # 0.90.2: the player's own vblank stays (9999 here; mixed 9999/60 peers play fine), no longer forced to 60
    assert cfg['GPU']['vblank_frequency'] == 9999 and cfg['Network']['shad_net_enabled'] is True
    assert 'vblank_frequency' not in MS.MATCH_TIMING and 'neo_mode' not in cfg['General']   # 0.99.2: Pro mode too
    assert {k: cfg['GPU'][k] for k in gamesetup.GPU_SETTINGS} == gamesetup.GPU_SETTINGS     # every match (2026-11-10)
    assert os.path.isfile(got['patch'])
    assert MS.restore(running=w['off']) == 'done'
    assert not MS.active()
    assert _snapshot(w) == before
    assert not os.path.exists(w['mods'] + MS.VIEW_SUFFIX) and not os.path.exists(w['mods'] + MS.OWN_SUFFIX)


@pytest.mark.parametrize('vendor,windows,own,want', [
    ('intel', True, None, True), ('?', True, None, True), ('intel', True, False, True),
    ('amd', True, None, None), ('amd', True, True, True), ('amd', True, False, False),   # AMD keeps its own value
    ('intel', False, None, None)])                                                       # the gate is Windows only
def test_an_intel_pc_plays_the_match_with_shadps4s_amd_math(world, monkeypatch, vendor, windows, own, want):
    w = world
    if own is not None:
        with open(w['cfg'], 'w', encoding='utf-8', newline='') as f:
            json.dump({'General': {'connected_to_network': False, MS.AMD_MATH_KEY: own}}, f)
    before = _snapshot(w)
    monkeypatch.setattr(gamesetup, 'cpu_vendor', lambda: vendor)
    monkeypatch.setattr(gamesetup, "WINDOWS", windows)
    MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'])
    general = json.load(open(w['cfg'], encoding='utf-8'))['General']
    assert general.get(MS.AMD_MATH_KEY) == want
    assert MS.restore(running=w['off']) == 'done'
    assert _snapshot(w) == before                                    # the player's own value comes back byte for byte


@pytest.mark.parametrize('own', [None, {'filter': '*:Error', 'size_limit': 1234, 'separate': True, 'type': 'wincolor'},
                                 'not a section'])
def test_the_match_writes_a_log_a_desync_report_can_read(world, own):
    w = world
    if own is not None:
        with open(w['cfg'], 'w', encoding='utf-8', newline='') as f:
            json.dump({'General': {'connected_to_network': False}, 'Log': own}, f)
    before = _snapshot(w)
    MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'])
    log = json.load(open(w['cfg'], encoding='utf-8'))['Log']
    assert 'Core.Linker:Debug' in log['filter'] and log['filter'].startswith('*:Info')   # the AMD math patch counts
    assert 'Lib.Net:Debug' not in log['filter']     # 0.99.2: ~200 sceNetEpoll lines a second, read by nothing
    assert log['enable'] is True and log['separate'] is False and log['append'] is False
    if isinstance(own, dict):
        assert log['size_limit'] == 1234 and log['type'] == 'wincolor'                   # the rest stays the player's
    assert MS.restore(running=w['off']) == 'done'
    assert _snapshot(w) == before                         # the player's own Log (or none) comes back byte for byte


@pytest.mark.parametrize('own', [True, False])
@pytest.mark.parametrize('host_timing', [{}, {'neo_mode': False}, {'neo_mode': True, 'vblank_frequency': 60}])
def test_ps4_pro_mode_stays_each_players_own_in_a_match(world, own, host_timing):
    # 0.99.2 (owner 2026-11-23): "leave ps4 pro neo setting up to players not up to game lobbie"; a 0.99.2 host sends no
    # timing, an older host's recipe still names neo_mode (and 0.90 ones the vblank): it is read and left out
    w = world
    with open(w['cfg'], 'w', encoding='utf-8', newline='') as f:
        json.dump({'General': {'connected_to_network': False, 'neo_mode': own}, 'GPU': {'vblank_frequency': 9999}}, f)
    before = _snapshot(w)
    assert MS.recipe(w['host'])['timing'] == {}
    r = dict(MS.recipe(w['host']), timing=host_timing)
    MS.apply(w['game'], w['user'], MS.check(r), w['host'], add_layers=w['add'], running=w['off'])
    cfg = json.load(open(w['cfg'], encoding='utf-8'))
    assert cfg['General']['neo_mode'] is own and cfg['GPU']['vblank_frequency'] == 9999
    assert MS.restore(running=w['off']) == 'done'
    assert _snapshot(w) == before


def test_each_match_games_log_is_kept_and_a_crashs_log_survives_the_next_start(world, monkeypatch):
    w = world
    logs = os.path.join(os.environ['OVERTIME_ROSTER_HOME'], 'match', 'logs')
    src = os.path.join(w['user'], gamesetup.LOG_FILE)
    os.makedirs(os.path.dirname(src))
    with open(src, 'w', encoding='utf-8') as f:
        f.write('an own run before the match')
    os.utime(src, (1000, 1000))                           # older than the setup: not a match game's log
    MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'])
    assert MS.restore(running=w['off']) == 'done'
    assert not os.path.isdir(logs) or not os.listdir(logs)
    stamps = iter(range(2_000_000_000, 2_000_000_000 + 100, 10))
    for run in range(MS.KEEP_LOGS + 2):                   # the crashed boot, then Start again (apply restores first)
        MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'])
        with open(src, 'w', encoding='utf-8') as f:
            f.write(f'match run {run}')
        t = next(stamps)
        os.utime(src, (t, t))
    assert MS.restore(running=w['off']) == 'done'
    kept = sorted(os.listdir(logs))
    assert len(kept) == MS.KEEP_LOGS
    texts = [open(os.path.join(logs, n), encoding='utf-8').read() for n in kept]
    assert texts == [f'match run {i}' for i in range(2, MS.KEEP_LOGS + 2)]       # the newest, oldest first
    assert MS.keep_log({'user_dir': None}) is None and MS.keep_log({}) is None


@pytest.mark.parametrize('text,want', [
    ('Intel64 Family 6 Model 183 Stepping 1, GenuineIntel', 'intel'),
    ('AMD64 Family 26 Model 68 Stepping 0, AuthenticAMD', 'amd'),
    ('GenuineIntel', 'intel'), ('AuthenticAMD', 'amd'), ('HygonGenuine', 'amd'),
    ('vendor_id\t: GenuineIntel\n', 'intel'), ('Intel64 Family 6', 'intel'), ('AMD64 Family 25', 'amd'),
    ('', '?'), (None, '?'), ('CentaurHauls', '?')])
def test_the_cpu_maker_reads_from_every_description(text, want):
    assert gamesetup.vendor_of(text) == want


def test_restore_waits_while_the_game_runs(world):
    w = world
    MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'])
    assert MS.restore(running=lambda: True) == 'later'
    assert MS.active()
    assert MS.restore(running=w['off']) == 'done'


def test_a_game_with_no_mods_folder_gets_none_back(world):
    w = world
    import shutil
    shutil.rmtree(w['mods'])
    MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'])
    assert os.path.isdir(w['mods'])
    MS.restore(running=w['off'])
    assert not os.path.exists(w['mods'])


@pytest.mark.parametrize('crash_at', ['view', 'own_moving', 'own_moved', 'view_moving', 'view_in', 'config_writing',
                                      'applied'])
def test_a_crash_after_any_step_is_undone_by_restore(world, monkeypatch, crash_at):
    w = world
    before = _snapshot(w)
    real_save = MS._save

    class Crash(Exception):
        pass

    def save(j):
        real_save(j)
        if j.get('steps') and j['steps'][-1] == crash_at:
            raise Crash()
    monkeypatch.setattr(MS, '_save', save)
    with pytest.raises(Crash):
        MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'])
    monkeypatch.setattr(MS, '_save', real_save)
    assert MS.restore(running=w['off']) == 'done'
    assert _snapshot(w) == before
    assert not MS.active()


@pytest.mark.parametrize('nth', [1, 2])
def test_a_crash_right_after_a_rename_is_undone_by_restore(world, monkeypatch, nth):
    """The rename went through but the journal never heard of it."""
    w = world
    before = _snapshot(w)
    real_rename, calls = os.rename, []

    def rename(a, b):
        real_rename(a, b)
        calls.append(a)
        if len(calls) == nth:
            raise KeyboardInterrupt()
    monkeypatch.setattr(os, 'rename', rename)
    with pytest.raises(KeyboardInterrupt):
        MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'])
    monkeypatch.setattr(os, 'rename', real_rename)
    assert MS.restore(running=w['off']) == 'done'
    assert _snapshot(w) == before


def test_a_crash_while_adding_layers_is_undone_by_restore(world):
    w = world
    before = _snapshot(w)

    def broken(gd, layers):
        w['add'](gd, layers)
        raise OSError('disk full')
    with pytest.raises(OSError):
        MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=broken, running=w['off'])
    assert MS.restore(running=w['off']) == 'done'
    assert _snapshot(w) == before


def test_copy_fallback_when_links_fail(world, monkeypatch):
    w = world
    before = _snapshot(w)

    def no_link(a, b):
        raise OSError('no hardlinks here')
    monkeypatch.setattr(os, 'link', no_link)
    got = MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'])
    assert got['view'] == 'copy'
    MS.restore(running=w['off'])
    assert _snapshot(w) == before


def test_restore_never_deletes_a_folder_without_the_marker(world):
    w = world
    stranger = w['mods'] + MS.VIEW_SUFFIX
    os.makedirs(stranger)
    with open(os.path.join(stranger, 'mine.txt'), 'w') as f:
        f.write('keep')
    with pytest.raises(MS.MatchSetupError):
        MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'])
    assert os.path.isfile(os.path.join(stranger, 'mine.txt'))


def test_apply_refuses_a_match_patch_without_a_server(world):
    w = world
    no_server = MS.render([])
    with pytest.raises(MS.MatchSetupError):
        MS.apply(w['game'], w['user'], MS.recipe(w['host']), no_server, add_layers=w['add'], running=w['off'])
    assert not MS.active()


def test_apply_refuses_while_shadps4_runs(world):
    w = world
    with pytest.raises(MS.MatchSetupError):
        MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], running=lambda: True)
    assert not MS.active()


def test_app_start_puts_a_left_setup_back_once_shadps4_closed(world):
    w = world
    before = _snapshot(w)
    MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'], tag='t1')
    assert MS.tag() == 't1'
    seq, slept = [True, True, False, False], []
    got = MS.restore_when_closed(running=lambda: seq.pop(0), sleep=slept.append, every=3)
    assert got == 'done' and slept == [3, 3] and _snapshot(w) == before and MS.tag() is None
    assert MS.restore_when_closed(running=w['off']) == 'none'


def test_a_second_restore_waits_for_the_first_and_the_players_folder_comes_back_once(world, monkeypatch):
    """The app-start thread and the Multiplayer tab restore at once: the second waits on the lock, then has nothing to
    do (unlocked, it renamed the player's own folder to -mods.match-old)."""
    import threading
    w = world
    before = _snapshot(w)
    MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'])
    real_rename, second, got = os.rename, [], {}

    def rename(a, b):
        if not second and a == w['mods']:          # the first restore takes the view out of the way
            t = threading.Thread(target=lambda: got.update(b=MS.restore(running=w['off'])))
            second.append(t)
            t.start()
            t.join(0.3)
            got['waited'] = t.is_alive()
        real_rename(a, b)
    monkeypatch.setattr(os, 'rename', rename)
    got['a'] = MS.restore(running=w['off'])
    second[0].join(5)
    monkeypatch.setattr(os, 'rename', real_rename)
    assert got == {'waited': True, 'a': 'done', 'b': 'none'}
    assert _snapshot(w) == before and not os.path.exists(w['mods'] + MS.TRASH_SUFFIX)


def test_a_restore_for_one_setup_leaves_a_newer_one_in_place(world):
    """The app-start thread saw the setup a crash left; a lobby start meanwhile made a new one: that one stays until
    its own start puts it back."""
    w = world
    before = _snapshot(w)
    MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'], tag='m1')
    seen = MS.identity()
    MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'], tag='m2')
    assert MS.restore(running=w['off'], only=seen) == 'none'
    assert MS.tag() == 'm2' and os.path.isfile(os.path.join(w['mods'], MS.MARKER))
    assert MS.restore_when_closed(running=w['off']) == 'done'
    assert _snapshot(w) == before


def test_the_match_view_layers_keep_the_text_file_the_patch_used(monkeypatch):
    calls = []
    monkeypatch.setattr(overlay, 'apply', lambda gd, layers, **kw: calls.append((tuple(layers), kw)))
    monkeypatch.setattr(overlay, 'status', lambda gd, **kw: {'layers': {'text': {'file': 'eng_gb'}, 'names': {}}})
    MS._add_layers('game', ['names', 'text', 'menus'])
    monkeypatch.setattr(overlay, 'status', lambda gd, **kw: {'layers': {'league': {}}})
    MS._add_layers('game', ['league', 'menus'])
    assert calls == [(('names', 'text', 'menus'), {'lang': 'eng_gb'}), (('league', 'menus'), {})]


# --- 0.99.1: the CHEL lobby's created-player stat level rides in the host's recipe ----------------------------------

def _chel_lines(text):
    loops = {a.upper() for a in xmlpatch.CHEL_MAX_LOOPS}
    return {a.upper(): v.upper() for b in xmlpatch.parse(text) if b['enabled'] for a, v in b['lines'] if a.upper() in loops}


def test_the_hosts_stat_level_reaches_every_guests_match_patch():
    host = xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/')
    guest = xmlpatch.build('ot.example.org', 'https://10.0.0.2/')          # the guest's own patch: 99
    r = MS.recipe(host, chel_level='85')
    assert MS.chel_level(r) == '85'
    lines = _chel_lines(MS.match_xml(r, guest))
    assert len(lines) == 2 and set(lines.values()) == {'BE5500000083FB01751831F6EB14'}    # mov esi, 85
    assert 'WoC: every attribute of a created player at 85' in MS.match_xml(r, guest)
    assert xmlpatch.netplay_fingerprint(MS.match_xml(r, guest)) == xmlpatch.netplay_fingerprint(MS.match_xml(r, host))


def test_stock_leaves_the_block_out_and_99_is_the_recipe_of_an_app_without_the_setting():
    host = xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/')
    stock = MS.recipe(host, chel_level='stock')
    assert MS.chel_level(stock) == 'stock' and _chel_lines(MS.match_xml(stock, host)) == {}
    assert MS.recipe(host, chel_level='99') == MS.recipe(host)        # same recipe, same match patch, same tag as 0.99.0
    assert MS.chel_level(MS.recipe(host)) == '99'
    assert xmlpatch.chel_max_value('99') == 'BE6300000083FB01751831F6EB14'    # chel_max's own bytes
    assert [MS.chel_level(MS.recipe(host, chel_level=v)) for v in xmlpatch.CHEL_LEVELS] == list(xmlpatch.CHEL_LEVELS)
    with pytest.raises(MS.MatchSetupError):
        MS.recipe(host, chel_level='42')
    assert MS.chel_level(None) is None and MS.chel_level({'xml_blocks': 'x'}) is None


@pytest.mark.parametrize('value,need', [(1080, None), (1440, 3500), (2160, 3500), (2880, 6000), (4320, 12000)])
def test_a_match_keeps_my_resolutions_additional_dmem(value, need):
    """My resolution is a local-only block of the match patch: the match's config gets the Additional DMem it needs
    (gamesetup.DMEM_FOR), a bigger value of mine stays."""
    from overtime_roster.app import gamesetup
    xml = xmlpatch.with_resolution(xmlpatch.build('ot.example.org', 'https://10.0.0.2/'), value)
    cfg = MS._config_values({'General': {'extra_dmem_in_mbytes': 100}}, '', xml, {})
    assert cfg['General']['extra_dmem_in_mbytes'] == (need or 100)
    cfg = MS._config_values({'General': {'extra_dmem_in_mbytes': 50000}}, '', xml, {})
    assert cfg['General']['extra_dmem_in_mbytes'] == 50000
    assert gamesetup.dmem_needed(xml) == (need or 0)


def test_compute_off_stays_out_of_a_lobby_match():
    """Compute off is offline only (owner 2026-11-23): the match patch of a player with it on has no Compute off block,
    the resolution block stays, and the tag inputs (netplay fingerprint) are the same either way."""
    host = xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/')
    mine = xmlpatch.with_compute_off(xmlpatch.with_resolution(xmlpatch.build('ot.example.org', 'https://10.0.0.2/'),
                                                              2160), True)
    assert xmlpatch.compute_off(mine)
    r = MS.recipe(xmlpatch.with_compute_off(host, True))
    played = MS.match_xml(r, mine)
    assert xmlpatch.COMPUTE_OFF_TITLE not in played and not xmlpatch.compute_off(played)
    assert xmlpatch.RES2160_TITLE in played and xmlpatch.resolution(played) == 2160
    assert all(b['name'] != xmlpatch.COMPUTE_OFF_TITLE for b in MS.local_blocks(mine))
    assert xmlpatch.netplay_fingerprint(played) == xmlpatch.netplay_fingerprint(MS.match_xml(r, host))


# ---- 1.03.4: a setup left in place (live 2026-12-14: every lobby start stopped at "-mods.own is in the way") -------
def test_a_start_never_builds_on_a_setup_it_could_not_put_back(world):
    w = world
    MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'], tag='old')
    seen, said = iter([False, True]), []        # free at the start's look, busy at the restore's (a game starting)
    with pytest.raises(MS.MatchSetupError) as err:
        MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'],
                 running=lambda: next(seen), log=said.append, tag='new')
    assert str(err.value) == MS.LEFT_IN_PLACE and 'move it away' not in str(err.value)
    assert MS.tag() == 'old' and any('still in place' in m for m in said)    # the old one stays to be put back
    assert MS.restore(running=w['off']) == 'done'


def test_a_left_own_folder_with_no_journal_comes_back_and_the_start_goes_on(world):
    w = world
    before = _snapshot(w)
    MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'])
    os.remove(MS.journal_path())                # the record lost: the match copy in place, the own folder beside it
    said = []
    MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'],
             log=said.append)
    assert any('mods folder from an earlier match is back' in m for m in said)
    assert MS.restore(running=w['off']) == 'done'
    assert _tree(w['mods']) == before[0] and not os.path.exists(w['mods'] + MS.OWN_SUFFIX)


def test_two_folders_of_the_player_are_never_moved(world):
    w = world
    own = w['mods'] + MS.OWN_SUFFIX
    os.makedirs(own)
    with open(os.path.join(own, 'mine.txt'), 'w') as f:
        f.write('keep')
    before = _tree(w['mods'])
    with pytest.raises(MS.MatchSetupError) as err:
        MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'])
    assert 'Two mods folders' in str(err.value) and 'move it away' not in str(err.value)
    assert _tree(w['mods']) == before and os.path.isfile(os.path.join(own, 'mine.txt')) and not MS.active()


def test_the_app_start_restore_says_what_it_waits_for_and_never_dies_unseen(world, monkeypatch):
    w = world
    MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'])
    said, seq = [], [True, True, False]
    assert MS.restore_when_closed(running=lambda: seq.pop(0), log=said.append, sleep=lambda s: None) == 'done'
    assert sum('put back once NHL 19 is closed' in m for m in said) == 1     # said once, not every 10 s
    MS.apply(w['game'], w['user'], MS.recipe(w['host']), w['host'], add_layers=w['add'], running=w['off'])

    def broken(**kw):
        raise ValueError('a bug')
    monkeypatch.setattr(MS, 'restore', broken)
    said.clear()
    assert MS.restore_when_closed(running=w['off'], log=said.append) == 'failed'
    assert said and 'ValueError: a bug' in said[0]
