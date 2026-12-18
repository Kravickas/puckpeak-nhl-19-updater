"""Opt-in crash and early-end reports (0.81.0, plan WP4). The server side is docs/notes/reports.md (POST /app/report,
GET /app/report/wanted); the body is gzip of UTF-8 JSON {"v": 1, "reason", "meta", "log"}, a 'cpu' report (Check my
CPU) also "attach": {"name", "b64"}, one from the Logs window (1.01) also "files": {name: text} (servers before 1.01
check the four keys and keep the rest as it came). From 1.03 a crash, early-end or manual report also carries the save
folders the game used, zipped under "attach" (pack_saves, build_report: owner 2026-12-09).

Nothing here is sent by itself: multiplayer_ctl asks for it (automatic after a crash while reports are on: 1.01 turns
them on unless the player said no, multiplayer_ctl.reports_on; the Logs window and the manual button always). scrub() takes out the player's own paths, names, addresses and e-mail addresses, and (own_secrets)
the ShadNet Online IDs, passwords and tokens of users.json, before a log leaves the PC. Standard library only (plus the app's own small modules for the meta).
"""
import base64
import gzip
import hashlib
import io
import ipaddress
import json
import os
import platform
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

from overtime_core import net

from .. import VERSION
from . import boost, crosscpu, gamesetup

REASONS = ('crash', 'early_end', 'manual', 'cpu', 'first_run')     # first_run: firstrun.py (Linux, macOS)
HEAD_LINES, TAIL_LINES = 3000, 20000    # the log's first and last lines (the middle is left out)
LOG_BODY = 2 << 20                      # the body without saves (gzip): every server's limit, the one before 1.03
MAX_BODY = 8 << 20                      # the body with the saves (gzip), a 1.03 server's limit
MAX_RAW = 20 << 20                      # the unpacked JSON, the server's limit
META_KEYS, META_KEY, META_TEXT = 64, 40, 300
SEND_TIMEOUT, WANT_TIMEOUT = 60, 8
# a fault line: shadPS4's SignalHandler line (docs/notes/network-stats-crash.md), any <Critical> line (assertions;
# Linux: "Unhandled access violation")
FAULT = re.compile(r'<Critical>|Unhandled Exception code 0x[0-9A-Fa-f]+|Unhandled access violation')
# lines that say the game went on: shadPS4's play-time line (each minute on some builds) and Native v3's recorder and
# pipeline lines (each 10 s)
TICK = re.compile(r'UpdatePlayTime: Playing time|\(last 10 s\)')
# 1.02 C6 (docs/notes/reports-101-20261203.md): the emulator logs first-chance C++ throws (0xe06d7363) it catches and
# goes on from, so a fault line is the crash only among the log's last END_LINES lines with no tick after it
END_LINES = 20
END_CHARS = 1 << 18                     # the end lines are read from the log's last 256 KiB (no split of 20 MB logs)
SIGNAL = re.compile(r'\((?P<thread>[^()\r\n]*)\) signals\.cpp:\d+ SignalHandler: Unhandled Exception code '
                    r'0x[0-9A-Fa-f]+ at (?P<address>0x[0-9A-Fa-f]+)')
LINUX_SIGNAL = re.compile(r"Unhandled access violation(?: in thread '(?P<thread>[^'\r\n]*)')? at code address "
                          r"(?P<address>0x[0-9A-Fa-f]+)")
THREAD = re.compile(r'<Critical> \((?P<thread>[^()\r\n]*)\)')
# the modules the game loaded, from shadPS4's linker lines (an address is named module+offset: the bases move per run)
MODULE = re.compile(r'LoadModuleToMemory: (?:Loading module (?P<name>\S+) to (?P<base>0x[0-9A-Fa-f]+)'
                    r'|base_size \.+: (?P<size>0x[0-9A-Fa-f]+))')
# 1.04 (docs/release/v1.04.0-crashes.md): the 1.04 emulator's crash dump, written after the fault line: where the
# faulting instruction is (module+offset and the instruction) and the return addresses into game modules on the stack
DUMP_AT = re.compile(r'Overtime crash at: (?P<at>[^\r\n]+)')
DUMP_STACK = re.compile(r'Overtime crash stack: (?P<stack>[^\r\n]+)')
RES_APPLIED = re.compile(r'Applied patch: Resolution \d+x(\d+)')     # a Resolution block the emulator applied
DMEM_APPLIED = re.compile(r'extraDmemInMbytes is (\d+) MB')          # the Additional DMem the emulator used
SCREEN = re.compile(r'open: path = (\S+)\.lreq\s')      # a UI screen the game opened (no nested repeats: 20 MB logs)
# the mode from the mounted saves (the last career save mounted): save folder prefix, lower case -> words
MODES = (('beapro', 'Be a Pro'), ('beagm', 'Franchise'), ('season', 'Season'), ('threeonthree', 'Threes'))
# what a crash was from its exit code when the log names nothing (Windows NTSTATUS; Linux/macOS: -signal or 128+signal)
NT_KINDS = {0xC0000005: 'memory error', 0xC0000409: 'emulator stopped itself', 0x80000003: 'emulator check failed',
            0xC000001D: 'bad instruction', 0xCFFFFFFF: 'stopped responding', 0xC0000094: 'divide by zero'}
