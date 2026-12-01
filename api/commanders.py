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
# Where the popularity curve centres (lower rank = more popular). Calibrated so that a top-50
# commander is offered to someone in about 1 of 5 four-player games (monthly); weekly leans a
# little more popular (the weekly top is the interesting new stuff), 2-year a little less.
PERIOD_CENTER = {'week': 500, 'month': 550, '2year': 575}
DEFAULT_PERIOD = 'month'
BASE_CHOICES = 3
BASE_CENTER = PERIOD_CENTER['month']
MAX_RANK = 1400
SALTY_THRESHOLD = 1.0    # EDHREC salt score (only known for the top ~100)
COLORS = ['W', 'U', 'B', 'R', 'G']

_ROWS: Dict[str, List[Dict[str, Any]]] = {}


def load_rankings(period: str = 'month') -> List[Dict[str, Any]]:
    if period not in _ROWS:
        rows = []
        path = os.path.join(ROOT, 'docs', 'data', CSV_BY_PERIOD[period])
        with open(path, encoding='utf-8') as f:
            for r in csv.DictReader(f):
                if not r.get('Rank', '').isdigit() or ' // ' in r.get('Name', ''):
                    continue   # partners are excluded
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
                        period: str = DEFAULT_PERIOD) -> List[Dict[str, Any]]:
    """Commander choices for one player, honouring their perks."""
    rng = rng or random.Random()
    eff = combine_effects(perks)
    chosen = validate_colors(eff, colors)
    quantity = BASE_CHOICES + eff['commanderQuantity']
    period = period if period in CSV_BY_PERIOD else DEFAULT_PERIOD
    rows = [r for r in load_rankings(period) if r['rank'] <= MAX_RANK and r['name'] not in (exclude or set())]
    if eff['saltMode'] == 'salty':
        rows = [r for r in rows if r['salt'] >= SALTY_THRESHOLD] or rows
    center = PERIOD_CENTER[period] + eff['distributionShift']
    width = 300

    def weight(r):
        return math.exp(-((r['rank'] - center) ** 2) / (2 * width ** 2)) + 1e-6

    pool = list(rows)
    picked: List[Dict[str, Any]] = []
    for _batch in range(5):
        if len(picked) >= quantity or not pool:
            break
        # Weighted sampling without replacement, then verify with Scryfall.
        keyed = sorted(pool, key=lambda r: rng.random() ** (1.0 / weight(r)), reverse=True)
        batch = keyed[:60]
        pool = keyed[60:]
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
            from api.draft import commander_slug   # local import: avoid a cycle at module load
            picked.append({
                'name': sf.get('name', r['name']),
                'rank': r['rank'],
                'colors': [c for c in COLORS if c in identity],
                'cmc': sf.get('cmc', 0),
                'typeLine': sf.get('type_line', ''),
                'image_url': images.get('normal', ''),
                'art_crop': images.get('art_crop', ''),
                'edhrec_url': f"https://edhrec.com/commanders/{commander_slug(sf.get('name', r['name']))}",
            })
            if len(picked) >= quantity:
                break
    return picked
