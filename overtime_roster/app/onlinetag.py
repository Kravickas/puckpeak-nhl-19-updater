"""The matchmaking tag (0.81.0, plan WP3): only games that stay in step meet, in open matchmaking and in a lobby.

EA's `<region>_versioninfo.ini` key `onlineVersion` is the game's Blaze gameProtocolVersionString, and the server paired
only equal ones until 2026-11-12; since then matchmaking compares only the part before '-' (game_manager._base_version,
owner's call), and the app's lobby still compares the full tag. The ini is a loose file, so shadPS4's `<game>-mods` overlay
replaces it; the WP1 spike (2026-11-09, docs/notes/crossplay.md) showed the game sends only the first 15 characters.

The tag is the game's own onlineVersion (10 characters at most) + '-' + 4 base-62 characters of a hash of what decides
whether two games play the same math:
  - the game's own onlineVersion (in full),
  - the netplay fingerprint of the patch shadPS4 loads (xmlpatch.netplay_fingerprint: the Cross-CPU block counts),
  - the CPU math class: 'amd' for an AMD PC and for an Intel PC on a trusted build with the AMD math key on (that
    build's static pass puts AMD's results in, docs/notes/cross-vendor-desync.md); any other is a class of its own.
    Trusted: a TRUSTED_EXES sha, a build of the Boost card's list (boost.build_of), or any exe with the pass
    (has_cpu_pass).
A setup that would drift apart then waits for its own kind instead of desyncing. 0.80 apps send the bare `NHL19_1.60`,
which no tag equals.

Any build plays online from 0.99.0 (owner 2026-11-22: "no longer check the hash of the build in lobby; the games won't
desync and we just restrict the gameplay"): the exe's sha256 left the tag (SALT overtime-tag-2, so no 0.98.0 tag meets
these in a lobby), and so did the Linux / macOS letter of 0.97.0 (crossplay.pooled): Linux and macOS players meet Windows
players (owner 2026-11-22: Macs join too).
Open matchmaking pairs on the game's own version only (game_manager._base_version, owner 2026-11-12), so the tag keeps
games apart in lobbies, not there.
Off Windows shadPS4's static pass always runs (src/core/module.cpp), so a trusted Linux or macOS build plays AMD's math
with or without the key.

launch.start writes it before every start (apply), the lobby Ready sends the same value from the same inputs
(start_inputs / match_inputs, then sent), Unpatch removes it (remove). Writes go through a temp file and os.replace:
in a lobby match the `-mods` folder is a view of hardlinks (matchsetup.py), and a replace swaps only the view's link.
A start from outside the app (QtLauncher) keeps the last tag written. Standard library only.
"""
import hashlib
import json
import os
import sys

from overtime_core import gamefiles, xmlpatch

from . import crossplay, gamesetup

