"""Advanced draft settings: every rule can be switched off, and the defaults keep today's behavior."""
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api import special_rounds  # noqa: E402
from api.draft_engine import (DEFAULT_SETTINGS, base_weight, card_allowed, generate_offer,  # noqa: E402
                              normalize_settings, scryfall_to_card, thin_counterspells, COUNTERSPELL_SHARE)


def _card(name, **kw):
    c = {'name': name, 'type': 'Creature', 'cmc': 3, 'inclusionRate': 0.3, 'synergy': 0, 'price': '1',
         'legal': True, 'gameChanger': False, 'colorIdentity': []}
    c.update(kw)
    return c


def test_defaults_match_the_old_behavior():
    s = normalize_settings({})
    for key in ('solRingGameChanger', 'weightInclusion', 'weightSynergy', 'weightPrice', 'typeBalance', 'rampCurve',
                'roundVariety', 'offColorFetchFilter', 'specialExtraTime', 'commanderFit', 'popularityCurve', 'hints',
                'noExtraTurns', 'specialRounds', 'thinCounterspells'):
        assert s[key] is True, key
    assert s['adaptive'] is False and s['includeGameChangers'] is False
    assert s['specialFrequency'] == 'normal' and s['disabledSpecials'] == ['jptech', 'scangtech']
    assert s['optionsPerRound'] == 3


def test_normalize_rejects_unknown_values():
    s = normalize_settings({'specialFrequency': 'always', 'disabledSpecials': ['blind', 'nope', 'final'],
                            'weightPrice': 0})
    assert s['specialFrequency'] == 'normal'
    assert s['disabledSpecials'] == ['blind', 'final']
    assert s['weightPrice'] is False


def test_base_weight_factors_switch_off():
    pricey_niche = _card('x', inclusionRate=0.01, synergy=0.4, price='60')
    full = base_weight(pricey_niche)
    assert base_weight(pricey_niche, DEFAULT_SETTINGS) == full
    plain = base_weight(pricey_niche, {'weightInclusion': False, 'weightSynergy': False, 'weightPrice': False})
    assert plain == 1.0
    assert base_weight(pricey_niche, {'weightPrice': False}) > full * 9      # $60 -> 0.1x when on


def test_sol_ring_follows_its_setting():
    sol = _card('Sol Ring', type='Artifact', cmc=1)
    assert not card_allowed(sol, [], set(), include_gc=False)
    assert card_allowed(sol, [], set(), include_gc=False, sol_ring_gc=False)
    assert card_allowed(sol, [], set(), include_gc=True)


def test_type_balance_off_ignores_the_type_mix():
    pool = [_card(f'c{i}') for i in range(30)] + [_card(f'i{i}', type='Instant') for i in range(30)]
    weights = {'Creature': 0.95, 'Instant': 0.05}

    def creatures(rules):
        rng = random.Random(3)
        n = 0
        for _ in range(300):
            n += sum(c['type'] == 'Creature' for c in generate_offer(pool, set(), {}, weights, None, 1, rng, rules=rules))
        return n
    assert creatures({}) > creatures({"typeBalance": False}) + 15


def _specials(settings, seeds=40):
    count, kinds = 0, set()
    for seed in range(seeds):
        sched = special_rounds.build_schedule({'spellRounds': 40, 'landRounds': 10, 'pickSeconds': 16, **settings},
                                              random.Random(seed))
        for e in sched:
            if e.get('special'):
                count += 1
                kinds.add(e['special'])
    return count, kinds


def test_special_frequency_and_disabled_types():
    low, _ = _specials({'specialFrequency': 'low'})
    normal, kinds = _specials({})
    high, _ = _specials({'specialFrequency': 'high'})
    assert low < normal < high
    assert 'final' in kinds and 'blind' in kinds
    _, kinds = _specials({'disabledSpecials': ['blind', 'final']})
    assert 'blind' not in kinds and 'final' not in kinds


