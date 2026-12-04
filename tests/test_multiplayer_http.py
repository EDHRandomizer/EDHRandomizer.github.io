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

FAST = {'spellRounds': 6, 'landRounds': 2, 'pickSeconds': 0, 'landSeconds': 0, 'buildSeconds': 0, 'startDelaySeconds': 0, 'deckSize': 40,
        'specialRounds': False}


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
    assert s1['state'] == 'perks' and s1['players'] == s2['players']
    assert all(len(p['perks']) == 3 for p in s1['players'])
    assert all(k['perkPhase'] in ('commander_selection', 'drafting') for p in s1['players'] for k in p['perks'])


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
    assert s['picks']['0'] == {'index': 1, 'index2': None, 'indexes': [1], 'auto': False}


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


# ---------------------------------------------------------------- unified game flow (lobby -> perks -> commander -> draft)

from api import sessions as sessions_api  # noqa: E402

ARCHETYPE_PERK = {'id': 'archetype_focus', 'name': 'Archetype Focus', 'rarity': 'rare', 'perkPhase': 'drafting',
                  'type': 'draft_archetype', 'effects': {'archetype': True, 'archetypeRounds': 20}}
MULLIGAN_PERK = {'id': 'mulligan_2', 'name': 'Mulligan', 'rarity': 'common', 'perkPhase': 'drafting',
                 'type': 'draft_reroll', 'effects': {'rerolls': 2}}
DOUBLE_PERK = {'id': 'double_pick_1', 'name': 'Double Pick', 'rarity': 'rare', 'perkPhase': 'drafting',
               'type': 'draft_double_pick', 'effects': {'doublePicks': 1}}


def colors_for(perks):
    for p in perks:
        e = p.get('effects') or {}
        if e.get('colorFilterMode'):
            return ['G'] if e.get('colorFilterCount') in (None, 1) else ['R', 'G']
    return []


def ready_up(api, code):
    """Everyone reads their perks and readies up: commander selection starts."""
    _, session = api.session(code)
    for p in session['players']:
        if not p['hasSeenPerks']:
            assert api.call('/api/sessions/mark-perks-seen', {'sessionCode': code, 'playerId': p['id']})[0] == 200


def choose_commander(api, code, pid):
    ready_up(api, code)
    _, session = api.session(code)
    me = next(p for p in session['players'] if p['id'] == pid)
    status, session = api.call('/api/sessions/generate-commanders', {'sessionCode': code, 'playerId': pid, 'colors': colors_for(me['perks'])})
    assert status == 200, session
    mine = next(p for p in session['players'] if p['id'] == pid)
    assert mine['commandersGenerated'] and len(mine['commanders']) >= 3
    again = api.call('/api/sessions/generate-commanders', {'sessionCode': code, 'playerId': pid, 'colors': []})[1]
    assert next(p for p in again['players'] if p['id'] == pid)['commanders'] == mine['commanders']   # never re-rolled
    status, session = api.call('/api/sessions/lock-commander', {'sessionCode': code, 'playerId': pid, 'index': 0})
    assert status == 200, session
    return session


def finish_prep(api, draft_id, ids):
    _, s = api.state(draft_id, ids[0])
    if s['phase'] != 'prep':
        return
    for i, pid in enumerate(ids):
        _, mine = api.state(draft_id, pid)
        if mine['you'].get('archetypes'):
            choice = mine['you']['archetypes'][0]['slug'] if i % 2 == 0 else None
            status, res = api.call('/api/draft/prep', {'draftId': draft_id, 'playerId': pid, 'archetype': choice})
            assert status == 200, res
    _, s = api.state(draft_id, ids[0])
    assert s['phase'] == 'drafting'


