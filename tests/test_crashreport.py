"""Opt-in crash and early-end reports, the app side (overtime_roster/app/crashreport.py, docs/notes/reports.md): the
scrubber, the log cap, the body's shape against the server's contract, the HTTP calls against a local server, and
what counts as a crash."""
import gzip
import http.server
import json
import threading

import pytest

from overtime_roster.app import crashreport as CR


# --- scrubbing -----------------------------------------------------------------------------------------------------

@pytest.fixture
def pc(monkeypatch):
    monkeypatch.setenv('USERPROFILE', 'C:\\Users\\jdoe')
    monkeypatch.setenv('USERNAME', 'jdoe')
    monkeypatch.setenv('COMPUTERNAME', 'GAMING-PC')


@pytest.mark.parametrize('text, want', [
    ('C:\\Users\\jdoe\\AppData\\Roaming\\shadPS4\\log', '<home>\\AppData\\Roaming\\shadPS4\\log'),
    ('c:/users/JDOE/Documents/x.json', '<home>/Documents/x.json'),
    ('C:\\\\Users\\\\jdoe\\\\log', '<home>\\\\log'),
    ('user jdoe signed in', 'user <user> signed in'),
    ('host GAMING-PC ready', 'host <pc> ready'),
    ('connect 91.98.195.150:17502', 'connect <ip>:17502'),
    ('loopback 127.0.0.1', 'loopback <ip>'),
    ('addr 2001:db8::1 ok', 'addr <ip> ok'),
    ('link fe80::1 up', 'link <ip> up'),
    ('mail matus.riedl+x@example.com now', 'mail <email> now'),
])
def test_scrub_takes_out_the_players_own_details(pc, text, want):
    assert CR.scrub(text) == want


@pytest.mark.parametrize('text', [
    '0x56ea4b0 and 0x809a91a5',
    'NHL19_1.60-spike1 and 0.81.0 and 1.60',
    'at 19:11:44 and 12:34:56.789',
    'Foo::Bar and std::string',
    'Applied patch: Cross-vendor exact math, Offset: 0x1d61423',
    'driver 32.0.15.6094 and 31.0.24027.1012',     # Windows driver versions: a part over 255, so never an address
])
def test_scrub_leaves_hex_versions_and_times_alone(pc, text):
    assert CR.scrub(text) == text


def test_an_address_goes_whatever_word_stands_before_it(pc):
    """1.01 reviews: an exception for "version 1.0.0.1" let "relay version 203.0.113.5" through; privacy first."""
    assert CR.scrub('server ver 203.0.113.5, relay version 203.0.113.6, driver 32.0.12.100') == \
        'server ver <ip>, relay version <ip>, driver <ip>'


def test_a_secret_as_a_json_file_writes_it_goes_too(pc):
    """1.01 review: users.json writes a password with a quote or backslash escaped, so the exact value never matched."""
    extra = [('pa"ss\\w0rd', '<secret>')]
    assert CR.scrub('{"password": "pa\\"ss\\\\w0rd"} and pa"ss\\w0rd', extra) == '{"password": "<secret>"} and <secret>'


def test_scrub_skips_very_short_names(monkeypatch):
    monkeypatch.setenv('USERPROFILE', 'C:\\Users\\ab')
    monkeypatch.setenv('USERNAME', 'ab')
    monkeypatch.setenv('COMPUTERNAME', 'PC')
    assert CR.scrub('ab on PC') == 'ab on PC'


def test_scrub_of_empty_text_is_empty():
    assert CR.scrub('') == ''
    assert CR.scrub(None) == ''


def test_scrub_takes_out_the_shadnet_details_it_is_given(pc):
    extra = [('Skater_99', '<npid>'), ('hunter2!', '<secret>'), ('tok123', '<secret>')]
    text = "signed in npid='skater_99' pw=hunter2! token tok123 and Skater_990"
    assert CR.scrub(text, extra) == "signed in npid='<npid>' pw=<secret> token <secret> and Skater_990"


def test_a_secret_with_an_at_sign_goes_whole_and_an_email_extra_too(pc):
    """1.01 review: EMAIL ran first and cut a password x@y.zz9Q into <email>9Q, so the exact secret never matched."""
    extra = [('x@y.zz9Q', '<secret>'), ('jdoe@mail.com', '<email>'), ('skater', '<npid>')]
    text = 'pw x@y.zz9Q mail jdoe@mail.com JDOE@mail.com other a@b.cd npid skater'
    assert CR.scrub(text, extra) == 'pw <secret> mail <email> <email> other <email> npid <npid>'


def test_scrub_skips_too_short_extras(pc):
    assert CR.scrub('pw abc id ab', [('abc', '<secret>'), ('ab', '<npid>')]) == 'pw abc id ab'


def test_the_body_scrubs_the_shadnet_details_in_the_log_and_the_meta(pc):
    extra = [('skater', '<npid>'), ('hunter22', '<secret>')]
    doc = json.loads(gzip.decompress(CR.build('crash', "npid='skater' pass hunter22\n", {'note': 'skater'}, extra)))
    assert doc['log'] == "npid='<npid>' pass <secret>\n" and doc['meta']['note'] == '<npid>'


def test_own_secrets_reads_every_users_shadnet_details(tmp_path, monkeypatch):
    users = {'Users': {'user': [
        {'user_name': 'shadPS4', 'shadnet_npid': 'skater', 'shadnet_email': 'a@b.cd', 'shadnet_password': 'hunter2',
         'shadnet_token': ''},
        {'user_name': 'Matus', 'shadnet_npid': '', 'shadnet_password': ''}, 'junk']}}
    (tmp_path / 'users.json').write_text(json.dumps(users), encoding='utf-8')
    monkeypatch.setattr(CR.gamesetup, 'emu_user_dir', lambda emu: str(tmp_path))
    monkeypatch.setattr(CR.gamesetup, 'appdata_dir', lambda: str(tmp_path / 'no-appdata'))
    assert CR.own_secrets('shadPS4.exe') == [('skater', '<npid>'), ('a@b.cd', '<email>'), ('hunter2', '<secret>'),
                                             ('Matus', '<name>')]


def test_own_secrets_never_raises(monkeypatch):
    def boom(emu):
        raise OSError('no folder')
    monkeypatch.setattr(CR.gamesetup, 'emu_user_dir', boom)
    monkeypatch.setattr(CR.gamesetup, 'appdata_dir', lambda: (_ for _ in ()).throw(OSError('no appdata')))
    assert CR.own_secrets('shadPS4.exe') == [] and CR.own_secrets(None) == []


