import os

import pytest

from overtime_core import xmlpatch

PATCHES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'patches')


def _read(name):
    with open(os.path.join(PATCHES, name), 'rb') as f:
        return f.read()


def test_reproduces_the_lan_patch():
    assert xmlpatch.build('192.168.1.15').encode('utf-8') == _read('overtime_lan.xml')


def test_reproduces_the_dev_patch():
    assert xmlpatch.build('localhost', newline='\n').encode('utf-8') == _read('overtime_dev.xml')


def test_targets_and_blocks():
    text = xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/')
    # accounts (24, the login) names the host, so Caddy routes it by name; the IP only where the name doesn't fit
    assert xmlpatch.targets(text) == {'redirector': 'ot.puckpeak.com', 'nucleus': [
        'https://ot.puckpeak.com/', 'https://91.98.195.150/', 'https://91.98.195.150/']}
    blocks = xmlpatch.parse(text)
    assert [b['name'] for b in blocks] == [
        'ProtoHttp: accept EAGAIN while waiting for the status code', 'Redirector host: ot.puckpeak.com',
        'QoS coordinator: skip TLS cert validation', 'Nucleus hosts: ot.puckpeak.com, 91.98.195.150',
        '60 FPS replays (Kravickas)', 'Resolution 2560x1440 (Kravickas)', 'Resolution 1280x720 (Kravickas)',
        'Resolution 3840x2160 (Kravickas)', 'Resolution 5120x2880 (Kravickas)', 'Resolution 7680x4320 (Kravickas)',
        'Compute features off (Kravickas)', xmlpatch.THREES_REWARDS_TITLE, 'Cross-vendor exact math (rcp/rsqrt)',
        xmlpatch.WOC_UNLOCK_TITLE, xmlpatch.CHEL_MAX_TITLE, xmlpatch.ONES_TWO_TITLE,
        'R1: cap check on the Franchise per-team list append', xmlpatch.CLASSIC32_TITLE, xmlpatch.DAILY_COUNT_TITLE,
        xmlpatch.TRADE_STATE_TITLE, xmlpatch.DRAFT_TEAM_TITLE,
        'BAP32: Seattle in Be a Pro', 'E32: 32 teams in every mode']
    off = (xmlpatch.RES1440_TITLE, xmlpatch.RES720_TITLE, xmlpatch.RES2160_TITLE, xmlpatch.RES2880_TITLE,
           xmlpatch.RES4320_TITLE, xmlpatch.COMPUTE_OFF_TITLE)
    assert all(b['enabled'] == (b['name'] not in off) and b['app_ver'] == '01.60' for b in blocks)


def test_feature_subset_keeps_order():
    text = xmlpatch.build('localhost', features=('eagain', 'qos_ncrt'))
    assert [b['lines'][0][0] for b in xmlpatch.parse(text)] == ['0x3C90813', '0x3C5AA16']
    assert xmlpatch.targets(text) == {'redirector': None, 'nucleus': []}


@pytest.mark.parametrize('host, nucleus_url', [
    ('ot.puckpeak.com', None),                       # https://ot.puckpeak.com/ = 24, gateway holds 23
    ('a-very-long-hostname-for-redirector.example', 'https://1.2.3.4/'),  # redirector holds 29
    ('bad host', None),
    ('localhost"', None),
    ('localhost', 'ftp://localhost/'),
    ('localhost', 'https://localhost'),
    ('my--pc.lan', None),                            # '--' would end the XML comment that names the host
    ('localhost', 'https://a--b/'),
])
def test_refused(host, nucleus_url):
    with pytest.raises(xmlpatch.PatchError):
        xmlpatch.build(host, nucleus_url)


def test_nucleus_url_only_where_the_host_does_not_fit():
    text = xmlpatch.build('192.168.1.15', 'https://91.98.195.150/')  # https://192.168.1.15/ = 21, fits every slot
    assert xmlpatch.targets(text)['nucleus'] == ['https://192.168.1.15/'] * 3


def test_slot_room_limits():
    xmlpatch.build('91.98.195.150')  # https://91.98.195.150/ = 22, fits every slot
    xmlpatch.build('a' * 29, 'https://1.2.3.4/')
    with pytest.raises(xmlpatch.PatchError):
        xmlpatch.build('a' * 30, 'https://1.2.3.4/')


def test_unknown_feature_refused():
    with pytest.raises(xmlpatch.PatchError):
        xmlpatch.build('localhost', features=('eagain', 'warp_drive'))


def test_parse_rejects_garbage():
    with pytest.raises(xmlpatch.PatchError):
        xmlpatch.parse('not xml at all')


def test_expansion32_is_one_line_and_default():
    assert xmlpatch.DEFAULT[-1] == 'expansion32'
    text = xmlpatch.build('localhost', newline='\n')
    blocks = xmlpatch.parse(text)
    assert blocks[-1] == {'name': 'E32: 32 teams in every mode', 'app_ver': '01.60', 'enabled': True,
                          'lines': [('0x6F7963', 'C6051E2EC50501')]}
    # without the switch: the same file minus its last block, hosts untouched
    no32 = xmlpatch.build('localhost', features=xmlpatch.DEFAULT[:-1], newline='\n')
    assert xmlpatch.targets(text) == xmlpatch.targets(no32)
    assert text.startswith(no32[:-len(xmlpatch.FOOTER)]) and text.endswith(xmlpatch.FOOTER)


def test_expansion32_off_writes_the_stock_bytes():
    """For a roster whose Seattle is empty or inactive (New Season crashes with the switch on, ws8 run7a)."""
    on = xmlpatch.build('192.168.1.15')
    off = xmlpatch.expansion32_off(on)
    assert xmlpatch.expansion32(on) and not xmlpatch.expansion32(off)
    assert xmlpatch.parse(off)[-1]['lines'] == [('0x6F7963', 'C6051E2EC50500')]
    # the Be a Pro block goes off with the switch (its league would stay at 31)
    assert xmlpatch.bap32(on) and not xmlpatch.bap32(off)
    assert xmlpatch.parse(off)[-2] == {**xmlpatch.parse(on)[-2], 'enabled': False}
    assert xmlpatch.parse(off)[:-2] == xmlpatch.parse(on)[:-2] and xmlpatch.targets(off) == xmlpatch.targets(on)
    assert xmlpatch.expansion32_off(off) == off
    no32 = xmlpatch.build('localhost', features=xmlpatch.DEFAULT[:-2], newline='\n')
    assert not xmlpatch.expansion32(no32) and xmlpatch.expansion32_off(no32) == no32
    bap_only = xmlpatch.build('localhost', features=xmlpatch.DEFAULT[:-1], newline='\n')
    assert not xmlpatch.bap32(xmlpatch.expansion32_off(bap_only))
    disabled = on.replace('Name="E32: 32 teams in every mode" AppVer="01.60" AppElf="eboot.bin" isEnabled="true"',
                          'Name="E32: 32 teams in every mode" AppVer="01.60" AppElf="eboot.bin" isEnabled="false"')
    assert disabled != on and not xmlpatch.expansion32(disabled)
    reordered = on.replace('Address="0x6F7963" Value="C6051E2EC50501"', 'Value="C6051E2EC50501" Address="0x6F7963"')
    with pytest.raises(xmlpatch.PatchError):
        xmlpatch.expansion32_off(reordered)


@pytest.mark.game
def test_expansion32_patches_the_stock_default_store(game_dir):
    """The line rewrites the static initialiser's `mov byte [rip+disp32], 0` of the tweak's default byte (object
    0x5f4a750 + 0x38), found once in the eboot; only the immediate changes."""
    import struct
    path = os.path.join(game_dir, 'eboot.bin-decrypted')
    if not os.path.exists(path):
        pytest.skip('no decrypted eboot')
    with open(path, 'rb') as f:
        elf = f.read()
    addr, value = xmlpatch.FEATURES['expansion32'].lines[0]
    vaddr, new = int(addr, 16) - 0x400000, bytes.fromhex(value)
    phoff, phnum = struct.unpack_from('<Q', elf, 0x20)[0], struct.unpack_from('<H', elf, 0x38)[0]
    for k in range(phnum):
        _t, _f, off, va, _pa, size, _ms, _al = struct.unpack_from('<IIQQQQQQ', elf, phoff + k * 56)
        if size and va <= vaddr < va + size:
            stock = elf[off + vaddr - va:off + vaddr - va + len(new)]
            break
    else:
        pytest.fail('address not in a loaded segment')
    assert stock == new[:-1] + b'\0' and elf.count(stock) == 1
    disp = struct.unpack_from('<i', stock, 2)[0]
    assert vaddr + len(stock) + disp == 0x5f4a750 + 0x38


def _jmp_target(addr, code, at):
    """Target of the E9 rel32 at byte `at` of `code` placed at vaddr `addr`."""
    import struct
    assert code[at] == 0xE9
    return addr + at + 5 + struct.unpack_from('<i', code, at + 1)[0]


