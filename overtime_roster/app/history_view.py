"""The `history` part of the multiplayer slice, drawn from the server's `/api/history` answer (docs/ui/multiplayer.md).

Pure functions: the answer in, plain rows out. The server did the arithmetic (overtime_core.history); this only picks
the words and puts "you" first.
"""
import re

from overtime_core import history as H, rating as R

# The game styles of the rules table (overtime_core.rules), the one other part a match row keeps.
_STYLES = ('Arcade', 'Traditional', 'Competitive', 'Full sim')


def short_rules(text):
    """A match row's rules: the period length and the game style only ('5 min · Full sim'; owner 2026-11-12: the
    other rules were noise on the row). '' for default rules."""
    parts = [p for p in (text or '').split(' · ') if re.fullmatch(r'\d+ min', p) or p in _STYLES]
    return ' · '.join(parts)


STATUS = {
    H.CONFIRMED: ('good', 'Confirmed'),
    H.DISPUTED: ('bad', 'The two results differ'),
    H.OPEN: ('info', 'No result yet'),
}


def ago(seconds):
    """'now', '5 min ago', '3 h ago', '2 d ago'."""
    try:
        s = max(0, int(seconds))
    except (TypeError, ValueError):
        return ''
    if s < 45:
        return 'now'
    if s < 5400:
        return f'{max(1, round(s / 60))} min ago'
    if s < 129600:
        return f'{round(s / 3600)} h ago'
    return f'{round(s / 86400)} d ago'


def _side(p, r, you):
    return {'pid': p['pid'], 'name': p['name'], 'you': p['pid'] == you, 'team': r['teams'].get(p['pid']),
            'score': r['scores'].get(p['pid']), 'won': H.won(r, p['pid'])}


def _status(r, names, you):
    if r.get('side_of') is not None:   # a team match (World of Chel): no one waits on one player
        if r['status'] == H.WAITING:
            return 'info', 'Waiting for the other side'
        return STATUS.get(r['status'], ('info', 'No result yet'))
    if r['status'] == H.WAITING:
        who = r['waiting_for']
        if who == you:
            return 'caution', 'Result entered: confirm yours'
        return 'info', f'Waiting for {names[who]}'
    if r.get('forfeit'):
        return 'good', f"{names[r['left']]} left the match: a forfeit loss"
    if r.get('left'):
        return 'good', f"{names[r['left']]} left: counted without a report"
    return STATUS[r['status']]


def match_row(m, you, now):
    """One match of the Recent matches list, me first when I played in it. `entry` is what the "Enter result" form
    starts with (my own claim, else the mirror of the partner's), None when I may not enter one (not mine, or confirmed)."""
    r = m['result']
    if H.is_team(m):
        return team_row(m, you, now)
    mine = next((p for p in m['players'] if p['pid'] == you), None)
    other = next((p for p in m['players'] if p is not mine), None) if mine else None
    order = [mine, other] if mine else m['players']
    names = {p['pid']: p['name'] for p in m['players']}
    tone, text = _status(r, names, you)
    entry = None
    if mine and r['status'] != H.CONFIRMED:
        c = (m.get('claims') or {}).get(you) or {}
        sf = c.get('for', r['scores'].get(you))
        sa = c.get('against', r['scores'].get(other['pid']))
        entry = {'opponent': other['name'], 'team': c.get('team') or r['teams'].get(you) or '',
                 'score_for': sf, 'score_against': sa, 'again': bool(c)}
    return {'id': m['id'], 'ago': ago(now - m['started']), 'mode': m.get('mode') or 'versus', 'rules': short_rules(m.get('rules')), 'status': r['status'],
            'tone': tone, 'text': text, 'mine': bool(mine), 'players': [_side(p, r, you) for p in order], 'entry': entry,
            'delta': (m.get('deltas') or {}).get(you) if mine and r['status'] == H.CONFIRMED else None,
            **({'replay': True} if m.get('replay') else {}), **live_of(m)}


