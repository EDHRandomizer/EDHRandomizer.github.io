"""
Card roles and deck "essentials" targets.

The four essentials (agreed list):
  ramp      - "Early Ramp": lasting mana costing 3 or less (it has to come down before your big turns), or 4 or
              less for commanders whose decks run a high curve (role "ramp4" until then): rocks, dorks, lands put onto the battlefield, extra land
              drops, cost reducers (tribal/type ones too), mana doublers, land auras, sac-for-mana altars,
              triggered or attack-based Treasure, lands that tap for extra. Not one-shot mana (rituals,
              Lotus Petal, 1-2 Treasures once), not lands put into your hand, not land theft, not ramping
              an opponent, not cards that only make mana after flipping into a land (Matzalantli, Ojer gods).
  advantage - net card advantage, any cost: real draw (2+ cards or repeatable), draw engines (also
              conditional/tribal ones), impulse draw, wheels and symmetric draw, sac-to-draw spells.
              Not cantrips (Opt), loot/rummage, pick-one selection (Impulse), a one-time single draw
              (Elvish Visionary), returning cards to hand (Eternal Witness), lands with a draw ability
              (War Room), or rocks that sacrifice themselves to draw (Mind Stone, Hedron Archive).
  removal   - costing 6 or less, YOU choose a specific permanent (one that can be a creature, artifact,
              enchantment or any permanent) and deal with it lastingly: destroy, exile, damage (2+),
              -X/-X, bite/fight, bounce, tuck, permanent theft, Pacifism-style auras, ETB removal on
              creatures, channel lands, and edicts that hit the biggest thing (Crackling Doom). Not other
              edicts, symmetric sacrifice, temporary theft, 1-damage pings, discard, or player/planeswalker-
              only burn (Boros Charm).
  wipe      - board wipes (including one-sided wipes and mass bounce).
Counterspells deliberately don't count toward any essential.

Roles are derived from Scryfall oracle tags (community "Tagger" data) plus a few oracle-text
rules for known blind spots; see classify_roles(). The data file api/data/card_roles.json is
built by scripts/build_card_roles.py and refreshed weekly by GitHub Actions.

Targets per 99 non-commander cards follow the common Commander template (~8 Early Ramp,
~10 card advantage, ~10 removal, ~3 wipes). When EDHREC's average deck for the commander is
available its own counts are used instead (clamped), then scaled to the draft's deck size.
"""

import json
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Set

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'card_roles.json')
_ROLES: Optional[Dict[str, str]] = None

# 'slowramp' (S): ramp that comes online late (firebending, tapped Treasure, crimes) — still ramp, but it won't
# get you to your commander a turn early, so it's never boosted or flagged as curving into it.
LETTER_TO_ROLE = {'R': 'ramp', '4': 'ramp4', 'A': 'advantage', 'X': 'removal', 'W': 'wipe', 'S': 'slowramp'}
ROLE_TO_LETTER = {v: k for k, v in LETTER_TO_ROLE.items()}

# Essentials shown to players: key -> (label, generic count per 99 cards)
CARD_ADVANTAGE_BONUS = 1      # most players run too little draw: every deck's target gets +1
RAMP_MAX_CMC = 3              # "Early Ramp": 4+ mana rocks and Explosive Vegetation come too late to get ahead...
HIGH_CURVE_RAMP_MAX_CMC = 4   # ...unless the commander's deck is top-heavy: then 4-mana ramp ("ramp4") still gets ahead
HIGH_CURVE_MV = 3.6           # average deck's average mana value (nonland, no X spells) that counts as a high curve
REMOVAL_MAX_CMC = 6
# Cards the rules get wrong, by name: the roles they really have ('' = none).
OVERRIDES = {
    'Aetherflux Reservoir': '',          # "Pay 50 life: 50 damage" is a win condition, not removal
}

