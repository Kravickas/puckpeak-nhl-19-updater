"""1.02 X Settings sheet (sheets_settings): the export and an unchanged import, a changed game option, Patch switch and app
pref applied through their own setters (and nothing else), refusals by name and in words, the tick off, NHL 19 running,
Preview calling no setter, Apply and Take back, and a bad value refused by row and column.

Nothing here touches this PC's emulator or appdata: the emulator's user folder is a tmp folder, the device and GPU lists
and the running check are patched, and app home is the tmp folder (sheets_support.app)."""
import os

import pytest

from overtime_core import overlay
from overtime_roster.app import emusettings as E, multiplayer_ctl, patch_ctl as P, save_ctl, strategy_ctl
from overtime_roster.app import sheets_settings as SS
from overtime_roster.app.setup_controller import SetupController

from sheets_support import app, export_book, write_book  # noqa: F401  (app: fixture)

VOLUME = 'General.volume_slider'
TEXT = 'Patch.text'
PRESS = 'App.multiplayer_press'
SAVE = 'App.save_name'


@pytest.fixture(autouse=True)
def _isolated(app, tmp_path, monkeypatch):
    """The emulator's user folder is tmp_path; no device or GPU list, no real process scan, no packs on this PC."""
    user = tmp_path / 'emu'
    (user / 'custom_configs').mkdir(parents=True)
    (user / 'config.json').write_text('{}', encoding='utf-8')
    monkeypatch.setattr(SetupController, '_emu_user', lambda self: str(user))
    monkeypatch.setattr(E, '_audio_endpoints', lambda kind: ['Speakers (Test)'])
    monkeypatch.setattr(E, '_gpus', lambda: ['Test GPU'])
    monkeypatch.setattr(overlay, 'emulator_running', lambda: False)
    monkeypatch.setattr(P, 'packs_here', lambda cache: set())
    app.patch_want['text'] = False
    app.patch_want['kits'] = False
    return user


def _book(app, tmp_path):
    return export_book(app, tmp_path)


def _set(book, option, value):
    for row in book['Settings'][1:]:
        if row[0] == option:
            row[1] = value
            return
    raise AssertionError(f'no Settings row {option}')


def _row_number(book, option):
    for n, row in enumerate(book['Settings'][1:], start=2):
        if row[0] == option:
            return n
    raise AssertionError(option)


def _import(app, tmp_path, book, tick=True, name='settings.xlsx'):
    sheets = app.parts['sheets']
    assert sheets.import_path(write_book(book, os.path.join(str(tmp_path), name))) == {'ok': True}
    if tick:
        assert sheets.option('settings', True) == {'ok': True}
    return sheets.view()


def _snapshot(app):
    setup = app.parts['setup']
    fields = {f['id']: f['value'] for f in setup.emu_settings()['fields']}
    mp = app.parts['multiplayer']
    return {'game': fields, 'patch': dict(app.patch_want), 'strategy_hidden': bool(app.prefs.get('strategy_hidden')),
            'save_name': app.save_name_text, 'press': mp.press_title, 'hud': mp.show_hud, 'link': mp.show_link,
            'live': mp.share_live}


def _spy(monkeypatch, cls, name, calls):
    real = getattr(cls, name)

    def spy(self, *a, **k):
        calls.append(name)
        return real(self, *a, **k)
    monkeypatch.setattr(cls, name, spy)


def _spy_setters(monkeypatch):
    calls = []
    for cls, names in ((SetupController, ('emu_settings_save', 'pack_switch')),
                       (P.PatchCtl, ('patch_option',)),
                       (save_ctl.SaveCtl, ('save_name',)),
                       (strategy_ctl.StrategyCtl, ('strategy_show_hidden',)),
                       (multiplayer_ctl.MultiplayerCtl, ('set_press', 'set_hud', 'set_link', 'set_live'))):
        for name in names:
            _spy(monkeypatch, cls, name, calls)
    return calls


def test_export_then_the_unchanged_file_with_the_tick_on_changes_nothing(app, tmp_path):
    book = _book(app, tmp_path)
    assert {'Settings'} <= set(book)
    view = _import(app, tmp_path, book)
    assert view['items'] == [] and view['refused'] == []
    assert not any('Settings rows' in n for n in view['notes'])


