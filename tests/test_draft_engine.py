"""Unit tests for the arena draft engine (no network: fake clock + fake card data)."""

import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api.card_roles import compute_targets, essential_counts, roles_for  # noqa: E402
from api.draft_engine import (  # noqa: E402
    BUILD_GRACE_SECONDS, PICK_GRACE_SECONDS, DraftEngine, DraftError, auto_build, best_offer_index,
    build_player_pool, collect_edhrec_candidates, deck_list_text, generate_offer, normalize_settings,
    primary_type, recommended_spell_rounds, scryfall_to_card, validate_deck,
)
from api.kvstore import MemoryStore  # noqa: E402


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


def fake_card(name, type_='Creature', cmc=2, ci=('G',), inc=0.3, syn=0.0, roles=()):
    return {'name': name, 'type': type_, 'typeLine': type_, 'cmc': cmc, 'manaCost': '{1}{G}',
            'colorIdentity': list(ci), 'producedMana': [], 'image': f'https://img/{name}.jpg',
            'inclusionRate': inc, 'synergy': syn, 'roles': list(roles), 'tiers': ['default'], 'source': 'edhrec'}


def fake_pool_builder(source, slug, name, settings, rng):
    types = ['Creature', 'Instant', 'Sorcery', 'Artifact', 'Enchantment']
    need = settings['spellRounds'] * settings['optionsPerRound']
    spells = [fake_card(f'{slug}-spell-{i}', types[i % len(types)], cmc=1 + i % 6, inc=(i % 10) / 10)
              for i in range(int(need * 1.5) + 6)]
    lands = [fake_card(f'{slug}-land-{i}', 'Land', 0, inc=(i % 5) / 5)
             for i in range(settings['landRounds'] * settings['optionsPerRound'] + 6)]
    return {'commander': fake_card(name or slug, ci=('G', 'W')), 'spells': spells, 'lands': lands,
            'typeWeights': {t: 0.2 for t in types}, 'targets': compute_targets(settings['deckSize'], None)}


class FakeRecs:
    """Card source whose Recommander scores strongly favor cards with 'spell-1' in the name."""

    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def recommander_scores(self, commander, deck, candidates):
        self.calls.append((commander, list(deck), len(candidates)))
        if self.fail:
            return None
        return {c: 1.0 for c in candidates if '-spell-1' in c}

    IDENTITIES = [['W'], ['U'], ['B'], ['R'], ['G'], ['W', 'U'], ['B', 'G'], ['R', 'G'], ['U', 'B', 'R'], []]

    def scryfall_collection(self, names):
        """Commander lookups for the lobby's commander roll: every name is a legal commander."""
        found = [{'name': n, 'legalities': {'commander': 'legal'}, 'cmc': 3, 'type_line': 'Legendary Creature',
                  'color_identity': self.IDENTITIES[sum(map(ord, n)) % len(self.IDENTITIES)], 'set': 'fake',
                  'image_uris': {'normal': f'https://img/{n}.jpg', 'art_crop': f'https://img/{n}-art.jpg'}} for n in names]
        return found, []


SMALL = {'spellRounds': 5, 'landRounds': 2, 'pickSeconds': 30, 'buildSeconds': 60, 'startDelaySeconds': 5, 'deckSize': 40,
         'specialRounds': False}


@pytest.fixture
def setup():
    clock = Clock()
    store = MemoryStore(clock=clock)
    engine = DraftEngine(store, source=FakeRecs(), clock=clock, pool_builder=fake_pool_builder)
    return engine, clock, store


def players(n):
    return [{'id': f'p{i}', 'name': f'P{i}', 'number': i + 1, 'commanderSlug': f'cmd{i}', 'commanderName': f'Cmd {i}'}
            for i in range(n)]


def start(engine, clock, n=2, settings=SMALL):
    meta = engine.create_draft(players(n), settings)
    clock.advance(settings.get('startDelaySeconds', 5))
    return meta['id']


def draft_to_building(engine, clock, d, n=1, rounds=7):
    for r in range(rounds):
        for i in range(n):
            engine.submit_pick(d, f'p{i}', r, r % 3)
        if n > 1:       # timed multiplayer rounds run to the timer
            clock.advance(engine.get_state(d, 'p0')['roundSeconds'] + PICK_GRACE_SECONDS + 0.1)
            engine.get_state(d, 'p0')
        clock.advance(1.5)
    return engine.get_state(d, 'p0')


# ---------- settings ----------

def test_settings_defaults_are_fast_rounds():
    s = normalize_settings({})
    assert s['pickSeconds'] == 16 and s['spellRounds'] == 40 and s['landSeconds'] == 10 and s['buildSeconds'] == 60 and s['deckSize'] == 60 and s['adaptive'] is False


def test_settings_are_clamped():
    s = normalize_settings({'deckSize': 500, 'pickSeconds': -4, 'bracket': '3', 'landRounds': 'x', 'adaptive': 0})
    assert s['deckSize'] == 100 and s['pickSeconds'] == 0 and s['bracket'] == 3 and s['landRounds'] == 10
    assert s['adaptive'] is False


def test_recommended_spell_rounds_default_is_40_at_60():
    assert recommended_spell_rounds(60) == 40


# ---------- rounds ----------

def test_countdown_hides_offers_and_rejects_picks(setup):
    engine, clock, _ = setup
    meta = engine.create_draft(players(1), SMALL)
    state = engine.get_state(meta['id'], 'p0')
    assert 'offers' not in state and state['round'] == 0
    assert state['you']['targets']['essentials']['ramp']['target'] >= 1
    with pytest.raises(DraftError):
        engine.submit_pick(meta['id'], 'p0', 0, 0)


def test_timed_multiplayer_rounds_run_to_the_timer_even_when_everyone_picked(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=2)
    s = engine.submit_pick(d, 'p0', 0, 1)
    assert s['pickAccepted'] and s['round'] == 0
    assert [p['pickedThisRound'] for p in s['players']] == [True, False]
    assert engine.submit_pick(d, 'p1', 0, 2)['round'] == 0           # everyone picked: still waits
    clock.advance(SMALL['pickSeconds'] + PICK_GRACE_SECONDS + 0.1)
    assert engine.get_state(d, 'p0')['round'] == 1


def test_untimed_multiplayer_and_solo_rounds_end_when_everyone_picked(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=2, settings=dict(SMALL, pickSeconds=0, landSeconds=0))
    engine.submit_pick(d, 'p0', 0, 1)
    assert engine.submit_pick(d, 'p1', 0, 2)['round'] == 1
    solo = start(engine, clock, n=1)
    assert engine.submit_pick(solo, 'p0', 0, 0)['round'] == 1


def test_cannot_pick_twice_or_out_of_range(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=2)
    assert engine.submit_pick(d, 'p0', 0, 0)['pickAccepted']
    assert not engine.submit_pick(d, 'p0', 0, 2)['pickAccepted']
    assert engine.get_state(d, 'p0')['picks']['0']['index'] == 0
    for bad in [('p1', 0, 7), ('p1', 3, 0), ('stranger', 0, 0)]:
        with pytest.raises(DraftError):
            engine.submit_pick(d, *bad)


