"""
Special draft rounds. They happen to the whole table at once: the schedule is rolled once
per draft from its seed, so every player gets the same special round at the same time.

Special rounds are surprises: nobody is told in advance which one is coming. Each one
replaces a regular card pick (so they count toward the card picks chosen in the lobby),
and each type has a rarity that sets how often it shows up. The last card pick is always
the Final Round: one of the top cards Recommander suggests for your deck as it stands.

Special rounds are independent of perks (only the simple ones - Mulligan, Double Pick,
Greedy - still work during them).
"""

import json
import os
import random
from typing import Any, Dict, List, Optional

# Rarity is how strong a round feels (its color, banner and fanfare); frequency is how often it comes up.
# A round's 'frequency' defaults to the one matching its rarity (common -> often ... mythic -> rarely).
FREQUENCY_WEIGHTS = {'often': 44, 'regular': 29, 'sometimes': 17, 'rarely': 8}
RARITY_FREQUENCY = {'common': 'often', 'uncommon': 'regular', 'rare': 'sometimes', 'mythic': 'rarely'}


def frequency(key: str) -> str:
    spec = SPECIAL_ROUNDS[key]
    return spec.get('frequency') or RARITY_FREQUENCY[spec['rarity']]


def roll_weight(key: str) -> float:
    return FREQUENCY_WEIGHTS[frequency(key)]


SPECIAL_CHANCE = 0.55       # chance that a card pick becomes a special round (~16-17 per 40-pick draft)
SPECIAL_FREQUENCY = {'low': 0.3, 'normal': SPECIAL_CHANCE, 'high': 0.75}   # draft setting -> chance
AFTER_SPECIAL_CHANCE = 0.33  # ...lower right after another special round, so back-to-back ones are less common
# N-Drop rounds favor cheap cards and steer away from commander costs: popular commanders (EDHREC top 100,
# by decks) are 4 MV 40%, 3 MV 23%, 5 MV 16%, 2 MV 9% (average 4.05). 5 means 5+.
MV_WEIGHTS = {1: 3, 2: 4, 3: 2, 4: 0.5, 5: 1}
TABLE_COMMANDER_MV_FACTOR = 0.3    # a mana value matching a commander at the table is this much less likely
FIRST_SPECIAL_PICK = 2      # the first couple of picks are always normal
SPEED_SECONDS = 5
EXPENSIVE_MIN_PRICE = 10.0  # $$$ Round
BLIND_MIN_PRICE = 15.0      # Blind Pick
ONCE_PER_DRAFT = {'conspiracy'}
# Land-round specials (Premium Lands) replace a land pick, never a card pick, so they don't cost a deck spell.
# Each land pick has SPECIAL_CHANCE x this chance (normal: ~0.14, about 1.4 per 10 land picks), never twice in a row.
LAND_SPECIAL_FACTOR = 0.25
NETWORK_ROUNDS = {'new_cards', 'final', 'refined'}   # offers come from Recommander/Scryfall at round time

ROLE_NAMES = {'ramp': 'Early Ramp', 'advantage': 'Card Advantage', 'removal': 'Removal'}