SIGNAL_KINDS = {11: 'memory error', 6: 'emulator stopped itself', 5: 'emulator check failed', 4: 'bad instruction'}
# what a crash was, in words, from its line or the end lines (Linux: "Unhandled access violation" is <Critical>)
KINDS = ((re.compile(r'Shader binary info not found'), 'shader error'),
         # 1.05 (docs/notes/emu-7109-regressions.md): Windows could not commit the game's memory (page file too small)
         (re.compile(r'paging file is too small'), 'page file too small'),
         (re.compile(r'Unhandled Exception code 0x[cC]0000094'), 'divide by zero'),
         (re.compile(r'Device lost'), 'graphics device lost'),
         # 1.04 G2: the emulator's Vulkan checks (device lost without its own line, a failed Vulkan call)
         (re.compile(r'(?:vk_\w+|texture_cache)\.(?:cpp|h):\d+ \w+: Assertion Failed'), 'graphics error'),
         (re.compile(r'Unhandled Exception code 0x[eE]06[dD]7363'), 'emulator error'),
         (re.compile(r'Unhandled Exception code 0x[cC]0000005|Unhandled access violation'), 'memory error'),
         (re.compile(r'Unhandled Exception code 0x[cC]000001[dD]'), 'bad instruction'),
         (re.compile(r'Assertion Failed'), 'emulator check failed'))
# the save folders the game mounted (shadPS4's fs.cpp Mount line), names only: which mode crashed (Franchise, Be a Pro)
MOUNT = re.compile(r"Mounted '/savedata\d*' -> '[^'\r\n]*[\\/]savedata[\\/][^\\/'\r\n]+[\\/]([^\\/'\r\n]+)'")
# several files in one report (1.01, plan C4: the server's FILES_MAX and FILE_NAME), each cut to its first and last lines
FILES_MAX = 16
FILE_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')   # \Z, not $: no name ending in a newline
FILE_HEAD, FILE_TAIL = 500, 3000
GPU_ID = re.compile(r'Vulkan gpuId: (\d+)')
DMEM_KEY = gamesetup.DMEM_KEY
EMAIL = re.compile(r'[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}')
IPV4 = re.compile(r'(?<![\w.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?![\w]|\.\d)')
IPV6 = re.compile(r'(?<![0-9A-Za-z:.])[0-9A-Fa-f:]{2,}(?![0-9A-Za-z:.])')
MIN_NAME = 3
MIN_SECRET = 4
SECRET = '<secret>'


class ReportError(Exception):
    """A report that did not go. `str(err)` is the text to show the player."""


class TooBig(ReportError):
    """The server said 413: a server before 1.03 takes LOG_BODY at most (the report goes again without the saves)."""


class Unreachable(ReportError):
    """No answer: the server could not be reached or closed the connection while the body went. A server before 1.03
    answers a body past its LOG_BODY with 413 before reading it and closes, so a sender of a few MB often sees only
    the closed connection (WinError 10053), not the 413."""


class ServerError(ReportError):
    """The server (or the proxy in front of it) answered 5xx. A proxy whose upstream closed on a big body may say 502
    where the server said 413, so a report with saves goes again without them on this too."""

    def __init__(self, text, code):
        super().__init__(text)
        self.code = code


# --- scrubbing -----------------------------------------------------------------------------------------------------

def _short_path(path):
    """Windows' short (8.3) name of `path` (C:\\Users\\JOHNSM~1, as %TEMP% often has it), or ''. Never raises."""
    if sys.platform != 'win32' or not path:
        return ''
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(1024)
        n = ctypes.windll.kernel32.GetShortPathNameW(str(path), buf, len(buf))
        return buf.value if 0 < n < len(buf) else ''
    except Exception:   # noqa: BLE001 (a look must never stop a report)
        return ''


def _home_pattern():
    """The home folder by its name and (Windows) its short 8.3 name, any slashes, any case (1.01 round F)."""
    home = os.environ.get('USERPROFILE') or os.path.expanduser('~') or ''
    alts = []
    for path in (home, _short_path(home)):
        parts = [p for p in re.split(r'[\\/]+', path) if p]
        alt = r'[\\/]+'.join(re.escape(p) for p in parts)
        if alt and alt.casefold() not in (a.casefold() for a in alts):
            alts.append(alt)
    if not alts:
        return None
    return re.compile('|'.join(f'(?:{a})' for a in sorted(alts, key=len, reverse=True)), re.IGNORECASE)


def _word(name):
    return re.compile(r'(?<![\w])' + re.escape(name) + r'(?![\w])', re.IGNORECASE)


