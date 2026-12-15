import xbmc
import xbmcgui
import xbmcvfs
import xbmcaddon
import os
import re
import time
import datetime
import sqlite3

# Madnox maintenance (roadmap item 19, replaces script.ezmaintenanceplus).
# Design rules (the point of the rewrite; EZ's startup scan + modal "Autocleaner" dialog hung boots on window 1103):
#   - nothing runs at boot: Home.xml onload arms a one-shot AlarmClock (30 s) that runs cmd=check once per session,
#     and check also waits for the user to be idle and nothing playing;
#   - sizes are only counted when the Maintenance page opens (cmd=scan) or by that check, never at startup;
#   - no modal dialogs from the automatic path, only toasts + the badge (Skin.String(MaintAlert)) on
#     Skin settings > Advanced > Maintenance. Every manual Clean click asks yes/no first (No focused, no undo);
#   - nothing is cleaned while something is playing; every loop respects monitor.abortRequested().
# Thumbnails: a cached image is a Textures<N>.db row + a file. Rows are removed FIRST (committed), then the file,
# so Kodi never points at a missing file; a crash in between only leaves an orphan file, which the next
# "old thumbnails" clean picks up.
# Page = include MaintenanceSettings in dialog 1111 (Includes_CustomSelect.xml). Home properties it reads:
#   Madnox.Maint.<Packages|Cache|OldThumbs|Thumbs|Total> (display text), Madnox.Maint.<Packages|Thumbs>Over ('1')

HOME = xbmcgui.Window(10000)
PROP = 'Madnox.Maint.'
STALE_DAYS = 30
ORPHAN_AGE = 86400  # a file not in the DB is only an orphan once it is a day old (Kodi may still be writing it)
DEFAULT_ALERT_PACKAGES = 250  # MB
DEFAULT_ALERT_THUMBS = 3000  # MB
HEX_DIRS = set('0123456789abcdef')
SKIP_EXT = ('.rar',)  # never touch the user's .rar snapshots, wherever they are


def S(string_id):
    # Kodi reads an add-on's strings once per run: ids added while Kodi is up come back '' until a restart.
    # Fall back to English so a stale cache can never break a message (an empty confirm text crashed the gate).
    return xbmcaddon.Addon('script.madnox.strings').getLocalizedString(string_id) or FALLBACK.get(string_id, '')


FALLBACK = {
    32001: 'Maintenance', 32003: 'Add-on packages', 32017: 'Counting...', 32019: 'Cleaning...', 32020: 'Freed %s',
    32021: 'Over the limit: %s. See Skin settings > Advanced > Maintenance', 32031: 'Nothing to clean',
    32032: 'Not while something is playing', 32033: 'Thumbnails', 32034: 'Are you sure?',
    32022: 'Delete ALL cached thumbnails (%s)? Kodi fetches the art again as you browse, which can be slow on a big library.[CR][B]This cannot be undone.[/B]',
    32035: 'Delete all add-on packages (%s)? Kodi keeps these zips so add-ons can be rolled back to an older version.[CR][B]This cannot be undone.[/B]',
    32036: 'Delete cache and temp files (%s)?[CR][B]This cannot be undone.[/B]',
    32037: 'Delete old thumbnails (%s)? Kodi fetches the art again if it is shown.[CR][B]This cannot be undone.[/B]',
    32038: 'Delete add-on packages, cache and old thumbnails (%s)?[CR][B]This cannot be undone.[/B]',
}


def log(msg):
    xbmc.log('[Madnox Maintenance] %s' % msg, level=xbmc.LOGINFO)


def skin_string(name):
    return xbmc.getInfoLabel('Skin.String(%s)' % name)


def set_skin_string(name, value):
    xbmc.executebuiltin('Skin.SetString(%s,%s)' % (name, value))


def alert_mb(name, default):
    try:
        value = int(skin_string(name))
        return value if value > 0 else default
    except ValueError:
        return default


def playing():
    return xbmc.getCondVisibility('Player.HasMedia')


def notify(text, force=False):
    # toast only (non-modal). force = the user's own click; automatic messages obey the Notify switch
    if force or not xbmc.getCondVisibility('Skin.HasSetting(MaintNoNotify)'):
        xbmcgui.Dialog().notification(S(32001), text, 'special://skin/resources/icon.png', 6000)


def fmt_size(size):
    mb = size / 1048576.0
    if size <= 0:
        return '0 MB'
    if mb < 1:
        return '< 1 MB'
    if mb < 1024:
        return '%d MB' % round(mb)
    return '%.1f GB' % (mb / 1024)


def today():
    return datetime.date.today().isoformat()


# --- locations ---

def path(special):
    return xbmcvfs.translatePath(special)


def packages_dir():
    return path('special://home/addons/packages')


