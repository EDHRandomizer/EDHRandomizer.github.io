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

def test_special_rounds_count_as_picks_end_with_the_final_round_and_conspiracy_happens_once():
    settings = normalize_settings(dict(SPECIAL, spellRounds=45, landRounds=10))
    conspiracy_drafts = back_to_back = total = 0
    for seed in range(400):
        sched = sr.build_schedule(settings, random.Random(seed))
        assert len(sched) == 55 and all(e['kind'] in ('spell', 'land') for e in sched)   # no extra rounds
        assert [e['kind'] for e in sched[45:]] == ['land'] * 10
        assert sched[44]['special'] == 'final'
        assert not any(e.get('special') for e in sched[:sr.FIRST_SPECIAL_PICK])
        specials = [i for i, e in enumerate(sched) if e.get('special') and e['special'] != 'final']
        back_to_back += sum(1 for a, b in zip(specials, specials[1:]) if b - a == 1)
        total += max(0, len(specials) - 1)
        n = sum(1 for e in sched if e.get('special') == 'conspiracy')
        assert n <= 1
        conspiracy_drafts += n
    assert 0.2 < conspiracy_drafts / 400 < 0.6                        # the cap doesn't make it rarer
    assert 0.1 < back_to_back / total < 0.4                            # back-to-back specials happen, less often


def test_frequency_not_rarity_sets_how_often_each_special_round_appears():
    settings = normalize_settings(dict(SPECIAL, spellRounds=40, landRounds=0, disabledSpecials=[]))
    counts = Counter(e['special'] for seed in range(400) for e in sr.build_schedule(settings, random.Random(seed)) if e.get('special'))
    assert counts['essentials'] > counts['expensive'] > counts['gamechangers'] > counts['banned']   # often > regular > sometimes > rarely
    assert 'budget' not in counts and 'speed' not in counts                   # Speed Round is disabled
    # Rarity is strength; these keep theirs but come up less often.
    assert sr.SPECIAL_ROUNDS['commander_staples']['rarity'] == 'common' and sr.frequency('commander_staples') == 'regular'
    assert sr.SPECIAL_ROUNDS['conspiracy']['rarity'] == 'rare' and sr.frequency('conspiracy') == 'rarely'
    assert counts['high_synergy'] > counts['commander_staples'] and counts['high_synergy'] > counts['mana_value']
    assert counts['expensive'] > counts['silver_border'] and counts['gamechangers'] > counts['conspiracy']
    assert sr.frequency('blind') == 'regular'                                # default: the frequency matching the rarity
    per_draft = sum(counts.values()) / 400 - 1                       # not counting the Final Round
    assert 15 <= per_draft <= 18


def test_n_drop_rounds_favor_cheap_cards_and_avoid_the_tables_commander_costs():
    assert max(sr.MV_WEIGHTS, key=sr.MV_WEIGHTS.get) == 2 and sr.MV_WEIGHTS[4] == min(sr.MV_WEIGHTS.values())
    w = sr.mv_weights([3, 3.0, 7])
    assert w[3] == sr.MV_WEIGHTS[3] * sr.TABLE_COMMANDER_MV_FACTOR and w[5] == sr.MV_WEIGHTS[5] * sr.TABLE_COMMANDER_MV_FACTOR
    assert w[1] == sr.MV_WEIGHTS[1]
    settings = normalize_settings(dict(SPECIAL, spellRounds=40, landRounds=0))
    mvs = Counter(e['params']['mv'] for seed in range(600) for e in sr.build_schedule(settings, random.Random(seed), [2])
                  if e.get('special') == 'mana_value')
    assert mvs[1] > mvs[2] and mvs[2] < mvs[3]                         # a 2-drop commander makes 2-drop rounds rare


def test_commander_staples_are_cheap_and_not_game_changers():
    staples = sr.special_lists()['commander_staples']
    assert len(staples) > 200 and 'Arcane Signet' in {c['name'] for c in staples}
    assert all(float(c['price']) < 10 for c in staples if c.get('price'))
    assert not any(c.get('gameChanger') for c in staples) and not any(c['type'] == 'Land' for c in staples)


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


