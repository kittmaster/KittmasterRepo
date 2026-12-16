"""Madnox Tools (script.madnox.tools): the Madnox skin's maintenance page engine and the optional extras installer.

Published in KittmasterRepo only, never in Kodi's official repository. The skin shows these features only when
System.HasAddon(script.madnox.tools) is true.

    RunScript(script.madnox.tools,action=maintenance,cmd=check|scan|clean[,target=...])
    RunScript(script.madnox.tools,action=install_extras[,confirmed=1|cmd=repos])
    RunScript(script.madnox.tools,action=migrate_v2[,mode=auto|confirmed=1])     Omega (v2) menus -> v3 (Piers)
    RunScript(script.madnox.tools,action=migrate_bgs[,mode=auto])                 old background paths in v2 menus
    RunScript(script.madnox.tools,action=check_widgets|deploy_default_widgets)  the skin's default widgets
    RunScript(script.madnox.tools,action=menus,cmd=attach|restore|probe)          presets + setup wizard
    RunScript(script.madnox.tools,action=dev,cmd=...)                             hidden dev mode snapshots
"""
import sys

import xbmc


def get_params():
    params = {}
    current_key = None
    for arg in sys.argv[1:]:
        clean_arg = arg.strip().rstrip(',')
        if '=' in clean_arg:
            key, val = clean_arg.split('=', 1)
            current_key = key.strip().lower()
            params[current_key] = val.strip()
        elif current_key:
            params[current_key] += ',' + clean_arg.strip()
    return params


def main():
    params = get_params()
    action = params.get('action', '').strip()
    from resources.lib import lane
    if lane.blocked(action):
        return
    if action == 'maintenance':
        from resources.lib import maintenance
        maintenance.run(params)
    elif action == 'install_extras':
        from resources.lib import install_extras
        install_extras.run(params)
    # Skin Shortcuts menu tools: moved from the Madnox Skin Helper 2026-12-16, because the Kodi repository's
    # helper may not change Skin Shortcuts' saved menus (xbmc/repo-scripts#3034)
    elif action == 'migrate_v2':
        from resources.lib import migrate_v2_to_v3
        migrate_v2_to_v3.run(params)
    elif action == 'migrate_bgs':
        from resources.lib import migrate_bgs
        migrate_bgs.run(params)
    elif action == 'deploy_default_widgets':
        from resources.lib import deploy_default_widgets
        deploy_default_widgets.run(params)
    elif action == 'check_widgets':
        from resources.lib import check_widgets
        check_widgets.run(params)
    elif action == 'menus':
        from resources.lib import menus
        menus.run(params)
    elif action == 'dev':
        from resources.lib import dev_snapshot
        dev_snapshot.run(params)
    elif action:
        xbmc.log(f'[script.madnox.tools] unknown action: {action}', xbmc.LOGWARNING)


if __name__ == '__main__':
    main()
