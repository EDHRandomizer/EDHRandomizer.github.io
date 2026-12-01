"""
Snapshot the card lists that surprise rounds draw from into api/data/special_lists.json.

- Moxfield decks curated by the group (ScangTech, JpTech, test cards, silver-border, banned)
- Scryfall searches (Game Changers, Conspiracies, modal double-faced lands)

Stored as ready-to-offer card records (same shape as the draft's cards, images included), so a
draft never calls Moxfield and surprise rounds keep working if Moxfield is down.

    python scripts/build_special_lists.py
"""

import json
import os
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from api.draft_engine import COMMAND_TOWER, CardSource, scryfall_to_card  # noqa: E402

OUT = os.path.join(ROOT, 'api', 'data', 'special_lists.json')
UA = CardSource.USER_AGENT

MOXFIELD_DECKS = {
    'scangtech': 'S-Pxf1bY5kmaHlWiKN1Wug',
    'jptech': 'Ba27o7m7QUaDUL0zE_j6fQ',
    'test_cards': 'dMTwgMp7UEuI33ACXNjOBg',
    'silver_border': 'Ph3OYF_lLkuBhDpiP1qwuQ',
    'banned': '5OpLbDPxxkG6yAmxTT7YjA',
}
SCRYFALL_QUERIES = {
    'gamechangers': 'is:gamechanger',
    'conspiracy': 't:conspiracy',
    'mdfc_lands': 'is:mdfc t:land -t:basic',
}
EXTRA = {'gamechangers': ['Sol Ring']}     # treated as a Game Changer in this app


def get_json(url, body=None):
    headers = {'User-Agent': UA, 'Accept': 'application/json'}
    if body is not None:
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, headers=headers)
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            if e.code == 429 and attempt < 3:
                time.sleep(2 * (attempt + 1))
                continue
            raise


def scryfall_by(identifiers):
    found = []
    for i in range(0, len(identifiers), 75):
        found += get_json('https://api.scryfall.com/cards/collection', {'identifiers': identifiers[i:i + 75]}).get('data', [])
        time.sleep(0.12)
    return found


def moxfield_ids(deck_id):
    data = get_json(f'https://api2.moxfield.com/v3/decks/all/{deck_id}/')
    cards = [v['card'] for v in data['boards']['mainboard']['cards'].values() if v.get('card')]
    return [{'id': c['scryfall_id']} for c in cards if c.get('scryfall_id')]


def scryfall_search(query):
    url = 'https://api.scryfall.com/cards/search?' + urllib.parse.urlencode({'q': query, 'unique': 'cards', 'order': 'edhrec'})
    out = []
    while url:
        page = get_json(url)
        out += page.get('data', [])
        url = page.get('next_page') if page.get('has_more') else None
        time.sleep(0.12)
    return out


def records(sf_cards, key):
    seen, out = set(), []
    for sf in sf_cards:
        card = scryfall_to_card(sf, {'special': key, 'source': 'special', 'inclusionRate': 0, 'synergy': 0, 'tiers': []})
        if card['name'] in seen or card['name'] == COMMAND_TOWER or not card['image']:
            continue
        seen.add(card['name'])
        card.pop('oracleText', None)
        out.append(card)
    return out


def main():
    import urllib.parse  # noqa: F401  (used by scryfall_search)
    lists = {}
    for key, deck in MOXFIELD_DECKS.items():
        lists[key] = records(scryfall_by(moxfield_ids(deck)), key)
        print(f'{key}: {len(lists[key])} cards')
    for key, query in SCRYFALL_QUERIES.items():
        sf = scryfall_search(query)
        if EXTRA.get(key):
            sf += scryfall_by([{'name': n} for n in EXTRA[key]])
        lists[key] = records(sf, key)
        print(f'{key}: {len(lists[key])} cards')
    with open(OUT, 'w', encoding='utf-8', newline='\n') as f:
        json.dump({'updated': time.strftime('%Y-%m-%d'), 'lists': lists}, f, separators=(',', ':'), ensure_ascii=False)
    print(f'wrote {OUT} ({os.path.getsize(OUT) // 1024} KB)')


if __name__ == '__main__':
    import urllib.parse  # noqa: F401
    main()