def test_disabling_every_type_leaves_no_special_rounds():
    every = [k for k in special_rounds.SPECIAL_ROUNDS]
    count, _ = _specials({'disabledSpecials': every})
    assert count == 0


class _Source:
    def scryfall_collection(self, names):
        return [{'name': n, 'legalities': {'commander': 'legal'}, 'color_identity': ['G']} for n in names], []


def _hits(monkeypatch, rows, targets, **kw):
    from api import commanders as gen
    monkeypatch.setattr(gen, 'load_rankings', lambda period='month': rows)
    return sum(sum(c['name'] in targets for c in gen.generate_commanders(_Source(), [], rng=random.Random(seed), **kw))
               for seed in range(300))


def test_commander_fit_can_be_switched_off(monkeypatch):
    import api.commander_power as cp
    rows = [{'name': f'C{i}', 'rank': 600, 'salt': 0} for i in range(40)]
    poor = {'C0', 'C1', 'C2', 'C3'}
    monkeypatch.setattr(cp, 'offer_weight', lambda name: 0.15 if name in poor else 1.0)
    assert _hits(monkeypatch, rows, poor) < 40                      # ~90 at normal odds
    assert _hits(monkeypatch, rows, poor, fit=False) > 60


def test_popularity_curve_can_be_switched_off(monkeypatch):
    import api.commander_power as cp
    monkeypatch.setattr(cp, 'offer_weight', lambda name: 1.0)
    rows = [{'name': f'T{i}', 'rank': 1 + i, 'salt': 0} for i in range(20)] +         [{'name': f'M{i}', 'rank': 600 + i, 'salt': 0} for i in range(20)]
    top = {f'T{i}' for i in range(20)}
    assert _hits(monkeypatch, rows, top) < 150                      # rank 1-20 sits far below the curve's peak
    assert _hits(monkeypatch, rows, top, curve=False) > 350         # ~450 of 900 when every rank is alike


def test_counterspells_are_detected():
    def card(text, t='Instant'):
        return scryfall_to_card({'name': 'x', 'type_line': t, 'oracle_text': text})
    assert card('Counter target spell.').get('counterspell')
    assert card('Counter target enchantment, instant, or sorcery spell. Its controller creates a 2/2 bird.').get('counterspell')
    assert card('Counter target activated or triggered ability.').get('counterspell')
    assert card('Flash\nWhen this enters, counter target spell with mana value 2 or less.', 'Creature').get('counterspell')
    assert not card('Put a +1/+1 counter on target creature.').get('counterspell')
    assert not card('Proliferate. Draw a card.').get('counterspell')


def test_counterspell_heavy_pools_are_thinned_to_the_average():
    pool = [_card(f'cs{i}', type='Instant', counterspell=True) for i in range(30)] + [_card(f'c{i}') for i in range(70)]
    w = thin_counterspells(pool, [1.0] * len(pool))
    share = sum(x for c, x in zip(pool, w) if c.get('counterspell')) / sum(w)
    assert abs(share - COUNTERSPELL_SHARE) < 1e-9          # brought down to the average blue pool
    few = [_card('cs', counterspell=True)] + [_card(f'c{i}') for i in range(99)]
    assert thin_counterspells(few, [1.0] * 100) == [1.0] * 100        # already under the cap: untouched

    # A counterspell-heavy pool with the usual mix of types: 25% counterspells, other instants, sorceries...
    mixed = [_card(f'cs{i}', type='Instant', counterspell=True) for i in range(25)] +         [_card(f'i{i}', type='Instant') for i in range(15)] + [_card(f's{i}', type='Sorcery') for i in range(15)] +         [_card(f'a{i}', type='Artifact') for i in range(10)] + [_card(f'c{i}') for i in range(35)]

    def offered(rules):
        rng = random.Random(5)
        return sum(c.get('counterspell', False) for _ in range(300)
                   for c in generate_offer(mixed, set(), {}, None, None, 3, rng, rules=rules))
    thin, full = offered({}), offered({'thinCounterspells': False})
    assert thin < 80 and full > 150            # 900 cards offered: ~6% vs ~20%


