"""Overtime eboot patch: the GoldHEN-style XML that shadPS4 applies in memory to NHL 19 (CUSA11126, v1.60).

Nothing is written to the game: shadPS4 reads the file at boot (`-p <file>`, or its patches folder) and changes the
loaded eboot only. `build` makes the file from the FEATURES table below; `build('localhost', newline='\\n')` is
`patches/overtime_dev.xml` and `build('192.168.1.15')` is `patches/overtime_lan.xml`, byte for byte.

  eagain      ProtoHttp accepts shadPS4's EAGAIN while a non-blocking request is in flight (else every request drops)
  redirector  the redirector host string (stock "spring18.gosredirector.ea.com", room 29 chars)
  qos_ncrt    no TLS certificate check on the QoS coordinator link only
  nucleus     the three Nucleus base URLs (stock accounts / gateway / signin, room 24 / 23 / 22 chars)
  expansion32 the 32-team switch on in Season, Play Now and Classic Franchise (team 499 = Seattle).
              Needs a roster whose Seattle 499 has players and is active (customteams), as the default roster has
              since 2026-10-20; an empty, inactive 499 crashes New Season (docs/notes/32teams-everywhere.md, E32, s1)
  classic32   32 clubs in Classic Franchise and NHL Season while the 32-team switch is live: the comp builder's count of
              31 for list type 0/1 in a mode of league type NHL becomes 32 (its NHL and AHL comps), so Seattle and Utah
              get their own calendars there; a Season of another league type keeps its count (C32,
              docs/notes/32teams-everywhere.md: lab runs c32c, c32d, c32e). Local only (offline mode creation)
  daily_count a count guard in the Franchise daily per-team update (0x4214850): the 32nd club's record is never filled,
              its adjustments can go negative and the signed count then loops a vector push until the game runs out of
              memory (eboot+0x2b2ccbf on the first sim day of a C32 career). The count becomes the sum of the entries
              above 0, as the reader after it counts; unchanged when none is negative, as with the stock 31 clubs
              (F6f, docs/notes/classic32-sim-crash.md: run r15). Local only (offline Franchise days)
  bap32      Seattle in Be a Pro: Choose Team keeps the expansion team (399) and a Be a Pro league is built with 32
              teams (NHL and AHL) while the 32-team switch is live; with the overlay league layer's Be a Pro Lua
              (overlay.BAP_PATHS). Goes off with the switch (expansion32_off) (docs/notes/nhl19-32teams-re.md, run c2)
  replays60   replays, celebrations, cinematics and menus at 60 fps: the video-out flip rate is forced to every vblank
              (the game picks every 2nd there). By Kravickas, github.com/Kravickas/ps4_cheats PATCHES/NHL19.xml
              (CUSA11116 v1.60); its sites are byte-identical in CUSA11126 v1.60 (docs/notes/boost-performance.md).
              Each player's own since 0.91.1 (LOCAL_ONLY_TITLES): Setup's Apply everywhere switch (with_replays60)
  res1440     render at 2560x1440 instead of 1920x1080, by Kravickas (same file, "Resolution 2560x1440 (16:9)"). Written
              off (isEnabled="false"); with_resolution switches it (the Setup tab's Resolution choice, with Additional
              DMem)
  res720      render at 1280x720, by Kravickas ("Resolution 1280x720 (16:9)"): res1440's five in-place lines with
              1280x720 (below the stock 1600x900, so no memory line and no Additional DMem). Written off; with_resolution turns
              on at most one of the two. Local only, like res1440
  res2160, res2880, res4320  render at 3840x2160 / 5120x2880 / 7680x4320, by Kravickas (the same file's "Resolution
              3840x2160 / 5120x2880 / 7680x4320 (16:9)"): res1440's lines with that size, its memory cave scaling by 2
              (2160, as 1440), 3 (2880) or 5 (4320). Written off; with_resolution turns on at most one block. They need
              Additional DMem 3500 / 6000 / 12000 MB (gamesetup.DMEM_FOR). 4320 is experimental. Local only
  compute_off ren_compute_enabled false, by Kravickas ("Disable compute features - Slight Performance boost"): the
              compute-shader mesh features off (cloth physics, compute blend shapes, the dynamic mesh output). Written
              off; Setup's Compute off switch (with_compute_off). Local only (it changes only how this game draws)
  threes_rewards  a not-found check on the hero/mascot lookup of Online Threes' unlock lists (0x1406990), whose miss read
              past the vector's end and crashed the setup at 0x1406fc5 (docs/notes/threes-otp.md 10.4). Local only
  ledger_cap  a capacity check on the Franchise per-team list append in 0x423ad80 (a daily per-team ledger, cleared at
              the season reset: 369 days against 366 slots), whose overflow crashes the expansion career offseason at
              0x423ce8c; the cap drops at most 3 days' entries (docs/notes/nhl19-32teams-re.md, R1: runs c1, e1)
  crossvendor exact rcp/rsqrt at the 262 estimate sites shadPS4's own pass cannot reach (overtime_core/crossvendor.py,
              generated): Intel and AMD then agree in lockstep. Netplay (in the fingerprint) but carried by each player,
              not in the lobby recipe (SHARED_LOCAL_TITLES); left out for an eboot the block does not name (for_eboot)
  chel_max    every World of Chel created player at 99 in every attribute, new and old characters (owner 2026-11-21: no
              XP on our server, so nobody can upgrade): the player class kernel's base is 99 with no height/weight
              penalty, in the menus and in the match setup. Netplay: in the fingerprint and the lobby recipe (the ratings played)
              (docs/notes/chel-max-stats.md)
  ones_two    Ones (1v1v1) starts with two players: the tweak gForceThreePlayerGauntlet (default on) makes the gauntlet's
              configure step refuse fewer than three users (error 21028); its default store becomes 0. Its one reader
              only adds that refusal, so no game that starts today changes. Local only (a setup check, not the
              simulation) (docs/notes/ones.md)

A string slot holds as many characters as the stock string it replaces (its NUL follows), so the address must fit:
`https://ot.puckpeak.com/` (24) fits only the accounts slot, `https://91.98.195.150/` (22) fits all three
(docs/notes/remaster-recon.md). Addresses are eboot vaddr + 0x400000 (docs/notes/shadps4-network.md).
"""
import hashlib
import re
import xml.etree.ElementTree as ET
from string import Template

from . import crossvendor

APP_VER = '01.60'

HEADER = """<?xml version="1.0" encoding="utf-8"?>
<!--
  Overtime dev patches for NHL 19 (CUSA11126, v1.60), applied in memory by shadPS4: pass this file to tools/run_game.py (patch option).
  Addresses are eboot vaddr + 0x400000 (shadPS4 subtracts 0x400000 for non-offset lines). See docs/notes/shadps4-network.md.
-->
<Patch>
"""
FOOTER = "</Patch>\n"

