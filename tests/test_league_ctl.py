"""League tab controller (overtime_roster/app/league_ctl.py): server answers -> the slice, names from the roster."""
import types

import pytest

from overtime_roster.app import league_ctl as LG, lobby_client as LC, registry

GAME = {'game_id': 7, 'date': '2026-12-19T20:41:00Z', 'host_club': 'TOR', 'host_gm': 'North', 'guest_club': 'BOS',
        'guest_gm': 'Ice', 'host_goals': 3, 'guest_goals': 2, 'ending': 'ot', 'winner_club': 'TOR',
        'host_shots': 28, 'guest_shots': 33, 'host_hits': 14, 'guest_hits': 9, 'host_ppg': 1, 'guest_ppg': 1,
        'host_ppo': 3, 'guest_ppo': 4, 'host_fow': 13, 'guest_fow': 12, 'host_pim': 480, 'guest_pim': 360,
        'host_toa': 300, 'guest_toa': 95}
OLD = dict(GAME, game_id=3, date='2025-01-02T20:00:00Z', host_club='MTL', winner_club='BOS', ending='reg')
LEADERS = {'skaters': [{'player_id': 1, 'club': 'TOR', 'jersey': 34, 'gp': 2, 'g': 3, 'a': 1, 'pts': 4},
                       {'player_id': 2, 'club': 'BOS', 'jersey': 88, 'gp': 2, 'g': 1, 'a': 4, 'pts': 5}],
           'goalies': [{'player_id': 9, 'club': 'TOR', 'jersey': 31, 'gp': 2, 'w': 2, 'sv_pct': 0.939, 'gaa': 2.0}]}
DETAIL = {'game': GAME, 'missing': None,
          'skaters': [{'player_id': 1, 'club': 'TOR', 'jersey': 34, 'pos': 0, 'g': 2, 'a': 1, 'pts': 3, 'pm': 2,
                       'sog': 7, 'hits': 1},
                      {'player_id': 2, 'club': 'BOS', 'jersey': 88, 'pos': 2, 'g': 1, 'a': 0, 'pts': 1, 'pm': -1,
                       'sog': 5, 'hits': 2}],
          'goalies': [{'player_id': 9, 'club': 'TOR', 'jersey': 31, 'sa': 33, 'sv': 31, 'sv_pct': 0.939, 'dec': 'W'}],
          'stars': [{'star': 2, 'club': 'TOR', 'player_id': 9}, {'star': 1, 'club': 'TOR', 'player_id': 1}]}


class FakeClient:
    def __init__(self):
        self.asked = []
        self.down = None
        self.lines = True

    def leagues(self):
        self.asked.append('leagues')
        if self.down:
            raise self.down
        return {'leagues': [{'id': 'demo', 'name': 'Demo', 'start': '2026-12-01', 'end': '2027-03-31', 'clubs': 2},
                            {'id': 'old', 'name': 'Old', 'start': '2026-01-01', 'end': '2026-02-01', 'clubs': 2}]}

    def league(self, lid):
        self.asked.append(('league', lid))
        return {'league': {'id': lid, 'name': lid.title(), 'start': '2026-12-01', 'end': '2027-03-31', 'lines': self.lines,
                           'points': {'win': 2, 'otl': 1, 'loss': 0}},
                'standings': [{'club': 'TOR', 'gm': 'North', 'gp': 1, 'w': 1, 'l': 0, 'ol': 0, 'pts': 2, 'gf': 3,
                               'ga': 2, 'diff': 1},
                              {'club': 'BOS', 'gm': 'Ice', 'gp': 1, 'w': 0, 'l': 0, 'ol': 1, 'pts': 1, 'gf': 2,
                               'ga': 3, 'diff': -1}],
                'games': [GAME, OLD], 'leaders': LEADERS if self.lines else None, 'boxes': [7] if self.lines else []}

    def league_game(self, lid, gid):
        self.asked.append(('game', lid, gid))
        return DETAIL


class Session:
    """The open roster: Matthews is game id 1, the goalie is 9; nobody is 2."""
    bio_row = {1: 0, 9: 1}
    rows = {LG.BIOS: [{'n': 'Auston Matthews'}, {'n': 'Frederik Andersen'}]}

    @staticmethod
    def name(b):
        return b['n']


@pytest.fixture
def lg():
    said = []
    ctl = types.SimpleNamespace(session=Session(), setup=types.SimpleNamespace(server={'host': 'ot.example'}),
                                parts={}, changed=lambda *names: said.append(names))
    part = LG.LeagueCtl(ctl)
    part.threads = False
    part.fake = FakeClient()
    part.make_client = lambda base: part.fake
    part.said = said
    return part


def test_registered_as_a_tab():
    assert registry.tabs()['league'] == 'league'
    assert {'lg_pick', 'lg_game', 'lg_refresh', 'lg_manage'} <= set(registry.calls())