def test_timeout_autopicks_the_best_card_for_the_deck(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=2)
    engine.submit_pick(d, 'p0', 0, 0)
    offers = engine.get_state(d, 'p1')['offers']
    clock.advance(30 + PICK_GRACE_SECONDS + 0.1)
    s = engine.get_state(d, 'p1')
    assert s['round'] == 1 and s['picks']['0']['auto'] is True
    assert s['picks']['0']['index'] == best_offer_index(offers, [], s['you']['targets'])
    assert engine.get_state(d, 'p0')['picks']['0'] == {'index': 0, 'index2': None, 'indexes': [0], 'auto': False}


def test_best_offer_index_breaks_ties_on_synergy():
    offers = [fake_card('a', inc=0.5, syn=0.1), fake_card('b', inc=0.5, syn=0.3), fake_card('c', inc=0.2)]
    assert best_offer_index(offers) == 1 and best_offer_index([]) == -1


def test_pick_inside_grace_period_is_accepted(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=1)
    clock.advance(30 + PICK_GRACE_SECONDS / 2)
    s = engine.submit_pick(d, 'p0', 0, 2)
    assert s['pickAccepted'] and s['picks']['0'] == {'index': 2, 'index2': None, 'indexes': [2], 'auto': False}


def test_long_absence_autopicks_every_round_then_auto_builds(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=2)
    clock.advance(10_000)
    s = engine.get_state(d, 'p0')
    assert s['phase'] == 'complete'
    assert len(s['picks']) == 7 and all(p['auto'] for p in s['picks'].values())
    assert s['deck']['autoBuilt'] and len(s['deck']['cards']) + sum(s['deck']['basics'].values()) + 1 == 40


def test_untimed_draft_never_autopicks(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=2, settings=dict(SMALL, pickSeconds=0))
    clock.advance(10_000)
    assert engine.get_state(d, 'p0')['round'] == 0


def test_next_round_has_gap_and_new_offers(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=1)
    first = engine.get_state(d, 'p0')['offers']
    s = engine.submit_pick(d, 'p0', 0, 0)
    assert s['round'] == 1 and s['offers']           # sent during the gap so the page can preload images...
    with pytest.raises(DraftError):
        engine.submit_pick(d, 'p0', 1, 0)               # ...but not pickable before the round starts
    clock.advance(1.5)
    second = engine.get_state(d, 'p0')['offers']
    assert {c['name'] for c in first}.isdisjoint({c['name'] for c in second})


def test_no_card_is_ever_offered_twice_in_a_full_draft(setup):
    engine, clock, _ = setup
    settings = dict(SMALL, spellRounds=40, landRounds=6)
    d = start(engine, clock, n=1, settings=settings)
    seen = []
    for r in range(46):
        offers = engine.get_state(d, 'p0')['offers']
        assert len(offers) == 3
        seen += [c['name'] for c in offers]
        engine.submit_pick(d, 'p0', r, 0)
        clock.advance(1.5)
    assert len(seen) == len(set(seen)) == 138


def test_land_rounds_follow_spell_rounds(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=1)
    for r in range(5):
        engine.submit_pick(d, 'p0', r, 0)
        clock.advance(1.5)
    s = engine.get_state(d, 'p0')
    assert s['round'] == 5 and s['roundKind'] == 'land'
    assert all(c['type'] == 'Land' for c in s['offers'])


def test_concurrent_advancement_only_happens_once(setup):
    engine, clock, store = setup
    d = start(engine, clock, n=2)
    clock.advance(31 + PICK_GRACE_SECONDS)
    store.set_nx(f'draft:{d}:adv:0', '1')   # a second advancer that lost the lock must not act
    s = engine.get_state(d, 'p0')
    assert s['round'] == 0 and '0' not in s['picks']


def test_offers_are_stable_across_repeated_reads(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=1)
    a = engine.get_state(d, 'p0')['offers']
    b = engine.get_state(d, 'p0', include_pool=True)['offers']
    assert a == b


# ---------- adaptive offers ----------

def test_every_third_pick_refreshes_recommander_scores(setup):
    engine, clock, store = setup
    d = start(engine, clock, n=1, settings=dict(SMALL, adaptive=True))
    for r in range(2):
        engine.submit_pick(d, 'p0', r, 1)
        clock.advance(1.5)
    assert engine.source.calls == [] and not store.get(f'draft:{d}:recs:p0')
    engine.submit_pick(d, 'p0', 2, 1)
    commander, deck, n_candidates = engine.source.calls[-1]
    assert commander == 'Cmd 0' and len(deck) == 3 and n_candidates > 0
    assert store.get(f'draft:{d}:recs:p0')


def test_recommander_calls_respect_a_global_per_minute_budget(setup):
    engine, clock, store = setup
    from api import draft_engine
    allowed = [engine._recs_allowed() for _ in range(draft_engine.RECS_CALLS_PER_MINUTE + 5)]
    assert allowed.count(True) == draft_engine.RECS_CALLS_PER_MINUTE
    clock.advance(61)
    assert engine._recs_allowed()


def test_rate_limit_response_backs_off_for_everyone(setup):
    engine, clock, store = setup

    class Limited(FakeRecs):
        def recommander_scores(self, *a):
            self.rate_limited = True
            return None
    engine.source = Limited()
    d = start(engine, clock, n=1, settings=dict(SMALL, adaptive=True))
    for r in range(3):
        engine.submit_pick(d, 'p0', r, 0)
        clock.advance(1.5)
    assert store.get('recs:backoff') and not engine._recs_allowed()


def test_adaptive_offers_lean_toward_recommended_cards():
    pool = [fake_card(f'x-spell-{i}', inc=0.3) for i in range(200)]
    liked = {c['name']: 1.0 for c in pool if c['name'].startswith('x-spell-1')}   # ~55 of 200
    recs = {'scores': liked, 'picks': 20}

    def share(r):
        hits = total = 0
        for seed in range(200):
            for c in generate_offer(pool, set(), {}, None, r, 3, random.Random(seed)):
                hits += c['name'] in liked
                total += 1
        return hits / total

    assert share(recs) > share(None) + 0.2


def test_recommander_failure_does_not_break_the_draft():
    clock = Clock()
    engine = DraftEngine(MemoryStore(clock=clock), source=FakeRecs(fail=True), clock=clock, pool_builder=fake_pool_builder)
    d = start(engine, clock, n=1)
    assert engine.submit_pick(d, 'p0', 0, 0)['pickAccepted']
    clock.advance(1.5)
    assert len(engine.get_state(d, 'p0')['offers']) == 3


def test_non_adaptive_drafts_skip_recommander(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=1, settings=dict(SMALL, adaptive=False))
    engine.submit_pick(d, 'p0', 0, 0)
    assert engine.source.calls == []


# ---------- building + finalize ----------

def test_finalize_validates_size_and_rounds(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=1)
    s = draft_to_building(engine, clock, d)
    assert s['phase'] == 'building' and len(s['pool']) == 7 and s['buildDeadline']
    keep = [c['round'] for c in s['pool']][:6]
    with pytest.raises(DraftError, match='needs at least 40'):
        engine.finalize(d, 'p0', keep, {'G': 10})
    with pytest.raises(DraftError, match='outside your color identity'):
        engine.finalize(d, 'p0', keep, {'U': 33})
    with pytest.raises(DraftError, match='No card picked'):
        engine.finalize(d, 'p0', keep + [99], {'G': 32})
    big = engine.finalize(d, 'p0', keep, {'G': 25, 'W': 13})          # over 40 is allowed (e.g. self-mill)
    assert 1 + len(big['cards']) + sum(big['basics'].values()) == 45
    deck = engine.finalize(d, 'p0', keep, {'G': 20, 'W': 13})
    assert deck['code'] and len(deck['cards']) == 6 and len(deck['cut']) == 1 and not deck['autoBuilt']
    assert deck['deckList'].splitlines()[0] == '1 Cmd 0'
    assert engine.get_shared_deck(deck['code'])['code'] == deck['code']
    assert engine.get_state(d, 'p0')['phase'] == 'complete'