ESSENTIALS = {
    'ramp': ('Early Ramp', 8.0),        # ~80% of a typical deck's ~10 ramp costs 3 or less
    'advantage': ('Card advantage', 10.0),
    'removal': ('Removal', 10.0),
    'wipe': ('Board wipes', 3.0),
}

# Typical non-land mana curve per 99 cards (EDHREC averages: ~16 two-drops, ~15 three-drops,
# mode at 2, ~6-7 cards at 6+). Buckets: 0,1,2,3,4,5,6,7+.
GENERIC_CURVE_99 = [1.0, 8.0, 16.0, 15.0, 10.0, 6.0, 3.5, 2.5]

# Scryfall oracle tags each rule looks at (fetched by scripts/build_card_roles.py).
SOURCE_TAGS = ['ramp', 'ritual', 'draw', 'card-advantage', 'impulse-draw', 'wheel', 'regrowth',
               'cantrip', 'loot', 'rummage', 'tutor', 'spot-removal', 'board-wipe', 'theft', 'cost-reducer', 'edict']
REMOVAL_GATE = {'spot-removal', 'theft', 'edict'}   # candidates; the text rules below decide
# Edicts only count when the victim is the biggest thing they have (the opponent can't feed it a token).
_BIGGEST_EDICT = re.compile(r'sacrifices? [^.]*\b(greatest|highest) (mana value|power|toughness)', re.I)

_OPPONENT_RAMP = re.compile(r"(its controller|that player|that creature's controller|target opponent) (may )?search(es)? (their|his or her) library", re.I)
_SEARCH_LAND = re.compile(r'search your library for [^.]*\b(lands?|basic|forest|plains|island|swamp|mountain|wastes)\b', re.I)
_PUT_LAND = re.compile(r'put [^.]*\bland cards?\b[^.]*onto the battlefield|play an additional land|play two additional lands'
                       r'|reveal (?:an?|two|three) (?:basic )?land cards?\. put (?:that card|those cards|it|them) onto the battlefield',
                       re.I)   # The Regalia: "...until you reveal a land card. Put that card onto the battlefield"
_SELF_CYCLE = re.compile(r'sacrifice (this artifact|this creature|this enchantment|[^:,]{2,40}): draw a card', re.I)
# One-shot spells that net exactly one card in hand (selection or tutoring), e.g. Impulse,
# Anticipate, Demonic Consultation: card-neutral, so not card advantage.
_PICK_ONE = re.compile(r'put (one|a card) of (them|those cards) into your hand|put that card into your hand', re.I)
_DRAW_THEN_TOP = re.compile(r"draw a card, then put [^.]* on top of its owner's library", re.I)
_SMALL_TREASURE = re.compile(r'create (a|an|one|two) (tapped )?treasure', re.I)
_OTHER_MANA = re.compile(r'\badds? (an additional |one additional )?(\{|one mana|two mana|three mana|x mana|an amount|mana)', re.I)
_COUNTERSPELL = re.compile(r'\bcounter target\b', re.I)
_ACTIVATED = re.compile(r'^[^:"]*\{[^}]+\}[^:"]*:')


# Attack and combat-damage ramp does curve into the commander when the mana is still there in your second main
# phase: an untapped Treasure (Captain Lannery Storm, Ragavan) or mana kept until end of turn (Brazen Collector).
# It doesn't when the mana is gone after combat (firebending) or the Treasure enters tapped (Ognis), and Treasure
# from crimes or tapping other creatures (the Magdas) needs creatures or spare mana you don't have early.
_LATE_TREASURE_TRIGGER = re.compile(r'commit a crime|becomes? tapped', re.I)
_COMBAT_ONLY_MANA = re.compile(r'firebending|until end of combat', re.I)
_ATTACK_TRIGGER = re.compile(r'\battacks?\b|combat damage', re.I)