def _whole(value, low, high):
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def period_name(n):
    """'1st' .. '3rd', 'OT', then '2OT', '3OT' (assumed numbering until the L0 spike reads a real overtime)."""
    return {1: '1st', 2: '2nd', 3: '3rd', 4: 'OT'}.get(n) or f'{n - 3}OT'


_TEAM = re.compile(r'[A-Z0-9]{2,4}')


def live_score_text(v):
    """(text, note) of a live score from the players' games (1.03 L3: a 1.03 server's `live_score`), or None when it
    is not one. Which player is home is not known, so a score without the game's own team names says home and away."""
    if not isinstance(v, dict):
        return None
    score = v.get('score')
    if not (isinstance(score, list) and len(score) == 2 and all(_whole(x, 0, 99) for x in score)):
        return None
    period, clock = v.get('period'), v.get('clock')
    if (period is not None and not _whole(period, 1, 9)) or (clock is not None and not _whole(clock, 0, 3600)):
        return None
    teams = v.get('teams')
    if isinstance(teams, list) and len(teams) == 2 and all(isinstance(t, str) and _TEAM.fullmatch(t) for t in teams):
        parts = [f'{teams[0]} {score[0]}–{score[1]} {teams[1]}']
    else:
        parts = [f'Home {score[0]}, away {score[1]}']
    if period is not None:
        parts.append(period_name(period) + (f' {clock // 60}:{clock % 60:02d}' if clock is not None else ''))
    if v.get('reporters') == 2 and v.get('agreed') is True:
        note = "Live from both players' games"
    elif v.get('reporters') == 2:
        note = "The two players' games differ: the newer is shown"
    else:
        note = "Live from one player's game"
    return ' · '.join(parts), note


def live_of(m):
    """{'live': True, 'live_text': '12 min in'} for a match on the ice now (a 0.90.2 server's `live`, seconds of play),
    else {}. The game itself sends no score while it plays; a 1.03 server passes on the one the players' apps read
    from their games (`live_score`): then live_text is the score, period and clock, and live_note says whose it is."""
    s = m.get('live')
    if not isinstance(s, (int, float)) or isinstance(s, bool):
        return {}
    shown = live_score_text(m.get('live_score'))
    if shown:
        return {'live': True, 'live_text': shown[0], 'live_note': shown[1]}
    return {'live': True, 'live_text': 'just started' if s < 60 else f'{int(s // 60)} min in'}


def team_row(m, you, now):
    """A team match (World of Chel, 0.90.0) in the Recent matches list: `players` my side first (each side's leader
    first), `sides` [{names, score, won, you}] the two sides, my side first; no result form (the game reports these)."""
    r = m['result']
    side_of = r.get('side_of') or {p['pid']: p.get('side', 0) for p in m['players']}
    mine = side_of.get(you) if any(p['pid'] == you for p in m['players']) else None
    order = sorted({side_of[p['pid']] for p in m['players']}, key=lambda s: (s != mine, s))
    names = {p['pid']: p['name'] for p in m['players']}
    tone, text = _status(r, names, you)
    sides = []
    claims = m.get('claims') or {}
    for s in order:
        on = [p for p in m['players'] if side_of[p['pid']] == s]
        score = next((x['score'] for x in r.get('sides') or [] if x['side'] == s), None)
        # each player's own line from his report (v1.00.0 server), a goalie's first
        lines = [{'name': p['name'], 'you': p['pid'] == you, **_woc_of({'line': H.woc_line(st)})}
                 for p in on for st in [(claims.get(p['pid']) or {}).get('stats')] if st and H.is_woc(m.get('mode'))]
        lines.sort(key=lambda x: x['pos'] != 'G')
        sides.append({'names': [p['name'] + (' (left)' if p.get('left') else '') for p in on], 'score': score,
                      'won': any(x['side'] == s and x['won'] for x in r.get('sides') or []), 'you': s == mine,
                      'lines': lines})
    players = [p for s in order for p in m['players'] if side_of[p['pid']] == s]
    return {'id': m['id'], 'ago': ago(now - m['started']), 'mode': m.get('mode') or 'chel_dropin',
            'rules': short_rules(m.get('rules')), 'status': r['status'], 'tone': tone, 'text': text, 'mine': mine is not None,
            'team': True, 'sides': sides, 'players': [_side(p, r, you) for p in players], 'entry': None,
            'against': ', '.join(n for x in sides if not x['you'] for n in x['names']),
            'delta': (m.get('deltas') or {}).get(you) if mine is not None and r['status'] == H.CONFIRMED else None,
            **({'replay': True} if m.get('replay') else {}), **live_of(m)}     # 1.03.3: CHEL rows have replays too