TAG_MAX, BASE_MAX, HASH_CHARS = 15, 10, 4
DIGITS = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'
SALT = 'overtime-tag-2'     # -1 (0.81.0-0.98.0) hashed the exe's sha256 too
# strings only a shadPS4 with the static pass (upstream #4802, 2026-08-06: its log line) that reads the key the app
# writes (General.redzone_patches) holds; every build on the card's list has both (2026-11-22 scan)
CPU_PASS_MARKS = (b'short CPU patches applied', b'redzone_patches')
# shadPS4 builds whose static pass gives AMD's estimate results on Intel when the AMD math key is on (full sha256 of the
# exe, not of its pack): Kravickas NHL19-Build b23fb67 (the 0.80/0.81 Boost and online-copy exe,
# docs/notes/cross-vendor-review.md) and 749170d (0.82.0's; its 11 commits since b23fb67 leave cpu_patches, the linker
# and memory_patcher as they were, docs/notes/shadps4-builds.md)
TRUSTED_EXES = {'fe88293d67e4e9ab6d0799ac6dcff84644def7806ff0d03b028967cbfdf0e994': 'Kravickas NHL19-Build b23fb67',
                'e8226f593c74e5f60bf0525e00f892e0f79d9d4d2cd452303bfa6bc692c9275c': 'Kravickas NHL19-Build 749170d',
                # 0.90.0: Overtime's smooth-motion build = 749170d + early flip, present ticks, thread priority (no CPU
                # math change; docs/notes/smooth-motion.md)
                'cfe895b55fd3d3360cb43df6b8cef8ccff576d3ca411d772624a99188f7e9907':
                    'Overtime smooth c97b8b51 (Kravickas 749170d)',
                # 0.90.2, provisional (as 749170d was) until an Intel PC's self-check and a mixed-CPU match: upstream
                # 4788f0b, the Nightly (and the lobby build once the server pins it). Its cpu_patches, linker and
                # memory_patcher are upstream's, which 749170d merged; the two differ in GPU/shader/videoout code only
                # (docs/notes/shadps4-builds.md "Upstream nightly 4788f0b vs ours"). It reads General.redzone_patches.
                'b04e3a3c90837ccb28fd08865b2e95dc114497cb08e43571b07914f1e351442e': 'upstream shadPS4 nightly 4788f0b',
                # 0.92.0, provisional like the two above: Kravickas's CI build of nhl-test d334436 (upstream main past
                # 4788f0b + his flip fix, videoout/liverpool only); and Overtime's fork build (4788f0b + lazy commit,
                # input poll thread, the same flip fix: no CPU math change), an earlier test build of Overtime Native
                '07cb6ca830ebc8c263668c0d0d779ea03ba80d1bb0d7d308e212b259344cc280': 'Kravickas nhl-test d334436',
                'fc8fa6a79c4ac972c838a1a4578396be22023ec1325b582b729f8f9e1bef1d19': 'Overtime nightly dab14f34 (4788f0b)',
                # 2026-11-13, "Overtime Native" (0.92.0's default and lobby build): dab14f34 + the texture collector's
                # ages in seconds (OVERTIME_GC_SECONDS, texture cache only: no CPU math change)
                '5b743815321f8dfdb8e3690299d8a7fb9a41757bc22ba424084ce5a3341cda17':
                    'Overtime Native dab14f34 + collector seconds (4788f0b)',
                # 2026-11-16, Overtime Native v2 (the default and lobby build after v1): Kravickas's nhl-perf-test
                # (upstream f048bb74) + v1's commits + six speed items (docs/notes/native-v2.md). cpu_patches, the linker
                # and memory_patcher are v1's (git diff dab14f34..d1d3168a: none); the build of d1d3168a with symbols
                'e162fada7fcafe705d0062e2d9a647f63228e708f202e6c10e4f5609bf6725d9':
                    'Overtime Native v2 d1d3168a (Kravickas nhl-perf-test d0b7ac91)',
                # 2026-11-19, the same commit built for Linux (the AppImage) and macOS (x86_64): the public
                # repository's build-desktop run 44474023475, input emulator (docs/notes/linux-support.md)
                '6223c21befb3889003b6a8061bbd179c5089b9cccfadee644bed9f4c3d0884db':
                    'Overtime Native v2 d1d3168a, Linux AppImage',
                '0899d8360bb70f02afb09ca3a3a099859debf69435c554884185cb98e2e4d797':
                    'Overtime Native v2 d1d3168a, macOS x86_64',
                # 2026-11-21, Overtime Native v3 (0.99.0's Windows default and lobby build): v2 + Picture options (FSR 1,
                # DLSS, DLSS 5; all off by default, picture only) and Kravickas's DLSS branch's motion inputs, plus
                # upstream shader cache fixes (#4929 #5577 #5692 #5583 #5155, its own cache folders:
                # docs/notes/v3-perf-candidates.md). cpu_patches, the linker and memory_patcher are v2's
                # (git diff d1d3168a..5768473ca: none); docs/notes/native-v3.md
                '5f1d598967c95a2baca73f75492f7ab8fd75055922046c5bb9732884607f05af':
                    'Overtime Native v3 5768473ca (v2 d1d3168a)',
                # 2026-11-23, the v3 that shipped (0.99.0 / 0.99.1 pack 2098b22d): v3 + flush-only readbacks and fast
                # interval sets, PGO build (docs/release/v0.99.0.md "Speed work in v3"). cpu_patches, the linker and
                # memory_patcher are v2's (git diff 5768473ca..bf8d94851: none)
                '85c998cb5f160137cb4586219f1a0b2399920b5f7df26ff5468222c85313cebe':
                    'Overtime Native v3 speed bf8d94851 (v3 5768473ca)',
                # 2026-11-25, the v3 of 1.00.0: the speed build + DLSS frame generation (fork a2ed4804, PGO,
                # OVERTIME_ENABLE_DLSSG; FG off runs as 85c998cb: docs/notes/frame-generation.md). cpu_patches, the
                # linker and memory_patcher untouched by the frame generation commits
                '11675978e2e2ff650f656166dd865a35bc48c2a9d7889690e8dd339c26ddc04f':
                    'Overtime Native v3 speed + frame generation a2ed4804 (v3 bf8d94851)',
                # 2026-12-15, pack 7109e0d2 (served from 17:58 UTC, no pair run: owner's go): a2ed4804 + the collector
                # fix 28ee7ac01 (online-match SearchBinaryInfo crash) + the crash dump and flushed log f9f5f9e34 (texture
                # cache, exception handler and logging only: cpu_patches, linker, memory_patcher untouched)
                'edf5e543e6b5a483d22de3f0a1f1ed16741942f0ca723a265795a10b45fed591':
                    'Overtime Native v3 crash dump f9f5f9e34 (v3 a2ed4804)',
                # 1.05.0 (fork branch overtime-native-v3-105, d2224b4c4): a2ed4804 + the crash dump and flushed log, fatal
                # codes named with their module, the collector writing back around shader code (G1, without 7109e0d2's
                # texture refusal) and the closed-gamepad guard. cpu_patches, linker, memory_patcher: git diff
                # a2ed4804e none
                '96c60a9d40530d5918ce3b8be617f19783be8153c6be91d675a5cb86aa237bff':
                    'Overtime Native v3 1.05 d2224b4c4 (v3 a2ed4804)',
                # 1.06.0 (fork branch overtime-native-v3-106, 2422d2730): 1.05 + two texture cache fixes (a cached image
                # grows its mips instead of being thrown away: goalie close-ups; a small GPU-drawn image with old shader
                # bytes in its memory stays in VRAM: jersey names and numbers). cpu_patches, linker, memory_patcher: git
                # diff d2224b4c4 none
                '772b2d3dba25f938e446f4051c8de359c67ed0b728ed0eb8a6a7656b5b08026f':
                    'Overtime Native v3 1.06 2422d2730 (v3 1.05 d2224b4c4)'}