def test_full_game_with_random_perks_reaches_finished_decks(api):
    code, ids = lobby(api, 3)
    host = ids[0]
    assert api.call('/api/sessions/update-settings', {'sessionCode': code, 'playerId': ids[1], 'perksCount': 1})[0] == 403
    status, session = api.call('/api/sessions/update-settings', {'sessionCode': code, 'playerId': host, 'perksCount': 6,
                                                                  'draft': {'spellRounds': 5}})
    assert status == 200 and session['settings']['perksCount'] == 6 and session['settings']['draft']['spellRounds'] == 5
    assert session['settings']['draft']['deckSize'] == FAST['deckSize']      # partial update keeps the rest
    assert api.call('/api/sessions/start', {'sessionCode': code, 'playerId': ids[1]})[0] == 403
    status, session = api.call('/api/sessions/start', {'sessionCode': code, 'playerId': host})
    assert status == 200 and session['state'] == 'perks'
    for p in session['players']:
        types = [k['type'] for k in p['perks']]
        assert len(types) == len(set(types)) and all('icon' in k and 'effects' in k for k in p['perks'])
    assert api.call('/api/sessions/update-settings', {'sessionCode': code, 'playerId': host, 'perksCount': 2})[0] == 409
    for pid in ids:
        session = choose_commander(api, code, pid)
    assert session['state'] == 'complete'
    draft_id = start_draft(api, code, ids[2])
    finish_prep(api, draft_id, ids)
    total = 5 + FAST['landRounds']
    for r in range(total):
        for pid in ids:
            s = wait_round(api, draft_id, pid, r)
            assert len(s['offers']) == s['you']['options']
            status, res = api.pick(draft_id, pid, r, 0)
            assert status == 200, res
    for pid in ids:
        _, s = api.state(draft_id, pid)
        assert s['phase'] == 'building'
        keep = [c['round'] for c in s['pool']]
        deck_size = s['settings']['deckSize']
        status, deck = api.call('/api/draft/finalize', {'draftId': draft_id, 'playerId': pid, 'keepRounds': keep,
                                                        'basics': {'C': deck_size - 1 - len(keep)}, 'commandTower': False})
        if status != 200:   # colored commanders can't play Wastes: use their first color
            color = s['you']['commander']['colorIdentity'][0]
            status, deck = api.call('/api/draft/finalize', {'draftId': draft_id, 'playerId': pid, 'keepRounds': keep,
                                                            'basics': {color: deck_size - 1 - len(keep)}, 'commandTower': False})
        assert status == 200, deck
    _, s = api.state(draft_id, host)
    assert s['phase'] == 'complete'


def test_solo_is_a_one_player_lobby_with_the_same_steps(api):
    created = api.create('Solo', FAST)
    code, pid = created['sessionCode'], created['playerId']
    api.call('/api/sessions/update-settings', {'sessionCode': code, 'playerId': pid, 'perksCount': 0})
    status, session = api.call('/api/sessions/start', {'sessionCode': code, 'playerId': pid})
    assert status == 200 and session['state'] == 'selecting'
    assert session['players'][0]['perks'] == [] and session['players'][0]['hasSeenPerks']
    session = choose_commander(api, code, pid)
    assert session['state'] == 'complete'
    draft_id = start_draft(api, code, pid)
    s = wait_round(api, draft_id, pid, 0)
    assert s['phase'] == 'drafting' and len(s['players']) == 1
    assert api.call('/api/draft/start', {'solo': True, 'commander': {'name': 'X'}})[0] in (403, 404)   # no separate solo path


def test_commander_roll_validates_color_perks_and_lock_index(api):
    created = api.create('Host', FAST)
    code, pid = created['sessionCode'], created['playerId']
    api.call('/api/sessions/start', {'sessionCode': code, 'playerId': pid})
    session = sessions_api.get_session(code)
    session['players'][0]['perks'] = [{'id': 'color_include_1', 'name': 'Include 1 Color', 'rarity': 'common',
                                       'perkPhase': 'commander_selection', 'effects': {'colorFilterMode': 'include', 'colorFilterCount': 1}}]
    session['players'][0]['hasSeenPerks'] = True
    session['state'] = 'selecting'                                  # readied up
    sessions_api.save_session(session)
    status, res = api.call('/api/sessions/generate-commanders', {'sessionCode': code, 'playerId': pid, 'colors': ['G', 'U']})
    assert status == 400 and 'exactly 1' in res['message']
    status, session = api.call('/api/sessions/generate-commanders', {'sessionCode': code, 'playerId': pid, 'colors': ['G']})
    assert status == 200
    assert all('G' in c['colors'] for c in session['players'][0]['commanders'])
    assert api.call('/api/sessions/lock-commander', {'sessionCode': code, 'playerId': pid, 'index': 99})[0] == 400
    assert api.call('/api/sessions/lock-commander', {'sessionCode': code, 'playerId': pid, 'index': 1})[0] == 200


