"""The Settings sheet of the roster workbook (1.02 X; docs/notes/spreadsheets.md, "Settings rows: inventory").

One row per option the app edits outside the roster: the emulator's Game settings (Setup), the Patch switches and the
plain app prefs (save name, strategy hidden, multiplayer press, HUD and link). A section of sheets_ctl with SESSION False:
it is read only with the Settings tick on (opts['settings']).

- tables: the export (under the lock), values read through the same views the screens show.
- plan: checks only. Each changed row is coerced (emusettings.coerce), checked against the locks, NHL 19 running, Patch's
  own reasons and the download guard. No setter is called.
- apply: the screens' own setters. The game rows go in one emu_settings_save (one backup per save, five kept), the Patch
  rows through patch_option, the prefs through their setters.
- take_back: the same setters with the old values.
Nothing here imports sheets_ctl.
"""
from overtime_core import overlay, sheets as S

from . import emusettings as E, patch_ctl as P

NAME = 'settings'
SESSION = False
SHEET = 'Settings'
HEAD = ['Option', 'Value', 'Allowed', 'Where']
NOTE_NOT_IMPORTED = 'Settings rows were not imported: tick Settings to import them.'
RUNNING = 'close NHL 19 first'
DOWNLOAD = 'switch it on in Patch: it downloads'
EMU_SCREEN = 'Setup, Boost performance, Game settings'

# Option ids that are never in the file or never imported, with the reason a row that names them is refused.
NEVER = {
    'GPU.dlss_nr_dll': 'a file path',
    'Network.shad_net_enabled': 'the ShadNet sign-in',
    'Network.shadnet_server': 'the server URL',
    'Network.shadnet_webapi_server': 'the server URL',
    'App.multiplayer_name': 'the multiplayer name',
    'App.multiplayer_url': 'the server URL',
    'App.multiplayer_reports': 'the reports consent',
    'App.multiplayer_shadnet': 'the sign-in',
    'App.roster': 'roster ids',
    'App.game_dir': 'a file path',
    'App.save_dir': 'a file path',
    'App.users': 'users.json',
    'Emulator.config': 'a raw config file',
}

# The app prefs: id, label, who (the screen's name), where (the screen), allowed; getter and setter below.
PREFS = (
    ('App.save_name', 'Save name', 'Save', 'Save tab, save name', 'text, up to 64 characters'),
    ('App.strategy_hidden', 'Show hidden strategy values', 'Strategy', 'Strategy tab, show the values the game menu does not show', 'on or off'),
    ('App.multiplayer_press', 'Press title', 'Multiplayer', 'Multiplayer tab, press title', 'on or off'),
    ('App.multiplayer_hud', 'Card and chat over the game', 'Multiplayer', 'Multiplayer tab, card and chat over the game', 'on or off'),
    ('App.multiplayer_link', 'Connection readout', 'Multiplayer', 'Multiplayer tab, connection readout', 'on or off'),
    ('App.multiplayer_live', 'Share my online games live', 'Multiplayer', 'Multiplayer tab, share my online games live', 'on or off'),
)
PREF_GET = {
    'App.save_name': lambda c: c.save_name_text,
    'App.strategy_hidden': lambda c: bool(c.prefs.get('strategy_hidden')),
    'App.multiplayer_press': lambda c: c.parts['multiplayer'].press_title,
    'App.multiplayer_hud': lambda c: c.parts['multiplayer'].show_hud,
    'App.multiplayer_link': lambda c: c.parts['multiplayer'].show_link,
    'App.multiplayer_live': lambda c: c.parts['multiplayer'].share_live,
}
PREF_SET = {
    'App.save_name': lambda c, v: c.parts['save'].save_name(v),
    'App.strategy_hidden': lambda c, v: c.parts['strategy'].strategy_show_hidden(v),
    'App.multiplayer_press': lambda c, v: c.parts['multiplayer'].set_press(v),
    'App.multiplayer_hud': lambda c, v: c.parts['multiplayer'].set_hud(v),
    'App.multiplayer_link': lambda c, v: c.parts['multiplayer'].set_link(v),
    'App.multiplayer_live': lambda c, v: c.parts['multiplayer'].set_live(v),
}


# --- the rows ----------------------------------------------------------------------------------------------------------
def _choice(o):
    value, label = str(o['value']), str(o['label'])
    return value if value == label else f'{o["value"]} ({o["label"]})'