# The default builds: Overtime Native v3 on Windows from 0.99.0 (owner 2026-11-21; the speed build 85c998cb is the one
# that shipped, 5f1d5989 was never uploaded; v2 from 2026-11-16, v1 from 0.92.0), v2 on Linux and macOS. Since 0.99.0 the
# exe's sha is not in the tag: a lobby plays the build the player chose.
ONLINE_EXES = {'772b2d3dba25f938e446f4051c8de359c67ed0b728ed0eb8a6a7656b5b08026f':
               'Overtime Native v3 1.06 2422d2730 (v3 1.05 d2224b4c4)',
               '96c60a9d40530d5918ce3b8be617f19783be8153c6be91d675a5cb86aa237bff':
               'Overtime Native v3 1.05 d2224b4c4 (v3 a2ed4804)',
               'edf5e543e6b5a483d22de3f0a1f1ed16741942f0ca723a265795a10b45fed591':
               'Overtime Native v3 crash dump f9f5f9e34 (v3 a2ed4804)',
               '11675978e2e2ff650f656166dd865a35bc48c2a9d7889690e8dd339c26ddc04f':
               'Overtime Native v3 speed + frame generation a2ed4804 (v3 bf8d94851)',
               '85c998cb5f160137cb4586219f1a0b2399920b5f7df26ff5468222c85313cebe':
               'Overtime Native v3 speed bf8d94851 (v3 5768473ca)',
               '5f1d598967c95a2baca73f75492f7ab8fd75055922046c5bb9732884607f05af':
               'Overtime Native v3 5768473ca (v2 d1d3168a)',
               'e162fada7fcafe705d0062e2d9a647f63228e708f202e6c10e4f5609bf6725d9':
               'Overtime Native v2 d1d3168a (Kravickas nhl-perf-test d0b7ac91)',
               '6223c21befb3889003b6a8061bbd179c5089b9cccfadee644bed9f4c3d0884db':
               'Overtime Native v2 d1d3168a, Linux AppImage',
               '0899d8360bb70f02afb09ca3a3a099859debf69435c554884185cb98e2e4d797':
               'Overtime Native v2 d1d3168a, macOS x86_64'}
