"""The end-of-game box score of the player's own online match, read from NHL 19's memory when the game ends (leagues,
1.06 phase 2). Facts: docs/notes/game-box-score.md.

NHL 19 keeps its game data in a named attribute catalog (livegame.py reads the score and team stats from it). The same
catalog names per-player arrays: Player_* (every dressed player), Skater_* and Goalie_* (with an index back to the
player), and the three stars. This module reads those arrays from the live instance, once, at the game's end, and
builds each side's skater and goalie lines (ids, no names).

How the arrays are indexed is an inference (G in the notes), not yet lab-checked. So the lines are only kept when they
add up to the numbers livegame.py reads and the lab verified: each side's goals must make its score (a shootout win
adds one), and each side's skater shots its shot total. A box that does not add up is never sent; its array lengths and
first values go to the app log for the lab. Nothing here writes to the game."""
import struct

from . import livegame

# name -> what the line calls it. Per player (index = player index)
PLAYER = {'Player_Id': 'id', 'Player_TeamIndex': 'side', 'Player_JerseyNum': 'jersey', 'Player_PosType': 'pos',
          'Player_GoalsScored': 'g', 'Player_GoalsAssisted': 'a', 'Player_PPGoals': 'ppg', 'Player_SHGoals': 'shg',
          'Player_PenaltyMin': 'pim', 'Player_PlayedSeconds': 'toi'}
# No names: the catalog's name attributes are likely FNV-1 hashes (Team_AbbrName is one), so the server names a line
# by its id from the league's roster.
# where each player's skater and goalie lines are (-1 = none: a scratch, or the other kind). The join goes this way:
# Skater_PlayerIndex / Goalie_PlayerIndex are not kept up (lab box1: the away skaters' entries name the home slots,
# unused goalie slots name player 0)
JOIN = {'Player_SkaterIndex': 'skater', 'Player_GoalieIndex': 'goalie'}
# per skater (index = skater index)
SKATER = {'Skater_Shots': 'sog', 'Skater_Hits': 'hits', 'Skater_PlusMinus': 'pm',
          'Skater_BlockedShots': 'bs', 'Skater_FaceoffsWon': 'fow', 'Skater_FaceoffsTaken': 'fot',
          'Skater_Giveaways': 'gva', 'Skater_Takeaways': 'tka', 'Skater_WinningGoalScored': 'gwg'}
# per goalie (index = goalie index)
GOALIE = {'Goalie_ShotsAgainst': 'sa', 'Goalie_GoalsAgainst': 'ga',
          'Goalie_HadDecision': 'decision', 'Goalie_Started': 'started'}
# single values
STARS = ('Game_1stStar', 'Game_2ndStar', 'Game_3rdStar')
STAR_WAIT = 120         # seconds the stars are watched after the game over (lab box1: changed within ~90 s)
STAR_GAP = 2.0
GAME = {'Game_1stStar': 'star1', 'Game_2ndStar': 'star2', 'Game_3rdStar': 'star3', 'Game_OTGame': 'ot',
        'Game_SOGame': 'so', 'Game_NumOTPeriods': 'ot_periods'}
NAMES = {**PLAYER, **JOIN, **SKATER, **GOALIE, **GAME}
NEEDED = ('Player_Id', 'Player_TeamIndex', 'Player_GoalsScored', 'Player_GoalsAssisted', 'Player_SkaterIndex',
          'Player_GoalieIndex', 'Skater_Shots', 'Goalie_ShotsAgainst', 'Goalie_GoalsAgainst')
MAX_ELEMENTS = 256      # more than any roster dresses (both teams, all modes): a bigger range is not what we think
LIMIT = 100000          # any count, seconds included; a value past it means the array is not what we think
STAT_KEYS = ('g', 'a', 'ppg', 'shg', 'pim', 'toi', 'sog', 'hits', 'pm', 'bs', 'fow', 'fot', 'gva', 'tka', 'gwg')