def _ipv6(match):
    text = match.group(0)
    if text.count(':') < 2:
        return text
    try:
        ipaddress.IPv6Address(text)
    except ValueError:
        return text             # a time (19:11:44) or some other run of hex and colons
    return '<ip>'


def _extra(text, extra):
    """The (value, placeholder) pairs of own_secrets, longest first: a secret (<secret>) of MIN_SECRET or more
    characters wherever it stands, exactly; a name of MIN_NAME or more as a whole word, any case."""
    for value, placeholder in sorted(extra or (), key=lambda p: -len(p[0] or '')):
        if not isinstance(value, str) or not isinstance(placeholder, str):
            continue
        if placeholder == SECRET:
            if len(value) >= MIN_SECRET:
                text = text.replace(value, SECRET)
                quoted = json.dumps(value)[1:-1]        # as a JSON file writes it ("a\"b", "c\\d"): 1.01 review
                if quoted != value:
                    text = text.replace(quoted, SECRET)
        elif len(value) >= MIN_NAME:
            text = _word(value).sub(placeholder, text)
    return text


def _own_names(system=None, node=platform.node):
    """[(the user's or the computer's name, its placeholder)]: Windows names them in USERNAME and COMPUTERNAME; Linux
    and macOS in USER / LOGNAME and the host name (with and without its domain)."""
    found = [((os.environ.get('USERNAME') or '').strip(), '<user>'),
             ((os.environ.get('COMPUTERNAME') or '').strip(), '<pc>')]
    if (system or sys.platform) != 'win32':
        found += [((os.environ.get(env) or '').strip(), '<user>') for env in ('USER', 'LOGNAME')]
        try:
            host = (node() or '').strip()
        except OSError:
            host = ''
        found += [(host, '<pc>'), (host.split('.')[0], '<pc>')]
    seen, out = set(), []
    for name, placeholder in sorted(found, key=lambda p: -len(p[0])):
        if name and name.lower() not in seen:
            seen.add(name.lower())
            out.append((name, placeholder))
    return out


# shadPS4's sign-in lines name the Online ID: "ConnectUser: ... signed in npid='X'", "HandleLoginReply: Logged in
# npid='X'" (3-16 letters, digits, '-' or '_'; up to 32 taken)
NPID = re.compile(r"(npid=')[^'\r\n<]{1,32}(')")


def scrub(text, extra=()):
    """`text` with the player's home folder, user and computer names, e-mail addresses and IPv4 / IPv6 addresses
    replaced by <home>, <user>, <pc>, <email> and <ip>, and the `extra` (value, placeholder) pairs (own_secrets: the
    ShadNet Online ID, password, ...) by theirs. Hex numbers (0x56ea4b0), times and version strings stay, except a
    four-part version whose numbers are all 255 or less ("32.0.12.100"): it reads as an address and goes as <ip>
    (1.01 reviews: no word before four numbers proves they are not an address)."""
    if not text:
        return text or ''
    extra = list(extra or ())
    at = [p for p in extra if isinstance(p, (tuple, list)) and p and isinstance(p[0], str) and '@' in p[0]]
    text = _extra(text, at)                 # first, exactly: a password x@y.zz9Q is never cut into <email>9Q
    text = EMAIL.sub('<email>', text)       # then: jdoe@mail.com goes whole, not as <name>@mail.com or <user>@mail.com
    text = _extra(text, [p for p in extra if p not in at])
    text = NPID.sub(r"\1<npid>\2", text)   # an Online ID shadPS4 logged, even one no users.json holds now (round D)
    home = _home_pattern()
    if home is not None:
        text = home.sub('<home>', text)
    for name, placeholder in _own_names():
        if len(name) >= MIN_NAME:
            text = _word(name).sub(placeholder, text)
    text = IPV4.sub('<ip>', text)
    return IPV6.sub(_ipv6, text)


# --- the log -------------------------------------------------------------------------------------------------------

def _cut(lines, head, tail):
    if len(lines) <= head + tail:
        return '\n'.join(lines) + ('\n' if lines else '')
    cut = len(lines) - head - tail
    kept = lines[:head] + [f'--- {cut} lines left out (the log had {len(lines)}) ---'] + lines[len(lines) - tail:]
    return '\n'.join(kept) + '\n'


def cap_log(text, head=HEAD_LINES, tail=TAIL_LINES):
    """The first `head` and the last `tail` lines, with a one-line marker for how many were left out."""
    return _cut((text or '').splitlines(), head, tail)


def _code(exit_code):
    """The exit code as an int; None when there is none (a lobby game's end) or it is not a number."""
    return exit_code if isinstance(exit_code, int) and not isinstance(exit_code, bool) else None


def _end(log_text):
    """(the fault line that ended the log, that line and the lines after it): the last fault line among the log's last
    END_LINES lines with no tick line after it; ('', '') when there is none."""
    lines = (log_text or '')[-END_CHARS:].splitlines()[-END_LINES:]
    for i in range(len(lines) - 1, -1, -1):
        if TICK.search(lines[i]):
            break
        if FAULT.search(lines[i]):
            return lines[i].strip(), '\n'.join(lines[i:])
    return '', ''