REDIRECTOR = '0x51DCCFF'
NUCLEUS = ('0x526E089', '0x526E0A2', '0x526E0BA')
E32_DEFAULT, E32_STOCK = '0x6F7963', 'C6051E2EC50500'
BAP32_TITLE = 'BAP32: Seattle in Be a Pro'
REPLAYS60_TITLE = '60 FPS replays (Kravickas)'
RES1440_TITLE = 'Resolution 2560x1440 (Kravickas)'
RES720_TITLE = 'Resolution 1280x720 (Kravickas)'
RES2160_TITLE = 'Resolution 3840x2160 (Kravickas)'
RES2880_TITLE = 'Resolution 5120x2880 (Kravickas)'
RES4320_TITLE = 'Resolution 7680x4320 (Kravickas)'
COMPUTE_OFF_TITLE = 'Compute features off (Kravickas)'
THREES_REWARDS_TITLE = 'T1: not-found check on the Threes unlock lookup'
CROSSVENDOR_TITLE = crossvendor.TITLE
WOC_UNLOCK_TITLE = 'WoC: every customization item unlocked'
CHEL_MAX_TITLE = 'WoC: every attribute of a created player at 99'
ONES_TWO_TITLE = 'Ones: two players can start a match'
CLASSIC32_TITLE = 'C32: 32 clubs in Classic Franchise and Season'
DAILY_COUNT_TITLE = 'F6f: count guard in the Franchise daily per-team update'
TRADE_STATE_TITLE = 'F7: missing franchise state on the trade screen'
DRAFT_TEAM_TITLE = 'F8: missing team on the draft board'
# the player class kernel's two attribute store loops (0x43597f0): goalie 0x435a400, skater 0x435a7c0
CHEL_MAX_LOOPS = ('0x475A400', '0x475A7C0')
# 0.99.1 (owner 2026-11-23: "give option to players in lobby to choose the stats for players"): the host of a World of
# Chel lobby picks the level every created player plays at. It rides in the host's match recipe
# (matchsetup.recipe), so every member's match patch carries the same loop heads; 'stock' leaves the block out (the
# game's own class values). Outside a lobby every app plays its own patch, at 99.
CHEL_LEVELS = ('stock', '75', '80', '85', '90', '95', '99')
CHEL_LEVEL_DEFAULT = '99'
_CHEL_MAX_TAIL = '83FB01751831F6EB14'      # cmp ebx, 1; jnz store; xor esi, esi; jmp store


def chel_max_value(level):
    """The loop-head bytes of the chel_max block for `level` ('75'..'99'): mov esi, <level>, then the rest as
    chel_max's own (mode 1, the height/weight delta, stays 0)."""
    try:
        n = int(level)
    except (TypeError, ValueError):
        raise PatchError(f'not a stat level: {str(level)[:20]}') from None
    if not 36 <= n <= 99:          # the in-game rating clamps to 36..99 (0x569ac0)
        raise PatchError(f'not a stat level: {n}')
    return 'BE%02X000000%s' % (n, _CHEL_MAX_TAIL)


def chel_max_title(level):
    """The block's name at `level`: chel_max's own at 99, the same words with the level otherwise."""
    return CHEL_MAX_TITLE[:-2] + str(int(level))


class Feature:
    """One <Metadata> block. `lines` hold (address, hex bytes) for code, or (address, room, template) for a string slot;
    `title` and `comment` are templates over $redirector / $nucleus (the Nucleus host) / $nucleus_url."""

    def __init__(self, title, comment, lines, enabled=True):
        self.title, self.comment, self.lines, self.enabled = title, comment, lines, enabled


