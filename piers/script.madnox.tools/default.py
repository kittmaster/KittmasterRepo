"""Madnox Tools (script.madnox.tools): the Madnox skin's maintenance page engine and the optional extras installer.

Published in KittmasterRepo only, never in Kodi's official repository. The skin shows these features only when
System.HasAddon(script.madnox.tools) is true.

    RunScript(script.madnox.tools,action=maintenance,cmd=check|scan|clean[,target=...])
    RunScript(script.madnox.tools,action=install_extras[,confirmed=1|cmd=repos])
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
    if action == 'maintenance':
        from resources.lib import maintenance
        maintenance.run(params)
    elif action == 'install_extras':
        from resources.lib import install_extras
        install_extras.run(params)
    elif action:
        xbmc.log(f'[script.madnox.tools] unknown action: {action}', xbmc.LOGWARNING)


if __name__ == '__main__':
    main()
