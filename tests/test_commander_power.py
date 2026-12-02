"""Commander power scoring and card-pool balancing (api/commander_power.py)."""
import json
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api import commander_power as cp  # noqa: E402
from api.draft_engine import DraftEngine, generate_offer, normalize_settings  # noqa: E402
from api.kvstore import MemoryStore  # noqa: E402
from tests.test_draft_engine import FakeRecs, fake_pool_builder, players  # noqa: E402


def _main_page(counts, salt=1.0, rank=50, name='Test Commander'):
    return {'bracket_counts': {str(k): v for k, v in counts.items()},
            'container': {'json_dict': {'card': {'name': name, 'rank': rank, 'salt': salt, 'num_decks': sum(counts.values()),
                                                 'color_identity': ['G']}}}}


def _avg(names):
    return {'deck': {'cards': {'creature': [[n, 1] for n in names]}}}


def _sources(pages, cards):
    return (lambda path: pages.get(path)), (lambda names: [cards[n] for n in names if n in cards])


def test_raw_signals_read_brackets_engine_and_deck_quality():
    pages = {'commanders/krenko': _main_page({2: 100, 3: 300}, salt=1.5),
             'average-decks/krenko/core': _avg(['Staple', 'Niche', 'Tutor', 'Forest Land'])}
    cards = {
        'Test Commander': {'name': 'Test Commander', 'cmc': 4, 'type_line': 'Legendary Creature',
                           'oracle_text': '{T}: Create X 1/1 red Goblin creature tokens.'},
        'Staple': {'name': 'Staple', 'cmc': 2, 'type_line': 'Artifact', 'edhrec_rank': 10, 'oracle_text': ''},
        'Niche': {'name': 'Niche', 'cmc': 4, 'type_line': 'Creature', 'edhrec_rank': 10000, 'oracle_text': ''},
        'Tutor': {'name': 'Tutor', 'cmc': 2, 'type_line': 'Sorcery', 'edhrec_rank': 1000,
                  'oracle_text': 'Search your library for a card, put it into your hand.'},
        'Forest Land': {'name': 'Forest Land', 'cmc': 0, 'type_line': 'Land', 'edhrec_rank': 1},
    }
    r = cp.raw_signals('krenko', *_sources(pages, cards))
    assert r['bracket_n'] == 400 and r['b3plus'] == 0.75
    assert 'T' in r['cmd_roles'] and r['engine'] >= 1          # token engine on the commander itself
    assert r['tutors'] == 1
    assert r['card_rank'] == (1 + 4 + 3) / 3                   # lands don't count
    assert r['deck_mv'] == (2 + 4 + 2) / 3


def test_raw_signals_without_bracket_data_is_none():
    assert cp.raw_signals('x', lambda p: _main_page({}) if p == 'commanders/x' else None, lambda n: []) is None
    assert cp.raw_signals('x', lambda p: None, lambda n: []) is None


def _raw(bracket_mean, card_rank=3.0, salt=1.0, n=1000):
    return {'bracket_sum': bracket_mean * n, 'bracket_n': n, 'salt': salt, 'engine': 1, 'cmd_mv': 4,
            'card_rank': card_rank, 'deck_mv': 3.0, 'tutors': 1}


def test_scores_rank_high_bracket_staple_decks_above_casual_ones():
    rows = [_raw(4.2, card_rank=2.5), _raw(3.0), _raw(2.4, card_rank=3.4), _raw(2.9, salt=0)]
    scale = cp.fit_scale(rows)
    strong, mid, weak, unsalted = (cp.score(r, scale) for r in rows)
    assert strong['power'] > mid['power'] > weak['power']
    assert strong['tier'] in ('Strong', 'Above average') and weak['tier'] in ('Weak', 'Below average')
    assert unsalted['salt'] == scale['saltMean'] and unsalted['salt_missing']     # not rated yet -> average


def test_few_decks_are_pulled_toward_the_average_bracket():
    scale = cp.fit_scale([_raw(3.0), _raw(3.0)])
    assert cp.score(_raw(5.0, n=10), scale)['bracket'] < 3.2      # 10 cEDH decks prove little
    assert cp.score(_raw(5.0, n=5000), scale)['bracket'] > 4.8


def test_tiers():
    assert [cp.tier_for(p) for p in (1.0, 0.3, 0.0, -0.3, -1.0)] == ['Strong', 'Above average', 'Average', 'Below average', 'Weak']
    assert cp.tier_for(None) is None