FEATURES = {
    'eagain': Feature(
        'ProtoHttp: accept EAGAIN while waiting for the status code',
        """  <!-- ProtoHttp polls sceHttpGetStatusCode while a non-blocking request is in flight and only treats 0x80431065 as
       "not ready"; shadPS4 answers 0x80431082 (EAGAIN), so every request was dropped. cmp eax, imm32 at 0x3890812. -->""",
        [('0x3C90813', '82104380')]),
    'redirector': Feature(
        'Redirector host: $redirector',
        """  <!-- Redirector host "spring18.gosredirector.ea.com" (0x4ddccff) -> "$redirector", so no hosts-file entry is needed. -->""",
        [(REDIRECTOR, 29, '$redirector')]),
    'qos_ncrt': Feature(
        'QoS coordinator: skip TLS cert validation',
        """  <!-- QosClient copies its 'ncrt' flag (state+0xe467) into the ProtoSSL ref before the coordinator request
       (mov cl, [rbx+0xe467] at 0x385aa16). mov cl, 1 disables cert validation for the QoS coordinator link only. -->""",
        [('0x3C5AA16', 'B10190909090')]),
    'replays60': Feature(
        REPLAYS60_TITLE,
        """  <!-- By Kravickas (github.com/Kravickas/ps4_cheats, PATCHES/NHL19.xml "60 FPS replays", CUSA11116 v1.60; the same
       bytes in CUSA11126 v1.60). The video-out flip rate: mov ebx, 3 at 0x28ec8df -> mov ebx, 1 and the cmovl ebx, eax
       at 0x28ec8ef -> nop, so replays and the other 30 fps sequences flip every vblank. -->""",
        [('0x2CEC8DF', 'BB01000000'), ('0x2CEC8EF', '909090')]),
    'res1440': Feature(
        RES1440_TITLE,
        """  <!-- By Kravickas (github.com/Kravickas/ps4_cheats, PATCHES/NHL19.xml "Resolution 2560x1440 (16:9)", CUSA11116 v1.60;
       the same bytes in CUSA11126 v1.60). The render size immediates at 0x293bd70..0x293bdaa (1600x900 and 1920x1080)
       -> 2560x1440, and 0x1736ea -> cave 0x4a35077 (text padding) scales a video memory size to match. Off by default
       (1080p): the Setup tab's Resolution choice turns it on, with Additional DMem 3500 MB (gamesetup.DMEM_1440). -->""",
        [('0x2D3BD70', 'B8000A0000'), ('0x2D3BD75', 'BA000A0000'), ('0x2D3BD7A', 'B9A0050000'),
         ('0x2D3BD7F', 'BEA0050000'), ('0x2D3BDAA', '41C74558000A0000'), ('0x5736EA', 'E988198C049090'),
         ('0x4E35077', '483D00000040721348B90000C090000000004839C8740448C1E001498B0E483B4DE8E953E673FB')],
        enabled=False),
    'res720': Feature(
        RES720_TITLE,
        """  <!-- By Kravickas ("Resolution 1280x720 (16:9)", NHL 19 v1.60, PatchVer 1.0). The render size immediates at
       0x293bd70..0x293bdaa (res1440's in-place lines) -> 1280x720, 921 600 pixels: below the stock 1600x900, so no
       memory line is needed. Off by default: the Setup tab's Resolution choice turns it on (res1440 off). -->""",
        [('0x2D3BD70', 'B800050000'), ('0x2D3BD75', 'BA00050000'), ('0x2D3BD7A', 'B9D0020000'),
         ('0x2D3BD7F', 'BED0020000'), ('0x2D3BDAA', '41C7455800050000')],
        enabled=False),
    'res2160': Feature(
        RES2160_TITLE,
        """  <!-- By Kravickas (github.com/Kravickas/ps4_cheats, PATCHES/NHL19.xml "Resolution 3840x2160 (16:9)", v1.60): res1440's
       lines with 3840x2160, 8 294 400 pixels; the memory cave scales by 2 as for 1440p. Off by default: the Setup tab's
       Resolution choice turns it on, with Additional DMem 3500 MB or more (gamesetup.DMEM_FOR). -->""",
        [('0x2D3BD70', 'B8000F0000'), ('0x2D3BD75', 'BA000F0000'), ('0x2D3BD7A', 'B970080000'),
         ('0x2D3BD7F', 'BE70080000'), ('0x2D3BDAA', '41C74558000F0000'), ('0x5736EA', 'E988198C049090'),
         ('0x4E35077', '483D00000040721348B90000C090000000004839C8740448C1E001498B0E483B4DE8E953E673FB')],
        enabled=False),
    'res2880': Feature(
        RES2880_TITLE,
        """  <!-- By Kravickas (github.com/Kravickas/ps4_cheats, PATCHES/NHL19.xml "Resolution 5120x2880 (16:9)", v1.60): res1440's
       lines with 5120x2880, 14 745 600 pixels; the memory cave scales by 3 (imul rax, rax, 3 for shl rax, 1). Off by
       default: the Setup tab's Resolution choice turns it on, with Additional DMem 6000 MB or more. -->""",
        [('0x2D3BD70', 'B800140000'), ('0x2D3BD75', 'BA00140000'), ('0x2D3BD7A', 'B9400B0000'),
         ('0x2D3BD7F', 'BE400B0000'), ('0x2D3BDAA', '41C7455800140000'), ('0x5736EA', 'E988198C049090'),
         ('0x4E35077', '483D00000040721348B90000C090000000004839C87404486BC003498B0E483B4DE8E953E673FB')],
        enabled=False),
    'res4320': Feature(
        RES4320_TITLE,
        """  <!-- By Kravickas (github.com/Kravickas/ps4_cheats, PATCHES/NHL19.xml "Resolution 7680x4320 (16:9)", v1.60,
       experimental): res1440's lines with 7680x4320, 33 177 600 pixels; the memory cave scales by 5 (imul rax, rax, 5).
       Off by default: the Setup tab's Resolution choice turns it on, with Additional DMem 12000 MB or more. -->""",
        [('0x2D3BD70', 'B8001E0000'), ('0x2D3BD75', 'BA001E0000'), ('0x2D3BD7A', 'B9E0100000'),
         ('0x2D3BD7F', 'BEE0100000'), ('0x2D3BDAA', '41C74558001E0000'), ('0x5736EA', 'E988198C049090'),
         ('0x4E35077', '483D00000040721348B90000C090000000004839C87404486BC005498B0E483B4DE8E953E673FB')],
        enabled=False),
    'compute_off': Feature(
        COMPUTE_OFF_TITLE,
        """  <!-- By Kravickas (github.com/Kravickas/ps4_cheats, PATCHES/NHL19.xml "Disable compute features - Slight Performance
       boost", v1.60): mov byte [rip+0x3885e81], 0 at 0x2937dc0 sets ren_compute_enabled false, so the compute-shader
       mesh features are off (cloth physics, compute blend shapes, the dynamic mesh output). Off by default: the Setup
       tab's Compute off switch turns it on. -->""",
        [('0x2D37DC0', 'C605815E880300')],
        enabled=False),
    'nucleus': Feature(
        'Nucleus hosts: $nucleus',
        """  <!-- Nucleus prod base URLs (flat 0x4e6e089 accounts, 0x4e6e0a2 gateway, 0x4e6e0ba signin) -> https://localhost/
       (the stub serves HTTPS on 443). The login state machine calls {accounts}connect/auth, connect/token, ... -->""",
        [(NUCLEUS[0], 24, '$nucleus_url'), (NUCLEUS[1], 23, '$nucleus_url'), (NUCLEUS[2], 22, '$nucleus_url')]),
    'expansion32': Feature(
        'E32: 32 teams in every mode',
        """  <!-- Tweak gFEGameModesBeAGM_Enable32TeamExpansion (bool, object 0x5f4a750): its static initialiser stores the
       default 0 (mov byte [rip+0x5c52e1e], 0 at 0x2f7963 -> +0x38); the registry takes it as the live value that the
       TeamList builder (0x1d5e8a0, appends team 499) and the team-count getters read. Default 1 = 32 teams. -->""",
        [(E32_DEFAULT, 'C6051E2EC50501')]),
    'threes_rewards': Feature(
        THREES_REWARDS_TITLE,
        """  <!-- Online Threes' setup builds the unlock lists (herounlocks / mascotunlocks) in 0x1406990: each hero or mascot
       reward's player id is looked up (equal_range) in a sorted {id, def} vector with no not-found check, so a missing
       id reads the def pointer one entry past the end (heap garbage; 0xc0000005 at 0x1406fc5 in most runs, docs/notes/
       threes-otp.md 10.4). Hook 0x1406fbd -> cave 0x56eb200 (text padding): found takes the entry as before; not found
       goes to 0x1406fd3, where the live ZF makes the existing cmovz write 0xffff (the code's own "no asset" value). -->""",
        [('0x1806FBD', 'E93E422E04909090'),
         ('0x5AEB200', '740C4989C8498B4008E9B7BDD1FBE9C0BDD1FB')]),
    'woc_unlock': Feature(
        WOC_UNLOCK_TITLE,
        """  <!-- Tweak gFEGameModesCreationZone_ForceUnlock ("Force all objects to be unlocked.", bool, object 0x5f4ae30): its
       static initialiser stores the default 0 (mov byte [rip+0x5c5255c], 0 at 0x2f8905 -> +0x38), the E32 pattern.
       Default 1 = every World of Chel customization item (gear, casual clothes) unlocked: the owner's "every WoC item is
       owned" (docs/notes/woc.md). The server's Rewards items carry no customization ids (they are not known). -->""",
        [('0x6F8905', 'C6055C25C50501')]),
    'chel_max': Feature(
        CHEL_MAX_TITLE,
        """  <!-- 0x43597f0 fills a player class's attribute list (25 skater or 20 goalie values, count at out+0x68) from the
       onlineplayerclass.brk kernel; mode 0 = the class base, 1 = the height/weight delta, 2 = the total. Its two store
       loops (goalie 0x435a400, skater 0x435a7c0) begin with: mov esi, 99; cmp ebx, 1; jnz store; xor esi, esi;
       jmp store (14 bytes; the store is each loop's own mov [r12], esi at +0x22). Every caller is World of Chel class
       code: the loadout attributes service 0x11f8ae0 (menus) and the class branch of the match setup's player info
       0x1301890 (class id >= 0; NHL players keep their own ratings). So every created player, old and new, plays at
       99; traits and specialties still add on top, and the in-game rating 0x569ac0 clamps to 36..99. -->""",
        [(CHEL_MAX_LOOPS[0], 'BE6300000083FB01751831F6EB14'),
         (CHEL_MAX_LOOPS[1], 'BE6300000083FB01751831F6EB14')]),
    'ones_two': Feature(
        ONES_TWO_TITLE,
        """  <!-- Tweak gForceThreePlayerGauntlet ("Force minimum of three players in Ones", bool, object 0x6191d48): its static
       initialiser stores the default 1 (mov byte [rip+0x41a410b], 1 at 0x1fedc6e -> +0x38), the E32 pattern. Its only
       reader, 0x1f5552d in the gauntlet's configure step (ResortGameSetup), fails the match with 21028 "The session
       does not meet the minimum user requirements" when it is on and the step counts at most 2 users; off, that test
       goes the way it goes for 3 or more. Default 0 = two players can start a Ones match (docs/notes/ones.md). -->""",
        [('0x23EDC6E', 'C6050B411A0400')]),
    'ledger_cap': Feature(
        'R1: cap check on the Franchise per-team list append',
        """  <!-- 0x423ad80 appends a 0x38 entry to a team's fixed list (32 slots of 366 inline entries, header begin/end/cap)
       with no capacity check; a full list's next entry zeroes the next team's begin/end and that team's next append
       writes to 0 (0xc0000005 at 0x423ce8c after "Too few players"). Hook 0x423ce71 -> cave 0x56eb000 (text padding):
       end >= cap skips the entry (jmp to the per-player cleanup 0x423b41b), else the original 3 instructions.
       The same ledger's four other appends (not-found blocks at 0x42094b1, 0x421146f, 0x422c2af, 0x422487f) get caves
       0x56eb040, 0x56eb070, 0x56eb0a0, 0x56eb0d0: end >= cap takes the last entry (its function's own found path,
       0x42094ed, 0x42114b3, 0x422c2f2, 0x42248c3) in place of a new one, else the original block. -->""",
        [('0x463CE71', 'E98AE14A0190909090909090'),
         ('0x5AEB000', '488B7C02104839FE7311488D440208488D7E38488938E9621EB5FEE9FB03B5FE'),
         ('0x46094B1', 'E98A1B4E0190909090909090'),
         ('0x5AEB040', '488B5408104839D37311488D440808488D5338488910E962E4B1FE488D5BC8E989E4B1FE'),
         ('0x461146F', 'E9FC9B4D0190909090909090'),
         ('0x5AEB070', '488B5408104839D77311488D440808488D5738488910E9F063B2FE488D7FC8E91F64B2FE'),
         ('0x462C2AF', 'E9ECED4B019090909090909090909090'),
         ('0x5AEB0A0', '488B5408104839D67315488D440808488D5638C5F857C0488910E90012B4FE488D76C8E92A12B4FE'),
         ('0x462487F', 'E94C684C019090909090909090'),
         ('0x5AEB0D0', '488B5408104939D47312488D440808498D542438488910E9A097B3FE4D8D6424C8E9CD97B3FE')]),
    'classic32': Feature(
        CLASSIC32_TITLE,
        """  <!-- The comp builder 0x4047440 sets a competition's team count at 0x40474bb (esi, or the comp's setting 7
       at [r14+r15*0x158+0x294] when esi is 0; list type != 2). Classic Franchise (list 0) and NHL Season (list 1)
       build their NHL / AHL comps there with the stock 31 while the 32-team switch is live: Seattle took Utah's place.
       Hook 0x40474bb (19 bytes) -> call cave 0x56eb1e0 (the hooked test / imul / mov, then count 31?) -> 0x56eb020
       (list type 0/1, the mode's league type NHL [r14+0xe40] == 0, switch live [[0x5f4a790]+0x29]) -> 0x56ebfe4:
       the count becomes 32 and is written back to setting 7. Only the NHL (31) and AHL (31) comps have that count.
       A Season of League Type AHL builds its AHL comp at list 1 too and keeps the stock 31 (lab c32e-a: a check on
       the comp's league alone gave it Seattle 499). Expansion passes 32 itself; Playoff (list 2), Be a Pro (list 4),
       the mode-5 init (list 3) and the CHL comps are untouched. With the switch off it does nothing (lab runs c32c,
       c32d, c32e). -->""",
        [('0x44474BB', 'E8203D6A019090909090909090909090909090'),
         ('0x5AEB1E0', '85C0750F4969C758010000418B84069402000083F81F7505E923FEFFFFC3'),
         ('0x5AEB020', '83F901771A4183BE400E0000007510488B155AF785004885D20F85A50F0000C3'),
         ('0x5AEBFE4', '807A29007411B0204969D7580100004189841694020000C3')]),
    'daily_count': Feature(
        DAILY_COUNT_TITLE,
        """  <!-- The Franchise daily per-team update 0x4214850 stores 4 groups of 4 entries (a u16 of the team's 32-byte record
       at [mgr+0xa0760] + team*32 plus an int from 0x4229b60) and sums them into edi (0x4214f70..0x421501b); edi is the
       count of rand() values pushed at 0x42150e0 (movsxd rsi, edi). The manager (0x24fc430) zeroes all 32 records and
       the 32nd is never filled, so its adjustments can be negative: count -326 (run r15) never ends the push loop
       and the vector doubles to a 512 MB FE::GameModes request (OOM handler, 0xc0000005 at 0x2b2ccbf). The reader
       0x4215270 takes only entries above 0. Hook 0x4215021 (mov eax, [rsp+0xa0]) -> cave 0x56ebf80: edi = the sum of
       the entries above 0 (group data at [[rsp+0x6f8] + g*0x48 + 8]), then the hooked mov, back to 0x4215028. -->""",
        [('0x4615021', 'E95A6F4D019090'),
         ('0x5AEBF80', '488B8424F806000031FFB904000000488B50088B3285F6780201F78B720485F6780201F78B720885F6780201F7'
                       '8B720C85F6780201F74883C048FFC975D18B8424A0000000E95E90B2FE')]),
    'trade_state': Feature(
        TRADE_STATE_TITLE,
        """  <!-- The trade screen's team builder 0x21ac2c0 maps nhl-data:franchise:state (OrganizationFranchiseStateList,
       service 0x1093d70) by FranchiseId, finds each team's entry by TeamId (left 0x21ac6c9, right list 0x21acada)
       and reads its "State" through the map lookup 0x3951160 with no null check. A team with no entry (team 499,
       the 32nd team, in the careers that crash) passes a null map: 0xc0000005 at 0x39511be, Propose Trade
       (docs/notes/franchise-crash-20261215.md). Both sides' "no State" branches (0x21ac802, 0x21acc90) passed a null
       map as well, so they become the caves: hooks 0x21ac791 / 0x21acc07 skip a team with no entry to the
       TeamStateLocalized store (0x21ac89f / 0x21acd5d; the status text stays as it was), else the original
       instruction; a null State takes the same skip. -->""",
        [('0x25AC791', 'EB749090909090'),
         ('0x25AC802', 'E9980000004D85E40F848F000000488B8540FFFFFFE97CFFFFFF'),
         ('0x25ACC07', 'E9930000009090'),
         ('0x25ACC90', '4D89F74C8BB520FFFFFFE9BE0000004D85ED0F84B5000000488B8540FFFFFFE95AFFFFFF')]),
    'draft_team': Feature(
        DRAFT_TEAM_TITLE,
        """  <!-- The draft board builder 0x196f1b0 (getPlayerInfo; DraftedPlayer, TeamBioPresentationList) looks up each
       player's TeamId and OriginalTeamId in a team-bio map keyed by team id (r10 at 0x19705c9, r13 at 0x1970629;
       a miss leaves 0) and reads r10's bucket count at 0x197064c with no null check. A pick with TeamId -1 left r10
       at 0: 0xc0000005 at 0x197064c on opening the draft (lab: the 32-team career after one simmed season; report
       lvl5ubjba3; docs/notes/franchise-crash-20261215.md). Hook 0x197064c -> cave 0x56ebfca (text padding): a
       missing team takes the original team's entry (one more reference, so both releases balance), then the two
       moved reads and back to 0x1970654. A found team runs as before.
       The draft's pick table (16-byte entries at [draft+0x6a0]: byte 2 round, byte 4 original team, byte 5 owner team)
       is rebuilt from the saved picks by 0x4383ba0. The same careers keep a pick whose owner is -1; the CPU pick job
       0x4384720 then reads its team slot at index -1 (0x4386814) and crashes at 0x4386988 once that pick is on the
       clock (lab, after F8). Hook 0x4383e27 (the copy loop's mov [entry+8], -1) -> caves 0x4383ed2, 0x4384293,
       0x43844c0 (alignment padding after no-return calls): the mov, then an owner below 0 takes the original team,
       back to 0x4383e30.
       The drafted-player builder 0x1982400 looks up each player's DraftTeamId in the team-bio hash map (0x1984994);
       a miss leaves rdx 0 (0x1984a00) and 0x1984a02 reads [rdx+0x20]: the crash on OK after the draft ends (lab,
       DraftTeamId -1). Hook 0x1984a00 -> the 10-byte padding at 0x19849f6 (after an unconditional jmp): a miss
       takes the map's first filled bucket (lodsq over the buckets in rsi, dead after) and joins the found path
       0x19849e3 (one more reference, released as before). -->""",
        [('0x1D7064C', 'E979B9D703909090'),
         ('0x5AEBFCA', '4D85D275084D89EAF041FF4214498B72284D8B4220E9704628FC'),
         ('0x4783E27', 'E9A600000090909090'),
         ('0x4783ED2', '41834C3108FFE9B6030000'),
         ('0x4784293', '410FB744310484E4E920020000'),
         ('0x47844C0', '0F896AF9FFFF4188443105E960F9FFFF'),
         ('0x1D84A00', 'EBF4'),
         ('0x1D849F6', '48AD4885C074F9EBE490')]),
    'bap32': Feature(
        BAP32_TITLE,
        """  <!-- Be a Pro's Choose Team job (0x14827b0) sends Context "Exhibition"; its lea at 0x1482899 points at the job's
       own name ("nhl-job:bap-creation:...") as a marker. by-league-id (0x13c4910): the Context test at 0x13c4e13 sets
       bit 7 of [rbp-0x2c9] for a marked request, and the Exhibition limit block at 0x13c53af keeps team 399 for it.
       Builder 0x1008640 (competition:info:add): 0x100a920 -> cave 0x56eb100, so Be a Pro ([rbp-0x800]) also copies the
       mode-creation team list (loop 0x100ab60; exits 0x100ab78 / 0x100ac27 -> caves 0x56eb160 / 0x56eb180 back to the
       Be a Pro block 0x100a926). 0x1009b0d -> cave 0x56eb1a0: in Be a Pro with the 32-team switch live
       ([[0x5f4a790]+0x29]) the config is made for 32 teams (esi, [cfg+0x294] NHL, [cfg+0x3ec] AHL with 498). -->""",
        [('0x1882899', '488D155A738B03'),
         ('0x17C4E13', '4C8BBD20FDFFFF81384C656167750981780367756500744880BD37FDFFFF000F84960100006A1F5A488B0D5606F304'
                       'E313837930007E0D488B5140488B12488B128B521881386E686C2D750380CA80889537FDFFFFE961010000909090'
                       '909090'),
         ('0x17C53AF', '8BB35401000085C075330FB68D37FDFFFFE32A0FBAF107730F81FE8F0100007507BE8F010000EB1539CE7D20EB0F'
                       '909090909090909090909090909090'),
         ('0x140A920', 'E9DB076E0490'),
         ('0x140AB78', 'E9E3056E0490'),
         ('0x140AC27', 'E954056E04'),
         ('0x5AEB100', '0F8449FA91FB498B8424C0000000492B8424B8000000483D000300000F8504F891FBE939FA91FB488BBD10F8FFFF'
                       'C7879402000020000000C7875C140000000000008B8F3C0E0000448B87400E0000BE2000000031D2E8E5C295FE'
                       'E900FA91FB'),
         ('0x5AEB160', '0F8518FA91FB80BD00F8FFFF000F85B3F791FBE9150392FB'),
         ('0x5AEB180', '80BD00F8FFFF000F8599F791FBE9020392FB'),
         ('0x1409B0D', 'E88E166E049090'),
         ('0x5AEB1A0', '31F680BD00F8FFFF00742F488B05DEF585004885C0742380782900741DBE2000000041C7842494020000200000'
                       '0041C78424EC0300002000000031D24C89E7C3')]),
    'crossvendor': Feature(
        CROSSVENDOR_TITLE,
        f"""  <!-- Intel and AMD CPUs return other low bits for vrcpps / vrsqrtps, so two games in lockstep drift apart
       (docs/notes/cross-vendor-desync.md). shadPS4 swaps most estimates for AMD's results; the {crossvendor.SITES} sites
       its pass cannot reach jump ({crossvendor.HOOKS} hooks) to caves in text padding (0x56ea4b0..0x56ec000, around
       the R1/BAP32/T1 caves) that compute exact vdivps / vsqrtps, the same bits on every x86 CPU, then run the
       instructions the hook overwrote and jump back. Generated (re/scripts/build_crossvendor_patch.py) for the v1.60
       eboot only. -->""",
        list(crossvendor.LINES)),
}
# bap32 and expansion32 stay last: DEFAULT[:-2] is the patch without the 32-team switch (xmlpatch.expansion32_off)
DEFAULT = ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'res720', 'res2160', 'res2880',
           'res4320', 'compute_off', 'threes_rewards', 'crossvendor', 'woc_unlock', 'chel_max', 'ones_two', 'ledger_cap',
           'classic32', 'daily_count', 'trade_state', 'draft_team', 'bap32', 'expansion32')