def _slow_line(line: str) -> bool:
    """One ability whose mana can't help cast a spell in your main phase this turn."""
    if _COMBAT_ONLY_MANA.search(line):
        return True
    if re.search(r'create[^.]*treasure', line, re.I):
        return bool(_LATE_TREASURE_TRIGGER.search(line)) or bool(
            _ATTACK_TRIGGER.search(line) and re.search(r'tapped treasure', line, re.I))
    return False


def late_treasure_only(oracle: str) -> bool:
    """True if all of a card's mana is slow ramp (see above): ramp, but it won't get you to your commander a
    turn early ('slowramp')."""
    text = re.sub(r'\([^)]*\)', '', oracle or '')
    slow = fast = False
    for line in text.split('\n'):
        makes = _OTHER_MANA.search(line) or re.search(r'create[^.]*treasure', line, re.I) \
            or _SEARCH_LAND.search(line) or _PUT_LAND.search(line) or _COMBAT_ONLY_MANA.search(line)
        if not makes:
            continue
        if _slow_line(line):
            slow = True
        else:
            fast = True
    return slow and not fast


def one_time_treasure_only(oracle: str) -> bool:
    """True if a card's only ramp is making 1-2 Treasures once (ETB, death, a chapter, a mode).

    Recurring Treasure makers (whenever / at the beginning / tap abilities / granted abilities)
    and cards with another mana source or land ramp are real ramp.
    """
    text = re.sub(r'\([^)]*\)', '', oracle or '')          # drop reminder text
    if 'treasure' not in text.lower():
        return False
    if _OTHER_MANA.search(text) or _SEARCH_LAND.search(text) or _PUT_LAND.search(text):
        return False
    for ability in text.split('\n'):
        a = ability.strip()
        if 'treasure' not in a.lower():
            continue
        if re.search(r'\b(whenever|at the beginning|if you would create)\b', a, re.I) or _ACTIVATED.search(a) or 'have "' in a.lower():
            return False
    return bool(_SMALL_TREASURE.search(text))


# Lands that end up on the battlefield (Cultivate, Wood Elves, Wayfarer's Bauble) - not into your hand.
_LAND_WORDS = r'\b(lands?|forests?|plains|islands?|swamps?|mountains?|wastes|gates?|deserts?)\b'
_LAND_SEARCH = re.compile(r'search your library for [^.]*' + _LAND_WORDS, re.I)
_ONTO_BATTLEFIELD = re.compile(r"onto the battlefield(?! (tapped )?under (an|target|that) opponent)", re.I)
_LAND_TOKEN = re.compile(r'create [^.]*\bland tokens?\b', re.I)
_UNTAP_LAND = re.compile(r'\{T\}: untap target ' + _LAND_WORDS, re.I)       # Arbor Elf, Voyaging Satyr


def lands_onto_battlefield(text: str) -> bool:
    """Lands you get onto the battlefield (Cultivate, Wood Elves, Wayfarer's Bauble, land tokens) - not into your hand."""
    for ability in text.split('\n'):
        if _LAND_SEARCH.search(ability) and _ONTO_BATTLEFIELD.search(ability):
            return True
        if re.search(r'land card, (you may )?put it onto the battlefield', ability, re.I) or _LAND_TOKEN.search(ability):
            return True
    return bool(_UNTAP_LAND.search(text))
_SELF_SAC = re.compile(r'sacrifice (~|this (artifact|creature|enchantment|permanent|land))', re.I)
_COST_REDUCER = re.compile(r'\b(spells|abilities)\b[^.]*\bcosts? \{[\dx]+\} less', re.I)
_GAIN_CONTROL = re.compile(r'gain control of', re.I)
_UNTIL_EOT = re.compile(r'until (end of turn|your next turn)', re.I)

# Removal: a target the player picks, followed by something that deals with it.
_TARGET = re.compile(r"target (?:[\w'-]+,? (?:or |and/or )?){0,5}?"
                     r"(creature|permanent|artifact|enchantment|planeswalker|battle)s?\b(?! cards?)(?! spells?)(?! you (?:control|own))", re.I)
