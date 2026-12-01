"""
Special draft rounds. They happen to the whole table at once: the schedule is rolled once
per draft from its seed, so every player gets the same special round at the same time.

Two kinds:
- themed   replaces a regular card pick and is announced one pick ahead ("Next: $$$ Round")
- surprise a bonus pick dropped in without warning; it doesn't count toward the card picks

Each type has a rarity that sets how often it shows up. Special rounds are independent of
perks (only the simple ones - Mulligan, Double Pick, Greedy - still work during them).
"""

import json
import os
import random
from typing import Any, Dict, List, Optional

RARITY_WEIGHTS = {'common': 44, 'uncommon': 29, 'rare': 17, 'mythic': 8}
THEMED_CHANCE = 0.13        # chance that an eligible card pick becomes a themed round
SURPRISE_CHANCE = 0.09      # chance of a surprise bonus pick after an eligible card pick
FIRST_SPECIAL_PICK = 2      # the first couple of picks are always normal
SPEED_SECONDS = 5
EXPENSIVE_MIN_PRICE = 10.0   # $$$ Round
BLIND_MIN_PRICE = 15.0      # Blind Pick

ROLE_NAMES = {'ramp': 'Ramp', 'advantage': 'Card Advantage', 'removal': 'Removal'}

SPECIAL_ROUNDS: Dict[str, Dict[str, Any]] = {
    # ---- themed: replace a regular pick, announced one pick ahead ----
    'expensive': {'kind': 'themed', 'rarity': 'uncommon', 'icon': '💰', 'name': '$$$ Round',
                  'description': 'Every card is worth $10 or more. Prices are shown.'},
    'essentials': {'kind': 'themed', 'rarity': 'common', 'icon': '🥦', 'name': 'Essentials Round',
                   'description': 'Every card is {role}.'},
    'mana_value': {'kind': 'themed', 'rarity': 'common', 'icon': '🔢', 'name': '{mv}-Drop Round',
                   'description': 'Every card costs exactly {mv} mana.'},
    'blind': {'kind': 'themed', 'rarity': 'uncommon', 'icon': '🙈', 'name': 'Blind Pick',
              'description': 'Face down: you only see type and mana value. Every card is worth $15 or more, '
                             'and Game Changers can show up.'},
    'speed': {'kind': 'themed', 'rarity': 'rare', 'icon': '⚡', 'name': 'Speed Round',
              'description': f'{SPEED_SECONDS} cards, {SPEED_SECONDS} seconds.'},
    # ---- surprise: bonus picks (the old pack perks) ----
    'high_synergy': {'kind': 'surprise', 'rarity': 'common', 'icon': '✨', 'name': 'High Synergy',
                     'description': 'The highest-synergy cards for your commander.'},
    'premium_lands': {'kind': 'surprise', 'rarity': 'common', 'icon': '🏰', 'name': 'Premium Lands',
                      'description': 'The most expensive lands in your colors.', 'lands': True},
    'mdfc_lands': {'kind': 'surprise', 'rarity': 'common', 'icon': '🌗', 'name': 'MDFC Lands',
                   'description': 'Spells that can also be played as lands.', 'list': 'mdfc_lands'},
    'scangtech': {'kind': 'surprise', 'rarity': 'uncommon', 'icon': '🛠️', 'name': 'ScangTech',
                  'description': 'Hand-picked tech from the ScangTech list.', 'list': 'scangtech'},
    'jptech': {'kind': 'surprise', 'rarity': 'uncommon', 'icon': '🧪', 'name': 'JpTech',
               'description': 'Hand-picked tech from the JpTech list.', 'list': 'jptech'},
    'silver_border': {'kind': 'surprise', 'rarity': 'uncommon', 'icon': '🤡', 'name': 'Silver-Border',
                      'description': 'Un-cards! Silly, silver-bordered and not tournament legal.', 'list': 'silver_border'},
    'test_cards': {'kind': 'surprise', 'rarity': 'rare', 'icon': '🧾', 'name': 'Playtest Cards',
                   'description': 'Cards from the playtest list.', 'list': 'test_cards'},
    'conspiracy': {'kind': 'surprise', 'rarity': 'rare', 'icon': '🕵️', 'name': 'Conspiracy',
                   'description': 'A secret Conspiracy that starts the game in your command zone.', 'list': 'conspiracy',
                   'any_color': True},
    'gamechangers': {'kind': 'surprise', 'rarity': 'mythic', 'icon': '💥', 'name': 'Game Changer',
                     'description': 'Game Changers in your colors - even if they are turned off for this draft.',
                     'list': 'gamechangers'},
    'banned': {'kind': 'surprise', 'rarity': 'mythic', 'icon': '🚫', 'name': 'Banned!',
               'description': 'Cards banned in Commander. Your table, your rules.', 'list': 'banned'},
}

_LISTS: Optional[Dict[str, List[Dict[str, Any]]]] = None


def special_lists() -> Dict[str, List[Dict[str, Any]]]:
    """The snapshot written by scripts/build_special_lists.py."""
    global _LISTS
    if _LISTS is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'special_lists.json')
        try:
            with open(path, encoding='utf-8') as f:
                _LISTS = json.load(f).get('lists', {})
        except OSError:
            _LISTS = {}
    return _LISTS