def test_two_sided_commanders_carry_their_back_face(monkeypatch):
    from api import commanders as gen
    rows = [{'name': 'Esika, God of the Tree // The Prismatic Bridge', 'rank': 600, 'salt': 0},
            {'name': 'Atraxa', 'rank': 600, 'salt': 0}]
    monkeypatch.setattr(gen, 'load_rankings', lambda period='month': rows)

    class Source:
        def scryfall_collection(self, names):
            dfc = {'name': names[0] if 'Esika' in names[0] else names[1], 'legalities': {'commander': 'legal'},
                   'color_identity': ['G'], 'card_faces': [{'image_uris': {'normal': 'front.jpg'}},
                                                           {'image_uris': {'normal': 'back.jpg'}}]}
            plain = {'name': 'Atraxa', 'legalities': {'commander': 'legal'}, 'color_identity': ['G'],
                     'image_uris': {'normal': 'atraxa.jpg'}}
            return [dfc, plain], []

    picked = {c['name']: c for c in gen.generate_commanders(Source(), [], rng=random.Random(1))}
    esika = next(c for n, c in picked.items() if 'Esika' in n)
    assert esika['image_url'] == 'front.jpg' and esika['image_back'] == 'back.jpg'
    assert 'image_back' not in picked['Atraxa']


def test_list_rounds_weight_gold_cards_by_color_count():
    w = special_rounds.list_weight
    assert [w({'colorIdentity': list('WUBRG'[:n])}) for n in range(6)] == [1, 1, 2, 4, 8, 16]
    assert [w({'colorIdentity': list('WUBRG'[:n])}, 1.5) for n in range(4)] == [1, 1, 3, 6]   # tech wildcards
    assert special_rounds.is_list_round({'special': 'scangtech'})
    assert not special_rounds.is_list_round({'special': 'expensive'})


def test_tech_rounds_always_show_high_synergy_non_staple_tech_from_the_commanders_page():
    assert special_rounds.is_tech_round({'special': 'scangtech'}) and special_rounds.is_tech_round({'special': 'jptech'})
    assert not special_rounds.is_tech_round({'special': 'banned'})
    staple = special_rounds.special_lists()['commander_staples'][0]['name']
    cands = [_card(n) for n in ('Talon Gates of Madara', 'A', 'B', 'C', 'D', 'E', staple)]
    pool = {'spells': [_card('A', source='edhrec', inclusionRate=0.05, synergy=0.30),
                       _card('B', source='edhrec', inclusionRate=0.6, synergy=0.05),      # played a lot, no synergy
                       _card('C', source='scryfall', inclusionRate=0, synergy=0.9),       # not on the page
                       _card('D', source='edhrec', inclusionRate=0.2, synergy=0.30),
                       _card('E', source='edhrec', inclusionRate=0.1, synergy=0.11),
                       _card(staple, source='edhrec', inclusionRate=0.5, synergy=0.8)],   # a staple
            'lands': [_card('Talon Gates of Madara', type='Land', source='edhrec', inclusionRate=0.16, synergy=0.12)]}
    sure = special_rounds.tech_on_commander_page(cands, pool, 3)
    assert [c['name'] for c in sure] == ['A', 'D', 'Talon Gates of Madara']   # synergy first, then less played
    assert sure[0]['inclusionRate'] == 0.05                                     # the pool's copy
    assert special_rounds.tech_on_commander_page(cands, {'spells': [], 'lands': []}, 3) == []


def test_whtz_is_never_rolled_or_offered():
    from api import commanders
    from api.draft_engine import card_allowed
    assert all(r['name'] != 'Whtz, the Bibliophile' for p in ('week', 'month', '2year') for r in commanders.load_rankings(p))
    assert not card_allowed(_card('Whtz, the Bibliophile'), list('WUBRG'), set(), True)


