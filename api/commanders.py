"""
Server-side commander generation for the lobby (authoritative, so a refresh can't re-roll).

Applies every commander-selection perk:
  distributionShift  - popularity: negative = more popular commanders
  saltMode 'salty'   - only commanders from the salty pool
  commanderQuantity  - extra commander choices (base 3)
  colorFilterMode    - 'exclude' / 'include' / 'exact' with the player's chosen colors
Color identity and legality are verified with Scryfall (the rankings CSV only has colors for the
top 100), so color perks work across all ranks.
"""

import csv
import math
import os
import random
from typing import Any, Dict, List, Optional

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CSV_BY_PERIOD = {'week': 'top_commanders_week.csv', 'month': 'top_commanders_month.csv', '2year': 'top_commanders_2year.csv'}
# Where the popularity curve centres (lower rank = more popular); the same for every period.
PERIOD_CENTER = {'week': 600, 'month': 600, '2year': 600}
DEFAULT_PERIOD = 'month'
BASE_CHOICES = 3
BASE_CENTER = PERIOD_CENTER['month']
MAX_RANK = 1400
SALTY_THRESHOLD = 1.0    # EDHREC salt score (only known for the top ~100)
COLORS = ['W', 'U', 'B', 'R', 'G']

# Cards that do nothing in a 100-card draft deck: never rolled as commanders, never offered as picks
# (api/draft_engine.card_allowed). Whtz needs a 200-card library.
NOT_FOR_DRAFT = {'Whtz, the Bibliophile'}

_ROWS: Dict[str, List[Dict[str, Any]]] = {}


def load_rankings(period: str = 'month') -> List[Dict[str, Any]]:
    if period not in _ROWS:
        rows = []
        path = os.path.join(ROOT, 'docs', 'data', CSV_BY_PERIOD[period])
        with open(path, encoding='utf-8') as f:
            for r in csv.DictReader(f):
                if not r.get('Rank', '').isdigit() or ' // ' in r.get('Name', '') or r.get('Name') in NOT_FOR_DRAFT:
                    continue   # partners and NOT_FOR_DRAFT are excluded
                try:
                    salt = float(r.get('Salt') or 0)
                except ValueError:
                    salt = 0.0
                rows.append({'name': r['Name'], 'rank': int(r['Rank']), 'salt': salt})
        _ROWS[period] = rows
    return _ROWS[period]


