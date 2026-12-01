"""Unit tests for the arena draft engine (no network: fake clock + fake card source)."""

import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api.draft_engine import (  # noqa: E402
    PICK_GRACE_SECONDS, DraftEngine, DraftError, arrange_rounds, build_player_offers,
    collect_edhrec_candidates, deck_list_text, normalize_settings, primary_type, recommended_spell_rounds,
    scryfall_to_card, validate_deck,
)
from api.kvstore import MemoryStore  # noqa: E402


class Clock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


def fake_card(name, type_='Creature', cmc=2, ci=('G',)):
    return {'name': name, 'type': type_, 'typeLine': type_, 'cmc': cmc, 'manaCost': '{1}{G}',
            'colorIdentity': list(ci), 'producedMana': [], 'image': f'https://img/{name}.jpg', 'kind': 'spell'}


def fake_offer_builder(source, slug, name, settings, rng):
    k = settings['optionsPerRound']
    offers = []
    n = 0
    for r in range(settings['spellRounds']):
        offers.append([fake_card(f'{slug}-spell-{n + i}') for i in range(k)])
        n += k
    for r in range(settings['landRounds']):
        offers.append([dict(fake_card(f'{slug}-land-{n + i}', 'Land', 0), kind='land') for i in range(k)])
        n += k
    commander = fake_card(name or slug, ci=('G', 'W'))
    return {'commander': commander, 'offers': offers, 'typeWeights': {}}


SMALL = {'spellRounds': 5, 'landRounds': 2, 'pickSeconds': 30, 'startDelaySeconds': 5, 'deckSize': 40}


@pytest.fixture
def setup():
    clock = Clock()
    store = MemoryStore(clock=clock)
    engine = DraftEngine(store, source=object(), clock=clock, offer_builder=fake_offer_builder)
    return engine, clock, store


def players(n):
    return [{'id': f'p{i}', 'name': f'P{i}', 'number': i + 1, 'commanderSlug': f'cmd{i}', 'commanderName': f'Cmd {i}'}
            for i in range(n)]


def start(engine, clock, n=2, settings=SMALL):
    meta = engine.create_draft(players(n), settings)
    clock.advance(settings.get('startDelaySeconds', 5))
    return meta['id']


# ---------- settings ----------

def test_settings_are_clamped_and_defaulted():
    s = normalize_settings({'deckSize': 500, 'pickSeconds': -4, 'bracket': '3', 'landRounds': 'x'})
    assert s['deckSize'] == 100 and s['pickSeconds'] == 0 and s['bracket'] == 3 and s['landRounds'] == 6


def test_recommended_spell_rounds_targets_five_cuts_at_60():
    assert recommended_spell_rounds(60) == 40


# ---------- rounds ----------

def test_countdown_hides_offers_and_rejects_picks(setup):
    engine, clock, _ = setup
    meta = engine.create_draft(players(1), SMALL)
    state = engine.get_state(meta['id'], 'p0')
    assert 'offers' not in state and state['round'] == 0
    with pytest.raises(DraftError):
        engine.submit_pick(meta['id'], 'p0', 0, 0)


def test_round_waits_for_all_players_then_advances(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=2)
    s = engine.submit_pick(d, 'p0', 0, 1)
    assert s['pickAccepted'] and s['round'] == 0
    assert [p['pickedThisRound'] for p in s['players']] == [True, False]
    s = engine.submit_pick(d, 'p1', 0, 2)
    assert s['round'] == 1


def test_cannot_pick_twice_or_out_of_range(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=2)
    assert engine.submit_pick(d, 'p0', 0, 0)['pickAccepted']
    assert not engine.submit_pick(d, 'p0', 0, 2)['pickAccepted']
    assert engine.get_state(d, 'p0')['picks']['0']['index'] == 0
    with pytest.raises(DraftError):
        engine.submit_pick(d, 'p1', 0, 7)
    with pytest.raises(DraftError):
        engine.submit_pick(d, 'p1', 3, 0)
    with pytest.raises(DraftError):
        engine.submit_pick(d, 'stranger', 0, 0)


def test_timeout_autopicks_missing_players(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=2)
    engine.submit_pick(d, 'p0', 0, 0)
    clock.advance(30 + PICK_GRACE_SECONDS + 0.1)
    s = engine.get_state(d, 'p1')
    assert s['round'] == 1
    assert s['picks']['0']['auto'] is True
    assert engine.get_state(d, 'p0')['picks']['0'] == {'index': 0, 'auto': False}


def test_pick_inside_grace_period_is_accepted(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=1)
    clock.advance(30 + PICK_GRACE_SECONDS / 2)
    s = engine.submit_pick(d, 'p0', 0, 2)
    assert s['pickAccepted'] and s['picks']['0'] == {'index': 2, 'auto': False}