def test_own_secrets_adds_shadps4s_own_folder_once(tmp_path, monkeypatch):
    """1.01 round D: the automatic reports and kept game logs took out only the emulator's own users.json; a portable
    emulator's report went out with the Online ID kept in shadPS4's own folder (the Logs window took out both)."""
    emu_dir, appdata = tmp_path / 'user', tmp_path / 'appdata'
    for where, ids in ((emu_dir, ('skater', 'AppSkater9')), (appdata, ('AppSkater9', 'Other_1'))):
        where.mkdir()
        (where / 'users.json').write_text(json.dumps({'Users': {'user': [
            {'user_name': 'shadPS4', 'shadnet_npid': npid} for npid in ids]}}), encoding='utf-8')
    monkeypatch.setattr(CR.gamesetup, 'emu_user_dir', lambda emu: str(emu_dir))
    monkeypatch.setattr(CR.gamesetup, 'appdata_dir', lambda: str(appdata))
    assert CR.own_secrets('shadPS4.exe') == [('skater', '<npid>'), ('AppSkater9', '<npid>'), ('Other_1', '<npid>')]
    assert CR.own_secrets(None) == [('AppSkater9', '<npid>'), ('Other_1', '<npid>')]     # no emulator: its folder is not read


def test_an_online_id_the_log_names_goes_even_when_users_json_no_longer_holds_it():
    """1.01 round D: shadPS4 logs the Online ID it signed in with; one changed since is in no users.json."""
    log = ("ConnectUser: user_id=1000 signed in npid='OldSkater' accountId=16349\n"
           "HandleLoginReply: Logged in npid='Old-Sk_8' userId=16349\n")
    out = CR.scrub(log)
    assert 'OldSkater' not in out and 'Old-Sk_8' not in out
    assert out == ("ConnectUser: user_id=1000 signed in npid='<npid>' accountId=16349\n"
                   "HandleLoginReply: Logged in npid='<npid>' userId=16349\n")
    assert CR.scrub("npid='skater'", [('skater', '<npid>')]) == "npid='<npid>'"


# --- the log cap ---------------------------------------------------------------------------------------------------

def test_cap_keeps_the_first_and_the_last_lines_with_a_marker():
    text = ''.join(f'line {i}\n' for i in range(25000))
    out = CR.cap_log(text).splitlines()
    assert out[0] == 'line 0' and out[CR.HEAD_LINES - 1] == f'line {CR.HEAD_LINES - 1}'
    assert out[CR.HEAD_LINES] == '--- 2000 lines left out (the log had 25000) ---'
    assert out[-1] == 'line 24999' and len(out) == CR.HEAD_LINES + 1 + CR.TAIL_LINES


def test_a_short_log_is_kept_whole():
    assert CR.cap_log('a\nb\n') == 'a\nb\n'


def test_the_body_stays_under_two_mebibytes(pc):
    # 23,000 lines of random hex do not compress: the tail has to shrink to fit the limit
    import os
    text = '\n'.join(os.urandom(150).hex() for _ in range(23000))
    body = CR.build('crash', text, {})
    assert len(body) <= CR.LOG_BODY
    doc = json.loads(gzip.decompress(body))
    assert 'lines left out' in doc['log']


# --- the body against the contract ---------------------------------------------------------------------------------

def test_the_body_is_gzip_of_the_v1_json_the_server_checks(pc, monkeypatch):
    monkeypatch.setenv('USERPROFILE', 'C:\\Users\\jdoe')
    log = 'start\nC:\\Users\\jdoe\\AppData\\shadPS4\\log\nend\n'
    meta = {'cpu': 'Intel-Core-i5', 'ext': 16349, 'amd_math': False, 'dmem': None, 'ratio': 1.5, 'list': [1],
            'x' * 41: 'key too long', 'emu_sha256': 'ab' * 32}
    body = CR.build('early_end', log, meta)
    assert body[:2] == b'\x1f\x8b'
    doc = json.loads(gzip.decompress(body).decode('utf-8'))
    assert doc['v'] == 1 and type(doc['v']) is int
    assert doc['reason'] == 'early_end'
    assert '<home>' in doc['log'] and 'C:\\Users' not in doc['log']
    m = doc['meta']
    assert len(m) <= CR.META_KEYS and all(len(k) <= CR.META_KEY for k in m)
    assert 'x' * 40 in m and 'x' * 41 not in m               # the key is cut to 40 chars, its value kept
    assert m['ratio'] == '1.5' and isinstance(m['ratio'], str)
    assert m['list'] == '[1]' and isinstance(m['list'], str)
    assert m['ext'] == 16349 and type(m['ext']) is int
    assert m['amd_math'] is False and type(m['amd_math']) is bool
    assert m['dmem'] is None
    assert all(type(v) in (str, int, bool, type(None)) for v in m.values())


def test_meta_strings_are_scrubbed_and_cut(pc):
    body = CR.build('manual', '', {'cpu': 'user jdoe ' + 'x' * 500})
    value = json.loads(gzip.decompress(body))['meta']['cpu']
    assert value.startswith('user <user> ') and len(value) <= CR.META_TEXT


def test_the_reason_must_be_a_known_one(pc):
    with pytest.raises(ValueError):
        CR.build('because', '', {})


def test_collect_gives_typed_values_and_reads_the_log_gpu(pc):
    meta = CR.collect(None, None, 'Run: Vulkan gpuId: 2\n', ext=16349, match=7)
    assert meta['ext'] == 16349 and meta['match'] == 7 and meta['gpu_id'] == 2
    assert meta['app_version'] and meta['emu_sha256'] == '?'
    assert all(type(v) in (str, int, bool, type(None)) for v in meta.values())


@pytest.mark.parametrize('emu, custom', [
    ('overtime-native-v3-speed.a2ed480', False), ('NHL19-Build.4f851da', False), ('main.e771049', True),
    ('my_branch.abc1234', True), ('?', None),
])
def test_collect_marks_a_build_overtime_does_not_make(pc, monkeypatch, tmp_path, emu, custom):
    """1.02 C8: 5 of the first night's 25 reports came from main.e771049, a build that is not ours."""
    exe = tmp_path / 'shadPS4.exe'
    exe.write_bytes(b'MZ')
    monkeypatch.setattr(CR.gamesetup, 'emulator_identity', lambda e: {'emu': emu, 'timing': 'vblank60,neo0'})
    meta = CR.collect(str(exe), None, '')
    assert meta['emu'] == emu and meta['emu_custom'] is custom
    assert 'emu_custom' not in CR.collect(None, None, '')