# what why() names as the online build: the default build on this system (boost.DEFAULT's label; Windows v3 from 0.99.0)
ONLINE_LABEL = 'Overtime Native v3' if sys.platform == 'win32' else 'Overtime Native v2'
MARK ='; Overtime Roster: matchmaking tag (only games that stay in step meet). Unpatch removes this file.'
TMP = '.overtime-tmp'


class TagError(RuntimeError):
    """The tag could not be written, nor an old one taken away: the game would meet games it may drift from."""


# --- the inputs and the tag -----------------------------------------------------------------------------------------

_SHA = {}


def exe_sha(path):
    """sha256 of the file at `path`, cached by (path, size, mtime); '?' when it cannot be read."""
    try:
        st = os.stat(path)
    except (OSError, TypeError, ValueError):
        return '?'
    key = (os.path.normcase(os.path.abspath(path)), st.st_size, st.st_mtime_ns)
    if key not in _SHA:
        h = hashlib.sha256()
        try:
            with open(path, 'rb') as f:
                for chunk in iter(lambda: f.read(1 << 20), b''):
                    h.update(chunk)
        except OSError:
            return '?'
        _SHA[key] = h.hexdigest()
    return _SHA[key]


_PASS = {}


def has_cpu_pass(path):
    """True when the exe at `path` holds every CPU_PASS_MARKS string (it has the static pass and reads the key the
    app writes), cached by (path, size, mtime); False when it cannot be read."""
    try:
        st = os.stat(path)
    except (OSError, TypeError, ValueError):
        return False
    key = (os.path.normcase(os.path.abspath(path)), st.st_size, st.st_mtime_ns)
    if key not in _PASS:
        tail, need = max(map(len, CPU_PASS_MARKS)), set(CPU_PASS_MARKS)
        try:
            with open(path, 'rb') as f:
                left = b''
                for chunk in iter(lambda: f.read(1 << 20), b''):
                    data = left + chunk
                    need = {m for m in need if m not in data}
                    if not need:
                        break
                    left = data[-tail:]
        except OSError:
            return False
        _PASS[key] = not need
    return _PASS[key]


def key_on(user_dir):
    """The game's own config has the AMD math key on (gamesetup.AMD_MATH_KEY is True)."""
    try:
        with open(gamesetup.custom_config_path(user_dir), encoding='utf-8-sig') as f:
            general = json.load(f).get('General') or {}
        return general.get(gamesetup.AMD_MATH_KEY) is True
    except (OSError, ValueError, AttributeError, gamesetup.SetupError):
        return False


def math_class(sha, vendor, key, system=None, trusted=False):
    """'amd' when the game plays AMD's math (an AMD CPU; an Intel one on a trusted build with the key on, or on a
    trusted Linux or macOS build: the pass runs there without the key), else '<vendor>/key' or '<vendor>/nokey': its
    own class. macOS (owner 2026-11-22: Macs join): Apple chips run the x86-64 build through Rosetta 2, which no pair
    run has checked yet.
    Trusted: `sha` in TRUSTED_EXES, or `trusted` (a build of the card's list, or one with the pass: inputs())."""
    if vendor == 'amd' or ((trusted or sha in TRUSTED_EXES) and (key or (system or sys.platform) in ('linux', 'darwin'))):
        return 'amd'
    return f'{vendor or "?"}/{"key" if key else "nokey"}'


def fingerprint(text):
    """The netplay fingerprint of a patch text, or 'none' (no patch, or one that does not parse)."""
    if not text:
        return 'none'
    try:
        return xmlpatch.netplay_fingerprint(text)
    except xmlpatch.PatchError:
        return 'none'


