"""The Multiplayer tab's controller (docs/plans/m3-multiplayer-tab.md): who the player is, the lobby calls against a fake
service, the poller's state machine, and the game start with fakes for the hook, shadPS4 and the key presses."""
import gzip
import json
import os
import threading
import types

import pytest

from overtime_core import overlay, rules as RU, xmlpatch
from overtime_roster.app import gamesetup, keypress, launch, lobby_client as LC, multiplayer_ctl as MC, shadnet


class Host:
    def __init__(self):
        self.lines = []

    def log(self, msg):
        self.lines.append(msg)


class FakeCtl:
    def __init__(self, tmp_path, host='ot.puckpeak.com'):
        self.prefs = {}
        self.saved = []
        self.pushed = []
        self.host = Host()
        self.game_dir = str(tmp_path / 'game')
        self.game = types.SimpleNamespace(ok=True)
        self.lock = threading.RLock()
        self.session = None
        self.setup = types.SimpleNamespace(server={'host': host}, known_emulator=lambda: str(tmp_path / 'emu' / 'shadPS4.exe'),
                                           ctl=self, _xml=lambda: xmlpatch.build(host, 'https://91.98.195.150/'))

    def remember(self, **kv):
        self.prefs.update(kv)
        self.saved.append(kv)

    def changed(self, *names):
        self.pushed += names

    def say(self, text, tone='info', progress=None, amount=None):
        self.said = getattr(self, 'said', []) + [(text, tone)]


class FakeService:
    """The lobby API as lobby_client calls it: one lobby, two players, scripted answers."""

    def __init__(self):
        self.calls = []
        self.lobby = None
        self.announced = []
        self.you = 0
        self.recipe = None
        self.fail = None            # an exception the next call raises
        self.public = [{'code': 'AB123', 'host': 'Bo', 'players': 1, 'age': 130}]
        self.hist = {'me': 1, 'matches': []}       # the history answer the report tests set
        self.ones = None            # the list's `ones` (v1.00.0 servers): None = a server that does not say
        self.live_ok = True         # a 1.03 server's answer to a live score (False: not kept); None: an older server

    def history(self, ext=None, pid=None, limit=None):
        return self.hist

    def _go(self, name, *args):
        self.calls.append((name, *args))
        if self.fail:
            err, self.fail = self.fail, None
            raise err

    def view(self, **kw):
        lobby = {'code': 'K7M2Q', 'public': False, 'state': 'open', 'waiting': None, 'rules': dict(RU.DEFAULTS),
                 'players': [{'name': 'iksperial', 'ready': False, 'launch': False, 'roster': 'unknown', 'stage': 'lobby'}],
                 **kw}
        return lobby

    def create(self, name, ext, public=False, roster_crc=None, **kw):
        self._go('create', name, ext, public)
        self.create_kw = kw
        if kw.get('kind') == 'chel':        # a CHEL lobby as the 0.90 server shows it
            self.lobby = self.view(public=public, kind='chel', mode=kw.get('mode'), cap=12, split=bool(kw.get('split')),
                                   rules={}, rules_summary='World of Chel')
            self.lobby['players'][0]['side'] = 0
        else:
            self.lobby = self.view(public=public)
        self.you = 0
        return {'token': 'secret-token', 'you': 0, 'lobby': self.lobby}

    def start(self, code, token, seconds):
        self._go('start', code, token, seconds)
        self.lobby['deadline_in'] = seconds or None
        return {**self.lobby, 'you': self.you}

    def side(self, code, token, side):
        self._go('side', code, token, side)
        self.lobby['players'][self.you]['side'] = side
        return {**self.lobby, 'you': self.you}

    def join(self, code, name, ext, roster_crc=None, chel=True):
        self._go('join', code, name, ext)
        self.join_chel = chel
        self.lobby = self.view()
        self.lobby['players'].insert(0, {'name': 'Bo', 'ready': False, 'launch': False, 'roster': 'unknown', 'stage': 'lobby'})
        self.you = 1
        return {'token': 'secret-token', 'you': 1, 'lobby': self.lobby}

    def ready(self, code, token, value=True, patch=None, game=None, caps=None):
        self.caps = caps
        if caps and not value and patch is None and game is None:     # the caps announcement after create/join
            self.announced = (self.announced or []) + [('ready', code, token, value, tuple(caps))]
            return {**self.lobby, 'you': self.you}
        self.patch, self.game = patch, game
        self._go('ready', code, token, value)
        return {**self.lobby, 'you': 0}

    def match(self, code, token, recipe):
        self.announced = (self.announced or []) + [('match', code, token)]
        self.recipe = recipe
        return {**self.lobby, 'you': self.you}

    def mode(self, code, token, mode):
        self._go('mode', code, token, mode)
        self.lobby = {**self.lobby, 'mode': mode, 'rules': RU.defaults(mode)}
        for p in self.lobby['players']:
            p['ready'] = False
        return {**self.lobby, 'you': 0}

    def settings(self, code, token, rules):
        self._go('settings', code, token, rules)
        if self.lobby.get('kind') == 'chel':     # 0.98.0: a drop-in lobby's served settings (None: the game's own)
            now = {k: v for k, v in {**(self.lobby.get('chel_rules') or {}), **rules}.items() if v is not None}
            self.lobby = {**self.lobby, 'chel_rules': now}
        else:
            self.lobby = {**self.lobby, 'rules': {**RU.defaults(self.lobby.get('mode') or 'versus'),
                                                  **(self.lobby.get('rules') or {}), **rules}}
        for p in self.lobby['players']:
            p['ready'] = False
        return {**self.lobby, 'you': 0}

    def say(self, code, token, text):
        self._go('say', code, token, text)
        chat = (self.lobby.get('chat') or []) + [{'n': len(self.lobby.get('chat') or []) + 1, 'who': 0, 'name': 'iksperial',
                                                  'text': text}]
        self.lobby = {**self.lobby, 'chat': chat}
        return {**self.lobby, 'you': 0}

    def state(self, code, token, **kw):
        self._go('state', code, token, *(['live', kw['live']] if 'live' in kw else []))
        return {**self.lobby, 'you': 0, **({'live_ok': self.live_ok} if 'live' in kw and self.live_ok is not None else {})}

    def leave(self, code, token):
        self._go('leave', code, token)
        return {}

    def lobbies(self):
        self._go('lobbies')
        return {'lobbies': self.public, **({} if self.ones is None else {'ones': self.ones})}


@pytest.fixture
def mp(tmp_path, monkeypatch):
    games = tmp_path / 'logs' / 'games'
    games.mkdir(parents=True)
    monkeypatch.setattr(MC.gamelogs, 'folder', lambda: str(games))     # each test keeps its game logs apart
    ctl = FakeCtl(tmp_path)
    part = MC.MultiplayerCtl(ctl)
    part.threads = False
    part.hud_ok = lambda: False         # tests never draw over a real screen
    part.service = FakeService()
    part.make_client = lambda url: part.service
    part.sleep = lambda s: None
    part.sn_login = _sn_down                # tests never reach the real ShadNet
    part.sn_register = _sn_down
    part.record_local = False               # 1.03 A3: offline recording makes its own reader; its own test turns it on
    return part


def _sn_down(*a, **k):
    raise shadnet.ShadNetDown('ShadNet did not answer.')


def log_in(tmp_path, monkeypatch, account=16349, npid='iksperial'):
    user = tmp_path / 'user'
    (user / 'log').mkdir(parents=True, exist_ok=True)
    write_users(user, npid)
    os.utime(user / 'users.json', (1000, 1000))
    (user / 'log' / 'shad_log.txt').write_bytes(
        f"[Lib.Np] ConnectUser: user_id=1000 signed in npid='{npid}' accountId={account}\n".encode())
    monkeypatch.setattr(gamesetup, 'emu_user_dir', lambda emu: str(user))
    return user


def write_users(user, npid, password='pw'):
    rows = [{'player_index': i, 'user_id': 999 + i, 'user_name': 'shadPS4', 'shadnet_enabled': i == 1 and bool(npid),
             'shadnet_npid': npid if i == 1 else '', 'shadnet_password': password if i == 1 else '',
             'shadnet_token': 'old' if i == 1 else '', 'shadnet_email': ''} for i in (1, 2)]
    (user / 'users.json').write_text(json.dumps({'Users': {'commit_hash': 'x', 'user': rows}}), encoding='utf-8')


def good_checks(part, tone='good'):
    part.look = lambda: part.__dict__.update(checks=[{'key': 'patch', 'label': 'Patch', 'tone': tone,
                                                       'text': 'on and intact' if tone == 'good' else 'not patched',
                                                       'go': None}]) or part.checks


# --- who I am -----------------------------------------------------------------------------------------------------
def test_the_id_comes_from_the_log_and_beats_a_typed_one(mp, tmp_path, monkeypatch):
    log_in(tmp_path, monkeypatch)
    mp._checks = lambda emu: []
    assert mp.ext() == (None, '') and mp.view()['you']['ext'] is None          # not looked yet
    mp.look()
    v = mp.view()['you']
    assert (v['ext'], v['ext_from'], v['name'], v['name_from']) == (16349, 'log', 'iksperial', 'game')
    assert v['ext_why'] == ''                                                  # the id is known: nothing to explain
    assert mp.set_ext('777') == {'ok': True}                                   # live 2026-11-07: typed ids got shared
    assert mp.view()['you']['ext'] == 16349 and mp.view()['you']['ext_from'] == 'log'
    assert mp.ctl.prefs['multiplayer']['ext'] == 777
    mp.logged = dict(mp.logged, account=None, state='signed_in')               # an old build: no account id in the log
    assert mp.ext() == (777, 'typed')
    mp.logged['state'] = 'stale'                                               # the account changed since: nothing counts
    assert mp.ext() == (None, '')
    mp.look()
    assert mp.set_ext('') == {'ok': True} and mp.view()['you']['ext_from'] == 'log'


def test_signing_in_writes_the_own_account_and_a_stale_log_does_not_count(mp, tmp_path, monkeypatch):
    user = log_in(tmp_path, monkeypatch)
    mp._checks = lambda emu: []
    monkeypatch.setattr(overlay, 'emulator_running', lambda: False)
    mp.look()
    mp.set_ext('777')
    assert mp.shadnet_signin('x', 'pw')['error'].startswith('The Online ID')
    assert 'password' in mp.shadnet_signin('Skater_2', '')['error']
    assert mp.shadnet_signin('Skater_2', 's3cret') == {'ok': True, 'npid': 'Skater_2', 'account': None}
    doc = json.loads((user / 'users.json').read_text(encoding='utf-8'))
    one, two = doc['Users']['user']
    assert (one['shadnet_npid'], one['shadnet_password'], one['shadnet_enabled'], one['shadnet_token']) == (
        'Skater_2', 's3cret', True, '')
    assert two['shadnet_npid'] == '' and doc['Users']['commit_hash'] == 'x'
    assert len(list(user.glob('users.json.overtime-*'))) == 1                   # the old file is kept
    assert mp.typed_ext is None
    v = mp.view()['you']                                                       # the log still says iksperial
    assert v['ext'] is None and v['shadnet'] == {'npid': 'Skater_2', 'state': 'stale', 'ready': True}
    assert 'Skater_2' in v['ext_why'] and 'Start NHL 19' in v['ext_why']
    (user / 'log' / 'shad_log.txt').write_bytes(b"[Lib.Np] ConnectUser: user_id=1000 signed in npid='Skater_2' accountId=5\n")
    mp.look()
    assert mp.ext() == (5, 'log')
    monkeypatch.setattr(overlay, 'emulator_running', lambda: True)
    assert 'running' in mp.shadnet_signin('Skater_2', 'x')['error']
    for bad in ('abc', '-4', '0', '1234567890123', '16 349'):
        assert 'number' in mp.set_ext(bad)['error'], bad
    assert mp.view()['you']['ext_from'] == 'log'


def test_signing_in_checks_with_shadnet_and_needs_no_game_run(mp, tmp_path, monkeypatch):
    user = log_in(tmp_path, monkeypatch)                                       # the log says iksperial / 16349
    mp._checks = lambda emu: []
    monkeypatch.setattr(overlay, 'emulator_running', lambda: False)
    mp.look()
    tried = []

    def login(npid, pw):
        tried.append((npid, pw))
        if pw != 's3cret':
            raise shadnet.ShadNetError('Wrong Online ID or password. Capitals count.', 8)
        return 501

    mp.sn_login = login
    before = (user / 'users.json').read_bytes()
    assert 'Capitals' in mp.shadnet_signin('Skater_2', 'wrong')['error']
    assert (user / 'users.json').read_bytes() == before                        # a refused password is not written
    assert mp.shadnet_signin('Skater_2', 's3cret') == {'ok': True, 'npid': 'Skater_2', 'account': 501}
    v = mp.view()['you']
    assert (v['ext'], v['ext_from'], v['ext_why']) == (501, 'shadnet', '')
    assert mp.ctl.prefs['multiplayer']['shadnet'] == {'npid': 'Skater_2', 'account': 501}
    assert 's3cret' not in json.dumps(mp.ctl.prefs)                            # the password stays in users.json only
    # 1.01 round D: the Details log names the Online ID as shadPS4 does (npid='...'), so a Logs send or zip takes out an
    # Online ID changed since, which no users.json holds any more
    named = [line for line in mp.ctl.host.lines if 'Skater_2' in line]
    assert named and all('Skater_2' not in CR.scrub(line) for line in named)
    mp.look()                                                                  # the old log does not undo it
    assert mp.ext() == (501, 'shadnet')
    again = MC.MultiplayerCtl(mp.ctl)                                          # nor a restart of the app
    again._checks = lambda emu: []
    again.look()
    assert again.ext() == (501, 'shadnet')
    (user / 'log' / 'shad_log.txt').write_bytes(b"[Lib.Np] ConnectUser: user_id=1000 signed in npid='Skater_2' accountId=501\n")
    again.look()
    assert again.ext() == (501, 'log')                                         # the game's own sign-in agrees
    (user / 'log' / 'shad_log.txt').write_bytes(b'[Lib.Np] Login rejected error code 8\n')
    again.look()
    assert again.ext() == (None, '')                                           # the password changed on the site
    write_users(user, 'Other_1')                                               # another account put in by hand
    (user / 'log' / 'shad_log.txt').write_bytes(b'')
    again.look()
    assert again.ext() == (None, '')                                           # the check was for Skater_2 only


def test_creating_an_account_in_the_app(mp, tmp_path, monkeypatch):
    log_in(tmp_path, monkeypatch)
    mp._checks = lambda emu: []
    monkeypatch.setattr(overlay, 'emulator_running', lambda: False)
    mp.look()
    made = []

    def register(npid, pw, email, agent=''):
        if npid == 'Taken':
            raise shadnet.ShadNetError('Username already taken.')
        made.append((npid, pw, email))

    mp.sn_register = register
    mp.sn_login = lambda npid, pw: 777
    assert 'e-mail' in mp.shadnet_create('Skater_2', 'nope', 's3cret')['error']
    assert '6 characters' in mp.shadnet_create('Skater_2', 'a@b.cd', 'abc')['error']
    assert 'already taken' in mp.shadnet_create('Taken', 'a@b.cd', 's3cret')['error']
    assert mp.shadnet_create('Skater_2', 'a@b.cd', 's3cret') == {'ok': True, 'npid': 'Skater_2', 'account': 777,
                                                                 'created': True}
    assert made == [('Skater_2', 's3cret', 'a@b.cd')] and mp.ext() == (777, 'shadnet')
    mp.sn_register = _sn_down
    assert 'ShadNet site' in mp.shadnet_create('Skater_3', 'a@b.cd', 's3cret')['error']
    mp.sn_register = register
    monkeypatch.setattr(overlay, 'emulator_running', lambda: True)             # checked before the account is made
    assert 'running' in mp.shadnet_create('Skater_4', 'a@b.cd', 's3cret')['error'] and len(made) == 1
    monkeypatch.setattr(overlay, 'emulator_running', lambda: False)

    def unconfirmed(npid, pw):
        raise shadnet.ShadNetError('Wrong Online ID or password.', 8)

    mp.sn_login = unconfirmed
    out = mp.shadnet_create('Skater_5', 'a@b.cd', 's3cret')
    assert out['ok'] and out['account'] is None and out['created']             # saved: the password is right
    assert 'Confirm the e-mail' in mp.view()['you']['ext_why'] and mp.ext() == (None, '')
    assert 'Wrong' in mp.shadnet_signin('Skater_5', 'other')['error']          # a plain sign-in still refuses


def test_name_is_trimmed_and_remembered(mp):
    mp.set_name('  Puck   Fan ' + 'x' * 40)
    assert mp.name == ('Puck Fan ' + 'x' * 40)[:MC.NAME_MAX]
    again = MC.MultiplayerCtl(mp.ctl)
    assert again.name == mp.name


def test_no_id_no_lobby(mp):
    mp.set_name('Me')
    out = mp.create()
    assert 'ShadNet id' in out['error'] and mp.service.calls == [] and mp.view()['error'] == out['error']
    mp.set_ext('5')
    mp.set_name('')
    assert 'name' in mp.create()['error'] and mp.service.calls == []


# --- the lobby calls ----------------------------------------------------------------------------------------------
def start_lobby(mp, ext='16349'):
    mp.set_name('iksperial')
    mp.set_ext(ext)
    assert mp.create(public=True) == {'ok': True}


def test_create_shows_the_lobby_and_never_the_token(mp):
    start_lobby(mp)
    assert mp.service.calls[0] == ('create', 'iksperial', 16349, True)
    v = mp.view()
    assert v['lobby']['code'] == 'K7M2Q' and v['lobby']['players'][0]['you'] is True and v['lobby']['partner'] == ''
    assert 'secret-token' not in json.dumps(v) and mp.token == 'secret-token'
    assert 'Leave' in mp.create()['error']      # one lobby at a time


def test_a_new_lobby_is_public_unless_asked_otherwise(mp):
    mp.set_name('iksperial')
    mp.set_ext('16349')
    assert mp.create() == {'ok': True}
    assert mp.service.calls[0] == ('create', 'iksperial', 16349, True)


def test_join_validates_the_code_before_asking(mp):
    mp.set_name('Me')
    mp.set_ext('5')
    assert 'lobby code' in mp.join('??')['error'] and mp.service.calls == []
    assert mp.join(' k7m2q ') == {'ok': True}
    assert mp.service.calls[0] == ('join', 'K7M2Q', 'Me', 5)
    v = mp.view()['lobby']
    assert [p['name'] for p in v['players']] == ['Bo', 'iksperial'] and v['partner'] == 'Bo' and v['players'][1]['you']


def test_a_refused_call_says_why_in_the_servers_words(mp):
    mp.set_name('Me')
    mp.set_ext('5')
    mp.service.fail = LC.LobbyRefused(409, 'the lobby is full')
    assert mp.join('K7M2Q') == {'error': 'the lobby is full'} and mp.view()['error'] == 'the lobby is full'
    assert mp.view()['lobby'] is None and mp.busy == ''


def test_an_unreachable_service_is_told_and_recovers(mp):
    start_lobby(mp)
    mp.service.fail = LC.LobbyDown('x')
    mp.poll_once()
    assert mp.view()['error'] == ''                      # one miss is not news
    mp.service.fail = LC.LobbyDown('x')
    mp.poll_once()
    assert 'did not answer' in mp.view()['error'] and mp.view()['lobby'] is not None
    mp.poll_once()
    assert mp.view()['error'] == ''


def test_a_picture_row_warns_before_online_play_when_dlss5_or_frame_generation_is_on(mp):
    """Owner 2026-11-25, after a graphics driver reset with DLSS 5 and 4x frame generation on: warn that they can
    lead to crashes, turn them off before online play. A caution row (no block) with Setup as its fix."""
    assert 'picture' not in [r['key'] for r in mp.view()['checks']]      # a Setup without the check: no row
    mp.ctl.setup.risky_picture = lambda: []
    assert 'picture' not in [r['key'] for r in mp.view()['checks']]
    mp.ctl.setup.risky_picture = lambda: ['DLSS 5', 'frame generation']
    row = next(r for r in mp.view()['checks'] if r['key'] == 'picture')
    assert row == {'key': 'picture', 'label': 'Picture', 'tone': 'caution', 'go': 'setup',
                   'text': 'DLSS 5 and frame generation on: can crash the game. Turn them off before online play'}
    mp.ctl.setup.risky_picture = lambda: ['DLSS 5']
    assert next(r for r in mp.view()['checks'] if r['key'] == 'picture')['text'].endswith('Turn it off before online play')

    def broken():
        raise OSError('config unreadable')
    mp.ctl.setup.risky_picture = broken                       # a check never fails the tab
    assert 'picture' not in [r['key'] for r in mp.view()['checks']]


def test_the_server_row_follows_the_public_list_ask(mp):
    mp._lobbies()
    assert {r['key']: r['tone'] for r in mp.view()['checks']}['server'] == 'good'
    assert mp.view()['lobbies'] == [{'code': 'AB123', 'host': 'Bo', 'players': 1, 'age': '2 min', 'kind': 'quick',
                                     'game': 'Versus', 'cap': 2, 'split': False}]
    mp.service.fail = LC.LobbyDown('x')
    mp._lobbies()
    row = [r for r in mp.view()['checks'] if r['key'] == 'server'][0]
    assert row['tone'] == 'bad' and row['text'] == 'not reachable' and 'Check again' in mp.view()['error']


def test_a_gone_lobby_is_left_with_a_note(mp):
    start_lobby(mp)
    mp.service.fail = LC.LobbyRefused(404, 'no such lobby')
    mp.poll_once()
    v = mp.view()
    assert v['lobby'] is None and '30 minutes' in v['error'] and mp.token is None
    assert mp.create() == {'ok': True}                    # free to start another


def test_leave_forgets_the_lobby_even_when_the_service_is_gone(mp):
    start_lobby(mp)
    mp.service.fail = LC.LobbyDown('x')
    assert mp.leave() == {'ok': True} and mp.view()['lobby'] is None
    assert mp.leave() == {'ok': True}                     # nothing to leave


def test_leaving_shows_the_public_list_again(mp):
    mp._spawn = lambda work, name: work()
    start_lobby(mp)
    assert mp.lobbies == []
    mp.leave()
    assert [r['code'] for r in mp.view()['lobbies']] == ['AB123'] and mp.ctl.pushed[-1] == 'multiplayer'


def test_the_lobby_closes_when_the_game_it_played_closes(mp):
    # owner 2026-11-15: a played lobby can't restart or pick a game, so it closes and says to make a new one
    start_lobby(mp)
    mp._close_after_game()                                # no match reached yet: the lobby stays
    assert mp.view()['lobby'] is not None and mp.view()['closed'] == ''
    mp.service.lobby['players'][0]['stage'] = 'matched'
    mp.poll_once()
    mp._close_after_game()
    v = mp.view()
    assert v['lobby'] is None and v['closed'] == MC.CLOSED_AFTER_GAME and mp.token is None
    assert ('leave', 'K7M2Q', 'secret-token') in mp.service.calls
    assert mp.dismiss_closed() == {'ok': True} and mp.view()['closed'] == ''


def test_a_new_lobby_clears_the_closed_note(mp):
    start_lobby(mp)
    mp.service.lobby['players'][0]['stage'] = 'matched'
    mp.poll_once()
    mp._close_after_game()
    assert mp.view()['closed']
    assert mp.create(public=True) == {'ok': True} and mp.view()['closed'] == ''
    mp._close_after_game()                                # the new lobby has not played: it stays
    assert mp.view()['lobby'] is not None


def test_each_player_row_names_the_build_its_game_plays_on(mp):
    # 0.99.2: the server sends each player's '<branch>.<rev7>' from their last Ready; an older server sends none
    mp.set_name('Me')
    mp.set_ext('5')
    assert mp.join('K7M2Q') == {'ok': True}
    assert [p['build'] for p in mp.view()['lobby']['players']] == ['', '']
    mp.service.lobby['players'][0]['emu'] = 'overtime-native-v3-speed.bf8d948'
    mp.service.lobby['players'][1]['emu'] = 'NHL19-Build.b23fb67'
    mp.poll_once()
    assert [p['build'] for p in mp.view()['lobby']['players']] == ['Overtime Native v3', 'Kravickas']


def test_ready_first_makes_the_game_fit_for_online_with_no_click(mp, monkeypatch):
    # owner 2026-11-08: the Kravickas build and the bare-minimum patch go in by themselves before the lobby is told
    start_lobby(mp)
    done, prints = [], iter(['none', 'f' * 20])
    mp.ctl.setup.online_boost = lambda note: done.append('boost') or note('Getting...') or 'on'
    monkeypatch.setattr(MC.patch_ctl, '_refresh_before_start', lambda setup: done.append('refresh'))
    monkeypatch.setattr(MC.patch_ctl, 'online_minimum', lambda setup: done.append('minimum'))
    monkeypatch.setattr(MC.overlay, 'status', lambda game_dir: {'layers': {}})
    monkeypatch.setattr(MC.gamesetup, 'patch_fingerprint', lambda emu: next(prints))
    mp.service.lobby['players'].append({'name': 'Bo', 'ready': False, 'launch': False, 'roster': 'unknown', 'stage': 'lobby'})
    mp.service.lobby.update(state='full')
    assert mp.ready(True) == {'ok': True}
    assert done == ['boost', 'refresh', 'minimum'] and mp.busy == '' and mp.prep == ''
    assert mp.service.calls[-1][0] == 'ready'
    # the same lobby never patches twice (a game that stays unpatched is the lobby's to refuse)
    prints = iter(['none', 'none'])
    mp.ready(True)
    assert done.count('minimum') == 1


