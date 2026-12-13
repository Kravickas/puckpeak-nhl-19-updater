"""1.03 A2: the online uploader. A live match's frames go to the NJ replay store with the match's ticket, over HTTPS
pinned to the store's certificate. Nothing else is sent: the ticket, frames and (when changed) the match's meta.

Frame contract (decimetres, X across, Z along, centre (0, 0); epoch milliseconds):
  puck     [[ms, x, z], ...]
  skaters  [[ms, [x, z, x, z, ...] home, [x, z, ...] away], ...]   at most 7 skaters a side (14 numbers)
  meta     {teams: [home, away], period, clock, score: [home, away], shots?: [home, away]}    optional, sent when it changes

A frame source (the sampler in livegame.py plugs in here) has:
  frames() -> {'puck': [...], 'skaters': [...]}   the frames since its last call (empty lists when none)
  meta()   -> the meta dict above, or None
"""
import hashlib
import http.client
import json
import math
import re
import ssl
import threading
import time
import urllib.parse

TIMEOUT = 8.0           # seconds for one store call
TICK = 1.0              # seconds between uploads
BACKOFF = 3.0           # seconds after a 429 or 409
REFUSE_LIMIT = 5        # bodies refused (400) in a row before the upload ends
BUFFER = 120            # frames kept per kind while the store cannot be reached (oldest dropped)
MAX_ABS = 400           # decimetres: |x| and |z| bound (the rink is 200 x 85 ft / 61 x 26 m; the bound is the cap)
MAX_SIDE = 7            # skaters a side
MAX_REPLY = 1 << 20     # bytes the app reads from a live answer
MAX_REPLAY = 16 << 20  # bytes the app reads from a replay file
PIN = re.compile(r'^[0-9a-fA-F]{64}$')
SEATS = (0, 1)          # a ticket's side: 0 home, 1 away (as the server signs it)
SIDES = ('home', 'away')  # the two sides' names in a replay document
TEAM = re.compile(r'^[A-Z]{2,4}$')


class ReplayError(ValueError):
    """A value the app will not use (a ticket, a reply, a frame)."""


class PinError(OSError):
    """The store's certificate is not the ticket's pin, or the URL is not https."""


class FrameSource:
    """The interface a frame source offers (see the module doc). Subclasses override both methods."""

    def frames(self):
        return {'puck': [], 'skaters': []}

    def meta(self):
        return None


class FakeSource(FrameSource):
    """A scripted source for tests: `batches` is a list of frames() answers, `meta_value` what meta() returns."""

    def __init__(self, batches=(), meta_value=None):
        self.batches = list(batches)
        self.meta_value = meta_value

    def frames(self):
        if self.batches:
            return self.batches.pop(0)
        return {'puck': [], 'skaters': []}

    def meta(self):
        return self.meta_value


def valid_int(value, low, high):
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def clean_ticket(ticket):
    """A ticket {url, pin, match, side, exp, sig} re-checked: https url, 64-hex pin, a match id, a side, an expiry
    (epoch seconds) and a signature string. Returns a fresh dict with those keys only."""
    if not isinstance(ticket, dict):
        raise ReplayError('no ticket')
    url, pin, sig = ticket.get('url'), ticket.get('pin'), ticket.get('sig')
    if not isinstance(url, str) or not url.startswith('https://') or len(url) > 300:
        raise ReplayError('ticket url')
    if not isinstance(pin, str) or not PIN.match(pin):
        raise ReplayError('ticket pin')
    if not valid_int(ticket.get('match'), 1, 10 ** 12) or isinstance(ticket.get('side'), bool) or ticket.get('side') not in SEATS:
        raise ReplayError('ticket match or side')
    if not valid_int(ticket.get('exp'), 0, 10 ** 12) or not isinstance(sig, str) or not 0 < len(sig) <= 200:
        raise ReplayError('ticket expiry or signature')
    return {'url': url, 'pin': pin.lower(), 'match': ticket['match'], 'side': ticket['side'],
            'exp': ticket['exp'], 'sig': sig}


def _number(value):
    return valid_int(value, -MAX_ABS, MAX_ABS)


def clean_puck(rows, limit=BUFFER * 50):
    """[[ms, x, z], ...] re-checked: ints, |x| and |z| within MAX_ABS, ms rising. Bad rows are dropped."""
    out, last = [], -1
    if not isinstance(rows, list):
        return out
    for row in rows[:limit]:
        if not isinstance(row, list) or len(row) != 3:
            continue
        ms, x, z = row
        if not valid_int(ms, 0, 10 ** 15) or ms <= last or not _number(x) or not _number(z):
            continue
        out.append([ms, x, z])
        last = ms
    return out