# (land destruction - "destroy target land" - is deliberately not removal)
_ANY_TARGET = re.compile(r'\bany (?:other )?target\b|\btargets\b', re.I)
_REMOVAL_VERB = re.compile(r"\b(destroy|exile|gets? [+-][\dx]+/-[\dx]+|fights?|shuffles? [^.]*into (its|their|his or her) (owner'?s'? )?library|"
                           r"(top|bottom) of (its|their|his or her) (owner'?s'? )?library|to (its|their) owner'?s'? hand|"
                           r"gain control of|deals? [^.]*damage|"
                           # Multiply by Zero (shrunk to 0 toughness), Blight Rot (two or more -1/-1 counters)
                           r"base power and toughness 0/0|"
                           r"put (?:two|three|four|five|six|seven|eight|nine|ten|x|that many) -1/-1 counters)\b", re.I)
_DAMAGE_AMOUNT = re.compile(r'deals? (\d+) damage', re.I)
_REMOVAL_AURA = re.compile(r"enchanted (creature|permanent|artifact|planeswalker)[^.]*(can't attack|can't block|loses all abilities|"
                           r"doesn't untap|is an? )|you control enchanted", re.I)


def _self_ref(text: str, name: str) -> str:
    """Replace the card's own name with ~ so rules can recognise "Sacrifice ~:"."""
    if not name:
        return text
    for n in sorted({name, name.split(' // ')[0], name.split(',')[0]}, key=len, reverse=True):
        if n:
            text = text.replace(n, '~')
    return text


def lasting_ramp(tags: Set[str], text: str, type_line: str) -> bool:
    """Ramp that stays: see the module docstring for what counts."""
    one_shot = any(t in type_line for t in ('Instant', 'Sorcery'))
    lands_down = lands_onto_battlefield(text) or bool(_PUT_LAND.search(text))
    if 'cost-reducer' in tags and _COST_REDUCER.search(text) and not one_shot:
        return True
    if 'ramp' not in tags or 'ritual' in tags or _OPPONENT_RAMP.search(text):
        return False
    if one_shot:
        return lands_down                      # Cultivate yes; Lay of the Land, Dark Ritual no
    if lands_down:
        return True
    if not _OTHER_MANA.search(text):
        # No mana of its own and no lands onto the battlefield: land-to-hand (Traveler's Amulet)
        # or land theft (Tergrid). Mana doublers and Treasure makers are handled below.
        return bool(re.search(r'treasure|twice as much|additional (one )?mana|that much mana|additional land', text, re.I)) \
            and not one_time_treasure_only(text) and not ('theft' in tags and 'treasure' not in text.lower())
    # One-shot mana artifacts: every mana ability sacrifices the card itself (Lotus Petal).
    # Costs of its mana abilities ("{T}, Sacrifice this artifact: Add ..."). If every one sacrifices
    # the card itself, it's one-shot mana.
    costs = re.findall(r'([^\n.:"]*):\s*adds?\b', text, re.I)
    if costs and 'treasure' not in text.lower() and all(_SELF_SAC.search(c) for c in costs):
        return False
    return not one_time_treasure_only(text)


