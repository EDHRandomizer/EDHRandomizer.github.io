"""
Multiplayer reliability suite: real HTTP server, concurrent clients, crashes and rejoins.

The priority is the failures that derail a game night: a player who can't get back in,
a lobby that gets stuck, players seeing different states, or a lost deck.
"""

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from api import draft_engine

FAST = {'spellRounds': 6, 'landRounds': 2, 'pickSeconds': 0, 'buildSeconds': 0, 'startDelaySeconds': 0, 'deckSize': 40}


def lobby(api, n, draft=None):
    created = api.create('Host', draft or FAST)
    code = created['sessionCode']
    ids = [created['playerId']]
    for i in range(1, n):
        status, joined = api.join(code, f'P{i + 1}')
        assert status == 200, joined
        ids.append(joined['playerId'])
    return code, ids


def locked_lobby(api, n, draft=None):
    code, ids = lobby(api, n, draft)
    for i, pid in enumerate(ids):
        assert api.lock(code, pid, i)[0] == 200
    return code, ids


def start_draft(api, code, pid):
    for _ in range(50):
        status, res = api.call('/api/draft/start', {'sessionCode': code, 'playerId': pid})
        if status == 200:
            return res['draftId']
        assert status == 202, res
        time.sleep(0.05)
    raise AssertionError('draft never started')


