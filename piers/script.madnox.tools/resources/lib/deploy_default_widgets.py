import os
import shutil
import xbmc
import xbmcgui
import xbmcvfs

from resources.lib.texts import T, toast

LOG_PREFIX = "deploy_default_widgets"

_SRC  = "special://home/addons/script.madnox.tools/resources/lib/skin.madnox.userdata.json"
_DST  = "special://profile/addon_data/script.skinshortcuts/skin.madnox.userdata.json"


def run(params=None):
    dialog = xbmcgui.Dialog()

    confirmed = dialog.yesno("Madnox", T(32467))
    if not confirmed:
        return

    src_path = xbmcvfs.translatePath(_SRC)
    dst_path = xbmcvfs.translatePath(_DST)

    if not os.path.isfile(src_path):
        xbmc.log("{}: Default widget file not found at '{}'.".format(LOG_PREFIX, src_path), xbmc.LOGERROR)
        dialog.ok("Madnox", T(32468))
        return

    # Back up existing file if present
    if os.path.isfile(dst_path):
        bak_path = dst_path + ".bak"
        try:
            shutil.copy2(dst_path, bak_path)
            xbmc.log("{}: Backed up existing file to '{}'.".format(LOG_PREFIX, bak_path), xbmc.LOGINFO)
        except (IOError, OSError) as e:
            xbmc.log("{}: Could not back up existing file: {}".format(LOG_PREFIX, e), xbmc.LOGWARNING)

    # Ensure destination directory exists
    dst_dir = os.path.dirname(dst_path)
    if not os.path.isdir(dst_dir):
        try:
            os.makedirs(dst_dir)
        except (IOError, OSError) as e:
            xbmc.log("{}: Could not create destination directory: {}".format(LOG_PREFIX, e), xbmc.LOGERROR)
            dialog.ok("Madnox", T(32468))
            return

    # Copy default file into place
    try:
        shutil.copy2(src_path, dst_path)
        xbmc.log("{}: Default widgets deployed to '{}'.".format(LOG_PREFIX, dst_path), xbmc.LOGINFO)
    except (IOError, OSError) as e:
        xbmc.log("{}: Could not copy default file: {}".format(LOG_PREFIX, e), xbmc.LOGERROR)
        dialog.ok("Madnox", T(32468))
        return

    # Trigger skinshortcuts rebuild
    xbmc.executebuiltin(
        'RunScript(script.skinshortcuts,type=buildxml&force=true)'   # v3 args (v2 mainmenuID/group are ignored)
    )

    xbmc.sleep(2000)
    toast("Madnox", T(32466), 7000)