def test_drafting_perks_and_spectating_over_http(api):
    code, ids = lobby(api, 2, dict(FAST, spellRounds=4, landRounds=1))
    session = sessions_api.get_session(code)
    session['players'][0]['perks'] = [ARCHETYPE_PERK, MULLIGAN_PERK, DOUBLE_PERK]
    sessions_api.save_session(session)
    for i, pid in enumerate(ids):
        api.lock(code, pid, i)
    draft_id = start_draft(api, code, ids[1])

    # Prep: the guest waits while the host chooses; nobody can pick yet.
    _, guest = api.state(draft_id, ids[1])
    assert guest['phase'] == 'prep' and guest['players'][0]['choosingArchetype'] and not guest['you']['archetypes']
    assert api.pick(draft_id, ids[1], 0, 0)[0] == 409
    status, host = api.call('/api/draft/prep', {'draftId': draft_id, 'playerId': ids[0], 'archetype': 'tokens'})
    assert status == 200 and host['phase'] == 'drafting' and host['you']['theme']['name'] == 'Tokens'

    s = wait_round(api, draft_id, ids[0], 0)
    first = s['offers']
    assert all('-theme-' in c['name'] for c in first)
    status, s = api.call('/api/draft/reroll', {'draftId': draft_id, 'playerId': ids[0], 'round': 0, 'seen': 0})
    assert status == 200 and s['you']['rerollsLeft'] == 1 and {c['name'] for c in s['offers']}.isdisjoint({c['name'] for c in first})
    assert api.call('/api/draft/reroll', {'draftId': draft_id, 'playerId': ids[1], 'round': 0, 'seen': 0})[0] == 400
    status, s = api.pick(draft_id, ids[0], 0, 0, index2=1)
    assert status == 200 and s['picks']['0']['index2'] == 1 and s['you']['doublePicksLeft'] == 0

    # Spectating: the guest sees the host's two cards right away; strangers see nothing.
    _, table = api.call(f'/api/draft/table/{draft_id}?player={ids[1]}')
    host_row = next(p for p in table['players'] if p['id'] == ids[0])
    assert host_row['pickCount'] == 2 and host_row['theme']['name'] == 'Tokens'
    _, picks = api.call(f'/api/draft/picks/{draft_id}/{ids[0]}?player={ids[1]}')
    assert [c['name'] for c in picks['cards']] == [s['offers'][0]['name'], s['offers'][1]['name']]
    assert api.call(f'/api/draft/table/{draft_id}?player=stranger')[0] == 403


# ---------------------------------------------------------------- Tabletop Simulator deck codes

def finished_deck(api):
    code, ids = locked_lobby(api, 1)
    draft_id = start_draft(api, code, ids[0])
    for r in range(FAST['spellRounds'] + FAST['landRounds']):
        wait_round(api, draft_id, ids[0], r)
        api.pick(draft_id, ids[0], r, 0)
    _, s = api.state(draft_id, ids[0])
    keep = [c['round'] for c in s['pool']]
    status, deck = api.call('/api/draft/finalize', {'draftId': draft_id, 'playerId': ids[0], 'keepRounds': keep,
                                                    'basics': {'G': 20, 'W': FAST['deckSize'] - 21 - len(keep)}, 'commandTower': False})
    assert status == 200, deck
    return deck


def test_tts_endpoint_turns_a_short_code_into_a_spawnable_deck(api):
    deck = finished_deck(api)
    status, tts = api.call(f"/api/draft/tts/{deck['code'].lower()}")       # codes are case-insensitive
    assert status == 200
    assert tts['code'] == deck['code'] and tts['commander']['name'] == deck['commander']['name']
    assert tts['total'] == FAST['deckSize'] == 1 + sum(c['count'] for c in tts['cards'])
    basics = {c['name']: c['count'] for c in tts['cards'] if c['name'] in ('Forest', 'Plains')}
    assert basics == {'Forest': 20, 'Plains': FAST['deckSize'] - 21 - len(deck['cards'])}
    assert all(c['image'].startswith('http') for c in tts['cards'] + [tts['commander']])
    assert tts['deckList'].splitlines()[0] == f"1 {deck['commander']['name']}"