def test_refinalize_before_deadline_keeps_share_code(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=1)
    keep = [c['round'] for c in draft_to_building(engine, clock, d)['pool']]
    a = engine.finalize(d, 'p0', keep, {'G': 32})
    b = engine.finalize(d, 'p0', keep[:-1], {'G': 33})
    assert a['code'] == b['code'] and len(engine.get_shared_deck(a['code'])['cards']) == 6


def test_build_deadline_auto_finishes_from_the_autosave(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=2)
    s = draft_to_building(engine, clock, d, n=2)
    keep = [c['round'] for c in s['pool']]
    engine.save_build(d, 'p1', keep[:5], {'G': 30, 'W': 4})          # p1 was mid-edit: 1+5+34 = 40
    engine.finalize(d, 'p0', keep, {'G': 32})
    assert engine.get_state(d, 'p0')['phase'] == 'building'
    clock.advance(60 + BUILD_GRACE_SECONDS + 0.1)
    s1 = engine.get_state(d, 'p1')
    assert s1['phase'] == 'complete' and s1['deck']['autoBuilt']
    assert len(s1['deck']['cards']) == 5 and s1['deck']['basics'] == {'G': 30, 'W': 4}
    # The host's own deck is untouched, and late edits can't overwrite the locked result.
    assert not engine.get_state(d, 'p0')['deck']['autoBuilt']
    assert engine.finalize(d, 'p1', keep, {'G': 32})['autoBuilt']


def test_build_without_autosave_still_produces_a_legal_deck(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=1)
    draft_to_building(engine, clock, d)
    clock.advance(61 + BUILD_GRACE_SECONDS)
    deck = engine.get_state(d, 'p0')['deck']
    assert 1 + len(deck['cards']) + sum(deck['basics'].values()) == 40
    assert set(deck['basics']) <= {'G', 'W'}


def test_finalize_before_building_is_rejected(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=1)
    with pytest.raises(DraftError, match='not started'):
        engine.finalize(d, 'p0', [], {'G': 39})


def test_save_build_outside_building_is_ignored(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=1)
    assert engine.save_build(d, 'p0', [0], {'G': 1}) == {'saved': False}


# ---------- auto build ----------

TOWER = fake_card('Command Tower', 'Land', 0, ci=())


def test_command_tower_defaults_on_for_two_colors_and_counts_toward_size():
    picked = picked_cards(40, 4)
    keep, basics, tower = auto_build({'deckSize': 60}, {'colorIdentity': ['G', 'W']}, picked, tower=TOWER)
    assert tower and 2 + len(keep) + sum(basics.values()) == 60
    lands = sum(1 for r in keep if picked[r]['type'] == 'Land') + sum(basics.values()) + 1
    assert lands == 24                                   # 24 lands at 60 cards
    res = validate_deck({'deckSize': 5}, {'colorIdentity': ['G', 'W']}, {0: fake_card('A')}, [0], {'G': 2}, TOWER, True)
    assert [c['name'] for c in res['cards']] == ['A', 'Command Tower']


def test_command_tower_is_optional_for_mono_color_and_impossible_for_colorless():
    picked = picked_cards(30)
    assert auto_build({'deckSize': 60}, {'colorIdentity': ['G']}, picked, tower=TOWER)[2] is False
    assert auto_build({'deckSize': 60}, {'colorIdentity': ['G']}, picked, {'keepRounds': [], 'basics': {}, 'commandTower': True}, tower=TOWER)[2] is True
    with pytest.raises(DraftError, match='Command Tower'):
        validate_deck({'deckSize': 3}, {'colorIdentity': []}, {0: fake_card('A')}, [0], {}, None, True)


def test_land_recommendation_is_39_per_100():
    from api.draft_engine import recommended_lands
    assert [recommended_lands([], n) for n in (60, 80, 100)] == [24, 32, 39]


def test_ideal_ramp_costs_follow_commander_cost():
    from api.draft_engine import ideal_ramp_cmcs
    assert ideal_ramp_cmcs(2) == [] and ideal_ramp_cmcs(4) == [2] and ideal_ramp_cmcs(6) == [] and ideal_ramp_cmcs(7) == []  # only commanders costing 5 or less
    assert ideal_ramp_cmcs(3) == [1, 3] and ideal_ramp_cmcs(5) == [1, 3]


def test_offers_favor_ramp_that_curves_into_the_commander():
    pool = [fake_card(f'r2-{i}', 'Artifact', cmc=2, roles=['ramp']) for i in range(50)] + \
           [fake_card(f'r3-{i}', 'Artifact', cmc=3, roles=['ramp']) for i in range(50)]

    def share_two_drops(ideal):
        hits = total = 0
        for seed in range(300):
            for c in generate_offer(pool, set(), {}, None, None, 3, random.Random(seed), ideal_ramp=ideal):
                hits += c['cmc'] == 2
                total += 1
        return hits / total

    assert share_two_drops([2]) > share_two_drops(None) + 0.05


def test_sol_ring_counts_as_a_game_changer():
    from api.draft_engine import EXTRA_GAME_CHANGERS, normalize_settings
    assert 'Sol Ring' in EXTRA_GAME_CHANGERS
    s = normalize_settings({})
    assert s['bracket'] == 2 and s['landRounds'] == 10 and s['includeGameChangers'] is False


def picked_cards(n_spells, n_lands=0):
    picked = {i: dict(fake_card(f's{i}', syn=i / 100), round=i) for i in range(n_spells)}
    for j in range(n_lands):
        picked[n_spells + j] = dict(fake_card(f'l{j}', 'Land', 0), round=n_spells + j)
    return picked


def test_auto_build_cuts_lowest_synergy_spells_when_over():
    picked = picked_cards(40, 6)
    keep, basics, tower = auto_build({'deckSize': 60}, {'colorIdentity': ['G']}, picked)
    assert 1 + len(keep) + sum(basics.values()) == 60 and tower is False
    assert 0 not in keep and 39 in keep          # s0 has the lowest synergy
    assert all(r in keep for r in range(40, 46))  # nonbasic lands are never cut first


def test_auto_build_fills_with_basics_when_under():
    keep, basics, tower = auto_build({'deckSize': 60}, {'colorIdentity': ['G', 'W'], 'manaCost': '{G}{W}'}, picked_cards(10),
                                     tower=TOWER)
    assert tower is True and len(keep) == 10 and sum(basics.values()) == 48 and set(basics) <= {'G', 'W'}


def test_auto_build_respects_saved_choices_and_fixes_size():
    picked = picked_cards(30)
    keep, basics, _ = auto_build({'deckSize': 40}, {'colorIdentity': ['G']}, picked,
                                 {'keepRounds': list(range(20)), 'basics': {'G': 25, 'U': 3}})
    assert 1 + len(keep) + sum(basics.values()) == 40 and 'U' not in basics


