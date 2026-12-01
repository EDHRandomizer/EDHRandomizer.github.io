"""
Card roles (ramp, draw, removal, counter, wipe) and deck "essentials" targets.

Roles come from api/data/card_roles.json, built from Scryfall oracle tags by
scripts/build_card_roles.py (refreshed weekly by GitHub Actions).

Essentials targets per 99 non-commander cards follow the widely used Commander
template (The Command Zone and most EDHREC guides): ~10 ramp, ~10 card draw,
~10 targeted interaction (removal + counterspells), ~3 board wipes. When EDHREC's
average deck for the commander is available, its own counts are used instead
(clamped so one odd average can't produce silly targets), then scaled to the
draft's deck size.
"""

import json
import os
from typing import Any, Dict, Iterable, List, Optional

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'card_roles.json')
_ROLES: Optional[Dict[str, str]] = None

LETTER_TO_ROLE = {'R': 'ramp', 'D': 'draw', 'X': 'removal', 'C': 'counter', 'W': 'wipe'}

# Essentials shown to players: key -> (label, roles that count, generic count per 99 cards)
ESSENTIALS = {
    'ramp': ('Ramp', ('ramp',), 10.0),
    'draw': ('Card draw', ('draw',), 10.0),
    'interaction': ('Interaction', ('removal', 'counter'), 10.0),
    'wipe': ('Board wipes', ('wipe',), 3.0),
}

# Typical non-land mana curve per 99 cards (EDHREC averages: ~16 two-drops, ~15 three-drops,
# mode at 2, ~6-7 cards at 6+). Buckets: 0,1,2,3,4,5,6,7+.
GENERIC_CURVE_99 = [1.0, 8.0, 16.0, 15.0, 10.0, 6.0, 3.5, 2.5]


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
        roles = set(c.get('roles') or [])
        for key, (_label, wanted, _g) in ESSENTIALS.items():
            if roles.intersection(wanted):
                counts[key] += 1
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
    for key, (label, roles, generic) in ESSENTIALS.items():
        per99 = generic
        source = 'generic'
        commander_per99 = None
        if avg_counts is not None:
            commander_per99 = avg_counts[key] * avg_norm
            per99 = min(max(commander_per99, generic * 0.5), generic * 1.6)
            source = 'commander'
        essentials[key] = {
            'label': label,
            'roles': list(roles),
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