def test_ledger_cap_is_default_and_wired():
    """In DEFAULT since R1's runs c1 / e1 (expansion career to the season-2 preseason with no crash), before the
    Classic Franchise block, the daily count guard, the Be a Pro block and the 32-team switch (the last two stay
    last)."""
    assert xmlpatch.DEFAULT[-7:] == ('ledger_cap', 'classic32', 'daily_count', 'trade_state', 'draft_team', 'bap32',
                                     'expansion32')
    text = xmlpatch.build('localhost', newline='\n')
    block = xmlpatch.parse(text)[-7]
    assert block['enabled'] and block['name'] == 'R1: cap check on the Franchise per-team list append'
    assert block['lines'] == xmlpatch.FEATURES['ledger_cap'].lines and len(block['lines']) == 2 + 2 * len(RESIDUAL)
    (hook_a, hook_v), (cave_a, cave_v) = block['lines'][:2]
    hook, cave = bytes.fromhex(hook_v), bytes.fromhex(cave_v)
    hook_at, cave_at = int(hook_a, 16) - 0x400000, int(cave_a, 16) - 0x400000
    # hook: jmp cave, nops up to the next original instruction (0x423ce7d)
    assert _jmp_target(hook_at, hook, 0) == cave_at and hook[5:] == b'\x90' * 7 and hook_at + len(hook) == 0x423ce7d
    # cave: mov rdi,[rdx+rax+0x10]; cmp rsi,rdi; jae full; the 3 original instructions; jmp back; full: jmp cleanup
    assert cave[:10] == bytes.fromhex('488B7C02104839FE7311')
    assert cave[10:22] == bytes.fromhex('488D440208488D7E38488938')
    assert _jmp_target(cave_at, cave, 22) == 0x423ce7d
    assert 10 + cave[9] == 27 and _jmp_target(cave_at, cave, 27) == 0x423b41b and len(cave) == 32


# The same ledger's four other appends (R1 residual sites): flat address of the not-found block, its stock bytes (the
# hook overwrites exactly them), the function's found continuation (where a full list takes its last entry)
RESIDUAL = ((0x42094b1, '488D440808488D5338488910', 0x42094ed),
            (0x421146f, '488D440808488D5738488910', 0x42114b3),
            (0x422c2af, '488D440808488D5638C5F857C0488910', 0x422c2f2),
            (0x422487f, '488D440808498D542438488910', 0x42248c3))


def _sites():
    lines = xmlpatch.FEATURES['ledger_cap'].lines
    return [(int(h, 16) - 0x400000, bytes.fromhex(hv), int(c, 16) - 0x400000, bytes.fromhex(cv))
            for (h, hv), (c, cv) in zip(lines[0::2], lines[1::2])]


def test_ledger_cap_residual_sites_merge_into_the_last_entry():
    """Each hook jumps to its cave over exactly the stock block; the cave: mov rdx,[rax+rcx+0x10]; cmp end,rdx; jae
    full; the stock block; jmp back; full: the end pointer one entry back (lea r,[r-0x38]); jmp found."""
    sites = _sites()[1:]
    assert [h for h, *_ in sites] == [r[0] for r in RESIDUAL]
    for (hook_at, hook, cave_at, cave), (_a, stock, found) in zip(sites, RESIDUAL):
        stock = bytes.fromhex(stock)
        n = len(stock)
        assert len(hook) == n and _jmp_target(hook_at, hook, 0) == cave_at and hook[5:] == b'\x90' * (n - 5)
        assert cave[:5] == bytes.fromhex('488B540810') and cave[8] == 0x73 and cave[10:10 + n] == stock
        assert _jmp_target(cave_at, cave, 10 + n) == hook_at + n and 10 + cave[9] == 15 + n
        assert cave[15 + n:-5] in (bytes.fromhex(x) for x in ('488D5BC8', '488D7FC8', '488D76C8', '4D8D6424C8'))
        assert _jmp_target(cave_at, cave, len(cave) - 5) == found
    caves = sorted((c, c + len(cv)) for _h, _hv, c, cv in _sites())
    assert all(end <= nxt for (_s, end), (nxt, _e) in zip(caves, caves[1:])) and caves[-1][1] <= 0x56eb100


@pytest.mark.game
def test_ledger_cap_matches_the_stock_eboot(game_dir):
    """The hook overwrites exactly the append's 3 instructions; the cave sits past the r-x segment's end but inside its
    last aligned page (mapped with it, zero-filled; the f1 run executed it)."""
    import struct
    path = os.path.join(game_dir, 'eboot.bin-decrypted')
    if not os.path.exists(path):
        pytest.skip('no decrypted eboot')
    with open(path, 'rb') as f:
        elf = f.read()
    phoff, phnum = struct.unpack_from('<Q', elf, 0x20)[0], struct.unpack_from('<H', elf, 0x38)[0]
    text = [struct.unpack_from('<IIQQQQQQ', elf, phoff + k * 56) for k in range(phnum)]
    text = [h for h in text if h[0] == 1 and h[1] & 1]  # PT_LOAD, PF_X
    assert len(text) == 1
    _t, _fl, off, va, _pa, filesz, memsz, align = text[0]
    page_end = (va + memsz + align - 1) // align * align
    assert filesz == memsz
    stocks = ['488D440208488D7E38488938'] + [s for _a, s, _f in RESIDUAL]
    for (hook_at, hook, cave_at, cave), stock in zip(_sites(), stocks):
        assert elf[off + hook_at - va:off + hook_at - va + len(hook)] == bytes.fromhex(stock)
        assert va + memsz <= cave_at and cave_at + len(cave) <= page_end


def _threes_rewards():
    (hook_a, hook_v), (cave_a, cave_v) = xmlpatch.FEATURES['threes_rewards'].lines
    return int(hook_a, 16) - 0x400000, bytes.fromhex(hook_v), int(cave_a, 16) - 0x400000, bytes.fromhex(cave_v)


def test_threes_rewards_is_default_and_wired():
    """0x1406990's equal_range: the hook replaces `cmovnz r8,rcx; mov rax,[r8+8]` (8 bytes) with jmp cave + 3 nops; the
    cave: je notfound (ZF of cmp rcx,rdx at 0x1406fb3 still live); mov r8,rcx; mov rax,[r8+8]; jmp 0x1406fc5;
    notfound: jmp 0x1406fd3 (the cmovz there writes 0xffff). Past bap32's caves, local only."""
    assert xmlpatch.DEFAULT.index('threes_rewards') < xmlpatch.DEFAULT.index('ledger_cap')
    block = next(b for b in xmlpatch.parse(xmlpatch.build('localhost', newline='\n'))
                 if b['name'] == xmlpatch.THREES_REWARDS_TITLE)
    assert block['enabled'] and block['lines'] == xmlpatch.FEATURES['threes_rewards'].lines
    hook_at, hook, cave_at, cave = _threes_rewards()
    assert hook_at == 0x1406fbd and _jmp_target(hook_at, hook, 0) == cave_at and hook[5:] == b'\x90' * 3
    assert cave[:2] == bytes.fromhex('740C') and cave[2:9] == bytes.fromhex('4989C8498B4008')
    assert _jmp_target(cave_at, cave, 9) == 0x1406fc5 and 2 + cave[1] == 14
    assert _jmp_target(cave_at, cave, 14) == 0x1406fd3 and len(cave) == 19
    assert cave_at >= max(a + len(v) for a, v in _bap32().items())
    assert xmlpatch.THREES_REWARDS_TITLE in xmlpatch.LOCAL_ONLY_TITLES


@pytest.mark.game
def test_threes_rewards_matches_the_stock_eboot(game_dir):
    """The hook overwrites exactly the stock cmovnz / mov; the cave is zero-filled, inside the r-x segment's last page."""
    import struct
    path = os.path.join(game_dir, 'eboot.bin-decrypted')
    if not os.path.exists(path):
        pytest.skip('no decrypted eboot')
    with open(path, 'rb') as f:
        elf = f.read()
    phoff, phnum = struct.unpack_from('<Q', elf, 0x20)[0], struct.unpack_from('<H', elf, 0x38)[0]
    text = [struct.unpack_from('<IIQQQQQQ', elf, phoff + k * 56) for k in range(phnum)]
    _t, _fl, off, va, _pa, _filesz, memsz, align = next(h for h in text if h[0] == 1 and h[1] & 1)
    hook_at, hook, cave_at, cave = _threes_rewards()
    assert elf[off + hook_at - va:off + hook_at - va + len(hook)] == bytes.fromhex('4C0F45C1498B4008')
    page_end = (va + memsz + align - 1) // align * align
    assert va + memsz <= cave_at and cave_at + len(cave) <= page_end


def _bap32():
    return {int(a, 16) - 0x400000: bytes.fromhex(v) for a, v in xmlpatch.FEATURES['bap32'].lines}


def _rel(addr, code, end):
    """Target of the rel32 that ends at byte `end` of `code` placed at vaddr `addr` (end = the instruction's end)."""
    import struct
    return addr + end + struct.unpack_from('<i', code, end - 4)[0]