def test_tts_endpoint_text_format_and_unknown_codes(api):
    deck = finished_deck(api)
    import urllib.request
    with urllib.request.urlopen(f"{api.base}/api/draft/tts/{deck['code']}?format=text") as r:
        text = r.read().decode()
        assert r.headers['Content-Type'].startswith('text/plain')
    assert text.strip() == deck['deckList'].strip()
    status, res = api.call('/api/draft/tts/NOPE1234')
    assert status == 404 and 'not found' in res['message'].lower()


# ---------------------------------------------------------------- presence + host takeover

def test_presence_and_host_takeover(api):
    from api import sessions as sessions_api
    code, ids = lobby(api, 2)
    _, s = api.session(code)
    assert all(p['online'] for p in s['players'])
    # The host is still around: nobody can take over.
    status, res = api.call('/api/sessions/claim-host', {'sessionCode': code, 'playerId': ids[1]})
    assert status == 409
    # The host vanishes (presence expires): the guest takes over and can start the game.
    sessions_api.get_store().delete(sessions_api._k_seen(code, ids[0]))
    _, s = api.session(code)
    assert [p['online'] for p in s['players']] == [False, True]
    status, s = api.call('/api/sessions/claim-host', {'sessionCode': code, 'playerId': ids[1]})
    assert status == 200 and s['hostId'] == ids[1]
    assert api.call('/api/sessions/update-settings', {'sessionCode': code, 'playerId': ids[1], 'perksCount': 0})[0] == 200
    assert api.call('/api/sessions/update-settings', {'sessionCode': code, 'playerId': ids[0], 'perksCount': 2})[0] == 403
    # The old host comes back as a normal player.
    assert api.call('/api/sessions/heartbeat', {'sessionCode': code, 'playerId': ids[0]})[0] == 200
    _, s = api.session(code)
    assert all(p['online'] for p in s['players']) and s['hostId'] == ids[1]
    assert api.call('/api/sessions/heartbeat', {'sessionCode': code, 'playerId': 'stranger'})[0] == 404


# ---------------------------------------------------------------- commander settings + timer

def test_commander_period_and_timer_settings(api):
    created = api.create('Host', FAST)
    code, host = created['sessionCode'], created['playerId']
    _, s = api.session(code)
    assert s['settings']['commanderPeriod'] == 'month' and s['settings']['commanderSeconds'] == 90
    status, s = api.call('/api/sessions/update-settings', {'sessionCode': code, 'playerId': host,
                                                           'commanderPeriod': 'week', 'commanderSeconds': 60})
    assert status == 200 and s['settings']['commanderPeriod'] == 'week' and s['settings']['commanderSeconds'] == 60
    _, s = api.call('/api/sessions/start', {'sessionCode': code, 'playerId': host})
    assert s['commanderDeadline'] is None                           # not until everyone has read their perks
    s = api.call('/api/sessions/mark-perks-seen', {'sessionCode': code, 'playerId': host})[1]['sessionData']
    assert s['commanderDeadline'] and 55 < s['commanderDeadline'] - __import__('time').time() <= 60


def test_commander_timer_locks_in_for_players_who_did_not_choose(api):
    from api import sessions as sessions_api
    code, ids = lobby(api, 2)
    api.call('/api/sessions/update-settings', {'sessionCode': code, 'playerId': ids[0], 'perksCount': 0})
    api.call('/api/sessions/start', {'sessionCode': code, 'playerId': ids[0]})
    api.call('/api/sessions/generate-commanders', {'sessionCode': code, 'playerId': ids[0], 'colors': []})
    api.call('/api/sessions/lock-commander', {'sessionCode': code, 'playerId': ids[0], 'index': 1})
    s = sessions_api.get_session(code)
    s['commanderDeadline'] -= 1000          # time ran out
    sessions_api.save_session(s)
    _, s = api.session(code)
    assert s['state'] == 'complete' and all(p['commanderLocked'] for p in s['players'])
    assert s['players'][0]['selectedCommanderIndex'] == 1 and s['players'][1].get('autoLocked')