def test_a_lobby_refusal_says_what_ready_could_not_do_here(mp, monkeypatch):
    start_lobby(mp)
    mp.ctl.setup.online_boost = lambda note: 'Close shadPS4 first.'
    monkeypatch.setattr(MC.patch_ctl, '_refresh_before_start', lambda setup: None)
    monkeypatch.setattr(MC.overlay, 'status', lambda game_dir: {'layers': {'menus': {}}})
    monkeypatch.setattr(MC.gamesetup, 'patch_fingerprint', lambda emu: 'f' * 20)
    mp.service.lobby['players'].append({'name': 'Bo', 'ready': False, 'launch': False, 'roster': 'unknown', 'stage': 'lobby'})
    mp.service.lobby.update(state='full')
    mp.service.fail = LC.LobbyRefused(409, 'two shadPS4 builds')
    got = mp.ready(True)
    assert got['error'] == ('two shadPS4 builds (here: the shadPS4 build chosen on the Boost card could not be switched '
                            'on (Close shadPS4 first))')


def test_ready_and_the_launch_trigger(mp):
    start_lobby(mp)
    started = []
    mp._start_job = lambda: started.append(1)
    mp.service.lobby['players'].append({'name': 'Bo', 'ready': False, 'launch': False, 'roster': 'unknown', 'stage': 'lobby'})
    mp.service.lobby.update(state='full')
    assert mp.ready(True) == {'ok': True} and started == []
    assert mp.service.calls[-1] == ('ready', 'K7M2Q', 'secret-token', True)
    mp.service.lobby.update(state='launching')
    mp.poll_once()
    mp.poll_once()
    assert started == [1]                                 # once per launch, not once per poll
    mp.service.lobby.update(state='matched')
    mp.poll_once()
    assert started == [1]
    mp.service.lobby.update(state='full')                 # someone un-readied: the next launch counts again
    mp.poll_once()
    mp.service.lobby.update(state='launching')
    mp.poll_once()
    assert started == [1, 1]


def test_launch_now_needs_a_launching_lobby(mp):
    start_lobby(mp)
    assert 'ready first' in mp.launch_now()['error']
    started = []
    mp._start_job = lambda: started.append(1)
    mp.lobby['state'] = 'launching'
    assert mp.launch_now() == {'ok': True} and started == [1]


# --- the game start -----------------------------------------------------------------------------------------------
class Rig:
    """Fakes for the hook, shadPS4 and the key presses. `running` answers from `seq` (then False): the launch asks once
    before it starts, then the watch asks until the game closes."""

    def __init__(self, mp, monkeypatch, seq=(False, True, True, False), start_error=None):
        self.events, self.seq = [], list(seq)
        mp.running = lambda: self.seq.pop(0) if self.seq else False
        mp.press = lambda key: self.events.append(('press', key)) or True
        mp.sleep = lambda s: self.events.append(('sleep', s))
        mp.now = lambda: 1000.0
        monkeypatch.setattr(overlay, 'set_menus', self.set_menus)
        monkeypatch.setattr(launch, 'start', self.start)
        monkeypatch.setattr(keypress, 'cross_key', lambda emu: 'n')
        monkeypatch.setattr(keypress, 'works', lambda: True)    # the presses as on Windows, on every CI system (L7)
        # NHL 19's player has a ShadNet sign-in and the log says nothing against it (tests below change these)
        self.player = {'shadnet': True, 'npid': 'Me', 'password': True}
        self.logs = []                  # shadnet_log answers in turn (then the last one)
        monkeypatch.setattr(gamesetup, 'shadnet_player', lambda user: self.player)
        monkeypatch.setattr(gamesetup, 'shadnet_log', lambda user: (self.logs.pop(0) if len(self.logs) > 1
                                                                    else self.logs[0] if self.logs else None))
        self.start_error = start_error

    def set_menus(self, game_dir, launch_opts, running=None):
        self.events.append(('hook', launch_opts))

    def start(self, emu, game_dir):
        self.events.append(('started', game_dir))
        if self.start_error:
            raise self.start_error
        return types.SimpleNamespace(pid=1)


def kinds(rig):
    return [e[0] for e in rig.events if e[0] != 'sleep']


def test_the_game_start_bakes_the_hook_starts_presses_and_takes_it_off(mp, monkeypatch):
    good_checks(mp)
    rig = Rig(mp, monkeypatch)
    start_lobby(mp)
    mp._launch_job()
    assert kinds(rig) == ['hook', 'started', 'press', 'press', 'hook']
    assert rig.events[0] == ('hook', {'until': 1000 + MC.HOOK_SECONDS, 'rules': RU.DEFAULTS})
    assert rig.events[-1] == ('hook', None)
    assert [e for e in rig.events if e[0] == 'press'] == [('press', 'n'), ('press', 'n')]
    assert ('sleep', MC.BOOT_WAIT) in rig.events and ('sleep', MC.TITLE_GAP) in rig.events
    assert mp.game['phase'] == 'ended'


def test_no_shadnet_sign_in_refuses_before_the_game_starts(mp, monkeypatch):
    """Live 2026-11-07: a tester's game stopped at SIGN IN REQUIRED while the friend waited."""
    good_checks(mp)
    rig = Rig(mp, monkeypatch)
    rig.player = {'shadnet': False, 'npid': 'Me', 'password': True}
    start_lobby(mp)
    mp._launch_job()
    assert 'started' not in kinds(rig) and mp.game['phase'] == 'failed' and mp.game['note'] == MC.SIGNIN_MISSING


def test_a_game_that_did_not_sign_in_stops_before_the_presses(mp, monkeypatch):
    good_checks(mp)
    rig = Rig(mp, monkeypatch)
    old = {'state': 'signed_in', 'when': 10.0, 'account': 5}
    new = {'state': 'signed_out', 'when': 20.0, 'account': None, 'shadnet_on': True, 'network_on': True}
    rig.logs = [old, new]
    start_lobby(mp)
    mp._launch_job()
    assert 'press' not in kinds(rig) and kinds(rig)[-1] == 'hook'     # the hook still comes off
    assert mp.game['phase'] == 'failed' and 'SIGN IN REQUIRED' in mp.game['note'] and 'nobody was signed in' in mp.game['note']


def test_the_last_runs_log_does_not_stop_a_new_start(mp, monkeypatch):
    good_checks(mp)
    rig = Rig(mp, monkeypatch)
    rig.logs = [{'state': 'rejected', 'code': 8, 'when': 10.0}]       # the new run has not written a log yet
    start_lobby(mp)
    mp._launch_job()
    assert kinds(rig) == ['hook', 'started', 'press', 'press', 'hook']


def test_without_the_press_setting_the_card_says_what_to_press(mp, monkeypatch):
    good_checks(mp)
    rig = Rig(mp, monkeypatch)
    start_lobby(mp)
    mp.set_press(False)
    mp._launch_job()
    assert 'press' not in kinds(rig) and kinds(rig)[0] == 'hook' and kinds(rig)[-1] == 'hook'
    mp.game = {'phase': 'title', 'note': '', 'manual': True}
    steps = mp.view()['game']['steps']
    assert steps[2] == {'text': 'Press ✕ on the title screen', 'state': 'now'}


def test_a_press_that_found_no_window_turns_the_card_manual(mp, monkeypatch):
    good_checks(mp)
    rig = Rig(mp, monkeypatch)
    mp.press = lambda key: False
    start_lobby(mp)
    mp._launch_job()
    assert kinds(rig).count('hook') == 2 and mp.game['phase'] == 'ended'


def test_the_hook_comes_off_when_the_game_will_not_start(mp, monkeypatch):
    good_checks(mp)
    rig = Rig(mp, monkeypatch, start_error=launch.LaunchError('shadPS4 not found: x'))
    start_lobby(mp)
    mp._launch_job()
    assert kinds(rig) == ['hook', 'started', 'hook'] and rig.events[-1] == ('hook', None)
    assert mp.game['phase'] == 'failed' and 'shadPS4 not found' in mp.game['note']


def test_an_unpatched_game_is_not_started(mp, monkeypatch):
    good_checks(mp, tone='bad')
    rig = Rig(mp, monkeypatch)
    start_lobby(mp)
    mp._launch_job()
    assert rig.events == [] and mp.game['phase'] == 'failed' and 'Patch the game first' in mp.game['note']
    mp.lobby['state'] = 'launching'
    assert mp.view()['game']['again'] is True


def test_the_game_closing_after_the_match_closes_the_lobby(mp, monkeypatch):
    good_checks(mp)
    rig = Rig(mp, monkeypatch)
    start_lobby(mp)
    mp.service.lobby['players'][0]['stage'] = 'matched'
    mp.poll_once()                                        # the match was on while the game ran
    mp._launch_job()
    assert kinds(rig)[-1] == 'hook' and mp.view()['lobby'] is None and mp.view()['closed'] == MC.CLOSED_AFTER_GAME
    assert mp.service.calls[-1] == ('leave', 'K7M2Q', 'secret-token')


def test_a_game_closed_before_the_match_keeps_the_lobby(mp, monkeypatch):
    good_checks(mp)
    Rig(mp, monkeypatch)
    start_lobby(mp)
    mp._launch_job()
    assert mp.view()['lobby'] is not None and mp.view()['closed'] == ''


def test_a_running_game_is_a_rematch_with_no_hook(mp, monkeypatch):
    good_checks(mp)
    rig = Rig(mp, monkeypatch, seq=(True, True, False))
    start_lobby(mp)
    mp.hooked = mp._hook_key()          # the game this lobby started (Next round)
    mp._launch_job()
    assert 'hook' not in kinds(rig) and 'started' not in kinds(rig)
    assert mp.game['phase'] == 'ended' and mp.hooked is None


def test_a_game_open_before_the_lobby_restarts_with_the_hook(mp, monkeypatch):
    # 0.96.0 (owner test 2026-11-14): NHL 19 open already (by hand, or from another lobby or mode) never had this
    # lobby's hook, so Ready restarts it hooked instead of leaving the player to walk by hand
    good_checks(mp)
    for before in (None, ('OTHER', 'quick', RU.VERSUS)):
        rig = Rig(mp, monkeypatch, seq=(True, False, False, True, True, False))
        mp.stop_emulator = lambda: rig.events.append(('stop',)) or 'stopped'
        mp.code = None
        start_lobby(mp)
        mp.hooked = before
        mp._launch_job()
        assert kinds(rig)[:3] == ['stop', 'hook', 'started'] and kinds(rig)[-1] == 'hook'
        assert mp.hooked is None


def test_the_game_this_lobby_started_is_marked_while_it_runs(mp, monkeypatch):
    good_checks(mp)
    seen = []
    rig = Rig(mp, monkeypatch)
    start_lobby(mp)
    real = mp._watch
    mp._watch = lambda emu, hooked: seen.append(mp.hooked) or real(emu, hooked)
    mp._launch_job()
    assert seen == [mp._hook_key()] and mp.hooked is None and 'started' in kinds(rig)


def test_a_hook_that_cannot_come_off_while_the_game_runs_waits_for_it(mp, monkeypatch):
    rig = Rig(mp, monkeypatch, seq=(True,))
    tries = []

    def set_menus(game_dir, opts, running=None):
        tries.append(opts)
        if len(tries) == 1:
            raise overlay.PatchError('NHL 19 is running: close the game first')
    monkeypatch.setattr(overlay, 'set_menus', set_menus)
    mp._unhook('game')
    assert tries == [None, None] and ('sleep', MC.WATCH_POLL) in rig.events


def test_a_stale_hook_is_cleared_only_while_the_game_is_off(mp, monkeypatch):
    calls = []
    monkeypatch.setattr(overlay, 'status', lambda d: {'layers': {'menus': {'autoplay_until': 5}}})
    monkeypatch.setattr(overlay, 'set_menus', lambda d, opts, running=None: calls.append(opts))
    mp.running = lambda: True
    mp._clear_stale_hook()
    assert calls == []
    mp.running = lambda: False
    mp._clear_stale_hook()
    assert calls == [None]
    monkeypatch.setattr(overlay, 'status', lambda d: {'layers': {'menus': {}}})
    mp._clear_stale_hook()
    assert calls == [None]


def test_the_card_follows_the_games_progress(mp, monkeypatch):
    monkeypatch.setattr(keypress, 'works', lambda: True)    # the app presses READY, as on Windows (L7)
    start_lobby(mp)
    mp.lobby = {**mp.service.lobby, 'state': 'launching',
                'players': [{'name': 'iksperial', 'ready': True, 'stage': 'lobby', 'roster': 'ok'},
                            {'name': 'Bo', 'ready': True, 'stage': 'lobby', 'roster': 'ok'}]}

    def states():
        return [s['state'] for s in mp.view()['game']['steps']]
    for phase, expect in (('hook', 'now todo todo todo todo todo'), ('starting', 'done now todo todo todo todo'),
                          ('title', 'done done now todo todo todo'), ('ready', 'done done done now todo todo'),
                          ('running', 'done done done done now todo')):
        mp.game = {'phase': phase, 'note': '', 'manual': False}
        assert ' '.join(states()) == expect, phase
    mp.lobby['state'] = 'matched'
    assert ' '.join(states()) == 'done done done done done now'
    assert mp.view()['game']['steps'][3]['text'] == 'Game Setup: pressing READY'
    assert mp.view()['game']['steps'][4]['text'] == 'Online Versus, searching for Bo'
    mp.game = {'phase': 'running', 'note': '', 'manual': False, 'ready_manual': True}
    assert mp.view()['game']['steps'][3]['text'] == 'Press ✕ (READY) on Game Setup'
    json.dumps(mp.view())


# --- READY on Game Setup ------------------------------------------------------------------------------------------
class Clock:
    """A clock that moves on sleep, and the server's stage for me: `stages` is [(from second, stage)], and a READY
    press can move it (`after_press`)."""

    def __init__(self, mp, stages=((0, 'lobby'),), after_press=None, until=600):
        self.t, self.presses, self.stages, self.after_press = 0.0, [], list(stages), after_press
        mp.now = lambda: self.t
        mp.sleep = self.sleep
        mp.running = lambda: self.t < until
        mp.press = self.press
        mp._my_stage = self.stage

    def sleep(self, s):
        self.t += s

    def press(self, key):
        self.presses.append(self.t)
        if self.after_press:
            self.stages.append((self.t, self.after_press))
        return True

    def stage(self):
        return [s for at, s in self.stages if at <= self.t][-1]


def ready_rig(mp, monkeypatch, **kw):
    monkeypatch.setattr(keypress, 'cross_key', lambda emu: 'n')
    monkeypatch.setattr(keypress, 'works', lambda: True)        # the presses as on Windows, on every CI system (L7)
    mp.game = {'phase': 'title', 'note': '', 'manual': False}
    return Clock(mp, **kw)


def test_ready_waits_for_game_setup_then_presses_once(mp, monkeypatch):
    c = ready_rig(mp, monkeypatch, stages=((0, 'lobby'), (40, 'setup')), after_press='searching')
    mp._ready('emu')
    assert len(c.presses) == 1 and 40 + MC.READY_SETTLE <= c.presses[0] < 40 + MC.READY_SETTLE + 2 * MC.WATCH_POLL
    assert not mp.game.get('ready_manual')


def test_a_title_press_that_was_ready_gets_no_extra_press(mp, monkeypatch):
    c = ready_rig(mp, monkeypatch, stages=((0, 'setup'), (MC.READY_SETTLE - 1, 'searching')))
    mp._ready('emu')
    assert c.presses == [] and not mp.game.get('ready_manual')


def test_ready_presses_again_while_no_search_starts(mp, monkeypatch):
    c = ready_rig(mp, monkeypatch, stages=((0, 'setup'),))
    mp._ready('emu')
    assert len(c.presses) == MC.READY_TRIES
    assert all(b - a >= MC.READY_GAP for a, b in zip(c.presses, c.presses[1:]))
    assert mp.game['ready_manual'] is True and mp.game['phase'] == 'ready'


def test_a_server_that_never_says_setup_gets_a_late_ready(mp, monkeypatch):
    c = ready_rig(mp, monkeypatch, stages=((0, 'lobby'),), after_press='searching')
    mp._ready('emu')
    assert len(c.presses) == 1 and MC.READY_BLIND <= c.presses[0] < MC.READY_BLIND + MC.WATCH_POLL


def test_game_setup_after_a_blind_press_gets_ready_soon(mp, monkeypatch):
    # lab mp3b: the blind press was the one that left the title screen, and Game Setup came later; a retry due just
    # then waits for the screen too
    late = MC.READY_BLIND + MC.READY_GAP + 1
    c = ready_rig(mp, monkeypatch, stages=((0, 'lobby'), (late, 'setup')))
    c.after_press = None
    mp._ready('emu')
    assert MC.READY_BLIND <= c.presses[0] < MC.READY_BLIND + MC.WATCH_POLL
    assert late + MC.READY_SETTLE <= c.presses[1] < late + MC.READY_SETTLE + 2 * MC.WATCH_POLL


def test_a_search_started_by_hand_needs_no_ready(mp, monkeypatch):
    c = ready_rig(mp, monkeypatch, stages=((0, 'lobby'), (10, 'searching')))
    mp._ready('emu')
    assert c.presses == [] and not mp.game.get('ready_manual')


def test_ready_is_manual_without_presses_or_after_a_manual_title(mp, monkeypatch):
    c = ready_rig(mp, monkeypatch)
    mp.set_press(False)
    mp._ready('emu')
    assert c.presses == [] and mp.game['ready_manual'] is True
    mp.set_press(True)
    mp.game = {'phase': 'title', 'note': '', 'manual': True}
    mp._ready('emu')
    assert c.presses == [] and mp.game['ready_manual'] is True


def test_ready_stops_when_the_game_closes(mp, monkeypatch):
    c = ready_rig(mp, monkeypatch, until=20)
    mp._ready('emu')
    assert c.presses == [] and c.t < 30


# --- the lobby address, the checks, the keys ----------------------------------------------------------------------
def test_the_lobby_is_the_server_the_game_is_patched_to(mp):
    assert mp.url() == 'https://ot.puckpeak.com'
    mp.url_override = 'https://evil.example.com'
    with pytest.raises(LC.LobbyRefused, match='must be the server Setup uses'):
        mp.url()
    mp.url_override = 'http://127.0.0.1:8081'
    with pytest.raises(LC.LobbyRefused):
        mp.url()                                           # a lab address only counts when Setup's server is the lab
    mp.ctl.setup.server['host'] = '127.0.0.1'
    assert mp.url() == 'http://127.0.0.1:8081'
    mp.url_override = 'https://evil.example.com'
    with pytest.raises(LC.LobbyRefused):
        mp.url()


def test_checks_read_the_patch_and_the_roster(mp, monkeypatch):
    status = {'installed': True, 'intact': True}
    layers = {'menus': {}, 'database': {}}
    monkeypatch.setattr(gamesetup, 'status', lambda emu: status)
    monkeypatch.setattr(overlay, 'status', lambda d: {'layers': layers, 'problems': []})
    got = {c['key']: (c['tone'], c['text']) for c in mp._checks('emu.exe')}
    assert got == {'roster': ('good', 'Overtime roster'), 'patch': ('good', 'on and intact')}
    layers.pop('database')
    assert mp._checks('emu.exe')[0]['tone'] == 'caution' and mp._checks('emu.exe')[0]['go'] == 'update'
    layers.pop('menus')
    assert mp._checks('emu.exe')[1]['tone'] == 'bad'
    status['intact'] = False
    assert 'not patched' in mp._checks('emu.exe')[1]['text']
    assert mp._checks('')[1]['go'] == 'setup'


def test_the_cross_key_comes_from_the_players_own_map(tmp_path, monkeypatch):
    user = tmp_path / 'user'
    (user / 'input_config').mkdir(parents=True)
    monkeypatch.setattr(gamesetup, 'emu_user_dir', lambda emu: str(user))
    assert keypress.cross_key('emu.exe') == 'n'                              # no map: the default profile's key
    ini = user / 'input_config' / 'default.ini'
    ini.write_text('# Keyboard bindings\ncross = kp2\n# Alternatives\ncross = N\nsquare = v\n'
                   '# Controller bindings\ncross = cross\n', encoding='utf-8')
    assert keypress.cross_key('emu.exe') == 'n'
    ini.write_text('cross = kp2\ncross = x\n# Controller bindings\ncross = z\n', encoding='utf-8')
    assert keypress.cross_key('emu.exe') == 'x'
    ini.write_text('cross = kp2\n# Controller bindings\ncross = cross\n', encoding='utf-8')
    assert keypress.cross_key('emu.exe') == 'n'                              # a controller line is not a keyboard key
    ini.write_text('cross = kp2\n# Controller bindings\ncross = z\n', encoding='utf-8')
    assert keypress.cross_key('emu.exe') == 'z'     # headings are comments to shadPS4: z is a keyboard key on Cross
    (user / 'config.json').write_text('{"Input": {"use_unified_input_config": false}}', encoding='utf-8')
    (user / 'input_config' / 'CUSA11126.ini').write_text('cross = q\n', encoding='utf-8')
    assert keypress.cross_key('emu.exe') == 'q'                              # per-game input files: the game's own


def test_a_press_needs_one_key():
    assert keypress.press('nn') is False and keypress.press('') is False


def test_polling_stops_when_there_is_no_lobby_and_no_tab(mp):
    mp.shown_now = False
    mp.poll_once = lambda: pytest.fail('asked the service')
    mp._poll_loop()                                         # returns at once


# --- match rules (docs/plans/m3b-match-settings.md) ---------------------------------------------------------------
def test_the_host_picks_a_rule_and_the_card_shows_it(mp):
    start_lobby(mp)
    card = mp.view()['lobby']['rules']
    assert card['can_edit'] and card['is_default'] and card['summary'] == 'Default rules'
    assert [r['key'] for r in card['rows']] == list(RU.KEYS)
    assert mp.set_rule('periodlength', 10) == {'ok': True}
    assert mp.service.calls[-1] == ('settings', 'K7M2Q', 'secret-token', {'periodlength': '10'})
    card = mp.view()['lobby']['rules']
    assert not card['is_default'] and card['summary'] == '10 min'
    assert next(r for r in card['rows'] if r['key'] == 'periodlength')['value'] == '10'
    assert 'secret-token' not in json.dumps(mp.view())


def test_the_partner_sees_the_rules_but_cannot_change_them(mp):
    mp.set_name('Me')
    mp.set_ext('5')
    mp.join('K7M2Q')                         # the fake puts the partner first: this player is the guest (you = 1)
    card = mp.view()['lobby']['rules']
    assert not card['can_edit'] and not any(r['can_edit'] for r in card['rows'])
    mp.service.calls.clear()
    assert 'host' in mp.set_rule('periodlength', 10)['error']
    assert mp.service.calls == []


def test_a_bad_rule_is_refused_before_asking(mp):
    start_lobby(mp)
    mp.service.calls.clear()
    assert 'choices' in mp.set_rule('periodlength', 7)['error']
    assert 'Unknown' in mp.set_rule('nope', 1)['error']
    assert mp.service.calls == []


def test_the_rules_are_fixed_once_the_game_is_starting(mp):
    start_lobby(mp)
    mp.lobby['state'] = 'launching'
    assert not mp.view()['lobby']['rules']['can_edit']
    mp.service.calls.clear()
    assert 'fixed' in mp.set_rule('periodlength', 10)['error'] and mp.service.calls == []


def test_the_launch_bakes_the_lobbys_rules_only_when_they_are_not_the_games_own(mp, monkeypatch):
    good_checks(mp)
    rig = Rig(mp, monkeypatch)
    start_lobby(mp)
    mp._launch_job()
    assert rig.events[0][1]['rules'] == RU.DEFAULTS                             # the 3-minute default is baked
    assert RU.DEFAULTS['periodlength'] == '3' and RU.stock()['periodlength'] == '4'
    mp.set_rule('periodlength', 4)
    rig = Rig(mp, monkeypatch)
    mp._launch_job()
    assert rig.events[0] == ('hook', {'until': 1000 + MC.HOOK_SECONDS})         # the game's own rules: nothing baked
    mp.set_rule('periodlength', 10)
    mp.set_rule('fighting', 0)
    rig = Rig(mp, monkeypatch)
    mp._launch_job()
    baked = rig.events[0][1]
    assert baked['rules']['periodlength'] == '10' and baked['rules']['fighting'] == '0' and baked['until'] == 1000 + MC.HOOK_SECONDS


def test_a_running_game_keeps_its_rules_and_the_card_says_so(mp, monkeypatch):
    good_checks(mp)
    rig = Rig(mp, monkeypatch, seq=(True, True, False))
    start_lobby(mp)
    mp.hooked = mp._hook_key()
    mp.set_rule('periodlength', 15)
    notes = []
    real = mp._phase
    mp._phase = lambda phase, note='', **kw: notes.append((phase, note)) or real(phase, note, **kw)
    mp._launch_job()
    assert 'hook' not in kinds(rig)
    assert any(ph == 'rematch' and 'keeps the rules' in note for ph, note in notes)


def test_reset_puts_every_rule_back(mp):
    start_lobby(mp)
    mp.set_rule('periodlength', 20)
    assert not mp.view()['lobby']['rules']['is_default']
    assert mp.reset_rules() == {'ok': True}
    assert mp.service.calls[-1][3] == RU.DEFAULTS and mp.view()['lobby']['rules']['is_default']


def test_the_guest_bakes_the_hosts_rules_and_cannot_change_them(mp, monkeypatch):
    good_checks(mp)
    rig = Rig(mp, monkeypatch)
    mp.set_name('Me')
    mp.set_ext('5')
    mp.join('K7M2Q')                         # the guest: the fake lists the partner first
    picked = {**RU.DEFAULTS, 'periodlength': '15', 'icing': '0'}
    mp.service.lobby = {**mp.service.lobby, 'rules': picked, 'state': 'launching'}
    mp.poll_once()                           # the polled state carries what the host picked
    assert mp.view()['lobby']['rules']['summary'] == RU.summary(picked) and not mp.view()['lobby']['rules']['can_edit']
    mp._launch_job()
    assert rig.events[0][1]['rules'] == picked
    mp.service.calls.clear()
    assert mp.set_rule('periodlength', 4)['error'] and mp.service.calls == []


