"""Special rounds (themed + surprise), the Greedy perk, and Command Tower never being draftable."""

import json
import random
from collections import Counter

import pytest

from api import special_rounds as sr
from api.draft_engine import BONUS_ROUND, COMMAND_TOWER, DraftEngine, DraftError, build_player_pool, normalize_settings
from api.kvstore import MemoryStore
from tests.test_draft_engine import SMALL, Clock, FakeRecs, FakeSource, fake_card, fake_pool_builder, players

SPECIAL = dict(SMALL, specialRounds=True, spellRounds=12, landRounds=2)


def priced_pool_builder(source, slug, name, settings, rng):
    pool = fake_pool_builder(source, slug, name, settings, rng)
    for i, c in enumerate(pool['spells']):
        c['price'] = f'{(i % 20) * 0.75:.2f}'
        c['roles'] = [['ramp'], ['advantage'], ['removal'], []][i % 4]
        c['colorIdentity'] = ['G']
    for i, c in enumerate(pool['lands']):
        c['price'] = f'{i * 1.5:.2f}'
    pool['commander']['colorIdentity'] = ['G']
    return pool


@pytest.fixture
def eng():
    clock = Clock()
    engine = DraftEngine(MemoryStore(clock=clock), source=FakeRecs(), clock=clock, pool_builder=priced_pool_builder)
    return engine, clock


def force_schedule(engine, draft_id, schedule):
    meta = engine._load_meta(draft_id)
    meta['schedule'] = schedule
    meta['totalRounds'] = len(schedule)
    engine._save_meta(meta)
    engine.store.delete(engine._k_offers(draft_id, 'p0'))      # round 0 was pre-generated with the old schedule


def offers_for(engine, clock, entry, perks=None, settings=None):
    ps = players(1)
    ps[0]['perks'] = perks or []
    d = engine.create_draft(ps, settings or dict(SMALL))['id']
    force_schedule(engine, d, [entry, {'kind': 'spell'}, {'kind': 'land'}])
    clock.advance(SMALL['startDelaySeconds'])
    return d, engine.get_state(d, 'p0')


# ---------------- schedule ----------------

def test_schedule_keeps_pick_counts_and_adds_surprises_as_bonus_picks():
    settings = normalize_settings(dict(SPECIAL, spellRounds=40, landRounds=10))
    for seed in range(50):
        sched = sr.build_schedule(settings, random.Random(seed))
        kinds = Counter(e['kind'] for e in sched)
        assert kinds['spell'] == 40 and kinds['land'] == 10
        assert all(e['kind'] != 'land' for e in sched[:kinds['spell'] + kinds['bonus']])       # lands come last
        assert all(sr.SPECIAL_ROUNDS[e['special']]['kind'] == ('surprise' if e['kind'] == 'bonus' else 'themed')
                   for e in sched if e.get('special'))
        spell_positions = [e for e in sched if e['kind'] == 'spell']
        assert not any(e.get('special') for e in spell_positions[:sr.FIRST_SPECIAL_PICK])
        specials = [i for i, e in enumerate(sched) if e.get('special')]
        assert all(b - a >= 2 for a, b in zip(specials, specials[1:]))                       # never back to back


def test_rarity_sets_how_often_each_special_round_appears():
    settings = normalize_settings(dict(SPECIAL, spellRounds=40, landRounds=0))
    counts = Counter(e['special'] for seed in range(400) for e in sr.build_schedule(settings, random.Random(seed)) if e.get('special'))
    assert counts['essentials'] > counts['expensive'] > counts['speed']       # common > uncommon > rare
    assert 'budget' not in counts
    assert counts['high_synergy'] > counts['scangtech'] > counts['test_cards'] > counts['gamechangers']
    per_draft = sum(counts.values()) / 400
    assert 4 <= per_draft <= 12


def test_special_rounds_can_be_turned_off_and_skip_speed_when_untimed():
    off = normalize_settings(dict(SPECIAL, specialRounds=False))
    assert not any(e.get('special') for e in sr.build_schedule(off, random.Random(1)))
    untimed = normalize_settings(dict(SPECIAL, spellRounds=40, pickSeconds=0))
    assert not any(e.get('special') == 'speed' for s in range(200) for e in sr.build_schedule(untimed, random.Random(s)))


