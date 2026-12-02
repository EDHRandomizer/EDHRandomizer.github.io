#!/usr/bin/env python3
"""
Build api/data/card_roles.json: which Commander-legal cards count as ramp, card advantage,
removal or board wipes (the draft's "deck essentials").

Source: Scryfall oracle tags (community "Tagger" data), e.g. `otag:ramp f:commander`, combined
with the rules in api.card_roles.classify_roles() that fix known blind spots (cantrips and loot
effects tagged as draw, rituals tagged as ramp, Path to Exile ramping the opponent, ...).
About 130 paged search requests, throttled to Scryfall's 10 req/s guideline.

    python scripts/build_card_roles.py            # fetch from Scryfall (~5 min), then classify
    python scripts/build_card_roles.py --cached   # re-classify from the last fetch (instant)
"""

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from api.card_roles import LETTER_TO_ROLE, ROLE_TO_LETTER, SOURCE_TAGS, classify_roles  # noqa: E402

OUT = ROOT / 'api' / 'data' / 'card_roles.json'
HEADERS = {'User-Agent': 'EDHRandomizerRoles/1.0 (+https://edhrandomizer.github.io)', 'Accept': 'application/json'}


def card_text(card):
    faces = card.get('card_faces') or []
    cmc = card.get('cmc', faces[0].get('cmc', 0) if faces else 0)
    if faces and not card.get('oracle_text'):
        return ' // '.join(f.get('oracle_text', '') for f in faces), faces[0].get('type_line', card.get('type_line', '')), cmc
    return card.get('oracle_text', ''), (card.get('type_line') or '').split('//')[0], cmc


def search_all(query: str):
    url = 'https://api.scryfall.com/cards/search?' + urllib.parse.urlencode({'q': query, 'unique': 'cards'})
    cards = []
    while url:
        time.sleep(0.2)
        for attempt in range(7):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=30) as r:
                    data = json.loads(r.read())
                break
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return cards
                if attempt == 6:
                    raise
                # Back off politely; Scryfall sends Retry-After on 429.
                wait = float(e.headers.get('Retry-After') or 0) or (30 if e.code == 429 else 2 * (attempt + 1))
                print(f'  HTTP {e.code}, waiting {wait:.0f}s', file=sys.stderr)
                time.sleep(wait)
            except Exception:  # noqa: BLE001
                if attempt == 6:
                    raise
                time.sleep(2 * (attempt + 1))
        cards.extend(data.get('data', []))
        url = data.get('next_page') if data.get('has_more') else None
    return cards


CACHE = ROOT / '.cache' / 'card_tags.json'


def fetch_tags(use_cache: bool):
    """name -> set of tags and name -> (oracle, type line). Cached so rule tweaks don't refetch."""
    tags, texts, done = {}, {}, []
    if use_cache and CACHE.exists():
        raw = json.loads(CACHE.read_text(encoding='utf-8'))
        print(f'Using cached Scryfall tags from {CACHE} ({raw["fetchedAt"]})')
        tags = {k: set(v) for k, v in raw['tags'].items()}
        texts = {k: tuple(v) for k, v in raw['texts'].items()}
        done = raw.get('fetchedTags') or [t for t in SOURCE_TAGS if t not in ('theft', 'cost-reducer', 'edict')]
        if all(t in done for t in SOURCE_TAGS):
            return tags, texts
    for tag in [t for t in SOURCE_TAGS if t not in done]:
        found = search_all(f'otag:{tag} f:commander')
        print(f'otag:{tag:15} {len(found):5} cards')
        for card in found:
            tags.setdefault(card['name'], set()).add(tag)
            texts.setdefault(card['name'], card_text(card))
    CACHE.parent.mkdir(exist_ok=True)
    CACHE.write_text(json.dumps({'fetchedAt': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'fetchedTags': SOURCE_TAGS,
                                 'tags': {k: sorted(v) for k, v in tags.items()}, 'texts': texts}), encoding='utf-8')
    return tags, texts


def main():
    tags, texts = fetch_tags(use_cache='--cached' in sys.argv)

    cards = {}
    counts = {role: 0 for role in LETTER_TO_ROLE.values()}
    for name, card_tags in tags.items():
        oracle, type_line, *rest = texts[name]
        roles = classify_roles(card_tags, oracle, type_line, name, rest[0] if rest else None)
        if not roles:
            continue
        letters = ''.join(sorted(ROLE_TO_LETTER[r] for r in roles))
        for role in roles:
            counts[role] += 1
        for key in {name, name.split(' // ')[0]}:
            cards[key] = ''.join(sorted(set(cards.get(key, '') + letters)))

    payload = {
        'source': 'Scryfall oracle tags (Tagger) + rules in api/card_roles.py; Commander-legal cards',
        'generatedAt': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'roles': LETTER_TO_ROLE,
        'cards': dict(sorted(cards.items())),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, separators=(',', ':'), ensure_ascii=False), encoding='utf-8')
    print('cards per role:', counts)
    print(f'Wrote {len(cards)} cards to {OUT} ({OUT.stat().st_size // 1024} KB)')


if __name__ == '__main__':
    main()
