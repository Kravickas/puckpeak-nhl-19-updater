"""The shadPS4 builds (overtime_roster.app.boost, Setup's Boost performance card, the header's Play NHL 19): Nightly from a
local release fixture and Kravickas from a local GitHub releases fixture (kravbuild) into the app's own folder;
QtLauncher's files (apps before 0.90.2)."""
import hashlib
import json
import os
import pathlib
import re
import sys
import zipfile

import pytest

from overtime_core import art, overlay
from overtime_roster.app import boost, emufile, gamesetup, kravbuild, packdownload, setup_controller as SC

from test_gamesetup import EMU_BYTES
from test_setup_controller import sc, world  # noqa: F401  (fixtures)

PROGRAM = emufile.name()                        # shadPS4.exe, shadps4.AppImage or shadps4 (emufile.NAMES)
HEAD = emufile.MAGIC[emufile.system_of()][0]   # the first bytes of a program on this system
BUILD = HEAD + b' the Kravickas build'
NATIVE2 = HEAD + b' the Native v2 build'
NATIVE3 = HEAD + b' the Native v3 build'
DEFAULT_BYTES = {'native3': NATIVE3, 'native2': NATIVE2}[boost.DEFAULT]    # the default build (Windows: v3 from 0.99.0)
OWN = 'D:/PS4/PS4 Emulator/shadPS4.exe'
INI = f'[general]\r\nx=1\r\n\r\n[version_manager]\r\nversionPath=D:/v\r\nversionSelected={OWN}\r\n'
THEIR_ENTRY = {'codename': 'Local', 'date': '2026-11-01', 'name': 'NHL 19', 'path': OWN, 'type': 2}
INSTALL = boost.install         # the real one (test_setup_controller's sc fixture fakes it)


def github_release(asset, tag='NHL19-Build-2026-11-14-749170d', when='2026-11-14T10:00:00Z', digest=True,
                   commit='749170db584d9f229ffe8d58b1af9e51172d4173'):
    """One release as GitHub's releases list gives it, with `asset` (a file) as kravbuild.ASSET."""
    data = asset.read_bytes()
    return {'tag_name': tag, 'name': tag, 'draft': False, 'prerelease': False, 'published_at': when,
            'target_commitish': commit, 'html_url': f'https://github.com/{kravbuild.REPO}/releases/tag/{tag}',
            'assets': [{'name': kravbuild.ASSET, 'state': 'uploaded', 'size': len(data),
                        'browser_download_url': asset.as_uri(),
                        **({'digest': 'sha256:' + hashlib.sha256(data).hexdigest()} if digest else {})}]}