def is_removal(tags: Set[str], text: str, type_line: str) -> bool:
    """You pick a permanent and deal with it lastingly (see the module docstring)."""
    if not tags & REMOVAL_GATE:
        return False
    if 'Aura' in type_line and _REMOVAL_AURA.search(text):
        return True                                            # Pacifism, Control Magic, Darksteel Mutation
    if _BIGGEST_EDICT.search(text) and not re.search(r'\byou sacrifice\b', text, re.I):
        return True                                            # Crackling Doom, Soul Shatter
    text = re.sub(r'\[[^\]]*\] ?', '', text)  # cleave, judged as cleaved: "Destroy target [attacking] creature."
    for sentence in re.sub(r'\([^)]*\)', '', text).split('\n'):      # judge each ability as a whole
        if not (_TARGET.search(sentence) or _ANY_TARGET.search(sentence)):
            continue
        hits = [m.group(1).lower() for m in _TARGET.finditer(sentence)]
        if hits and not _ANY_TARGET.search(sentence) and all(h.startswith(('planeswalker', 'battle')) for h in hits):
            continue                                           # Boros Charm: player or planeswalker only
        verb = _REMOVAL_VERB.search(sentence)
        if not verb:
            continue                                           # tap / "doesn't untap" effects
        if _GAIN_CONTROL.search(sentence) and _UNTIL_EOT.search(sentence):
            continue                                           # Act of Treason
        amounts = [int(a) for a in _DAMAGE_AMOUNT.findall(sentence)]
        if 'damage' in verb.group(0).lower() and amounts and max(amounts) < 2 and \
                not re.search(r'destroy|exile|-[\dx]+/-[\dx]+|fight|owner', sentence, re.I):
            continue                                           # Goblin Bombardment's 1-damage pings
        return True
    return False


_ONE_TIME = re.compile(r'^\s*(when|as) ', re.I)
# Anything but lands coming onto the battlefield (cascade, Animal Magnetism) is still card advantage.
_NONLAND_CARDS = re.compile(r'\b(creature|nonland|artifact|enchantment|instant|sorcery|permanent|planeswalker|saga)'
                            r'( and/or [a-z]+)? cards?\b', re.I)
# Text showing cards actually gained: drawn, put into your hand, or playable from exile / the library.
_CARDS_GAINED = re.compile(r"\bdraws?\b|into (your|its owner's|their owner's) hands?|you may (play|cast)|"
                           r"(play|cast) (it|them|that card|those cards|cards exiled)|may play lands and cast", re.I)


def _only_self_sac_draw(text: str) -> bool:
    """Every draw ability sacrifices the card itself (Mind Stone, Commander's Sphere, Hedron Archive)."""
    lines = [l for l in text.split('\n') if re.search(r'\bdraws? ', l, re.I)]
    return bool(lines) and all(':' in l and _SELF_SAC.search(l.split(':')[0]) for l in lines)


def _single_draw_once(text: str) -> bool:
    """The card's only draw is one card, once (Elvish Visionary: "When this enters, draw a card")."""
    lines = [l for l in re.sub(r'\([^)]*\)', '', text).split('\n') if re.search(r'\bdraws? ', l, re.I)]
    return len(lines) == 1 and bool(_ONE_TIME.search(lines[0])) and bool(re.search(r'\bdraws? a card\b', lines[0], re.I)) \
        and len(re.findall(r'\bdraws? ', lines[0], re.I)) == 1