def test_a_server_without_match_rules_shows_no_card_and_bakes_nothing(mp, monkeypatch):
    good_checks(mp)
    rig = Rig(mp, monkeypatch)
    start_lobby(mp)
    mp.lobby = {k: v for k, v in mp.lobby.items() if k != 'rules'}     # a lobby from a server before M3b
    assert mp.view()['lobby']['rules'] is None
    mp._launch_job()
    assert rig.events[0] == ('hook', {'until': 1000 + MC.HOOK_SECONDS})


def test_why_the_service_did_not_answer_goes_to_the_error_log_once(mp, monkeypatch):
    logged = []
    monkeypatch.setattr(MC.jobs, 'log_block', lambda err, step='': logged.append((str(err), step)))
    mp.service.fail = LC.LobbyDown('the lobby service did not answer (timed out)')
    mp._lobbies()
    mp.service.fail = LC.LobbyDown('the lobby service did not answer (timed out)')
    mp._lobbies()
    assert mp.view()['error'] == MC.DOWN_TEXT and len(logged) == 1 and logged[0][1].startswith('Lobby service')
    mp.service.fail = LC.LobbyDown('the lobby service did not answer (CERTIFICATE_VERIFY_FAILED)', certificate=True)
    mp._lobbies()
    assert mp.view()['error'] == MC.CERT_TEXT and len(logged) == 2
    mp._lobbies()                                         # it answers again: the words go
    assert mp.view()['error'] == ''
    mp.service.fail = LC.LobbyDown('the lobby service did not answer (getaddrinfo failed)', name=True)
    mp._lobbies()                                         # 1.01 O3: DNS named; the poller asks again by itself
    assert mp.view()['error'] == MC.DNS_TEXT and 'look up' in MC.DNS_TEXT and len(logged) == 3
    mp._lobbies()
    assert mp.view()['error'] == ''


def _roster_service(svc):
    def roster_mode(code, token, mode):
        svc._go('roster_mode', code, token, mode)
        svc.lobby = {**svc.lobby, 'roster_mode': mode, 'host_roster': False}
        return {**svc.lobby, 'you': 0}

    def upload_roster(code, token, blob):
        svc._go('upload_roster', code, token, bytes(blob))
        svc.lobby = {**svc.lobby, 'host_roster': True}
        return {**svc.lobby, 'you': 0}
    svc.roster_mode, svc.upload_roster = roster_mode, upload_roster


def test_the_host_plays_its_own_roster_and_sends_it_at_ready(mp, monkeypatch):
    # live 2026-11-07: the server roster had dealt lines; the host may play its own roster, the guest adopts it
    _roster_service(mp.service)
    start_lobby(mp)
    mp.service.lobby['roster_mode'] = 'server'
    mp.lobby = dict(mp.service.lobby)
    r = mp.view()['lobby']['roster_mode']
    assert {k: r[k] for k in ('mode', 'uploaded', 'edit')} == {'mode': 'server', 'uploaded': False, 'edit': True}
    assert 'Pick' in mp.set_roster_mode('mine')['error']
    assert mp.set_roster_mode('host') == {'ok': True}
    assert mp.view()['lobby']['roster_mode']['mode'] == 'host'
    mp.ctl.game.schema = lambda: 'schema'
    monkeypatch.setattr(MC.hostroster, 'host_roster', lambda game_dir, schema, db: (b'ROSTER', 'C' * 54, 'patch'))
    mp.service.calls.clear()
    assert mp.ready() == {'ok': True}
    assert [c[0] for c in mp.service.calls] == ['upload_roster', 'ready']
    assert mp.service.calls[0][3] == b'ROSTER'


def test_a_host_without_a_served_roster_is_told_to_patch(mp, monkeypatch):
    _roster_service(mp.service)
    start_lobby(mp)
    mp.service.lobby['roster_mode'] = 'server'
    mp.lobby = dict(mp.service.lobby)
    mp.set_roster_mode('host')
    mp.ctl.game.schema = lambda: 'schema'

    def none(game_dir, schema, db):
        raise MC.hostroster.HostRosterError('press Patch first')
    monkeypatch.setattr(MC.hostroster, 'host_roster', none)
    mp.service.calls.clear()
    assert 'Patch' in mp.ready()['error'] and mp.service.calls == []


def test_a_roster_change_after_ready_unreadies_the_host_and_ready_sends_it_again(mp, monkeypatch):
    # 0.98.0, a tester: the host changed positions, players and lines and the match did not have them. The roster goes
    # at Ready; a change after it un-readies the host (the next Ready sends it), after the launch it is only said.
    _roster_service(mp.service)
    start_lobby(mp)
    mp.service.lobby['roster_mode'] = 'server'
    mp.lobby = dict(mp.service.lobby)
    mp.set_roster_mode('host')
    mp.ctl.game.schema = lambda: 'schema'
    r = mp.view()['lobby']['roster_mode']
    assert r['none_open'] and r['will'] == 'the roster Patch put on your game' and r['sent'] == ''
    mp.ctl.session = types.SimpleNamespace(db='db', source_name='Puck Peak')
    now = {'fp': 'a'}
    monkeypatch.setattr(MC.hostroster, 'host_roster', lambda game_dir, schema, db: (b'ROSTER', 'C' * 54, 'open'))
    monkeypatch.setattr(MC.hostroster, 'fingerprint', lambda db, schema: ('open', now['fp']))
    monkeypatch.setattr(MC.hostroster, 'complete', lambda db, schema: db is not None)
    r = mp.view()['lobby']['roster_mode']
    assert not r['none_open'] and r['will'] == '"Puck Peak", the roster open here' and r['sent'] == ''
    assert mp.ready() == {'ok': True}
    mp.service.lobby['players'][0]['ready'] = True
    mp.service.lobby['host_roster_crc'] = 'C' * 54
    announced = len(mp.service.announced)
    mp.poll_once()                                      # nothing changed: still ready
    r = mp.view()['lobby']['roster_mode']
    assert len(mp.service.announced) == announced
    assert r['sent'] == '"Puck Peak", the roster open here' and r['crc'] == 'CCCCCCCC' and r['note'] == ''
    now['fp'] = 'b'                                     # a line moved after Ready
    mp.poll_once()
    assert mp.service.announced[-1][:4] == ('ready', 'K7M2Q', 'secret-token', False)
    assert 'press ready again' in mp.view()['lobby']['roster_mode']['note'].lower()
    assert any('changed after Ready' in line for line in mp.ctl.host.lines)
    mp.service.lobby['players'][0]['ready'] = False
    mp.service.calls.clear()
    assert mp.ready() == {'ok': True}                   # Ready sends the new one
    assert [c[0] for c in mp.service.calls] == ['upload_roster', 'ready']
    assert mp.view()['lobby']['roster_mode']['note'] == ''
    # launched: the lobby refuses another roster, so the host is told and stays in the match
    players = [dict(p, ready=True) for p in mp.service.lobby['players']]
    mp.lobby = {**mp.service.lobby, 'players': players, 'state': 'launching', 'you': 0}
    announced = len(mp.service.announced)
    now['fp'] = 'c'
    mp._roster_watch()
    r = mp.view()['lobby']['roster_mode']
    assert len(mp.service.announced) == announced and r['late'] and 'this match plays' in r['note']
    mp.lobby = {**mp.lobby, 'players': [dict(p, ready=False) for p in players], 'state': 'open'}
    mp._roster_watch()                                  # that match is over: the next Ready sends what is open
    assert mp.view()['lobby']['roster_mode']['note'] == ''


def test_the_guest_sees_the_crc_its_game_downloads(mp):
    mp.set_name('Me')
    mp.set_ext('5')
    mp.join('K7M2Q')
    mp.lobby = {**mp.service.lobby, 'roster_mode': 'host', 'host_roster': True, 'host_roster_crc': 'H' * 54, 'you': 1}
    assert mp.me == 1
    r = mp.view()['lobby']['roster_mode']
    assert r['uploaded'] and r['crc'] == 'HHHHHHHH' and 'sent' not in r


def test_the_guest_cannot_pick_the_roster(mp):
    _roster_service(mp.service)
    mp.set_name('Me')
    mp.set_ext('5')
    mp.join('K7M2Q')
    mp.service.calls.clear()
    assert 'host' in mp.set_roster_mode('host')['error'] and mp.service.calls == []
    assert mp.view()['lobby']['roster_mode'] is None      # a server without the roster choice shows none


# --- Online Shootout ------------------------------------------------------------------------------------------------

def test_the_host_picks_shootout_and_the_card_greys_out_the_rules_it_has_not(mp):
    start_lobby(mp)
    assert mp.view()['lobby']['mode'] == 'versus' and not any(r['off'] for r in mp.view()['lobby']['rules']['rows'])
    assert mp.set_mode('shootout') == {'ok': True}
    assert mp.service.calls[-1] == ('mode', 'K7M2Q', 'secret-token', 'shootout')
    view = mp.view()['lobby']
    assert view['mode'] == 'shootout' and view['game'] == 'Shootout'
    rows = {r['key']: r for r in view['rules']['rows']}
    assert [k for k, r in rows.items() if not r['off']] == [r[0] for r in RU.SHOOTOUT_RULES]
    assert all(not r['can_edit'] for r in rows.values() if r['off']) and rows['goaliecontrol']['can_edit']
    assert view['rules']['is_default'] and view['rules']['summary'] == 'Default rules'
    assert mp.set_rule('goaliecontrol', 0) == {'ok': True}
    assert mp.service.calls[-1][3] == {'goaliecontrol': '0'}
    assert 'Unknown' in mp.set_rule('periodlength', 10)['error'] or 'periodlength' in mp.set_rule('periodlength', 10)['error']


def test_only_the_host_picks_the_game_and_not_once_it_is_starting(mp):
    start_lobby(mp)
    assert 'Pick' in mp.set_mode('hockey')['error'] and mp.service.calls[-1][0] != 'mode'
    mp.me = 1
    assert 'host' in mp.set_mode('shootout')['error']
    mp.me = 0
    mp.lobby = dict(mp.lobby, state='launching')
    assert 'fixed' in mp.set_mode('shootout')['error']


def test_a_server_before_shootout_is_told_so_and_the_lobby_stays_versus(mp):
    start_lobby(mp)
    mp.service.fail = LC.LobbyRefused(404, 'not found')
    assert 'does not offer Online Shootout' in mp.set_mode('shootout')['error']
    assert mp.view()['lobby']['mode'] == 'versus'


def test_a_shootout_launch_hooks_the_shootout_hub_and_bakes_its_rules(mp, monkeypatch):
    good_checks(mp)
    start_lobby(mp)
    mp.set_mode('shootout')
    rig = Rig(mp, monkeypatch)
    mp._launch_job()
    assert rig.events[0] == ('hook', {'until': 1000 + MC.HOOK_SECONDS, 'mode': 'shootout'})   # defaults: no rules baked
    mp.set_rule('goaliecontrol', 0)
    rig = Rig(mp, monkeypatch)
    mp._launch_job()
    assert rig.events[0][1]['mode'] == 'shootout' and set(rig.events[0][1]['rules']) == {r[0] for r in RU.SHOOTOUT_RULES} and rig.events[0][1]['rules']['goaliecontrol'] == '0'
    mp.game = {'phase': 'running', 'note': '', 'manual': False}
    assert mp.view()['game']['steps'][4]['text'] == 'Online Shootout, searching for your friend'


# --- 0.80: the match-only setup (docs/plans/mellow-crunching-hippo.md) ---------------------------------------------
from overtime_roster.app import boost, matchsetup, onlinetag  # noqa: E402


def test_the_host_announces_its_recipe_and_caps_the_guest_its_caps(mp):
    start_lobby(mp)
    assert [a[0] for a in mp.service.announced] == ['match', 'ready']
    assert mp.service.announced[-1][-1] == MC.caps()
    assert MC.caps()[:2] == ('match_setup', 'amd_math') and MC.caps()[-1] in ('cpu_intel', 'cpu_amd', 'cpu_unknown')
    matchsetup.check(mp.service.recipe)                  # what the guest's app will read
    assert mp.service.calls == [('create', 'iksperial', 16349, True)]   # no Ready said on the player's behalf
    guest = MC.MultiplayerCtl(mp.ctl)
    guest.threads, guest.service = False, FakeService()
    guest.make_client = lambda url: guest.service
    guest.set_name('Me')
    guest.set_ext('5')
    guest.join('K7M2Q')
    assert [a[0] for a in guest.service.announced] == ['ready'] and guest.me == 1


def match_lobby(mp, emu_sha=None):
    start_lobby(mp)
    mp.lobby.update(match=mp.service.recipe, match_setup=True, match_id='0123456789abcdef',
                    online_emu={'sha256': emu_sha, 'url': 'https://x/'} if emu_sha else None)
    mp.service.lobby.update(mp.lobby)


class MatchRig(Rig):
    """Rig plus fakes for the build Play would start (the one chosen on the Boost card: Kravickas's here), the match
    setup and the restart."""

    def __init__(self, mp, monkeypatch, seq=(False, True, True, False), stop='closed', tag=None):
        super().__init__(mp, monkeypatch, seq)
        self.stop, self.tag = stop, tag
        mp.stop_emulator = lambda: self.events.append(('stop',)) or self.stop
        mp.ctl.setup.online_boost = lambda note=None: self.events.append(('boost',)) or 'already'
        mp.ctl.setup._play_exe = lambda: ('C:/boost/kravickas/shadPS4.exe', boost.KRAVICKAS, '')
        monkeypatch.setattr(matchsetup, 'apply', self.apply)
        monkeypatch.setattr(matchsetup, 'restore', lambda running=None, log=None, only=None:
                            self.events.append(('restore',)) or 'done')
        monkeypatch.setattr(matchsetup, 'tag', lambda: self.tag)
        monkeypatch.setattr(overlay, 'status', lambda gd, **kw: {'layers': {}})

    def apply(self, game_dir, user, r, own_text, running=None, log=None, tag=None):
        self.events.append(('apply', tag))
        self.own_text = own_text
        return {'patch': 'C:/match/overtime-match.xml', 'view': 'link'}

    def start(self, emu, game_dir, patch_file=None, exe=None):
        self.events.append(('started', patch_file, exe))
        return types.SimpleNamespace(pid=1)


def test_a_match_launch_sets_up_starts_the_chosen_build_and_puts_everything_back(mp, monkeypatch):
    # owner 2026-11-22 (0.99.0): a lobby plays the build chosen on the Boost card (2026-11-16 to 0.98.0: always the
    # lobby build); the server's pin is not read
    rig = MatchRig(mp, monkeypatch)
    match_lobby(mp, emu_sha='a' * 64)
    mp._launch_job()
    assert kinds(rig) == ['boost', 'apply', 'hook', 'started', 'press', 'press', 'hook', 'restore']
    assert ('apply', '0123456789abcdef') in rig.events
    assert ('started', 'C:/match/overtime-match.xml', 'C:/boost/kravickas/shadPS4.exe') in rig.events
    assert not xmlpatch.parse(rig.own_text)[0] is None and mp.game['phase'] == 'ended'


def test_an_unpatched_game_starts_with_the_match_setup(mp, monkeypatch):
    good_checks(mp, tone='bad')             # the player's own game is not patched: the match setup is its own
    rig = MatchRig(mp, monkeypatch)
    match_lobby(mp)
    mp._launch_job()
    assert 'started' in kinds(rig) and mp.game['phase'] == 'ended'


def test_a_game_running_with_another_setup_is_restarted(mp, monkeypatch):
    rig = MatchRig(mp, monkeypatch, seq=(True, False, True, True, False))
    match_lobby(mp)
    mp._launch_job()
    assert kinds(rig)[:3] == ['stop', 'boost', 'apply'] and 'started' in kinds(rig)


def test_a_game_that_does_not_close_fails_the_start_and_nothing_is_set_up(mp, monkeypatch):
    for stop, text in (('failed', MC.RESTART_FAILED), ('unsupported', MC.RESTART_UNSUPPORTED)):
        rig = MatchRig(mp, monkeypatch, seq=(True,), stop=stop)
        mp.code = None
        match_lobby(mp)
        mp._launch_job()
        assert kinds(rig) == ['stop'] and mp.game['phase'] == 'failed' and mp.game['note'] == text


def test_a_game_running_with_this_matchs_setup_is_a_rematch(mp, monkeypatch):
    rig = MatchRig(mp, monkeypatch, seq=(True, True, False), tag='0123456789abcdef')
    match_lobby(mp)
    mp.hooked = mp._hook_key()
    mp._launch_job()
    assert kinds(rig) == ['restore'] and mp.game['phase'] == 'ended'


def test_a_game_with_this_setup_from_another_lobby_is_restarted(mp, monkeypatch):
    rig = MatchRig(mp, monkeypatch, seq=(True, False, True, True, False), tag='0123456789abcdef')
    match_lobby(mp)
    mp.hooked = ('OTHER', 'chel', RU.CHEL_ONES)
    mp._launch_job()
    assert kinds(rig)[0] == 'stop' and 'started' in kinds(rig)


def test_a_failed_setup_still_puts_things_back(mp, monkeypatch):
    rig = MatchRig(mp, monkeypatch)

    def broken(*a, **k):
        rig.events.append(('apply', None))
        raise matchsetup.MatchSetupError('in the way')
    monkeypatch.setattr(matchsetup, 'apply', broken)
    match_lobby(mp)
    mp._launch_job()
    assert kinds(rig)[-2:] == ['hook', 'restore'] and 'started' not in kinds(rig)
    assert mp.game['phase'] == 'failed' and 'in the way' in mp.game['note']


def test_ready_in_a_match_lobby_switches_to_the_lobby_build_and_sends_the_match_fingerprint(mp, monkeypatch):
    MatchRig(mp, monkeypatch)
    match_lobby(mp, emu_sha='a' * 64)
    boosted = []
    mp.ctl.setup.online_boost = lambda note: boosted.append(1) or 'on'
    assert mp.ready(True) == {'ok': True}
    assert boosted == [1] and mp.service.caps == MC.caps()
    own = mp._own_text()
    assert mp.service.patch == xmlpatch.netplay_fingerprint(matchsetup.match_xml(mp.service.recipe, own))
    assert mp.service.patch == xmlpatch.netplay_fingerprint(mp.ctl.setup._xml())   # the same as the host's


def test_ready_sends_the_tag_the_match_start_will_write(mp, monkeypatch):
    """game.online at Ready is onlinetag's value for the match patch on the chosen build (the lobby refuses another)."""
    MatchRig(mp, monkeypatch)
    match_lobby(mp, emu_sha='a' * 64)
    seen = []

    def inputs(emu, game_dir, text, run):
        seen.append((game_dir, run, xmlpatch.netplay_fingerprint(text)))
        return {'base': 'NHL19_1.60', 'fingerprint': 'f', 'sha': 's', 'math': 'amd', 'crossvendor': True,
                'key': True, 'vendor': 'amd', 'foreign': None}
    monkeypatch.setattr(onlinetag, 'match_inputs', inputs)
    assert mp.ready(True) == {'ok': True}
    assert seen == [(mp.ctl.game_dir, 'C:/boost/kravickas/shadPS4.exe', mp.service.patch)]
    assert mp.service.game['online'] == onlinetag.compute('NHL19_1.60', 'f', 'amd')
    # a refusal says what here keeps this game apart, beside the lobby's general advice
    monkeypatch.setattr(onlinetag, 'why', lambda inp: 'Online you meet only players with the same setup: X.')
    mp.service.fail = LC.LobbyRefused(409, 'the two games would drift apart')
    assert mp.ready(True)['error'] == ('the two games would drift apart (here: Online you meet only players with '
                                       'the same setup: X)')


def test_ready_says_why_when_the_chosen_build_cannot_be_had_and_the_lobby_compares(mp, monkeypatch):
    MatchRig(mp, monkeypatch)
    match_lobby(mp)
    mp.ctl.setup.online_boost = lambda note=None: 'none published'
    assert mp.ready(True) == {'ok': True}
    assert 'chosen on the Boost card is not on its server' in mp.prep_why and mp.service.calls[-1][0] == 'ready'


def test_a_match_that_cannot_start_the_chosen_build_says_so_on_the_game_card(mp, monkeypatch):
    # 0.99.2 (owner 2026-11-23): no quiet fallback to the shadPS4 Setup found (no DLSS, no Picture options there)
    rig = MatchRig(mp, monkeypatch)
    match_lobby(mp)
    mp.ctl.setup.online_boost = lambda note=None: 'none published'
    mp.ctl.setup._play_exe = lambda: ('', boost.KRAVICKAS, '')      # the chosen build must download first
    mp._launch_job()
    assert ('started', 'C:/match/overtime-match.xml', None) in rig.events
    warn = mp.view()['game']['warn']
    assert warn.startswith('This match plays on the ') and 'not on its server right now' in warn
    assert mp.game['phase'] == 'ended' and mp.game['warn'] == warn      # it stays through the match's phases
    mp.ctl.setup.online_boost = lambda note=None: 'already'
    mp.ctl.setup._play_exe = lambda: ('C:/boost/kravickas/shadPS4.exe', boost.KRAVICKAS, '')
    mp.game = None
    mp._launch_job()                                                  # the next launch: the chosen build, no note
    assert mp.view()['game']['warn'] == ''


def test_a_match_launch_shows_the_setup_step_first(mp, monkeypatch):
    MatchRig(mp, monkeypatch)
    match_lobby(mp)
    mp.game = {'phase': 'restarting', 'note': '', 'manual': False}
    steps = mp.view()['game']['steps']
    assert steps[0] == {'text': MC.RESTART_STEP, 'state': 'now'} and len(steps) == len(MC.STEPS) + 1
    mp.game = {'phase': 'title', 'note': '', 'manual': True}
    steps = mp.view()['game']['steps']
    assert steps[0] == {'text': MC.MATCH_STEP, 'state': 'done'}
    assert steps[3] == {'text': 'Press ✕ on the title screen', 'state': 'now'}


def test_an_unpatched_game_is_ready_for_online_in_the_pre_flight(mp):
    mp.checks = [{'key': 'patch', 'label': 'Patch', 'tone': 'bad', 'text': 'not patched', 'go': 'patch'},
                 {'key': 'roster', 'label': 'Roster', 'tone': 'bad', 'text': 'shadPS4 not set up', 'go': 'setup'}]
    assert next(r for r in mp.view()['checks'] if r['key'] == 'roster')['tone'] == 'bad'   # only the patch row
    patch = next(r for r in mp.view()['checks'] if r['key'] == 'patch')
    assert patch['tone'] == 'good' and patch['text'] == MC.ONLINE_READY


# --- crash and early-end reports (crashreport.py, 0.81.0 WP4) ----------------------------------------------------

from overtime_roster.app import crashreport as CR  # noqa: E402


def _match(mid, pid=1):
    return {'id': mid, 'result': {'status': 'confirmed'}, 'players': [{'pid': pid}]}


class Sent:
    """Stands in for crashreport.send/wanted/collect: records what would have gone out."""

    def __init__(self, monkeypatch, answers=(), send_error=None):
        self.bodies, self.asks, self.answers = [], [], list(answers)
        self.send_error = send_error
        monkeypatch.setattr(CR, 'send', self.send)
        monkeypatch.setattr(CR, 'wanted', self.wanted)
        monkeypatch.setattr(CR, 'collect', lambda emu, game_dir, text='', ext=None, match=None, more=None:
                            {'ext': ext, 'match': match, 'emu_sha256': 'ab' * 32, **(more or {})})

    def send(self, base, body, **k):
        if self.send_error:
            raise self.send_error
        self.bodies.append(json.loads(gzip.decompress(body)))
        return f'rid{len(self.bodies)}'

    def wanted(self, base, ext, **k):
        self.asks.append(ext)
        return self.answers.pop(0) if self.answers else (False, None)


_GAMES = [1_800_000_000]


def _log(tmp_path, monkeypatch, log_text):
    """shadPS4's log of a game that just closed (each one a minute after the last: gamelogs tells games apart by it)."""
    log = tmp_path / 'shad_log.txt'
    log.write_text(log_text, encoding='utf-8')
    _GAMES[0] += 60
    os.utime(log, (_GAMES[0], _GAMES[0]))
    monkeypatch.setattr(MC.launch, 'log_path', lambda emu: str(log))
    return log


def _game(mp, monkeypatch, tmp_path, log_text, reports, typed=16349):
    """A game that just closed: its log says log_text, the controller has (or not) the reports on."""
    _log(tmp_path, monkeypatch, log_text)
    mp.reports, mp.reports_asked = reports, True
    mp.typed_ext = typed
    seq = [True, False]
    mp.running = lambda: seq.pop(0) if seq else False
    mp._watch('shadPS4.exe', hooked=False)
    assert mp.game['phase'] == 'ended'


CLEAN = 'Run: Vulkan gpuId: 0\nNormal game close\n'
CRASH_LOG = CLEAN + 'SignalHandler: Unhandled Exception code 0xc0000005 at 0x809a91a5\n'