def inputs(game_dir, run_exe, patch_text, key):
    """What the tag is made of, for the game in `game_dir` started with `run_exe`, the patch `patch_text` and the AMD
    math key `key`: {'base', 'fingerprint', 'sha', 'vendor', 'key', 'math', 'trusted', 'crossvendor', 'foreign',
    'pool', 'as'}. 'trusted': the exe is a TRUSTED_EXES sha (or the one the server's cross-play map names), a build of
    the card's list or one with the static pass. 'foreign': the onlineVersion of another mod's versioninfo.ini in
    `-mods` (left as it is, so the game sends that), else None. 'pool': this system's letter ('' on Windows; no longer
    in the tag). 'as': the Windows build's sha256 the server's cross-play map gives this shadPS4, else None."""
    from . import boost         # here: boost's imports reach back to this module
    base = gamesetup.online_version(game_dir, mods=False)[1] if game_dir else '?'
    sha = exe_sha(run_exe) if run_exe else '?'
    vendor = gamesetup.cpu_vendor()
    try:
        cross = bool(patch_text) and xmlpatch.has_crossvendor(patch_text)
    except xmlpatch.PatchError:
        cross = False
    stands = crossplay.stands_for(sha)      # a build the server names is as trusted as the Windows one it stands for
    trusted = (stands or sha) in TRUSTED_EXES or bool(run_exe and (boost.build_of(run_exe) or has_cpu_pass(run_exe)))
    return {'base': base, 'fingerprint': fingerprint(patch_text), 'sha': sha, 'vendor': vendor, 'key': bool(key),
            'math': math_class(stands or sha, vendor, bool(key), trusted=trusted), 'trusted': trusted,
            'crossvendor': cross, 'pool': crossplay.pool(), 'as': stands,
            'foreign': gamesetup.online_version(game_dir)[1] if game_dir and _foreign(game_dir) else None}


def compute(base, fp, math):
    """`<base, cut to BASE_MAX>-<HASH_CHARS base-62 characters>`: TAG_MAX characters at most (the game sends no more)."""
    digest = hashlib.sha256('|'.join((SALT, base, fp, math)).encode('utf-8')).digest()
    n, chars = int.from_bytes(digest[:8], 'big'), ''
    for _ in range(HASH_CHARS):
        n, r = divmod(n, len(DIGITS))
        chars += DIGITS[r]
    return f'{base[:BASE_MAX]}-{chars}'


def tag(inp):
    """The tag for these inputs, or None when there is none to write: the game's own onlineVersion is unknown (no ini
    to copy) or there is no patch (an unpatched game reaches no Overtime server)."""
    if inp['base'] in ('', '?') or inp['fingerprint'] == 'none':
        return None
    return compute(inp['base'], inp['fingerprint'], inp['math'])     # every build and system, one pool (0.99.0)


def sent(inp):
    """What the game sends as its online version with these inputs: another mod's value when its file is in the way,
    else the tag, else its own onlineVersion."""
    return inp.get('foreign') or tag(inp) or inp['base']


def own_patch_text(emu_exe, patch_file=None):
    """The patch text shadPS4 loads for this start: `patch_file` (-p) when given, else the patch in the emulator's own
    patches folder (gamesetup.install). None when there is none."""
    path = patch_file or os.path.join(gamesetup.patch_dir(gamesetup.emu_user_dir(emu_exe)), gamesetup.PATCH_FILE)
    try:
        with open(path, encoding='utf-8', newline='') as f:
            return f.read()
    except (OSError, ValueError):
        return None


def start_inputs(emu_exe, game_dir, patch_file=None, exe=None):
    """inputs() of a start as launch.start makes it (the player's own data folder's patch and config)."""
    user = gamesetup.emu_user_dir(emu_exe)
    return inputs(game_dir, exe or emu_exe, own_patch_text(emu_exe, patch_file), key_on(user))


def match_inputs(emu_exe, game_dir, match_text, run_exe):
    """inputs() of a lobby match start before matchsetup.apply: its config gets the key where this PC needs it."""
    user = gamesetup.emu_user_dir(emu_exe)
    return inputs(game_dir, run_exe, match_text, gamesetup.amd_math_needed() or key_on(user))


def why(inp):
    """'' when this start meets every 0.99 player, else one sentence on why it meets only its own kind (for the Start
    message). The build counts only for the CPU math: an Intel PC on a build without the static pass."""
    reasons = []
    if inp['fingerprint'] == 'none':
        return ''
    if inp.get('foreign'):
        return (f"Another mod's versioninfo.ini in the NHL 19-mods folder sets your online version "
                f"({inp['foreign']}), so Overtime's matchmaking tag is not used: you meet only games with that one.")
    if inp['math'] != 'amd' and not inp.get('trusted', True) and inp.get('vendor') != 'amd':
        reasons.append("this shadPS4 lacks the cross-CPU pass an Intel PC needs (choose a build on Setup's Boost "
                       'performance card: every one there has it)')
    if not inp['crossvendor']:
        reasons.append('the Cross-CPU fix is not in the patch (it needs the v1.60 eboot.bin)')
    if gamesetup.amd_math_needed() and not inp['key']:
        reasons.append("AMD math is off in the game's shadPS4 settings (Patch turns it on)")
    if not reasons:
        return ''
    return 'Online you meet only players with the same setup: ' + '; '.join(reasons) + '.'