def classify_roles(tags: Set[str], oracle: str = '', type_line: str = '', name: str = '',
                   cmc: Optional[float] = None) -> List[str]:
    """Roles for one card from its Scryfall oracle tags and oracle text (pure; unit-tested)."""
    if name in OVERRIDES or name.split(' // ')[0] in OVERRIDES:
        letters = OVERRIDES.get(name, OVERRIDES.get(name.split(' // ')[0], ''))
        return [LETTER_TO_ROLE[ch] for ch in letters]
    roles: List[str] = []
    text = _self_ref(oracle or '', name)
    front = text.split(' // ')[0]          # double-faced cards: the front is what you cast
    one_shot = any(t in type_line for t in ('Instant', 'Sorcery'))
    is_land = 'Land' in type_line
    cost = cmc if cmc is not None else 0

    # Ramp judged on the front face: a back face that's a land (Matzalantli, Ojer gods) is too hard to reach.
    if lasting_ramp(tags, front, type_line):
        if is_land or cost <= RAMP_MAX_CMC:
            roles.append('ramp')
        elif cost <= HIGH_CURVE_RAMP_MAX_CMC:
            roles.append('ramp4')          # Early Ramp only for high-curve commanders (see promote_late_ramp)
        if late_treasure_only(front) and roles and roles[-1] in ('ramp', 'ramp4'):
            roles.append('slowramp')       # Magda: ramp, but not into your commander

    # Card advantage: net cards gained. Counterspells never count, even ones that draw (Arcane Denial).
    gains = set() if _COUNTERSPELL.search(text) else tags & {'draw', 'card-advantage', 'impulse-draw', 'wheel'}
    neutral = tags & {'cantrip', 'loot', 'rummage', 'tutor'}
    # Returning cards to hand (Eternal Witness, Bala Ged Recovery) isn't card advantage here: it must draw,
    # exile-and-play, or wheel.
    regrowth_only = 'regrowth' in tags and not re.search(r'\bdraws? ', text, re.I) \
        and 'library' not in text.lower() and not tags & {'impulse-draw', 'wheel'}
    # Ramp the tagger also calls "card-advantage" because lands come off the library straight onto the
    # battlefield (U.S.S. Voyager, Animist's Awakening): that's ramp, not cards, unless it also draws or
    # puts cards in hand. Creatures or spells put onto the battlefield (cascade) still count.
    lands_only = (tags & {'draw', 'card-advantage', 'impulse-draw', 'wheel'} == {'card-advantage'}
                  and 'ramp' in tags and bool(_PUT_LAND.search(text)) and not _CARDS_GAINED.search(text)
                  and not _NONLAND_CARDS.search(text))
    no_advantage = is_land or regrowth_only or lands_only or _only_self_sac_draw(text) or _single_draw_once(text)
    if no_advantage:
        gains = set()
    if gains and not neutral and 'ritual' not in tags:
        draws = len(re.findall(r'\bdraws? ', text, re.I))
        nets_cards = tags & {'impulse-draw', 'wheel'}
        self_cycle = 'ramp' in tags and _SELF_CYCLE.search(text) and draws <= 1
        pick_one = one_shot and _PICK_ONE.search(text) and draws == 0 and not nets_cards
        # One-shot spell whose only gain is a single "draw a card" (e.g. Portent): a delayed cantrip.
        single_draw = one_shot and draws == 1 and re.search(r'\bdraws? a card\b', text, re.I) and not nets_cards
        top_of_library = _DRAW_THEN_TOP.search(text)   # Sensei's Divining Top: draws, then goes back
        if not (self_cycle or pick_one or single_draw or top_of_library):
            roles.append('advantage')
    elif tags & {'impulse-draw', 'wheel'} and not no_advantage and not tags & {'loot', 'rummage', 'tutor'} \
            and not _COUNTERSPELL.search(text):
        roles.append('advantage')   # e.g. a cantrip that is also impulse draw still nets cards

    if is_removal(tags, text, type_line) and (is_land or cost <= REMOVAL_MAX_CMC):
        roles.append('removal')
    if 'board-wipe' in tags:
        roles.append('wipe')
    return roles


def _load() -> Dict[str, str]:
    global _ROLES
    if _ROLES is None:
        try:
            with open(_PATH, encoding='utf-8') as f:
                _ROLES = json.load(f).get('cards', {})
        except (OSError, ValueError) as e:
            print(f'[roles] could not load {_PATH}: {e}')
            _ROLES = {}
    return _ROLES


def roles_for(name: str) -> List[str]:
    table = _load()
    letters = table.get(name) or table.get(name.split(' // ')[0]) or ''
    return [LETTER_TO_ROLE[ch] for ch in letters if ch in LETTER_TO_ROLE]


