"""Shared fixtures: an in-process dev server with fake card data (no external network)."""

import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import dev_server  # noqa: E402  (forces in-memory storage)
from api import draft as draft_api  # noqa: E402
from api import draft_engine, kvstore  # noqa: E402
from api.draft_engine import DraftEngine  # noqa: E402
from api.kvstore import MemoryStore  # noqa: E402
from tests.test_draft_engine import FakeRecs, fake_theme_builder, perk_pool_builder  # noqa: E402


class Api:
    def __init__(self, base):
        self.base = base

    def call(self, path, body=None, timeout=15):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers={'Content-Type': 'application/json'},
                                     method='POST' if body is not None else 'GET')
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    # lobby helpers
    def create(self, name='Host', draft=None):
        return self.call('/api/sessions/create', {'playerName': name, 'perksCount': 3, 'draftSettings': draft or {}})[1]

    def join(self, code, name):
        return self.call('/api/sessions/join', {'sessionCode': code, 'playerName': name})

    def lock(self, code, pid, i):
        return self.call('/api/sessions/lock-commander', {
            'sessionCode': code, 'playerId': pid,
            'commanderUrl': f'https://edhrec.com/commanders/bot-commander-{i}',
            'commanderData': {'name': f'Bot Commander {i}', 'image_url': ''}})

    def session(self, code):
        return self.call(f'/api/sessions/{code}')

    def state(self, draft_id, pid, pool=False):
        return self.call(f'/api/draft/state/{draft_id}?player={pid}' + ('&pool=1' if pool else ''))

    def pick(self, draft_id, pid, rnd, index, index2=None):
        body = {'draftId': draft_id, 'playerId': pid, 'round': rnd, 'index': index}
        if index2 is not None:
            body['index2'] = index2
        return self.call('/api/draft/pick', body)


@pytest.fixture
def server():
    """Fresh in-memory server per test (clean storage, fake EDHRec/Scryfall/Recommander)."""
    store = MemoryStore()
    kvstore.set_store(store)
    draft_api.set_engine(DraftEngine(store, source=FakeRecs(), pool_builder=perk_pool_builder, theme_builder=fake_theme_builder))
    original_gap = draft_engine.ROUND_GAP_SECONDS
    draft_engine.ROUND_GAP_SECONDS = 0.05
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), dev_server.DevHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield Api(f'http://127.0.0.1:{httpd.server_address[1]}')
    httpd.shutdown()
    draft_engine.ROUND_GAP_SECONDS = original_gap


@pytest.fixture
def api(server):
    return server


@pytest.fixture(autouse=True)
def _short_launch_countdown(monkeypatch):
    """Most tests don't want to sit through the 20s launch countdown; tests of it set their own."""
    from api import sessions
    monkeypatch.setattr(sessions, 'LAUNCH_COUNTDOWN_SECONDS', 0)
