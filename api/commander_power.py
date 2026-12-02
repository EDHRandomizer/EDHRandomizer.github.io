"""How strong a commander's typical Bracket 2 deck is, and how the draft evens that out.

Score: a weighted sum of z-scores (see WEIGHTS). EDHREC signals (where owners rate the commander's decks,
salt) plus our own (what the commander does by itself, its cost, how many widely played staples and tutors
its Bracket 2 average deck runs, the deck's curve). The scale (each signal's mean and spread) comes from the
weekly table (scripts/commander_power.py -> api/data/commander_power.json), so a commander that's missing
from the table can be scored live on the same scale.

Balancing (lobby setting Off / Light / Full) only touches the card pool: compared with the rest of the
table, a weaker commander's offers lean toward the cards highest on its own EDHREC page (most included by
its decks) and pricier ones, a stronger commander's toward its less-played, cheaper cards. No generic
staples are pushed in. Solo drafts have no one to balance against.
"""
import json
import math
import os
import re
import statistics
from typing import Any, Callable, Dict, Iterable, List, Optional

from api.card_roles import roles_for

TABLE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'commander_power.json')

# Signal -> (weight, +1 if higher means stronger else -1)
WEIGHTS = {
    'bracket': (0.30, +1),      # mean bracket owners give the commander's decks (shrunk toward the average)
    'salt': (0.10, +1),         # EDHREC salt score (not rated yet -> average)
    'engine': (0.15, +1),       # the commander itself ramps / draws / removes / makes tokens / tutors / is a GC
    'cmd_mv': (0.05, -1),       # cheaper commanders come online sooner (self cost reduction counted)
    'card_rank': (0.25, -1),    # mean log10 EDHREC rank of the B2 average deck's nonland cards (staple density)
    'deck_mv': (0.05, -1),      # mean mana value of those cards
    'tutors': (0.10, +1),       # tutors in the B2 average deck
}
SHRINK_DECKS = 150              # a commander's bracket mean counts as if it had this many extra average decks

TIERS = [(0.6, 'Strong'), (0.2, 'Above average'), (-0.2, 'Average'), (-0.6, 'Below average'), (-math.inf, 'Weak')]

# Repeatable engines the role classifier doesn't see: token makers, tutors and draw on the commander itself.
_TRIGGER = re.compile(r'^(whenever|at the beginning|at end of)|^[^:"]*\{[^}]+\}[^:"]*:', re.I)
_TOKENS = re.compile(r'\bcreate\b[^.]*\btokens?\b', re.I)
_TUTOR = re.compile(r'search your library for (?![^.]*\b(lands?|basic|forest|plains|island|swamp|mountain)\b)', re.I)
_DRAWS = re.compile(r'\bdraws? (a|two|three|x|that many|cards?)\b', re.I)
_SELF_REDUCE = re.compile(r'this spell costs \{?[\dx]+\}? less|costs \{1\} less to cast for each', re.I)
_ROLE_LETTER = {'ramp': 'R', 'advantage': 'A', 'removal': 'X', 'wipe': 'W'}

# ---- Draft fit: commanders that play badly in a draft (counterspell control, combo) ----
_COUNTERSPELL = re.compile(r'counter target (spell|noncreature|instant|creature spell|activated|triggered)', re.I)
_STAX = re.compile(r"(don't untap|doesn't untap|can't untap|players can't|each player can't|can't cast more than|"
                   r"costs? \{[12]\} more|skips? (their|your) (untap|draw))", re.I)
_EXTRA_TURN = re.compile(r'take an extra turn', re.I)
COMBO_PIECES = {
    "Thassa's Oracle", 'Demonic Consultation', 'Tainted Pact', 'Dramatic Reversal', 'Isochron Scepter', 'Basalt Monolith',
    'Rings of Brighthearth', 'Walking Ballista', 'Exquisite Blood', 'Sanguine Bond', 'Kiki-Jiki, Mirror Breaker',
    'Splinter Twin', 'Pestermite', 'Deceiver Exarch', 'Zealous Conscripts', 'Food Chain', 'Underworld Breach',
    'Ad Nauseam', 'Doomsday', 'Laboratory Maniac', 'Jace, Wielder of Mysteries', 'Dualcaster Mage', 'Twinflame',
    'Heliod, Sun-Crowned', 'Mikaeus, the Unhallowed', 'Triskelion', "Ashnod's Altar", 'Phyrexian Altar', 'Nim Deathmantle',
    'Grim Monolith', 'Power Artifact', 'Peregrine Drake', 'Palinchron', 'Deadeye Navigator', 'Ghostly Flicker',
    'Freed from the Real', 'Bloom Tender', 'Devoted Druid', 'Vizier of Remedies', 'Worldgorger Dragon', 'Necrotic Ooze',
    'Gravecrawler', 'Phyrexian Delver', 'Aetherflux Reservoir', "Bolas's Citadel", "Sensei's Divining Top",
    'Paradox Engine', 'Displacer Kitten', 'Hullbreaker Horror',
}
FIT_HALF_AT = 3.0       # this many "unfun points" halves how often a commander is offered
FIT_FLOOR = 0.15        # ...and it never drops below this (they still turn up now and then)
FIT_OVERRIDES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'commander_fit_overrides.json')


