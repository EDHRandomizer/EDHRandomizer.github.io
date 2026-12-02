"""Score commanders' power (see api/commander_power.py) and write the weekly table the draft uses.

    python scripts/commander_power.py --top 1000 --write-table     # weekly job -> api/data/commander_power.json
    python scripts/commander_power.py --top 120 --ranks 400-500     # look at a rank range on the same scale
    python scripts/commander_power.py "Kotis, the Fangkeeper" "Krenko, Mob Boss"

Responses are cached in .cache/power/ so reruns are offline.
"""
import argparse
import csv
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from api import commander_power as cp  # noqa: E402
from api.sessions import edhrec_slug  # noqa: E402

CACHE = os.path.join(ROOT, '.cache', 'power')
UA = 'EDHRandomizerAPI/1.0 (+https://edhrandomizer.github.io)'
_last = {'edhrec': 0.0, 'scryfall': 0.0}


def _get(url, data=None, kind='edhrec', gap=0.35):
    key = hashlib.sha1((url + (json.dumps(data) if data else '')).encode()).hexdigest()
    path = os.path.join(CACHE, kind, key + '.json')
    if os.path.exists(path):
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    wait = gap - (time.time() - _last[kind])
    if wait > 0:
        time.sleep(wait)
    _last[kind] = time.time()
    body = json.dumps(data).encode() if data else None
    req = urllib.request.Request(url, data=body, method='POST' if body else 'GET',
                                 headers={'User-Agent': UA, 'Accept': 'application/json',
                                          **({'Content-Type': 'application/json'} if body else {})})
    out = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                out = json.loads(r.read().decode('utf-8'))
            break
        except urllib.error.HTTPError as e:
            if e.code == 404:
                break
            time.sleep(2 * (attempt + 1))
        except Exception:  # noqa: BLE001
            time.sleep(2 * (attempt + 1))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(out, f)
    return out


def edhrec_json(path):
    return _get(f'https://json.edhrec.com/pages/{path}.json')


_cards = {}


def scryfall_cards(names):
    missing = sorted({n for n in names if n not in _cards})
    for i in range(0, len(missing), 75):
        batch = missing[i:i + 75]
        res = _get('https://api.scryfall.com/cards/collection', {'identifiers': [{'name': n} for n in batch]},
                   kind='scryfall', gap=0.12) or {}
        for c in res.get('data', []):
            _cards[c['name']] = _cards[c['name'].split(' // ')[0]] = c
        for n in batch:
            _cards.setdefault(n, None)
    return [c for c in (_cards.get(n) for n in dict.fromkeys(names)) if c]


def commander_names(top, lo=None, hi=None):
    """The `top` most popular commanders this month, or those ranked lo..hi (no partner pairs)."""
    names = []
    with open(os.path.join(ROOT, 'docs', 'data', 'top_commanders_month.csv'), encoding='utf-8') as f:
        for row in csv.DictReader(f):
            if not (row.get('Rank', '').isdigit() and ' // ' not in row['Name'] and
                    (not row.get('Type') or any(t in row['Type'] for t in ('Creature', 'Planeswalker')))):
                continue
            if lo is not None and not lo <= int(row['Rank']) <= hi:
                continue
            names.append(row['Name'])
            if lo is None and len(names) >= top:
                break
    return names


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('names', nargs='*')
    ap.add_argument('--top', type=int, default=120)
    ap.add_argument('--ranks', help='also score commanders ranked e.g. 400-500, on the same scale')
    ap.add_argument('--show', type=int, default=15)
    ap.add_argument('--write-table', action='store_true', help='write api/data/commander_power.json')
    ap.add_argument('--json', default=os.path.join(CACHE, 'scores.json'))
    args = ap.parse_args()

    names = args.names or commander_names(args.top)
    extra = set()
    if args.ranks:
        lo, hi = (int(x) for x in args.ranks.split('-'))
        extra = {n for n in commander_names(0, lo, hi) if n not in names}
        names = names + sorted(extra)
    raws, failed = [], 0
    for i, n in enumerate(names, 1):
        if i % 50 == 0 or i == len(names):
            print(f'[{i}/{len(names)}] {n}', file=sys.stderr)
        r = cp.raw_signals(edhrec_slug(n), edhrec_json, scryfall_cards)
        if r:
            r['group'] = 'ranks' if n in extra else 'top'
            raws.append(r)
        else:
            failed += 1
    base = [r for r in raws if r['group'] == 'top'] or raws
    scale = cp.fit_scale(base)
    rows = sorted((cp.score(r, scale) for r in raws), key=lambda r: -r['power'])
    for r in rows:
        r['fitWhy'] = cp.fit_points(r)
        r['fit'] = cp.fit_weight(r['fitWhy'])

    os.makedirs(os.path.dirname(args.json), exist_ok=True)
    with open(args.json, 'w', encoding='utf-8') as f:
        json.dump({'weights': {k: v[0] for k, v in cp.WEIGHTS.items()}, 'scale': scale, 'rows': rows}, f)
    top_rows = [r for r in rows if r['group'] == 'top']
    if args.write_table and len(top_rows) < 0.6 * len(names):
        sys.exit(f'Only {len(top_rows)} of {len(names)} commanders scored (EDHREC down?): keeping the last table.')
    if args.write_table:
        table = {
            'generatedAt': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'source': 'scripts/commander_power.py (EDHREC + Scryfall); see api/commander_power.py',
            'weights': {k: v[0] for k, v in cp.WEIGHTS.items()}, 'scale': scale,
            'commanders': {r['slug']: {'name': r['name'], 'power': r['power'], 'rank': r['rank'],
                                       **({'fit': r['fit'], 'fitWhy': r['fitWhy']} if r['fitWhy'] else {})}
                           for r in rows if r['group'] == 'top'},
        }
        with open(cp.TABLE_PATH, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(table, f, indent=0, sort_keys=True)
            f.write('\n')

    def show(rs):
        print(f"{'#':>4} {'power':>6}  {'commander':<38} {'tier':<14} {'decks':>6} {'brkt':>4} {'salt':>4} {'cmd':>5} {'mv':>2} {'logRk':>5} {'tut':>3}")
        for r in rs:
            print(f"{rows.index(r) + 1:>4} {r['power']:>6.2f}  {r['name'][:38]:<38} {r['tier']:<14} {r['decks']:>6} {r['bracket']:>4.2f} "
                  f"{r['salt']:>4.2f} {r['cmd_roles'] or '-':>5} {r['cmd_mv']:>2.0f} {r['card_rank']:>5.2f} {r['tutors']:>3}")
    if len(rows) <= args.show * 2:
        show(rows)
    else:
        print(f'Strongest {args.show}:')
        show(rows[:args.show])
        print(f'\nWeakest {args.show}:')
        show(rows[-args.show:])
    tiers = {}
    for r in rows:
        tiers[r['tier']] = tiers.get(r['tier'], 0) + 1
    print(f'\n{len(rows)} scored, {failed} without EDHREC data. Tiers: {tiers}')
    poor = sorted((r for r in rows if r['fit'] < 1), key=lambda r: r['fit'])
    print(f'\nDraft fit: {len(poor)} commanders offered less often. Worst 30:')
    for r in poor[:30]:
        why = ', '.join(f'{k} {v:g}' for k, v in sorted(r['fitWhy'].items(), key=lambda kv: -kv[1]))
        print(f"  x{r['fit']:.2f}  {r['name'][:38]:<38} {why}")


if __name__ == '__main__':
    main()