# --- what counts as a crash ----------------------------------------------------------------------------------------
def test_a_fault_far_from_the_end_needs_an_exit_code():
    """1.02 review: without an exit code only a fault among the last END_LINES lines is a crash. In the 25 reports of
    2026-12-03 every fatal fault line is the log's last or next to last line. Four more logs end in a crash with no
    fault line of its own (exit 0xC0000005 / 0xC0000409) and carry an earlier first-chance fault 1700-15000 lines
    before the end: only the exit code tells, and a wider window would blame that earlier, harmless fault."""
    log = '[Core] <Critical> (Loading Job 0) signals.cpp:1 SignalHandler: Unhandled Exception code 0xc0000005 at 0x1\n'
    log += ''.join(f'[Lib.Http] <Info> http.cpp:1 line {i}\n' for i in range(CR.END_LINES + 5))
    assert not CR.crashed(log) and CR.crash_line(log) == ''
    assert CR.crashed(log, 0xC0000005) and not CR.crashed(log, 0)


PLAY = '[Lib.Ajm] <Info> (General Job 0) ajm.cpp:165 sceAjmInstanceDestroy: called context = 1, instance = 55\n'
TICK = '[Loader] <Info> () emulator.cpp:939 UpdatePlayTime: Playing time for CUSA11126: 4:58:22 1796325600\n'
RECORDER = ('[Core] <Info> (shadPS4:GpuCommandProcessor) vk_scheduler.cpp:591 SubmitPacket: Overtime recorder '
            '(last 10 s): 340992 draws recorded on the recorder thread\n')
THROW = ('[Debug] <Critical> (0x16c00001) signals.cpp:145 SignalHandler: Unhandled Exception code 0xe06d7363 at '
         '0x7ff8bbfa5369\n')
SEGV = ('[Debug] <Critical> (Loading Job 3) signals.cpp:146 SignalHandler: Unhandled Exception code 0xc0000005 at '
        '0x5ac966d\n')
ASSERT = '[Debug] <Critical> (shadPS4:PresentThread) vk_scheduler.cpp:294 SubmitExecution: Assertion Failed!\n'


@pytest.mark.parametrize('text, code, want', [
    ('', None, False),
    ('all fine\n', None, False),
    ('all fine\n', 0, False),
    ('all fine\n', 3221225477, True),           # 0xC0000005 as the exit code: no fault line needed (fail-fasts log none)
    ('all fine\n', -11, True),                  # Linux and macOS: killed by SIGSEGV
    ('SignalHandler: Unhandled Exception code 0xc0000005 at 0x809a91a5', None, True),
    ('[Lib] <Critical> (SimThread) semaphore.h:51 release: Assertion Failed!', None, True),
    (PLAY * 50 + SEGV, None, True),             # the lobby path: a fault that ends the log
    (PLAY * 50 + ASSERT + 'Device lost during submit\n', None, True),
    (PLAY * 50 + SEGV + PLAY * 19, None, True),  # within the last 20 lines, nothing after it but the game's own lines
    (PLAY * 50 + THROW, None, True),            # an uncaught C++ throw ends the log too
    # 1.01 false alarms (reports 7n53woijza, oo2ckq43sp, pcfq5nhtbs, qco4jlfhbh, ykudbhob5l): a first-chance C++ throw
    # the emulator catches and goes on from, the game plays on, the player closes it
    (PLAY * 5 + THROW + PLAY * 500 + TICK * 3, None, False),
    (PLAY * 5 + THROW + PLAY * 500 + TICK * 3, 0, False),
    (PLAY * 5 + THROW + PLAY * 20, None, False),             # 21 lines on: no longer at the end
    (PLAY * 5 + THROW + TICK + PLAY * 2, None, False),       # a play-time line after it: the game went on
    (PLAY * 5 + SEGV + RECORDER + PLAY, None, False),        # Native v3's recorder line (each 10 s) counts the same
    (PLAY * 5 + SEGV, 0, False),                # Play path: exit code 0 is a normal close whatever the log says
    (PLAY * 5 + THROW + PLAY * 500, 3221226505, True),     # 0xC0000409 after an old first-chance throw: a crash
], ids=lambda v: None if not isinstance(v, str) or len(v) < 40 else f'{len(v)}chars')
def test_a_crash_is_an_abnormal_exit_or_a_fault_that_ends_the_log(text, code, want):
    assert CR.crashed(text, code) is want


def test_a_huge_log_is_judged_by_its_end_only():
    text = THROW + PLAY * 200000 + TICK
    assert CR.crashed(text) is False and CR.crash_line(text) == '' and CR.crash_kind(text) == ''
    assert CR.crashed(text + SEGV) is True


# --- the server, against a local HTTP server -----------------------------------------------------------------------

class Server:
    """A local stand-in for POST /app/report and GET /app/report/wanted: `reply` is (status, body dict, headers)."""

    def __init__(self):
        self.posts, self.gets = [], []
        self.reply = (200, {'id': 'abcdefghij'}, {})
        self.wanted = {'wanted': False, 'match': None}
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, status, doc, headers):
                raw = json.dumps(doc).encode()
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                n = int(self.headers.get('Content-Length') or 0)
                outer.posts.append((self.path, self.headers.get('Content-Type'), self.rfile.read(n)))
                status, doc, headers = outer.reply
                self._send(status, doc, headers)

            def do_GET(self):
                outer.gets.append(self.path)
                self._send(200, outer.wanted, {})

        self.httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.base = f'http://127.0.0.1:{self.httpd.server_address[1]}'
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    s = Server()
    yield s
    s.close()


BODY = b'\x1f\x8b' + b'0' * 20


def test_send_posts_the_body_as_gzip_and_returns_the_id(server):
    assert CR.send(server.base, BODY) == 'abcdefghij'
    path, ctype, body = server.posts[0]
    assert path == '/app/report' and ctype == 'application/gzip' and body == BODY


@pytest.mark.parametrize('status, headers, text', [
    (413, {}, 'too big'),
    (429, {'Retry-After': '1800'}, 'Too many reports'),
    (404, {}, 'does not take reports yet'),
    (400, {}, 'refused'),
    (500, {}, 'error 500'),
])
def test_send_refusals_say_why_in_plain_words(server, status, headers, text):
    server.reply = (status, {'error': 'x'}, headers)
    with pytest.raises(CR.ReportError) as err:
        CR.send(server.base, BODY)
    assert text in str(err.value)


