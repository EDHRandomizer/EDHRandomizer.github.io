"""Any-number visitors: cards like Relentless Rats that a deck can run any number of."""

import pytest

from api.draft_engine import (VISITOR_CHANCE, VISITOR_FIRST_PICK, DraftEngine, DraftError, any_number_limit,
                              auto_build, best_offer_index, deck_list_text, validate_deck)
from api.kvstore import MemoryStore
from tests.test_draft_engine import SMALL, Clock, FakeRecs, fake_pool_builder, players

RATS = 'Relentless Rats'


def rats_pool_builder(source, slug, name, settings, rng):
    pool = fake_pool_builder(source, slug, name, settings, rng)
    pool['spells'][5].update(name=RATS, anyNumber=0, inclusionRate=0.4)
    return pool


def test_any_number_limit_reads_the_rules_text():
    assert any_number_limit('A deck can have any number of cards named Relentless Rats.') == 0
    assert any_number_limit('A deck can have up to seven cards named Seven Dwarves.') == 7
    assert any_number_limit('A deck can have up to nine cards named Nazgûl.') == 9
    assert any_number_limit('When this enters, search your library for any number of cards named X') is None
    assert any_number_limit('Flying') is None


def _engine():
    clock = Clock()
    return DraftEngine(MemoryStore(clock=clock), source=FakeRecs(), clock=clock, pool_builder=rats_pool_builder), clock


def _offers(settings=None, rounds=60):
    engine, _ = _engine()
    d = engine.create_draft(players(1), dict(SMALL, **(settings or {})))['id']
    meta = engine._load_meta(d)
    meta['schedule'] = [{'kind': 'spell'}] * rounds
    meta['totalRounds'] = rounds
    engine._save_meta(meta)
    return [engine._generate(meta, 'p0', r, {}) for r in range(rounds)]


def test_visitors_join_normal_picks_as_a_fourth_option():
    offers = _offers()
    with_visitor = [o for o in offers if any(c.get('visitor') for c in o)]
    assert 0.04 < len(with_visitor) / len(offers) < 0.25                 # VISITOR_CHANCE = 12%
    for o in with_visitor:
        assert len(o) == SMALL.get('optionsPerRound', 3) + 1 and o[-1]['name'] == RATS and o[-1]['visitor']
    assert not any(c.get('visitor') for o in offers[:VISITOR_FIRST_PICK] for c in o)
    # Rats never come as one of the regular three
    assert not any(c['name'] == RATS and not c.get('visitor') for o in offers for c in o)
    assert VISITOR_CHANCE == 0.12


def test_visitors_can_be_switched_off():
    offers = _offers({'anyNumberVisitors': False})
    assert not any(c.get('visitor') for o in offers for c in o)


def test_auto_pick_never_takes_the_visitor():
    offers = [{'name': 'A', 'inclusionRate': 0.2}, {'name': RATS, 'inclusionRate': 0.9, 'visitor': True}]
    assert best_offer_index(offers) == 0


def _picked():
    picked = {r: {'name': f'Card {r}', 'type': 'Creature', 'cmc': 2, 'round': r} for r in range(30)}
    picked[3] = {'name': RATS, 'type': 'Creature', 'cmc': 3, 'round': 3, 'anyNumber': 0}
    picked[4] = {'name': 'Seven Dwarves', 'type': 'Creature', 'cmc': 2, 'round': 4, 'anyNumber': 7}
    return picked


def test_decks_run_the_copies_the_player_chose():
    picked = _picked()
    cmd = {'name': 'Marrow-Gnawer', 'colorIdentity': ['B']}
    result = validate_deck({'deckSize': 60}, cmd, picked, list(range(30)), {'B': 18}, copies={'3': 12})
    assert result['total'] == 60 and sum(c['name'] == RATS for c in result['cards']) == 12
    text = deck_list_text(cmd, result['cards'], result['basics'])
    assert '12 Relentless Rats' in text and text.count('Relentless Rats') == 1
    with pytest.raises(DraftError):
        validate_deck({'deckSize': 40}, cmd, picked, list(range(30)), {'B': 3}, copies={'4': 8})     # Seven Dwarves: 7 max
    with pytest.raises(DraftError):
        validate_deck({'deckSize': 40}, cmd, picked, list(range(30)), {'B': 9}, copies={'3': 0})
    # Copies of a normal card are ignored: it stays a singleton.
    assert validate_deck({'deckSize': 40}, cmd, picked, list(range(30)), {'B': 9}, copies={'5': 4})['total'] == 40


def test_auto_build_keeps_saved_copies_and_counts_them():
    picked = _picked()
    saved = {'keepRounds': list(range(30)), 'basics': {'B': 18}, 'copies': {'3': 12}}
    keep, basics, _, copies = auto_build({'deckSize': 60}, {'colorIdentity': ['B']}, picked, saved)
    assert copies == {'3': 12} and 1 + len(keep) + 11 + sum(basics.values()) == 60


def test_visitor_stops_once_taken():
    engine, clock = _engine()
    d = engine.create_draft(players(1), dict(SMALL))['id']
    meta = engine._load_meta(d)
    meta['schedule'] = [{'kind': 'spell'}] * 80
    meta['totalRounds'] = 80
    engine._save_meta(meta)
    first = next(r for r in range(80) if any(c.get('visitor') for c in engine._generate(meta, 'p0', r, {})))
    # pretend the player took it in that round
    engine.store.hsetnx(engine._k_offers(d, 'p0'), str(first), __import__('json').dumps(engine._generate(meta, 'p0', first, {})))
    engine.store.hsetnx(engine._k_picks(d, 'p0'), str(first), '3')
    assert not any(c.get('visitor') for r in range(first + 1, 80) for c in engine._generate(meta, 'p0', r, {}))