# EDHREC tag shares (share of the commander's decks with the tag): no points up to `lo` (about the 90th
# percentile of the top 1400 commanders), 3 points at `hi` (about the 99th), at most 4.
# Stax isn't held against a commander, and extra turns are handled by the "Ban extra-turn cards" setting.
FIT_TAGS = {
    'counterspells': (('control', 'counterspells'), 0.10, 0.26),
    'combo': (('combo',), 0.09, 0.19),     # B2 decks rarely run combo pieces, so the tag carries combo
}
FIT_MIN_POINTS = 2.0    # below this a commander isn't flagged at all


def _tag_points(tags: Dict[str, float], keys, lo: float, hi: float) -> float:
    share = sum(tags.get(k, 0) for k in keys)
    return min(4.0, max(0.0, 3 * (share - lo) / (hi - lo)))


def fit_points(sig: Dict[str, Any]) -> Dict[str, float]:
    """Why a commander plays badly in a draft, as points per reason (none = fine): counterspells beyond 5 and
    known combo pieces beyond 2 in its Bracket 2 average deck (1.5 points each), plus how unusually often EDHREC
    tags its decks control or combo. Counterspells and combo count the same."""
    tags = sig.get('tags') or {}
    deck = {
        'counterspells': max(0, sig.get('counterspells', 0) - 5) * 1.5,
        'combo': max(0, sig.get('combo_pieces', 0) - 2) * 1.5,
    }
    pts = {k: round(deck[k] + _tag_points(tags, *FIT_TAGS[k]), 2) for k in deck}
    pts = {k: v for k, v in pts.items() if v >= 0.5}
    return pts if sum(pts.values()) >= FIT_MIN_POINTS else {}


def fit_weight(points: Dict[str, float]) -> float:
    """How often the commander is offered as a choice, relative to a normal one (1.0)."""
    return round(max(FIT_FLOOR, 1 / (1 + sum(points.values()) / FIT_HALF_AT)), 3)


def tier_for(power: Optional[float]) -> Optional[str]:
    if power is None:
        return None
    return next(name for floor, name in TIERS if power >= floor)


def _text(sf: Dict[str, Any]) -> str:
    return sf.get('oracle_text') or '\n'.join(f.get('oracle_text', '') for f in sf.get('card_faces') or [])


def _image(sf: Dict[str, Any]) -> Optional[str]:
    return (sf.get('image_uris') or ((sf.get('card_faces') or [{}])[0].get('image_uris')) or {}).get('normal')