def test_balance_tilts_are_relative_to_the_table():
    assert cp.balance_tilts([1.0, -1.0], 'full') == [-1.0, 1.0]
    assert cp.balance_tilts([1.0, -1.0], 'light') == [-0.5, 0.5]
    assert cp.balance_tilts([1.0, -1.0], 'off') == [0.0, 0.0]
    assert cp.balance_tilts([2.0, 2.0, 2.0], 'full') == [0.0, 0.0, 0.0]        # all strong: nothing to even out
    assert cp.balance_tilts([0.7], 'full') == [0.0]                             # solo
    assert cp.balance_tilts([2.5, -0.5], 'full') == [-1.5, 1.5]                 # no cap: the raw gap
    assert cp.balance_tilts([1.0, None, -1.0], 'full') == [-1.0, 0.0, 1.0]      # unknown counts as average


def test_card_quality_is_inclusion_on_the_commanders_page_and_price():
    staple = {'inclusionRate': 0.6, 'price': '25', 'edhrecRank': 20000}      # global popularity doesn't matter
    niche = {'inclusionRate': 0.01, 'price': '0.25', 'edhrecRank': 5}
    assert cp.card_quality(staple) == 1.0 and cp.card_quality(niche) < -0.7
    assert cp.card_quality({'inclusionRate': 0.2}) == 0.0
    assert cp.card_quality({}) == -0.6                                       # not on the page at all
    assert cp.balance_factor(staple, 1.0) > 2 and cp.balance_factor(staple, -1.0) < 0.5
    assert cp.balance_factor(niche, -1.0) > 1 and cp.balance_factor(staple, 0) == 1.0


def _card(name, inc, price):
    return {'name': name, 'type': 'Creature', 'cmc': 3, 'inclusionRate': inc, 'synergy': 0, 'price': price}


def test_tilt_moves_offers_toward_or_away_from_the_commanders_top_cards():
    pool = [_card(f's{i}', 0.5, '12') for i in range(20)] + [_card(f'n{i}', 0.16, '0.3') for i in range(20)]

    def staple_share(tilt):
        rng = random.Random(1)
        got = [c['name'] for _ in range(300) for c in generate_offer(pool, set(), {}, None, None, 3, rng, tilt=tilt)]
        return sum(n.startswith('s') for n in got) / len(got)
    up, flat, down = staple_share(1.0), staple_share(0.0), staple_share(-1.0)
    assert up > flat + 0.2 and flat > down + 0.15     # top cards: much likelier when weaker, rarer when stronger


def test_settings_default_to_light_balancing():
    assert normalize_settings({})['balance'] == 'light'
    assert normalize_settings({'balance': 'full'})['balance'] == 'full'
    assert normalize_settings({'balance': 'loud'})['balance'] == 'light'


def test_draft_records_each_players_power_and_tilt():
    powers = {'cmd-0': {'power': 1.2, 'tier': 'Strong', 'rank': 5}, 'cmd-1': {'power': -0.4, 'tier': 'Below average', 'rank': 900}}
    engine = DraftEngine(MemoryStore(), source=FakeRecs(), pool_builder=fake_pool_builder, power_lookup=powers.get)
    ps = players(2)
    for i, p in enumerate(ps):
        p['commanderSlug'] = f'cmd-{i}'
    meta = engine.create_draft(ps, {'balance': 'full'})
    strong, weak = meta['players']
    assert strong['power']['tier'] == 'Strong' and strong['balanceTilt'] == -0.8 and weak['balanceTilt'] == 0.8


def test_a_failing_power_lookup_never_blocks_the_draft():
    def boom(slug):
        raise RuntimeError('EDHREC down')
    engine = DraftEngine(MemoryStore(), source=FakeRecs(), pool_builder=fake_pool_builder, power_lookup=boom)
    meta = engine.create_draft(players(2), {})
    assert [p['balanceTilt'] for p in meta['players']] == [0.0, 0.0]


def test_power_for_uses_the_table_then_the_live_cache():
    store = MemoryStore()
    table = cp.load_table()
    slug = next(iter(table.get('commanders') or {}), None)
    if slug:
        hit = cp.power_for(slug, store)
        assert hit['tier'] == cp.tier_for(table['commanders'][slug]['power'])
    store.set('power:not-in-table-xyz', json.dumps({'power': 0.1, 'tier': 'Average', 'rank': 3000}))
    assert cp.power_for('not-in-table-xyz', store)['tier'] == 'Average'
    assert cp.power_for('also-unknown-xyz', store, source=object()) is None      # no way to score it live