def test_an_automatic_crash_report_scrubs_what_the_logs_window_scrubs(mp, tmp_path, monkeypatch):
    """1.01 round D: the automatic report (no question asked) took out only the emulator's own users.json, the Logs
    window also shadPS4's own folder; a portable emulator's crash report carried the Online ID kept there."""
    appdata = tmp_path / 'appdata'
    appdata.mkdir()
    (appdata / 'users.json').write_text(json.dumps({'Users': {'user': [
        {'user_name': 'shadPS4', 'shadnet_npid': 'AppSkater9'}]}}), encoding='utf-8')
    monkeypatch.setattr(CR.gamesetup, 'emu_user_dir', lambda emu: str(tmp_path / 'portable-user'))
    monkeypatch.setattr(CR.gamesetup, 'appdata_dir', lambda: str(appdata))
    sent = Sent(monkeypatch)
    _game(mp, monkeypatch, tmp_path, 'Lobby: AppSkater9 joined\n' + CRASH_LOG, reports=True)
    assert [b['reason'] for b in sent.bodies] == ['crash']
    assert 'AppSkater9' not in json.dumps(sent.bodies) and '<npid>' in sent.bodies[0]['log']
    kept = MC.gamelogs.entries()[0]
    with open(os.path.join(MC.gamelogs.folder(), kept['name']), encoding='utf-8') as f:
        assert 'AppSkater9' not in f.read()


def _saves(tmp_path, monkeypatch, mp, *names):
    """The game's save folders (synthetic bytes) and a log line for each mount (1.03)."""
    folder = tmp_path / 'savedata' / 'CUSA11126'
    for name in names:
        (folder / name).mkdir(parents=True, exist_ok=True)
        (folder / name / 'DATA').write_bytes(name.encode() * 50)
        (folder / name / 'INDEX').write_bytes(b'I' * 8)
    monkeypatch.setattr(MC.careercheck, 'saves_for', lambda emu: str(folder))
    mp.saves_sent = str(tmp_path / 'saves-sent.json')
    mp.saves_told = True       # the player saw the notice that names them
    return ''.join(f"[Kernel.Fs] <Info> (Loading Job 0) fs.cpp:160 Mount: Mounted '/savedata0' -> '{folder / n}'\n"
                   for n in names)


def _attached(body):
    import base64
    import io
    import zipfile
    with zipfile.ZipFile(io.BytesIO(base64.b64decode(body['attach']['b64']))) as z:
        return sorted(z.namelist())


def test_a_crash_report_carries_the_saves_the_game_used_once_a_fortnight(mp, tmp_path, monkeypatch):
    """1.03, owner 2026-12-09: "we need overtime to get us file we need, not ask around"."""
    mounts = _saves(tmp_path, monkeypatch, mp, 'Profile0', 'RosterCustom0')
    sent = Sent(monkeypatch)
    _game(mp, monkeypatch, tmp_path, mounts + CRASH_LOG, reports=True)
    first = sent.bodies[0]
    assert first['attach']['name'] == 'saves.zip'
    assert _attached(first) == ['Profile0/DATA', 'Profile0/INDEX', 'RosterCustom0/DATA', 'RosterCustom0/INDEX',
                                'saves.json']
    assert first['meta']['save_RosterCustom0'].endswith(', in this report')
    _game(mp, monkeypatch, tmp_path, mounts + CRASH_LOG, reports=True)      # the same saves crash again
    second = sent.bodies[1]
    assert 'attach' not in second and second['meta']['save_RosterCustom0'].endswith(', sent with report rid1')


def test_a_server_before_1_03_gets_the_report_again_without_the_saves(mp, tmp_path, monkeypatch):
    mounts = _saves(tmp_path, monkeypatch, mp, 'RosterCustom0')
    sent = Sent(monkeypatch)
    plain = sent.send

    def old_server(base, body, **k):
        if 'attach' in json.loads(gzip.decompress(body)):
            raise CR.TooBig('The report is too big to send.')
        return plain(base, body)
    monkeypatch.setattr(CR, 'send', old_server)
    _game(mp, monkeypatch, tmp_path, mounts + CRASH_LOG, reports=True)
    assert len(sent.bodies) == 1 and 'attach' not in sent.bodies[0]
    assert sent.bodies[0]['meta']['saves_left_out'] == 'server before 1.03'
    assert mp.report['note'] == 'Report sent (id rid1).'
    assert CR.load_sent(mp.saves_sent) == {}        # not remembered: a 1.03 server gets them with the next crash


def test_a_413_without_saves_is_still_a_failed_report(mp, tmp_path, monkeypatch):
    Sent(monkeypatch, send_error=CR.TooBig('The report is too big to send.'))
    _game(mp, monkeypatch, tmp_path, CRASH_LOG, reports=True)
    assert 'too big' in MC.gamelogs.entries()[0]['error']


def test_consent_off_sends_nothing_on_a_crash_or_an_early_end(mp, tmp_path, monkeypatch):
    sent = Sent(monkeypatch, answers=[(True, 16)])
    _game(mp, monkeypatch, tmp_path, CRASH_LOG, reports=False)
    _game(mp, monkeypatch, tmp_path, CLEAN, reports=False)
    assert sent.bodies == [] and sent.asks == []


def test_consent_on_sends_a_crash_report(mp, tmp_path, monkeypatch):
    sent = Sent(monkeypatch)
    _game(mp, monkeypatch, tmp_path, CRASH_LOG, reports=True)
    assert [b['reason'] for b in sent.bodies] == ['crash']
    assert sent.asks == []                      # a crash needs no server question
    assert mp.report == {'busy': False, 'note': 'Report sent (id rid1).', 'error': ''}


def test_linux_sends_the_first_run_report_only_with_consent(mp, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(MC.crossplay, 'pool', lambda system=None: 'L')
    monkeypatch.setattr(MC.firstrun, 'run', lambda emu, game_dir, text, base, files=None:
                        calls.append((emu, text)) or 'rid9')
    Sent(monkeypatch)
    _game(mp, monkeypatch, tmp_path, CLEAN, reports=False)
    assert calls == []
    _game(mp, monkeypatch, tmp_path, CLEAN, reports=True)
    assert calls == [('shadPS4.exe', CLEAN)]
    monkeypatch.setattr(MC.firstrun, 'run', lambda *a, **k: (_ for _ in ()).throw(CR.ReportError('no')))
    mp.first_run('shadPS4.exe', 'game')                 # a refusal is logged, never raised
    monkeypatch.setattr(MC.crossplay, 'pool', lambda system=None: '')
    monkeypatch.setattr(MC.firstrun, 'run', lambda *a, **k: pytest.fail('Windows sends no first-run report'))
    mp.first_run('shadPS4.exe', 'game')


def test_a_report_leaves_out_the_players_shadnet_details(mp, tmp_path, monkeypatch):
    sent = Sent(monkeypatch)
    user = tmp_path / 'user'
    user.mkdir()
    write_users(user, 'skater', password='hunter22')
    monkeypatch.setattr(gamesetup, 'emu_user_dir', lambda emu: str(user))
    _game(mp, monkeypatch, tmp_path, "[Lib.Np] signed in npid='skater' pw hunter22\n" + CRASH_LOG, reports=True)
    log = sent.bodies[0]['log']
    assert 'skater' not in log and 'hunter22' not in log and "npid='<npid>' pw <secret>" in log


def test_an_early_end_is_sent_once_when_it_is_the_match_just_played(mp, tmp_path, monkeypatch):
    sent = Sent(monkeypatch, answers=[(True, 16)])
    mp.service.hist = {'me': 1, 'matches': [_match(16)]}
    _game(mp, monkeypatch, tmp_path, CLEAN, reports=True)
    assert [b['reason'] for b in sent.bodies] == ['early_end']
    assert sent.bodies[0]['meta']['match'] == 16 and sent.bodies[0]['meta']['ext'] == 16349
    assert sent.asks == [16349]


def test_an_early_end_for_an_older_match_is_not_sent(mp, tmp_path, monkeypatch):
    sent = Sent(monkeypatch, answers=[(True, 15)] * 4)
    mp.service.hist = {'me': 1, 'matches': [_match(16)]}
    _game(mp, monkeypatch, tmp_path, CLEAN, reports=True)
    assert sent.bodies == []


def test_an_early_end_with_no_match_id_is_sent_once(mp, tmp_path, monkeypatch):
    sent = Sent(monkeypatch, answers=[(True, None)])
    _game(mp, monkeypatch, tmp_path, CLEAN, reports=True)
    assert [b['reason'] for b in sent.bodies] == ['early_end']
    assert len(sent.asks) == 1                  # one answer ends the questions: never twice for one game end


def test_nothing_wanted_asks_a_few_times_and_sends_nothing(mp, tmp_path, monkeypatch):
    sent = Sent(monkeypatch)
    _game(mp, monkeypatch, tmp_path, CLEAN, reports=True)
    assert sent.bodies == [] and len(sent.asks) == MC.WANT_ASKS


def test_a_failed_automatic_report_is_logged_and_the_game_end_goes_on(mp, tmp_path, monkeypatch):
    Sent(monkeypatch, send_error=CR.ReportError('Too many reports from this PC lately.'))
    _game(mp, monkeypatch, tmp_path, CRASH_LOG, reports=True)
    assert mp.game['phase'] == 'ended'
    assert any('Too many reports' in line for line in mp.ctl.host.lines)
    assert mp.report['note'] == '' and mp.report['busy'] is False


def test_the_manual_button_sends_with_consent_off(mp, tmp_path, monkeypatch):
    sent = Sent(monkeypatch)
    log = tmp_path / 'shad_log.txt'
    log.write_text(CLEAN, encoding='utf-8')
    monkeypatch.setattr(MC.launch, 'log_path', lambda emu: str(log))
    mp.reports = False
    mp.typed_ext = 16349
    assert mp.send_report() == {'ok': True}
    assert [b['reason'] for b in sent.bodies] == ['manual']
    assert sent.asks == []
    assert mp.report == {'busy': False, 'note': 'Report sent (id rid1).', 'error': ''}


def test_the_manual_button_tells_why_a_report_did_not_go(mp, monkeypatch):
    Sent(monkeypatch, send_error=CR.ReportError('The Overtime server does not take reports yet.'))
    mp.send_report()
    assert mp.report == {'busy': False, 'note': '', 'error': 'The Overtime server does not take reports yet.'}


def test_the_reports_answer_is_remembered_and_ends_the_question(mp):
    assert mp.set_reports(True) == {'ok': True}
    assert mp.ctl.prefs['multiplayer']['reports'] is True
    assert mp.ctl.prefs['multiplayer']['reports_asked'] is True
    again = MC.MultiplayerCtl(mp.ctl)
    assert again.reports is True and again.reports_asked is True
    assert mp.set_reports(False) == {'ok': True}
    assert MC.MultiplayerCtl(mp.ctl).reports is False


def test_a_reports_answer_must_be_yes_or_no(mp):
    assert mp.set_reports('yes') == {'error': 'Pick yes or no.'}
    assert mp.reports is False and mp.reports_asked is False


def test_the_view_carries_the_reports_state(mp):
    view = mp.view()
    assert view['reports'] == {'on': False, 'asked': False, 'seen': False, 'told': False, 'busy': False, 'note': '',
                               'error': ''}


def test_the_notice_that_names_the_saves_is_told_once_and_remembered(mp):
    """1.03: a player who saw the 1.01 notice (reports on) is shown the notice once more, now naming the saves."""
    mp.reports_seen = True
    assert mp.view()['reports']['on'] is True and mp.view()['reports']['told'] is False
    assert mp.notice_seen() == {'ok': True}
    assert mp.view()['reports']['told'] is True and mp.ctl.prefs['multiplayer']['saves_told'] is True
    assert MC.MultiplayerCtl(mp.ctl).saves_told is True


# --- 1.01: reports on by default, every game's end, the kept log (plan C1, C2) -------------------------------------
@pytest.mark.parametrize('asked, answer, seen, sends', [
    (False, False, False, False),       # never answered, the notice not shown yet: nothing goes
    (False, False, True, True),         # never answered, the notice shown: on (owner 2026-12-03)
    (True, False, True, False),         # said no (before or after the notice): keeps no
    (True, True, False, True),          # said yes
])
def test_reports_are_on_unless_the_player_said_no_once_the_notice_was_shown(mp, tmp_path, monkeypatch, asked, answer,
                                                                             seen, sends):
    sent = Sent(monkeypatch)
    mp.reports, mp.reports_asked, mp.reports_seen = answer, asked, seen
    assert mp.reports_on() is sends and mp.view()['reports']['on'] is sends
    _log(tmp_path, monkeypatch, CRASH_LOG)
    mp.after_game('shadPS4.exe', 'play')
    assert [b['reason'] for b in sent.bodies] == (['crash'] if sends else [])


def test_the_notice_shown_is_remembered(mp):
    assert mp.notice_seen() == {'ok': True}
    assert mp.ctl.prefs['multiplayer']['reports_seen'] is True
    again = MC.MultiplayerCtl(mp.ctl)
    assert again.reports_seen is True and again.reports_on() is True and again.reports_asked is False


def test_a_crash_after_play_is_kept_reported_and_told(mp, tmp_path, monkeypatch):
    sent = Sent(monkeypatch)
    mp.reports, mp.reports_asked = True, True
    saves = ("[Kernel.Fs] <Info> fs.cpp:160 Mount: Mounted '/savedata0' -> "
             "'C:\\Users\\x\\shadPS4\\home\\1000\\savedata\\CUSA11126\\BEAGM0'\n")
    _log(tmp_path, monkeypatch, saves + CRASH_LOG)
    mp.after_game('shadPS4.exe', 'play', exit_code=3221225477)
    body = sent.bodies[0]
    assert body['reason'] == 'crash' and body['meta']['start'] == 'play' and body['meta']['exit_code'] == 3221225477
    assert body['meta']['saves'] == 'BEAGM0' and body['meta']['match'] is None
    kept = MC.gamelogs.entries()
    assert len(kept) == 1 and kept[0]['crashed'] and kept[0]['kind'] == 'memory error' and kept[0]['report'] == 'rid1'
    assert kept[0]['source'] == 'play' and kept[0]['saves'] == 'BEAGM0'
    assert mp.ctl.said[0] == ('NHL 19 crashed (memory error). Sending its log to the Overtime server...', 'bad')
    assert mp.ctl.said[-1] == ('NHL 19 crashed (memory error). Report sent: rid1. Post the id in our Discord if you '
                               'want an answer.', 'good')


def test_a_crash_report_carries_what_the_emulator_printed(mp, tmp_path, monkeypatch):
    """1.01, plan L6: on Linux and macOS a crash report and the first-run report carry the last game's emulator
    output (launch.output_path); nothing printed (Windows), no file in the report."""
    sent = Sent(monkeypatch)
    mp.reports, mp.reports_asked = True, True
    out = tmp_path / 'emulator-output.txt'
    monkeypatch.setattr(MC.launch, 'output_path', lambda: str(out))
    _log(tmp_path, monkeypatch, CRASH_LOG)
    mp.after_game('shadPS4.exe', 'play', exit_code=139)
    assert 'files' not in sent.bodies[0]
    out.write_bytes(b'terminate called after throwing an instance of std::out_of_range\n')
    _log(tmp_path, monkeypatch, CRASH_LOG + 'once more\n')
    mp.after_game('shadPS4.exe', 'play', exit_code=134)
    assert 'std::out_of_range' in sent.bodies[1]['files']['emulator-output.txt']
    seen = []
    monkeypatch.setattr(MC.crossplay, 'pool', lambda system=None: 'L')
    monkeypatch.setattr(MC.firstrun, 'run', lambda emu, game_dir, text, base, files=None: seen.append(files) or 'r')
    mp.first_run('shadPS4', 'game', CLEAN)
    assert seen == [{'emulator-output.txt': 'terminate called after throwing an instance of std::out_of_range\n'}]
    # L6 review: the reports run in the background; the next game may have started (and emptied the file) by then
    later = []
    monkeypatch.setattr(mp, '_run_report', later.append)
    _log(tmp_path, monkeypatch, CRASH_LOG + 'a third game\n')
    mp.after_game('shadPS4.exe', 'play', exit_code=134)
    out.write_bytes(b'the next game\n')
    later[0]()
    assert 'std::out_of_range' in sent.bodies[2]['files']['emulator-output.txt'] and 'next game' not in str(seen[-1])


def test_a_clean_game_after_play_is_kept_and_asks_the_server_nothing(mp, tmp_path, monkeypatch):
    sent = Sent(monkeypatch, answers=[(True, 16)])
    mp.reports, mp.reports_asked = True, True
    _log(tmp_path, monkeypatch, CLEAN)
    mp.after_game('shadPS4.exe', 'play', exit_code=0)
    assert sent.bodies == [] and sent.asks == []        # early-end reports are a lobby game's only
    assert [e['crashed'] for e in MC.gamelogs.entries()] == [False]
    assert getattr(mp.ctl, 'said', []) == []


def test_one_game_seen_by_both_watchers_is_handled_once(mp, tmp_path, monkeypatch):
    sent = Sent(monkeypatch)
    mp.reports, mp.reports_asked = True, True
    _log(tmp_path, monkeypatch, CRASH_LOG)
    mp.after_game('shadPS4.exe', 'play')
    mp.after_game('shadPS4.exe', 'lobby')
    assert [b['reason'] for b in sent.bodies] == ['crash'] and len(MC.gamelogs.entries()) == 1


class LobbyProc:
    """launch.start's process of a lobby game (1.02 C6): poll gives its exit code after `ended_at` looks, wait at once."""

    def __init__(self, code, ended_at=1):
        self.code, self.looks, self.ended_at = code, 0, ended_at

    def poll(self):
        self.looks += 1
        return self.code if self.looks > self.ended_at else None

    def wait(self, timeout=None):
        return self.code


def _lobby_game(mp, monkeypatch, tmp_path, log_text, proc, running=(True, False)):
    _log(tmp_path, monkeypatch, log_text)
    mp.reports, mp.reports_asked = True, True
    mp.game_proc = proc
    seq = list(running)
    mp.running = lambda: seq.pop(0) if seq else False
    mp._watch('shadPS4.exe', hooked=False)


def test_a_lobby_game_that_ends_with_a_crash_code_is_a_crash_without_a_fault_line(mp, tmp_path, monkeypatch):
    """1.02 C6: the 1.01 Threes lobby games (reports pcfq5nhtbs, ykudbhob5l, qco4jlfhbh) ended with no fault line."""
    sent = Sent(monkeypatch)
    _lobby_game(mp, monkeypatch, tmp_path, CLEAN, LobbyProc(3221226505))
    assert [b['reason'] for b in sent.bodies] == ['crash']
    assert sent.bodies[0]['meta']['exit_code'] == 3221226505 and sent.bodies[0]['meta']['start'] == 'lobby'
    kept = MC.gamelogs.entries()
    assert kept[0]['crashed'] and kept[0]['kind'] == 'emulator stopped itself' and kept[0]['exit_code'] == 3221226505
    assert mp.game_proc is None


def test_a_lobby_game_closed_normally_is_no_crash_whatever_its_log_had(mp, tmp_path, monkeypatch):
    sent = Sent(monkeypatch)
    _lobby_game(mp, monkeypatch, tmp_path, CRASH_LOG, LobbyProc(0))
    assert [b['reason'] for b in sent.bodies] == [] and [e['crashed'] for e in MC.gamelogs.entries()] == [False]


def test_a_launcher_that_ended_while_the_game_ran_gives_no_exit_code(mp, tmp_path, monkeypatch):
    """An AppImage that unpacks itself: launch.start's process ends at once and NHL 19 runs on under another one."""
    sent = Sent(monkeypatch)
    _lobby_game(mp, monkeypatch, tmp_path, CRASH_LOG, LobbyProc(0, ended_at=0), running=(True, True, False))
    assert [b['reason'] for b in sent.bodies] == ['crash']     # judged by its log alone
    assert sent.bodies[0]['meta']['exit_code'] is None


def test_a_lobby_game_without_a_process_is_judged_by_its_log(mp, tmp_path, monkeypatch):
    sent = Sent(monkeypatch)
    _lobby_game(mp, monkeypatch, tmp_path, CLEAN + CLEAN * 30, None)
    assert sent.bodies == [] and [e['crashed'] for e in MC.gamelogs.entries()] == [False]
    assert MC._exit_code(None) is None


def _played_lobby(mp):
    start_lobby(mp)
    mp.service.lobby['players'][0]['stage'] = 'matched'
    mp.poll_once()                                        # the match was on while the game ran


def test_a_lobby_whose_game_crashed_after_the_match_stays_to_start_it_again(mp, tmp_path, monkeypatch):
    """1.02 B2 (a tester: "the winner gets booted back to the overtime app and isnt able to return into the lobby"):
    the Ones game closed by itself after the result; the app left the lobby, so its player could not rejoin."""
    Sent(monkeypatch)
    _played_lobby(mp)
    _lobby_game(mp, monkeypatch, tmp_path, CLEAN, LobbyProc(3221226505))
    v = mp.view()
    assert v['lobby'] is not None and v['closed'] == '' and mp.token == 'secret-token'
    assert not any(c[0] == 'leave' for c in mp.service.calls)
    assert v['game']['phase'] == 'ended' and v['game']['note'] == MC.CRASHED_AFTER_GAME
    mp.lobby['state'] = 'matched'
    assert mp.view()['game']['again'] is True


def test_a_lobby_whose_game_closed_normally_after_the_match_still_closes(mp, tmp_path, monkeypatch):
    Sent(monkeypatch)
    _played_lobby(mp)
    _lobby_game(mp, monkeypatch, tmp_path, CRASH_LOG, LobbyProc(0))
    assert mp.view()['lobby'] is None and mp.view()['closed'] == MC.CLOSED_AFTER_GAME
    assert mp.service.calls[-1] == ('leave', 'K7M2Q', 'secret-token')


def test_after_game_says_whether_the_game_crashed(mp, tmp_path, monkeypatch):
    Sent(monkeypatch)
    mp.reports, mp.reports_asked = True, True
    _log(tmp_path, monkeypatch, CLEAN)
    assert mp.after_game('shadPS4.exe', 'lobby', exit_code=3221226505) is True
    assert mp.after_game('shadPS4.exe', 'lobby', exit_code=3221226505) is None     # the same end again: handled
    _log(tmp_path, monkeypatch, CLEAN)
    assert mp.after_game('shadPS4.exe', 'lobby', exit_code=0) is False
    assert mp.after_game('', 'lobby') is None


@pytest.mark.parametrize('proc', [LobbyProc(True), LobbyProc('0')])
def test_an_exit_code_that_is_not_a_number_is_none(proc):
    assert MC._exit_code(proc) is None


def test_a_crash_with_reports_off_is_kept_and_points_to_logs(mp, tmp_path, monkeypatch):
    sent = Sent(monkeypatch)
    mp.reports, mp.reports_asked = False, True
    _log(tmp_path, monkeypatch, CRASH_LOG)
    mp.after_game('shadPS4.exe', 'play')
    assert sent.bodies == []
    assert mp.ctl.said == [('NHL 19 crashed (memory error). Press Logs to send its log to Overtime.', 'bad')]
    assert MC.gamelogs.entries()[0]['report'] == ''


def test_a_crash_report_that_did_not_go_is_told_and_recorded(mp, tmp_path, monkeypatch):
    Sent(monkeypatch, send_error=CR.ReportError('Too many reports from this PC lately. Try again later.'))
    mp.reports, mp.reports_asked = True, True
    _log(tmp_path, monkeypatch, CRASH_LOG)
    mp.after_game('shadPS4.exe', 'play')
    assert mp.ctl.said[-1] == ('NHL 19 crashed (memory error). The report did not go: Too many reports from this PC '
                               'lately. Try again later. Press Logs to send it.', 'bad')
    assert MC.gamelogs.entries()[0]['error'].startswith('Too many reports')


def test_no_log_means_nothing_is_kept_or_sent(mp, tmp_path, monkeypatch):
    sent = Sent(monkeypatch)
    mp.reports, mp.reports_asked = True, True
    monkeypatch.setattr(MC.launch, 'log_path', lambda emu: str(tmp_path / 'missing.txt'))
    mp.after_game('shadPS4.exe', 'play')
    mp.after_game(None, 'play')
    assert sent.bodies == [] and MC.gamelogs.entries() == []


@pytest.mark.parametrize('asked, answer, seen, sends', [
    (False, False, True, True),         # never answered, the notice shown: on by default (1.01 review: it read .reports)
    (False, False, False, False),       # the notice not shown yet
    (True, False, True, False),         # said no
])
def test_the_linux_first_run_report_follows_reports_on(mp, monkeypatch, asked, answer, seen, sends):
    calls = []
    monkeypatch.setattr(MC.crossplay, 'pool', lambda system=None: 'L')
    monkeypatch.setattr(MC.firstrun, 'run', lambda emu, game_dir, text, base, files=None: calls.append(emu) or 'rid9')
    Sent(monkeypatch)
    mp.reports, mp.reports_asked, mp.reports_seen = answer, asked, seen
    mp.first_run('shadPS4.exe', 'game', CLEAN)
    assert calls == (['shadPS4.exe'] if sends else [])


def test_an_unexpected_error_in_a_crash_report_never_leaves_sending_on_the_help_bar(mp, tmp_path, monkeypatch):
    Sent(monkeypatch)
    blocks = []
    monkeypatch.setattr(MC.jobs, 'log_block', lambda err, step='': blocks.append(step))
    monkeypatch.setattr(mp, '_send_report', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('boom')))
    mp.reports, mp.reports_asked = True, True
    _log(tmp_path, monkeypatch, CRASH_LOG)
    mp.after_game('shadPS4.exe', 'play')
    assert blocks == ['Crash report']
    assert mp.ctl.said[-1] == ('NHL 19 crashed (memory error). The report did not go: RuntimeError. Press Logs to '
                               'send it.', 'bad')
    assert MC.gamelogs.entries()[0]['error'] == 'RuntimeError.'


