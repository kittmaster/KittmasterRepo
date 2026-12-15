"""Hidden dev mode: snapshot / restore the skin setup (2026-10-15).

Turned on by clicking the version row (802) in Skin settings > Advanced 7 times; sets Skin bool
Madnox.DevMode. Snapshots let you run the setup wizard (or anything else) and put everything back.

    action=dev&cmd=snapshot[&label=...]   save skin settings + Skin Shortcuts menus/widgets + add-on list
    action=dev&cmd=restore                pick a snapshot and apply it (one reload)
    action=dev&cmd=simulate               "Test first run": snapshot, then the wizard as a first run (real changes)
    action=dev&cmd=ask                    after a dev wizard run (Home onload): Keep these changes, or restore
    action=dev&cmd=delete                 remove snapshots
    action=dev&cmd=toggle                 flip dev mode (called by row 802 on the 7th click)
    action=dev&cmd=tap                    old script-side counter, kept for kodi_cmd tests

Restore applies skin settings through Skin.SetBool / SetString / Reset builtins instead of copying
settings.xml back: Kodi keeps skin settings in memory and saves them itself, so a copied file can be
overwritten. Settings that exist now but not in the snapshot are reset.
"""
import json
import os
import shutil
import time
import xml.etree.ElementTree as ET

import xbmc
import xbmcgui
import xbmcvfs

LOG = "[Madnox Dev]"
HEADING = "Madnox dev"
SKIN_SETTINGS = "special://profile/addon_data/skin.madnox/settings.xml"
SS_DIR = "special://profile/addon_data/script.skinshortcuts/"
SS_FILES = ("skin.madnox.userdata.json", "skin.madnox.hash", "skin.madnox.hashes")
SNAP_DIR = "special://profile/addon_data/script.skin.madnox/dev_snapshots/"


def _log(msg, level=xbmc.LOGINFO):
    xbmc.log(f"{LOG} {msg}", level)


def _p(special):
    return xbmcvfs.translatePath(special)


def _installed_addons():
    q = {"jsonrpc": "2.0", "id": 1, "method": "Addons.GetAddons", "params": {"installed": True}}
    try:
        res = json.loads(xbmc.executeJSONRPC(json.dumps(q)))
        return sorted(a["addonid"] for a in res.get("result", {}).get("addons", []))
    except (ValueError, KeyError):
        return []


def _read_settings(path):
    """{id: (type, value)} from a skin settings.xml."""
    out = {}
    try:
        for s in ET.parse(path).getroot().findall("setting"):
            sid = s.get("id")
            if sid:
                out[sid] = (s.get("type", "bool"), s.text or "")
    except (ET.ParseError, OSError) as e:
        _log(f"could not read {path}: {e}", xbmc.LOGERROR)
    return out


def snapshot(label=""):
    """Save a snapshot; returns its folder name (or None)."""
    name = time.strftime("%Y-%m-%d_%H-%M-%S")
    dest = os.path.join(_p(SNAP_DIR), name)
    try:
        os.makedirs(os.path.join(dest, "skinshortcuts"), exist_ok=True)
        shutil.copyfile(_p(SKIN_SETTINGS), os.path.join(dest, "skin_settings.xml"))
        for f in SS_FILES:
            src = os.path.join(_p(SS_DIR), f)
            if os.path.isfile(src):
                shutil.copyfile(src, os.path.join(dest, "skinshortcuts", f))
        with open(os.path.join(dest, "info.json"), "w", encoding="utf-8") as fh:
            json.dump({"label": label or "manual", "time": name, "addons": _installed_addons()}, fh, indent=1)
    except OSError as e:
        _log(f"snapshot failed: {e}", xbmc.LOGERROR)
        xbmcgui.Dialog().notification(HEADING, "Snapshot failed, see the log", xbmcgui.NOTIFICATION_ERROR)
        return None
    _log(f"snapshot {name} ({label})")
    return name