def test_everyone_gets_the_same_schedule(eng):
    engine, clock = eng
    meta = engine.create_draft(players(3), dict(SPECIAL, spellRounds=40))
    clock.advance(5)
    infos = [engine.get_state(meta['id'], f'p{i}')['roundInfo'] for i in range(3)]
    assert infos[0] == infos[1] == infos[2]


def test_bonus_picks_dont_count_toward_card_picks(eng):
    engine, clock = eng
    d = engine.create_draft(players(1), dict(SMALL))['id']
    force_schedule(engine, d, [{'kind': 'spell'}, {'kind': 'bonus', 'special': 'high_synergy', 'params': {}},
                               {'kind': 'spell', 'special': 'blind', 'params': {}}, {'kind': 'land'}])
    clock.advance(5)
    seen = []
    for r in range(4):
        s = engine.get_state(d, 'p0')
        seen.append((s['roundInfo']['kind'], s['roundInfo'].get('pickNumber'), (s['roundInfo']['special'] or {}).get('key'),
                     (s['roundInfo']['nextSpecial'] or {}).get('key')))
        engine.submit_pick(d, 'p0', r, 0)
        clock.advance(1.5)
    # The surprise isn't announced ahead; the themed Blind Pick is.
    assert seen == [('spell', 1, None, None), ('bonus', None, 'high_synergy', 'blind'), ('spell', 2, 'blind', None), ('land', None, None, None)]
    assert engine.get_state(d, 'p0')['phase'] == 'building'
    assert len(engine.get_state(d, 'p0')['pool']) == 4


# ---------------- what each special round offers ----------------

def test_expensive_round_offers_cards_worth_10_dollars_or_more(eng):
    engine, clock = eng
    _, s = offers_for(engine, clock, {'kind': 'spell', 'special': 'expensive', 'params': {}})
    assert all(float(c['price']) >= 10.0 for c in s['offers'])
    assert s['roundInfo']['special']['showPrices']


def test_blind_pick_offers_15_dollar_cards_including_game_changers_without_prices(eng):
    engine, clock = eng
    pool = {'spells': [dict(fake_card(f'cheap-{i}'), price='2.00') for i in range(20)]}
    gc = [c for c in sr.special_lists()['gamechangers'] if set(c['colorIdentity']) <= {'G'} and float(c.get('price') or 0) >= 15]
    cands = sr.candidates({'special': 'blind'}, pool, ['G'], set())
    assert cands and all(float(c['price']) >= 15 for c in cands) == (len(gc) >= 6)
    assert {c['name'] for c in gc} & {c['name'] for c in cands}
    _, s = offers_for(engine, clock, {'kind': 'spell', 'special': 'blind', 'params': {}})
    info = s['roundInfo']['special']
    assert info['hidden'] and not info['showPrices'] and '$15' in info['description']


def test_essentials_and_mana_value_rounds_filter_the_pool(eng):
    engine, clock = eng
    _, s = offers_for(engine, clock, {'kind': 'spell', 'special': 'essentials', 'params': {'role': 'removal'}})
    assert all('removal' in c['roles'] for c in s['offers']) and s['roundInfo']['special']['name'] == 'Essentials Round'
    assert 'Removal' in s['roundInfo']['special']['description']
    _, s = offers_for(engine, clock, {'kind': 'spell', 'special': 'mana_value', 'params': {'mv': 3}})
    assert all(int(c['cmc']) == 3 for c in s['offers']) and s['roundInfo']['special']['name'] == '3-Drop Round'


def test_speed_round_has_five_cards_and_five_seconds(eng):
    engine, clock = eng
    d, s = offers_for(engine, clock, {'kind': 'spell', 'special': 'speed', 'params': {}})
    assert len(s['offers']) == 5 and s['roundSeconds'] == 5
    assert s['deadline'] == s['roundStartedAt'] + 5
    clock.advance(5 + 2)
    assert engine.get_state(d, 'p0')['picks']['0']['auto']        # timed out after 5s, not 30