def test_a_crash_of_no_known_kind_is_told_without_crash_twice(mp, tmp_path, monkeypatch):
    """1.01 review: the Help bar said "NHL 19 crashed (crash)."."""
    odd = '[Debug] <Critical> (main) Something nobody has seen before\n'
    assert MC.CR.crash_kind(odd) == 'crash'
    _log(tmp_path, monkeypatch, odd)
    mp.after_game('shadPS4.exe', 'play')                        # reports off: only told
    assert mp.ctl.said == [('NHL 19 crashed. Press Logs to send its log to Overtime.', 'bad')]
    mp._say_crash({'kind': 'memory error'}, 'failed', err='')   # no reason given: no ": ." (third review)
    assert mp.ctl.said[-1] == ('NHL 19 crashed (memory error). The report did not go. Press Logs to send it.', 'bad')


def test_an_unexpected_error_in_an_early_end_report_is_logged_as_that(mp, tmp_path, monkeypatch):
    """1.01 review: every unexpected error was logged as a "Crash report" one."""
    Sent(monkeypatch)
    blocks = []
    monkeypatch.setattr(MC.jobs, 'log_block', lambda err, step='': blocks.append(step))
    monkeypatch.setattr(mp, '_early_end', lambda ext: (_ for _ in ()).throw(RuntimeError('boom')))
    mp.reports, mp.reports_asked = True, True
    _log(tmp_path, monkeypatch, CLEAN)
    mp.after_game('shadPS4.exe', 'lobby')
    assert blocks == ['Early-end report'] and getattr(mp.ctl, 'said', []) == []


def test_a_restart_goes_on_when_the_emulator_cannot_be_named(mp, monkeypatch):
    """1.01 review: known_emulator() raising after the stop broke the lobby's restart."""
    blocks = []
    monkeypatch.setattr(MC.jobs, 'log_block', lambda err, step='': blocks.append(step))
    mp.stop_emulator = lambda: 'stopped'
    mp.running = lambda: False
    monkeypatch.setattr(mp.ctl.setup, 'known_emulator', lambda: (_ for _ in ()).throw(OSError('gone')))
    mp._restart_for_hook()
    assert blocks == ['Keeping the stopped game log']


def test_a_play_game_the_lobby_stops_is_kept_then_and_its_watch_adds_nothing(mp, tmp_path, monkeypatch):
    """1.01 review: Play's watch saw the lobby's restart as its game's end a few seconds later and kept the next
    game's log (or a second entry). Now the stopped game's log is kept at the stop, and that end is skipped."""
    sent = Sent(monkeypatch)
    mp.reports, mp.reports_asked = True, True
    mp.stop_emulator = lambda: 'stopped'
    mp.running = lambda: False
    _log(tmp_path, monkeypatch, CLEAN)                          # the game Play started
    mp._restart_for_hook()
    assert [e['source'] for e in MC.gamelogs.entries()] == ['restart']
    _log(tmp_path, monkeypatch, 'Run: Vulkan gpuId: 0\n')      # the lobby's start empties it
    mp.after_game('shadPS4.exe', 'play', exit_code=1)           # Play's watch, a moment later
    assert len(MC.gamelogs.entries()) == 1 and sent.bodies == [] and getattr(mp.ctl, 'said', []) == []
    mp.app_stopped -= MC.APP_STOP_WINDOW + 1                    # a Play game long after: an end of its own
    _log(tmp_path, monkeypatch, CRASH_LOG)
    mp.after_game('shadPS4.exe', 'play')
    assert [e['source'] for e in MC.gamelogs.entries()] == ['play', 'restart']
    assert [b['reason'] for b in sent.bodies] == ['crash']


def test_a_crash_whose_log_cannot_be_kept_still_tells_what_became_of_its_report(mp, tmp_path, monkeypatch):
    """1.01 cross-row review: a log copy that failed (a full disk) gave the report no entry, and the Help bar stayed
    on "Sending its log..." whether the report went or not."""
    sent = Sent(monkeypatch)
    mp.reports, mp.reports_asked = True, True
    monkeypatch.setattr(MC.gamelogs, 'keep', lambda *a, **k: (None, True))
    _log(tmp_path, monkeypatch, CRASH_LOG)
    mp.after_game('shadPS4.exe', 'play')
    assert [b['reason'] for b in sent.bodies] == ['crash']
    assert mp.ctl.said[0] == ('NHL 19 crashed. Sending its log to the Overtime server...', 'bad')
    assert mp.ctl.said[-1] == ('NHL 19 crashed. Report sent: rid1. Post the id in our Discord if you want an answer.',
                               'good')
    sent.send_error = MC.CR.ReportError('the server is busy')
    _log(tmp_path, monkeypatch, CRASH_LOG + 'again\n')
    mp.after_game('shadPS4.exe', 'play')
    assert mp.ctl.said[-1] == ('NHL 19 crashed. The report did not go: the server is busy. Press Logs to send it.',
                               'bad')


def test_a_crash_report_that_fails_before_or_after_it_went_tells_the_help_bar_so(mp, tmp_path, monkeypatch):
    """1.01 review of the cross-row fixes: a raise in the lobby match lookup left the Help bar on "Sending...", and a
    raise after the report went said it did not go."""
    sent = Sent(monkeypatch)
    blocks = []
    monkeypatch.setattr(MC.jobs, 'log_block', lambda err, step='': blocks.append(step))
    mp.reports, mp.reports_asked = True, True
    monkeypatch.setattr(mp, '_known_match', lambda: (_ for _ in ()).throw(KeyError('raw')))
    _log(tmp_path, monkeypatch, CRASH_LOG)
    mp.after_game('shadPS4.exe', 'lobby')
    assert sent.bodies == [] and blocks == ['Crash report']
    assert mp.ctl.said[-1] == ('NHL 19 crashed (memory error). The report did not go: KeyError. Press Logs to send it.',
                               'bad')
    monkeypatch.setattr(mp, '_known_match', lambda: None)
    monkeypatch.setattr(mp, '_report_done', lambda **k: (_ for _ in ()).throw(RuntimeError('late')))
    _log(tmp_path, monkeypatch, CRASH_LOG + 'again\n')
    mp.after_game('shadPS4.exe', 'lobby')
    assert [b['reason'] for b in sent.bodies] == ['crash'] and blocks[-1] == 'Crash report'
    assert mp.ctl.said[-1] == ('NHL 19 crashed (memory error). Report sent: rid1. Post the id in our Discord if you '
                               'want an answer.', 'good')
    assert MC.gamelogs.entries()[0]['report'] == 'rid1'


@pytest.mark.parametrize('stopped, still_running', [('failed', False), ('unsupported', False), ('stopped', True)])
def test_a_restart_that_did_not_stop_the_game_hides_none_of_its_end(mp, tmp_path, monkeypatch, stopped, still_running):
    """1.01 cross-row review: the stop's stamp was set before the stop and kept when it failed, so the game still
    running and closed (or crashed) within two minutes was skipped: no log kept, no report, nothing told."""
    sent = Sent(monkeypatch)
    mp.reports, mp.reports_asked = True, True
    mp.stop_emulator = lambda: stopped
    mp.running = lambda: still_running
    with pytest.raises(MC.gamesetup.SetupError):
        mp._restart_for_hook()
    _log(tmp_path, monkeypatch, CRASH_LOG)
    mp.after_game('shadPS4.exe', 'play', exit_code=1)
    assert [e['source'] for e in MC.gamelogs.entries()] == ['play']
    assert [b['reason'] for b in sent.bodies] == ['crash']


def test_the_first_run_report_never_carries_the_next_games_output(mp, tmp_path, monkeypatch):
    """1.01 cross-row review: a game that printed nothing passed "no output" as None, which first_run read as "not
    read yet" and read the file again in the background, after the next start may have filled it."""
    Sent(monkeypatch)
    mp.reports, mp.reports_asked = True, True
    out = tmp_path / 'emulator-output.txt'
    monkeypatch.setattr(MC.launch, 'output_path', lambda: str(out))
    seen = []
    monkeypatch.setattr(MC.crossplay, 'pool', lambda system=None: 'L')
    monkeypatch.setattr(MC.firstrun, 'run', lambda emu, game_dir, text, base, files=None: seen.append(files) or 'r')
    later = []
    monkeypatch.setattr(mp, '_run_report', later.append)
    _log(tmp_path, monkeypatch, CLEAN)
    mp.after_game('shadPS4.exe', 'play', exit_code=0)          # printed nothing
    out.write_bytes(b'the next game printed this\n')
    later[0]()
    assert seen == [None]
    mp.first_run('shadPS4.exe', 'game', CLEAN)                 # called on its own: reads the file now
    assert seen[-1] == {'emulator-output.txt': 'the next game printed this\n'}


# --- the connection readout over the game (0.83.0) -----------------------------------------------------------------
class RecordingHud:
    def __init__(self):
        self.calls = []

    def start(self):
        pass

    def __getattr__(self, name):
        return lambda *a: self.calls.append((name,) + a)


def test_the_servers_link_figures_go_to_the_corner_only_while_a_match_runs(mp):
    rec = RecordingHud()
    mp.hud_ok, mp.make_hud = (lambda: True), (lambda: rec)
    mp.code, mp.token = 'ABCDE', 'tok'
    mp.launched_for = ('ABCDE', 'tok')
    link = {'age': 0.3, 'ping': 52, 'loss_in': 0.0, 'loss_out': None, 'pktl': 0}
    mp.game = {'phase': 'hook'}
    mp._apply({'state': 'matched', 'you': 0, 'players': [], 'link': link})
    assert rec.calls == []                                   # not in the match yet
    mp.game = {'phase': 'running'}
    mp._apply({'state': 'matched', 'you': 0, 'players': []})
    assert rec.calls == []                                   # an older server sends no figures: nothing is drawn
    mp._apply({'state': 'matched', 'you': 0, 'players': [], 'link': link})
    assert rec.calls == [('link', link)]
    mp.show_hud = False                                      # the chat and card switch does not hide the readout
    mp._apply({'state': 'matched', 'you': 0, 'players': [], 'link': None})
    assert rec.calls[-1] == ('link', None)
    assert mp.set_link(False) == {'ok': True}
    assert rec.calls[-1] == ('link', None) and len(rec.calls) == 3
    mp._apply({'state': 'matched', 'you': 0, 'players': [], 'link': link})
    assert len(rec.calls) == 3                               # switched off: nothing more goes
    assert mp.view()['you']['hud']['link'] is False and mp.ctl.prefs['multiplayer']['link'] is False
    mp.set_link(True)
    mp._apply({'state': 'matched', 'you': 0, 'players': [], 'link': link})
    assert rec.calls[-1] == ('link', link)
    mp.game = {'phase': 'ended'}                              # the game stopped: the readout is taken away once
    mp._apply({'state': 'matched', 'you': 0, 'players': [], 'link': link})
    mp._apply({'state': 'matched', 'you': 0, 'players': [], 'link': link})
    assert rec.calls[-1] == ('link', None) and rec.calls[-2] == ('link', link)
    assert mp.ctl.prefs['multiplayer']['link'] is True and MC.MultiplayerCtl(mp.ctl).show_link is True



def test_a_server_chat_line_goes_over_the_game_once_with_no_match_running(mp):
    # 2026-11-18 refused-position pop-up: the server writes a lobby chat line with who = -1 (lobby.SERVER_WHO)
    rec = RecordingHud()
    mp.hud_ok, mp.make_hud = (lambda: True), (lambda: rec)
    mp.code, mp.token = 'ABCDE', 'tok'
    hello = {'n': 1, 'who': 1, 'name': 'Bo', 'text': 'hi'}
    told = {'n': 2, 'who': -1, 'name': 'Overtime', 'text': 'Ann: G on Home is taken by Bo. Back out, pick another position, then Play.'}
    mp._apply({'state': 'full', 'you': 0, 'players': [], 'chat': [hello]})
    assert rec.calls == []                                   # the first look only sets the mark
    mp._apply({'state': 'full', 'you': 0, 'players': [], 'chat': [hello, told]})
    assert rec.calls == [('chat', 'Overtime', told['text'])]  # no game running: still handed to the overlay
    mp._apply({'state': 'full', 'you': 0, 'players': [], 'chat': [hello, told]})
    assert len(rec.calls) == 1                               # once


def test_quick_phrase_hotkeys_send_nothing_while_chat_is_off(mp):
    sent = []
    mp._spawn = lambda fn, name: sent.append(name)
    mp.show_hud = False                                      # the HUD runs for the corner readout alone
    mp._hotkey(0)
    assert sent == []
    mp.show_hud = True
    mp._hotkey(0)
    assert sent == ['mp-say']


# --- CHEL lobbies (0.90.0) ----------------------------------------------------------------------------------------
@pytest.fixture
def chel_on(monkeypatch):
    monkeypatch.setattr(MC, 'CHEL_LOBBIES', True)       # 0.90.1 hides CHEL lobbies; these tests keep the code alive


def test_chel_lobbies_are_on_in_0_96():
    assert MC.CHEL_LOBBIES is True


def test_chel_lobbies_can_be_hidden_again(mp, monkeypatch):
    """The 0.90.1 switch still works: no CHEL host option, no CHEL rows in the public list, no joining one by code."""
    monkeypatch.setattr(MC, 'CHEL_LOBBIES', False)
    mp.set_name('iksperial')
    mp.set_ext('16349')
    assert 'not available' in mp.create_chel(RU.CHEL_DROPIN)['error'] and mp.service.calls == []
    mp.lobbies = [{'code': 'AAAAA', 'host': 'a', 'kind': 'chel', 'mode': RU.CHEL_DROPIN},
                  {'code': 'BBBBB', 'host': 'b', 'mode': RU.VERSUS}]
    v = mp.view()
    assert v['chel_modes'] == [] and [r['code'] for r in v['lobbies']] == ['BBBBB']
    assert mp.join('K7M2Q') == {'ok': True} and mp.service.join_chel is False


def test_joining_a_chel_lobby_by_code_says_not_yet_when_hidden(mp, monkeypatch):
    monkeypatch.setattr(MC, 'CHEL_LOBBIES', False)
    mp.set_name('iksperial')
    mp.set_ext('16349')
    def refuse(*a, **k):
        raise LC.LobbyRefused(409, 'this is a World of Chel lobby: update Overtime Roster to join it')
    mp.service.join = refuse
    assert mp.join('K7M2Q')['error'] == MC.NO_CHEL_JOIN


def start_chel(mp, split=True):
    mp.set_name('iksperial')
    mp.set_ext('16349')
    assert mp.create_chel(RU.CHEL_DROPIN, True, split) == {'ok': True}


@pytest.mark.usefixtures('chel_on')
def test_create_chel_sends_the_kind_mode_and_split(mp):
    start_chel(mp)
    assert mp.service.calls[0] == ('create', 'iksperial', 16349, True)
    assert mp.service.create_kw == {'mode': RU.CHEL_DROPIN, 'kind': 'chel', 'split': True}
    lv = mp.view()['lobby']
    assert lv['kind'] == 'chel' and lv['chel_mode'] == RU.CHEL_DROPIN and lv['split'] is True and lv['cap'] == 12
    assert lv['rules'] is None and lv['side_pick'] == {'edit': True, 'mine': 0}
    assert {m['mode'] for m in mp.view()['chel_modes']} == set(MC.CHEL_PICK) - {RU.CHEL_ONES}   # Ones: the server says
    assert RU.CHEL_PROAM not in MC.CHEL_PICK                                 # Pro-Am stays locked in the game


@pytest.mark.usefixtures('chel_on')
def test_create_chel_refuses_other_modes(mp):
    mp.set_name('iksperial')
    mp.set_ext('16349')
    assert 'World of Chel' in mp.create_chel(RU.VERSUS)['error']
    assert MC.CHEL_PICK == (RU.CHEL_DROPIN, RU.CHEL_DROPIN3, RU.CHEL_GM3ON3, RU.CHEL_ONES)
    assert set(MC.CHEL_PICK) - set(MC.CHEL_SPLIT) == {RU.CHEL_ONES}          # Ones has no Home and Away


@pytest.mark.parametrize('said', [None, False, 'yes'])
@pytest.mark.usefixtures('chel_on')
def test_ones_only_while_the_server_says_it_is_open(mp, said):
    """Ones is back (owner 2026-11-24) while the server's list says `ones` true: a server that says false, or one
    before v1.00.0 that says nothing, would take the lobby and the game would fail (game 69)."""
    mp.set_name('iksperial')
    mp.set_ext('16349')
    mp.service.ones = said
    mp._lobbies()
    assert RU.CHEL_ONES not in {m['mode'] for m in mp.view()['chel_modes']}
    assert mp.create_chel(RU.CHEL_ONES)['error'] == MC.ONES_CLOSED
    assert not any(c[0] == 'create' for c in mp.service.calls)


@pytest.mark.usefixtures('chel_on')
def test_a_ones_lobby_while_the_server_has_it_open(mp):
    mp.set_name('iksperial')
    mp.set_ext('16349')
    mp.service.ones = True
    mp._lobbies()
    assert {'mode': RU.CHEL_ONES, 'name': 'Ones', 'split': False} in mp.view()['chel_modes']
    assert mp.create_chel(RU.CHEL_ONES, True, True) == {'ok': True}
    assert mp.service.create_kw == {'mode': RU.CHEL_ONES, 'kind': 'chel', 'split': False}   # never split
    mp.service.ones = False
    mp._lobbies()                       # switched off meanwhile: the host cannot pick it again
    assert mp.set_mode(RU.CHEL_ONES)['error'] == MC.ONES_CLOSED


def _no_ones_two():
    return xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/', xmlpatch.EARLIER[9])    # 0.99.2's patch


def _broken():
    raise xmlpatch.PatchError('no patch')


@pytest.mark.parametrize('xml', [_no_ones_two, _broken])
@pytest.mark.usefixtures('chel_on')
def test_ones_only_with_the_ones_two_block_in_this_apps_patch(mp, xml):
    """Ones open on the server but this app's patch lacks the two-player block (or cannot be made): the lobby match takes
    the block from each player's own patch, so the game would fail the match with 21028. No tile, no create, no switch
    to Ones, no joining a listed Ones lobby."""
    mp.set_name('iksperial')
    mp.set_ext('16349')
    mp.ctl.setup._xml = xml
    mp.service.ones = True
    mp.service.public = [{'code': 'AB123', 'host': 'Bo', 'players': 1, 'age': 130, 'kind': 'chel',
                          'mode': RU.CHEL_ONES}]
    mp._lobbies()
    assert mp.ones_open and not mp.ones_patched
    assert RU.CHEL_ONES not in {m['mode'] for m in mp.view()['chel_modes']}
    assert mp.create_chel(RU.CHEL_ONES)['error'] == MC.ONES_UNPATCHED
    assert mp.join('ab123')['error'] == MC.ONES_UNPATCHED
    assert not any(c[0] in ('create', 'join') for c in mp.service.calls)
    assert mp.create_chel(RU.CHEL_DROPIN) == {'ok': True}
    assert mp.set_mode(RU.CHEL_ONES)['error'] == MC.ONES_UNPATCHED
    mp.ctl.setup._xml = lambda: xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/')
    mp._lobbies()                       # this version's patch: the tile is back
    assert {'mode': RU.CHEL_ONES, 'name': 'Ones', 'split': False} in mp.view()['chel_modes']


@pytest.mark.usefixtures('chel_on')
def test_a_server_before_0_90_says_it_has_no_chel_lobbies(mp):
    """The live 0.83.0 server answers a CHEL create with 422 'the game mode is versus, shootout or threes' (owner
    2026-11-11): the app says the server needs the update, not that the mode is wrong."""
    mp.set_name('iksperial')
    mp.set_ext('16349')
    def old(*a, **kw):
        raise MC.LC.LobbyRefused(422, 'the game mode is versus, shootout or threes')
    mp.service.create = old
    err = mp.create_chel(RU.CHEL_DROPIN)['error']
    assert '0.90.0' in err and 'Quick lobbies work' in err


@pytest.mark.usefixtures('chel_on')
def test_set_side_moves_me_and_refuses_junk(mp):
    start_chel(mp)
    assert mp.set_side(2) == {'ok': False}
    assert mp.set_side(1) == {'ok': True}
    assert mp.service.calls[-1] == ('side', 'K7M2Q', 'secret-token', 1)
    assert mp.view()['lobby']['side_pick']['mine'] == 1


@pytest.mark.usefixtures('chel_on')
def test_a_0_97_server_lets_an_unsplit_drop_in_lobby_pick_sides(mp):
    start_chel(mp, split=False)
    lv = mp.view()['lobby']
    assert lv['picks'] is False and lv['side_pick'] is None          # an older server: no picks
    mp.service.lobby['picks'] = True
    assert mp.set_side(1) == {'ok': True}
    lv = mp.view()['lobby']
    assert lv['picks'] is True and lv['split'] is False and lv['side_pick'] == {'edit': True, 'mine': 1}


@pytest.mark.usefixtures('chel_on')
def test_a_chel_lobby_takes_only_chel_modes(mp):
    start_chel(mp)
    assert 'World of Chel' in mp.set_mode(RU.SHOOTOUT)['error']


@pytest.mark.usefixtures('chel_on')
def test_a_chel_launch_serves_the_tile_and_never_presses_ready(mp, monkeypatch):
    good_checks(mp)
    rig = Rig(mp, monkeypatch)
    start_chel(mp)
    mp._launch_job()
    assert rig.events[0] == ('hook', {'until': 1000 + MC.HOOK_SECONDS, 'mode': 'chel', 'chel': 'chel_dropin'})
    assert [e for e in rig.events if e[0] == 'press'] == [('press', 'n'), ('press', 'n')]     # the title only
    assert rig.events[-1] == ('hook', None)
    assert mp.view()['game']['game'] == 'Drop-in 6s'


# --- team rows in the history (0.90.0) ----------------------------------------------------------------------------
def test_a_team_match_row_puts_my_side_first():
    from overtime_core import history as H
    from overtime_roster.app import history_view as HV
    m = {'id': 7, 'started': 0, 'mode': RU.CHEL_DROPIN, 'sides': 2,
         'players': [{'pid': 1, 'name': 'A', 'side': 0}, {'pid': 2, 'name': 'B', 'side': 0},
                     {'pid': 3, 'name': 'C', 'side': 1}],
         'claims': {1: {'for': 3, 'against': 2, 'source': 'game'}, 3: {'for': 2, 'against': 3, 'source': 'game'}}}
    m['result'] = H.resolve(m)
    assert m['result']['status'] == H.CONFIRMED
    row = HV.match_row(m, 3, 60)
    assert row['team'] is True and row['entry'] is None and row['mine'] is True
    assert row['sides'][0] == {'names': ['C'], 'score': 2, 'won': False, 'you': True, 'lines': []}   # 1.00.0: no WoC line
    assert row['sides'][1]['names'] == ['A', 'B'] and row['sides'][1]['won'] is True
    assert row['against'] == 'A, B'


class Proc:
    """A game process that runs for `polls` checks."""

    def __init__(self, polls):
        self.left = polls

    def poll(self):
        self.left -= 1
        return None if self.left >= 0 else 0


def test_a_match_the_game_found_itself_gets_the_corner_readout_too(mp):
    """0.90.2: a game started from Play (no lobby) polls the server's copy of its own link reports; figures go to the
    corner, an old (stale) figure or none hides it, a lobby's own poll takes over, and the game's end takes it away."""
    rec = RecordingHud()
    mp.hud_ok, mp.make_hud = (lambda: True), (lambda: rec)
    mp.set_ext('16349')
    fresh = {'age': 0.4, 'ping': 17, 'loss_in': 0.0, 'loss_out': 0.0, 'pktl': 0}
    answers = [None, fresh, fresh, {**fresh, 'age': MC.LINK_STALE + 5}, None, LC.LobbyDown('offline')]
    asked = []

    def link(ext):
        asked.append(ext)
        got = answers.pop(0) if answers else None
        if isinstance(got, Exception):
            raise got
        return got
    mp.service.link = link
    mp._open_link_loop(Proc(6))
    assert asked == [16349] * 6
    assert rec.calls == [('link', fresh), ('link', fresh), ('link', None)]   # menus: hidden once, not again and again
    rec.calls.clear()
    answers[:] = [fresh, fresh]
    mp._open_link_loop(Proc(1))
    assert rec.calls == [('link', fresh), ('link', None)]                      # the game ended: taken away
    rec.calls.clear()
    mp.code, mp.job = 'K7M2Q', RUNNING_JOB                                     # a lobby's own start: its poll shows it
    mp._open_link_loop(Proc(2))
    assert rec.calls == []


def test_the_open_play_watch_runs_one_at_a_time_also_without_the_readout(mp, monkeypatch):
    """1.01 O2: the watch also feeds the lag line, so it starts where the HUD cannot draw (it waited for the readout
    before) and starts the lag line over."""
    started = []
    monkeypatch.setattr(MC.threading, 'Thread', lambda **kw: type('T', (), {'start': lambda s: started.append(kw['name']),
                                                                           'is_alive': lambda s: True})())
    mp.peak_ping = 250
    mp.watch_open_link(Proc(1))                                                # this PC cannot draw the HUD
    mp.watch_open_link(Proc(1))
    assert started == ['mp-link'] and mp.peak_ping == 0                        # one at a time


def test_a_game_started_while_the_last_ones_watch_sleeps_gets_its_own(mp, monkeypatch):
    """1.01 O2 review: the watch sleeps LAG_POLL (10 s) between asks, so a game started within 10 s of the last one's
    end found it still alive and got none (no readout, no lag line). A watch whose game ended gives way; the old thread
    wakes, sees it was replaced and stops without asking or touching the corner; the new one hides what the old left."""
    made = []

    class T:
        def __init__(self, **kw):
            self.kw = kw
            made.append(self)

        def start(self):
            pass

        def is_alive(self):
            return True
    monkeypatch.setattr(MC.threading, 'Thread', T)

    class Ended:
        def poll(self):
            return 0

    class Runs:
        def poll(self):
            return None
    mp.watch_open_link(Ended())
    mp.watch_open_link(Runs())                     # the first game is over: the second gets its own watch
    assert len(made) == 2 and made[1].kw['args'][1] is True
    mp.watch_open_link(Runs())                     # its game still runs: one at a time
    assert len(made) == 2
    asked, hud = [], []
    mp.client = lambda: type('C', (), {'link': lambda s, ext: asked.append(ext) or {'ping': 300, 'age': 0}})()
    mp._hud_call = lambda *a, **k: hud.append(a)
    mp.sleep = lambda s: None
    mp.peak_ping = 0
    mp._open_link_loop(Proc(5))                    # the old watch waking up: replaced, so it stops at once
    assert asked == [] and hud == [] and mp.peak_ping == 0


