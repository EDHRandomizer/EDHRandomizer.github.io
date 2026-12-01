"""
End-to-end browser tests (Playwright + Chromium) against the in-process dev server with
fake card data. Two real browsers play through lobby hand-off -> synced picks -> land round
-> timed deck building -> finished decks.

    pip install playwright && python -m playwright install chromium
    python -m pytest tests/test_e2e_browser.py -q
"""

import json
import re

import pytest

pytestmark = pytest.mark.e2e
sync_api = pytest.importorskip('playwright.sync_api')

SETTINGS = {'spellRounds': 4, 'landRounds': 1, 'pickSeconds': 6, 'buildSeconds': 6, 'startDelaySeconds': 2, 'deckSize': 40}


@pytest.fixture(scope='module')
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f'Chromium not installed: {e}')
        yield b
        b.close()


def player_page(browser, base, code, player_id):
    """A browser context that already 'remembers' its lobby seat (as after joining)."""
    ctx = browser.new_context(viewport={'width': 1400, 'height': 900})
    seed = json.dumps({'playerId': player_id, 'timestamp': 4102444800000})
    ctx.add_init_script(f"try {{ localStorage.setItem('edh_session_{code}', {json.dumps(seed)}); }} catch (e) {{}}")
    page = ctx.new_page()
    page.goto(f'{base}/random_commander_game.html?session={code}')
    return page


def lobby_ready(api, n):
    created = api.create('Host', SETTINGS)
    code, ids = created['sessionCode'], [created['playerId']]
    for i in range(1, n):
        ids.append(api.join(code, f'P{i + 1}')[1]['playerId'])
    for i, pid in enumerate(ids):
        api.call('/api/sessions/mark-perks-seen', {'sessionCode': code, 'playerId': pid})
        api.lock(code, pid, i)
    return code, ids


def current_round(page):
    return page.evaluate('window.__draft?.server?.round ?? -1')


def pick_when_ready(page, rnd, key='1', timeout=10000):
    page.wait_for_function(f'window.__draft?.server?.round === {rnd} && document.querySelectorAll("#offers .offer:not(.placeholder)").length > 0 && window.__draft.renderedRound === {rnd}', timeout=timeout)
    page.keyboard.press(key)
    page.wait_for_function(f'window.__draft.server.picks["{rnd}"] !== undefined', timeout=timeout)


def test_two_players_lobby_to_finished_decks(api, browser):
    code, ids = lobby_ready(api, 2)
    host = player_page(browser, api.base, code, ids[0])
    guest = player_page(browser, api.base, code, ids[1])

    # Seamless hand-off: both lobby pages start the draft and land on draft.html by themselves.
    for page in (host, guest):
        page.wait_for_url(re.compile(r'draft\.html\?draft='), timeout=15000)
    draft_ids = {re.search(r'draft=(\w+)', p.url).group(1) for p in (host, guest)}
    assert len(draft_ids) == 1

    # Countdown with both commanders in the line-up.
    host.wait_for_selector('#countdown .lineup-player', timeout=5000)
    assert host.locator('#countdown .lineup-player').count() == 2

    # Round 1: host picks first, guest sees the host is done, then picks; both advance together.
    pick_when_ready(host, 0, '1')
    guest.wait_for_function('window.__draft.server.players.some(p => !p.isYou && p.pickedThisRound)', timeout=5000)
    assert 'Picked' in guest.locator('.player-chip').first.inner_text() or 'Picked' in guest.locator('.player-chip').nth(1).inner_text()
    pick_when_ready(guest, 0, '2')
    for page in (host, guest):
        page.wait_for_function('window.__draft.server.round === 1', timeout=8000)

    # Essentials panel and curve with targets are always visible while drafting.
    assert host.locator('.ess-row').count() == 3        # ramp, card advantage, removal (wipes hidden)
    assert host.locator('.curve-target').count() == 8

    # Remaining spell rounds + the land round. The guest skips round 3 entirely (time-out auto-pick).
    for rnd in range(1, 5):
        pick_when_ready(host, rnd, '1')
        if rnd != 3:
            pick_when_ready(guest, rnd, '3')
    guest.wait_for_function('window.__draft.server.picks["3"]?.auto === true', timeout=15000)

    # Deck building: host auto-builds and finishes; the guest walks away and the timer finishes for them.
    host.wait_for_selector('.build-layout', timeout=15000)
    guest.wait_for_selector('.build-layout', timeout=15000)
    host.get_by_role('button', name='Auto-build').click()
    host.get_by_role('button', name='Finish deck').click()
    host.wait_for_selector('.deck-view', timeout=8000)
    guest.wait_for_selector('.notice', timeout=20000)        # "Time ran out… finished automatically"
    assert guest.locator('.deck-view').count() == 1

    # Both decks are legal 40-card decks and the host can open the guest's deck.
    host.wait_for_function('window.__draft.server.phase === "complete"', timeout=15000)
    for page in (host, guest):
        deck = page.evaluate('window.__draft.server.deck')
        assert 1 + len(deck['cards']) + sum(deck['basics'].values()) == 40
    host.wait_for_selector('#others a.other-card', timeout=12000)
    for page in (host, guest):
        page.context.close()


def test_reloading_mid_draft_restores_everything(api, browser):
    code, ids = lobby_ready(api, 1)
    page = player_page(browser, api.base, code, ids[0])
    page.wait_for_url(re.compile(r'draft\.html\?draft='), timeout=15000)
    for rnd in range(3):
        pick_when_ready(page, rnd, str(1 + rnd % 3))
    page.wait_for_function('window.__draft.server.round === 3', timeout=8000)
    before = page.evaluate('[...window.__draft.poolCards.values()].map(c => c.name).sort()')
    page.reload()
    page.wait_for_function('window.__draft?.server?.round === 3 && window.__draft.poolCards.size === 3', timeout=10000)
    after = page.evaluate('[...window.__draft.poolCards.values()].map(c => c.name).sort()')
    assert before == after and len(after) == 3
    assert page.locator('.side-row').count() == 3
    pick_when_ready(page, 3, '2')
    page.context.close()


def test_lobby_page_of_a_player_who_returns_late_redirects_into_the_running_draft(api, browser):
    code, ids = lobby_ready(api, 2)
    status, res = api.call('/api/draft/start', {'sessionCode': code, 'playerId': ids[0]})
    assert status == 200
    page = player_page(browser, api.base, code, ids[1])
    page.wait_for_url(re.compile(rf'draft\.html\?draft={res["draftId"]}'), timeout=15000)
    page.wait_for_function('window.__draft?.server?.you?.id !== undefined', timeout=10000)
    assert page.evaluate('window.__draft.server.you.id') == ids[1]
    page.context.close()