def wait_round(api, draft_id, pid, rnd, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        _, s = api.state(draft_id, pid)
        if s['phase'] != 'drafting' or (s['round'] == rnd and s.get('offers')):
            return s
        time.sleep(0.02)
    raise AssertionError(f'round {rnd} never started for {pid}')


# ---------------------------------------------------------------- lobby

def test_four_players_joining_at_once_all_get_distinct_seats(api):
    code = api.create('Host')['sessionCode']
    with ThreadPoolExecutor(4) as ex:
        results = list(ex.map(lambda i: api.join(code, f'P{i}'), range(3)))
    assert all(status == 200 for status, _ in results)
    _, session = api.session(code)
    assert len(session['players']) == 4
    assert sorted(p['number'] for p in session['players']) == [1, 2, 3, 4]
    assert len({p['id'] for p in session['players']}) == 4
    assert api.join(code, 'Late')[0] == 400   # a fifth player is refused cleanly


def test_simultaneous_lock_ins_are_never_lost(api):
    """Regression: unlocked read-modify-write let one player's lock overwrite another's."""
    for _ in range(5):
        code, ids = lobby(api, 4)
        with ThreadPoolExecutor(4) as ex:
            assert all(s == 200 for s, _ in ex.map(lambda a: api.lock(code, a[1], a[0]), enumerate(ids)))
        _, session = api.session(code)
        assert all(p['commanderLocked'] for p in session['players'])
        assert session['state'] == 'complete'


def test_polling_never_reverts_writes(api):
    """Regression: every GET used to rewrite the whole session, clobbering concurrent writes."""
    code, ids = lobby(api, 4)
    stop = threading.Event()

    def hammer():
        while not stop.is_set():
            api.session(code)

    pollers = [threading.Thread(target=hammer) for _ in range(4)]
    for t in pollers:
        t.start()
    try:
        for i, pid in enumerate(ids):
            api.lock(code, pid, i)
            api.call('/api/sessions/update-name', {'sessionCode': code, 'playerId': pid, 'playerName': f'Renamed{i}'})
    finally:
        stop.set()
        for t in pollers:
            t.join()
    _, session = api.session(code)
    assert [p['name'] for p in session['players']] == [f'Renamed{i}' for i in range(4)]
    assert all(p['commanderLocked'] for p in session['players'])


def test_a_kicked_player_cannot_stall_the_game(api):
    code, ids = lobby(api, 3)
    api.lock(code, ids[0], 0)
    api.lock(code, ids[1], 1)
    status, _ = api.call('/api/sessions/kick', {'sessionCode': code, 'playerId': ids[0], 'kickPlayerId': ids[2]})
    assert status == 200
    _, session = api.session(code)
    assert session['state'] == 'complete'
    assert start_draft(api, code, ids[1])


def test_rejoin_with_the_same_id_restores_the_seat(api):
    code, ids = locked_lobby(api, 2)
    status, res = api.call('/api/sessions/rejoin', {'sessionCode': code, 'playerId': ids[1]})
    assert status == 200 and res['playerId'] == ids[1] and res['rejoined']
    api.call('/api/sessions/kick', {'sessionCode': code, 'playerId': ids[0], 'kickPlayerId': ids[1]})
    status, res = api.call('/api/sessions/rejoin', {'sessionCode': code, 'playerId': ids[1]})
    p = next(p for p in res['sessionData']['players'] if p['id'] == ids[1])
    assert status == 200 and not p.get('isKicked') and p['commanderLocked']
    assert api.call('/api/sessions/rejoin', {'sessionCode': code, 'playerId': 'nobody'})[0] == 404


def test_force_advance_gives_idle_players_a_real_commander(api):
    code, ids = lobby(api, 3)
    api.lock(code, ids[0], 0)
    status, session = api.call('/api/sessions/force-advance', {'sessionCode': code, 'playerId': ids[0]})
    assert status == 200 and session['state'] == 'complete'
    for p in session['players']:
        assert p['commanderLocked'] and 'edhrec.com/commanders/' in p['commanderUrl']
    assert api.call('/api/sessions/force-advance', {'sessionCode': code, 'playerId': ids[1]})[0] == 403


def test_roll_perks_is_idempotent(api):
    code, ids = lobby(api, 2)
    s1 = api.call('/api/sessions/roll-perks', {'sessionCode': code, 'playerId': ids[0]})[1]
    s2 = api.call('/api/sessions/roll-perks', {'sessionCode': code, 'playerId': ids[0]})[1]
    assert s1['state'] == 'selecting' and s1['players'] == s2['players']
    assert all(len(p['perks']) == 3 for p in s1['players'])
    assert all(k['perkPhase'] == 'commander_selection' for p in s1['players'] for k in p['perks'] if 'perkPhase' in k)


# ---------------------------------------------------------------- draft start

def test_everyone_starting_at_once_creates_exactly_one_draft(api):
    code, ids = locked_lobby(api, 4)
    with ThreadPoolExecutor(4) as ex:
        draft_ids = list(ex.map(lambda pid: start_draft(api, code, pid), ids))
    assert len(set(draft_ids)) == 1
    _, session = api.session(code)
    assert session['state'] == 'drafting' and session['draftId'] == draft_ids[0]
    assert api.join(code, 'Late')[0] == 400


def test_start_requires_everyone_locked_and_membership(api):
    code, ids = lobby(api, 2)
    api.lock(code, ids[0], 0)
    status, res = api.call('/api/draft/start', {'sessionCode': code, 'playerId': ids[0]})
    assert status == 409 and 'P2' in res['message']
    api.lock(code, ids[1], 1)
    assert api.call('/api/draft/start', {'sessionCode': code, 'playerId': 'stranger'})[0] == 403


def test_lobby_draft_uses_the_hosts_settings(api):
    code, ids = locked_lobby(api, 2, dict(FAST, spellRounds=4, pickSeconds=12))
    draft_id = start_draft(api, code, ids[1])
    _, s = api.state(draft_id, ids[1])
    assert s['settings']['spellRounds'] == 4 and s['settings']['pickSeconds'] == 12


# ---------------------------------------------------------------- picks, desync, rejoin

def test_stale_and_duplicate_picks_never_corrupt_state(api):
    code, ids = locked_lobby(api, 2)
    d = start_draft(api, code, ids[0])
    wait_round(api, d, ids[0], 0)
    assert api.pick(d, ids[0], 0, 1)[1]['pickAccepted']
    assert api.pick(d, ids[0], 0, 2)[1]['pickAccepted'] is False      # double click / retry
    assert api.pick(d, ids[0], 3, 0)[0] == 409                          # future round
    api.pick(d, ids[1], 0, 0)
    wait_round(api, d, ids[0], 1)
    assert api.pick(d, ids[0], 0, 0)[0] == 409                          # stale tab replays old round
    _, s = api.state(d, ids[0])
    assert s['picks']['0'] == {'index': 1, 'auto': False}


def test_two_tabs_for_one_player_store_exactly_one_pick(api):
    code, ids = locked_lobby(api, 1)
    d = start_draft(api, code, ids[0])
    wait_round(api, d, ids[0], 0)
    with ThreadPoolExecutor(2) as ex:
        results = list(ex.map(lambda i: api.pick(d, ids[0], 0, i), [0, 2]))
    # The losing tab is told "already picked" or "round is over" (409); never two picks.
    assert sum(1 for status, r in results if status == 200 and r['pickAccepted']) == 1
    assert all(status in (200, 409) for status, _ in results)
    _, s = api.state(d, ids[0], pool=True)
    assert len(s['pool']) == 1


def test_crashed_player_rejoins_mid_draft_with_full_state(api):
    code, ids = locked_lobby(api, 2, dict(FAST, pickSeconds=1))
    d = start_draft(api, code, ids[0])
    # Player 2 "crashes": stops polling for three rounds while player 1 keeps picking.
    for r in range(3):
        wait_round(api, d, ids[0], r)
        api.pick(d, ids[0], r, 0)
        time.sleep(1 + draft_engine.PICK_GRACE_SECONDS + 0.1)
    # Player 2 reloads: one request with pool=1 must restore everything.
    _, s = api.state(d, ids[1], pool=True)
    assert s['round'] >= 3
    assert [s['picks'][str(r)]['auto'] for r in range(3)] == [True, True, True]
    assert [c['round'] for c in s['pool']] == sorted(int(r) for r in s['picks'])
    s = wait_round(api, d, ids[1], s['round'])
    assert api.pick(d, ids[1], s['round'], 0)[1]['pickAccepted']   # and can keep playing


def test_all_players_see_the_same_round_and_deadline(api):
    code, ids = locked_lobby(api, 4, dict(FAST, pickSeconds=30))
    d = start_draft(api, code, ids[0])
    states = [api.state(d, pid)[1] for pid in ids]
    assert len({(s['round'], s['roundStartedAt'], s['deadline']) for s in states}) == 1
    # Each player gets their own offers, never another player's.
    assert len({tuple(c['name'] for c in s['offers']) for s in states}) == 4


def test_lobby_page_redirect_data_survives_after_draft_starts(api):
    code, ids = locked_lobby(api, 2)
    d = start_draft(api, code, ids[0])
    status, res = api.call('/api/sessions/rejoin', {'sessionCode': code, 'playerId': ids[1]})
    assert status == 200 and res['sessionData']['draftId'] == d   # the lobby page uses this to redirect


# ---------------------------------------------------------------- building

def test_player_who_disconnects_while_building_still_gets_a_deck(api):
    code, ids = locked_lobby(api, 2, dict(FAST, buildSeconds=1))
    d = start_draft(api, code, ids[0])
    for r in range(8):
        for pid in ids:
            wait_round(api, d, pid, r)
            api.pick(d, pid, r, 0)
    _, s = api.state(d, ids[1], pool=True)
    assert s['phase'] == 'building'
    keep = [c['round'] for c in s['pool']]
    api.call('/api/draft/save-build', {'draftId': d, 'playerId': ids[1], 'keepRounds': keep[:6], 'basics': {'G': 33}})
    time.sleep(1 + draft_engine.BUILD_GRACE_SECONDS + 0.2)            # player 2 is gone; nobody finished
    _, s0 = api.state(d, ids[0])
    assert s0['phase'] == 'complete' and all(p['finalized'] for p in s0['players'])
    _, s1 = api.state(d, ids[1])
    assert s1['deck']['autoBuilt'] and len(s1['deck']['cards']) == 6 and s1['deck']['basics'] == {'G': 33}


# ---------------------------------------------------------------- chaos

def test_four_bots_with_random_delays_and_dropped_requests_all_finish(api):
    code, ids = locked_lobby(api, 4, dict(FAST, spellRounds=10, landRounds=2, pickSeconds=2, buildSeconds=3))
    d = start_draft(api, code, ids[0])
    errors, finished = [], {}

    def bot(pid, seed):
        rng = random.Random(seed)
        try:
            end = time.time() + 90
            while time.time() < end:
                if rng.random() < 0.15:          # dropped / skipped poll
                    time.sleep(rng.random() * 0.3)
                    continue
                _, s = api.state(d, pid, pool=rng.random() < 0.1)
                if s['phase'] == 'drafting':
                    if s.get('offers') and str(s['round']) not in s['picks'] and rng.random() < 0.85:
                        time.sleep(rng.random() * 0.4)
                        api.pick(d, pid, s['round'], rng.randrange(len(s['offers'])))
                    time.sleep(0.05)
                elif s['phase'] == 'building':
                    if rng.random() < 0.5 and not s.get('deck'):   # half the bots never press Finish
                        pool = api.state(d, pid, pool=True)[1]['pool']
                        basics = {'G': 40 - 1 - len(pool)}
                        api.call('/api/draft/finalize', {'draftId': d, 'playerId': pid,
                                                         'keepRounds': [c['round'] for c in pool], 'basics': basics})
                    time.sleep(0.2)
                else:
                    finished[pid] = s
                    return
            errors.append(f'{pid} never finished')
        except Exception as e:  # noqa: BLE001
            errors.append(f'{pid}: {e!r}')

    threads = [threading.Thread(target=bot, args=(pid, i)) for i, pid in enumerate(ids)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(100)
    assert not errors, errors
    for pid, s in finished.items():
        _, full = api.state(d, pid, pool=True)
        names = [c['name'] for c in full['pool']]
        assert len(names) == 12 and len(set(names)) == 12
        deck = full['deck']
        assert 1 + len(deck['cards']) + sum(deck['basics'].values()) == 40
        assert api.call(f"/api/draft/deck/{deck['code']}")[0] == 200