# ---------- targets + roles ----------

def test_generic_targets_scale_to_deck_size():
    t60 = compute_targets(60, None)['essentials']
    t100 = compute_targets(100, None)['essentials']
    assert t60['ramp']['target'] == 5 and t60['wipe']['target'] == 2      # early ramp: 8 per 99
    assert t100['ramp']['target'] == 8 and t100['wipe']['target'] == 3


def test_commander_targets_follow_the_average_deck_but_stay_sane():
    avg = [fake_card(f'r{i}', roles=['ramp']) for i in range(25)] + [fake_card(f'x{i}') for i in range(74)]
    t = compute_targets(60, avg, average_deck_size=99)['essentials']
    assert t['ramp']['commanderPer99'] == 25 and t['ramp']['per99'] == 12.8  # clamped to 1.6x generic (8)
    assert t['ramp']['source'] == 'commander'


def test_essential_counts_ignore_lands():
    cards = [fake_card('a', roles=['ramp']), fake_card('L', 'Land', roles=['ramp']), fake_card('b', roles=['removal', 'advantage'])]
    assert essential_counts(cards) == {'ramp': 1, 'advantage': 1, 'removal': 1, 'wipe': 0}


def test_essentials_are_the_agreed_four():
    t = compute_targets(60, None)['essentials']
    assert list(t) == ['ramp', 'advantage', 'removal', 'wipe']
    assert [v['label'] for v in t.values()] == ['Early Ramp', 'Card advantage', 'Removal', 'Board wipes']
    assert roles_for('Not A Real Card Name') == []


# ---------- pure helpers ----------

def test_primary_type_prefers_land_then_creature():
    assert primary_type('Artifact Creature — Golem') == 'Creature'
    assert primary_type('Land Creature — Forest Dryad') == 'Land'
    assert primary_type('Instant // Land') == 'Instant'


def test_scryfall_to_card_handles_double_faced_cards():
    sf = {'name': 'Front // Back', 'cmc': 3, 'type_line': 'Creature // Land', 'color_identity': ['G'],
          'card_faces': [{'mana_cost': '{2}{G}', 'type_line': 'Creature', 'image_uris': {'normal': 'f.jpg'}},
                         {'mana_cost': '', 'type_line': 'Land', 'image_uris': {'normal': 'b.jpg'}}]}
    c = scryfall_to_card(sf)
    assert c['manaCost'] == '{2}{G}' and c['image'] == 'f.jpg' and c['imageBack'] == 'b.jpg' and c['type'] == 'Creature'


def test_collect_candidates_uses_num_decks_for_inclusion():
    page = {'cardlists': [
        {'tag': 'creatures', 'cardviews': [{'name': 'Bear', 'synergy': 0.1, 'num_decks': 50, 'potential_decks': 100}]},
        {'tag': 'lands', 'cardviews': [{'name': 'Forest'}, {'name': 'Temple', 'num_decks': 10, 'potential_decks': 100}]},
        {'tag': 'gamechangers', 'cardviews': [{'name': 'Big Spell'}]},
    ]}
    c = collect_edhrec_candidates([('default', page), ('budget', page)], include_gc=False)
    assert set(c) == {'Bear', 'Temple'}
    assert c['Bear']['tiers'] == ['default', 'budget'] and c['Bear']['inclusionRate'] == 0.5
    assert c['Temple']['isLand']


def test_validate_deck_and_list_text():
    picked = {0: fake_card('A'), 1: fake_card('B', 'Instant', 1)}
    res = validate_deck({'deckSize': 5}, {'colorIdentity': ['G']}, picked, [0, 1], {'G': 2})
    assert res['total'] == 5
    assert deck_list_text({'name': 'Cmd'}, res['cards'], res['basics']).splitlines() == ['1 Cmd', '1 A', '1 B', '2 Forest']


class FakeSource:
    """Minimal EDHRec/Scryfall fake for build_player_pool."""

    def __init__(self, n_spells=200, n_lands=30):
        self.spells = [f'Spell {i}' for i in range(n_spells)]
        self.lands = [f'Land {i}' for i in range(n_lands)]

    def edhrec_page(self, slug, bracket, budget):
        return {'card': {'name': 'Test Commander', 'num_decks': 500}, 'cardlists': [
            {'tag': 'creatures', 'cardviews': [{'name': n, 'synergy': 0.1, 'num_decks': 5, 'potential_decks': 10}
                                               for n in self.spells[:120]]},
            {'tag': 'instants', 'cardviews': [{'name': n} for n in self.spells[120:]]},
            {'tag': 'lands', 'cardviews': [{'name': n} for n in self.lands]},
        ]}

    def average_deck(self, slug, bracket):
        return {'typeWeights': {'Creature': 0.6, 'Instant': 0.4}, 'cards': self.spells[:60] + self.lands[:10] + ['Forest'] * 29}

    def _sf(self, name):
        land = name.startswith('Land')
        num = int(name.split()[-1]) if name.split()[-1].isdigit() else 0
        return {'name': name, 'cmc': 0 if land else 1 + num % 5,
                'type_line': 'Land' if land else ('Creature' if num < 120 else 'Instant'),
                'color_identity': ['G'], 'legalities': {'commander': 'legal'}, 'image_uris': {'normal': f'{name}.jpg'}}

    def scryfall_collection(self, names):
        return [self._sf(n) for n in names if n != 'Forest'], []

    def scryfall_search(self, query, max_cards=350):
        if 't:land' in query and '-t:land' not in query:
            return [self._sf(f'Land {1000 + i}') for i in range(40)]
        return [self._sf(f'Spell {1000 + i}') for i in range(200)]


def test_build_player_pool_has_enough_unique_cards_and_targets():
    pool = build_player_pool(FakeSource(), 'test-commander', None, normalize_settings({}), random.Random(3))
    names = [c['name'] for c in pool['spells'] + pool['lands']]
    assert len(names) == len(set(names))
    assert len(pool['spells']) >= 120 and len(pool['lands']) >= 18
    assert all(c['type'] != 'Land' for c in pool['spells']) and all(c['type'] == 'Land' for c in pool['lands'])
    assert pool['commander']['name'] == 'Test Commander'
    assert pool['targets']['curveSource'] == 'commander'


def test_build_player_pool_tops_up_small_pools_from_scryfall():
    pool = build_player_pool(FakeSource(n_spells=60, n_lands=6), 'x', 'Test Commander',
                             normalize_settings({'spellRounds': 40, 'landRounds': 6}), random.Random(5))
    assert len(pool['spells']) >= 120 and len(pool['lands']) >= 18
    assert any(c['source'] == 'scryfall' for c in pool['spells'])


def test_round_ends_when_everyone_picked_even_slightly_before_official_start(setup):
    """Regression: early (clock-jitter) picks by everyone left the round stuck until the next poll."""
    engine, clock, _ = setup
    meta = engine.create_draft(players(2), dict(SMALL, pickSeconds=0, landSeconds=0))
    clock.advance(SMALL['startDelaySeconds'] - 0.2)      # 0.2s before the official start
    engine.submit_pick(meta['id'], 'p0', 0, 0)
    s = engine.submit_pick(meta['id'], 'p1', 0, 1)
    assert s['round'] == 1


