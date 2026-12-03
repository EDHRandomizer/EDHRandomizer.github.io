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
# Win Conditions round: game-ending cards that aren't infinite combos, by kind. The round rolls a kind
# first, so a big kind (damage engines) shows up no more often than a small one (mill-out).
WINCON_BASE = 'f:commander -is:funny -t:land -o:"extra turn"'
WINCON_QUERIES = {
    'alt_win': '(o:"you win the game" or o:"loses the game")',
    'mass_pump': 'otag:overrun',
    'extra_combat': 'otag:extra-combat',
    'double_strike': '(o:"creatures you control gain double strike" or o:"creatures you control have double strike")',
    'steal_all': '(o:"gain control of all" or o:"untap all creatures and gain control of them")',
    'big_drain': '(o:"each opponent loses x" or o:"each opponent loses half" or (o:"loses life equal to" o:"each opponent"))',
    'x_burn': '(t:instant or t:sorcery) (o:"x damage to any target" or o:"x damage to target player" '
              'or o:"x damage to each opponent" or o:"x damage divided")',
    # Triggered hitters and aristocrat drains; activated-ability pings (Deathrite Shaman) are value cards.
    'damage_engine': 'o:whenever (o:"damage to each opponent" or o:"each opponent loses 1 life" or o:"each opponent loses 2 life")',
    'mill_out': '(o:"mills half" or o:"mill half" or o:"cards equal to the number of cards in their library")',
    # Anthems that scale (Coat of Arms, Shared Animosity, Jazal Goldmane), not tribal lords.
    'anthem': '(o:"creatures you control get +x" or o:/creatures you control get \\+[^.]*for each/ '
              'or o:"+1/+0 for each other attacking" or o:"for each other creature on the battlefield that shares")',
    'big_bomb': 'kw:annihilator',
}
WINCON_NAMES = {   # hand-checked: poison that finishes on its own, and the scariest huge creatures
    'poison': ['Blightsteel Colossus', 'Phyresis Outbreak', 'Phyrexian Swarmlord', "Vraska, Betrayal's Sting",
               'Skithiryx, the Blight Dragon', 'Grafted Exoskeleton', 'Ixhel, Scion of Atraxa',
               'Tekuthal, Inquiry Dominus', 'Hand of the Praetors', 'Triumph of the Hordes'],
    'big_bomb': ['Ulamog, the Ceaseless Hunger', 'Ulamog, the Defiler', 'Kozilek, the Great Distortion',
                 'Blightsteel Colossus',
                 'Etali, Primal Conqueror', 'Koma, Cosmos Serpent', 'Worldspine Wurm'],
}
# Not special rounds, names only: cards the draft treats specially in normal offers.
# - tutors: the "Tutor rate" setting. Every tutor for a nonland card (any card, a card type, a narrow toolbox
#   target, or into the graveyard), including lands and dual-purpose cards that also find nonlands
#   (Urza's Saga, Archdruid's Charm). Not land tutors (Cultivate, fetch lands) and not cards that only find
#   copies of themselves or a named card (Squadron Hawk).
_NONLAND_TUTOR = ('(otag:tutor-any or otag:tutor-creature or otag:tutor-artifact or otag:tutor-enchantment '
                  'or otag:tutor-instant or otag:tutor-sorcery or otag:tutor-planeswalker or otag:tutor-equipment '
                  'or otag:tutor-aura or kw:transmute)')
NAME_QUERIES = {
    'tutors': f'((otag:tutor -otag:tutor-land -otag:tutor-basic) or {_NONLAND_TUTOR}) -otag:tutor-self f:commander',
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


def wincons():
    """The Win Conditions list: every card carries the kinds it belongs to (winKinds)."""
    by_name, kinds = {}, {}
    found = {k: scryfall_search(f'{q} {WINCON_BASE}') for k, q in WINCON_QUERIES.items()}
    for k, names in WINCON_NAMES.items():
        found[k] = found.get(k, []) + scryfall_by([{'name': n} for n in names])
    for k, sf_cards in found.items():
        for sf in sf_cards:
            if (sf.get('legalities') or {}).get('commander') != 'legal':
                continue
            by_name.setdefault(sf['name'], sf)
            kinds.setdefault(sf['name'], [])
            if k not in kinds[sf['name']]:
                kinds[sf['name']].append(k)
        print(f'  {k}: {len(sf_cards)}')
    out = records(list(by_name.values()), 'wincons')
    for card in out:
        card['winKinds'] = kinds.get(card['name'], [])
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
    for key, query in NAME_QUERIES.items():
        if only in (None, key):
            lists[key] = [{'name': n} for n in sorted({c['name'] for c in scryfall_search(query)})]
            print(f'{key}: {len(lists[key])} names')
    if only in (None, 'wincons'):
        lists['wincons'] = wincons()
        print(f"wincons: {len(lists['wincons'])} cards")
    if only in (None, 'commander_staples'):
        lists['commander_staples'] = records(commander_staples(), 'commander_staples')
        print(f"commander_staples: {len(lists['commander_staples'])} cards")
    with open(OUT, 'w', encoding='utf-8', newline='\n') as f:
        json.dump({'updated': time.strftime('%Y-%m-%d'), 'lists': lists}, f, separators=(',', ':'), ensure_ascii=False)
    print(f'wrote {OUT} ({os.path.getsize(OUT) // 1024} KB)')


if __name__ == '__main__':
    import urllib.parse  # noqa: F401
    main()