def test_cards_carry_tags_for_the_cut_advisor():
    def tags(text, t='Creature'):
        return scryfall_to_card({'name': 'x', 'type_line': t, 'oracle_text': text}).get('cutTags', [])
    assert tags('Creatures you control get +X/+X and gain trample until end of turn.', 'Sorcery') == ['wincon']
    assert tags('Creatures you control get +1/+0 until end of turn.', 'Instant') == []
    assert tags('Creatures you control have double strike.', 'Enchantment') == ['wincon']
    assert tags('After this main phase, there is an additional combat phase.', 'Sorcery') == ['wincon']
    assert tags('If you control ten or more creatures, you win the game.', 'Enchantment') == ['wincon', 'threshold']
    assert tags('Each opponent loses X life. You gain life equal to the life lost this way.', 'Sorcery') == ['wincon']
    assert tags('Aetherflux Reservoir deals 50 damage to any target.', 'Artifact') == ['wincon']
    assert 'wincon' not in tags('Blasphemous Act deals 13 damage to each creature.', 'Sorcery')         # a wipe
    assert 'wincon' not in tags('It deals 10 damage to target creature.', 'Instant')
    assert tags('Whenever a creature you control dies, each opponent loses 1 life.', 'Enchantment') == []
    assert tags('If you control ten or more creatures, draw a card.', 'Enchantment') == ['threshold']
    assert tags('As long as you control seven or more lands, draw a card.', 'Enchantment') == []
    assert tags('Destroy target blue permanent.', 'Instant') == ['hoser']
    assert tags('Destroy target nonblack creature.', 'Instant') == []
    assert tags('Exile target card from a graveyard.') == ['graveyardHate']
    assert tags('Flying, vigilance') == ['vanilla'] and tags('') == ['vanilla']
    assert tags('Flying\nWhen this creature enters, draw a card.') == []
    assert tags('Target creature gains indestructible until end of turn.', 'Instant') == []
    assert tags('', 'Land') == []


# ---------------- new-release bias ----------------

def _recent(monkeypatch, ages):
    from api import recent_sets
    monkeypatch.setattr(recent_sets, '_AGES', dict(ages))


def test_new_release_multiplier_curve(monkeypatch):
    from api import recent_sets as rs
    _recent(monkeypatch, {'Newest': 0, 'Second': 1, 'Third': 2, 'Front Face': 0})
    assert rs.multiplier('Newest', 'normal') == 2.0
    assert abs(rs.multiplier('Second', 'normal') - 1.45) < 1e-9 and abs(rs.multiplier('Third', 'normal') - 1.2025) < 1e-9
    assert rs.multiplier('Newest', 'light') == 1.5 and rs.multiplier('Newest', 'strong') == 3.0
    assert rs.multiplier('Old Card', 'strong') == 1.0 and rs.multiplier('Newest', 'off') == 1.0
    assert rs.multiplier('Front Face // Back Face', 'normal') == 2.0     # double-faced names


def test_recent_sets_snapshot_has_three_releases_of_new_cards():
    import json, os
    from api import recent_sets as rs
    path = os.path.join(os.path.dirname(rs.__file__), 'data', 'recent_sets.json')
    releases = json.load(open(path, encoding='utf-8'))['releases']
    assert len(releases) == rs.RECENT_RELEASES
    assert all(len(r['cards']) >= 40 for r in releases)
    assert [r['released'] for r in releases] == sorted((r['released'] for r in releases), reverse=True)
    assert 'Sol Ring' not in {n for r in releases for n in r['cards']}           # reprints don't count