def test_commander_timer_locks_in_the_commander_each_player_last_selected(api):
    from api import sessions as sessions_api
    code, ids = lobby(api, 3)
    api.call('/api/sessions/update-settings', {'sessionCode': code, 'playerId': ids[0], 'perksCount': 0})
    api.call('/api/sessions/start', {'sessionCode': code, 'playerId': ids[0]})
    for pid in ids:
        assert api.call('/api/sessions/generate-commanders', {'sessionCode': code, 'playerId': pid, 'colors': []})[0] == 200
    for index in (2, 0, 1):              # player 0 changes their mind twice; the last one counts
        assert api.call('/api/sessions/select-commander', {'sessionCode': code, 'playerId': ids[0], 'index': index})[0] == 200
    api.call('/api/sessions/select-commander', {'sessionCode': code, 'playerId': ids[1], 'index': 2})
    assert api.call('/api/sessions/select-commander', {'sessionCode': code, 'playerId': ids[1], 'index': 99})[0] == 400
    s = sessions_api.get_session(code)
    s['commanderDeadline'] -= 1000          # time ran out with nobody locked in
    sessions_api.save_session(s)
    _, s = api.session(code)
    p0, p1, p2 = s['players']
    assert s['state'] == 'complete' and all(p['autoLocked'] for p in s['players'])
    assert p0['commanderData']['name'] == p0['commanders'][1]['name']
    assert p1['commanderData']['name'] == p1['commanders'][2]['name']
    assert p2['commanderData']['name'] == p2['commanders'][0]['name']     # never selected: first choice, not random


def test_draft_starts_after_the_launch_countdown_with_pools_built_meanwhile(api, monkeypatch):
    import time
    from api import sessions as sessions_api
    monkeypatch.setattr(sessions_api, 'LAUNCH_COUNTDOWN_SECONDS', 20)
    code, ids = locked_lobby(api, 2, FAST)
    _, s = api.session(code)
    assert s['state'] == 'complete' and 19 < s['launchAt'] - s['serverNow'] <= 20
    status, res = api.call('/api/draft/start', {'sessionCode': code, 'playerId': ids[0]})
    assert status == 200 and res['draftId'] and res['phase'] == 'drafting'     # built right away
    _, st = api.state(res['draftId'], ids[0])
    assert abs(st['roundStartedAt'] - s['launchAt']) < 0.01                     # round 1 waits for the countdown
    assert st['roundStartedAt'] > time.time() + 15


def test_solo_games_skip_the_launch_countdown(api, monkeypatch):
    import time
    from api import sessions as sessions_api
    monkeypatch.setattr(sessions_api, 'LAUNCH_COUNTDOWN_SECONDS', 20)
    code, ids = locked_lobby(api, 1, FAST)
    _, s = api.session(code)
    assert s['launchAt'] <= s['serverNow']
    _, res = api.call('/api/draft/start', {'sessionCode': code, 'playerId': ids[0]})
    _, st = api.state(res['draftId'], ids[0])
    assert st['roundStartedAt'] <= time.time() + 0.5


def test_commander_info_returns_the_most_played_themes(api, monkeypatch):
    from api import draft as draft_api
    engine = draft_api.get_engine()
    calls = []

    def page(slug, bracket, budget):
        calls.append(slug)
        return {'_taglinks': [{'slug': 'tokens', 'value': 'Tokens', 'count': 900}, {'slug': 'voltron', 'value': 'Voltron', 'count': 1200},
                              {'slug': 'rare', 'value': 'Rare', 'count': 2}, {'slug': 'blink', 'value': 'Blink', 'count': 300},
                              {'slug': 'lands', 'value': 'Lands', 'count': 100}]}
    monkeypatch.setattr(engine.source, 'edhrec_page', page, raising=False)
    monkeypatch.setattr(engine, 'power_lookup', lambda slug: {'power': 0.7, 'tier': 'Strong', 'rank': 74})
    status, info = api.call('/api/draft/commander-info?commander=' + 'https://edhrec.com/commanders/kotis-the-fangkeeper')
    assert status == 200 and info == {'slug': 'kotis-the-fangkeeper', 'themes': ['Voltron', 'Tokens', 'Blink'],
                                      'rank': 74, 'power': 0.7, 'tier': 'Strong'}
    api.call('/api/draft/commander-info?commander=Kotis%2C%20the%20Fangkeeper')     # same commander by name: cached
    assert calls == ['kotis-the-fangkeeper']
    assert api.call('/api/draft/commander-info?commander=')[0] == 400