def _emu_allowed(f):
    kind = f['kind']
    if kind == 'check':
        return 'on or off'
    if kind == 'select':
        text = 'one of: ' + ', '.join(_choice(o) for o in f['options'])
        if len(text) <= 200:
            return text
        values = [o['value'] for o in f['options']]     # a long list (the languages): its range, not its names
        return f'one of {len(values)} numbers, {values[0]} to {values[-1]} (the names are in Setup)'
    if kind in ('number', 'slider'):
        return f'a number from {f.get("min", 0)} to {f.get("max", f.get("min", 0))}'
    if kind == 'text':
        return f'text, up to {E.MAX_TEXT} characters'
    if kind == 'device':
        return "a device name from this PC's list, or text"
    return "a graphics card number from -1 to 63 (this PC's list)"


def _emu_rows():
    out = []
    for f in E.FIELDS:
        if f['id'] in NEVER:
            continue
        export_only = None
        if f['kind'] == 'device':
            export_only = "this PC's device list; a picked device is left blank"
        elif f['kind'] == 'gpu':
            export_only = "this PC's GPU list"
        elif f.get('lock'):
            export_only = 'Overtime sets it'
        allowed = _emu_allowed(f)
        out.append({'id': f['id'], 'kind': 'emu', 'field': f, 'label': f['label'], 'who': 'Game settings',
                    'where': f"{EMU_SCREEN}, {f['tab']} tab", 'export_only': export_only,
                    'allowed': f'read only: {export_only}; {allowed}' if export_only else allowed})
    return out


def _patch_rows():
    titles = {k: t for k, t, _s, _i in P.LAYERS}
    group = {k: title for _k, title, _sub, keys, _main in P.GROUPS for k in keys}
    out = []
    for key in (*P.KEYS, *P.EXTRA_KEYS):
        download = key in P.ASSET_PACKS
        allowed = 'on or off' + (' (on downloads its pack)' if download else '')
        out.append({'id': f'Patch.{key}', 'kind': 'patch', 'key': key, 'label': titles.get(key, key),
                    'who': 'Patch', 'where': f'Patch tab, {group.get(key, "Updated assets")}',
                    'export_only': None, 'allowed': allowed, 'download': download})
    return out


def _pref_rows():
    return [{'id': pid, 'kind': 'pref', 'label': label, 'who': who, 'where': where, 'export_only': None,
             'allowed': allowed} for pid, label, who, where, allowed in PREFS]


def _rows():
    return [*_emu_rows(), *_patch_rows(), *_pref_rows()]


def _current(ctl, rows):
    """{option id: the value now} for the rows this PC can show. A game row is None when NHL 19 is not found."""
    game = ctl.parts['setup'].emu_settings()
    fields = {} if 'error' in game else {f['id']: f['value'] for f in game['fields']}
    patch = dict(ctl.patch_want)
    out = {}
    for r in rows:
        if r['kind'] == 'emu':
            out[r['id']] = fields.get(r['id'])
        elif r['kind'] == 'patch':
            out[r['id']] = bool(patch.get(r['key']))
        else:
            out[r['id']] = PREF_GET[r['id']](ctl)
    return out


def _cell(v):
    """A switch is written as on or off (the same in xlsx and CSV; _bool reads both words and 1 or 0)."""
    if isinstance(v, bool):
        return 'on' if v else 'off'
    return v


def _out(r, v):
    """The value written into the file. Files are shared: a picked audio device's name can carry its owner's name, so
    only the default device is written (a blank cell changes nothing on import)."""
    if r['kind'] == 'emu' and r['field']['kind'] == 'device' and v != E.DEFAULT_DEVICE:
        return None
    return _cell(v)


def tables(ctl, s, clock):
    rows = _rows()
    now = _current(ctl, rows)
    body = [[r['id'], _out(r, now[r['id']]), r['allowed'], r['where']] for r in rows
            if now[r['id']] is not None or r['kind'] != 'emu']
    return [S.Table(SHEET, HEAD, body)]


# --- reading a cell ----------------------------------------------------------------------------------------------------
def _blank(v):
    return v is None or (isinstance(v, str) and not v.strip())


