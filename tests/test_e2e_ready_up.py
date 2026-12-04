"""Browser tests for the perks ready-up: several players in their own browsers, from the lobby to commanders.

Run with: python -m pytest tests/test_e2e_ready_up.py   (needs Playwright + Chromium)
"""
import time

import pytest

from tests.test_e2e_browser import SETTINGS, browser, new_page  # noqa: F401  (browser is a fixture)

pytestmark = pytest.mark.e2e


def table(api, browser, n, errors, perks_seconds='45'):
    """A host and n-1 guests who joined through the invite link, all on the lobby screen."""
    host = new_page(browser, errors)
    host.goto(f'{api.base}/')
    host.fill('#home-name', 'Host')
    host.click('#create-game')
    host.wait_for_selector('.lobby-players .player-row')
    link = host.locator('.invite-row input').input_value()
    pages = [host]
    for i in range(1, n):
        g = new_page(browser, errors)
        g.goto(link)
        g.fill('#join-name', f'Guest {i}')
        g.click('#join-confirm')
        g.wait_for_selector('.lobby-players')
        pages.append(g)
    host.wait_for_function(f"document.querySelectorAll('.player-row').length === {n}", timeout=8000)
    host.select_option('#set-perks', '3')
    host.select_option('#set-perks-time', perks_seconds)
    pages[-1].wait_for_function(f"document.querySelector('#set-perks-time')?.value === '{perks_seconds}'", timeout=8000)
    code = host.evaluate("new URLSearchParams(location.search).get('game')")
    return code, pages


def choose_commander_in_ui(page):
    """Colors (whatever a color perk asks for: add colors until Roll enables) -> first commander -> lock in."""
    page.wait_for_selector('.color-toggle, .cmd-option, .locked-in', timeout=15000)
    if page.locator('.color-toggle').count():
        for color in 'GRUBW':
            if page.locator('#roll-commanders').is_enabled():
                break
            page.click(f'.color-toggle[data-color="{color}"]')
        page.click('#roll-commanders')
    page.wait_for_selector('.cmd-option', timeout=20000)
    page.click('.cmd-option >> nth=0')
    page.click('#lock-commander')
    page.wait_for_selector('.locked-in, .launch-lineup, .draft-layout, .prep-layout', timeout=15000)


def ready_states(page):
    return page.evaluate("[...document.querySelectorAll('.ready-chip')].map((c) => c.classList.contains('is-ready'))")


def on_commanders(page):
    return page.locator('.cmd-main').count() > 0


def close(pages):
    for p in pages:
        p.context.close()


def test_everyone_reads_perks_and_readies_up_before_choosing_commanders(api, browser):
    errors = []
    code, pages = table(api, browser, 3, errors)
    host, g1, g2 = pages
    host.click('#start-game')
    for p in pages:
        p.wait_for_selector('#perks-continue', timeout=10000)
        # The reading timer is big and counting down for everyone.
        p.wait_for_function("!document.querySelector('#perks-countdown').hidden && +document.querySelector('#perks-timer').textContent > 30", timeout=5000)
        assert ready_states(p) == [False, False, False]

    g1.click('#perks-continue')
    g1.wait_for_function("document.querySelector('#perks-continue').disabled && /waiting for 2/.test(document.querySelector('#perks-continue').textContent)", timeout=5000)
    for p in (host, g2):                     # the others see Guest 1 is ready
        p.wait_for_function("document.querySelectorAll('.ready-chip.is-ready').length === 1", timeout=6000)
    assert ready_states(host) == [False, True, False]
    assert host.locator('#perks-skip').count() == 0          # the host can't skip before readying up
    time.sleep(1.5)
    assert not any(on_commanders(p) for p in pages)          # nobody moves on early

    host.click('#perks-continue')
    host.wait_for_selector('#perks-skip', timeout=5000)      # ready host: may move everyone on
    g2.click('#perks-continue')
    for p in pages:                                          # the last one in: everyone goes together
        p.wait_for_selector('.cmd-main', timeout=8000)
        p.wait_for_function("/to choose/.test(document.querySelector('#cmd-timer')?.textContent || '')", timeout=8000)
    for p in pages:
        choose_commander_in_ui(p)
    for p in pages:                                          # all three locked in: the launch, then the draft
        p.wait_for_selector('.launch-lineup, .draft-layout, .prep-layout', timeout=15000)
    from api import sessions as sessions_api
    assert all(x.get('commanderLocked') for x in sessions_api.get_session(code)['players'])
    assert not errors, errors
    close(pages)


def test_the_reading_timer_moves_everyone_on(api, browser):
    from api import sessions as sessions_api
    errors = []
    code, pages = table(api, browser, 2, errors, perks_seconds='10')
    pages[0].click('#start-game')
    for p in pages:
        p.wait_for_selector('#perks-countdown:not([hidden])', timeout=10000)
    pages[0].click('#perks-continue')                       # one ready, one never clicks
    s = sessions_api.get_session(code)
    s['perksDeadline'] = time.time() + 1
    sessions_api.save_session(s)
    for p in pages:
        p.wait_for_selector('.cmd-main', timeout=10000)
    for p in pages:
        choose_commander_in_ui(p)                           # commanders roll fine for the one who never readied
    assert not errors, errors
    close(pages)


def test_the_host_can_move_everyone_on_and_a_reload_keeps_your_ready(api, browser):
    errors = []
    code, pages = table(api, browser, 3, errors)
    host, g1, g2 = pages
    host.click('#start-game')
    for p in pages:
        p.wait_for_selector('#perks-continue', timeout=10000)
    g1.click('#perks-continue')
    g1.wait_for_function("document.querySelector('#perks-continue').disabled", timeout=5000)
    g1.reload()                                             # still ready after a reload
    g1.wait_for_function("document.querySelector('#perks-continue')?.disabled === true", timeout=10000)
    host.click('#perks-continue')
    host.click('#perks-skip')                               # Guest 2 is still reading: the host moves on
    for p in pages:
        p.wait_for_selector('.cmd-main', timeout=8000)
    assert not errors, errors
    close(pages)


def test_a_player_without_perks_counts_as_ready(api, browser):
    errors = []
    code, pages = table(api, browser, 2, errors)
    pages[0].select_option('#set-perks', '0')
    pages[1].wait_for_function("document.querySelector('#set-perks')?.value === '0'", timeout=8000)
    pages[0].click('#start-game')
    for p in pages:                                         # no perks: no reading, straight to commanders
        p.wait_for_selector('.cmd-main', timeout=10000)
    assert not errors, errors
    close(pages)


def test_a_page_left_open_across_a_deploy_reloads_itself_outside_the_draft(api, browser):
    errors = []
    code, pages = table(api, browser, 1, errors)
    page = pages[0]
    page.evaluate("window.__staleMarker = true; window.__siteVersion = 'an-older-version'")
    with page.expect_event('load', timeout=8000):
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_selector('.lobby-players .player-row', timeout=8000)          # back in the same game
    assert page.evaluate('window.__staleMarker') is None and page.evaluate('window.__siteVersion') != 'an-older-version'
    assert not errors, errors
    close(pages)
