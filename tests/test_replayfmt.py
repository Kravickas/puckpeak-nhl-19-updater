"""1.03 S2: the replay file format and heat grids (overtime_core/replayfmt.py)."""
import gzip
import json

import pytest

from overtime_core import replayfmt as F


def test_the_grid_is_20_along_by_9_across_and_the_centre_is_column_10_row_4():
    g = F.heat([(0, 0)])
    assert len(g) == F.COLS == 20 and all(len(col) == F.ROWS == 9 for col in g)
    assert g[10][4] == 1 and sum(map(sum, g)) == 1


@pytest.mark.parametrize('x, z, col, row', [(-129.0, -304.0, 0, 0), (129.0, 304.0, 19, 8),
                                            (0, -300, 0, 4), (0, 300, 19, 4)])
def test_a_point_lands_in_its_cell(x, z, col, row):
    g = F.heat([(x, z)])
    assert g[col][row] == 1


def test_points_past_the_boards_are_clamped_to_the_edge_cell():
    g = F.heat([(1000, 1000), (-1000, -1000)])
    assert g[19][8] == 1 and g[0][0] == 1


def test_heat_adds_into_a_given_grid():
    g = F.heat([(0, 0)])
    F.heat([(0, 0), (0, 1)], g)
    assert g[10][4] == 3


def test_flat_pairs_and_an_odd_tail():
    assert F.flat_pairs([1, 2, 3, 4, 5]) == [(1, 2), (3, 4)]
    assert F.flat_pairs(None) == []


def test_skater_pairs_leave_out_the_goalie_and_empty_slots():
    off = F.OFF
    assert F.skater_pairs([1, 2, 3, 4, off, off, 5, 6]) == [(3, 4), (5, 6)]
    assert F.skater_pairs([1, 2]) == [] and F.skater_pairs(None) == []


def test_heat_report_totals_and_per_period():
    g = [0, 260]                                        # each side's pair 0: the goalie, not in the heat
    off = [F.OFF, F.OFF]
    samples = [(1, g + [0, 0], g + [50, 50]), (1, g + [0, 0] + off, g), (2, g + [-100, -100], g + off + [0, 0])]
    rep = F.heat_report(samples)
    assert sum(map(sum, rep['home'])) == 3 and sum(map(sum, rep['away'])) == 2
    assert sum(map(sum, rep['periods']['1']['home'])) == 2
    assert sum(map(sum, rep['periods']['2']['home'])) == 1
    assert sum(map(sum, rep['periods']['2']['away'])) == 1


def test_pack_and_unpack_round_trip_with_the_version_and_gzip():
    header = {'match': 7, 'teams': ['BOS', 'TOR'], 'start': 0, 'end': 100, 'periods': [1], 'goals': [],
              'heat': F.heat_report([])}
    data = F.pack(header, [[0, 1, 2]], [[0, [1, 2], []]])
    assert data[:2] == b'\x1f\x8b'
    got = F.unpack(data)
    assert got['v'] == 1 and got['match'] == 7 and got['puck'] == [[0, 1, 2]]
    assert got['skaters'] == [[0, [1, 2], []]] and got['teams'] == ['BOS', 'TOR']


@pytest.mark.parametrize('data', [b'not gzip', gzip.compress(b'[1,2]', mtime=0), gzip.compress(b'{"v": 2}', mtime=0),
                                  gzip.compress(b'\xff\xfe', mtime=0), gzip.compress(json.dumps({'puck': []}).encode(), mtime=0)])
def test_unpack_refuses_anything_else(data):
    with pytest.raises(ValueError):
        F.unpack(data)


def test_pack_refuses_a_header_that_is_not_a_dict():
    with pytest.raises(ValueError):
        F.pack([], [], [])