def _whole(v):
    """A spreadsheet number that is a whole number is an int (a select's value 1 reads as 1.0)."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def _bool(v, label):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and v in (0, 1):
        return bool(v)
    if isinstance(v, str):
        word = v.strip().lower()
        if word in ('on', 'yes', 'true', '1'):
            return True
        if word in ('off', 'no', 'false', '0'):
            return False
    raise E.SettingsError(f'{label}: on or off')


def _emu_value(f, raw, resolution):
    v = _whole(raw)
    kind = f['kind']
    if kind == 'check':
        v = _bool(v, f['label'])
    elif kind in ('number', 'slider') and isinstance(v, str):
        try:
            v = _whole(S.as_float(v))       # '5,5' from a Slovak Excel's CSV reads as 5.5
        except S.SheetError:
            raise E.SettingsError(f"{f['label']}: a number") from None
    elif kind in ('text', 'device') and not isinstance(v, str):
        v = str(v)
    return E.coerce(f, v, resolution)


def _parse(row, raw, ctl):
    """The value a cell means for its row (the same checks the screens make), or raises SettingsError."""
    if row['kind'] == 'emu':
        return _emu_value(row['field'], raw, ctl.parts['setup'].resolution)
    if row['kind'] == 'patch':
        return _bool(raw, row['label'])
    if row['id'] == 'App.save_name':
        text = str(_whole(raw)).strip()
        if not text or len(text) > 64:
            raise E.SettingsError(f"{row['label']}: text up to 64 characters")
        return text
    return _bool(raw, row['label'])


def _show(v):
    if isinstance(v, bool):
        return 'on' if v else 'off'
    return '' if v is None else str(v)


def _needs_download(ctl, key):
    """Switching this asset on would download a pack (not here), or start the chain of other packs still to fetch."""
    found = P.packs_here(P.cache_dir())
    if any(name not in found for name in P.ASSET_PACKS.get(key, ())):
        return True
    return bool(ctl.parts['setup']._extras_wanted())


# --- preview -------------------------------------------------------------------------------------------------------------
def plan(ctl, s, clock, book, opts):
    """Checks the Settings sheet (no writes, no setter). Only with the tick on are the changed rows refused or listed;
    with it off the sheet is only noted when it has a changed row."""
    out = {'items': [], 'refused': [], 'notes': []}
    sheet = (book or {}).get(SHEET)
    if not sheet:
        return out
    head = [str(h or '').strip().lower() for h in sheet[0]]
    if 'option' not in head or 'value' not in head:
        out['refused'].append({'sheet': SHEET, 'row': 1, 'column': 'Option',
                               'text': 'the Settings sheet has no Option and Value columns'})
        return out
    i_opt, i_val = head.index('option'), head.index('value')
    tick = bool(opts.get('settings'))
    rows = _rows()
    by_id = {r['id']: r for r in rows}
    now = _current(ctl, rows)
    running = None
    seen, changed_any = set(), False
    patch_cands = []
    for n, row in enumerate(sheet[1:], start=2):
        opt_cell = row[i_opt] if i_opt < len(row) else None
        raw = row[i_val] if i_val < len(row) else None
        opt = '' if opt_cell is None else str(opt_cell).strip()
        if not opt or _blank(raw):
            continue
        if opt in seen:
            if tick:
                out['refused'].append({'sheet': SHEET, 'row': n, 'column': 'Option',
                                       'text': f'{opt}: listed more than once'})
            changed_any = True
            continue
        seen.add(opt)
        spec = by_id.get(opt)
        if spec is None:
            changed_any = True
            if tick:
                why = f'never imported: {NEVER[opt]}' if opt in NEVER else 'not a Settings option'
                out['refused'].append({'sheet': SHEET, 'row': n, 'column': 'Option', 'text': f'{opt}: {why}'})
            continue
        if spec['kind'] == 'emu' and now[opt] is None:
            changed_any = True
            if tick:
                out['refused'].append({'sheet': SHEET, 'row': n, 'column': 'Value',
                                       'text': f"{spec['label']}: find NHL 19 in Setup first"})
            continue
        err, new = None, None
        try:
            new = _parse(spec, raw, ctl)
        except E.SettingsError as e:
            err = str(e)
        if err is None and new == now[opt]:
            continue
        changed_any = True
        if not tick:
            continue
        if running is None:
            running = overlay.emulator_running()
        if spec['export_only']:
            text = f"{spec['label']}: read only ({spec['export_only']})"
        elif running:
            text = f"{spec['label']}: {RUNNING}"
        elif err is not None:
            text = err
        elif spec['kind'] == 'emu' and opt in E.locks():
            text = f"{spec['label']}: set by Overtime"
        elif spec['kind'] == 'patch':
            patch_cands.append((n, spec, new))
            continue
        else:
            out['items'].append(_item(spec, n, now[opt], new))
            continue
        out['refused'].append({'sheet': SHEET, 'row': n, 'column': 'Value', 'text': text})
    # the Patch switches together: a switch's reason may depend on another one in the same import (chel needs menus)
    if patch_cands:
        want = dict(ctl.patch_want)
        for _n, spec, new in patch_cands:
            want[spec['key']] = new
        found = P.packs_here(P.cache_dir())
        for n, spec, new in patch_cands:
            key = spec['key']
            if new and spec['download'] and _needs_download(ctl, key):
                reason = DOWNLOAD
            else:
                reason = P.why(want, key, found) if new else None
            if reason:
                out['refused'].append({'sheet': SHEET, 'row': n, 'column': 'Value',
                                       'text': f"{spec['label']}: {reason}"})
            else:
                out['items'].append(_item(spec, n, now[spec['id']], new))
    out['items'].sort(key=lambda it: it['row'])     # the list reads in the sheet's order
    if changed_any and not tick:
        out['notes'].append(NOTE_NOT_IMPORTED)
    return out


def _item(spec, n, old, new):
    return {'who': spec['who'], 'words': [f"{spec['label']}: {_show(old)} -> {_show(new)}"], 'sheet': SHEET,
            'row': n, 'option': spec['id'], 'label': spec['label'], 'kind': spec['kind'], 'old': old, 'new': new}


# --- apply and take back -------------------------------------------------------------------------------------------------
def _done(it):
    return {'who': it['who'], 'words': list(it['words']), 'sheet': SHEET, 'row': it['row']}


def _failed(it, text):
    return {'sheet': SHEET, 'row': it['row'], 'column': 'Value', 'text': text}


def apply(ctl, items):
    """The changes for real, through the screens' setters. Returns (done, failed, undo): undo is [(option, old)]."""
    done, failed, undo = [], [], []
    game = [it for it in items if it['kind'] == 'emu']
    if game:
        try:
            out = ctl.parts['setup'].emu_settings_save({it['option']: it['new'] for it in game})
        except Exception as err:        # nothing saved: the save writes the config in one piece
            out = {'error': f'not saved ({err})'}
        if 'error' in out:
            failed += [_failed(it, out['error']) for it in game]
        else:
            for it in game:
                done.append(_done(it))
                undo.append((it['option'], it['old']))
    for it in items:
        if it['kind'] == 'emu':
            continue
        err = None
        if it['kind'] == 'patch':
            key = it['option'].split('.', 1)[1]
            if it['new'] and key in P.ASSET_PACKS and _needs_download(ctl, key):
                failed.append(_failed(it, f"{it['label']}: {DOWNLOAD}"))
                continue
            was = {k: bool(v) for k, v in ctl.patch_want.items()}
            try:
                ctl.parts['patch'].patch_option(key, it['new'])
            except Exception as e:
                err = e
            now = {k: bool(v) for k, v in ctl.patch_want.items()}
            # every switch the call changed (it can switch others with the asked one), for Take back
            undo += [(f'Patch.{k}', was.get(k, False)) for k in sorted(set(was) | set(now))
                     if was.get(k, False) != now.get(k, False)]
            ok = err is None and now.get(key, False) == bool(it['new'])
        else:
            try:
                PREF_SET[it['option']](ctl, it['new'])
            except Exception as e:
                err = e
            ok = err is None and PREF_GET[it['option']](ctl) == it['new']
        if err is not None:
            failed.append(_failed(it, f"{it['label']}: not changed ({err})"))
            if it['kind'] != 'patch' and PREF_GET[it['option']](ctl) != it['old']:
                undo.append((it['option'], it['old']))      # it changed before the setter raised
        elif ok:
            done.append(_done(it))
            undo.append((it['option'], it['old']))
        else:
            failed.append(_failed(it, f"{it['label']}: not changed (see the message in the app)"))
    return done, failed, undo


