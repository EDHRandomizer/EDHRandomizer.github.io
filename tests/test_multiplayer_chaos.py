"""
Chaos run over real HTTP: a timed 4-player game with special rounds where players drop out and
come back, use two tabs, spam selections and picks around the deadline, and finish the build at
different times. Nothing may return a server error, and every player must end with a full deck.
"""

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from tests.test_multiplayer_http import locked_lobby, start_draft

SETTINGS = {'spellRounds': 8, 'landRounds': 2, 'pickSeconds': 1, 'landSeconds': 1, 'buildSeconds': 3,
            'startDelaySeconds': 0, 'deckSize': 40, 'specialRounds': True}


def test_chaotic_timed_game_never_errors_and_everyone_gets_a_deck(api):
    code, ids = locked_lobby(api, 4, SETTINGS)
    draft_id = start_draft(api, code, ids[0])
    errors, lock = [], threading.Lock()

    def call(path, body=None):
        status, res = api.call(path, body, timeout=20)
        if status >= 500:
            with lock:
                errors.append((path, status, res))
        return status, res

    def player(i, pid):
        rng = random.Random(i)
        end = time.time() + 60
        gone_until = 0.0
        while time.time() < end:
            if i == 3 and gone_until == 0.0 and rng.random() < 0.05:
                gone_until = time.time() + 4          # closes the tab for a few rounds, then returns
            if time.time() < gone_until:
                time.sleep(0.1)
                continue
            _, s = call(f'/api/draft/state/{draft_id}?player={pid}' + ('&pool=1' if rng.random() < 0.2 else ''))
            if s.get('phase') in ('building', 'complete'):
                break
            offers = s.get('offers') or []
            r = s.get('round')
            if offers and str(r) not in (s.get('picks') or {}):
                k = rng.randrange(len(offers))
                call('/api/draft/select', {'draftId': draft_id, 'playerId': pid, 'round': r, 'index': k})
                if rng.random() < 0.6:
                    time.sleep(rng.uniform(0, 1.4))      # sometimes right at (or past) the deadline
                    call('/api/draft/pick', {'draftId': draft_id, 'playerId': pid, 'round': r, 'index': k})
                    if i == 2:                           # second tab double-submits a different card
                        call('/api/draft/pick', {'draftId': draft_id, 'playerId': pid, 'round': r, 'index': (k + 1) % len(offers)})
            time.sleep(rng.uniform(0.05, 0.4))
        # Build: two players finish, one autosaves and lets the timer run out, one vanishes.
        _, s = call(f'/api/draft/state/{draft_id}?player={pid}&pool=1')
        rounds = [c['round'] for c in s.get('pool') or []]
        if i in (0, 1):
            call('/api/draft/finalize', {'draftId': draft_id, 'playerId': pid, 'keepRounds': rounds, 'basics': {'G': 10}})
        elif i == 2:
            call('/api/draft/save-build', {'draftId': draft_id, 'playerId': pid, 'keepRounds': rounds, 'basics': {'G': 12}})

    with ThreadPoolExecutor(4) as ex:
        list(ex.map(lambda a: player(*a), enumerate(ids)))

    end = time.time() + 20
    while time.time() < end:
        _, s = call(f'/api/draft/state/{draft_id}?player={ids[0]}')
        if s.get('phase') == 'complete':
            break
        time.sleep(0.3)
    assert not errors, errors[:3]
    assert s['phase'] == 'complete', s.get('phase')
    total = s['totalRounds']
    for pid in ids:
        _, st = call(f'/api/draft/state/{draft_id}?player={pid}&pool=1')
        base_rounds = {c['round'] for c in st['pool'] if c['round'] < 1000}
        assert base_rounds == set(range(total)), (pid, sorted(base_rounds))
        assert st['deck'] and st['deck']['code']