def test_special_rounds_are_never_announced_and_count_as_picks(eng):
    engine, clock = eng
    d = engine.create_draft(players(1), dict(SMALL))['id']
    force_schedule(engine, d, [{'kind': 'spell'}, {'kind': 'spell', 'special': 'high_synergy', 'params': {}},
                               {'kind': 'spell', 'special': 'blind', 'params': {}}, {'kind': 'land'}])
    clock.advance(5)
    seen = []
    for r in range(4):
        s = engine.get_state(d, 'p0')
        seen.append((s['roundInfo']['kind'], s['roundInfo'].get('pickNumber'), (s['roundInfo']['special'] or {}).get('key'),
                     s['roundInfo']['nextSpecial']))
        engine.submit_pick(d, 'p0', r, 0)
        clock.advance(1.5)
    assert seen == [('spell', 1, None, None), ('spell', 2, 'high_synergy', None), ('spell', 3, 'blind', None), ('land', None, None, None)]
    assert engine.get_state(d, 'p0')['phase'] == 'building'


def test_scout_sees_the_next_special_round_and_how_far_away_it_is(eng):
    engine, clock = eng
    ps = players(2)
    ps[0]['perks'] = [{'id': 'scout', 'effects': {'scout': True}}]
    d = engine.create_draft(ps, dict(SMALL))['id']
    force_schedule(engine, d, [{'kind': 'spell'}, {'kind': 'spell'}, {'kind': 'spell', 'special': 'blind', 'params': {}},
                               {'kind': 'land'}])
    engine.store.delete(engine._k_offers(d, 'p1'))
    clock.advance(5)
    scout = engine.get_state(d, 'p0')['roundInfo']['nextSpecial']
    assert scout['key'] == 'blind' and scout['inRounds'] == 2
    assert engine.get_state(d, 'p1')['roundInfo']['nextSpecial'] is None      # only the Scout sees it


def test_reading_rounds_get_double_time(eng):
    engine, clock = eng
    for key in ('conspiracy', 'silver_border', 'banned', 'gamechangers', 'test_cards'):
        d, s = offers_for(engine, clock, {'kind': 'spell', 'special': key, 'params': {}})
        assert s['roundSeconds'] == 2 * SMALL['pickSeconds'], key
    d, s = offers_for(engine, clock, {'kind': 'spell', 'special': 'high_synergy', 'params': {}})
    assert s['roundSeconds'] == SMALL['pickSeconds']


class NetSource(FakeRecs):
    def recommander_top(self, commander, deck):
        return ['Top One', 'Top Two', 'Top Three'] + [f'Rec {i}' for i in range(10)]

    def new_cards(self, colors):
        return [{'name': f'Fresh {i}', 'legalities': {'commander': 'legal'}, 'cmc': 2, 'type_line': 'Creature',
                 'color_identity': ['G'], 'image_uris': {'normal': f'https://img/fresh{i}.jpg'}} for i in range(20)]

    def scryfall_collection(self, names):
        return [{'name': n, 'legalities': {'commander': 'legal'}, 'cmc': 3, 'type_line': 'Sorcery', 'color_identity': ['G'],
                 'image_uris': {'normal': f'https://img/{n}.jpg'}} for n in names], []


def test_final_round_offers_recommanders_top_three_and_new_cards_round_offers_new_cards():
    clock = Clock()
    engine = DraftEngine(MemoryStore(clock=clock), source=NetSource(), clock=clock, pool_builder=priced_pool_builder)
    _, s = offers_for(engine, clock, {'kind': 'spell', 'special': 'final', 'params': {}})
    assert [c['name'] for c in s['offers']] == ['Top One', 'Top Two', 'Top Three']
    assert s['roundInfo']['special']['name'].startswith('Final Round!')
    _, s = offers_for(engine, clock, {'kind': 'spell', 'special': 'new_cards', 'params': {}})
    assert len(s['offers']) == 3 and all(c['name'].startswith('Fresh') for c in s['offers'])


