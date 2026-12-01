"""
Arena-style draft engine.

A draft has N players (1 for solo). Every player has a commander. At the start the
engine builds each player's candidate pool (EDHRec recommendations for that
commander, enriched with Scryfall data and card roles) and their deck targets
(essentials + mana curve, from EDHRec's average deck). Then rounds run in sync:

    countdown -> spell rounds -> land rounds -> building (timed) -> complete

Offers are generated one round at a time from the remaining pool, weighted toward
cards with high EDHRec inclusion/synergy. After every human pick, Recommander
(recommander.cards) re-scores the remaining pool against the player's picks so far,
so later offers drift toward the archetype the player is drafting. If Recommander is
unavailable the draft continues on EDHRec weights alone.

Concurrency model (safe on Redis without transactions):
- picks are stored with HSETNX (first write wins: player pick vs. auto-pick)
- each round's offers are stored with HSETNX (first generator wins)
- round advancement and build auto-finalization are guarded by SET NX lock keys
- only the advancer writes the meta document
"""

import json
import math
import random
import string
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple

from api.card_roles import ESSENTIALS, compute_targets, essential_counts, roles_for

DRAFT_TTL = 48 * 60 * 60          # draft data lives 48h
DECK_TTL = 90 * 24 * 60 * 60      # shared decks live 90 days
PICK_GRACE_SECONDS = 1.5          # accept picks this long after the deadline
BUILD_GRACE_SECONDS = 2.0         # accept a finished deck this long after the build deadline
ROUND_GAP_SECONDS = 1.2           # pause between rounds for the pick animation
RECS_EVERY_PICKS = 3              # refresh a player's Recommander scores every N picks
RECS_CALLS_PER_MINUTE = 12        # global cap on Recommander calls (their public API is rate limited)

DEFAULT_SETTINGS = {
    'deckSize': 60,
    'spellRounds': 40,
    'landRounds': 10,
    'optionsPerRound': 3,
    'pickSeconds': 10,         # 0 = untimed
    'buildSeconds': 60,        # 0 = untimed
    'startDelaySeconds': 5,
    'bracket': 2,
    'includeGameChangers': False,
    'adaptive': True,          # re-rank offers with Recommander after each pick
}

SETTING_LIMITS = {
    'deckSize': (40, 100),
    'spellRounds': (1, 99),
    'landRounds': (0, 15),
    'optionsPerRound': (2, 5),
    'pickSeconds': (0, 300),
    'buildSeconds': (0, 900),
    'startDelaySeconds': (0, 30),
}

BASIC_LAND_NAMES = {
    'Plains', 'Island', 'Swamp', 'Mountain', 'Forest', 'Wastes',
    'Snow-Covered Plains', 'Snow-Covered Island', 'Snow-Covered Swamp',
    'Snow-Covered Mountain', 'Snow-Covered Forest', 'Snow-Covered Wastes',
}

BASIC_FOR_COLOR = {'W': 'Plains', 'U': 'Island', 'B': 'Swamp', 'R': 'Mountain', 'G': 'Forest', 'C': 'Wastes'}
COLORS = ['W', 'U', 'B', 'R', 'G']
TYPE_ORDER = ['Creature', 'Planeswalker', 'Battle', 'Instant', 'Sorcery', 'Artifact', 'Enchantment', 'Land']

TAG_TO_TYPE = {
    'creatures': 'Creature', 'instants': 'Instant', 'sorceries': 'Sorcery',
    'enchantments': 'Enchantment', 'planeswalkers': 'Planeswalker', 'battles': 'Battle',
    'manaartifacts': 'Artifact', 'utilityartifacts': 'Artifact',
    'lands': 'Land', 'utilitylands': 'Land',
}

COMMAND_TOWER = 'Command Tower'
BRACKET_LABELS = {1: 'Bracket 1 · Exhibition', 2: 'Bracket 2 · Core', 3: 'Bracket 3 · Upgraded',
                  4: 'Bracket 4 · Optimized', 5: 'Bracket 5 · cEDH'}
LANDS_PER_99 = 39          # the user's rule: 39 lands in a 100-card deck, scaled to other sizes


def ideal_ramp_cmcs(commander_cmc: float) -> List[int]:
    """Ramp costs that let you cast your commander a turn early.

    Even-cost commanders want 2-mana ramp (turn-2 rock -> 4-drop on turn 3);
    odd-cost commanders want 1- or 3-mana ramp (3-drop on turn 2, 5-drop on turn 4).
    """
    cmc = int(commander_cmc or 0)
    if cmc < 3:
        return []
    return [2] if cmc % 2 == 0 else [1, 3]


# Treated as Game Changers for draft purposes even though WotC doesn't list them.
EXTRA_GAME_CHANGERS = {'Sol Ring'}

DEFAULT_TYPE_WEIGHTS = {
    'Creature': 0.40, 'Instant': 0.15, 'Sorcery': 0.13, 'Artifact': 0.13,
    'Enchantment': 0.12, 'Planeswalker': 0.05, 'Battle': 0.02,
}


class DraftError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ==========================================
# SETTINGS
# ==========================================

