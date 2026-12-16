"""Optional extras (2026-12-14, for the official Kodi repo): the user ticks what they want and Kodi asks its own question
for each add-on. Nothing is installed or confirmed on the user's behalf.

  run()                 tick list -> InstallAddon -> offer the two outside sources
  run({'cmd': 'repos'}) guided step after the restart (Home.xml, Skin bool Madnox.RepoSetup): Kodi's settings, then the two zips

A link in the file manager only lets Kodi reach the zip. Updates of TMDb Helper and the studio icons come from the installed
repository add-on, and only when "Update official add-ons from" is set to "Any repositories".
"""
import json
import xml.etree.ElementTree as ET

import xbmc
import xbmcgui
import xbmcvfs

from resources.lib.texts import S, T, toast

REPO_FLAG = 'Madnox.RepoSetup'

# source name in the file manager, address, the repository add-on its zip installs
REPO_SOURCES = [
    ('jurialmunkey.repo', 'https://jurialmunkey.github.io/repository.jurialmunkey/', 'repository.jurialmunkey'),
    ('lynxstrike.repo', 'https://lynxstrike.github.io/lynxstrike.repo/', 'repository.lynxstrike'),
]

# add-on, name shown until Kodi knows better, ticked at first
OPTIONAL_EXTRAS = [
    ('resource.images.studios.white', 'Studio Icons (White)', True),
    ('resource.images.studios.coloured', 'Studio Icons (Colour)', True),
    ('resource.images.languageflags.rounded', 'Language Flags', True),
    ('resource.images.moviecountryicons.flags', 'Country Icons', True),
    ('resource.images.weathericons.3d-coloured', 'Weather Icons (3D)', True),
    ('resource.images.weatherfanart.multi', 'Weather Fanart', True),
    ('resource.images.moviegenreicons.filmstrip-hd.colour', 'Movie Genre Icons (Colour)', False),
    ('resource.images.moviegenreicons.filmstrip-hd.bw', 'Movie Genre Icons (B&W)', False),
    ('resource.images.musicgenreicons.text', 'Music Genre Icons', False),
    ('resource.images.recordlabels.white', 'Record Labels', False),
    ('script.cu.lrclyrics', 'LRC Lyrics', False),
    ('script.artistslideshow', 'Artist Slideshow', False),
    ('service.upnext', 'Up Next', False),
    ('script.trakt', 'Trakt', False),
    ('script.wikipedia', 'Wikipedia', False),
    ('script.rss.editor', 'RSS Editor', False),
    ('plugin.library.node.editor', 'Library Node Editor', False),
    ('script.artwork.dump', 'Artwork Dump', False),
    ('service.tvtunes', 'TV Tunes', False),
    ('script.preshowexperience', 'PreShow Experience', False),
]

# Kodi's own repository does not have these, so InstallAddon could do nothing with them there
NOT_IN_KODI_REPO = ('script.artwork.dump', 'service.tvtunes', 'script.preshowexperience')


def _log(msg, level=xbmc.LOGINFO):
    xbmc.log(f'[Madnox extras] {msg}', level)