def test_a_rate_limit_says_when_to_try_again(server):
    server.reply = (429, {'error': 'slow down'}, {'Retry-After': '1800'})
    with pytest.raises(CR.ReportError, match='Try again in 30 minutes'):
        CR.send(server.base, BODY)


def test_a_server_that_does_not_answer_is_a_report_error():
    with pytest.raises(CR.ReportError, match='Could not reach'):
        CR.send('http://127.0.0.1:1', BODY, timeout=2)


def test_an_answer_without_an_id_is_refused(server):
    server.reply = (200, {'ok': True}, {})
    with pytest.raises(CR.ReportError, match='did not confirm'):
        CR.send(server.base, BODY)


def test_wanted_reads_the_servers_answer(server):
    server.wanted = {'wanted': True, 'match': 16}
    assert CR.wanted(server.base, 16349) == (True, 16)
    assert server.gets == ['/app/report/wanted?ext=16349']


def test_wanted_without_a_match_is_true_and_none(server):
    server.wanted = {'wanted': True, 'match': None}
    assert CR.wanted(server.base, 16349) == (True, None)


def test_wanted_is_false_when_the_server_says_no(server):
    assert CR.wanted(server.base, 16349) == (False, None)


@pytest.mark.parametrize('base, ext', [('http://127.0.0.1:1', 16349), ('http://127.0.0.1:1', 'abc')])
def test_wanted_never_raises(base, ext):
    assert CR.wanted(base, ext, timeout=2) == (False, None)


def test_linux_and_macos_name_the_user_and_the_computer_their_own_way(monkeypatch):
    monkeypatch.delenv('USERNAME', raising=False)
    monkeypatch.delenv('COMPUTERNAME', raising=False)
    monkeypatch.setenv('USER', 'deckard')
    monkeypatch.setenv('LOGNAME', 'deckard')
    names = CR._own_names('linux', node=lambda: 'steamdeck.lan')
    assert names == [('steamdeck.lan', '<pc>'), ('steamdeck', '<pc>'), ('deckard', '<user>')]
    assert CR._own_names('win32', node=lambda: 'steamdeck.lan') == []
    monkeypatch.setattr(CR.sys, 'platform', 'linux')
    monkeypatch.setattr(CR.platform, 'node', lambda: 'steamdeck')
    monkeypatch.setattr(CR, '_own_names', lambda: names)
    assert CR.scrub('deckard@steamdeck: /run/media/deckard/x') == '<user>@<pc>: /run/media/<user>/x'


# --- 1.01: several files in one report, the crash in words, the saves (plan C1, C3, C4) ---------------------------

def test_files_go_scrubbed_beside_the_log_and_pass_the_servers_check(pc):
    reports = pytest.importorskip('overtime_server.reports')       # the public copy has the app, not the server
    files = {'app.log': 'C:\\Users\\jdoe\\x and jdoe@mail.com\n', 'system.txt': 'PC GAMING-PC\n',
             '../bad.txt': 'x', 'notext.txt': 5}
    doc = json.loads(gzip.decompress(CR.build('manual', 'log\n', {}, files=files)))
    assert doc['files'] == {'app.log': '<home>\\x and <email>\n', 'system.txt': 'PC <pc>\n'}   # bad names left out
    reports.check(doc)


def test_a_report_without_files_has_no_files_key(pc):
    assert 'files' not in json.loads(gzip.decompress(CR.build('crash', 'log\n', {})))


def test_each_file_is_cut_to_its_first_and_last_lines(pc):
    text = '\n'.join(f'line {i}' for i in range(10000))
    doc = json.loads(gzip.decompress(CR.build('manual', '', {}, files={'app.log': text})))
    kept = doc['files']['app.log'].splitlines()
    assert len(kept) == CR.FILE_HEAD + CR.FILE_TAIL + 1 and 'lines left out' in kept[CR.FILE_HEAD]


def test_at_most_sixteen_files_go():
    files = {f'f{i}.txt': 'x' for i in range(20)}
    doc = json.loads(gzip.decompress(CR.build('manual', '', {}, files=files)))
    assert list(doc['files']) == [f'f{i}.txt' for i in range(16)]


def test_too_big_files_go_last_first_and_the_log_stays_whole(pc):
    import os
    noise = lambda n: '\n'.join(os.urandom(150).hex() for _ in range(n))   # noqa: E731 (hex: about half compresses)
    names = ['a.txt'] + [f'n{i}.txt' for i in range(6)]
    files = {'a.txt': 'small\n', **{n: noise(4000) for n in names[1:]}}      # six of about 0.6 MB gzip each
    log = 'crash line\n' * 100
    body = CR.build('manual', log, {}, files=files)
    doc = json.loads(gzip.decompress(body))
    assert len(body) <= CR.LOG_BODY
    assert doc['log'] == log
    kept = list(doc['files'])
    assert kept == names[:len(kept)] and 1 <= len(kept) < len(names)
    assert doc['meta']['files_left_out'] == len(names) - len(kept)         # 1.01 review: the server's copy says so
    assert 'files_left_out' not in json.loads(gzip.decompress(CR.build('manual', log, {}, files={'a.txt': 'x'})))['meta']


@pytest.mark.parametrize('text, kind', [
    ('[Render.Vulkan] <Critical> (shadPS4:GpuCommandProcessor) Shader binary info not found\n', 'shader error'),
    ('[Debug] <Critical> (SimThread) signals.cpp:145 SignalHandler: Unhandled Exception code 0xc0000005 at 0x809a91a5\n',
     'memory error'),
    ('[Debug] <Critical> (Job) vk_scheduler.cpp:60 SubmitOutOfBand: Assertion Failed!\nDevice lost during submit\n',
     'graphics device lost'),
    ('[Debug] <Critical> signals.cpp:145 SignalHandler: Unhandled Exception code 0xe06d7363 at 0x7ff\nmore\n',
     'emulator error'),
    ('[Debug] <Critical> Unreachable code! Unhandled access violation at code address 0x1: Read address 0x8\n',
     'memory error'),
    ('[Debug] <Critical> SignalHandler: Unhandled Exception code 0xC000001D at 0x61d166b\n', 'bad instruction'),
    ('[Debug] <Critical> image.cpp:128 Create: Assertion Failed!\n', 'emulator check failed'),
    ('[Debug] <Critical> (shadPS4:GpuCommandProcessor) vk_platform.h:66 Check: Assertion Failed!\n', 'graphics error'),
    ('[Debug] <Critical> (General Job 0) vk_semaphore.cpp:38 Refresh: Assertion Failed!\n', 'graphics error'),
    ('[Kernel] <Critical> something new\n', 'crash'),
    ('[Loader] <Info> a normal game\n', ''),
])
def test_a_crash_is_named_in_words(text, kind):
    assert CR.crash_kind('first line\n' + text) == kind
    assert bool(CR.crash_line(text)) is bool(kind)