def _choose_type(kind: str, rng: random.Random, exclude: set) -> str:
    keys = [k for k, v in SPECIAL_ROUNDS.items() if v['kind'] == kind and k not in exclude]
    weights = [RARITY_WEIGHTS[SPECIAL_ROUNDS[k]['rarity']] for k in keys]
    return rng.choices(keys, weights=weights)[0]


def _params(key: str, rng: random.Random) -> Dict[str, Any]:
    if key == 'essentials':
        return {'role': rng.choice(list(ROLE_NAMES))}
    if key == 'mana_value':
        return {'mv': rng.choices([1, 2, 3, 4, 5], weights=[1, 3, 3, 2, 1])[0]}
    return {}


def build_schedule(settings: Dict[str, Any], rng: random.Random) -> List[Dict[str, Any]]:
    """Every round of the draft in order: {'kind': 'spell'|'bonus'|'land', 'special'?: key, 'params'?: {}}."""
    spell, land = settings['spellRounds'], settings['landRounds']
    enabled = settings.get('specialRounds', True)
    no_themed = set() if settings.get('pickSeconds') else {'speed'}   # no speed rounds in untimed drafts
    schedule: List[Dict[str, Any]] = []
    last = -10
    for i in range(spell):
        entry: Dict[str, Any] = {'kind': 'spell'}
        if enabled and i >= FIRST_SPECIAL_PICK and i - last >= 3 and rng.random() < THEMED_CHANCE:
            key = _choose_type('themed', rng, no_themed)
            entry.update(special=key, params=_params(key, rng))
            last = i
        schedule.append(entry)
        if (enabled and 'special' not in entry and FIRST_SPECIAL_PICK <= i < spell - 1 and i - last >= 2
                and rng.random() < SURPRISE_CHANCE):
            schedule.append({'kind': 'bonus', 'special': _choose_type('surprise', rng, set()), 'params': {}})
            last = i
    schedule += [{'kind': 'land'} for _ in range(land)]
    return schedule


def default_schedule(settings: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [{'kind': 'spell'}] * settings['spellRounds'] + [{'kind': 'land'}] * settings['landRounds']


def describe(entry: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Public description of a scheduled special round (name/description filled in)."""
    if not entry or not entry.get('special'):
        return None
    meta = SPECIAL_ROUNDS[entry['special']]
    params = dict(entry.get('params') or {})
    fill = {'role': ROLE_NAMES.get(params.get('role'), ''), 'mv': params.get('mv', '')}
    return {'key': entry['special'], 'kind': meta['kind'], 'rarity': meta['rarity'], 'icon': meta['icon'],
            'name': meta['name'].format(**fill), 'description': meta['description'].format(**fill), 'params': params,
            'seconds': SPEED_SECONDS if entry['special'] == 'speed' else None,
            'showPrices': entry['special'] in ('expensive', 'premium_lands'),
            'hidden': entry['special'] == 'blind'}


def options_for(entry: Dict[str, Any], k: int) -> int:
    return SPEED_SECONDS if entry.get('special') == 'speed' else k


def _price(card: Dict[str, Any]) -> Optional[float]:
    try:
        return float(card.get('price'))
    except (TypeError, ValueError):
        return None


def _at_least(cards: List[Dict[str, Any]], min_price: float, enough: int = 6) -> List[Dict[str, Any]]:
    """Cards at or above a price; if the pool has too few, its most expensive cards instead."""
    pricey = [c for c in cards if (_price(c) or 0) >= min_price]
    if len(pricey) >= enough:
        return pricey
    return sorted((c for c in cards if _price(c)), key=lambda c: -_price(c))[:max(enough, len(pricey))]


def candidates(entry: Dict[str, Any], pool: Dict[str, Any], colors: List[str], used: set) -> Optional[List[Dict[str, Any]]]:
    """Cards this special round may offer (None = an ordinary offer from the pool)."""
    key = entry.get('special')
    params = entry.get('params') or {}
    spells = [c for c in pool.get('spells', []) if c['name'] not in used]
    if key == 'expensive':
        return _at_least(spells, EXPENSIVE_MIN_PRICE)
    if key == 'blind':
        # Pricey cards, Game Changers included even when they're off for the draft.
        allowed = set(colors)
        gcs = [c for c in special_lists().get('gamechangers', [])
               if c['name'] not in used and set(c.get('colorIdentity') or []) <= allowed]
        seen, merged = set(), []
        for c in spells + gcs:
            if c['name'] not in seen:
                seen.add(c['name'])
                merged.append(c)
        return _at_least(merged, BLIND_MIN_PRICE)
    if key == 'essentials':
        return [c for c in spells if params.get('role') in (c.get('roles') or [])]
    if key == 'mana_value':
        mv = params.get('mv', 3)
        return [c for c in spells if (int(c.get('cmc') or 0) >= 5 if mv >= 5 else int(c.get('cmc') or 0) == mv)]
    if key == 'high_synergy':
        return sorted(spells, key=lambda c: -(c.get('synergy') or 0))[:15]
    if key == 'premium_lands':
        lands = [c for c in pool.get('lands', []) if c['name'] not in used]
        return sorted(lands, key=lambda c: -(_price(c) or 0))[:12]
    spec = SPECIAL_ROUNDS.get(key) or {}
    if spec.get('list'):
        allowed = set(colors)
        return [c for c in special_lists().get(spec['list'], [])
                if c['name'] not in used and (spec.get('any_color') or set(c.get('colorIdentity') or []) <= allowed)]
    return None