def player_row(row, you):
    return {'pid': row['pid'], 'name': row['name'], 'you': row['pid'] == you, 'w': row['w'], 'l': row['l'],
            'played': row['played'], 'diff': row['gf'] - row['ga'], 'rating': row.get('rating'), 'tier': row.get('tier'),
            'rank': row.get('rank'), 'placing': row.get('placing') or 0, 'streak': row.get('streak') or 0}


def next_tier(rating):
    """The next rank above `rating` as {name, at, to_go, progress} (progress 0..1 inside the current band), None at the top."""
    for i, (name, low, _blurb) in enumerate(R.TIERS):
        if low > rating:
            base = R.TIERS[i - 1][1] if i else 0
            return {'name': name, 'at': low, 'to_go': max(1, round(low - rating)),
                    'progress': round(min(1.0, max(0.0, (rating - base) / (low - base))), 3) if i > 1 else None}
    return None


def ladder(mine):
    """Every rank, the top one first: {name, min, blurb, you}; `you` marks my rank once I have one."""
    now = mine['tier'] if mine and mine['ranked'] else None
    return [{'name': n, 'min': low, 'blurb': b, 'you': n == now} for n, low, b in reversed(R.TIERS)]


def modes_view(modes):
    """[{mode, name, record}] per game this player has played (Versus, Shootout and Threes share one rating); [] for a
    server that does not split them or before the first game besides Versus, so the strip stays as it was."""
    if not isinstance(modes, dict):
        return []
    others = [k for k in ('shootout', 'threes') if isinstance(modes.get(k), dict) and modes[k].get('w', 0) + modes[k].get('l', 0)]
    if not others:
        return []
    return [{'mode': k, 'name': k.title(), 'record': '%s–%s' % (modes[k].get('w', 0), modes[k].get('l', 0))}
            for k in ('versus', 'shootout', 'threes') if isinstance(modes.get(k), dict) and (k == 'versus' or k in others)]


def rating_view(r):
    """My rating line (the server's `rating`), None for a server without ratings or before my first confirmed match."""
    if not isinstance(r, dict):
        return None
    ranked = r.get('rank') is not None
    return {'rating': r['rating'], 'tier': r['tier'], 'ranked': ranked, 'placing': r.get('placing') or 0,
            'rank': r.get('rank'), 'of': r.get('of') or 0, 'change': r.get('last_change'), 'streak': r.get('streak') or 0,
            'record': f"{r.get('w', 0)}\u2013{r.get('l', 0)}", 'modes': modes_view(r.get('modes')), 'hidden': bool(r.get('hidden')),
            'next': next_tier(r['rating'])}


def banner_for(matches, seen):
    """'Review ready' for my newest confirmed match that came after the last one I looked at; None otherwise."""
    if seen is None:
        return None
    row = next((m for m in matches if m['mine'] and m['status'] == H.CONFIRMED), None)
    if row is None or row['id'] <= seen:
        return None
    won = next((p['won'] for p in row['players'] if p['you']), False)
    change = f" ({row['delta']:+d})" if row.get('delta') is not None else ''
    against = row['against'] if row.get('team') else row['players'][1]['name']
    return {'match': row['id'], 'text': ('You won' if won else 'You lost') + f" against {against}{change}"}