def test_the_crash_line_is_the_last_one_without_its_end_of_line():
    text = 'a\n[Debug] <Critical> one\n[Debug] <Critical> two\n'
    assert CR.crash_line(text) == '[Debug] <Critical> two'


def test_an_old_throw_is_never_the_crash_line_nor_its_kind():
    text = PLAY + THROW + PLAY * 500 + SEGV
    assert CR.crash_line(text) == SEGV.strip() and CR.crash_kind(text) == 'memory error'
    text = PLAY + THROW + PLAY * 30 + SEGV       # the throw is 31 lines up: out of the end lines, not their kind
    assert CR.crash_kind(text) == 'memory error'


@pytest.mark.parametrize('code, kind', [
    (3221225477, 'memory error'),               # 0xC0000005
    (3221226505, 'emulator stopped itself'),    # 0xC0000409: a fail-fast, the log names nothing
    (2147483651, 'emulator check failed'),      # 0x80000003: an assertion's break
    (3221225501, 'bad instruction'),            # 0xC000001D
    (3489660927, 'stopped responding'),    # 0xCFFFFFFF: APPLICATION_HUNG, Windows closed it as not responding (1.04)
    (-11, 'memory error'), (139, 'memory error'), (-6, 'emulator stopped itself'), (-4, 'bad instruction'),
    (1, 'crash'),
    (0, ''),
])
def test_without_a_fault_line_the_exit_code_names_the_crash(code, kind):
    text = PLAY * 5 + THROW + PLAY * 500
    assert CR.crash_kind(text, code) == kind
    assert CR.crash_line(text, code) == ''


def test_a_fault_line_names_the_crash_before_the_exit_code():
    assert CR.crash_kind(PLAY + ASSERT + 'Device lost during submit\n', 2147483651) == 'graphics device lost'
    assert CR.crash_line(PLAY + ASSERT, 2147483651) == ASSERT.strip()
    assert CR.crash_line(PLAY + ASSERT, 0) == '' and CR.crash_kind(PLAY + ASSERT, 0) == ''


# --- the facts a report carries so reports sort themselves (1.02 C7) ------------------------------------------------

MODULES = (
    '[Core.Linker] <Info> () module.cpp:129 LoadModuleToMemory: Loading module eboot.bin to 0x5960000\n'
    '[Core.Linker] <Info> () module.cpp:143 LoadModuleToMemory: base_virtual_addr ......: 0x0000000005960000\n'
    '[Core.Linker] <Info> () module.cpp:144 LoadModuleToMemory: base_size ..............: 0x0000000006320000\n'
    '[Core.Linker] <Info> () module.cpp:145 LoadModuleToMemory: aligned_base_size ......: 0x0000000006320000\n'
    '[Core.Linker] <Info> (Game:Main) module.cpp:129 LoadModuleToMemory: Loading module libSceFios2.prx to 0x80000000\n'
    '[Core.Linker] <Info> (Game:Main) module.cpp:129 LoadModuleToMemory: Loading module libc.prx to 0x80990000\n'
    '[Core.Linker] <Info> (Game:Main) module.cpp:144 LoadModuleToMemory: base_size ..............: 0x0000000000100000\n'
)
MOUNTED = "[Kernel.Fs] <Info> (Loading Job 0) fs.cpp:160 Mount: Mounted '/savedata0' -> '{}'\n"
SAVES = 'C:\\Users\\jdoe\\AppData\\Roaming\\shadPS4\\home\\1000\\savedata\\CUSA11126\\'
SCREEN = ('[Kernel.Fs] <Info> (rwfilesys) file_system.cpp:192 open: path = /app0/nhl/ui/features/{}.lreq flags = 0x0 '
          'mode = 0777\n')


def _career_log(fault, *saves):
    return (MODULES + ''.join(MOUNTED.format(SAVES + s) for s in saves) + PLAY
            + SCREEN.format('pause/vvms/pausemenu/pausemenu') + PLAY
            + SCREEN.format('gmconnected/vvms/fullcalendar/simmingpopup') + fault)


def test_the_facts_place_the_fault_in_the_game_code_by_module_and_offset():
    facts = CR.log_facts(_career_log(SEGV, 'Profile0', 'BeAPro0', 'BeAGM0', 'BeAGM15'), 3221225477)
    assert facts == {'crash_line': SEGV.strip(), 'crash_kind': 'memory error', 'thread': 'Loading Job 3',
                     'address': '0x5ac966d', 'where': 'eboot.bin+0x16966d', 'last_screen': 'fullcalendar/simmingpopup',
                     'mode': 'Franchise'}


@pytest.mark.parametrize('address, where', [
    ('0x809a91a5', 'libc.prx+0x191a5'),
    ('0x7ff8bbfa5369', 'emulator'),             # outside every module the game loaded: the emulator's own code
    ('0x80000010', 'emulator'),                 # libSceFios2.prx's size was not logged: no guess
])
def test_an_address_is_named_by_the_module_the_log_put_there(address, where):
    fault = SEGV.replace('0x5ac966d', address)
    facts = CR.log_facts(_career_log(fault, 'BeAPro0'))
    assert facts['where'] == where and facts['address'] == address and facts['mode'] == 'Be a Pro'


# --- the 1.04 emulator's crash dump (docs/release/v1.04.0-crashes.md) ------------------------------------------------
DUMP = ('[Debug] <Error> (Loading Job 3) signals.cpp:181 OvertimeCrashDump: Overtime crash regs: rip=0x5ac966d '
        'rsp=0x7ff00 rbp=0x0 rax=0x0 rbx=0x1 rcx=0x2 rdx=0x3 rsi=0x4 rdi=0x0 r8=0x0 r9=0x0 r10=0x0 r11=0x0 r12=0x0 '
        'r13=0x0 r14=0x0 r15=0x0\n'
        '[Debug] <Error> (Loading Job 3) signals.cpp:186 OvertimeCrashDump: Overtime crash at: eboot.bin+0x39511be '
        'mov r13, [rdi+0x20]\n'
        '[Debug] <Error> (Loading Job 3) signals.cpp:206 OvertimeCrashDump: Overtime crash stack: eboot.bin+0x1a2b3c '
        'eboot.bin+0x4d5e6f\n')


