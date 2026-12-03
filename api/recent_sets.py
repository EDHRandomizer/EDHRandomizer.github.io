"""
A gentle bias toward the newest Magic releases, for commander choices and draft offers.

Only the RECENT_RELEASES newest releases count (scripts/build_recent_sets.py, rebuilt weekly), and only
cards first printed in them. A card from the release `age` releases back (0 = newest) has its weight
multiplied by

    1 + STRENGTH[level] * DECAY ** age

so at Normal the newest release is x2, the one before x1.45, the third x1.2; at Light x1.5 / x1.23 / x1.1;
at Strong x3 / x1.9 / x1.4. Everything older is untouched (x1).

Commanders from these releases also feel the popularity bell curve only partly (api/commanders.py):
their popularity moves FLATTEN (half) of the way toward the average of all commanders. A big new hit
(The Borg Queen, rank 8) comes up more than the curve alone allows, but still less than a mid-ranked
new commander.
"""

import json
import os
from typing import Dict, Optional

RECENT_RELEASES = 3
DECAY = 0.45
FLATTEN = 0.5    # how far new commanders' popularity moves toward the average (0 = plain curve, 1 = average)
STRENGTH = {'off': 0.0, 'light': 0.5, 'normal': 1.0, 'strong': 2.0}

_AGES: Optional[Dict[str, int]] = None


def release_ages() -> Dict[str, int]:
    """Card name (and front-face name) -> how many releases back it was first printed (0 = newest)."""
    global _AGES
    if _AGES is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'recent_sets.json')
        ages: Dict[str, int] = {}
        try:
            with open(path, encoding='utf-8') as f:
                releases = json.load(f).get('releases', [])[:RECENT_RELEASES]
        except (OSError, ValueError):
            releases = []
        for age, rel in enumerate(releases):
            for name in rel.get('cards', []):
                ages.setdefault(name, age)
                ages.setdefault(name.split(' // ')[0], age)
        _AGES = ages
    return _AGES


def release_age(name: str) -> Optional[int]:
    ages = release_ages()
    age = ages.get(name)
    return age if age is not None else ages.get((name or '').split(' // ')[0])


def multiplier(name: str, level: Optional[str]) -> float:
    """Weight multiplier for a card or commander at a bias level ('off' / 'light' / 'normal' / 'strong')."""
    strength = STRENGTH.get(level or 'off', 0.0)
    if not strength:
        return 1.0
    age = release_age(name)
    return 1.0 if age is None else 1.0 + strength * DECAY ** age