def crashed(log_text, exit_code=None):
    """True when the game crashed (1.02 C6). With an exit code (Setup's Play): any but 0, whatever the log says. Without
    one (a lobby game's end): a fault line that ends the log (_end). A first-chance C++ throw the game plays on from
    is never a crash. Known gap: a lobby game's fail-fast that logs no fault line is not seen."""
    code = _code(exit_code)
    if code is not None:
        return code != 0
    return bool(_end(log_text)[0])


def crash_line(log_text, exit_code=None):
    """The fault line that ended the log (crashed()'s rule), at most META_TEXT chars; '' when there is none or the
    exit code was 0."""
    if _code(exit_code) == 0:
        return ''
    return _end(log_text)[0][:META_TEXT]


def _exit_kind(code):
    if code < -255:
        code &= 0xFFFFFFFF              # an NTSTATUS read as a signed number
    if code in NT_KINDS:
        return NT_KINDS[code]
    sig = -code if code < 0 else code - 128 if 128 < code < 160 else None
    return SIGNAL_KINDS.get(sig, 'crash')


def crash_kind(log_text, exit_code=None):
    """What the crash was, in words ('shader error', 'memory error', ...): from the fault line that ended the log and
    the lines after it, else from the exit code, else 'crash'; '' when crashed() is False."""
    code = _code(exit_code)
    if not crashed(log_text, code):
        return ''
    line, end = _end(log_text) if code != 0 else ('', '')
    at = DUMP_AT.search(end) if line else None
    if at and driver_module(at.group('at')):
        return 'graphics driver crash'
    for pattern, words in KINDS if line else ():
        if pattern.search(end):
            return words
    return _exit_kind(code) if code is not None else 'crash'


def saves_in(log_text):
    """The save folders the game mounted, names only, in the order first seen ('Profile0, RosterCustom0'); ''."""
    seen = []
    for m in MOUNT.finditer(log_text or ''):
        if m.group(1) not in seen:
            seen.append(m.group(1))
    return ', '.join(seen)


def mode_of(log_text):
    """The game mode from the last career save the game mounted ('Be a Pro', 'Franchise', 'Season', 'Threes'); ''."""
    for m in reversed(list(MOUNT.finditer(log_text or ''))):
        low = m.group(1).lower()
        for prefix, words in MODES:
            if low.startswith(prefix):
                return words
    return ''


def _modules(text):
    """[(name, base, size)] of the modules the log says the game loaded; one whose size was not logged is left out."""
    out, name, base = [], None, 0
    for m in MODULE.finditer(text):
        if m.group('name'):
            name, base = m.group('name'), int(m.group('base'), 16)
        elif name is not None:
            out.append((name, base, int(m.group('size'), 16)))
            name = None
    return out


def _where(address, text):
    """'module+0xoffset' for an address inside a module the game loaded, else 'emulator' (the emulator's own code or
    the system's); '?' when the log has no module map to tell (a log cut short or written by another build)."""
    modules = _modules(text)
    for name, base, size in modules:
        if base <= address < base + size:
            return f'{name}+{address - base:#x}'
    return 'emulator' if modules else '?'


def last_screen(log_text):
    """The last UI screen the game opened, as its folder and name ('fullcalendar/simmingpopup'); ''."""
    last = None
    for last in SCREEN.finditer(log_text or ''):
        pass
    if last is None:
        return ''
    return '/'.join(last.group(1).replace('\\', '/').split('/')[-2:])


def log_facts(log_text, exit_code=None):
    """The facts a report carries so reports sort themselves (1.02 C7): crash_line, crash_kind, thread, address,
    where (module+offset, 'emulator', or '?' without a module map), last_screen and mode. The crash ones are '' when crashed() is False;
    {} for an empty log."""
    text = log_text or ''
    if not text:
        return {}
    out = {'crash_line': '', 'crash_kind': '', 'thread': '', 'address': '', 'where': '',
           'last_screen': last_screen(text), 'mode': mode_of(text)}
    if not crashed(text, exit_code):
        return out
    out['crash_line'], out['crash_kind'] = crash_line(text, exit_code), crash_kind(text, exit_code)
    _, end = _end(text) if _code(exit_code) != 0 else ('', '')
    for key, pattern, group in (('crash_at', DUMP_AT, 'at'), ('stack', DUMP_STACK, 'stack')):
        m = pattern.search(end)
        if m:
            out[key] = m.group(group).strip()[:META_TEXT]
    line = out['crash_line']
    if line:
        m = SIGNAL.search(line) or LINUX_SIGNAL.search(line)
        if m and m.group('address'):
            out['thread'] = m.group('thread') or ''
            out['address'] = m.group('address')
            out['where'] = _where(int(m.group('address'), 16), text)
        else:
            out['where'] = 'emulator'
        if not out['thread']:
            m = THREAD.search(line)
            out['thread'] = m.group('thread') if m else ''
    if out['crash_kind'] == 'memory error' and dmem_short(text):
        out['crash_kind'] = 'resolution without its memory'
    return out


