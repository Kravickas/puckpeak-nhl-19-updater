"""The replay file format and the heat grids (1.03 S2; shared by the replay store on the NJ box and the app's local
recorder, which writes its offline games the same way).

Units: decimetres. X runs across the rink, Z along it, the centre is (0, 0). The rink is 85 x 200 ft: half width
129.54 dm, half length 304.8 dm (NHL 27 leads; NHL 19 is confirmed only once the lab scan finds the offsets).

Frames (puck `[ms, x, z]`, skaters `[ms, [x, z, ...] home, [x, z, ...] away]`, at most 7 pairs a side, so at most 14
numbers in a side's list). The store rebases ms to 0 at the file's start.

Slots (NHL 19 keeps 7 player slots a side, docs/notes/live-games.md "P1 positions"): a side's list holds its pairs in
slot order, so a pair's index is the same player slot from frame to frame. Pair 0 is the goalie, pairs 1-5 the
skaters, pair 6 the extra attacker. A slot with nobody on the ice is (OFF, OFF). The heat counts pairs 1-6 that are on.

A file is gzip-compressed UTF-8 JSON, one object:

    {"v": 1,
     "match": <matches.id>,
     "teams": ["HOME", "AWAY"] | null,
     "start": <server ms of the first frame>, "end": <server ms of the last frame>,
     "periods": [1, 2, 3, ...],                 periods seen, ascending
     "goals": [[ms, period, clock, "home" | "away"], ...],   ms rebased to the start; clock may be null
     "heat": {"home": GRID, "away": GRID, "periods": {"1": {"home": GRID, "away": GRID}, ...}},
     "puck": [[ms, x, z], ...],
     "skaters": [[ms, [x, z, ...], [x, z, ...]], ...]}

GRID is 20 lists of 9 counts: the first index is the column along the rink (Z, 20 columns), the second the row across
it (X, 9 rows). A count is one skater-frame standing in that cell, so the grid is time on the ice in frames.
The period key "0" is frames before the first period was seen.
"""
import gzip
import json
import math
import zlib

VERSION = 1
COLS = 20              # along the rink (Z)
ROWS = 9               # across the rink (X)
HALF_X = 129.54        # decimetres, centre to boards (across)
HALF_Z = 304.8         # decimetres, centre to end boards (along)
SIDES = ('home', 'away')
OFF = 400              # a slot with nobody on the ice is (OFF, OFF): the frame bound, never a real position
GOALIE = 0             # the goalie's pair index in a side's list


def _cell(x, z):
    """(column, row) of a point; points past the boards are clamped to the edge cell."""
    col = math.floor((z + HALF_Z) / (2 * HALF_Z) * COLS)
    row = math.floor((x + HALF_X) / (2 * HALF_X) * ROWS)
    return min(COLS - 1, max(0, col)), min(ROWS - 1, max(0, row))


def empty_grid():
    return [[0] * ROWS for _ in range(COLS)]


def heat(points, grid=None):
    """Add `points` ((x, z) pairs) to a COLS x ROWS count grid and return it (a new one unless `grid` is given)."""
    grid = empty_grid() if grid is None else grid
    for x, z in points:
        col, row = _cell(x, z)
        grid[col][row] += 1
    return grid


def flat_pairs(flat):
    """[x, z, x, z, ...] as [(x, z), ...]; an odd tail is dropped."""
    it = iter(flat or ())
    return list(zip(it, it))


def skater_pairs(flat):
    """The on-ice skaters of a side's flat list: pairs after the goalie's, without (OFF, OFF) slots."""
    return [p for i, p in enumerate(flat_pairs(flat)) if i != GOALIE and p != (OFF, OFF)]


def heat_report(samples):
    """The heat of skater frames (goalies and empty slots left out, see skater_pairs). samples: (period, home_flat, away_flat) per frame. Returns
    {"home": GRID, "away": GRID, "periods": {"<period>": {"home": GRID, "away": GRID}}}."""
    total = {side: empty_grid() for side in SIDES}
    periods = {}
    for period, home, away in samples:
        per = periods.setdefault(str(period), {side: empty_grid() for side in SIDES})
        for side, flat in (('home', home), ('away', away)):
            pts = skater_pairs(flat)
            heat(pts, total[side])
            heat(pts, per[side])
    return {'home': total['home'], 'away': total['away'], 'periods': periods}


def pack(header, puck, skaters):
    """The file's bytes (gzip JSON). header: a dict of the keys above except v, puck and skaters, which are set here."""
    if not isinstance(header, dict):
        raise ValueError('the header is a dict')
    body = {**header, 'v': VERSION, 'puck': list(puck), 'skaters': list(skaters)}
    return gzip.compress(json.dumps(body, separators=(',', ':')).encode('utf-8'), mtime=0)


def unpack(data, limit=None):
    """The dict a `pack` made. ValueError for anything else (not gzip, not JSON, another version). With `limit`, a file
    that inflates past `limit` bytes is refused before it is all in memory (the app reads files it did not write)."""
    try:
        if limit is None:
            raw = gzip.decompress(data)
        else:
            inflate = zlib.decompressobj(wbits=31)
            raw = inflate.decompress(data, limit)
            if inflate.unconsumed_tail or not inflate.eof:
                raise ValueError('larger than %d bytes inflated, or cut short' % limit)
        value = json.loads(raw.decode('utf-8'))
    except (OSError, EOFError, ValueError, UnicodeDecodeError, zlib.error) as e:
        raise ValueError('not a replay file: %s' % e)
    if not isinstance(value, dict) or value.get('v') != VERSION:
        raise ValueError('not a replay file of version %d' % VERSION)
    return value
