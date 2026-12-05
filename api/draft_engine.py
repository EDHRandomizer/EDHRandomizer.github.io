"""
Arena-style draft engine.

A draft has N players (1 for solo). Every player has a commander. At the start the
engine builds each player's candidate pool (EDHRec recommendations for that
commander, enriched with Scryfall data and card roles) and their deck targets
(essentials + mana curve, from EDHRec's average deck). Then rounds run in sync:

    [prep] -> countdown -> spell rounds -> land rounds -> building (timed) -> complete

"prep" only happens when someone has the Archetype Focus perk: everyone waits (synced,
at most PREP_SECONDS) while those players choose one of their commander's EDHREC
archetypes or decline. A chosen archetype supplies that player's first picks and deck
targets (from the archetype's average deck).

Drafting perks (from the lobby's perk roll) are applied per player:
  extraOptions  - more cards per offer
  rerolls       - "mulligan" the current offer for new cards
  doublePicks   - take two cards from one offer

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
import os
import random
import re
import string
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict, List, Optional, Tuple

from api import commander_power, recent_sets, special_rounds
from api.commanders import NOT_FOR_DRAFT
from api.card_roles import ESSENTIALS, compute_targets, curve_buckets, essential_counts, is_x_spell, promote_late_ramp, roles_for

DRAFT_TTL = 48 * 60 * 60          # draft data lives 48h
DECK_TTL = 90 * 24 * 60 * 60      # shared decks live 90 days
PICK_GRACE_SECONDS = 1.5          # accept picks this long after the deadline
BUILD_GRACE_SECONDS = 2.0         # accept a finished deck this long after the build deadline
ROUND_GAP_SECONDS = 1.2           # pause between rounds for the pick animation
REVEAL_AHEAD_SECONDS = 1.5        # offers are sent this early so the page can load their images during the
                                  # gap; they're shown and pickable only once the round starts
RECS_EVERY_PICKS = 3              # refresh a player's Recommander scores every N picks
RECS_CALLS_PER_MINUTE = 12        # global cap on Recommander calls (their public API is rate limited)
PREP_SECONDS = 30                 # archetype choice window, the same for everyone
PREP_GRACE_SECONDS = 2.0
PREP_BUILD_GRACE_SECONDS = 15.0   # an archetype pool still loading at the deadline gets this much longer
# Claims on "I'm advancing this round / finishing prep / auto-building decks" expire, so a request that
# dies halfway (serverless timeout, store hiccup) can't freeze the game: the next request takes over.
STEP_LOCK_SECONDS = 25
# Untimed multiplayer rounds wait for everyone, but not for a player whose page stopped checking in
# (closed tab, lost connection) this long ago. Background tabs can poll as rarely as once a minute.
ABSENT_SECONDS = 120
ARCHETYPE_ROUNDS = 20             # picks that come from the chosen archetype
MAX_ARCHETYPES = 3                # archetypes offered to choose from (the most-played ones)
MIN_ARCHETYPE_DECKS = 5           # ignore archetypes with fewer decks than this
MAX_EXTRA_OPTIONS = 2             # cards per offer can grow to at most optionsPerRound + 2
BONUS_ROUND = 1000                # extra cards from one offer (Double Pick, Greedy) are stored as round n*BONUS_ROUND + r

DEFAULT_SETTINGS = {
    'deckSize': 60,
    'spellRounds': 40,         # special rounds count toward these
    'landRounds': 10,
    'optionsPerRound': 3,
    'pickSeconds': 16,         # 0 = untimed
    'landSeconds': 10,         # land picks (0 = untimed)
    'buildSeconds': 60,        # 0 = untimed
    'startDelaySeconds': 5,
    'bracket': 2,
    'includeGameChangers': False,
    'adaptive': False,         # re-rank offers with Recommander after each pick (off: it widened skill gaps)
    'specialRounds': True,     # themed + surprise rounds (api/special_rounds.py)
    'balance': 'light',        # even out commander power through the card pool: off / light / full
    'noExtraTurns': True,      # keep extra-turn cards (Time Warp...) out of every offer
    # Advanced: every rule that shapes offers can be switched off (defaults = how the draft has always worked).
    'solRingGameChanger': True,    # Sol Ring counts as a Game Changer
    'weightInclusion': True,       # offers favor cards many of the commander's decks play
    'weightSynergy': True,         # ...and cards with high EDHREC synergy
    'weightPrice': True,           # pricey cards ($6+) show up less often
    'typeBalance': True,           # offers follow the commander's typical card-type mix
    'rampCurve': True,             # ramp that curves into the commander shows up more
    'roundVariety': True,          # one offer prefers different card types
    'offColorFetchFilter': True,   # no fetch lands that only find basics outside your colors
    'specialFrequency': 'normal',  # low / normal / high
    'disabledSpecials': ['jptech', 'scangtech'],   # special round types that never come up (the playgroup tech lists start off)
    'specialExtraTime': True,      # unusual special rounds get double time
    'thinCounterspells': True,     # counterspell-heavy pools are thinned to the average blue commander's rate
    'commanderFit': True,          # commanders that can only be built as counterspells / combo... come up less
    'popularityCurve': True,       # commander choices center on mid-popularity commanders
    'newCommanderBias': 'normal',  # commanders from the 3 newest releases come up more: off / light / normal / strong
    'newCardBias': 'light',        # ...and so do cards first printed in them (api/recent_sets.py)
    'blessings': True,             # Blessings: commanders whose page lists a Relentless Rats-style card may get one
    'tutorRate': 0.2,              # nonland tutors' offer weight: 0 = never offered, 1 = as often as their stats say
    'hints': True,                 # offer chips and sidebar guides (client only)
}
BOOL_SETTINGS = ('includeGameChangers', 'adaptive', 'specialRounds', 'noExtraTurns', 'solRingGameChanger',
                 'weightInclusion', 'weightSynergy', 'weightPrice', 'typeBalance', 'rampCurve', 'roundVariety',
                 'offColorFetchFilter', 'specialExtraTime', 'commanderFit', 'popularityCurve', 'hints',
                 'thinCounterspells', 'blessings')

SETTING_LIMITS = {
    'deckSize': (40, 100),
    'spellRounds': (1, 99),
    'landRounds': (0, 15),
    'optionsPerRound': (2, 5),
    'pickSeconds': (0, 300),
    'landSeconds': (0, 300),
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
LANDS_AT_60, LANDS_AT_100 = 24, 39    # the user's rule: 24 lands at 60 cards, 39 at 100, linear in between


def ideal_ramp_cmcs(commander_cmc: float) -> List[int]:
    """Ramp costs that let you cast your commander a turn early.

    Even-cost commanders want 2-mana ramp (turn-2 rock -> 4-drop on turn 3);
    odd-cost commanders want 1- or 3-mana ramp (3-drop on turn 2, 5-drop on turn 4).
    """
    cmc = int(commander_cmc or 0)
    if cmc < 3 or cmc > 5:       # cheap commanders don't need it; for 6+ drops it's just ramp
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
    for flag in BOOL_SETTINGS:
        if flag in raw:
            settings[flag] = bool(raw[flag])
    if raw.get('specialFrequency') in special_rounds.SPECIAL_FREQUENCY:
        settings['specialFrequency'] = raw['specialFrequency']
    if isinstance(raw.get('disabledSpecials'), list):
        settings['disabledSpecials'] = sorted({k for k in raw['disabledSpecials'] if k in special_rounds.SPECIAL_ROUNDS})
    if 'tutorRate' in raw:
        try:
            settings['tutorRate'] = round(max(0.0, min(1.0, float(raw['tutorRate']))), 2)
        except (TypeError, ValueError):
            pass
    for key in ('newCommanderBias', 'newCardBias'):
        if raw.get(key) in recent_sets.STRENGTH:
            settings[key] = raw[key]
    if raw.get('balance') in commander_power.BALANCE_LEVELS:
        settings['balance'] = raw['balance']
    return settings


def draft_effects(perks: Optional[List[Dict[str, Any]]]) -> Dict[str, Any]:
    """Combined drafting-perk effects for one player."""
    eff = {'archetype': False, 'archetypeRounds': 0, 'extraOptions': 0, 'rerolls': 0, 'doublePicks': 0, 'takeAll': 0,
           'scout': False}
    for perk in perks or []:
        e = (perk or {}).get('effects') or {}
        if e.get('scout'):
            eff['scout'] = True
        if e.get('archetype'):
            eff['archetype'] = True
            eff['archetypeRounds'] = max(eff['archetypeRounds'], int(e.get('archetypeRounds') or ARCHETYPE_ROUNDS))
        for key in ('extraOptions', 'rerolls', 'doublePicks', 'takeAll'):
            try:
                eff[key] += max(0, int(e.get(key) or 0))
            except (TypeError, ValueError):
                pass
    eff['extraOptions'] = min(MAX_EXTRA_OPTIONS, eff['extraOptions'])
    return eff


def recommended_spell_rounds(deck_size: int) -> int:
    """Spell picks so that a ~40% land deck has ~5 cards to cut (40 at 60 cards)."""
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


# Cards whose printed mana value says little about when you cast them (kept off the mana curve):
# self cost reduction (Chandra's Incinerator), affinity, convoke, delve, improvise.
# Counterspells (Counterspell, Mana Drain, Swan Song, Stifle...): thinned out of offers, see generate_offer.
_COUNTERSPELL = re.compile(r'\bcounter (?:target|up to (?:one|two|three) target|that|all|each) [^.]*?\b(?:spells?|abilit(?:y|ies))\b', re.I)
# The average blue commander's pool is 5.3% counterspells (by offer weight; median 5.1%, measured over 24 random
# blue commanders of the top 1400). Only pools above that are thinned, down to that average: ~6 counterspells
# offered over a 40-pick draft. Eluge ~9.5%, Talrand ~13.5%, Baral ~34% before thinning.
COUNTERSPELL_SHARE = 0.053
_COST_REDUCED = re.compile(r'this spell costs [^.]*less to cast|\baffinity for\b|\bconvoke\b|\bdelve\b|\bimprovise\b', re.I)

# Oracle-text tags the deck builder's cut advisor reads (docs/js/draft/cutAdvisor.js): cards that are only good
# when you're already winning, or only in some games.
_CUT_TAGS = {
    # Win conditions: cards that end games (alternate wins, team pumps of +3 or more like Craterhoof - not +2/+0 tricks, extra combats, big drains).
    # The advisor never suggests cutting these: the draft wants decks that can close a game.
    'wincon': re.compile(r'you win the game|(?:target player|target opponent|each opponent|that player) loses the game'
                         r'|creatures you control (?:get \+(?:X|[3-9]|\d\d)/\+(?:X|\d+)|(?:gain|have) double strike)'
                         r'|additional combat phase|extra combat'
                         r'|each opponent loses (?:X|half|life equal|that much|\d\d)'
                         r'|deals? \d\d damage(?! to (?:each|all|target|up to) (?:other )?(?:creatures?|non))|deals? X damage to each opponent|damage to each opponent equal to', re.I),
    # Infect, toxic and poison: the Win Conditions round only offers poison finishers to decks that have these.
    'poison': re.compile(r'\binfect\b|\btoxic \d|poison counters?', re.I),
    # Payoffs that do nothing until you are far ahead.
    'threshold': re.compile(r'(?:if|as long as) you (?:control (?:seven|eight|nine|ten|fifteen|twenty|\d\d) or more (?!lands)'
                            r'|have (?:thirty|forty|fifty|\d\d) or more life|have more life than|control more creatures than)', re.I),
    # Hosers that only work against one color.
    'hoser': re.compile(r'\b(?:target|each|all|whenever an opponent casts an?) (?:white|blue|black|red|green) '
                        r'(?:spells?|permanents?|creatures?)\b', re.I),
    'graveyardHate': re.compile(r"exile (?:target card from a graveyard|all cards from (?:all graveyards|target player's graveyard"
                                r"|each opponent's graveyard)|each opponent's graveyard|target player's graveyard|all graveyards)"
                                r"|would be put into (?:an opponent's|a) graveyard from anywhere", re.I),
}
_KEYWORD_ONLY = re.compile(r'(?:flying|first strike|double strike|deathtouch|haste|hexproof|indestructible|lifelink|menace'
                           r'|reach|trample|vigilance|flash|defender|shroud|changeling|fear|intimidate|skulk|shadow|prowess'
                           r'|devoid|horsemanship|protection from [\w ]+|ward \{[^}]+\}|ward\W\d+)', re.I)


# "A deck can have any number of cards named Relentless Rats." / "...up to seven cards named Seven Dwarves."
_ANY_NUMBER = re.compile(r'a deck can have (?:any number of|up to (\w+)) cards named', re.I)
_NUMBER_WORDS = {'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10}


def any_number_limit(text: str) -> Optional[int]:
    """Copies a deck may run of a card that breaks the singleton rule: 0 = any number, N = up to N,
    None = a normal singleton card."""
    m = _ANY_NUMBER.search(text or '')
    if not m:
        return None
    word = (m.group(1) or '').lower()
    return int(word) if word.isdigit() else _NUMBER_WORDS.get(word, 0)


def cut_tags(text: str, card_type: str) -> List[str]:
    """Tags for the cut advisor. 'vanilla': a creature that is only stats and keywords."""
    tags = [key for key, rx in _CUT_TAGS.items() if rx.search(text or '')]
    if card_type == 'Creature':
        lines = [ln.strip() for ln in re.sub(r'\([^)]*\)', '', text or '').splitlines() if ln.strip()]
        if all(_KEYWORD_ONLY.fullmatch(part.strip()) for ln in lines for part in re.split(r'[,;]', ln) if part.strip()):
            tags.append('vanilla')
    return tags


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
        'edhrecRank': sf.get('edhrec_rank'),       # how widely played across all of EDHREC (power balancing)
        'releasedAt': sf.get('released_at', ''),   # new cards: EDHREC hasn't caught up with them yet (cut advisor)
        'scryfallUri': sf.get('scryfall_uri', ''),
        'scryfallId': sf.get('id', ''),
        'gameChanger': bool(sf.get('game_changer')),
        'legal': (sf.get('legalities') or {}).get('commander', 'legal') == 'legal',
        'roles': roles_for(sf.get('name', '')),
    }
    full_text = sf.get('oracle_text') or ' '.join(f.get('oracle_text', '') for f in faces)
    if card_type != 'Land' and _COST_REDUCED.search(full_text or ''):
        card['offCurve'] = True
    if card_type != 'Land' and _COUNTERSPELL.search(full_text or ''):
        card['counterspell'] = True
    if card_type != 'Land':
        limit = any_number_limit(full_text)
        if limit is not None:
            card['anyNumber'] = limit
        tags = cut_tags(full_text, card_type)
        if tags:
            card['cutTags'] = tags
    if extra:
        card.update(extra)
    return card


SCRYFALL_CACHE_SECONDS = 30 * 24 * 3600  # stale prices / ban lists for a while are fine
# Part of every cache key: the "Refresh Card Cache" workflow writes a new stamp to this file, so after the
# redeploy every card is looked up fresh (the old entries just expire).
_CACHE_VERSION_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'card_cache_version.txt')
try:
    with open(_CACHE_VERSION_FILE, encoding='utf-8') as _f:
        CARD_CACHE_VERSION = _f.read().strip() or 'v1'
except OSError:
    CARD_CACHE_VERSION = 'v1'
_SF_KEEP = ('name', 'mana_cost', 'cmc', 'type_line', 'colors', 'color_identity', 'produced_mana', 'oracle_text',
            'rarity', 'released_at', 'edhrec_rank', 'scryfall_uri', 'id', 'game_changer', 'layout', 'power', 'toughness', 'loyalty',
            'defense')
_SF_IMAGES = ('normal', 'large', 'art_crop')


def slim_scryfall(sf: Dict[str, Any]) -> Dict[str, Any]:
    """The part of a Scryfall card the app reads (about a fifth of the full record), for the cache."""
    def images(obj):
        return {k: v for k, v in (obj.get('image_uris') or {}).items() if k in _SF_IMAGES}

    out = {k: sf[k] for k in _SF_KEEP if k in sf}
    if sf.get('image_uris'):
        out['image_uris'] = images(sf)
    if sf.get('prices'):
        out['prices'] = {'usd': sf['prices'].get('usd')}
    if sf.get('legalities'):
        out['legalities'] = {'commander': sf['legalities'].get('commander')}
    if sf.get('card_faces'):
        out['card_faces'] = [{**{k: f[k] for k in _SF_KEEP if k in f}, **({'image_uris': images(f)} if f.get('image_uris') else {})}
                             for f in sf['card_faces']]
    return out


class CardSource:
    """Network access (EDHRec, Scryfall, Recommander). Swapped for a fake in tests."""

    USER_AGENT = 'EDHRandomizerAPI/1.0 (+https://edhrandomizer.github.io)'
    RECOMMANDER_URL = 'https://api.recommander.cards/public-release/api/decks/recommend/top'
    _scryfall_lock = threading.Lock()
    _last_scryfall = 0.0
    _recs_backoff_until = 0.0
    cache = None        # a kvstore (set by DraftEngine): Scryfall cards are kept for SCRYFALL_CACHE_SECONDS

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
        """A commander page's card lists. The page's archetype links ride along as `_taglinks`."""
        budget_path = {'budget': '/budget', 'expensive': '/expensive'}.get(budget, '')
        url = f'https://json.edhrec.com/pages/commanders/{slug}{self._bracket_path(bracket)}{budget_path}.json'
        try:
            data = self._open(url)
        except Exception as e:  # noqa: BLE001
            print(f'[draft] EDHRec fetch failed {url}: {e}')
            return None
        page = (data.get('container') or {}).get('json_dict')
        if isinstance(page, dict):
            page['_taglinks'] = (data.get('panels') or {}).get('taglinks') or []
        return page

    def edhrec_json(self, path: str) -> Optional[Dict[str, Any]]:
        """Any EDHRec page's raw JSON, e.g. 'commanders/kotis-the-fangkeeper' (commander power scoring)."""
        try:
            return self._open(f'https://json.edhrec.com/pages/{path}.json')
        except Exception as e:  # noqa: BLE001
            print(f'[draft] EDHRec fetch failed {path}: {e}')
            return None

    def edhrec_theme_page(self, slug: str, bracket, theme: str) -> Optional[Dict[str, Any]]:
        """Card lists for one archetype of a commander (e.g. krenko-mob-boss/core/goblins)."""
        url = f'https://json.edhrec.com/pages/commanders/{slug}{self._bracket_path(bracket)}/{theme}.json'
        try:
            return (self._open(url).get('container') or {}).get('json_dict')
        except Exception as e:  # noqa: BLE001
            print(f'[draft] EDHRec theme fetch failed {url}: {e}')
            return None

    def average_deck(self, slug: str, bracket, theme: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """EDHRec's average deck: type weights and the full card list (names, with copies)."""
        theme_path = f'/{theme}' if theme else ''
        url = f'https://json.edhrec.com/pages/average-decks/{slug}{self._bracket_path(bracket)}{theme_path}.json'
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
        """Scryfall cards by name, 75 per request. The requests run in parallel (each one still waits its
        turn in _throttle_scryfall, so they start 0.1s apart): a 360-name pool takes about as long as its
        slowest request instead of the sum of five."""
        def fetch(chunk: List[str]) -> Tuple[List[Dict[str, Any]], List[str]]:
            body = json.dumps({'identifiers': [{'name': n} for n in chunk]}).encode('utf-8')
            self._throttle_scryfall()
            try:
                data = self._open('https://api.scryfall.com/cards/collection', data=body, timeout=15)
            except Exception as e:  # noqa: BLE001
                print(f'[draft] Scryfall collection failed: {e}')
                return [], list(chunk)
            return data.get('data', []), [nf.get('name', '') for nf in data.get('not_found', [])]

        names = list(dict.fromkeys(n for n in names if n))
        cached = self._cache_get(names)
        todo = [n for n in names if n not in cached]
        chunks = [todo[i:i + 75] for i in range(0, len(todo), 75)]
        if len(chunks) <= 1:
            results = [fetch(c) for c in chunks]
        else:
            with ThreadPoolExecutor(max_workers=min(6, len(chunks))) as ex:
                results = list(ex.map(fetch, chunks))
        fetched = [c for f, _ in results for c in f]
        missing = [n for _, m in results for n in m]
        self._cache_put(todo, fetched)
        seen_ids, found = set(), []
        for c in list(cached.values()) + fetched:
            if c.get('id') not in seen_ids or not c.get('id'):
                seen_ids.add(c.get('id'))
                found.append(c)
        return found, missing

    @staticmethod
    def _cache_key(name: str) -> str:
        return f'sf:{CARD_CACHE_VERSION}:{name.lower()}'

    def _cache_get(self, names: List[str]) -> Dict[str, Dict[str, Any]]:
        """Cached Scryfall cards by requested name. Any cache trouble just means fetching them."""
        if self.cache is None or not names:
            return {}
        out: Dict[str, Dict[str, Any]] = {}
        try:
            for i in range(0, len(names), 200):
                batch = names[i:i + 200]
                for n, raw in zip(batch, self.cache.multi_get([self._cache_key(n) for n in batch]) or []):
                    if raw:
                        out[n] = json.loads(raw)
        except Exception as e:  # noqa: BLE001
            print(f'[draft] Scryfall cache read failed: {e}')
        return out

    def _cache_put(self, names: List[str], cards: List[Dict[str, Any]]) -> None:
        if self.cache is None or not cards:
            return
        find = scryfall_finder(cards)
        mapping = {}
        for n in names:
            sf = find(n)
            if sf:
                mapping[self._cache_key(n)] = json.dumps(slim_scryfall(sf), separators=(',', ':'))
        try:
            self.cache.set_many(mapping, ex=SCRYFALL_CACHE_SECONDS)
        except Exception as e:  # noqa: BLE001
            print(f'[draft] Scryfall cache write failed: {e}')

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

    def recommander_top(self, commander: str, deck: List[str]) -> Optional[List[str]]:
        """Recommander's top recommendations for a deck (cards in the commander's colors), best first."""
        if time.time() < CardSource._recs_backoff_until:
            return None
        body = json.dumps({'card_format': 'name', 'commander': commander, 'deck': deck[:500]}).encode('utf-8')
        try:
            data = self._open(self.RECOMMANDER_URL, data=body, timeout=5)
        except Exception as e:  # noqa: BLE001
            print(f'[draft] Recommander top failed: {e}')
            return None
        if data.get('result_code') != 'success':
            return None
        return [r['name'] for r in (data.get('data') or {}).get('recommendations', [])]

    def new_cards(self, colors: List[str], days: int = 120) -> List[Dict[str, Any]]:
        """Cards first printed in the last few months, in these colors (most played first)."""
        since = time.strftime('%Y-%m-%d', time.gmtime(time.time() - days * 86400))
        return self.scryfall_search(f'{ci_query(colors)} f:commander -t:basic not:reprint date>={since}', max_cards=150)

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


def scryfall_finder(sf_cards: List[Dict[str, Any]]) -> Callable[[str], Optional[Dict[str, Any]]]:
    by_name: Dict[str, Dict[str, Any]] = {}
    for sf in sf_cards:
        by_name[sf.get('name', '').lower()] = sf
        by_name[sf.get('name', '').split(' // ')[0].lower()] = sf

    def find(name: str) -> Optional[Dict[str, Any]]:
        return by_name.get(name.lower()) or by_name.get(name.split(' // ')[0].lower())
    return find


def card_allowed(card: Dict[str, Any], colors: List[str], excluded_names: set, include_gc: bool,
                 sol_ring_gc: bool = True) -> bool:
    """Can this card be offered to a deck with these colors? (commander, Command Tower, banned, GCs excluded)"""
    if card['name'] in excluded_names or card['name'] == COMMAND_TOWER or card['name'] in NOT_FOR_DRAFT \
            or not card['legal']:
        return False
    if (card['gameChanger'] or (sol_ring_gc and card['name'] in EXTRA_GAME_CHANGERS)) and not include_gc:
        return False
    return all(col in colors for col in card['colorIdentity'])


_BASIC_TYPE_COLOR = {'plains': 'W', 'island': 'U', 'swamp': 'B', 'mountain': 'R', 'forest': 'G'}
_FETCH = re.compile(r'search your library for (?:an?|up to \w+) ((?:plains|island|swamp|mountain|forest)'
                    r'(?:(?:,| or|, or) (?:plains|island|swamp|mountain|forest))*) cards?', re.I)


def off_color_fetch(card: Dict[str, Any], colors: List[str]) -> bool:
    """A fetch land that names any basic land type outside the deck's colors
    (e.g. Verdant Catacombs in a Gruul deck, Wooded Foothills in mono-green).
    Fetches that find any basic land (Fabled Passage, Evolving Wilds) are fine."""
    m = _FETCH.search(card.get('oracleText') or '')
    if not m:
        return False
    found = {_BASIC_TYPE_COLOR[t.lower()] for t in re.findall(r'plains|island|swamp|mountain|forest', m.group(1), re.I)}
    return not found <= set(colors)


def archetypes_from_taglinks(taglinks: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The commander's most-played EDHREC archetypes: [{slug, name, count}]."""
    out = []
    for t in taglinks or []:
        slug, name, count = t.get('slug'), t.get('value'), int(t.get('count') or 0)
        if slug and name and count >= MIN_ARCHETYPE_DECKS:
            out.append({'slug': slug, 'name': name, 'count': count})
    out.sort(key=lambda a: -a['count'])
    return out[:MAX_ARCHETYPES]


# A commander page built from fewer decks than this at the chosen bracket is mostly noise (4 decks: every
# precon card reads as a 100% include). Then the nearest brackets are pooled in, closest first, until there
# are enough decks: mostly new commanders (Mr. Spock at Core: 4 decks; with Exhibition, Upgraded and
# Optimized, 40). Not the all-brackets page: its unbracketed decks skew high-power (Lotus Petal in 92%).
THIN_POOL_DECKS = 40


def page_decks(page: Optional[Dict[str, Any]]) -> int:
    """How many decks an EDHREC commander page is built from."""
    if not page:
        return 0
    n = (page.get('card') or {}).get('num_decks')
    if n:
        return int(n)
    views = [cv for cl in page.get('cardlists', []) or [] for cv in cl.get('cardviews', []) or []]
    return max([cv.get('potential_decks') or 0 for cv in views] or [0])


def nearest_brackets(bracket: int) -> List[int]:
    """The other brackets, closest first (the weaker one first on a tie)."""
    return sorted((b for b in range(1, 6) if b != bracket), key=lambda b: (abs(b - bracket), b))


def pool_bracket_pages(pages: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Several brackets' commander pages as one page: a card's inclusion is decks playing it / all the decks
    (a bracket that doesn't list it counts as none playing it), synergy weighted by each bracket's decks."""
    total = sum(page_decks(p) for p in pages)
    lists: Dict[str, Dict[str, List[float]]] = {}
    for p in pages:
        decks = page_decks(p)
        for cl in p.get('cardlists', []) or []:
            tag = lists.setdefault(cl.get('tag', ''), {})
            for cv in cl.get('cardviews', []) or []:
                if not cv.get('name'):
                    continue
                e = tag.setdefault(cv['name'], [0.0, 0.0])
                e[0] += cv.get('num_decks') if cv.get('num_decks') is not None else (cv.get('inclusion') or 0)
                e[1] += (cv.get('synergy') or 0) * decks
    page = dict(pages[0])
    page['card'] = dict(pages[0].get('card') or {}, num_decks=total)
    page['cardlists'] = [{'tag': t, 'cardviews': [{'name': n, 'num_decks': e[0], 'potential_decks': total,
                                                   'synergy': e[1] / total if total else 0} for n, e in cards.items()]}
                         for t, cards in lists.items()]
    return page


def build_player_pool(source: CardSource, commander_slug: str, commander_name: Optional[str],
                      settings: Dict[str, Any], rng: random.Random) -> Dict[str, Any]:
    """Everything needed to draft for one player: commander, candidate spells/lands, targets."""
    k = settings['optionsPerRound']
    spell_need = settings['spellRounds'] * k
    land_need = settings['landRounds'] * k
    bracket = settings['bracket']
    include_gc = settings['includeGameChangers']
    sol_gc = settings.get('solRingGameChanger', True)
    fetch_filter = settings.get('offColorFetchFilter', True)

    with ThreadPoolExecutor(max_workers=4) as ex:
        f_default = ex.submit(source.edhrec_page, commander_slug, bracket, 'any')
        f_budget = ex.submit(source.edhrec_page, commander_slug, bracket, 'budget')
        f_exp = ex.submit(source.edhrec_page, commander_slug, bracket, 'expensive')
        f_avg = ex.submit(source.average_deck, commander_slug, bracket)
        pages = [('default', f_default.result()), ('budget', f_budget.result()), ('expensive', f_exp.result())]
        avg = f_avg.result() or {}
    pooled = False
    if bracket != 'any' and pages[0][1] and page_decks(pages[0][1]) < THIN_POOL_DECKS:
        # Too few decks at this bracket: pool in the nearest brackets until there are enough.
        others = nearest_brackets(bracket)
        with ThreadPoolExecutor(max_workers=4) as ex:
            near = list(ex.map(lambda b: source.edhrec_page(commander_slug, b, 'any'), others))
        got, biggest = [pages[0][1]], (page_decks(pages[0][1]), bracket)
        for b, page in zip(others, near):
            if sum(page_decks(p) for p in got) >= THIN_POOL_DECKS:
                break
            if page_decks(page):
                got.append(page)
                biggest = max(biggest, (page_decks(page), b))
        if len(got) > 1:
            pages[0] = ('default', pool_bracket_pages(got))
            pooled = True
            if biggest[1] != bracket:           # card types and curve from the best-documented bracket
                avg = source.average_deck(commander_slug, biggest[1]) or avg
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
    find = scryfall_finder(sf_cards)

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
        return card['name'] not in seen and card_allowed(card, colors, commander_names, include_gc, sol_gc) \
            and not (fetch_filter and card['type'] == 'Land' and off_color_fetch(card, colors))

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
    targets['bracketLabel'] = None if pooled else BRACKET_LABELS.get(bracket)     # (pooled: several brackets' decks)
    targets['pooledBrackets'] = pooled
    targets['commanderCmc'] = int(commander.get('cmc') or 0)
    targets['idealRampCmc'] = ideal_ramp_cmcs(commander.get('cmc') or 0)
    targets['recommendedLands'] = recommended_lands([], settings['deckSize'])
    targets['typeWeights'] = weights
    targets['offerOdds'] = offer_odds(spells, weights, settings.get('optionsPerRound') or 3)
    promote_late_ramp(spells, targets['rampMaxCmc'])       # high-curve commander: its 4-mana ramp is Early Ramp

    rng.shuffle(spells)
    rng.shuffle(lands)
    return {'commander': commander, 'spells': spells, 'lands': lands, 'typeWeights': weights, 'targets': targets,
            'commandTower': command_tower, 'archetypes': archetypes_from_taglinks(default_page.get('_taglinks'))}


def _thin(page: Optional[Dict[str, Any]]) -> bool:
    """Too little data to draft from (e.g. a rare archetype at one bracket)."""
    if not page:
        return True
    views = [cv for cl in page.get('cardlists', []) or [] for cv in cl.get('cardviews', []) or []]
    decks = max([cv.get('potential_decks') or 0 for cv in views] or [0])
    return len(views) < 60 or decks < 15


def build_theme_pool(source: CardSource, commander_slug: str, archetype: Dict[str, Any], commander: Dict[str, Any],
                     settings: Dict[str, Any], base_targets: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Spells and deck targets for one archetype (EDHREC theme page + the archetype's average deck).

    Uses the player's bracket when EDHREC has enough decks there, otherwise all brackets.
    """
    bracket = settings['bracket']
    theme = archetype['slug']
    with ThreadPoolExecutor(max_workers=2) as ex:
        f_page = ex.submit(source.edhrec_theme_page, commander_slug, bracket, theme)
        f_avg = ex.submit(source.average_deck, commander_slug, bracket, theme)
        page, avg = f_page.result(), f_avg.result()
    if _thin(page) and bracket != 'any':
        with ThreadPoolExecutor(max_workers=2) as ex:
            f_page = ex.submit(source.edhrec_theme_page, commander_slug, 'any', theme)
            f_avg = ex.submit(source.average_deck, commander_slug, 'any', theme)
            page, avg = f_page.result() or page, f_avg.result() or avg
    if not page:
        raise DraftError(f'Could not load the {archetype.get("name", theme)} archetype from EDHREC', 502)
    avg = avg or {}
    cands = collect_edhrec_candidates([('theme', page)], settings['includeGameChangers'])
    names = [n for n, c in cands.items() if not c.get('isLand')]
    avg_names = [n for n in avg.get('cards', []) if n not in BASIC_LAND_NAMES]
    sf_cards, _missing = source.scryfall_collection(list(dict.fromkeys(names + avg_names)))
    find = scryfall_finder(sf_cards)
    colors = commander.get('colorIdentity') or []
    excluded = {commander['name'], commander['name'].split(' // ')[0]}
    spells: List[Dict[str, Any]] = []
    seen: set = set()
    for name in names:
        sf = find(name)
        if not sf:
            continue
        c = cands[name]
        card = scryfall_to_card(sf, {'synergy': round(c.get('synergy') or 0, 3),
                                     'inclusionRate': round(c.get('inclusionRate') or 0, 3),
                                     'tiers': ['theme'], 'source': 'edhrec', 'archetype': archetype.get('name')})
        if card['type'] == 'Land' or card['name'] in seen or not card_allowed(card, colors, excluded, settings['includeGameChangers'],
                                                                                        settings.get('solRingGameChanger', True)):
            continue
        seen.add(card['name'])
        spells.append(card)
    avg_cards = [scryfall_to_card(sf) for sf in (find(n) for n in avg.get('cards', [])) if sf]
    targets = None
    if avg_cards:
        targets = dict(base_targets or {})
        targets.update(compute_targets(settings['deckSize'], avg_cards, average_deck_size=len(avg.get('cards', [])) or None))
        targets['archetype'] = archetype.get('name')
    promote_late_ramp(spells, (targets or base_targets or {}).get('rampMaxCmc', 3))
    return {'slug': theme, 'name': archetype.get('name', theme), 'count': archetype.get('count'),
            'spells': spells, 'targets': targets, 'typeWeights': avg.get('typeWeights')}


# ==========================================
# Blessings: any-number cards (Relentless Rats, Hare Apparent, Nazgul)
# ==========================================
# A commander whose EDHREC page lists a card a deck can run any number of may be blessed with it at the
# start of the draft: every card pick then carries that card as a bonus 4th option, until its limit (7 Seven
# Dwarves, 9 Nazgul). Each copy is drafted. Offers blend in cards from the card's own EDHREC page (the pile
# archetype) as the player takes copies: share = copies / (copies + BLESSING_HALF), and the first
# BLESSING_FRONT_PICKS picks hold at least one such card, so the plan is visible early.
BLESSING_BASE = 0.25           # chance = BASE + PER_INCLUSION x share of the commander's decks running the card
BLESSING_PER_INCLUSION = 0.70
BLESSING_MAX = 0.95            # ...never quite certain
BLESSING_FRONT_PICKS = 3
BLESSING_HALF = 4              # copies taken at which half the offer comes from the archetype
BLESSING_TITLES = {
    'Relentless Rats': 'Rat', 'Rat Colony': 'Rat', 'Hare Apparent': 'Hare', 'Nazgûl': 'Nazgûl',
    'Slime Against Humanity': 'Slime', "Dragon's Approach": 'Dragon', "Sphinx's Approach": 'Sphinx',
    'Persistent Petitioners': 'Petitioner', 'Shadowborn Apostle': 'Apostle', 'Cid, Timeless Artificer': 'Artificer',
    'Tempest Hawk': 'Hawk', 'Seven Dwarves': 'Dwarves', 'Templar Knight': 'Templar', 'Legion Conquistador': 'Conquistador',
    'Battalion Foot Soldier': 'Foot Soldier', 'Gathering Throng': 'Throng', 'Andromedan Automatons': 'Automaton',
}
# Card page lists that describe the pile deck (not commanders, mana rocks or lands).
BLESSING_LISTS = ('topcards', 'highliftcards', 'creatures', 'instants', 'sorceries', 'utilityartifacts',
                  'enchantments', 'planeswalkers', 'newcards')


def blessing_title(name: str) -> str:
    return f"Blessing of the {BLESSING_TITLES.get(name) or name.split(',')[0].split()[-1]}"


def roll_blessing(spells: List[Dict[str, Any]], rng: random.Random) -> Optional[Dict[str, Any]]:
    """The Blessing for a commander, or None: its most-played any-number card, with a chance that grows with
    how many of the commander's decks run it (Rat Colony in 79% of Marrow-Gnawer decks: 80%)."""
    cands = [c for c in spells if c.get('anyNumber') is not None and (c.get('inclusionRate') or 0) > 0]
    roll = rng.random()
    if not cands:
        return None
    card = max(cands, key=lambda c: (c.get('inclusionRate') or 0, c['name']))
    if roll >= min(BLESSING_MAX, BLESSING_BASE + BLESSING_PER_INCLUSION * (card.get('inclusionRate') or 0)):
        return None
    return {'name': card['name'], 'title': blessing_title(card['name']), 'limit': card['anyNumber'],
            'inclusionRate': card.get('inclusionRate'), 'card': card}


def card_page_slug(name: str) -> str:
    base = unicodedata.normalize('NFD', name.split(' // ')[0])
    base = ''.join(ch for ch in base if unicodedata.category(ch) != 'Mn').lower().replace("'", '')
    return re.sub(r'[^a-z0-9]+', '-', base).strip('-')


def build_blessing_pool(source: CardSource, card_name: str, commander: Dict[str, Any],
                        settings: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Spells from the blessed card's EDHREC page (what Hare Apparent decks play) that fit this commander."""
    data = source.edhrec_json(f'cards/{card_page_slug(card_name)}') or {}
    page = (data.get('container') or {}).get('json_dict') or {}
    lists = [cl for cl in page.get('cardlists', []) or [] if cl.get('tag') in BLESSING_LISTS]
    cands = collect_edhrec_candidates([('blessing', {'cardlists': lists})], settings['includeGameChangers'])
    if not cands:
        return []
    sf_cards, _ = source.scryfall_collection(list(cands))
    find = scryfall_finder(sf_cards)
    colors = commander.get('colorIdentity') or []
    excluded = {commander['name'], commander['name'].split(' // ')[0], card_name}
    spells = []
    for name, c in cands.items():
        sf = find(name)
        if not sf:
            continue
        # Card pages have no synergy score; "high lift" cards are the ones that stand out in these decks.
        card = scryfall_to_card(sf, {'synergy': 0.3 if 'highliftcards' in c['lists'] else 0.1,
                                     'inclusionRate': round(c.get('inclusionRate') or 0, 3),
                                     'tiers': ['blessing'], 'source': 'edhrec', 'blessing': card_name})
        if card['type'] == 'Land' or card.get('anyNumber') is not None or \
                not card_allowed(card, colors, excluded, settings['includeGameChangers'],
                                 settings.get('solRingGameChanger', True)):
            continue
        spells.append(card)
    return spells


# ==========================================
# OFFER GENERATION (once per player per round)
# ==========================================

# ---- How likely a card is to be offered: fit (inclusion x synergy) x price ----
# Goal: offers feel like "your average good card for this commander", synergy is a bonus,
# and expensive cards are a pleasant surprise instead of an every-round thing.
PRICE_FLAT_UNTIL = 6.0         # $: no price effect up to here
PRICE_FALLOFF = 1.0            # above it, weight = (PRICE_FLAT_UNTIL / price) ** PRICE_FALLOFF
INCLUSION_FULL_AT = 0.15       # inclusion rate where a card counts as "normal" for this commander
INCLUSION_FLOOR = 0.2          # weight of obscure cards (inclusion near 0)
INCLUSION_STAPLE_AT = 0.6      # above this, staples are gently damped...
INCLUSION_STAPLE_MIN = 0.75    # ...down to this weight at 100% inclusion
SYNERGY_BONUS = 1.5            # +150% weight at synergy +1.0 (capped at +0.5 -> +75%)
SYNERGY_PENALTY = 2.0          # negative synergy (played less here than elsewhere) fades, floor 0.5


def _price_value(card: Dict[str, Any]) -> Optional[float]:
    try:
        return float(card.get('price'))
    except (TypeError, ValueError):
        return None


def price_factor(price: Optional[float]) -> float:
    """1 up to $6, then falls off: $10 -> 0.6, $15 -> 0.4, $30 -> 0.2, $60 -> 0.1."""
    if not price or price <= PRICE_FLAT_UNTIL:
        return 1.0
    return (PRICE_FLAT_UNTIL / price) ** PRICE_FALLOFF


def inclusion_factor(inc: float) -> float:
    """Ramps up to "normal" at 15% inclusion, flat across the typical range, staples slightly damped."""
    inc = max(0.0, min(1.0, inc or 0))
    if inc < INCLUSION_FULL_AT:
        return INCLUSION_FLOOR + (1 - INCLUSION_FLOOR) * inc / INCLUSION_FULL_AT
    if inc > INCLUSION_STAPLE_AT:
        return 1 - (1 - INCLUSION_STAPLE_MIN) * (inc - INCLUSION_STAPLE_AT) / (1 - INCLUSION_STAPLE_AT)
    return 1.0


def synergy_factor(syn: float) -> float:
    syn = syn or 0
    if syn >= 0:
        return 1 + SYNERGY_BONUS * min(syn, 0.5)
    return max(0.5, 1 + SYNERGY_PENALTY * syn)


def base_weight(card: Dict[str, Any], rules: Optional[Dict[str, Any]] = None) -> float:
    """Fit for this commander (inclusion x synergy) x price. See the constants above. `rules` (draft
    settings) can switch each factor off."""
    rules = rules or {}
    w = 1.0
    if rules.get('weightInclusion', True):
        w *= inclusion_factor(card.get('inclusionRate') or 0)
    if rules.get('weightSynergy', True):
        w *= synergy_factor(card.get('synergy') or 0)
    if rules.get('weightPrice', True):
        w *= price_factor(_price_value(card))
    rate = rules.get('tutorRate', 1.0)
    if rate < 1.0 and card.get('name') in special_rounds.tutor_names():
        w *= rate
    return w * recent_sets.multiplier(card.get('name', ''), rules.get('newCardBias', 'off'))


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
                   k: int, rng: random.Random, ideal_ramp: Optional[List[int]] = None,
                   tilt: float = 0.0, rules: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """`tilt`: commander power balancing (api/commander_power.py); + leans toward the commander's top cards.
    `rules`: the draft settings; the advanced ones switch individual weighting rules off."""
    rules = rules or {}
    candidates = [c for c in pool if c['name'] not in used]
    if rules.get('tutorRate', 1.0) <= 0:        # tutor rate 0: never offered
        candidates = [c for c in candidates if c['name'] not in special_rounds.tutor_names()]
    if not candidates:
        return []
    total_offered = sum(offered_types.values())

    def type_factor(c):
        if not type_weights or c['type'] == 'Land' or not rules.get('typeBalance', True):
            return 1.0
        want = type_weights.get(c['type'], 0.03)
        have = (offered_types.get(c['type'], 0) + 1) / (total_offered + 3)
        # A light nudge (0.8x-1.25x): drafting well is the player's job, so a missing card type is never handed back.
        return max(0.8, min(1.25, (want / max(have, 0.01)) ** 0.25))

    scores = (recs or {}).get('scores') or {}
    coverage = sum(1 for c in candidates if c['name'] in scores) / len(candidates) if scores else 0.0
    ideal = set(ideal_ramp or [])

    def ramp_factor(c):
        # Ramp that curves into the commander (e.g. 2-mana rocks for a 4-drop) shows up more often.
        roles = c.get('roles') or []      # 'slowramp' (Treasure from combat or crimes) won't get you there early
        return 1.35 if ideal and rules.get('rampCurve', True) and 'ramp' in roles and 'slowramp' not in roles \
            and int(c.get('cmc') or 0) in ideal else 1.0

    weights = [base_weight(c, rules) * adaptive_factor(c, recs, coverage) * type_factor(c) * ramp_factor(c)
               * commander_power.balance_factor(c, tilt) for c in candidates]
    if rules.get('thinCounterspells', True):
        weights = thin_counterspells(candidates, weights)
    # Oversample, then keep k with distinct types where possible (variety inside a round).
    picked = [candidates[i] for i in weighted_sample(candidates, weights, min(len(candidates), k * 4), rng)]
    offer: List[Dict[str, Any]] = []
    types = set()
    for c in picked:
        if len(offer) == k:
            break
        if not rules.get('roundVariety', True) or c['type'] not in types or len(types) >= len({p['type'] for p in picked}):
            offer.append(c)
            types.add(c['type'])
    for c in picked:
        if len(offer) == k:
            break
        if c not in offer:
            offer.append(c)
    return offer


def thin_counterspells(candidates: List[Dict[str, Any]], weights: List[float],
                       share: float = COUNTERSPELL_SHARE) -> List[float]:
    """Scale counterspells down so they make up at most `share` of the offer weight. Commanders whose decks
    run lots of counterspells (Eluge, Talrand) would otherwise be offered them constantly; most pools are
    already under the cap and are left alone."""
    total = sum(weights)
    counter = sum(w for c, w in zip(candidates, weights) if c.get('counterspell'))
    if not total or counter / total <= share or counter >= total:
        return weights
    s = counter / total
    f = share * (1 - s) / (s * (1 - share))
    return [w * f if c.get('counterspell') else w for c, w in zip(candidates, weights)]


# Auto-pick on timeout, in the playgroup's order of importance: fill the commander's card-type mix, then its
# mana curve, then high synergy and pricey cards. Each part scores about -1..1 before its weight.
AUTO_PICK_WEIGHTS = {'type': 4.0, 'curve': 3.0, 'synergy': 2.0, 'price': 1.5, 'inclusion': 0.5}


def _gap_score(expected: float, have: float) -> float:
    """+1 when this kind of card is 2+ short of where the deck should be by now, -1 when 2+ over."""
    return max(-1.0, min(1.0, (expected - have) / 2.0))


def auto_pick_score(card: Dict[str, Any], picked: List[Dict[str, Any]], targets: Optional[Dict[str, Any]]) -> float:
    w = AUTO_PICK_WEIGHTS
    synergy = max(-1.0, min(1.0, (card.get('synergy') or 0) / 0.4))
    price = _price_value(card) or 0.0
    score = (w['synergy'] * synergy + w['price'] * min(1.0, math.log10(1 + max(price, 0)) / math.log10(51))
             + w['inclusion'] * (card.get('inclusionRate') or 0))
    if card.get('type') == 'Land' or not targets:
        return score
    spells = [c for c in picked if c.get('type') != 'Land']
    n = len(spells) + 1                       # the deck once this card is in
    types = {t: v for t, v in (targets.get('typeWeights') or {}).items() if v}
    if types:
        share = types.get(card.get('type'), 0) / sum(types.values())
        score += w['type'] * _gap_score(share * n, sum(1 for c in spells if c.get('type') == card.get('type')))
    curve = targets.get('curve') or []
    if sum(curve) and not (is_x_spell(card) or card.get('offCurve')):
        b = min(7, int(card.get('cmc') or 0))
        have = curve_buckets(spells)[b]
        score += w['curve'] * _gap_score(curve[b] / sum(curve) * n, have)
    return score


def offer_odds(spells: List[Dict[str, Any]], type_weights: Optional[Dict[str, float]], k: int = 3) -> Dict[str, float]:
    """How often an offer holds at least one creature / card-advantage card, for the pace tips (docs/js/draft/tips.js).
    Simulated drafts with real pools land within a few points (Krenko measured: creatures 84%, card advantage 23%;
    a little low on creatures for spell-heavy commanders like Talrand, which only makes the tip show earlier).
    Creatures blend the pool's share with the commander's type mix, since type balancing nudges offers toward it."""
    n = len(spells) or 1
    pool_c = sum(1 for c in spells if c.get('type') == 'Creature') / n
    tw = {t: v for t, v in (type_weights or {}).items() if v and t != 'Land'}
    share_c = (pool_c + tw.get('Creature', pool_c) / (sum(tw.values()) or 1)) / 2 if tw else pool_c
    share_a = sum(1 for c in spells if 'advantage' in (c.get('roles') or [])) / n
    return {'creature': round(1 - (1 - share_c) ** k, 3), 'advantage': round(1 - (1 - share_a) ** k, 3)}


def best_offer_index(offers: List[Dict[str, Any]], picked: Optional[List[Dict[str, Any]]] = None,
                     targets: Optional[Dict[str, Any]] = None) -> int:
    """The timeout auto-pick: see AUTO_PICK_WEIGHTS. Never the blessed card (a gift, not a pick)."""
    if not offers:
        return -1
    regular = [i for i, c in enumerate(offers) if not c.get('blessed')] or list(range(len(offers)))
    return max(regular, key=lambda i: (auto_pick_score(offers[i], picked or [], targets), offers[i].get('synergy') or 0))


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
    # Conspiracies start in the command zone: they don't count toward the deck size.
    conspiracies = [c for c in keep if is_conspiracy(c)]
    keep = [c for c in keep if not is_conspiracy(c)]
    total = 1 + len(keep) + sum(clean_basics.values())
    if total < settings['deckSize']:
        raise DraftError(f'Deck has {total} cards, needs at least {settings["deckSize"]}')
    if total > settings['deckSize'] + MAX_EXTRA_CARDS:
        raise DraftError(f'Deck has {total} cards; at most {settings["deckSize"] + MAX_EXTRA_CARDS}')
    return {'cards': keep, 'basics': clean_basics, 'total': total, 'conspiracies': conspiracies}


MAX_EXTRA_CARDS = 60          # decks may run over the target size (e.g. self-mill), within reason


def is_conspiracy(card: Dict[str, Any]) -> bool:
    return 'Conspiracy' in (card.get('typeLine') or '')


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


def is_mdfc_land(card: Dict[str, Any]) -> bool:
    """A modal double-faced spell whose back face is a land (Turntimber Symbiosis)."""
    if card.get('type') == 'Land':
        return False
    faces = (card.get('typeLine') or '').split('//')
    return len(faces) > 1 and any('Land' in f for f in faces[1:])


def recommended_lands(spells: List[Dict[str, Any]], deck_size: int) -> int:
    """24 lands at 60 cards, 39 at 100 (the user's rule), linear in between and beyond: 32 at 80."""
    return int(math.floor(LANDS_AT_60 + (deck_size - 60) * (LANDS_AT_100 - LANDS_AT_60) / 40 + 0.5))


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
    conspiracy_rounds = [r for r, c in picked.items() if is_conspiracy(c)]
    picked = {r: c for r, c in picked.items() if not is_conspiracy(c)}
    if saved:
        keep = [int(r) for r in saved.get('keepRounds', []) if int(r) in picked]
        basics = {c: max(0, int(n)) for c, n in (saved.get('basics') or {}).items() if c in identity and int(n) > 0}
    else:
        keep = sorted(picked)
        spells = [picked[r] for r in keep if picked[r]['type'] != 'Land']
        lands = [r for r in keep if picked[r]['type'] == 'Land']
        mdfc_lands = [c for c in spells if is_mdfc_land(c)]      # spell // land cards fill land slots too
        basics = basics_split(commander, spells, max(0, recommended_lands(spells, deck_size) - len(lands) - len(mdfc_lands) - extra))
    total = 1 + extra + len(keep) + sum(basics.values())
    # Too many cards: cut the weakest spells first (players expect to cut spells, not lands).
    while total > deck_size:
        spells_kept = [r for r in keep if picked[r]['type'] != 'Land']
        if spells_kept:
            keep.remove(min(spells_kept, key=lambda r: (picked[r].get('anyNumber') is not None, keep_score(picked[r]))))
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
    return sorted(keep + conspiracy_rounds), basics, include_tower


def deck_list_text(commander: Dict[str, Any], cards: List[Dict[str, Any]], basics: Dict[str, int]) -> str:
    lines = [f'1 {commander["name"]}']
    counts: Dict[str, int] = {}
    for c in sorted(cards, key=lambda c: (TYPE_ORDER.index(c['type']) if c['type'] in TYPE_ORDER else 99, c['cmc'], c['name'])):
        counts[c['name']] = counts.get(c['name'], 0) + 1      # Blessing cards: one line per name (6 Hare Apparent)
    lines += [f'{n} {name}' for name, n in counts.items()]
    for color in ['W', 'U', 'B', 'R', 'G', 'C']:
        if basics.get(color):
            lines.append(f'{basics[color]} {BASIC_FOR_COLOR[color]}')
    return '\n'.join(lines)


# ==========================================
# ENGINE
# ==========================================

# Direct image files: Tabletop Simulator refuses URLs that don't point at a .jpg/.png.
BASIC_IMAGES = {
    'Plains': 'https://cards.scryfall.io/large/front/4/e/4ef17ed4-a9b5-4b8e-b4cb-2ecb7e5898c3.jpg',
    'Island': 'https://cards.scryfall.io/large/front/1/7/17e2b637-72b1-4457-aaba-66d51107be4c.jpg',
    'Swamp': 'https://cards.scryfall.io/large/front/3/1/319bc1f0-ee42-44e5-b08b-735613ded2ba.jpg',
    'Mountain': 'https://cards.scryfall.io/large/front/2/7/279df7e2-2a3b-464a-a7df-e91da28e3a8c.jpg',
    'Forest': 'https://cards.scryfall.io/large/front/d/2/d232fcc2-12f6-401a-b1aa-ddff11cb9378.jpg',
    'Wastes': 'https://cards.scryfall.io/large/front/b/a/baf8f4f2-9f25-4cd2-8d78-1041e134aeac.jpg',
}


def tts_image(name: str) -> str:
    """An image URL Tabletop Simulator can load for a card by name."""
    if name in BASIC_IMAGES:
        return BASIC_IMAGES[name]
    return 'https://api.scryfall.com/cards/named?format=image&version=large&exact=' + urllib.parse.quote(name)


# A fixed deck for checking the Tabletop Simulator importer: double-faced cards and Conspiracies.
_TEST_CARDS = ['Delver of Secrets // Insectile Aberration', 'Valki, God of Lies // Tibalt, Cosmic Impostor',
               "Emeria's Call // Emeria, Shattered Skyclave", 'Brutal Cathar // Moonrage Brute', 'Sol Ring',
               'Fable of the Mirror-Breaker // Reflection of Kiki-Jiki', 'Arcane Signet']
TEST_DECK = {
    'code': 'TESTDFC', 'name': 'TTS importer test', 'playerName': 'Test',
    'commander': {'name': 'Esika, God of the Tree // The Prismatic Bridge'},
    'cards': [{'name': n} for n in _TEST_CARDS],
    'commandZone': [{'name': n, 'type': 'Conspiracy'} for n in ('Power Play', 'Backup Plan')],
    'basics': {'G': 6, 'R': 5}, 'deckList': '',
}


def tts_faces(raw: Optional[Dict[str, Any]]) -> List[Dict[str, str]]:
    """Each face's TTS nickname ("Name\\nType line\\nN CMC") and description (rules text + P/T or loyalty),
    matching the MTG Deck Loader so the table's scripts recognise the card and its other face."""
    if not raw:
        return []
    cmc = raw.get('cmc')
    if cmc is None and raw.get('card_faces'):
        cmc = raw['card_faces'][0].get('cmc')
    cmc_text = str(int(cmc)) if isinstance(cmc, (int, float)) and float(cmc).is_integer() else str(cmc or 0)

    def face(f: Dict[str, Any]) -> Dict[str, str]:
        text = f.get('oracle_text') or ''
        if f.get('power') is not None and f.get('toughness') is not None:
            text += f"\n[b]{f['power']}/{f['toughness']}[/b]"
        elif f.get('loyalty') is not None:
            text += f"\n[b]{f['loyalty']}[/b]"
        elif f.get('defense') is not None:
            text += f"\n[b]{f['defense']}[/b]"
        type_line = f.get('type_line') or raw.get('type_line') or ''
        name = (f.get('name') or '').replace('"', '')
        return {'name': f"{name}\n{type_line}\n{cmc_text} CMC", 'description': text}

    faces = raw.get('card_faces') or []
    if faces and all(x.get('image_uris') for x in faces):      # real double-faced card: one entry per side
        return [face(x) for x in faces]
    if faces:                                                   # split/adventure: one face, both texts
        merged = dict(raw, oracle_text='\n\n'.join(f"{x.get('name')}\n{x.get('oracle_text') or ''}" for x in faces))
        return [face(merged)]
    return [face(raw)]


def _direct_image(url: Optional[str]) -> bool:
    return bool(url) and 'cards.scryfall.io/' in url


def _tts_large(url: str) -> str:
    # large size, and no ?timestamp: TTS judges the format by the end of the URL
    return url.replace('cards.scryfall.io/normal/', 'cards.scryfall.io/large/').split('?')[0] if url else url


def _code(n: int, alphabet: str = string.ascii_uppercase + string.digits) -> str:
    return ''.join(random.SystemRandom().choice(alphabet) for _ in range(n))


class DraftEngine:
    def __init__(self, store, source: Optional[CardSource] = None, clock: Callable[[], float] = time.time,
                 pool_builder: Optional[Callable] = None, theme_builder: Optional[Callable] = None,
                 blessing_builder: Optional[Callable] = None,
                 power_lookup: Optional[Callable[[str], Optional[Dict[str, Any]]]] = None):
        self.store = store
        self.source = source or CardSource()
        if isinstance(self.source, CardSource) and self.source.cache is None:
            self.source.cache = store
        self.clock = clock
        self.pool_builder = pool_builder or build_player_pool
        self.theme_builder = theme_builder or build_theme_pool
        self.blessing_builder = blessing_builder or build_blessing_pool
        self.power_lookup = power_lookup or (lambda slug: commander_power.power_for(slug, self.store, self.source))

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
    @staticmethod
    def _k_prep(d, p): return f'draft:{d}:prep:{p}'
    @staticmethod
    def _k_theme(d, p): return f'draft:{d}:theme:{p}'
    @staticmethod
    def _k_bless(d, p): return f'draft:{d}:bless:{p}'     # the Blessing's archetype spells
    @staticmethod
    def _k_perkuse(d, p): return f'draft:{d}:perkuse:{p}'
    @staticmethod
    def _k_sel(d, p): return f'draft:{d}:sel:{p}'    # round -> currently selected (not locked-in) card

    # ---------- limited-use perks (one SET NX slot per use: safe under concurrency) ----------
    def _use_slot(self, draft_id: str, player_id: str, kind: str, allowed: int) -> Optional[int]:
        for n in range(max(0, int(allowed or 0))):
            if self.store.set_nx(f'draft:{draft_id}:use:{player_id}:{kind}:{n}', '1', ex=DRAFT_TTL):
                return n
        return None

    def _release_slot(self, draft_id: str, player_id: str, kind: str, n: int) -> None:
        self.store.delete(f'draft:{draft_id}:use:{player_id}:{kind}:{n}')

    def _uses(self, draft_id: str, player_id: str, kind: str, allowed: int) -> int:
        keys = [f'draft:{draft_id}:use:{player_id}:{kind}:{n}' for n in range(max(0, int(allowed or 0)))]
        return sum(1 for v in (self.store.multi_get(keys) if keys else []) if v is not None)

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
                     session_code: Optional[str] = None, start_at: Optional[float] = None) -> Dict[str, Any]:
        """`start_at`: when round 1 should begin (the lobby's launch countdown); default: after startDelaySeconds."""
        if not players:
            raise DraftError('A draft needs at least one player')
        settings = normalize_settings(raw_settings)
        draft_id = _code(8)
        seed = random.SystemRandom().randrange(2 ** 31)
        effects = {p['id']: draft_effects(p.get('perks')) for p in players}

        def build(p):
            rng = random.Random(f'{seed}:{p["id"]}')
            # Players with more cards per offer need a bigger pool.
            mine = dict(settings, optionsPerRound=settings['optionsPerRound'] + effects[p['id']]['extraOptions'])
            res = self.pool_builder(self.source, p['commanderSlug'], p.get('commanderName'), mine, rng)
            blessing = roll_blessing(res.get('spells') or [], random.Random(f'{seed}:{p["id"]}:blessing')) \
                if settings.get('blessings') else None
            arch: List[Dict[str, Any]] = []
            if blessing:
                try:
                    arch = self.blessing_builder(self.source, blessing['name'], res['commander'], settings)
                except Exception as e:  # noqa: BLE001  (the Blessing still works without its archetype cards)
                    print(f'[draft] blessing pool failed for {blessing["name"]}: {e}')
            return dict(res, blessing=blessing, blessingPool=arch)

        balancing = len(players) > 1 and commander_power.BALANCE_LEVELS.get(settings['balance'], 0) > 0

        def power(p):
            if not balancing:            # alone, or balancing off: power isn't needed (and can be slow)
                return None
            try:
                return self.power_lookup(p.get('commanderSlug') or '')
            except Exception as e:  # noqa: BLE001  (balancing is optional: never block a draft on it)
                print(f'[draft] commander power lookup failed: {e}')
                return None

        with ThreadPoolExecutor(max_workers=min(4, len(players)) + 2) as ex:
            f_powers = [ex.submit(power, p) for p in players]
            results = list(ex.map(build, players))
            powers = [f.result() for f in f_powers]
        tilts = commander_power.balance_tilts([(pw or {}).get('power') for pw in powers], settings['balance'])

        # Special rounds are rolled once for the whole table, so everyone gets them at the same time.
        schedule = special_rounds.build_schedule(settings, random.Random(f'{seed}:schedule'),
                                                 [((r or {}).get('commander') or {}).get('cmc') for r in results])
        total_rounds = len(schedule)
        now = self.clock()
        meta_players = []
        for p, res, pw, tilt in zip(players, results, powers, tilts):
            pool = {'spells': res['spells'], 'lands': res['lands'], 'typeWeights': res['typeWeights'],
                    'idealRampCmc': (res.get('targets') or {}).get('idealRampCmc', [])}
            self.store.set(self._k_pool(draft_id, p['id']), json.dumps(pool), ex=DRAFT_TTL)
            if res.get('blessing'):
                self.store.set(self._k_bless(draft_id, p['id']), json.dumps(res.get('blessingPool') or []), ex=DRAFT_TTL)
            eff = effects[p['id']]
            meta_players.append({
                'id': p['id'], 'name': p.get('name') or 'Player', 'number': p.get('number'),
                'commander': res['commander'], 'perks': p.get('perks', []), 'targets': res['targets'],
                'commandTower': res.get('commandTower'), 'effects': eff,
                'options': settings['optionsPerRound'] + eff['extraOptions'],
                'archetypes': (res.get('archetypes') or []) if eff['archetype'] else [],
                'theme': None, 'themeRounds': 0, 'blessing': res.get('blessing'),
                'power': pw, 'balanceTilt': tilt,
            })

        # Archetype choices happen first, in sync: nobody starts drafting until everyone has chosen.
        prep = any(mp['archetypes'] for mp in meta_players)
        meta = {
            'id': draft_id, 'sessionCode': session_code, 'seed': seed,
            'settings': settings, 'players': meta_players,
            'phase': 'prep' if prep else 'drafting', 'round': 0, 'totalRounds': total_rounds, 'schedule': schedule,
            'prepDeadline': now + PREP_SECONDS if prep else None,
            'roundStartedAt': (now + settings['startDelaySeconds'] + PREP_SECONDS) if prep
                              else max(now, start_at) if start_at is not None else now + settings['startDelaySeconds'],
            'createdAt': now, 'buildStartedAt': None, 'buildDeadline': None,
        }
        self._save_meta(meta)
        if not prep:
            for p in meta_players:      # round 0 is ready before the countdown ends
                self.ensure_offers(meta, p['id'], 0)
        return meta

    # ---------- archetype prep ----------
    def _choosers(self, meta: Dict[str, Any]) -> List[Dict[str, Any]]:
        return [p for p in meta['players'] if p.get('archetypes')]

    def _prep_states(self, meta: Dict[str, Any]) -> Dict[str, Optional[Dict[str, Any]]]:
        choosers = self._choosers(meta)
        raw = self.store.multi_get([self._k_prep(meta['id'], p['id']) for p in choosers]) if choosers else []
        return {p['id']: (json.loads(v) if v else None) for p, v in zip(choosers, raw)}

    def submit_prep(self, draft_id: str, player_id: str, archetype_slug: Optional[str]) -> Dict[str, Any]:
        """Choose an archetype (or None to decline). One choice per player; loading it takes a few seconds."""
        meta = self._maybe_advance(self._load_meta(draft_id))
        me = self._player(meta, player_id)
        if not me:
            raise DraftError('You are not in this draft', 403)
        if meta['phase'] != 'prep':
            raise DraftError('The archetype choice is over', 409)
        if not me.get('archetypes'):
            raise DraftError('You do not have Archetype Focus', 400)
        if self.clock() > meta['prepDeadline'] + PREP_GRACE_SECONDS:
            raise DraftError('Time is up for choosing an archetype', 409)
        key = self._k_prep(draft_id, player_id)
        if not archetype_slug:
            self.store.set_nx(key, json.dumps({'status': 'declined'}), ex=DRAFT_TTL)
            return self.get_state(draft_id, player_id)
        archetype = next((a for a in me['archetypes'] if a['slug'] == archetype_slug), None)
        if not archetype:
            raise DraftError('Choose one of the archetypes offered to you')
        if not self.store.set_nx(key, json.dumps({'status': 'building', 'slug': archetype['slug'], 'name': archetype['name']}),
                                 ex=DRAFT_TTL):
            return self.get_state(draft_id, player_id)     # already chosen (double click / second tab)
        try:
            theme = self.theme_builder(self.source, me['commander'].get('edhrecSlug') or '', archetype,
                                       me['commander'], meta['settings'], me.get('targets'))
            if len(theme.get('spells') or []) < 10:
                raise DraftError(f'EDHREC has too few {archetype["name"]} cards for this commander; pick another', 502)
        except Exception:
            self.store.delete(key)    # let the player choose again
            raise
        self.store.set(self._k_theme(draft_id, player_id), json.dumps(theme), ex=DRAFT_TTL)
        self.store.set(key, json.dumps({'status': 'done', 'slug': archetype['slug'], 'name': archetype['name']}), ex=DRAFT_TTL)
        state = self.get_state(draft_id, player_id)
        return state

    def _maybe_finish_prep(self, meta: Dict[str, Any], now: float) -> Dict[str, Any]:
        states = self._prep_states(meta)
        done = all(s and s.get('status') in ('done', 'declined') for s in states.values())
        if not done:
            loading = any(s and s.get('status') == 'building' for s in states.values())
            limit = meta['prepDeadline'] + (PREP_BUILD_GRACE_SECONDS if loading else PREP_GRACE_SECONDS)
            if now <= limit:
                return meta
        if not self.store.set_nx(f'draft:{meta["id"]}:prepdone', '1', ex=STEP_LOCK_SECONDS):
            time.sleep(0.05)
            return self._load_meta(meta['id'])
        meta = self._load_meta(meta['id'])
        if meta['phase'] != 'prep':
            return meta                     # someone else already finished it
        choosers = self._choosers(meta)
        themes = self.store.multi_get([self._k_theme(meta['id'], p['id']) for p in choosers]) if choosers else []
        for p, raw in zip(choosers, themes):
            st = states.get(p['id'])
            if not (st and st.get('status') == 'done' and raw):
                continue
            theme = json.loads(raw)
            p['theme'] = {'slug': theme['slug'], 'name': theme['name'], 'count': theme.get('count')}
            p['themeRounds'] = min(p['effects'].get('archetypeRounds') or ARCHETYPE_ROUNDS, meta['settings']['spellRounds'])
            if theme.get('targets'):
                p['targets'] = theme['targets']
        meta['phase'] = 'drafting'
        meta['round'] = 0
        meta['roundStartedAt'] = now + meta['settings']['startDelaySeconds']
        meta['prepFinishedAt'] = now
        self._save_meta(meta)
        for p in meta['players']:
            self.ensure_offers(meta, p['id'], 0)
        return meta

    # ---------- offers ----------
    @staticmethod
    def _schedule(meta: Dict[str, Any]) -> List[Dict[str, Any]]:
        return meta.get('schedule') or special_rounds.default_schedule(meta['settings'])

    def _entry(self, meta: Dict[str, Any], r: int) -> Dict[str, Any]:
        sched = self._schedule(meta)
        return sched[r] if 0 <= r < len(sched) else {'kind': 'land'}

    def round_kind(self, meta: Dict[str, Any], r: int) -> str:
        return 'land' if self._entry(meta, r)['kind'] == 'land' else 'spell'

    def round_info(self, meta: Dict[str, Any], r: int) -> Dict[str, Any]:
        """Where round r sits in the draft: card pick n of N, land pick, or a bonus (surprise) pick."""
        sched = self._schedule(meta)
        before = sched[:r]
        entry = self._entry(meta, r)
        info = {'kind': entry['kind'], 'special': special_rounds.describe(entry),
                'spellIndex': sum(1 for e in before if e['kind'] == 'spell'),
                'spellRounds': meta['settings']['spellRounds'], 'landRounds': meta['settings']['landRounds']}
        if entry['kind'] == 'land':
            info['landNumber'] = sum(1 for e in before if e['kind'] == 'land') + 1
        elif entry['kind'] == 'spell':
            info['pickNumber'] = info['spellIndex'] + 1
        info['nextSpecial'] = None          # special rounds are a surprise (except to Scouts: see next_special)
        return info

    def next_special(self, meta: Dict[str, Any], r: int) -> Optional[Dict[str, Any]]:
        """The next special round after round r, for the Scout perk: what it is and how many picks away."""
        sched = self._schedule(meta)
        for r2 in range(r + 1, len(sched)):
            desc = special_rounds.describe(sched[r2])
            if desc:
                return {**desc, 'inRounds': r2 - r}
        return None

    def round_seconds(self, meta: Dict[str, Any], r: int) -> int:
        entry = self._entry(meta, r)
        if entry['kind'] == 'land':
            return meta['settings'].get('landSeconds', meta['settings']['pickSeconds'])
        secs = meta['settings']['pickSeconds']
        if secs and entry.get('special') == 'speed':
            return special_rounds.SPEED_SECONDS
        factor = special_rounds.time_factor(entry) if meta['settings'].get('specialExtraTime', True) else 1
        return int(round(secs * factor)) if secs else secs

    def _generate(self, meta: Dict[str, Any], player_id: str, r: int, history: Dict[str, str],
                  salt: str = '') -> List[Dict[str, Any]]:
        """A fresh offer for round r that repeats nothing offered before (including mulliganed cards), plus
        the player's Blessing card on every card pick until they have as many copies as it allows."""
        offer = self._offer(meta, player_id, r, history, salt)
        bless = (self._player(meta, player_id) or {}).get('blessing')
        if bless and self._entry(meta, r)['kind'] == 'spell':
            limit = bless.get('limit') or 0
            if not limit or self._blessing_copies(meta, player_id, bless) < limit:
                offer.append(dict(bless['card'], blessed=True))
        return offer

    def _blessing_copies(self, meta: Dict[str, Any], player_id: str, bless: Dict[str, Any]) -> int:
        return sum(1 for c in self._picked_cards(meta['id'], player_id).values() if c.get('name') == bless['name'])

    def _blessing_slots(self, meta: Dict[str, Any], player_id: str, r: int, k: int, bless: Dict[str, Any],
                        rng: random.Random) -> int:
        """How many of a normal offer's k cards come from the Blessing's archetype."""
        copies = self._blessing_copies(meta, player_id, bless)
        n = int(k * copies / (copies + BLESSING_HALF) + rng.random())
        if self.round_info(meta, r)['spellIndex'] < BLESSING_FRONT_PICKS:
            n = max(n, 1)
        return max(0, min(n, k - 1))

    def _offer(self, meta: Dict[str, Any], player_id: str, r: int, history: Dict[str, str],
               salt: str = '') -> List[Dict[str, Any]]:
        me = self._player(meta, player_id) or {}
        pool = json.loads(self.store.get(self._k_pool(meta['id'], player_id)) or '{}')
        used = set()
        offered_types: Dict[str, int] = {}
        for raw in history.values():
            for c in json.loads(raw):
                used.add(c['name'])
                offered_types[c['type']] = offered_types.get(c['type'], 0) + 1
        if meta['settings'].get('noExtraTurns', True):
            used |= special_rounds.extra_turn_names()      # never offered, from any source
        bless = me.get('blessing')
        if bless:
            used.add(bless['name'])         # only ever the bonus option
        recs_raw = self.store.get(self._k_recs(meta['id'], player_id)) if meta['settings'].get('adaptive', False) else None
        recs = json.loads(recs_raw) if recs_raw else None
        rng = random.Random(f'{meta["seed"]}:{player_id}:{r}{salt}')
        k = me.get('options') or meta['settings']['optionsPerRound']
        tilt = me.get('balanceTilt') or 0.0

        def offer_from(*a, **kw):
            return generate_offer(*a, tilt=tilt, rules=meta['settings'], **kw)

        entry = self._entry(meta, r)
        if entry['kind'] == 'land' and not entry.get('special'):
            return offer_from(pool.get('lands', []), used, {}, None, recs, k, rng)
        if entry.get('special') in special_rounds.NETWORK_ROUNDS:
            offer = self._network_offer(meta, player_id, entry['special'], pool, used, k, rng)
            if len(offer) < k:
                offer += offer_from(pool.get('spells', []), used | {c['name'] for c in offer}, offered_types,
                                        pool.get('typeWeights'), recs, k - len(offer), rng)
            return offer
        if entry.get('special'):
            k = special_rounds.options_for(entry, k)
            cands = special_rounds.candidates(entry, pool, (me.get('commander') or {}).get('colorIdentity') or [], used)
            if cands is not None:
                if entry['special'] in ('essentials', 'mana_value'):
                    offer = offer_from(cands, used, offered_types, None, recs, k, rng)
                elif entry['special'] == 'wincons':
                    # Poison only for decks that already have infect / toxic / poison cards (or such a commander).
                    infect = 'poison' in ((me.get('commander') or {}).get('cutTags') or []) or any(
                        'poison' in (c.get('cutTags') or []) for c in self._picked_cards(meta['id'], player_id).values())
                    offer = special_rounds.wincon_offer(cands, pool, used, k, rng, infect=infect,
                                                        include_gc=meta['settings'].get('includeGameChangers', True))
                elif special_rounds.is_list_round(entry):
                    # Tech lists: up to 2 synergy picks for this commander, and always at least one wildcard.
                    tech = special_rounds.is_tech_round(entry)
                    sure = special_rounds.tech_on_commander_page(
                        cands, pool, min(k - 1, special_rounds.TECH_GUARANTEED)) if tech else []
                    rest = [c for c in cands if c['name'] not in {s['name'] for s in sure}]
                    # The other slots: gold cards get their fair share (special_rounds.list_weight), a bit more in tech rounds.
                    bonus = special_rounds.TECH_GOLD_BONUS if tech else 1.0
                    weights = [special_rounds.list_weight(c, bonus) for c in rest]
                    offer = sure + [rest[i] for i in weighted_sample(rest, weights, min(k - len(sure), len(rest)), rng)]
                    rng.shuffle(offer)
                else:
                    offer = rng.sample(cands, min(k, len(cands)))
                if len(offer) < k:      # not enough special cards: fill with ordinary ones
                    fill_from = pool.get('lands', []) if entry['special'] == 'premium_lands' else pool.get('spells', [])
                    offer += offer_from(fill_from, used | {c['name'] for c in offer}, offered_types,
                                            pool.get('typeWeights'), recs, k - len(offer), rng)
                return offer
        offer: List[Dict[str, Any]] = []
        if entry['kind'] == 'spell' and not entry.get('special') and \
                self.round_info(meta, r)['spellIndex'] < (me.get('themeRounds') or 0):
            theme = json.loads(self.store.get(self._k_theme(meta['id'], player_id)) or 'null')
            if theme:
                offer = offer_from(theme.get('spells', []), used, offered_types,
                                       theme.get('typeWeights') or pool.get('typeWeights'), recs, k, rng,
                                       ideal_ramp=pool.get('idealRampCmc'))
        blended = False
        if bless and not offer and entry['kind'] == 'spell' and not entry.get('special'):
            n = self._blessing_slots(meta, player_id, r, k, bless, rng)
            if n:
                arch = json.loads(self.store.get(self._k_bless(meta['id'], player_id)) or '[]')
                offer = offer_from(arch, used, offered_types, None, recs, n, rng)
                blended = bool(offer)
        if len(offer) < k:     # (archetype pool ran dry) top up from the commander's pool
            more = offer_from(pool.get('spells', []), used | {c['name'] for c in offer}, offered_types,
                                  pool.get('typeWeights'), recs, k - len(offer), rng, ideal_ramp=pool.get('idealRampCmc'))
            offer += more
        if blended:
            rng.shuffle(offer)
        return offer

    def _network_offer(self, meta: Dict[str, Any], player_id: str, key: str, pool: Dict[str, Any],
                       used: set, k: int, rng: random.Random) -> List[Dict[str, Any]]:
        """New Cards and Final Round offers (Recommander + Scryfall). Empty on failure: the caller fills in."""
        me = self._player(meta, player_id) or {}
        commander = me.get('commander') or {}
        colors = commander.get('colorIdentity') or []
        deck = [c['name'] for c in self._picked_cards(meta['id'], player_id).values()]
        include_gc = meta['settings'].get('includeGameChangers')
        sol_gc = meta['settings'].get('solRingGameChanger', True)
        excluded = {commander.get('name', ''), commander.get('name', '').split(' // ')[0]} | used | set(deck)
        try:
            if key in ('final', 'refined'):
                ranked = self.source.recommander_top(commander.get('name', ''), deck) or []
                names = [n for n in ranked if n not in excluded]
                if key == 'refined':
                    # Less tuned than the Final round: a random spread of Recommander's suggestions
                    # past its very top picks.
                    rest = names[3:60] or names
                    names = rng.sample(rest, min(len(rest), 20))
                names = names[:20]
                found, _ = self.source.scryfall_collection(names)
                by_name = {sf.get('name'): sf for sf in found}
                cards = []
                for n in names:
                    sf = by_name.get(n)
                    if not sf:
                        continue
                    card = scryfall_to_card(sf, {'source': 'recommander', 'synergy': 0, 'inclusionRate': 0, 'tiers': []})
                    if card['type'] != 'Land' and card_allowed(card, colors, excluded, include_gc, sol_gc):
                        cards.append(card)
                    if len(cards) == k:
                        break
                if len(cards) < k:      # Recommander unavailable: the highest-synergy cards left in the pool
                    rest = sorted((c for c in pool.get('spells', []) if c['name'] not in used | {x['name'] for x in cards}),
                                  key=lambda c: -(c.get('synergy') or 0))
                    cards += rest[:k - len(cards)]
                return cards
            # New Cards: recent, non-reprint cards in your colors, ranked by Recommander for your deck.
            fresh = [scryfall_to_card(sf, {'source': 'new', 'synergy': 0, 'inclusionRate': 0, 'tiers': []})
                     for sf in self.source.new_cards(colors)]
            fresh = [c for c in fresh if card_allowed(c, colors, excluded, include_gc, sol_gc)]
            if not fresh:
                return []
            scores = self.source.recommander_scores(commander.get('name', ''), deck, [c['name'] for c in fresh]) or {}
            ranked = sorted(fresh, key=lambda c: -scores.get(c['name'], -1e9)) if scores else fresh
            top = ranked[:max(k * 4, 12)]
            return rng.sample(top, min(k, len(top)))
        except Exception as e:  # noqa: BLE001
            print(f'[draft] {key} round failed: {e}')
            return []

    def ensure_offers(self, meta: Dict[str, Any], player_id: str, r: int) -> List[Dict[str, Any]]:
        """This player's offers for round r, generating them on first use (first writer wins)."""
        key = self._k_offers(meta['id'], player_id)
        existing = self.store.hget(key, str(r))
        if existing is not None:
            return json.loads(existing)
        offer = self._generate(meta, player_id, r, self.store.hgetall(key))
        self.store.hsetnx(key, str(r), json.dumps(offer))
        self.store.expire(key, DRAFT_TTL)
        return json.loads(self.store.hget(key, str(r)) or '[]')

    def reroll(self, draft_id: str, player_id: str, round_idx: int, seen: int = 0) -> Dict[str, Any]:
        """Mulligan perk: replace this round's offer with new cards. `seen` = mulligans the client has
        already seen applied to this round, so a double click can't spend two."""
        meta = self._maybe_advance(self._load_meta(draft_id))
        me = self._player(meta, player_id)
        if not me:
            raise DraftError('You are not in this draft', 403)
        allowed = (me.get('effects') or {}).get('rerolls', 0)
        if not allowed:
            raise DraftError('You do not have a mulligan perk', 400)
        if meta['phase'] != 'drafting' or round_idx != meta['round']:
            raise DraftError('That round is over', 409)
        now = self.clock()
        deadline = self._deadline(meta)
        if now < meta['roundStartedAt'] - 0.3:
            raise DraftError('This round has not started yet', 409)
        if deadline is not None and now > deadline:
            raise DraftError('Time is up for this round', 409)
        picks_key = self._k_picks(draft_id, player_id)
        if self.store.hget(picks_key, str(round_idx)) is not None:
            raise DraftError('You already picked this round', 409)
        version_key = f'draft:{draft_id}:rr:{player_id}:{round_idx}:{int(seen)}'
        if not self.store.set_nx(version_key, '1', ex=DRAFT_TTL):
            return self.get_state(draft_id, player_id)          # this mulligan already happened
        slot = self._use_slot(draft_id, player_id, 'reroll', allowed)
        if slot is None:
            self.store.delete(version_key)
            raise DraftError('No mulligans left', 409)
        key = self._k_offers(draft_id, player_id)
        current = self.ensure_offers(meta, player_id, round_idx)
        history = self.store.hgetall(key)
        fresh = self._generate(meta, player_id, round_idx, history, salt=f':mull{int(seen) + 1}')
        if not any(not c.get('blessed') for c in fresh):      # (the Blessing card alone is not a new offer)
            self._release_slot(draft_id, player_id, 'reroll', slot)
            self.store.delete(version_key)
            raise DraftError('No other cards left to offer', 409)
        previous = json.loads(history.get(f'x{round_idx}', '[]'))
        self.store.hset_many(key, {str(round_idx): json.dumps(fresh), f'x{round_idx}': json.dumps(previous + current)})
        self.store.hset_many(self._k_perkuse(draft_id, player_id), {f'rr{round_idx}': str(int(seen) + 1)})
        self.store.hset_many(self._k_sel(draft_id, player_id), {str(round_idx): '-1'})     # new cards, no selection
        self.store.expire(self._k_perkuse(draft_id, player_id), DRAFT_TTL)
        if self.store.hget(picks_key, str(round_idx)) is not None:
            # A pick (or the timeout auto-pick) landed meanwhile: it was made from the old cards.
            self.store.hset_many(key, {str(round_idx): json.dumps(current)})
            self._release_slot(draft_id, player_id, 'reroll', slot)
            raise DraftError('You already picked this round', 409)
        state = self.get_state(draft_id, player_id)
        state['rerolled'] = True
        return state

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
        if not meta['settings'].get('adaptive', False):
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
        theme = json.loads(self.store.get(self._k_theme(meta['id'], player_id)) or 'null') if me.get('theme') else None
        offered = {c['name'] for raw in self.store.hgetall(self._k_offers(meta['id'], player_id)).values() for c in json.loads(raw)}
        extra = (theme or {}).get('spells', [])
        remaining = list(dict.fromkeys(c['name'] for c in extra + pool.get('spells', []) + pool.get('lands', [])
                                       if c['name'] not in offered))
        scores = self.source.recommander_scores(me['commander']['name'], [c['name'] for c in picked.values()], remaining)
        if getattr(self.source, 'rate_limited', False):
            self.store.set('recs:backoff', '1', ex=120)
            self.source.rate_limited = False
        if scores is not None:
            self.store.set(self._k_recs(meta['id'], player_id),
                           json.dumps({'scores': scores, 'picks': len(picked), 'at': self.clock()}), ex=DRAFT_TTL)

    # ---------- round logic ----------
    def _deadline(self, meta: Dict[str, Any]) -> Optional[float]:
        secs = self.round_seconds(meta, meta['round'])
        return meta['roundStartedAt'] + secs if secs else None

    @staticmethod
    def _k_seen(d, p): return f'draft:{d}:seen:{p}'

    @staticmethod
    def _tracks_presence(meta: Dict[str, Any]) -> bool:
        s = meta['settings']
        return len(meta['players']) > 1 and (not s.get('pickSeconds') or not s.get('landSeconds', s.get('pickSeconds')))

    def _mark_seen(self, meta: Dict[str, Any], player_id: str) -> None:
        if self._tracks_presence(meta) and self._player(meta, player_id):
            self.store.set(self._k_seen(meta['id'], player_id), '1', ex=ABSENT_SECONDS)

    def _absent(self, meta: Dict[str, Any], player_id: str) -> bool:
        return self.store.get(self._k_seen(meta['id'], player_id)) is None

    def _picked_flags(self, meta: Dict[str, Any], r: int) -> List[bool]:
        pairs = [(self._k_picks(meta['id'], p['id']), str(r)) for p in meta['players']]
        return [v is not None for v in self.store.multi_hget(pairs)]

    def _maybe_advance(self, meta: Dict[str, Any]) -> Dict[str, Any]:
        """Advance through every finished round (and finish building at the deadline)."""
        for _ in range(meta['totalRounds'] + 3):
            now = self.clock()
            if meta['phase'] == 'prep':
                meta = self._maybe_finish_prep(meta, now)
                if meta['phase'] == 'prep':
                    return meta
                continue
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
            # Timed multiplayer rounds always run to the timer (players keep switching their
            # selection until then). Solo and untimed rounds move on once everyone has picked.
            waits_for_timer = deadline is not None and len(meta['players']) > 1
            gone_ok = False
            if not (timed_out or (all(flags) and not waits_for_timer)):
                # Untimed multiplayer: don't wait forever for players who left.
                gone_ok = deadline is None and len(meta['players']) > 1 and any(flags) \
                    and now > meta['roundStartedAt'] + ABSENT_SECONDS \
                    and all(self._absent(meta, p['id']) for p, f in zip(meta['players'], flags) if not f)
                if not gone_ok:
                    return meta
            if not self.store.set_nx(self._k_adv(meta['id'], r), '1', ex=STEP_LOCK_SECONDS):
                time.sleep(0.05)   # someone else is advancing this round; read their result
                return self._load_meta(meta['id'])
            fresh = self._load_meta(meta['id'])
            if fresh['phase'] != 'drafting' or fresh['round'] != r:
                meta = fresh               # a request that held an expired claim already advanced it
                continue
            meta = fresh
            missing = [p for p, has_pick in zip(meta['players'], flags) if not has_pick]
            selections = self.store.multi_hget([(self._k_sel(meta['id'], p['id']), str(r)) for p in missing]) if missing else []
            for p, sel in zip(missing, selections):
                offers = self.ensure_offers(meta, p['id'], r)
                # Multiplayer: time ran out, so the card the player had selected is the pick.
                picked = list(self._picked_cards(meta['id'], p['id']).values())
                value = f'{best_offer_index(offers, picked, p.get("targets"))}:auto'
                if sel is not None and sel.lstrip('-').isdigit() and 0 <= int(sel) < len(offers):
                    value = sel
                self.store.hsetnx(self._k_picks(meta['id'], p['id']), str(r), value)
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
        if not self.store.set_nx(f'draft:{meta["id"]}:autofinal', '1', ex=STEP_LOCK_SECONDS):
            time.sleep(0.05)
            return self._load_meta(meta['id'])
        meta = self._load_meta(meta['id'])
        if meta.get('buildFinalized'):
            return meta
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
    def _picks(self, draft_id: str, player_id: str) -> Dict[int, Dict[str, Any]]:
        """round -> {index, index2, indexes, auto}. Stored as "i", "i:auto" or "i,j[,k...]" (Double Pick / Greedy)."""
        out = {}
        for r, v in self.store.hgetall(self._k_picks(draft_id, player_id)).items():
            body, _, flag = v.partition(':')
            idx = [int(x) for x in body.split(',')]
            out[int(r)] = {'index': idx[0], 'index2': idx[1] if len(idx) > 1 else None, 'indexes': idx, 'auto': flag == 'auto'}
        return out

    def _picked_cards(self, draft_id: str, player_id: str) -> Dict[int, Dict[str, Any]]:
        """round -> card. The second card of a double pick is keyed BONUS_ROUND + round."""
        picks = self._picks(draft_id, player_id)
        offers = self.store.hgetall(self._k_offers(draft_id, player_id))
        cards = {}
        for r, pick in picks.items():
            row = json.loads(offers.get(str(r), '[]'))
            for n, i in enumerate(pick['indexes']):
                if 0 <= i < len(row):
                    key = n * BONUS_ROUND + r
                    cards[key] = dict(row[i], round=key, autoPicked=pick['auto'] and n == 0, **({'bonus': True} if n else {}))
        return cards

    @staticmethod
    def _in_pick_order(picked: Dict[int, Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [c for _, c in sorted(picked.items(), key=lambda kv: (kv[0] % BONUS_ROUND, kv[0]))]

    @staticmethod
    def _slim(card: Dict[str, Any]) -> Dict[str, Any]:
        keep = ('name', 'image', 'imageBack', 'cmc', 'type', 'typeLine', 'manaCost', 'colorIdentity', 'roles',
                'round', 'autoPicked', 'bonus', 'rarity', 'archetype')
        return {k: card[k] for k in keep if k in card}

    def get_table(self, draft_id: str, player_id: Optional[str]) -> Dict[str, Any]:
        """What everyone at the table has drafted so far (live: picks show up as soon as they're made)."""
        meta = self._maybe_advance(self._load_meta(draft_id))
        if not self._player(meta, player_id):
            raise DraftError('You are not in this draft', 403)
        players = []
        for p in meta['players']:
            cards = self._in_pick_order(self._picked_cards(draft_id, p['id']))
            curve: Dict[str, int] = {}
            for c in cards:
                if c.get('type') != 'Land':
                    b = str(min(7, int(c.get('cmc') or 0)))
                    curve[b] = curve.get(b, 0) + 1
            players.append({
                'id': p['id'], 'name': p['name'], 'number': p.get('number'), 'isYou': p['id'] == player_id,
                'commander': {k: p['commander'].get(k) for k in ('name', 'image', 'artCrop', 'colorIdentity')},
                'theme': p.get('theme'), 'pickCount': len(cards),
                'lands': sum(1 for c in cards if c.get('type') == 'Land'), 'curve': curve,
                'recent': [self._slim(c) for c in cards[-3:][::-1]],
            })
        return {'draftId': draft_id, 'phase': meta['phase'], 'round': meta['round'], 'players': players,
                'serverNow': self.clock()}

    def get_player_picks(self, draft_id: str, viewer_id: Optional[str], target_id: str) -> Dict[str, Any]:
        """Another player's picks so far, for the spectate drawer."""
        meta = self._maybe_advance(self._load_meta(draft_id))
        if not self._player(meta, viewer_id):
            raise DraftError('You are not in this draft', 403)
        target = self._player(meta, target_id)
        if not target:
            raise DraftError('No such player in this draft', 404)
        cards = self._in_pick_order(self._picked_cards(draft_id, target_id))
        return {'player': {'id': target['id'], 'name': target['name'], 'commander': target['commander'],
                           'theme': target.get('theme'), 'targets': target.get('targets')},
                'cards': [self._slim(c) for c in cards], 'round': meta['round'], 'phase': meta['phase']}

    def get_state(self, draft_id: str, player_id: Optional[str], include_pool: bool = False) -> Dict[str, Any]:
        meta = self._load_meta(draft_id)
        self._mark_seen(meta, player_id)
        meta = self._maybe_advance(meta)
        now = self.clock()
        me = self._player(meta, player_id)
        r = meta['round']
        drafting = meta['phase'] == 'drafting'

        pick_flags = self._picked_flags(meta, r) if drafting else [True] * len(meta['players'])
        prepping = meta['phase'] == 'prep'
        prep_states = self._prep_states(meta) if prepping else {}
        deck_raw = self.store.multi_get([self._k_deck(draft_id, p['id']) for p in meta['players']])
        decks = [json.loads(d) if d else None for d in deck_raw]
        all_final = all(d is not None for d in decks)
        phase = 'complete' if meta['phase'] == 'building' and all_final else meta['phase']

        state: Dict[str, Any] = {
            'draftId': draft_id, 'serverNow': now, 'phase': phase,
            'settings': meta['settings'], 'round': r, 'totalRounds': meta['totalRounds'],
            'roundKind': self.round_kind(meta, r) if drafting else None,
            'roundInfo': self.round_info(meta, r) if drafting else None,
            'roundSeconds': self.round_seconds(meta, r) if drafting else None,
            'roundStartedAt': meta['roundStartedAt'] if drafting else None,
            'deadline': self._deadline(meta) if drafting else None,
            'buildDeadline': meta.get('buildDeadline') if phase == 'building' else None,
            'prepDeadline': meta.get('prepDeadline') if prepping else None,
            'sessionCode': meta.get('sessionCode'),
            'players': [{
                'id': p['id'], 'name': p['name'], 'number': p.get('number'),
                'commander': {k: p['commander'].get(k) for k in ('name', 'image', 'artCrop', 'colorIdentity')},
                'pickedThisRound': pick_flags[i],
                'finalized': decks[i] is not None,
                'deckCode': decks[i]['code'] if decks[i] else None,
                'isYou': p['id'] == player_id,
                'theme': p.get('theme'),
                'blessing': {k: (p.get('blessing') or {}).get(k) for k in ('name', 'title', 'limit')} if p.get('blessing') else None,
                'choosingArchetype': bool(prepping and p.get('archetypes')),
                # what they're choosing between, so the players waiting on them have something to look at
                'archetypeOptions': [{'name': a.get('name'), 'count': a.get('count')} for a in p.get('archetypes') or []] if prepping else None,
                'prepStatus': (prep_states.get(p['id']) or {}).get('status') if prepping else None,
            } for i, p in enumerate(meta['players'])],
        }
        if me:
            eff = me.get('effects') or draft_effects(me.get('perks'))
            state['you'] = {'id': me['id'], 'name': me['name'], 'commander': me['commander'],
                            'perks': me.get('perks', []), 'targets': me.get('targets'),
                            'commandTower': me.get('commandTower'), 'effects': eff,
                            'options': me.get('options') or meta['settings']['optionsPerRound'],
                            'theme': me.get('theme'), 'themeRounds': me.get('themeRounds') or 0,
                            'blessing': me.get('blessing'),
                            'rerollsLeft': max(0, eff.get('rerolls', 0) - self._uses(draft_id, me['id'], 'reroll', eff.get('rerolls', 0))),
                            'doublePicksLeft': max(0, eff.get('doublePicks', 0) - self._uses(draft_id, me['id'], 'double', eff.get('doublePicks', 0))),
                            'takeAllLeft': max(0, eff.get('takeAll', 0) - self._uses(draft_id, me['id'], 'greedy', eff.get('takeAll', 0)))}
            if drafting and state.get('roundInfo') and (eff.get('scout') or draft_effects(me.get('perks')).get('scout')):
                state['roundInfo'] = {**state['roundInfo'], 'nextSpecial': self.next_special(meta, r)}
            if prepping:
                state['you']['archetypes'] = me.get('archetypes') or []
                state['you']['prep'] = prep_states.get(me['id'])
            picks = self._picks(draft_id, me['id'])
            state['picks'] = {str(k): v for k, v in picks.items()}
            if drafting and r in picks and r + 1 < meta['totalRounds']                     and self._entry(meta, r + 1).get('special') in special_rounds.NETWORK_ROUNDS:
                # The next round's cards come from Recommander/Scryfall (slow): fetch them now, while this
                # player waits for the round to end, instead of eating into the next round's timer.
                self.ensure_offers(meta, me['id'], r + 1)
            if drafting:
                offers = self.ensure_offers(meta, me['id'], r)   # generated during the gap, shown at start
                if now >= meta['roundStartedAt'] - REVEAL_AHEAD_SECONDS:
                    state['offers'] = offers
                    info = state['roundInfo']
                    state['themeRound'] = info['kind'] == 'spell' and not info['special'] and info['spellIndex'] < (me.get('themeRounds') or 0)
                    if eff.get('rerolls'):
                        state['rerollsThisRound'] = int(self.store.hget(self._k_perkuse(draft_id, me['id']), f'rr{r}') or 0)
                    sel = self.store.hget(self._k_sel(draft_id, me['id']), str(r))
                    state['selected'] = int(sel) if sel is not None and sel.isdigit() else None
            if include_pool or phase in ('building', 'complete'):
                state['pool'] = self._in_pick_order(self._picked_cards(draft_id, me['id']))
            if phase == 'building':
                saved = self.store.get(self._k_build(draft_id, me['id']))
                state['savedBuild'] = json.loads(saved) if saved else None
            myi = meta['players'].index(me)
            if decks[myi]:
                state['deck'] = decks[myi]
        return state

    # ---------- writes ----------
    def select_offer(self, draft_id: str, player_id: str, round_idx: int, index: int) -> Dict[str, Any]:
        """Multiplayer: remember the card a player is leaning toward. If time runs out before they
        lock in, this card is their pick (instead of the most-played one)."""
        meta = self._maybe_advance(self._load_meta(draft_id))
        if not self._player(meta, player_id):
            raise DraftError('You are not in this draft', 403)
        if meta['phase'] != 'drafting' or round_idx != meta['round']:
            raise DraftError('That round is over', 409)
        offers = self.ensure_offers(meta, player_id, round_idx)
        if not (0 <= index < len(offers)):
            raise DraftError('Invalid card choice')
        if self.store.hget(self._k_picks(draft_id, player_id), str(round_idx)) is not None:
            return {'selected': None, 'picked': True}
        self.store.hset_many(self._k_sel(draft_id, player_id), {str(round_idx): str(index)})
        self.store.expire(self._k_sel(draft_id, player_id), DRAFT_TTL)
        return {'selected': index, 'round': round_idx}

    def submit_pick(self, draft_id: str, player_id: str, round_idx: int, index: int,
                    index2: Optional[int] = None, indexes: Optional[List[int]] = None) -> Dict[str, Any]:
        """Pick a card. Double Pick takes two (`index2`); Greedy takes the whole offer (`indexes`)."""
        meta = self._maybe_advance(self._load_meta(draft_id))
        me = self._player(meta, player_id)
        if not me:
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
        extra = [int(index2)] if index2 is not None and int(index2) >= 0 else []
        extra += [int(i) for i in (indexes or [])]
        chosen = [index] + extra
        value, slot, kind = str(index), None, None
        if extra:
            if len(set(chosen)) != len(chosen) or not all(0 <= i < len(offers) for i in chosen):
                raise DraftError('Choose different cards from this offer')
            eff = me.get('effects') or {}
            if len(chosen) == 2 and eff.get('doublePicks'):
                kind, allowed = 'double', eff['doublePicks']
            elif len(chosen) == len(offers):
                kind, allowed = 'greedy', eff.get('takeAll', 0)
            else:
                raise DraftError('You can only take two cards with Double Pick, or all of them with Greedy')
            if self.store.hget(self._k_picks(draft_id, player_id), str(round_idx)) is None:
                slot = self._use_slot(draft_id, player_id, kind, allowed)
                if slot is None:
                    raise DraftError('No double picks left' if kind == 'double' else 'Greedy is used up', 409)
                value = ','.join(map(str, chosen))
        accepted = self.store.hsetnx(self._k_picks(draft_id, player_id), str(round_idx), value)
        if not accepted and slot is not None:
            self._release_slot(draft_id, player_id, kind, slot)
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
            'autoBuilt': auto, 'targets': me.get('targets'), 'commandZone': result['conspiracies'],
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
        if code.upper().strip() == TEST_DECK['code']:
            return json.loads(json.dumps(TEST_DECK))
        raw = self.store.get(self._k_share(code.upper().strip()))
        if not raw:
            raise DraftError('Deck not found or expired', 404)
        return json.loads(raw)

    def tts_deck(self, code: str) -> Dict[str, Any]:
        """Everything a Tabletop Simulator importer needs to spawn the deck from its short code.

        One entry per distinct card with a count; images are Scryfall URLs (basics included),
        so the importer never has to look anything up.
        """
        deck = self.get_shared_deck(code)
        everything = [deck['commander'], *deck['cards'], *(deck.get('commandZone') or [])]
        # TTS only loads direct image files; look up anything without one in a single Scryfall call.
        front = lambda name: name.split(' // ')[0]          # Scryfall looks up double-faced cards by their front name
        # One Scryfall lookup for the whole deck: images for anything without a direct one, and each
        # face's name/type/rules text in the format the table's card scripts (DFC flip buttons) read.
        names = sorted({front(c['name']) for c in everything} | {BASIC_FOR_COLOR[k] for k in (deck.get('basics') or {})})
        found: Dict[str, Dict[str, Any]] = {}
        raws: Dict[str, Dict[str, Any]] = {}
        try:
            for raw in self.source.scryfall_collection(names)[0]:
                found[front(raw.get('name', ''))] = scryfall_to_card(raw)
                raws[front(raw.get('name', ''))] = raw
        except Exception as e:  # noqa: BLE001 - a missing picture beats no deck
            print(f'[draft] TTS card lookup failed: {e}')

        def entry(card: Dict[str, Any], count: int = 1) -> Dict[str, Any]:
            src = card if _direct_image(card.get('image')) else found.get(front(card['name']), card)
            return {'name': card['name'], 'count': count, 'scryfallId': card.get('scryfallId') or None,
                    'image': _tts_large(src.get('image')) or tts_image(card['name']),
                    'imageBack': _tts_large(src.get('imageBack')) or None,
                    'type': card.get('type'), 'cmc': card.get('cmc'), 'faces': tts_faces(raws.get(front(card['name'])))}

        counts: Dict[str, int] = {}
        for c in deck['cards']:             # Blessing cards (9 Nazgul): one entry with a count
            counts[c['name']] = counts.get(c['name'], 0) + 1
        firsts = {c['name']: c for c in reversed(deck['cards'])}
        cards = [entry(firsts[name], n) for name, n in counts.items()]
        for color in ['W', 'U', 'B', 'R', 'G', 'C']:
            n = (deck.get('basics') or {}).get(color)
            if n:
                name = BASIC_FOR_COLOR[color]
                cards.append({'name': name, 'count': n, 'scryfallId': None, 'image': tts_image(name),
                              'imageBack': None, 'type': 'Land', 'cmc': 0, 'faces': tts_faces(raws.get(name))})
        return {'code': deck['code'], 'name': deck.get('name'), 'player': deck.get('playerName'),
                'commander': entry(deck['commander']), 'cards': cards,
                'commandZone': [entry(c) for c in deck.get('commandZone') or []],   # Conspiracies: not part of the deck
                'total': 1 + sum(c['count'] for c in cards), 'deckList': deck.get('deckList', '')}