def test_players_can_bring_a_profile_link_and_bad_ones_are_dropped(api):
    host = api.call('/api/sessions/create', {'playerName': 'Host', 'link': {'site': 'moxfield', 'user': 'GoblinKing'}})[1]
    code = host['sessionCode']
    api.call('/api/sessions/join', {'sessionCode': code, 'playerName': 'B', 'link': {'site': 'archidekt', 'user': 'deck.master'}})
    api.call('/api/sessions/join', {'sessionCode': code, 'playerName': 'C', 'link': {'site': 'evil.example', 'user': 'x'}})
    api.call('/api/sessions/join', {'sessionCode': code, 'playerName': 'D', 'link': {'site': 'moxfield', 'user': '"><script>'}})
    links = {p['name']: p.get('link') for p in api.session(code)[1]['players']}
    assert links == {'Host': {'site': 'moxfield', 'user': 'GoblinKing'}, 'B': {'site': 'archidekt', 'user': 'deck.master'}, 'C': None, 'D': None}


# ---------------------------------------------------------------- ready up after the perks are dealt


def test_commander_selection_waits_until_everyone_readies_up(api):
    code, ids = lobby(api, 3)
    s = api.call('/api/sessions/start', {'sessionCode': code, 'playerId': ids[0]})[1]
    assert s['state'] == 'perks' and s['commanderDeadline'] is None and s['perksDeadline'] > time.time() + 15
    assert api.call('/api/sessions/generate-commanders', {'sessionCode': code, 'playerId': ids[0], 'colors': []})[0] == 409
    api.call('/api/sessions/mark-perks-seen', {'sessionCode': code, 'playerId': ids[0]})
    res = api.call('/api/sessions/mark-perks-seen', {'sessionCode': code, 'playerId': ids[1]})[1]
    assert res['sessionData']['state'] == 'perks'                        # others see who's ready
    assert [p['hasSeenPerks'] for p in res['sessionData']['players']] == [True, True, False]
    res = api.call('/api/sessions/mark-perks-seen', {'sessionCode': code, 'playerId': ids[2]})[1]
    s = res['sessionData']
    assert s['state'] == 'selecting' and s['commanderDeadline'] > time.time() + 60 and not s.get('perksDeadline')


def test_the_reading_timer_moves_everyone_on(api):
    from api import sessions as sessions_api
    code, ids = lobby(api, 2)
    api.call('/api/sessions/update-settings', {'sessionCode': code, 'playerId': ids[0], 'perksSeconds': 45})
    s = api.call('/api/sessions/start', {'sessionCode': code, 'playerId': ids[0]})[1]
    assert 40 < s['perksDeadline'] - time.time() <= 45
    stored = sessions_api.get_session(code)
    stored['perksDeadline'] = time.time() - 1                            # nobody readied up in time
    sessions_api.save_session(stored)
    _, s = api.session(code)
    assert s['state'] == 'selecting' and all(p['hasSeenPerks'] for p in s['players']) and s['commanderDeadline']


def test_kicking_the_last_reader_or_the_host_moving_on_ends_the_perks_phase(api):
    code, ids = lobby(api, 3)
    api.call('/api/sessions/start', {'sessionCode': code, 'playerId': ids[0]})
    for pid in ids[:2]:
        api.call('/api/sessions/mark-perks-seen', {'sessionCode': code, 'playerId': pid})
    s = api.call('/api/sessions/kick', {'sessionCode': code, 'playerId': ids[0], 'kickPlayerId': ids[2]})[1]['sessionData']
    assert s['state'] == 'selecting'
    code, ids = lobby(api, 2)
    api.call('/api/sessions/start', {'sessionCode': code, 'playerId': ids[0]})
    s = api.call('/api/sessions/force-advance', {'sessionCode': code, 'playerId': ids[0]})[1]
    assert s['state'] == 'selecting'
