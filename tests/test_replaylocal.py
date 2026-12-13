"""1.03 A3: the offline recorder and the local replays list (overtime_roster/app/replaylocal.py). replayfmt is stubbed here
(gzip JSON), so these tests check the app's side only; the real format has its own tests in overtime_core."""
import gzip
import json
import os
import time

import pytest

from overtime_core import replayfmt
import overtime_roster.app.replaylocal as RLOC
import overtime_roster.app.replayup as RUP

T0 = 1765050411.0        # a fixed local start (epoch seconds)


def frames(start_ms, n=5):
    puck = [[start_ms + i * 33, i, -i] for i in range(n)]
    skaters = [[start_ms + i * 33, [1, 2, 3, 4], [-5, -6]] for i in range(n)]
    return {'puck': puck, 'skaters': skaters}


def meta(score, period=1, clock=900, teams=('NJD', 'TOR')):
    return {'teams': list(teams), 'period': period, 'clock': clock, 'score': list(score)}


def record(tmp_path, clock_s=T0, batches=(), metas=(), folder=None, cap=RLOC.FOLDER_CAP):
    src = RUP.FakeSource(list(batches))
    rec = RLOC.Recorder(src, folder or str(tmp_path / 'replays'), clock=lambda: clock_s, cap=cap, tick=0.01)
    for m in metas:
        src.meta_value = m
        rec.pump()
    return rec


def test_a_game_is_written_with_teams_score_goals_and_the_heat_grid(tmp_path):
    batches = [frames(1765050411000, 3), frames(1765050412000, 4)]
    rec = record(tmp_path, batches=batches, metas=[meta([0, 0]), meta([1, 0], clock=800), meta([1, 1], clock=700)])
    rec.pump()
    name = rec.stop()
    assert name == time.strftime('%Y%m%d-%H%M', time.localtime(T0)) + '-NJD-TOR'
    doc = RLOC.load_replay(str(tmp_path / 'replays'), name)
    assert doc['kind'] == 'local' and doc['teams'] == {'home': 'NJD', 'away': 'TOR'} and doc['score'] == [1, 1]
    assert [g['side'] for g in doc['goals']] == ['home', 'away']
    assert doc['goals'][0]['period'] == 1 and doc['goals'][0]['clock'] == 800
    assert len(doc['puck']) == 7 and len(doc['skaters']) == 7
    assert doc['start'] == 1765050411000 and doc['end'] == 1765050412000 + 3 * 33
    assert len(doc['heat']['home']) == 20 and len(doc['heat']['home'][0]) == 9     # COLS x ROWS grid
    assert sum(sum(col) for col in doc['heat']['home']) == 7 * 1                  # 7 frames: 2 home pairs, pair 0 the goalie
    assert doc['date'] == int(T0)


def test_a_game_with_the_pause_screen_stats_in_its_meta_is_written_and_opens(tmp_path):
    """U8: the live reader's meta now carries eight team stats; the recorder keeps the replay as before (the stats are
    for the live row only) and the file still lists and opens."""
    stats = {k: [top, 0] for k, top in RUP.STATS.items()}
    full = [dict(meta([0, 0]), shots=[3, 1], **stats), dict(meta([1, 0], clock=800), shots=[5, 2], **stats)]
    rec = record(tmp_path, batches=[frames(1765050411000, 3), frames(1765050412000, 4)], metas=full)
    rec.pump()
    name = rec.stop()
    folder = str(tmp_path / 'replays')
    assert [r['id'] for r in RLOC.list_replays(folder)] == [name]
    doc = RLOC.load_replay(folder, name)
    assert doc['teams'] == {'home': 'NJD', 'away': 'TOR'} and doc['score'] == [1, 0] and len(doc['puck']) == 7
    assert [g['side'] for g in doc['goals']] == ['home']
    assert not set(RUP.STATS) & set(doc)


def test_nothing_recorded_writes_no_file(tmp_path):
    rec = record(tmp_path, batches=[{'puck': [], 'skaters': []}], metas=[meta([0, 0])])
    assert rec.stop() is None
    assert not os.path.exists(str(tmp_path / 'replays')) or os.listdir(str(tmp_path / 'replays')) == []


