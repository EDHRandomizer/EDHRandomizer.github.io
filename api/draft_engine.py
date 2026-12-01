"""
Arena-style draft engine.

A draft has N players (1 for solo). Every player drafted a commander in the
lobby. The engine pre-generates each player's offers (3 cards per round, no
duplicates across the whole draft), then runs synced rounds:

    countdown -> spell rounds -> land rounds -> building -> complete

Rounds are synced across players: a round ends when everyone has picked or the
round timer (plus a small grace period) runs out, in which case missing picks
are made at random. Advancement happens lazily whenever any client talks to the
server, so it works on stateless serverless functions.

Concurrency model (safe on Redis without transactions):
- picks are stored with HSETNX (first write wins: player pick vs. auto-pick)
- round advancement is guarded by SET NX on a per-round lock key
- only the advancer writes the meta document
"""

import json
import math
import random
import string
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple

DRAFT_TTL = 48 * 60 * 60          # draft data lives 48h
DECK_TTL = 90 * 24 * 60 * 60      # shared decks live 90 days
PICK_GRACE_SECONDS = 1.5          # accept picks this long after the deadline
ROUND_GAP_SECONDS = 1.2           # pause between rounds for the pick animation

DEFAULT_SETTINGS = {
    'deckSize': 60,
    'spellRounds': 40,
    'landRounds': 6,
    'optionsPerRound': 3,
    'pickSeconds': 30,         # 0 = untimed
    'startDelaySeconds': 5,
    'bracket': 'any',
    'includeGameChangers': False,
}

SETTING_LIMITS = {
    'deckSize': (40, 100),
    'spellRounds': (1, 99),
    'landRounds': (0, 15),
    'optionsPerRound': (2, 5),
    'pickSeconds': (0, 300),
    'startDelaySeconds': (0, 30),
}

BASIC_LAND_NAMES = {
    'Plains', 'Island', 'Swamp', 'Mountain', 'Forest', 'Wastes',
    'Snow-Covered Plains', 'Snow-Covered Island', 'Snow-Covered Swamp',
    'Snow-Covered Mountain', 'Snow-Covered Forest', 'Snow-Covered Wastes',
}

BASIC_FOR_COLOR = {'W': 'Plains', 'U': 'Island', 'B': 'Swamp', 'R': 'Mountain', 'G': 'Forest', 'C': 'Wastes'}

TYPE_ORDER = ['Creature', 'Planeswalker', 'Battle', 'Instant', 'Sorcery', 'Artifact', 'Enchantment', 'Land']

TAG_TO_TYPE = {
    'creatures': 'Creature', 'instants': 'Instant', 'sorceries': 'Sorcery',
    'enchantments': 'Enchantment', 'planeswalkers': 'Planeswalker', 'battles': 'Battle',
    'manaartifacts': 'Artifact', 'utilityartifacts': 'Artifact',
    'lands': 'Land', 'utilitylands': 'Land',
}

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
    if 'includeGameChangers' in raw:
        settings['includeGameChangers'] = bool(raw['includeGameChangers'])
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
    card = {
        'name': sf.get('name', ''),
        'manaCost': sf.get('mana_cost') if sf.get('mana_cost') is not None else face.get('mana_cost', ''),
        'cmc': sf.get('cmc', 0),
        'typeLine': type_line,
        'type': primary_type(face.get('type_line') or type_line),
        'colors': sf.get('colors') if sf.get('colors') is not None else face.get('colors', []),
        'colorIdentity': sf.get('color_identity', []),
        'producedMana': sf.get('produced_mana', []),
        'oracleText': sf.get('oracle_text') or face.get('oracle_text') or '',
        'rarity': sf.get('rarity', ''),
        'image': images.get('normal', ''),
        'imageLarge': images.get('large', ''),
        'artCrop': images.get('art_crop', ''),
        'imageBack': back_images.get('normal', ''),
        'price': (sf.get('prices') or {}).get('usd'),
        'scryfallUri': sf.get('scryfall_uri', ''),
        'gameChanger': bool(sf.get('game_changer')),
        'legal': (sf.get('legalities') or {}).get('commander', 'legal') == 'legal',
    }
    if extra:
        card.update(extra)
    return card


