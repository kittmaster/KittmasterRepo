import xbmc

from resources.lib.texts import S, T, toast

def run(params):
    # 1. Try to get path from the parameters passed
    trailer_path = params.get('path', '').strip('"')

    # 2. FALLBACK: If path is empty, try to get it directly from Kodi
    if not trailer_path:
        trailer_path = xbmc.getInfoLabel('ListItem.Trailer')
    
    # 3. If still empty, the movie actually has no trailer assigned
    if not trailer_path:
        xbmc.log("[play_trailer] No trailer found for this item.", xbmc.LOGWARNING)
        toast(S(20410), T(32471))
        return

    # Proceed with playback
    xbmc.executebuiltin("Dialog.Close(MovieInformation)")
    # Player().play, not the PlayMedia builtin: a comma in the path ("Good, the Bad ...") cut it there
    xbmc.Player().play(trailer_path)

    monitor = xbmc.Monitor()
    # First wait for the trailer to start (a plugin trailer or a cold network start can take many seconds),
    # then for it to end; only then reopen the info screen.
    started = False
    for _ in range(60):  # up to 30 s
        if xbmc.getCondVisibility("Player.HasVideo"):
            started = True
            break
        if monitor.waitForAbort(0.5):
            return
    while started and xbmc.getCondVisibility("Player.HasVideo"):
        if monitor.waitForAbort(0.5):
            return
    if not monitor.waitForAbort(0.5):
        xbmc.executebuiltin("Action(Info)")