def test_the_start_thread_pulls_until_stop(tmp_path):
    rec = RLOC.Recorder(RUP.FakeSource([frames(1765050411000)], meta_value=meta([0, 0])),
                        str(tmp_path / 'replays'), clock=lambda: T0, tick=0.01).start()
    for _ in range(200):
        if rec.puck:
            break
        time.sleep(0.01)
    assert rec.stop() is not None and len(rec.puck) == 5


def test_the_list_is_newest_first_with_size_teams_score_and_date(tmp_path):
    first = record(tmp_path, clock_s=T0, batches=[frames(1765050411000)], metas=[meta([2, 1])])
    second = record(tmp_path, clock_s=T0 + 3600, batches=[frames(1765054011000)],
                    metas=[meta([0, 3], teams=('BUF', 'MTL'))])
    a, b = first.stop(), second.stop()
    rows = RLOC.list_replays(str(tmp_path / 'replays'))
    assert [r['id'] for r in rows] == [b, a]
    assert rows[0]['teams'] == {'home': 'BUF', 'away': 'MTL'} and rows[0]['score'] == [0, 3]
    assert rows[1]['size'] > 0 and rows[1]['date'] == int(T0)


def test_same_minute_same_teams_gets_a_numbered_name(tmp_path):
    a = record(tmp_path, batches=[frames(1765050411000)], metas=[meta([0, 0])])
    b = record(tmp_path, batches=[frames(1765050411000)], metas=[meta([0, 0])])
    assert a.stop() != b.stop() and b.written.endswith('-NJD-TOR-2')


def test_load_and_delete_take_only_list_ids(tmp_path):
    folder = str(tmp_path / 'replays')
    name = record(tmp_path, batches=[frames(1765050411000)], metas=[meta([0, 0])]).stop()
    for bad in ('../secrets', 'x', name + '.json.gz', '', None, 5):
        with pytest.raises(RUP.ReplayError):
            RLOC.load_replay(folder, bad)
        with pytest.raises(RUP.ReplayError):
            RLOC.delete_replay(folder, bad)
    assert RLOC.delete_replay(folder, name) is True
    assert RLOC.delete_replay(folder, name) is False
    assert RLOC.list_replays(folder) == []


