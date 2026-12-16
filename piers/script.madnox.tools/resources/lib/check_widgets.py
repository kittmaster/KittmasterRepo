import os
import shutil
import xbmc
import xbmcgui
import xbmcvfs

from resources.lib.texts import T, toast

LOG_PREFIX = "check_widgets"

_USERDATA_JSON = "special://profile/addon_data/script.skinshortcuts/skin.madnox.userdata.json"
_DEFAULT_JSON  = "special://home/addons/script.madnox.tools/resources/lib/skin.madnox.userdata.json"
_V2_PROPERTIES = "special://profile/addon_data/script.skinshortcuts/skin.madnox.properties"


def run(params=None):
    params = params or {}
    # Setup wizard: the choice was made in the wizard (confirmed=1); force=1 replaces an existing file
    confirmed_by_wizard = params.get("confirmed") == "1"
    force = params.get("force") == "1"
    if not confirmed_by_wizard:
        # An Omega menu restore may be asking its own question: wait for it. Restored menus then count as present below
        monitor = xbmc.Monitor()
        while xbmcgui.Window(10000).getProperty("Madnox.V2MenusBusy"):
            if monitor.waitForAbort(1):
                return
    json_path  = xbmcvfs.translatePath(_USERDATA_JSON)
    props_path = xbmcvfs.translatePath(_V2_PROPERTIES)
    src_path   = xbmcvfs.translatePath(_DEFAULT_JSON)

    # Already has v3 userdata — nothing to do
    if os.path.isfile(json_path) and not force:
        xbmc.executebuiltin('Skin.SetBool(Madnox_Widgets_Initialized)')
        xbmc.log("{}: userdata.json already present — skipping.".format(LOG_PREFIX), xbmc.LOGINFO)
        return

    has_v2 = os.path.isfile(props_path)

    if has_v2:
        message = T(32470)
    else:
        message = T(32469)

    dialog = xbmcgui.Dialog()
    confirmed = confirmed_by_wizard or dialog.yesno("Madnox", message)

    # Set the bool regardless so this never auto-fires again.
    # The button in Advanced Settings > Restore Default Widgets serves as
    # the manual re-trigger path going forward.
    xbmc.executebuiltin('Skin.SetBool(Madnox_Widgets_Initialized)')

    if not confirmed:
        xbmc.log("{}: User declined widget setup.".format(LOG_PREFIX), xbmc.LOGINFO)
        return

    if not os.path.isfile(src_path):
        xbmc.log("{}: Default widget file not found at '{}'.".format(LOG_PREFIX, src_path), xbmc.LOGERROR)
        dialog.ok("Madnox", T(32468))
        return

    dst_dir = os.path.dirname(json_path)
    if not os.path.isdir(dst_dir):
        try:
            os.makedirs(dst_dir)
        except (IOError, OSError) as e:
            xbmc.log("{}: Could not create destination directory: {}".format(LOG_PREFIX, e), xbmc.LOGERROR)
            return

    if os.path.isfile(json_path):
        try:
            shutil.copy2(json_path, json_path + ".bak")
        except (IOError, OSError) as e:
            xbmc.log("{}: Could not back up existing file: {}".format(LOG_PREFIX, e), xbmc.LOGWARNING)

    try:
        shutil.copy2(src_path, json_path)
        xbmc.log("{}: Default widgets deployed to '{}'.".format(LOG_PREFIX, json_path), xbmc.LOGINFO)
    except (IOError, OSError) as e:
        xbmc.log("{}: Could not copy default file: {}".format(LOG_PREFIX, e), xbmc.LOGERROR)
        return

    xbmc.executebuiltin(
        'RunScript(script.skinshortcuts,type=buildxml&mainmenuID=9000&group=mainmenu|shortcuts)'
    )
    xbmc.sleep(2000)

    toast("Madnox", T(32466), 7000)
