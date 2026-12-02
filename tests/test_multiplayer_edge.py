"""
Edge cases and failure modes for multiplayer games: crashed requests that hold locks, players
who vanish mid-draft, kicked players coming back, deadline races and malformed requests.
"""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from api import draft_engine, sessions
from api.draft_engine import PICK_GRACE_SECONDS, DraftEngine, DraftError
from api.kvstore import MemoryStore
from tests.test_draft_engine import Clock, FakeRecs, SMALL, fake_pool_builder, players
from tests.test_multiplayer_http import FAST, lobby, locked_lobby, start_draft, wait_round

UNTIMED = dict(SMALL, pickSeconds=0, landSeconds=0, buildSeconds=0, startDelaySeconds=0)


@pytest.fixture
def eng():
    clock = Clock()
    store = MemoryStore(clock=clock)
    return DraftEngine(store, source=FakeRecs(), clock=clock, pool_builder=fake_pool_builder), clock, store


# ---------------------------------------------------------------- crashed requests holding locks

def test_a_crash_while_advancing_a_round_does_not_freeze_the_draft(eng):
    """A serverless request can die (timeout, store error) after claiming the advance lock but
    before saving. The next request must be able to advance the round instead of waiting forever."""
    engine, clock, store = eng
    d = engine.create_draft(players(2), SMALL)['id']
    clock.advance(SMALL['startDelaySeconds'])
    store.set_nx(engine._k_adv(d, 0), '1', ex=draft_engine.STEP_LOCK_SECONDS)     # the crashed advancer's claim
    clock.advance(engine.get_state(d, 'p0')['roundSeconds'] + PICK_GRACE_SECONDS + 60)
    assert engine.get_state(d, 'p0')['round'] >= 1


def test_a_crash_while_auto_finalizing_does_not_leave_players_without_decks(eng):
    engine, clock, store = eng
    settings = dict(SMALL, spellRounds=2, landRounds=1)
    d = engine.create_draft(players(1), settings)['id']
    clock.advance(settings['startDelaySeconds'])
    for r in range(3):
        engine.submit_pick(d, 'p0', r, 0)
        clock.advance(1.5)
    s = engine.get_state(d, 'p0')
    assert s['phase'] == 'building'
    store.set_nx(f'draft:{d}:autofinal', '1', ex=draft_engine.STEP_LOCK_SECONDS)
    clock.advance(s['buildDeadline'] - clock() + 120)
    assert engine.get_state(d, 'p0').get('deck'), 'build timer ran out but no deck was ever made'


def test_a_crash_while_finishing_archetype_prep_does_not_block_the_draft(eng):
    engine, clock, store = eng
    ps = players(2)
    ps[0]['perks'] = [{'id': 'archetype_focus', 'effects': {'archetype': True, 'archetypeRounds': 10}}]
    engine.pool_builder = lambda *a: dict(fake_pool_builder(*a), archetypes=[{'slug': 'tokens', 'name': 'Tokens', 'count': 9}])
    d = engine.create_draft(ps, SMALL)['id']
    assert engine.get_state(d, 'p0')['phase'] == 'prep'
    store.set_nx(f'draft:{d}:prepdone', '1', ex=draft_engine.STEP_LOCK_SECONDS)
    clock.advance(draft_engine.PREP_SECONDS + 120)
    assert engine.get_state(d, 'p0')['phase'] == 'drafting'


# ---------------------------------------------------------------- players who vanish

def test_untimed_multiplayer_does_not_wait_forever_for_a_player_who_left(eng):
    engine, clock, _ = eng
    d = engine.create_draft(players(3), UNTIMED)['id']
    for _ in range(3):                     # everyone is there at first
        for p in ('p0', 'p1', 'p2'):
            engine.get_state(d, p)
    engine.submit_pick(d, 'p0', 0, 0)
    engine.submit_pick(d, 'p1', 0, 0)
    # p2 closed the tab and never comes back; the others keep polling.
    for _ in range(20):
        clock.advance(10)
        engine.get_state(d, 'p0')
        engine.get_state(d, 'p1')
    assert engine.get_state(d, 'p0')['round'] >= 1, 'an untimed draft is stuck on a player who left'