def _side(value):
    if not isinstance(value, list) or len(value) > 2 * MAX_SIDE or len(value) % 2:
        return None
    if not all(_number(v) for v in value):
        return None
    return list(value)


def clean_skaters(rows, limit=BUFFER * 50):
    """[[ms, [x, z, ...] home, [x, z, ...] away], ...] re-checked: as clean_puck, and each side at most MAX_SIDE
    skaters (flat x, z pairs). A row with a bad side is dropped."""
    out, last = [], -1
    if not isinstance(rows, list):
        return out
    for row in rows[:limit]:
        if not isinstance(row, list) or len(row) != 3:
            continue
        ms, home, away = row
        home, away = _side(home), _side(away)
        if not valid_int(ms, 0, 10 ** 15) or ms <= last or home is None or away is None:
            continue
        out.append([ms, home, away])
        last = ms
    return out


# U8 (1.03): the pause screen's team stats, [home, away] each (time on attack and penalty minutes in seconds); a bad
# one is dropped alone. The store keeps the same names (overtime_server/replay_store.py STATS).
STATS = {'hits': 999, 'passes': 9999, 'passes_done': 9999, 'faceoffs': 999, 'attack': 36000, 'pim': 36000,
         'pp_goals': 99, 'pp_chances': 99}


def clean_meta(meta):
    """The meta re-checked: teams (codes), period 0-8, clock 0-3600 seconds, score 0-99 a side. Unknown keys dropped.
    Returns None when nothing usable is there."""
    if not isinstance(meta, dict):
        return None
    out = {}
    teams = meta.get('teams')
    if isinstance(teams, list) and len(teams) == 2 and all(isinstance(t, str) and TEAM.match(t) for t in teams):
        out['teams'] = list(teams)
    if valid_int(meta.get('period'), 0, 8):
        out['period'] = meta['period']
    if valid_int(meta.get('clock'), 0, 3600):
        out['clock'] = meta['clock']
    score = meta.get('score')
    if isinstance(score, list) and len(score) == 2 and all(valid_int(s, 0, 99) for s in score):
        out['score'] = list(score)
    shots = meta.get('shots')
    if isinstance(shots, list) and len(shots) == 2 and all(valid_int(s, 0, 199) for s in shots):
        out['shots'] = list(shots)
    for key, top in STATS.items():
        v = meta.get(key)
        if isinstance(v, list) and len(v) == 2 and all(valid_int(s, 0, top) for s in v):
            out[key] = list(v)
    return out or None