def release(root, content=BUILD, names=(PROGRAM,), native2=NATIVE2, native3=NATIVE3):
    """A release folder with Overtime Native v2 and v3 as packs of latest.json (native2 / native3 None: that one is not
    served) and the Kravickas build as the newest release of a GitHub releases list (content=None: none); latest.json's
    URL. Overtime Native v1 is retired (1.00.0): no pack of it is served."""
    (root / 'packs').mkdir(parents=True, exist_ok=True)
    packs, sums, github = {}, '', []
    for name, body in ((boost.PACK, content), (packdownload.NATIVE2_PACK, native2),
                       (packdownload.NATIVE3_PACK, native3)):
        if body is None:
            continue
        pack = root / 'packs' / name
        with zipfile.ZipFile(pack, 'w') as z:
            for member in (names if name == boost.PACK else (PROGRAM,)):
                z.writestr(member, body)
        if name == boost.PACK:
            github.append(github_release(pack))
            continue
        data = pack.read_bytes()
        packs[name] = {'file': f'packs/{name}', 'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data)}
        sums += f"{packs[name]['sha256']}  packs/{name}\n"
    (root / 'latest.json').write_text(json.dumps({'version': '0.30.0', 'packs': packs}))
    (root / 'SHA256SUMS.txt').write_text(sums)
    (root / 'releases.json').write_text(json.dumps(github))
    return pathlib.Path(root / 'latest.json').as_uri()


@pytest.fixture
def launcher(world):  # noqa: F811
    data = pathlib.Path(os.environ['APPDATA']) / gamesetup.LAUNCHER_DATA
    data.mkdir()
    (data / 'qt_ui.ini').write_bytes(INI.encode())
    (data / 'versions.json').write_text(json.dumps([THEIR_ENTRY]))
    return data


@pytest.fixture
def served(world, monkeypatch):  # noqa: F811
    url = release(world['tmp'] / 'release')
    monkeypatch.setenv('OVERTIME_RELEASE_URL', url)
    monkeypatch.setenv('OVERTIME_KRAVICKAS_RELEASES', (world['tmp'] / 'release' / 'releases.json').as_uri())
    monkeypatch.delenv('OVERTIME_ART_PACKS', raising=False)
    monkeypatch.setattr(overlay, 'launcher_running', lambda: False)
    monkeypatch.setattr(SC, 'patch_cache', lambda: str(world['tmp'] / 'cache'))
    monkeypatch.setattr(boost, 'install', INSTALL)
    packdownload.forget()
    kravbuild.forget()
    yield world['tmp'] / 'release'
    packdownload.forget()
    kravbuild.forget()


@pytest.fixture
def started(sc, monkeypatch):  # noqa: F811
    """Play's start, recorded (no shadPS4 runs; the game counts as patched: no Question)."""
    from overtime_roster.app import patch_ctl
    runs = []
    monkeypatch.setattr(patch_ctl, 'start', lambda setup: runs.append(setup.emulator) or {'ok': True})
    return runs


def card_of(sc):  # noqa: F811
    return sc._boost_card(sc.known_emulator())


def versions(data):
    return json.loads((data / 'versions.json').read_text())


def test_the_launcher_selects_the_build_and_gets_its_own_selection_back(launcher):
    exe = r'C:\app\boost\shadPS4.exe'
    assert gamesetup.launcher_add(exe, boost.ENTRY) == OWN
    assert versions(launcher)[0] == THEIR_ENTRY                     # a player's own "NHL 19" stays
    new = versions(launcher)[1]
    assert (new['name'], new['path'], new['type'], new['codename']) == (boost.ENTRY, 'C:/app/boost/shadPS4.exe', 2,
                                                                        'Local')
    assert b'versionSelected=C:/app/boost/shadPS4.exe\r\n' in (launcher / 'qt_ui.ini').read_bytes()
    assert (launcher / 'qt_ui.ini.overtime-backup').read_bytes() == INI.encode()
    assert json.loads((launcher / 'versions.json.overtime-backup').read_text()) == [THEIR_ENTRY]
    gamesetup.launcher_add(exe, boost.ENTRY)                        # again (an update): one entry, the backup stays
    assert len(versions(launcher)) == 2 and (launcher / 'qt_ui.ini.overtime-backup').read_bytes() == INI.encode()
    gamesetup.launcher_remove(exe, OWN)
    assert versions(launcher) == [THEIR_ENTRY]
    assert (launcher / 'qt_ui.ini').read_bytes() == INI.encode()


def test_a_selection_the_player_changed_since_stays(launcher):
    exe = r'C:\app\boost\shadPS4.exe'
    gamesetup.launcher_add(exe, boost.ENTRY)
    ini = (launcher / 'qt_ui.ini').read_bytes().replace(b'C:/app/boost/shadPS4.exe', b'D:/other/shadPS4.exe')
    (launcher / 'qt_ui.ini').write_bytes(ini)
    gamesetup.launcher_remove(exe, OWN)
    assert (launcher / 'qt_ui.ini').read_bytes() == ini and versions(launcher) == [THEIR_ENTRY]


def test_the_setting_goes_in_when_the_launcher_never_selected_one(world):  # noqa: F811
    data = pathlib.Path(os.environ['APPDATA']) / gamesetup.LAUNCHER_DATA
    data.mkdir()
    for text, want in (('[general]\n', '[version_manager]\nversionSelected=C:/b.exe\n'),
                       ('[version_manager]\nversionPath=D:/v\n',
                        '[version_manager]\nversionSelected=C:/b.exe\nversionPath=D:/v\n')):
        (data / 'qt_ui.ini').write_bytes(text.encode())
        assert gamesetup.launcher_add('C:/b.exe', 'x') == ''
        assert want.encode() in (data / 'qt_ui.ini').read_bytes()


def test_no_launcher_and_a_broken_version_list_change_nothing(launcher):
    (launcher / 'versions.json').write_text('{not json')
    with pytest.raises(ValueError):
        gamesetup.launcher_add('C:/b.exe', 'x')
    assert (launcher / 'qt_ui.ini').read_bytes() == INI.encode()
    (launcher / 'qt_ui.ini').unlink()
    assert gamesetup.launcher_add('C:/b.exe', 'x') is None


def test_the_way_back_survives_a_lost_record(launcher):
    exe = r'C:\app\boost\shadPS4.exe'
    gamesetup.launcher_add(exe, boost.ENTRY)
    assert gamesetup.launcher_add(exe, boost.ENTRY) == OWN          # the app forgot it was on: enable again
    gamesetup.launcher_remove(exe, None)                            # or off with no record at all
    assert versions(launcher) == [THEIR_ENTRY]
    assert (launcher / 'qt_ui.ini').read_bytes() == INI.encode()


@pytest.mark.parametrize('content, names', [(BUILD, ('readme.txt',)), (b'PK not a program', (PROGRAM,)),
                                            (BUILD, (PROGRAM, 'old/' + PROGRAM))])
def test_only_one_windows_program_passes_as_the_pack(tmp_path, content, names):
    release(tmp_path, content, names)
    with pytest.raises(art.ArtError):
        packdownload.check_emulator(str(tmp_path / 'packs' / boost.PACK))


@pytest.mark.windows_only
def test_the_retired_nightly_pack_is_no_longer_listed_and_the_others_are():
    # 1.00.0: Overtime Native v1's pack is not shipped or listed any more (its name stays for old pins)
    assert packdownload.NIGHTLY_PACK not in packdownload.TOOL_PACKS
    assert packdownload.NIGHTLY_PACK not in packdownload.CHECKS
    assert packdownload.NIGHTLY_PACK not in packdownload.KNOWN
    assert 'nightly' not in boost.BUILDS and boost.name_of('nightly') == boost.DEFAULT
    assert packdownload.NATIVE2_PACK in packdownload.TOOL_PACKS
    assert packdownload.CHECKS[packdownload.NATIVE2_PACK] is packdownload.check_emulator
    assert packdownload.NATIVE3_PACK in packdownload.TOOL_PACKS
    assert packdownload.CHECKS[packdownload.NATIVE3_PACK] is packdownload.check_emulator
    assert len({boost.exe_path(b) for b in boost.BUILDS}) == len(boost.BUILDS)
    assert boost.build_of(boost.exe_path('native2')) == 'native2'
    assert boost.build_of(boost.exe_path('native3')) == 'native3'
    assert boost.exe_path('nightly') != boost.exe_path('kravickas') == boost.exe_path()
    assert boost.build_of(boost.exe_path('nightly')) == 'nightly' and boost.build_of(OWN) is None


def test_play_gets_the_default_overtime_native_and_keeps_the_players_own(sc, served, world, started):  # noqa: F811
    # owner 2026-11-21 (0.99.0): the dropdown lists Overtime Native v3 (the default on Windows), v2 (the default from
    # 2026-11-16, still on Linux and macOS), v1 (id 'nightly') and Kravickas; the card's Update is for Kravickas only
    own = str(world['emu'])
    sc.setup_set_emulator(own)
    card = card_of(sc)
    win = sys.platform == 'win32'
    assert boost.DEFAULT == ('native3' if win else 'native2') and boost.BUILDS['native2']['label'] == 'Overtime Native v2'
    ids, labels, updatable = (['native3', 'native2', 'kravickas'],
                              ['Overtime Native v3', 'Overtime Native v2', 'Kravickas'],
                              [False, False, True]) if win else (['native2'], ['Overtime Native v2'], [False])
    assert card['build'] == boost.DEFAULT and [b['id'] for b in card['builds']] == ids
    assert [b['label'] for b in card['builds']] == labels
    assert [b['updatable'] for b in card['builds']] == updatable
    assert not card['can_update'] and not card['updatable'] and 'downloads it first' in card['text']
    assert (card['picture'] is not None) == win                     # the Picture options: v3 only
    assert sc.play_state()['can']
    sc.setup_play()
    exe = boost.exe_path(boost.DEFAULT)
    assert pathlib.Path(exe).read_bytes() == DEFAULT_BYTES and started == [exe]
    assert sc.emulator == exe and sc.boost['emulator'] == own and card_of(sc)['playing'] == boost.DEFAULT
    assert pathlib.Path(own).read_bytes() == EMU_BYTES              # a player's exe is never touched
    sc.setup_play()                                                 # here and current: no download, starts again
    assert started == [exe, exe]


@pytest.mark.windows_only
def test_a_build_click_stays_chosen_without_a_warning_and_switches_when_here(sc, served, world, started):  # noqa: F811
    sc.setup_set_emulator(str(world['emu']))
    sc.setup_build('kravickas')
    assert sc.build == 'kravickas' and sc.ctl.prefs['setup']['build'] == 'kravickas'
    assert sc.ctl.said[-1] == ('Kravickas chosen: Play NHL 19 gets it first.', 'good')
    assert sc.emulator == str(world['emu'])                         # not here yet: Play gets it
    sc.setup_play()
    k = boost.exe_path('kravickas')
    assert pathlib.Path(k).read_bytes() == BUILD and started == [k]
    assert sc.setup_build('nightly') == {'error': 'no build nightly'}   # retired (1.00.0): not offered any more
    assert sc.build == 'kravickas'
    label = boost.BUILDS[boost.DEFAULT]['label']
    sc.setup_build(boost.DEFAULT)                                   # not here: the next Play downloads it
    text, tone = sc.ctl.said[-1]                                    # no experimental warning any more (owner 2026-11-13)
    assert tone == 'good' and text == f'{label} chosen: Play NHL 19 gets it first.' and sc.emulator == k
    sc.setup_play()
    sc.setup_build('kravickas')                                     # both here now: the click switches at once
    assert sc.emulator == k and card_of(sc)['build'] == 'kravickas'
    assert SC.SetupController(sc.ctl).build == 'kravickas'          # the next start of the app remembers it
    sc.setup_build(boost.DEFAULT)
    assert sc.ctl.said[-1] == (f'NHL 19 plays on the {label} build of shadPS4.', 'good')


@pytest.mark.windows_only
def test_apps_before_0920_move_to_overtime_native_and_apply_everywhere_once(sc):  # noqa: F811
    sc.ctl.prefs['setup'] = {'build': 'kravickas', 'replays60': False}   # a 0.91.1 player: Kravickas, the switch off
    again = SC.SetupController(sc.ctl)
    assert again.build == boost.DEFAULT and again.replays60
    again._remember()
    assert sc.ctl.prefs['setup']['rebuild'] == SC.REBUILD
    again.setup_build('kravickas')
    again.setup_everywhere(False)
    later = SC.SetupController(sc.ctl)                              # chosen after 0.92.0: kept
    assert later.build == 'kravickas' and not later.replays60


@pytest.mark.windows_only
def test_players_on_an_old_default_move_to_the_new_one_once(sc):  # noqa: F811
    # owner 2026-11-16: v2 became the default, v1 players went to v2 once; owner 2026-11-21: v3 is the default on
    # Windows, so v2 players (and v1 players who never moved) go to v3 once
    # 1.00.0: v1 is retired; a player on it goes to the default once, logged once (see the v1 tests below)
    sc.ctl.prefs['setup'] = {'build': 'nightly', 'rebuild': SC.REBUILD, SC.V2_MOVE: True}
    again = SC.SetupController(sc.ctl)
    assert again.build == boost.DEFAULT and again.v1_moved
    assert sum('Overtime Native v1 is retired' in m for m in sc.ctl.host.logs) == 1
    again._remember()
    assert sc.ctl.prefs['setup'][SC.V1_MOVE] is True and sc.ctl.prefs['setup']['build'] == boost.DEFAULT
    kept = SC.SetupController(sc.ctl)                               # the next start: kept, nothing logged again
    assert kept.build == boost.DEFAULT and not kept.v1_moved
    assert sum('Overtime Native v1 is retired' in m for m in sc.ctl.host.logs) == 1
    sc.ctl.prefs['setup'] = {'build': 'native2', 'rebuild': SC.REBUILD, SC.V2_MOVE: True}
    assert SC.SetupController(sc.ctl).build == 'native3'
    sc.ctl.prefs['setup'] = {'build': 'native2', 'rebuild': SC.REBUILD, SC.V2_MOVE: True, SC.V3_MOVE: True}
    assert SC.SetupController(sc.ctl).build == 'native2'            # v2 chosen again after the move: kept
    sc.ctl.prefs['setup'] = {'build': 'kravickas', 'rebuild': SC.REBUILD}
    assert SC.SetupController(sc.ctl).build == 'kravickas'           # another pick is left alone


def test_the_card_shows_only_the_kravickas_source_button_and_no_experimental_text():
    page = (pathlib.Path(SC.__file__).parents[1] / 'web' / 'js' / 'tabs' / 'setup.js').read_text(encoding='utf-8')
    assert 'experimental' not in page.lower() and 'su-exp' not in page and 'Nightly' not in page
    # Get newest and Source code (his GitHub): only while the Kravickas build is chosen (Kravickas 2026-11-22)
    assert "${b.build === 'kravickas' && html`<span class=\"su-bacts\">" in page
    assert "call('setup_boost_source', 'kravickas')" in page and page.count('setup_boost_source') == 1
    assert 'github.com/MatusRiedl/shadPS4, branch overtime-nightly' in page     # GPL-2.0: Native's source, in the Info
    assert 'github.com/MatusRiedl/shadPS4, branch overtime-native-v2' in page
    assert 'github.com/MatusRiedl/shadPS4, branch overtime-native-v3' in page


@pytest.mark.windows_only
def test_each_build_has_its_own_source_code(sc, monkeypatch):  # noqa: F811
    opened = []
    monkeypatch.setattr(SC.webbrowser, 'open', opened.append)
    sc.setup_boost_source('kravickas')
    sc.setup_boost_source(boost.DEFAULT)
    assert opened == [boost.BUILDS['kravickas']['source'], boost.BUILDS[boost.DEFAULT]['source']]
    assert 'Kravickas/shadPS4' in opened[0] and 'overtime-native' in opened[1]


@pytest.mark.windows_only
def test_a_newer_kravickas_build_is_offered_and_only_get_newest_takes_it(sc, served, world, started):  # noqa: F811
    sc.setup_set_emulator(str(world['emu']))
    sc.setup_build('kravickas')
    sc.setup_play()
    release(served, HEAD + b' newer')
    packdownload.forget()
    kravbuild.forget()
    sc._scan()
    card = card_of(sc)
    assert next(b for b in card['builds'] if b['id'] == 'kravickas')['newer']
    assert card['can_update'] and 'Press Get newest' in card['text']
    old = pathlib.Path(boost.exe_path('kravickas')).read_bytes()
    sc.setup_play()         # Play keeps the build that is here (owner 2026-11-21)
    assert pathlib.Path(boost.exe_path('kravickas')).read_bytes() == old != HEAD + b' newer'
    sc.setup_build_update()
    assert pathlib.Path(boost.exe_path('kravickas')).read_bytes() == HEAD + b' newer'
    assert not any(b['newer'] for b in card_of(sc)['builds'])


def test_play_gets_a_newly_published_overtime_native_without_the_update_button(sc, served, world, started):  # noqa: F811
    # Overtime publishes it with its releases: no Update for it, but Play still moves everyone to the one exe the
    # lobby pin and the matchmaking tag need
    sc.setup_set_emulator(str(world['emu']))
    sc.setup_play()
    release(served, **{boost.DEFAULT: HEAD + b' native newer'})
    packdownload.forget()
    kravbuild.forget()
    sc._scan()
    card = card_of(sc)
    assert next(b for b in card['builds'] if b['id'] == boost.DEFAULT)['newer'] and not card['can_update']
    assert card['text'] == f"{boost.BUILDS[boost.DEFAULT]['label']}: a newer build is out. Play NHL 19 gets it."
    sc.setup_play()
    assert pathlib.Path(boost.exe_path(boost.DEFAULT)).read_bytes() == HEAD + b' native newer'
    assert not any(b['newer'] for b in card_of(sc)['builds'])


@pytest.mark.windows_only
def test_update_is_for_the_kravickas_build_only(sc, served, world):  # noqa: F811
    sc.setup_set_emulator(str(world['emu']))
    got = sc.setup_build_update()                                   # Overtime Native chosen (the default): refused
    assert 'comes with Overtime releases' in got['error'] and sc.ctl.said[-1][1] == 'caution'
    assert not os.path.exists(boost.exe_path('nightly')) and not os.path.exists(boost.exe_path('kravickas'))
    sc.setup_build('kravickas')
    assert card_of(sc)['can_update'] and card_of(sc)['updatable']
    sc.setup_build_update()
    assert pathlib.Path(boost.exe_path('kravickas')).read_bytes() == BUILD
    assert sc.ctl.said[-1] == ('The Kravickas build of shadPS4 is up to date.', 'good')


def test_offline_play_starts_the_build_here(sc, served, world, started):  # noqa: F811
    sc.setup_set_emulator(str(world['emu']))
    sc.setup_play()
    (served / 'latest.json').unlink()                               # the release host does not answer
    packdownload.forget()
    kravbuild.forget()
    sc._scan()
    sc.boost['sha'][boost.DEFAULT] = 'cd' * 32                      # and the record names another build
    sc.boost_table = {boost.BUILDS[boost.DEFAULT]['pack']: type('R', (), {'digest': 'ef' * 32, 'size': 1})()}
    sc.setup_play()
    assert started == [boost.exe_path(boost.DEFAULT)] * 2


@pytest.mark.windows_only
def test_nothing_starts_while_shadps4_runs(sc, served, world, started, monkeypatch):  # noqa: F811
    sc.setup_set_emulator(str(world['emu']))
    sc.setup_build('kravickas')
    monkeypatch.setattr(overlay, 'emulator_running', lambda: True)
    assert 'already running' in sc.setup_play()['error'] and started == []
    assert 'Close shadPS4' in sc.setup_build_update()['error']
    assert not os.path.exists(boost.exe_path('kravickas'))


def test_a_portable_shadps4_keeps_playing_itself(sc, world, started):  # noqa: F811
    (world['emu'].parent / 'user').mkdir()
    sc.setup_set_emulator(str(world['emu']))
    sc.setup_play()
    assert started == [str(world['emu'])] and 'own user folder' in sc.ctl.said[-1][0]
    assert 'own user folder' in card_of(sc)['text'] and sc.calls['installed'] == []


def test_the_play_button_is_grey_until_a_game_is_found(sc, world):  # noqa: F811
    sc.ctl.game_dir, sc.emulator = '', ''
    sc.found = {'game': None}
    p = sc.play_state()
    assert not p['can'] and 'Find NHL 19' in p['why'] and p['text'] == 'Play NHL 19'
    sc.ctl.game_dir = str(world['game'])
    sc.setup_refresh()
    assert sc.play_state()['can']
    sc.boost_part, sc.boost_getting = 0.42, 'Nightly'
    assert sc.play_state() == {'can': False, 'text': 'Getting Nightly 42%', 'why': 'Downloading the shadPS4 build.',
                               'progress': 0.42}
    sc.boost_part = None
    sc.play = {'state': 'running'}
    assert sc.play_state()['text'] == 'NHL 19 is running' and sc.play_state()['running'] is True


def test_an_old_boost_record_reads_as_the_kravickas_build(sc):  # noqa: F811
    sc.ctl.prefs['setup'] = {'boost': {'sha256': 'ef' * 32, 'emulator': 'D:/own.exe', 'selected': 'x'}}
    again = SC.SetupController(sc.ctl)
    assert again.boost == {'emulator': 'D:/own.exe', 'sha': {'kravickas': 'ef' * 32}} and again.build == boost.DEFAULT


def test_every_help_box_has_heads_and_items():
    # ui.js Info maps s.items: a plain pair stops the whole tab when the box opens
    tabs = pathlib.Path(SC.__file__).parents[1] / 'web' / 'js' / 'tabs'
    for page in tabs.glob('*.js'):
        for block in re.findall(r'_INFO = \[(.*?)^\];', page.read_text(encoding='utf-8'), re.M | re.S):
            assert not re.search(r'^\s*\[', block, re.M), page.name


def test_a_build_not_published_says_so(sc, served, world, started):  # noqa: F811
    release(served, **{boost.DEFAULT: None})
    packdownload.forget()
    sc.setup_set_emulator(str(world['emu']))
    card = card_of(sc)                                              # the default Overtime Native build is not served
    assert not card['can_update'] and 'not available' in card['text']
    sc.setup_play()
    assert sc.emulator == str(world['emu']) and sc.ctl.said[-1][1] == 'bad' and started == []


@pytest.mark.windows_only
def test_an_online_ready_gets_the_chosen_build_with_no_click_and_keeps_it_current(sc, served, world):  # noqa: F811
    # owner 2026-11-08: "make it automated to boost performance for the online"; owner 2026-11-22 (0.99.0): any build
    # plays online, so Ready brings the build chosen on the card (2026-11-13 to 0.98.0: always the lobby build)
    own = str(world['emu'])
    sc.setup_set_emulator(own)
    assert sc.build == boost.DEFAULT
    notes = []
    assert sc.online_boost(notes.append) == 'on'
    n = boost.exe_path(boost.DEFAULT)
    assert sc.emulator == n and sc.boost['emulator'] == own and sc.ctl.busy is None and sc.build == boost.DEFAULT
    assert pathlib.Path(n).read_bytes() == DEFAULT_BYTES
    assert notes and notes[-1].endswith('100 %')
    assert sc.online_boost() == 'already'
    release(served, **{boost.DEFAULT: HEAD + b' newer'})
    packdownload.forget()
    kravbuild.forget()
    sc._scan()
    assert sc.online_boost() == 'on' and pathlib.Path(n).read_bytes() == HEAD + b' newer'


@pytest.mark.windows_only
def test_an_online_ready_keeps_a_player_on_kravickas(sc, served, world):  # noqa: F811
    # owner 2026-11-22: the chosen build plays; nobody is switched to Overtime Native for a lobby any more
    sc.setup_set_emulator(str(world['emu']))
    sc.setup_build('kravickas')
    assert sc.online_boost() == 'on'                # not here yet: his newest, from his GitHub (served here)
    assert sc.build == 'kravickas' and sc.emulator == boost.exe_path('kravickas')
    assert not os.path.exists(boost.exe_path(boost.DEFAULT))
    assert sc.online_boost() == 'already'           # here: it plays as it is (its newest only on Get newest)


def test_an_online_ready_leaves_the_build_alone_while_shadps4_runs_or_nothing_is_published(sc, served, world,  # noqa: F811
                                                                                           monkeypatch):
    own = str(world['emu'])
    sc.setup_set_emulator(own)
    monkeypatch.setattr(overlay, 'emulator_running', lambda: True)
    assert 'Close shadPS4' in sc.online_boost() and sc.emulator == own
    sc.boost_table = {}
    assert sc.online_boost() == 'none published'


# --- the Kravickas build from his GitHub (kravbuild.py) --------------------------------------------------------------
def test_the_newest_nhl19_build_release_with_its_file_is_the_one(tmp_path):
    zipped = tmp_path / 'a.zip'
    zipped.write_bytes(b'PK one')
    old = github_release(zipped, 'NHL19-Build-2026-11-10-aaaaaaa', '2026-11-10T08:00:00Z', commit='a' * 40)
    new = github_release(zipped, 'NHL19-Build-2026-11-14-749170d', '2026-11-14T10:00:00Z')
    draft = dict(github_release(zipped, 'NHL19-Build-2026-11-15-bbbbbbb', '2026-11-15T09:00:00Z'), draft=True)
    other = github_release(zipped, 'nhl-test-2026-11-16-ccccccc', '2026-11-16T09:00:00Z')    # another branch's tag
    bare = dict(github_release(zipped, 'NHL19-Build-2026-11-17-ddddddd', '2026-11-17T09:00:00Z'), assets=[])
    table, info = kravbuild.parse([old, draft, other, bare, new])
    rel = table[kravbuild.PACK]
    assert rel.exe_url == zipped.as_uri() and rel.digest == hashlib.sha256(b'PK one').hexdigest()
    assert rel.size == 6 and rel.asset == packdownload.KRAVICKAS_PACK and rel.can_install()
    assert info == {'tag': 'NHL19-Build-2026-11-14-749170d', 'commit': '749170d', 'date': '2026-11-14',
                    'page': f'https://github.com/{kravbuild.REPO}/releases/tag/NHL19-Build-2026-11-14-749170d'}
    assert kravbuild.parse([draft, other, bare]) == ({}, None) and kravbuild.parse({'message': 'rate'}) == ({}, None)


def test_a_github_file_without_its_sha256_is_not_installed(tmp_path):
    zipped = tmp_path / 'a.zip'
    zipped.write_bytes(b'PK one')
    table, _info = kravbuild.parse([github_release(zipped, digest=False)])
    assert not table[kravbuild.PACK].can_install()
    old = github_release(zipped, 'NHL19-Build-2026-11-10-aaaaaaa', '2026-11-10T08:00:00Z')
    new = github_release(zipped, 'NHL19-Build-2026-11-14-749170d', '2026-11-14T10:00:00Z', digest=False)
    table, info = kravbuild.parse([new, old])       # the newest one with a sha256 instead
    assert table[kravbuild.PACK].can_install() and info['tag'] == 'NHL19-Build-2026-11-10-aaaaaaa'


@pytest.mark.windows_only    # the Kravickas build is a Windows build (boost.BUILDS elsewhere: v2)
def test_the_github_build_has_its_own_pack_beside_the_lobby_one():
    # onlineemu keeps shadps4_nhl19.zip (the release host's, when a lobby is pinned to it): the GitHub one never
    # replaces it in the cache
    assert boost.BUILDS['kravickas']['pack'] == packdownload.KRAVICKAS_PACK != packdownload.EMULATOR_PACK
    assert packdownload.KRAVICKAS_PACK in packdownload.TOOL_PACKS
    assert packdownload.CHECKS[packdownload.KRAVICKAS_PACK] is packdownload.check_emulator
    assert boost.BUILDS['kravickas']['source'] == 'https://github.com/Kravickas/shadPS4/tree/NHL19-Build'


@pytest.mark.windows_only    # the Kravickas build is a Windows build (boost.BUILDS elsewhere: v2)
def test_the_card_names_the_newest_github_build(sc, served, world):  # noqa: F811
    sc.setup_set_emulator(str(world['emu']))
    sc.setup_build('kravickas')
    card = card_of(sc)
    assert card['news'] == "Newest on Kravickas's GitHub: NHL19-Build 749170d (2026-11-14)."
    assert card['upstream'].startswith('NHL19-Build-2026-11-14-749170d: https://github.com/Kravickas/shadPS4/')
    assert 'downloads it first' in card['text']
    sc.setup_build(boost.DEFAULT)
    assert card_of(sc)['news'] == ''


@pytest.mark.windows_only    # the Kravickas build is a Windows build (boost.BUILDS elsewhere: v2)
def test_github_offline_plays_the_build_here_and_says_so_without_one(sc, served, world, started, monkeypatch):  # noqa: F811
    sc.setup_set_emulator(str(world['emu']))
    sc.setup_build('kravickas')
    monkeypatch.setenv('OVERTIME_KRAVICKAS_RELEASES', (served / 'gone.json').as_uri())
    kravbuild.forget()
    sc._scan()
    assert card_of(sc)['text'] == kravbuild.OFFLINE
    sc.setup_play()                                                 # not here, GitHub away: nothing starts
    assert started == [] and sc.ctl.said[-1] == (kravbuild.OFFLINE, 'bad')
    monkeypatch.setenv('OVERTIME_KRAVICKAS_RELEASES', (served / 'releases.json').as_uri())
    kravbuild.forget()
    sc.setup_play()
    k = boost.exe_path('kravickas')
    assert started == [k]
    monkeypatch.setenv('OVERTIME_KRAVICKAS_RELEASES', (served / 'gone.json').as_uri())
    kravbuild.forget()
    sc._scan()
    sc.setup_play()                                                 # here: it plays as it is
    assert started == [k, k] and 'ready' in card_of(sc)['text']


@pytest.mark.windows_only    # the Kravickas build is a Windows build (boost.BUILDS elsewhere: v2)
def test_no_release_on_github_says_so(sc, served, world, started):  # noqa: F811
    release(served, content=None)
    kravbuild.forget()
    sc.setup_set_emulator(str(world['emu']))
    sc.setup_build('kravickas')
    assert card_of(sc)['text'] == f'Kravickas: {kravbuild.NONE}' and not card_of(sc)['can_update']
    sc.setup_play()
    assert started == [] and sc.ctl.said[-1] == (kravbuild.NONE, 'bad')


@pytest.mark.parametrize('emu, label', [
    ('overtime-native-v3-speed.bf8d948', 'Overtime Native v3'), ('overtime-native-v3.1234567', 'Overtime Native v3'),
    ('overtime-native-v2.d1d3168', 'Overtime Native v2'), ('overtime-nightly.dab14f3', 'Overtime Native v1'),
    ('NHL19-Build.534f5d2', 'Kravickas'), ('main.1234567', 'shadPS4'), ('my_branch.abc1234', 'shadPS4 (my_branch)'),
    ('?', ''), ('b23fb67', ''), ('', ''), (None, ''), (7, ''), ('<b>x</b>.1234567', ''), ('.1234567', ''),
])
def test_the_lobby_names_each_players_build_by_its_branch(emu, label):
    # 0.99.2: the branches the published packs report (shadps4_native3 / nightly, the native2 and Kravickas exes)
    assert boost.label_of(emu) == label


@pytest.mark.windows_only
def test_v1_folder_is_removed_once_and_kept_while_a_shadps4_runs(sc, monkeypatch):  # noqa: F811
    # 1.00.0: the app's own copy of Overtime Native v1 (boost\\nightly) goes once no shadPS4 runs; not while one does
    folder = pathlib.Path(boost.exe_path('nightly')).parent
    folder.mkdir(parents=True, exist_ok=True)
    (folder / PROGRAM).write_bytes(HEAD + b' the old v1 build')
    sc.ctl.prefs['setup'] = {'build': 'nightly', 'rebuild': SC.REBUILD}
    monkeypatch.setattr(overlay, 'emulator_running', lambda: True)
    SC.SetupController(sc.ctl)
    assert folder.is_dir() and boost.build_of(str(folder / PROGRAM)) == 'nightly'     # running: kept, tried again later
    monkeypatch.setattr(overlay, 'emulator_running', lambda: False)
    SC.SetupController(sc.ctl)
    assert not folder.exists()
    assert any('removed from the app folder' in m for m in sc.ctl.host.logs)
    assert SC.SetupController(sc.ctl).build == boost.DEFAULT                          # next starts: nothing to do


@pytest.mark.windows_only
def test_v1_folder_removal_error_is_logged_and_the_start_goes_on(sc, monkeypatch):  # noqa: F811
    folder = pathlib.Path(boost.exe_path('nightly')).parent
    folder.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(overlay, 'emulator_running', lambda: False)

    def locked(path):
        raise PermissionError('in use')
    monkeypatch.setattr(boost.shutil, 'rmtree', locked)
    again = SC.SetupController(sc.ctl)                              # no exception: the app starts
    assert again.build == boost.DEFAULT and folder.is_dir()
    assert any('not removed now: in use' in m for m in sc.ctl.host.logs)


def test_v1_folder_holding_a_user_folder_is_never_removed(sc):  # noqa: F811
    """1.01 (a 1.00.0 report): a portable `user` folder inside boost\nightly holds saves and sign-in, so the folder
    stays as it is, said once in the log, at every start."""
    folder = pathlib.Path(boost.exe_path('nightly')).parent
    (folder / 'user' / 'savedata').mkdir(parents=True, exist_ok=True)
    (folder / PROGRAM).write_bytes(HEAD + b' the old v1 build')
    (folder / 'user' / 'users.json').write_text('{"Users": {}}', encoding='utf-8')
    assert boost.remove_retired() == 'kept'
    SC.SetupController(sc.ctl)
    assert (folder / 'user' / 'users.json').read_text(encoding='utf-8') == '{"Users": {}}' and (folder / PROGRAM).is_file()
    assert any('holds a user folder' in m and 'kept as it is' in m for m in sc.ctl.host.logs)
    assert not any('removed from the app folder' in m for m in sc.ctl.host.logs)


@pytest.mark.parametrize('installed', [False, True])
def test_a_gone_app_build_goes_to_the_chosen_build_not_a_found_shadps4(sc, installed):  # noqa: F811
    """1.01 (a 1.00.0 report): the remembered shadPS4 was the app's v1 copy, removed in 1.00.0. Another shadPS4 on this
    PC with its own `user` folder was taken in its place, so saves and sign-in looked gone. Now: the chosen build (here,
    or got at Play) with the builds' data folder."""
    portable = sc.world['emu'].parent / 'user'
    (portable / 'custom_configs').mkdir(parents=True)
    sc.emulator = boost.exe_path('nightly')                     # gone: its folder was removed
    if installed:
        boost.install(sc.build, None)                           # the sc fixture's install: the exe, no download
    sc.setup_refresh()
    want = boost.exe_path(sc.build) if installed else ''
    assert sc.found['emulator'] == want and sc.found['user_dir'] == gamesetup.appdata_dir()
    assert sc.found['user_dir'] != str(portable)
    assert not boost.same(sc.emulator, str(sc.world['emu']))   # the found one is not remembered either
    assert [u['npid'] for u in sc.found['users']] == ['skater']   # the account in the builds' data folder


# --- 1.04 G5: a build that crashes NHL 19 at start (docs/release/v1.04.0-crashes.md) ------------------------------
@pytest.mark.parametrize('emu, want', [('main.11557f2', True), ('nhl-test.d334436', True), ('main.e771049', True),
                                       ('main.1234567', False), ('overtime-native-v3-fg.a2ed480', False),
                                       ('?', False), (None, False)])
def test_the_builds_that_crashed_at_start_are_known(emu, want):
    assert boost.crashing(emu) is want


@pytest.mark.parametrize('rev, crashing', [('11557f2aa', True), ('1234567aa', False)])
def test_a_portable_crashing_build_does_not_hold_play_or_the_switch(sc, monkeypatch, tmp_path, rev, crashing):  # noqa: F811
    own = tmp_path / 'own' / 'shadPS4.exe'
    own.parent.mkdir()
    own.write_bytes(b'x')
    real = gamesetup.emulator_build
    monkeypatch.setattr(gamesetup, 'emulator_build', lambda exe: {'version': '0.12', 'rev': rev, 'branch': 'main',
                                                                  'remote': ''} if boost.same(exe, str(own)) else real(exe))
    monkeypatch.setattr(boost, 'own_portable', lambda exe: boost.same(exe, str(own)))
    sc.emulator = str(own)
    exe, build, why = sc._play_exe()
    if crashing:
        assert build == sc.build and why == '' and boost.refused(str(own)) is None
    else:
        assert (exe, build) == (str(own), None) and 'own user folder' in why
        assert 'own user folder' in boost.refused(str(own))