# 1.05 (docs/notes/rx580-div0-startup.md): the 1.05 emulator names the host module a crash is in; a GPU driver's
# own DLL there means the driver crashed (RX 580 2048SP, 2023 AMD driver: divide by zero building shaders)
DRIVERS = re.compile(r'^(amdvlk64|amdxc64|nvoglv64|nvgpucomp64|nvwgf2umx|igvk64|igc64|igxelpicd64|ig\w*icd64|vulkan-1)'
                     r'\.dll\+', re.I)


def driver_module(crash_at):
    """The GPU driver DLL a crash dump's 'at' names ('amdvlk64.dll'), or ''."""
    m = DRIVERS.match((crash_at or '').strip())
    return m.group(1).lower() + '.dll' if m else ''


def dmem_short(log_text):
    """True when the game ran a Resolution patch that needs Additional DMem (gamesetup.DMEM_FOR) and the emulator
    logged less than that (no extraDmemInMbytes line = 0). Lab g4b 2026-12-15: 1440p with none crashes at video start
    (libc.prx+0x19472, the 1.04 crash ledger's rgo4kvclp7); with 3500 it boots."""
    heights = [int(h) for h in RES_APPLIED.findall(log_text or '')]
    need = max((gamesetup.DMEM_FOR.get(h, 0) for h in heights), default=0)
    if not need:
        return False
    m = DMEM_APPLIED.search(log_text)
    return (int(m.group(1)) if m else 0) < need


# --- the meta ------------------------------------------------------------------------------------------------------

def _value(v, extra=()):
    if v is None or isinstance(v, (bool, int)):
        return v
    text = scrub(v if isinstance(v, str) else str(v), extra)
    return text[:META_TEXT]


def _meta(meta, extra=()):
    out = {}
    for key, v in list(meta.items())[:META_KEYS]:
        out[str(key)[:META_KEY]] = _value(v, extra)
    return out


def own_secrets(emu):
    """gamesetup.report_secrets (the ShadNet Online IDs, passwords, ...) of this emulator's user folder and of
    shadPS4's own folder (appdata), each pair once, for scrub's `extra`. Every report, kept game log and Logs zip takes
    out the same set (1.01 round D: a portable emulator's automatic report carried the Online ID kept only in shadPS4's
    folder). [] when neither can be read. Never raises."""
    out = []
    for where in ((lambda: gamesetup.emu_user_dir(emu)) if emu else None, gamesetup.appdata_dir):
        if where is None:
            continue
        try:
            for pair in gamesetup.report_secrets(where()):
                if pair not in out:
                    out.append(pair)
        except Exception:   # noqa: BLE001 (a look must never stop a report)
            pass
    return out


def _sha256_file(path):
    try:
        h = hashlib.sha256()
        with open(path, 'rb') as f:
            for chunk in iter(lambda: f.read(1 << 20), b''):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return '?'


def _dmem(user_dir):
    try:
        with open(gamesetup.custom_config_path(user_dir), encoding='utf-8-sig') as f:
            value = (json.load(f).get('General') or {}).get(DMEM_KEY)
        return value if isinstance(value, int) and not isinstance(value, bool) else None
    except (OSError, ValueError, AttributeError, gamesetup.SetupError):
        return None


def collect(emu, game_dir, log_text='', ext=None, match=None, more=None):
    """The meta of a report about this PC and the game that just ran: app version, emulator (exe sha, revision,
    vblank and neo, dmem, GPU id), CPU name and maker, AMD math key, the Cross-CPU check, the game's online version,
    the player's ShadNet id (ext) and the match id, then `more` ({key: value}: how the game was started, its exit
    code, the saves it used). Unknown values are '?' or None. Never raises."""
    out = {'app_version': VERSION, 'emu_sha256': '?', 'emu': '?', 'timing': '?', 'dmem': None, 'gpu_id': None,
           'cpu': '?', 'cpu_vendor': '?', 'amd_math': None, 'cross_cpu': '?', 'cross_why': '', 'online': '?',
           'ext': ext if isinstance(ext, int) and not isinstance(ext, bool) else None,
           'match': match if isinstance(match, int) and not isinstance(match, bool) else None}
    checks = (
        ('emu_sha256', lambda: _sha256_file(emu) if emu else '?'),
        ('cpu', lambda: gamesetup.cpu_name() or '?'),
        ('cpu_vendor', gamesetup.cpu_vendor),
        ('online', lambda: gamesetup.online_version(game_dir)[1] if game_dir else '?'),
        ('gpu_id', lambda: int(GPU_ID.search(log_text).group(1)) if GPU_ID.search(log_text or '') else None),
    )
    for key, fn in checks:
        try:
            out[key] = fn()
        except Exception:   # noqa: BLE001 (a look must never stop a report)
            pass
    if emu:
        try:
            ident = gamesetup.emulator_identity(emu) or {}
            out['emu'], out['timing'] = ident.get('emu', '?'), ident.get('timing', '?')
            out['emu_custom'] = boost.custom(out['emu'])     # 1.02 C8: a build Overtime does not make
        except Exception:   # noqa: BLE001
            pass
        try:
            user = gamesetup.emu_user_dir(emu)
            out['dmem'] = _dmem(user)
            out['amd_math'] = gamesetup.amd_math_on(user)
            boot = crosscpu.last_boot(emu)
            if boot:
                out['cross_cpu'], out['cross_why'] = boot['state'], boot.get('why', '')
        except Exception:   # noqa: BLE001
            pass
    if log_text:    # 1.02 C7: the crash's line, kind, thread, place, last screen and mode (the exit code from `more`)
        try:
            out.update(log_facts(log_text, (more or {}).get('exit_code')))
        except Exception:   # noqa: BLE001
            pass
    for key, v in (more or {}).items():
        out[key] = v
    return _meta(out)