def normalize_settings(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    settings = dict(DEFAULT_SETTINGS)
    raw = raw or {}
    for key, (lo, hi) in SETTING_LIMITS.items():
        if key in raw and raw[key] is not None:
            try:
                settings[key] = max(lo, min(hi, int(raw[key])))
            except (TypeError, ValueError):
                pass
    if 'bracket' in raw:
        b = raw['bracket']
        settings['bracket'] = b if b in ('any', 1, 2, 3, 4, 5) else (int(b) if str(b).isdigit() and 1 <= int(b) <= 5 else 'any')
    for flag in ('includeGameChangers', 'adaptive'):
        if flag in raw:
            settings[flag] = bool(raw[flag])
    return settings


def recommended_spell_rounds(deck_size: int) -> int:
    """Spell picks so that a ~40% land deck needs ~5 cuts."""
    return int(round((deck_size - 1) * 0.6)) + 5


# ==========================================
# CARD DATA
# ==========================================

def front_face(sf: Dict[str, Any]) -> Dict[str, Any]:
    faces = sf.get('card_faces') or []
    return faces[0] if faces else sf


def primary_type(type_line: str) -> str:
    front = (type_line or '').split('//')[0]
    for t in ['Land', 'Creature', 'Planeswalker', 'Battle', 'Instant', 'Sorcery', 'Artifact', 'Enchantment']:
        if t in front:
            return t
    return 'Other'


def scryfall_to_card(sf: Dict[str, Any], extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Compact card record shared by the API and the web client."""
    face = front_face(sf)
    faces = sf.get('card_faces') or []
    images = sf.get('image_uris') or face.get('image_uris') or {}
    back_images = (faces[1].get('image_uris') if len(faces) > 1 else None) or {}
    type_line = sf.get('type_line') or face.get('type_line') or ''
    card_type = primary_type(face.get('type_line') or type_line)
    card = {
        'name': sf.get('name', ''),
        'manaCost': sf.get('mana_cost') if sf.get('mana_cost') is not None else face.get('mana_cost', ''),
        'cmc': sf.get('cmc', 0),
        'typeLine': type_line,
        'type': card_type,
        'colors': sf.get('colors') if sf.get('colors') is not None else face.get('colors', []),
        'colorIdentity': sf.get('color_identity', []),
        'producedMana': sf.get('produced_mana', []),
        # Oracle text is only needed for lands (fetch-land detection in the mana base helper).
        'oracleText': (sf.get('oracle_text') or face.get('oracle_text') or '') if card_type == 'Land' else '',
        'rarity': sf.get('rarity', ''),
        'image': images.get('normal', ''),
        'artCrop': images.get('art_crop', ''),
        'imageBack': back_images.get('normal', ''),
        'price': (sf.get('prices') or {}).get('usd'),
        'scryfallUri': sf.get('scryfall_uri', ''),
        'gameChanger': bool(sf.get('game_changer')),
        'legal': (sf.get('legalities') or {}).get('commander', 'legal') == 'legal',
        'roles': roles_for(sf.get('name', '')),
    }
    if extra:
        card.update(extra)
    return card


class CardSource:
    """Network access (EDHRec, Scryfall, Recommander). Swapped for a fake in tests."""

    USER_AGENT = 'EDHRandomizerAPI/1.0 (+https://edhrandomizer.github.io)'
    RECOMMANDER_URL = 'https://api.recommander.cards/public-release/api/decks/recommend/top'
    _scryfall_lock = threading.Lock()
    _last_scryfall = 0.0
    _recs_backoff_until = 0.0

    def _open(self, url: str, data: Optional[bytes] = None, timeout: float = 10):
        headers = {'User-Agent': self.USER_AGENT, 'Accept': 'application/json'}
        if data is not None:
            headers['Content-Type'] = 'application/json'
        req = urllib.request.Request(url, data=data, headers=headers, method='POST' if data else 'GET')
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode('utf-8'))

    def _throttle_scryfall(self):
        # Scryfall asks for <= 10 requests/second
        with CardSource._scryfall_lock:
            wait = 0.1 - (time.time() - CardSource._last_scryfall)
            if wait > 0:
                time.sleep(wait)
            CardSource._last_scryfall = time.time()

    @staticmethod
    def _bracket_path(bracket) -> str:
        return {1: '/exhibition', 2: '/core', 3: '/upgraded', 4: '/optimized', 5: '/cedh'}.get(bracket, '')

    def edhrec_page(self, slug: str, bracket, budget: str) -> Optional[Dict[str, Any]]:
        budget_path = {'budget': '/budget', 'expensive': '/expensive'}.get(budget, '')
        url = f'https://json.edhrec.com/pages/commanders/{slug}{self._bracket_path(bracket)}{budget_path}.json'
        try:
            return self._open(url).get('container', {}).get('json_dict')
        except Exception as e:  # noqa: BLE001
            print(f'[draft] EDHRec fetch failed {url}: {e}')
            return None

    def average_deck(self, slug: str, bracket) -> Optional[Dict[str, Any]]:
        """EDHRec's average deck: type weights and the full card list (names, with copies)."""
        url = f'https://json.edhrec.com/pages/average-decks/{slug}{self._bracket_path(bracket)}.json'
        try:
            data = self._open(url)
        except Exception as e:  # noqa: BLE001
            print(f'[draft] average deck fetch failed {url}: {e}')
            return None
        counts = {
            'Creature': data.get('creature', 0), 'Instant': data.get('instant', 0),
            'Sorcery': data.get('sorcery', 0), 'Artifact': data.get('artifact', 0),
            'Enchantment': data.get('enchantment', 0), 'Planeswalker': data.get('planeswalker', 0),
            'Battle': data.get('battle', 0),
        }
        total = sum(counts.values())
        names: List[str] = []
        for group in ((data.get('deck') or {}).get('cards') or {}).values():
            for entry in group:
                if isinstance(entry, list) and entry:
                    names.extend([entry[0]] * int(entry[1] if len(entry) > 1 else 1))
        return {'typeWeights': {k: v / total for k, v in counts.items()} if total else None, 'cards': names}

    def scryfall_collection(self, names: List[str]) -> Tuple[List[Dict[str, Any]], List[str]]:
        found: List[Dict[str, Any]] = []
        missing: List[str] = []
        for i in range(0, len(names), 75):
            chunk = names[i:i + 75]
            body = json.dumps({'identifiers': [{'name': n} for n in chunk]}).encode('utf-8')
            self._throttle_scryfall()
            try:
                data = self._open('https://api.scryfall.com/cards/collection', data=body, timeout=15)
            except Exception as e:  # noqa: BLE001
                print(f'[draft] Scryfall collection failed: {e}')
                missing.extend(chunk)
                continue
            found.extend(data.get('data', []))
            missing.extend(nf.get('name', '') for nf in data.get('not_found', []))
        return found, missing

    def scryfall_search(self, query: str, max_cards: int = 350) -> List[Dict[str, Any]]:
        url = 'https://api.scryfall.com/cards/search?' + urllib.parse.urlencode(
            {'q': query, 'order': 'edhrec', 'unique': 'cards'})
        cards: List[Dict[str, Any]] = []
        while url and len(cards) < max_cards:
            self._throttle_scryfall()
            try:
                data = self._open(url, timeout=15)
            except Exception as e:  # noqa: BLE001
                print(f'[draft] Scryfall search failed: {e}')
                break
            cards.extend(data.get('data', []))
            url = data.get('next_page') if data.get('has_more') else None
        return cards[:max_cards]

    def recommander_scores(self, commander: str, deck: List[str], candidates: List[str]) -> Optional[Dict[str, float]]:
        """Scores for `candidates` given the cards picked so far (higher = fits the deck better)."""
        if not candidates or time.time() < CardSource._recs_backoff_until:
            return None
        body = json.dumps({
            'card_format': 'name', 'commander': commander, 'deck': deck[:500],
            'candidate_step': {'source': 'explicit', 'parameters': candidates[:1000]},
        }).encode('utf-8')
        try:
            data = self._open(self.RECOMMANDER_URL, data=body, timeout=3)
        except urllib.error.HTTPError as e:
            if e.code in (429, 503):
                CardSource._recs_backoff_until = time.time() + 120
                self.rate_limited = True
            print(f'[draft] Recommander HTTP {e.code}')
            return None
        except Exception as e:  # noqa: BLE001
            print(f'[draft] Recommander failed: {e}')
            return None
        if data.get('result_code') != 'success':
            return None
        return {r['name']: float(r['score']) for r in (data.get('data') or {}).get('recommendations', [])}


# ==========================================
# POOL BUILDING (once per player, at draft start)
# ==========================================

def ci_query(colors: List[str]) -> str:
    ci = ''.join(c.lower() for c in colors if c in 'WUBRG')
    return f'id<={ci}' if ci else 'id:c'


def collect_edhrec_candidates(pages: List[Tuple[str, Optional[Dict[str, Any]]]], include_gc: bool) -> Dict[str, Dict[str, Any]]:
    cands: Dict[str, Dict[str, Any]] = {}
    for tier, page in pages:
        if not page:
            continue
        for cl in page.get('cardlists', []) or []:
            tag = cl.get('tag', '')
            if tag == 'gamechangers' and not include_gc:
                continue
            for cv in cl.get('cardviews', []) or []:
                name = cv.get('name')
                if not name or name in BASIC_LAND_NAMES:
                    continue
                # EDHRec: num_decks = decks with this commander that play the card, potential_decks = all
                # decks with this commander. (Older payloads called the first field "inclusion".)
                playing = cv.get('num_decks') if cv.get('num_decks') is not None else cv.get('inclusion')
                decks = cv.get('potential_decks') or 0
                inc_rate = min(1.0, (playing or 0) / decks) if decks else 0
                c = cands.get(name)
                if c is None:
                    c = cands[name] = {
                        'name': name, 'edhrecType': TAG_TO_TYPE.get(tag),
                        'isLand': tag in ('lands', 'utilitylands'),
                        'synergy': cv.get('synergy') or 0, 'inclusionRate': inc_rate,
                        'tiers': [], 'lists': [],
                    }
                if tier not in c['tiers']:
                    c['tiers'].append(tier)
                if tag not in c['lists']:
                    c['lists'].append(tag)
                c['synergy'] = max(c['synergy'], cv.get('synergy') or 0)
                c['inclusionRate'] = max(c['inclusionRate'], inc_rate)
                if c['edhrecType'] is None and TAG_TO_TYPE.get(tag):
                    c['edhrecType'] = TAG_TO_TYPE[tag]
                if tag in ('lands', 'utilitylands'):
                    c['isLand'] = True
    return cands


def build_player_pool(source: CardSource, commander_slug: str, commander_name: Optional[str],
                      settings: Dict[str, Any], rng: random.Random) -> Dict[str, Any]:
    """Everything needed to draft for one player: commander, candidate spells/lands, targets."""
    k = settings['optionsPerRound']
    spell_need = settings['spellRounds'] * k
    land_need = settings['landRounds'] * k
    bracket = settings['bracket']
    include_gc = settings['includeGameChangers']

    with ThreadPoolExecutor(max_workers=4) as ex:
        f_default = ex.submit(source.edhrec_page, commander_slug, bracket, 'any')
        f_budget = ex.submit(source.edhrec_page, commander_slug, bracket, 'budget')
        f_exp = ex.submit(source.edhrec_page, commander_slug, bracket, 'expensive')
        f_avg = ex.submit(source.average_deck, commander_slug, bracket)
        pages = [('default', f_default.result()), ('budget', f_budget.result()), ('expensive', f_exp.result())]
        avg = f_avg.result() or {}
    weights = avg.get('typeWeights') or dict(DEFAULT_TYPE_WEIGHTS)

    default_page = pages[0][1] or {}
    if not commander_name:
        commander_name = (default_page.get('card') or {}).get('name')
    if not commander_name:
        raise DraftError(f'Could not find commander "{commander_slug}" on EDHRec', 404)

    cands = collect_edhrec_candidates(pages, include_gc)
    avg_names = [n for n in avg.get('cards', []) if n not in BASIC_LAND_NAMES]
    lookup = list(dict.fromkeys([commander_name, COMMAND_TOWER] + list(cands) + avg_names))
    sf_cards, _missing = source.scryfall_collection(lookup)
    by_name: Dict[str, Dict[str, Any]] = {}
    for sf in sf_cards:
        by_name[sf.get('name', '').lower()] = sf
        by_name[sf.get('name', '').split(' // ')[0].lower()] = sf

    def find(name: str) -> Optional[Dict[str, Any]]:
        return by_name.get(name.lower()) or by_name.get(name.split(' // ')[0].lower())

    sf_cmd = find(commander_name)
    if not sf_cmd:
        raise DraftError(f'Could not find commander "{commander_name}" on Scryfall', 404)
    commander = scryfall_to_card(sf_cmd, {'edhrecSlug': commander_slug})
    colors = commander['colorIdentity']
    commander_names = {commander['name'], commander_name, commander['name'].split(' // ')[0]}
    # Command Tower is added automatically in deck building, so it's never offered as a pick.
    sf_tower = find(COMMAND_TOWER)
    command_tower = scryfall_to_card(sf_tower, {'round': -1, 'source': 'auto'}) if sf_tower and colors else None

    def acceptable(card: Dict[str, Any], seen: set) -> bool:
        if card['name'] in seen or card['name'] in commander_names or card['name'] == COMMAND_TOWER or not card['legal']:
            return False
        if (card['gameChanger'] or card['name'] in EXTRA_GAME_CHANGERS) and not include_gc:
            return False
        return all(col in colors for col in card['colorIdentity'])

    spells: List[Dict[str, Any]] = []
    lands: List[Dict[str, Any]] = []
    seen: set = set()
    for name, c in cands.items():
        sf = find(name)
        if not sf:
            continue
        card = scryfall_to_card(sf, {
            'synergy': round(c.get('synergy') or 0, 3), 'inclusionRate': round(c.get('inclusionRate') or 0, 3),
            'tiers': c.get('tiers', []), 'source': 'edhrec',
        })
        if not acceptable(card, seen):
            continue
        seen.add(card['name'])
        (lands if card['type'] == 'Land' else spells).append(card)

    gc_filter = '' if include_gc else ' -is:gamechanger'

    def top_up(target: List[Dict[str, Any]], need: int, query: str, want_land: bool):
        if len(target) >= need:
            return
        for sf in source.scryfall_search(query, max_cards=max(175, (need - len(target)) * 3)):
            card = scryfall_to_card(sf, {'synergy': 0, 'inclusionRate': 0, 'tiers': [], 'source': 'scryfall'})
            if (card['type'] == 'Land') != want_land or not acceptable(card, seen):
                continue
            seen.add(card['name'])
            target.append(card)

    # Keep ~40% spare so weighted selection and adaptation have room to work.
    top_up(spells, int(spell_need * 1.4) + 6, f'{ci_query(colors)} -t:land f:commander{gc_filter}', False)
    top_up(lands, int(land_need * 1.5) + 3, f'{ci_query(colors)} t:land -t:basic f:commander{gc_filter}', True)

    avg_cards = []
    for n in avg.get('cards', []):
        sf = find(n)
        if sf:
            avg_cards.append(scryfall_to_card(sf))
    targets = compute_targets(settings['deckSize'], avg_cards if avg_cards else None,
                              average_deck_size=len(avg.get('cards', [])) or None)
    targets['bracket'] = bracket
    targets['bracketLabel'] = BRACKET_LABELS.get(bracket)
    targets['commanderCmc'] = int(commander.get('cmc') or 0)
    targets['idealRampCmc'] = ideal_ramp_cmcs(commander.get('cmc') or 0)
    targets['recommendedLands'] = recommended_lands([], settings['deckSize'])

    rng.shuffle(spells)
    rng.shuffle(lands)
    return {'commander': commander, 'spells': spells, 'lands': lands, 'typeWeights': weights, 'targets': targets,
            'commandTower': command_tower}


# ==========================================
# OFFER GENERATION (once per player per round)
# ==========================================

def base_weight(card: Dict[str, Any]) -> float:
    """Favor cards that decks with this commander actually play (inclusion) and synergy."""
    inc = max(0.0, min(1.0, card.get('inclusionRate') or 0))
    syn = max(0.0, card.get('synergy') or 0)
    w = (0.08 + inc) ** 1.2 * (1 + 1.6 * syn)
    if card.get('tiers') == ['expensive']:
        w *= 0.7
    if card.get('source') == 'scryfall':
        w *= 0.6
    return w


def adaptive_factor(card: Dict[str, Any], recs: Optional[Dict[str, Any]], coverage: float = 1.0) -> float:
    """Boost cards Recommander says fit the picks so far; gently fade the ones it doesn't list.

    `coverage` is the share of remaining candidates Recommander scored. If its model knows
    little about this pool (low coverage), adaptation is weakened instead of over-narrowing.
    """
    if not recs or not recs.get('scores'):
        return 1.0
    scores = recs['scores']
    picks = recs.get('picks', 0)
    strength = min(2.5, picks / 6.0) * min(1.0, coverage / 0.3)
    top = max(scores.values()) or 1.0
    s = scores.get(card['name'])
    if s is None:
        return max(0.5, 1.0 - 0.03 * picks)
    return 1.0 + strength * max(0.0, s / top)


def weighted_sample(items: List[Dict[str, Any]], weights: List[float], k: int, rng: random.Random) -> List[int]:
    """Indices of k items, sampled without replacement (Efraimidis-Spirakis)."""
    keyed = sorted(((rng.random() ** (1.0 / max(w, 1e-9)), i) for i, w in enumerate(weights)), reverse=True)
    return [i for _, i in keyed[:k]]


def generate_offer(pool: List[Dict[str, Any]], used: set, offered_types: Dict[str, int],
                   type_weights: Optional[Dict[str, float]], recs: Optional[Dict[str, Any]],
                   k: int, rng: random.Random, ideal_ramp: Optional[List[int]] = None) -> List[Dict[str, Any]]:
    candidates = [c for c in pool if c['name'] not in used]
    if not candidates:
        return []
    total_offered = sum(offered_types.values())

    def type_factor(c):
        if not type_weights or c['type'] == 'Land':
            return 1.0
        want = type_weights.get(c['type'], 0.03)
        have = (offered_types.get(c['type'], 0) + 1) / (total_offered + 3)
        return max(0.5, min(2.0, math.sqrt(want / max(have, 0.01))))

    scores = (recs or {}).get('scores') or {}
    coverage = sum(1 for c in candidates if c['name'] in scores) / len(candidates) if scores else 0.0
    ideal = set(ideal_ramp or [])

    def ramp_factor(c):
        # Ramp that curves into the commander (e.g. 2-mana rocks for a 4-drop) shows up more often.
        return 1.35 if ideal and 'ramp' in (c.get('roles') or []) and int(c.get('cmc') or 0) in ideal else 1.0

    weights = [base_weight(c) * adaptive_factor(c, recs, coverage) * type_factor(c) * ramp_factor(c) for c in candidates]
    # Oversample, then keep k with distinct types where possible (variety inside a round).
    picked = [candidates[i] for i in weighted_sample(candidates, weights, min(len(candidates), k * 4), rng)]
    offer: List[Dict[str, Any]] = []
    types = set()
    for c in picked:
        if len(offer) == k:
            break
        if c['type'] not in types or len(types) >= len({p['type'] for p in picked}):
            offer.append(c)
            types.add(c['type'])
    for c in picked:
        if len(offer) == k:
            break
        if c not in offer:
            offer.append(c)
    return offer


def best_offer_index(offers: List[Dict[str, Any]]) -> int:
    """What an expert would auto-pick on timeout: the card most decks with this commander play."""
    if not offers:
        return -1
    return max(range(len(offers)), key=lambda i: ((offers[i].get('inclusionRate') or 0), (offers[i].get('synergy') or 0)))


# ==========================================
# DECK BUILDING (server side: validation + auto-build at the deadline)
# ==========================================

def tower_default(commander: Dict[str, Any], tower: Optional[Dict[str, Any]]) -> bool:
    """Command Tower is included automatically in decks with two or more colors."""
    return bool(tower) and len([c for c in (commander.get('colorIdentity') or []) if c in COLORS]) >= 2


def validate_deck(settings: Dict[str, Any], commander: Dict[str, Any], picked: Dict[int, Dict[str, Any]],
                  keep_rounds: List[int], basics: Dict[str, int], tower: Optional[Dict[str, Any]] = None,
                  include_tower: bool = False) -> Dict[str, Any]:
    keep = []
    seen = set()
    for r in keep_rounds:
        r = int(r)
        if r in seen:
            raise DraftError(f'Round {r} listed twice')
        if r not in picked:
            raise DraftError(f'No card picked in round {r}')
        seen.add(r)
        keep.append(picked[r])
    allowed_basics = set(commander.get('colorIdentity') or []) | {'C'}
    clean_basics: Dict[str, int] = {}
    for color, count in (basics or {}).items():
        try:
            count = int(count)
        except (TypeError, ValueError):
            raise DraftError(f'Invalid basic land count for {color}')
        if count < 0:
            raise DraftError('Basic land counts must be >= 0')
        if count == 0:
            continue
        if color not in BASIC_FOR_COLOR or color not in allowed_basics:
            raise DraftError(f'{BASIC_FOR_COLOR.get(color, color)} is outside your color identity')
        clean_basics[color] = count
    if include_tower:
        if not tower:
            raise DraftError('Command Tower needs a commander with at least one color')
        keep.append(dict(tower, round=-1))
    total = 1 + len(keep) + sum(clean_basics.values())
    if total != settings['deckSize']:
        raise DraftError(f'Deck has {total} cards, needs exactly {settings["deckSize"]}')
    return {'cards': keep, 'basics': clean_basics, 'total': total}


def color_pips(card: Dict[str, Any]) -> Dict[str, float]:
    pips = {c: 0.0 for c in COLORS}
    cost = (card.get('manaCost') or '').split('//')[0]
    for sym in cost.replace('}', '').split('{')[1:]:
        cols = [c for c in sym.split('/') if c in COLORS]
        for c in cols:
            pips[c] += 1.0 / len(cols)
    return pips


def apportion(count: int, weights: Dict[str, float]) -> Dict[str, int]:
    out = {k: 0 for k in weights}
    total = sum(w for w in weights.values() if w > 0)
    if count <= 0 or total <= 0:
        return out
    exact = [(k, count * w / total) for k, w in weights.items() if w > 0]
    used = 0
    for k, v in exact:
        out[k] = int(v)
        used += out[k]
    exact.sort(key=lambda kv: kv[1] - int(kv[1]), reverse=True)
    i = 0
    while used < count:
        out[exact[i % len(exact)][0]] += 1
        used += 1
        i += 1
    return out


def recommended_lands(spells: List[Dict[str, Any]], deck_size: int) -> int:
    """39 lands per 99 non-commander cards (the user's rule), scaled: 23 at 60 cards, 39 at 100."""
    return int(round(LANDS_PER_99 * (deck_size - 1) / 99))


def basics_split(commander: Dict[str, Any], spells: List[Dict[str, Any]], count: int) -> Dict[str, int]:
    identity = [c for c in COLORS if c in (commander.get('colorIdentity') or [])]
    if not identity:
        return {'C': count} if count > 0 else {}
    pips = {c: 0.5 for c in identity}
    for card in spells + [commander, commander, commander]:
        p = color_pips(card)
        for c in identity:
            pips[c] += p[c]
    return {c: n for c, n in apportion(count, pips).items() if n}


def keep_score(card: Dict[str, Any]) -> float:
    return 1.5 * (card.get('synergy') or 0) + (card.get('inclusionRate') or 0) - (0.05 if card.get('autoPicked') else 0)


def auto_build(settings: Dict[str, Any], commander: Dict[str, Any], picked: Dict[int, Dict[str, Any]],
               saved: Optional[Dict[str, Any]] = None,
               tower: Optional[Dict[str, Any]] = None) -> Tuple[List[int], Dict[str, int], bool]:
    """A legal deck from the player's picks: their saved choices if any, adjusted to the exact size.

    Returns (kept rounds, basics, include Command Tower).
    """
    deck_size = settings['deckSize']
    identity = set(commander.get('colorIdentity') or []) | {'C'}
    include_tower = tower_default(commander, tower)
    if saved and saved.get('commandTower') is not None:
        include_tower = bool(saved['commandTower']) and bool(tower)
    extra = 1 if include_tower else 0
    if saved:
        keep = [int(r) for r in saved.get('keepRounds', []) if int(r) in picked]
        basics = {c: max(0, int(n)) for c, n in (saved.get('basics') or {}).items() if c in identity and int(n) > 0}
    else:
        keep = sorted(picked)
        spells = [picked[r] for r in keep if picked[r]['type'] != 'Land']
        lands = [r for r in keep if picked[r]['type'] == 'Land']
        basics = basics_split(commander, spells, max(0, recommended_lands(spells, deck_size) - len(lands) - extra))
    total = 1 + extra + len(keep) + sum(basics.values())
    # Too many cards: cut the weakest spells first (players expect to cut spells, not lands).
    while total > deck_size:
        spells_kept = [r for r in keep if picked[r]['type'] != 'Land']
        if spells_kept:
            keep.remove(min(spells_kept, key=lambda r: keep_score(picked[r])))
        elif basics:
            biggest = max(basics, key=basics.get)
            basics[biggest] -= 1
            if not basics[biggest]:
                del basics[biggest]
        else:
            keep.pop()
        total -= 1
    # Too few: fill with basics in the deck's color ratio.
    if total < deck_size:
        spells = [picked[r] for r in keep if picked[r]['type'] != 'Land']
        for c, n in basics_split(commander, spells, deck_size - total).items():
            basics[c] = basics.get(c, 0) + n
    return sorted(keep), basics, include_tower


def deck_list_text(commander: Dict[str, Any], cards: List[Dict[str, Any]], basics: Dict[str, int]) -> str:
    lines = [f'1 {commander["name"]}']
    for c in sorted(cards, key=lambda c: (TYPE_ORDER.index(c['type']) if c['type'] in TYPE_ORDER else 99, c['cmc'], c['name'])):
        lines.append(f'1 {c["name"]}')
    for color in ['W', 'U', 'B', 'R', 'G', 'C']:
        if basics.get(color):
            lines.append(f'{basics[color]} {BASIC_FOR_COLOR[color]}')
    return '\n'.join(lines)


# ==========================================
# ENGINE
# ==========================================

def _code(n: int, alphabet: str = string.ascii_uppercase + string.digits) -> str:
    return ''.join(random.SystemRandom().choice(alphabet) for _ in range(n))


class DraftEngine:
    def __init__(self, store, source: Optional[CardSource] = None, clock: Callable[[], float] = time.time,
                 pool_builder: Optional[Callable] = None):
        self.store = store
        self.source = source or CardSource()
        self.clock = clock
        self.pool_builder = pool_builder or build_player_pool

    # ---------- keys ----------
    @staticmethod
    def _k_meta(d): return f'draft:{d}:meta'
    @staticmethod
    def _k_pool(d, p): return f'draft:{d}:pool:{p}'
    @staticmethod
    def _k_offers(d, p): return f'draft:{d}:offers:{p}'
    @staticmethod
    def _k_picks(d, p): return f'draft:{d}:picks:{p}'
    @staticmethod
    def _k_recs(d, p): return f'draft:{d}:recs:{p}'
    @staticmethod
    def _k_build(d, p): return f'draft:{d}:build:{p}'
    @staticmethod
    def _k_deck(d, p): return f'draft:{d}:deck:{p}'
    @staticmethod
    def _k_adv(d, r): return f'draft:{d}:adv:{r}'
    @staticmethod
    def _k_share(code): return f'deck:{code}'

    def _load_meta(self, draft_id: str) -> Dict[str, Any]:
        raw = self.store.get(self._k_meta(draft_id))
        if not raw:
            raise DraftError('Draft not found or expired', 404)
        return json.loads(raw)

    def _save_meta(self, meta: Dict[str, Any]) -> None:
        self.store.set(self._k_meta(meta['id']), json.dumps(meta), ex=DRAFT_TTL)

    def _player(self, meta: Dict[str, Any], player_id: Optional[str]) -> Optional[Dict[str, Any]]:
        return next((p for p in meta['players'] if p['id'] == player_id), None)

    # ---------- creation ----------
    def create_draft(self, players: List[Dict[str, Any]], raw_settings: Optional[Dict[str, Any]] = None,
                     session_code: Optional[str] = None) -> Dict[str, Any]:
        if not players:
            raise DraftError('A draft needs at least one player')
        settings = normalize_settings(raw_settings)
        draft_id = _code(8)
        seed = random.SystemRandom().randrange(2 ** 31)

        def build(p):
            rng = random.Random(f'{seed}:{p["id"]}')
            return self.pool_builder(self.source, p['commanderSlug'], p.get('commanderName'), settings, rng)

        with ThreadPoolExecutor(max_workers=min(4, len(players))) as ex:
            results = list(ex.map(build, players))

        total_rounds = settings['spellRounds'] + settings['landRounds']
        now = self.clock()
        meta_players = []
        for p, res in zip(players, results):
            pool = {'spells': res['spells'], 'lands': res['lands'], 'typeWeights': res['typeWeights'],
                    'idealRampCmc': (res.get('targets') or {}).get('idealRampCmc', [])}
            self.store.set(self._k_pool(draft_id, p['id']), json.dumps(pool), ex=DRAFT_TTL)
            meta_players.append({
                'id': p['id'], 'name': p.get('name') or 'Player', 'number': p.get('number'),
                'commander': res['commander'], 'perks': p.get('perks', []), 'targets': res['targets'],
                'commandTower': res.get('commandTower'),
            })

        meta = {
            'id': draft_id, 'sessionCode': session_code, 'seed': seed,
            'settings': settings, 'players': meta_players,
            'phase': 'drafting', 'round': 0, 'totalRounds': total_rounds,
            'roundStartedAt': now + settings['startDelaySeconds'],
            'createdAt': now, 'buildStartedAt': None, 'buildDeadline': None,
        }
        self._save_meta(meta)
        for p in meta_players:      # round 0 is ready before the countdown ends
            self.ensure_offers(meta, p['id'], 0)
        return meta

    # ---------- offers ----------
    def round_kind(self, meta: Dict[str, Any], r: int) -> str:
        return 'spell' if r < meta['settings']['spellRounds'] else 'land'

    def ensure_offers(self, meta: Dict[str, Any], player_id: str, r: int) -> List[Dict[str, Any]]:
        """This player's offers for round r, generating them on first use (first writer wins)."""
        key = self._k_offers(meta['id'], player_id)
        existing = self.store.hget(key, str(r))
        if existing is not None:
            return json.loads(existing)
        pool = json.loads(self.store.get(self._k_pool(meta['id'], player_id)) or '{}')
        history = self.store.hgetall(key)
        used = set()
        offered_types: Dict[str, int] = {}
        for raw in history.values():
            for c in json.loads(raw):
                used.add(c['name'])
                offered_types[c['type']] = offered_types.get(c['type'], 0) + 1
        recs_raw = self.store.get(self._k_recs(meta['id'], player_id)) if meta['settings'].get('adaptive', True) else None
        recs = json.loads(recs_raw) if recs_raw else None
        rng = random.Random(f'{meta["seed"]}:{player_id}:{r}')
        kind = self.round_kind(meta, r)
        k = meta['settings']['optionsPerRound']
        if kind == 'spell':
            offer = generate_offer(pool.get('spells', []), used, offered_types, pool.get('typeWeights'), recs, k, rng,
                                   ideal_ramp=pool.get('idealRampCmc'))
        else:
            offer = generate_offer(pool.get('lands', []), used, {}, None, recs, k, rng)
        self.store.hsetnx(key, str(r), json.dumps(offer))
        self.store.expire(key, DRAFT_TTL)
        return json.loads(self.store.hget(key, str(r)) or '[]')

    def _recs_allowed(self) -> bool:
        """Global (cross-draft, cross-instance) budget for Recommander calls, plus backoff after a 429."""
        if self.store.get('recs:backoff'):
            return False
        minute = int(self.clock() // 60)
        for slot in range(RECS_CALLS_PER_MINUTE):
            if self.store.set_nx(f'recs:slot:{minute}:{slot}', '1', ex=120):
                return True
        return False

    def refresh_recs(self, meta: Dict[str, Any], player_id: str) -> None:
        """Ask Recommander how well the remaining pool fits this player's picks (used for later offers)."""
        if not meta['settings'].get('adaptive', True):
            return
        me = self._player(meta, player_id)
        picked = self._picked_cards(meta['id'], player_id)
        if not me or not picked:
            return
        # Every RECS_EVERY_PICKS picks is plenty: offers lean on the latest scores until the next refresh.
        if len(picked) < RECS_EVERY_PICKS or len(picked) % RECS_EVERY_PICKS:
            return
        if not self._recs_allowed():
            return
        pool = json.loads(self.store.get(self._k_pool(meta['id'], player_id)) or '{}')
        offered = {c['name'] for raw in self.store.hgetall(self._k_offers(meta['id'], player_id)).values() for c in json.loads(raw)}
        remaining = [c['name'] for c in pool.get('spells', []) + pool.get('lands', []) if c['name'] not in offered]
        scores = self.source.recommander_scores(me['commander']['name'], [c['name'] for c in picked.values()], remaining)
        if getattr(self.source, 'rate_limited', False):
            self.store.set('recs:backoff', '1', ex=120)
            self.source.rate_limited = False
        if scores is not None:
            self.store.set(self._k_recs(meta['id'], player_id),
                           json.dumps({'scores': scores, 'picks': len(picked), 'at': self.clock()}), ex=DRAFT_TTL)

    # ---------- round logic ----------
    def _deadline(self, meta: Dict[str, Any]) -> Optional[float]:
        secs = meta['settings']['pickSeconds']
        return meta['roundStartedAt'] + secs if secs else None

    def _picked_flags(self, meta: Dict[str, Any], r: int) -> List[bool]:
        pairs = [(self._k_picks(meta['id'], p['id']), str(r)) for p in meta['players']]
        return [v is not None for v in self.store.multi_hget(pairs)]

    def _maybe_advance(self, meta: Dict[str, Any]) -> Dict[str, Any]:
        """Advance through every finished round (and finish building at the deadline)."""
        for _ in range(meta['totalRounds'] + 2):
            now = self.clock()
            if meta['phase'] == 'building':
                return self._maybe_finish_building(meta, now)
            if meta['phase'] != 'drafting':
                return meta
            r = meta['round']
            flags = self._picked_flags(meta, r)
            # Picks are accepted slightly before the official start (clock jitter), so "everyone
            # has picked" ends the round even if the start time hasn't quite arrived.
            if now < meta['roundStartedAt'] and not all(flags):
                return meta
            deadline = self._deadline(meta)
            timed_out = deadline is not None and now > deadline + PICK_GRACE_SECONDS
            if not (all(flags) or timed_out):
                return meta
            if not self.store.set_nx(self._k_adv(meta['id'], r), '1', ex=DRAFT_TTL):
                time.sleep(0.05)   # someone else is advancing this round; read their result
                return self._load_meta(meta['id'])
            for p, has_pick in zip(meta['players'], flags):
                if not has_pick:
                    offers = self.ensure_offers(meta, p['id'], r)
                    self.store.hsetnx(self._k_picks(meta['id'], p['id']), str(r), f'{best_offer_index(offers)}:auto')
                    self.store.expire(self._k_picks(meta['id'], p['id']), DRAFT_TTL)
            # If the round timed out while nobody was watching, keep the timeline continuous.
            base = deadline + PICK_GRACE_SECONDS if (timed_out and deadline and now - deadline > 10) else now
            if r + 1 >= meta['totalRounds']:
                meta['phase'] = 'building'
                meta['round'] = meta['totalRounds']
                meta['buildStartedAt'] = base
                secs = meta['settings'].get('buildSeconds', 0)
                meta['buildDeadline'] = base + secs if secs else None
            else:
                meta['round'] = r + 1
                meta['roundStartedAt'] = base + ROUND_GAP_SECONDS
            self._save_meta(meta)
        return meta

    def _maybe_finish_building(self, meta: Dict[str, Any], now: float) -> Dict[str, Any]:
        deadline = meta.get('buildDeadline')
        if not deadline or now <= deadline + BUILD_GRACE_SECONDS or meta.get('buildFinalized'):
            return meta
        if not self.store.set_nx(f'draft:{meta["id"]}:autofinal', '1', ex=DRAFT_TTL):
            time.sleep(0.05)
            return self._load_meta(meta['id'])
        for p in meta['players']:
            if self.store.get(self._k_deck(meta['id'], p['id'])):
                continue
            picked = self._picked_cards(meta['id'], p['id'])
            saved_raw = self.store.get(self._k_build(meta['id'], p['id']))
            keep, basics, tower = auto_build(meta['settings'], p['commander'], picked,
                                             json.loads(saved_raw) if saved_raw else None, p.get('commandTower'))
            self._store_deck(meta, p, picked, keep, basics, auto=True, include_tower=tower)
        meta['buildFinalized'] = True
        self._save_meta(meta)
        return meta

    # ---------- reads ----------
    def _picks(self, draft_id: str, player_id: str) -> Dict[int, Tuple[int, bool]]:
        out = {}
        for r, v in self.store.hgetall(self._k_picks(draft_id, player_id)).items():
            idx, _, flag = v.partition(':')
            out[int(r)] = (int(idx), flag == 'auto')
        return out

    def _picked_cards(self, draft_id: str, player_id: str) -> Dict[int, Dict[str, Any]]:
        picks = self._picks(draft_id, player_id)
        offers = self.store.hgetall(self._k_offers(draft_id, player_id))
        cards = {}
        for r, (idx, auto) in picks.items():
            row = json.loads(offers.get(str(r), '[]'))
            if 0 <= idx < len(row):
                cards[r] = dict(row[idx], round=r, autoPicked=auto)
        return cards

    def get_state(self, draft_id: str, player_id: Optional[str], include_pool: bool = False) -> Dict[str, Any]:
        meta = self._maybe_advance(self._load_meta(draft_id))
        now = self.clock()
        me = self._player(meta, player_id)
        r = meta['round']
        drafting = meta['phase'] == 'drafting'

        pick_flags = self._picked_flags(meta, r) if drafting else [True] * len(meta['players'])
        deck_raw = self.store.multi_get([self._k_deck(draft_id, p['id']) for p in meta['players']])
        decks = [json.loads(d) if d else None for d in deck_raw]
        all_final = all(d is not None for d in decks)
        phase = 'complete' if meta['phase'] == 'building' and all_final else meta['phase']

        state: Dict[str, Any] = {
            'draftId': draft_id, 'serverNow': now, 'phase': phase,
            'settings': meta['settings'], 'round': r, 'totalRounds': meta['totalRounds'],
            'roundKind': self.round_kind(meta, r) if drafting else None,
            'roundStartedAt': meta['roundStartedAt'] if drafting else None,
            'deadline': self._deadline(meta) if drafting else None,
            'buildDeadline': meta.get('buildDeadline') if phase == 'building' else None,
            'sessionCode': meta.get('sessionCode'),
            'players': [{
                'id': p['id'], 'name': p['name'], 'number': p.get('number'),
                'commander': {k: p['commander'].get(k) for k in ('name', 'image', 'artCrop', 'colorIdentity')},
                'pickedThisRound': pick_flags[i],
                'finalized': decks[i] is not None,
                'deckCode': decks[i]['code'] if decks[i] else None,
                'isYou': p['id'] == player_id,
            } for i, p in enumerate(meta['players'])],
        }
        if me:
            state['you'] = {'id': me['id'], 'name': me['name'], 'commander': me['commander'],
                            'perks': me.get('perks', []), 'targets': me.get('targets'),
                            'commandTower': me.get('commandTower')}
            picks = self._picks(draft_id, me['id'])
            state['picks'] = {str(k): {'index': v[0], 'auto': v[1]} for k, v in picks.items()}
            if drafting:
                offers = self.ensure_offers(meta, me['id'], r)   # generated during the gap, revealed at start
                if now >= meta['roundStartedAt'] - 0.3:
                    state['offers'] = offers
            if include_pool or phase in ('building', 'complete'):
                state['pool'] = [c for _, c in sorted(self._picked_cards(draft_id, me['id']).items())]
            if phase == 'building':
                saved = self.store.get(self._k_build(draft_id, me['id']))
                state['savedBuild'] = json.loads(saved) if saved else None
            myi = meta['players'].index(me)
            if decks[myi]:
                state['deck'] = decks[myi]
        return state

    # ---------- writes ----------
    def submit_pick(self, draft_id: str, player_id: str, round_idx: int, index: int) -> Dict[str, Any]:
        meta = self._maybe_advance(self._load_meta(draft_id))
        if not self._player(meta, player_id):
            raise DraftError('You are not in this draft', 403)
        if meta['phase'] != 'drafting':
            raise DraftError('The draft rounds are over', 409)
        now = self.clock()
        if round_idx != meta['round']:
            raise DraftError(f'Round {round_idx} is not the current round ({meta["round"]})', 409)
        if now < meta['roundStartedAt'] - 0.3:
            raise DraftError('This round has not started yet', 409)
        deadline = self._deadline(meta)
        if deadline is not None and now > deadline + PICK_GRACE_SECONDS:
            raise DraftError('Time is up for this round', 409)
        offers = self.ensure_offers(meta, player_id, round_idx)
        if not (0 <= index < len(offers)):
            raise DraftError('Invalid card choice')
        accepted = self.store.hsetnx(self._k_picks(draft_id, player_id), str(round_idx), str(index))
        self.store.expire(self._k_picks(draft_id, player_id), DRAFT_TTL)
        if accepted and round_idx + 1 < meta['totalRounds']:
            self.refresh_recs(meta, player_id)
        state = self.get_state(draft_id, player_id)
        state['pickAccepted'] = accepted
        return state

    def save_build(self, draft_id: str, player_id: str, keep_rounds: List[int], basics: Dict[str, int],
                   command_tower: Optional[bool] = None) -> Dict[str, Any]:
        """Autosave of the deck builder, used if the build timer runs out before the player finishes."""
        meta = self._maybe_advance(self._load_meta(draft_id))
        if not self._player(meta, player_id):
            raise DraftError('You are not in this draft', 403)
        if meta['phase'] != 'building' or meta.get('buildFinalized'):
            return {'saved': False}
        clean = {'keepRounds': [int(r) for r in keep_rounds][:200],
                 'basics': {str(c): max(0, min(99, int(n))) for c, n in (basics or {}).items() if c in BASIC_FOR_COLOR},
                 'commandTower': None if command_tower is None else bool(command_tower)}
        self.store.set(self._k_build(draft_id, player_id), json.dumps(clean), ex=DRAFT_TTL)
        return {'saved': True}

    def _store_deck(self, meta, me, picked, keep_rounds, basics, auto=False, deck_name=None,
                    include_tower=False) -> Dict[str, Any]:
        result = validate_deck(meta['settings'], me['commander'], picked, keep_rounds, basics,
                               me.get('commandTower'), include_tower)
        existing = self.store.get(self._k_deck(meta['id'], me['id']))
        code = json.loads(existing)['code'] if existing else _code(8)
        keep_set = {int(x) for x in keep_rounds}
        cut = [c for r, c in sorted(picked.items()) if r not in keep_set]
        deck = {
            'code': code, 'draftId': meta['id'], 'playerId': me['id'], 'playerName': me['name'],
            'name': (deck_name or f"{me['commander']['name']} Draft")[:80],
            'commander': me['commander'], 'cards': result['cards'], 'basics': result['basics'],
            'cut': cut, 'deckSize': meta['settings']['deckSize'], 'createdAt': self.clock(),
            'autoBuilt': auto, 'targets': me.get('targets'),
            'deckList': deck_list_text(me['commander'], result['cards'], result['basics']),
        }
        payload = json.dumps(deck)
        self.store.set(self._k_deck(meta['id'], me['id']), payload, ex=DRAFT_TTL)
        self.store.set(self._k_share(code), payload, ex=DECK_TTL)
        return deck

    def finalize(self, draft_id: str, player_id: str, keep_rounds: List[int], basics: Dict[str, int],
                 deck_name: Optional[str] = None, command_tower: Optional[bool] = None) -> Dict[str, Any]:
        meta = self._maybe_advance(self._load_meta(draft_id))
        me = self._player(meta, player_id)
        if not me:
            raise DraftError('You are not in this draft', 403)
        if meta['phase'] != 'building':
            raise DraftError('Deck building has not started yet', 409)
        deadline = meta.get('buildDeadline')
        if meta.get('buildFinalized') or (deadline and self.clock() > deadline + BUILD_GRACE_SECONDS):
            existing = self.store.get(self._k_deck(draft_id, player_id))
            if existing:
                return json.loads(existing)   # time ran out: the auto-built deck stands
            raise DraftError('Deck building time is over', 409)
        picked = self._picked_cards(draft_id, player_id)
        include_tower = tower_default(me['commander'], me.get('commandTower')) if command_tower is None else bool(command_tower)
        return self._store_deck(meta, me, picked, keep_rounds, basics, deck_name=deck_name, include_tower=include_tower)

    def get_shared_deck(self, code: str) -> Dict[str, Any]:
        raw = self.store.get(self._k_share(code.upper()))
        if not raw:
            raise DraftError('Deck not found or expired', 404)
        return json.loads(raw)