def test_refined_round_offers_recommander_suggestions_past_the_top_three():
    clock = Clock()
    engine = DraftEngine(MemoryStore(clock=clock), source=NetSource(), clock=clock, pool_builder=priced_pool_builder)
    _, s = offers_for(engine, clock, {'kind': 'spell', 'special': 'refined', 'params': {}})
    names = [c['name'] for c in s['offers']]
    assert len(names) == 3 and all(n.startswith('Rec ') for n in names)
    assert s['roundInfo']['special']['name'] == 'Refined Recommendations'


def test_network_rounds_fall_back_to_the_pool_when_recommander_is_down(eng):
    engine, clock = eng           # FakeRecs has no recommander_top / new_cards
    _, s = offers_for(engine, clock, {'kind': 'spell', 'special': 'final', 'params': {}})
    assert len(s['offers']) == 3


# ---------------- what each special round offers ----------------

def test_expensive_round_offers_cards_worth_10_dollars_or_more(eng):
    engine, clock = eng
    _, s = offers_for(engine, clock, {'kind': 'spell', 'special': 'expensive', 'params': {}})
    assert all(float(c['price']) >= 10.0 for c in s['offers'])
    assert s['roundInfo']['special']['showPrices']


def test_expensive_round_never_offers_game_changers():
    pool = {'spells': [dict(fake_card(f'gc-{i}'), price='40.00', gameChanger=True) for i in range(10)]
            + [dict(fake_card(f'pricey-{i}'), price='12.00') for i in range(8)]}
    cands = sr.candidates({'special': 'expensive'}, pool, ['G'], set())
    assert cands and not any(c.get('gameChanger') for c in cands)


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
    for key in ('scangtech', 'jptech', 'silver_border', 'banned', 'gamechangers', 'mdfc_lands', 'wincons'):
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


def test_premium_lands_only_replaces_land_picks():
    settings = normalize_settings(dict(SPECIAL, spellRounds=40, landRounds=10))
    rng = random.Random(3)
    per_draft = []
    for _ in range(3000):
        sched = sr.build_schedule(settings, rng)
        assert sum(e['kind'] == 'spell' for e in sched) == 40 and sum(e['kind'] == 'land' for e in sched) == 10
        assert all(e['kind'] == 'land' for e in sched if e.get('special') == 'premium_lands')
        assert all(e.get('special') in (None, 'premium_lands') for e in sched if e['kind'] == 'land')
        lands = [e.get('special') == 'premium_lands' for e in sched if e['kind'] == 'land']
        assert not any(a and b for a, b in zip(lands, lands[1:]))           # never twice in a row
        per_draft.append(sum(lands))
    assert 1.0 < sum(per_draft) / len(per_draft) < 1.6                      # about as often as before
    off = normalize_settings(dict(SPECIAL, disabledSpecials=['premium_lands']))
    assert not any(e.get('special') for e in sr.build_schedule(off, rng) if e['kind'] == 'land')


def test_premium_lands_on_a_land_pick_offers_lands(eng):
    engine, clock = eng
    _, s = offers_for(engine, clock, {'kind': 'land', 'special': 'premium_lands', 'params': {}})
    assert s['roundKind'] == 'land' and s['roundInfo']['special']['key'] == 'premium_lands'
    assert s['offers'] and all(c['type'] == 'Land' for c in s['offers'])


def test_special_lists_snapshot_is_complete():
    lists = sr.special_lists()
    for spec in sr.SPECIAL_ROUNDS.values():
        if spec.get('list'):
            assert len(lists.get(spec['list'], [])) >= 20, spec['list']
    names_only = {'tutors'}       # NAME_QUERIES in scripts/build_special_lists.py
    assert all(c['image'] and c['name'] != COMMAND_TOWER for key, cards in lists.items() if key not in names_only for c in cards)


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


def test_land_picks_use_their_own_timer(eng):
    engine, clock = eng
    d = engine.create_draft(players(1), dict(SMALL, landSeconds=7))['id']
    force_schedule(engine, d, [{'kind': 'land'}, {'kind': 'land'}])
    clock.advance(5)
    s = engine.get_state(d, 'p0')
    assert s['roundSeconds'] == 7 and s['deadline'] == s['roundStartedAt'] + 7