def _files(files, extra):
    """{name: text} of at most FILES_MAX files with a name the server takes, each cut to FILE_HEAD + FILE_TAIL lines and
    scrubbed; others are left out."""
    out = {}
    for name, text in (files or {}).items():
        if len(out) >= FILES_MAX:
            break
        if isinstance(name, str) and FILE_NAME.match(name) and isinstance(text, str):
            out[name] = scrub(_cut(text.splitlines(), FILE_HEAD, FILE_TAIL), extra)
    return out


def build(reason, log_text, meta, extra=(), attach=None, files=None):
    """The gzip body of one report without saves (build_report)."""
    return build_report(reason, log_text, meta, extra, attach, files)[0]


def build_report(reason, log_text, meta, extra=(), attach=None, files=None, saves=None):
    """(gzip body of one report, whether `saves` is in it). The log is cut to HEAD_LINES + TAIL_LINES, scrubbed (with
    `extra`, see scrub), and cut further when the gzip body would pass LOG_BODY (or the JSON MAX_RAW). attach: (file name, bytes) of a file
    that holds no personal data (Check my CPU's result zip), sent whole as base64 under 'attach', never scrubbed (a
    replacement would break it); the server keeps the body as it came. files: {name: text} of more text files (the
    Logs window: the app's logs, NHL 19's settings, the system), each cut and scrubbed (_files); when the body is too
    big the last files go first, then the log is cut further. saves: the zip of pack_saves, added under 'attach' after
    the rest fits LOG_BODY, so a save never costs the log and the report still fits an older server without it; left
    out (meta saves_left_out) when the body with it would pass MAX_BODY."""
    if reason not in REASONS:
        raise ValueError(f'unknown report reason {reason!r}')
    lines = (log_text or '').splitlines()
    extra = list(extra or ())
    clean = _meta(meta or {}, extra)
    more = _files(files, extra)
    # a result zip is LZMA already: its body is about its own size (a CPU with three core types: about 1.2 MB)
    if attach is not None and saves is not None:
        raise ValueError('a report has one attachment')
    if attach is not None and len(attach[1]) > LOG_BODY:
        raise ReportError('The file is too big to send.')
    added = {} if attach is None else {'attach': {'name': str(attach[0])[:80],
                                                  'b64': base64.b64encode(attach[1]).decode('ascii')}}
    if added:   # with no log at all: refused at once, not after halving the log down to nothing
        bare = json.dumps({'v': 1, 'reason': reason, 'meta': clean, 'log': '', **added}).encode('utf-8')
        if len(gzip.compress(bare, 9)) > LOG_BODY:
            raise ReportError('The file is too big to send.')
    head, tail = HEAD_LINES, TAIL_LINES
    while True:
        doc = {'v': 1, 'reason': reason, 'meta': clean, 'log': scrub(_cut(lines, head, tail), extra), **added}
        if more:
            doc['files'] = more
        raw = json.dumps(doc, ensure_ascii=False).encode('utf-8')
        body = gzip.compress(raw, 9)
        if len(body) <= LOG_BODY and len(raw) < MAX_RAW:
            break
        if more:
            more.pop(next(reversed(more)))      # the last file first: the log stays whole as long as it can
            clean['files_left_out'] = clean.get('files_left_out', 0) + 1    # so the server's copy says so
            continue
        if head == 0 and tail == 0:
            if added:       # the file alone does not fit: say so here, not as the server's 413
                raise ReportError('The file is too big to send.')
            break
        if tail:
            tail //= 2
        else:
            head //= 2
    if saves is None:
        return body, False
    full = json.dumps({**doc, 'attach': {'name': SAVES_NAME, 'b64': base64.b64encode(saves).decode('ascii')}},
                      ensure_ascii=False).encode('utf-8')
    if len(full) < MAX_RAW:
        packed = gzip.compress(full, 6)     # base64 of a packed save: level 9 buys nothing here
        if len(packed) <= MAX_BODY:
            return packed, True
    # again without them, fitted with the meta that says so (the save_* lines no longer say 'in this report')
    return build_report(reason, log_text, saves_not_sent(meta, 'too big'), extra, attach, files)[0], False