SPECIAL_ROUNDS: Dict[str, Dict[str, Any]] = {
    'new_cards': {'rarity': 'common', 'icon': '🆕', 'name': 'New Cards',
                  'description': 'Cards from the newest sets, ranked by Recommander for your deck.'},
    'refined': {'rarity': 'uncommon', 'frequency': 'often', 'icon': '🎯', 'name': 'Refined Recommendations',
                'description': 'Cards Recommander suggests for the deck you\'ve drafted so far.'},
    'essentials': {'rarity': 'common', 'icon': '🥦', 'name': 'Essentials Round',
                   'description': 'Every card is {role}.'},
    'mana_value': {'rarity': 'common', 'frequency': 'regular', 'icon': '🔢', 'name': '{mv}-Drop Round',
                   'description': 'Every card costs exactly {mv} mana.'},
    'commander_staples': {'rarity': 'common', 'frequency': 'regular', 'icon': '📌', 'name': 'Commander Staples',
                          'description': 'Popular Commander staples in your colors, all under $10.', 'list': 'commander_staples'},
    'high_synergy': {'rarity': 'common', 'icon': '✨', 'name': 'High Synergy',
                     'description': 'The highest-synergy cards for your commander.'},
    'premium_lands': {'rarity': 'common', 'icon': '🏰', 'name': 'Premium Lands',
                      'description': 'The most expensive lands in your colors.', 'lands': True, 'land_round': True},
    'mdfc_lands': {'rarity': 'uncommon', 'icon': '🌗', 'name': 'MDFC Lands',
                   'description': 'Spells that can also be played as lands.', 'list': 'mdfc_lands'},
    'hidden_gems': {'rarity': 'uncommon', 'icon': '💎', 'name': 'Hidden Gems',
                    'description': 'Cards few decks with your commander play, but almost only with your commander.'},
    'expensive': {'rarity': 'uncommon', 'icon': '💰', 'name': '$$$ Round',
                  'description': 'Every card is worth $10 or more. Prices are shown.'},
    'blind': {'rarity': 'rare', 'frequency': 'regular', 'icon': '🙈', 'name': 'Blind Pick',
              'description': 'Face down: you only see type and mana value. Every card is worth $15 or more, '
                             'and Game Changers can show up.'},
    'scangtech': {'rarity': 'uncommon', 'icon': '🛠️', 'name': 'ScangTech',
                  'description': 'Hand-picked tech from the ScangTech list.', 'list': 'scangtech', 'tech': True},
    'jptech': {'rarity': 'uncommon', 'icon': '🧪', 'name': 'JpTech',
               'description': 'Hand-picked tech from the JpTech list.', 'list': 'jptech', 'tech': True},
    'silver_border': {'rarity': 'uncommon', 'frequency': 'sometimes', 'icon': '🤡', 'name': 'Silver-Border',
                      'description': 'Un-cards! Silly, silver-bordered and not tournament legal. Double time to read them.',
                      'list': 'silver_border', 'time': 2},
    'wincons': {'rarity': 'uncommon', 'icon': '🏆', 'name': 'Win Conditions',
                'description': 'Cards that end games: big pumps, extra combats, alternate wins, drains and burn. '
                               'One is a win condition for your commander.', 'list': 'wincons'},
    'speed': {'rarity': 'rare', 'icon': '⚡', 'name': 'Speed Round', 'disabled': True,
              'description': f'{SPEED_SECONDS} cards, {SPEED_SECONDS} seconds.'},
    'test_cards': {'rarity': 'rare', 'icon': '🧾', 'name': 'Playtest Cards',
                   'description': 'Cards from the playtest list. Double time to read them.', 'list': 'test_cards', 'time': 2},
    'conspiracy': {'rarity': 'rare', 'frequency': 'rarely', 'icon': '🕵️', 'name': 'Conspiracy',
                   'description': "A secret Conspiracy that starts the game in your command zone. It doesn't count "
                                  'toward your deck size. Double time to read them.',
                   'list': 'conspiracy', 'any_color': True, 'time': 2},
    'gamechangers': {'rarity': 'rare', 'icon': '💥', 'name': 'Game Changer',
                     'description': 'Game Changers in your colors - even if they are turned off for this draft. Double time.',
                     'list': 'gamechangers', 'time': 2},
    'banned': {'rarity': 'mythic', 'icon': '🚫', 'name': 'Banned!',
               'description': 'Cards banned in Commander. Your table, your rules. Double time.', 'list': 'banned', 'time': 2},
    # Not rolled: always the last card pick.
    'final': {'rarity': 'mythic', 'icon': '🏁', 'name': 'Final Round! Special Synergy Card',
              'description': 'Recommander\'s top picks for your deck as it stands right now.', 'scheduled': True},
}

_LISTS: Optional[Dict[str, List[Dict[str, Any]]]] = None


def extra_turn_names() -> set:
    """Cards that take extra turns (kept out of offers by the "Ban extra-turn cards" setting)."""
    return {c['name'] for c in special_lists().get('extra_turns', [])}


_TUTORS: Optional[set] = None


def tutor_names() -> set:
    """Nonland tutors (the "Tutor rate" draft setting; scripts/build_special_lists.py NAME_QUERIES)."""
    global _TUTORS
    if _TUTORS is None:
        _TUTORS = {c['name'] for c in special_lists().get('tutors', [])}
    return _TUTORS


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


def rollable(exclude: set, land_round: bool = False) -> List[str]:
    """Special round types that can come up on a card pick (or, with land_round, on a land pick)."""
    return [k for k, v in SPECIAL_ROUNDS.items() if not v.get('scheduled') and not v.get('disabled') and k not in exclude
            and bool(v.get('land_round')) == land_round]


