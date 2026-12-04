"""
End-to-end browser tests (Playwright + Chromium) against the in-process dev server with
fake card data. Real browsers play the whole game on the home page: create a game, join from
the link, perks, commander choice, archetype prep, synced picks with drafting perks,
spectating, deck building and finished decks.

    pip install playwright && python -m playwright install chromium
    python -m pytest tests/test_e2e_browser.py -q
"""

import json
import re
import time

import pytest

pytestmark = pytest.mark.e2e
sync_api = pytest.importorskip('playwright.sync_api')

SETTINGS = {'spellRounds': 4, 'landRounds': 1, 'pickSeconds': 6, 'buildSeconds': 6, 'startDelaySeconds': 2, 'deckSize': 40,
            'specialRounds': False}


@pytest.fixture(scope='module')
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as e:  # noqa: BLE001
            pytest.skip(f'Chromium not installed: {e}')
        yield b
        b.close()


def new_page(browser, errors=None):
    ctx = browser.new_context(viewport={'width': 1400, 'height': 900})
    page = ctx.new_page()
    if errors is not None:
        page.on('pageerror', lambda e: errors.append(str(e)))
    return page


def player_page(browser, base, code, player_id, path='?game='):
    """A browser that already 'remembers' its seat in the game (as after joining)."""
    ctx = browser.new_context(viewport={'width': 1400, 'height': 900})
    seed = json.dumps({'playerId': player_id, 'timestamp': 4102444800000})
    ctx.add_init_script(f"try {{ localStorage.setItem('edh_session_{code}', {json.dumps(seed)}); }} catch (e) {{}}")
    page = ctx.new_page()
    page.goto(f'{base}/{path}{code}')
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


def pick_when_ready(page, rnd, key='1', timeout=10000):
    """Solo: a key press picks. Multiplayer (timed): it selects, and the pick lands when the timer ends."""
    page.wait_for_function(f'window.__draft?.server?.round === {rnd} && document.querySelectorAll("#offers .offer:not(.placeholder)").length > 0 && window.__draft.renderedRound === {rnd}', timeout=timeout)
    page.keyboard.press(key)
    multi = page.evaluate('window.__draft.server.players.length > 1')
    page.wait_for_function(f'window.__draft.server.picks["{rnd}"] !== undefined', timeout=max(timeout, 30000) if multi else timeout)


def select_when_ready(page, rnd, key, timeout=30000):
    page.wait_for_function(f'window.__draft?.server?.round === {rnd} && window.__draft.renderedRound === {rnd}', timeout=timeout)
    page.keyboard.press(key)


def choose_commander_in_ui(page):
    """Perk reveal (if any) -> colors (if a color perk) -> pick the first commander and lock it in."""
    page.wait_for_selector('#perks-continue, .color-toggle, .cmd-option, .locked-in', timeout=15000)
    if page.locator('#perks-continue').count():
        page.click('#perks-continue')
        page.wait_for_selector('.color-toggle, .cmd-option', timeout=15000)
    if page.locator('.color-toggle').count():
        page.click('.color-toggle[data-color="G"]')
        page.click('#roll-commanders')
    page.wait_for_selector('.cmd-option', timeout=15000)
    page.click('.cmd-option >> nth=0')
    page.click('#lock-commander')
    page.wait_for_selector('.locked-in, .launch-lineup, .draft-layout, .prep-layout', timeout=15000)


