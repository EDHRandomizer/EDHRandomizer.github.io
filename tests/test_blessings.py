"""Blessings: a commander whose EDHREC page lists an any-number card (Relentless Rats) may be blessed with it."""

import random

import pytest

from api import draft_engine
from api.draft_engine import (DraftEngine, any_number_limit, best_offer_index, blessing_title, card_page_slug,
                              deck_list_text, roll_blessing)
from api.kvstore import MemoryStore
from tests.test_draft_engine import SMALL, Clock, FakeRecs, fake_card, fake_pool_builder, players

RATS = 'Relentless Rats'


def rats_pool_builder(source, slug, name, settings, rng):
    pool = fake_pool_builder(source, slug, name, settings, rng)
    pool['spells'][5].update(name=RATS, anyNumber=0, inclusionRate=0.4)
    return pool


def dwarves_pool_builder(source, slug, name, settings, rng):
    pool = fake_pool_builder(source, slug, name, settings, rng)
    pool['spells'][5].update(name='Seven Dwarves', anyNumber=2, inclusionRate=0.4)     # (2 to keep the test short)
    return pool


def fake_blessing_builder(source, card_name, commander, settings):
    return [dict(fake_card(f'arch-{i}', 'Creature', cmc=2, inc=0.5), tiers=['blessing']) for i in range(80)]


def test_any_number_limit_reads_the_rules_text():
    assert any_number_limit('A deck can have any number of cards named Relentless Rats.') == 0
    assert any_number_limit('A deck can have up to seven cards named Seven Dwarves.') == 7
    assert any_number_limit('A deck can have up to nine cards named Nazgûl.') == 9
    assert any_number_limit('When this enters, search your library for any number of cards named X') is None
    assert any_number_limit('Flying') is None


def test_titles_and_card_page_slugs():
    assert blessing_title('Hare Apparent') == 'Blessing of the Hare'
    assert blessing_title('Rat Colony') == 'Blessing of the Rat'
    assert blessing_title("Sphinx's Approach") == 'Blessing of the Sphinx'
    assert card_page_slug("Dragon's Approach") == 'dragons-approach'
    assert card_page_slug('Nazgûl') == 'nazgul'
    assert card_page_slug('Cid, Timeless Artificer') == 'cid-timeless-artificer'


def test_roll_takes_the_most_played_card_with_odds_from_its_inclusion():
    spells = [{'name': 'Rat Colony', 'anyNumber': 0, 'inclusionRate': 0.79},
              {'name': RATS, 'anyNumber': 0, 'inclusionRate': 0.27}, {'name': 'Bolt', 'inclusionRate': 0.9}]
    rolls = [roll_blessing(spells, random.Random(i)) for i in range(4000)]
    hits = [b for b in rolls if b]
    assert {b['name'] for b in hits} == {'Rat Colony'} and hits[0]['title'] == 'Blessing of the Rat'
    assert abs(len(hits) / len(rolls) - (0.25 + 0.7 * 0.79)) < 0.03
    assert roll_blessing([{'name': 'Bolt', 'inclusionRate': 0.9}], random.Random(1)) is None


def _engine(pool_builder=rats_pool_builder):
    clock = Clock()
    return DraftEngine(MemoryStore(clock=clock), source=FakeRecs(), clock=clock, pool_builder=pool_builder,
                       blessing_builder=fake_blessing_builder)


def _draft(monkeypatch, settings=None, rounds=30, pool_builder=rats_pool_builder):
    monkeypatch.setattr(draft_engine, 'BLESSING_BASE', 1.0)
    monkeypatch.setattr(draft_engine, 'BLESSING_MAX', 1.0)       # always blessed
    engine = _engine(pool_builder)
    d = engine.create_draft(players(1), dict(SMALL, spellRounds=rounds, **(settings or {})))['id']
    meta = engine._load_meta(d)
    meta['schedule'] = [{'kind': 'spell'}] * (rounds - 2) + [{'kind': 'land'}] * 2
    meta['totalRounds'] = rounds
    engine._save_meta(meta)
    return engine, meta


def _play(engine, meta, take):
    """Draft every round; `take(r, offer)` -> index picked."""
    offers = []
    for r in range(meta['totalRounds']):
        offer = engine.ensure_offers(meta, 'p0', r)
        offers.append(offer)
        engine.store.hsetnx(engine._k_picks(meta['id'], 'p0'), str(r), str(take(r, offer)))
    return offers


def test_blessed_card_is_the_bonus_option_on_every_card_pick(monkeypatch):
    engine, meta = _draft(monkeypatch)
    assert meta['players'][0]['blessing']['title'] == 'Blessing of the Rat'
    offers = _play(engine, meta, lambda r, o: 0)
    k = SMALL.get('optionsPerRound', 3)
    for o in offers[:-2]:
        assert len(o) == k + 1 and o[-1]['name'] == RATS and o[-1]['blessed']
        assert not any(c['name'] == RATS for c in o[:-1])
    assert not any(c.get('blessed') for o in offers[-2:] for c in o)       # land picks stay lands
    state = engine.get_state(meta['id'], 'p0')
    assert state['players'][0]['blessing']['name'] == RATS and state['you']['blessing']['title']


def test_blessing_stops_at_the_cards_limit(monkeypatch):
    engine, meta = _draft(monkeypatch, pool_builder=dwarves_pool_builder)
    offers = _play(engine, meta, lambda r, o: len(o) - 1 if o[-1].get('blessed') else 0)
    picked = engine._picked_cards(meta['id'], 'p0').values()
    assert sum(c['name'] == 'Seven Dwarves' for c in picked) == 2
    assert all(o[-1].get('blessed') for o in offers[:2]) and not any(c.get('blessed') for o in offers[2:] for c in o)