def _choose_type(rng: random.Random, exclude: set, land_round: bool = False) -> str:
    keys = rollable(exclude, land_round)
    return rng.choices(keys, weights=[roll_weight(k) for k in keys])[0]


def mv_weights(commander_mvs: Optional[List[float]] = None) -> Dict[int, float]:
    """N-Drop round odds, steered away from the mana values of the table's commanders."""
    table = {min(5, int(mv or 0)) for mv in commander_mvs or []}
    return {mv: w * (TABLE_COMMANDER_MV_FACTOR if mv in table else 1) for mv, w in MV_WEIGHTS.items()}


def _params(key: str, rng: random.Random, commander_mvs: Optional[List[float]] = None) -> Dict[str, Any]:
    if key == 'essentials':
        return {'role': rng.choice(list(ROLE_NAMES))}
    if key == 'mana_value':
        weights = mv_weights(commander_mvs)
        return {'mv': rng.choices(list(weights), weights=list(weights.values()))[0]}
    return {}


def build_schedule(settings: Dict[str, Any], rng: random.Random,
                   commander_mvs: Optional[List[float]] = None) -> List[Dict[str, Any]]:
    """Every round in order: {'kind': 'spell'|'land', 'special'?: key, 'params'?: {}}.

    Every card pick after the first two has a SPECIAL_CHANCE of being special (AFTER_SPECIAL_CHANCE
    right after another special round); the type is drawn by rarity. Conspiracy happens at most once
    per draft. Land-round specials (Premium Lands) only replace land picks (LAND_SPECIAL_FACTOR). The last card pick is the Final Round. `commander_mvs` (the table's commanders) steer
    N-Drop rounds away from those mana values.
    """
    spell, land = settings['spellRounds'], settings['landRounds']
    enabled = settings.get('specialRounds', True)
    exclude = set() if settings.get('pickSeconds') else {'speed'}   # no speed rounds in untimed drafts
    exclude |= set(settings.get('disabledSpecials') or [])
    chance = SPECIAL_FREQUENCY.get(settings.get('specialFrequency'), SPECIAL_CHANCE)
    land_chance = chance * LAND_SPECIAL_FACTOR if enabled and rollable(exclude, land_round=True) else 0
    final = enabled and 'final' not in exclude
    if not rollable(exclude):           # every rollable type switched off
        chance = 0
    schedule: List[Dict[str, Any]] = []
    last = -10
    for i in range(spell):
        entry: Dict[str, Any] = {'kind': 'spell'}
        if final and i == spell - 1 and spell >= 3:
            entry.update(special='final', params={})
        elif enabled and i >= FIRST_SPECIAL_PICK and i < spell - 1 \
                and rng.random() < (min(chance, AFTER_SPECIAL_CHANCE) if i - last == 1 else chance):
            key = _choose_type(rng, exclude)
            entry.update(special=key, params=_params(key, rng, commander_mvs))
            last = i
            if key in ONCE_PER_DRAFT:
                exclude.add(key)
        schedule.append(entry)
    previous_special = False
    for _ in range(land):
        entry = {'kind': 'land'}
        if land_chance and not previous_special and rng.random() < land_chance:
            entry.update(special=_choose_type(rng, exclude, land_round=True), params={})
        previous_special = 'special' in entry
        schedule.append(entry)
    return schedule