def test_mdfc_lands_are_spells_with_a_land_back_not_land_land_cards():
    import json
    from pathlib import Path
    lists = json.loads((Path(__file__).resolve().parent.parent / 'api' / 'data' / 'special_lists.json').read_text(encoding='utf-8'))['lists']
    cards = lists['mdfc_lands']
    assert cards
    for c in cards:
        front, _, back = c['typeLine'].partition(' // ')
        assert 'Land' not in front and 'Land' in back, c['name']


# ---------------- Win Conditions ----------------

def _wc(name, kinds, **kw):
    return dict({'name': name, 'colorIdentity': ['G'], 'winKinds': kinds, 'type': 'Sorcery', 'cmc': 5}, **kw)


def test_win_conditions_list_covers_every_kind_and_skips_infinite_extra_turns():
    cards = sr.special_lists()['wincons']
    names = {c['name'] for c in cards}
    assert len(cards) > 500
    assert {'Craterhoof Behemoth', 'Approach of the Second Sun', 'Exsanguinate', 'Fireball', 'Aggravated Assault',
            'Coat of Arms', 'Maddening Cacophony', 'Insurrection', 'Blightsteel Colossus'} <= names
    assert not names & sr.extra_turn_names()
    kinds = {k for c in cards for k in c['winKinds']}
    assert {'alt_win', 'mass_pump', 'extra_combat', 'double_strike', 'steal_all', 'big_drain', 'x_burn',
            'etb_punisher', 'death_drain', 'pinger', 'mill_out', 'scaling_pump', 'big_bomb', 'poison', 'combo_finisher'} <= kinds
    assert 'Elvish Archdruid' not in names and 'Deathrite Shaman' not in names     # lords and value pings
    by = {c['name']: c['winKinds'] for c in cards}
    # What the playgroup agreed (scripts/build_special_lists.py):
    assert 'etb_punisher' in by['Impact Tremors'] and 'death_drain' in by['Blood Artist'] and 'death_drain' in by['Sanguine Bond']
    assert by['Guttersnipe'] == ['pinger']                                   # slow: offered less often
    assert 'Shimmercreep' not in names and 'Glorious Anthem' not in names    # one-shot drains, flat anthems
    assert {'Chance Encounter', "Thassa's Oracle", 'Walking Ballista', 'Ulamog, the Ceaseless Hunger'} <= names
    assert 'Kiki-Jiki, Mirror Breaker' not in names                          # combo enablers stay out


def test_win_conditions_offer_two_cards_from_the_commanders_page_and_a_wildcard():
    import random
    page = [{'name': n, 'source': 'edhrec', 'synergy': 0.3, 'inclusionRate': 0.4, 'cutTags': ['wincon']}
            for n in ('Overrun', 'Triumph of the Hordes', 'Craterhoof Behemoth')]
    pool = {'spells': page + [{'name': 'Llanowar Elves', 'source': 'edhrec', 'synergy': 0.5}]}
    cands = [_wc(f'Pump {i}', ['mass_pump']) for i in range(10)]
    on_page = {c['name'] for c in page}
    for seed in range(20):
        offer = sr.wincon_offer(cands, pool, set(), 3, random.Random(seed))
        assert len(offer) == 3 and sum(c['name'] in on_page for c in offer) == 2
        assert 'Llanowar Elves' not in {c['name'] for c in offer}
    offer = sr.wincon_offer(cands, pool, set(), 5, random.Random(3))          # extra options: more wildcards
    assert sum(c['name'] in on_page for c in offer) == 2 and len(offer) == 5
    assert all(c['name'] != 'Overrun' for c in sr.wincon_offer(cands, pool, {'Overrun'}, 3, random.Random(1)))