def test_a_lobby_start_waits_for_no_patch(mp, monkeypatch):
    """A Patch (or Unpatch, or Update) holds the app's flag and writes the overlay and the patch file: the lobby start
    does not write the hook or start the game beside it; it says to wait instead."""
    good_checks(mp)
    rig = Rig(mp, monkeypatch)
    start_lobby(mp)
    mp.ctl.busy = 'Patching NHL 19...'
    mp._launch_job()
    assert 'hook' not in kinds(rig) and 'started' not in kinds(rig)
    assert mp.game['phase'] == 'failed' and 'patching nhl 19 is still running' in mp.game['note'].lower()
    assert mp.ctl.busy == 'Patching NHL 19...'          # the Patch's flag is left as it was


def test_a_lobby_start_lets_its_own_flag_go(mp, monkeypatch):
    good_checks(mp)
    rig = Rig(mp, monkeypatch)
    start_lobby(mp)
    mp._launch_job()
    assert kinds(rig)[:2] == ['hook', 'started'] and mp.ctl.busy is None


def test_the_online_start_comes_off_after_a_patch_that_ran_meanwhile(mp, monkeypatch):
    """The game closed and the player pressed Patch: the hook's removal waits for it, then takes the hook off."""
    import threading
    good_checks(mp)
    rig = Rig(mp, monkeypatch)
    start_lobby(mp)
    original = rig.set_menus
    patch_done = threading.Event()

    def set_menus(game_dir, launch_opts, running=None):
        if launch_opts is None:
            assert patch_done.is_set() and mp.ctl.busy == 'Taking the online start off...'
        original(game_dir, launch_opts, running)
    monkeypatch.setattr(MC.overlay, 'set_menus', set_menus)
    calls = []

    def sleep(s):
        calls.append(s)
        if mp.ctl.busy == 'Patching NHL 19...':
            mp.ctl.busy = None          # the Patch ends while the removal waits
            patch_done.set()
    mp.sleep = sleep
    watch = mp._watch

    def watched(*a, **kw):
        out = watch(*a, **kw)
        mp.ctl.busy = 'Patching NHL 19...'      # Patch pressed as the game closed
        return out
    monkeypatch.setattr(mp, '_watch', watched)
    mp._launch_job()
    assert kinds(rig)[-1] == 'hook' and rig.events[-1] == ('hook', None) and mp.ctl.busy is None


# --- 0.96.0: the host's countdown, the bench ------------------------------------------------------------------------
def countdown_lobby(mp):
    start_chel(mp, split=False)
    mp.service.lobby.update(countdowns=[60, 120, 180, 300], deadline_in=None)
    mp.poll_once()


def test_the_host_starts_and_cancels_the_countdown(mp):
    countdown_lobby(mp)
    lv = mp.view()['lobby']
    assert lv['countdown'] == {'left': None, 'lengths': [60, 120, 180, 300], 'edit': True}
    assert lv['path'] == ['World of Chel', 'Play', 'EASHL', 'Drop-in 6s'] and lv['bench'] is False and lv['wrong_mode'] is False
    assert mp.start_countdown(180) == {'ok': True}
    assert mp.service.calls[-1] == ('start', 'K7M2Q', 'secret-token', 180)
    assert mp.view()['lobby']['countdown']['left'] == 180
    assert mp.start_countdown(45) == {'ok': False}            # not a length the server takes
    assert mp.start_countdown(0) == {'ok': True} and mp.service.calls[-1][-1] == 0
    assert MC.MultiplayerCtl.CALLS['mp_start'] == 'start_countdown'


def test_an_old_server_says_it_has_no_countdown(mp):
    countdown_lobby(mp)
    def refuse(*a, **k):
        raise LC.LobbyRefused(404, 'not found')
    mp.service.start = refuse
    assert mp.start_countdown(60)['error'] == MC.OLD_SERVER_COUNTDOWN


def test_a_benched_player_does_not_start_the_game(mp, monkeypatch):
    countdown_lobby(mp)
    started = []
    monkeypatch.setattr(mp, '_start_job', lambda: started.append(1))
    mp.service.lobby.update(state='launching')
    mp.service.lobby['players'][0].update(bench=True, launch=False)
    mp.poll_once()
    assert started == [] and mp.view()['lobby']['bench'] is True
    assert 'next match' in mp.launch_now()['error']
    mp.service.lobby['players'][0].update(bench=False, launch=True)
    mp.poll_once()
    assert started == [1]


def test_a_wrong_mode_note_turns_into_the_banner(mp):
    countdown_lobby(mp)
    mp.service.lobby['waiting'] = 'Bo searched Drop-in Threes, but this lobby plays Drop-in 6s: back out'
    mp.poll_once()
    assert mp.view()['lobby']['wrong_mode'] is True


def test_next_round_with_the_game_on_does_not_start_it_again_later(mp, monkeypatch):
    countdown_lobby(mp)
    started = []
    monkeypatch.setattr(mp, '_start_job', lambda: started.append(1))

    class Alive:
        alive = True

        def is_alive(self):
            return self.alive
    mp.job = Alive()                                   # NHL 19 is on from the last round
    mp.service.lobby.update(state='launching')         # the next round launches
    mp.poll_once()
    assert started == [] and mp.launched_for == ('K7M2Q', 'secret-token')
    mp.job.alive = False                               # the player closes NHL 19 after the round
    mp.poll_once()
    assert started == []                               # not started once more by itself


def test_screen_texts_name_the_mode_and_flag_wrong_mode_and_stalls():
    from overtime_roster.app import multiplayer_ctl as M
    assert M._screen_view(None) is None and M._screen_view({'id': 'bogus'}) is None
    v = M._screen_view({'id': 'position', 'mode': 51, 'for': 5}, 'chel_dropin3')
    assert v == {'text': 'Drop-in 3s dressing room, position taken', 'tone': 'info', 'for': 5}
    v = M._screen_view({'id': 'searching', 'mode': 53, 'for': 5}, 'chel_gm3on3')
    assert v['tone'] == 'bad' and 'wrong mode' in v['text'] and 'Drop-in Threes' in v['text']
    assert M._screen_view({'id': 'ones', 'mode': None, 'for': 1}, 'chel_gm3on3')['tone'] == 'bad'
    assert M._screen_view({'id': 'ones', 'mode': None, 'for': 1}, 'chel_ones')['tone'] == 'info'
    v = M._screen_view({'id': 'chel', 'mode': None, 'for': 120}, 'chel_dropin3')
    assert v['tone'] == 'caution' and 'stuck?' in v['text'] and '2 min' in v['text']
    assert M._screen_view({'id': 'searching', 'mode': 51, 'for': 300}, 'chel_dropin3')['tone'] == 'good'
    assert M._screen_view({'id': 'closed', 'mode': None, 'for': 0})['text'] == 'game closed'


# --- 0.98.0: a drop-in CHEL lobby's match settings ----------------------------------------------------------------

@pytest.mark.usefixtures('chel_on')
def test_the_chel_card_has_drop_in_settings_only_from_a_server_that_serves_them(mp):
    start_chel(mp)
    assert mp.view()['lobby']['chel_rules'] is None                  # a 0.97.0 server: the card has no settings
    mp.service.lobby.update(chel_rules={}, chel_rules_on=True)
    mp._apply({**mp.service.lobby, 'you': 0})
    r = mp.view()['lobby']['chel_rules']
    assert r['on'] and r['can_edit'] and r['is_default'] and r['summary'] == 'Default settings'
    assert [row['key'] for row in r['rows']] == list(RU.CHEL_RULE_KEYS)
    period = r['rows'][0]
    assert period['value'] == '' and period['proven']                # owner: plain values as on the Versus card
    assert [o['label'] for o in period['options']] == ['3 min', '4 min', '5 min', '10 min', '15 min', '20 min']
    assert [o['value'] for o in period['options']] == ['3', '', '5', '10', '15', '20']   # 4 min: the game's own
    assert not any("Game's own" in o['label'] or '(default)' in o['label'] for row in r['rows'] for o in row['options'])
    assert not any(row['proven'] for row in r['rows'][1:])            # the card marks them not yet confirmed
    skill, style = r['rows'][1], r['rows'][2]                         # owner 2026-11-20: All-Star, Competitive by default
    assert (skill['key'], skill['value'], style['key'], style['value']) == ('skilllevel', '', 'gamestyle', '')
    assert [o['label'] for o in style['options']] == ['Arcade', 'Traditional', 'Competitive', 'Full sim']
    assert [o['value'] for o in style['options']] == ['0', '1', '', '3']
    assert [o['label'] for o in skill['options']] == ['Rookie', 'Semi-pro', 'Pro', 'All-Star', 'Superstar']
    assert [o['value'] for o in skill['options']] == ['0', '1', '2', '', '4']
    assert mp.set_chel_rule('periodlength', '10') == {'ok': True}
    assert mp.service.calls[-1] == ('settings', 'K7M2Q', 'secret-token', {'periodlength': '10'})
    r = mp.view()['lobby']['chel_rules']
    assert r['rows'][0]['value'] == '10' and r['summary'] == '10 min' and not r['is_default']
    assert 'error' in mp.set_chel_rule('leaguerules', '2')            # not a drop-in setting: never sent
    assert 'error' in mp.set_chel_rule('periodlength', '7')
    assert mp.service.calls[-1][3] == {'periodlength': '10'}
    assert mp.set_chel_rule('periodlength', '') == {'ok': True}
    assert mp.service.calls[-1][3] == {'periodlength': None}
    assert mp.reset_chel_rules() == {'ok': True}
    assert mp.service.calls[-1][3] == {k: None for k in RU.CHEL_RULE_KEYS}
    assert mp.view()['lobby']['chel_rules']['is_default']
    assert mp.view()['lobby']['rules'] is None                         # nothing of the Versus card, nothing baked
    assert mp._launch_rules() is None


def test_the_chel_settings_rows_for_a_guest_a_launch_and_a_mode_without_them():
    view = MC.MultiplayerCtl._chel_rules_view
    lobby = {'chel_rules': {'gamestyle': '3', 'junk': '1'}, 'chel_rules_on': True, 'state': 'open'}
    guest = view(lobby, False)
    assert not guest['can_edit'] and guest['summary'] == 'Full sim' and guest['rows'][2]['value'] == '3'
    assert view({**lobby, 'chel_rules': {'gamestyle': '2'}}, True)['rows'][2]['value'] == ''   # Competitive = the default
    assert not view({**lobby, 'state': 'launching'}, True)['can_edit']
    off = view({**lobby, 'chel_rules_on': False}, True)
    assert (off['on'], off['rows'], off['can_edit'], off['summary']) == (False, [], False, 'Default settings')


# --- 0.99.1: the CHEL lobby's created-player stat level --------------------------------------------------------------

@pytest.mark.usefixtures('chel_on')
def test_the_chel_host_picks_the_player_stats_and_they_ride_in_the_match_recipe(mp):
    start_chel(mp)
    s = mp.view()['lobby']['chel_stats']
    assert s['can_edit'] and [o['value'] for o in s['options']] == list(xmlpatch.CHEL_LEVELS)
    assert matchsetup.chel_level(mp.service.recipe) == '99'                       # create announces the host's own: 99
    assert mp.set_chel_stats('85') == {'ok': True}
    assert matchsetup.chel_level(mp.service.recipe) == '85'
    mp._apply({**mp.service.lobby, 'match': mp.service.recipe, 'match_setup': True, 'you': 0})
    s = mp.view()['lobby']['chel_stats']
    assert s['level'] == '85' and s['applied']
    assert 'error' in mp.set_chel_stats('42') and matchsetup.chel_level(mp.service.recipe) == '85'
    assert mp.set_chel_stats('stock') == {'ok': True} and matchsetup.chel_level(mp.service.recipe) == 'stock'
    mp._apply({**mp.service.lobby, 'match': mp.service.recipe, 'match_setup': True, 'state': 'launching', 'you': 0})
    assert not mp.view()['lobby']['chel_stats']['can_edit']
    assert 'error' in mp.set_chel_stats('90')                             # fixed once the game is starting


@pytest.mark.usefixtures('chel_on')
def test_a_guest_sees_the_hosts_player_stats_and_cannot_change_them(mp):
    start_chel(mp)
    recipe = matchsetup.recipe(mp.ctl.setup._xml(), chel_level='90')
    mp._apply({**mp.service.lobby, 'match': recipe, 'match_setup': True, 'you': 1})
    mp.me = 1
    s = mp.view()['lobby']['chel_stats']
    assert s['level'] == '90' and not s['can_edit']
    assert 'error' in mp.set_chel_stats('75')


def test_a_quick_lobby_has_no_player_stats(mp):
    mp.set_name('iksperial')
    mp.set_ext('16349')
    assert mp.create() == {'ok': True}
    assert mp.view()['lobby']['chel_stats'] is None


def test_the_host_picks_direct_p2p_and_the_view_shows_it_only_where_the_server_offers_it(mp):
    # 1.00.0 (owner: a toggle for players far from the server): 'server' by default, 'p2p' experimental
    def net(code, token, mode):
        mp.service._go('net', code, token, mode)
        mp.service.lobby = {**mp.service.lobby, 'net': mode}
        return {**mp.service.lobby, 'you': 0}
    mp.service.net = net
    start_lobby(mp)
    assert mp.view()['lobby']['net'] is None                 # a server before 1.00.0 says nothing
    mp.lobby = {**mp.service.lobby, 'net': 'server', 'p2p_open': False}
    assert mp.view()['lobby']['net'] is None                 # switched off on the server: no tile
    mp.service.lobby = mp.lobby = {**mp.service.lobby, 'net': 'server', 'p2p_open': True}
    assert mp.view()['lobby']['net'] == {'mode': 'server', 'edit': True, 'open': True}
    assert 'Pick' in mp.set_net('direct')['error']
    assert mp.set_net('p2p') == {'ok': True} and mp.service.calls[-1] == ('net', 'K7M2Q', 'secret-token', 'p2p')
    assert mp.view()['lobby']['net']['mode'] == 'p2p'
    mp.lobby = {**mp.lobby, 'p2p_open': False}                # closed after the pick: still shown, not offered
    assert mp.view()['lobby']['net'] == {'mode': 'p2p', 'edit': True, 'open': False}
    mp.lobby = {**mp.lobby, 'state': 'launching'}
    assert mp.view()['lobby']['net']['edit'] is False
    assert 'fixed' in mp.set_net('server')['error']
    mp.lobby, mp.me = {**mp.lobby, 'state': 'open'}, 1
    assert 'host' in mp.set_net('server')['error']


def test_off_windows_the_key_and_hud_switches_are_off_and_say_windows_only(mp, monkeypatch):
    """1.01 L7: off Windows the app cannot press keys in the game's window or draw over it; the switches flipped and
    did nothing. The slice says so (presses, hud.available) and the page disables them with "Windows only"."""
    monkeypatch.setattr(keypress.sys, 'platform', 'linux')
    mp.hud_ok = lambda: False
    you = mp.view()['you']
    assert you['presses'] is False and you['hud']['available'] is False
    assert keypress.press('x') is False
    slept, phases = [], []
    monkeypatch.setattr(mp, 'sleep', slept.append)
    monkeypatch.setattr(mp, '_phase', lambda *a, **k: phases.append((a, k)))
    mp._titles('emu')                                  # the card says "press it" at once, no 80 s of waits first
    assert mp.press_title and not mp._presses() and slept == [] and phases == [(('title',), {'manual': True})]
    monkeypatch.setattr(keypress.sys, 'platform', 'win32')
    assert mp.view()['you']['presses'] is True
    import pathlib
    page = (pathlib.Path(MC.__file__).parents[1] / 'web' / 'js' / 'tabs' / 'multiplayer.js').read_text(encoding='utf-8')
    assert 'disabled=${s.you.presses === false}' in page and "'Windows only: press" in page
    assert page.count('disabled=${!hud.available}') == 2
    assert "setup.online.firewall ? 'firewall (optional), ' : ''" in page


def test_the_roster_differ_note_names_the_matchs_roster_and_the_way_to_get_it():
    """1.01 O1: a pair on different rosters was told to "press Update on both PCs" (the Roster tab's roster update, which
    changes no online roster). The note now says whose roster the match plays and that opening Online Versus again
    gets it (the game downloads it at PLAY when its CRC is out of date)."""
    import pathlib
    import shutil
    import subprocess
    page = (pathlib.Path(MC.__file__).parents[1] / 'web' / 'js' / 'tabs' / 'multiplayer.js').read_text(encoding='utf-8')
    assert 'press Update' not in page and '${rosterDiffer(l)}' in page
    node = shutil.which('node')
    if not node:
        pytest.skip('no node here to run the page function')
    start = page.index('export function rosterDiffer')
    body = page[start:page.index('\nfunction Lobby', start)].replace('export ', '', 1)
    cases = [{'partner': 'Ann', 'roster_mode': {'mode': 'server'}},
             {'partner': 'Ann', 'host': True, 'roster_mode': {'mode': 'host'}},
             {'host_name': 'Bob', 'roster_mode': {'mode': 'host'}}, {}]
    script = body + '\nconsole.log(JSON.stringify(' + json.dumps(cases) + '.map(rosterDiffer)));'
    out = json.loads(subprocess.run([node, '-e', script], capture_output=True, text=True, check=True).stdout)
    assert out[0].startswith('You and Ann searched on different rosters. On both PCs, back out of Online Versus')
    assert out[0].endswith("downloads the Overtime server's online roster.")
    assert out[1].endswith('downloads your roster (sent at Ready).')
    assert out[2].startswith('You and your friend') and out[2].endswith("downloads Bob's roster (sent at Ready).")
    assert out[3].endswith("downloads the match's roster.")



def test_a_live_rink_drops_its_waiting_line_once_frames_come():
    """1.03 A5: a rink drawn before its first frames says "Waiting for the game"; the first draw with frames clears it
    (it stayed until the first goal when the rink's first flash state matched "no goal")."""
    import pathlib
    import shutil
    import subprocess
    node = shutil.which('node')
    if not node:
        pytest.skip('no node here to run the page function')
    page = (pathlib.Path(MC.__file__).parents[1] / 'web' / 'js' / 'tabs' / 'liverink.js').read_text(encoding='utf-8')
    assert "key: ''," not in page                       # the rink's first state is "nothing drawn", never "no goal"
    start = page.index('export function flashRink')
    body = page[start:page.index('\n}\n', start) + 3].replace('export ', '', 1)
    script = '\n'.join([
        'const GOAL_MS = 5000;', body,
        "const dom = {key: null, msg: {textContent: 'Waiting for the game'}, root: {classList: {toggle() {}}}, nets: []};",
        'flashRink(dom, [], 1000, false);',
        'const first = dom.msg.textContent;',
        "flashRink(dom, [{at: 900, side: 0, net: 1, team: 'PIT'}], 1000, false);",
        'console.log(JSON.stringify([first, dom.msg.textContent]));'])
    out = json.loads(subprocess.run([node, '-e', script], capture_output=True, text=True, check=True,
                                    encoding='utf-8').stdout)
    assert out == ['', 'Goal · PIT']


def test_a_live_row_calls_a_player_home_or_away_only_on_an_exact_team_tie():
    """1.03 step 2: the frames' score and shots are [home, away] while the match row lists me first, and live players
    rarely have a team yet. A row colours its players home/away (and shows a bare score) only when both team codes tie
    the frames' teams; otherwise the names stay as listed and the score names the teams. Period words as the rows say."""
    import pathlib
    import shutil
    import subprocess
    node = shutil.which('node')
    if not node:
        pytest.skip('no node here to run the page function')
    page = (pathlib.Path(MC.__file__).parents[1] / 'web' / 'js' / 'tabs' / 'liverink.js').read_text(encoding='utf-8')
    def fn(name):
        start = page.index('export function ' + name)
        return page[start:page.index('\n}\n', start) + 3].replace('export ', '', 1)
    me, them = {'name': 'Ann', 'you': True, 'team': 'MTL'}, {'name': 'Cy', 'team': 'TOR'}
    cases = [
        [{'players': [me, them]}, {'teams': ['TOR', 'MTL']}],          # I am away: swapped
        [{'players': [{**me, 'team': 'TOR'}, {**them, 'team': 'MTL'}]}, {'teams': ['TOR', 'MTL']}],   # I am home
        [{'players': [{'name': 'Ann'}, {'name': 'Cy'}]}, {'teams': ['TOR', 'MTL']}],   # no teams yet
        [{'players': [me, {**them, 'team': 'BOS'}]}, {'teams': ['TOR', 'MTL']}],       # one tie only
        [{'players': [me, them]}, None],
    ]
    script = '\n'.join([fn('liveSides'), fn('periodName'),
        'const cases = ' + json.dumps(cases) + ';',
        'console.log(JSON.stringify({sides: cases.map(([m, i]) => { const s = liveSides(m, i); '
        'return [s.tied, s.left && s.left.name, s.right && s.right.name]; }), '
        'periods: [0, 1, 2, 3, 4, 5, 2.5].map(periodName)}));'])
    out = json.loads(subprocess.run([node, '-e', script], capture_output=True, text=True, check=True,
                                    encoding='utf-8').stdout)
    assert out['sides'] == [[True, 'Cy', 'Ann'], [True, 'Ann', 'Cy'], [False, 'Ann', 'Cy'], [False, 'Ann', 'Cy'],
                            [False, 'Ann', 'Cy']]
    assert out['periods'] == ['', '1st', '2nd', '3rd', 'OT', '2OT', '']
    # one rink per row, big or small by a class; the frames poll asks only for the rows shown (LIVE_MAX)
    assert 'export const LIVE_MAX = 20;' in page and 'live.slice(0, LIVE_MAX)' in page
    assert "p.newest > 0" in page                     # a game with no frames yet does not pull the whole window again

def test_a_laggy_match_leaves_a_vpn_line_until_the_next_game(mp, monkeypatch):
    """1.01 O2: players on a VPN got no hint. The worst ping of the last game's match (the server's link figures, Play's
    or a lobby's) at NHL 19's own red (200 ms) or above puts one line on the tab; the next game starts it over."""
    assert mp.view()['lag'] is None
    for link in ({'ping': 120}, None, {'ping': True}, {'ping': 'x'}, {'age': 1}):
        mp._note_link(link)
    assert mp.view()['lag'] is None                    # under the red, or no figures
    mp._note_link({'ping': 240, 'age': 0.5})
    mp._note_link({'ping': 180})
    assert mp.view()['lag'] == {'ping': 240}
    mp._new_game_link()
    assert mp.view()['lag'] is None
    mp._note_link({'ping': MC.LAG_PING})
    assert mp.view()['lag'] == {'ping': 200}
    import pathlib
    page = (pathlib.Path(MC.__file__).parents[1] / 'web' / 'js' / 'tabs' / 'multiplayer.js').read_text(encoding='utf-8')
    assert '${s.lag && html`<div class="mp-note warn">${lagNote(s.lag)}</div>`}' in page
    assert 'up to ${lag.ping} ms ping' in page and 'turn it off for online games' in page


def test_the_lag_line_counts_play_games_without_the_readout_and_each_next_round(mp):
    """1.01 O2 review: a Play game with the corner off (or on Linux, no HUD) still notes its ping, slower and with no
    corner calls; an old figure (a match that ended) does not count; a Next round in the open game starts it over."""
    rec = RecordingHud()
    mp.hud_ok, mp.make_hud = (lambda: False), (lambda: rec)
    mp.set_ext('16349')
    gaps = []
    mp.sleep = gaps.append
    answers = [{'age': 0.5, 'ping': 260}, {'age': MC.LINK_STALE + 1, 'ping': 900}, None]
    mp.service.link = lambda ext: answers.pop(0) if answers else None
    mp._open_link_loop(Proc(3))
    assert gaps == [MC.LAG_POLL] * 3 and rec.calls == []
    assert mp.view()['lag'] == {'ping': 260}
    start_lobby(mp)
    mp._start_job = lambda: None
    mp.service.lobby['players'].append({'name': 'Bo', 'ready': True, 'launch': True, 'roster': 'same', 'stage': 'lobby'})
    mp.service.lobby.update(state='launching')
    mp.poll_once()
    assert mp.view()['lag'] is None                    # a new launch (here or a Next round in the open game)


def test_in_a_lobby_a_dns_failure_is_named_too(mp):
    """1.01 O3 review: the in-lobby poll said only "did not answer. Still trying." for a failed name lookup."""
    start_lobby(mp)
    for _ in range(2):                                    # the fake fails once per setting; the words come at two
        mp.service.fail = LC.LobbyDown('the lobby service did not answer (getaddrinfo failed)', name=True)
        mp.poll_once()
    assert mp.view()['error'] == MC.DNS_TEXT
    mp.poll_once()                                        # it answers again: the words go
    assert mp.view()['error'] == ''
    for _ in range(2):
        mp.service.fail = LC.LobbyDown('the lobby service did not answer (timed out)')
        mp.poll_once()
    assert mp.view()['error'] == 'The lobby service did not answer. Still trying.'