def cache_dirs():
    # On Windows special://temp IS special://home/cache; elsewhere they differ. Same folder only once.
    seen, out = set(), []
    for special in ('special://home/cache', 'special://temp'):
        folder = os.path.normcase(os.path.normpath(path(special)))
        if folder not in seen and os.path.isdir(folder):
            seen.add(folder)
            out.append(path(special))
    return out


def thumbs_dir():
    return path('special://thumbnails')


def textures_db():
    # Kodi 21 = Textures13.db, Kodi 22 = Textures14.db: take the highest number present
    folder = path('special://database')
    best, best_n = None, -1
    try:
        for name in os.listdir(folder):
            m = re.match(r'^Textures(\d+)\.db$', name)
            if m and int(m.group(1)) > best_n:
                best, best_n = os.path.join(folder, name), int(m.group(1))
    except OSError:
        pass
    return best


def connect():
    db = textures_db()
    if not db:
        return None
    con = sqlite3.connect(db, timeout=20)  # Kodi keeps its own connection open; wait out its short write locks
    return con


# --- counting ---

class Stop(Exception):
    pass


def walk_files(folder, stop=None):
    """Yield (path, size, mtime) for every file under folder. stop() -> True aborts (Stop)."""
    stack = [folder]
    n = 0
    while stack:
        current = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            n += 1
            if stop and n % 500 == 0 and stop():
                raise Stop()
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(entry.path)
                elif entry.is_file(follow_symlinks=False):
                    if entry.name.lower().endswith(SKIP_EXT):
                        continue
                    # a real lstat, not entry.stat(): Kodi 21's Python 3.8 on Windows returns st_size 0 from the
                    # scandir cache (every folder counted as 0 MB in Omega)
                    st = os.lstat(entry.path)
                    yield entry.path, st.st_size, st.st_mtime
            except OSError:
                continue


def folder_size(folder, stop=None, limit=None, progress=None):
    """Bytes under folder. limit (bytes): stop counting once over it (the check only needs over/under)."""
    total = 0
    last = time.time()
    if not folder or not os.path.isdir(folder):
        return 0
    for _p, size, _m in walk_files(folder, stop):
        total += size
        if limit is not None and total > limit:
            return total
        if progress and time.time() - last > 0.5:
            progress(total)
            last = time.time()
    return total


def cutoff():
    return (datetime.datetime.now() - datetime.timedelta(days=STALE_DAYS)).strftime('%Y-%m-%d %H:%M:%S')


def stale_rows(con):
    """[(id, cachedurl)] for textures whose newest use is older than STALE_DAYS (NULL = keep)."""
    sql = ('SELECT t.id, t.cachedurl FROM texture t '
           'WHERE (SELECT max(s.lastusetime) FROM sizes s WHERE s.idtexture = t.id) < ?')
    return con.execute(sql, (cutoff(),)).fetchall()


def orphan_files(con, stop=None):
    """Files in the hex Thumbnails folders that no texture row points at (and at least a day old)."""
    known = set()
    for (cached,) in con.execute('SELECT cachedurl FROM texture'):
        if cached:
            known.add(os.path.normcase(cached.replace('\\', '/')))
    root = thumbs_dir()
    now = time.time()
    out = []
    for sub in sorted(HEX_DIRS):
        folder = os.path.join(root, sub)
        if not os.path.isdir(folder):
            continue
        for p, size, mtime in walk_files(folder, stop):
            rel = os.path.normcase(os.path.relpath(p, root).replace('\\', '/'))
            if rel not in known and now - mtime > ORPHAN_AGE:
                out.append((p, size))
    return out


def old_thumbs(stop=None):
    """(stale rows, orphan files, bytes, file count) for the 'old thumbnails' clean."""
    con = connect()
    if con is None:
        return [], [], 0, 0
    try:
        rows = stale_rows(con)
        orphans = orphan_files(con, stop)
    finally:
        con.close()
    root = thumbs_dir()
    size = 0
    for _id, cached in rows:
        try:
            size += os.path.getsize(os.path.join(root, cached))
        except (OSError, TypeError):
            pass
    size += sum(s for _p, s in orphans)
    return rows, orphans, size, len(rows) + len(orphans)


# --- cleaning ---

def delete_file(p):
    try:
        size = os.path.getsize(p)
        os.remove(p)
        return size
    except OSError:
        return 0  # in use (the log, an open cache file) or already gone


def empty_folder(folder, keep_dirs=False):
    """Delete every file under folder (skips locked files and .rar), then the empty sub-folders. Bytes freed."""
    freed = 0
    if not folder or not os.path.isdir(folder):
        return 0
    monitor = xbmc.Monitor()
    for p, _s, _m in list(walk_files(folder)):
        if monitor.abortRequested():
            break
        freed += delete_file(p)
    if not keep_dirs:
        for current, dirs, _files in os.walk(folder, topdown=False):
            for d in dirs:
                try:
                    os.rmdir(os.path.join(current, d))
                except OSError:
                    pass
    return freed