# DEFAULT for an eboot the cross-vendor block does not name (for_eboot): the same file without it
NO_CROSSVENDOR = tuple(f for f in DEFAULT if f != 'crossvendor')
# what earlier versions wrote: repoint takes such a file as its own and writes today's DEFAULT (a player's next Play
# brings new blocks in without Patch). The third is 0.80.0's DEFAULT (also 0.81.0's NO_CROSSVENDOR), the last 0.81.0's
# DEFAULT (a candidate testers ran; neither has res720), the fifth 0.90.0's (no woc_unlock), the sixth and seventh
# 0.98.0's DEFAULT and NO_CROSSVENDOR (no chel_max), the eighth and ninth 0.99.1's (no res2160 / res2880 / res4320 / compute_off:
# 0.99.2, Kravickas's PR #4), the next two 0.99.2's (no ones_two), the next two 1.00.0's first candidates
# (no classic32), the next two 1.00.0's and 1.01.0's (no daily_count), and the last two 1.02.0's to 1.03.x's
# (no trade_state or draft_team).
EARLIER = (('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'ledger_cap', 'bap32', 'expansion32'),
           ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'ledger_cap', 'bap32', 'expansion32'),
           ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'threes_rewards', 'ledger_cap',
            'bap32', 'expansion32'),
           ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'threes_rewards', 'crossvendor',
            'ledger_cap', 'bap32', 'expansion32'),
           ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'res720', 'threes_rewards',
            'crossvendor', 'ledger_cap', 'bap32', 'expansion32'),
           ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'res720', 'threes_rewards',
            'crossvendor', 'woc_unlock', 'ledger_cap', 'bap32', 'expansion32'),
           ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'res720', 'threes_rewards',
            'woc_unlock', 'ledger_cap', 'bap32', 'expansion32'),
           ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'res720', 'threes_rewards',
            'crossvendor', 'woc_unlock', 'chel_max', 'ledger_cap', 'bap32', 'expansion32'),
           ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'res720', 'threes_rewards',
            'woc_unlock', 'chel_max', 'ledger_cap', 'bap32', 'expansion32'),
           ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'res720', 'res2160', 'res2880',
            'res4320', 'compute_off', 'threes_rewards', 'crossvendor', 'woc_unlock', 'chel_max', 'ledger_cap', 'bap32',
            'expansion32'),
           ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'res720', 'res2160', 'res2880',
            'res4320', 'compute_off', 'threes_rewards', 'woc_unlock', 'chel_max', 'ledger_cap', 'bap32', 'expansion32'),
           ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'res720', 'res2160', 'res2880',
            'res4320', 'compute_off', 'threes_rewards', 'crossvendor', 'woc_unlock', 'chel_max', 'ones_two',
            'ledger_cap', 'bap32', 'expansion32'),
           ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'res720', 'res2160', 'res2880',
            'res4320', 'compute_off', 'threes_rewards', 'woc_unlock', 'chel_max', 'ones_two', 'ledger_cap', 'bap32',
            'expansion32'),
           ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'res720', 'res2160', 'res2880',
            'res4320', 'compute_off', 'threes_rewards', 'crossvendor', 'woc_unlock', 'chel_max', 'ones_two',
            'ledger_cap', 'classic32', 'bap32', 'expansion32'),
           ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'res720', 'res2160', 'res2880',
            'res4320', 'compute_off', 'threes_rewards', 'woc_unlock', 'chel_max', 'ones_two', 'ledger_cap', 'classic32',
            'bap32', 'expansion32'),
           ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'res720', 'res2160', 'res2880',
            'res4320', 'compute_off', 'threes_rewards', 'crossvendor', 'woc_unlock', 'chel_max', 'ones_two',
            'ledger_cap', 'classic32', 'daily_count', 'bap32', 'expansion32'),
           ('eagain', 'redirector', 'qos_ncrt', 'nucleus', 'replays60', 'res1440', 'res720', 'res2160', 'res2880',
            'res4320', 'compute_off', 'threes_rewards', 'woc_unlock', 'chel_max', 'ones_two', 'ledger_cap', 'classic32',
            'daily_count', 'bap32', 'expansion32'))
