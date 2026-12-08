"""List playtest flags saved from the draft (press D, tap the flag). See api/debug_flags.py.

    python scripts/flags.py              # readable summary of every flag
    python scripts/flags.py --json       # full snapshots
    python scripts/flags.py --delete ID [ID ...]   # remove flags once they're dealt with
"""
import json
import sys
import time
import urllib.request

API = 'https://edhrandomizer-api.vercel.app/api/draft/flags'


def _call(url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={'Content-Type': 'application/json', 'User-Agent': 'edhdraft-flags'})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def _card(c):
    bits = [c.get('name', '?')]
    if c.get('price'):
        bits.append(f"${c['price']}")
    if c.get('roles'):
        bits.append('/'.join(c['roles']))
    if c.get('synergy') is not None:
        bits.append(f"syn {c['synergy']:.2f}")
    if c.get('inclusion') is not None:
        bits.append(f"incl {c['inclusion']:.2f}")
    if c.get('gameChanger'):
        bits.append('GC')
    return ' · '.join(bits)


def main(argv):
    if argv[:1] == ['--delete']:
        print(_call(API + '/delete', {'ids': argv[1:]}))
        return
    flags = _call(API)['flags']
    if '--json' in argv:
        print(json.dumps(flags, indent=2))
        return
    for f in flags:
        srv, cli = f.get('server') or {}, f.get('client') or {}
        info = srv.get('roundInfo') or {}
        special = (info.get('special') or {}).get('name') or cli.get('special') or info.get('kind') or cli.get('view')
        when = time.strftime('%Y-%m-%d %H:%M', time.localtime(f.get('at', 0)))
        print(f"\n[{f['id']}] {when}  {f['category'].upper()}  round {(srv.get('round', cli.get('round')) or 0) + 1}"
              f" · {special} · {srv.get('commander') or ''}")
        if f.get('card'):
            print(f"  card: {f['card']}")
        if f.get('note'):
            print(f"  note: {f['note']}")
        for c in srv.get('offers') or []:
            mark = '>' if c.get('name') == f.get('card') else ' '
            print(f"   {mark} {_card(c)}")
        if cli.get('tip'):
            print(f"  tip: {cli['tip'].get('ribbon')} -> {cli['tip'].get('card')}")
    print(f"\n{len(flags)} flag(s)")


if __name__ == '__main__':
    main(sys.argv[1:])