def clean_packages():
    return empty_folder(packages_dir())


def clean_cache():
    return sum(empty_folder(d) for d in cache_dirs())


def clean_old_thumbs():
    rows, orphans, _size, _n = old_thumbs()
    root = thumbs_dir()
    freed = 0
    monitor = xbmc.Monitor()
    con = connect()
    if con is not None and rows:
        try:
            for i in range(0, len(rows), 500):
                if monitor.abortRequested():
                    break
                batch = rows[i:i + 500]
                # rows first (trigger textureDelete removes their sizes rows), then the files
                con.executemany('DELETE FROM texture WHERE id = ?', [(r[0],) for r in batch])
                con.commit()
                for _id, cached in batch:
                    if cached:
                        freed += delete_file(os.path.join(root, cached))
        finally:
            con.close()
    for p, _s in orphans:
        if monitor.abortRequested():
            break
        freed += delete_file(p)
    log('old thumbnails: %d rows, %d orphans, %s' % (len(rows), len(orphans), fmt_size(freed)))
    return freed


def clean_all_thumbs():
    con = connect()
    if con is not None:
        try:
            con.execute('DELETE FROM texture')  # trigger clears sizes
            con.execute('DELETE FROM path')  # cached folder thumbs point at textures too
            con.commit()
            try:
                con.execute('VACUUM')  # needs a moment without Kodi's lock; a smaller DB is only a bonus
            except sqlite3.Error:
                pass
        finally:
            con.close()
    # hex folders only: Thumbnails/Video/Bookmarks etc. belong to the video database
    root = thumbs_dir()
    freed = sum(empty_folder(os.path.join(root, sub), keep_dirs=True) for sub in sorted(HEX_DIRS))
    log('all thumbnails: %s' % fmt_size(freed))
    return freed


def clean_routine():
    """'Clean all' = packages + cache + old thumbnails. Never all thumbnails."""
    return clean_packages() + clean_cache() + clean_old_thumbs()


# --- page ---

def set_prop(name, value):
    HOME.setProperty(PROP + name, value)


def clear_props():
    for name in ('Packages', 'Cache', 'OldThumbs', 'Thumbs', 'Total', 'PackagesOver', 'ThumbsOver'):
        HOME.clearProperty(PROP + name)


def page_open():
    return xbmc.getCondVisibility('Window.IsActive(1111) + String.IsEqual(Window(Home).Property(CustomSelectPage),maintenance)')


def scan():
    """Fill the page's sizes, one row at a time. A newer scan (or closing the page) stops this one."""
    token = str(time.time())
    set_prop('ScanToken', token)
    monitor = xbmc.Monitor()

    def stop():
        return monitor.abortRequested() or HOME.getProperty(PROP + 'ScanToken') != token or not page_open()

    # started just BEFORE ActivateWindow(1111) (the dialog is modal: actions after it wait for it to close).
    # Wait for the page; the first open after a Kodi start loads the big include file, so allow 5 s
    for _ in range(50):
        if page_open() or monitor.waitForAbort(0.1):
            break
    started = time.time()
    counting = S(32017)
    clear_props()
    for name in ('Packages', 'Cache', 'OldThumbs', 'Thumbs', 'Total'):
        set_prop(name, counting)
    try:
        packages = folder_size(packages_dir(), stop)
        set_prop('Packages', fmt_size(packages))
        if packages > alert_mb('MaintAlertPackages', DEFAULT_ALERT_PACKAGES) * 1048576:
            set_prop('PackagesOver', '1')
        cache = sum(folder_size(d, stop) for d in cache_dirs())
        set_prop('Cache', fmt_size(cache))
        thumbs = folder_size(thumbs_dir(), stop, progress=lambda b: set_prop('Thumbs', '%s  %s' % (counting, fmt_size(b))))
        set_prop('Thumbs', fmt_size(thumbs))
        thumbs_over = thumbs > alert_mb('MaintAlertThumbs', DEFAULT_ALERT_THUMBS) * 1048576
        if thumbs_over:
            set_prop('ThumbsOver', '1')
        _rows, _orphans, old, count = old_thumbs(stop)
        set_prop('OldThumbs', '%s  (%d)' % (fmt_size(old), count) if count else fmt_size(0))
        set_prop('Total', fmt_size(packages + cache + old))
        update_alert(packages > alert_mb('MaintAlertPackages', DEFAULT_ALERT_PACKAGES) * 1048576, thumbs_over)
        log('scan done in %.1f s: packages %s, cache %s, thumbnails %s, old %s (%d)' % (
            time.time() - started, fmt_size(packages), fmt_size(cache), fmt_size(thumbs), fmt_size(old), count))
    except Stop:
        log('scan stopped after %.1f s (page closed, newer scan or a clean)' % (time.time() - started))


