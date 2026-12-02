"""Experimental: estimate how strong a commander's typical Bracket 2 deck is.

Combines EDHREC signals (where owners put the commander's decks, salt) with signals we compute ourselves
(what the commander does on its own, how deep its synergy pool is, how good its Bracket 2 average deck's
cards are). Each signal becomes a z-score across the sample; the score is their weighted sum.

    python scripts/commander_power.py --top 120          # the 120 most popular commanders this month
    python scripts/commander_power.py "Kotis, the Fangkeeper" "Krenko, Mob Boss"

Responses are cached in .cache/power/ so reruns are offline. Not used by the draft (yet).
"""
import argparse
import csv
import hashlib
import json
import math
import os
import re
import statistics
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from api.card_roles import roles_for  # noqa: E402
from api.sessions import edhrec_slug  # noqa: E402

CACHE = os.path.join(ROOT, '.cache', 'power')
UA = 'EDHRandomizerAPI/1.0 (+https://edhrandomizer.github.io)'

# Signal -> (weight, +1 if higher means stronger else -1)
WEIGHTS = {
    'bracket': (0.30, +1),      # mean self-reported bracket of the commander's decks (shrunk toward the average)
    'salt': (0.10, +1),         # EDHREC salt score (missing -> sample average)
    'engine': (0.15, +1),       # the commander itself ramps / draws / removes / makes tokens / tutors / is a GC
    'cmd_mv': (0.05, -1),       # cheaper commanders come online sooner (self cost reduction counted)
    'card_rank': (0.25, -1),    # mean log10 EDHREC rank of the B2 average deck's nonland cards (staple density)
    'deck_mv': (0.05, -1),      # mean mana value of those cards
    'tutors': (0.10, +1),       # tutors in the B2 average deck (Game Changers are banned at B2, so not counted)
}
# Synergy is reported but not scored: themed/tribal decks are high-synergy and *weaker* (r = -0.45 vs bracket).

# Repeatable engines the role classifier doesn't see: token makers and tutors on the commander itself.
_TRIGGER = re.compile(r'^(whenever|at the beginning|at end of)|^[^:"]*\{[^}]+\}[^:"]*:', re.I)
_TOKENS = re.compile(r'\bcreate\b[^.]*\btokens?\b', re.I)
_TUTOR = re.compile(r'search your library for (?![^.]*\b(lands?|basic|forest|plains|island|swamp|mountain)\b)', re.I)
_DRAWS = re.compile(r'\bdraws? (a|two|three|x|that many|cards?)\b', re.I)
_SELF_REDUCE = re.compile(r'this spell costs \{?[\dx]+\}? less|costs \{1\} less to cast for each', re.I)
SHRINK_DECKS = 150              # bracket mean is pulled toward the sample mean as if it had this many extra decks
NONLAND_LISTS = {'creatures', 'instants', 'sorceries', 'utilityartifacts', 'enchantments', 'planeswalkers',
                 'manaartifacts', 'battles'}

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
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            out = json.loads(r.read().decode('utf-8'))
    except Exception as e:  # noqa: BLE001
        print(f'  ! {url}: {e}', file=sys.stderr)
        out = None
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(out, f)
    return out


_card_info = {}


def scryfall_info(names):
    """name -> {'rank', 'gc', 'mv', 'type', 'text'} via Scryfall's collection endpoint (cached per batch)."""
    missing = sorted({n for n in names if n not in _card_info})
    for i in range(0, len(missing), 75):
        batch = missing[i:i + 75]
        res = _get('https://api.scryfall.com/cards/collection', {'identifiers': [{'name': n} for n in batch]},
                   kind='scryfall', gap=0.12) or {}
        for c in res.get('data', []):
            text = c.get('oracle_text') or '\n'.join(f.get('oracle_text', '') for f in c.get('card_faces') or [])
            img = (c.get('image_uris') or ((c.get('card_faces') or [{}])[0].get('image_uris')) or {}).get('normal')
            info = {'rank': c.get('edhrec_rank'), 'gc': bool(c.get('game_changer')), 'mv': c.get('cmc', 0), 'image': img,
                    'type': c.get('type_line', ''), 'name': c['name'], 'text': text}
            for n in {c['name'], c['name'].split(' // ')[0]}:
                _card_info[n] = info
        for n in batch:
            _card_info.setdefault(n, None)
    return {n: _card_info.get(n) for n in names}


