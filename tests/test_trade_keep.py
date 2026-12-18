"""1.05 B3: a Move / trade the app made and Save wrote is kept in My edits (`moved`) and put back after the NHL.com
roster update (Patch's one press runs it), unless NHL.com has the player at a third club by then."""
import pytest

from overtime_core import trades as X
from overtime_roster.app import myedits, roster_card as RC

from test_newplayer import EDM, app, found  # noqa: F401  (the app fixture)
from test_update_go import view

pytestmark = pytest.mark.game


def _skater(c):
    s = c.session
    for pi in s.players_of(EDM):
        b = s.bio(pi)[1]
        if b and len(found(c, b['firstname'], b['lastname'])) == 1:
            return pi, b['firstname'], b['lastname']
    raise AssertionError('no Edmonton player with a unique name')


def _trade(c, pi, to):
    c.calls['trade_open'](pi)
    c.calls['trade_to'](c.session.bio(pi)[1]['game_id'], to)
    assert c.calls['trade_apply']() == {'ok': True}


def test_a_saved_trade_comes_back_after_the_update(app):
    c = app
    assert c.calls['update_go']() is None       # first on NHL.com's clubs: he is one NHL.com has at Edmonton
    assert view(c.host)['result']['kind'] == 'good', c.host.lines[-30:]
    pi, first, last = _skater(c)
    _trade(c, pi, 1)
    c.calls['save_name']('Mine')
    assert c.calls['save'](None) is None
    kept = myedits.load()
    e = next(e for e in kept['players'].values() if e['id']['last'] == last)
    assert c.parts['update'].opts['myedits'] is True and myedits.count(kept) >= 1   # Patch's press runs it on
    assert e['moved']['from']['index'] == EDM and e['moved']['to']['index'] == 1
    assert myedits.words(e) == [f"moved to {c.session.team_name(1)}"]
    for _ in range(2):
        assert c.calls['update_go']() is None
        assert view(c.host)['result']['kind'] == 'good', c.host.lines[-30:]
        pis = found(c, first, last)
        assert len(pis) == 1 and RC.rail_team(c.session, pis[0]) == 1, c.host.lines[-30:]
    assert not any('My edits skipped' in line and last in line for line in c.host.lines)


def test_a_trade_taken_back_and_saved_is_forgotten(app):
    c = app
    pi, _first, last = _skater(c)
    _trade(c, pi, 1)
    c.calls['save_name']('Mine')
    assert c.calls['save'](None) is None
    assert any(e['id']['last'] == last for e in myedits.load()['players'].values())
    _trade(c, pi if RC.rail_team(c.session, pi) == 1 else found(c, _first, last)[0], EDM)
    assert c.calls['save'](None) is None
    assert not any(e['id']['last'] == last for e in myedits.load()['players'].values())


def test_nhl_com_moving_him_elsewhere_wins(app):
    c = app
    s = c.session
    pi, first, last = _skater(c)
    _trade(c, pi, 1)
    c.calls['save_name']('Mine')
    assert c.calls['save'](None) is None
    me = found(c, first, last)[0]
    third = next(t for t, lg in X.club_teams(s.db).items() if lg == 0 and t not in (EDM, 1))
    s.bulk('NHL.com moved him', lambda db: ([], X.move_players(db, [(s.bio(me)[1]['game_id'], third)])))
    out = myedits.replay(s, c.parts['roster'].clock(s), myedits.load())
    assert RC.rail_team(s, found(c, first, last)[0]) == third
    assert [k['part'] for k in out['skipped'] if k['who'].endswith(last)] == ['move']
    # back at the club he left (the update put NHL.com's club back): the move goes in again
    s.bulk('back home', lambda db: ([], X.move_players(db, [(s.bio(me)[1]['game_id'], EDM)])))
    out = myedits.replay(s, c.parts['roster'].clock(s), myedits.load())
    assert RC.rail_team(s, found(c, first, last)[0]) == 1 and not out['skipped']