def test_new_commanders_come_up_more_and_feel_the_popularity_curve_only_partly(monkeypatch):
    import api.commander_power as cp
    monkeypatch.setattr(cp, 'offer_weight', lambda name: 1.0)
    rows = [{'name': f'M{i}', 'rank': 600 + i, 'salt': 0} for i in range(40)] + [{'name': 'Big New Hit', 'rank': 5, 'salt': 0}]
    _recent(monkeypatch, {'M0': 0, 'M1': 0, 'Big New Hit': 0})
    plain = _hits(monkeypatch, rows, {'M0', 'M1'}, new_bias='off')
    assert _hits(monkeypatch, rows, {'M0', 'M1'}, new_bias='normal') > plain * 1.6       # ~x2
    assert _hits(monkeypatch, rows, {'Big New Hit'}, new_bias='off') < 5                 # rank 5: far off the curve
    hit = _hits(monkeypatch, rows, {'Big New Hit'}, new_bias='normal')
    assert 10 < hit < _hits(monkeypatch, rows, {'M0'}, new_bias='normal')    # partly flattened: up, but below mid-ranked


def test_new_cards_weigh_more_in_offers(monkeypatch):
    from api.draft_engine import base_weight
    _recent(monkeypatch, {'Fresh Card': 0})
    card = {'name': 'Fresh Card', 'inclusionRate': 0.3, 'synergy': 0.1}
    old = dict(card, name='Old Card')
    assert base_weight(card, {'newCardBias': 'light'}) == 1.5 * base_weight(old, {'newCardBias': 'light'})
    assert base_weight(card, {'newCardBias': 'off'}) == base_weight(old, {})


def test_new_release_settings_are_validated():
    from api.draft_engine import DEFAULT_SETTINGS, normalize_settings
    assert DEFAULT_SETTINGS['newCommanderBias'] == 'normal' and DEFAULT_SETTINGS['newCardBias'] == 'light'
    s = normalize_settings({'newCommanderBias': 'strong', 'newCardBias': 'bogus'})
    assert s['newCommanderBias'] == 'strong' and s['newCardBias'] == 'light'


# ---------------- tutor rate ----------------

def test_tutor_list_covers_nonland_tutors_only():
    tutors = special_rounds.tutor_names()
    assert len(tutors) > 400
    assert {'Demonic Tutor', 'Worldly Tutor', 'Green Sun\'s Zenith', 'Stoneforge Mystic', 'Entomb',
            'Survival of the Fittest', 'Urza\'s Saga', 'Archdruid\'s Charm'} <= tutors
    assert not {'Cultivate', 'Evolving Wilds', 'Three Visits', 'Crop Rotation', 'Squadron Hawk', 'Path to Exile'} & tutors


def test_tutor_rate_scales_and_can_remove_tutors():
    import random
    from api.draft_engine import base_weight, generate_offer
    tutor = {'name': 'Demonic Tutor', 'type': 'Sorcery', 'cmc': 2, 'inclusionRate': 0.3}
    other = dict(tutor, name='Sign in Blood')
    assert base_weight(tutor, {'tutorRate': 0.2}) == 0.2 * base_weight(other, {'tutorRate': 0.2})
    assert base_weight(tutor, {'tutorRate': 1.0}) == base_weight(other, {})
    assert base_weight(tutor, {}) == base_weight(other, {})              # drafts from before the setting
    pool = [tutor] + [dict(other, name=f'Card {i}') for i in range(3)]
    for seed in range(20):
        offer = generate_offer(pool, set(), {}, None, None, 3, random.Random(seed), rules={'tutorRate': 0})
        assert 'Demonic Tutor' not in {c['name'] for c in offer}


def test_tutor_rate_setting_is_validated():
    from api.draft_engine import DEFAULT_SETTINGS, normalize_settings
    assert DEFAULT_SETTINGS['tutorRate'] == 0.2
    assert normalize_settings({'tutorRate': '0.35'})['tutorRate'] == 0.35
    assert normalize_settings({'tutorRate': 7})['tutorRate'] == 1.0
    assert normalize_settings({'tutorRate': -1})['tutorRate'] == 0.0
    assert normalize_settings({'tutorRate': 'lots'})['tutorRate'] == 0.2
