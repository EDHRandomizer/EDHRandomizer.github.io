"""
Snapshot the newest Magic releases into api/data/recent_sets.json, for the draft's "new commanders" and
"new cards" bias (api/recent_sets.py).

A release is a main set (expansion, core, or a draft product with new cards such as Mystery Booster
Commander) plus the Commander decks that came with it (Star Trek + Star Trek Commander). Only cards FIRST
printed in a release count, so a Sol Ring reprinted in this year's precons is not "new". Releases with
fewer than MIN_NEW_CARDS new Commander-legal cards (reprint products) are skipped.

    python scripts/build_recent_sets.py
"""

import datetime
import json
import os
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from api.draft_engine import CardSource  # noqa: E402
from api.recent_sets import RECENT_RELEASES  # noqa: E402

OUT = os.path.join(ROOT, 'api', 'data', 'recent_sets.json')
MAIN_TYPES = ('expansion', 'core', 'draft_innovation')
CHILD_TYPES = ('commander', 'expansion', 'draft_innovation')
MIN_NEW_CARDS = 40


def get_json(url):
    req = urllib.request.Request(url, headers={'User-Agent': CardSource.USER_AGENT, 'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def first_printed(codes):
    """Commander-legal cards whose first printing is in one of these sets."""
    q = '(' + ' or '.join(f'e:{c}' for c in codes) + ') is:firstprint f:commander'
    url = 'https://api.scryfall.com/cards/search?' + urllib.parse.urlencode({'q': q, 'unique': 'cards'})
    names = []
    while url:
        try:
            page = get_json(url)
        except urllib.error.HTTPError as e:
            if e.code == 404:       # no cards match
                return []
            raise
        names += [c['name'] for c in page.get('data', [])]
        url = page.get('next_page') if page.get('has_more') else None
        time.sleep(0.12)
    return sorted(set(names))


def main():
    today = datetime.date.today().isoformat()
    sets = get_json('https://api.scryfall.com/sets')['data']
    mains = sorted((s for s in sets if s['set_type'] in MAIN_TYPES and not s.get('digital')
                    and s.get('released_at', '9999') <= today), key=lambda s: s['released_at'], reverse=True)
    releases = []
    for m in mains:
        codes = [m['code']] + [s['code'] for s in sets if s.get('parent_set_code') == m['code']
                               and s['set_type'] in CHILD_TYPES and s.get('released_at', '9999') <= today]
        cards = first_printed(codes)
        print(f"{m['released_at']} {m['name']} {codes}: {len(cards)} new cards")
        if len(cards) < MIN_NEW_CARDS:
            continue
        releases.append({'name': m['name'], 'code': m['code'], 'released': m['released_at'], 'sets': codes, 'cards': cards})
        if len(releases) == RECENT_RELEASES:
            break
    with open(OUT, 'w', encoding='utf-8', newline='\n') as f:
        json.dump({'updated': today, 'releases': releases}, f, separators=(',', ':'), ensure_ascii=False)
    print(f'wrote {OUT} ({os.path.getsize(OUT) // 1024} KB)')


if __name__ == '__main__':
    main()