def _load_tags():
    try:
        with open(os.path.join(ROOT, '.cache', 'card_tags.json'), encoding='utf-8') as f:
            return json.load(f).get('tags', {})
    except OSError:
        return {}


TAGS = _load_tags()


def edhrec(path):
    return _get(f'https://json.edhrec.com/pages/{path}.json')


def raw_signals(name):
    slug = edhrec_slug(name)
    main = edhrec(f'commanders/{slug}')
    if not main:
        return None
    card = ((main.get('container') or {}).get('json_dict') or {}).get('card') or {}
    counts = {int(k): v for k, v in (main.get('bracket_counts') or {}).items() if str(k).isdigit()}
    n = sum(counts.values())

    core = edhrec(f'commanders/{slug}/core') or main
    lists = ((core.get('container') or {}).get('json_dict') or {}).get('cardlists') or []
    pool = {}
    for cl in lists:
        if cl.get('tag') in NONLAND_LISTS:
            for cv in cl.get('cardviews', []):
                pool[cv['name']] = cv.get('synergy') or 0
    top_syn = sorted(pool.values(), reverse=True)[:40]

    avg = edhrec(f'average-decks/{slug}/core') or edhrec(f'average-decks/{slug}') or {}
    deck = []
    for group in ((avg.get('deck') or {}).get('cards') or {}).values():
        for entry in group:
            if isinstance(entry, list) and entry:
                deck.append(entry[0])
    info = scryfall_info(deck + [card.get('name') or name])
    cmd = info.get(card.get('name') or name) or {}
    nonland = [info[c] for c in deck if info.get(c) and 'Land' not in info[c]['type'].split(' // ')[0]]
    ranked = [math.log10(c['rank']) for c in nonland if c.get('rank')]
    tutors = sum(1 for c in nonland if 'tutor' in TAGS.get(c['name'], TAGS.get(c['name'].split(' // ')[0], []))
                 and 'ramp' not in roles_for(c['name']))
    # What the commander does by itself: classifier roles plus repeatable token / tutor / draw engines.
    letters = {LETTER[r] for r in roles_for(card.get('name') or name) if r in LETTER}
    for line in (cmd.get('text') or '').split('\n'):
        if _TRIGGER.search(line.strip()):
            if _TOKENS.search(line):
                letters.add('T')
            if _TUTOR.search(line):
                letters.add('S')
            if _DRAWS.search(line):
                letters.add('A')
    if cmd.get('gc'):
        letters.add('G')
    mv = cmd.get('mv') if cmd else card.get('cmc', 4)
    if _SELF_REDUCE.search(cmd.get('text') or ''):
        mv = min(mv, 5)             # Ghalta, Hinata...: usually cast well below printed cost
    return {
        'name': card.get('name') or name, 'slug': slug, 'decks': card.get('num_decks') or n, 'rank': card.get('rank'),
        'colors': ''.join(card.get('color_identity') or []),
        'bracket_sum': sum(b * c for b, c in counts.items()), 'bracket_n': n,
        'counts': {b: counts.get(b, 0) for b in range(1, 6)},
        'b2': counts.get(2, 0) / n if n else 0, 'b3plus': sum(c for b, c in counts.items() if b >= 3) / n if n else 0,
        'salt': card.get('salt') or 0,
        'engine': len(letters), 'cmd_roles': ''.join(sorted(letters)),
        'cmd_mv': mv, 'printed_mv': cmd.get('mv'), 'image': cmd.get('image'),
        'synergy': statistics.mean(top_syn) if top_syn else 0,
        'card_rank': statistics.mean(ranked) if ranked else 4,
        'deck_mv': statistics.mean(c['mv'] for c in nonland) if nonland else 3,
        'tutors': tutors, 'avg_cards': len(deck),
    }