# the Resolution choice: 1080 is the game's own (no block on), the others one block each
RESOLUTION_BLOCKS = {720: RES720_TITLE, 1440: RES1440_TITLE, 2160: RES2160_TITLE, 2880: RES2880_TITLE,
                     4320: RES4320_TITLE}
RESOLUTIONS = (720, 1080, 1440, 2160, 2880, 4320)

_HOST = re.compile(r'[A-Za-z0-9.-]+\Z')
_URL = re.compile(r'(https?)://([A-Za-z0-9.-]+(?::\d{1,5})?)/\Z')


class PatchError(ValueError):
    pass


def _string_hex(text, room, addr):
    if len(text) > room:
        raise PatchError(f'{text!r} is {len(text)} characters; the slot at {addr} holds {room}')
    return (text.encode('ascii') + b'\0').hex().upper()


def build(host, nucleus_url=None, features=DEFAULT, newline='\r\n'):
    """The patch file's text. `host` is the redirector host; each Nucleus slot gets `https://<host>/` where it fits and
    `nucleus_url` where it doesn't (e.g. `https://91.98.195.150/` for the 23/22-char slots when `host` is
    ot.puckpeak.com). The game logs in through the accounts slot (spike N1), which must name the host: Caddy routes 443
    by name and has no site for a bare IP (run oneclick h1, 2026-10-20: all three slots on the IP, no /connect/auth)."""
    if not _HOST.match(host or '') or '--' in host:  # '--' would end the XML comment that names the host
        raise PatchError(f'not a host name or address: {host!r}')
    host_url = f'https://{host}/'
    nucleus_url = nucleus_url or host_url
    m = _URL.match(nucleus_url)
    if not m or '--' in nucleus_url:
        raise PatchError(f'not a Nucleus base URL (scheme://host[:port]/): {nucleus_url!r}')
    slot_urls = {addr: host_url if len(host_url) <= room else nucleus_url
                 for addr, room, _ in FEATURES['nucleus'].lines}
    names = list(dict.fromkeys(_URL.match(u).group(2) for u in slot_urls.values()))
    subs = {'redirector': host, 'nucleus': ', '.join(names), 'nucleus_url': nucleus_url}
    out = [HEADER]
    for name in features:
        if name not in FEATURES:
            raise PatchError(f'unknown patch feature {name!r}')
        f = FEATURES[name]
        lines = []
        for line in f.lines:
            if len(line) == 2:
                addr, value = line
            else:
                addr, room, template = line
                text = slot_urls[addr] if template == '$nucleus_url' else Template(template).substitute(subs)
                value = _string_hex(text, room, addr)
            lines.append(f'      <Line Type="bytes" Address="{addr}" Value="{value}"/>\n')
        out.append(Template(f.comment).safe_substitute(subs) + '\n')
        out.append(f'  <Metadata Name="{Template(f.title).substitute(subs)}" AppVer="{APP_VER}" AppElf="eboot.bin" '
                   f'isEnabled="{"true" if f.enabled else "false"}">\n    <PatchList>\n')
        out.extend(lines)
        out.append('    </PatchList>\n  </Metadata>\n')
    out.append(FOOTER)
    return ''.join(out).replace('\n', newline)