def _rpc(method, params):
    try:
        return json.loads(xbmc.executeJSONRPC(json.dumps(
            {'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params}))).get('result', {})
    except ValueError:
        return {}


def _installed(addon_id):
    return xbmc.getCondVisibility(f'System.HasAddon({addon_id})')


# ---------------------------------------------------------------- tick list

def _pick_and_install():
    # Not Addons.GetAddons(installed=false): asking Kodi for the whole repository list froze it (2026-12-14)
    other_repo = xbmc.getCondVisibility('System.HasAddon(repository.kittmaster)')
    todo = [x for x in OPTIONAL_EXTRAS if not _installed(x[0]) and (other_repo or x[0] not in NOT_IN_KODI_REPO)]
    if not todo:
        toast(S(31067), T(32553))
        return
    picks = xbmcgui.Dialog().multiselect(T(32552), [x[1] for x in todo], preselect=[i for i, x in enumerate(todo) if x[2]])
    if not picks:
        return
    done, missed = [], []
    for i in picks:
        addon_id, label, _tick = todo[i]
        # True = wait: Kodi asks its question, shows its own progress and comes back when the add-on is in or refused
        if not _installed(addon_id):
            xbmc.executebuiltin(f'InstallAddon({addon_id})', True)
        (done if _installed(addon_id) else missed).append(label)
    _log(f'installed: {done} not installed: {missed}')
    if missed:
        text = f"{T(32554, ', '.join(done))}[CR]" if done else ''
        xbmcgui.Dialog().ok(S(31067), f"{text}{T(32555, ', '.join(missed))}")
    else:
        toast(S(31067), T(32554, len(done)))


# ---------------------------------------------------------------- outside sources

def _read_sources():
    """(root or None when unreadable, addresses already in the file manager)"""
    path = 'special://userdata/sources.xml'
    raw = ''
    if xbmcvfs.exists(path):
        with xbmcvfs.File(path, 'r') as fh:
            raw = fh.read()
    try:
        root = ET.fromstring(raw) if raw.strip() else ET.Element('sources')
    except ET.ParseError as e:
        _log(f'sources.xml cannot be read, left alone: {e}', xbmc.LOGERROR)
        return None, set()
    files = root.find('files')
    have = {s.findtext('path', '').rstrip('/') for s in files.findall('source')} if files is not None else set()
    return root, have


def _add_sources(root, wanted):
    files = root.find('files')
    if files is None:
        files = ET.SubElement(root, 'files')
        ET.SubElement(files, 'default').set('pathversion', '1')
    for name, url, _addon in wanted:
        src = ET.SubElement(files, 'source')
        ET.SubElement(src, 'name').text = name
        path = ET.SubElement(src, 'path')
        path.text = url
        path.set('pathversion', '1')
        ET.SubElement(src, 'allowsharing').text = 'true'
    ET.indent(root, space='    ')
    with xbmcvfs.File('special://userdata/sources.xml', 'w') as fh:
        return bool(fh.write('<?xml version="1.0" encoding="utf-8" standalone="yes"?>\n' + ET.tostring(root, encoding='unicode')))


def _offer_sources():
    need = [s for s in REPO_SOURCES if not _installed(s[2])]
    if not need:
        return
    root, have = _read_sources()
    if root is None:
        return
    missing = [s for s in need if s[1].rstrip('/') not in have]
    if not missing:
        _repos()   # the links are there, only the repositories are not
        return
    dialog = xbmcgui.Dialog()
    if not dialog.yesno(S(31067), T(32556, ', '.join(s[0] for s in missing)), defaultbutton=xbmcgui.DLG_YESNO_YES_BTN):
        return
    if not _add_sources(root, missing):
        _log('sources.xml could not be written', xbmc.LOGERROR)
        return
    _log(f'sources added: {[s[0] for s in missing]}')
    xbmc.executebuiltin(f'Skin.SetBool({REPO_FLAG})')
    if dialog.yesno(S(31067), T(32557), defaultbutton=xbmcgui.DLG_YESNO_YES_BTN):
        xbmc.sleep(500)
        xbmc.executebuiltin('Quit')


# ---------------------------------------------------------------- repositories, after the restart

def _setting(key):
    return _rpc('Settings.GetSettingValue', {'setting': key}).get('value')


def _kodi_allows():
    return _setting('addons.unknownsources') is True and _setting('addons.updatemode') == 1


def _repos():
    xbmc.executebuiltin(f'Skin.Reset({REPO_FLAG})')
    need = [s for s in REPO_SOURCES if not _installed(s[2])]
    if not need:
        return
    dialog = xbmcgui.Dialog()
    if not dialog.yesno(S(31067), T(32558), defaultbutton=xbmcgui.DLG_YESNO_YES_BTN):
        return
    monitor = xbmc.Monitor()
    if not _kodi_allows():
        # The user changes Kodi's security settings, never this script
        dialog.ok(S(31067), T(32559, S(36615), S(36422), S(36438)))
        xbmc.executebuiltin('ActivateWindow(systemsettings,addons.unknownsources)', True)
        monitor.waitForAbort(1)
        while xbmc.getCondVisibility('Window.IsActive(systemsettings) | System.HasActiveModalDialog'):
            if monitor.waitForAbort(0.5):
                return
        if _setting('addons.unknownsources') is not True:
            dialog.ok(S(31067), T(32562))
            return
    for name, _url, addon_id in need:
        dialog.ok(S(31067), T(32560, name, f'{addon_id}-….zip'))
        xbmc.executebuiltin('InstallFromZip', True)
        for _ in range(20):
            if _installed(addon_id) or monitor.waitForAbort(0.5):
                break
    missing = [s for s in need if not _installed(s[2])]
    _log(f'repositories missing after the guided step: {[s[2] for s in missing]}')
    dialog.ok(S(31067), T(32562) if missing else T(32561))
    if len(missing) < len(need):
        xbmc.executebuiltin('UpdateAddonRepos')


def run(params=None):
    params = params or {}
    if params.get('cmd') == 'repos':
        _repos()
        # Closing Kodi for the new sources came before the setup wizard's First steps: do them now
        # wizard_more lives in the helper (script.skin.madnox): ask it, never import across add-ons
        xbmc.executebuiltin('RunScript(script.skin.madnox,action=setup_wizard,cmd=first_steps)')
        return
    # Setup wizard / Advanced > Re-run: confirmed=1 means the user already said yes there
    if params.get('confirmed') != '1':
        xbmc.sleep(2000)
        if not xbmcgui.Dialog().yesno(S(31067), f'{T(32563)}[CR]{T(32460)}'):
            xbmc.executebuiltin('Skin.SetBool(madnox.extrasinstalled)')
            return
    _pick_and_install()
    xbmc.executebuiltin('Skin.SetBool(madnox.extrasinstalled)')
    _offer_sources()
