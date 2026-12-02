"""
Screenshots of every Arena Draft screen with real card data, for design review.

    python scripts/ui_screenshots.py [out_dir] [--width 1440 --height 900]

Runs the dev server in-process (so it can force special and land rounds), plays a solo game
in Chromium (Playwright) and saves: home, lobby, perks, commander, draft, special-round popup,
land special round, land round, deck building and the finished deck.
"""

import argparse
import json
import os
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

import dev_server  # noqa: E402,F401  (in-memory storage, UTF-8 consoles)
from api import draft as draft_api  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

PORT = 8011
SETTINGS = {'spellRounds': 8, 'landRounds': 3, 'pickSeconds': 900, 'landSeconds': 900, 'buildSeconds': 0,
            'startDelaySeconds': 0, 'deckSize': 60, 'specialRounds': False}


def api(path, body=None):
    import urllib.request
    req = urllib.request.Request(f'http://127.0.0.1:{PORT}{path}', data=json.dumps(body).encode() if body is not None else None,
                                 headers={'Content-Type': 'application/json'}, method='POST' if body is not None else 'GET')
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('out', nargs='?', default='docs/mockups/live')
    ap.add_argument('--width', type=int, default=1440)
    ap.add_argument('--height', type=int, default=900)
    ap.add_argument('--only', default='')
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(('127.0.0.1', PORT), dev_server.DevHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{PORT}'

    with sync_playwright() as p:
        browser = p.chromium.launch()
        ctx = browser.new_context(viewport={'width': args.width, 'height': args.height})
        page = ctx.new_page()
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        shot = lambda name: page.screenshot(path=str(out / f'{name}.png'))   # noqa: E731

        page.goto(f'{base}/draft.html')
        page.wait_for_timeout(1200)
        shot('01-home')

        created = api('/api/sessions/create', {'playerName': 'Steven', 'perksCount': 3, 'draftSettings': SETTINGS})
        code, pid = created['sessionCode'], created['playerId']
        for name in ('Alex', 'Jordan'):
            api('/api/sessions/join', {'sessionCode': code, 'playerName': name})
        ctx.add_init_script(f"localStorage.setItem('edh_session_{code}', {json.dumps(json.dumps({'playerId': pid, 'timestamp': 4102444800000}))})")
        page.goto(f'{base}/draft.html?game={code}')
        page.wait_for_selector('.lobby, .flow', timeout=20000)
        page.wait_for_timeout(800)
        shot('02-lobby')

        # Solo from here (the guests leave) so picks advance immediately.
        session = api(f'/api/sessions/{code}')
        for p_ in session['players'][1:]:
            api('/api/sessions/kick', {'sessionCode': code, 'playerId': pid, 'kickPlayerId': p_['id']})
        api('/api/sessions/start', {'sessionCode': code, 'playerId': pid})
        page.wait_for_selector('#perks-continue', timeout=20000)
        page.wait_for_timeout(2500)
        shot('03-perks')
        page.click('#perks-continue')
        page.wait_for_selector('.color-toggle, .cmd-option', timeout=60000)
        if page.locator('.color-toggle').count():
            shot('04a-colors')
            page.click('.color-toggle >> nth=1')
            if page.locator('.color-toggle.on, .color-toggle[aria-pressed="true"]').count() < 2 and page.locator('#roll-commanders').is_disabled():
                page.click('.color-toggle >> nth=3')
            page.click('#roll-commanders')
        page.wait_for_selector('.cmd-option', timeout=90000)
        page.wait_for_timeout(1500)
        page.click('.cmd-option >> nth=0')
        page.wait_for_timeout(500)
        shot('04-commander')
        page.click('#lock-commander')
        page.wait_for_url('**/draft.html?draft=*', timeout=120000)
        draft_id = page.url.split('draft=')[1].split('&')[0]

        # Force a schedule that shows every kind of round.
        engine = draft_api.get_engine()
        meta = engine._load_meta(draft_id)
        sched = meta['schedule']
        sched[1] = {'kind': 'spell', 'special': 'essentials', 'params': {'role': 'removal'}}
        sched[2] = {'kind': 'spell', 'special': 'premium_lands', 'params': {}}
        sched[3] = {'kind': 'spell', 'special': 'banned', 'params': {}}
        engine._save_meta(meta)
        for r in (1, 2, 3):
            engine.store.delete(engine._k_offers(draft_id, pid)) if False else None

        def wait_round(r):
            page.wait_for_function(f'window.__draft?.server?.round === {r} && window.__draft.renderedRound === {r}', timeout=60000)

        def pick(r, key='1'):
            wait_round(r)
            page.wait_for_timeout(300)
            page.keyboard.press(key)

        wait_round(0)
        page.wait_for_timeout(1500)
        shot('05-draft')
        pick(0)
        wait_round(1)
        page.wait_for_timeout(350)
        shot('06-special-popup')
        page.wait_for_timeout(2200)
        shot('07-special-round')
        pick(1)
        wait_round(2)
        page.wait_for_timeout(2400)
        shot('08-land-special-round')
        pick(2)
        wait_round(3)
        page.wait_for_timeout(300)
        shot('09-mythic-popup')
        for r in range(3, 8):
            pick(r)
        wait_round(8)
        page.wait_for_timeout(1500)
        shot('10-land-round')
        for r in range(8, 11):
            pick(r)
        page.wait_for_selector('.build-layout', timeout=60000)
        page.wait_for_timeout(1500)
        shot('11-build')
        page.click('#finalize-btn') if page.locator('#finalize-btn').count() else None
        page.wait_for_timeout(2500)
        shot('12-done')
        browser.close()
        if errors:
            print('PAGE ERRORS:', errors)
    server.shutdown()
    print('saved to', out)


if __name__ == '__main__':
    main()