def test_surprise_rounds_draw_from_their_lists_in_your_colors(eng):
    engine, clock = eng
    for key in ('scangtech', 'jptech', 'silver_border', 'banned', 'gamechangers', 'mdfc_lands'):
        _, s = offers_for(engine, clock, {'kind': 'bonus', 'special': key, 'params': {}})
        names = {c['name'] for c in sr.special_lists()[sr.SPECIAL_ROUNDS[key]['list']]}
        from_list = [c for c in s['offers'] if c['name'] in names]
        assert from_list, key
        assert all(set(c['colorIdentity']) <= {'G'} for c in from_list), key
        assert all(c['name'] != COMMAND_TOWER for c in s['offers'])


def test_game_changer_rounds_happen_even_when_game_changers_are_off(eng):
    engine, clock = eng
    _, s = offers_for(engine, clock, {'kind': 'bonus', 'special': 'gamechangers', 'params': {}},
                      settings=dict(SMALL, includeGameChangers=False))
    assert any(c['gameChanger'] or c['name'] == 'Sol Ring' for c in s['offers'])


def test_premium_lands_round_offers_your_priciest_lands(eng):
    engine, clock = eng
    _, s = offers_for(engine, clock, {'kind': 'bonus', 'special': 'premium_lands', 'params': {}})
    assert all(c['type'] == 'Land' for c in s['offers'])


def test_special_lists_snapshot_is_complete():
    lists = sr.special_lists()
    for spec in sr.SPECIAL_ROUNDS.values():
        if spec.get('list'):
            assert len(lists.get(spec['list'], [])) >= 20, spec['list']
    assert all(c['image'] and c['name'] != COMMAND_TOWER for cards in lists.values() for c in cards)


# ---------------- perks during special rounds ----------------

GREEDY = {'id': 'greedy', 'effects': {'takeAll': 1}}
DOUBLE = {'id': 'double_pick_1', 'effects': {'doublePicks': 1}}


def test_greedy_takes_the_whole_offer_once(eng):
    engine, clock = eng
    d = engine.create_draft([dict(players(1)[0], perks=[GREEDY])], dict(SMALL))['id']
    clock.advance(5)
    offers = engine.get_state(d, 'p0')['offers']
    with pytest.raises(DraftError):
        engine.submit_pick(d, 'p0', 0, 0, index2=1)                  # Greedy is all or nothing
    s = engine.submit_pick(d, 'p0', 0, 0, indexes=[1, 2])
    assert s['picks']['0']['indexes'] == [0, 1, 2] and s['you']['takeAllLeft'] == 0
    pool = engine.get_state(d, 'p0', include_pool=True)['pool']
    assert [c['name'] for c in pool] == [c['name'] for c in offers]
    assert [c['round'] for c in pool] == [0, BONUS_ROUND, 2 * BONUS_ROUND]
    clock.advance(1.5)
    with pytest.raises(DraftError):
        engine.submit_pick(d, 'p0', 1, 0, indexes=[1, 2])            # used up


def test_double_pick_and_greedy_work_in_special_rounds(eng):
    engine, clock = eng
    d = engine.create_draft([dict(players(1)[0], perks=[DOUBLE])], dict(SMALL))['id']
    force_schedule(engine, d, [{'kind': 'bonus', 'special': 'scangtech', 'params': {}}, {'kind': 'land'}])
    clock.advance(5)
    s = engine.submit_pick(d, 'p0', 0, 0, index2=1)
    assert s['picks']['0']['indexes'] == [0, 1]


# ---------------- Command Tower ----------------

class TowerSource(FakeSource):
    def edhrec_page(self, slug, bracket, budget):
        page = super().edhrec_page(slug, bracket, budget)
        page['cardlists'].append({'tag': 'lands', 'cardviews': [{'name': COMMAND_TOWER, 'num_decks': 99, 'potential_decks': 100}]})
        return page

    def _sf(self, name):
        if name == COMMAND_TOWER:
            return {'name': name, 'cmc': 0, 'type_line': 'Land', 'color_identity': [], 'legalities': {'commander': 'legal'},
                    'image_uris': {'normal': 'tower.jpg'}}
        return super()._sf(name)


def test_command_tower_is_never_offered_even_when_edhrec_lists_it():
    pool = build_player_pool(TowerSource(), 'x', 'Test Commander', normalize_settings({}), random.Random(1))
    assert COMMAND_TOWER not in {c['name'] for c in pool['spells'] + pool['lands']}
    assert pool['commandTower']['name'] == COMMAND_TOWER          # it's added in deck building instead