def _band(rating):
    """Index in TIERS of the rank `rating` falls in (the first for anything below)."""
    return max((i for i, (_n, low, _b) in enumerate(R.TIERS) if rating >= low), default=0)


def result_card(raw):
    """The HUD card for my newest confirmed match: the score, the rating counting from what it was before to what it is, the
    rank and the way to the next one, a `rank_up` name when the game crossed a line. None without a rated match."""
    you, r = raw.get('me'), raw.get('rating')
    m = next((m for m in raw.get('matches') or []
              if m['result']['status'] == H.CONFIRMED and any(p['pid'] == you for p in m['players'])), None)
    delta = (m.get('deltas') or {}).get(you) if m else None
    if m is None or delta is None or not isinstance(r, dict):
        return None
    res = m['result']
    sf, sa = res['scores'].get(you), H.goals_against(m, res, you)
    won = H.won(res, you)
    now = r['rating']
    before = now - delta
    ranked = r.get('rank') is not None
    nxt = next_tier(now)
    band = R.TIERS[_band(now)][1]
    crossed = ranked and delta > 0 and _band(before) < _band(now)
    rank_up = r['tier'] if crossed else None
    return {'match': m['id'], 'title': 'Final', 'sub': f"{sf} - {sa} {'win' if won else 'loss'}", 'won': won,
            'rating_from': before, 'rating_to': now, 'tier': r['tier'] if ranked else None, 'placing': r.get('placing') or 0,
            'placing_of': R.PLACEMENT, 'next_name': nxt['name'] if nxt and ranked else None, 'next_at': nxt['at'] if nxt else None, 'band_low': band,
            'rank_up': rank_up}


def latest_mine(raw):
    """The id of my newest confirmed match in a history answer, 0 when there is none."""
    you = raw.get('me')
    for m in raw.get('matches') or []:
        if m['result']['status'] == H.CONFIRMED and any(p['pid'] == you for p in m['players']):
            return m['id']
    return 0


def detail_view(d, you, now):
    if not d:
        return None
    recent = [{'id': m['id'], 'ago': ago(now - m['started']), 'status': m['status'], 'result': m['result'],
               'opponent': m['opponent']['name'], 'team': m['team'], 'opp_team': m['opp_team'], 'for': m['for'],
               'against': m['against'], 'rules': short_rules(m.get('rules')), 'mode': m.get('mode') or 'versus',
               **_woc_of(m)} for m in d['recent']]
    return {'pid': d['pid'], 'name': d['name'], 'you': d['pid'] == you, 'w': d['w'], 'l': d['l'], 'played': d['played'],
            'gf': d['gf'], 'ga': d['ga'], 'opponents': d['opponents'], 'teams': d['teams'], 'against': d['against'],
            'recent': recent, 'woc': woc_view(d.get('woc'))}


def toa_text(seconds):
    """Time on attack as 'm:ss'."""
    s = max(0, int(seconds or 0))
    return f'{s // 60}:{s % 60:02d}'


def _shown(key, value):
    if value is None:
        return '-'
    return toa_text(value) if key == 'toa' else str(value)


RATES = (('shooting', 'Shooting'), ('saving', 'Saves'), ('faceoffs', 'Faceoffs won'), ('passing', 'Passes completed'),
         ('power_play', 'Power play'))


LESS_IS_BETTER = ('pims',)

# 1.03 (owner's step 3): the replay row's stat cells, in the mockup's order. Passing and Power play join two keys each.
CELLS = (('shots', 'Shots'), ('hits', 'Hits'), ('fow', 'Faceoffs won'), ('toa', 'Time on attack'), ('passing', 'Passing'),
         ('bs', 'Blocked shots'), ('pims', 'Penalty min'), ('pp', 'Power play'))


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None