def _list():
    root = _p(SNAP_DIR)
    if not os.path.isdir(root):
        return []
    items = []
    for name in sorted(os.listdir(root), reverse=True):
        info = {}
        try:
            with open(os.path.join(root, name, "info.json"), encoding="utf-8") as fh:
                info = json.load(fh)
        except (OSError, ValueError):
            pass
        items.append((name, info))
    return items


def _pick(title):
    items = _list()
    if not items:
        xbmcgui.Dialog().ok(HEADING, "No snapshots yet.")
        return None
    labels = [f"{n.replace('_', '  ')}   [COLOR FF999999]{i.get('label', '')}[/COLOR]" for n, i in items]
    idx = xbmcgui.Dialog().select(title, labels)
    return items[idx] if idx >= 0 else None


def _esc(value):
    """Quote a builtin parameter when it holds a comma, bracket or quote."""
    if any(c in value for c in ',()"'):
        return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'
    return value


def apply_settings(snap):
    """Apply {id: (type, value)} as live skin settings; settings that exist now but not in snap are reset.
    Used by restore() and the Preset Manager. Builtins only, so it behaves the same on every platform."""
    now = _read_settings(_p(SKIN_SETTINGS))
    snap_ids = {k.lower() for k in snap}
    for sid in now:
        if sid.lower() not in snap_ids:
            xbmc.executebuiltin(f"Skin.Reset({sid})")
    for sid, (stype, value) in snap.items():
        if stype == "bool":
            xbmc.executebuiltin(f"Skin.SetBool({sid})" if value == "true" else f"Skin.Reset({sid})")
        elif value == "":
            xbmc.executebuiltin(f"Skin.Reset({sid})")
        else:
            xbmc.executebuiltin(f"Skin.SetString({sid},{_esc(value)})")
    return len(set(k.lower() for k in now) - snap_ids)


def restore(name=None, confirm=True):
    if name is None:
        picked = _pick("Restore snapshot")
        if not picked:
            return
        name, info = picked
    else:
        info = {}
    folder = os.path.join(_p(SNAP_DIR), name)
    if confirm and not xbmcgui.Dialog().yesno(HEADING, f"Restore the snapshot from {name.replace('_', ' ')}?[CR][CR]"
                                           "Skin settings, menus and widgets go back to that point. The skin reloads."):
        return

    snap = _read_settings(os.path.join(folder, "skin_settings.xml"))
    if not snap:
        xbmcgui.Dialog().ok(HEADING, "This snapshot has no readable skin settings. Nothing changed.")
        return
    apply_settings(snap)
    _log(f"restored {len(snap)} skin settings from {name}")

    # Menus + widgets: put the files back (and remove ones the snapshot didn't have), then rebuild
    rebuilt = False
    for f in SS_FILES:
        src = os.path.join(folder, "skinshortcuts", f)
        dst = os.path.join(_p(SS_DIR), f)
        try:
            if os.path.isfile(src):
                shutil.copyfile(src, dst)
                rebuilt = True
            elif os.path.isfile(dst):
                os.remove(dst)
                rebuilt = True
        except OSError as e:
            _log(f"could not restore {f}: {e}", xbmc.LOGERROR)

    # Add-ons installed since the snapshot (extras are installed disabled, so keeping them is harmless)
    if not info:
        try:
            with open(os.path.join(folder, "info.json"), encoding="utf-8") as fh:
                info = json.load(fh)
        except (OSError, ValueError):
            info = {}
    before = set(info.get("addons", []))
    new = [a for a in _installed_addons() if before and a not in before]
    if new:
        _log(f"add-ons installed since the snapshot: {new}")
        xbmcgui.Dialog().ok(HEADING, "Installed since this snapshot (left in place, uninstall them in "
                                     "Add-ons if you want them gone):[CR]" + ", ".join(new))

    if rebuilt and xbmc.getCondVisibility("System.HasAddon(script.skinshortcuts)"):
        xbmc.executebuiltin("RunScript(script.skinshortcuts,type=buildxml&force=true)")
        xbmc.sleep(1500)
    xbmc.executebuiltin("Dialog.Close(all,true)")
    xbmc.executebuiltin("ReloadSkin()")