def test_two_players_from_the_home_page_to_finished_decks(api, browser, monkeypatch):
    from api import sessions as sessions_api
    monkeypatch.setattr(sessions_api, 'LAUNCH_COUNTDOWN_SECONDS', 4)
    errors = []
    host = new_page(browser, errors)
    host.goto(f'{api.base}/')
    host.fill('#home-name', 'Host')
    host.click('#create-game')
    host.wait_for_selector('.lobby-players .player-row')
    code = host.evaluate("new URLSearchParams(location.search).get('game')")

    # The guest opens the invite link and joins with a name.
    guest = new_page(browser, errors)
    guest.goto(host.locator('.invite-row input').input_value())
    guest.fill('#join-name', 'Guest')
    guest.click('#join-confirm')
    guest.wait_for_selector('.lobby-players')
    host.wait_for_function("document.querySelectorAll('.player-row').length === 2", timeout=8000)
    assert guest.locator('#settings-grid select').first.is_disabled()      # only the host edits settings

    # Host sets the rules in the lobby; the guest sees them.
    host.select_option('#set-perks', '0')
    host.click('#advanced-settings > summary')      # picks and timers live under Advanced
    host.fill('#set-spells', str(SETTINGS['spellRounds']))
    host.dispatch_event('#set-spells', 'change')
    host.fill('#set-lands', str(SETTINGS['landRounds']))
    host.dispatch_event('#set-lands', 'change')
    host.select_option('#set-pick', '10')
    host.select_option('#set-build', '0')
    guest.wait_for_function("document.querySelector('#set-spells')?.value === '4' && document.querySelector('#set-perks')?.value === '0'", timeout=8000)
    host.click('#start-game')

    # No perks: straight to commanders, chosen in the UI.
    for page in (host, guest):
        choose_commander_in_ui(page)

    # Everyone's locked in: both commanders on show with a shared countdown while the pools build.
    host.wait_for_selector('.launch-lineup .launch-player', timeout=8000)
    assert host.locator('.launch-lineup .launch-player').count() == 2
    host.wait_for_function('document.querySelector("#launch-count")?.textContent.startsWith("Draft starts in")', timeout=5000)

    # Seamless hand-off: both pages switch to the draft in place with one shared draft id.
    for page in (host, guest):
        page.wait_for_url(re.compile(r'/\?draft='), timeout=20000)
    draft_ids = {re.search(r'draft=(\w+)', p.url).group(1) for p in (host, guest)}
    assert len(draft_ids) == 1
    assert all(f'game={code}' in p.url for p in (host, guest))

    # Round 1: both select (no lock-in); the selections become the picks when the timer ends.
    select_when_ready(host, 0, '1')
    select_when_ready(guest, 0, '2')
    for page in (host, guest):
        page.wait_for_function('window.__draft.server.round === 1', timeout=30000)
    assert host.evaluate('window.__draft.server.picks["0"]')['index'] == 0
    assert guest.evaluate('window.__draft.server.picks["0"]') == {'index': 1, 'index2': None, 'indexes': [1], 'auto': False}
    guest.wait_for_selector('button.player-chip .chip-pick', timeout=8000)    # the host's latest pick on their chip
    assert host.locator('.lock-btn').count() == 0
    assert host.locator('.ess-row').count() == 3        # ramp, card advantage, removal (wipes hidden)
    assert host.locator('.curve-target').count() == 8

    # The guest peeks at the host's picks in the drawer; it gets out of the way again.
    guest.click('button.player-chip')
    guest.wait_for_selector('#spectate.open .stack-card', timeout=8000)
    guest.keyboard.press('Escape')
    guest.wait_for_function("!document.querySelector('#spectate').classList.contains('open')")

    # Remaining rounds. Round 2: the guest selects a card, switches, and lets the timer run out:
    # the selected card is the pick. Round 3: the guest does nothing (most-played card auto-pick).
    for rnd in range(1, 5):
        select_when_ready(host, rnd, '1')
        if rnd == 2:
            select_when_ready(guest, 2, '1')
            guest.keyboard.press('3')
            guest.wait_for_selector('#offers .offer.selected', timeout=3000)
            assert guest.locator('#offers .offer').nth(2).get_attribute('class').count('selected') == 1
        elif rnd != 3:
            select_when_ready(guest, rnd, '3')
        host.wait_for_function(f'window.__draft.server.picks["{rnd}"] !== undefined', timeout=30000)
    guest.wait_for_function('window.__draft.server.picks["2"] !== undefined', timeout=30000)
    assert guest.evaluate('window.__draft.server.picks["2"]') == {'index': 2, 'index2': None, 'indexes': [2], 'auto': False}
    guest.wait_for_function('window.__draft.server.picks["3"]?.auto === true', timeout=30000)

    # Untimed deck building: both finish their decks.
    for page in (host, guest):
        page.wait_for_selector('.build-layout', timeout=15000)
        page.get_by_role('button', name='Auto-build').click()
        page.get_by_role('button', name='Finish deck').click()
        page.wait_for_selector('.deck-view', timeout=8000)
    host.wait_for_function('window.__draft.server.phase === "complete"', timeout=15000)
    for page in (host, guest):
        deck = page.evaluate('window.__draft.server.deck')
        size = page.evaluate('window.__draft.server.settings.deckSize')
        assert 1 + len(deck['cards']) + sum(deck['basics'].values()) == size
    host.wait_for_selector('#others a.other-card', timeout=12000)
    # Past decks show up on the home page.
    host.goto(f'{api.base}/')
    host.wait_for_selector('.past-deck', timeout=8000)
    assert host.evaluate('window.__draft === undefined || true') and host.locator('.past-deck').count() == 1
    assert not errors, errors
    for page in (host, guest):
        page.context.close()