def essential_counts(cards: Iterable[Dict[str, Any]], ramp_max_cmc: int = RAMP_MAX_CMC) -> Dict[str, int]:
    counts = {k: 0 for k in ESSENTIALS}
    for c in cards:
        if c.get('type') == 'Land':
            continue   # mana-producing lands are tagged "ramp" but aren't ramp pieces
        roles = set(c.get('roles') or [])
        if ramp_max_cmc >= HIGH_CURVE_RAMP_MAX_CMC and 'ramp4' in roles:
            roles.add('ramp')
        for role in roles:
            if role in counts:
                counts[role] += 1
    return counts


def ramp_max_cmc_for(average_mana_value: Optional[float]) -> int:
    """Highest mana value that counts as Early Ramp for a deck with this average curve."""
    return HIGH_CURVE_RAMP_MAX_CMC if (average_mana_value or 0) >= HIGH_CURVE_MV else RAMP_MAX_CMC


def promote_late_ramp(cards: Iterable[Dict[str, Any]], ramp_max_cmc: int) -> None:
    """For a high-curve commander, its 4-mana ramp is Early Ramp: "ramp4" becomes "ramp" on these cards."""
    if ramp_max_cmc < HIGH_CURVE_RAMP_MAX_CMC:
        return
    for c in cards:
        roles = c.get('roles') or []
        if 'ramp4' in roles:
            c['roles'] = ['ramp' if r == 'ramp4' else r for r in roles]


def is_x_spell(card: Dict[str, Any]) -> bool:
    """X spells' printed mana value says nothing about when they're cast: keep them off the curve."""
    return '{X}' in (card.get('manaCost') or '').split('//')[0].upper()


def curve_buckets(cards: Iterable[Dict[str, Any]]) -> List[float]:
    buckets = [0.0] * 8
    for c in cards:
        if c.get('type') == 'Land' or is_x_spell(c) or c.get('offCurve'):
            continue
        buckets[min(7, int(c.get('cmc') or 0))] += 1
    return buckets


def compute_targets(deck_size: int, average_deck: Optional[List[Dict[str, Any]]],
                    average_deck_size: Optional[int] = None) -> Dict[str, Any]:
    """Essentials and curve targets for a deck of `deck_size` (commander included).

    `average_deck` holds the average deck's cards we have data for (basic lands may be
    missing); `average_deck_size` is its full card count, used to normalise to 99 cards.
    """
    scale = (deck_size - 1) / 99.0
    avg_cards = [c for c in (average_deck or []) if c]
    has_avg = len(avg_cards) >= 30
    avg_norm = 99.0 / max(average_deck_size or len(avg_cards), 1)

    if has_avg:
        curve99 = [n * avg_norm for n in curve_buckets(avg_cards)]
        curve_source = 'commander'
    else:
        curve99 = list(GENERIC_CURVE_99)
        curve_source = 'generic'
    spells = sum(curve99) or 1
    avg_mv = sum(i * n for i, n in enumerate(curve99)) / spells
    ramp_max = ramp_max_cmc_for(avg_mv)
    avg_counts = essential_counts(avg_cards, ramp_max) if has_avg else None

    essentials = {}
    for key, (label, generic) in ESSENTIALS.items():
        per99 = generic
        source = 'generic'
        commander_per99 = None
        if avg_counts is not None:
            commander_per99 = avg_counts[key] * avg_norm
            per99 = min(max(commander_per99, generic * 0.5), generic * 1.6)
            source = 'commander'
        essentials[key] = {
            'label': label,
            'target': max(1, int(round(per99 * scale))) + (CARD_ADVANTAGE_BONUS if key == 'advantage' else 0),
            'per99': round(per99, 1),
            'commanderPer99': round(commander_per99, 1) if commander_per99 is not None else None,
            'genericPer99': generic,
            'source': source,
        }

    curve = [round(n * scale, 1) for n in curve99]
    return {
        'essentials': essentials,
        'curve': curve,
        'curveSource': curve_source,
        'averageManaValue': round(avg_mv, 2),
        'rampMaxCmc': ramp_max,
        'deckSize': deck_size,
    }