def test_one_game_option_one_patch_choice_and_one_pref_apply_through_their_setters_and_only_that(app, tmp_path, monkeypatch):
    book = _book(app, tmp_path)
    _set(book, VOLUME, 80)
    _set(book, TEXT, True)
    _set(book, PRESS, False)
    before = _snapshot(app)
    view = _import(app, tmp_path, book)
    assert [it['words'][0] for it in view['items']] == [
        'Volume: 100 -> 80', 'Overtime server texts: off -> on', 'Press title: on -> off']
    assert view['refused'] == []
    assert _snapshot(app) == before                      # Preview changed nothing
    assert app.parts['sheets'].apply() == {'ok': True, 'changed': 3}
    after = _snapshot(app)
    assert after['game']['General.volume_slider'] == 80
    assert after['patch']['text'] is True
    assert after['press'] is False
    expected = dict(before, game=dict(before['game'], **{VOLUME: 80}), patch=dict(before['patch'], text=True),
                    press=False)
    assert after == expected                              # only those three moved


def test_the_live_sharing_switch_comes_in_through_set_live(app, tmp_path, monkeypatch):
    """1.03 L5: the sheet's row turns sharing off as the Multiplayer tab's switch does."""
    calls = _spy_setters(monkeypatch)
    book = _book(app, tmp_path)
    _set(book, 'App.multiplayer_live', False)
    view = _import(app, tmp_path, book)
    assert [it['words'][0] for it in view['items']] == ['Share my online games live: on -> off']
    assert app.parts['sheets'].apply() == {'ok': True, 'changed': 1}
    assert calls == ['set_live'] and app.parts['multiplayer'].share_live is False


def test_an_unknown_and_a_never_imported_option_are_refused_by_name(app, tmp_path):
    book = _book(app, tmp_path)
    book['Settings'].append(['Video.nothing_here', True, '', ''])
    book['Settings'].append(['GPU.dlss_nr_dll', 'C:/x/nvngx_dlssnr.dll', '', ''])
    view = _import(app, tmp_path, book)
    texts = {r['text'] for r in view['refused']}
    assert 'Video.nothing_here: not a Settings option' in texts
    assert 'GPU.dlss_nr_dll: never imported: a file path' in texts
    assert all(r['column'] == 'Option' for r in view['refused'])


def test_a_device_and_gpu_row_is_refused_as_this_pcs_list(app, tmp_path):
    book = _book(app, tmp_path)
    _set(book, 'Audio.sdl_main_output_device', 'Speakers (Test)')
    _set(book, 'Vulkan.gpu_id', 0)
    view = _import(app, tmp_path, book)
    texts = [r['text'] for r in view['refused']]
    assert "Audio device: read only (this PC's device list; a picked device is left blank)" in texts
    assert "Graphics card: read only (this PC's GPU list)" in texts
    assert view['items'] == []


def test_a_download_row_is_refused_in_words_and_no_pack_is_fetched(app, tmp_path, monkeypatch):
    def no_chain(self):
        raise AssertionError('a Settings row started a pack chain')
    monkeypatch.setattr(SetupController, '_extras_next', no_chain)
    book = _book(app, tmp_path)
    _set(book, 'Patch.kits', True)
    view = _import(app, tmp_path, book)
    assert len(view['refused']) == 1
    assert 'switch it on in Patch: it downloads' in view['refused'][0]['text']
    assert view['items'] == []
    calls = _spy_setters(monkeypatch)
    app.parts['sheets'].apply()
    assert 'pack_switch' not in calls and app.patch_want['kits'] is False


def test_tick_off_ignores_the_sheet_and_says_so_only_when_a_row_changed(app, tmp_path):
    book = _book(app, tmp_path)
    view = _import(app, tmp_path, book, tick=False)
    assert view['items'] == [] and view['refused'] == [] and view['notes'] == []
    _set(book, VOLUME, 80)
    view = _import(app, tmp_path, book, tick=False, name='tick_off.xlsx')
    assert view['items'] == [] and view['refused'] == []
    assert view['notes'] == ['Settings rows were not imported: tick Settings to import them.']


def test_nhl19_running_refuses_the_settings_rows_in_words(app, tmp_path, monkeypatch):
    monkeypatch.setattr(overlay, 'emulator_running', lambda: True)
    book = _book(app, tmp_path)
    _set(book, VOLUME, 80)
    _set(book, TEXT, True)
    view = _import(app, tmp_path, book)
    assert view['items'] == []
    assert sorted(r['text'] for r in view['refused']) == [
        'Overtime server texts: close NHL 19 first', 'Volume: close NHL 19 first']


def test_preview_calls_no_setter_apply_calls_them_and_take_back_restores_through_them(app, tmp_path, monkeypatch):
    book = _book(app, tmp_path)
    _set(book, VOLUME, 80)
    _set(book, TEXT, True)
    _set(book, PRESS, False)
    _set(book, SAVE, 'Test save')
    calls = _spy_setters(monkeypatch)
    before = _snapshot(app)
    _import(app, tmp_path, book)
    assert calls == []                                    # the preview is checks only
    sheets = app.parts['sheets']
    assert sheets.apply()['ok'] is True
    assert 'emu_settings_save' in calls and 'patch_option' in calls and 'set_press' in calls and 'save_name' in calls
    assert _snapshot(app)['game'][VOLUME] == 80
    calls.clear()
    assert sheets.take_back() == {'ok': True}
    assert 'emu_settings_save' in calls and 'patch_option' in calls and 'set_press' in calls and 'save_name' in calls
    assert _snapshot(app) == before