def _part(me, them):
    """My part of the two numbers (0-1) for a cell's bar; half when both are 0; None when a side has no number."""
    if me is None or them is None:
        return None
    return round(me / (me + them), 3) if me + them else 0.5


def replay_cells(box):
    """The stat cells under a replay in my own match row, from that game's raw box score (history.box_score rows):
    [{label, me, them, part}], `part` my share for the bar or None: the bar compares the two numbers shown (Passing: the
    two percentages, Power play: the goals). Passing is completed of tried in % (none when nothing was tried), Power
    play goals/chances; a cell with no number on either side is left out. A Shootout's box holds its
    attempts only, so it gives that one cell."""
    raw = {r.get('key'): (_num(r.get('me')), _num(r.get('them')), r.get('label')) for r in box or [] if isinstance(r, dict)}
    get = lambda key, i: raw[key][i] if key in raw else None       # noqa: E731
    out = []
    for key, label in CELLS:
        if key == 'passing':
            me, them = [round(100 * get('passc', i) / get('passa', i)) if get('passc', i) is not None and get('passa', i)
                        else None for i in (0, 1)]
            text = [f'{v}%' if v is not None else '-' for v in (me, them)]
        elif key == 'pp':
            me, them = get('ppg', 0), get('ppg', 1)
            text = [f'{get("ppg", i)}/{get("ppo", i)}' if get('ppg', i) is not None and get('ppo', i) is not None else '-'
                    for i in (0, 1)]
        else:
            me, them = get(key, 0), get(key, 1)
            label = raw[key][2] if key == 'shots' and key in raw and raw[key][2] else label    # a Shootout: Attempts
            text = [_shown(key, me), _shown(key, them)]
        if me is None and them is None:
            continue
        out.append({'label': label, 'me': text[0], 'them': text[1], 'part': _part(me, them)})
    return out


def _their_avg(recent, games):
    """The opponents' per-game numbers over the same Versus games my averages count (their side of each box score), {}
    when the listed games are not exactly those (more games than the server lists, or one without my numbers)."""
    rows = [m for m in recent if (m.get('mode') or 'versus') == 'versus' and m['result'] and m.get('box')
            and any(r['me'] is not None for r in m['box'])]
    if len(rows) != games:
        return {}
    sums, n = {}, {}
    for m in rows:
        for r in m['box']:
            if isinstance(r['them'], (int, float)):
                sums[r['key']] = sums.get(r['key'], 0) + r['them']
                n[r['key']] = n.get(r['key'], 0) + 1
    return {k: round(v / n[k], 1) for k, v in sums.items()}


def _share(mine, theirs):
    """My part of the two numbers (0..1) for the me-against-them bar, None when either is missing or both are 0."""
    if not isinstance(mine, (int, float)) or not isinstance(theirs, (int, float)) or mine + theirs <= 0:
        return None
    return round(mine / (mine + theirs), 3)


def _rate(value):
    return {'value': f'{value:g}%', 'share': round(min(100.0, max(0.0, value)) / 100, 3)}


def goals_chart(recent):
    """[{id, for, against, result}] of my credited games with a score, oldest first: the goals chart."""
    return [{'id': m['id'], 'for': m['for'], 'against': m['against'], 'result': m['result']}
            for m in reversed(recent) if m['result'] and isinstance(m['for'], int) and isinstance(m['against'], int)]