def test_untimed_multiplayer_still_waits_for_a_slow_player_who_is_here(eng):
    engine, clock, _ = eng
    d = engine.create_draft(players(2), UNTIMED)['id']
    engine.submit_pick(d, 'p0', 0, 0)
    for _ in range(30):                    # p1 is thinking (still polling) for 5 minutes
        clock.advance(10)
        engine.get_state(d, 'p0')
        engine.get_state(d, 'p1')
    assert engine.get_state(d, 'p0')['round'] == 0


def test_slow_network_round_offers_are_fetched_while_the_player_waits_for_the_previous_round(eng):
    engine, clock, store = eng
    calls = []
    engine.source.recommander_top = lambda commander, deck: calls.append(clock()) or [f'Rec {i}' for i in range(10)]
    d = engine.create_draft(players(2), SMALL)['id']
    meta = engine._load_meta(d)
    meta['schedule'][1] = {'kind': 'spell', 'special': 'final', 'params': {}}
    engine._save_meta(meta)
    clock.advance(SMALL['startDelaySeconds'])
    engine.submit_pick(d, 'p0', 0, 0)
    assert calls, 'final round offers were not prepared after the pick'
    assert store.hget(engine._k_offers(d, 'p0'), '1') is not None
    assert store.hget(engine._k_offers(d, 'p1'), '1') is None       # p1 hasn't picked yet


# ---------------------------------------------------------------- lobby: kicks, seats, rejoins

def test_a_kicked_players_seat_can_be_filled(api):
    code, ids = lobby(api, 4, FAST)
    assert api.call('/api/sessions/kick', {'sessionCode': code, 'playerId': ids[0], 'kickPlayerId': ids[3]})[0] == 200
    status, res = api.join(code, 'Replacement')
    assert status == 200, res
    _, s = api.session(code)
    active = [p for p in s['players'] if not p.get('isKicked')]
    assert len(active) == 4 and len({p['number'] for p in active}) == 4


def test_a_kicked_player_rejoining_after_everyone_locked_does_not_break_the_start(api):
    code, ids = lobby(api, 3, FAST)
    assert api.call('/api/sessions/kick', {'sessionCode': code, 'playerId': ids[0], 'kickPlayerId': ids[2]})[0] == 200
    for i, pid in enumerate(ids[:2]):
        api.lock(code, pid, i)
    _, s = api.session(code)
    assert s['state'] == 'complete'
    status, res = api.call('/api/sessions/rejoin', {'sessionCode': code, 'playerId': ids[2]})
    _, s = api.session(code)
    back = next(p for p in s['players'] if p['id'] == ids[2])
    # Either they get back in properly (and the game waits for their commander) or they stay out.
    if not back.get('isKicked'):
        assert s['state'] != 'complete'
    else:
        assert s['state'] == 'complete'


def test_a_kicked_player_cannot_rejoin_a_draft_that_started_without_them(api):
    code, ids = lobby(api, 3, FAST)
    api.call('/api/sessions/kick', {'sessionCode': code, 'playerId': ids[0], 'kickPlayerId': ids[2]})
    for i, pid in enumerate(ids[:2]):
        api.lock(code, pid, i)
    start_draft(api, code, ids[0])
    api.call('/api/sessions/rejoin', {'sessionCode': code, 'playerId': ids[2]})
    _, s = api.session(code)
    assert next(p for p in s['players'] if p['id'] == ids[2]).get('isKicked')


def test_a_kicked_player_cannot_start_the_draft(api):
    code, ids = lobby(api, 3, FAST)
    api.call('/api/sessions/kick', {'sessionCode': code, 'playerId': ids[0], 'kickPlayerId': ids[2]})
    for i, pid in enumerate(ids[:2]):
        api.lock(code, pid, i)
    status, _ = api.call('/api/draft/start', {'sessionCode': code, 'playerId': ids[2]})
    assert status == 403