# ---------- drafting perks ----------

from api.draft_engine import (  # noqa: E402
    ARCHETYPE_ROUNDS, BONUS_ROUND, PREP_BUILD_GRACE_SECONDS, PREP_GRACE_SECONDS, PREP_SECONDS,
    archetypes_from_taglinks, build_theme_pool, draft_effects,
)

ARCHETYPE = {'id': 'archetype_focus', 'name': 'Archetype Focus', 'effects': {'archetype': True, 'archetypeRounds': 20}}
FOURTH = {'id': 'fourth_option', 'name': 'Fourth Option', 'effects': {'extraOptions': 1}}
MULLIGAN = {'id': 'mulligan_2', 'name': 'Mulligan', 'effects': {'rerolls': 2}}
DOUBLE = {'id': 'double_pick_1', 'name': 'Double Pick', 'effects': {'doublePicks': 1}}


def perk_pool_builder(source, slug, name, settings, rng):
    pool = fake_pool_builder(source, slug, name, settings, rng)
    pool['archetypes'] = [{'slug': 'tokens', 'name': 'Tokens', 'count': 900}, {'slug': 'burn', 'name': 'Burn', 'count': 300}]
    return pool


def fake_theme_builder(source, slug, archetype, commander, settings, base_targets):
    if archetype['slug'] == 'burn':
        raise DraftError('EDHREC is down', 502)
    spells = [fake_card(f'{archetype["slug"]}-theme-{i}', inc=0.5) for i in range(80)]
    targets = dict(base_targets or {}, archetype=archetype['name'], marker='theme-targets')
    return {'slug': archetype['slug'], 'name': archetype['name'], 'count': archetype['count'],
            'spells': spells, 'targets': targets, 'typeWeights': None}


@pytest.fixture
def perk_setup():
    clock = Clock()
    store = MemoryStore(clock=clock)
    engine = DraftEngine(store, source=FakeRecs(), clock=clock, pool_builder=perk_pool_builder,
                         theme_builder=fake_theme_builder)
    return engine, clock, store


def perk_players(*perk_lists):
    out = players(len(perk_lists))
    for p, perks in zip(out, perk_lists):
        p['perks'] = list(perks)
    return out


def test_draft_effects_combine_and_cap_extra_options():
    eff = draft_effects([FOURTH, FOURTH, FOURTH, MULLIGAN, DOUBLE, ARCHETYPE, {'id': 'x', 'effects': {'distributionShift': -50}}])
    assert eff == {'archetype': True, 'archetypeRounds': 20, 'extraOptions': 2, 'rerolls': 2, 'doublePicks': 1, 'takeAll': 0, 'scout': False}
    assert draft_effects(None) == {'archetype': False, 'archetypeRounds': 0, 'extraOptions': 0, 'rerolls': 0, 'doublePicks': 0, 'takeAll': 0, 'scout': False}


def test_archetypes_come_from_taglinks_by_popularity():
    tags = [{'slug': 'tokens', 'value': 'Tokens', 'count': 50}, {'slug': 'goblins', 'value': 'Goblins', 'count': 900},
            {'slug': 'rare', 'value': 'Rare', 'count': 2}] + [{'slug': f't{i}', 'value': f'T{i}', 'count': 10 + i} for i in range(10)]
    out = archetypes_from_taglinks(tags)
    assert out[0] == {'slug': 'goblins', 'name': 'Goblins', 'count': 900}
    assert len(out) == 3 and all(a['slug'] != 'rare' for a in out)


def test_without_archetype_perk_there_is_no_prep_phase(perk_setup):
    engine, clock, _ = perk_setup
    meta = engine.create_draft(perk_players([MULLIGAN], []), SMALL)
    assert meta['phase'] == 'drafting'
    assert engine.get_state(meta['id'], 'p0')['phase'] == 'drafting'


def test_archetype_prep_holds_everyone_until_chosen(perk_setup):
    engine, clock, _ = perk_setup
    meta = engine.create_draft(perk_players([ARCHETYPE], []), SMALL)
    d = meta['id']
    s1 = engine.get_state(d, 'p1')
    assert s1['phase'] == 'prep' and 'offers' not in s1 and s1['prepDeadline'] == clock() + PREP_SECONDS
    assert [p['choosingArchetype'] for p in s1['players']] == [True, False]
    assert s1['players'][0]['archetypeOptions'] == [{'name': 'Tokens', 'count': 900}, {'name': 'Burn', 'count': 300}]   # p1 sees what p0 weighs
    assert s1['players'][1]['archetypeOptions'] == []
    s0 = engine.get_state(d, 'p0')
    assert [a['slug'] for a in s0['you']['archetypes']] == ['tokens', 'burn']
    with pytest.raises(DraftError):
        engine.submit_pick(d, 'p1', 0, 0)            # nobody drafts during prep
    with pytest.raises(DraftError):
        engine.submit_prep(d, 'p1', 'tokens')        # p1 has no Archetype Focus
    s = engine.submit_prep(d, 'p0', 'tokens')
    assert s['phase'] == 'drafting' and s['roundStartedAt'] == clock() + SMALL['startDelaySeconds']
    assert s['you']['theme']['name'] == 'Tokens' and s['you']['themeRounds'] == SMALL['spellRounds']
    assert s['you']['targets']['marker'] == 'theme-targets'
    assert engine.get_state(d, 'p1')['players'][0]['theme']['name'] == 'Tokens'   # others see it


def test_archetype_picks_come_from_the_archetype_then_the_commander_pool(perk_setup):
    engine, clock, _ = perk_setup
    settings = dict(SMALL, spellRounds=24, landRounds=1)
    meta = engine.create_draft(perk_players([ARCHETYPE]), settings)
    s = engine.submit_prep(meta['id'], 'p0', 'tokens')
    assert s['you']['themeRounds'] == ARCHETYPE_ROUNDS
    clock.advance(settings['startDelaySeconds'])
    for r in range(24):
        s = engine.get_state(meta['id'], 'p0')
        from_theme = all('-theme-' in c['name'] for c in s['offers'])
        assert from_theme == (r < ARCHETYPE_ROUNDS) and s['themeRound'] == (r < ARCHETYPE_ROUNDS)
        engine.submit_pick(meta['id'], 'p0', r, 0)
        clock.advance(1.5)


def test_declining_the_archetype_drafts_normally(perk_setup):
    engine, clock, _ = perk_setup
    meta = engine.create_draft(perk_players([ARCHETYPE]), SMALL)
    s = engine.submit_prep(meta['id'], 'p0', None)
    assert s['phase'] == 'drafting' and s['you']['theme'] is None and s['you']['themeRounds'] == 0
    clock.advance(SMALL['startDelaySeconds'])
    assert not any('-theme-' in c['name'] for c in engine.get_state(meta['id'], 'p0')['offers'])


def test_prep_times_out_for_everyone_together(perk_setup):
    engine, clock, _ = perk_setup
    meta = engine.create_draft(perk_players([ARCHETYPE], [ARCHETYPE]), SMALL)
    engine.submit_prep(meta['id'], 'p0', 'tokens')
    clock.advance(PREP_SECONDS + PREP_GRACE_SECONDS - 0.5)
    assert engine.get_state(meta['id'], 'p0')['phase'] == 'prep'      # p1 still deciding
    clock.advance(1)
    s = engine.get_state(meta['id'], 'p1')
    assert s['phase'] == 'drafting' and s['you']['theme'] is None
    assert s['players'][0]['theme']['name'] == 'Tokens'
    with pytest.raises(DraftError):
        engine.submit_prep(meta['id'], 'p1', 'tokens')