def write(path, text):
    with open(path, 'w', encoding='utf-8', newline='') as f:
        f.write(text)


def parse(text):
    """The blocks of a patch file: [{'name', 'app_ver', 'enabled', 'lines': [(address, hex)]}]."""
    try:
        root = ET.fromstring(text.encode('utf-8') if isinstance(text, str) else text)
    except ET.ParseError as e:
        raise PatchError(f'not a patch file: {e}') from None
    blocks = []
    for md in root.iter('Metadata'):
        blocks.append({
            'name': md.get('Name', ''),
            'app_ver': md.get('AppVer', ''),
            'enabled': md.get('isEnabled', 'true').lower() == 'true',
            'lines': [(ln.get('Address', ''), (ln.get('Value') or '').upper()) for ln in md.iter('Line')],
        })
    return blocks


def targets(text):
    """Where a patch file sends the game: {'redirector': host or None, 'nucleus': [url, ...]} (enabled blocks only)."""
    values = {addr.upper(): value for b in parse(text) if b['enabled'] for addr, value in b['lines']}

    def text_at(addr):
        value = values.get(addr.upper())
        if value is None:
            return None
        try:
            return bytes.fromhex(value).split(b'\0', 1)[0].decode('ascii')
        except (ValueError, UnicodeDecodeError):
            return None

    return {'redirector': text_at(REDIRECTOR), 'nucleus': [u for u in map(text_at, NUCLEUS) if u is not None]}