def test_long_absence_autopicks_every_round_into_building(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=2)
    clock.advance(10_000)
    s = engine.get_state(d, 'p0')
    assert s['phase'] == 'building'
    assert len(s['picks']) == 7 and all(p['auto'] for p in s['picks'].values())
    assert len(s['pool']) == 7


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
    assert s['round'] == 1 and 'offers' not in s     # inside the reveal gap
    clock.advance(1.5)
    second = engine.get_state(d, 'p0')['offers']
    assert {c['name'] for c in first}.isdisjoint({c['name'] for c in second})
    assert engine.get_state(d, 'p0')['roundKind'] == 'spell'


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
    # A second advancer that loses the lock must not autopick or double-advance.
    store.set_nx(f'draft:{d}:adv:0', '1')
    s = engine.get_state(d, 'p0')
    assert s['round'] == 0 and '0' not in s['picks']


# ---------- building + finalize ----------

def draft_to_building(engine, clock, d, n=1):
    for r in range(7):
        for i in range(n):
            engine.submit_pick(d, f'p{i}', r, r % 3)
        clock.advance(1.5)
    return engine.get_state(d, 'p0')


def test_finalize_validates_size_and_rounds(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=1)
    s = draft_to_building(engine, clock, d)
    assert s['phase'] == 'building' and len(s['pool']) == 7
    keep = [c['round'] for c in s['pool']][:6]          # cut one card
    with pytest.raises(DraftError, match='needs exactly 40'):
        engine.finalize(d, 'p0', keep, {'G': 10})
    with pytest.raises(DraftError, match='outside your color identity'):
        engine.finalize(d, 'p0', keep, {'U': 33})
    with pytest.raises(DraftError, match='No card picked'):
        engine.finalize(d, 'p0', keep + [99], {'G': 32})
    deck = engine.finalize(d, 'p0', keep, {'G': 20, 'W': 13})
    assert deck['code'] and len(deck['cards']) == 6 and len(deck['cut']) == 1
    assert deck['deckList'].splitlines()[0] == '1 Cmd 0'
    assert '20 Forest' in deck['deckList'] and '13 Plains' in deck['deckList']
    assert engine.get_shared_deck(deck['code'])['code'] == deck['code']
    assert engine.get_state(d, 'p0')['phase'] == 'complete'


def test_refinalize_keeps_share_code(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=1)
    s = draft_to_building(engine, clock, d)
    keep = [c['round'] for c in s['pool']]
    a = engine.finalize(d, 'p0', keep, {'G': 32})
    b = engine.finalize(d, 'p0', keep[:-1], {'G': 33})
    assert a['code'] == b['code'] and len(engine.get_shared_deck(a['code'])['cards']) == 6


def test_complete_only_when_everyone_finalized(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=2)
    s = draft_to_building(engine, clock, d, n=2)
    keep = [c['round'] for c in s['pool']]
    engine.finalize(d, 'p0', keep, {'G': 32})
    s0 = engine.get_state(d, 'p0')
    assert s0['phase'] == 'building' and [p['finalized'] for p in s0['players']] == [True, False]


def test_finalize_before_building_is_rejected(setup):
    engine, clock, _ = setup
    d = start(engine, clock, n=1)
    with pytest.raises(DraftError, match='not started'):
        engine.finalize(d, 'p0', [], {'G': 39})


# ---------- pure helpers ----------

def test_primary_type_prefers_land_then_creature():
    assert primary_type('Artifact Creature — Golem') == 'Creature'
    assert primary_type('Land Creature — Forest Dryad') == 'Land'
    assert primary_type('Legendary Enchantment — Saga') == 'Enchantment'
    assert primary_type('Instant // Land') == 'Instant'


def test_scryfall_to_card_handles_double_faced_cards():
    sf = {'name': 'Front // Back', 'cmc': 3, 'type_line': 'Creature // Land', 'color_identity': ['G'],
          'card_faces': [{'mana_cost': '{2}{G}', 'type_line': 'Creature', 'image_uris': {'normal': 'f.jpg'}},
                         {'mana_cost': '', 'type_line': 'Land', 'image_uris': {'normal': 'b.jpg'}}]}
    c = scryfall_to_card(sf)
    assert c['manaCost'] == '{2}{G}' and c['image'] == 'f.jpg' and c['imageBack'] == 'b.jpg' and c['type'] == 'Creature'