def combine_effects(perks: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Merge a player's commander-selection perk effects."""
    eff = {'distributionShift': 0, 'commanderQuantity': 0, 'saltMode': None, 'colorFilterMode': None, 'colorFilterCount': None}
    for p in perks or []:
        e = p.get('effects') or {}
        eff['distributionShift'] += int(e.get('distributionShift') or 0)
        eff['commanderQuantity'] += int(e.get('commanderQuantity') or 0)
        if e.get('saltMode'):
            eff['saltMode'] = e['saltMode']
        if e.get('colorFilterMode') and not eff['colorFilterMode']:
            eff['colorFilterMode'] = e['colorFilterMode']
            eff['colorFilterCount'] = e.get('colorFilterCount')
    return eff


def validate_colors(effects: Dict[str, Any], colors: Optional[List[str]]) -> List[str]:
    """The player's color choice for a color-filter perk (raises ValueError if it doesn't fit)."""
    mode = effects.get('colorFilterMode')
    if not mode:
        return []
    chosen = sorted({c for c in (colors or []) if c in COLORS}, key=COLORS.index)
    count = effects.get('colorFilterCount')
    if count and len(chosen) != int(count):
        raise ValueError(f'Choose exactly {count} color{"s" if int(count) != 1 else ""}')
    if mode != 'exact' and not chosen:
        raise ValueError('Choose a color first')
    return chosen


def color_ok(identity: List[str], mode: Optional[str], chosen: List[str]) -> bool:
    ci = set(identity)
    if mode == 'exclude':
        return not ci & set(chosen)
    if mode == 'include':
        return set(chosen) <= ci
    if mode == 'exact':
        return ci == set(chosen)
    return True


def generate_commanders(source, perks: List[Dict[str, Any]], colors: Optional[List[str]] = None,
                        rng: Optional[random.Random] = None, exclude: Optional[set] = None,
                        period: str = DEFAULT_PERIOD, fit: bool = True, curve: bool = True,
                        new_bias: str = 'off') -> List[Dict[str, Any]]:
    """Commander choices for one player, honouring their perks. `fit`: offer counterspell / combo commanders
    less often; `curve`: center choices on mid-popularity commanders (off: every rank up to MAX_RANK alike);
    `new_bias`: favor commanders from the newest releases (api/recent_sets.py: off / light / normal / strong)."""
    rng = rng or random.Random()
    eff = combine_effects(perks)
    chosen = validate_colors(eff, colors)
    quantity = BASE_CHOICES + eff['commanderQuantity']
    period = period if period in CSV_BY_PERIOD else DEFAULT_PERIOD
    rows = [r for r in load_rankings(period) if r['rank'] <= MAX_RANK and r['name'] not in (exclude or set())]
    salty = eff['saltMode'] == 'salty'
    center = PERIOD_CENTER[period] + eff['distributionShift']
    width = 300

    from api.commander_power import offer_weight
    from api import recent_sets

    def popularity(rank):
        return math.exp(-((rank - center) ** 2) / (2 * width ** 2)) + 1e-6 if curve else 1.0

    # New-release commanders feel the bell curve only partly: their popularity is moved FLATTEN of the way
    # toward the average, so a big new hit (far off the curve) shows up more, but still less than a
    # mid-ranked new commander (then the new-release multiplier on top).
    average = sum(popularity(r['rank']) for r in rows) / max(1, len(rows))
    biased = recent_sets.STRENGTH.get(new_bias, 0) > 0

    def weight(r):
        # Popularity bell curve x draft fit (counterspell and combo commanders turn up less; api/commander_power.py)
        # x new-release bias
        pop = popularity(r['rank'])
        if biased and recent_sets.release_age(r['name']) is not None:
            pop += recent_sets.FLATTEN * (average - pop)
        return pop * (offer_weight(r['name']) if fit else 1.0) * recent_sets.multiplier(r['name'], new_bias)

    # Weighted sampling without replacement (salty commanders first for the Salty perk; if a color
    # filter leaves too few of them, the rest of the list fills in), then verify with Scryfall.
    key = lambda r: (salty and r['salt'] >= SALTY_THRESHOLD, rng.random() ** (1.0 / weight(r)))
    pool = sorted(rows, key=key, reverse=True)
    picked: List[Dict[str, Any]] = []
    for _batch in range(12 if eff['colorFilterMode'] else 5):   # narrow color filters need more looks
        if len(picked) >= quantity or not pool:
            break
        batch = pool[:60]
        pool = pool[60:]
        found, _missing = source.scryfall_collection([r['name'] for r in batch])
        by_name = {c.get('name'): c for c in found}
        by_name.update({c.get('name', '').split(' // ')[0]: c for c in found})
        for r in batch:
            sf = by_name.get(r['name'])
            if not sf or (sf.get('legalities') or {}).get('commander') != 'legal':
                continue
            identity = sf.get('color_identity', [])
            if not color_ok(identity, eff['colorFilterMode'], chosen):
                continue
            faces = sf.get('card_faces') or []
            images = sf.get('image_uris') or (faces[0].get('image_uris') if faces else {}) or {}
            # Two-sided cards (transform, MDFC) have an image per face: the back can be flipped to.
            back = (faces[1].get('image_uris') or {}) if len(faces) > 1 and not sf.get('image_uris') else {}
            from api.draft import commander_slug   # local import: avoid a cycle at module load
            picked.append({
                'name': sf.get('name', r['name']),
                'rank': r['rank'],
                'colors': [c for c in COLORS if c in identity],
                'cmc': sf.get('cmc', 0),
                'typeLine': sf.get('type_line', ''),
                'image_url': images.get('normal', ''),
                'art_crop': images.get('art_crop', ''),
                **({'image_back': back['normal']} if back.get('normal') else {}),
                'edhrec_url': f"https://edhrec.com/commanders/{commander_slug(sf.get('name', r['name']))}",
            })
            if len(picked) >= quantity:
                break
    return picked