def expansion32(text):
    """Whether a patch file turns the 32-team switch on (an enabled block writes expansion32's bytes)."""
    addr32, on = FEATURES['expansion32'].lines[0]
    return any(addr.lower() == addr32.lower() and value == on
               for b in parse(text) if b['enabled'] for addr, value in b['lines'])


def expansion32_off(text):
    """The patch file with the 32-team line writing the stock bytes back (a no-op), for a roster whose Seattle is
    empty or inactive (rosterupdate.seattle_ready): New Season crashes there with the switch on (ws8 run7a). The Be a
    Pro block (bap32) is disabled with it: without the switch its league stays at 31 and Choose Team must not offer
    Seattle. A file with neither comes back as it is."""
    on = FEATURES['expansion32'].lines[0][1]
    out = re.sub(f'(Address="{E32_DEFAULT}" Value="){on}"', rf'\g<1>{E32_STOCK}"', text, flags=re.IGNORECASE)
    if expansion32(out):
        raise PatchError('the 32-team line is written in a way this tool does not change')
    return bap32_off(out)


def bap32_off(text):
    """The patch file with the Be a Pro block (bap32) disabled: without the switch, or without the overlay league
    layer's Be a Pro Lua (Choose Team would offer Seattle and start the career elsewhere)."""
    out = re.sub(f'(<Metadata Name="{re.escape(BAP32_TITLE)}"[^>]*?isEnabled=")true"', r'\g<1>false"', text)
    if bap32(out):
        raise PatchError('the Be a Pro block is written in a way this tool does not change')
    return out


def bap32(text):
    """Whether a patch file's Be a Pro block (bap32) is there and enabled."""
    return any(b['enabled'] and b['name'] == BAP32_TITLE for b in parse(text))


def res1440(text):
    """Whether a patch file renders at 2560x1440 (its res1440 block is there and enabled)."""
    return any(b['enabled'] and b['name'] == RES1440_TITLE for b in parse(text))


def resolution(text):
    """The resolution a patch file renders at: one of RESOLUTIONS (its block enabled), or 1080 (the game's own). Two
    blocks on (they write the same lines) is a PatchError."""
    on = [r for r, title in RESOLUTION_BLOCKS.items() if any(b['enabled'] and b['name'] == title for b in parse(text))]
    if len(on) > 1:
        raise PatchError('the patch file turns on more than one resolution')
    return on[0] if on else 1080


def with_resolution(text, value):
    """The patch file rendering at `value` (RESOLUTIONS): that block on, the others off; 1080 all off. A file without
    the blocks comes back as it is for 1080; asking a resolution whose block it lacks is a PatchError (an earlier
    version's file: repoint brings it up)."""
    if value not in RESOLUTIONS:
        raise PatchError(f'no resolution {value!r}')
    out = text
    for r, title in RESOLUTION_BLOCKS.items():
        want = 'true' if r == value else 'false'
        out = re.sub(f'(<Metadata Name="{re.escape(title)}"[^>]*?isEnabled=")(?:true|false)"', rf'\g<1>{want}"', out)
    if resolution(out) != value:
        raise PatchError(f'the patch file has no {value}p block this tool can switch')
    return out


def replays60(text):
    """Whether a patch file's 60 FPS replays block (replays60) is there and enabled."""
    return any(b['enabled'] and b['name'] == REPLAYS60_TITLE for b in parse(text))


def with_replays60(text, on):
    """The patch file with its 60 FPS replays block on or off: Setup's Apply everywhere switch (owner 2026-11-13, 0.91.1;
    off, replays, celebrations, cutscenes and menus keep the game's own pace). A file without the block comes back as
    it is for off; asking on there is a PatchError (an earlier version's file: repoint brings it up)."""
    want = 'true' if on else 'false'
    out = re.sub(f'(<Metadata Name="{re.escape(REPLAYS60_TITLE)}"[^>]*?isEnabled=")(?:true|false)"', rf'\g<1>{want}"',
                 text)
    if replays60(out) != bool(on):
        raise PatchError('the patch file has no 60 FPS replays block this tool can switch')
    return out


def compute_off(text):
    """Whether a patch file's Compute features off block (compute_off) is there and enabled."""
    return any(b['enabled'] and b['name'] == COMPUTE_OFF_TITLE for b in parse(text))


def with_compute_off(text, on):
    """The patch file with its Compute features off block on or off: Setup's Compute off switch (Kravickas 2026-11-22;
    off by default, the game's own compute features). A file without the block comes back as it is for off; asking on
    there is a PatchError (an earlier version's file: repoint brings it up)."""
    want = 'true' if on else 'false'
    out = re.sub(f'(<Metadata Name="{re.escape(COMPUTE_OFF_TITLE)}"[^>]*?isEnabled=")(?:true|false)"',
                 rf'\g<1>{want}"', text)
    if compute_off(out) != bool(on):
        raise PatchError('the patch file has no Compute features off block this tool can switch')
    return out