def games_view(d, now):
    """My games card from the server's `games` (my detail): the record, the numbers over every game that has them (mine
    and, when the listed games are those, the opponents' for a bar), the goals of each game for a chart, and each game
    with its score and box score. None while I have no game."""
    if not d or not d['recent']:
        return None
    st = d.get('stats')
    overall = None
    if st:
        t = st['totals']
        theirs = _their_avg(d['recent'], st['games'])
        overall = {'games': st['games'],
                   'avg': [{'key': k, 'label': label, 'value': _shown(k, st['avg'].get(k)),
                            'total': _shown(k, t.get(k)),
                            'them': _shown(k, theirs[k]) if k in theirs else None,
                            'share': _share(st['avg'].get(k), theirs.get(k)),
                            'better': 'low' if k in LESS_IS_BETTER else 'high'}
                           for k, label in H.BOX if k in st['avg']],
                   'rates': [{'label': label, **_rate(st['rates'][k])} for k, label in RATES
                             if st['rates'].get(k) is not None]}
    games = [{'id': m['id'], 'ago': ago(now - m['started']), 'status': m['status'], 'result': m['result'],
              'opponent': m['opponent']['name'], 'team': m['team'], 'opp_team': m['opp_team'], 'for': m['for'],
              'against': m['against'], 'rules': short_rules(m.get('rules')), 'mode': m.get('mode') or 'versus',
              'box': [{'label': r['label'], 'me': _shown(r['key'], r['me']), 'them': _shown(r['key'], r['them'])}
                      for r in m.get('box') or []], 'cells': replay_cells(m.get('box')), **_woc_of(m)} for m in d['recent']]
    return {'w': d['w'], 'l': d['l'], 'played': d['played'], 'gf': d['gf'], 'ga': d['ga'], 'overall': overall,
            'shootout': shootout_view(d.get('shootout')), 'woc': woc_view(d.get('woc')), 'games': games,
            'with_stats': sum(1 for g in games if g['box']), 'chart': goals_chart(d['recent'])}


def shootout_view(so):
    """My Shootout numbers: {games, line, rates}, or None before a Shootout with the game's numbers."""
    if not so:
        return None
    line = f"Scored {so['goals']} on {so['shots']} attempts"
    if so['faced']:
        line += f", allowed {so['allowed']} on {so['faced']}"
    return {'games': so['games'], 'line': line,
            'rates': [{'label': label, 'value': f"{so['rates'][k]:g}%"} for k, label in (('shooting', 'Scoring'),
                                                                                      ('saving', 'Saves'))
                      if so['rates'].get(k) is not None]}


# World of Chel (v1.00.0): each player's own line from the game's report, skater and goalie numbers apart (owner
# 2026-11-24: goalies get their own metrics). PIM waits for the first live report with penalties (skpim's unit).

def _plusmin(n):
    return f'{n:+d}' if n else '±0'


svpct_text = H.svpct_text


def woc_line_text(line):
    """One WoC game's line in a few words, None without one: 'SV 18/20 .900, GA 2' (goalie), 'G 1 A 2 +1' (skater)."""
    if not isinstance(line, dict):
        return None
    if line.get('role') == H.GOALIE:
        if not line.get('shots'):
            return f"GA {line.get('ga', 0)}"
        return f"SV {line['saves']}/{line['shots']} {svpct_text(line.get('svpct'))}, GA {line.get('ga', 0)}"
    return f"G {line.get('g', 0)} A {line.get('a', 0)} {_plusmin(line.get('plusmin', 0))}"


def _of(saves, shots, pct):
    return f'{saves}/{shots} ({svpct_text(pct)})'