# --- the game's save files (1.03, owner 2026-12-09: "we need overtime to get us file we need") ---------------------
# A crash, early-end or manual report carries the save folders the game mounted, so a crash in a player's roster or
# career can be checked offline without asking for the files: DATA and INDEX of each (all overtime_core.savefile reads;
# never sce_sys, whose icon is the game's art), zipped as SAVES_NAME with a SAVES_LIST manifest. A save sent in the
# last SAVES_KEEP (same sha256) is named with that report's id, not sent again.
SAVE_NAME = re.compile(r'^[A-Za-z0-9]{1,32}\Z')     # a save folder the game makes (Profile0, RosterCustom0, BeAGM15)
SAVE_FILES = ('DATA', 'INDEX')
SAVES_NAME, SAVES_LIST = 'saves.zip', 'saves.json'
SAVES_COUNT = 4                 # folders in one report at most
SAVES_MAX = 5 << 20             # the zip at most: with base64 and gzip it stays within MAX_BODY - LOG_BODY
SAVE_FILE_MAX = 16 << 20        # one file at most (a career save's DATA is about 2.5 MB)
SAVES_KEEP = 14 * 86400         # a save sent this recently is not sent again (the server keeps reports 30 days)
CAREER_SAVES = tuple(prefix for prefix, _ in MODES)


def mounts(log_text):
    """The save folders the game mounted, each once at its last mount, the last mounted last."""
    seq = []
    for m in MOUNT.finditer(log_text or ''):
        if m.group(1) in seq:
            seq.remove(m.group(1))
        seq.append(m.group(1))
    return seq


def pick_saves(names):
    """The save folders to send, of `names` (mounts(), or saves_in()'s text): the last career save, the last roster and
    the last profile, then the others newest first, at most SAVES_COUNT. A name the game could not have made is left
    out (the name is joined to the save folder)."""
    if isinstance(names, str):
        names = [n.strip() for n in names.split(',')]
    newest = []
    for n in reversed(list(names or ())):
        if isinstance(n, str) and SAVE_NAME.match(n) and n not in newest:
            newest.append(n)
    out = []
    for prefixes in (CAREER_SAVES, ('roster',), ('profile',)):
        hit = next((n for n in newest if n.lower().startswith(prefixes)), None)
        if hit is not None:
            out.append(hit)
    return (out + [n for n in newest if n not in out])[:SAVES_COUNT]


def _read_save(folder):
    """{file name: bytes} of one save folder (SAVE_FILES that are there), or None when DATA cannot be read."""
    out = {}
    for name in SAVE_FILES:
        path = os.path.join(folder, name)
        try:
            if os.path.getsize(path) > SAVE_FILE_MAX:
                return None
            with open(path, 'rb') as f:
                out[name] = f.read(SAVE_FILE_MAX + 1)
        except OSError:
            if name == 'DATA':
                return None
    return out if len(out.get('DATA', b'')) <= SAVE_FILE_MAX else None


def _save_sha(files):
    h = hashlib.sha256()
    for name in sorted(files):
        h.update(b'%s\0%d\0' % (name.encode(), len(files[name])))
        h.update(files[name])
    return h.hexdigest()


def _zip(saves, listing):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.writestr(SAVES_LIST, json.dumps(listing, indent=1))
        for name, files in saves:
            for leaf, data in files.items():
                z.writestr(f'{name}/{leaf}', data)
    return buf.getvalue()


IN_REPORT = ', in this report'
_SENT_LOCK = threading.Lock()   # the crash watch and the Logs window may both remember a report's saves