def test_archetype_prep_mulligan_and_double_pick_in_the_browser(api, browser):
    from api import sessions as sessions_api

    code, ids = lobby_ready(api, 2)
    catalog = sessions_api.perk_catalog()
    session = sessions_api.get_session(code)
    session['players'][0]['perks'] = [sessions_api.public_perk(catalog[i]) for i in ('archetype_focus', 'mulligan_2', 'double_pick_1')]
    sessions_api.save_session(session)
    errors = []
    host = player_page(browser, api.base, code, ids[0])
    host.on('pageerror', lambda e: errors.append(str(e)))
    guest = player_page(browser, api.base, code, ids[1])

    # Everyone waits in sync while the host chooses an archetype.
    host.wait_for_selector('.arch-card', timeout=20000)
    guest.wait_for_selector('.prep-wait', timeout=20000)
    assert 'choosing an archetype' in guest.locator('.prep-wait').inner_text()
    assert guest.evaluate('window.__draft.server.phase') == 'prep'
    host.click('.arch-card >> nth=0')
    for page in (host, guest):
        page.wait_for_function('window.__draft.server.phase === "drafting"', timeout=10000)
    host.wait_for_function('window.__draft.renderedRound === 0', timeout=10000)
    assert host.locator('.perk-pill.theme').count() == 1
    first = host.evaluate('window.__draft.server.offers.map(c => c.name)')
    assert all('-theme-' in n for n in first)

    # Mulligan: new cards for the same round, one use left.
    host.click('#mulligan-btn')
    host.wait_for_function(f'window.__draft.server.offers[0].name !== {json.dumps(first[0])}', timeout=8000)
    assert host.evaluate('window.__draft.server.you.rerollsLeft') == 1
    second = host.evaluate('window.__draft.server.offers.map(c => c.name)')
    assert not set(first) & set(second)

    # Double pick: arm it, choose two cards, both land in the pool.
    host.click('#double-btn')
    host.click('#offers .offer >> nth=0')
    host.click('#offers .offer >> nth=2')
    host.wait_for_function('window.__draft.server.picks["0"]?.index2 === 2', timeout=8000)
    host.wait_for_function('window.__draft.poolCards.size === 2', timeout=8000)
    assert host.locator('.bonus-tag').count() == 1
    assert not errors, errors
    for page in (host, guest):
        page.context.close()


def test_reloading_mid_draft_restores_everything(api, browser):
    code, ids = lobby_ready(api, 1)
    page = player_page(browser, api.base, code, ids[0])
    page.wait_for_url(re.compile(r'/\?draft='), timeout=15000)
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


def test_old_lobby_links_redirect_into_the_running_draft(api, browser):
    code, ids = lobby_ready(api, 2)
    status, res = api.call('/api/draft/start', {'sessionCode': code, 'playerId': ids[0]})
    assert status == 200
    page = player_page(browser, api.base, code, ids[1], path='random_commander_game.html?session=')
    page.wait_for_url(re.compile(rf'/\?draft={res["draftId"]}'), timeout=15000)
    page.wait_for_function('window.__draft?.server?.you?.id !== undefined', timeout=10000)
    assert page.evaluate('window.__draft.server.you.id') == ids[1]
    page.context.close()


def test_solo_player_idle_on_the_perks_screen_still_gets_drafting_when_the_timer_runs_out(api, browser):
    """Leaving the perks reveal open until the commander timer ends must not freeze a solo game."""
    from api import sessions as sessions_api
    created = api.create('Solo', SETTINGS)
    code, pid = created['sessionCode'], created['playerId']
    api.call('/api/sessions/start', {'sessionCode': code, 'playerId': pid})
    page = player_page(browser, api.base, code, pid)
    page.wait_for_selector('#perks-continue', timeout=15000)      # the player never clicks Ready
    s = sessions_api.get_session(code)
    s['perksDeadline'] = time.time() - 1                            # reading time ran out
    sessions_api.save_session(s)
    page.wait_for_selector('.cmd-main', timeout=15000)              # on to commanders, still idle
    s = sessions_api.get_session(code)
    s['commanderDeadline'] = s['commanderDeadline'] - 10_000        # time ran out
    sessions_api.save_session(s)
    page.wait_for_url(re.compile(r'/\?draft='), timeout=20000)
    # 'prep' when the random perks include Archetype Focus (choose an archetype first); either way it's not frozen.
    page.wait_for_function('["prep", "drafting"].includes(window.__draft?.server?.phase)', timeout=15000)
    page.context.close()
