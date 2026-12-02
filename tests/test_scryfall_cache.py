"""Scryfall lookups are cached in the store (slimmed), fetched in parallel batches, and survive cache trouble."""
import json

from api import draft_engine as de
from api.kvstore import MemoryStore


def _sf(name):
    return {'object': 'card', 'id': f'id-{name}', 'name': name, 'mana_cost': '{1}', 'cmc': 1, 'type_line': 'Artifact',
            'colors': [], 'color_identity': [], 'rarity': 'rare', 'oracle_text': 'Text.', 'set_name': 'Big Set',
            'image_uris': {'small': 's', 'normal': f'https://img/{name}.jpg', 'large': 'l', 'art_crop': 'a', 'png': 'p'},
            'prices': {'usd': '1.00', 'eur': '0.9'}, 'legalities': {'commander': 'legal', 'modern': 'legal'},
            'purchase_uris': {'tcgplayer': 'x'}, 'game_changer': False, 'edhrec_rank': 10, 'scryfall_uri': 'u'}


class _Source(de.CardSource):
    def __init__(self):
        self.requests = []

    def _throttle_scryfall(self):
        pass

    def _open(self, url, data=None, timeout=10):
        names = [i['name'] for i in json.loads(data)['identifiers']]
        self.requests.append(names)
        return {'data': [_sf(n) for n in names if n != 'Nope'], 'not_found': [{'name': 'Nope'}] if 'Nope' in names else []}


def test_second_lookup_comes_from_the_cache_and_converts_the_same():
    src = _Source()
    src.cache = MemoryStore()
    names = [f'Card {i}' for i in range(160)] + ['Nope']
    first, missing = src.scryfall_collection(names)
    assert len(src.requests) == 3 and missing == ['Nope']              # 75 + 75 + 11, in parallel
    second, _ = src.scryfall_collection(names[:100])
    assert len(src.requests) == 3                                      # nothing fetched again
    by = {c['name']: c for c in first}
    assert [de.scryfall_to_card(c) for c in second] == [de.scryfall_to_card(by[c['name']]) for c in second]
    assert 'purchase_uris' not in second[0] and second[0]['legalities'] == {'commander': 'legal'}


def test_partial_cache_only_fetches_whats_missing():
    src = _Source()
    src.cache = MemoryStore()
    src.scryfall_collection(['A', 'B'])
    found, _ = src.scryfall_collection(['A', 'B', 'C'])
    assert src.requests[-1] == ['C'] and sorted(c['name'] for c in found) == ['A', 'B', 'C']


def test_cache_failures_fall_back_to_fetching():
    class Broken:
        def multi_get(self, keys): raise RuntimeError('down')
        def set_many(self, mapping, ex=None): raise RuntimeError('down')
    src = _Source()
    src.cache = Broken()
    found, _ = src.scryfall_collection(['A', 'B'])
    assert sorted(c['name'] for c in found) == ['A', 'B']


def test_engine_gives_a_real_source_its_store():
    store = MemoryStore()
    assert de.DraftEngine(store).source.cache is store


def test_cache_keys_carry_the_version_stamp():
    assert de.CARD_CACHE_VERSION and de.CARD_CACHE_VERSION != 'v1'
    assert de.CardSource._cache_key('Sol Ring') == f'sf:{de.CARD_CACHE_VERSION}:sol ring'
    assert de.SCRYFALL_CACHE_SECONDS == 30 * 24 * 3600
