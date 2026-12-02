"""
Snapshot the card lists that surprise rounds draw from into api/data/special_lists.json.

- Moxfield decks curated by the group (ScangTech, JpTech, test cards, silver-border, banned)
- Scryfall searches (Game Changers, Conspiracies, modal double-faced lands)
- Commander staples: EDHREC's most played cards (overall and per color), nonland, under $10,
  not Game Changers

    python scripts/build_special_lists.py                            # rebuild everything
    python scripts/build_special_lists.py --only commander_staples   # rebuild one list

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
    # Not a special round: the cards the "Ban extra-turn cards" draft setting keeps out of every offer.
    'extra_turns': '(o:"take an extra turn" or o:"takes an extra turn" or o:"extra turn after this one") f:commander',
}
EXTRA = {'gamechangers': ['Sol Ring']}     # treated as a Game Changer in this app
EDHREC_TOP_PAGES = ['year', 'white', 'blue', 'black', 'red', 'green', 'colorless', 'multicolor']
STAPLE_MAX_PRICE = 10.0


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


def commander_staples():
    """EDHREC's most played cards (overall + each color's top 100), filtered to cheap, non-Game-Changer spells."""
    names = []
    for page in EDHREC_TOP_PAGES:
        data = get_json(f'https://json.edhrec.com/pages/top/{page}.json')
        lists = data['container']['json_dict']['cardlists']
        top = next((c for c in lists if c.get('header') in ('Top Cards', 'Past Year')), lists[0])
        names += [v['name'] for v in top['cardviews']]
        time.sleep(0.3)
    names = list(dict.fromkeys(names))
    out = []
    for sf in scryfall_by([{'name': n} for n in names]):
        price = (sf.get('prices') or {}).get('usd') or (sf.get('prices') or {}).get('usd_foil')
        if 'Land' in (sf.get('type_line') or '') or sf.get('game_changer') or sf['name'] in EXTRA['gamechangers']:
            continue
        if (sf.get('legalities') or {}).get('commander') != 'legal' or not price or float(price) >= STAPLE_MAX_PRICE:
            continue
        out.append(sf)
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
    only = sys.argv[sys.argv.index('--only') + 1] if '--only' in sys.argv else None
    lists = {}
    if only:
        with open(OUT, encoding='utf-8') as f:
            lists = json.load(f).get('lists', {})
    for key, deck in MOXFIELD_DECKS.items():
        if only in (None, key):
            lists[key] = records(scryfall_by(moxfield_ids(deck)), key)
            print(f'{key}: {len(lists[key])} cards')
    for key, query in SCRYFALL_QUERIES.items():
        if only not in (None, key):
            continue
        sf = scryfall_search(query)
        if key == 'mdfc_lands':     # spells with a land back face only, not land // land (Pathways)
            sf = [c for c in sf if 'Land' not in ((c.get('card_faces') or [{}])[0].get('type_line') or '')]
        if EXTRA.get(key):
            sf += scryfall_by([{'name': n} for n in EXTRA[key]])
        lists[key] = records(sf, key)
        print(f'{key}: {len(lists[key])} cards')
    if only in (None, 'commander_staples'):
        lists['commander_staples'] = records(commander_staples(), 'commander_staples')
        print(f"commander_staples: {len(lists['commander_staples'])} cards")
    with open(OUT, 'w', encoding='utf-8', newline='\n') as f:
        json.dump({'updated': time.strftime('%Y-%m-%d'), 'lists': lists}, f, separators=(',', ':'), ensure_ascii=False)
    print(f'wrote {OUT} ({os.path.getsize(OUT) // 1024} KB)')


if __name__ == '__main__':
    import urllib.parse  # noqa: F401
    main()