def test_the_folder_cap_drops_the_oldest_and_never_the_new_one(tmp_path):
    folder = str(tmp_path / 'replays')
    one = record(tmp_path, clock_s=T0, batches=[frames(1765050411000)], metas=[meta([0, 0])], folder=folder)
    first = one.stop()
    size = os.path.getsize(os.path.join(folder, first + '.json.gz'))
    two = record(tmp_path, clock_s=T0 + 60, batches=[frames(1765050471000)], metas=[meta([0, 0])], folder=folder,
                 cap=size + size // 2)
    second = two.stop()
    names = [r['id'] for r in RLOC.list_replays(folder)]
    assert names == [second]


def test_a_file_that_is_not_a_replay_is_skipped_in_the_list(tmp_path):
    folder = tmp_path / 'replays'
    folder.mkdir()
    (folder / '20261207-2030-NJD-TOR.json.gz').write_bytes(b'not gzip')
    (folder / 'notes.txt').write_text('x')
    assert RLOC.list_replays(str(folder)) == []
    with pytest.raises(RUP.ReplayError):
        RLOC.load_replay(str(folder), '20261207-2030-NJD-TOR')


def test_a_replay_document_is_checked_value_by_value():
    good = {'v': 1, 'kind': 'online', 'teams': {'home': 'NJD', 'away': 'TOR'}, 'score': [2, 1], 'start': 5, 'end': 9,
            'date': 1, 'goals': [{'ms': 6, 'period': 1, 'clock': 100, 'side': 'home'}, {'ms': 7, 'side': 'up'}],
            'puck': [[5, 1, 1]], 'skaters': [[5, [1, 2], [3, 4]]],
            'heat': {'home': replayfmt.empty_grid(), 'away': replayfmt.empty_grid(), 'periods': {}}}
    got = RLOC.clean_replay(good)
    assert got['goals'] == [{'ms': 6, 'period': 1, 'clock': 100, 'side': 'home'}] and got['puck'] == [[5, 1, 1]]
    for change in ({'v': 2}, {'kind': 'other'}, {'teams': {'home': 'nj', 'away': 'TOR'}}, {'score': [100, 0]},
                   {'start': -1}, {'heat': 'grid'}, {'heat': {'home': [[-1]]}},
                   {'heat': {'home': [[1, 2]], 'away': replayfmt.empty_grid()}}):    # not COLS x ROWS: the page indexes it
        with pytest.raises(RUP.ReplayError):
            RLOC.clean_replay({**good, **change})


def test_the_online_reply_bytes_are_unpacked_and_checked(monkeypatch):
    raw = replayfmt.pack({'kind': 'online', 'teams': {'home': 'NJD', 'away': 'TOR'}, 'score': [0, 0], 'start': 1,
                          'end': 2, 'date': 3, 'goals': [], 'heat': replayfmt.heat_report([])}, [], [])
    assert RLOC.replay_bytes(raw)['kind'] == 'online'
    with pytest.raises(RUP.ReplayError):
        RLOC.replay_bytes(b'garbage')
    with pytest.raises(RUP.ReplayError):
        RLOC.replay_bytes('text')
    with pytest.raises(RUP.ReplayError):
        RLOC.replay_bytes(gzip.compress(b'{"v": 2}'))


def test_a_game_shorter_than_min_ms_is_not_written(tmp_path):
    src = RUP.FakeSource([{"puck": [[1765050411000, 1, 1], [1765050412000, 2, 2]], 'skaters': []}])
    rec = RLOC.Recorder(src, str(tmp_path / 'r'), clock=lambda: 1765050411.0, min_ms=60000)
    assert rec.read_ms() == 0
    assert rec.stop() is None and not (tmp_path / 'r').exists()
    assert rec.read_ms() == 1000      # the app log says how much was read


def test_heat_periods_follow_the_meta_of_the_same_pump_and_never_period_zero(tmp_path):
    # lab a1: the first pump's frames came before any meta was read and made a period "0" heat grid
    src = RUP.FakeSource([frames(1765050411000, 3), frames(1765050412000, 3)])
    rec = RLOC.Recorder(src, str(tmp_path / 'replays'), clock=lambda: T0, tick=0.01)
    rec.pump()                          # frames, no meta yet: counted as period 1
    src.meta_value = meta([0, 0], period=2)
    rec.pump()                          # frames with the period 2 meta: period 2
    doc = RLOC.load_replay(str(tmp_path / 'replays'), rec.stop())
    assert sorted(doc['heat']['periods']) == ['1', '2']
    assert sum(map(sum, doc['heat']['periods']['2']['home'])) == 3


def test_a_file_that_inflates_past_the_cap_is_refused(monkeypatch):
    monkeypatch.setattr(RLOC, 'MAX_INFLATED', 1000)
    raw = gzip.compress(json.dumps({'v': 1, 'pad': 'x' * 5000}).encode(), mtime=0)
    with pytest.raises(RUP.ReplayError):
        RLOC.replay_bytes(raw)


def test_a_store_file_is_made_absolute_from_its_start():
    doc = {'v': 1, 'match': 7, 'teams': ['NJD', 'TOR'], 'start': 1000, 'end': 1100, 'periods': [1],
           'goals': [[50, 1, 300, 'home']], 'heat': {}, 'puck': [[0, 1, 1], [100, 2, 2]],
           'skaters': [[0, [1, 2], [3, 4]]]}
    got = RLOC.clean_replay(RLOC.from_store(doc))
    assert [f[0] for f in got['puck']] == [1000, 1100] and got['skaters'][0][0] == 1000
    assert got['goals'][0]['ms'] == 1050 and got['score'] == [1, 0]