# --- 1.03 L1/L5: the live score of the player's own match rides on the lobby `state` ask -----------------------------
class FakeReader:
    made = []

    def __init__(self, pid, log_path, log=None, **kw):
        self.pid, self.log_path, self.closed, self.asked, self.stopped = pid, log_path, False, 0, ''
        self.value = {'score': [1, 0], 'period': 2, 'clock': 754, 'teams': ['BOS', 'TOR']}
        FakeReader.made.append(self)

    def snapshot(self):
        self.asked += 1
        return None if self.closed else self.value

    def close(self):
        self.closed = True
        self.stopped = self.stopped or 'closed'     # as livegame.Reader.close


@pytest.fixture
def live(mp, monkeypatch):
    FakeReader.made = []
    monkeypatch.setattr(MC.livegame, 'available', lambda: True)
    monkeypatch.setattr(MC.livegame, 'Reader', FakeReader)
    return FakeReader.made


def live_calls(mp):
    return [c for c in mp.service.calls if c[0] == 'state' and 'live' in c]


def test_the_lobby_game_gets_a_reader_and_its_score_goes_with_the_state_ask(mp, monkeypatch, live):
    good_checks(mp)
    rig = Rig(mp, monkeypatch)
    start_lobby(mp)
    seen = []

    def sleep(s):
        rig.events.append(('sleep', s))
        if s == MC.WATCH_POLL:          # while the game runs: the poller's turn
            mp.poll_once()
            seen.append(live_calls(mp))
    mp.sleep = sleep
    mp.service.lobby['players'][0]['stage'] = 'matched'
    mp.poll_once()                  # the lobby says matched before the watch's looks
    mp._launch_job()
    assert len(live) == 1 and live[0].pid == 1
    assert live[0].log_path == launch.log_path(mp.ctl.setup.known_emulator())
    sent = live_calls(mp)
    assert sent and sent[-1][3:] == ('live', {'score': [1, 0], 'period': 2, 'clock': 754, 'teams': ['BOS', 'TOR']})
    assert live[0].closed and mp.live_reader is None            # the game closed: the handle with it
    assert live[0].on_end == mp._send_box                       # leagues: its box score goes to the server at the end


def test_the_box_score_of_a_finished_match_goes_to_the_server(mp):
    sent = []
    mp.service.box = lambda e, box: sent.append((e, box)) or {'match': 7}
    mp._send_box({'score': [3, 2]}, [])                         # no ShadNet id yet: nothing goes
    mp.typed_ext = ext = 16349
    mp._send_box(None, ['side 0: the lines make 2 goals, the score 3'])     # not kept: nothing goes
    assert sent == []
    mp._send_box({'score': [3, 2]}, [])
    assert sent == [(ext, {'score': [3, 2]})]
    assert any('box score sent (match 7)' in x for x in mp.ctl.host.lines)

    def down(e, box):
        raise LC.LobbyDown('the lobby service did not answer')
    mp.service.box = down
    mp._send_box({'score': [3, 2]}, [])                         # never raises into the reader's thread
    assert any('box score not sent' in x for x in mp.ctl.host.lines)


def test_no_score_goes_before_the_lobby_says_matched(mp, live):
    start_lobby(mp)
    mp.live_reader, mp.live_for = FakeReader(1, 'log'), (mp.code, mp.token)
    mp.poll_once()
    mp.poll_once()
    assert live_calls(mp) == [] and mp.live_reader.asked == 0
    mp.service.lobby['players'][0]['stage'] = 'matched'
    mp.poll_once()                  # this answer says matched
    mp.poll_once()
    assert len(live_calls(mp)) == 1


def test_an_older_server_stops_the_reader(mp, live):
    start_lobby(mp)
    mp.service.live_ok = None
    mp.service.lobby['players'][0]['stage'] = 'matched'
    mp.poll_once()
    reader = mp.live_reader = FakeReader(1, 'log')
    mp.live_for = (mp.code, mp.token)
    mp.poll_once()
    assert reader.closed and mp.live_reader is None
    mp.poll_once()
    assert len(live_calls(mp)) == 1


def test_a_score_the_server_did_not_keep_does_not_stop_the_reader(mp, live):
    """live_ok False: this one report was not kept (the match not on the server's ice yet); the next one goes."""
    start_lobby(mp)
    mp.service.live_ok = False
    mp.service.lobby['players'][0]['stage'] = 'matched'
    mp.poll_once()
    reader = mp.live_reader = FakeReader(1, 'log')
    mp.live_for = (mp.code, mp.token)
    mp.poll_once()
    mp.poll_once()
    assert not reader.closed and len(live_calls(mp)) == 2


def test_a_reader_bug_stops_the_reader_not_the_state_ask(mp, live, monkeypatch):
    monkeypatch.setattr(MC.jobs, 'log_block', lambda err, what: None)
    start_lobby(mp)
    mp.service.lobby['players'][0]['stage'] = 'matched'
    mp.poll_once()
    reader = mp.live_reader = FakeReader(1, 'log')
    mp.live_for = (mp.code, mp.token)
    reader.snapshot = lambda: 1 / 0
    before = len(mp.service.calls)
    mp.poll_once()
    assert reader.closed and mp.live_reader is None and len(mp.service.calls) == before + 1


def test_switched_off_no_reader_is_made_and_a_running_one_closes(mp, monkeypatch, live):
    assert mp.share_live is True                            # on unless the player turns it off (L5)
    assert mp.view()['you']['hud']['live'] is True and mp.view()['you']['hud']['live_available'] is True
    assert MC.MultiplayerCtl.CALLS['mp_set_live'] == 'set_live'
    reader = mp.live_reader = FakeReader(1, 'log')
    mp.live_for = (mp.code, mp.token)
    assert mp.set_live(False) == {'ok': True}
    assert reader.closed and mp.live_reader is None and mp.ctl.prefs['multiplayer']['live'] is False
    good_checks(mp)
    Rig(mp, monkeypatch)
    start_lobby(mp)
    mp._launch_job()
    assert len(live) == 1                                   # only the one made by hand above
    assert MC.MultiplayerCtl(mp.ctl).share_live is False     # remembered


def test_column_one_folds_and_the_choice_is_remembered(mp):
    assert mp.view()['you']['hidden'] is False                  # shown at first
    assert MC.MultiplayerCtl.CALLS['mp_set_you_hidden'] == 'set_you_hidden'
    assert mp.set_you_hidden(True) == {'ok': True}
    assert mp.view()['you']['hidden'] is True and mp.ctl.prefs['multiplayer']['you_hidden'] is True
    assert MC.MultiplayerCtl(mp.ctl).you_hidden is True         # remembered: the window itself keeps no storage
    mp.set_you_hidden(0)
    assert MC.MultiplayerCtl(mp.ctl).view()['you']['hidden'] is False


def test_no_reader_off_windows(mp, monkeypatch, live):
    monkeypatch.setattr(MC.livegame, 'available', lambda: False)
    good_checks(mp)
    Rig(mp, monkeypatch)
    start_lobby(mp)
    mp._launch_job()
    assert live == [] and mp.view()['you']['hud']['live_available'] is False


def test_a_game_this_lobby_did_not_start_gets_no_reader(mp, monkeypatch, live):
    """A Next round in a game left open (hooked=False): no process of this start to read. Play's games never come here."""
    good_checks(mp)
    Rig(mp, monkeypatch, seq=(True, True, False))
    start_lobby(mp)
    mp._watch('emu', hooked=False)
    assert live == []


def test_no_score_goes_once_the_lobby_answer_is_no_longer_matched(mp, live):
    start_lobby(mp)
    mp.service.lobby['players'][0]['stage'] = 'matched'
    mp.poll_once()
    reader = mp.live_reader = FakeReader(1, 'log')
    mp.live_for = (mp.code, mp.token)
    mp.poll_once()
    assert len(live_calls(mp)) == 1
    mp.service.lobby['players'][0]['stage'] = 'lobby'
    mp.poll_once()                  # this answer says not matched
    asked = reader.asked
    mp.poll_once()
    assert len(live_calls(mp)) == 2 and reader.asked == asked


def test_a_reader_from_another_lobby_feeds_nothing(mp, live):
    start_lobby(mp)
    mp.service.lobby['players'][0]['stage'] = 'matched'
    mp.poll_once()
    reader = mp.live_reader = FakeReader(1, 'log')
    mp.live_for = ('OTHER', 'tok')
    mp.poll_once()
    mp.poll_once()
    assert live_calls(mp) == [] and reader.asked == 0


def test_a_reader_that_gave_up_is_let_go(mp, live):
    start_lobby(mp)
    mp.service.lobby['players'][0]['stage'] = 'matched'
    mp.poll_once()
    reader = mp.live_reader = FakeReader(1, 'log')
    mp.live_for = (mp.code, mp.token)
    reader.stopped = 'live score off: no live game data found'
    reader.value = None
    mp.poll_once()
    assert mp.live_reader is None and reader.closed and live_calls(mp) == []


