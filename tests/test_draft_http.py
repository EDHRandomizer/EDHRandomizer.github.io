"""
Integration test: real HTTP server (dev_server.py) + lobby + three bot players drafting
concurrently on threads, through to finished decks. No external network (fake card pools).

    python -m pytest tests/test_draft_http.py -q
"""

import json
import random
import sys
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import dev_server  # noqa: E402  (also forces in-memory storage)
from api import draft as draft_api  # noqa: E402
from api import draft_engine  # noqa: E402
from api.draft_engine import DraftEngine  # noqa: E402
from api.kvstore import MemoryStore  # noqa: E402
from tests.test_draft_engine import fake_offer_builder  # noqa: E402


@pytest.fixture(scope='module')
def server():
    draft_api.set_engine(DraftEngine(MemoryStore(), source=object(), offer_builder=fake_offer_builder))
    original_gap = draft_engine.ROUND_GAP_SECONDS
    draft_engine.ROUND_GAP_SECONDS = 0.05
    httpd = ThreadingHTTPServer(('127.0.0.1', 0), dev_server.DevHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f'http://127.0.0.1:{httpd.server_address[1]}'
    httpd.shutdown()
    draft_engine.ROUND_GAP_SECONDS = original_gap


def call(base, path, body=None):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={'Content-Type': 'application/json'}, method='POST' if body is not None else 'GET')
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def make_lobby(base, names):
    _, created = call(base, '/api/sessions/create', {'playerName': names[0]})
    code = created['sessionCode']
    ids = [created['playerId']]
    for n in names[1:]:
        _, joined = call(base, '/api/sessions/join', {'sessionCode': code, 'playerName': n})
        ids.append(joined['playerId'])
    for i, pid in enumerate(ids):
        status, _ = call(base, '/api/sessions/lock-commander', {
            'sessionCode': code, 'playerId': pid,
            'commanderUrl': f'https://edhrec.com/commanders/bot-commander-{i}',
            'commanderData': {'name': f'Bot Commander {i}'}})
        assert status == 200
    return code, ids


def bot(base, draft_id, pid, results, errors):
    rng = random.Random(pid)
    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            _, s = call(base, f'/api/draft/state/{draft_id}?player={pid}')
            if s['phase'] == 'drafting':
                if s.get('offers') and str(s['round']) not in s['picks']:
                    time.sleep(rng.random() * 0.05)
                    status, res = call(base, '/api/draft/pick', {'draftId': draft_id, 'playerId': pid,
                                                                 'round': s['round'], 'index': rng.randrange(len(s['offers']))})
                    assert status in (200, 409), res
                time.sleep(0.02)
                continue
            # building: keep everything, fill with basics of the commander's first color
            pool = s['pool']
            basics = {s['you']['commander']['colorIdentity'][0]: s['settings']['deckSize'] - 1 - len(pool)}
            status, deck = call(base, '/api/draft/finalize', {'draftId': draft_id, 'playerId': pid,
                                                              'keepRounds': [c['round'] for c in pool], 'basics': basics})
            assert status == 200, deck
            results[pid] = (s, deck)
            return
        errors.append(f'{pid} timed out')
    except Exception as e:  # surface thread failures in the main test
        errors.append(f'{pid}: {e!r}')


def test_three_bots_draft_concurrently_to_finished_decks(server):
    code, ids = make_lobby(server, ['Host', 'Bot A', 'Bot B'])

    status, res = call(server, '/api/draft/start', {'sessionCode': code, 'playerId': ids[1]})
    assert status == 403, 'only the host can start'
    status, res = call(server, '/api/draft/start', {'sessionCode': code, 'playerId': ids[0], 'settings': {
        'spellRounds': 8, 'landRounds': 2, 'pickSeconds': 0, 'startDelaySeconds': 0, 'deckSize': 40}})
    assert status == 200, res
    draft_id = res['draftId']
    _, session = call(server, f'/api/sessions/{code}')
    assert session['state'] == 'drafting' and session['draftId'] == draft_id
    status, again = call(server, '/api/draft/start', {'sessionCode': code, 'playerId': ids[0]})
    assert again == {'draftId': draft_id, 'alreadyStarted': True}

    results, errors = {}, []
    threads = [threading.Thread(target=bot, args=(server, draft_id, pid, results, errors)) for pid in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join(70)
    assert not errors, errors
    assert set(results) == set(ids)

    for pid, (state, deck) in results.items():
        names = [c['name'] for c in state['pool']]
        assert len(names) == 10 and len(set(names)) == 10
        assert not any(p['auto'] for p in state['picks'].values()), 'untimed drafts never auto-pick'
        assert sum(deck['basics'].values()) + len(deck['cards']) + 1 == 40
        _, shared = call(server, f"/api/draft/deck/{deck['code']}")
        assert shared['playerId'] == pid

    _, final = call(server, f'/api/draft/state/{draft_id}?player={ids[0]}')
    assert final['phase'] == 'complete'
    assert all(p['finalized'] and p['deckCode'] for p in final['players'])


def test_timed_round_autopicks_idle_players_over_http(server):
    code, ids = make_lobby(server, ['Host', 'Idle'])
    _, res = call(server, '/api/draft/start', {'sessionCode': code, 'playerId': ids[0], 'settings': {
        'spellRounds': 2, 'landRounds': 0, 'pickSeconds': 1, 'startDelaySeconds': 0, 'deckSize': 40}})
    draft_id = res['draftId']
    _, s = call(server, f'/api/draft/state/{draft_id}?player={ids[0]}')
    call(server, '/api/draft/pick', {'draftId': draft_id, 'playerId': ids[0], 'round': 0, 'index': 0})
    time.sleep(1 + draft_engine.PICK_GRACE_SECONDS + 0.2)
    _, s = call(server, f'/api/draft/state/{draft_id}?player={ids[1]}')
    assert s['round'] == 1 and s['picks']['0']['auto'] is True


def test_health_and_unknown_routes(server):
    status, health = call(server, '/api/draft/health')
    assert status == 200 and health['ok'] and health['store'] == 'MemoryStore'
    assert 'sessionsPersistent' in health
    status, _ = call(server, '/api/draft/nope')
    assert status == 404
    status, body = call(server, '/api/draft/state/NOPE1234?player=x')
    assert status == 404 and 'not found' in body['message']