def test_a_loading_archetype_gets_extra_time_at_the_deadline(perk_setup):
    engine, clock, store = perk_setup
    meta = engine.create_draft(perk_players([ARCHETYPE]), SMALL)
    store.set(f'draft:{meta["id"]}:prep:p0', '{"status": "building", "slug": "tokens", "name": "Tokens"}')
    clock.advance(PREP_SECONDS + PREP_GRACE_SECONDS + 1)
    assert engine.get_state(meta['id'], 'p0')['phase'] == 'prep'
    clock.advance(PREP_BUILD_GRACE_SECONDS)
    assert engine.get_state(meta['id'], 'p0')['phase'] == 'drafting'


def test_failed_archetype_load_lets_the_player_choose_again(perk_setup):
    engine, clock, _ = perk_setup
    meta = engine.create_draft(perk_players([ARCHETYPE]), SMALL)
    with pytest.raises(DraftError):
        engine.submit_prep(meta['id'], 'p0', 'burn')
    assert engine.get_state(meta['id'], 'p0')['phase'] == 'prep'
    assert engine.submit_prep(meta['id'], 'p0', 'tokens')['you']['theme']['slug'] == 'tokens'


def test_unknown_archetype_is_rejected(perk_setup):
    engine, clock, _ = perk_setup
    meta = engine.create_draft(perk_players([ARCHETYPE]), SMALL)
    with pytest.raises(DraftError):
        engine.submit_prep(meta['id'], 'p0', 'not-offered')


def test_fourth_option_shows_more_cards_only_to_its_owner(perk_setup):
    engine, clock, _ = perk_setup
    d = engine.create_draft(perk_players([FOURTH], []), SMALL)['id']
    clock.advance(SMALL['startDelaySeconds'])
    assert len(engine.get_state(d, 'p0')['offers']) == 4
    assert len(engine.get_state(d, 'p1')['offers']) == 3


def test_mulligan_replaces_the_offer_and_never_repeats_cards(perk_setup):
    engine, clock, _ = perk_setup
    d = engine.create_draft(perk_players([MULLIGAN], []), SMALL)['id']
    clock.advance(SMALL['startDelaySeconds'])
    first = engine.get_state(d, 'p0')['offers']
    s = engine.reroll(d, 'p0', 0, seen=0)
    second = s['offers']
    assert s['rerolled'] and s['rerollsThisRound'] == 1 and s['you']['rerollsLeft'] == 1
    assert {c['name'] for c in first}.isdisjoint({c['name'] for c in second})
    again = engine.reroll(d, 'p0', 0, seen=0)          # double click: same mulligan, not a second one
    assert again['offers'] == second and again['you']['rerollsLeft'] == 1
    engine.submit_pick(d, 'p0', 0, 1)
    with pytest.raises(DraftError):
        engine.reroll(d, 'p0', 0, seen=1)              # already picked
    picked = engine.get_state(d, 'p0', include_pool=True)['pool']
    assert picked[0]['name'] == second[1]['name']
    with pytest.raises(DraftError):
        engine.reroll(d, 'p1', 0, seen=0)              # no perk


def test_mulligans_run_out_and_mulliganed_cards_never_return(perk_setup):
    engine, clock, _ = perk_setup
    settings = dict(SMALL, spellRounds=30)
    d = engine.create_draft(perk_players([MULLIGAN]), settings)['id']
    clock.advance(settings['startDelaySeconds'])
    gone = {c['name'] for c in engine.get_state(d, 'p0')['offers']}
    engine.reroll(d, 'p0', 0, seen=0)
    s = engine.reroll(d, 'p0', 0, seen=1)
    gone |= {c['name'] for c in engine.get_state(d, 'p0')['offers']}
    assert s['you']['rerollsLeft'] == 0
    with pytest.raises(DraftError):
        engine.reroll(d, 'p0', 0, seen=2)
    seen_later = set()
    for r in range(30):
        offers = engine.get_state(d, 'p0')['offers']
        if r:
            seen_later |= {c['name'] for c in offers}
        engine.submit_pick(d, 'p0', r, 0)
        clock.advance(1.5)
    assert not gone & seen_later


def test_mulligan_is_refused_after_the_deadline(perk_setup):
    engine, clock, _ = perk_setup
    d = engine.create_draft(perk_players([MULLIGAN]), SMALL)['id']
    clock.advance(SMALL['startDelaySeconds'] + SMALL['pickSeconds'] + 0.5)
    with pytest.raises(DraftError):
        engine.reroll(d, 'p0', 0, seen=0)
    assert engine.get_state(d, 'p0')['you']['rerollsLeft'] == 2


def test_double_pick_takes_two_cards_once(perk_setup):
    engine, clock, _ = perk_setup
    d = engine.create_draft(perk_players([DOUBLE]), SMALL)['id']
    clock.advance(SMALL['startDelaySeconds'])
    offers = engine.get_state(d, 'p0')['offers']
    with pytest.raises(DraftError):
        engine.submit_pick(d, 'p0', 0, 1, index2=1)    # same card twice
    s = engine.submit_pick(d, 'p0', 0, 0, index2=2)
    assert s['picks']['0'] == {'index': 0, 'index2': 2, 'indexes': [0, 2], 'auto': False} and s['you']['doublePicksLeft'] == 0
    pool = engine.get_state(d, 'p0', include_pool=True)['pool']
    assert [c['name'] for c in pool] == [offers[0]['name'], offers[2]['name']]
    assert pool[1]['round'] == BONUS_ROUND and pool[1]['bonus']
    clock.advance(1.5)
    with pytest.raises(DraftError):
        engine.submit_pick(d, 'p0', 1, 0, index2=1)    # used up


def test_rejected_double_pick_does_not_spend_the_perk(perk_setup):
    engine, clock, _ = perk_setup
    d = engine.create_draft(perk_players([DOUBLE], []), SMALL)['id']
    clock.advance(SMALL['startDelaySeconds'])
    engine.submit_pick(d, 'p0', 0, 0)
    s = engine.submit_pick(d, 'p0', 0, 1, index2=2)    # already picked this round
    assert not s['pickAccepted'] and s['you']['doublePicksLeft'] == 1


def test_bonus_card_from_a_double_pick_can_be_kept_in_the_deck(perk_setup):
    engine, clock, _ = perk_setup
    d = engine.create_draft(perk_players([DOUBLE]), SMALL)['id']
    clock.advance(SMALL['startDelaySeconds'])
    engine.submit_pick(d, 'p0', 0, 0, index2=1)
    clock.advance(1.5)
    for r in range(1, 7):
        engine.submit_pick(d, 'p0', r, 0)
        clock.advance(1.5)
    s = engine.get_state(d, 'p0')
    keep = [c['round'] for c in s['pool']]
    assert BONUS_ROUND in keep and len(keep) == 8
    deck = engine.finalize(d, 'p0', keep, {'G': 31}, command_tower=False)
    assert any(c['round'] == BONUS_ROUND for c in deck['cards'])