def test_a_bad_value_is_refused_by_row_and_column_with_coerces_reason(app, tmp_path):
    book = _book(app, tmp_path)
    _set(book, VOLUME, 900)
    field = next(f for f in E.FIELDS if f['id'] == VOLUME)
    with pytest.raises(E.SettingsError) as err:
        E.coerce(field, 900)
    view = _import(app, tmp_path, book)
    assert view['items'] == []
    assert view['refused'] == [{'sheet': 'Settings', 'row': _row_number(book, VOLUME), 'column': 'Value',
                                'text': str(err.value)}]


def test_a_decimal_comma_number_reads_as_a_number(app, tmp_path):
    """A Slovak Excel's CSV writes 5.5 as '5,5': it imports as 5.5, not as 'a number' refused."""
    field = next(f for f in E.FIELDS if f.get('real'))
    book = _book(app, tmp_path)
    _set(book, field['id'], '5,5')
    view = _import(app, tmp_path, book)
    assert view['refused'] == [] and [it['sheet'] for it in view['items']] == ['Settings']
    assert app.parts['sheets'].apply()['ok'] is True
    assert {f['id']: f['value'] for f in app.parts['setup'].emu_settings()['fields']}[field['id']] == 5.5


def test_a_new_file_starts_with_the_tick_off(app, tmp_path):
    book = _book(app, tmp_path)
    _import(app, tmp_path, book)                            # ticks Settings on
    assert app.parts['sheets'].view()['opts'] == {'settings': True}
    _import(app, tmp_path, book, tick=False, name='again.xlsx')
    assert app.parts['sheets'].view()['opts'] == {'settings': False}



def test_a_setter_that_raises_fails_its_row_and_the_others_apply_and_go_back(app, tmp_path, monkeypatch):
    def boom(c, v):
        raise RuntimeError('fake setter bug')
    monkeypatch.setitem(SS.PREF_SET, PRESS, boom)
    book = _book(app, tmp_path)
    old_save = SS.PREF_GET[SAVE](app)
    _set(book, PRESS, 'off' if SS.PREF_GET[PRESS](app) else 'on')
    _set(book, SAVE, 'Imported name')
    _import(app, tmp_path, book)
    sheets = app.parts['sheets']
    assert sheets.apply()['ok'] is True
    refused = sheets.view()['result']['refused']
    assert [r['row'] for r in refused] == [_row_number(book, PRESS)] and 'fake setter bug' in refused[0]['text']
    assert SS.PREF_GET[SAVE](app) == 'Imported name'
    assert sheets.take_back() == {'ok': True}
    assert SS.PREF_GET[SAVE](app) == old_save


def test_a_patch_call_that_changes_another_switch_is_taken_back_too(app, tmp_path, monkeypatch):
    """Patch's setter can switch other choices with the asked one, or leave the asked one and change another: every
    switch the call changed is recorded, so Take back puts them all back."""
    def chained(self, key, value):
        app.patch_want['kits'] = bool(value)          # a chained switch; the asked one stays as it was
        return {'ok': False}
    monkeypatch.setattr(P.PatchCtl, 'patch_option', chained)
    book = _book(app, tmp_path)
    _set(book, TEXT, 'on')
    view = _import(app, tmp_path, book)
    assert [it['sheet'] for it in view['items']] == ['Settings']
    sheets = app.parts['sheets']
    assert sheets.apply()['ok'] is True
    assert app.patch_want['kits'] is True and app.patch_want['text'] is False
    assert sheets.view()['result']['refused']
    assert sheets.take_back() == {'ok': True}
    assert app.patch_want['kits'] is False


def test_a_picked_audio_device_is_not_written_into_the_file(app, tmp_path, monkeypatch):
    """Files are shared: a device a player picked can carry their name, so only the default device is written; the
    blank cell changes nothing on import."""
    real = SS._current
    monkeypatch.setattr(SS, '_current', lambda ctl, rows: {**real(ctl, rows), 'Audio.sdl_main_output_device': 'Headset (Alice)'})
    book = _book(app, tmp_path)
    rows = {r[0]: r[1] for r in book['Settings'][1:]}
    assert 'Audio.sdl_main_output_device' in rows and rows['Audio.sdl_main_output_device'] in (None, '')
    assert 'Headset (Alice)' not in [v for r in book['Settings'] for v in r]
    view = _import(app, tmp_path, book)
    assert view['items'] == [] and view['refused'] == []