def ask():
    """After a dev-mode wizard run: keep what the wizard applied, or put the snapshot back."""
    win = xbmcgui.Window(10000)
    name = win.getProperty("Madnox.DevAskRestore")
    win.clearProperty("Madnox.DevAskRestore")
    if not name or not os.path.isdir(os.path.join(_p(SNAP_DIR), name)):
        return
    # yes = Restore: a dismissed / auto-closed dialog returns False, which must mean Keep (never undo unasked)
    undo = xbmcgui.Dialog().yesno(HEADING, "The setup wizard's changes are applied.[CR][CR]"
                                           f"Keep them, or restore the snapshot from {name.replace('_', ' ')}?",
                                  nolabel="Keep", yeslabel="Restore")
    if undo:
        restore(name, confirm=False)
    else:
        _log(f"kept wizard changes (snapshot {name} still available)")


def delete():
    items = _list()
    if not items:
        xbmcgui.Dialog().ok(HEADING, "No snapshots yet.")
        return
    labels = [f"{n.replace('_', '  ')}   [COLOR FF999999]{i.get('label', '')}[/COLOR]" for n, i in items]
    picks = xbmcgui.Dialog().multiselect("Delete snapshots", labels)
    for idx in picks or []:
        shutil.rmtree(os.path.join(_p(SNAP_DIR), items[idx][0]), ignore_errors=True)
    if picks:
        xbmcgui.Dialog().notification(HEADING, f"{len(picks)} snapshot(s) deleted")


TAPS = 7
TAP_GAP = 3.0  # seconds allowed between taps


def tap():
    """Version row (802) onclick: TAPS clicks in a row, each within TAP_GAP seconds, toggles dev mode."""
    win = xbmcgui.Window(10000)
    now = time.time()
    try:
        count, last = win.getProperty("Madnox.DevTaps").split("|")
        count, last = int(count), float(last)
    except ValueError:
        count, last = 0, 0.0
    count = count + 1 if now - last <= TAP_GAP else 1
    if count < TAPS:
        win.setProperty("Madnox.DevTaps", f"{count}|{now}")
        return
    win.clearProperty("Madnox.DevTaps")
    toggle()


def toggle():
    """Flip dev mode. The 7-click count lives in the skin (row 802 + DevTapNextVar, Includes_Settings.xml)."""
    on = not xbmc.getCondVisibility("Skin.HasSetting(Madnox.DevMode)")
    xbmc.executebuiltin("Skin.SetBool(Madnox.DevMode)" if on else "Skin.Reset(Madnox.DevMode)")
    xbmcgui.Dialog().notification(HEADING, "Dev mode on" if on else "Dev mode off")
    _log(f"dev mode {'on' if on else 'off'}")


def run(params=None):
    params = params or {}
    if params.get("cmd") == "toggle":
        toggle()
        return
    if params.get("cmd") == "tap":
        tap()
        return
    if not xbmc.getCondVisibility("Skin.HasSetting(Madnox.DevMode)"):
        _log("dev mode is off, ignoring", xbmc.LOGWARNING)
        return
    cmd = params.get("cmd", "")
    if cmd == "snapshot":
        label = params.get("label")
        if label is None:
            kb = xbmc.Keyboard("", "Snapshot label (optional)")
            kb.doModal()
            if not kb.isConfirmed():
                return
            label = kb.getText().strip()
        if snapshot(label):
            xbmcgui.Dialog().notification(HEADING, "Snapshot saved")
    elif cmd == "restore":
        restore(params.get("name"))
    elif cmd == "simulate":
        snap = snapshot("before first-run test")
        if snap:
            xbmc.executebuiltin("Dialog.Close(all,true)")
            xbmc.executebuiltin(f"RunScript(script.skin.madnox,action=setup_wizard,cmd=open,first=1,snap={snap})")
    elif cmd == "delete":
        delete()
    elif cmd == "ask":
        ask()