def woc_view(woc):
    """My World of Chel numbers, `skater` and `goalie` apart, each shown only with games: {games, record, cells, extra}
    ([{label, value}]). None before a WoC game that carries my line (or from a server without them)."""
    if not isinstance(woc, dict):
        return None
    sk, gl = woc.get(H.SKATER), woc.get(H.GOALIE)
    out = {'skater': None, 'goalie': None}
    if sk:
        cells = (('GP', sk['gp']), ('G', sk['g']), ('A', sk['a']), ('PTS', sk['pts']), ('+/-', _plusmin(sk['plusmin'])),
                 ('Shots', sk['shots']), ('Hits', sk['hits']), ('PPG', sk['ppg']), ('SHG', sk['shg']), ('GWG', sk['gwg']))
        extra = (('Shooting', f"{sk['shooting']:g}%" if sk.get('shooting') is not None else None),
                 ('Takeaways', sk['tk']), ('Giveaways', sk['gv']), ('Blocked shots', sk['bs']))
        out['skater'] = {'games': sk['gp'], 'record': f"{sk['w']}–{sk['l']}",
                         'cells': [{'label': k, 'value': str(v)} for k, v in cells],
                         'extra': [{'label': k, 'value': str(v)} for k, v in extra if v is not None]}
    if gl:
        cells = (('GP', gl['gp']), ('Shots against', gl['shots']), ('Saves', gl['saves']), ('GA', gl['ga']),
                 ('SV%', svpct_text(gl['svpct'])), ('GAA', f"{gl['gaa']:.2f}" if gl.get('gaa') is not None else '-'),
                 ('Shutouts', gl['so']))
        extra = []
        for label, shots, saves, pct in (('Breakaways', gl['brk_shots'], gl['brk_saves'], gl['brk_svpct']),
                                         ('Penalty shots', gl['pen_shots'], gl['pen_saves'], gl['pen_svpct']),
                                         ('Shootout', gl['so_shots'], gl['so_saves'], gl['so_svpct'])):
            if shots:
                extra.append({'label': label, 'value': _of(saves, shots, pct)})
        extra += [{'label': 'Desperation saves', 'value': str(gl['dsaves'])},
                  {'label': 'Poke checks', 'value': str(gl['pokes'])}]
        out['goalie'] = {'games': gl['gp'], 'record': f"{gl['w']}–{gl['l']}",
                         'cells': [{'label': k, 'value': str(v)} for k, v in cells], 'extra': extra}
    return out if out['skater'] or out['goalie'] else None


def _woc_of(m):
    """A recent row's WoC part: {line, pos} (the text and G or the skater's position), {} for any other game."""
    line = m.get('line')
    if not isinstance(line, dict):
        return {}
    return {'line': woc_line_text(line), 'pos': line.get('pos')}


def review_view(rv):
    """The opened review (the server's, already worded), None when none is open."""
    if not isinstance(rv, dict):
        return None
    return {k: rv.get(k) for k in ('match', 'won', 'headline', 'opponent', 'team', 'opp_team', 'for', 'against', 'rating',
                                   'tier', 'tags', 'facts', 'tips', 'has_stats')}


def _count(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def totals_view(t):
    """The Online card's line (1.02): {'online': n or None, 'players': n, 'games': n} from the server's `totals`, None
    when the server sends none (before 1.02) or an odd one; the line is then hidden. `online` None hides that part."""
    if not isinstance(t, dict) or _count(t.get('players')) is None or _count(t.get('games')) is None:
        return None
    return {'online': _count(t.get('online')), 'players': t['players'], 'games': t['games']}


def build(raw, now, supported=True, error='', busy=False, entering=None, form_error='', seen=None, review=None):
    """The slice's `history`: {supported, loaded, error, busy, matches, players, detail, form, rating, banner, review,
    totals}."""
    out = {'supported': supported, 'loaded': raw is not None, 'error': error, 'busy': busy,
           'matches': [], 'players': [], 'detail': None, 'games': None, 'form': None, 'rating': None, 'banner': None,
           'review': review_view(review), 'ladder': ladder(None), 'totals': None}
    if raw is None:
        return out
    you = raw.get('me')
    out['totals'] = totals_view(raw.get('totals'))
    out['matches'] = [match_row(m, you, now) for m in raw.get('matches') or []]
    out['players'] = [player_row(r, you) for r in raw.get('players') or []]
    out['detail'] = detail_view(raw.get('detail'), you, now)
    out['games'] = games_view(raw.get('games'), now)
    out['rating'] = rating_view(raw.get('rating'))
    out['ladder'] = ladder(out['rating'])
    out['banner'] = banner_for(out['matches'], seen)
    if entering is not None:
        row = next((m for m in out['matches'] if m['id'] == entering and m['entry']), None)
        if row:
            out['form'] = {'match': row['id'], 'teams': H.TEAMS, 'error': form_error, **row['entry']}
    return out