def array(mem, obj, name, base):
    """Every element of the attribute object: ints for 1/2/4/8-byte elements, text for wider ones. ValueError when
    the object is not what it was or the range is out of reason."""
    head = mem.read(obj, 0x68)
    vt, _, h = struct.unpack_from('<QQI', head)
    rng, = struct.unpack_from('<Q', head, 0x20)
    size, align = struct.unpack_from('<II', head, 0x58)
    storage, = struct.unpack_from('<Q', head, 0x60)
    if vt != base + livegame.VTABLE or h != livegame.fnv1(name):
        raise livegame.Moved(f'{name}: the object changed')
    # signed: the per-player ranges start at -1, a "no player" slot stored first (lab box1: Player_* -1..79)
    first, last = struct.unpack('<ii', mem.read(rng + 0x24, 8))
    count = last + 1 - first
    if first not in (-1, 0) or not 0 < count <= MAX_ELEMENTS or not 0 < size <= 64:
        raise ValueError(f'{name}: {first}..{last} of {size} bytes')
    d, = struct.unpack('<H', mem.read(storage + 0x1c, 2))
    if not d:
        raise ValueError(f'{name}: no storage')
    stride = (size + align - 1) // align * align if align else size
    raw = mem.read(storage + d, stride * (count - 1) + size)
    fmt = {1: '<b', 2: '<h', 4: '<i', 8: '<q'}.get(size)
    if fmt:
        return [struct.unpack_from(fmt, raw, stride * i)[0] for i in range(-first, count)]   # index 0 first
    out = []
    for i in range(-first, count):
        cell = raw[stride * i:stride * i + size].split(b'\0', 1)[0]
        out.append(cell.decode('latin-1') if all(32 <= c < 127 for c in cell) else '')
    return out


def find(mem, base, anchor):
    """{name: object} of the box score attributes of the live instance (`anchor`: its Team_AbbrName object): a name
    with no object near it, or more than one, is left out (livegame.find's rule)."""
    lo, hi = anchor - livegame.INSTANCE_SPAN, anchor + livegame.INSTANCE_SPAN

    def near_anchor(start, size):
        a, b = max(start, lo), min(start + size, hi)
        return (a, b) if a < b else None

    out = {}
    for name, cands in livegame._objects(mem, base, NAMES, near_anchor).items():
        near = [o for o in cands if abs(o - anchor) < livegame.INSTANCE_SPAN]
        if len(near) == 1:
            out[name] = near[0]
    return out


def read(mem, base, anchor, objs=None):
    """{name: [values]} of the box score attributes nearest the live instance (`objs`: find's, or found here). A name
    with no object, or one that fails a read, is left out."""
    out = {}
    for name, obj in (find(mem, base, anchor) if objs is None else objs).items():
        try:
            out[name] = array(mem, obj, name, base)
        except (OSError, ValueError):
            continue
    return out


def stars(raw, values, slots=False):
    """[{side, id}] x3 of the game's three stars `values` (Game_1stStar..3rd), or None when they are not three
    distinct dressed players who played. Lab box1: the final stars index the dressed players, home then away, each in
    slot order (21 = the away side's 2nd); at the game-over read they still held other numbers (19/41/11 in player
    slots, not the screen's stars), so they are read when they change (livegame.Reader._read_box). `slots`: read
    `values` as player slots instead (the game-over numbers)."""
    ids, sides = raw.get('Player_Id') or [], raw.get('Player_TeamIndex') or []
    sk, gk, toi = raw.get('Player_SkaterIndex') or [], raw.get('Player_GoalieIndex') or [], raw.get('Player_PlayedSeconds')
    dressed = [] if not slots else list(range(len(ids)))
    for side in (0, 1) if not slots else ():
        dressed += [i for i in range(len(ids)) if ids[i] > 0 and _at(sides, i) == side and
                    (_at(sk, i, -1) >= 0 or _at(gk, i, -1) >= 0)]
    if len(values) != 3 or len(set(values)) != 3 or not all(isinstance(v, int) and 0 <= v < len(dressed) for v in values):
        return None
    picks = [dressed[v] for v in values]
    if toi is not None and not all(_at(toi, p, 0) > 0 for p in picks):
        return None
    return [{'side': sides[p], 'id': ids[p]} for p in picks]


def settled(raw, values):
    """The stars of game-over `values` that will not change: their player-slot and dressed readings name the same
    players (lab box2: three home stars, 6/16/11, the end screen's, never changed). None otherwise."""
    got = stars(raw, values)
    return got if got is not None and got == stars(raw, values, slots=True) else None


def _at(values, i, default=None):
    return values[i] if values is not None and 0 <= i < len(values) else default


