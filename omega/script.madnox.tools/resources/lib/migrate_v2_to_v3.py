"""Restore a user's Omega-era (skinshortcuts v2) menus and widgets into skinshortcuts v3 (Piers).

script.skinshortcuts 3.x does not import v2 data: an Omega user who updates to Piers keeps their
old files in addon_data/script.skinshortcuts but sees the skin defaults. This rebuilds the v3
skin.madnox.userdata.json from those v2 files using migrate_core (a vendored copy of the desktop
Madnox Migrator engine -- keep the two files identical).

Modes:
  action=migrate_v2            Skin settings > Advanced button. Always explains what it found.
  action=migrate_v2,mode=auto  Home.xml first-run hook. Silent unless v2 data exists AND the user
                               has no v3 customisations yet; asks once, never nags again.
"""
import json
import os
import shutil
import time

import xbmc
import xbmcgui
import xbmcvfs

from resources.lib import migrate_core
from resources.lib.texts import T

LOG_PREFIX = "migrate_v2"
DONE_FLAG = "Madnox_V2Menus_Checked"
BUSY = "Madnox.V2MenusBusy"
HEADING = "Madnox"

_SS_DIR = "special://profile/addon_data/script.skinshortcuts/"
_USERDATA = "skin.madnox.userdata.json"
_REPORT = "special://profile/addon_data/script.madnox.tools/v2_migration_report.txt"


def _log(msg, level=xbmc.LOGINFO):
    xbmc.log(f"{LOG_PREFIX}: {msg}", level)


def _has_v3_customisations(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return False
    return any(m.get("items") or m.get("removed") for m in data.get("menus", {}).values())


def _write_report(result, path):
    lines = ["Madnox skin shortcuts v2 -> v3 migration report",
             time.strftime("%Y-%m-%d %H:%M:%S"),
             "summary: " + json.dumps(result.summary), ""]

    def walk(node, depth):
        mark = {"ok": "OK  ", "warn": "WARN", "error": "ERR "}[node.status]
        lines.append(f"{'  ' * depth}[{mark}] {node.kind} {node.name}"
                     + (f" -- {node.reason}" if node.reason else ""))
        for child in node.children:
            walk(child, depth + 1)

    for child in result.tree.children:
        walk(child, 0)
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    except OSError as e:
        _log(f"could not write report: {e}", xbmc.LOGWARNING)


def offer_available():
    """True when the auto first-run hook would offer a restore (Omega menus present, no v3 edits yet).
    Used by the setup wizard to decide whether to show its Menus step."""
    ss_dir = xbmcvfs.translatePath(_SS_DIR)
    if not os.path.isfile(os.path.join(ss_dir, "skin.madnox-mainmenu.DATA.xml")):
        return False
    return not _has_v3_customisations(os.path.join(ss_dir, _USERDATA))


def run(params=None):
    # check_widgets waits on this property, so its question never opens on top of this one
    home = xbmcgui.Window(10000)
    home.setProperty(BUSY, "1")
    try:
        _run(params)
    finally:
        home.clearProperty(BUSY)


def _run(params=None):
    params = params or {}
    auto = params.get("mode", "").lower() == "auto"
    # Setup wizard: the user already chose "Restore them" there
    confirmed = params.get("confirmed") == "1"
    dialog = xbmcgui.Dialog()

    ss_dir = xbmcvfs.translatePath(_SS_DIR)
    props = os.path.join(ss_dir, "skin.madnox.properties")
    main_data = os.path.join(ss_dir, "skin.madnox-mainmenu.DATA.xml")
    userdata = os.path.join(ss_dir, _USERDATA)
    widgets_xml = xbmcvfs.translatePath("special://skin/shortcuts/widgets.xml")

    if auto:
        # First-run hook: decide once per profile, then stay quiet.
        xbmc.executebuiltin(f"Skin.SetBool({DONE_FLAG})")
        if not os.path.isfile(main_data):
            _log("no v2 data in this profile -- nothing to offer")
            return
        if _has_v3_customisations(userdata):
            _log("v3 customisations already present -- not offering the v2 restore")
            return

    if not os.path.isfile(main_data):
        dialog.ok(HEADING, T(32456))
        return
    if not os.path.isfile(widgets_xml):
        _log("shortcuts/widgets.xml is missing from the skin", xbmc.LOGERROR)
        dialog.ok(HEADING, f"{T(32457)}[CR]widgets.xml")
        return

    try:
        result = migrate_core.migrate(props, ss_dir, widgets_xml)
    except Exception as e:  # noqa: BLE001 -- show the user something instead of a silent script error
        _log(f"migration failed: {e}", xbmc.LOGERROR)
        dialog.ok(HEADING, f"{T(32457)}[CR]{e}")
        return

    s = result.summary
    menus = result.userdata.get("menus", {})
    if not menus:
        dialog.ok(HEADING, T(32456))
        return

    # Kodi's dialog shows about five short lines; anything longer scrolls and the start is missed
    question = f"{T(32450, s['items'], s['widgets'])}[CR]{T(32451)}"
    if auto:
        question += f"[CR]{T(32452)}"
    if not confirmed and not dialog.yesno(HEADING, question):
        return

    if os.path.isfile(userdata):
        bak = f"{userdata}.pre-v2-restore-{time.strftime('%Y%m%d-%H%M%S')}.bak"
        try:
            shutil.copy2(userdata, bak)
            _log(f"backed up current userdata to {bak}")
        except OSError as e:
            _log(f"backup failed: {e}", xbmc.LOGERROR)
            dialog.ok(HEADING, T(32458))
            return

    try:
        with open(userdata, "w", encoding="utf-8") as fh:
            json.dump(result.userdata, fh, indent=2, ensure_ascii=False)
    except OSError as e:
        _log(f"write failed: {e}", xbmc.LOGERROR)
        dialog.ok(HEADING, T(32459))
        return

    report = xbmcvfs.translatePath(_REPORT)
    _write_report(result, report)
    _log(f"restored v2 menus: {s} (report: {report})")

    # force: the hash check would also catch the new file, but be explicit. The build reloads the skin.
    xbmc.executebuiltin("RunScript(script.skinshortcuts,type=buildxml&force=true)")

    # Only real losses are worth a line here: the amber notes are leftovers and stay in the report
    msg = f"{T(32453)}:[CR]{T(32454, s['items'], s['widgets'])}"
    if s.get("red"):
        msg += f"[CR]{T(32455, s['red'], 'v2_migration_report.txt')}"
    dialog.ok(HEADING, msg)