def test_table_shows_everyones_picks_live(perk_setup):
    engine, clock, _ = perk_setup
    d = engine.create_draft(perk_players([], []), SMALL)['id']
    clock.advance(SMALL['startDelaySeconds'])
    offers = engine.get_state(d, 'p1')['offers']
    engine.submit_pick(d, 'p1', 0, 2)
    t = engine.get_table(d, 'p0')
    me, other = t['players']
    assert me['isYou'] and me['pickCount'] == 0
    assert other['pickCount'] == 1 and other['recent'][0]['name'] == offers[2]['name']   # before the round ends
    picks = engine.get_player_picks(d, 'p0', 'p1')
    assert [c['name'] for c in picks['cards']] == [offers[2]['name']] and picks['player']['commander']['name']
    with pytest.raises(DraftError):
        engine.get_table(d, 'stranger')
    with pytest.raises(DraftError):
        engine.get_player_picks(d, 'p0', 'nobody')


class ThemeSource(FakeSource):
    def __init__(self, thin_bracket=False):
        super().__init__()
        self.thin_bracket = thin_bracket
        self.calls = []

    def edhrec_theme_page(self, slug, bracket, theme):
        self.calls.append(('page', bracket))
        n = 20 if (self.thin_bracket and bracket != 'any') else 150
        return {'cardlists': [{'tag': 'creatures', 'cardviews': [
            {'name': f'Spell {i}', 'synergy': 0.2, 'num_decks': 40, 'potential_decks': 80} for i in range(n)]},
            {'tag': 'lands', 'cardviews': [{'name': 'Land 1', 'num_decks': 9, 'potential_decks': 80}]}]}

    def average_deck(self, slug, bracket, theme=None):
        self.calls.append(('avg', bracket))
        return {'typeWeights': {'Creature': 1.0}, 'cards': self.spells[:59] + ['Forest'] * 40}


def test_build_theme_pool_uses_the_archetype_page_and_average_deck():
    commander = {'name': 'Test Commander', 'colorIdentity': ['G']}
    src = ThemeSource()
    theme = build_theme_pool(src, 'test-commander', {'slug': 'tokens', 'name': 'Tokens', 'count': 99}, commander,
                             normalize_settings({}), {'commanderCmc': 4})
    assert len(theme['spells']) == 150 and all(c['type'] != 'Land' for c in theme['spells'])
    assert all(c['archetype'] == 'Tokens' for c in theme['spells'])
    assert theme['targets']['archetype'] == 'Tokens' and theme['targets']['commanderCmc'] == 4
    assert ('page', 'any') not in src.calls


def test_build_theme_pool_falls_back_to_all_brackets_when_thin():
    src = ThemeSource(thin_bracket=True)
    theme = build_theme_pool(src, 'x', {'slug': 'tokens', 'name': 'Tokens'}, {'name': 'C', 'colorIdentity': ['G']},
                             normalize_settings({'bracket': 2}))
    assert ('page', 'any') in src.calls and len(theme['spells']) == 150


# ---------- offer weighting: fit (inclusion x synergy) x price ----------

from api.draft_engine import base_weight, inclusion_factor, price_factor, synergy_factor  # noqa: E402


def test_price_is_flat_to_6_dollars_then_falls_off_gradually():
    assert price_factor(None) == price_factor(0.25) == price_factor(6.0) == 1.0
    assert price_factor(10) == pytest.approx(0.6) and price_factor(30) == pytest.approx(0.2)
    assert 1 > price_factor(8) > price_factor(15) > price_factor(60) > 0


def test_inclusion_is_flat_across_the_normal_range_with_obscure_and_staples_damped():
    assert inclusion_factor(0) == pytest.approx(0.2)
    assert inclusion_factor(0.15) == inclusion_factor(0.35) == inclusion_factor(0.6) == 1.0
    assert inclusion_factor(1.0) == pytest.approx(0.75)


def test_synergy_is_a_capped_bonus_and_negative_synergy_fades():
    assert synergy_factor(0) == 1.0 and synergy_factor(0.5) == synergy_factor(0.9) == pytest.approx(1.75)
    assert synergy_factor(-0.1) == pytest.approx(0.8) and synergy_factor(-1) == 0.5


def test_an_average_card_beats_a_pricey_staple():
    average = {'inclusionRate': 0.3, 'synergy': 0.1, 'price': '1.50'}
    pricey_staple = {'inclusionRate': 0.8, 'synergy': 0.0, 'price': '40.00'}
    assert base_weight(average) > 4 * base_weight(pricey_staple)


# ---------- multiplayer: the selected card is the pick when time runs out ----------

def test_timeout_picks_the_selected_card_instead_of_the_most_played(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=2)
    offers = engine.get_state(d, 'p0')['offers']
    best = max(range(len(offers)), key=lambda i: offers[i]['inclusionRate'])
    other = (best + 1) % len(offers)
    engine.select_offer(d, 'p0', 0, best)
    engine.select_offer(d, 'p0', 0, other)                 # changed their mind
    assert engine.get_state(d, 'p0')['selected'] == other
    clock.advance(SMALL['pickSeconds'] + PICK_GRACE_SECONDS + 0.1)
    s = engine.get_state(d, 'p0')
    assert s['picks']['0'] == {'index': other, 'index2': None, 'indexes': [other], 'auto': False}
    assert s['round'] == 1 and engine.get_state(d, 'p1')['picks']['0']['auto']     # p1 never selected: auto-pick


def test_locking_in_beats_the_selection_and_selecting_after_a_pick_is_ignored(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=2)
    engine.select_offer(d, 'p0', 0, 1)
    engine.submit_pick(d, 'p0', 0, 2)
    assert engine.select_offer(d, 'p0', 0, 0)['picked']
    clock.advance(SMALL['pickSeconds'] + PICK_GRACE_SECONDS + 0.1)
    assert engine.get_state(d, 'p0')['picks']['0']['index'] == 2
    with pytest.raises(DraftError):
        engine.select_offer(d, 'p0', 0, 0)                 # that round is over


def test_selection_rejects_bad_cards_and_mulligan_clears_it(perk_setup):
    engine, clock, _ = perk_setup
    d = engine.create_draft(perk_players([MULLIGAN], []), SMALL)['id']
    clock.advance(SMALL['startDelaySeconds'])
    with pytest.raises(DraftError):
        engine.select_offer(d, 'p0', 0, 9)
    engine.select_offer(d, 'p0', 0, 1)
    s = engine.reroll(d, 'p0', 0, seen=0)
    assert s['selected'] is None
    clock.advance(SMALL['pickSeconds'] + PICK_GRACE_SECONDS + 0.1)
    assert engine.get_state(d, 'p0')['picks']['0']['auto']   # nothing selected after the mulligan


# ---------- deck rules: off-color fetches, +1 card advantage, conspiracies ----------

def test_off_color_fetches_are_not_in_the_land_pool():
    from api.draft_engine import off_color_fetch
    heath = {'oracleText': 'Search your library for a Forest or Plains card, put it onto the battlefield, then shuffle.'}
    passage = {'oracleText': 'Search your library for a basic land card, put it onto the battlefield tapped, then shuffle.'}
    assert off_color_fetch(heath, ['U', 'R']) and off_color_fetch(heath, ['G']) and off_color_fetch(heath, ['R', 'G'])
    assert not off_color_fetch(heath, ['G', 'W']) and not off_color_fetch(heath, ['W', 'U', 'G'])
    assert not off_color_fetch(passage, ['U']) and off_color_fetch(heath, [])