def test_the_crash_dump_names_the_instruction_and_its_callers():
    facts = CR.log_facts(_career_log(SEGV + DUMP, 'Profile0', 'BeAGM16'), 3221225477)
    assert facts['crash_at'] == 'eboot.bin+0x39511be mov r13, [rdi+0x20]'
    assert facts['stack'] == 'eboot.bin+0x1a2b3c eboot.bin+0x4d5e6f'
    assert facts['crash_line'] == SEGV.strip() and facts['where'] == 'eboot.bin+0x16966d'


def test_a_dump_from_before_the_fault_or_a_normal_close_is_not_carried():
    assert 'stack' not in CR.log_facts(_career_log(DUMP + PLAY + SEGV, 'Profile0'), 3221225477)
    assert 'stack' not in CR.log_facts(_career_log(PLAY + DUMP, 'Profile0'), 0)


RES1440 = '[Loader] <Info> () memory_patcher.cpp:417 PatchMemory: Applied patch: Resolution 2560x1440 (Kravickas), ' \
          'Offset: 0x7f2bd70, Value: B8000A0000\n'


@pytest.mark.parametrize('dmem, kind', [(None, 'resolution without its memory'), (3500, 'memory error'),
                                        (6000, 'memory error')])
def test_a_crash_above_1080p_without_its_dmem_is_named(dmem, kind):
    """Lab g4b 2026-12-15: 1440p with no Additional DMem crashes at video start (rgo4kvclp7); with 3500 it boots."""
    head = RES1440 + (f'[Kernel.Vmm] <Warning> () memory.cpp:70 SetupMemoryRegions: extraDmemInMbytes is {dmem} MB! '
                      'Old Direct Size: 0x148000000\n' if dmem else '')
    facts = CR.log_facts(head + _career_log(SEGV, 'Profile0'), 3221225477)
    assert facts['crash_kind'] == kind


def test_1080p_or_a_clean_close_is_never_named_for_dmem():
    assert CR.log_facts(_career_log(SEGV, 'Profile0'), 3221225477)['crash_kind'] == 'memory error'
    assert CR.log_facts(RES1440 + _career_log(PLAY, 'Profile0'), 0)['crash_kind'] == ''


def test_a_log_without_a_module_map_cannot_place_the_address():
    facts = CR.log_facts(_career_log(SEGV, 'BeAPro0').replace(MODULES, ''), 3221225477)
    assert facts['address'] == '0x5ac966d' and facts['where'] == '?'


def test_an_assertion_names_its_thread_and_the_emulator():
    facts = CR.log_facts(_career_log(ASSERT + 'Device lost during submit\n', 'Season0'), 2147483651)
    assert (facts['thread'], facts['address'], facts['where']) == ('shadPS4:PresentThread', '', 'emulator')
    assert facts['crash_kind'] == 'graphics device lost' and facts['mode'] == 'Season'


def test_a_normal_close_keeps_only_where_the_game_was():
    facts = CR.log_facts(_career_log(PLAY * 30, 'Profile0', 'RosterCustom0'), 0)
    assert facts == {'crash_line': '', 'crash_kind': '', 'thread': '', 'address': '', 'where': '',
                     'last_screen': 'fullcalendar/simmingpopup', 'mode': ''}
    assert CR.log_facts('', None) == {}


def test_a_fail_fast_without_a_fault_line_has_its_kind_and_no_place():
    facts = CR.log_facts(_career_log(PLAY * 30, 'ThreeOnThree0'), 3221226505)
    assert facts['crash_kind'] == 'emulator stopped itself' and facts['crash_line'] == ''
    assert (facts['thread'], facts['address'], facts['where']) == ('', '', '') and facts['mode'] == 'Threes'


def test_collect_carries_the_facts_scrubbed_with_the_exit_code_it_is_given(pc):
    log = _career_log(SEGV.replace('0x5ac966d', '0x809a91a5'), 'BeAPro0') + 'C:\\Users\\jdoe\\x\n'
    meta = CR.collect(None, None, log, more={'start': 'play', 'exit_code': 3221225477})
    assert meta['where'] == 'libc.prx+0x191a5' and meta['crash_kind'] == 'memory error'
    assert meta['mode'] == 'Be a Pro' and meta['exit_code'] == 3221225477
    assert 'crash_line' in CR.collect(None, None, PLAY, more={'exit_code': 0})
    assert 'crash_line' not in CR.collect(None, None, '')


def test_the_saves_the_game_mounted_are_named_once_each_in_order():
    line = "[Kernel.Fs] <Info> (Loading Job 0) fs.cpp:160 Mount: Mounted '/savedata0' -> '{}'\n"
    base = 'C:\\Users\\jdoe\\AppData\\Roaming\\shadPS4\\home\\1000\\savedata\\CUSA11126\\'
    text = ''.join(line.format(base + n) for n in ('Profile0', 'RosterCustom0', 'Profile0', 'BEAPRO1'))
    text += line.format('/home/jdoe/.local/share/shadPS4/home/1000/savedata/CUSA11126/SEASON0')
    assert CR.saves_in(text) == 'Profile0, RosterCustom0, BEAPRO1, SEASON0'
    assert CR.saves_in('no saves\n') == ''


def test_collect_adds_the_more_values_typed_and_scrubbed(pc):
    meta = CR.collect(None, None, '', more={'start': 'play', 'exit_code': 3, 'saves': 'jdoe save'})
    assert meta['start'] == 'play' and meta['exit_code'] == 3 and meta['saves'] == '<user> save'


def test_the_short_windows_name_of_the_home_folder_goes_too(monkeypatch):
    """1.01 round F: Windows can name the home folder by its short 8.3 name (C:\\Users\\JOHNSM~1, as %TEMP% often
    does), which shows most of the user name; the scrub matched the long name only."""
    monkeypatch.setenv('USERPROFILE', 'C:\\Users\\John Smith')
    monkeypatch.setattr(CR, '_short_path', lambda path: 'C:\\Users\\JOHNSM~1')
    out = CR.scrub('temp C:\\Users\\JOHNSM~1\\AppData\\Local\\Temp\\x.tmp and c:/users/john smith/y')
    assert 'JOHNSM' not in out and 'john smith' not in out.lower()
    assert out == 'temp <home>\\AppData\\Local\\Temp\\x.tmp and <home>/y'


def test_the_short_name_look_never_raises():
    assert CR._short_path('') == '' and isinstance(CR._short_path('C:\\no\\such\\folder'), str)


