#!/usr/bin/env python3
"""
Local development server: serves the website (docs/) and every API route in one
process, so the full lobby -> draft -> deck flow can be tested without deploying.

    python dev_server.py            # http://localhost:8000
    python dev_server.py --port 9000
    python dev_server.py --fast     # 8s pick timer + 2s start delay defaults, for testing

Storage is in-memory (restart = clean slate). The site detects localhost and
calls /api on this server instead of the production Vercel API.
"""

import argparse
import json
import os
import socket
import sys
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

# The API modules print emoji; don't crash on Windows consoles without UTF-8.
for stream in (sys.stdout, sys.stderr):
    try:
        stream.reconfigure(encoding='utf-8', errors='replace')
    except AttributeError:
        pass

# Force in-memory storage locally, even if Redis env vars are present.
for var in ('KV_URL', 'REDIS_URL', 'KV_REST_API_URL', 'KV_REST_API_TOKEN'):
    os.environ.pop(var, None)

from api import draft as draft_api  # noqa: E402
from api import draft_engine  # noqa: E402
from api import sessions as sessions_api  # noqa: E402


class DevHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT / 'docs'), **kwargs)

    def end_headers(self):
        # Never cache during development
        self.send_header('Cache-Control', 'no-store')
        super().end_headers()

    def log_message(self, fmt, *args):
        if '/api/draft/state' in str(args[0] if args else ''):
            return  # polling is noisy
        super().log_message(fmt, *args)

    def _delegate(self, handler_cls, method):
        """Run a Vercel-style BaseHTTPRequestHandler subclass on this request."""
        original = self.__class__
        self.__class__ = type('Delegate', (handler_cls,), {})
        try:
            getattr(self, f'do_{method}')()
        finally:
            self.__class__ = original

    def _route(self, method):
        path = urlparse(self.path).path
        if path.startswith('/api/draft'):
            return self._delegate(draft_api.handler, method)
        if path.startswith('/api/sessions') or path.startswith('/api/account'):
            return self._delegate(draft_api.handler, method)    # as in production: one function serves all
        if method == 'GET':
            return super().do_GET()
        self.send_error(404)

    def do_GET(self):
        self._route('GET')

    def do_POST(self):
        self._route('POST')

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.end_headers()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument('--fast', action='store_true', help='short default timers for testing')
    parser.add_argument('--dev-login', action='store_true', help='a fake "Dev sign-in" to try the optional accounts locally')
    args = parser.parse_args()
    if args.dev_login:
        os.environ['EDH_DEV_LOGIN'] = '1'
        os.environ['GOOGLE_CLIENT_ID'] = ''          # the fake sign-in shows only when Google's is off
    if args.fast:
        draft_engine.DEFAULT_SETTINGS.update(pickSeconds=8, startDelaySeconds=2)
    server = ThreadingHTTPServer(('127.0.0.1', args.port), DevHandler)
    # Also listen on IPv6 loopback: on Windows "localhost" tries ::1 first and would
    # otherwise stall ~2s per request before falling back to 127.0.0.1.
    try:
        class V6Server(ThreadingHTTPServer):
            address_family = socket.AF_INET6
        v6 = V6Server(('::1', args.port), DevHandler)
        threading.Thread(target=v6.serve_forever, daemon=True).start()
    except OSError:
        pass
    print(f'EDH Randomizer dev server on http://localhost:{args.port}  (Ctrl+C to stop)')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