def test_two_players_are_never_offered_the_same_commander(api, monkeypatch):
    code, ids = lobby(api, 2, FAST)
    api.call('/api/sessions/update-settings', {'sessionCode': code, 'playerId': ids[0], 'perksCount': 0})
    api.call('/api/sessions/roll-perks', {'sessionCode': code, 'playerId': ids[0]})
    import api.commanders as cm
    monkeypatch.setattr(cm, 'load_rankings', lambda period='month': [
        {'name': f'Only {i}', 'rank': 600 + i, 'salt': 0.0} for i in range(6)])
    names = []
    for pid in ids:
        status, s = api.call('/api/sessions/generate-commanders', {'sessionCode': code, 'playerId': pid, 'colors': []})
        assert status == 200, s
        names.append({c['name'] for c in next(p for p in s['players'] if p['id'] == pid)['commanders']})
    assert not names[0] & names[1]


# ---------------------------------------------------------------- deadline races (real HTTP)

def test_picks_racing_the_deadline_store_exactly_one_card_each(api):
    settings = dict(FAST, pickSeconds=1, landSeconds=1, spellRounds=3, landRounds=1)
    code, ids = locked_lobby(api, 4, settings)
    d = start_draft(api, code, ids[0])
    wait_round(api, d, ids[0], 0)
    end = time.time() + 2.6
    stop = threading.Event()

    def hammer(pid, i):
        while time.time() < end and not stop.is_set():
            api.pick(d, pid, 0, i % 3)
            api.call('/api/draft/select', {'draftId': d, 'playerId': pid, 'round': 0, 'index': (i + 1) % 3})
            api.state(d, pid)

    with ThreadPoolExecutor(12) as ex:
        list(ex.map(lambda a: hammer(*a), [(pid, i) for pid in ids for i in range(3)]))
    s = wait_round(api, d, ids[0], 1, timeout=10)
    assert s['round'] >= 1
    for pid in ids:
        _, st = api.state(d, pid, pool=True)
        assert len([c for c in st['pool'] if c['round'] == 0]) == 1


# ---------------------------------------------------------------- malformed requests

@pytest.mark.parametrize('body', [
    {'draftId': 'NOPE', 'playerId': 'x', 'round': 0, 'index': 0},
    {'draftId': None, 'playerId': None, 'round': 'abc', 'index': 0},
    {'round': 0, 'index': [1, 2]},
    {'draftId': 'X', 'playerId': 'y', 'round': 0, 'index': 0, 'indexes': ['a']},
])
def test_garbage_pick_requests_get_clean_4xx_errors(api, body):
    status, res = api.call('/api/draft/pick', body)
    assert 400 <= status < 500 and res.get('message'), (status, res)


@pytest.mark.parametrize('path,body', [
    ('/api/sessions/join', {'sessionCode': None}),
    ('/api/sessions/lock-commander', {'sessionCode': 'ZZZZZ', 'playerId': 'x', 'index': 'a'}),
    ('/api/sessions/kick', {}),
    ('/api/sessions/update-settings', {'sessionCode': 'ZZZZZ', 'playerId': 1}),
    ('/api/sessions/claim-host', {'sessionCode': 5}),
])
def test_garbage_session_requests_get_clean_4xx_errors(api, path, body):
    status, res = api.call(path, body)
    assert 400 <= status < 500 and res.get('message'), (status, res)


def test_huge_and_odd_names_are_trimmed(api):
    created = api.create('x' * 5000)
    _, s = api.session(created['sessionCode'])
    assert len(s['players'][0]['name']) <= 20
    status, res = api.join(created['sessionCode'], '   ')
    assert status == 200 and res['sessionData']['players'][1]['name'].strip()
