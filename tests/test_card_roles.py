"""
Deck-essentials classification: the agreed rules, checked against real cards.

Essentials: ramp, card advantage, removal, board wipes. Counterspells count toward nothing.
Card advantage = net cards gained (impulse draw, recursion and wheels count; cantrips, loot,
rummage, pick-one selection and tutors don't). Removal includes bounce.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api.card_roles import classify_roles, roles_for  # noqa: E402

EXPECTED = {
    # --- not card advantage: cantrips, loot/rummage, selection, tutors, counterspells
    'Opt': [], 'Brainstorm': [], 'Ponder': [], 'Preordain': [], 'Consider': [],
    'Faithless Looting': [], 'Thrill of Possibility': [], 'Tormenting Voice': [], 'Merfolk Looter': [],
    'Frantic Search': [], 'Chart a Course': [], 'Impulse': [], 'Anticipate': [],
    'Demonic Tutor': [], 'Demonic Consultation': [], "Sensei's Divining Top": [], 'Portent': [],
    'Serum Visions': [], 'Think Twice': [], 'Peek': [],
    'Counterspell': [], 'Negate': [], 'Swan Song': [], 'Fierce Guardianship': [],
    # --- card advantage
    "Night's Whisper": ['advantage'], 'Sign in Blood': ['advantage'], 'Read the Bones': ['advantage'],
    'Harmonize': ['advantage'], 'Fact or Fiction': ['advantage'], 'Dig Through Time': ['advantage'],
    'Rhystic Study': ['advantage'], 'Phyrexian Arena': ['advantage'], 'Mystic Remora': ['advantage'],
    'Esper Sentinel': ['advantage'], 'Skullclamp': ['advantage'], 'Beast Whisperer': ['advantage'],
    'Guardian Project': ['advantage'], 'Village Rites': ['advantage'], 'Necropotence': ['advantage'],
    'Dark Confidant': ['advantage'],
    'Winged Words': ['advantage'], 'Faerie Mastermind': ['advantage'], 'Timetwister': ['advantage'],
    'Deadly Dispute': ['advantage'],          # one Treasure is one-shot mana, not ramp
    'Light Up the Stage': ['advantage'], 'Reckless Impulse': ['advantage'], "Jeska's Will": ['advantage'],  # impulse draw
    'Wheel of Fortune': ['advantage'], 'Windfall': ['advantage'],                                          # wheels
    'Eternal Witness': [], 'Archaeomancer': [],                                          # recursion to hand isn't card advantage
    # --- ramp (not rituals, not ramping an opponent)
    'Dark Ritual': [], 'Seething Song': [], 'Path to Exile': ['removal'],
    'Sol Ring': ['ramp'], 'Arcane Signet': ['ramp'], 'Mind Stone': ['ramp'], "Commander's Sphere": ['ramp'],
    'Elvish Mystic': ['ramp'], 'Birds of Paradise': ['ramp'], 'Rampant Growth': ['ramp'], 'Cultivate': ['ramp'],
    "Kodama's Reach": ['ramp'], 'Three Visits': ['ramp'], "Nature's Lore": ['ramp'],
    'Burgeoning': ['ramp'], 'Exploration': ['ramp'], "Wayfarer's Bauble": ['ramp'],
    # Early Ramp: 4-mana ramp only counts for high-curve commanders (ramp4), 5+ never
    'Smothering Tithe': ['ramp4'], 'Thran Dynamo': ['ramp4'], 'Explosive Vegetation': ['ramp4'], 'Gilded Lotus': [],
    # Treasure: recurring makers are ramp, one-time 1-2 Treasures are not
    'Captain Lannery Storm': ['ramp'],                # Treasure when she attacks still curves into the commander
    'Black Market Tycoon': ['ramp'], 'Goldspan Dragon': [],     # (5 mana: not early)
    'Brazen Freebooter': [], 'Corsair Captain': [], 'Common Crook': [],
    # --- removal (bounce counts) and wipes
    'Swords to Plowshares': ['removal'], 'Chaos Warp': ['removal'], 'Beast Within': ['removal'],
    'Unsummon': ['removal'], 'Into the Roil': ['removal'], 'Ravenous Chupacabra': ['removal'],
    'Cyclonic Rift': ['removal', 'wipe'], 'Vandalblast': ['removal', 'wipe'],
    'Blasphemous Act': ['wipe'], 'Wrath of God': ['wipe'], 'Toxic Deluge': ['wipe'], 'Evacuation': ['wipe'],
}


@pytest.mark.parametrize('name,expected', sorted(EXPECTED.items()))
def test_real_card_classification(name, expected):
    assert sorted(roles_for(name)) == sorted(expected)


# ---------- the rules themselves, with synthetic inputs ----------

def test_rituals_and_one_shot_mana_are_not_ramp():
    assert classify_roles({'ramp', 'ritual'}, 'Add {B}{B}{B}.', 'Instant') == []
    assert classify_roles({'ramp'}, 'Create two Treasure tokens.', 'Sorcery') == []


def test_one_shot_land_fetching_is_ramp():
    text = 'Search your library for a basic land card, put it onto the battlefield tapped, then shuffle.'
    assert classify_roles({'ramp'}, text, 'Sorcery') == ['ramp']


def test_ramping_an_opponent_is_not_ramp():
    text = 'Exile target creature. Its controller may search their library for a basic land card.'
    assert classify_roles({'ramp', 'spot-removal'}, text, 'Instant') == ['removal']


def test_cantrips_and_loot_effects_are_not_card_advantage():
    assert classify_roles({'draw', 'cantrip'}, 'Scry 1. Draw a card.', 'Instant') == []
    assert classify_roles({'draw', 'loot'}, 'Draw two cards, then discard two cards.', 'Sorcery') == []
    assert classify_roles({'draw', 'rummage'}, 'As an additional cost, discard a card. Draw two cards.', 'Sorcery') == []


def test_real_draw_is_card_advantage():
    assert classify_roles({'draw'}, 'You draw two cards and you lose 2 life.', 'Sorcery') == ['advantage']


def test_mana_rock_that_only_cycles_itself_is_ramp_not_card_advantage():
    text = '{T}: Add {C}{C}. {1}, {T}, Sacrifice this artifact: Draw a card.'
    assert classify_roles({'ramp', 'draw', 'card-advantage'}, text, 'Artifact') == ['ramp']


def test_pick_one_selection_is_not_card_advantage():
    text = 'Look at the top four cards of your library. Put one of them into your hand and the rest on the bottom.'
    assert classify_roles({'card-advantage'}, text, 'Instant') == []


def test_impulse_draw_recursion_and_wheels_are_card_advantage():
    assert classify_roles({'impulse-draw', 'card-advantage'}, 'Exile the top two cards. You may play them.', 'Sorcery') == ['advantage']
    assert classify_roles({'regrowth', 'card-advantage'}, 'Return target card from your graveyard to your hand.', 'Creature') == []
    assert classify_roles({'wheel', 'draw'}, 'Each player discards their hand, then draws seven cards.', 'Sorcery') == ['advantage']


def test_tutors_and_counterspells_count_toward_nothing():
    assert classify_roles({'tutor', 'card-advantage'}, 'Search your library for a card, put it into your hand.', 'Sorcery') == []
    assert classify_roles({'counterspell'}, 'Counter target spell.', 'Instant') == []


def test_bounce_is_removal_and_wipes_are_wipes():
    assert classify_roles({'spot-removal'}, "Return target nonland permanent to its owner's hand.", 'Instant') == ['removal']
    assert classify_roles({'board-wipe'}, 'Destroy all creatures.', 'Sorcery') == ['wipe']


def test_one_time_treasure_makers_are_not_ramp():
    assert classify_roles({'ramp'}, 'When this creature enters, create a Treasure token.', 'Creature — Pirate') == []
    tithe = "Whenever an opponent draws a card, that player may pay {2}. If the player doesn't, you create a Treasure token."
    assert classify_roles({'ramp'}, tithe, 'Enchantment') == ['ramp']
    assert classify_roles({'ramp'}, '{T}: Create a Treasure token.', 'Creature') == ['ramp']
    assert classify_roles({'ramp'}, 'When this enters, create X Treasure tokens.', 'Creature') == ['ramp']


# ---------- the user's calls (2026-12-01), checked against the built data file ----------

USER_CALLS = {
    'removal': {
        True: ['Pacifism', 'Control Magic', 'Rabid Bite', 'Swords to Plowshares', 'Chaos Warp', 'Bone Shredder', 'Tail Swipe',
               'Spatial Contortion', 'Vanish from Sight', 'Beast Within', 'Lightning Bolt', 'Prey Upon',
               'Generous Gift', 'Path to Exile', 'Murder', 'Unsummon', 'Divine Verdict', 'Pongify',
               'Crackling Doom', 'Soul Shatter'],
        False: ['Boros Charm', 'Aetherflux Reservoir', 'Bogardan Hellkite', 'Tergrid, God of Fright', 'Braids, Cabal Minion', 'Diabolic Edict', 'Fleshbag Marauder', 'Act of Treason',
                'Goblin Bombardment', 'Thoughtseize', 'Icy Manipulator', 'Grave Pact', 'Counterspell', 'Ephemerate',
                'Prodigal Pyromancer', 'Stone Rain', 'Liliana\'s Triumph', "Sheoldred's Edict"],
    },
    'ramp': {
        True: ['Ruby Medallion', 'Exploration', "Wayfarer's Bauble", 'Gilded Goose', 'Sol Ring',
               'Cultivate', "Nature's Lore", 'Arbor Elf',
               'Llanowar Elves', 'Farseek', 'Mind Stone', 'Goblin Warchief', 'Phyrexian Altar'],
        False: ['Smothering Tithe', 'Goldspan Dragon', 'Overlord of the Hauntwoods', 'Vernal Bloom',   # 4+ mana: not early ramp
                'Matzalantli, the Great Door', 'The Great Henge', 'Mana Reflection', 'Tergrid, God of Fright', 'Lay of the Land', 'Lotus Petal', 'Dark Ritual', "Traveler's Amulet", 'Tinder Wall',
                'Deadly Dispute', "Jeska's Will", 'Firebending Student'],
    },
    'advantage': {
        True: ['Sylvan Library', 'Esper Sentinel', "Bolas's Citadel", 'Skullclamp', 'Necropotence', 'Black Market Connections'],
        False: ['Arcane Denial', 'Ledger Shredder', 'Eternal Witness', 'War Room', 'Mind Stone', 'Elvish Visionary'],
    },
}


@pytest.mark.parametrize('role,expected,name', [(r, e, n) for r, d in USER_CALLS.items() for e, names in d.items() for n in names])
def test_agreed_classifications(role, expected, name):
    assert (role in roles_for(name)) is expected, f'{name}: {roles_for(name)}'



def test_x_spells_are_left_out_of_the_curve():
    from api.card_roles import curve_buckets
    cards = [{'type': 'Sorcery', 'cmc': 1, 'manaCost': '{X}{R}'}, {'type': 'Creature', 'cmc': 2, 'manaCost': '{1}{G}'}]
    assert curve_buckets(cards) == [0, 0, 1, 0, 0, 0, 0, 0]


def test_putting_lands_from_the_library_onto_the_battlefield_is_ramp_not_card_advantage():
    voyager = ('When U.S.S. Voyager enters, reveal cards from the top of your library until you reveal two land cards. '
               'Put those land cards onto the battlefield tapped and the rest on the bottom of your library in a random order.')
    assert classify_roles({'card-advantage', 'ramp'}, voyager, 'Legendary Artifact — Spacecraft', 'U.S.S. Voyager, Lone Wanderer', 3) == ['ramp']
    regalia = ('Haste\nWhenever The Regalia attacks, reveal cards from the top of your library until you reveal a land card. '
               'Put that card onto the battlefield tapped and the rest on the bottom of your library in a random order.\nCrew 1')
    assert classify_roles({'card-advantage', 'ramp'}, regalia, 'Legendary Artifact — Vehicle', 'The Regalia', 3) == ['ramp']
    # At its real 4 mana it's Early Ramp only for high-curve commanders, and still not card advantage.
    assert roles_for('U.S.S. Voyager, Lone Wanderer') == ['ramp4']
    # Creatures put onto the battlefield from the library are still free cards.
    magnetism = ('Reveal the top five cards of your library. An opponent chooses a creature card from among them. '
                 'Put that card onto the battlefield and the rest into your graveyard.')
    assert 'advantage' in classify_roles({'card-advantage'}, magnetism, 'Sorcery', 'Animal Magnetism', 6)


def test_ramp_is_early_ramp_three_mana_or_less():
    rock = '{T}: Add {C}{C}.'
    assert classify_roles({'ramp'}, rock, 'Artifact', 'Rock', 3) == ['ramp']
    assert classify_roles({'ramp'}, rock, 'Artifact', 'Rock', 4) == ['ramp4']     # Early Ramp for high curves only
    fetch = 'Search your library for a basic land card, put it onto the battlefield tapped, then shuffle.'
    assert classify_roles({'ramp'}, fetch, 'Sorcery', 'Fetch', 2) == ['ramp']
    assert classify_roles({'ramp'}, fetch, 'Sorcery', 'Fetch', 5) == []
    assert roles_for('Smothering Tithe') == ['ramp4']


def _avg_deck(cmc, n_ramp4=12):
    card = lambda name, c, roles=(): {'name': name, 'type': 'Creature', 'cmc': c, 'manaCost': '{%d}' % c, 'roles': list(roles)}
    return [card(f'r{i}', 4, ['ramp4']) for i in range(n_ramp4)] + [card(f's{i}', cmc) for i in range(62 - n_ramp4)]


def test_high_curve_commanders_count_four_mana_ramp_as_early_ramp():
    from api.card_roles import compute_targets, promote_late_ramp
    high = compute_targets(100, _avg_deck(5), 99)          # average mana value ~4.8
    low = compute_targets(100, _avg_deck(2), 99)
    assert high['rampMaxCmc'] == 4 and low['rampMaxCmc'] == 3
    assert high['essentials']['ramp']['commanderPer99'] == 12
    assert low['essentials']['ramp']['commanderPer99'] == 0
    assert compute_targets(100, None)['rampMaxCmc'] == 3     # generic curve is ~3.1

    cards = [{'name': 'Tithe', 'roles': ['ramp4']}, {'name': 'Rock', 'roles': ['ramp']}]
    promote_late_ramp(cards, 3)
    assert cards[0]['roles'] == ['ramp4']
    promote_late_ramp(cards, 4)
    assert [c['roles'] for c in cards] == [['ramp'], ['ramp']]


def test_treasure_that_needs_combat_tapping_or_a_crime_is_slow_ramp():
    hoardmaster = ('Whenever you commit a crime, create a tapped Treasure token. This ability triggers only once each turn.\n'
                   'Sacrifice three Treasures: Create a 4/4 red Scorpion Dragon creature token with flying and haste.')
    brazen = ('Other Dwarves you control get +1/+0.\nWhenever a Dwarf you control becomes tapped, create a Treasure token.\n'
              'Sacrifice five Treasures: Gain control of target artifact or creature.')
    tithe = "Whenever an opponent draws a card, that player may pay {2}. If the player doesn't, you create a Treasure token."
    assert classify_roles({'ramp', 'treasure'}, hoardmaster, 'Legendary Creature — Human Mercenary', 'Magda, the Hoardmaster', 2) == ['ramp', 'slowramp']
    assert classify_roles({'ramp', 'treasure'}, brazen, 'Legendary Creature — Dwarf Berserker', 'Magda, Brazen Outlaw', 2) == ['ramp', 'slowramp']
    assert classify_roles({'ramp'}, tithe, 'Enchantment', 'Smothering Tithe', 4) == ['ramp4']


def test_slow_ramp_is_mana_you_cant_spend_after_combat():
    from api.card_roles import late_treasure_only
    assert late_treasure_only('Firebending 1 (Whenever this creature attacks, add {R}. This mana lasts until end of combat.)')
    assert late_treasure_only('Whenever this creature deals combat damage to a player, create that many tapped Treasure tokens.')
    assert late_treasure_only('Whenever a Dwarf you control becomes tapped, create a Treasure token.')
    # Attack mana that stays, and untapped attack Treasure, do curve into the commander
    assert not late_treasure_only("Whenever this creature attacks, add {R}. Until end of turn, you don't lose this mana as steps and phases end.")
    assert not late_treasure_only('Whenever Captain Lannery Storm attacks, create a Treasure token.')
    assert not late_treasure_only('Firebending 2\n{T}: Add {R}.')


def test_shrinking_to_zero_and_minus_counters_are_removal():
    from api.card_roles import is_removal
    gate = {'spot-removal'}
    assert is_removal(gate, 'Target creature has base power and toughness 0/0 until end of turn.', 'Instant')   # Multiply by Zero
    assert is_removal(gate, 'Put four -1/-1 counters on target creature.', 'Instant')                          # Blight Rot
    assert is_removal(gate, 'Destroy target [attacking] creature.', 'Instant')                                 # cleave
    assert not is_removal(gate, 'Put a -1/-1 counter on target creature.\nDraw a card.', 'Instant')            # one counter: a ping
    assert not is_removal(gate, 'Target creature has base power and toughness 1/1 until end of turn.', 'Instant')
    assert roles_for('Multiply by Zero') == ['removal']