class CardSource:
    """Network access for pool building (EDHRec + Scryfall). Swapped for a fake in tests."""

    USER_AGENT = 'EDHRandomizerAPI/1.0 (+https://edhrandomizer.github.io)'
    _scryfall_lock = threading.Lock()
    _last_scryfall = 0.0

    def _open(self, url: str, data: Optional[bytes] = None, timeout: int = 10):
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

    def edhrec_page(self, slug: str, bracket, budget: str) -> Optional[Dict[str, Any]]:
        bracket_path = {1: '/exhibition', 2: '/core', 3: '/upgraded', 4: '/optimized', 5: '/cedh'}.get(bracket, '')
        budget_path = {'budget': '/budget', 'expensive': '/expensive'}.get(budget, '')
        url = f'https://json.edhrec.com/pages/commanders/{slug}{bracket_path}{budget_path}.json'
        try:
            data = self._open(url)
            return data.get('container', {}).get('json_dict')
        except Exception as e:
            print(f'[draft] EDHRec fetch failed {url}: {e}')
            return None

    def type_weights(self, slug: str, bracket) -> Optional[Dict[str, float]]:
        bracket_path = {1: '/exhibition', 2: '/core', 3: '/upgraded', 4: '/optimized', 5: '/cedh'}.get(bracket, '')
        url = f'https://json.edhrec.com/pages/average-decks/{slug}{bracket_path}.json'
        try:
            data = self._open(url)
        except Exception as e:
            print(f'[draft] average deck fetch failed {url}: {e}')
            return None
        counts = {
            'Creature': data.get('creature', 0), 'Instant': data.get('instant', 0),
            'Sorcery': data.get('sorcery', 0), 'Artifact': data.get('artifact', 0),
            'Enchantment': data.get('enchantment', 0), 'Planeswalker': data.get('planeswalker', 0),
            'Battle': data.get('battle', 0),
        }
        total = sum(counts.values())
        return {k: v / total for k, v in counts.items()} if total else None

    def scryfall_collection(self, names: List[str]) -> Tuple[List[Dict[str, Any]], List[str]]:
        found: List[Dict[str, Any]] = []
        missing: List[str] = []
        for i in range(0, len(names), 75):
            chunk = names[i:i + 75]
            body = json.dumps({'identifiers': [{'name': n} for n in chunk]}).encode('utf-8')
            self._throttle_scryfall()
            try:
                data = self._open('https://api.scryfall.com/cards/collection', data=body, timeout=15)
            except Exception as e:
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
            except Exception as e:
                print(f'[draft] Scryfall search failed: {e}')
                break
            cards.extend(data.get('data', []))
            url = data.get('next_page') if data.get('has_more') else None
        return cards[:max_cards]


# ==========================================
# POOL + OFFER GENERATION
# ==========================================

def ci_query(colors: List[str]) -> str:
    ci = ''.join(c.lower() for c in colors if c in 'WUBRG')
    return f'id<={ci}' if ci else 'id:c'


def candidate_weight(c: Dict[str, Any]) -> float:
    syn = c.get('synergy') or 0
    inc = c.get('inclusionRate') or 0
    w = 0.35 + inc + 0.8 * max(syn, 0)
    if c.get('tiers') == ['expensive']:
        w *= 0.6   # pricier-only cards show up a bit less often
    return w


def weighted_order(items: List[Dict[str, Any]], weight_fn: Callable, rng: random.Random, limit: int) -> List[Dict[str, Any]]:
    """Weighted sampling without replacement (Efraimidis-Spirakis keys)."""
    keyed = []
    for it in items:
        w = max(weight_fn(it), 1e-6)
        keyed.append((rng.random() ** (1.0 / w), it))
    keyed.sort(key=lambda x: x[0], reverse=True)
    return [it for _, it in keyed[:limit]]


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
                decks = cv.get('potential_decks') or cv.get('num_decks') or 0
                inc_rate = (cv.get('inclusion') or 0) / decks if decks else 0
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


def arrange_rounds(cards: List[Dict[str, Any]], rounds: int, k: int, type_weights: Optional[Dict[str, float]], rng: random.Random) -> List[List[Dict[str, Any]]]:
    """Group an ordered card list into rounds of k, preferring different types inside a round."""
    remaining = list(cards)
    out: List[List[Dict[str, Any]]] = []
    for _ in range(rounds):
        offer: List[Dict[str, Any]] = []
        used_types = set()
        for _slot in range(k):
            if not remaining:
                break
            pick_idx = 0
            if type_weights:
                available: Dict[str, int] = {}
                for c in remaining:
                    available[c['type']] = available.get(c['type'], 0) + 1
                types = [t for t in available if t not in used_types] or list(available)
                # Weight by the deck's type mix, nudged toward types with more cards left
                # so no type gets stranded at the end of the draft.
                weights = [max(type_weights.get(t, 0.03), 0.01) * math.sqrt(available[t]) for t in types]
                target = rng.choices(types, weights=weights)[0]
                pick_idx = next(i for i, c in enumerate(remaining) if c['type'] == target)
            card = remaining.pop(pick_idx)
            used_types.add(card['type'])
            offer.append(card)
        out.append(offer)
    return out