LETTER = {'ramp': 'R', 'advantage': 'A', 'removal': 'X', 'wipe': 'W'}


def score(rows):
    salted = [r['salt'] for r in rows if r['salt'] > 0]
    for r in rows:
        if r['salt'] <= 0 and salted:   # brand-new commanders have no salt score yet
            r['salt'], r['salt_missing'] = statistics.mean(salted), True
    total_n = sum(r['bracket_n'] for r in rows) or 1
    prior = sum(r['bracket_sum'] for r in rows) / total_n
    for r in rows:
        r['bracket'] = (r['bracket_sum'] + SHRINK_DECKS * prior) / (r['bracket_n'] + SHRINK_DECKS)
    for sig, (w, sign) in WEIGHTS.items():
        vals = [r[sig] for r in rows]
        mu, sd = statistics.mean(vals), statistics.pstdev(vals) or 1
        for r in rows:
            r['z_' + sig] = sign * (r[sig] - mu) / sd
    for r in rows:
        r['power'] = sum(w * r['z_' + s] for s, (w, _) in WEIGHTS.items())
    rows.sort(key=lambda r: -r['power'])
    return rows


def commander_names(top, lo=None, hi=None):
    """The `top` most popular creature/planeswalker commanders, or those ranked lo..hi this month."""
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
    ap.add_argument('--ranks', help='also score commanders ranked e.g. 400-500, on the same scale as the top ones')
    ap.add_argument('--show', type=int, default=25)
    ap.add_argument('--csv', default=os.path.join(CACHE, 'scores.csv'))
    ap.add_argument('--json', default=os.path.join(CACHE, 'scores.json'))
    args = ap.parse_args()
    names = args.names or commander_names(args.top)
    extra = set()
    if args.ranks:
        lo, hi = (int(x) for x in args.ranks.split('-'))
        extra = {n for n in commander_names(0, lo, hi) if n not in names}
        names = names + sorted(extra)
    rows = []
    for i, n in enumerate(names, 1):
        print(f'[{i}/{len(names)}] {n}', file=sys.stderr)
        r = raw_signals(n)
        if r and r['bracket_n']:
            r['group'] = 'ranks' if n in extra else 'top'
            rows.append(r)
    rows = score(rows)
    cols = ['power', 'name', 'decks', 'bracket', 'b3plus', 'salt', 'cmd_roles', 'cmd_mv', 'synergy',
            'card_rank', 'deck_mv', 'tutors']
    os.makedirs(os.path.dirname(args.csv), exist_ok=True)
    with open(args.csv, 'w', newline='', encoding='utf-8') as f:
        w = csv.DictWriter(f, fieldnames=cols + ['z_' + s for s in WEIGHTS], extrasaction='ignore')
        w.writeheader()
        w.writerows(rows)
    with open(args.json, 'w', encoding='utf-8') as f:
        json.dump({'weights': {k: v[0] for k, v in WEIGHTS.items()}, 'rows': rows}, f)

    def show(rs):
        print(f"{'#':>3} {'power':>6}  {'commander':<38} {'decks':>6} {'brkt':>4} {'B3+':>4} {'salt':>4} "
              f"{'cmd':>5} {'mv':>2} {'syn':>5} {'logRk':>5} {'dMV':>4} {'tut':>3}")
        for r in rs:
            print(f"{rows.index(r) + 1:>3} {r['power']:>6.2f}  {r['name'][:38]:<38} {r['decks']:>6} {r['bracket']:>4.2f} "
                  f"{r['b3plus']:>4.0%} {r['salt']:>4.2f} {r['cmd_roles'] or '-':>5} {r['cmd_mv']:>2.0f} "
                  f"{r['synergy']:>5.2f} {r['card_rank']:>5.2f} {r['deck_mv']:>4.2f} {r['tutors']:>3}")

    if len(rows) <= args.show * 2:
        show(rows)
    else:
        print(f'Strongest {args.show}:')
        show(rows[:args.show])
        print(f'\nWeakest {args.show}:')
        show(rows[-args.show:])
    print(f'\n{len(rows)} commanders scored -> {args.csv}')


if __name__ == '__main__':
    main()