def raw_signals(slug: str, get_json: Callable[[str], Optional[Dict[str, Any]]],
                get_cards: Callable[[List[str]], List[Dict[str, Any]]]) -> Optional[Dict[str, Any]]:
    """Unscaled signals for one commander. `get_json('commanders/<slug>')` returns EDHREC's page JSON;
    `get_cards(names)` returns Scryfall card objects."""
    main = get_json(f'commanders/{slug}')
    if not main:
        return None
    card = ((main.get('container') or {}).get('json_dict') or {}).get('card') or {}
    counts = {int(k): v for k, v in (main.get('bracket_counts') or {}).items() if str(k).isdigit()}
    n = sum(counts.values())
    if not n:
        return None
    avg = get_json(f'average-decks/{slug}/core') or get_json(f'average-decks/{slug}') or {}
    deck = []
    for group in ((avg.get('deck') or {}).get('cards') or {}).values():
        for entry in group:
            if isinstance(entry, list) and entry:
                deck.append(entry[0])
    name = card.get('name') or slug
    by_name: Dict[str, Dict[str, Any]] = {}
    for sf in get_cards(list(dict.fromkeys(deck + [name]))):
        by_name[sf['name']] = by_name[sf['name'].split(' // ')[0]] = sf
    cmd = by_name.get(name) or {}
    nonland = [by_name[c] for c in deck if c in by_name and 'Land' not in (by_name[c].get('type_line') or '').split(' // ')[0]]
    ranked = [math.log10(c['edhrec_rank']) for c in nonland if c.get('edhrec_rank')]
    tutors = sum(1 for c in nonland if _TUTOR.search(_text(c)) and 'ramp' not in roles_for(c['name']))
    texts = [_text(c) for c in nonland]
    tags = {t['slug']: round(t.get('count', 0) / n, 4) for t in (main.get('panels') or {}).get('taglinks') or []
            if t.get('slug') in ('control', 'counterspells', 'stax', 'prison', 'land-destruction', 'extra-turns', 'combo')}

    letters = {_ROLE_LETTER[r] for r in roles_for(name) if r in _ROLE_LETTER}
    cmd_text = _text(cmd)
    for line in cmd_text.split('\n'):
        if _TRIGGER.search(line.strip()):
            if _TOKENS.search(line):
                letters.add('T')
            if _TUTOR.search(line):
                letters.add('S')
            if _DRAWS.search(line):
                letters.add('A')
    if cmd.get('game_changer'):
        letters.add('G')
    printed_mv = cmd.get('cmc', card.get('cmc', 4)) or 0
    mv = min(printed_mv, 5) if _SELF_REDUCE.search(cmd_text) else printed_mv     # Ghalta: rarely paid in full
    return {
        'name': name, 'slug': slug, 'rank': card.get('rank'), 'decks': card.get('num_decks') or n,
        'colors': ''.join(card.get('color_identity') or []), 'image': _image(cmd),
        'counts': {b: counts.get(b, 0) for b in range(1, 6)},
        'bracket_sum': sum(b * c for b, c in counts.items()), 'bracket_n': n,
        'b3plus': sum(c for b, c in counts.items() if b >= 3) / n,
        'salt': card.get('salt') or 0, 'engine': len(letters), 'cmd_roles': ''.join(sorted(letters)),
        'cmd_mv': mv, 'printed_mv': printed_mv,
        'card_rank': statistics.mean(ranked) if ranked else 4.0,
        'deck_mv': statistics.mean(c.get('cmc', 0) for c in nonland) if nonland else 3.0,
        'tutors': tutors,
        # draft fit
        'counterspells': sum(1 for t in texts if _COUNTERSPELL.search(t)), 'stax': sum(1 for t in texts if _STAX.search(t)),
        'extra_turns': sum(1 for t in texts if _EXTRA_TURN.search(t)),
        'combo_pieces': sum(1 for c in nonland if c['name'] in COMBO_PIECES), 'tags': tags,
    }