def build_player_offers(source: CardSource, commander_slug: str, commander_name: Optional[str],
                        settings: Dict[str, Any], rng: random.Random) -> Dict[str, Any]:
    """Fetch the commander's card pool and generate every round's offers for one player."""
    k = settings['optionsPerRound']
    spell_need = settings['spellRounds'] * k
    land_need = settings['landRounds'] * k
    bracket = settings['bracket']
    include_gc = settings['includeGameChangers']

    with ThreadPoolExecutor(max_workers=4) as ex:
        f_default = ex.submit(source.edhrec_page, commander_slug, bracket, 'any')
        f_budget = ex.submit(source.edhrec_page, commander_slug, bracket, 'budget')
        f_exp = ex.submit(source.edhrec_page, commander_slug, bracket, 'expensive')
        f_weights = ex.submit(source.type_weights, commander_slug, bracket)
        pages = [('default', f_default.result()), ('budget', f_budget.result()), ('expensive', f_exp.result())]
        weights = f_weights.result() or dict(DEFAULT_TYPE_WEIGHTS)

    default_page = pages[0][1] or {}
    if not commander_name:
        commander_name = (default_page.get('card') or {}).get('name')
    if not commander_name:
        raise DraftError(f'Could not find commander "{commander_slug}" on EDHRec', 404)

    sf_cmd, _ = source.scryfall_collection([commander_name])
    if not sf_cmd:
        raise DraftError(f'Could not find commander "{commander_name}" on Scryfall', 404)
    commander = scryfall_to_card(sf_cmd[0], {'edhrecSlug': commander_slug})
    colors = commander['colorIdentity']
    commander_names = {commander['name'], commander_name}

    cands = collect_edhrec_candidates(pages, include_gc)
    for n in list(cands):
        if n in commander_names or n.split(' // ')[0] in commander_names:
            del cands[n]
    spell_cands = [c for c in cands.values() if not c['isLand']]
    land_cands = [c for c in cands.values() if c['isLand']]

    # Re-weight so each type's share of offers follows the average deck.
    type_share: Dict[str, int] = {}
    for c in spell_cands:
        type_share[c['edhrecType'] or 'Other'] = type_share.get(c['edhrecType'] or 'Other', 0) + 1

    def spell_weight(c):
        t = c['edhrecType'] or 'Other'
        tw = weights.get(t, 0.05)
        return candidate_weight(c) * tw / max(type_share.get(t, 1), 1) * 100

    def enrich(ordered: List[Dict[str, Any]], kind: str) -> List[Dict[str, Any]]:
        if not ordered:
            return []
        sf_cards, _missing = source.scryfall_collection([c['name'] for c in ordered])
        by_name: Dict[str, Dict[str, Any]] = {}
        for sf in sf_cards:
            by_name[sf.get('name', '').lower()] = sf
            by_name[sf.get('name', '').split(' // ')[0].lower()] = sf
        out = []
        for c in ordered:
            sf = by_name.get(c['name'].lower()) or by_name.get(c['name'].split(' // ')[0].lower())
            if not sf:
                continue
            card = scryfall_to_card(sf, {
                'synergy': round(c.get('synergy') or 0, 3),
                'inclusionRate': round(c.get('inclusionRate') or 0, 3),
                'tiers': c.get('tiers', []), 'source': 'edhrec', 'kind': kind,
            })
            out.append(card)
        return out

    def acceptable(card: Dict[str, Any], seen: set, kind: str) -> bool:
        if card['name'] in seen or not card['legal']:
            return False
        is_land = card['type'] == 'Land'
        if (kind == 'land') != is_land:
            return False
        if card['gameChanger'] and not include_gc:
            return False
        if any(col not in colors for col in card['colorIdentity']):
            return False
        return True

    seen: set = set(commander_names)

    def fill(kind: str, cands_list: List[Dict[str, Any]], need: int, weight_fn, search_query: str) -> List[Dict[str, Any]]:
        if need <= 0:
            return []
        ordered = weighted_order(cands_list, weight_fn, rng, int(need * 1.3) + 6)
        cards = []
        for card in enrich(ordered, kind):
            if acceptable(card, seen, kind):
                seen.add(card['name'])
                cards.append(card)
            if len(cards) >= need:
                break
        if len(cards) < need:
            # Top up from Scryfall: popular cards in the commander's colors.
            extra = []
            for sf in source.scryfall_search(search_query, max_cards=max(175, (need - len(cards)) * 4)):
                card = scryfall_to_card(sf, {'synergy': 0, 'inclusionRate': 0, 'tiers': [], 'source': 'scryfall', 'kind': kind})
                if acceptable(card, seen, kind):
                    extra.append(card)
            rng.shuffle(extra)
            for card in extra[: need - len(cards)]:
                seen.add(card['name'])
                cards.append(card)
        rng.shuffle(cards)
        return cards[:need]

    gc_filter = '' if include_gc else ' -is:gamechanger'
    spells = fill('spell', spell_cands, spell_need, spell_weight,
                  f'{ci_query(colors)} -t:land f:commander{gc_filter}')
    lands = fill('land', land_cands, land_need, candidate_weight,
                 f'{ci_query(colors)} t:land -t:basic f:commander{gc_filter}')

    spell_rounds = arrange_rounds(spells, settings['spellRounds'], k, weights, rng)
    land_rounds = arrange_rounds(lands, settings['landRounds'], k, None, rng)
    return {'commander': commander, 'offers': spell_rounds + land_rounds, 'typeWeights': weights}