def _context():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE         # the pin below is the check (self-signed store certificate)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def pinned_call(url, pin, method, path, body=None, timeout=TIMEOUT, limit=MAX_REPLY):
    """One HTTPS call to `url` + `path`, only if the server's certificate has SHA-256 == `pin`. Returns (status, raw
    bytes). OSError for a network failure (PinError for a wrong certificate or a non-https url); the body is capped
    at `limit` bytes. The check runs after the handshake, before anything is sent."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != 'https' or not parts.hostname or not isinstance(pin, str) or not PIN.match(pin):
        raise PinError('not an https url with a pin')
    conn = http.client.HTTPSConnection(parts.hostname, parts.port or 443, timeout=timeout, context=_context())
    try:
        conn.connect()
        der = conn.sock.getpeercert(binary_form=True)
        if not der or hashlib.sha256(der).hexdigest() != pin.lower():
            raise PinError('the store certificate is not the ticket pin')
        data = None if body is None else json.dumps(body).encode()
        headers = {'Accept': 'application/json'}
        if data is not None:
            headers['Content-Type'] = 'application/json'
        conn.request(method, parts.path.rstrip('/') + path, body=data, headers=headers)
        resp = conn.getresponse()
        raw = resp.read(limit + 1)
        if len(raw) > limit:
            raise ReplayError('reply too large')
        return resp.status, raw
    finally:
        conn.close()


def _finite_clock(clock):
    now = clock()
    return now if isinstance(now, (int, float)) and math.isfinite(now) else 0.0


class Uploader:
    """Sends one live match's frames to its ticket's store. `tick()` does one pass (tests call it); `start()` runs
    passes every TICK seconds on a daemon thread until the ticket expires, the store refuses, or `stop()`.
    `reason` says why it ended (None while it runs)."""

    def __init__(self, ticket, source, clock=time.time, timeout=TIMEOUT):
        self.ticket = clean_ticket(ticket)
        self.source = source
        self.clock = clock
        self.timeout = timeout
        self.lock = threading.Lock()
        self.puck, self.skaters = [], []
        self.last = {'p': None, 's': None}  # ms of the newest frame taken in, so every body rises across pulls
        self.meta, self.meta_sent = None, None
        self.reason = None
        self.sent = 0
        self.refused = 0                    # 400s in a row (a bad body is dropped; REFUSE_LIMIT of them end it)
        self._stop = threading.Event()
        self.thread = None

    @property
    def match(self):
        return self.ticket['match']

    def alive(self):
        return self.reason is None and not self._stop.is_set()

    def renew(self, ticket):
        """The server signs a fresh ticket (a later `exp`) on every answer. One for the same store, match and seat
        replaces this upload's ticket and keeps its buffer: True. Anything else (or a ticket that does not check): False."""
        try:
            new = clean_ticket(ticket)
        except ReplayError:
            return False
        with self.lock:
            old = self.ticket
            if any(new[k] != old[k] for k in ('url', 'pin', 'match', 'side')):
                return False
            if new['exp'] > old['exp']:
                self.ticket = new
        return True

    def start(self):
        with self.lock:
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, daemon=True, name='replay-upload')
                self.thread.start()
        return self

    def stop(self, reason='stopped'):
        with self.lock:
            if self.reason is None:
                self.reason = reason
        self._stop.set()

    def _run(self):
        while self.alive():
            delay = self.tick()
            if delay is None or self._stop.wait(delay):
                break

    def _pull(self):
        try:
            got = self.source.frames()
            meta = clean_meta(self.source.meta())
        except Exception:  # noqa: BLE001 - a source bug stops this upload only (no frame data in the reason)
            self.stop('source error')
            return
        if isinstance(got, dict):
            with self.lock:
                self.puck = (self.puck + self._rising('p', clean_puck(got.get('puck'))))[-BUFFER:]
                self.skaters = (self.skaters + self._rising('s', clean_skaters(got.get('skaters'))))[-BUFFER:]
        if meta is not None:
            with self.lock:
                self.meta = meta

    def _rising(self, kind, rows):
        """The rows newer than the newest taken in before (a clock step back, a send that failed between pulls: the
        store refuses a body whose ms do not rise)."""
        out = []
        for row in rows:
            if self.last[kind] is None or row[0] > self.last[kind]:
                self.last[kind] = row[0]
                out.append(row)
        return out

    def tick(self):
        """One pass: pull what the source has, then send. Returns the seconds to wait before the next pass, or None
        when the upload has ended."""
        if not self.alive():
            return None
        if _finite_clock(self.clock) >= self.ticket['exp']:
            self.stop('ticket expired')
            return None
        self._pull()
        if not self.alive():
            return None
        with self.lock:
            puck, skaters, meta = list(self.puck), list(self.skaters), self.meta
        if not puck and not skaters:
            return TICK
        body = {'ticket': dict(self.ticket), 'now': int(_finite_clock(self.clock) * 1000),
                'puck': puck, 'skaters': skaters}
        if meta is not None and meta != self.meta_sent:
            body['meta'] = meta
        try:
            status, _ = pinned_call(self.ticket['url'], self.ticket['pin'], 'POST', '/frames', body=body,
                                    timeout=self.timeout, limit=4096)
        except PinError:
            self.stop('certificate')
            return None
        except (OSError, ReplayError):
            return TICK                      # unreachable: keep the buffer (oldest dropped), try again
        if status in (409, 429):
            return BACKOFF                   # 409: the other player's app reports this match now; it may stop
        if 200 <= status < 300 or status == 400:
            with self.lock:
                self.puck = self.puck[len(puck):]
                self.skaters = self.skaters[len(skaters):]
                if status == 400:
                    self.refused += 1        # a body the store will not take: drop it, not the whole upload
                else:
                    self.refused = 0
                    self.sent += len(puck) + len(skaters)
            if status == 400:
                if self.refused >= REFUSE_LIMIT:
                    self.stop('refused 400')
                    return None
                return TICK
            self.meta_sent = meta
            return TICK
        if 400 <= status < 500:
            self.stop('refused %d' % status)  # 404: the match or ticket is unknown to the store
            return None
        return TICK                          # a server error: keep the buffer, try again


def fetch_live(url, pin, since, ids, timeout=TIMEOUT):
    """GET the store's live answer for `ids` since `since` (ms). Returns the parsed JSON (the caller re-checks it)."""
    query = urllib.parse.urlencode({'since': int(since), 'ids': ','.join(str(int(i)) for i in ids)})
    status, raw = pinned_call(url, pin, 'GET', '/live?' + query, timeout=timeout, limit=MAX_REPLY)
    if status != 200:
        raise ReplayError('store answered %d' % status)
    try:
        return json.loads(raw)
    except ValueError:
        raise ReplayError('store sent no JSON') from None