def test_bap32_is_default_and_wired():
    """Run c2 (2026-10-28, Be a Pro career on Seattle): b8's Choose Team / builder lines and the init32 cave that also
    builds the AHL with 32 (docs/notes/nhl19-32teams-re.md). Hooks jump into caves past the ledger caps' ones."""
    assert xmlpatch.DEFAULT[-2:] == ('bap32', 'expansion32')
    block = xmlpatch.parse(xmlpatch.build('localhost', newline='\n'))[-2]
    assert block['enabled'] and block['name'] == xmlpatch.BAP32_TITLE and xmlpatch.bap32(xmlpatch.build('localhost'))
    p = _bap32()
    # builder 0x1008640: the Be a Pro test (je 0x100ab4f) and loop A's two exits go to caves A / B / C
    assert p[0x100a920][0] == 0xE9 and _rel(0x100a920, p[0x100a920], 5) == 0x56eb100 and p[0x100a920][5:] == b'\x90'
    assert _rel(0x100ab78, p[0x100ab78], 5) == 0x56eb160 and _rel(0x100ac27, p[0x100ac27], 5) == 0x56eb180
    a, b, c = p[0x56eb100], p[0x56eb160], p[0x56eb180]
    assert a[:2] == b'\x0f\x84' and _rel(0x56eb100, a, 6) == 0x100ab4f  # not Be a Pro: the stock target
    assert a[0x16:0x1c] == bytes.fromhex('483D00030000')  # a 32-entry list (0x18 bytes each) ...
    assert _rel(0x56eb100, a, 0x22) == 0x100a926 and _rel(0x56eb100, a, 0x27) == 0x100ab60  # ... takes loop A first
    assert _rel(0x56eb160, b, 6) == 0x100ab7e and _rel(0x56eb160, b, 0x13) == 0x100a926 and _rel(0x56eb160, b, 0x18) == 0x100b48d
    assert _rel(0x56eb180, c, 0xd) == 0x100a926 and _rel(0x56eb180, c, 0x12) == 0x100b494
    # init32: call over xor esi,esi / xor edx,edx / mov rdi,r12; Be a Pro + E32 live -> 32 for NHL and AHL
    d = p[0x56eb1a0]
    assert p[0x1009b0d][0] == 0xE8 and _rel(0x1009b0d, p[0x1009b0d], 5) == 0x56eb1a0 and p[0x1009b0d][5:] == b'\x90\x90'
    assert d[:2] == b'\x31\xf6' and d[2:9] == bytes.fromhex('80BD00F8FFFF00') and _rel(0x56eb1a0, d, 0x12) == 0x5f4a790
    assert d[0x17:0x1b] == bytes.fromhex('80782900')
    assert bytes.fromhex('41C784249402000020000000') in d and bytes.fromhex('41C78424EC03000020000000') in d
    assert d[-6:] == bytes.fromhex('31D24C89E7C3')
    # Choose Team: the marker string and the 399 kept by the Exhibition limit block
    assert _rel(0x1482899, p[0x1482899], 7) == 0x4d39bfa and len(p[0x13c4e13]) == 96 and len(p[0x13c53af]) == 61
    assert bytes.fromhex('81FE8F010000') in p[0x13c53af]  # cmp esi, 399
    caves = sorted((at, at + len(v)) for at, v in p.items() if at >= 0x56eb000)
    assert caves[0][0] >= 0x56eb100 and caves[-1][1] <= 0x56ec000
    assert all(end <= nxt for (_s, end), (nxt, _e) in zip(caves, caves[1:]))


# sha256[:16] of the stock bytes each in-place bap32 line overwrites (no game bytes in the repo)
BAP32_STOCK = {0x1482899: '93f0501495858516', 0x13c4e13: 'aead0cf3f59e367a', 0x13c53af: 'd051f1e1c23696d5',
               0x100a920: 'b39457a8c5472e31', 0x100ab78: 'faf132a247fefa6e', 0x100ac27: '4047a382115d101a',
               0x1009b0d: '24a9f4ad0e8eaeb9'}


@pytest.mark.game
def test_bap32_matches_the_stock_eboot(game_dir):
    import hashlib
    import struct
    path = os.path.join(game_dir, 'eboot.bin-decrypted')
    if not os.path.exists(path):
        pytest.skip('no decrypted eboot')
    with open(path, 'rb') as f:
        elf = f.read()
    phoff, phnum = struct.unpack_from('<Q', elf, 0x20)[0], struct.unpack_from('<H', elf, 0x38)[0]
    text = [struct.unpack_from('<IIQQQQQQ', elf, phoff + k * 56) for k in range(phnum)]
    text = [h for h in text if h[0] == 1 and h[1] & 1]
    _t, _fl, off, va, _pa, _filesz, memsz, align = text[0]
    page_end = (va + memsz + align - 1) // align * align
    p = _bap32()
    assert set(BAP32_STOCK) == {at for at in p if at < va + memsz}
    for at, sha in BAP32_STOCK.items():
        assert hashlib.sha256(elf[off + at - va:off + at - va + len(p[at])]).hexdigest()[:16] == sha, hex(at)
    assert all(va + memsz <= at and at + len(v) <= page_end for at, v in p.items() if at not in BAP32_STOCK)


def test_chel_max_is_default_wired_and_counts_in_netplay():
    """owner 2026-11-21 (docs/notes/chel-max-stats.md): both store loops of the class kernel 0x43597f0 start with
    mov esi, 99 / cmp ebx, 1 / jnz store / xor esi, esi / jmp store, so mode 1 (the height/weight delta) gives 0 and
    modes 0 / 2 (the base, the total) give 99; both jumps land on the loop's own store at +0x22. It changes the ratings
    played, so it counts in the netplay fingerprint (not local only) and sits before the 32-team pair."""
    assert xmlpatch.DEFAULT.index('woc_unlock') < xmlpatch.DEFAULT.index('chel_max') < xmlpatch.DEFAULT.index('ledger_cap')
    assert 'chel_max' in xmlpatch.NO_CROSSVENDOR and xmlpatch.CHEL_MAX_TITLE not in xmlpatch.LOCAL_ONLY_TITLES
    lines = xmlpatch.FEATURES['chel_max'].lines
    assert [a for a, _v in lines] == list(xmlpatch.CHEL_MAX_LOOPS) == ['0x475A400', '0x475A7C0']
    for addr, value in lines:
        at, code = int(addr, 16) - 0x400000, bytes.fromhex(value)
        assert at in (0x435a400, 0x435a7c0) and len(code) == 14
        assert code[:5] == bytes.fromhex('BE63000000') and code[5:8] == bytes.fromhex('83FB01')    # mov esi, 99; cmp ebx, 1
        assert code[8] == 0x75 and at + 10 + code[9] == at + 0x22                                   # jnz store
        assert code[10:12] == bytes.fromhex('31F6')                                                 # xor esi, esi
        assert code[12] == 0xEB and at + 14 + code[13] == at + 0x22                                 # jmp store
    block = next(b for b in xmlpatch.parse(xmlpatch.build('localhost', newline='\n')) if b['name'] == xmlpatch.CHEL_MAX_TITLE)
    assert block['enabled'] and block['lines'] == lines
    base = xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/')
    without = xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/',
                             tuple(f for f in xmlpatch.DEFAULT if f != 'chel_max'))
    assert xmlpatch.netplay_fingerprint(base) != xmlpatch.netplay_fingerprint(without)


# sha256[:16] of the stock 0x26 bytes from each chel_max loop start through its store (mov [r12], esi at +0x22)
CHEL_MAX_STOCK = {0x435a400: '4211970f86744e27', 0x435a7c0: 'ade53e80b6b6146d'}


@pytest.mark.game
def test_chel_max_matches_the_stock_eboot(game_dir):
    import hashlib
    import struct
    path = os.path.join(game_dir, 'eboot.bin-decrypted')
    if not os.path.exists(path):
        pytest.skip('no decrypted eboot')
    with open(path, 'rb') as f:
        elf = f.read()
    phoff, phnum = struct.unpack_from('<Q', elf, 0x20)[0], struct.unpack_from('<H', elf, 0x38)[0]
    text = [struct.unpack_from('<IIQQQQQQ', elf, phoff + k * 56) for k in range(phnum)]
    _t, _fl, off, va, _pa, _filesz, memsz, _align = next(h for h in text if h[0] == 1 and h[1] & 1)
    for at, sha in CHEL_MAX_STOCK.items():
        window = elf[off + at - va:off + at - va + 0x26]
        assert hashlib.sha256(window).hexdigest()[:16] == sha and window[0x22:] == bytes.fromhex('41893424'), hex(at)


def test_repoint_keeps_every_switch_and_the_line_ends():
    nucleus = 'https://91.98.195.150/'
    for newline in ('\r\n', '\n'):
        full = xmlpatch.build('ot.puckpeak.com', nucleus, newline=newline)
        for make in (lambda t: t, xmlpatch.bap32_off, xmlpatch.expansion32_off):
            text = make(full)
            moved = xmlpatch.repoint(text, '192.168.1.15')
            assert moved == make(xmlpatch.build('192.168.1.15', newline=newline))
            assert xmlpatch.targets(moved)['redirector'] == '192.168.1.15'
            assert (xmlpatch.expansion32(moved), xmlpatch.bap32(moved)) == (xmlpatch.expansion32(text),
                                                                           xmlpatch.bap32(text))
            assert xmlpatch.repoint(moved, 'ot.puckpeak.com', nucleus) == text      # and back, byte for byte