def build(raw, score, shots=None, teams=None):
    """(box, problems): the box score from the arrays `read` gave, and why it cannot be kept ([] = keep it).
    `score`, `shots`: [home, away] as livegame read them (lab-verified); `teams`: [home, away] codes or None.
    box = {teams, score, ending, skaters: [{side, id, jersey, pos, g, a, ...}], goalies: [{side, id, jersey, sa, ga,
    sv, toi, decision}], stars: [{side, id}]}; side 0 = home, 1 = away."""
    problems = [f'{n} not found' for n in NEEDED if n not in raw]
    if problems:
        return None, problems
    if len(score) != 2 or score[0] == score[1]:
        return None, [f'the score {list(score)} has no winner']       # a Versus game never ends tied
    ints = {n: v for n, v in raw.items() if all(isinstance(x, int) for x in v)}
    problems = [f'{n} is not numbers' for n in raw if n in NAMES and n not in ints]
    for n in NAMES:
        if n in ints and n != 'Player_Id' and any(abs(x) > LIMIT for x in ints[n]):
            problems.append(f'{n} out of range')
    if problems:
        return None, problems
    players = {}
    for i, pid in enumerate(ints['Player_Id']):
        side = _at(ints['Player_TeamIndex'], i)
        if pid is None or pid <= 0 or side not in (0, 1):
            continue
        line = {'side': side, 'id': pid}
        for name, key in PLAYER.items():
            if key in ('id', 'side'):
                continue
            v = _at(raw.get(name), i)
            if v is not None:
                line[key] = v
        players[i] = line
    skaters, goalies, seen = {}, {}, set()
    for p, line in players.items():
        s = _at(ints['Player_SkaterIndex'], p, -1)
        g = _at(ints['Player_GoalieIndex'], p, -1)
        if s >= 0 and g >= 0 or ('s', s) in seen or ('g', g) in seen:
            problems.append(f'player {p}: skater {s}, goalie {g}')     # one line each, never shared
            continue
        if s >= 0:
            seen.add(('s', s))
            line = dict(line)
            for name, key in SKATER.items():
                v = _at(ints.get(name), s)
                if v is not None:
                    line[key] = v
            line['pts'] = line.get('g', 0) + line.get('a', 0)
            skaters[p] = line
        elif g >= 0:
            seen.add(('g', g))
            line = {k: line[k] for k in ('side', 'id', 'jersey', 'g', 'a', 'pim', 'toi') if k in line}
            for name, key in GOALIE.items():
                v = _at(ints.get(name), g)
                if v is not None:
                    line[key] = v
            if line.get('toi', 0) > 0 or line.get('sa', 0) > 0:     # the backup who never played is no line
                line['sv'] = line.get('sa', 0) - line.get('ga', 0)
                goalies[p] = line
        # neither: a scratch (dressed players only)
    if problems:
        return None, problems
    so = bool(_at(ints.get('Game_SOGame'), 0, 0))
    ot = bool(_at(ints.get('Game_OTGame'), 0, 0) or _at(ints.get('Game_NumOTPeriods'), 0, 0))
    ending = 'so' if so else 'ot' if ot else 'reg'
    winner = 0 if score[0] > score[1] else 1
    for side in (0, 1):
        goals = sum(x.get('g', 0) for x in skaters.values() if x['side'] == side) + \
            sum(x.get('g', 0) for x in goalies.values() if x['side'] == side)
        want = score[side] - (1 if so and side == winner else 0)
        if goals != want:
            problems.append(f'side {side}: the lines make {goals} goals, the score {want}')
        if shots is not None:
            sog = sum(x.get('sog', 0) for x in skaters.values() if x['side'] == side)
            if sog != shots[side]:
                problems.append(f'side {side}: the lines make {sog} shots, the team {shots[side]}')
        if not any(x['side'] == side for x in goalies.values()):
            problems.append(f'side {side}: no goalie line')
    box = {'teams': teams, 'score': list(score), 'ending': ending,
           'skaters': sorted(skaters.values(), key=lambda x: (x['side'], -x.get('pts', 0), -x.get('g', 0))),
           'goalies': sorted(goalies.values(), key=lambda x: (x['side'], -x.get('toi', 0))),
           'stars': []}                         # the stars settle later: stars(), read by livegame.Reader._read_box
    return box, problems


def describe(raw):
    """One log line per array for the lab: its length and first values."""
    return '; '.join(f'{n}[{len(v)}] {v[:12]}' for n, v in sorted(raw.items()))