def test_card_advantage_target_gets_one_extra():
    t = compute_targets(60, None)
    assert t['essentials']['advantage']['target'] == round(10 * 59 / 99) + 1
    assert t['essentials']['ramp']['target'] == round(8 * 59 / 99)


def test_conspiracies_do_not_count_toward_the_deck_and_ride_along_to_tts(setup):
    engine, clock, store = setup
    d = start(engine, clock, n=1)
    s = draft_to_building(engine, clock, d)
    # Turn one drafted card into a Conspiracy.
    offers_key = engine._k_offers(d, 'p0')
    row = __import__('json').loads(store.hget(offers_key, '0'))
    pick = s['picks']['0']['index']
    row[pick] = dict(row[pick], name='Secret Summoning', type='Other', typeLine='Conspiracy')
    store.hset_many(offers_key, {'0': __import__('json').dumps(row)})
    pool = engine.get_state(d, 'p0', include_pool=True)['pool']
    keep = [c['round'] for c in pool]
    deck = engine.finalize(d, 'p0', keep, {'G': 40 - 1 - 6})          # 6 real cards + basics = 40; conspiracy extra
    assert [c['name'] for c in deck['commandZone']] == ['Secret Summoning']
    assert all(c['name'] != 'Secret Summoning' for c in deck['cards'])
    tts = engine.tts_deck(deck['code'])
    assert tts['total'] == 40 and tts['commandZone'][0]['name'] == 'Secret Summoning'



def test_cost_reducers_are_flagged_off_the_curve():
    sf = {'name': "Chandra's Incinerator", 'cmc': 6, 'type_line': 'Creature', 'mana_cost': '{5}{R}', 'legalities': {'commander': 'legal'},
          'oracle_text': 'This spell costs {X} less to cast, where X is the total amount of noncombat damage dealt to your opponents this turn.'}
    assert scryfall_to_card(sf).get('offCurve') is True
    assert not scryfall_to_card(dict(sf, oracle_text='Trample')).get('offCurve')
    assert scryfall_to_card(dict(sf, name='Treasure Cruise', oracle_text='Delve. Draw three cards.')).get('offCurve') is True


class BracketSource(FakeSource):
    """Commander pages per bracket with the given deck counts; each lists a card only it has."""

    def __init__(self, decks):
        super().__init__()
        self.decks = decks
        self.calls = []

    def edhrec_page(self, slug, bracket, budget):
        self.calls.append(bracket)
        if not self.decks.get(bracket):
            return None
        page = super().edhrec_page(slug, bracket, budget)
        page['card']['num_decks'] = self.decks[bracket]
        for cv in page['cardlists'][0]['cardviews']:
            cv.update(num_decks=self.decks[bracket] // 2, potential_decks=self.decks[bracket])
        page['cardlists'][0]['cardviews'][0] = {'name': f'Only at {bracket}', 'num_decks': self.decks[bracket],
                                                'potential_decks': self.decks[bracket], 'synergy': 0.5}
        return page


def test_thin_brackets_pool_the_nearest_brackets_until_there_are_enough_decks():
    settings = normalize_settings({'bracket': 2})
    # Mr. Spock: 4 decks at Core, then Exhibition 1, Upgraded 20, Optimized 15 reaches 40; cEDH is never needed.
    src = BracketSource({1: 1, 2: 4, 3: 20, 4: 15, 5: 10, 'any': 252})
    pool = build_player_pool(src, 'mr-spock', 'Test Commander', settings, random.Random(1))
    by_name = {c['name']: c for c in pool['spells']}
    assert {'Only at 1', 'Only at 2', 'Only at 3', 'Only at 4'} <= set(by_name) and 'Only at 5' not in by_name
    assert by_name['Only at 3']['inclusionRate'] == 0.5            # 20 of the 40 pooled decks
    assert pool['targets']['bracket'] == 2 and pool['targets']['pooledBrackets']
    assert pool['targets']['bracketLabel'] is None

    src = BracketSource({2: 400, 3: 9000})          # enough decks at the bracket: stay there
    pool = build_player_pool(src, 'finneas', 'Test Commander', settings, random.Random(1))
    names = {c['name'] for c in pool['spells']}
    assert 'Only at 2' in names and 'Only at 3' not in names and set(src.calls) == {2}
    assert not pool['targets']['pooledBrackets'] and pool['targets']['bracketLabel'] == 'Bracket 2 · Core'


def test_nearest_brackets_prefer_the_weaker_side_on_a_tie():
    from api.draft_engine import nearest_brackets
    assert nearest_brackets(2) == [1, 3, 4, 5]
    assert nearest_brackets(3) == [2, 4, 1, 5]
    assert nearest_brackets(5) == [4, 3, 2, 1]


def test_mdfc_lands_count_toward_the_land_slots():
    from api.draft_engine import is_mdfc_land
    assert is_mdfc_land({'type': 'Sorcery', 'typeLine': 'Sorcery // Land'})
    assert not is_mdfc_land({'type': 'Land', 'typeLine': 'Land'})
    assert not is_mdfc_land({'type': 'Creature', 'typeLine': 'Creature — Human // Creature — Werewolf'})


def test_auto_pick_fills_the_type_mix_then_the_curve_then_synergy_and_price():
    targets = {'typeWeights': {'Creature': 0.5, 'Instant': 0.5}, 'curve': [0, 2, 2, 2, 2, 0, 0, 0]}
    picked = [dict(fake_card(f'c{i}', cmc=2), type='Creature') for i in range(4)]
    creature = dict(fake_card('creature', inc=0.9, syn=0.5, cmc=3), type='Creature')
    instant = dict(fake_card('instant', inc=0.1, cmc=3), type='Instant')
    assert best_offer_index([creature, instant], picked, targets) == 1          # four creatures, no instants
    two = dict(fake_card('two', inc=0.9, syn=0.5), type='Instant', cmc=2)
    four = dict(fake_card('four', inc=0.1), type='Instant', cmc=4)
    assert best_offer_index([two, four], picked, targets) == 1                  # the 2-drops are full
    cheap = dict(fake_card('cheap', syn=0.0), type='Instant', cmc=4, price='0.25')
    pricey = dict(fake_card('pricey', syn=0.0), type='Instant', cmc=4, price='40')
    assert best_offer_index([cheap, pricey], picked, targets) == 1
    low = dict(fake_card('low', syn=0.0), type='Instant', cmc=4)
    high = dict(fake_card('high', syn=0.4), type='Instant', cmc=4)
    assert best_offer_index([low, high], picked, targets) == 1


def test_offer_odds_for_the_pace_tips():
    from api.draft_engine import offer_odds
    spells = [fake_card(f'c{i}') for i in range(34)] + [fake_card(f's{i}', type_='Sorcery') for i in range(57)] \
        + [fake_card(f'a{i}', type_='Sorcery', roles=['advantage']) for i in range(9)]
    odds = offer_odds(spells, {'Creature': 0.5, 'Sorcery': 0.5})
    assert abs(odds['creature'] - 0.81) < 0.02 and abs(odds['advantage'] - 0.25) < 0.02   # Krenko-like
    assert offer_odds([], None) == {'creature': 0.0, 'advantage': 0.0}