def test_repoint_refuses_a_file_this_version_did_not_write():
    text = xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/')
    edited = text.replace('82104380', '82104381')               # a hand edit of one line
    for bad in (edited, text.replace('isEnabled="true"', 'isEnabled="false"', 1),
                xmlpatch.build('ot.puckpeak.com', features=xmlpatch.DEFAULT[:3])):
        with pytest.raises(xmlpatch.PatchError):
            xmlpatch.repoint(bad, '192.168.1.15')
    with pytest.raises(xmlpatch.PatchError):
        xmlpatch.repoint(xmlpatch.build('a', features=('eagain',)), 'b')    # names no server


# sha256[:16] of the stock bytes the replays60 lines overwrite (flat address = patch address - 0x400000)
REPLAYS60_STOCK = {0x28ec8df: 'f0488a92c0aef001', 0x28ec8ef: '89a1ed29b83479f4'}
# res1440's in-place lines; its cave 0x4a35077 must be zero (text padding)
RES1440_STOCK = {0x293bd70: 'd86c53287702c1c8', 0x293bd75: '81dcac42b93e253a', 0x293bd7a: '399d8cd08536b989',
                 0x293bd7f: '97223e3ccb756b2d', 0x293bdaa: 'b46c03f95fc84025', 0x1736ea: '9fe9e18db3722a8d'}


@pytest.mark.game
def test_replays60_matches_the_stock_eboot(game_dir):
    import hashlib
    import struct
    path = os.path.join(game_dir, 'eboot.bin-decrypted')
    if not os.path.exists(path):
        pytest.skip('no decrypted eboot')
    with open(path, 'rb') as f:
        elf = f.read()
    phoff, phnum = struct.unpack_from('<Q', elf, 0x20)[0], struct.unpack_from('<H', elf, 0x38)[0]
    text = [h for h in (struct.unpack_from('<IIQQQQQQ', elf, phoff + k * 56) for k in range(phnum))
            if h[0] == 1 and h[1] & 1][0]
    _t, _fl, off, va, *_ = text
    res720 = {at: sha for at, sha in RES1440_STOCK.items() if at != 0x1736ea}   # res1440's in-place lines only
    for name, stock in (('replays60', REPLAYS60_STOCK), ('res1440', RES1440_STOCK), ('res720', res720)):
        lines = {int(a, 16) - 0x400000: bytes.fromhex(v) for a, v in xmlpatch.FEATURES[name].lines}
        assert set(stock) <= set(lines)
        caves = set(lines) - set(stock)
        assert caves == ({0x4a35077} if name == 'res1440' else set())
        for at, sha in stock.items():
            assert hashlib.sha256(elf[off + at - va:off + at - va + len(lines[at])]).hexdigest()[:16] == sha, hex(at)
        for at in caves:
            assert elf[off + at - va:off + at - va + len(lines[at])] == bytes(len(lines[at])), hex(at)


def test_replays60_is_on_by_default():
    block = next(b for b in xmlpatch.parse(xmlpatch.build('localhost')) if b['name'].startswith('60 FPS replays'))
    assert block['enabled'] and block['lines'] == [('0x2CEC8DF', 'BB01000000'), ('0x2CEC8EF', '909090')]


def test_repoint_brings_an_earlier_versions_file_up_to_date():
    nucleus = 'https://91.98.195.150/'
    for newline in ('\r\n', '\n'):
        for make in (lambda t: t, xmlpatch.bap32_off, xmlpatch.expansion32_off):
            old = make(xmlpatch.build('ot.puckpeak.com', nucleus, xmlpatch.EARLIER[0], newline))
            assert 'replays' not in old
            new = xmlpatch.repoint(old, 'ot.puckpeak.com', nucleus)        # same server: Play upgrades the file
            assert new == make(xmlpatch.build('ot.puckpeak.com', nucleus, newline=newline))
            assert (xmlpatch.expansion32(new), xmlpatch.bap32(new)) == (xmlpatch.expansion32(old), xmlpatch.bap32(old))


def test_the_resolution_blocks_are_written_off_and_switch_one_at_a_time():
    text = xmlpatch.build('localhost')
    assert xmlpatch.resolution(text) == 1080 and not xmlpatch.res1440(text)
    hi, lo = xmlpatch.with_resolution(text, 1440), xmlpatch.with_resolution(text, 720)
    assert xmlpatch.resolution(hi) == 1440 and xmlpatch.res1440(hi) and xmlpatch.with_resolution(hi, 1080) == text
    assert xmlpatch.resolution(lo) == 720 and not xmlpatch.res1440(lo) and xmlpatch.with_resolution(lo, 1080) == text
    assert xmlpatch.with_resolution(hi, 720) == lo and xmlpatch.with_resolution(lo, 1440) == hi   # never both on
    block = next(b for b in xmlpatch.parse(hi) if b['name'] == xmlpatch.RES1440_TITLE)
    assert block['lines'][0] == ('0x2D3BD70', 'B8000A0000') and len(block['lines']) == 7
    block = next(b for b in xmlpatch.parse(lo) if b['name'] == xmlpatch.RES720_TITLE)
    assert block['lines'] == [('0x2D3BD70', 'B800050000'), ('0x2D3BD75', 'BA00050000'), ('0x2D3BD7A', 'B9D0020000'),
                              ('0x2D3BD7F', 'BED0020000'), ('0x2D3BDAA', '41C7455800050000')]
    both = hi.replace(f'Name="{xmlpatch.RES720_TITLE}" AppVer="01.60" AppElf="eboot.bin" isEnabled="false"',
                      f'Name="{xmlpatch.RES720_TITLE}" AppVer="01.60" AppElf="eboot.bin" isEnabled="true"')
    with pytest.raises(xmlpatch.PatchError):
        xmlpatch.resolution(both)
    with pytest.raises(xmlpatch.PatchError):
        xmlpatch.with_resolution(text, 900)
    for old in (xmlpatch.build('localhost', features=f) for f in xmlpatch.EARLIER[:4]):   # the fifth on have res720
        assert xmlpatch.with_resolution(old, 1080) == old
        with pytest.raises(xmlpatch.PatchError):
            xmlpatch.with_resolution(old, 720)                    # no 720p block before 0.80.1


def test_the_720p_block_is_kravickas_lines_on_res1440s_addresses():
    """1280 = 0x500, 720 = 0x2d0 in the same instructions res1440 writes 2560 / 1440 into; no memory line."""
    hi, lo = (dict(xmlpatch.FEATURES[n].lines) for n in ('res1440', 'res720'))
    assert set(lo) < set(hi) and set(hi) - set(lo) == {'0x5736EA', '0x4E35077'}
    for addr, value in lo.items():
        assert value == hi[addr].replace('000A0000', '00050000').replace('A0050000', 'D0020000'), addr


def test_repoint_keeps_the_resolution():
    base = xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/')
    for value in xmlpatch.RESOLUTIONS:
        on = xmlpatch.with_resolution(base, value)
        moved = xmlpatch.repoint(on, '192.168.1.15')
        assert xmlpatch.resolution(moved) == value and xmlpatch.targets(moved)['redirector'] == '192.168.1.15'
        assert xmlpatch.repoint(moved, 'ot.puckpeak.com', 'https://91.98.195.150/') == on


def test_apply_everywhere_switches_the_60_fps_replays_block():
    """owner 2026-11-13 (0.91.1): Apply everywhere off disables the 60 FPS replays block, on puts it back; on is the file
    0.91.0 wrote, byte for byte; a file without the block stays as it is for off and refuses on."""
    base = xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/')
    assert xmlpatch.replays60(base) and xmlpatch.with_replays60(base, True) == base
    off = xmlpatch.with_replays60(base, False)
    assert not xmlpatch.replays60(off) and xmlpatch.REPLAYS60_TITLE in off and xmlpatch.with_replays60(off, True) == base
    assert [b['name'] for b in xmlpatch.parse(off)] == [b['name'] for b in xmlpatch.parse(base)]
    assert xmlpatch.resolution(xmlpatch.with_replays60(xmlpatch.with_resolution(base, 1440), False)) == 1440
    plain = xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/', xmlpatch.EARLIER[0])     # no block
    assert xmlpatch.with_replays60(plain, False) == plain
    with pytest.raises(xmlpatch.PatchError):
        xmlpatch.with_replays60(plain, True)


def test_repoint_keeps_apply_everywhere():
    nucleus = 'https://91.98.195.150/'
    base = xmlpatch.build('ot.puckpeak.com', nucleus)
    for value, on, e32 in ((v, o, e) for v in xmlpatch.RESOLUTIONS for o in (True, False) for e in (True, False)):
        text = xmlpatch.with_replays60(xmlpatch.with_resolution(base, value), on)
        text = text if e32 else xmlpatch.expansion32_off(text)
        moved = xmlpatch.repoint(text, '192.168.1.15')
        assert xmlpatch.replays60(moved) == on and xmlpatch.resolution(moved) == value
        assert xmlpatch.expansion32(moved) == e32 and xmlpatch.targets(moved)['redirector'] == '192.168.1.15'
        assert xmlpatch.repoint(moved, 'ot.puckpeak.com', nucleus) == text
        gated = xmlpatch.repoint(text, 'ot.puckpeak.com', nucleus, features=xmlpatch.NO_CROSSVENDOR)
        assert xmlpatch.replays60(gated) == on and xmlpatch.repoint(gated, 'ot.puckpeak.com', nucleus) == text
    # every earlier version's file had the block on (or none at all): it comes up on, today's file
    for features in xmlpatch.EARLIER:
        new = xmlpatch.repoint(xmlpatch.build('ot.puckpeak.com', nucleus, features), 'ot.puckpeak.com', nucleus)
        assert new == base