def test_collect_candidates_merges_tiers_and_skips_basics_and_gamechangers():
    page = {'cardlists': [
        {'tag': 'creatures', 'cardviews': [{'name': 'Bear', 'synergy': 0.1, 'inclusion': 50, 'potential_decks': 100}]},
        {'tag': 'lands', 'cardviews': [{'name': 'Forest'}, {'name': 'Temple', 'inclusion': 10, 'potential_decks': 100}]},
        {'tag': 'gamechangers', 'cardviews': [{'name': 'Big Spell'}]},
    ]}
    c = collect_edhrec_candidates([('default', page), ('budget', page)], include_gc=False)
    assert set(c) == {'Bear', 'Temple'}
    assert c['Bear']['tiers'] == ['default', 'budget'] and c['Bear']['inclusionRate'] == 0.5
    assert c['Temple']['isLand']


def test_arrange_rounds_prefers_type_variety():
    rng = random.Random(1)
    cards = [fake_card(f'c{i}', 'Creature') for i in range(30)] + [fake_card(f'i{i}', 'Instant') for i in range(30)]
    rounds = arrange_rounds(cards, 20, 3, {'Creature': 0.5, 'Instant': 0.5}, rng)
    assert all(len(r) == 3 for r in rounds)
    assert all({c['type'] for c in r} == {'Creature', 'Instant'} for r in rounds[:15])
    names = [c['name'] for r in rounds for c in r]
    assert len(names) == len(set(names)) == 60


def test_validate_deck_and_list_text():
    picked = {0: fake_card('A'), 1: fake_card('B', 'Instant', 1)}
    res = validate_deck({'deckSize': 5}, {'colorIdentity': ['G']}, picked, [0, 1], {'G': 2})
    assert res['total'] == 5
    text = deck_list_text({'name': 'Cmd'}, res['cards'], res['basics'])
    assert text.splitlines() == ['1 Cmd', '1 A', '1 B', '2 Forest']


class FakeSource:
    """Minimal EDHRec/Scryfall fake for build_player_offers."""

    def __init__(self, n_spells=200, n_lands=30):
        self.spells = [f'Spell {i}' for i in range(n_spells)]
        self.lands = [f'Land {i}' for i in range(n_lands)]

    def edhrec_page(self, slug, bracket, budget):
        return {'card': {'name': 'Test Commander'}, 'cardlists': [
            {'tag': 'creatures', 'cardviews': [{'name': n, 'synergy': 0.1, 'inclusion': 5, 'potential_decks': 10}
                                               for n in self.spells[:120]]},
            {'tag': 'instants', 'cardviews': [{'name': n} for n in self.spells[120:]]},
            {'tag': 'lands', 'cardviews': [{'name': n} for n in self.lands]},
        ]}

    def type_weights(self, slug, bracket):
        return {'Creature': 0.6, 'Instant': 0.4}

    def _sf(self, name):
        land = name.startswith('Land')
        return {'name': name, 'cmc': 0 if land else 2, 'type_line': 'Land' if land else
                ('Creature' if int(name.split()[-1]) < 120 else 'Instant'),
                'color_identity': ['G'], 'legalities': {'commander': 'legal'},
                'image_uris': {'normal': f'{name}.jpg'}}

    def scryfall_collection(self, names):
        return [self._sf(n) if n != 'Test Commander' else {**self._sf('Spell 0'), 'name': 'Test Commander'}
                for n in names], []

    def scryfall_search(self, query, max_cards=350):
        if 't:land' in query and '-t:land' not in query:
            return [self._sf(f'Land {1000 + i}') for i in range(20)]
        return [self._sf(f'Spell {1000 + i}') for i in range(100)]


def test_build_player_offers_has_no_duplicates_and_right_shape():
    settings = normalize_settings({'spellRounds': 40, 'landRounds': 6})
    res = build_player_offers(FakeSource(), 'test-commander', None, settings, random.Random(3))
    offers = res['offers']
    assert len(offers) == 46 and all(len(o) == 3 for o in offers)
    names = [c['name'] for o in offers for c in o]
    assert len(names) == len(set(names))
    assert all(c['type'] == 'Land' for o in offers[40:] for c in o)
    assert all(c['type'] != 'Land' for o in offers[:40] for c in o)
    assert res['commander']['name'] == 'Test Commander'


def test_build_player_offers_tops_up_small_pools_from_scryfall():
    settings = normalize_settings({'spellRounds': 40, 'landRounds': 2})
    res = build_player_offers(FakeSource(n_spells=60, n_lands=6), 'x', 'Test Commander', settings, random.Random(5))
    names = [c['name'] for o in res['offers'] for c in o]
    assert len(names) == len(set(names)) == 126
    assert any(c['source'] == 'scryfall' for o in res['offers'] for c in o)