def test_the_tab_reads_the_newest_league_and_its_last_game(lg):
    lg.shown()
    v = lg.view()
    assert v['state'] == 'ok' and v['pick'] == 'demo' and [x['value'] for x in v['leagues']] == ['demo', 'old']
    assert v['league']['dates'] == 'Dec 1 – Mar 31' and v['league']['games'] == 2
    assert [r['club'] for r in v['standings']] == ['TOR', 'BOS'] and v['standings'][1]['diff'] == -1
    assert v['gid'] == 7 and ('game', 'demo', 7) in lg.fake.asked
    assert [g['id'] for d in v['days'] for g in d['games']] == [7, 3]
    assert v['days'][1]['label'] == 'Jan 2, 2025'


def test_names_come_from_the_open_roster(lg):
    lg.shown()
    v = lg.view()
    assert [r['name'] for r in v['leaders']['points']] == ['#88', 'Auston Matthews']     # 2 is not in this roster
    assert v['leaders']['goals'][0]['name'] == 'Auston Matthews'
    assert v['leaders']['goalies'][0] == {'name': 'Frederik Andersen', 'club': 'TOR', 'gp': 2, 'sv_pct': '.939',
                                          'gaa': '2.00', 'w': 2, 'rank': 1}
    g = v['game']
    assert g['stars'] == [{'star': 1, 'name': 'Auston Matthews', 'club': 'TOR', 'line': '2 G, 1 A'},
                          {'star': 2, 'name': 'Frederik Andersen', 'club': 'TOR', 'line': '31 SV, .939'}]
    assert g['skaters']['TOR'][0]['pos'] == 'C' and g['skaters']['BOS'][0]['pos'] == 'RW'
    lg.ctl.session = None
    assert lg.view()['leaders']['goals'][0]['name'] == '#34'


def test_the_team_comparison_reads_the_games_numbers():
    rows = {r['label']: (r['a'], r['b']) for r in LG.compare(GAME)}
    assert rows == {'Shots': (28, 33), 'Hits': (14, 9), 'Power play': ('1/3', '1/4'), 'Faceoffs': ('52%', '48%'),
                    'PIM': (8, 6), 'Time on attack': ('5:00', '1:35')}
    assert LG.compare({'host_shots': None}) == []


def test_a_game_without_lines_says_so(lg):
    lg.shown()
    lg.pick_game(3)
    v = lg.view()
    assert v['gid'] == 3 and v['game']['lines'] == 'missing' and ('game', 'demo', 3) not in lg.fake.asked
    lg.fake.lines = False
    lg.refresh()
    assert lg.view()['game']['lines'] == 'off' and lg.view()['leaders'] is None


def test_pick_another_league_and_refuse_bad_ids(lg):
    lg.shown()
    assert lg.pick('old') == {'ok': True}
    assert lg.view()['pick'] == 'old' and ('league', 'old') in lg.fake.asked
    assert 'error' in lg.pick('../x') and 'error' in lg.pick_game('x')


def test_a_silent_server_says_so_and_keeps_the_last_answer(lg):
    lg.shown()
    lg.fake.down = LC.LobbyDown('no answer')
    lg.refresh()
    v = lg.view()
    assert v['state'] == 'down' and 'ot.example' in v['error'] and v['league']['name'] == 'Demo'
    lg.fake.down = LC.LobbyRefused(404, 'nope')
    lg.refresh()
    assert 'no league pages' in lg.view()['error']


def test_no_leagues_yet(lg):
    lg.fake.leagues = lambda: {'leagues': []}
    lg.shown()
    v = lg.view()
    assert v['state'] == 'ok' and v['league'] is None and v['pick'] is None and v['game'] is None


def test_client_paths():
    seen = []

    class C(LC.LobbyClient):
        def _call(self, method, path, body=None):
            seen.append((method, path))
    c = C('https://x')
    c.leagues(), c.league('demo'), c.league_game('demo', 7)
    assert seen == [('GET', '/api/leagues'), ('GET', '/api/leagues/demo'), ('GET', '/api/leagues/demo/game/7')]
    with pytest.raises(LC.LobbyRefused):
        c.league('../admin')


def test_an_open_season_and_an_empty_newest_league(lg):
    real = lg.fake.league
    lg.fake.league = lambda lid: (lambda d: {**d, 'league': {**d['league'], 'end': None}})(real(lid))
    lg.fake.leagues = lambda: {'leagues': [{'id': 'new', 'name': 'New', 'clubs': 0}, {'id': 'demo', 'name': 'Demo', 'clubs': 2}]}
    lg.shown()
    v = lg.view()
    assert v['pick'] == 'demo' and v['league']['dates'] == 'from Dec 1'


def test_a_pick_during_a_refresh_stays(lg):
    lg.shown()
    real = lg.fake.league

    def slow(lid):                      # the user picks game 3, then league 'old', while the refresh waits
        lg.fake.league = real
        picks.pop(0)()
        return real(lid)
    picks = [lambda: lg.pick_game(3), lambda: lg.pick('old')]
    lg.fake.league = slow
    lg.refresh()
    assert lg.view()['gid'] == 3 and lg.view()['game']['lines'] == 'missing'
    lg.fake.league = slow
    lg.refresh()
    assert lg.view()['pick'] == 'old'