def take_back(ctl, undo):
    """The old values back through the same setters. Returns the rows that could not go back (text)."""
    stuck = []
    by_id = {r['id']: r for r in _rows()}
    first = {}
    for opt, old in undo:               # an option changed twice goes back to its value before the import
        first.setdefault(opt, old)
    undo = list(first.items())
    game = {opt: old for opt, old in undo if opt in by_id and by_id[opt]['kind'] == 'emu'}
    if game:
        out = ctl.parts['setup'].emu_settings_save(game)
        if 'error' in out:
            stuck.append(out['error'])
    for opt, old in undo:
        row = by_id.get(opt) or {'kind': 'patch', 'key': opt.split('.', 1)[1], 'label': opt}   # a chained switch
        if row['kind'] == 'emu':
            continue
        if row['kind'] == 'patch':
            key = row['key']
            if old and key in P.ASSET_PACKS and _needs_download(ctl, key):
                stuck.append(f"{row['label']}: {DOWNLOAD}")
                continue
            ctl.parts['patch'].patch_option(key, old)
            if bool(ctl.patch_want.get(key)) != bool(old):
                stuck.append(f"{row['label']}: not put back")
        else:
            PREF_SET[opt](ctl, old)
            if PREF_GET[opt](ctl) != old:
                stuck.append(f"{row['label']}: not put back")
    return stuck
