#!/usr/bin/env python3
"""
Build api/data/card_roles.json: which Commander-legal cards are ramp, card draw,
removal, counterspells or board wipes.

Source: Scryfall oracle tags (community "Tagger" data), e.g. `otag:ramp f:commander`.
About 80 paged search requests, throttled to Scryfall's 10 req/s guideline.

    python scripts/build_card_roles.py
"""

import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'api' / 'data' / 'card_roles.json'
HEADERS = {'User-Agent': 'EDHRandomizerRoles/1.0 (+https://edhrandomizer.github.io)', 'Accept': 'application/json'}

# role letter -> (label, Scryfall oracle tags that grant it)
ROLES = {
    'R': ('ramp', ['ramp']),
    'D': ('draw', ['draw']),
    'X': ('removal', ['spot-removal']),
    'C': ('counter', ['counterspell']),
    'W': ('wipe', ['board-wipe']),
}


def search_all(query: str):
    url = 'https://api.scryfall.com/cards/search?' + urllib.parse.urlencode({'q': query, 'unique': 'cards'})
    names = []
    while url:
        time.sleep(0.12)
        for attempt in range(4):
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=30) as r:
                    data = json.loads(r.read())
                break
            except Exception as e:  # noqa: BLE001
                if attempt == 3:
                    raise
                print(f'  retry after {e}', file=sys.stderr)
                time.sleep(2 * (attempt + 1))
        for card in data.get('data', []):
            names.append(card['name'])
        url = data.get('next_page') if data.get('has_more') else None
    return names


def main():
    cards = {}
    for letter, (label, tags) in ROLES.items():
        for tag in tags:
            names = search_all(f'otag:{tag} f:commander')
            print(f'{label:8} otag:{tag:13} {len(names):5} cards')
            for name in names:
                for key in {name, name.split(' // ')[0]}:
                    if letter not in cards.get(key, ''):
                        cards[key] = ''.join(sorted(cards.get(key, '') + letter))
    payload = {
        'source': 'Scryfall oracle tags (Tagger), Commander-legal cards',
        'generatedAt': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
        'roles': {letter: label for letter, (label, _) in ROLES.items()},
        'cards': dict(sorted(cards.items())),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, separators=(',', ':'), ensure_ascii=False), encoding='utf-8')
    print(f'Wrote {len(cards)} cards to {OUT} ({OUT.stat().st_size // 1024} KB)')


if __name__ == '__main__':
    main()
