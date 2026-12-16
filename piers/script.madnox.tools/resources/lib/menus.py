"""Skin Shortcuts menu files for the Madnox Skin Helper's presets and setup wizard (2026-12-16).

The Kodi repository asked that the helper (script.skin.madnox) never reads or writes Skin Shortcuts' saved menus
(MikeSiLVO, xbmc/repo-scripts#3034). Madnox Tools is published in KittmasterRepo only, so the menu side of these
features lives here and the helper calls it, with the wait flag, when Tools is enabled:

    action=menus&cmd=attach     add this skin's menu files to a saved preset ("menus" key)
    action=menus&cmd=restore    write a preset's menus back, then rebuild the menus
                                (both: the preset file's path in Home property Madnox.Tools.PresetFile)
    action=menus&cmd=probe                        for the setup wizard: Home properties
                                                  Madnox.Tools.HasOmegaMenus / Madnox.Tools.HasWidgets = 1 or 0

Preset files: {"format": "madnox-preset", ..., "menus": {"lane": "v3" | "v2", "files": {name: text}}}.
Hash files are left out and deleted on restore so the rebuild is forced. Menus only restore into the same lane:
v3 files in a v2 install would corrupt the menus.
"""
import json
import os
import re

import xbmc
import xbmcgui
import xbmcvfs

from resources.lib import lane

SS_DIR = 'special://profile/addon_data/script.skinshortcuts/'
USERDATA = SS_DIR + 'skin.madnox.userdata.json'
HOME = xbmcgui.Window(10000)


def _log(msg, level=xbmc.LOGINFO):
    xbmc.log(f'[Madnox Tools menus] {msg}', level)


def _lane():
    return 'v3' if lane.is_v3() else 'v2'


def _read_text(path):
    f = xbmcvfs.File(path)
    try:
        return f.read()
    finally:
        f.close()


def _write_text(path, text):
    f = xbmcvfs.File(path, 'w')
    try:
        return bool(f.write(text))
    finally:
        f.close()


def _is_menu_file(name):
    # A plain file name of this skin's menus only: no folders, no "..", so a shared preset can never write
    # outside the Skin Shortcuts folder (kodi-review 2026-12-16)
    return isinstance(name, str) and re.fullmatch(r'skin\.madnox[\w.\-]*\.(?:json|xml|properties)', name, re.I) is not None


def _menus_ok(menus):
    """True when every bundled menu file has a safe name and text content."""
    files = menus.get('files') if isinstance(menus, dict) else None
    return isinstance(files, dict) and all(_is_menu_file(f) and isinstance(t, str) for f, t in files.items())


def current():
    """{"lane", "files"} for this skin's Skin Shortcuts files, or None when there are none."""
    if not xbmcvfs.exists(SS_DIR):
        return None
    _dirs, files = xbmcvfs.listdir(SS_DIR)
    bundle = {f: _read_text(SS_DIR + f) for f in files if _is_menu_file(f)}
    return {'lane': _lane(), 'files': bundle} if bundle else None


def write_back(menus):
    """Write the bundled menu files back (removing ones the bundle lacks) and drop the hashes."""
    if not _menus_ok(menus):
        _log('menus not restored: a bundled menu file has an unsafe name')
        return False
    _dirs, files = xbmcvfs.listdir(SS_DIR) if xbmcvfs.exists(SS_DIR) else ([], [])
    hash_file = 'skin.madnox.hashes' if _lane() == 'v3' else 'skin.madnox.hash'  # each lane's own hash only
    for f in files:
        if (_is_menu_file(f) and f not in menus['files']) or f.lower() == hash_file:
            xbmcvfs.delete(SS_DIR + f)
    xbmcvfs.mkdirs(SS_DIR)
    ok = all(_write_text(SS_DIR + f, text) for f, text in menus['files'].items())
    _log(f"menus restored ({len(menus['files'])} files, ok={ok})")
    return ok


def _load_preset(path):
    try:
        data = json.loads(_read_text(path).lstrip('﻿'))
    except ValueError:
        return None
    return data if isinstance(data, dict) and data.get('format') == 'madnox-preset' else None


def attach(path):
    """Add the current menus to the preset at path (written by the helper a moment ago)."""
    data = _load_preset(path)
    menus = current()
    if data is None or not menus:
        _log(f"nothing attached to {path} ({'no menus' if data is not None else 'not a preset'})")
        return False
    data['menus'] = menus
    ok = _write_text(path, json.dumps(data, indent=1))
    _log(f"menus attached to {path} ({len(menus['files'])} files, ok={ok})")
    return ok


def restore(path):
    """Write the preset's menus back when they are from this lane, then force a rebuild."""
    data = _load_preset(path)
    menus = data.get('menus') if data else None
    if not isinstance(menus, dict):
        return False
    if menus.get('lane') != _lane():
        _log(f"menus in {path} are for the {menus.get('lane')} lane, not restored")
        return False
    if write_back(menus) and xbmc.getCondVisibility('System.HasAddon(script.skinshortcuts)'):
        xbmc.executebuiltin(lane.skinshortcuts_buildxml())
        return True
    return False


def probe():
    """What the setup wizard may offer: the Omega-menus restore (v3 only) and the default widgets."""
    from resources.lib import migrate_v2_to_v3
    is_v3 = lane.is_v3()
    HOME.setProperty('Madnox.Tools.HasOmegaMenus', '1' if is_v3 and migrate_v2_to_v3.offer_available() else '0')
    HOME.setProperty('Madnox.Tools.HasWidgets', '1' if os.path.isfile(xbmcvfs.translatePath(USERDATA)) else '0')


PATH_PROP = 'Madnox.Tools.PresetFile'


def run(params):
    cmd = params.get('cmd', '')
    # The helper passes the preset path in a Home property: a folder picked for Export may hold "=" or ","
    # which RunScript's argument list would split
    path = HOME.getProperty(PATH_PROP) or params.get('file', '')
    HOME.clearProperty(PATH_PROP)
    if cmd == 'probe':
        probe()
    elif cmd == 'attach' and path:
        attach(path)
    elif cmd == 'restore' and path:
        restore(path)
    else:
        _log(f'unknown or incomplete call: {params}', xbmc.LOGWARNING)