# --- the game's save files (1.03, owner 2026-12-09) -----------------------------------------------------------------

def _save(root, name, data=b'D' * 1000, index=b'I' * 40, when=1_765_000_000):
    """A save folder like the game's (synthetic bytes): DATA, INDEX and sce_sys, which is never sent."""
    import os
    folder = root / name
    (folder / 'sce_sys').mkdir(parents=True)
    (folder / 'DATA').write_bytes(data)
    (folder / 'INDEX').write_bytes(index)
    (folder / 'NAME').write_bytes(b'name')
    (folder / 'sce_sys' / 'icon0.png').write_bytes(b'\x89PNG')
    (folder / 'sce_sys' / 'param.sfo').write_bytes(b'\x00PSF')
    os.utime(folder / 'DATA', (when, when))
    return folder


def _unzip(data):
    import io
    import zipfile
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: z.read(n) for n in z.namelist()}


def test_the_saves_picked_are_the_last_career_the_last_roster_and_the_profile_then_the_newest():
    # a Franchise game mounts many slots to list them; the one played is mounted last
    log = ''.join(MOUNTED.format(SAVES + s) for s in
                  ('Profile0', 'RosterCustom0', 'BeAGM0', 'BeAGM1', 'BeAGM15', 'Profile0', 'RosterOnline0', 'BeAGM1'))
    assert CR.mounts(log) == ['RosterCustom0', 'BeAGM0', 'BeAGM15', 'Profile0', 'RosterOnline0', 'BeAGM1']
    assert CR.pick_saves(CR.mounts(log)) == ['BeAGM1', 'RosterOnline0', 'Profile0', 'BeAGM15']
    assert CR.pick_saves('Profile0, RosterCustom0') == ['RosterCustom0', 'Profile0']     # saves_in's text
    assert CR.pick_saves(['..', 'a/b', 'x' * 33, '', 'Season0', None]) == ['Season0']


def test_a_save_goes_as_data_and_index_with_a_listing_never_its_sce_sys(tmp_path):
    _save(tmp_path, 'RosterCustom0', data=b'R' * 5000)
    _save(tmp_path, 'Profile0', data=b'P' * 300)
    out = CR.pack_saves(str(tmp_path), ['Profile0', 'RosterCustom0'], now=1_765_100_000)
    files = _unzip(out['zip'])
    assert sorted(files) == ['Profile0/DATA', 'Profile0/INDEX', 'RosterCustom0/DATA', 'RosterCustom0/INDEX',
                             'saves.json']
    assert files['RosterCustom0/DATA'] == b'R' * 5000
    listing = json.loads(files['saves.json'])
    assert listing['RosterCustom0']['files']['DATA']['bytes'] == 5000
    assert listing['RosterCustom0']['modified_utc'] == '2025-12-06T05:46:40Z'
    assert out['meta']['save_RosterCustom0'].startswith('5000 bytes, 2025-12-06 05:46:40 UTC, sha256 ')
    assert out['meta']['save_RosterCustom0'].endswith(', in this report')
    assert sorted(out['sent'].values()) == ['Profile0', 'RosterCustom0']
    assert listing['Profile0']['sha256'] in out['sent']


def test_a_save_sent_lately_is_named_not_sent_again_and_an_old_one_goes_again(tmp_path):
    _save(tmp_path, 'RosterCustom0')
    first = CR.pack_saves(str(tmp_path), ['RosterCustom0'], now=1_765_100_000)
    sha = next(iter(first['sent']))
    again = CR.pack_saves(str(tmp_path), ['RosterCustom0'], sent={sha: {'rid': 'abcdefghij', 'at': 1_765_100_000}},
                          now=1_765_100_000 + 3600)
    assert again['zip'] is None and again['sent'] == {}
    assert again['meta']['save_RosterCustom0'].endswith(', sent with report abcdefghij')
    later = CR.pack_saves(str(tmp_path), ['RosterCustom0'], sent={sha: {'rid': 'abcdefghij', 'at': 1_765_100_000}},
                          now=1_765_100_000 + CR.SAVES_KEEP + 1)
    assert later['zip'] is not None


def test_a_missing_or_too_big_save_is_named_and_the_rest_still_goes(tmp_path, monkeypatch):
    import os
    _save(tmp_path, 'Profile0', data=os.urandom(3000))
    _save(tmp_path, 'BeAGM1', data=os.urandom(9000))
    monkeypatch.setattr(CR, 'SAVES_MAX', 6000)
    out = CR.pack_saves(str(tmp_path), ['Profile0', 'RosterCustom0', 'BeAGM1'])
    assert out['meta']['save_RosterCustom0'] == 'not readable'
    assert out['meta']['save_BeAGM1'].endswith('left out (too big)')
    assert sorted(_unzip(out['zip'])) == ['Profile0/DATA', 'Profile0/INDEX', 'saves.json']
    assert CR.pack_saves(None, ['Profile0']) == {'zip': None, 'meta': {}, 'sent': {}}


def test_the_saves_ride_after_the_log_fits_so_a_save_never_costs_the_log(pc):
    import base64
    import os
    log = ''.join(f'line {i} ' + os.urandom(40).hex() + '\n' for i in range(40000))     # cut to fit LOG_BODY
    bare = CR.build('crash', log, {'app_version': '1.03.0'})
    saves = os.urandom(3 << 20)
    body, kept = CR.build_report('crash', log, {'app_version': '1.03.0'}, saves=saves)
    assert kept and CR.LOG_BODY < len(body) <= CR.MAX_BODY and len(bare) <= CR.LOG_BODY
    doc, doc0 = json.loads(gzip.decompress(body)), json.loads(gzip.decompress(bare))
    assert doc['log'] == doc0['log'] and 'lines left out' in doc['log']
    assert doc['attach']['name'] == 'saves.zip' and base64.b64decode(doc['attach']['b64']) == saves


def test_saves_that_would_pass_the_cap_are_left_out_and_the_meta_says_so(pc, monkeypatch):
    import os
    monkeypatch.setattr(CR, 'MAX_BODY', 2000)     # the bare body is about 300 bytes
    body, kept = CR.build_report('crash', 'a\nb\n', {}, saves=os.urandom(5000))
    doc = json.loads(gzip.decompress(body))
    assert not kept and 'attach' not in doc and doc['meta']['saves_left_out'] == 'too big'
    with pytest.raises(ValueError):
        CR.build_report('cpu', '', {}, attach=('x.zip', b'z'), saves=b's')