def test_repoint_brings_a_0_70_7_or_0_80_0_file_up_with_its_resolution():
    nucleus = 'https://91.98.195.150/'
    for features, value in ((f, v) for f in xmlpatch.EARLIER[1:4] for v in (1080, 1440)):
        old = xmlpatch.with_resolution(xmlpatch.build('ot.puckpeak.com', nucleus, features), value)
        assert xmlpatch.RES720_TITLE not in old
        new = xmlpatch.repoint(old, 'ot.puckpeak.com', nucleus)
        assert new == xmlpatch.with_resolution(xmlpatch.build('ot.puckpeak.com', nucleus), value)
    # 0.90.0's file (no WoC item unlock) gets the block on the next Play, its resolution kept
    for value in (720, 1080, 1440):
        old = xmlpatch.with_resolution(xmlpatch.build('ot.puckpeak.com', nucleus, xmlpatch.EARLIER[4]), value)
        assert xmlpatch.WOC_UNLOCK_TITLE not in old
        new = xmlpatch.repoint(old, 'ot.puckpeak.com', nucleus)
        assert new == xmlpatch.with_resolution(xmlpatch.build('ot.puckpeak.com', nucleus), value)


def test_repoint_brings_a_0_98_file_up_with_chel_max():
    """0.98.0's files (DEFAULT and NO_CROSSVENDOR, no CHEL max block) get the block on the next Play (Ready and Play
    repoint with for_eboot's features), every switch kept."""
    nucleus = 'https://91.98.195.150/'
    new = ('res2160', 'res2880', 'res4320', 'compute_off', 'ones_two', 'classic32', 'daily_count', 'trade_state', 'draft_team')  # 0.99.2 to 1.02.0
    assert xmlpatch.EARLIER[5] == tuple(f for f in xmlpatch.DEFAULT if f not in ('chel_max',) + new)
    assert xmlpatch.EARLIER[6] == tuple(f for f in xmlpatch.NO_CROSSVENDOR if f not in ('chel_max',) + new)
    for newline, value, e32 in ((n, v, e) for n in ('\r\n', '\n') for v in (720, 1080, 1440) for e in (True, False)):
        def make(features):
            text = xmlpatch.with_resolution(xmlpatch.build('ot.puckpeak.com', nucleus, features, newline), value)
            return text if e32 else xmlpatch.expansion32_off(text)
        for old, features in ((make(xmlpatch.EARLIER[5]), xmlpatch.DEFAULT),
                              (make(xmlpatch.EARLIER[6]), xmlpatch.NO_CROSSVENDOR)):
            assert xmlpatch.CHEL_MAX_TITLE not in old
            new = xmlpatch.repoint(old, 'ot.puckpeak.com', nucleus, features=features)
            assert new == make(features) and xmlpatch.CHEL_MAX_TITLE in new


def test_repoint_brings_a_0_99_1_file_up_with_the_new_resolutions_and_compute_off():
    """0.99.1's files (DEFAULT and NO_CROSSVENDOR without res2160 / res2880 / res4320 / compute_off) get the blocks on
    the next Play, off, every switch kept; after that the 4K / 5K / 8K choice and Compute off can be set."""
    nucleus = 'https://91.98.195.150/'
    new = ('res2160', 'res2880', 'res4320', 'compute_off', 'ones_two', 'classic32', 'daily_count', 'trade_state', 'draft_team')
    assert xmlpatch.EARLIER[7] == tuple(f for f in xmlpatch.DEFAULT if f not in new)
    assert xmlpatch.EARLIER[8] == tuple(f for f in xmlpatch.NO_CROSSVENDOR if f not in new)
    for newline, value, e32 in ((n, v, e) for n in ('\r\n', '\n') for v in (720, 1080, 1440) for e in (True, False)):
        def make(features):
            text = xmlpatch.with_resolution(xmlpatch.build('ot.puckpeak.com', nucleus, features, newline), value)
            return text if e32 else xmlpatch.expansion32_off(text)
        for old, features in ((make(xmlpatch.EARLIER[7]), xmlpatch.DEFAULT),
                              (make(xmlpatch.EARLIER[8]), xmlpatch.NO_CROSSVENDOR)):
            assert xmlpatch.COMPUTE_OFF_TITLE not in old and xmlpatch.RES2160_TITLE not in old
            with pytest.raises(xmlpatch.PatchError):
                xmlpatch.with_compute_off(old, True)
            new_text = xmlpatch.repoint(old, 'ot.puckpeak.com', nucleus, features=features)
            assert new_text == make(features) and not xmlpatch.compute_off(new_text)
            assert xmlpatch.resolution(xmlpatch.with_resolution(new_text, 4320)) == 4320
            assert xmlpatch.compute_off(xmlpatch.with_compute_off(new_text, True))


def test_repoint_keeps_the_new_resolutions_and_compute_off():
    nucleus = 'https://91.98.195.150/'
    for value in (2160, 2880, 4320):
        for comp in (True, False):
            mine = xmlpatch.with_compute_off(xmlpatch.with_resolution(xmlpatch.build('ot.puckpeak.com', nucleus), value),
                                             comp)
            assert xmlpatch.repoint(mine, 'ot.puckpeak.com', nucleus) == mine
            assert xmlpatch.resolution(mine) == value and xmlpatch.compute_off(mine) is comp


def test_compute_off_and_the_new_resolutions_are_local():
    base = xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/')
    fp = xmlpatch.netplay_fingerprint(base)
    assert xmlpatch.netplay_fingerprint(xmlpatch.with_compute_off(base, True)) == fp
    for value in (2160, 2880, 4320):
        assert xmlpatch.netplay_fingerprint(xmlpatch.with_compute_off(xmlpatch.with_resolution(base, value), True)) == fp
    assert xmlpatch.OFFLINE_ONLY_TITLES == (xmlpatch.COMPUTE_OFF_TITLE,)
    assert set(xmlpatch.OFFLINE_ONLY_TITLES) <= set(xmlpatch.LOCAL_ONLY_TITLES)