# --- 1.03: live scores of games started from Play (a match the game found itself, no lobby) -------------------------
FRESH = {'age': 0.5, 'ping': 40}
GRACE_ASKS = int(MC.PLAY_LIVE_GRACE // MC.LINK_POLL) + 2     # link asks with no figures until a reader is let go


class PlayProc(Proc):
    pid = 4242


def play_rig(mp, monkeypatch, answers, kept=True):
    """The Play watch with a clock. answers: the server's link figures per ask, in order (None: none, the menus);
    kept: its live_ok (None: an older server that does not answer it). Returns the sleeps and the asks."""
    t = [0.0]
    gaps, asks = [], []
    mp.set_ext('16349')
    mp.now = lambda: t[0]

    def sleep(s):
        gaps.append(s)
        t[0] += s
    mp.sleep = sleep
    monkeypatch.setattr(MC.launch, 'log_path', lambda emu: f'{emu}.log')

    def link(ext):
        asks.append(None)
        return answers.pop(0) if answers else None

    def link_live(ext, value):
        asks.append(value)
        got = answers.pop(0) if answers else None
        return {'link': got, **({} if kept is None else {'live_ok': kept})}
    mp.service.link, mp.service.link_live = link, link_live
    return gaps, asks


def test_a_play_game_sends_its_live_score_while_its_match_is_on(mp, monkeypatch, live):
    """1.03 (owner: "what about the games not run from lobby ... Faceoff doesn't have lobbies it's all ingame"): a
    reader is made once the server has the game's link figures (a match is on), the score rides on the link ask every
    LINK_POLL, and the reader goes PLAY_LIVE_GRACE after the last figures (the match is over)."""
    answers = [None, FRESH, FRESH, FRESH] + [None] * GRACE_ASKS
    gaps, asks = play_rig(mp, monkeypatch, answers)
    mp._open_link_loop(PlayProc(len(answers)), emu='emu.exe')
    assert len(live) == 1 and (live[0].pid, live[0].log_path) == (4242, 'emu.exe.log')
    value = live[0].value
    assert asks[:4] == [None, None, value, value]       # the menus, then figures: the reader starts, then it reads
    assert gaps[:3] == [MC.LAG_POLL, MC.LAG_POLL, MC.LINK_POLL]     # quick asks while a reader runs (corner off)
    assert live[0].closed and mp.play_reader is None and gaps[-1] == MC.LAG_POLL


def test_each_match_of_a_play_game_gets_its_own_reader(mp, monkeypatch, live):
    """A Play session is many matches in one emulator run: the reader that was sized for one match goes with its match,
    and the next match's figures make a new one (a fresh scan)."""
    answers = [FRESH, FRESH] + [None] * GRACE_ASKS + [FRESH, FRESH]
    play_rig(mp, monkeypatch, answers)
    mp._open_link_loop(PlayProc(len(answers)), emu='emu.exe')
    assert len(live) == 2 and live[0].closed
    assert live[1].closed                               # the game closed: the second one with it


def test_a_play_reader_that_gave_up_is_not_made_again_in_that_match(mp, monkeypatch, live):
    """A reader that found nothing (six scans) or failed a read is not made again for the same match (each scan reads
    the guest heap); the next match gets one."""
    answers = [FRESH, FRESH, FRESH, FRESH] + [None] * GRACE_ASKS + [FRESH, FRESH]
    gaps, asks = play_rig(mp, monkeypatch, answers)
    real = MC.livegame.Reader

    def gives_up(*a, **kw):
        r = real(*a, **kw)
        if len(live) == 1:
            r.stopped = 'live score off: no live game data found'
        return r
    monkeypatch.setattr(MC.livegame, 'Reader', gives_up)
    mp._open_link_loop(PlayProc(len(answers)), emu='emu.exe')
    assert len(live) == 2 and live[0].closed


def test_an_older_server_gets_no_play_score_for_the_rest_of_the_game(mp, monkeypatch, live):
    answers = [FRESH, FRESH, FRESH] + [None] * GRACE_ASKS + [FRESH, FRESH]
    gaps, asks = play_rig(mp, monkeypatch, answers, kept=None)
    logged = []
    mp.ctl.host.log = logged.append
    mp._open_link_loop(PlayProc(len(answers)), emu='emu.exe')
    assert len(live) == 1 and live[0].closed
    assert len([a for a in asks if a is not None]) == 1
    assert any('takes no live scores' in line for line in logged)


def test_a_score_the_server_did_not_keep_does_not_stop_the_play_reader(mp, monkeypatch, live):
    answers = [FRESH, FRESH, FRESH, FRESH]
    gaps, asks = play_rig(mp, monkeypatch, answers, kept=False)
    mp._open_link_loop(PlayProc(len(answers)), emu='emu.exe')
    assert len(live) == 1 and len([a for a in asks if a is not None]) == 3


def test_the_switch_closes_a_play_reader_at_once_and_on_again_makes_one(mp, monkeypatch, live):
    answers = [FRESH] * 8
    gaps, asks = play_rig(mp, monkeypatch, answers)
    step = [0]
    sleep = mp.sleep

    def switching(s):
        step[0] += 1
        if step[0] == 3:
            mp.set_live(False)
        elif step[0] == 6:
            mp.set_live(True)
        sleep(s)
    mp.sleep = switching
    mp._open_link_loop(PlayProc(len(answers)), emu='emu.exe')
    assert len(live) == 2 and live[0].closed
    assert asks[2:5] == [None, None, None]              # off: no score went
    assert asks[-1] is not None


def test_a_play_reader_bug_stops_the_reader_not_the_link_ask(mp, monkeypatch, live):
    monkeypatch.setattr(MC.jobs, 'log_block', lambda err, what: None)
    answers = [FRESH] * 5
    gaps, asks = play_rig(mp, monkeypatch, answers)

    def boom():
        raise RuntimeError('a bug')
    real = MC.livegame.Reader

    def buggy(*a, **kw):
        r = real(*a, **kw)
        r.snapshot = boom
        return r
    monkeypatch.setattr(MC.livegame, 'Reader', buggy)
    mp._open_link_loop(PlayProc(len(answers)), emu='emu.exe')
    assert len(asks) == 5 and all(a is None for a in asks)
    assert len(live) == 1 and live[0].closed            # not made again in the same match


RUNNING_JOB = type('Job', (), {'is_alive': lambda s: True})()


@pytest.mark.parametrize('case', ['no emulator path', 'not Windows', 'switched off', 'in a lobby'])
def test_no_play_reader_without_what_it_needs(mp, monkeypatch, live, case):
    answers = [FRESH] * 3
    gaps, asks = play_rig(mp, monkeypatch, answers)
    emu = 'emu.exe'
    if case == 'no emulator path':
        emu = None
    elif case == 'not Windows':
        monkeypatch.setattr(MC.livegame, 'available', lambda: False)
    elif case == 'switched off':
        mp.set_live(False)
    else:
        mp.code, mp.job = 'K7M2Q', RUNNING_JOB          # a lobby's own start: its poll sends its score
    mp._open_link_loop(PlayProc(3), emu=emu)
    assert live == [] and all(a is None for a in asks) and gaps == [MC.LAG_POLL] * 3


def test_a_play_game_in_a_lobby_whose_start_failed_sends_its_live_score(mp, monkeypatch, live):
    """1.03.4 (live 2026-12-14): the lobby's start failed, the player started NHL 19 from Play and found the match
    in the game; the lobby runs no game, so the Play watch reads and sends the score (the live rink, the replay)."""
    answers = [FRESH] * 3
    gaps, asks = play_rig(mp, monkeypatch, answers)
    mp.code, mp.job = 'K7M2Q', None                     # in the lobby, its start job over (failed)
    mp._open_link_loop(PlayProc(3), emu='emu.exe')
    assert len(live) == 1 and any(a is not None for a in asks)


def test_a_replaced_play_watch_closes_its_reader(mp, monkeypatch, live):
    answers = [FRESH] * 4
    play_rig(mp, monkeypatch, answers)
    sleep = mp.sleep
    step = [0]

    def replaced(s):
        step[0] += 1
        if step[0] == 3:
            mp.open_link = object()                     # a newer game's watch took over
        sleep(s)
    mp.sleep = replaced
    mp._open_link_loop(PlayProc(4), emu='emu.exe')
    assert len(live) == 1 and live[0].closed


def test_the_play_start_hands_the_emulator_to_the_watch(mp, monkeypatch):
    made = []
    monkeypatch.setattr(MC.threading, 'Thread', lambda **kw: made.append(kw) or type('T', (), {
        'start': lambda s: None, 'is_alive': lambda s: True})())
    mp.watch_open_link(PlayProc(1), 'emu.exe')
    assert made[0]['args'][2] == 'emu.exe'      # patch_ctl.play's side: test_setup_controller


def test_a_watch_replaced_during_its_ask_makes_no_reader_and_leaves_the_new_ones(mp, monkeypatch, live):
    """Review of 05f98a6: the old watch can be inside its link ask when a new game's watch replaces it; it must not make
    a reader then (it would take the new watch's place and close the new watch's reader)."""
    answers = [FRESH, FRESH]
    play_rig(mp, monkeypatch, answers)
    newer = FakeReader(99, 'new.log')
    link = mp.service.link

    def replaced_meanwhile(ext):
        mp.open_link, mp.play_reader = object(), newer          # the new game's watch, with its reader
        return link(ext)
    mp.service.link = replaced_meanwhile
    mp._open_link_loop(PlayProc(2), emu='emu.exe')
    assert live == [newer] and not newer.closed and mp.play_reader is newer


def test_the_switch_going_off_while_a_play_reader_is_made_closes_it(mp, monkeypatch, live):
    """Review of 05f98a6: set_live(False) between the share check and the reader taking its place found nothing to
    close; the reader lived on until its match was over."""
    answers = [FRESH, FRESH, FRESH]
    gaps, asks = play_rig(mp, monkeypatch, answers)

    def made_while_switched_off(*a, **kw):
        r = FakeReader(*a, **kw)
        mp.set_live(False)                                      # the UI thread, meanwhile
        return r
    monkeypatch.setattr(MC.livegame, 'Reader', made_while_switched_off)
    link, seen = mp.service.link, []

    def link_noting(ext):
        seen.append((live[0].closed, mp.play_reader) if live else None)
        return link(ext)
    mp.service.link = link_noting
    mp._open_link_loop(PlayProc(3), emu='emu.exe')
    assert len(live) == 1 and seen[1:] == [(True, None), (True, None)]     # closed at once, not at the game's end
    assert all(a is None for a in asks)


# --- 1.03 A: the moving rink's frames (replayup / replaylocal through the controller) ----------------------------------
def _frames_store(mp, monkeypatch, t):
    import overtime_roster.app.replayup as RUP
    mp.now = lambda: t[0]
    mp.replay_store = {'url': 'https://store.example:42273', 'pin': 'ab' * 32}
    monkeypatch.setattr(mp, '_live_wanted', lambda playing: True)
    calls = []
    answer = {'now': 5000, 'matches': {
        '4242': {'period': 1, 'clock': 900, 'score': [1, 0], 'teams': ['NJD', 'TOR'],
                 'puck': [[1000, 1, 2], [900, 3, 4], [1100, 500, 2]], 'skaters': [[1000, [1, 2], [3, 4]]]},
        'x': {'puck': []}, '9': 'junk'}}

    def fetch(url, pin, since, ids, timeout=None):
        calls.append((url, pin, since, ids))
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(RUP, 'fetch_live', fetch)
    return calls


def test_live_frames_are_rate_limited_gated_and_rechecked(mp, monkeypatch):
    t = [100.0]
    calls = _frames_store(mp, monkeypatch, t)
    got = mp.live_frames(1000, [4242])
    assert got['ok'] is True and got['now'] == 5000
    assert got['matches'] == {'4242': {'period': 1, 'clock': 900, 'score': [1, 0], 'teams': ['NJD', 'TOR'],
                                       'puck': [[1000, 1, 2]], 'skaters': [[1000, [1, 2], [3, 4]]]}}
    assert calls == [('https://store.example:42273', 'ab' * 32, 1000, [4242])]
    assert mp.live_frames(1000, [4242]) == {'ok': False, 'early': True}          # inside 0.8 s: no ask
    t[0] = 100.9
    assert mp.live_frames(1000, [4242])['ok'] is True and len(calls) == 2


def test_live_shots_reach_the_page_and_bad_shots_drop_alone(mp, monkeypatch):
    import overtime_roster.app.replayup as RUP
    t = [100.0]
    _frames_store(mp, monkeypatch, t)
    monkeypatch.setattr(RUP, 'fetch_live', lambda *a, **k: {'now': 5000, 'matches': {
        '1': {'score': [1, 0], 'shots': [12, 9], 'puck': []}, '2': {'score': [2, 2], 'shots': [12, 900], 'puck': []}}})
    got = mp.live_frames(1000, [1, 2])['matches']
    assert got['1']['shots'] == [12, 9]
    assert got['2']['score'] == [2, 2] and 'shots' not in got['2']        # the score stays, only the shots go


def test_live_frames_say_no_when_not_wanted_or_not_asked_right(mp, monkeypatch):
    import overtime_roster.app.replayup as RUP
    t = [10.0]
    calls = _frames_store(mp, monkeypatch, t)
    monkeypatch.setattr(mp, '_live_wanted', lambda playing: False)
    assert mp.live_frames(1000, [4242]) == {'ok': False}
    assert calls == []
    monkeypatch.setattr(mp, '_live_wanted', lambda playing: True)
    t[0] = 20.0
    assert mp.live_frames(-1, [4242]) == {'ok': False}
    t[0] = 30.0
    assert mp.live_frames(1, ['x', True, 0]) == {'ok': False}
    t[0] = 40.0
    mp.replay_store = None
    assert mp.live_frames(1, [4242]) == {'ok': False}
    t[0] = 50.0
    mp.replay_store = {'url': 'https://store.example:42273', 'pin': 'ab' * 32}
    monkeypatch.setattr(RUP, 'fetch_live', lambda *a, **k: (_ for _ in ()).throw(OSError('down')))
    assert mp.live_frames(1, [4242]) == {'ok': False}
    t[0] = 60.0
    monkeypatch.setattr(RUP, 'fetch_live', lambda *a, **k: ['not', 'a', 'dict'])
    assert mp.live_frames(1, [4242]) == {'ok': False}


def test_the_store_pin_is_remembered_only_when_it_is_checked(mp):
    mp._store_remember({'url': 'https://s.example:42273', 'pin': 'AB' * 32})
    assert mp.replay_store == {'url': 'https://s.example:42273', 'pin': 'ab' * 32}
    mp._store_remember({'url': 'http://s.example', 'pin': 'ab' * 32})
    assert mp.replay_store is None
    mp._store_remember({'url': 'https://s.example', 'pin': 'nope'})
    assert mp.replay_store is None


def test_a_ticket_starts_one_uploader_and_its_end_stops_it(mp, monkeypatch):
    import overtime_roster.app.replayup as RUP
    monkeypatch.setattr(RUP, 'pinned_call', lambda *a, **k: (_ for _ in ()).throw(OSError('no store in this test')))
    ticket = {'url': 'https://127.0.0.1:9', 'pin': 'ab' * 32, 'match': 4242, 'side': 0, 'exp': 10 ** 10,
              'sig': 'sig-1'}
    mp.share_live = True
    mp.attach_frame_source(RUP.FakeSource())
    mp._replay_ticket(ticket)
    up = mp.uploader
    assert up is not None and up.match == 4242 and up.alive()
    mp._replay_ticket(dict(ticket))                     # the same ticket keeps the running upload
    assert mp.uploader is up
    mp._replay_ticket(None)                             # the match is over: no ticket, no upload
    assert mp.uploader is None and not up.alive()
    mp._replay_ticket({'url': 'http://nope', 'match': 1})   # a bad ticket is ignored
    assert mp.uploader is None
    mp.share_live = False
    mp._replay_ticket(ticket)                            # sharing off: nothing starts
    assert mp.uploader is None
    mp.share_live = True
    mp.attach_frame_source(None)                        # no source (today): dormant
    assert mp.uploader is None
    mp._replay_ticket(ticket)
    assert mp.uploader is None



def test_a_store_refusal_holds_that_match_and_seat_until_the_match_ends(mp, monkeypatch):
    """A 403/413 (or a wrong certificate) is final for that match and seat: the next answer's fresh ticket does not
    start a new upload every poll; a different seat, or the next match (after an answer with no ticket), does."""
    import time as _time
    import overtime_roster.app.replayup as RUP
    monkeypatch.setattr(RUP, 'pinned_call', lambda *a, **k: (403, b''))
    ticket = {'url': 'https://127.0.0.1:9', 'pin': 'ab' * 32, 'match': 4242, 'side': 0, 'exp': 10 ** 10, 'sig': 'a'}
    mp.share_live = True
    mp.attach_frame_source(RUP.FakeSource([{'puck': [[1000, 1, 2]], 'skaters': []}] * 50))
    mp._replay_ticket(ticket)
    up = mp.uploader
    deadline = _time.monotonic() + 5
    while up.alive() and _time.monotonic() < deadline:
        _time.sleep(0.01)
    assert up.reason == 'refused 403'
    mp._replay_ticket(dict(ticket, exp=10 ** 10 + 60, sig='b'))   # the same match and seat: held, no new upload
    assert mp.uploader is None and mp.replay_held == ('https://127.0.0.1:9', 4242, 0)
    mp._replay_ticket(dict(ticket, sig='c'))
    assert mp.uploader is None and mp.replay_held is not None
    mp._replay_ticket(None)                                         # the match is over: the hold goes with it
    assert mp.uploader is None and mp.replay_held is None
    mp._replay_ticket(dict(ticket, match=4243, sig='d'))            # the next match: a new upload
    assert mp.uploader is not None and mp.uploader is not up and mp.uploader.match == 4243
    mp._replay_ticket(None)



def test_a_held_match_stops_the_own_sampler_too(mp, monkeypatch):
    """Held is "no source": the sampler this app made for the refused upload stops (nothing reads its tap)."""
    import time as _time
    import overtime_roster.app.livegame as LG
    import overtime_roster.app.replayup as RUP
    monkeypatch.setattr(RUP, 'pinned_call', lambda *a, **k: (413, b''))
    made = []

    class FakeSampler:
        def __init__(self, reader, log=None):
            self.reader, self.stopped = reader, ''
            made.append(self)

        def start(self):
            return self

        def tap(self):
            return RUP.FakeSource([{'puck': [[1000, 1, 2]], 'skaters': []}] * 50)

        def stop(self, why='closed'):
            self.stopped = why

    class R:
        stopped = ''

    monkeypatch.setattr(LG, 'Sampler', FakeSampler)
    monkeypatch.setattr(LG, 'available', lambda: True)
    mp.share_live, mp.live_reader = True, R()
    ticket = {'url': 'https://127.0.0.1:9', 'pin': 'ab' * 32, 'match': 9, 'side': 1, 'exp': 10 ** 10, 'sig': 'a'}
    mp._replay_ticket(ticket)
    up = mp.uploader
    deadline = _time.monotonic() + 5
    while up.alive() and _time.monotonic() < deadline:
        _time.sleep(0.01)
    assert up.reason == 'refused 413' and not made[0].stopped
    mp._replay_ticket(dict(ticket, sig='b'))
    assert mp.uploader is None and made[0].stopped and mp.own_sampler is None and len(made) == 1
    mp._replay_ticket(dict(ticket, sig='c'))                        # still held: no new sampler either
    assert len(made) == 1 and mp.uploader is None


def test_every_play_link_answer_feeds_the_uploader_so_one_without_a_ticket_stops_it(mp, monkeypatch, live):
    """Both Play asks hand their ticket, or None, to the uploader: the in-match link_live ask always, the menus' link
    ask once the match's reader is gone (a pause, where the reader stays, keeps the upload). An answer without a
    ticket after the match stops the upload on either path."""
    answers = [None, FRESH, FRESH] + [None] * GRACE_ASKS
    gaps, asks = play_rig(mp, monkeypatch, answers)
    calls = []
    monkeypatch.setattr(mp, '_replay_ticket', lambda t: calls.append(t))
    mp._open_link_loop(PlayProc(len(answers)), emu='emu.exe')
    assert len(calls) == len(asks) and all(c is None for c in calls)
    assert asks[-1] is None and calls[-1] is None       # the last ask is a menus link ask: it stopped the upload


def test_a_lobby_answer_without_a_ticket_stops_the_upload(mp, monkeypatch):
    """The lobby path: every state answer goes through _apply, which hands its replay_ticket (or None) on."""
    calls = []
    monkeypatch.setattr(mp, '_replay_ticket', lambda t: calls.append(t))
    mp.code, mp.token = 'ABCD', 'tok'
    mp._apply({'you': 0, 'players': [], 'replay_ticket': {'match': 1}})
    mp._apply({'you': 0, 'players': []})
    assert calls == [{'match': 1}, None]


def test_a_ticket_with_no_attached_source_samples_the_read_game_and_its_end_stops_the_sampler(mp, monkeypatch):
    import overtime_roster.app.livegame as LG
    import overtime_roster.app.replayup as RUP
    monkeypatch.setattr(RUP, 'pinned_call', lambda *a, **k: (_ for _ in ()).throw(OSError('no store in this test')))
    made = []

    class FakeSampler:
        def __init__(self, reader, log=None):
            self.reader, self.stopped = reader, ''
            made.append(self)

        def start(self):
            return self

        def tap(self):
            return RUP.FakeSource()

        def stop(self, why='closed'):
            self.stopped = why

    class R:
        stopped = ''

    monkeypatch.setattr(LG, 'Sampler', FakeSampler)
    monkeypatch.setattr(LG, 'available', lambda: True)
    ticket = {'url': 'https://127.0.0.1:9', 'pin': 'ab' * 32, 'match': 7, 'side': 1, 'exp': 10 ** 10, 'sig': 'a'}
    mp.share_live = True
    mp._replay_ticket(ticket)
    assert mp.uploader is None and not made              # no reader: no positions, no upload
    mp.live_reader = R()
    mp._replay_ticket(ticket)
    up = mp.uploader
    assert up is not None and len(made) == 1 and made[0].reader is mp.live_reader
    mp._replay_ticket(dict(ticket, exp=10 ** 10 + 60, sig='b'))     # the next answer's fresh ticket: the same upload
    assert mp.uploader is up and len(made) == 1
    mp.live_reader = R()                                 # a new reader (the next match): a new sampler, a new upload
    mp._replay_ticket(dict(ticket, sig='c'))
    assert len(made) == 2 and made[0].stopped and mp.uploader is not up
    mp._replay_ticket(None)
    assert mp.uploader is None and made[1].stopped and mp.own_sampler is None


def test_offline_games_are_recorded_while_the_switch_is_on(mp, monkeypatch, tmp_path):
    import overtime_roster.app.gamerec as GR
    import overtime_roster.app.livegame as LG
    from overtime_roster.app import launch
    made = []

    class FakeLocal:
        def __init__(self, pid, log_path, folder, log=None):
            self.polls, self.closed, self.held = [], False, False
            made.append(self)

        def poll(self, online=False):
            self.polls.append(online)

        def close(self):
            self.closed = True

    class Proc:
        pid = 5

    monkeypatch.setattr(GR, 'LocalGame', FakeLocal)
    monkeypatch.setattr(LG, 'available', lambda: True)
    monkeypatch.setattr(launch, 'log_path', lambda emu: 'shad_log.txt')
    mp.replay_dir = str(tmp_path)
    assert MC.MultiplayerCtl(mp.ctl).record_local is True     # on by default
    mp.record_local = True
    local = mp._play_local(None, Proc(), object(), online=False)
    local = mp._play_local(local, Proc(), object(), online=True)
    assert len(made) == 1 and made[0].polls == [False, True]
    mp.set_record(False)
    assert mp._play_local(local, Proc(), object(), online=False) is None and made[0].closed
    mp.set_record(True)
    monkeypatch.setattr(LG, 'available', lambda: False)  # not Windows: nothing
    assert mp._play_local(None, Proc(), object(), online=False) is None and len(made) == 1


def test_the_play_watch_shows_its_offline_recording_to_the_live_view(mp, monkeypatch, tmp_path):
    """U7: the Live view looks at the Play watch's offline recording while it runs, and not after."""
    import overtime_roster.app.gamerec as GR
    import overtime_roster.app.livegame as LG
    from overtime_roster.app import launch

    class FakeLocal:
        def __init__(self, pid, log_path, folder, log=None):
            self.held, self.sampler = False, None

        def poll(self, online=False):
            pass

        def close(self):
            pass

    class Proc:
        pid = 5

    monkeypatch.setattr(GR, 'LocalGame', FakeLocal)
    monkeypatch.setattr(LG, 'available', lambda: True)
    monkeypatch.setattr(launch, 'log_path', lambda emu: 'shad_log.txt')
    mp.replay_dir = str(tmp_path)
    mp.record_local = True
    local = mp._play_local(None, Proc(), object(), online=False)
    assert mp.local_game is local
    mp.set_record(False)
    assert mp._play_local(local, Proc(), object(), online=False) is None and mp.local_game is None


def test_closing_the_app_writes_the_offline_game_being_recorded(mp):
    """Owner 2026-12-13: a game played, the app closed, no replay. The window's close ends the recording first."""
    from overtime_roster.window import main as WM
    closed = []

    class Game:
        sampler = None

        def close(self):
            closed.append(self)
    game = Game()
    mp.local_game = game
    WM.finish_recording(type('Ctl', (), {'parts': {'multiplayer': mp}})())
    assert closed == [game] and mp.local_game is None
    WM.finish_recording(type('Ctl', (), {'parts': {'multiplayer': mp}})())     # nothing on: nothing to do
    WM.finish_recording(None)
    assert closed == [game]


class FakeLiveSampler:
    def __init__(self):
        self.on, self.stopped, self.taps, self.rows = True, '', [], {'puck': [], 'skaters': []}
        self.meta_value = {'teams': ['TBL', 'PIT'], 'period': 1, 'clock': 1125, 'score': [0, 0], 'junk': 1}

    def live(self):
        return self.on

    def tap(self):
        sampler = self

        class Tap:
            def frames(self):
                got, sampler.rows = sampler.rows, {'puck': [], 'skaters': []}
                return got
        t = Tap()
        self.taps.append(t)
        return t

    def untap(self, t):
        self.taps.remove(t)

    def meta(self):
        return self.meta_value


def test_the_live_view_reads_the_offline_game_on_this_pc_only(mp):
    """U7 (owner 2026-12-13: "show live offline game so i know it works"): mp_local_live gives the offline game's
    frames in the shape of a live match; one tap, untapped when the game is off; nothing asked of a server."""
    class Game:
        sampler = None
    assert mp.local_live() == {'ok': True, 'on': False}            # no Play watch recording
    game, sampler = Game(), FakeLiveSampler()
    mp.local_game = game
    assert mp.local_live() == {'ok': True, 'on': False}            # the run's reader has not found a game yet
    game.sampler = sampler
    mp.now = lambda: 1765050420.0
    sampler.rows = {'puck': [[1765050419000, 10, -20], [1765050419500, 12, -18], [1765050419600, 'x', 1]],
                    'skaters': [[1765050419000, [1, 2, 3, 4], [5, 6]]]}
    sampler.meta_value = dict(sampler.meta_value, hits=[3, 1], attack=[0, 175], pim=[120, -1])   # U8
    got = mp.local_live()
    assert got['ok'] is True and got['on'] is True and got['now'] == 1765050420000
    m = got['match']
    assert m['teams'] == ['TBL', 'PIT'] and m['score'] == [0, 0] and 'junk' not in m
    assert m['hits'] == [3, 1] and m['attack'] == [0, 175] and 'pim' not in m     # U8: the stats, re-checked
    assert m['puck'] == [[1765050419000, 10, -20], [1765050419500, 12, -18]]     # re-checked: the bad row is gone
    assert m['skaters'] == [[1765050419000, [1, 2, 3, 4], [5, 6]]]
    assert len(sampler.taps) == 1
    sampler.rows = {'puck': [[1765050420000, 13, -17]], 'skaters': []}
    got = mp.local_live(1765050419500)                                      # since: only the newer ones
    assert got['match']['puck'] == [[1765050420000, 13, -17]] and len(sampler.taps) == 1
    mp.now = lambda: 1765050440.0                                           # 20 s on: the kept frames are too old
    assert mp.local_live()['match']['puck'] == []
    assert mp.local_live('soon') == {'ok': False} and mp.local_live(True) == {'ok': False}
    sampler.on = False                                                      # between games: off, the tap goes
    assert mp.local_live() == {'ok': True, 'on': False} and sampler.taps == []
    sampler.on = True
    assert mp.local_live()['on'] is True and len(sampler.taps) == 1
    mp._local_gone(game)                                                    # the Play watch let it go
    assert mp.local_game is None and sampler.taps == [] and mp.local_live() == {'ok': True, 'on': False}
    assert MC.MultiplayerCtl.CALLS['mp_local_live'] == 'local_live'


def test_local_replays_are_listed_read_and_deleted_here_only(mp, tmp_path, monkeypatch):
    import gzip
    import json
    import overtime_roster.app.replaylocal as RLOC
    import overtime_roster.app.replayup as RUP
    mp.replay_dir = str(tmp_path / 'replays')
    src = RUP.FakeSource([{'puck': [[1765050411000, 1, 1]], 'skaters': []}],
                         meta_value={'teams': ['NJD', 'TOR'], 'period': 1, 'clock': 900, 'score': [0, 0]})
    rec = RLOC.Recorder(src, mp.replay_dir, clock=lambda: 1765050411.0, tick=0.01)
    name = rec.stop()                                     # stop() pulls what is there and writes the game
    rows = mp.local_replays()
    assert rows['ok'] is True and [r['id'] for r in rows['replays']] == [name]
    got = mp.local_replay(name)
    assert got['ok'] is True and got['replay']['teams'] == {'home': 'NJD', 'away': 'TOR'}
    assert mp.local_replay('../escape') == {'ok': False}
    assert mp.local_replay_delete('../escape') == {'ok': False}
    assert mp.local_replay_delete(name) == {'ok': True}
    assert mp.local_replay_delete(name) == {'ok': False}


def test_an_online_replay_is_fetched_once_cached_and_rechecked(mp, tmp_path, monkeypatch):
    import gzip
    import json
    import overtime_roster.app.replaylocal as RLOC
    import overtime_roster.app.replayup as RUP
    doc = {'v': 1, 'kind': 'online', 'teams': {'home': 'NJD', 'away': 'TOR'}, 'score': [2, 1], 'start': 1, 'end': 2,
           'date': 3, 'goals': [], 'puck': [], 'skaters': [], 'heat': {}}
    raw = gzip.compress(json.dumps(doc).encode())
    mp.replay_cache = str(tmp_path / 'cache')
    assert mp.replay_get('x') == {'ok': False} and mp.replay_get(4242) == {'ok': False}   # no store known yet
    mp.replay_store = {'url': 'https://store.example:42273', 'pin': 'ab' * 32}
    seen = []

    def call(url, pin, method, path, **kw):
        seen.append(path)
        return 200, raw
    monkeypatch.setattr(RUP, 'pinned_call', call)
    got = mp.replay_get(4242)
    assert got['ok'] is True and got['replay']['score'] == [2, 1] and seen == ['/replay/4242']
    monkeypatch.setattr(RUP, 'pinned_call', lambda *a, **k: (_ for _ in ()).throw(OSError('down')))
    assert mp.replay_get(4242)['ok'] is True            # from the cache, no second fetch
    monkeypatch.setattr(RUP, 'pinned_call', lambda *a, **k: (500, b''))
    assert mp.replay_get(4243) == {'ok': False}
    monkeypatch.setattr(RUP, 'pinned_call', lambda *a, **k: (200, b'junk'))
    assert mp.replay_get(4244) == {'ok': False}


def test_a_replay_opened_with_no_game_live_asks_the_server_where_the_store_is(mp, tmp_path, monkeypatch):
    # 1.03.0: the store's address came only from the live poll (games on the ice), so a player opening a replay with
    # no game live got "No replay for this match"
    import gzip
    import json
    import overtime_roster.app.replayup as RUP
    doc = {'v': 1, 'kind': 'online', 'teams': {'home': 'LAS', 'away': 'MTL'}, 'score': [3, 1], 'start': 1, 'end': 2,
           'date': 3, 'goals': [], 'puck': [], 'skaters': [], 'heat': {}}
    raw = gzip.compress(json.dumps(doc).encode())
    mp.replay_cache = str(tmp_path / 'cache')
    asked = []

    def live():
        asked.append(1)
        return {'live': [], 'every': 5, 'replay': {'url': 'https://store.example:42273', 'pin': 'AB' * 32}}
    mp.service.live = live
    seen = []
    monkeypatch.setattr(RUP, 'pinned_call', lambda url, pin, m, path, **k: (seen.append((url, pin, path)), (200, raw))[1])
    got = mp.replay_get(4242)
    assert got['ok'] is True and got['replay']['score'] == [3, 1]
    assert seen == [('https://store.example:42273', 'ab' * 32, '/replay/4242')] and asked == [1]
    assert mp.replay_get(4243)['ok'] is True and asked == [1]       # remembered: asked once
    mp.replay_store = None
    mp.service.live = lambda: {'live': []}                           # a server without a store: no replay, no fetch
    assert mp.replay_get(4244) == {'ok': False} and len(seen) == 2

    def down():
        raise MC.LC.LobbyDown('down')
    mp.service.live = down
    assert mp.replay_get(4245) == {'ok': False}


def test_a_connection_closed_by_an_old_server_sends_the_report_again_without_the_saves(mp, tmp_path, monkeypatch):
    """A server before 1.03 answers a big body with 413 before reading it and closes: the sender sees only that."""
    mounts = _saves(tmp_path, monkeypatch, mp, 'RosterCustom0')
    sent = Sent(monkeypatch)
    plain = sent.send

    def old_server(base, body, **k):
        if 'attach' in json.loads(gzip.decompress(body)):
            raise CR.Unreachable('Could not reach the Overtime server. Check your internet, then try again.')
        return plain(base, body)
    monkeypatch.setattr(CR, 'send', old_server)
    _game(mp, monkeypatch, tmp_path, mounts + CRASH_LOG, reports=True)
    meta = sent.bodies[0]['meta']
    assert len(sent.bodies) == 1 and 'attach' not in sent.bodies[0]
    assert meta['saves_left_out'] == 'connection closed while sending them'
    assert meta['save_RosterCustom0'].endswith(', left out (connection closed while sending them)')
    assert mp.report['note'] == 'Report sent (id rid1).' and CR.load_sent(mp.saves_sent) == {}


def test_an_unreachable_server_is_tried_once_for_a_report_without_saves(mp, tmp_path, monkeypatch):
    calls = []

    def down(base, body, **k):
        calls.append(body)
        raise CR.Unreachable('Could not reach the Overtime server. Check your internet, then try again.')
    Sent(monkeypatch)
    monkeypatch.setattr(CR, 'send', down)
    _game(mp, monkeypatch, tmp_path, CRASH_LOG, reports=True)
    assert len(calls) == 1 and 'Could not reach' in MC.gamelogs.entries()[0]['error']


def test_a_crash_before_the_player_was_told_about_saves_sends_no_saves(mp, tmp_path, monkeypatch):
    mounts = _saves(tmp_path, monkeypatch, mp, 'RosterCustom0')
    sent = Sent(monkeypatch)
    mp.saves_told = False
    _game(mp, monkeypatch, tmp_path, mounts + CRASH_LOG, reports=True)
    assert 'attach' not in sent.bodies[0] and not any(k.startswith('save_') for k in sent.bodies[0]['meta'])
    assert mp.set_reports(True) == {'ok': True} and mp.saves_told is True     # the switch's text names them


def test_a_proxy_error_on_a_report_with_saves_sends_it_again_without_them(mp, tmp_path, monkeypatch):
    mounts = _saves(tmp_path, monkeypatch, mp, 'RosterCustom0')
    sent = Sent(monkeypatch)
    plain = sent.send

    def proxied(base, body, **k):
        if 'attach' in json.loads(gzip.decompress(body)):
            raise CR.ServerError('The server did not take the report (error 502).', 502)
        return plain(base, body)
    monkeypatch.setattr(CR, 'send', proxied)
    _game(mp, monkeypatch, tmp_path, mounts + CRASH_LOG, reports=True)
    assert 'attach' not in sent.bodies[0] and sent.bodies[0]['meta']['saves_left_out'] == 'server error 502'


def test_the_live_view_asks_the_rail_for_the_clubs_colours_and_never_fails():
    import types
    ctl = MC.MultiplayerCtl.__new__(MC.MultiplayerCtl)
    ctl.ctl = types.SimpleNamespace(parts={'rail': types.SimpleNamespace(club_colours=lambda: {'PIT': ['#EBB31F']})})
    assert MC.MultiplayerCtl.CALLS['mp_club_colours'] == 'club_colours'
    assert ctl.club_colours() == {'ok': True, 'colours': {'PIT': ['#EBB31F']}}
    ctl.ctl = types.SimpleNamespace(parts={})
    assert ctl.club_colours() == {'ok': True, 'colours': {}}
    ctl.ctl = types.SimpleNamespace(parts={'rail': types.SimpleNamespace(club_colours=lambda: {}['x'])})
    assert ctl.club_colours() == {'ok': True, 'colours': {}}


def test_a_live_row_wears_its_clubs_colours_badges_and_the_pause_screens_stats():
    """U8 (owner 2026-12-13: "dots per team colors", "club icons on the live rinks", "all these stats"): the clubs'
    dots stay apart (a clash takes a second colour, else the Home and Away ones, the badges kept), the badges sit at the
    end each goalie defends, and the stats come in the pause screen's order, each only when the game gave it."""
    import pathlib
    import shutil
    import subprocess
    node = shutil.which('node')
    if not node:
        pytest.skip('no node here to run the page functions')
    page = (pathlib.Path(MC.__file__).parents[1] / 'web' / 'js' / 'tabs' / 'liverink.js').read_text(encoding='utf-8')
    a, b = page.index('// --- U8: the clubs'), page.index('// --- the drawing')
    start = page.index('export function placeBadges')
    badges = page[page.index('const BADGE_X'):page.index('\n}\n', start) + 3]
    colours = {'TBL': ['#004E9F', '#231F20', '#000000'], 'PIT': ['#EBB31F', '#080611', '#000000'],
               'CHI': ['#D0122A', '#231F20', '#000000'], 'DET': ['#D0122A', '#E6E6E6', '#000000'],
               'NJD': ['#D0122A', '#231F20', '#000000'], 'OTT': ['#D0122A', '#231F20', '#000000'],
               'AAA': ['#D0122A', '#D0122A'], 'BBB': ['#D0122A']}
    script = (page[a:b] + badges).replace('export ', '') + '\n' + '''
const C = %s;
const el = (attrs) => ({ a: { ...attrs }, getAttribute(k) { return this.a[k] ?? null; }, setAttribute(k, v) { this.a[k] = String(v); } });
const dom = { badges: [el({}), el({})], home: [el({ visibility: 'visible', cx: '12.3' })], away: [el({ visibility: 'hidden' })], homeLeft: null };
const ends = [];
const put = (h, a) => { dom.home[0].a = h; dom.away[0].a = a; placeBadges(dom); ends.push([dom.badges[0].a.transform, dom.badges[1].a.transform, dom.badges[0].a.visibility]); };
const at = (cx) => ({ visibility: 'visible', cx: String(cx) }), gone = { visibility: 'hidden' };
put(at(12.3), gone);              // one goalie only: not placed yet
put(at(12.3), at(188));           // both in their own end zones: home defends the left
put(at(100), at(188));            // the home goalie at the bench: stay
put(gone, at(12));                // a pulled goalie, the other one anywhere: stay
put(at(188), at(12));             // the next period: the ends changed
put(gone, gone);                  // a reset: stay
const fresh = { badges: [el({}), el({})], home: [el({ visibility: 'hidden' })], away: [el({ visibility: 'hidden' })], homeLeft: null };
placeBadges(fresh);
console.log(JSON.stringify({
  look: [['TBL', 'PIT'], ['CHI', 'DET'], ['NJD', 'OTT'], ['AAA', 'BBB'], ['TBL', 'XYZ']].map((t) => clubLook(t, C)),
  none: clubLook(null, C),
  full: statCells({ shots: [5, 4], hits: [3, 1], attack: [0, 175], passes: [10, 8], passes_done: [7, 8], faceoffs: [0, 1],
                    pim: [120, 0], pp_goals: [0, 1], pp_chances: [1, 2] }, ''),
  some: statCells({ shots: [2, 3], passes: [4, 5], passes_done: [6, 1], hits: [1, -1] }, 'TOR · MTL').map((c) => c.label),
  ends, fresh: fresh.badges[0].a }));
''' % json.dumps(colours)
    out = json.loads(subprocess.run([node, '-e', script], capture_output=True, text=True, check=True,
                                    encoding='utf-8').stdout)
    tb_pit, chi_det, njd_ott, same, unknown = out['look']
    assert tb_pit == {'home': {'dot': '#1171D4', 'code': 'TBL', 'fill': '#004E9F', 'ink': '#FFFFFF'},
                      'away': {'dot': '#EBB31F', 'code': 'PIT', 'fill': '#EBB31F', 'ink': '#080611'}}
    assert chi_det['home']['dot'] == '#D3122B' and chi_det['away']['dot'] == '#D9D9D9'     # Detroit's white, lifted
    assert njd_ott['home']['dot'] == '#D3122B' and njd_ott['away']['dot'] == '#D9D9D9'     # Ottawa's black: white
    assert same['home']['dot'] is None and same['away']['dot'] is None                      # no way apart: Home/Away
    assert same['home']['code'] == 'AAA' and same['away']['fill'] == '#D0122A'              # ... badges still on
    assert unknown is None and out['none'] is None
    assert [(c['label'], c['me'], c['them']) for c in out['full']] == [
        ('Total shots', '5', '4'), ('Hits', '3', '1'), ('Time on attack', '00:00', '02:55'), ('Passing', '70%', '100%'),
        ('Faceoffs won', '0', '1'), ('Penalty minutes', '02:00', '00:00'), ('Powerplays', '0 | 1', '1 | 2')]
    assert out['some'] == ['Total shots TOR · MTL']             # a bad pair and more passes made than tried: left out
    left, right = ['translate(24 42.5)', 'translate(176 42.5)', 'visible'], ['translate(176 42.5)', 'translate(24 42.5)', 'visible']
    assert out['ends'] == [[None, None, None], left, left, left, right, right]
    assert out['fresh'] == {}                                    # no goalie seen yet: not placed, still hidden