def pack_saves(save_dir, names, sent=None, now=None):
    """The save folders `names` (pick_saves) of `save_dir` for one report: {'zip': bytes or None, 'meta': {save_<name>:
    size, time, sha256 and what became of it}, 'sent': {sha256: name} of the folders in the zip}. sent: {sha256: {'rid',
    'at'}} (load_sent): a folder sent within SAVES_KEEP is named, not zipped. Read only; never raises."""
    now = time.time() if now is None else now
    out = {'zip': None, 'meta': {}, 'sent': {}}
    if not save_dir:
        return out
    picked, listing = [], {}
    for name in pick_saves(names):
        key = f'save_{name}'
        try:
            files = _read_save(os.path.join(save_dir, name))
            when = os.path.getmtime(os.path.join(save_dir, name, 'DATA')) if files else 0
        except Exception:   # noqa: BLE001 (a look must never stop a report)
            files = None
        if not files:
            out['meta'][key] = 'not readable'
            continue
        sha = _save_sha(files)
        facts = (f"{len(files['DATA'])} bytes, {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(when))} UTC, "
                 f"sha256 {sha[:16]}")
        seen = (sent or {}).get(sha)
        if isinstance(seen, dict) and isinstance(seen.get('rid'), str) and now - seen.get('at', 0) < SAVES_KEEP:
            out['meta'][key] = f"{facts}, sent with report {seen['rid']}"
            continue
        entry = {'files': {leaf: {'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
                           for leaf, data in files.items()},
                 'modified_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(when)), 'sha256': sha}
        try:
            data = _zip(picked + [(name, files)], {**listing, name: entry})
        except Exception:   # noqa: BLE001
            out['meta'][key] = f'{facts}, not packed'
            continue
        if len(data) > SAVES_MAX:
            out['meta'][key] = f'{facts}, left out (too big)'
            continue
        picked.append((name, files))
        listing[name] = entry
        out['zip'], out['sent'][sha] = data, name
        out['meta'][key] = f'{facts}{IN_REPORT}'
    return out


def saves_not_sent(meta, why):
    """A copy of `meta` for a report that went without its saves after all: the save_* lines that said 'in this
    report' say 'left out (why)', and saves_left_out says why."""
    out = dict(meta or {})
    for key, value in list(out.items()):
        if key.startswith('save_') and isinstance(value, str) and value.endswith(IN_REPORT):
            out[key] = f'{value[:-len(IN_REPORT)]}, left out ({why})'
    out['saves_left_out'] = why
    return out


def load_sent(path):
    """{sha256: {'rid', 'at'}} of the saves sent lately ({} when there is no readable file). Never raises."""
    try:
        with open(path, encoding='utf-8') as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {}
    for key, value in (raw.items() if isinstance(raw, dict) else ()):
        if not (isinstance(value, dict) and isinstance(value.get('rid'), str)):
            continue
        try:
            at = int(value.get('at') or 0)
        except (TypeError, ValueError, OverflowError):     # a file edited by hand: that line is not read
            continue
        out[key] = {'rid': value['rid'], 'at': at}
    return out


def remember_sent(path, shas, rid, now=None):
    """Add the saves just sent with report `rid` to the file at `path` (the ones older than SAVES_KEEP go). Never
    raises."""
    now = time.time() if now is None else now
    try:
        with _SENT_LOCK:
            kept = {k: v for k, v in load_sent(path).items() if now - v['at'] < SAVES_KEEP}
            kept.update({sha: {'rid': rid, 'at': int(now)} for sha in shas})
            tmp = f'{path}.{os.getpid()}.tmp'
            with open(tmp, 'w', encoding='utf-8') as f:
                json.dump(kept, f)
            os.replace(tmp, path)
    except Exception:   # noqa: BLE001
        pass


# --- the server ----------------------------------------------------------------------------------------------------

def _retry_text(err):
    try:
        seconds = int(err.headers.get('Retry-After') or 0)
    except (TypeError, ValueError):
        seconds = 0
    if seconds <= 0:
        return 'Try again later.'
    return f'Try again in {max(1, -(-seconds // 60))} minutes.'


def send(base_url, body, timeout=SEND_TIMEOUT, opener=None):
    """POST one report body; the server's id. ReportError with the text to show the player otherwise."""
    req = urllib.request.Request(base_url.rstrip('/') + '/app/report', data=body, method='POST',
                                 headers={'Content-Type': 'application/gzip', 'Accept': 'application/json'})
    try:
        with (opener or net.urlopen)(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as err:
        if err.code == 413:
            raise TooBig('The report is too big to send.') from None
        if err.code == 429:
            raise ReportError(f'Too many reports from this PC lately. {_retry_text(err)}') from None
        if err.code == 404:
            raise ReportError('The Overtime server does not take reports yet.') from None
        if err.code == 400:
            raise ReportError('The server refused the report.') from None
        if 500 <= err.code < 600:
            raise ServerError(f'The server did not take the report (error {err.code}).', err.code) from None
        raise ReportError(f'The server did not take the report (error {err.code}).') from None
    except (urllib.error.URLError, OSError, ValueError) as err:
        raise Unreachable('Could not reach the Overtime server. Check your internet, then try again.') from err
    try:
        doc = json.loads(raw or b'null')
    except ValueError:
        doc = None
    rid = doc.get('id') if isinstance(doc, dict) else None
    if not isinstance(rid, str) or not rid:
        raise ReportError('The server did not confirm the report.')
    return rid


def wanted(base_url, ext, timeout=WANT_TIMEOUT, opener=None):
    """(wanted, match id or None): the server's answer for this ShadNet id. Never raises: (False, None) on any error."""
    try:
        url = base_url.rstrip('/') + '/app/report/wanted?' + urllib.parse.urlencode({'ext': int(ext)})
        req = urllib.request.Request(url, headers={'Accept': 'application/json'})
        with (opener or net.urlopen)(req, timeout=timeout) as r:
            doc = json.loads(r.read() or b'null')
        if not isinstance(doc, dict) or doc.get('wanted') is not True:
            return False, None
        match = doc.get('match')
        return True, match if isinstance(match, int) and not isinstance(match, bool) else None
    except Exception:   # noqa: BLE001 (a question that fails means no)
        return False, None