# ---------- draft fit: control / stax / combo commanders are offered less often ----------

def test_draft_fit_only_hits_hard_when_the_unfun_build_is_the_only_build():
    # Baral: counterspells is the main build, spellslinger a distant second -> big cut
    baral, why = cp.draft_fit({'counterspells': 326, 'control': 312, 'spellslinger': 212, 'combo': 84})
    assert baral < 0.45 and why['counterspells'] > 0.4
    # Kinnan: combo crushes everything else -> big cut
    assert cp.draft_fit({'combo': 972, 'ramp': 500, 'midrange': 427, 'artifacts': 186})[0] < 0.45
    # Eluge / Talrand: popular counterspell builds, but spellslinger is bigger -> only a small nudge
    eluge, _ = cp.draft_fit({'spellslinger': 803, 'control': 633, 'extra-turns': 306, 'counterspells': 193, 'combo': 142})
    assert 0.8 <= eluge < 1.0
    assert cp.draft_fit({'spellslinger': 569, 'tokens': 368, 'control': 273, 'counterspells': 137})[0] >= 0.8


def test_draft_fit_control_is_a_slight_nudge_and_stax_is_fine():
    control_only, _ = cp.draft_fit({'control': 500, 'voltron': 50})
    assert 0.6 <= control_only < 0.75
    assert cp.draft_fit({'stax': 1000, 'hatebears': 200})[0] == 1.0
    assert cp.draft_fit({'tokens': 500, 'aristocrats': 300}) == (1.0, {})
    assert cp.draft_fit({'combo': 20}) == (1.0, {})          # too few decks to judge
    assert cp.draft_fit({'combo': 1000})[0] >= cp.FIT_FLOOR


def test_offer_weight_uses_overrides_then_the_table(monkeypatch):
    monkeypatch.setattr(cp, '_OVERRIDES', {'avoid': {'grand arbiter augustin iv'}, 'allow': {'talrand, sky summoner'}})
    monkeypatch.setattr(cp, '_TABLE', {'commanders': {'talrand-sky-summoner': {'power': 0, 'fit': 0.2},
                                                      'kinnan-bonder-prodigy': {'power': 2, 'fit': 0.3}}})
    assert cp.offer_weight('Grand Arbiter Augustin IV') == cp.FIT_FLOOR
    assert cp.offer_weight('Talrand, Sky Summoner') == 1.0           # hand-allowed beats the score
    assert cp.offer_weight('Kinnan, Bonder Prodigy') == 0.3
    assert cp.offer_weight('Someone Unscored') == 1.0


def test_poor_fit_commanders_turn_up_far_less_often(monkeypatch):
    from api import commanders as gen

    rows = [{'name': f'C{i}', 'rank': 600, 'salt': 0} for i in range(40)]
    monkeypatch.setattr(gen, 'load_rankings', lambda period='month': rows)
    monkeypatch.setattr(cp, 'offer_weight', lambda name: 0.15 if name in ('C0', 'C1', 'C2', 'C3') else 1.0)

    class Source:
        def scryfall_collection(self, names):
            return [{'name': n, 'legalities': {'commander': 'legal'}, 'color_identity': ['G']} for n in names], []

    hits = 0
    for seed in range(400):
        picked = gen.generate_commanders(Source(), [], rng=random.Random(seed))
        hits += sum(c['name'] in ('C0', 'C1', 'C2', 'C3') for c in picked)
    # 4 of 40 commanders: ~120 of 1200 choices at normal odds; at 0.15x weight far fewer
    assert hits < 45


def test_extra_turn_cards_are_banned_by_default(monkeypatch):
    from api import special_rounds
    from api.draft_engine import DraftEngine as Engine
    assert normalize_settings({})['noExtraTurns'] is True
    assert normalize_settings({'noExtraTurns': False})['noExtraTurns'] is False
    engine = Engine(MemoryStore(), source=FakeRecs(), pool_builder=fake_pool_builder, power_lookup=lambda s: None)
    banned = {f'cmd0-spell-{i}' for i in range(0, 60)}
    monkeypatch.setattr(special_rounds, 'extra_turn_names', lambda: banned)
    for flag, expect_banned in ((True, False), (False, True)):
        meta = engine.create_draft(players(1), {'noExtraTurns': flag, 'specialRounds': False, 'spellRounds': 30})
        offered = {c['name'] for r in range(10) for c in engine.ensure_offers(meta, 'p0', r)}
        assert bool(offered & banned) is expect_banned