# ==========================================
# DECK VALIDATION
# ==========================================

def validate_deck(settings: Dict[str, Any], commander: Dict[str, Any], picked: Dict[int, Dict[str, Any]],
                  keep_rounds: List[int], basics: Dict[str, int]) -> Dict[str, Any]:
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
    total = 1 + len(keep) + sum(clean_basics.values())
    if total != settings['deckSize']:
        raise DraftError(f'Deck has {total} cards, needs exactly {settings["deckSize"]}')
    return {'cards': keep, 'basics': clean_basics, 'total': total}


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
                 offer_builder: Optional[Callable] = None):
        self.store = store
        self.source = source or CardSource()
        self.clock = clock
        self.offer_builder = offer_builder or build_player_offers

    # ---------- keys ----------
    @staticmethod
    def _k_meta(d): return f'draft:{d}:meta'
    @staticmethod
    def _k_offers(d, p): return f'draft:{d}:offers:{p}'
    @staticmethod
    def _k_picks(d, p): return f'draft:{d}:picks:{p}'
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
            return self.offer_builder(self.source, p['commanderSlug'], p.get('commanderName'), settings, rng)

        with ThreadPoolExecutor(max_workers=min(4, len(players))) as ex:
            results = list(ex.map(build, players))

        total_rounds = settings['spellRounds'] + settings['landRounds']
        now = self.clock()
        meta_players = []
        for p, res in zip(players, results):
            offers = res['offers']
            self.store.hset_many(self._k_offers(draft_id, p['id']),
                                 {str(r): json.dumps(offers[r] if r < len(offers) else []) for r in range(total_rounds)})
            self.store.expire(self._k_offers(draft_id, p['id']), DRAFT_TTL)
            meta_players.append({
                'id': p['id'], 'name': p.get('name') or 'Player', 'number': p.get('number'),
                'commander': res['commander'], 'perks': p.get('perks', []),
            })

        meta = {
            'id': draft_id, 'sessionCode': session_code, 'seed': seed,
            'settings': settings, 'players': meta_players,
            'phase': 'drafting', 'round': 0, 'totalRounds': total_rounds,
            'roundStartedAt': now + settings['startDelaySeconds'],
            'createdAt': now, 'buildStartedAt': None,
        }
        self._save_meta(meta)
        return meta

    # ---------- round logic ----------
    def round_kind(self, meta: Dict[str, Any], r: int) -> str:
        return 'spell' if r < meta['settings']['spellRounds'] else 'land'

    def _deadline(self, meta: Dict[str, Any]) -> Optional[float]:
        secs = meta['settings']['pickSeconds']
        return meta['roundStartedAt'] + secs if secs else None

    def _picked_flags(self, meta: Dict[str, Any], r: int) -> List[bool]:
        pairs = [(self._k_picks(meta['id'], p['id']), str(r)) for p in meta['players']]
        return [v is not None for v in self.store.multi_hget(pairs)]

    def _maybe_advance(self, meta: Dict[str, Any]) -> Dict[str, Any]:
        """Advance through every round that is finished. Returns the fresh meta."""
        for _ in range(meta['totalRounds'] + 1):
            if meta['phase'] != 'drafting':
                return meta
            now = self.clock()
            r = meta['round']
            if now < meta['roundStartedAt']:
                return meta
            deadline = self._deadline(meta)
            flags = self._picked_flags(meta, r)
            timed_out = deadline is not None and now > deadline + PICK_GRACE_SECONDS
            if not (all(flags) or timed_out):
                return meta
            if not self.store.set_nx(self._k_adv(meta['id'], r), '1', ex=DRAFT_TTL):
                # Someone else is advancing this round; read their result.
                time.sleep(0.05)
                return self._load_meta(meta['id'])
            for p, has_pick in zip(meta['players'], flags):
                if not has_pick:
                    offers = json.loads(self.store.hget(self._k_offers(meta['id'], p['id']), str(r)) or '[]')
                    choice = random.randrange(len(offers)) if offers else -1
                    self.store.hsetnx(self._k_picks(meta['id'], p['id']), str(r), f'{choice}:auto')
            if r + 1 >= meta['totalRounds']:
                meta['phase'] = 'building'
                meta['round'] = meta['totalRounds']
                meta['buildStartedAt'] = now
            else:
                meta['round'] = r + 1
                # If the round timed out while nobody was watching, keep the timeline continuous.
                base = deadline + PICK_GRACE_SECONDS if (timed_out and deadline and now - deadline > 10) else now
                meta['roundStartedAt'] = base + ROUND_GAP_SECONDS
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
        me = next((p for p in meta['players'] if p['id'] == player_id), None)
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
            state['you'] = {'id': me['id'], 'name': me['name'], 'commander': me['commander'], 'perks': me.get('perks', [])}
            picks = self._picks(draft_id, me['id'])
            state['picks'] = {str(k): {'index': v[0], 'auto': v[1]} for k, v in picks.items()}
            if drafting and now >= meta['roundStartedAt'] - 0.3:
                state['offers'] = json.loads(self.store.hget(self._k_offers(draft_id, me['id']), str(r)) or '[]')
            if include_pool or phase in ('building', 'complete'):
                state['pool'] = [c for _, c in sorted(self._picked_cards(draft_id, me['id']).items())]
            myi = meta['players'].index(me)
            if decks[myi]:
                state['deck'] = decks[myi]
        return state

    # ---------- writes ----------
    def submit_pick(self, draft_id: str, player_id: str, round_idx: int, index: int) -> Dict[str, Any]:
        meta = self._maybe_advance(self._load_meta(draft_id))
        if not any(p['id'] == player_id for p in meta['players']):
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
        offers = json.loads(self.store.hget(self._k_offers(draft_id, player_id), str(round_idx)) or '[]')
        if not (0 <= index < len(offers)):
            raise DraftError('Invalid card choice')
        accepted = self.store.hsetnx(self._k_picks(draft_id, player_id), str(round_idx), str(index))
        self.store.expire(self._k_picks(draft_id, player_id), DRAFT_TTL)
        state = self.get_state(draft_id, player_id)
        state['pickAccepted'] = accepted
        return state

    def finalize(self, draft_id: str, player_id: str, keep_rounds: List[int], basics: Dict[str, int],
                 deck_name: Optional[str] = None) -> Dict[str, Any]:
        meta = self._maybe_advance(self._load_meta(draft_id))
        me = next((p for p in meta['players'] if p['id'] == player_id), None)
        if not me:
            raise DraftError('You are not in this draft', 403)
        if meta['phase'] != 'building':
            raise DraftError('Deck building has not started yet', 409)
        picked = self._picked_cards(draft_id, player_id)
        result = validate_deck(meta['settings'], me['commander'], picked, keep_rounds, basics)
        existing = self.store.get(self._k_deck(draft_id, player_id))
        code = json.loads(existing)['code'] if existing else _code(8)
        cut = [c for r, c in sorted(picked.items()) if r not in set(int(x) for x in keep_rounds)]
        deck = {
            'code': code, 'draftId': draft_id, 'playerId': player_id, 'playerName': me['name'],
            'name': (deck_name or f"{me['commander']['name']} Draft")[:80],
            'commander': me['commander'], 'cards': result['cards'], 'basics': result['basics'],
            'cut': cut, 'deckSize': meta['settings']['deckSize'], 'createdAt': self.clock(),
            'deckList': deck_list_text(me['commander'], result['cards'], result['basics']),
        }
        payload = json.dumps(deck)
        self.store.set(self._k_deck(draft_id, player_id), payload, ex=DRAFT_TTL)
        self.store.set(self._k_share(code), payload, ex=DECK_TTL)
        return deck

    def get_shared_deck(self, code: str) -> Dict[str, Any]:
        raw = self.store.get(self._k_share(code.upper()))
        if not raw:
            raise DraftError('Deck not found or expired', 404)
        return json.loads(raw)
