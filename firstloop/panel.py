"""FirstLoop panel: a page in your browser with the MPD218 pad map, what
FirstLoop is doing right now, and its settings.

Start it with:   pythonw firstloop\\panel.py     (no window; or python for a console)
It opens http://localhost:8218 in a window of its own (Chrome or Edge in
app mode; --tab for a normal browser tab). Close it and the panel stops by
itself a minute later.

Shortcuts with the FirstLoop icon (firstloop.ico, drawn by make_icon.py):
                 python firstloop\\panel.py --shortcuts on     (off removes them)
puts FirstLoop on the Desktop and in the Start menu. Windows doesn't let
programs pin to the taskbar: right-click either one > Pin to taskbar.

Or have Windows start it at login, so http://localhost:8218 always works
(about 14 MB of memory, next to no CPU):
                 python firstloop\\panel.py --autostart on     (off removes it)

It runs next to Live, not inside it: FirstLoop writes a small status file
that this panel reads, and the panel writes settings.json, which FirstLoop
reloads within a second. Pad layout, MIDI channel and trigger type only
change when Live restarts. Only plain Python 3 is needed.
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import settings as S  # noqa: E402

PORT = 8218
STALE_SECONDS = 10.0       # FirstLoop rewrites the status every 3 s while Live runs
IDLE_EXIT_SECONDS = 60.0   # the page asks several times a second; quiet this long = tab closed
PAGE = os.path.join(HERE, 'panel.html')
ICON = os.path.join(HERE, 'firstloop.ico')
PROGRAMS = os.path.join(os.environ.get('APPDATA', ''), 'Microsoft', 'Windows', 'Start Menu', 'Programs')
STARTUP_LINK = os.path.join(PROGRAMS, 'Startup', 'FirstLoop panel.lnk')
START_MENU_LINK = os.path.join(PROGRAMS, 'FirstLoop.lnk')
WINDOW_SIZE = (1140, 820)
# browsers that can show a page as an app window, without tabs and address bar
APP_BROWSERS = [os.path.join(os.environ.get(base, ''), *rest) for base, *rest in (
    ('PROGRAMFILES', 'Google', 'Chrome', 'Application', 'chrome.exe'),
    ('PROGRAMFILES(X86)', 'Google', 'Chrome', 'Application', 'chrome.exe'),
    ('LOCALAPPDATA', 'Google', 'Chrome', 'Application', 'chrome.exe'),
    ('PROGRAMFILES(X86)', 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
    ('PROGRAMFILES', 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
)]


def read_status(path):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def live_state(status, now=None):
    """'running', 'stopped' or 'unknown' (no status yet, or too old)."""
    if not status:
        return 'unknown'
    if not status.get('running'):
        return 'stopped'
    age = (now or time.time()) - status.get('time', 0)
    return 'running' if age < STALE_SECONDS else 'unknown'


class Handler(BaseHTTPRequestHandler):
    server_version = 'FirstLoopPanel'
    protocol_version = 'HTTP/1.1'      # keep-alive: the page polls over one connection

    def log_message(self, *args):       # keep the console quiet
        pass

    def _send(self, code, body, ctype='application/json'):
        data = body if isinstance(body, bytes) else json.dumps(body).encode('utf-8')
        self.send_response(code)
        text = ctype.startswith('text/') or ctype == 'application/json'
        self.send_header('Content-Type', ctype + ('; charset=utf-8' if text else ''))
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.server.last_request = time.time()
        path = self.path.split('?')[0]
        if path == '/':
            with open(PAGE, 'rb') as f:
                self._send(200, f.read(), 'text/html')
        elif path == '/api/state':
            self._send(200, self.server.state())
        elif path == '/favicon.ico':
            with open(ICON, 'rb') as f:
                self._send(200, f.read(), 'image/x-icon')
        else:
            self._send(404, {'error': 'not found'})

    def do_POST(self):
        self.server.last_request = time.time()
        if self.path != '/api/settings':
            return self._send(404, {'error': 'not found'})
        # only this page may change settings, not some other site in the browser
        origin = self.headers.get('Origin')
        if origin and origin not in self.server.origins():
            return self._send(403, {'problems': ['not allowed from %s' % origin]})
        if not self.headers.get('Content-Type', '').startswith('application/json'):
            return self._send(415, {'problems': ['expected JSON']})
        try:
            length = int(self.headers.get('Content-Length', 0))
            raw = json.loads(self.rfile.read(length).decode('utf-8'))
        except (ValueError, UnicodeDecodeError):
            return self._send(400, {'problems': ['the request was not valid JSON']})
        cfg, problems = S.check(raw)
        if problems:
            return self._send(400, {'problems': problems})
        S.save(cfg, self.server.settings_path)
        self._send(200, self.server.state())


class PanelServer(ThreadingHTTPServer):
    daemon_threads = True
    # on Windows, address reuse lets a second panel bind the same port, so
    # the "already running: just open the page" check would never trigger
    allow_reuse_address = sys.platform != 'win32'

    def __init__(self, port, settings_path=None, status_path=None):
        ThreadingHTTPServer.__init__(self, ('127.0.0.1', port), Handler)
        self.settings_path = settings_path or S.SETTINGS_PATH
        self.status_path = status_path or S.STATUS_PATH
        self.last_request = time.time()

    def origins(self):
        port = self.server_address[1]
        return ('http://127.0.0.1:%d' % port, 'http://localhost:%d' % port)

    def state(self):
        saved, problems = S.load(self.settings_path)
        status = read_status(self.status_path)
        return {
            'live': live_state(status),
            'status': status,
            'settings': saved,
            'settings_problems': problems,
            'defaults': S.DEFAULTS,
            'restart_keys': list(S.RESTART_KEYS),
            'settings_file': self.settings_path,
        }


def pythonw():
    exe = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')
    return exe if os.path.exists(exe) else sys.executable


def make_shortcut(link, args, description, minimized=False):
    """A Windows shortcut that runs this panel with args, with the FirstLoop icon."""
    os.makedirs(os.path.dirname(link), exist_ok=True)
    # values go in through the environment, so no quoting trouble in PowerShell
    script = ('$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:FL_LINK); '
              '$s.TargetPath = $env:FL_TARGET; $s.Arguments = $env:FL_ARGS; '
              '$s.WorkingDirectory = $env:FL_DIR; $s.IconLocation = $env:FL_ICON + ",0"; '
              '$s.Description = $env:FL_DESC; $s.WindowStyle = [int]$env:FL_STYLE; $s.Save()')
    env = dict(os.environ, FL_LINK=link, FL_TARGET=pythonw(),
               FL_ARGS=('"%s" ' % os.path.abspath(__file__) + args).strip(),
               FL_DIR=HERE, FL_ICON=ICON, FL_DESC=description, FL_STYLE='7' if minimized else '1')
    subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', script],
                   env=env, check=True)


def desktop_folder():
    # ask Windows: the Desktop may have been moved, e.g. into OneDrive
    out = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command',
                          "[Environment]::GetFolderPath('Desktop')"],
                         capture_output=True, text=True, check=True)
    return out.stdout.strip()


def port_args(port):
    return ' --port %d' % port if port != PORT else ''


def set_autostart(on, port=PORT):
    """Add or remove a shortcut in the Windows Startup folder that runs the
    panel at login without a window and without opening the browser."""
    if not on:
        if os.path.exists(STARTUP_LINK):
            os.remove(STARTUP_LINK)
            return 'Removed %s. A panel already running keeps running until you log out.' % STARTUP_LINK
        return 'There was no autostart shortcut.'
    make_shortcut(STARTUP_LINK, '--stay --no-browser' + port_args(port),
                  'FirstLoop panel on http://localhost:%d' % port, minimized=True)
    os.startfile(STARTUP_LINK)          # and start it now
    return 'Added %s: the panel now runs from login on http://localhost:%d' % (STARTUP_LINK, port)


def set_shortcuts(on, port=PORT):
    """Add or remove the FirstLoop shortcuts on the Desktop and in the Start menu."""
    links = [os.path.join(desktop_folder(), 'FirstLoop.lnk'), START_MENU_LINK]
    done = []
    for link in links:
        if on:
            make_shortcut(link, port_args(port), 'FirstLoop: MPD218 pads, what FirstLoop is doing, settings')
            done.append(link)
        elif os.path.exists(link):
            os.remove(link)
            done.append(link)
    if not on:
        return ('Removed ' + ' and '.join(done)) if done else 'There were no shortcuts.'
    return ('Added ' + ' and '.join(done) +
            '\nTo pin it to the taskbar: right-click either one > Pin to taskbar '
            '(in the Start menu: All apps > FirstLoop > right-click > Pin to taskbar).')


def app_browser():
    for exe in APP_BROWSERS:
        if os.path.exists(exe):
            return exe
    return None


def open_page(url, tab=False):
    """Show the panel in a window of its own if Chrome or Edge is there,
    otherwise in a tab of the default browser."""
    exe = None if tab else app_browser()
    if exe:
        try:
            subprocess.Popen([exe, '--app=' + url, '--window-size=%d,%d' % WINDOW_SIZE])
            return
        except OSError:
            pass
    webbrowser.open(url)


def main():
    ap = argparse.ArgumentParser(description='FirstLoop panel')
    ap.add_argument('--port', type=int, default=PORT)
    ap.add_argument('--settings', help='settings file (default: settings.json next to this file)')
    ap.add_argument('--status', help="FirstLoop's status file (default: %s)" % S.STATUS_PATH)
    ap.add_argument('--no-browser', action='store_true', help="don't open the page")
    ap.add_argument('--tab', action='store_true',
                    help='open the page in a normal browser tab instead of a window of its own')
    ap.add_argument('--stay', action='store_true', help="keep running after the tab is closed")
    ap.add_argument('--autostart', choices=('on', 'off'),
                    help='start the panel at Windows login (in the background), or stop doing so')
    ap.add_argument('--shortcuts', choices=('on', 'off'),
                    help='add or remove the FirstLoop shortcuts on the Desktop and in the Start menu')
    args = ap.parse_args()
    if args.autostart:
        print(set_autostart(args.autostart == 'on', args.port))
        return
    if args.shortcuts:
        print(set_shortcuts(args.shortcuts == 'on', args.port))
        return
    url = 'http://localhost:%d/' % args.port
    try:
        server = PanelServer(args.port, args.settings, args.status)
    except OSError:             # already running: just show it
        if not args.no_browser:
            open_page(url, args.tab)
        return
    if not args.no_browser:
        threading.Timer(0.3, open_page, (url, args.tab)).start()
    if not args.stay:
        def watchdog():
            while time.time() - server.last_request < IDLE_EXIT_SECONDS:
                time.sleep(5)
            server.shutdown()
        threading.Thread(target=watchdog, daemon=True).start()
    print('FirstLoop panel on %s (Ctrl+C to stop)' % url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    server.server_close()


if __name__ == '__main__':
    main()
