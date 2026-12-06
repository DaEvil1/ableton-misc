"""FirstLoop panel: a page in your browser with the MPD218 pad map, what
FirstLoop is doing right now, and its settings.

Start it with:   pythonw firstloop\\panel.py     (no window; or python for a console)
It opens http://localhost:8218 in your browser. Close the tab and the
panel stops by itself a minute later.

It runs next to Live, not inside it: FirstLoop writes a small status file
that this panel reads, and the panel writes settings.json, which FirstLoop
reloads within a second. Pad layout, MIDI channel and trigger type only
change when Live restarts. Only plain Python 3 is needed.
"""
import argparse
import json
import os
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

    def log_message(self, *args):       # keep the console quiet
        pass

    def _send(self, code, body, ctype='application/json'):
        data = body if isinstance(body, bytes) else json.dumps(body).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', ctype + '; charset=utf-8')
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


def main():
    ap = argparse.ArgumentParser(description='FirstLoop panel')
    ap.add_argument('--port', type=int, default=PORT)
    ap.add_argument('--settings', help='settings file (default: settings.json next to this file)')
    ap.add_argument('--status', help="FirstLoop's status file (default: %s)" % S.STATUS_PATH)
    ap.add_argument('--no-browser', action='store_true', help="don't open the page")
    ap.add_argument('--stay', action='store_true', help="keep running after the tab is closed")
    args = ap.parse_args()
    url = 'http://localhost:%d/' % args.port
    try:
        server = PanelServer(args.port, args.settings, args.status)
    except OSError:             # already running: just show it
        if not args.no_browser:
            webbrowser.open(url)
        return
    if not args.no_browser:
        threading.Timer(0.3, webbrowser.open, (url,)).start()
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