def _local(text, res, r60, compute):
    """`text` with the player's own switches: the Resolution, Apply everywhere (60 FPS replays), Compute off."""
    return with_compute_off(with_replays60(with_resolution(text, res), r60), compute)


def _switched(text, e32, bap):
    """`text` (a build) with the 32-team switch / Be a Pro block as a patch file had them (patch_ctl.one_click)."""
    if not e32:
        return expansion32_off(text)
    return text if bap else bap32_off(text)


def repoint(text, host, nucleus_url=None, features=DEFAULT):
    """The patch file `text` for another server: today's `features` (for_eboot) with the file's switches, the
    redirector and Nucleus slots naming `host` / `nucleus_url`. A server change then needs no Patch (owner, 2026-11-03).
    Refused (PatchError) when `text` is not what this version (or an earlier one) writes for its own server (another
    Overtime's file, a hand edit): Patch makes it new then."""
    old = targets(text)
    if not old['redirector']:
        raise PatchError('the patch file names no server')
    own = f"https://{old['redirector']}/"
    nucleus = next((u for u in old['nucleus'] if u != own), None)
    newline = '\r\n' if '\r\n' in text else '\n'
    e32, bap, res = expansion32(text), bap32(text), resolution(text)
    # the Apply everywhere switch; a file without the block (an earlier version's) gets today's default, on
    r60 = replays60(text) or all(b['name'] != REPLAYS60_TITLE for b in parse(text))
    compute = compute_off(text)     # a file without the block: off, today's default

    def plain(t):       # both sides compared with the player's own switches off (1080, no replays block, compute on)
        t = with_replays60(with_resolution(t, 1080), False)
        return with_compute_off(t, False) if any(b['name'] == COMPUTE_OFF_TITLE for b in parse(t)) else t
    mine = plain(text)
    same = False
    for known in (DEFAULT, NO_CROSSVENDOR) + EARLIER:
        try:
            same = plain(_switched(build(old['redirector'], nucleus, known, newline), e32, bap)) == mine
        except PatchError:
            same = False
        if same:
            break
    if not same:
        raise PatchError('the patch file is not the one this Overtime writes; Patch the game again')
    return _local(_switched(build(host, nucleus_url, features, newline=newline), e32, bap), res, r60, compute)


def for_eboot(sha256):
    """The features for a game whose eboot.bin has this sha256: DEFAULT, or NO_CROSSVENDOR for an eboot the cross-vendor
    block was not made for (its caves re-run that v1.60 eboot's own instructions; on another eboot they would break
    the game). Such a player then plays only players without the block (the fingerprint differs)."""
    return DEFAULT if (sha256 or '').lower() in crossvendor.EBOOT_SHA256 else NO_CROSSVENDOR


def has_crossvendor(text):
    """Whether a patch file carries the cross-vendor block enabled and whole (every line as generated)."""
    want = sorted((a.upper(), v) for a, v in crossvendor.LINES)
    return any(b['enabled'] and b['name'] == CROSSVENDOR_TITLE and sorted((a.upper(), v) for a, v in b['lines']) == want
               for b in parse(text))


def has_ones_two(text):
    """Whether a patch file carries the Ones two-player block (ones_two) enabled and whole. A game without it fails a
    two-player Ones match with 21028; it is LOCAL_ONLY, so each player's match patch takes it from their own file."""
    want = sorted((a.upper(), v.upper()) for a, v in FEATURES['ones_two'].lines)
    return any(b['enabled'] and b['name'] == ONES_TWO_TITLE and sorted((a.upper(), v) for a, v in b['lines']) == want
               for b in parse(text))


# Blocks and lines that never reach the other game: the picture size (Setup's Resolution), the compute-shader mesh
# features (Setup's Compute off: how this game draws its own players), the 60 FPS replays flip rate
# (Setup's Apply everywhere, 0.91.1: how often a frame is shown, like shadPS4's vblank, which players already mix
# online), Be a Pro (offline only, off with the league switch), the Threes unlock guard (only a lookup that would crash
# changes), the WoC item unlock (menus only), Ones with two players (only a setup check that would refuse the match
# changes; each game makes that check itself), 32 clubs in Classic Franchise and Season (offline mode creation only),
# the Franchise daily count guard (offline Franchise days; only a count that would loop forever changes), the trade
# screen's state guard and the draft board's team guard (offline Franchise menus; only a lookup that would crash
# changes)
# and the server's name (one lobby is one server, whatever name or address
# the app was given).
LOCAL_ONLY_TITLES = (RES1440_TITLE, RES720_TITLE, RES2160_TITLE, RES2880_TITLE, RES4320_TITLE, COMPUTE_OFF_TITLE,
                     REPLAYS60_TITLE, BAP32_TITLE, THREES_REWARDS_TITLE, WOC_UNLOCK_TITLE, ONES_TWO_TITLE,
                     CLASSIC32_TITLE, DAILY_COUNT_TITLE, TRADE_STATE_TITLE, DRAFT_TEAM_TITLE)
# Local blocks a lobby match leaves out (matchsetup.local_blocks), so every app-lobby match plays without them: Compute
# off is offline only until a pair run shows two games with and without it stay in step (owner 2026-11-23). Open
# matchmaking from the game's own menus pairs on the base version only, so there a game Played with it keeps it.
OFFLINE_ONLY_TITLES = (COMPUTE_OFF_TITLE,)
LOCAL_ONLY_LINES = (REDIRECTOR,) + NUCLEUS
# Blocks both games must have (they count in netplay_fingerprint) that each game carries itself: the lobby recipe leaves
# them out (the cross-vendor block alone is ~30 KB, near the server's 32 KiB per patch text) and the match patch takes
# them from the player's own file (matchsetup.shared_blocks). A player without the block then has another fingerprint.
SHARED_LOCAL_TITLES = (CROSSVENDOR_TITLE,)


def netplay_fingerprint(text):
    """What two games that play each other must share (the lobby's patch check, gamesetup.patch_fingerprint): a hash of
    the bytes every enabled block writes, without the LOCAL_ONLY ones. Line order, line ends and comments do not
    count. 20 hex characters (the whole-file hash of 0.70.7 and earlier had 16, so the lobby can tell the two apart)."""
    skip = {a.upper() for a in LOCAL_ONLY_LINES}
    lines = sorted(f'{addr.upper()}={value}' for b in parse(text) if b['enabled'] and b['name'] not in LOCAL_ONLY_TITLES
                   for addr, value in b['lines'] if addr.upper() not in skip)
    return hashlib.sha256('\n'.join(lines).encode('ascii')).hexdigest()[:20]