def default_schedule(settings: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [{'kind': 'spell'}] * settings['spellRounds'] + [{'kind': 'land'}] * settings['landRounds']


def time_factor(entry: Optional[Dict[str, Any]]) -> float:
    return float((SPECIAL_ROUNDS.get((entry or {}).get('special') or '') or {}).get('time', 1))


def describe(entry: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Public description of a scheduled special round (name/description filled in)."""
    if not entry or not entry.get('special'):
        return None
    meta = SPECIAL_ROUNDS[entry['special']]
    params = dict(entry.get('params') or {})
    fill = {'role': ROLE_NAMES.get(params.get('role'), ''), 'mv': params.get('mv', '')}
    name, description = meta['name'], meta['description']
    if entry['special'] == 'mana_value' and int(params.get('mv') or 0) >= 5:
        # the top bucket is every card costing 5 or more (see candidates)
        name, description = '5+ Drop Round', 'Every card costs 5 or more mana.'
    return {'key': entry['special'], 'rarity': meta['rarity'], 'icon': meta['icon'],
            'name': name.format(**fill), 'description': description.format(**fill), 'params': params,
            'seconds': SPEED_SECONDS if entry['special'] == 'speed' else None,
            'timeFactor': time_factor(entry),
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


def list_weight(card: Dict[str, Any], gold_bonus: float = 1.0) -> float:
    """Offer weight for a card from a fixed list (ScangTech, JpTech, Banned...): 2^(colors - 1), so 1 for
    colorless and mono, 2 for two colors, 4 for three, 8 for four, 16 for five.

    Why: a card with c colors is only legal in 2^(5-c) of the 32 color identities (a mono card in 16, a
    five-color card in 1). Weighting by the inverse of that gives every colored card on a list the same
    total chance to be seen across all decks, instead of mono cards crowding out the gold ones. Only cards
    the deck can play are candidates in the first place. `gold_bonus` multiplies multicolor cards once more."""
    n = len(card.get('colorIdentity') or [])
    return float(2 ** max(0, n - 1)) * (gold_bonus if n >= 2 else 1.0)


TECH_GUARANTEED = 2     # tech-list cards that are real synergy for this commander: up to this many always shown;
                        # at least one slot is always a wildcard from the rest of the list
TECH_GOLD_BONUS = 1.5   # wildcards in tech rounds lean a little further toward gold cards than other list rounds
TECH_MIN_SYNERGY = 0.10 # EDHREC synergy a tech card needs on the commander's page to be guaranteed


def is_tech_round(entry: Optional[Dict[str, Any]]) -> bool:
    """Hand-picked tech lists (ScangTech, JpTech; mark new ones with 'tech': True)."""
    return bool((SPECIAL_ROUNDS.get((entry or {}).get('special') or '') or {}).get('tech'))


def tech_on_commander_page(cands: List[Dict[str, Any]], pool: Dict[str, Any], limit: int) -> List[Dict[str, Any]]:
    """Tech-list cards that are synergy picks for this commander, to always show (at most `limit`).

    A card qualifies when it is on the commander's EDHREC page with synergy of at least TECH_MIN_SYNERGY and
    is not on the Commander Staples list: staples like Cultivate show up on every green page and aren't the
    point of a tech round. Highest synergy first, then the less-played card. Returns the pool's copies so
    they carry the commander's inclusion and synergy."""
    names = {c['name'] for c in cands}
    staples = {c['name'] for c in special_lists().get('commander_staples', [])}
    picks = [c for c in pool.get('spells', []) + pool.get('lands', [])
             if c.get('source') == 'edhrec' and c['name'] in names and c['name'] not in staples
             and (c.get('synergy') or 0) >= TECH_MIN_SYNERGY]
    picks.sort(key=lambda c: (-(c.get('synergy') or 0), c.get('inclusionRate') or 0))
    return picks[:max(0, limit)]


def is_list_round(entry: Optional[Dict[str, Any]]) -> bool:
    return bool((SPECIAL_ROUNDS.get((entry or {}).get('special') or '') or {}).get('list'))


GEM_MAX_INCLUSION = 0.15   # played in under 15% of this commander's decks...
GEM_SPECIFIC = 0.6         # ...and at least 60% of that is played only here (synergy / inclusion)
GEM_POOL = 15


def hidden_gems(spells: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Hidden Gems: under-played cards that are almost only played with this commander (Krenko: Goblin Rally,
    Phyrexian Altar; Meren: Jarad's Orders, Birthing Ritual). Highest synergy first. If the page has too few,
    the most commander-specific low-inclusion cards fill in."""
    page = [c for c in spells if c.get('source') == 'edhrec' and (c.get('inclusionRate') or 0) > 0]
    ratio = lambda c: (c.get('synergy') or 0) / c['inclusionRate']
    gems = [c for c in page if c['inclusionRate'] < GEM_MAX_INCLUSION and ratio(c) >= GEM_SPECIFIC]
    gems.sort(key=lambda c: -(c.get('synergy') or 0))
    if len(gems) < 6:
        rest = sorted((c for c in page if c not in gems and c['inclusionRate'] < 2 * GEM_MAX_INCLUSION), key=lambda c: -ratio(c))
        gems += rest[:6 - len(gems)]
    return gems[:GEM_POOL]


def candidates(entry: Dict[str, Any], pool: Dict[str, Any], colors: List[str], used: set) -> Optional[List[Dict[str, Any]]]:
    """Cards this special round may offer (None = an ordinary offer from the pool)."""
    key = entry.get('special')
    params = entry.get('params') or {}
    spells = [c for c in pool.get('spells', []) if c['name'] not in used]
    if key == 'expensive':
        # Game Changers have their own round, so the $$$ Round never offers them.
        return _at_least([c for c in spells if not c.get('gameChanger')], EXPENSIVE_MIN_PRICE)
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
    if key == 'hidden_gems':
        return hidden_gems(spells)
    if key == 'premium_lands':
        lands =[c for c in pool.get('lands', []) if c['name'] not in used]
        return sorted(lands, key=lambda c: -(_price(c) or 0))[:12]
    spec = SPECIAL_ROUNDS.get(key) or {}
    if spec.get('list'):
        allowed = set(colors)
        return [c for c in special_lists().get(spec['list'], [])
                if c['name'] not in used and (spec.get('any_color') or set(c.get('colorIdentity') or []) <= allowed)]
    return None


WINCON_KIND_FULL = 6    # a kind of win condition with fewer cards than this in your colors comes up less often,
                        # so a lone card (white's one steal-everything card) doesn't repeat draft after draft
WINCON_PAGE_PICKS = 2   # from the commander's EDHREC page; the rest of the offer is wildcards from the big list
# Slow win conditions come up less often (scripts/build_special_lists.py sorts the list into these kinds).
WINCON_KIND_WEIGHTS = {'pinger': 0.35, 'mill_out': 0.5}
_POOL_WINCON_TAGS = {'wincon', 'overrun', 'extraCombat'}


def _kind_weight(kinds: List[str]) -> float:
    return max(WINCON_KIND_WEIGHTS.get(k, 1.0) for k in kinds) if kinds else 1.0


def wincon_offer(cands: List[Dict[str, Any]], pool: Dict[str, Any], used: set, k: int, rng: random.Random,
                 include_gc: bool = True, infect: bool = False) -> List[Dict[str, Any]]:
    """Win Conditions round: two win conditions from the commander's EDHREC page (leaning to synergy, then
    popularity) and a wildcard from the big list in the deck's colors. The wildcard rolls a kind first (alt win,
    overrun, extra combat, X burn...) and then a card of that kind, so the big kinds don't crowd out the small
    ones; pingers and mill-outs come up less often, and poison only for decks that already have infect cards."""
    cands = [c for c in cands if include_gc or not c.get('gameChanger')]
    if not infect:
        cands = [c for c in cands if 'poison' not in (c.get('winKinds') or [])]
    kinds_of = {c['name']: c.get('winKinds') or [] for c in cands}
    page = [c for c in pool.get('spells', []) if c['name'] not in used and c.get('source') == 'edhrec'
            and (infect or 'poison' not in (c.get('cutTags') or []))
            and (set(c.get('cutTags') or []) & _POOL_WINCON_TAGS or c['name'] in kinds_of)]
    offer: List[Dict[str, Any]] = []
    for _ in range(min(WINCON_PAGE_PICKS, k - 1)):
        page = [c for c in page if c['name'] not in {o['name'] for o in offer}]
        if not page:
            break
        weights = [max(0.05, 1.6 * (c.get('synergy') or 0) + min(c.get('inclusionRate') or 0, 0.6))
                   * _kind_weight(kinds_of.get(c['name'], [])) for c in page]
        offer.append(rng.choices(page, weights=weights)[0])
    taken = {c['name'] for c in offer}
    while len(offer) < k:
        by_kind: Dict[str, List[Dict[str, Any]]] = {}
        for c in cands:
            if c['name'] not in taken:
                for kind in c.get('winKinds') or ['other']:
                    by_kind.setdefault(kind, []).append(c)
        if not by_kind:
            break
        kinds = sorted(by_kind)
        weights = [min(len(by_kind[x]), WINCON_KIND_FULL) * WINCON_KIND_WEIGHTS.get(x, 1.0) for x in kinds]
        kind = rng.choices(kinds, weights=weights)[0]
        pick = rng.choice(by_kind[kind])
        offer.append(pick)
        taken.add(pick['name'])
    rng.shuffle(offer)
    return offer