# --- the file in -mods ----------------------------------------------------------------------------------------------

def _target(game_dir, region):
    return os.path.join(gamefiles.mods_dir(game_dir), *gamesetup.VERSION_DIR, f'{region}_versioninfo.ini')


def _ours(path):
    try:
        with open(path, 'rb') as f:
            return MARK.encode('utf-8') in f.read(4096)
    except OSError:
        return False


def _foreign(game_dir):
    """The versioninfo.ini the game reads is another mod's file in `-mods` (not ours): it wins over any tag."""
    _region, path = gamesetup.version_ini(game_dir, mods=True)
    mods = os.path.normcase(os.path.abspath(gamefiles.mods_dir(game_dir)))
    return bool(path) and os.path.normcase(os.path.abspath(path)).startswith(mods + os.sep) and not _ours(path)


def text_with(source, value):
    """`source` (the game's own versioninfo.ini bytes) with onlineVersion set to `value` and MARK as the first line;
    every other line and the line ends as they were. TagError when it has no onlineVersion line."""
    text = source.decode('utf-8', 'replace')
    lines = text.splitlines(keepends=True)
    end = '\r\n' if '\r\n' in text else '\n'
    out, done = [MARK + end], False
    for line in lines:
        key, sep, _value = line.partition('=')
        if not done and sep and not key.strip().startswith(';') and key.strip() == 'onlineVersion':
            out.append(key + '=' + value + line[len(line.rstrip('\r\n')):])    # the line's own end
            done = True
        else:
            out.append(line)
    if not done:
        raise TagError('the game\'s versioninfo.ini has no onlineVersion line')
    return ''.join(out).encode('utf-8')


def write(game_dir, value):
    """Put `value` into `<game>-mods` as the versioninfo.ini the game reads (a copy of the game's own with only
    onlineVersion changed). Returns its path, or None when another mod's file is there (left as it is). OSError /
    TagError when it cannot be written."""
    region, source = gamesetup.version_ini(game_dir, mods=False)
    if source is None:
        raise TagError('the game has no versioninfo.ini to copy')
    path = _target(game_dir, region)
    if (os.path.exists(path) and not _ours(path)) or _foreign(game_dir):
        return None
    data = text_with(gamesetup._read(source), value)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + TMP
    try:
        with open(tmp, 'wb') as f:
            f.write(data)
        os.replace(tmp, path)       # a fresh file: a hardlink of the match view is replaced, its target stays
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return path


def remove(game_dir):
    """Take the tag files out of `<game>-mods` (only files with MARK) and the folders left empty, up to the `-mods`
    folder itself. Returns the paths removed."""
    mods = gamefiles.mods_dir(game_dir)
    done = []
    for region in gamesetup.VERSION_INIS:
        path = _target(game_dir, region)
        for p in (path, path + TMP):
            if os.path.isfile(p) and (p.endswith(TMP) or _ours(p)):
                os.remove(p)
                done.append(p)
    folder = os.path.join(mods, *gamesetup.VERSION_DIR)
    while os.path.normcase(folder).startswith(os.path.normcase(mods)):
        try:
            if not os.path.isdir(folder) or gamefiles.listdir(folder):
                break
            gamefiles.drop_junk(folder)
            os.rmdir(folder)
        except OSError:
            break
        if os.path.normcase(folder) == os.path.normcase(mods):
            break
        folder = os.path.dirname(folder)
    return done


def apply(emu_exe, game_dir, patch_file=None, exe=None):
    """Before a start (launch.start): the tag of this start written, or an old one taken away when there is none.
    Returns (the tag written or None, inputs). TagError only when neither could be done: a stale tag must not go out."""
    inp = start_inputs(emu_exe, game_dir, patch_file, exe)
    value = tag(inp)
    try:
        if value:
            return (value if write(game_dir, value) else None), inp
        remove(game_dir)
        return None, inp
    except (OSError, TagError) as err:
        try:
            remove(game_dir)
        except OSError as again:
            raise TagError(f'The matchmaking tag in {gamefiles.mods_dir(game_dir)} could not be written ({err}) nor '
                           f'taken away ({again}). Check that folder, then start again.') from again
        return None, inp