def update_alert(packages_over, thumbs_over):
    over = [S(32003)] * bool(packages_over) + [S(32033)] * bool(thumbs_over)
    if over:
        set_skin_string('MaintAlert', len(over))
    else:
        xbmc.executebuiltin('Skin.Reset(MaintAlert)')
    return over


CONFIRM = {'packages': 32035, 'cache': 32036, 'oldthumbs': 32037, 'thumbs': 32022, 'all': 32038}


def confirm(target, label):
    """Every manual clean is a yes/no with No focused (there is no undo; a stray OK must do nothing).
    The automatic path (check) never asks: it must not block, that is what hung boots with EZ."""
    shown = HOME.getProperty(PROP + label)
    size = shown if shown and not shown.startswith((S(32017), S(32019))) else '...'
    text = S(CONFIRM[target])
    try:
        text = text % size
    except (TypeError, ValueError):
        text = FALLBACK[CONFIRM[target]] % size  # a translation without (or with a broken) %s
    try:
        return xbmcgui.Dialog().yesno(S(32034), text, defaultbutton=xbmcgui.DLG_YESNO_NO_BTN)
    except Exception as e:
        log('confirm failed, treated as No: %s' % e)  # any failure here = No, never a delete
        return False


def run_clean(target):
    if playing():
        notify(S(32032), force=True)
        return
    if HOME.getProperty(PROP + 'Busy'):
        return
    label = {'packages': 'Packages', 'cache': 'Cache', 'oldthumbs': 'OldThumbs', 'thumbs': 'Thumbs', 'all': 'Total'}.get(target)
    if not label or not confirm(target, label):
        return
    HOME.setProperty(PROP + 'Busy', '1')
    set_prop('ScanToken', 'cleaning')  # stops a running scan
    working = S(32019)
    if label:
        set_prop(label, working)
    try:
        freed = {'packages': clean_packages, 'cache': clean_cache, 'oldthumbs': clean_old_thumbs,
                 'thumbs': clean_all_thumbs, 'all': clean_routine}[target]()
        if target == 'all':
            set_skin_string('MaintLastClean', today())
        notify(S(32020) % fmt_size(freed) if freed else S(32031), force=True)
    except KeyError:
        log('unknown target %s' % target)
    finally:
        HOME.clearProperty(PROP + 'Busy')
    if page_open():
        scan()


# --- automatic check (Home onload alarm, once per session) ---

def wait_idle(monitor, budget=600):
    """Up to budget s for: nothing playing + 20 s without input. False = give up for this session."""
    end = time.time() + budget
    while time.time() < end:
        if not playing() and xbmc.getCondVisibility('System.IdleTime(20)'):
            return True
        if monitor.waitForAbort(10):
            return False
    return False


def check():
    if HOME.getProperty(PROP + 'Checked'):
        return
    HOME.setProperty(PROP + 'Checked', '1')
    monitor = xbmc.Monitor()
    days = skin_string('MaintAutoDays')
    last = skin_string('MaintLastClean')
    due = False
    if days.isdigit():
        try:
            due = not last or (datetime.date.today() - datetime.date.fromisoformat(last)).days >= int(days)
        except ValueError:
            due = True
    if not due and skin_string('MaintLastCheck') == today():
        return  # sizes checked once a day at most
    if not wait_idle(monitor):
        log('check skipped: never idle / playing')
        return

    def stop():
        return monitor.abortRequested() or playing()

    try:
        if due:
            HOME.setProperty(PROP + 'Busy', '1')
            try:
                freed = clean_routine()
            finally:
                HOME.clearProperty(PROP + 'Busy')
            set_skin_string('MaintLastClean', today())
            log('auto-clean freed %s' % fmt_size(freed))
            if freed:
                notify(S(32020) % fmt_size(freed))
        limit_p = alert_mb('MaintAlertPackages', DEFAULT_ALERT_PACKAGES) * 1048576
        limit_t = alert_mb('MaintAlertThumbs', DEFAULT_ALERT_THUMBS) * 1048576
        packages_over = folder_size(packages_dir(), stop, limit=limit_p) > limit_p
        thumbs_over = folder_size(thumbs_dir(), stop, limit=limit_t) > limit_t
    except Stop:
        log('check stopped: playback started')
        return
    set_skin_string('MaintLastCheck', today())
    over = update_alert(packages_over, thumbs_over)
    if over:
        notify(S(32021) % ', '.join(over))


def run(params):
    cmd = params.get('cmd', '')
    if cmd == 'scan':
        scan()
    elif cmd == 'clean':
        run_clean(params.get('target', ''))
    elif cmd == 'check':
        check()