def test_a_413_is_too_big_so_the_report_can_go_again_without_saves(server):
    server.reply = (413, {'error': 'x'}, {})
    with pytest.raises(CR.TooBig):
        CR.send(server.base, BODY)
    assert issubclass(CR.TooBig, CR.ReportError)


def test_the_sent_saves_are_remembered_and_old_ones_dropped(tmp_path):
    path = str(tmp_path / 'saves-sent.json')
    assert CR.load_sent(path) == {}
    CR.remember_sent(path, ['a' * 64], 'aaaaaaaaaa', now=1_000)
    CR.remember_sent(path, ['b' * 64], 'bbbbbbbbbb', now=1_000 + CR.SAVES_KEEP + 5)
    assert CR.load_sent(path) == {'b' * 64: {'rid': 'bbbbbbbbbb', 'at': 1_000 + CR.SAVES_KEEP + 5}}
    (tmp_path / 'bad.json').write_text('[1]')
    assert CR.load_sent(str(tmp_path / 'bad.json')) == {}
    CR.remember_sent(str(tmp_path / 'no' / 'such' / 'x.json'), ['c'], 'r')      # never raises


def test_a_closed_connection_is_unreachable_so_the_report_can_go_again_without_saves():
    """A server before 1.03 closes on a big body before reading it: WinError 10053, not the 413."""
    def opener(req, timeout=None):
        raise ConnectionAbortedError(10053, 'An established connection was aborted')
    with pytest.raises(CR.Unreachable):
        CR.send('https://example.invalid', BODY, opener=opener)
    assert issubclass(CR.Unreachable, CR.ReportError)


def test_saves_left_out_for_size_are_not_called_in_this_report(pc, monkeypatch):
    import os
    monkeypatch.setattr(CR, 'MAX_BODY', 2000)
    meta = {'save_RosterCustom0': '1000 bytes, 2026-12-08 21:43:10 UTC, sha256 abcd, in this report',
            'save_Profile0': '40 bytes, 2026-12-08 21:43:10 UTC, sha256 ef01, sent with report rid0'}
    body, kept = CR.build_report('crash', 'a\nb\n', meta, saves=os.urandom(5000))
    got = json.loads(gzip.decompress(body))['meta']
    assert not kept and got['saves_left_out'] == 'too big'
    assert got['save_RosterCustom0'].endswith(', left out (too big)')
    assert got['save_Profile0'].endswith(', sent with report rid0')
    assert meta['save_RosterCustom0'].endswith(', in this report')     # the caller's dict is left as it was


def test_a_dedup_file_with_wrong_values_is_read_as_far_as_it_is_good(tmp_path):
    path = tmp_path / 'saves-sent.json'
    path.write_text(json.dumps({'a' * 64: {'rid': 'x', 'at': 'soon'}, 'b' * 64: {'rid': 'y', 'at': 5},
                                'c' * 64: {'rid': 7, 'at': 5}, 'd' * 64: {'rid': 'z', 'at': None}}))
    assert CR.load_sent(str(path)) == {'b' * 64: {'rid': 'y', 'at': 5}, 'd' * 64: {'rid': 'z', 'at': 0}}
    CR.remember_sent(str(path), ['e' * 64], 'rid1', now=10)
    assert set(CR.load_sent(str(path))) == {'b' * 64, 'd' * 64, 'e' * 64}


def test_two_reports_remembering_at_once_keep_both(tmp_path):
    import threading
    path = str(tmp_path / 'saves-sent.json')
    threads = [threading.Thread(target=CR.remember_sent, args=(path, [f'{n:064x}'], f'rid{n}')) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(CR.load_sent(path)) == 8


def test_a_5xx_is_a_server_error_with_its_code(server):
    server.reply = (502, {'error': 'x'}, {})
    with pytest.raises(CR.ServerError) as err:
        CR.send(server.base, BODY)
    assert err.value.code == 502 and 'error 502' in str(err.value) and issubclass(CR.ServerError, CR.ReportError)


# --- 1.05: crashes outside the game's code (docs/notes/rx580-div0-startup.md, emu-7109-regressions.md) ---------------
DIV0 = ('[Debug] <Critical> (shadPS4:GpuCommandProcessor) signals.cpp:300 SignalHandler: Unhandled Exception code '
        '0xc0000094 at amdvlk64.dll+0x1a2b3c (integer divide by zero)\n')
DRIVER_DUMP = ('[Debug] <Error> (shadPS4:GpuCommandProcessor) signals.cpp:160 OvertimeCrashDump: Overtime crash at: '
               'amdvlk64.dll+0x1a2b3c div ecx\n')


def test_a_divide_by_zero_in_a_gpu_driver_is_a_driver_crash():
    assert CR.crash_kind(_career_log(DIV0 + DRIVER_DUMP, 'Profile0'), 3221225620) == 'graphics driver crash'
    assert CR.log_facts(_career_log(DIV0 + DRIVER_DUMP, 'Profile0'), 3221225620)['crash_kind'] == \
        'graphics driver crash'


def test_a_divide_by_zero_with_no_line_is_named_from_its_exit_code():
    """1.02-1.04 emulators logged nothing for it (RX 580 2048SP, 5 reports 2026-12-17)."""
    assert CR.crash_kind(_career_log(PLAY, 'Profile0'), 3221225620) == 'divide by zero'
    assert CR.crash_kind(_career_log(DIV0, 'Profile0'), 3221225620) == 'divide by zero'


@pytest.mark.parametrize('at', ['eboot.bin+0x39511be mov r13, [rdi+0x20]', 'shadPS4.exe+0x1234 div ecx', ''])
def test_only_a_driver_dll_makes_a_driver_crash(at):
    assert CR.driver_module(at) == ''


@pytest.mark.parametrize('at, dll', [('amdvlk64.dll+0x10 div ecx', 'amdvlk64.dll'),
                                     ('nvoglv64.dll+0x99 mov eax, [rcx]', 'nvoglv64.dll'),
                                     ('igvk64.dll+0x5 ud2', 'igvk64.dll')])
def test_driver_dlls_are_named(at, dll):
    assert CR.driver_module(at) == dll


def test_a_page_file_too_small_is_named():
    """pjkelycxqs (Ryzen 5 5600G, 2026-12-16): MapRegion asserts, then Windows' words."""
    end = ('[Debug] <Critical> () address_space.cpp:352 MapRegion: Assertion Failed!\n'
           'The paging file is too small for this operation to complete.\n')
    assert CR.crash_kind(_career_log(end, 'Profile0'), 2147483651) == 'page file too small'
