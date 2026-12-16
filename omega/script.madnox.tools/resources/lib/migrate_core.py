# SPDX-License-Identifier: GPL-2.0-only
# v2_local_id(), v2_label_id() and the V2_NICE_NAMES table are adapted from Skin Shortcuts v2's DataFunctions
# (local(), get_label_id(), create_nice_name()): Copyright (C) 2013-2021 Skin Shortcuts (script.skinshortcuts),
# licensed GPL-2.0-only. Changes for Madnox: standalone functions with no Kodi imports, used to read v2 menu files.
"""
migrate_core.py -- pure v2 -> v3 skinshortcuts migration engine for skin.madnox.

No Qt, no Kodi imports. Deterministic and unit-testable. Three callers share this one file:
  - the desktop GUI (app.py),
  - the offline test harness (tests/),
  - the in-Kodi repair action in script.madnox.tools (a vendored copy of this file; keep them identical).

Inputs:
  - properties_path : .../script.skinshortcuts/skin.madnox.properties
                      (v2 JSON array of [group, labelID, key, value] quads)
  - data_xml_dir    : the script.skinshortcuts folder holding skin.madnox-<group>.DATA.xml
  - widgets_xml_path: skin.madnox/shortcuts/widgets.xml. Its folder (the v3 skin's shortcuts/) also
                      supplies menus.xml, backgrounds.xml, properties.xml and the v2 default
                      <name>.DATA.xml files the skin still ships (used to tell what the user changed).
  - po_resolver     : optional callable(token:str) -> str|None to resolve label tokens offline.

Output: Result(userdata=<v3 dict>, tree=<ReportNode>, summary=<counts dict>).

How v2 stored a menu (and therefore how this maps it):
  - Each item's id is its v2 *labelID*: the label's string number (or text), with a few known
    numbers renamed (342 -> movies, 20343 -> tvshows, 3 -> videos, 2 -> music, 20389 -> musicvideos).
    So the System item (label 13000) is "13000", Live TV ($SKIN[31173|..]) is "31173".
  - A main-menu item's submenu is the group named after that labelID: skin.madnox-13000.DATA.xml.
    v3 keys that submenu as "mainmenu/<item name>" (manager.submenu_key); a plain "system" or "13000"
    menu would be ignored or orphaned by v3.
  - Properties (.properties quads) are keyed [group, labelID]. A custom icon is the "thumb" property.
  - Group files not reachable from the main menu (or the shortcuts menu) are stale leftovers.

v3 userdata semantics honoured here (script.skinshortcuts 3.x userdata.py):
  - Items whose name is a skin default are overrides: only what the user changed (vs the v2 skin
    default the user started from) is written, so v3's own defaults (new labels, conditional
    actions, glyph icons) survive.
  - Anything else is a user item: is_new + label + actions + icon.
  - Default items the user had deleted go to the menu's "removed" list.
  - Backgrounds always carry the "background" key (the home screen tests it).
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

# ----------------------------------------------------------------------------- status
OK = "ok"
WARN = "warn"
ERROR = "error"

_RANK = {OK: 0, WARN: 1, ERROR: 2}


def worst(a: str, b: str) -> str:
    return a if _RANK[a] >= _RANK[b] else b


# v2 widget "kind" -> v3 widgetSource (per widgets.xml migration header)
SOURCE_MAP = {
    "tmdb": "addon",
    "addon": "addon",
    "library": "library",
    "info": "info",
    "favourites": "favourites",
    "pvr": "pvr",
}

# v3 fields that must never be null/empty once a widget exists, with their defaults.
WIDGET_DEFAULTS = {
    "widgetStyle": "medium",
    "widgetTarget": "videos",
}

# v2 create_nice_name(): localized label numbers v2 turned into fixed labelIDs.
V2_NICE_NAMES = {
    "3": "videos", "2": "music", "342": "movies", "20343": "tvshows", "32022": "livetv",
    "20389": "musicvideos", "10002": "pictures", "12600": "weather", "10001": "programs",
    "32032": "dvd", "10004": "settings", "32087": "radio",
}

# Item-level v2 keys handled explicitly (everything else is passed through only if the v3
# properties.xml schema knows it).
_HANDLED_ITEM_KEYS = {"background", "backgroundName", "backgroundPlaylist", "backgroundPlaylistName",
                      "icon", "thumb", "translatedPath"}
# v2 keys with no v3 meaning, dropped on purpose (anything else unmapped is reported as a warning):
#   translatedPath          v2's cached copy of the item action (the DATA <action> is used instead)
#   backgroundPlaylistName  duplicate of backgroundName
#   defaultID/group/list/hasSubmenu  v2 template-only build helpers, never user data
_DROPPED_ITEM_KEYS = {"translatedPath", "backgroundPlaylistName", "defaultID", "group", "list", "hasSubmenu"}
# Per-widget v2 keys _transform_widget maps (widgetName -> widgetLabel, widgetLabel bool -> widgetShowLabel).
_WIDGET_KEYS = {"widget", "widgetPath", "widgetType", "widgetTarget", "widgetName", "widgetLabel",
                "widgetLimit", "widgetStyle", "widgetArtwork", "widgetWatchedStatus", "widgetCaseVideo",
                "widgetCaseMusic", "widgetIcon"}


# ----------------------------------------------------------------------------- report model
@dataclass
class ReportNode:
    kind: str                       # 'root' | 'group' | 'item' | 'widget'
    name: str                       # display name (for groups: the v3 menu key)
    own_status: str = OK            # this node's intrinsic status (from its own flags)
    status: str = OK                # effective status = own_status combined with children (via bubble)
    reason: str = ""                # why warn/error (joined human text)
    v2: dict = field(default_factory=dict)   # source slice for the GUI left pane
    v3: dict = field(default_factory=dict)   # result slice for the GUI right pane (item: its properties)
    children: list["ReportNode"] = field(default_factory=list)
    entry: Optional[dict] = None             # item nodes: the whole v3 output item (label/actions/icon/...)

    def add(self, child: "ReportNode") -> "ReportNode":
        self.children.append(child)
        return child

    def flag(self, status: str, reason: str) -> None:
        self.own_status = worst(self.own_status, status)
        self.status = worst(self.status, status)
        if reason:
            self.reason = (self.reason + "; " + reason) if self.reason else reason

    def bubble(self) -> str:
        """Recompute effective status from own_status + children. Recomputes from scratch each
        call so statuses de-escalate correctly after a node is pruned (e.g. via GUI 'Remove')."""
        self.status = self.own_status
        for c in self.children:
            self.status = worst(self.status, c.bubble())
        return self.status


@dataclass
class Result:
    userdata: dict
    tree: ReportNode
    summary: dict


# ----------------------------------------------------------------------------- path normalisation
# v2 shipped its skin playlists under special://skin/extras/playlists/; v3 references the identical
# files from the resource.images.skin.madnox resource addon. Used for WIDGET paths so they match the
# widgets.xml catalog (named slug instead of a synthesized one).
_EXTRAS_PLAYLIST = "special://skin/extras/playlists/"
_RESOURCE_PLAYLIST = "special://home/addons/resource.images.skin.madnox/resources/playlists/"
_RESOURCE_ROOT = "special://home/addons/resource.images.skin.madnox/resources/"

# Older Madnox installs stored images under the skin or the script addon (ported from the old
# in-Kodi migrate_bgs.py FIX 4 / FIX 7): all now live in resource.images.skin.madnox.
_OLD_IMAGE_PREFIX = re.compile(
    r"^(?:special://skin/extras/|special://home/addons/(?:script|resource\.images)\.skin\.madnox/"
    r"resources/(?:extras/)?)(backgrounds|icons)/", re.IGNORECASE)
# .xsp under the script/resource addon -> special://skin/extras/ (migrate_bgs.py FIX 5)
_OLD_XSP_PREFIX = re.compile(
    r"special://home/addons/(?:script|resource\.images)\.skin\.madnox/resources/(?:extras/)?"
    r"(playlists/[^\s\"<>\[\],)]*?\.xsp)", re.IGNORECASE)
# raw Windows/POSIX absolute .xsp paths inside actions (migrate_bgs.py FIX 6)
_ABS_XSP = re.compile(
    r"(?:[A-Za-z]:[/\\][^\"<>]*?[/\\]skin\.madnox[/\\]extras[/\\]playlists[/\\]"
    r"|[A-Za-z]:[/\\][^\"<>]*?[/\\]script\.skin\.madnox[/\\]resources[/\\](?:extras[/\\])?playlists[/\\]"
    r"|/[^\"<>]*?/skin\.madnox/extras/playlists/"
    r"|/[^\"<>]*?/script\.skin\.madnox/resources/(?:extras/)?playlists/)"
    r"([^\s\",)<>]+?\.xsp)", re.IGNORECASE)


def _normalize_path(p: str) -> str:
    """Canonical form for matching v2 widget paths against the catalog (and for the v3 output path)."""
    if p is None:
        return ""
    p = p.strip()
    # v2 stores info/template widgets as $INCLUDE[skinshortcuts-template-X]; v3 stores the bare stub.
    m = re.fullmatch(r"\$INCLUDE\[(.+)\]", p)
    if m:
        p = m.group(1).strip()
    # v2 plugin paths carry a cache-busting &reload=$INFO[...] suffix; v3 does not.
    p = re.sub(r"&reload=\$INFO\[[^\]]*\]", "", p)
    # XML entity (catalog uses &amp;); decode for comparison.
    p = p.replace("&amp;", "&")
    # v2 skin-extras playlists -> v3 canonical resource-addon path (identical files).
    if p.startswith(_EXTRAS_PLAYLIST):
        p = _RESOURCE_PLAYLIST + p[len(_EXTRAS_PLAYLIST):]
    return p.strip()


def normalize_image(p: str) -> str:
    """Icon / background image path -> resource.images.skin.madnox form."""
    p = (p or "").strip()
    m = _OLD_IMAGE_PREFIX.match(p)
    return _RESOURCE_ROOT + m.group(1) + "/" + p[m.end():] if m else p


def normalize_action(a: str) -> str:
    """Repair stale playlist paths inside an action string."""
    a = (a or "").strip()
    a = _OLD_XSP_PREFIX.sub(lambda m: "special://skin/extras/" + m.group(1), a)
    a = _ABS_XSP.sub(lambda m: "special://skin/extras/playlists/" + m.group(1).replace("\\", "/"), a)
    return a


def _canon_action(a: str) -> str:
    return re.sub(r"\s+", "", normalize_action(a)).replace('"', "").lower()


# ----------------------------------------------------------------------------- labels
def v2_local_id(label: str) -> str:
    """v2 local()[3]: the bare string id inside ::SCRIPT::/::LOCAL::/$LOCALIZE/$ADDON/$SKIN forms."""
    data = (label or "").strip()
    if "::SCRIPT::" in data:
        data = data[data.find("::SCRIPT::") + 10:]
    elif "::LOCAL::" in data:
        data = data[data.find("::LOCAL::") + 9:]
    elif "$LOCALIZE[" in data:
        data = data.replace("$LOCALIZE[", "").replace("]", "").replace(" ", "")
    elif "$ADDON[script.skinshortcuts" in data:
        data = data.replace("$ADDON[script.skinshortcuts", "").replace("]", "").replace(" ", "")
    elif data.startswith("$SKIN["):
        data = data[6:-1].split("|")[0]
    return data


def _slugify(text: str) -> str:
    text = re.sub(r"[']+", "", text.lower())
    text = re.sub(r"[^-a-z0-9]+", "-", text)
    return re.sub(r"-{2,}", "-", text).strip("-")


def v2_label_id(label: str, action: str = "") -> str:
    """Port of v2 DataFunctions.get_label_id(get_default_id=True) -- the id v2 keyed groups and
    properties by. (Duplicate-label '--N' suffixes are added by the caller per group.)"""
    base = v2_local_id(label).replace(" ", "").lower()
    label_id = V2_NICE_NAMES.get(_slugify(base), _slugify(base))
    a = (action or "").strip()
    try:
        if a.startswith("RunAddOn(") and "," not in a:
            return a[9:-1]
        if a.startswith("RunScript(") and "," not in a:
            return a[10:-1]
        if "plugin://" in a and "?" not in a:
            return a[15:-1].split(",")[1].replace('"', "")[9:]
    except IndexError:
        pass
    return label_id


def v3_label(label: str) -> str:
    """v2 label -> a form v3's resolve_label() renders: $SKIN[n|..] -> $LOCALIZE[n]
    (skin strings), ::SCRIPT::n -> n (32xxx = addon string), everything else as-is."""
    label = (label or "").strip()
    if label.startswith("$SKIN["):
        return f"$LOCALIZE[{label[6:-1].split('|')[0]}]"
    if label.startswith("::SCRIPT::"):
        return label[10:]
    if label.startswith("::LOCAL::"):
        return label[9:]
    return label


def resolve_label(token: str, po_resolver: Optional[Callable[[str], Optional[str]]]) -> str:
    """Resolve a label token to display text when a resolver succeeds; otherwise keep it verbatim.
    Numeric IDs and $LOCALIZE/$ADDON tokens auto-localize inside Kodi at runtime, so keeping them
    is valid -- resolution is purely cosmetic for the desktop preview."""
    token = (token or "").strip()
    if not token or po_resolver is None:
        return token
    return po_resolver(token) or token


def _is_addon_token(value: str) -> bool:
    """True only for $ADDON[]/$LOCALIZE[] tokens (worth noting if a resolver couldn't resolve them).
    Bare numeric ids are NOT flagged -- Kodi localizes them fine."""
    return bool(re.match(r"\$(ADDON|LOCALIZE)\[", value.strip()))


# ----------------------------------------------------------------------------- catalogs
@dataclass
class CatalogEntry:
    slug: str
    label: str
    type: str
    target: str
    source: str


def parse_catalog(widgets_xml_path: str | Path) -> dict[str, CatalogEntry]:
    """widgets.xml -> { normalized_path : CatalogEntry } for slug/type/target/source recovery."""
    index: dict[str, CatalogEntry] = {}
    path = Path(widgets_xml_path)
    if not path.is_file():
        return index
    root = ET.parse(path).getroot()
    for w in root.iter("widget"):
        path_el = w.find("path")
        if path_el is None or not (path_el.text or "").strip():
            continue
        entry = CatalogEntry(
            slug=w.get("name", ""),
            label=w.get("label", ""),
            type=w.get("type", ""),
            target=w.get("target", ""),
            source=w.get("source", ""),
        )
        index.setdefault(_normalize_path(path_el.text), entry)
    return index


@dataclass
class V3Skin:
    """The parts of the v3 skin config the migration needs (read with ElementTree, no addon code)."""
    menus: dict = field(default_factory=dict)            # menu/submenu name -> [item dicts in order]
    backgrounds_by_path: dict = field(default_factory=dict)  # static/property path -> (name, label)
    schema_props: set = field(default_factory=set)       # properties.xml property names
    shortcuts_dir: Optional[Path] = None


def load_v3_skin(shortcuts_dir: Path) -> V3Skin:
    skin = V3Skin(shortcuts_dir=shortcuts_dir)
    menus_xml = shortcuts_dir / "menus.xml"
    if menus_xml.is_file():
        root = ET.parse(menus_xml).getroot()
        for m in list(root.findall("menu")) + list(root.findall("submenu")):
            items = []
            for it in m.findall("item"):
                items.append({
                    "name": it.get("name", ""),
                    "submenu": it.get("submenu", ""),
                    "label": (it.findtext("label") or "").strip(),
                    "actions": [(a.text or "").strip() for a in it.findall("action")],
                    "icon": (it.findtext("icon") or "").strip(),
                    "visible": (it.findtext("visible") or it.get("visible") or "").strip(),
                })
            skin.menus[m.get("name", "")] = items
    bg_xml = shortcuts_dir / "backgrounds.xml"
    if bg_xml.is_file():
        for b in ET.parse(bg_xml).getroot().iter("background"):
            p = (b.findtext("path") or "").strip()
            if p:
                skin.backgrounds_by_path.setdefault(normalize_image(p), (b.get("name", ""), b.get("label", "")))
    props_xml = shortcuts_dir / "properties.xml"
    if props_xml.is_file():
        skin.schema_props = {p.get("name") for p in ET.parse(props_xml).getroot().iter("property")
                             if p.get("name")}
    return skin


# ----------------------------------------------------------------------------- v2 parsing
def load_properties(properties_path: str | Path) -> list[list[str]]:
    with open(properties_path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    # Each entry is [group, item, key, value]; coerce to strings defensively.
    return [[("" if x is None else str(x)) for x in quad] for quad in data if len(quad) == 4]


def parse_data_xml(data_xml_file: str | Path) -> list[dict]:
    """<group>.DATA.xml -> ordered list of menu items, each with its v2 labelID."""
    items: list[dict] = []
    root = ET.parse(data_xml_file).getroot()
    seen: list[str] = []
    for sc in root.findall("shortcut"):
        def txt(tag: str) -> str:
            el = sc.find(tag)
            return (el.text or "").strip() if el is not None else ""
        actions = [{"action": (a.text or "").strip(), "condition": a.get("condition", "").strip()}
                   for a in sc.findall("action") if (a.text or "").strip()]
        item = {
            "defaultID": txt("defaultID"),
            "label": txt("label"),
            "label2": txt("label2"),
            "icon": txt("icon"),
            "thumb": txt("thumb"),
            # primary action: the first unconditional one (else the first) -- used for change detection
            "action": next((a["action"] for a in actions if not a["condition"]),
                           actions[0]["action"] if actions else ""),
            "actions": actions,
            "visible": txt("visible"),
            "disabled": sc.find("disabled") is not None,
        }
        # v2 de-duplicates labelIDs within a group with --N
        # v2 derives the labelID from the FIRST <action> element (node.find("action"))
        lid = v2_label_id(item["label"], actions[0]["action"] if actions else "")
        if lid in seen:
            n = 0
            while f"{lid}--{n}" in seen:
                n += 1
            lid = f"{lid}--{n}"
        seen.append(lid)
        item["labelID"] = lid
        if not item["defaultID"]:
            item["defaultID"] = lid
        items.append(item)
    return items


# ----------------------------------------------------------------------------- value cleaners
def clean_limit(value: str) -> str:
    """'$NUMBER[6]' -> '6'."""
    m = re.fullmatch(r"\$NUMBER\[(\d+)\]", value.strip())
    return m.group(1) if m else value.strip()


# ----------------------------------------------------------------------------- core transform
def _group_quads_by_item(quads: list[list[str]]) -> dict[str, dict[str, dict[str, str]]]:
    """quads -> { group : { item : { key : value } } } (last value wins on dup keys)."""
    out: dict[str, dict[str, dict[str, str]]] = {}
    for group, item, key, value in quads:
        out.setdefault(group, {}).setdefault(item, {})[key] = value
    return out


def _split_widget_keys(props: dict[str, str]) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    """Split an item's flat property dict into (item_level, {index: {base_key: value}})."""
    item_level: dict[str, str] = {}
    widgets: dict[str, dict[str, str]] = {}
    for key, value in props.items():
        m = re.fullmatch(r"(widget[A-Za-z]*?|widget)\.(\d+)", key)
        if m:
            base, idx = m.group(1), m.group(2)
            widgets.setdefault(idx, {})[base] = value
        else:
            item_level[key] = value
    return item_level, widgets


def _build_background(item_level: dict[str, str], skin: V3Skin, node: ReportNode) -> dict[str, str]:
    """Map v2 background fields onto v3: background (name) + Path / Label / Type.
    The 'background' key is what the home screen tests; it is always written when a bg exists."""
    out: dict[str, str] = {}
    bg = item_level.get("background", "").strip()
    name = item_level.get("backgroundName", "").strip()
    playlist = item_level.get("backgroundPlaylist", "").strip()
    if not bg:
        return out          # a lone backgroundName is a v2 leftover -- writing it alone is noise
    if bg in ("playlist", "cover"):
        out["background"] = bg
        out["backgroundType"] = "playlist"
        if playlist:
            out["backgroundPath"] = normalize_action(playlist)
        else:
            node.flag(WARN, f"{bg} background without a playlist path")
        if name:
            out["backgroundLabel"] = name
        return out
    path = normalize_image(bg)
    match = skin.backgrounds_by_path.get(path)
    if match:
        out["background"] = match[0]
        out["backgroundType"] = "static"
        out["backgroundPath"] = path
        out["backgroundLabel"] = name or match[1]
    else:
        # User-browsed image/folder: v3 'browse' stores the path itself as the background value.
        out["background"] = path
        out["backgroundType"] = "browse"
        out["backgroundPath"] = path
        out["backgroundLabel"] = name or path
    return out


def _transform_widget(idx: str, wprops: dict[str, str], catalog: dict[str, CatalogEntry],
                      po_resolver, node: ReportNode) -> Optional[dict[str, str]]:
    """Produce the v3 widget.* properties for one widget index; annotate the report node.
    Returns None when the v2 slot is incomplete (no kind and no path) -- a dangling metadata
    remnant that should be skipped rather than emitted as a broken widget."""
    out: dict[str, str] = {}
    kind = wprops.get("widget", "").strip()          # v2 source kind
    raw_path = wprops.get("widgetPath", "")
    clean = _normalize_path(raw_path)

    if not kind and not clean:
        node.flag(WARN, "incomplete v2 widget slot (no kind/path) -- skipped")
        return None

    entry = catalog.get(clean)

    # widgetSource: from catalog if matched, else mapped from v2 kind.
    source = entry.source if entry else SOURCE_MAP.get(kind, kind or "custom")

    # widget.N slug: catalog slug if matched, else synthesized (function still preserved via path).
    if entry:
        slug = entry.slug
    else:
        wtype = wprops.get("widgetType", "").strip() or "custom"
        slug = f"{wtype}-custom-{idx}"
        node.flag(WARN, f"no catalog match for path; synthesized slug '{slug}' "
                        "(widget still renders via its path)")

    out["widget"] = slug
    out["widgetSource"] = source
    out["widgetPath"] = clean

    # Type / target: prefer catalog when matched, else v2 value, else default.
    wtype = (entry.type if entry and entry.type else wprops.get("widgetType", "")).strip()
    if wtype:
        out["widgetType"] = wtype
    target = (wprops.get("widgetTarget", "") or (entry.target if entry else "")).strip()
    out["widgetTarget"] = target or WIDGET_DEFAULTS["widgetTarget"]

    # Label text: prefer the user's v2 widgetName (holds custom renames); fall back to catalog label.
    label_src = wprops.get("widgetName", "").strip() or (entry.label if entry else "")
    if label_src:
        out["widgetLabel"] = resolve_label(label_src, po_resolver)
        # Only worth noting if a resolver was supplied but could not resolve an $ADDON/$LOCALIZE token.
        if po_resolver is not None and _is_addon_token(label_src) and out["widgetLabel"] == label_src:
            node.flag(WARN, f"label {label_src} could not be resolved (addon strings unavailable)")

    # v2 widgetLabel.N is a boolean (show the label?). v3 uses widgetShowLabel=hidden to hide.
    if wprops.get("widgetLabel", "").strip().lower() == "false":
        out["widgetShowLabel"] = "hidden"

    # Pass-through, with light cleaning.
    if "widgetLimit" in wprops:
        out["widgetLimit"] = clean_limit(wprops["widgetLimit"])
    for k in ("widgetStyle", "widgetArtwork", "widgetWatchedStatus",
              "widgetCaseVideo", "widgetCaseMusic"):
        if k in wprops and wprops[k].strip() != "":
            out[k] = wprops[k].strip()
    if wprops.get("widgetIcon", "").strip():
        out["widgetIcon"] = normalize_image(wprops["widgetIcon"])
    unknown = sorted(k for k in wprops if k not in _WIDGET_KEYS)
    if unknown:
        node.flag(WARN, "v2 widget key(s) with no v3 equivalent, not migrated: " + ", ".join(unknown))

    # Defaults so no required field is null/empty (medium is the user-sanctioned default; not a warning).
    out.setdefault("widgetStyle", WIDGET_DEFAULTS["widgetStyle"])
    return out


def _item_icon(item: dict, props: dict[str, str]) -> str:
    """v2 shows thumb over icon; the user's custom pick lives in the 'thumb' property."""
    for v in (props.get("thumb", ""), item.get("thumb", ""), props.get("icon", ""), item.get("icon", "")):
        if v.strip():
            return normalize_image(v)
    return ""


def _v2_defaults(skin: V3Skin, *names: str) -> Optional[list[dict]]:
    """The v2 default DATA the skin ships for a group (tries each candidate file name)."""
    if skin.shortcuts_dir is None:
        return None
    for n in names:
        if n and (skin.shortcuts_dir / f"{n}.DATA.xml").is_file():
            try:
                return parse_data_xml(skin.shortcuts_dir / f"{n}.DATA.xml")
            except ET.ParseError:
                return None
    return None


def _migrate_menu(v3_key: str, v2_items: list[dict], group_props: dict, v3_defaults: list[dict],
                  v2_defaults: Optional[list[dict]], skin: V3Skin, catalog, po_resolver,
                  gnode: ReportNode, used_names: set, consumed: set, v2_group: str) -> tuple[dict, dict]:
    """One v2 group -> one v3 menu override. Returns (menu dict, {v2 labelID: v3 item name})."""
    v3_by_name = {d["name"]: d for d in v3_defaults}
    v2_def_by_id = {d["defaultID"]: d for d in (v2_defaults or [])}
    out_items: list[dict] = []
    name_map: dict[str, str] = {}

    for position, item in enumerate(v2_items):
        lid, did = item["labelID"], item["defaultID"]
        props_src: dict[str, str] = {}
        for key in (lid, did):
            if key in group_props:
                consumed.add((v2_group, key))
                for k, v in group_props[key].items():
                    props_src.setdefault(k, v)

        is_default = did in v3_by_name
        name = did if is_default else f"user-{_slugify(lid) or position}"
        while name in used_names and not is_default:
            name += "-x"
        used_names.add(name)
        name_map[lid] = name

        inode = gnode.add(ReportNode(kind="item", name=name, v2={"labelID": lid, **item}))
        item_level, widget_groups = _split_widget_keys(props_src)
        v3_props: dict[str, str] = {}
        v3_props.update(_build_background(item_level, skin, inode))
        unmapped = []
        for k, v in item_level.items():
            if k in _HANDLED_ITEM_KEYS or k in _DROPPED_ITEM_KEYS or not v.strip():
                continue
            if k in skin.schema_props or k == "InfoLine":
                v3_props[k] = v.strip()
            else:
                unmapped.append(k)
        if unmapped:
            inode.flag(WARN, "v2 key(s) with no v3 equivalent, not migrated: " + ", ".join(sorted(unmapped)))
        for idx in sorted(widget_groups, key=lambda s: int(s)):
            wnode = inode.add(ReportNode(kind="widget", name=f"widget.{idx}", v2=widget_groups[idx]))
            wv3 = _transform_widget(idx, widget_groups[idx], catalog, po_resolver, wnode)
            if wv3 is None:
                continue
            wnode.v3 = wv3
            for base, val in wv3.items():
                v3_props[f"{base}.{idx}"] = val

        icon = _item_icon(item, props_src)
        action = normalize_action(item["action"])
        full_actions = [{"action": normalize_action(a["action"]),
                         **({"condition": a["condition"]} if a["condition"] else {})}
                        for a in item["actions"]] or [{"action": "noop"}]
        entry: dict = {"name": name}
        if is_default:
            # Only what the user changed from the v2 default they started with survives as an
            # override; untouched fields keep the v3 skin's (newer) values.
            base = v2_def_by_id.get(did)
            v3d = v3_by_name[did]
            if base is not None:
                label_changed = v2_local_id(item["label"]) != v2_local_id(base["label"])
                action_changed = _canon_action(action) != _canon_action(base["action"])
                icon_changed = bool(icon) and icon != normalize_image(base["thumb"] or base["icon"]) \
                    and not icon.startswith("Default")
            else:
                label_changed = v2_local_id(item["label"]) != v2_local_id(v3d["label"])
                action_changed = _canon_action(action) not in {_canon_action(a) for a in v3d["actions"]}
                icon_changed = bool(icon) and icon != v3d["icon"] and not icon.startswith("Default")
            ref_visible = base.get("visible", "") if base is not None else v3d.get("visible", "")
            if label_changed:
                entry["label"] = v3_label(item["label"])
            if action_changed and action and action != "noop":
                entry["actions"] = full_actions
            if icon_changed:
                entry["icon"] = icon
            if item["visible"] != ref_visible:
                entry["visible"] = item["visible"]
            if item["disabled"]:
                entry["disabled"] = True
            changed = [k for k in ("label", "actions", "icon", "visible", "disabled") if k in entry]
            if changed:
                inode.flag(OK, "")
                inode.reason = "user changed: " + ", ".join(changed)
        else:
            entry["label"] = v3_label(item["label"])
            entry["actions"] = full_actions
            if icon:
                entry["icon"] = icon
            if item["visible"]:
                entry["visible"] = item["visible"]
            if item["disabled"]:
                entry["disabled"] = True
            entry["is_new"] = True
            if not action:
                inode.flag(WARN, "user item has no action (noop)")
        entry["properties"] = v3_props      # always present: the GUI edits this dict in place
        entry["position"] = position
        inode.v3 = v3_props
        inode.entry = entry
        out_items.append(entry)

    menu: dict = {"items": out_items}
    # Defaults the user deleted. Judge against the v2 default the user started from, so items that
    # are NEW in the v3 skin (never offered in v2) are not mistaken for deletions.
    present = {i["defaultID"] for i in v2_items}
    reference = {d["defaultID"] for d in v2_defaults} if v2_defaults is not None else set(v3_by_name)
    removed = [n for n in v3_by_name if n in reference and n not in present]
    if removed:
        menu["removed"] = removed
        gnode.reason = "removed defaults: " + ", ".join(removed)
    return menu, name_map


def migrate(properties_path, data_xml_dir, widgets_xml_path,
            po_resolver: Optional[Callable[[str], Optional[str]]] = None) -> Result:
    data_dir = Path(data_xml_dir)
    shortcuts_dir = Path(widgets_xml_path).parent
    catalog = parse_catalog(widgets_xml_path)
    skin = load_v3_skin(shortcuts_dir)
    props_file = Path(properties_path)
    quads = load_properties(props_file) if props_file.is_file() else []
    grouped = _group_quads_by_item(quads)

    root = ReportNode(kind="root", name="skin.madnox migration")
    menus: dict[str, dict] = {}
    if "mainmenu" not in skin.menus:
        # Without the skin's menus.xml every default item would be mistaken for a user item.
        cfg = root.add(ReportNode(kind="group", name="(skin config missing)"))
        cfg.add(ReportNode(kind="item", name=str(shortcuts_dir))).flag(
            ERROR, "menus.xml (with a mainmenu) not found next to widgets.xml -- point at the "
                   "Piers skin's own addons/skin.madnox/shortcuts/widgets.xml")
        root.bubble()
        return Result(userdata={"menus": {}}, tree=root, summary=build_summary(root))
    consumed: set[tuple[str, str]] = set()
    used_names: set[str] = set()
    linked_groups: set[str] = set()

    def v2_group_items(group: str) -> Optional[list[dict]]:
        f = data_dir / f"skin.madnox-{group}.DATA.xml"
        if not f.is_file():
            return None
        try:
            return parse_data_xml(f)
        except ET.ParseError:
            return None

    # ---- top-level menus the skin defines (mainmenu, shortcuts)
    top_level = [n for n in ("mainmenu", "shortcuts") if n in skin.menus] or ["mainmenu"]
    for top in top_level:
        items = v2_group_items(top)
        if items is None:
            continue
        linked_groups.add(top)
        gnode = root.add(ReportNode(kind="group", name=top, v2={"v2 group": top}))
        menu, name_map = _migrate_menu(top, items, grouped.get(top, {}), skin.menus.get(top, []),
                                       _v2_defaults(skin, top), skin, catalog, po_resolver,
                                       gnode, used_names, consumed, top)
        menus[top] = menu
        if top != "mainmenu":
            continue
        # ---- each main-menu item's submenu: v2 group = the item's labelID
        v3_main = {d["name"]: d for d in skin.menus.get("mainmenu", [])}
        for it in items:
            sub_group = it["labelID"]
            sub_items = v2_group_items(sub_group)
            if sub_items is None:
                continue
            linked_groups.add(sub_group)
            v3_name = name_map[it["labelID"]]
            key = f"mainmenu/{v3_name}"
            template = v3_main.get(v3_name, {}).get("submenu", "")
            gnode = root.add(ReportNode(kind="group", name=key,
                                        v2={"v2 group": sub_group, "v3 template": template or "(none)"}))
            sub_menu, _ = _migrate_menu(key, sub_items, grouped.get(sub_group, {}),
                                        skin.menus.get(template, []),
                                        _v2_defaults(skin, template, it["defaultID"], sub_group),
                                        skin, catalog, po_resolver, gnode, used_names, consumed,
                                        sub_group)
            if sub_menu["items"] or sub_menu.get("removed"):
                menus[key] = sub_menu
            else:
                root.children.remove(gnode)      # empty v2 submenu: nothing to carry over

    # ---- stale group files (not reachable from any menu v2 was showing)
    stale = sorted(f.name[len("skin.madnox-"):-len(".DATA.xml")]
                   for f in data_dir.glob("skin.madnox-*.DATA.xml"))
    stale = [g for g in stale if g not in linked_groups]
    if stale:
        snode = root.add(ReportNode(kind="group", name="(stale v2 files, skipped)"))
        for g in stale:
            n = snode.add(ReportNode(kind="item", name=g))
            n.flag(WARN, "not linked to any main-menu item in v2 (old leftover file) -- not migrated")

    # ---- orphan widget data: properties with no matching menu item in a live group
    onode = None
    for group, items in grouped.items():
        if group not in linked_groups:
            continue
        for item, props in items.items():
            if (group, item) in consumed:
                continue
            if any(k.startswith("widget") for k in props):
                if onode is None:
                    onode = root.add(ReportNode(kind="group", name="(orphans)"))
                node = onode.add(ReportNode(kind="item", name=f"{group}/{item}", v2=props))
                node.flag(ERROR, "widget properties with no matching menu item; not migrated")

    root.bubble()
    summary = build_summary(root)
    return Result(userdata={"menus": menus}, tree=root, summary=summary)


def build_summary(root: ReportNode) -> dict:
    """Compute the verdict counts from the report tree. Reusable: the GUI re-runs it (after
    root.bubble()) when the user removes a node, so the verdict stays in sync."""
    counts = {"groups": 0, "items": 0, "widgets": 0, "green": 0, "amber": 0, "red": 0}
    for g in root.children:
        if g.kind == "group" and not g.name.startswith("("):
            counts["groups"] += 1

    def walk(node: ReportNode, live: bool) -> None:
        for c in node.children:
            child_live = live and not (c.kind == "group" and c.name.startswith("(stale"))
            if c.kind == "item" and child_live:
                counts["items"] += 1
            elif c.kind == "widget" and c.v3:        # only emitted widgets count toward the total
                counts["widgets"] += 1
            if c.kind in ("widget", "item") and not c.children:
                counts["green" if c.status == OK else "amber" if c.status == WARN else "red"] += 1
            walk(c, child_live)

    walk(root, True)
    counts["all_good"] = counts["red"] == 0
    return counts


# ----------------------------------------------------------------------------- CLI smoke test
if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Migrate v2 skinshortcuts data to v3 (smoke test).")
    ap.add_argument("ss_folder", help="script.skinshortcuts folder (has skin.madnox.properties + DATA files)")
    ap.add_argument("widgets_xml", help="skin.madnox/shortcuts/widgets.xml")
    ap.add_argument("-o", "--out", help="write resulting userdata.json here")
    args = ap.parse_args()

    folder = Path(args.ss_folder)
    res = migrate(folder / "skin.madnox.properties", folder, args.widgets_xml)
    print("summary:", json.dumps(res.summary, indent=2))
    for g in res.userdata["menus"]:
        print(f"  menu '{g}': {len(res.userdata['menus'][g]['items'])} items")
    if args.out:
        Path(args.out).write_text(json.dumps(res.userdata, indent=2), encoding="utf-8")
        print("wrote", args.out)