def test_netplay_fingerprint_counts_only_what_reaches_the_other_game():
    # live 2026-11-08: a 1440p game and a 1080p game were told their patches differ (0.70.7 hashed the whole file)
    base = xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/')
    fp = xmlpatch.netplay_fingerprint(base)
    assert len(fp) == 20
    for value in xmlpatch.RESOLUTIONS:                                              # the picture size: local
        assert xmlpatch.netplay_fingerprint(xmlpatch.with_resolution(base, value)) == fp
    assert xmlpatch.netplay_fingerprint(xmlpatch.with_replays60(base, False)) == fp    # Apply everywhere (0.91.1): local
    assert xmlpatch.netplay_fingerprint(xmlpatch.bap32_off(base)) == fp               # league switch off: Be a Pro only
    assert xmlpatch.netplay_fingerprint(xmlpatch.build('91.98.195.150')) == fp         # the same server by its address
    assert xmlpatch.netplay_fingerprint(base.replace('\r\n', '\n')) == fp
    # the CHEL max block changes the ratings played: it counts, so the files before it compare with today's without it
    no_max = xmlpatch.netplay_fingerprint(xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/',
                                                         features=tuple(f for f in xmlpatch.DEFAULT if f != 'chel_max')))
    assert no_max != fp and xmlpatch.netplay_fingerprint(xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/',
                                                                        features=xmlpatch.EARLIER[5])) == no_max
    # the Threes unlock guard only changes a lookup that would crash: a game without it still plays one with it
    no_xv = xmlpatch.netplay_fingerprint(xmlpatch.build('91.98.195.150', features=xmlpatch.EARLIER[6]))
    assert xmlpatch.netplay_fingerprint(xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/',
                                                       features=xmlpatch.EARLIER[1])) == no_xv
    assert xmlpatch.netplay_fingerprint(xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/',
                                                       features=xmlpatch.EARLIER[2])) == no_xv   # 0.80.0: no 720p block
    # the 720p block is local (Setup's Resolution): the 0.81.0 candidate's file, without it, plays 0.98.0's
    assert xmlpatch.netplay_fingerprint(xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/',
                                                       features=xmlpatch.EARLIER[3])) == no_max
    # the WoC item unlock only changes menus: 0.90.0's file, without it, plays 0.98.0's
    assert xmlpatch.netplay_fingerprint(xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/',
                                                       features=xmlpatch.EARLIER[4])) == no_max
    # the cross-vendor block counts: a game without it (0.80, another eboot) never plays one with it
    assert no_xv != no_max
    assert xmlpatch.netplay_fingerprint(xmlpatch.build('91.98.195.150', features=xmlpatch.NO_CROSSVENDOR)) not in (
        no_xv, fp)
    # the 32-team switch changes the online team list: that one counts, and so does any other game byte
    assert xmlpatch.netplay_fingerprint(xmlpatch.expansion32_off(base)) != fp
    assert xmlpatch.netplay_fingerprint(xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/', features=xmlpatch.EARLIER[0])) != fp


# Kravickas's NHL19.xml (2026-11-22), the blocks this app writes from it: address and bytes as the file has them
KRAVICKAS_RES = {
    2160: [('0x02d3bd70', 'b8000f0000'), ('0x02d3bd75', 'ba000f0000'), ('0x02d3bd7a', 'b970080000'),
           ('0x02d3bd7f', 'be70080000'), ('0x02d3bdaa', '41c74558000f0000'), ('0x005736ea', 'e988198c049090'),
           ('0x04e35077', '483d00000040721348b90000c090000000004839c8740448c1e001498b0e483b4de8e953e673fb')],
    2880: [('0x02d3bd70', 'b800140000'), ('0x02d3bd75', 'ba00140000'), ('0x02d3bd7a', 'b9400b0000'),
           ('0x02d3bd7f', 'be400b0000'), ('0x02d3bdaa', '41c7455800140000'), ('0x005736ea', 'e988198c049090'),
           ('0x04e35077', '483d00000040721348b90000c090000000004839c87404486bc003498b0e483b4de8e953e673fb')],
    4320: [('0x02d3bd70', 'b8001e0000'), ('0x02d3bd75', 'ba001e0000'), ('0x02d3bd7a', 'b9e0100000'),
           ('0x02d3bd7f', 'bee0100000'), ('0x02d3bdaa', '41c74558001e0000'), ('0x005736ea', 'e988198c049090'),
           ('0x04e35077', '483d00000040721348b90000c090000000004839c87404486bc005498b0e483b4de8e953e673fb')],
}
KRAVICKAS_COMPUTE = [('0x02d37dc0', 'c605815e880300')]


def _same(lines, want):
    return [(int(a, 16), v.upper()) for a, v in lines] == [(int(a, 16), v.upper()) for a, v in want]


def test_the_4k_5k_and_8k_blocks_are_kravickas_lines_and_switch_one_at_a_time():
    text = xmlpatch.build('localhost')
    assert xmlpatch.resolution(text) == 1080
    for value, want in KRAVICKAS_RES.items():
        on = xmlpatch.with_resolution(text, value)
        assert xmlpatch.resolution(on) == value and xmlpatch.with_resolution(on, 1080) == text
        enabled = [b for b in xmlpatch.parse(on) if b['enabled'] and b['name'].startswith('Resolution ')]
        assert [b['name'] for b in enabled] == [xmlpatch.RESOLUTION_BLOCKS[value]] and _same(enabled[0]['lines'], want)
        for other in xmlpatch.RESOLUTIONS:      # never two on
            assert xmlpatch.resolution(xmlpatch.with_resolution(on, other)) == other


def test_compute_off_is_kravickas_line_written_off_switched_and_local():
    base = xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/')
    assert not xmlpatch.compute_off(base)
    on = xmlpatch.with_compute_off(base, True)
    block = next(b for b in xmlpatch.parse(on) if b['name'] == xmlpatch.COMPUTE_OFF_TITLE)
    assert xmlpatch.compute_off(on) and block['enabled'] and _same(block['lines'], KRAVICKAS_COMPUTE)
    assert xmlpatch.with_compute_off(on, False) == base
    assert xmlpatch.netplay_fingerprint(on) == xmlpatch.netplay_fingerprint(base)   # each player's own
    assert xmlpatch.netplay_fingerprint(xmlpatch.with_resolution(base, 4320)) == xmlpatch.netplay_fingerprint(base)
    old = xmlpatch.build('localhost', features=xmlpatch.EARLIER[7])              # 0.99.1's file: no block
    assert xmlpatch.with_compute_off(old, False) == old
    with pytest.raises(xmlpatch.PatchError):
        xmlpatch.with_compute_off(old, True)


def test_repoint_brings_a_0_98_0_file_up_keeping_its_resolution_and_replays():
    """0.98.0's files (with and without the cross-vendor block) are taken as this app's own: the next Play writes
    today's file with the new blocks, the player's resolution and Apply everywhere kept, Compute off off."""
    nucleus = 'https://91.98.195.150/'
    for features, now in ((xmlpatch.EARLIER[7], xmlpatch.DEFAULT), (xmlpatch.EARLIER[8], xmlpatch.NO_CROSSVENDOR)):
        for value in (720, 1080, 1440):
            for r60 in (True, False):
                old = xmlpatch.with_replays60(xmlpatch.with_resolution(
                    xmlpatch.build('ot.puckpeak.com', nucleus, features), value), r60)
                assert xmlpatch.RES2160_TITLE not in old and xmlpatch.COMPUTE_OFF_TITLE not in old
                new = xmlpatch.repoint(old, 'ot.puckpeak.com', nucleus, now)
                assert new == xmlpatch.with_replays60(xmlpatch.with_resolution(
                    xmlpatch.build('ot.puckpeak.com', nucleus, now), value), r60)
    today = xmlpatch.with_compute_off(xmlpatch.with_resolution(xmlpatch.build('ot.puckpeak.com', nucleus), 2880), True)
    assert xmlpatch.repoint(today, 'localhost', 'https://localhost/') == xmlpatch.with_compute_off(
        xmlpatch.with_resolution(xmlpatch.build('localhost', 'https://localhost/'), 2880), True)


def test_repoint_brings_a_0_99_2_file_up_with_ones_two_and_it_is_local():
    """0.99.2's files (DEFAULT and NO_CROSSVENDOR without the Ones block) get it on the next Play, every switch kept;
    the block is each player's own, so a 0.99.2 game and a newer one still share the netplay fingerprint."""
    nucleus = 'https://91.98.195.150/'
    assert xmlpatch.EARLIER[9] == tuple(f for f in xmlpatch.DEFAULT if f not in ('ones_two', 'classic32', 'daily_count', 'trade_state', 'draft_team'))
    assert xmlpatch.EARLIER[10] == tuple(f for f in xmlpatch.NO_CROSSVENDOR if f not in ('ones_two', 'classic32', 'daily_count', 'trade_state', 'draft_team'))
    for newline, value, e32 in ((n, v, e) for n in ('\r\n', '\n') for v in (720, 1080, 2160) for e in (True, False)):
        def make(features):
            text = xmlpatch.with_resolution(xmlpatch.build('ot.puckpeak.com', nucleus, features, newline), value)
            return text if e32 else xmlpatch.expansion32_off(text)
        for old, features in ((make(xmlpatch.EARLIER[9]), xmlpatch.DEFAULT),
                              (make(xmlpatch.EARLIER[10]), xmlpatch.NO_CROSSVENDOR)):
            assert xmlpatch.ONES_TWO_TITLE not in old
            new = xmlpatch.repoint(old, 'ot.puckpeak.com', nucleus, features=features)
            assert new == make(features) and xmlpatch.ONES_TWO_TITLE in new
            assert xmlpatch.netplay_fingerprint(new) == xmlpatch.netplay_fingerprint(old)
    block = next(b for b in xmlpatch.parse(xmlpatch.build('localhost')) if b['name'] == xmlpatch.ONES_TWO_TITLE)
    assert block['enabled'] and block['lines'] == [('0x23EDC6E', 'C6050B411A0400')]
    assert xmlpatch.ONES_TWO_TITLE in xmlpatch.LOCAL_ONLY_TITLES


def test_repoint_brings_a_1_00_0_candidate_file_up_with_classic32_and_it_is_local():
    """The first 1.00.0 candidates' files (DEFAULT and NO_CROSSVENDOR without the C32 block) get it on the next Play,
    every switch kept; the block only changes offline mode creation, so the netplay fingerprint stays."""
    nucleus = 'https://91.98.195.150/'
    assert xmlpatch.EARLIER[11] == tuple(f for f in xmlpatch.DEFAULT if f not in ('classic32', 'daily_count', 'trade_state', 'draft_team'))
    assert xmlpatch.EARLIER[12] == tuple(f for f in xmlpatch.NO_CROSSVENDOR if f not in ('classic32', 'daily_count', 'trade_state', 'draft_team'))
    for newline, value, e32 in ((n, v, e) for n in ('\r\n', '\n') for v in (720, 1080, 2160) for e in (True, False)):
        def make(features):
            text = xmlpatch.with_resolution(xmlpatch.build('ot.puckpeak.com', nucleus, features, newline), value)
            return text if e32 else xmlpatch.expansion32_off(text)
        for old, features in ((make(xmlpatch.EARLIER[11]), xmlpatch.DEFAULT),
                              (make(xmlpatch.EARLIER[12]), xmlpatch.NO_CROSSVENDOR)):
            assert xmlpatch.CLASSIC32_TITLE not in old
            new = xmlpatch.repoint(old, 'ot.puckpeak.com', nucleus, features=features)
            assert new == make(features) and xmlpatch.CLASSIC32_TITLE in new and xmlpatch.DAILY_COUNT_TITLE in new
            assert xmlpatch.netplay_fingerprint(new) == xmlpatch.netplay_fingerprint(old)
    assert xmlpatch.CLASSIC32_TITLE in xmlpatch.LOCAL_ONLY_TITLES


def test_classic32_is_the_c32b_hook_and_its_three_caves():
    """The comp builder's count site 0x40474bb (19 bytes: test eax,eax / jne / imul rax,r15,0x158 / mov eax,
    [r14+rax+0x294]) calls cave 1, which runs those instructions, then a count of 31 goes on to cave 2 (list type
    ecx <= 1, the mode's league type [r14+0xe40] NHL (0), the 32-team switch's object [0x5f4a790] set) and cave 3
    (its byte +0x29 live: al = 32, written back to [r14+r15*0x158+0x294]). A Season of League Type AHL keeps 31 (lab
    c32e-a). Lab runs c32c / c32d / c32e (docs/notes/32teams-everywhere.md)."""
    import struct
    block = next(b for b in xmlpatch.parse(xmlpatch.build('localhost')) if b['name'] == xmlpatch.CLASSIC32_TITLE)
    assert block['enabled'] and block['lines'] == xmlpatch.FEATURES['classic32'].lines
    (ha, hv), (c1a, c1v), (c2a, c2v), (c3a, c3v) = block['lines']
    at = {k: int(a, 16) - 0x400000 for k, a in (('hook', ha), ('c1', c1a), ('c2', c2a), ('c3', c3a))}
    hook, c1, c2, c3 = (bytes.fromhex(v) for v in (hv, c1v, c2v, c3v))
    assert at == {'hook': 0x40474bb, 'c1': 0x56eb1e0, 'c2': 0x56eb020, 'c3': 0x56ebfe4}
    orig = bytes.fromhex('85C0750F4969C758010000418B840694020000')
    # hook: call cave 1, nops over the rest of the 19 bytes
    assert len(hook) == len(orig) == 19 and hook[0] == 0xE8 and hook[5:] == b'\x90' * 14
    assert at['hook'] + 5 + struct.unpack_from('<i', hook, 1)[0] == at['c1']
    # cave 1: the hooked instructions, cmp eax,31 / jne ret, jmp cave 2, ret
    assert c1[:19] == orig and c1[19:24] == bytes.fromhex('83F81F7505') and c1[-1] == 0xC3
    assert _jmp_target(at['c1'], c1, 24) == at['c2']
    # cave 2: cmp ecx,1 / ja ret; cmp dword [r14+0xe40],0 / jne ret; mov rdx,[rip -> 0x5f4a790]; test / jnz cave 3;
    # ret (both short jumps land on the ret)
    assert len(c2) == 32 and c2[-1] == 0xC3
    assert c2[:4] == bytes.fromhex('83F90177') and 5 + c2[4] == 31
    assert c2[5:13] == bytes.fromhex('4183BE400E000000') and c2[13] == 0x75 and 15 + c2[14] == 31
    assert c2[15:18] == bytes.fromhex('488B15') and at['c2'] + 22 + struct.unpack_from('<i', c2, 18)[0] == 0x5f4a790
    assert c2[22:27] == bytes.fromhex('4885D20F85')
    assert at['c2'] + 31 + struct.unpack_from('<i', c2, 27)[0] == at['c3']
    # cave 3: cmp byte [rdx+0x29],0 / je ret; mov al,32; imul rdx,r15,0x158; mov [r14+rdx+0x294],eax; ret
    assert c3 == bytes.fromhex('807A29007411B0204969D7580100004189841694020000C3')
    # the caves sit in text padding no other block writes (R1 ends at 0x56eb020, BAP32 at 0x56eb1e0, T1 starts at
    # 0x56eb200; F6f's cave, in the lab desync probe's old 100 bytes, ends at 0x56ebfca), and cave 3 ends before
    # the page does
    taken = [(int(a, 16), int(a, 16) + (v if isinstance(v, int) else len(v) // 2))
             for k, f in xmlpatch.FEATURES.items() if k != 'classic32' for a, v, *_ in f.lines]
    for a, code in ((at['c1'], c1), (at['c2'], c2), (at['c3'], c3), (at['hook'], hook)):
        lo, hi = a + 0x400000, a + 0x400000 + len(code)
        assert not any(s < hi and lo < e for s, e in taken)
    assert at['c3'] + len(c3) <= 0x56ec000


def _daily_count():
    (hook_a, hook_v), (cave_a, cave_v) = xmlpatch.FEATURES['daily_count'].lines
    return int(hook_a, 16) - 0x400000, bytes.fromhex(hook_v), int(cave_a, 16) - 0x400000, bytes.fromhex(cave_v)


def test_daily_count_is_the_hook_and_its_cave():
    """F6f (docs/notes/classic32-sim-crash.md, runs r15, r16): the 7 bytes at 0x4215021 (mov eax, [rsp+0xa0]) jump to
    a cave that sums the 16 stored entries above 0 into edi (the reader's own rule), redoes the mov and jumps back to
    0x4215028. In DEFAULT, before the Be a Pro block and the 32-team switch; local only."""
    block = next(b for b in xmlpatch.parse(xmlpatch.build('localhost')) if b['name'] == xmlpatch.DAILY_COUNT_TITLE)
    assert block['enabled'] and block['lines'] == xmlpatch.FEATURES['daily_count'].lines
    assert xmlpatch.DAILY_COUNT_TITLE in xmlpatch.LOCAL_ONLY_TITLES
    hook_at, hook, cave_at, cave = _daily_count()
    assert (hook_at, cave_at) == (0x4215021, 0x56ebf80)
    assert len(hook) == 7 and hook[0] == 0xE9 and hook[5:] == b'\x90\x90' and _jmp_target(hook_at, hook, 0) == cave_at
    # mov rax, [rsp+0x6f8]; xor edi, edi; mov ecx, 4; per group: mov rdx, [rax+8]
    assert cave[:19] == bytes.fromhex('488B8424F806000031FFB904000000' '488B5008')
    k = 19
    for mov in ('8B32', '8B7204', '8B7208', '8B720C'):  # mov esi, [rdx+k]; test esi, esi; js +2; add edi, esi
        code = bytes.fromhex(mov + '85F6780201F7')
        assert cave[k:k + len(code)] == code
        k += len(code)
    # add rax, 0x48; dec ecx; jne back to the group's first mov
    assert cave[k:k + 7] == bytes.fromhex('4883C048FFC975') and k + 8 + cave[k + 7] - 256 == 15
    k += 8
    assert cave[k:k + 7] == bytes.fromhex('8B8424A0000000')  # the hooked instruction
    assert cave[k + 7] == 0xE9 and _jmp_target(cave_at, cave, k + 7) == 0x4215028 and len(cave) == k + 12
    taken = [(int(a, 16), int(a, 16) + (v if isinstance(v, int) else len(v) // 2))
             for name, f in xmlpatch.FEATURES.items() if name != 'daily_count' for a, v, *_ in f.lines]
    for a, code in ((hook_at, hook), (cave_at, cave)):
        lo, hi = a + 0x400000, a + 0x400000 + len(code)
        assert not any(s < hi and lo < e for s, e in taken)


def test_daily_count_matches_the_stock_eboot(game_dir):
    """The hook overwrites exactly one instruction; the cave is in the r-x segment's last aligned page past its end:
    no file bytes stand behind it, so the loader maps it zero-filled (as R1's and C32's caves)."""
    import struct
    path = os.path.join(game_dir, 'eboot.bin-decrypted')
    if not os.path.exists(path):
        pytest.skip('no decrypted eboot')
    with open(path, 'rb') as f:
        elf = f.read()
    phoff, phnum = struct.unpack_from('<Q', elf, 0x20)[0], struct.unpack_from('<H', elf, 0x38)[0]
    text = [struct.unpack_from('<IIQQQQQQ', elf, phoff + k * 56) for k in range(phnum)]
    text = [h for h in text if h[0] == 1 and h[1] & 1]  # PT_LOAD, PF_X
    _t, _fl, off, va, _pa, filesz, memsz, align = text[0]
    hook_at, hook, cave_at, cave = _daily_count()
    assert elf[off + hook_at - va:off + hook_at - va + 7] == bytes.fromhex('8B8424A0000000')
    assert va + filesz <= va + memsz <= cave_at and cave_at + len(cave) <= (va + memsz + align - 1) // align * align


def test_repoint_brings_a_1_01_0_file_up_with_the_daily_count_guard_and_it_is_local():
    """1.00.0's and 1.01.0's files (DEFAULT and NO_CROSSVENDOR without the F6f block) get it on the next Play, every
    switch kept; it only changes offline Franchise days, so the netplay fingerprint stays."""
    nucleus = 'https://91.98.195.150/'
    v101 = ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'res720', 'res2160', 'res2880',
            'res4320', 'compute_off', 'threes_rewards', 'crossvendor', 'woc_unlock', 'chel_max', 'ones_two',
            'ledger_cap', 'classic32', 'bap32', 'expansion32')     # 1.01.0's DEFAULT as released (f49b11b)
    assert xmlpatch.EARLIER[13] == v101 == tuple(f for f in xmlpatch.DEFAULT if f not in ('daily_count', 'trade_state', 'draft_team'))
    assert xmlpatch.EARLIER[14] == tuple(f for f in v101 if f != 'crossvendor')
    assert xmlpatch.EARLIER[14] == tuple(f for f in xmlpatch.NO_CROSSVENDOR if f not in ('daily_count', 'trade_state', 'draft_team'))
    for newline, value, e32 in ((n, v, e) for n in ('\r\n', '\n') for v in (720, 1080, 2160) for e in (True, False)):
        def make(features):
            text = xmlpatch.with_resolution(xmlpatch.build('ot.puckpeak.com', nucleus, features, newline), value)
            return text if e32 else xmlpatch.expansion32_off(text)
        for old, features in ((make(xmlpatch.EARLIER[13]), xmlpatch.DEFAULT),
                              (make(xmlpatch.EARLIER[14]), xmlpatch.NO_CROSSVENDOR)):
            assert xmlpatch.DAILY_COUNT_TITLE not in old
            new = xmlpatch.repoint(old, 'ot.puckpeak.com', nucleus, features=features)
            assert new == make(features) and xmlpatch.DAILY_COUNT_TITLE in new
            assert xmlpatch.netplay_fingerprint(new) == xmlpatch.netplay_fingerprint(old)

def test_repoint_brings_a_1_03_file_up_with_the_trade_state_guard_and_it_is_local():
    """1.02.0's to 1.03.x's files (DEFAULT and NO_CROSSVENDOR without the F7 block) get it on the next Play, every
    switch kept; it only changes offline Franchise menus, so the netplay fingerprint stays."""
    nucleus = 'https://91.98.195.150/'
    v103 = ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'res720', 'res2160', 'res2880',
            'res4320', 'compute_off', 'threes_rewards', 'crossvendor', 'woc_unlock', 'chel_max', 'ones_two',
            'ledger_cap', 'classic32', 'daily_count', 'bap32', 'expansion32')     # 1.03.4's DEFAULT as released
    assert xmlpatch.EARLIER[15] == v103 == tuple(f for f in xmlpatch.DEFAULT if f not in ('trade_state', 'draft_team'))
    assert xmlpatch.EARLIER[16] == tuple(f for f in xmlpatch.NO_CROSSVENDOR if f not in ('trade_state', 'draft_team'))
    assert len(xmlpatch.EARLIER) == 17
    for newline, value, e32 in ((n, v, e) for n in ('\r\n', '\n') for v in (720, 1080, 2160) for e in (True, False)):
        def make(features):
            text = xmlpatch.with_resolution(xmlpatch.build('ot.puckpeak.com', nucleus, features, newline), value)
            return text if e32 else xmlpatch.expansion32_off(text)
        for old, features in ((make(xmlpatch.EARLIER[15]), xmlpatch.DEFAULT),
                              (make(xmlpatch.EARLIER[16]), xmlpatch.NO_CROSSVENDOR)):
            assert xmlpatch.TRADE_STATE_TITLE not in old
            new = xmlpatch.repoint(old, 'ot.puckpeak.com', nucleus, features=features)
            assert new == make(features) and xmlpatch.TRADE_STATE_TITLE in new and xmlpatch.DRAFT_TEAM_TITLE in new
            assert xmlpatch.netplay_fingerprint(new) == xmlpatch.netplay_fingerprint(old)


def test_trade_state_guard_bytes():
    """F7's hooks replace exactly one mov rax, [rbp-0xc0] each, and its caves sit in the two "no State" branches that
    passed a null map (0x21ac802..0x21ac82e, 0x21acc90..0x21accc9; nothing jumps into their middle)."""
    lines = dict(xmlpatch.FEATURES['trade_state'].lines)
    assert lines['0x25AC791'] == 'EB749090909090' and lines['0x25ACC07'] == 'E9930000009090'   # 7 bytes each
    assert len(bytes.fromhex(lines['0x25AC802'])) <= 0x2c and len(bytes.fromhex(lines['0x25ACC90'])) <= 0x39
    block = next(b for b in xmlpatch.parse(xmlpatch.build('localhost')) if b['name'] == xmlpatch.TRADE_STATE_TITLE)
    assert block['enabled'] and xmlpatch.TRADE_STATE_TITLE in xmlpatch.LOCAL_ONLY_TITLES


def test_draft_team_guard_bytes():
    """F8's hook replaces the two reads at 0x197064c (8 bytes) with a jmp to the 26-byte text-padding gap at 0x56ebfca,
    which ends with a jmp back to 0x1970654; the gap is used by no other block."""
    import struct
    lines = dict(xmlpatch.FEATURES['draft_team'].lines)
    hook, cave = bytes.fromhex(lines['0x1D7064C']), bytes.fromhex(lines['0x5AEBFCA'])
    assert len(hook) == 8 and hook[0] == 0xE9 and 0x197064c + 5 + struct.unpack_from('<i', hook, 1)[0] == 0x56ebfca
    assert len(cave) == 26 and 0x56ebfca + 26 <= 0x56ebfe4 and cave[-5] == 0xE9
    assert 0x56ebfca + 26 + struct.unpack_from('<i', cave, 22)[0] == 0x1970654
    assert cave[13:21] == bytes.fromhex('498B72284D8B4220')    # the two moved reads
    used = [(int(ln[0], 16), int(ln[0], 16) + (ln[1] if isinstance(ln[1], int) else len(ln[1]) // 2)) for f, feat in xmlpatch.FEATURES.items()
            if f != 'draft_team' for ln in feat.lines]
    assert not any(a < 0x5AEBFCA + 26 and b > 0x5AEBFCA for a, b in used)
    block = next(b for b in xmlpatch.parse(xmlpatch.build('localhost')) if b['name'] == xmlpatch.DRAFT_TEAM_TITLE)
    assert block['enabled'] and xmlpatch.DRAFT_TEAM_TITLE in xmlpatch.LOCAL_ONLY_TITLES


def test_draft_pick_owner_guard_bytes():
    """F8's pick-table guard: the 9-byte hook at 0x4383e27 jumps through three padding caves (14, 13 and 16 bytes,
    each used by no other block) and both exits land on 0x4383e30; the hooked mov comes first in the chain."""
    import struct
    lines = dict(xmlpatch.FEATURES['draft_team'].lines)
    code = {int(a, 16) - 0x400000: bytes.fromhex(lines[a]) for a in ('0x4783E27', '0x4783ED2', '0x4784293', '0x47844C0')}
    room = {0x4383e27: 9, 0x4383ed2: 14, 0x4384293: 13, 0x43844c0: 16}
    assert all(len(code[a]) <= room[a] for a in code)

    def jmp(at, off):    # target of the rel32 jump whose opcode ends at off
        return at + off + 4 + struct.unpack_from('<i', code[at], off)[0]
    assert code[0x4383e27][0] == 0xE9 and jmp(0x4383e27, 1) == 0x4383ed2
    assert code[0x4383ed2][:6] == bytes.fromhex('41834C3108FF') and jmp(0x4383ed2, 7) == 0x4384293   # or [entry+8], -1
    assert code[0x4384293][8] == 0xE9 and jmp(0x4384293, 9) == 0x43844c0
    assert jmp(0x43844c0, 2) == 0x4383e30 and jmp(0x43844c0, 12) == 0x4383e30
    used = [(int(ln[0], 16), int(ln[0], 16) + (ln[1] if isinstance(ln[1], int) else len(ln[1]) // 2))
            for f, feat in xmlpatch.FEATURES.items() if f != 'draft_team' for ln in feat.lines]
    assert not any(a < 0x400000 + c + room[c] and b > 0x400000 + c for a, b in used for c in room)


def test_draft_team_id_guard_bytes():
    """F8's DraftTeamId guard: 0x1984a00 (xor edx, edx, 2 bytes) jumps into the 10-byte padding at 0x19849f6, whose
    bucket scan joins the found path at 0x19849e3; no other block touches either range."""
    lines = dict(xmlpatch.FEATURES['draft_team'].lines)
    hook, cave = bytes.fromhex(lines['0x1D84A00']), bytes.fromhex(lines['0x1D849F6'])
    assert hook == bytes.fromhex('EBF4') and 0x1984a02 - 0x0c == 0x19849f6
    assert len(cave) <= 10 and cave[:2] == bytes.fromhex('48AD')    # lodsq
    assert cave[7] == 0xEB and 0x19849f6 + 9 + (cave[8] - 0x100) == 0x19849e3
    used = [(int(ln[0], 16), int(ln[0], 16) + (ln[1] if isinstance(ln[1], int) else len(ln[1]) // 2))
            for f, feat in xmlpatch.FEATURES.items() if f != 'draft_team' for ln in feat.lines]
    assert not any(a < 0x1D84A02 and b > 0x1D849F6 for a, b in used)


def test_has_ones_two_wants_the_block_enabled_and_whole():
    """The app shows its 1v1v1 lobby tile only with it (multiplayer_ctl.ONES_UNPATCHED)."""
    for features in (xmlpatch.DEFAULT, xmlpatch.NO_CROSSVENDOR):
        for newline in ('\r\n', '\n'):
            text = xmlpatch.build('ot.puckpeak.com', 'https://91.98.195.150/', features, newline)
            assert xmlpatch.has_ones_two(text)
            assert not xmlpatch.has_ones_two(text.replace('C6050B411A0400', 'C6050B411A0401'))   # another value
    assert not xmlpatch.has_ones_two(xmlpatch.build('localhost', None, xmlpatch.EARLIER[9]))     # 0.99.2's file
    off = xmlpatch.build('localhost')
    i = off.index(xmlpatch.ONES_TWO_TITLE)
    j = off.rindex('<Metadata', 0, i)
    k = off.index('>', i)
    head = off[j:k]
    assert 'isEnabled="true"' in head
    assert not xmlpatch.has_ones_two(off[:j] + head.replace('isEnabled="true"', 'isEnabled="false"') + off[k:])