def fit_scale(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The sample's averages and spreads, so later commanders can be scored on the same scale."""
    salted = [r['salt'] for r in rows if r['salt'] > 0]
    scale: Dict[str, Any] = {
        'prior': sum(r['bracket_sum'] for r in rows) / (sum(r['bracket_n'] for r in rows) or 1),
        'saltMean': statistics.mean(salted) if salted else 1.0, 'stats': {},
    }
    prepared = [_prepare(r, scale) for r in rows]
    for sig in WEIGHTS:
        vals = [r[sig] for r in prepared]
        scale['stats'][sig] = [statistics.mean(vals), statistics.pstdev(vals) or 1.0]
    return scale


def _prepare(r: Dict[str, Any], scale: Dict[str, Any]) -> Dict[str, Any]:
    r = dict(r)
    if r['salt'] <= 0:
        r['salt'], r['salt_missing'] = scale['saltMean'], True
    r['bracket'] = (r['bracket_sum'] + SHRINK_DECKS * scale['prior']) / (r['bracket_n'] + SHRINK_DECKS)
    return r


def score(raw: Dict[str, Any], scale: Dict[str, Any]) -> Dict[str, Any]:
    r = _prepare(raw, scale)
    for sig, (w, sign) in WEIGHTS.items():
        mu, sd = scale['stats'][sig]
        r['z_' + sig] = sign * (r[sig] - mu) / (sd or 1.0)
    r['power'] = round(sum(w * r['z_' + s] for s, (w, _) in WEIGHTS.items()), 3)
    r['tier'] = tier_for(r['power'])
    return r


# ---------- lookups (draft + locked-in screen) ----------

_TABLE: Optional[Dict[str, Any]] = None


def load_table() -> Dict[str, Any]:
    global _TABLE
    if _TABLE is None:
        try:
            with open(TABLE_PATH, encoding='utf-8') as f:
                _TABLE = json.load(f)
        except (OSError, ValueError) as e:
            print(f'[power] no commander power table: {e}')
            _TABLE = {'commanders': {}}
    return _TABLE


LIVE_TTL = 7 * 86400


def power_for(slug: str, store=None, source=None) -> Optional[Dict[str, Any]]:
    """{'power', 'tier', 'rank'} for a commander: the weekly table, else scored live (cached a week), else None."""
    if not slug:
        return None
    table = load_table()
    hit = (table.get('commanders') or {}).get(slug)
    if hit:
        return {'power': hit['power'], 'tier': tier_for(hit['power']), 'rank': hit.get('rank')}
    key = f'power:{slug}'
    if store is not None:
        cached = store.get(key)
        if cached:
            return json.loads(cached)
    get_json = getattr(source, 'edhrec_json', None)
    get_cards = getattr(source, 'scryfall_collection', None)
    if not (get_json and get_cards and table.get('scale')):
        return None
    try:
        raw = raw_signals(slug, get_json, lambda names: get_cards(names)[0])
    except Exception as e:  # noqa: BLE001
        print(f'[power] live score failed for {slug}: {e}')
        return None
    if not raw:
        return None
    r = score(raw, table['scale'])
    out = {'power': r['power'], 'tier': r['tier'], 'rank': raw.get('rank')}
    if store is not None:
        store.set(key, json.dumps(out), ex=LIVE_TTL)
    return out


_OVERRIDES: Optional[Dict[str, set]] = None


def _overrides() -> Dict[str, set]:
    global _OVERRIDES
    if _OVERRIDES is None:
        try:
            with open(FIT_OVERRIDES_PATH, encoding='utf-8') as f:
                raw = json.load(f)
        except (OSError, ValueError):
            raw = {}
        _OVERRIDES = {k: {str(n).lower() for n in raw.get(k) or []} for k in ('avoid', 'allow')}
    return _OVERRIDES


def offer_weight(name: str) -> float:
    """How often a commander turns up among a player's choices, relative to normal (1.0). Hand-curated
    overrides (api/data/commander_fit_overrides.json) win over the weekly table's draft-fit score."""
    from api.sessions import edhrec_slug       # local import: sessions imports this module's users
    o = _overrides()
    if name.lower() in o['avoid']:
        return FIT_FLOOR
    if name.lower() in o['allow']:
        return 1.0
    hit = (load_table().get('commanders') or {}).get(edhrec_slug(name))
    return float(hit.get('fit', 1.0)) if hit else 1.0


# ---------- balancing the card pool ----------

BALANCE_LEVELS = {'off': 0.0, 'light': 0.5, 'full': 1.0}
BALANCE_MAX_GAP = 1.5           # power gaps beyond this count as this much
BALANCE_SHOWN_AT = 0.15         # tilts smaller than this aren't worth mentioning on the locked-in screen


def balance_tilts(powers: Iterable[Optional[float]], level: str) -> List[float]:
    """Per player: + leans their offers toward stronger cards, - toward humbler ones.

    Relative to the table's average power; players whose commander couldn't be scored count as average.
    """
    powers = list(powers)
    strength = BALANCE_LEVELS.get(level, 0.0)
    known = [p for p in powers if p is not None]
    if not strength or len(known) < 2:
        return [0.0] * len(powers)
    mean = sum(known) / len(known)
    return [0.0 if p is None else round(-strength * max(-BALANCE_MAX_GAP, min(BALANCE_MAX_GAP, p - mean)), 3)
            for p in powers]


INCLUSION_NEUTRAL = 0.2     # inclusion rate on the commander's page that counts as an ordinary card


def card_quality(card: Dict[str, Any]) -> float:
    """-1 .. +1: how far up the commander's own EDHREC page the card is, and how pricey it is.

    60% inclusion rate for this commander (0% -> -1, 20% -> 0, 50%+ -> +1), 40% price ($2 -> 0,
    $20+ -> +1, under $0.65 -> -0.5). Cards topped up from outside EDHREC's page count as 0% inclusion."""
    inc = max(0.0, min(1.0, float(card.get('inclusionRate') or 0)))
    inc_q = (inc - INCLUSION_NEUTRAL) / (0.5 - INCLUSION_NEUTRAL) if inc >= INCLUSION_NEUTRAL \
        else (inc - INCLUSION_NEUTRAL) / INCLUSION_NEUTRAL
    q = 0.6 * max(-1.0, min(1.0, inc_q))
    try:
        price = float(card.get('price'))
    except (TypeError, ValueError):
        price = None
    if price:
        q += 0.4 * max(-0.5, min(1.0, math.log10(price / 2)))
    return q


def balance_factor(card: Dict[str, Any], tilt: float) -> float:
    """Offer-weight multiplier: at a full tilt of 1, a weaker commander sees its top, pricey cards ~2.7x as
    often (and its rarely played, cheap ones ~0.4x); a stronger commander the other way round."""
    return math.exp(tilt * card_quality(card)) if tilt else 1.0