def test_offers_lean_into_the_archetype_as_copies_pile_up(monkeypatch):
    def arch(o):
        return sum('blessing' in (c.get('tiers') or []) for c in o if not c.get('blessed'))
    engine, meta = _draft(monkeypatch, rounds=40)
    skip = _play(engine, meta, lambda r, o: 0 if not o[0].get('blessed') else 1)    # never takes the Rats
    k = SMALL.get('optionsPerRound', 3)
    assert all(1 <= arch(o) <= k - 1 for o in skip[:3])          # a taste of the archetype up front
    assert sum(arch(o) for o in skip[3:-2]) == 0                   # ...then nothing unless you commit

    engine, meta = _draft(monkeypatch, rounds=40)
    hoard = _play(engine, meta, lambda r, o: len(o) - 1 if o[-1].get('blessed') else 0)   # takes every copy
    late = [arch(o) for o in hoard[20:-2]]
    assert max(late) <= k - 1 and sum(late) / len(late) > 1.5     # ~5/6 of 3 slots, capped at 2


def test_blessings_can_be_switched_off(monkeypatch):
    engine, meta = _draft(monkeypatch, {'blessings': False})
    assert meta['players'][0]['blessing'] is None
    assert not any(c.get('blessed') for o in _play(engine, meta, lambda r, o: 0) for c in o)


def test_auto_pick_never_takes_the_blessed_card():
    offers = [{'name': 'A', 'inclusionRate': 0.2}, {'name': RATS, 'inclusionRate': 0.9, 'blessed': True}]
    assert best_offer_index(offers) == 0


def test_deck_list_groups_copies():
    cmd = {'name': 'Marrow-Gnawer'}
    cards = [{'name': RATS, 'type': 'Creature', 'cmc': 3}] * 12 + [{'name': 'Bolt', 'type': 'Instant', 'cmc': 1}]
    text = deck_list_text(cmd, cards, {'B': 20})
    assert '12 Relentless Rats' in text and text.count('Relentless Rats') == 1


@pytest.mark.parametrize('copies', [1, 6])
def test_auto_build_cuts_other_spells_before_blessed_copies(copies):
    picked = {r: {'name': f'Card {r}', 'type': 'Creature', 'cmc': 2, 'inclusionRate': 0.9} for r in range(50)}
    for r in range(copies):
        picked[r] = {'name': RATS, 'type': 'Creature', 'cmc': 3, 'anyNumber': 0, 'inclusionRate': 0.0}
    keep, _, _ = draft_engine.auto_build({'deckSize': 40}, {'colorIdentity': ['B']}, picked)
    assert sum(picked[r]['name'] == RATS for r in keep) == copies


def _real_draft(monkeypatch, pool_builder=rats_pool_builder, perks=(), blessing_builder=fake_blessing_builder):
    """A draft played through the public API (submit_pick, finalize), always blessed."""
    monkeypatch.setattr(draft_engine, 'BLESSING_BASE', 1.0)
    monkeypatch.setattr(draft_engine, 'BLESSING_MAX', 1.0)
    clock = Clock()
    engine = DraftEngine(MemoryStore(clock=clock), source=FakeRecs(), clock=clock, pool_builder=pool_builder,
                         blessing_builder=blessing_builder)
    ps = players(1)
    ps[0]['perks'] = list(perks)
    d = engine.create_draft(ps, SMALL)['id']
    clock.advance(SMALL['startDelaySeconds'])
    return engine, clock, d


def test_blessed_copies_finalize_and_export_to_tts_as_one_entry(monkeypatch):
    engine, clock, d = _real_draft(monkeypatch)
    for r in range(SMALL['spellRounds'] + SMALL['landRounds']):
        offers = engine.get_state(d, 'p0')['offers']
        engine.submit_pick(d, 'p0', r, len(offers) - 1 if offers[-1].get('blessed') else 0)
        clock.advance(1.5)
    pool = engine.get_state(d, 'p0', include_pool=True)['pool']
    assert sum(c['name'] == RATS for c in pool) == SMALL['spellRounds']
    deck = engine.finalize(d, 'p0', [c['round'] for c in pool], {'G': 40 - 1 - len(pool)})
    assert f"{SMALL['spellRounds']} {RATS}" in deck['deckList']
    tts = engine.tts_deck(deck['code'])
    rats = [c for c in tts['cards'] if c['name'] == RATS]
    assert len(rats) == 1 and rats[0]['count'] == SMALL['spellRounds'] and tts['total'] == 40


def test_mulligan_with_only_the_blessed_card_left_is_refused(monkeypatch):
    from tests.test_draft_engine import MULLIGAN

    def tiny_pool(source, slug, name, settings, rng):
        pool = rats_pool_builder(source, slug, name, settings, rng)
        pool['spells'] = pool['spells'][3:6]           # Rats + the two cards offered now
        return pool
    engine, _, d = _real_draft(monkeypatch, tiny_pool, perks=[MULLIGAN], blessing_builder=lambda *a: [])
    offers = engine.get_state(d, 'p0')['offers']
    assert offers[-1].get('blessed')
    with pytest.raises(draft_engine.DraftError):
        engine.reroll(d, 'p0', 0, seen=0)
    assert engine.get_state(d, 'p0')['you']['rerollsLeft'] == 2      # the mulligan wasn't spent
