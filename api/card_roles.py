"""
Card roles and deck "essentials" targets.

The four essentials (agreed list):
  ramp      - lasting mana: rocks, dorks, land ramp. Not one-shot rituals, not cards that ramp an opponent.
  advantage - net card advantage: real draw, impulse draw, wheels, returning cards to hand.
              Not cantrips (Opt), loot/rummage (Faithless Looting) or pick-one selection (Impulse).
  removal   - targeted answers to a permanent (destroy, exile, damage, edict, fight, bounce).
  wipe      - board wipes (including one-sided wipes and mass bounce).
Counterspells deliberately don't count toward any essential.

Roles are derived from Scryfall oracle tags (community "Tagger" data) plus a few oracle-text
rules for known blind spots; see classify_roles(). The data file api/data/card_roles.json is
built by scripts/build_card_roles.py and refreshed weekly by GitHub Actions.

Targets per 99 non-commander cards follow the common Commander template (~10 ramp,
~10 card advantage, ~10 removal, ~3 wipes). When EDHREC's average deck for the commander is
available its own counts are used instead (clamped), then scaled to the draft's deck size.
"""

import json
import os
import re
from typing import Any, Dict, Iterable, List, Optional, Set

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'card_roles.json')
_ROLES: Optional[Dict[str, str]] = None

LETTER_TO_ROLE = {'R': 'ramp', 'A': 'advantage', 'X': 'removal', 'W': 'wipe'}
ROLE_TO_LETTER = {v: k for k, v in LETTER_TO_ROLE.items()}

# Essentials shown to players: key -> (label, generic count per 99 cards)
ESSENTIALS = {
    'ramp': ('Ramp', 10.0),
    'advantage': ('Card advantage', 10.0),
    'removal': ('Removal', 10.0),
    'wipe': ('Board wipes', 3.0),
}

# Typical non-land mana curve per 99 cards (EDHREC averages: ~16 two-drops, ~15 three-drops,
# mode at 2, ~6-7 cards at 6+). Buckets: 0,1,2,3,4,5,6,7+.
GENERIC_CURVE_99 = [1.0, 8.0, 16.0, 15.0, 10.0, 6.0, 3.5, 2.5]

# Scryfall oracle tags each rule looks at (fetched by scripts/build_card_roles.py).
SOURCE_TAGS = ['ramp', 'ritual', 'draw', 'card-advantage', 'impulse-draw', 'wheel', 'regrowth',
               'cantrip', 'loot', 'rummage', 'tutor', 'spot-removal', 'board-wipe']

_OPPONENT_RAMP = re.compile(r"(its controller|that player|that creature's controller|target opponent) (may )?search(es)? (their|his or her) library", re.I)
_SEARCH_LAND = re.compile(r'search your library for [^.]*\b(lands?|basic|forest|plains|island|swamp|mountain|wastes)\b', re.I)
_PUT_LAND = re.compile(r'put [^.]*\bland cards?\b[^.]*onto the battlefield|play an additional land|play two additional lands', re.I)
_SELF_CYCLE = re.compile(r'sacrifice (this artifact|this creature|this enchantment|[^:,]{2,40}): draw a card', re.I)
# One-shot spells that net exactly one card in hand (selection or tutoring), e.g. Impulse,
# Anticipate, Demonic Consultation: card-neutral, so not card advantage.
_PICK_ONE = re.compile(r'put (one|a card) of (them|those cards) into your hand|put that card into your hand', re.I)
_DRAW_THEN_TOP = re.compile(r"draw a card, then put [^.]* on top of its owner's library", re.I)
_SMALL_TREASURE = re.compile(r'create (a|an|one|two) (tapped )?treasure', re.I)
_OTHER_MANA = re.compile(r'\badd (\{|one mana|two mana|three mana|x mana|an amount|mana)', re.I)
_ACTIVATED = re.compile(r'^[^:"]*\{[^}]+\}[^:"]*:')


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


def classify_roles(tags: Set[str], oracle: str = '', type_line: str = '') -> List[str]:
    """Roles for one card from its Scryfall oracle tags and oracle text (pure; unit-tested)."""
    roles: List[str] = []
    text = oracle or ''
    one_shot = any(t in type_line for t in ('Instant', 'Sorcery'))

    # Ramp: lasting mana for you. One-shot spells only count if they get lands.
    if 'ramp' in tags and 'ritual' not in tags and not _OPPONENT_RAMP.search(text):
        if not one_shot or _SEARCH_LAND.search(text) or _PUT_LAND.search(text):
            if not one_time_treasure_only(text):
                roles.append('ramp')

    # Card advantage: net cards gained.
    gains = tags & {'draw', 'card-advantage', 'impulse-draw', 'wheel', 'regrowth'}
    neutral = tags & {'cantrip', 'loot', 'rummage', 'tutor'}
    if gains and not neutral and 'ritual' not in tags:
        draws = len(re.findall(r'\bdraws? ', text, re.I))
        nets_cards = tags & {'impulse-draw', 'regrowth', 'wheel'}
        self_cycle = 'ramp' in tags and _SELF_CYCLE.search(text) and draws <= 1
        pick_one = one_shot and _PICK_ONE.search(text) and draws == 0 and not nets_cards
        # One-shot spell whose only gain is a single "draw a card" (e.g. Portent): a delayed cantrip.
        single_draw = one_shot and draws == 1 and re.search(r'\bdraws? a card\b', text, re.I) and not nets_cards
        top_of_library = _DRAW_THEN_TOP.search(text)   # Sensei's Divining Top: draws, then goes back
        if not (self_cycle or pick_one or single_draw or top_of_library):
            roles.append('advantage')
    elif tags & {'impulse-draw', 'wheel', 'regrowth'} and not tags & {'loot', 'rummage', 'tutor'}:
        roles.append('advantage')   # e.g. a cantrip that is also impulse draw still nets cards

    if 'spot-removal' in tags:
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


def essential_counts(cards: Iterable[Dict[str, Any]]) -> Dict[str, int]:
    counts = {k: 0 for k in ESSENTIALS}
    for c in cards:
        if c.get('type') == 'Land':
            continue   # mana-producing lands are tagged "ramp" but aren't ramp pieces
        for role in set(c.get('roles') or []):
            if role in counts:
                counts[role] += 1
    return counts


def curve_buckets(cards: Iterable[Dict[str, Any]]) -> List[float]:
    buckets = [0.0] * 8
    for c in cards:
        if c.get('type') == 'Land':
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
    avg_counts = essential_counts(avg_cards) if len(avg_cards) >= 30 else None
    avg_norm = 99.0 / max(average_deck_size or len(avg_cards), 1)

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
            'target': max(1, int(round(per99 * scale))),
            'per99': round(per99, 1),
            'commanderPer99': round(commander_per99, 1) if commander_per99 is not None else None,
            'genericPer99': generic,
            'source': source,
        }

    if avg_counts is not None:
        curve99 = [n * avg_norm for n in curve_buckets(avg_cards)]
        curve_source = 'commander'
    else:
        curve99 = list(GENERIC_CURVE_99)
        curve_source = 'generic'
    curve = [round(n * scale, 1) for n in curve99]
    spells = sum(curve99) or 1
    avg_mv = sum(i * n for i, n in enumerate(curve99)) / spells
    return {
        'essentials': essentials,
        'curve': curve,
        'curveSource': curve_source,
        'averageManaValue': round(avg_mv, 2),
        'deckSize': deck_size,
    }