def test_pingers_and_mill_come_up_less_and_poison_only_for_infect_decks():
    import random
    from collections import Counter
    cands = ([_wc(f'Ping {i}', ['pinger']) for i in range(20)] + [_wc(f'Hoof {i}', ['mass_pump']) for i in range(20)]
             + [_wc(f'Mill {i}', ['mill_out']) for i in range(20)] + [_wc(f'Poison {i}', ['poison']) for i in range(20)])
    rng = random.Random(4)
    seen = Counter(k for _ in range(800) for c in sr.wincon_offer(cands, {'spells': []}, set(), 3, rng) for k in c['winKinds'])
    assert seen['poison'] == 0
    assert seen['pinger'] < seen['mass_pump'] * 0.5 and seen['mill_out'] < seen['mass_pump'] * 0.7
    seen = Counter(k for _ in range(300) for c in sr.wincon_offer(cands, {'spells': []}, set(), 3, rng, infect=True)
                   for k in c['winKinds'])
    assert seen['poison'] > 0
    page = {'spells': [{'name': 'Toxic Thing', 'source': 'edhrec', 'cutTags': ['wincon', 'poison'], 'synergy': 0.9}]}
    assert all(c['name'] != 'Toxic Thing' for seed in range(20)
               for c in sr.wincon_offer(cands, page, set(), 3, random.Random(seed)))


def test_win_conditions_balance_kinds_so_big_kinds_dont_crowd_out_small_ones():
    import random
    from collections import Counter
    cands = [_wc(f'Engine {i}', ['etb_punisher']) for i in range(200)] + \
            [_wc(f'Alt {i}', ['alt_win']) for i in range(6)] + [_wc('Lone Steal', ['steal_all'])]
    rng = random.Random(7)
    seen = Counter(k for _ in range(600) for c in sr.wincon_offer(cands, {'spells': []}, set(), 3, rng) for k in c['winKinds'])
    assert 0.7 < seen['alt_win'] / seen['etb_punisher'] < 1.4         # equal kinds, though 200 vs 6 cards
    assert seen['steal_all'] < seen['alt_win'] / 3                    # a one-card kind comes up less often


def test_win_conditions_respect_game_changers_off():
    import random
    cands = [_wc('Craterhoof Behemoth', ['mass_pump'], gameChanger=True)] + [_wc(f'Pump {i}', ['mass_pump']) for i in range(5)]
    for seed in range(30):
        offer = sr.wincon_offer(cands, {'spells': []}, set(), 3, random.Random(seed), include_gc=False)
        assert all(c['name'] != 'Craterhoof Behemoth' for c in offer)


def test_top_mana_value_round_says_five_or_more():
    from api import special_rounds
    d = special_rounds.describe({'kind': 'spell', 'special': 'mana_value', 'params': {'mv': 5}})
    assert d['name'] == '5+ Drop Round' and d['description'] == 'Every card costs 5 or more mana.'
    d = special_rounds.describe({'kind': 'spell', 'special': 'mana_value', 'params': {'mv': 3}})
    assert d['name'] == '3-Drop Round' and d['description'] == 'Every card costs exactly 3 mana.'


def test_small_one_turn_pumps_are_not_win_conditions():
    from api.draft_engine import cut_tags
    assert 'wincon' not in cut_tags('Creatures you control get +2/+0 until end of turn.', 'Instant')
    assert 'wincon' in cut_tags('Creatures you control get +3/+3 and gain trample until end of turn.', 'Sorcery')


def test_hidden_gems_are_under_played_cards_almost_only_played_with_this_commander():
    def c(name, inc, syn):
        return {'name': name, 'source': 'edhrec', 'inclusionRate': inc, 'synergy': syn, 'type': 'Sorcery'}
    spells = [c('Goblin Rally', 0.149, 0.122), c('Birthing Ritual', 0.089, 0.079),
              c('Sol Ring', 0.85, 0.02), c('Popular Synergy', 0.5, 0.45), c('Generic Filler', 0.10, 0.01)]
    spells += [c(f'gem{i}', 0.05, 0.04) for i in range(5)]
    gems = [x['name'] for x in sr.hidden_gems(spells)]
    assert gems[:2] == ['Goblin Rally', 'Birthing Ritual']
    assert not {'Sol Ring', 'Popular Synergy', 'Generic Filler'} & set(gems)
    assert sr.SPECIAL_ROUNDS['hidden_gems']['rarity'] == 'uncommon'
    assert [x['name'] for x in sr.candidates({'special': 'hidden_gems'}, {'spells': spells}, ['R'], {'Goblin Rally'})][0] == 'Birthing Ritual'
