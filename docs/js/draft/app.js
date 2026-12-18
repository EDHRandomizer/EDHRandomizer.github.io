// Arena draft page controller. Before the draft, lobby.js runs the game (home -> lobby -> perks ->
// commander); then this file runs the synced draft: [archetype prep] -> rounds -> timed deck
// building -> finished deck. Solo is a game with one player: the same code path throughout.
import { draftApi } from './api.js?v=1422db18';
import {
    BASIC_FOR_COLOR, COLOR_NAMES, COLORS, averageManaValue, isMdfcLand, groupByType, isConspiracy, isLand, manaCurve, onCurve,
    recommendBasics, recommendedLandCount, typeCounts,
} from './deckMath.js?v=1422db18';
import { planCuts } from './cutAdvisor.js?v=1422db18';
import { landHelps, landSources, manaBaseStatus } from './manaBase.js?v=1422db18';
import { icon, iconSvg, specialIcon } from './icons.js?v=1422db18';
import { ESSENTIALS, essentialStatus, offerChips, pickTip, targetExplanation, typeStatus } from './tips.js?v=1422db18';
import {
    $, $$, SHOW_PRICES, attachPreview, colHead, showCardPopup, curveChart, el, escapeHtml, formatPrice, hidePreview, manaCostHtml, manaSymbolUrl,
    morphChildren, preloadImages, scaledCurve, swapScreen, toast,
} from './ui.js?v=1422db18';
import { initDebugFlags } from './debugFlag.js?v=1422db18';
import { renderDeckView } from './deckView.js?v=1422db18';
import { gameLink, perkChips, startLobby } from './lobby.js?v=1422db18';
import { closeDrawer, latestPickThumb, openDrawer, startTable, tablePlayer } from './table.js?v=1422db18';
import { rememberDeck } from './history.js?v=1422db18';
import { accountSlot, saveDeckToAccount } from './account.js?v=1422db18';
import { setSound, sfx, soundOn } from './sound.js?v=1422db18';

const app = $('#app');
const params = new URLSearchParams(location.search);
const BONUS_ROUND = 1000;     // the second card of a Double Pick is stored as round 1000 + r
const PREP_SECONDS = 30;

const S = {
    draftId: (params.get('draft') || '').toUpperCase(),
    playerId: params.get('player') || '',
    server: null,          // last state from the server
    offsetSamples: [],     // [{rtt, offset}] for server clock sync
    offset: 0,             // serverTime - clientTime (seconds)
    offers: new Map(),     // round -> offers[]
    poolCards: new Map(),  // round -> picked card (client cache of the pool)
    needPool: true,
    view: null,            // 'draft' | 'build' | 'done' | 'error'
    renderedRound: -1,
    pickingRound: -1,      // round we already sent a pick for
    pollTimer: null,
    failures: 0,
    build: null,           // { cut:Set<round>, basics:{} }
    saveTimer: null,
    lastSaved: '',
    editing: false,
    gameCode: (params.get('game') || params.get('session') || '').toUpperCase(),
    renderedSig: '',       // names in the rendered offer (changes after a mulligan)
    doubleArmed: false,    // Double Pick perk: next pick takes two cards
    firstChoice: -1,       // first card chosen while Double Pick is armed
    prepSending: false,
    selectedIndex: -1,     // multiplayer: card selected (not yet locked in) this round
    selectedRound: -1,
};

// ---------- boot ----------
if (!S.draftId) {
    startLobby(app, { code: S.gameCode, onDraft: enterDraft });
} else {
    if (!S.playerId) S.playerId = localStorage.getItem(`edh_draft_${S.draftId}`) || '';
    else localStorage.setItem(`edh_draft_${S.draftId}`, S.playerId);
    app.replaceChildren(loadingScreen('Joining the draft…'));
    poll();
}

/** The lobby is done: switch to the draft on this page (no reload, no new link to open). */
function enterDraft(draftId, playerId, gameCode) {
    S.draftId = draftId;
    S.playerId = playerId;
    S.gameCode = gameCode || S.gameCode;
    localStorage.setItem(`edh_draft_${draftId}`, playerId);
    const url = new URL(location.href);
    const api = url.searchParams.get('api');
    url.search = new URLSearchParams({ draft: draftId, player: playerId, ...(S.gameCode ? { game: S.gameCode } : {}), ...(api ? { api } : {}) }).toString();
    history.replaceState(null, '', url);
    swapScreen(app, loadingScreen('Starting the draft…'));
    poll();
}

function loadingScreen(text) {
    return el('div', { class: 'center-screen' }, el('div', { class: 'spinner' }), el('p', {}, text));
}

// ---------- clock + polling ----------
const serverNow = () => Date.now() / 1000 + S.offset;

function recordClock(serverTime, t0, t1) {
    const rtt = (t1 - t0) / 1000;
    S.offsetSamples.push({ rtt, offset: serverTime - (t0 + t1) / 2000 });
    if (S.offsetSamples.length > 12) S.offsetSamples.shift();
    S.offset = S.offsetSamples.reduce((best, s) => (s.rtt < best.rtt ? s : best)).offset;
}

function schedulePoll(ms) {
    clearTimeout(S.pollTimer);
    S.pollTimer = setTimeout(poll, ms);
}

async function poll() {
    clearTimeout(S.pollTimer);
    const t0 = Date.now();
    try {
        const state = await draftApi.state(S.draftId, S.playerId, S.needPool);
        recordClock(state.serverNow, t0, Date.now());
        if (S.failures) $('#conn-banner')?.remove();
        S.failures = 0;
        applyState(state);
    } catch (e) {
        S.failures += 1;
        // A single 404 can be a cold serverless instance; only give up when it persists.
        if (e.status === 404 && S.failures >= (S.server ? 4 : 3)) {
            showError('Draft not found', 'This draft has expired or the link is wrong.');
            return;
        }
        if (S.failures >= 2 && !$('#conn-banner')) {
            document.body.append(el('div', { id: 'conn-banner', role: 'status' }, 'Reconnecting to the draft server… your picks are safe.'));
        }
        schedulePoll(Math.min(4000, 600 * S.failures));
        return;
    }
    schedulePoll(nextPollDelay());
}

function nextPollDelay() {
    const s = S.server;
    if (!s) return 1000;
    if (s.phase === 'prep') {
        const untilDeadline = ((s.prepDeadline || 0) + 2.1 - serverNow()) * 1000;
        return untilDeadline > 0 && untilDeadline < 1000 ? untilDeadline + 50 : 900;
    }
    if (s.phase === 'drafting') {
        const untilStart = (s.roundStartedAt - serverNow()) * 1000;
        if (untilStart > 0) return Math.max(80, Math.min(untilStart + 60, 1000));
        if (s.deadline) {
            // Poll right after the deadline so time-outs resolve without delay.
            const untilDeadline = (s.deadline + 1.6 - serverNow()) * 1000;
            if (untilDeadline > 0 && untilDeadline < 1000) return untilDeadline + 50;
        }
        return S.pickingRound === s.round ? 500 : 900;
    }
    if (s.phase === 'building') {
        if (s.buildDeadline) {
            const untilDeadline = (s.buildDeadline + 2.2 - serverNow()) * 1000;
            if (untilDeadline > 0) return Math.min(2500, untilDeadline + 50);
            return 800;
        }
        return 2500;
    }
    return 10000;
}

// ---------- state application ----------
function applyState(s) {
    const prev = S.server;
    // Responses can arrive out of order (a poll sent before a pick can land after the pick's reply):
    // never step back to an older snapshot of the game.
    if (prev && s.serverNow && prev.serverNow && s.serverNow < prev.serverNow && s.draftId === prev.draftId) return;
    S.server = s;
    if (!s.you) {
        showError('You are not in this draft', 'Open the link from your own lobby or start a new draft.');
        return;
    }
    if (s.offers) {
        S.offers.set(s.round, s.offers);
        // Sent a moment before the round starts: load the images now so the cards appear whole.
        if (s.round !== S.renderedRound) preloadImages(s.offers.flatMap((c) => [c.image, c.imageBack]));
    }
    if (s.deck) {
        rememberDeck(s.deck);                   // past decks list on the home page
        // Signed in (optional): keep it in the account too, again whenever an edit changes it.
        const sig = `${s.deck.code}|${s.deck.name}|${s.deck.deckList}`;
        if (S.savedDeckSig !== sig) { S.savedDeckSig = sig; saveDeckToAccount(s.deck.code); }
    }
    if (s.pool) {
        S.poolCards.clear();
        for (const c of s.pool) S.poolCards.set(c.round, c);
    }
    for (const [r, pick] of Object.entries(s.picks || {})) {
        const round = Number(r);
        const card = S.offers.get(round)?.[pick.index];
        const known = S.poolCards.get(round);
        if (card && (!known || known.name !== card.name)) S.poolCards.set(round, { ...card, round, autoPicked: pick.auto });
        else if (known && known.autoPicked !== pick.auto) S.poolCards.set(round, { ...known, autoPicked: pick.auto });
        (pick.indexes || []).slice(1).forEach((idx, n) => {
            const extra = S.offers.get(round)?.[idx];
            const key = (n + 1) * BONUS_ROUND + round;
            if (extra && S.poolCards.get(key)?.name !== extra.name) S.poolCards.set(key, { ...extra, round: key, bonus: true });
        });
    }
    S.needPool = Object.entries(s.picks || {}).some(([r, p]) => (p.index >= 0 && !S.poolCards.has(Number(r)))
        || (p.indexes || []).slice(1).some((_, n) => !S.poolCards.has((n + 1) * BONUS_ROUND + Number(r))));
    if (s.players.length > 1) {
        startTable({ draftId: S.draftId, playerId: S.playerId, phase: () => S.server?.phase, onUpdate: refreshChips });
    }

    if (s.phase === 'prep') {
        if (S.view !== 'prep') mountPrep();
        updatePrep();
    } else if (s.phase === 'drafting') {
        if (S.view !== 'draft') mountDraft();
        updateDraft(prev);
    } else if (s.phase === 'building' && (!s.deck || S.editing)) {
        if (S.view !== 'build') {
            if (prev?.phase === 'drafting') draftCompleteFan();
            mountBuild();
        }
        updateBuildPlayers();
    } else {
        if (S.view === 'build' && s.deck?.autoBuilt) toast('Time\'s up! Your deck was finished from your current build.', 'warn', 5000);
        S.editing = false;
        if (S.view !== 'done') mountDone();
        else updateDonePlayers();
    }
}

/** The draft just ended: the whole pile fans out behind the commander for a moment before the builder shows. */
function draftCompleteFan() {
    const commander = S.server?.you?.commander;
    const pool = currentPool().filter((c) => c.image);
    if (!commander?.image || !pool.length || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const shown = pool.length > 24 ? pool.filter((_, i) => i % Math.ceil(pool.length / 24) === 0) : pool;
    const n = shown.length;
    const spread = Math.min(150, 14 + n * 6);
    const overlay = el('div', { class: 'draft-fan', 'aria-hidden': 'true', onclick: () => close() },
        el('div', { class: 'draft-fan-stage' },
            ...shown.map((c, i) => el('img', { class: 'fan-card', src: c.image, alt: '', draggable: 'false',
                style: { '--a': `${n === 1 ? 0 : -spread / 2 + (spread * i) / (n - 1)}deg`, '--d': `${i * Math.min(35, 700 / n)}ms` } })),
            el('img', { class: 'fan-commander', src: commander.image, alt: '', draggable: 'false' })),
        el('p', { class: 'draft-fan-title' }, 'Draft complete', el('span', {}, `${pool.length} cards`)));
    let gone = false;
    const close = () => {
        if (gone) return;
        gone = true;
        overlay.classList.add('out');
        setTimeout(() => overlay.remove(), 450);
    };
    document.body.append(overlay);
    setTimeout(close, 2000);
}

/** The player's drafted cards so far, in pick order (a Double Pick's second card right after its first). */
function currentPool() {
    return [...S.poolCards.values()].sort((a, b) => (a.round % BONUS_ROUND) - (b.round % BONUS_ROUND) || a.round - b.round);
}

function showError(title, message) {
    clearTimeout(S.pollTimer);
    S.view = 'error';
    setBackdrop(null);
    app.replaceChildren(el('div', { class: 'center-screen' },
        el('h1', {}, title), el('p', { class: 'muted' }, message),
        el('div', { class: 'row-gap' },
            S.gameCode ? el('a', { class: 'btn', href: gameLink(S.gameCode) }, 'Back to the lobby') : null,
            el('a', { class: 'btn btn-gold', href: './' }, 'Start a new game'))));
}

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;
const hintsOn = () => S.server?.settings?.hints !== false;     // "Show drafting hints" (advanced setting)
const spellProgress = () => Math.min(1, (S.server?.roundInfo?.spellIndex ?? S.server?.round ?? 0) / Math.max(1, S.server?.settings.spellRounds || 1));

// ======================================================================
// SHARED PANELS
// ======================================================================
function commanderHeader(commander, extra = null) {
    const art = el('div', { class: 'cmd-art', 'data-key': `cmd:${commander.name}`, style: { backgroundImage: `url("${commander.artCrop || commander.image || ''}")` } },
        commander.image ? el('span', { class: 'cmd-peek-icon', 'aria-hidden': 'true' }, icon('eye', 18)) : null);
    if (commander.image) attachCommanderPeek(art, commander);
    return el('div', { class: 'cmd-header' },
        art,
        el('div', { class: 'cmd-text' },
            el('div', { class: 'cmd-label' }, 'Commander'),
            el('div', { class: 'cmd-name' }, commander.name),
            el('div', { class: 'cmd-meta', html: manaCostHtml(commander.manaCost, 15) })),
        extra);
}

/** The eye on the commander's picture. Desktop: hover it to see the card big in the drafting area.
 * Phones: tap to open it (tap again to close), or press and hold to see it while holding. */
function attachCommanderPeek(art, commander) {
    art.__on = true;
    art.setAttribute('role', 'button');
    art.setAttribute('tabindex', '0');
    art.setAttribute('aria-label', `Show ${commander.name}`);
    const canHover = matchMedia('(hover: hover) and (pointer: fine)').matches;
    if (canHover) {
        art.addEventListener('mouseenter', () => showCommanderPeek(commander, 'stage'));
        art.addEventListener('mouseleave', hideCommanderPeek);
    }
    art.addEventListener('focus', () => { if (canHover) showCommanderPeek(commander, 'stage'); });
    art.addEventListener('blur', () => { if (canHover) hideCommanderPeek(); });
    art.addEventListener('keydown', (e) => {
        if (e.key !== 'Enter' && e.key !== ' ') return;
        e.preventDefault();
        if ($('#cmd-peek-view')) hideCommanderPeek(); else showCommanderPeek(commander, 'popup');
    });
    if (canHover) return;
    let holdTimer = 0;
    let held = false;
    art.addEventListener('contextmenu', (e) => e.preventDefault());     // no long-press menu on phones
    art.addEventListener('pointerdown', () => {
        held = false;
        clearTimeout(holdTimer);
        holdTimer = setTimeout(() => { held = true; showCommanderPeek(commander, 'popup'); }, 280);
    });
    const release = () => {
        clearTimeout(holdTimer);
        if (held) { hideCommanderPeek(); held = false; return true; }
        return false;
    };
    art.addEventListener('pointerup', (e) => {
        if (release()) return;
        e.preventDefault();
        if ($('#cmd-peek-view')) hideCommanderPeek(); else showCommanderPeek(commander, 'popup');
    });
    art.addEventListener('pointercancel', release);
    art.addEventListener('pointerleave', (e) => { if (e.pointerType !== 'mouse') release(); });
}

function showCommanderPeek(commander, mode) {
    hideCommanderPeek();
    const opened = performance.now();
    const stage = mode === 'stage' ? $('.stage') : null;
    const node = el('div', { class: `cmd-peek-view ${stage ? 'in-stage' : 'popup'} ${mode === 'stage' ? 'hover' : ''}`, id: 'cmd-peek-view',
        // a phone's late click from the tap that opened it must not close it straight away
        onclick: () => { if (performance.now() - opened > 350) hideCommanderPeek(); } },
        el('div', { class: 'cmd-peek-cards' },
            el('img', { src: commander.image, alt: commander.name, draggable: 'false' }),
            commander.imageBack ? el('img', { src: commander.imageBack, alt: `${commander.name} (back)`, draggable: 'false' }) : null));
    (stage || document.body).append(node);
    requestAnimationFrame(() => node.classList.add('show'));
}

function hideCommanderPeek() {
    $('#cmd-peek-view')?.remove();
}

/** "Deck essentials": ramp / card advantage / removal / board wipes, have vs. target. */
function essentialsPanel(cards, progress) {
    const s = S.server;
    const targets = s.you.targets;
    if (!targets?.essentials) return null;
    const status = essentialStatus(cards, targets, progress).filter((row) => !row.hidden || row.status === 'toomany');
    return el('section', { class: 'essentials', 'aria-label': 'Deck essentials' },
        el('div', { class: 'panel-title' }, 'Deck essentials',
            el('span', { class: 'info-dot', 'data-tip': 'Every Commander deck needs these. Targets come from EDHREC\'s average deck for your commander, scaled to your deck size. Hover a row for details.' }, 'i')),
        status.map((row) => {
            const essential = ESSENTIALS.find((e) => e.key === row.key);
            const pct = row.target ? Math.min(100, (row.have / row.target) * 100) : 100;
            const tip = targetExplanation(essential, targets.essentials[row.key], s.you.commander.name, s.settings.deckSize, targets.bracketLabel);
            const key = `ess:${row.key}`;
            const grew = lastStats[key] !== undefined && Number(lastStats[key]) < row.have;
            lastStats[key] = String(row.have);
            const met = row.status === 'met' || row.status === 'plenty';
            const reached = met && lastStats[`${key}:met`] === 'no';
            lastStats[`${key}:met`] = met ? 'yes' : 'no';
            if (reached && s.phase === 'drafting') setTimeout(sfx.chime, 350);
            return el('div', { class: `ess-row ess-${row.status} ${grew ? 'grew' : ''} ${reached ? 'reached' : ''}`, 'data-key': row.key, 'data-tip': tip, tabindex: '0', 'aria-label': `${row.label}: ${row.have} of ${row.target}. ${tip}` },
                el('span', { class: `ess-icon ess-icon-${row.key}`, 'aria-hidden': 'true' }),
                el('span', { class: 'ess-label' }, row.label),
                el('span', { class: 'ess-count' }, el('strong', {}, String(row.have)), row.status === 'toomany' ? ' · too many' : ` / ${row.target}`),
                el('div', { class: 'ess-bar', 'aria-hidden': 'true' }, el('div', { style: { '--f': String(pct / 100) } })),
                reached ? el('span', { class: 'ess-stamp', 'aria-hidden': 'true' }, icon('check', 14)) : null);
        }));
}

// ---------- land rounds: colored mana sources ----------
const symImg = (c, size = 14) => el('img', { class: 'mana', src: manaSymbolUrl(c), alt: c, width: size, height: size });
const fmtSources = (n) => (Number.isInteger(n) ? String(n) : n.toFixed(2).replace(/0$/, ''));

/** Land picks still to come, counting this round if you haven't picked yet. */
/** Land rounds and Premium Lands: the sidebar shows mana sources instead of deck essentials. (The MDFC round
 * keeps essentials and card types: those cards are spells first, with a land on the back.) */
const LAND_SPECIALS = new Set(['premium_lands']);
function landMode(s = S.server) {
    return s?.roundKind === 'land' || LAND_SPECIALS.has(s?.roundInfo?.special?.key);
}

function currentManaStatus(pool) {
    const s = S.server;
    const commander = s.you.commander;
    if (!(commander?.colorIdentity || []).length) return null;
    // Every land slot not picked yet counts as a basic, so what's left short can only be fixed by lands that make 2+ colors.
    return manaBaseStatus({ commander, pool, deckSize: s.settings.deckSize, landPicksLeft: 0 });
}

function manaPanel(pool) {
    const status = currentManaStatus(pool);
    if (!status) return null;
    const s = S.server;
    const identity = s.you.commander?.colorIdentity || [];
    const multi = {};      // sources from picked lands that make two or more of your colors
    for (const land of pool.filter(isLand)) {
        const src = landSources(land, identity);
        if (Object.keys(src).length < 2) continue;
        for (const [c, v] of Object.entries(src)) multi[c] = (multi[c] || 0) + v;
    }
    const info = 'Lands that make more than one of your colors. A basic only makes one color, so with several colors '
        + 'some of your lands need to make two or more to cast your commander on curve and your colored spells on time '
        + '(90% of games). Each row shows how many more lands that make that color and another one you should pick. '
        + 'Dual lands count for both colors, Command Tower and fetches for each color they find, '
        + 'conditional rainbow lands (Exotic Orchard) as 0.75, and "spend only on..." lands as 0.5.';
    return el('section', { class: 'essentials mana-panel', 'aria-label': 'Mana sources' },
        el('div', { class: 'panel-title' }, 'Mana sources', el('span', { class: 'info-dot', 'data-tip': info }, 'i')),
        status.rows.map((row) => {
            const why = [];
            if (row.commander) why.push(`${row.commander} to cast ${s.you.commander.name.split(',')[0]} on curve`);
            if (row.spells) why.push(`${row.spells} for your ${row.cards} early ${COLOR_NAMES[row.color] || row.color} spell${row.cards === 1 ? '' : 's'}`);
            const cname = COLOR_NAMES[row.color] || row.color;
            const more = Math.ceil(row.short);
            // Lands that make this color, out of how many it takes (the rest of the land slots can be basics).
            const got = Math.round((multi[row.color] || 0) * 4) / 4;
            const target = Math.ceil(got + row.short);
            const tip = more > 0
                ? `${cname}: pick about ${more} more land${more === 1 ? '' : 's'} that make ${cname} and another of your colors `
                    + `(you have ${fmtSources(got)} so far). Your deck wants about ${row.need} ${cname} sources `
                    + `(${why.join('; ') || 'at least one'}), and your other colors compete for the same land slots.`
                : `${cname}: covered. Your deck wants about ${row.need} ${cname} sources (${why.join('; ') || 'at least one'}) and your lands can supply them.`;
            const pct = target ? Math.min(100, (got / target) * 100) : 100;
            const cls = row.status === 'good' ? 'ess-met' : row.status === 'caution' ? 'ess-behind' : 'ess-short';
            const metKey = `mana:${row.color}:met`;
            const reached = row.status === 'good' && lastStats[metKey] === 'no';
            lastStats[metKey] = row.status === 'good' ? 'yes' : 'no';
            if (reached && s.phase === 'drafting') setTimeout(sfx.chime, 350);
            return el('div', { class: `ess-row mana-row ${cls} ${reached ? 'reached' : ''}`, 'data-tip': tip, tabindex: '0', 'aria-label': tip,
                'data-key': `mana:${row.color}`, 'data-color': row.color },
                el('span', { class: 'mana-sym', 'aria-hidden': 'true' }, symImg(row.color, 16)),
                el('span', { class: 'ess-label' }, more > 0 ? `${more} more` : 'Covered'),
                more > 0 ? el('span', { class: 'ess-count' }, el('strong', {}, fmtSources(got)), ` / ${target}`)
                    : el('span', { class: 'ess-count mana-ok' }, icon('check', 15)),
                el('div', { class: 'ess-bar mana-bar', 'aria-hidden': 'true' },
                    el('div', { class: 'mana-bar-lands', style: { '--f': String(pct / 100) } })));
        }));
}

/** Chips for a land offer: which colors it makes, highlighting the ones you're short on. */
function landChips(card, pool) {
    const identity = (S.server.you.commander?.colorIdentity || []);
    const src = landSources(card, identity);
    const colors = Object.keys(src);
    const name = (c) => COLOR_NAMES[c] || c;
    const desc = (c) => (src[c] === 1 ? name(c) : `${name(c)} (${src[c]})`);
    if (!colors.length) return [{ key: 'colorless', label: 'No colors', tone: 'caution', tip: 'Makes no colored mana in your colors.' }];
    const status = currentManaStatus(pool);
    const helps = status ? landHelps(card, status, identity) : [];
    const all = colors.length === identity.length && identity.length > 1;
    const makes = all ? 'Any of your colors' : `Makes ${colors.map(desc).join(', ')}`;
    if (colors.length === 1 && identity.length > 1) {
        // A one-color land doesn't fix anything a basic couldn't, so it doesn't count toward the panel's "more" lands.
        return [{ key: 'makes', label: `Only ${colors[0]}`, tone: 'neutral', tip: `${makes} only, like a basic.` }];
    }
    if (helps.length) {
        return [{ key: 'fixes', label: `Fixes ${helps.map((h) => h.color).join('')}`, tone: 'good',
            tip: `${makes}. You're short on ${helps.map((h) => name(h.color)).join(' and ')} sources.` }];
    }
    return [{ key: 'makes', label: all ? 'Any color' : colors.join(''), tone: 'neutral',
        tip: `${makes}. Those colors are already covered.` }];
}

function curvePanel(cards, fraction, title = 'Mana curve') {
    const targets = S.server.you.targets;
    const target = targets?.curve ? scaledCurve(targets.curve, fraction) : null;
    const spells = cards.filter((c) => !isLand(c));
    return el('section', { class: 'curve-panel' },
        el('div', { class: 'panel-title' }, title,
            targets ? el('span', { class: 'curve-avg muted' }, `avg ${averageManaValue(spells).toFixed(2)} · typical ${targets.averageManaValue.toFixed(2)}`) : null),
        curveChart(manaCurve(cards), { height: 44, target }),
        target ? el('div', { class: 'curve-legend muted' }, el('span', { class: 'legend-target' }), ' typical for this commander', fraction < 1 ? ' at this point' : '') : null);
}

const lastStats = {};
function stat(label, value) {
    const changed = lastStats[label] !== undefined && lastStats[label] !== String(value);
    lastStats[label] = String(value);
    return el('div', { class: 'stat' }, el('div', { class: `stat-value ${changed ? 'bump' : ''}` }, String(value)), el('div', { class: 'stat-label' }, label));
}

function chipStatus(p, mode) {
    if (mode === 'prep') {
        if (!p.choosingArchetype) return { done: true, label: 'Ready' };
        if (p.prepStatus === 'done' || p.prepStatus === 'declined') return { done: true, label: p.theme?.name || (p.prepStatus === 'declined' ? 'No archetype' : 'Chosen') };
        return { done: false, label: 'Choosing archetype…' };
    }
    if (mode === 'draft') return { done: p.pickedThisRound, label: p.pickedThisRound ? 'Picked' : 'Picking…' };
    return { done: p.finalized, label: p.finalized ? 'Deck done' : 'Building…' };
}

/** Top-bar chips: who has picked, each opponent's latest pick, click to see their whole pool. */
function renderPlayersStrip(host, players, mode) {
    if (!host || players.length < 2) { if (host) host.replaceChildren(); return; }
    const sig = mode + JSON.stringify(players.map((p) => [p.id, p.name, chipStatus(p, mode).label, p.commander?.artCrop,
        p.isYou ? '' : tablePlayer(p.id)?.recent?.[0]?.name || '']));
    if (host.dataset.sig === sig) return;
    host.dataset.sig = sig;
    host.dataset.mode = mode;
    host.replaceChildren(...players.map((p) => {
        const { done, label } = chipStatus(p, mode);
        const attrs = { class: `player-chip ${done ? 'done' : ''} ${p.isYou ? 'you' : ''}`, title: p.isYou ? `${p.name}: ${label}` : `${p.name}: ${label}. Click to see their picks` };
        const body = [
            el('div', { class: 'avatar', style: { backgroundImage: `url("${p.commander?.artCrop || ''}")` } }),
            el('div', { class: 'player-chip-text' }, el('span', { class: 'pname' }, p.isYou ? `${p.name} (you)` : p.name),
                el('span', { class: 'pstatus' }, label)),
            p.isYou ? null : latestPickThumb(p.id),
            el('span', { class: 'check', 'aria-hidden': 'true' }, done ? icon('check', 13) : '')];
        return p.isYou ? el('div', attrs, ...body)
            : el('button', { ...attrs, type: 'button', 'aria-label': `${p.name}, ${label}. Show their picks`, onclick: () => openDrawer(p.id) }, ...body);
    }));
}

function refreshChips() {
    const host = $('#players-strip');
    if (host && S.server) renderPlayersStrip(host, S.server.players, host.dataset.mode || 'draft');
}

// ======================================================================
// DRAFT VIEW
// ======================================================================
// Draft layouts: 'cards' (big offers, deck list on the side) or 'deck' (your picks as a
// mana curve in the middle, offers in a strip above, essentials along the bottom).
const LAYOUT_KEY = 'edh_draft_layout';
const isPhone = () => matchMedia('(max-width: 700px)').matches;
const draftLayout = () => (!isPhone() && localStorage.getItem(LAYOUT_KEY) === 'deck' ? 'deck' : 'cards');

function setDraftLayout(layout) {
    localStorage.setItem(LAYOUT_KEY, layout);
    const root = $('.draft-layout');
    if (!root) return;
    root.classList.toggle('layout-deck', layout === 'deck');
    $('#layout-toggle').textContent = layout === 'deck' ? 'Card view' : 'Deck view';
    $('#layout-toggle').setAttribute('aria-pressed', String(layout === 'deck'));
    renderSidebar();
    placePerkBar();
    applyDeckSplit();
    if (S.renderedRound >= 0 && S.server.offers) { const r = S.renderedRound; renderOffers(S.server.offers, r); const pick = S.server.picks?.[r]; if (pick) markPicked(pick.index, pick.auto); }
}

/** Deck view (wide screens): the perks sit under the sidebar, out of the way of the cards. Card view: under the cards. */
function placePerkBar() {
    const bar = $('#perk-bar');
    const root = $('.draft-layout');
    if (!bar || !root) return;
    const side = draftLayout() === 'deck' && matchMedia('(min-width: 981px)').matches;
    const home = side ? root : $('.stage');
    if (bar.parentElement !== home) home.append(bar);
}

// Deck view: drag the bar between the cards and your deck to give either more room.
const SPLIT_KEY = 'edh_deck_split';
function applyDeckSplit() {
    const root = $('.draft-layout');
    if (!root) return;
    const h = Number(localStorage.getItem(SPLIT_KEY));
    if (draftLayout() === 'deck' && h > 0) root.style.setProperty('--stage-h', `${Math.round(Math.min(h, innerHeight - 220))}px`);
    else root.style.removeProperty('--stage-h');
}
function initDeckSplit() {
    const bar = $('#deck-split');
    if (!bar) return;
    applyDeckSplit();
    const set = (h) => {
        const v = Math.round(Math.max(200, Math.min(h, innerHeight - 220)));
        localStorage.setItem(SPLIT_KEY, String(v));
        applyDeckSplit();
    };
    bar.addEventListener('pointerdown', (e) => {
        e.preventDefault();
        const stage = $('.stage');
        const startY = e.clientY;
        const startH = stage.getBoundingClientRect().height;
        bar.setPointerCapture(e.pointerId);
        bar.classList.add('dragging');
        const move = (ev) => set(startH + ev.clientY - startY);
        const up = () => { bar.classList.remove('dragging'); bar.removeEventListener('pointermove', move); bar.removeEventListener('pointerup', up); bar.removeEventListener('pointercancel', up); };
        bar.addEventListener('pointermove', move);
        bar.addEventListener('pointerup', up);
        bar.addEventListener('pointercancel', up);
    });
    bar.addEventListener('dblclick', () => { localStorage.removeItem(SPLIT_KEY); applyDeckSplit(); });
    bar.addEventListener('keydown', (e) => {
        if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return;
        e.preventDefault();
        set($('.stage').getBoundingClientRect().height + (e.key === 'ArrowDown' ? 30 : -30));
    });
    addEventListener('resize', () => { applyDeckSplit(); placePerkBar(); });
}

/** The deck-view board: picks so far as stacks by mana value, lands last. */
function renderBoard() {
    const board = $('#deck-board');
    if (!board || draftLayout() !== 'deck') return;
    const pool = currentPool();
    const cols = new Map();
    for (const c of pool) {
        const key = isLand(c) ? 'Lands' : `${Math.min(7, Math.floor(c.cmc || 0)) === 7 ? '7+' : Math.floor(c.cmc || 0)}`;
        if (!cols.has(key)) cols.set(key, []);
        cols.get(key).push(c);
    }
    const order = [...cols.keys()].sort((a, b) => (a === 'Lands') - (b === 'Lands') || parseInt(a, 10) - parseInt(b, 10));
    // Columns are never wider than with five of them: fewer columns stay that size, centred.
    board.style.setProperty('--cols', String(Math.max(7, order.length)));
    morphChildren(board, (pool.length ? order.map((key) => el('section', { class: 'deck-col', 'data-key': key },
        colHead(key === 'Lands' ? 'Lands' : `${key} mana`, cols.get(key).length),
        el('div', { class: 'stack' }, cols.get(key).map((c) => {
            const item = el('div', { class: 'stack-card', 'data-key': `r${c.round}` }, el('img', { src: c.image, alt: c.name, loading: 'lazy' }));
            attachPreview(item, c);
            return item;
        })))) : [el('p', { class: 'muted board-empty' }, 'Your deck builds up here as you pick, sorted by mana value.')]));
}

/** Sound effects on/off (off by default). */
function soundToggle() {
    const paint = (btn) => {
        btn.setAttribute('aria-pressed', String(soundOn()));
        btn.title = soundOn() ? 'Sound on' : 'Sound off';
        btn.replaceChildren(icon(soundOn() ? 'sound' : 'mute', 17));
    };
    const btn = el('button', { class: 'btn sound-toggle', type: 'button', 'aria-label': 'Sound effects',
        onclick: () => { setSound(!soundOn()); paint(btn); sfx.pick(); } });
    paint(btn);
    return btn;
}

function mountDraft() {
    S.view = 'draft';
    S.renderedRound = -1;
    const s = S.server;
    setBackdrop(s.you?.commander);
    swapScreen(app, el('div', { class: `draft-layout ${draftLayout() === 'deck' ? 'layout-deck' : ''}` },
        el('header', { class: 'topbar' },
            el('a', { class: 'brand', href: './', title: 'Commander Draft home' }, el('img', { src: 'images/randomizer-icon.png', alt: '' }), 'EDH Draft'),
            el('div', { class: 'round-info', id: 'round-info' }),
            el('div', { class: 'timer-text', id: 'timer-text', hidden: !(s.settings.pickSeconds || s.settings.landSeconds), role: 'timer', 'aria-live': 'off' }),
            el('button', { class: 'btn layout-toggle', id: 'layout-toggle', type: 'button', 'aria-pressed': String(draftLayout() === 'deck'),
                title: 'Switch between big cards and seeing your deck as a mana curve',
                onclick: () => setDraftLayout(draftLayout() === 'deck' ? 'cards' : 'deck') }, draftLayout() === 'deck' ? 'Card view' : 'Deck view'),
            soundToggle(),
            el('div', { class: 'players-strip', id: 'players-strip' })),
        el('div', { class: 'timer', id: 'timer', hidden: !(s.settings.pickSeconds || s.settings.landSeconds) },
            el('div', { class: 'timer-fill', id: 'timer-fill' })),
        el('main', { class: 'stage' },
            el('div', { class: 'stage-banner', id: 'stage-banner' }),

            el('div', { class: 'offers', id: 'offers' }),
            el('section', { class: 'offer-focus', id: 'offer-focus', hidden: true, 'aria-live': 'polite' }),
            el('div', { class: 'stage-foot', id: 'stage-foot' }),
            el('section', { class: 'perk-bar perk-panel', id: 'perk-bar', hidden: true, 'aria-label': 'Your perks' })),
        el('div', { class: 'deck-split', id: 'deck-split', role: 'separator', 'aria-orientation': 'horizontal', tabindex: '0',
            title: 'Drag to resize the cards and your deck (double-click to reset)', 'aria-label': 'Resize the cards and your deck' }),
        el('section', { class: 'deck-board deck-columns', id: 'deck-board', 'aria-label': 'Your deck so far' }),
        el('aside', { class: 'sidebar', id: 'sidebar' })));
    renderSidebar();
    placePerkBar();
    initDeckSplit();
    requestAnimationFrame(tickTimer);
}

function updateDraft(prev) {
    const s = S.server;
    renderRoundInfo();
    renderPlayersStrip($('#players-strip'), s.players, 'draft');

    const started = serverNow() >= s.roundStartedAt;
    const pick = s.picks?.[s.round];
    if (s.round !== S.renderedRound && s.offers && started) {
        S.renderedRound = s.round;
        renderOffers(s.offers, s.round);
    } else if (s.round === S.renderedRound && s.offers && !pick && offerSig(s.offers) !== S.renderedSig) {
        renderOffers(s.offers, s.round, true);   // mulligan: same round, new cards
    } else if (s.round !== S.renderedRound && !started && S.renderedRound < 0) {
        renderUpcoming();   // only before the first round; between rounds the last pick stays on screen
    }
    if (pick && S.renderedRound === s.round) {
        if (!pick.auto && S.pickingRound !== s.round && S.selectedRound === s.round && pick.index === S.selectedIndex
                && !$('#offers').dataset.autoNotified) {
            $('#offers').dataset.autoNotified = '1';
            toast('Time\'s up: your selected card was picked.', 'gold', 2200);
        }
        markPicked(pick.index, pick.auto, pick.indexes);
    }

    if (!prev || `${currentPool().length}|${landMode(s)}` !== $('#sidebar')?.dataset.count) renderSidebar();
    renderStageFoot();
    renderPerkBar();
}

const offerSig = (offers) => (offers || []).map((c) => c.name).join('|');

// ---------- drafting perks: mulligan, double pick, archetype ----------
const RARITIES = ['common', 'uncommon', 'rare', 'mythic'];
function renderPerkBar() {
    const bar = $('#perk-bar');
    const s = S.server;
    if (!bar || !s?.you) return;
    const eff = s.you.effects || {};
    const themeLeft = s.themeRound && s.you.theme ? s.you.themeRounds - s.round : 0;
    const items = [];
    // Each power-up wears the rarity of the perk that gave it (the rarest, if two perks give the same thing).
    const rarityOf = (key) => {
        const best = Math.max(-1, ...(s.you.perks || []).filter((p) => p?.effects?.[key])
            .map((p) => RARITIES.indexOf((p.rarity || 'common').toLowerCase())));
        return best >= 0 ? `rarity-${RARITIES[best]}` : '';
    };
    if (themeLeft > 0) {
        items.push(el('span', { class: `perk-pill theme ${rarityOf('archetype')}`, title: `Your first ${s.you.themeRounds} picks come from ${s.you.theme.name} decks` },
            icon('compass', 15), s.you.theme.name, el('span', { class: 'muted' }, ` · ${themeLeft} pick${themeLeft === 1 ? '' : 's'} left`)));
    }
    if (eff.extraOptions) items.push(el('span', { class: `perk-pill ${rarityOf('extraOptions')}`, title: 'Fourth Option perk: more cards to choose from every pick' }, icon('cards', 15), `${s.you.options} cards per pick`));
    const picked = !!s.picks?.[s.round];
    const live = s.phase === 'drafting' && serverNow() >= s.roundStartedAt && !picked;
    if (eff.rerolls && s.you.rerollsLeft > 0) {          // used-up perks disappear
        items.push(el('button', { class: `perk-btn ${rarityOf('rerolls')}`, id: 'mulligan-btn', type: 'button', disabled: !live || !s.you.rerollsLeft || !s.offers,
            title: "Swap all the cards you're offered for new ones", onclick: mulligan },
        icon('refresh', 15), 'Mulligan', el('span', { class: 'perk-count' }, String(s.you.rerollsLeft))));
    }
    if (eff.takeAll && s.you.takeAllLeft > 0) {
        items.push(el('button', { class: `perk-btn ${rarityOf('takeAll')}`, id: 'greedy-btn', type: 'button', disabled: !live || !s.you.takeAllLeft || (s.offers?.length || 0) < 2,
            title: 'Greedy: take every card you\'re offered this round', onclick: () => {
                const all = (s.offers || []).map((_, i) => i);
                pickCard(0, s.round, null, all.slice(1));
            } },
        icon('layers', 15), 'Take all', el('span', { class: 'perk-count' }, String(s.you.takeAllLeft))));
    }
    if (eff.doublePicks && (s.you.doublePicksLeft > 0 || S.doubleArmed)) {
        items.push(el('button', { class: `perk-btn ${rarityOf('doublePicks')} ${S.doubleArmed ? 'armed' : ''}`, id: 'double-btn', type: 'button',
            'aria-pressed': String(S.doubleArmed), disabled: !live || (!s.you.doublePicksLeft && !S.doubleArmed) || (s.offers?.length || 0) < 2,
            title: "Take two of the cards you're offered this round", onclick: toggleDouble },
        icon('two', 15), S.doubleArmed ? 'Choosing two…' : 'Take two', el('span', { class: 'perk-count' }, String(s.you.doublePicksLeft))));
    }
    const hidden = !items.length || (s.round === 0 && serverNow() < s.roundStartedAt);   // not under the countdown
    const sig = `${hidden}|${items.map((n) => `${n.textContent}:${n.disabled}:${n.className}`).join('|')}`;
    if (bar.dataset.sig === sig) return;
    bar.dataset.sig = sig;
    bar.hidden = hidden;
    bar.replaceChildren(el('div', { class: 'perk-panel-title' }, 'Your perks'), el('div', { class: 'perk-panel-items' }, ...items));
}

async function mulligan() {
    const s = S.server;
    const btn = $('#mulligan-btn');
    if (btn) btn.disabled = true;
    S.firstChoice = -1;
    try {
        const res = await draftApi.reroll(S.draftId, S.playerId, s.round, s.rerollsThisRound || 0);
        applyState(res);
        toast('Mulligan! New cards.', 'gold', 1800);
    } catch (e) {
        toast(e.message, 'warn');
        poll();
    }
}

function toggleDouble() {
    S.doubleArmed = !S.doubleArmed;
    S.firstChoice = -1;
    document.querySelectorAll('#offers .offer.chosen').forEach((o) => o.classList.remove('chosen'));
    $('#offers')?.classList.toggle('choosing-two', S.doubleArmed);
    renderPerkBar();
    renderStageFoot();
}

/** Multiplayer with a timer: clicks select (switch freely); the selection is the pick when time runs out. */
/** Multiplayer with a timer: the server picks your selected card when time runs out. */
const serverSelect = () => {
    const s = S.server;
    return !!s && s.players.length > 1 && !!(s.roundSeconds ?? s.settings.pickSeconds);
};
/** Select first, then confirm: multiplayer with a timer, and always on phones (tap to see a card big). */
const selectMode = () => serverSelect() || isPhone();

function paintSelection() {
    const active = S.selectedRound === S.server?.round;
    document.querySelectorAll('#offers .offer').forEach((o, i) => o.classList.toggle('selected', active && i === S.selectedIndex));
    renderFocus();
}

/** Phones: the tapped card, big enough to read, with a button to pick it.
 * The panel is always the same shape (card frame, badge row, button row), whether it shows a card-shaped
 * placeholder, the selected card, or the card you just picked, so nothing below it jumps around. */
function renderFocus() {
    const box = $('#offer-focus');
    if (!box) return;
    const s = S.server;
    if (!isPhone() || !s?.offers || S.renderedRound !== s.round) { box.hidden = true; return; }
    box.hidden = false;
    // Picked (or the pick is on its way to the server): show it as picked right away.
    const pick = s.picks?.[s.round] || (S.pickingRound === s.round && S.selectedRound === s.round ? { index: S.selectedIndex } : null);
    const frame = (...inner) => el('div', { class: 'focus-frame' }, ...inner);
    const meta = (...badges) => el('div', { class: 'offer-meta focus-meta' }, ...badges);
    const action = (...inner) => el('div', { class: 'focus-action' }, ...inner);
    if (pick) {
        // Picked: the card stays (dimmed) until the next round replaces it.
        const card = s.offers[pick.index];
        box.replaceChildren(
            frame(card ? el('img', { class: 'focus-card done', src: card.image, alt: card.name }) : el('div', { class: 'focus-placeholder' })),
            meta(),
            action(el('span', { class: 'focus-picked' }, icon('check', 16), pick.auto ? 'Picked for you' : 'Picked')));
        return;
    }
    const card = S.selectedRound === s.round ? s.offers[S.selectedIndex] : null;
    if (!card) {
        box.replaceChildren(frame(el('div', { class: 'focus-placeholder' }, el('span', {}, 'Tap a card to see it up close'))), meta(), action());
        return;
    }
    const blind = !!s.roundInfo?.special?.hidden;
    const chips = s.roundKind === 'land' || blind || !hintsOn() ? [] : offerChips(card, currentPool(), s.you.targets, spellProgress());
    box.replaceChildren(
        frame(blind ? el('div', { class: 'focus-blind' }, (card.typeLine || card.type || '').split('—')[0].trim(), el('strong', {}, String(Math.floor(card.cmc || 0))), 'mana value')
            : el('img', { class: 'focus-card', src: card.image, alt: card.name }),
        card.imageBack && !blind ? el('button', { class: 'btn btn-quiet focus-flip', type: 'button', onclick: (e) => {
            const img = e.currentTarget.parentElement.querySelector('.focus-card');
            const showingBack = img.src === card.imageBack;
            img.src = showingBack ? card.image : card.imageBack;
            e.currentTarget.textContent = showingBack ? 'Show other face' : 'Show front';
        } }, 'Show other face') : null),
        meta(...(chips.length ? cardBadges(card, chips) : [])),
        // (replaceChildren would print a null as "null": only pass the note when there is one)
        ...(card.blessed ? [el('p', { class: 'blessing-note focus-blessing' }, blessingNote(card))] : []),
        action(serverSelect() ? el('p', { class: 'muted small focus-note' }, 'Selected. It\'s picked when the timer ends.')
            : el('button', { class: 'btn btn-gold btn-big btn-wide', type: 'button', onclick: lockIn }, blind ? 'Pick this card' : `Pick ${card.name.split(' // ')[0]}`)));
}

function selectCard(index, round) {
    const s = S.server;
    if (s.phase !== 'drafting' || round !== s.round || S.pickingRound === round || s.picks?.[round]) return;
    if (serverNow() < s.roundStartedAt - 0.2) return;
    S.selectedIndex = index;
    S.selectedRound = round;
    paintSelection();
    renderStageFoot();
    if (serverSelect()) draftApi.select(S.draftId, S.playerId, round, index).catch(() => {});   // server keeps it for the timeout
}

function lockIn() {
    const s = S.server;
    if (S.selectedRound === s?.round && S.selectedIndex >= 0) pickCard(S.selectedIndex, s.round);
}

/** Click on an offer: pick it (solo), select / lock in (multiplayer), or Double Pick's first then second card. */
function chooseOffer(index, round) {
    if (!S.doubleArmed) {
        if (!selectMode()) { pickCard(index, round); return; }
        if (isPhone() && !serverSelect() && S.selectedRound === round && S.selectedIndex === index) { pickCard(index, round); return; }
        selectCard(index, round);
        return;
    }
    const offers = [...document.querySelectorAll('#offers .offer')];
    if (S.firstChoice === index) {
        S.firstChoice = -1;
        offers[index]?.classList.remove('chosen');
    } else if (S.firstChoice < 0) {
        S.firstChoice = index;
        offers[index]?.classList.add('chosen');
    } else {
        const first = S.firstChoice;
        S.firstChoice = -1;
        pickCard(first, round, index);
    }
    renderStageFoot();
}

function renderRoundInfo() {
    const s = S.server;
    const info = s.roundInfo || {};
    let chip = '<span class="phase-chip">Pick</span>';
    let count = `<strong>${info.pickNumber ?? s.round + 1}</strong><span class="muted"> / ${s.settings.spellRounds}</span>`;
    if (info.kind === 'land') {
        chip = '<span class="phase-chip land">Land pick</span>';
        count = `<strong>${info.landNumber}</strong><span class="muted"> / ${s.settings.landRounds}</span>`;
    } else if (info.kind === 'bonus') {
        chip = '<span class="phase-chip bonus">Bonus pick</span>';
        count = '';
    }
    const next = info.nextSpecial;
    $('#round-info').innerHTML = `${chip}${count}
        <div class="progress" aria-hidden="true"><div style="width:${(100 * s.round) / s.totalRounds}%"></div></div>
        ${next ? `<span class="next-special" title="Scout: ${escapeHtml(next.description)}">${iconSvg('eye', 14)}<span>${next.inRounds === 1 ? 'Next pick' : `In ${next.inRounds} picks`}:</span>${specialIcon(next, 14)}<strong>${escapeHtml(next.name)}</strong></span>` : ''}`;
}

/**
 * Special rounds announce themselves on their banner. A big copy of it fills the empty space above the cards
 * (clipped to that space, so it never covers them), then settles into the banner. Common and uncommon: the
 * copy grows in. Rare and mythic: its name stamps down with a thud through the stage; mythic thuds harder and
 * a glint sweeps across it.
 */
function announceSpecial(sp) {
    const banner = $('#stage-banner .special-banner');
    const stage = $('.stage');
    if (!banner || !stage || !sp || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    stage.querySelector('.banner-grow')?.remove();
    const stamp = sp.rarity === 'rare' || sp.rarity === 'mythic';
    const mythic = sp.rarity === 'mythic';
    const b = banner.getBoundingClientRect();
    const st = stage.getBoundingClientRect();
    const offers = $('#offers')?.getBoundingClientRect();
    const room = Math.max(0, b.top - st.top - 8);        // the empty space above the banner
    const left = b.left - st.left + stage.scrollLeft;
    const top = b.top - st.top + stage.scrollTop;
    // Never past the top of the cards (the banner sits just above them).
    const bottomLimit = offers ? Math.min(b.bottom, offers.top - 2) : b.bottom;
    const boxHeight = room + (bottomLimit - b.top);
    const titleSize = parseFloat(getComputedStyle(banner.querySelector('strong') || banner).fontSize) || 18;
    // As big as fits: the box's height, and the name on one line across the banner's width.
    const big = Math.max(titleSize, Math.min(boxHeight * 0.42, (b.width - 80) / (Math.max(sp.name.length, 6) * 0.58), 46));
    const content = el('span', { class: 'gc' },
        el('span', { class: 'ic', html: specialIcon(sp, Math.round(big * 0.9)) }),
        el('strong', { style: { fontSize: `${big}px` } }, sp.name));
    // The panel is its own layer (with its top edge apart, so it doesn't thin out as the panel squashes), so the
    // settle below is all transforms: the GPU runs it without relaying out the page every frame.
    const bg = el('span', { class: 'bg' });
    const edge = el('span', { class: 'edge' });
    const ghost = el('div', { class: `banner-grow rarity-${sp.rarity}${mythic ? ' glint' : ''}`, 'aria-hidden': 'true',
        style: { left: `${left}px`, top: `${top - room}px`, width: `${b.width}px`, height: `${boxHeight}px`,
            paddingLeft: getComputedStyle(banner).paddingLeft } },     // the name starts where the banner's does
    bg, edge, content);
    stage.append(ghost);
    banner.style.opacity = '0';
    if (stamp) {
        ghost.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 120, easing: 'ease-out' });
        content.animate([
            { opacity: 0, transform: 'scale(2.2)' },
            { opacity: 1, transform: 'scale(1)', offset: 0.6, easing: 'ease-out' },
            { transform: 'scale(1.06)', offset: 0.78 },
            { opacity: 1, transform: 'none' }], { duration: 460, easing: 'cubic-bezier(.5, 0, .75, 0)' });
        stage.classList.remove('thud', 'thud-mythic');
        void stage.offsetWidth;                          // restart the thud if it is still running
        stage.classList.add('thud');
        stage.classList.toggle('thud-mythic', mythic);
        sfx.thunk(mythic, 0.26);
        const done = (e) => {                            // (card animations bubble up here too)
            if (e.target !== stage) return;
            stage.classList.remove('thud', 'thud-mythic');
            stage.removeEventListener('animationend', done);
        };
        stage.addEventListener('animationend', done);
    } else {
        ghost.animate([{ opacity: 0, transform: 'scale(.94)' }, { opacity: 1, transform: 'scale(1.02)', offset: 0.7 }, { opacity: 1, transform: 'none' }],
            { duration: 320, easing: 'ease-out' });
    }
    const hold = mythic ? 1300 : stamp ? 1100 : 950;
    const settle = { duration: 450, delay: hold, easing: 'cubic-bezier(.5, 0, .2, 1)', fill: 'forwards' };
    // Settle: the panel squashes down to the banner (its bottom stays put), the top edge rides down with it, and
    // the name scales to the banner's size while staying centred in the shrinking panel.
    const finalH = bottomLimit - b.top;
    bg.animate([{ transform: 'none' }, { transform: `scaleY(${finalH / Math.max(1, boxHeight)})` }], settle);
    edge.animate([{ transform: 'none' }, { transform: `translateY(${room}px)` }], settle);
    content.animate([{ transform: 'none' }, { transform: `translateY(${room / 2}px) scale(${titleSize / big})` }], settle);
    const fadeAt = hold + 430;
    const out = ghost.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 160, delay: fadeAt, fill: 'forwards' });
    banner.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 160, delay: fadeAt, fill: 'forwards' })
        .finished.then(() => { banner.style.opacity = ''; }).catch(() => {});
    out.finished.then(() => ghost.remove()).catch(() => ghost.remove());
}

/** Cards lean toward the pointer with a glossy shine (desktop only). */
function attachTilt(node) {
    if (matchMedia('(hover: none)').matches || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    // The card's box is measured once on enter (not on every move, which forced a layout per event) and
    // the style is written at most once per frame.
    let rect = null;
    let last = null;
    let frame = 0;
    const paint = () => {
        frame = 0;
        if (!last || !rect) return;
        const px = Math.min(1, Math.max(0, (last.x - rect.left) / rect.width));
        const py = Math.min(1, Math.max(0, (last.y - rect.top) / rect.height));
        // Written on the card box, not the button: only the card's own small subtree restyles each frame.
        const card = node.querySelector('.offer-card') || node;
        card.style.setProperty('--ry', `${((px - 0.5) * 14).toFixed(2)}deg`);
        card.style.setProperty('--rx', `${((0.5 - py) * 12).toFixed(2)}deg`);
        card.style.setProperty('--sx', `${(px * 100).toFixed(1)}%`);
        card.style.setProperty('--sy', `${(py * 100).toFixed(1)}%`);
    };
    node.addEventListener('pointerenter', () => { rect = node.getBoundingClientRect(); });
    node.addEventListener('pointermove', (e) => {
        if (node.disabled) return;
        rect ||= node.getBoundingClientRect();
        last = { x: e.clientX, y: e.clientY };
        if (!frame) frame = requestAnimationFrame(paint);
    });
    node.addEventListener('pointerleave', () => {
        cancelAnimationFrame(frame);
        frame = 0;
        rect = null;
        last = null;
        (node.querySelector('.offer-card') || node).style.setProperty('--rx', '0deg');
        (node.querySelector('.offer-card') || node).style.setProperty('--ry', '0deg');
    });
}

/** Deal only once the card images are decoded (up to 320ms), so every card arrives fully drawn. */
function holdDealForImages(host) {
    const imgs = [...host.querySelectorAll('.offer .face.front')];
    if (!imgs.length || imgs.every((i) => i.complete && i.naturalWidth)) return;
    host.classList.add('await-images');
    const round = host.dataset.round;
    const release = () => { if (host.dataset.round === round) host.classList.remove('await-images'); };
    Promise.race([Promise.all(imgs.map((i) => (i.decode ? i.decode().catch(() => {}) : null))), new Promise((r) => setTimeout(r, 320))])
        .then(release);
    setTimeout(release, 400);
}

/** Last round's cards slide off to the left as the new ones are dealt in. */
function sweepOffers(host) {
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    [...host.querySelectorAll('.offer')].forEach((o, i) => {
        const r = o.getBoundingClientRect();
        if (!r.width || r.bottom < 0 || r.top > innerHeight) return;
        const ghost = o.cloneNode(true);
        ghost.classList.add('sweep-ghost');
        ghost.removeAttribute('id');
        Object.assign(ghost.style, { position: 'fixed', left: `${r.left}px`, top: `${r.top}px`, width: `${r.width}px`, height: `${r.height}px`,
            margin: '0', animationDelay: `${i * 50}ms` });
        ghost.querySelector('.foil')?.remove();
        document.body.append(ghost);
        setTimeout(() => ghost.remove(), 700 + i * 50);
    });
}

/** Cards worth more than this (USD) get the foil sheen. */
const FOIL_PRICE = 15;

function rarityClass(card) {
    return `rarity-${(card.rarity || 'common').toLowerCase()}`;
}

const TONE_WORD = { good: 'Good', neutral: 'Fine', caution: 'Careful', bad: 'Too many', info: 'Info' };

/** Labels under a card. Color = tone (green good, gray fine, yellow careful, red too many, blue info). */
function cardBadges(card, chips) {
    const badges = chips.slice(0, 2).map((chip) => el('span', {
        class: `badge tone-${chip.tone || 'info'}`, 'data-tip': `${TONE_WORD[chip.tone] || 'Info'}: ${chip.tip || chip.label}`,
        title: chip.tip || chip.label, tabindex: '0' }, chip.label));
    const rest = chips.slice(2);
    if (rest.length) {
        badges.push(el('span', { class: 'badge badge-more', tabindex: '0', 'aria-label': rest.map((c) => c.label).join(', '),
            'data-tip': rest.map((c) => `${c.label}: ${c.tip || TONE_WORD[c.tone] || ''}`).join('\n') }, `+${rest.length}`));
    }
    const price = (SHOW_PRICES || S.server?.roundInfo?.special?.showPrices) ? formatPrice(card.price) : '';
    if (price) badges.push(el('span', { class: 'badge tone-info', title: 'Current price' }, price));
    return badges;
}

function renderOffers(offers, round, mulliganed = false) {
    hidePreview();
    S.renderedSig = offerSig(offers);
    S.firstChoice = -1;
    if (mulliganed || S.selectedRound !== round) { S.selectedIndex = -1; S.selectedRound = -1; }
    if (S.selectedRound !== round && !mulliganed && S.server.selected != null && S.server.round === round) {
        S.selectedIndex = S.server.selected;      // restored after a reload
        S.selectedRound = round;
    }
    const s = S.server;
    const pool = currentPool();
    const progress = spellProgress();
    const isLandRound = s.roundKind === 'land';
    const special = s.roundInfo?.special || null;
    const blind = !!special?.hidden;
    const tip = isLandRound || special ? null : pickTip({ pool, offers, targets: s.you.targets, round: s.roundInfo?.spellIndex ?? round,
        spellRounds: s.settings.spellRounds, commanderName: s.you.commander.name.split(',')[0], deckSize: s.settings.deckSize || 60 });
    S.lastTip = tip ? { ribbon: tip.ribbon, text: tip.text, card: offers[tip.index]?.name } : null;
    const host = $('#offers');
    host.classList.remove('waiting');
    host.classList.toggle('blind', blind);
    $('.stage')?.setAttribute('data-special', special?.key || '');
    host.style.setProperty('--n', String(offers.length));
    host.closest('.stage')?.style.setProperty('--n', String(offers.length));   // the round banner spans the row
    host.classList.toggle('mulliganed', mulliganed);
    host.classList.toggle('choosing-two', S.doubleArmed);
    host.classList.toggle('four-up', offers.length === 4);
    host.classList.toggle('five-up', offers.length >= 5);
    host.dataset.autoNotified = '';
    if (!mulliganed && host.dataset.round && host.dataset.round !== String(round)) sweepOffers(host);
    if (mulliganed || host.dataset.round !== String(round)) { setTimeout(() => sfx.riffle(offers.length), 120); holdHover(host); }
    host.dataset.round = String(round);
    host.replaceChildren(...offers.map((card, i) => {
        const chips = !hintsOn() ? [] : isLandRound || (landMode(s) && isLand(card)) ? landChips(card, pool) : offerChips(card, pool, s.you.targets, progress);
        const flip = card.imageBack ? el('button', {
            class: 'flip-btn', type: 'button', title: 'Show other face', 'aria-label': `Show other face of ${card.name}`,
            onclick: (e) => { e.stopPropagation(); e.currentTarget.closest('.offer').classList.toggle('flipped'); },
        }, icon('refresh', 15)) : null;
        const offerBtn = el('button', {
            class: `offer ${rarityClass(card)} ${tip?.index === i ? 'suggested' : ''} ${card.blessed ? 'blessed' : ''}`, type: 'button', style: { animationDelay: `${i * 110}ms`, '--i': String(i) },
            title: card.blessed ? blessingNote(card) : null,
            'aria-label': blind ? `Pick face-down card ${i + 1}: ${card.type}, mana value ${Math.floor(card.cmc || 0)}`
                : `Pick ${card.name}${card.typeLine ? `, ${card.typeLine}` : ''} (key ${i + 1})${tip?.index === i ? `, suggested: ${tip.text}` : ''}`,
            onclick: () => chooseOffer(i, round),
        },
        tip?.index === i ? el('span', { class: `suggest-ribbon tip-${tip.kind}`, 'data-tip': tip.text }, icon('bulb', 12), tip.ribbon || 'Suggested') : null,
        card.blessed ? el('span', { class: 'blessing-ribbon' }, icon('spark', 11), 'Blessing') : null,
        el('div', { class: 'offer-card' },
            el('img', { class: 'face front', src: card.image, alt: blind ? '' : card.name, draggable: 'false' }),
            !blind && Number(card.price) > FOIL_PRICE ? el('span', { class: 'foil', 'aria-hidden': 'true', style: { '--foil-delay': `${(i * 1.7 + round * 0.6) % 4}s` } }) : null,
            card.imageBack ? el('img', { class: 'face back', src: card.imageBack, alt: `${card.name} (back)`, draggable: 'false' }) : null,
            blind ? el('div', { class: 'blind-face', 'aria-hidden': 'true' },
                el('span', { class: 'blind-type' }, (card.typeLine || card.type || '').split('—')[0].trim()),
                el('span', { class: 'blind-mv' }, String(Math.floor(card.cmc || 0))), el('span', { class: 'blind-mv-label' }, 'mana value')) : null),
        el('div', { class: 'offer-meta' }, ...(blind ? [] : cardBadges(card, chips))),
        card.blessed ? el('p', { class: 'blessing-note' }, blessingNote(card)) : null,
        flip);
        attachTilt(offerBtn);
        // An image that isn't ready yet (slow connection) fades in once it is, instead of painting in.
        const front = offerBtn.querySelector('.face.front');
        if (front && !front.complete) {
            front.classList.add('img-wait');
            const done = () => front.classList.remove('img-wait');
            front.addEventListener('load', done, { once: true });
            front.addEventListener('error', done, { once: true });
        }
        return offerBtn;
    }));
    requestAnimationFrame(paintSelection);
    holdDealForImages(host);
    $('#stage-banner').innerHTML = special
        ? `<span class="special-banner rarity-${special.rarity}">${specialIcon(special, 22)}<strong>${escapeHtml(special.name)}</strong><span class="special-desc">${escapeHtml(special.description)}</span></span>`
        : isLandRound ? `<span class="special-banner rarity-land">${iconSvg('mountain', 22)}<strong>Land round</strong><span class="special-desc">Pick nonbasic lands for your mana base</span></span>`
        : (s.themeRound && s.you.theme ? `<span class="theme-banner">${iconSvg('compass', 15)} ${escapeHtml(s.you.theme.name)}</span>`
            : `<span class="special-banner rarity-normal">${iconSvg('cards', 22)}<strong>Normal draft round</strong></span>`);
    if (special && !mulliganed) announceSpecial(special);
}

/**
 * After a pick the mouse is still where the last cards were, so a new card would light up under it on its own.
 * The new cards ignore the mouse until it moves a little; a click before that still goes through.
 */
function holdHover(host) {
    host._releaseHold?.();
    if (!matchMedia('(hover: hover)').matches) return;
    host.classList.add('hover-hold');
    let moved = 0;
    let last = null;
    const move = (e) => {
        if (e.pointerType && e.pointerType !== 'mouse') { release(); return; }
        if (last) moved += Math.hypot(e.clientX - last[0], e.clientY - last[1]);
        last = [e.clientX, e.clientY];
        if (moved > 12) release();
    };
    const clickThrough = (e) => {
        release();
        const offer = document.elementFromPoint(e.clientX, e.clientY)?.closest('#offers .offer');
        if (offer && !e.target.closest?.('.offer')) { e.stopPropagation(); offer.click(); }
    };
    function release() {
        host.classList.remove('hover-hold');
        document.removeEventListener('pointermove', move, true);
        document.removeEventListener('click', clickThrough, true);
        host._releaseHold = null;
    }
    document.addEventListener('pointermove', move, true);
    document.addEventListener('click', clickThrough, true);
    host._releaseHold = release;
}

/** Copies of a card the player has drafted so far. */
const draftedCopies = (name) => currentPool().filter((c) => c.name === name).length;
const blessingNote = (card) => {
    const have = draftedCopies(card.name);
    return `Your Blessing: a bonus option on every card pick. Each pick adds a copy (you have ${have}${card.anyNumber ? ` of up to ${card.anyNumber}` : ''}).`;
};

function renderUpcoming() {
    const s = S.server;
    const host = $('#offers');
    host.classList.add('waiting');
    host.replaceChildren(...Array.from({ length: s.you?.options || s.settings.optionsPerRound }, () => el('div', { class: 'offer placeholder' }, el('div', { class: 'card-back' }))));
    if (s.round === 0) $('#stage-banner').innerHTML = '<span>The draft is about to begin</span>';
}

function markPicked(index, auto, indexes = null) {
    const taken_ = new Set([index, ...(Array.isArray(indexes) ? indexes : indexes != null ? [indexes] : [])]);
    $('#offers')?.classList.remove('blind');     // Blind Pick: reveal once you've chosen
    const offers = [...document.querySelectorAll('#offers .offer')];
    offers.forEach((o, i) => {
        const taken = taken_.has(i);
        o.disabled = true;
        o.classList.remove('chosen');
        o.classList.toggle('picked', taken);
        o.classList.toggle('dismissed', !taken);
    });
    $('#offers')?.classList.remove('choosing-two');
    renderFocus();
    if (auto && !$('#offers').dataset.autoNotified) {
        $('#offers').dataset.autoNotified = '1';
        toast('Time ran out, so the most-played card was picked for you.', 'warn');
    }
}

/** The picked card(s) fly into the deck (sidebar on desktop, the bottom of the screen on phones). */
/** Where a picked card lands: its mana value's curve bar (or deck column in deck view); lands go to the list. */
function landingSpot(card) {
    if (draftLayout() === 'deck' && !isPhone()) {
        const key = isLand(card) ? 'Lands' : `${Math.min(7, Math.floor(card.cmc || 0)) === 7 ? '7+' : Math.floor(card.cmc || 0)}`;
        const find = () => $(`#deck-board .deck-col[data-key="${key}"]`) || $('#deck-board');
        return find;
    }
    if (card && onCurve(card)) return curveSpot(card);
    return () => $('#sidebar .side-list') || $('#sidebar');
}

const curveSpot = (card) => () => $$('#sidebar .curve-panel .curve-col')[Math.min(7, Math.floor(card.cmc || 0))] || null;

/**
 * A spell flies to its row in "Card types" with a +1, in both layouts; its curve bar (card view) or deck
 * column (deck view) still bumps as it lands. If the row is scrolled out of sight, it flies to that spot instead.
 */
function landingSpots(card) {
    const typeRow = () => (card?.type ? $(`#sidebar .types-panel .type-row[data-type="${CSS.escape(card.type)}"]`) : null);
    const spot = landingSpot(card);
    // A land flies to the "Mana sources" row of a color it makes; every color it makes bumps by what it adds.
    if (card && isLand(card) && $('#sidebar .mana-panel')) {
        const sources = Object.entries(landSources(card, S.server?.you?.commander?.colorIdentity || []));
        const rows = sources.map(([color, v]) => ({ find: () => $(`#sidebar .mana-panel .mana-row[data-color="${color}"]`), label: `+${fmtSources(v)}` }));
        if (rows.length) {
            return {
                fly: () => { const row = rows.map((r) => r.find()).find((n) => n && onScreen(n.getBoundingClientRect())); return row || spot(); },
                also: [spot, ...rows.map((r) => r.find)],
                labels: rows,
            };
        }
    }
    if (card && !isLand(card) && $('#sidebar .types-panel')) {
        const deckView = draftLayout() === 'deck';
        return {
            fly: () => { const row = typeRow(); return row && onScreen(row.getBoundingClientRect()) ? row : spot(); },
            also: deckView ? [spot] : onCurve(card) ? [curveSpot(card)] : [],
        };
    }
    return { fly: spot, also: [] };
}

const onScreen = (r) => r && r.width && r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth;

/** The landing spot bumps with a "+1" as the card arrives. */
function landPulse(node, label = '+1') {
    if (!node) return;
    const row = ['curve-col', 'type-row', 'mana-row'].some((c) => node.classList.contains(c));
    node.classList.remove('absorb', 'landing');
    void node.offsetWidth;
    node.classList.add(row ? 'landing' : 'absorb');
    if (row || node.classList.contains('deck-col')) {
        const plus = el('span', { class: 'plus-one', 'aria-hidden': 'true', 'data-transient': '' }, label);
        node.append(plus);
        setTimeout(() => plus.remove(), 900);
    }
}

function flyToDeck(indexes) {
    sfx.pick();
    const offers = [...document.querySelectorAll('#offers .offer')];
    const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;
    indexes.forEach((i, n) => {
        const card = S.server?.offers?.[i];
        const { fly: spot, also, labels = [] } = landingSpots(card);
        const labelFor = (node) => labels.find((l) => l.find() === node)?.label;
        const land = () => {
            const hit = spot();
            landPulse(hit, labelFor(hit));
            also.forEach((f) => { const node = f(); if (node && node !== hit) landPulse(node, labelFor(node)); });
        };
        const img = offers[i]?.querySelector('.face.front');
        const target = spot();
        const rect = target?.getBoundingClientRect();
        if (reduced || !img) { setTimeout(land, 400); return; }
        // Off screen (phones: the curve is below the cards): drop toward the bottom edge instead.
        const to = onScreen(rect) ? rect : { left: innerWidth / 2 - 40, top: innerHeight + 40, width: 80, height: 10 };
        const from = img.getBoundingClientRect();
        const ghost = el('img', { class: 'fly-ghost', src: img.src, alt: '' });
        Object.assign(ghost.style, { left: `${from.left}px`, top: `${from.top}px`, width: `${from.width}px` });
        document.body.append(ghost);
        const dx = to.left + to.width / 2 - (from.left + from.width / 2);
        const dy = to.top + to.height / 2 - (from.top + from.height / 2);
        const end = Math.max(0.08, Math.min(0.35, (to.width * 1.6) / from.width));
        ghost.animate([
            { transform: 'translate(0,0) scale(1) rotate(0deg)', opacity: 1 },
            { transform: `translate(${dx * 0.35}px, ${dy * 0.35 - 60}px) scale(.7) rotate(-6deg)`, opacity: 1, offset: 0.45 },
            { transform: `translate(${dx}px, ${dy}px) scale(${end}) rotate(8deg)`, opacity: 0.25 },
        ], { duration: 650, delay: 180 + n * 90, easing: 'cubic-bezier(.45,.05,.3,1)', fill: 'forwards' }).onfinish = () => {
            ghost.remove();
            if (onScreen(rect)) land();        // (the sidebar may have re-rendered meanwhile: find the spots again)
        };
    });
}

/** The commander's art, blurred and darkened, behind the page (draft, build and finished-deck screens). */
function setBackdrop(commander) {
    let node = document.getElementById('cmd-backdrop');
    const url = commander?.artCrop || '';
    if (!url) { node?.classList.remove('on'); return; }
    if (!node) {
        node = el('div', { id: 'cmd-backdrop', 'aria-hidden': 'true' });
        document.body.prepend(node);
    }
    if (node.dataset.url === url) return;
    node.dataset.url = url;
    node.classList.remove('on');
    const img = new Image();
    img.onload = () => {
        if (node.dataset.url !== url) return;
        node.style.setProperty('--cmd-art', `url("${url}")`);
        node.classList.add('on');
    };
    img.src = url;
}

/** A small burst of confetti from a point (or the middle of the screen). */
export function confetti(x = innerWidth / 2, y = innerHeight / 3, count = 46) {
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const colors = ['#f6d98a', '#e2b341', '#46c08a', '#4a90e2', '#ef5b5b', '#b58cf0'];
    for (let i = 0; i < count; i++) {
        const bit = el('i', { class: 'confetti-bit', style: { left: `${x}px`, top: `${y}px`, background: colors[i % colors.length] } });
        document.body.append(bit);
        const angle = Math.random() * Math.PI * 2;
        const dist = 90 + Math.random() * 220;
        bit.animate([
            { transform: 'translate(0,0) rotate(0deg)', opacity: 1 },
            { transform: `translate(${Math.cos(angle) * dist}px, ${Math.sin(angle) * dist - 80}px) rotate(${Math.random() * 540}deg)`, opacity: 1, offset: 0.6 },
            { transform: `translate(${Math.cos(angle) * dist * 1.1}px, ${Math.sin(angle) * dist + 160}px) rotate(${Math.random() * 720}deg)`, opacity: 0 },
        ], { duration: 1100 + Math.random() * 600, easing: 'cubic-bezier(.2,.7,.4,1)', fill: 'forwards' }).onfinish = () => bit.remove();
    }
}

/** The moment of picking: a short freeze-frame flash on the card, a ring, a nudge of the row, a tick on phones. */
function pickImpact(indexes) {
    const offers = [...document.querySelectorAll('#offers .offer')];
    if (matchMedia('(hover: none)').matches) navigator.vibrate?.(12);
    if (matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    for (const i of indexes) {
        const card = offers[i]?.querySelector('.offer-card');
        if (!card) continue;
        const ring = el('span', { class: 'pick-ring', 'aria-hidden': 'true' });
        card.append(ring);
        setTimeout(() => ring.remove(), 700);
    }
    const host = $('#offers');
    host?.classList.remove('impact');
    void host?.offsetWidth;
    host?.classList.add('impact');
}

async function pickCard(index, round, index2 = null, indexes = null) {
    const s = S.server;
    if (s.phase !== 'drafting' || round !== s.round || S.pickingRound === round) return;
    if (serverNow() < s.roundStartedAt - 0.2) return;
    S.pickingRound = round;
    markPicked(index, false, indexes || index2);
    pickImpact([index, ...(indexes || (index2 !== null ? [index2] : []))]);
    flyToDeck([index, ...(indexes || (index2 !== null ? [index2] : []))]);
    if (index2 !== null) S.doubleArmed = false;
    try {
        const res = await draftApi.pick(S.draftId, S.playerId, round, index, index2, indexes);
        if (res.pickAccepted === false) toast('Your pick arrived too late. A card was picked for you.', 'warn');
        applyState(res);
        renderSidebar(true);
        schedulePoll(nextPollDelay());
    } catch (e) {
        // Network hiccup: the server is the source of truth, so re-sync instead of guessing.
        S.pickingRound = -1;
        if (e.status !== 409) toast(e.message || 'Pick failed', 'error');
        poll();
    }
}

document.addEventListener('keydown', (e) => {
    if (S.view !== 'draft' || e.target.closest('input, textarea, select')) return;
    const n = Number(e.key);
    if (n >= 1 && n <= (S.server?.offers?.length || 0)) chooseOffer(n - 1, S.server.round);
});

function renderStageFoot() {
    const s = S.server;
    const foot = $('#stage-foot');
    if (!foot) return;
    const started = serverNow() >= s.roundStartedAt;
    const picked = !!s.picks?.[s.round];
    const waitingOn = s.players.filter((p) => !p.pickedThisRound && !p.isYou).map((p) => p.name);
    // Only say something when it matters, and don't redraw the same text every poll.
    let text = '';
    if (started && picked && waitingOn.length) text = `Waiting for ${waitingOn.join(', ')}…`;
    else if (started && !picked && S.doubleArmed) text = S.firstChoice >= 0 ? 'Now choose your second card' : 'Choose two cards';
    if (foot.textContent !== text) foot.textContent = text;
}

function countdownLineup() {
    const s = S.server;
    return el('div', { class: 'lineup' }, s.players.map((p) => el('div', { class: `lineup-player ${p.isYou ? 'you' : ''}` },
        el('div', { class: 'lineup-art', style: { backgroundImage: `url("${p.commander?.artCrop || ''}")` } }),
        el('div', { class: 'lineup-name' }, p.isYou ? 'You' : p.name),
        el('div', { class: 'lineup-cmd muted' }, p.commander?.name || ''),
        p.theme ? el('div', { class: 'lineup-theme' }, icon('compass', 13), p.theme.name) : null,
        p.blessing ? el('div', { class: 'lineup-blessing', title: `${p.blessing.name}: offered on every card pick` },
            icon('spark', 13), p.blessing.title) : null)));
}

/** Once per draft: tell a blessed player what their Blessing does. */
function announceBlessing() {
    const b = S.server?.you?.blessing;
    const key = `edh_blessing_${S.draftId}`;
    if (!b || sessionStorage.getItem(key)) return;
    sessionStorage.setItem(key, '1');
    toast(`${b.title}! ${b.name} joins every card pick as a bonus option. Take as many as you like${b.limit ? ` (up to ${b.limit})` : ''}.`, 'gold', 7000);
}

/**
 * The timer bar runs down as one GPU animation from where it is now to empty at the deadline, instead of
 * having its transform rewritten (and the page's style recalculated) every frame. It's restarted only when
 * the deadline moves (a new round, or a server correction of more than a frame).
 */
function driveTimerBar(fill, run) {
    const prev = fill.__run;
    if (!run) {
        if (prev) { prev.anim.cancel(); fill.__run = null; }
        if (fill.style.transform !== 'scaleX(1)') fill.style.transform = 'scaleX(1)';
        return;
    }
    const endsAt = performance.now() + run.left * 1000;
    if (prev && prev.deadline === run.deadline && prev.total === run.total && Math.abs(prev.endsAt - endsAt) < 50) return;
    prev?.anim.cancel();
    fill.style.transform = 'scaleX(0)';
    const anim = fill.animate([{ transform: `scaleX(${run.left / run.total})` }, { transform: 'scaleX(0)' }],
        { duration: Math.max(1, run.left * 1000), easing: 'linear', fill: 'forwards' });
    fill.__run = { anim, deadline: run.deadline, total: run.total, endsAt };
}

function tickTimer() {
    if (S.view !== 'draft') return;
    announceBlessing();
    const s = S.server;
    const now = serverNow();
    const startIn = s.roundStartedAt - now;
    let overlay = $('#countdown');
    if (!$('.stage')) return;   // the draft view was replaced
    if (s.round === 0 && startIn > 0) {
        if (!overlay) {
            overlay = $('.stage').appendChild(el('div', { id: 'countdown', class: 'countdown' },
                el('div', { class: 'countdown-label' }, 'Draft begins in'),
                el('div', { class: 'countdown-num', id: 'countdown-num' }),
                countdownLineup(),
                el('div', { class: 'countdown-hint muted' }, `${s.settings.spellRounds} card picks + ${s.settings.landRounds} land picks · ${s.settings.pickSeconds ? `${s.settings.pickSeconds}s per pick` : 'no timer'}`)));
        }
        const n = String(Math.ceil(startIn));
        const num = $('#countdown-num');
        if (num.textContent !== n) {
            num.textContent = n;
            num.style.animation = 'none';
            void num.offsetWidth;
            num.style.animation = '';
        }
    } else if (overlay) {
        overlay.remove();
        poll();
    }
    // Reveal the next round as soon as it starts (we already have its offers if the poll beat us).
    if (startIn <= 0 && s.round !== S.renderedRound && s.offers) {
        S.renderedRound = s.round;
        renderOffers(s.offers, s.round);
        renderStageFoot();
    }
    const timed = !!s.roundSeconds;      // e.g. untimed card picks but timed land picks
    for (const node of [$('#timer'), $('#timer-text')]) if (node && node.hidden === timed) node.hidden = !timed;
    const fill = $('#timer-fill');
    if (fill && s.deadline) {
        const total = s.roundSeconds || s.settings.pickSeconds;
        const left = Math.max(0, s.deadline - now);
        driveTimerBar(fill, startIn > 0 ? null : { left, total, deadline: s.deadline });
        if (S.doubleArmed && S.firstChoice >= 0 && left < 0.8 && startIn <= 0) pickCard(S.firstChoice, s.round);
        const warn = startIn <= 0 && left <= Math.min(5, total / 2);
        const danger = startIn <= 0 && left <= 3;
        for (const node of [$('#timer'), $('#timer-text')]) {
            node.classList.toggle('warn', warn);
            node.classList.toggle('danger', danger);
        }
        // Last five seconds with nothing picked: the bar pulses red and the cards get jittery.
        const urgent = startIn <= 0 && left > 0 && left <= 5 && s.phase === 'drafting' && !s.picks?.[s.round] && S.pickingRound !== s.round;
        $('#timer')?.classList.toggle('urgent', urgent);
        $('#offers')?.classList.toggle('urgent', urgent);
        // The shake ramps up from barely there at 5 seconds to full at 2 seconds left.
        if (urgent) {
            const offers = $('#offers');
            const shake = (Math.round(0.5 * (0.15 + 0.85 * Math.min(1, Math.max(0, (5 - left) / 3))) * 20) / 20).toFixed(2);   // at most half strength
            if (offers && offers.style.getPropertyValue('--shake') !== shake) offers.style.setProperty('--shake', shake);
        }
        const text = startIn > 0 ? `${total}s` : `${Math.ceil(left)}s`;
        const tt = $('#timer-text');
        if (tt.textContent !== text) tt.textContent = text;
        const info = s.roundInfo || {};
        const label = info.kind === 'bonus' ? 'Bonus pick' : info.kind === 'land' ? `Land ${info.landNumber}/${s.settings.landRounds}` : `Pick ${info.pickNumber}/${s.settings.spellRounds}`;
        const title = `${s.picks?.[s.round] ? 'Picked' : text} · ${label} · Commander Draft`;
        if (document.title !== title) document.title = title;
    }
    requestAnimationFrame(tickTimer);
}

// ======================================================================
// ARCHETYPE PREP (Archetype Focus perk) — everyone waits together, at most 30 seconds
// ======================================================================
function mountPrep() {
    S.view = 'prep';
    hidePreview();
    setBackdrop(S.server?.you?.commander);
    document.title = 'Choose an archetype · Commander Draft';
    swapScreen(app, el('div', { class: 'prep-layout' },
        el('header', { class: 'topbar' },
            el('a', { class: 'brand', href: './', title: 'Commander Draft home' }, el('img', { src: 'images/randomizer-icon.png', alt: '' }), 'EDH Draft'),
            el('div', { class: 'round-info' }, el('span', { class: 'phase-chip build' }, 'Before the draft')),
            el('div', { class: 'timer-text', id: 'prep-timer-text', role: 'timer' }),
            el('div', { class: 'players-strip', id: 'players-strip' })),
        el('div', { class: 'timer', id: 'prep-timer' }, el('div', { class: 'timer-fill', id: 'prep-timer-fill' })),
        el('main', { class: 'prep-main', id: 'prep-main' })));
    requestAnimationFrame(tickPrep);
}

function updatePrep() {
    const s = S.server;
    renderPlayersStrip($('#players-strip'), s.players, 'prep');
    const host = $('#prep-main');
    if (!host) return;
    const me = s.you;
    const status = me.prep?.status;
    const choosing = (me.archetypes || []).length && !['done', 'declined'].includes(status);
    let mode;
    if (choosing && (status === 'building' || S.prepSending)) mode = 'loading';
    else if (choosing) mode = 'choose';
    else mode = `wait:${status || ''}`;
    const waitingOn = s.players.filter((p) => p.choosingArchetype && !['done', 'declined'].includes(p.prepStatus) && !p.isYou);
    const sig = `${mode}|${waitingOn.map((p) => p.id).join(',')}|${s.players.map((p) => p.theme?.slug || p.prepStatus || '').join(',')}`;
    if (host.dataset.sig === sig) return;
    host.dataset.sig = sig;

    if (mode === 'choose') {
        const top = Math.max(...me.archetypes.map((a) => a.count || 1));
        const rounds = me.effects?.archetypeRounds || 10;
        host.replaceChildren(
            el('header', { class: 'flow-head' },
                el('div', { class: 'eyebrow' }, icon('compass', 14), 'Archetype Focus'),
                el('h1', {}, 'Choose an archetype'),
                el('p', { class: 'muted' }, `Your first ${rounds} picks come from ${me.commander.name.split(',')[0]} decks built around it, and your deck targets follow its average deck. Everyone starts drafting together once you choose.`)),
            el('div', { class: 'arch-grid' }, me.archetypes.map((a, i) => el('button', {
                class: 'arch-card', type: 'button', style: { animationDelay: `${i * 60}ms` }, 'data-slug': a.slug,
                'aria-label': `${a.name}, ${a.count.toLocaleString()} decks`, onclick: () => choosePrep(a.slug),
            },
            el('span', { class: 'arch-name' }, a.name),
            el('span', { class: 'arch-count muted' }, `${a.count.toLocaleString()} decks`),
            el('span', { class: 'arch-bar', 'aria-hidden': 'true' }, el('span', { style: { width: `${Math.max(6, (a.count / top) * 100)}%` } }))))),
            el('button', { class: 'btn btn-quiet', id: 'decline-archetype', type: 'button', onclick: () => choosePrep(null) },
                'No thanks, draft from my whole commander pool'));
        return;
    }
    if (mode === 'loading') {
        const name = me.prep?.name || '';
        host.replaceChildren(el('div', { class: 'center-screen' }, el('div', { class: 'spinner' }),
            el('p', {}, name ? `Loading ${name} cards from EDHREC…` : 'Loading your archetype…')));
        return;
    }
    const mine = status === 'done' ? `You're drafting ${me.prep?.name || 'your archetype'}.` : status === 'declined' ? 'You\'ll draft from your whole commander pool.' : '';
    host.replaceChildren(el('div', { class: 'center-screen prep-wait' },
        el('h1', {}, waitingOn.length ? 'Waiting for the table' : 'Starting the draft…'),
        mine ? el('p', {}, mine) : null,
        waitingOn.length ? el('p', { class: 'muted' }, `${waitingOn.map((p) => p.name).join(', ')} ${waitingOn.length === 1 ? 'is' : 'are'} choosing an archetype (Archetype Focus perk). Everyone starts together.`) : null,
        waitingOn.length ? el('div', { class: 'arch-watch' }, waitingOn.map(archetypeWatch)) : null,
        countdownLineup()));
}

/** While you wait: the commander another player is building and the archetypes they're choosing between. */
function archetypeWatch(p) {
    const options = p.archetypeOptions || [];
    const top = Math.max(1, ...options.map((a) => a.count || 1));
    return el('section', { class: 'arch-watch-card' },
        el('div', { class: 'arch-watch-head' },
            p.commander?.artCrop ? el('span', { class: 'arch-watch-art', style: { backgroundImage: `url("${p.commander.artCrop}")` } }) : null,
            el('div', {}, el('strong', {}, p.name), el('span', { class: 'muted small' }, p.commander?.name || ''))),
        el('ol', { class: 'arch-watch-list' }, options.map((a, i) => el('li', { style: { animationDelay: `${i * 80}ms` } },
            el('span', { class: 'arch-name' }, a.name),
            el('span', { class: 'arch-count muted' }, `${(a.count || 0).toLocaleString()} decks`),
            el('span', { class: 'arch-bar', 'aria-hidden': 'true' }, el('span', { style: { width: `${Math.max(6, ((a.count || 0) / top) * 100)}%` } }))))));
}

async function choosePrep(slug) {
    if (S.prepSending) return;
    S.prepSending = true;
    updatePrep();
    try {
        const res = await draftApi.prep(S.draftId, S.playerId, slug);
        S.prepSending = false;
        applyState(res);
    } catch (e) {
        S.prepSending = false;
        toast(e.message || 'Could not load that archetype', 'error', 5000);
        $('#prep-main').dataset.sig = '';
        poll();
    }
}

function tickPrep() {
    if (S.view !== 'prep') return;
    const s = S.server;
    const left = Math.max(0, (s.prepDeadline || 0) - serverNow());
    const fill = $('#prep-timer-fill');
    if (fill) driveTimerBar(fill, { left, total: PREP_SECONDS, deadline: s.prepDeadline });
    const tt = $('#prep-timer-text');
    const text = `${Math.ceil(left)}s`;
    if (tt && tt.textContent !== text) tt.textContent = text;
    for (const node of [$('#prep-timer'), tt]) {
        node?.classList.toggle('warn', left <= 10);
        node?.classList.toggle('danger', left <= 5);
    }
    requestAnimationFrame(tickPrep);
}

// ---------- sidebar (current pool) ----------
/** Card types vs. the commander's average deck. A gentle nudge, never a must. */
function typesPanel(pool) {
    const weights = S.server?.you?.targets?.typeWeights;
    if (!weights) return null;
    // Targets are for the finished deck (deck size minus its lands), not scaled to the picks so far.
    const deckSize = S.server?.settings?.deckSize || 60;
    const lands = S.server?.you?.targets?.recommendedLands || Math.round(deckSize * 0.4);
    const rows = typeStatus(pool, weights, Math.max(0, deckSize - lands));
    return el('section', { class: 'types-panel' },
        el('div', { class: 'panel-title' }, 'Card types',
            el('span', { class: 'info-dot', 'data-tip': `How your spells split by type, against a typical ${deckSize}-card deck for your commander. Only a rough guide: you get a gentle note when a type is far off for this point in the draft.` }, 'i')),
        rows.map((t) => {
            const goal = `about ${Math.round(t.target)} in a ${deckSize}-card deck`;
            const tip = t.status === 'low' ? `Not many ${t.plural} so far (${t.have}; ${goal}). Maybe pick a few more.`
                : t.status === 'high' ? `Lots of ${t.plural} already (${t.have}; ${goal}).`
                    : `${t.have} ${t.plural}; ${goal} (${Math.round(t.share * 100)}% of the spells).`;
            return el('div', { class: `type-row type-${t.status}`, 'data-tip': tip, tabindex: '0', 'data-key': `type:${t.type}`, 'data-type': t.type },
                el('span', { class: 'type-name' }, t.type),
                el('span', { class: 'type-count' }, el('strong', {}, String(t.have)), ` / ~${Math.round(t.target)}`),
                el('div', { class: 'ess-bar', 'aria-hidden': 'true' }, el('div', { style: { '--f': String(Math.min(100, t.target ? (t.have / t.target) * 100 : 0) / 100) } })));
        }));
}

function renderSidebar(flashNewest = false) {
    const side = $('#sidebar');
    if (!side) return;
    renderBoard();
    const s = S.server;
    const pool = currentPool();
    side.dataset.count = `${pool.length}|${landMode(s)}`;
    const spells = pool.filter((c) => !isLand(c));
    const lands = pool.filter(isLand);
    const newest = pool.reduce((m, c) => (c.round > (m?.round ?? -1) ? c : m), null);
    const progress = spellProgress();

    morphChildren(side, [
        commanderHeader(s.you.commander, s.you.theme ? el('span', { class: 'tag tag-gold cmd-theme' }, icon('compass', 13), s.you.theme.name) : null),
        ...(!hintsOn() ? [] : landMode(s) ? [manaPanel(pool), curvePanel(pool, progress)] : [essentialsPanel(pool, progress), curvePanel(pool, progress), typesPanel(pool)]).filter(Boolean),
        el('div', { class: 'side-list' }, groupByType(pool).map(([type, cards]) => el('section', { class: 'side-group', 'data-key': type },
            el('h3', {}, `${type}`, el('span', { class: 'count' }, String(cards.length))),
            cards.map((c) => {
                const row = el('div', { class: `side-row ${flashNewest && c === newest ? 'flash' : ''}`, 'data-key': `r${c.round}` },
                    el('span', { class: 'row-name' }, c.name),
                    c.autoPicked ? el('span', { class: 'auto-tag', title: 'Picked automatically when time ran out' }, 'auto') : null,
                    c.bonus ? el('span', { class: 'auto-tag bonus-tag', title: 'Second card from a Double Pick' }, '×2') : null,
                    el('span', { class: 'row-cost', html: manaCostHtml(c.manaCost, 13) }));
                attachPreview(row, c);
                return row;
            })))),
        ...(pool.length ? [] : [el('p', { class: 'muted side-empty' }, 'Your picks will appear here.')]),
        s.settings.adaptive !== false ? el('p', { class: 'attribution muted' }, 'Offers adapt to your picks using ',
            el('a', { href: 'https://recommander.cards', target: '_blank', rel: 'noopener' }, 'Recommander'), ' and ',
            el('a', { href: 'https://edhrec.com', target: '_blank', rel: 'noopener' }, 'EDHREC'), ' data.') : null,
    ].filter(Boolean));
}

// ======================================================================
// BUILD VIEW (timed)
// ======================================================================
/** Command Tower: automatic in 2+ color decks, optional in mono-color, impossible in colorless. */
const towerCard = () => S.server?.you?.commandTower || null;
const towerDefault = () => !!towerCard() && identityColors().filter((c) => c !== 'C').length >= 2;

function initBuildState() {
    const s = S.server;
    const pool = currentPool();
    const prev = s.deck;
    const saved = s.savedBuild;
    if (prev) {
        S.build = { cut: new Set(prev.cut.map((c) => c.round)), basics: { ...prev.basics },
            tower: prev.cards.some((c) => c.name === 'Command Tower') };
    } else if (saved) {
        // Restore an autosave (page reload, crash, switched device).
        const keep = new Set(saved.keepRounds);
        S.build = { cut: new Set(pool.filter((c) => !keep.has(c.round)).map((c) => c.round)), basics: { ...saved.basics },
            tower: saved.commandTower ?? towerDefault() };
    } else {
        const tower = towerDefault();
        const spells = pool.filter((c) => !isLand(c));
        const nonbasics = [...pool.filter(isLand), ...(tower ? [towerCard()] : [])];
        const basics = recommendBasics({ commander: s.you.commander, spells, nonbasicLands: nonbasics, deckSize: s.settings.deckSize }).basics;
        S.build = { cut: new Set(), basics, tower };
    }
}

function buildNumbers() {
    const s = S.server;
    const pool = currentPool();
    const conspiracies = pool.filter(isConspiracy);                 // command zone: not part of the deck size
    const keptAll = pool.filter((c) => !S.build.cut.has(c.round));
    const kept = keptAll.filter((c) => !isConspiracy(c));
    const keptSpells = kept.filter((c) => !isLand(c));
    const tower = S.build.tower && towerCard() ? towerCard() : null;
    const keptLands = [...kept.filter(isLand), ...(tower ? [tower] : [])];   // nonbasic lands, tower included
    const basicsCount = Object.values(S.build.basics).reduce((a, b) => a + (b || 0), 0);
    const total = 1 + kept.length + (tower ? 1 : 0) + basicsCount;
    const rec = recommendedLandCount(keptSpells, s.settings.deckSize);
    const mdfcLands = keptSpells.filter(isMdfcLand).length;          // spell // land cards count as lands
    return { pool, kept, keptAll, keptSpells, keptLands, basicsCount, total, diff: total - s.settings.deckSize, rec,
        landsTotal: keptLands.length + basicsCount + mdfcLands, mdfcLands, tower, conspiracies };
}

function identityColors() {
    const ci = COLORS.filter((c) => (S.server.you.commander.colorIdentity || []).includes(c));
    return ci.length ? ci : ['C'];
}

const buildLocked = () => {
    const d = S.server?.buildDeadline;
    return !!d && serverNow() > d;
};

function mountBuild() {
    S.view = 'build';
    setBackdrop(S.server?.you?.commander);
    closeDrawer();
    document.title = 'Deck building · Commander Draft';
    hidePreview();
    if (!S.build) initBuildState();
    S.build.why ??= new Map();       // round -> why the advisor cut it
    const s = S.server;
    swapScreen(app, el('div', { class: 'build-layout' },
        el('header', { class: 'topbar' },
            el('a', { class: 'brand', href: './', title: 'Commander Draft home' }, el('img', { src: 'images/randomizer-icon.png', alt: '' }), 'EDH Draft'),
            el('div', { class: 'round-info' }, el('span', { class: 'phase-chip build' }, 'Deck building'),
                el('span', { class: 'muted' }, ` Aim for ${s.settings.deckSize} cards`)),
            el('div', { class: 'timer-text', id: 'build-timer-text', hidden: !s.buildDeadline, role: 'timer' }),
            el('div', { class: 'players-strip', id: 'players-strip' })),
        el('div', { class: 'timer', id: 'build-timer', hidden: !s.buildDeadline }, el('div', { class: 'timer-fill', id: 'build-timer-fill' })),
        el('main', { class: 'build-main' },
            el('section', { class: 'build-pool' },
                el('div', { class: 'build-toolbar' },
                    el('div', { class: 'build-help' }, el('strong', {}, 'Click a card to cut it.'),
                        el('span', { class: 'muted' }, s.buildDeadline ? ' When time runs out, your deck is finished from whatever you have here.' : ' Cut cards go to your sideboard.')),
                    el('div', { class: 'toolbar-actions' },
                        el('div', { class: 'view-toggle build-view-toggle', role: 'group', 'aria-label': 'Sort cards by' },
                            el('button', { class: 'btn', type: 'button', 'data-view': 'curve', onclick: () => { localStorage.setItem(BUILD_VIEW_KEY, 'curve'); renderBuildGroups(); } }, 'By mana value'),
                            el('button', { class: 'btn', type: 'button', 'data-view': 'type', onclick: () => { localStorage.setItem(BUILD_VIEW_KEY, 'type'); renderBuildGroups(); } }, 'By type')),
                        el('button', { class: 'btn', id: 'suggest-cuts', type: 'button', onclick: applySuggestedCuts, title: 'Cut the weakest fits: expensive, narrow and hard-to-cast cards go first, win conditions stay. Hover a card to see why.' }, icon('scissors', 15), el('span', {}, 'Suggest cuts')),
                        el('button', { class: 'btn', type: 'button', onclick: () => { S.build.cut.clear(); S.build.why.clear(); changed(); } }, 'Keep all'))),
                el('div', { id: 'build-groups' })),
            el('aside', { class: 'build-side', id: 'build-side' }))));
    changed();
    updateBuildPlayers();
    requestAnimationFrame(tickBuildTimer);
}

function updateBuildPlayers() {
    if (S.view === 'build') renderPlayersStrip($('#players-strip'), S.server.players, 'build');
}

/** Re-render and autosave after every change to the build. */
function changed() {
    renderBuildGroups();
    renderBuildSide();
    clearTimeout(S.saveTimer);
    S.saveTimer = setTimeout(saveBuild, 350);
}

async function saveBuild() {
    if (S.view !== 'build' || buildLocked()) return;
    const n = buildNumbers();
    const payload = { keepRounds: n.keptAll.map((c) => c.round), basics: S.build.basics, commandTower: !!S.build.tower };
    const key = JSON.stringify(payload);
    if (key === S.lastSaved) return;
    try {
        await draftApi.saveBuild(S.draftId, S.playerId, payload.keepRounds, payload.basics, payload.commandTower);
        S.lastSaved = key;
    } catch {
        S.saveTimer = setTimeout(saveBuild, 1500);   // retry quietly
    }
}

function tickBuildTimer() {
    if (S.view !== 'build') return;
    const s = S.server;
    if (s.buildDeadline) {
        const total = s.settings.buildSeconds || 60;
        const left = Math.max(0, s.buildDeadline - serverNow());
        driveTimerBar($('#build-timer-fill'), { left, total, deadline: s.buildDeadline });
        const secs = Math.ceil(left);
        const text = left > 0 ? `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, '0')}` : 'Time!';
        const tt = $('#build-timer-text');
        if (tt.textContent !== text) tt.textContent = text;
        for (const node of [$('#build-timer'), tt]) {
            node.classList.toggle('warn', left <= 15);
            node.classList.toggle('danger', left <= 5);
        }
        document.title = `${text} · Deck building · Commander Draft`;
        if (left <= 0 && !$('.build-layout').classList.contains('locked')) {
            $('.build-layout').classList.add('locked');
            clearTimeout(S.saveTimer);
            toast('Time\'s up! Finishing your deck…', 'warn');
        } else if (left <= 1.2 && left > 0) {
            saveBuild();   // last-moment save so the server uses the latest edits
        }
    }
    requestAnimationFrame(tickBuildTimer);
}

const BUILD_VIEW_KEY = 'edh_build_view';    // 'curve' (default) or 'type'
const buildView = () => (localStorage.getItem(BUILD_VIEW_KEY) === 'type' ? 'type' : 'curve');

function groupByManaValue(cards) {
    const spells = cards.filter((c) => !isLand(c));
    const buckets = new Map();
    for (const c of spells.sort((a, b) => (a.cmc - b.cmc) || a.name.localeCompare(b.name))) {
        const key = /\{X\}/i.test(c.manaCost || '') ? 'X spells' : `${Math.min(7, Math.floor(c.cmc || 0)) === 7 ? '7+' : Math.floor(c.cmc || 0)} mana`;
        if (!buckets.has(key)) buckets.set(key, []);
        buckets.get(key).push(c);
    }
    const order = [...buckets.keys()].sort((a, b) => (a === 'X spells') - (b === 'X spells') || parseInt(a, 10) - parseInt(b, 10));
    const groups = order.map((k) => [k, buckets.get(k)]);
    const lands = cards.filter(isLand);
    if (lands.length) groups.push(['Lands', lands]);
    return groups;
}

function renderBuildGroups() {
    const host = $('#build-groups');
    const pool = currentPool();
    const deckCards = pool.filter((c) => !isConspiracy(c));
    const groups = buildView() === 'type' ? groupByType(deckCards) : groupByManaValue(deckCards);
    // Over the target size: mark what the advisor would cut. Cut cards keep the reasons they were cut for.
    const n = buildNumbers();
    const live = n.diff > 0 ? new Map(cutPlan(n).map((c) => [c.round, c.reasons])) : new Map();
    const suggest = $('#suggest-cuts');
    if (suggest) {
        suggest.classList.toggle('btn-gold', n.diff > 0);
        suggest.classList.toggle('attention', n.diff > 0);
        suggest.lastElementChild.textContent = n.diff > 0 ? `Suggest ${plural(n.diff, 'cut')}` : 'Suggest cuts';
    }
    $$('.build-view-toggle .btn').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.view === buildView())));
    const zone = pool.filter(isConspiracy);
    if (zone.length) groups.push(['Command zone · not counted', zone]);
    host.replaceChildren(...groups.map(([type, cards]) => {
        const keptN = cards.filter((c) => !S.build.cut.has(c.round)).length;
        return el('section', { class: 'pool-group' },
            colHead(type, cards.length === keptN ? String(cards.length) : `${keptN} / ${cards.length}`),
            el('div', { class: 'pool-grid' }, stackCopies(cards).map((c) => {
                if (c.copies) return copiesTile(c);
                const cut = S.build.cut.has(c.round);
                const why = cut ? S.build.why.get(c.round) : live.get(c.round);
                const note = why ? { title: cut ? 'Why it was cut' : 'Suggested cut', lines: why } : null;
                const tile = el('button', {
                    class: `pool-card ${cut ? 'is-cut' : ''}`, type: 'button', 'aria-pressed': String(cut),
                    'aria-label': `${cut ? 'Restore' : 'Cut'} ${c.name}${why ? `. ${note.title}: ${why.join(' ')}` : ''}`,
                    onclick: () => { if (buildLocked()) return; if (S.build.cut.has(c.round)) S.build.cut.delete(c.round); else S.build.cut.add(c.round); changed(); },
                }, el('img', { src: c.image, alt: c.name, loading: 'lazy', draggable: 'false' }),
                cut ? el('span', { class: 'cut-tag' }, icon('scissors', 12), 'Cut') : null,
                c.autoPicked ? el('span', { class: 'auto-tag corner' }, 'auto') : null,
                // Phones (no hover): the dot on a suggested cut shows why (a tap on the card itself restores it).
                why && cut ? el('span', { class: 'why-dot', 'aria-hidden': 'true',
                    onclick: (e) => { e.stopPropagation(); showCardPopup(c, note); } }, '?') : null);
                attachPreview(tile, c, { tap: false, note });
                return tile;
            })));
    }));
}

/** Drafted copies of a Blessing card (Relentless Rats) share one tile. */
function stackCopies(cards) {
    const out = [];
    const stacks = new Map();
    for (const c of cards) {
        if (c.anyNumber == null) { out.push(c); continue; }
        let st = stacks.get(c.name);
        if (!st) { st = { ...c, copies: [] }; stacks.set(c.name, st); out.push(st); }
        st.copies.push(c);
    }
    return out.map((c) => (c.copies?.length === 1 ? c.copies[0] : c));
}

/** One tile for every drafted copy of a card: - cuts a copy, + puts one back, a tap cuts or restores them all. */
function copiesTile(stack) {
    const rounds = stack.copies.map((c) => c.round);
    const kept = rounds.filter((r) => !S.build.cut.has(r));
    const allCut = !kept.length;
    const step = (e, more) => {
        e.stopPropagation();
        if (e.type === 'keydown') {
            if (e.key !== 'Enter' && e.key !== ' ') return;
            e.preventDefault();
        }
        if (buildLocked()) return;
        if (more) { const r = rounds.find((x) => S.build.cut.has(x)); if (r != null) S.build.cut.delete(r); }
        else if (kept.length) S.build.cut.add(kept[kept.length - 1]);
        changed();
    };
    const tile = el('button', {
        class: `pool-card ${allCut ? 'is-cut' : ''}`, type: 'button', 'aria-pressed': String(allCut),
        'aria-label': `${stack.name}: ${kept.length} of ${rounds.length} copies in the deck. ${allCut ? 'Restore' : 'Cut'} them all`,
        onclick: () => {
            if (buildLocked()) return;
            for (const r of rounds) { if (allCut) S.build.cut.delete(r); else S.build.cut.add(r); }
            changed();
        },
    }, el('img', { src: stack.image, alt: stack.name, loading: 'lazy', draggable: 'false' }),
    allCut ? el('span', { class: 'cut-tag' }, icon('scissors', 12), 'Cut') : null,
    el('span', { class: 'copy-stepper', title: `${rounds.length} drafted` },
        el('span', { class: 'copy-btn', role: 'button', tabindex: '0', 'aria-label': `Cut one ${stack.name}`, 'aria-disabled': String(!kept.length),
            onclick: (e) => step(e, false), onkeydown: (e) => step(e, false) }, '−'),
        el('span', { class: 'copy-count' }, kept.length === rounds.length ? `×${kept.length}` : `×${kept.length}/${rounds.length}`),
        el('span', { class: 'copy-btn', role: 'button', tabindex: '0', 'aria-label': `Put back one ${stack.name}`,
            'aria-disabled': String(kept.length >= rounds.length), onclick: (e) => step(e, true), onkeydown: (e) => step(e, true) }, '+')));
    attachPreview(tile, stack, { tap: false });
    return tile;
}

function renderBuildSide() {
    const s = S.server;
    const n = buildNumbers();
    const deckSize = s.settings.deckSize;
    let statusText;
    let statusClass;
    if (n.diff > 0) {
        statusText = `${plural(n.diff, 'card')} over ${deckSize}. Cutting to ${deckSize} is recommended, but you can finish bigger.`;
        statusClass = 'over';
    } else if (n.diff < 0) { statusText = `Add ${-n.diff} more (restore cards or add basics)`; statusClass = 'under'; }
    else { statusText = 'Your deck is ready'; statusClass = 'ready'; }

    const colors = identityColors();
    const rec = recommendBasics({ commander: s.you.commander, spells: n.keptSpells, nonbasicLands: n.keptLands, deckSize });
    const basicsRows = colors.map((c) => el('div', { class: 'basic-row' },
        el('img', { class: 'mana', src: manaSymbolUrl(c), alt: '', width: 20, height: 20 }),
        el('span', { class: 'basic-name' }, BASIC_FOR_COLOR[c]),
        stepper(S.build.basics[c] || 0, (v) => { S.build.basics[c] = v; changed(); }, `${BASIC_FOR_COLOR[c]} count`)));

    const pipTotal = Object.values(rec.pips || {}).reduce((a, b) => a + b, 0) || 1;
    const sourceBars = colors.length > 1 ? el('div', { class: 'color-bars' }, el('div', { class: 'mini-title' }, 'Color needs vs. your lands'),
        colors.map((c) => {
            const need = (rec.pips?.[c] || 0) / pipTotal;
            const have = n.landsTotal ? ((S.build.basics[c] || 0) + (rec.sources?.[c] || 0)) / n.landsTotal : 0;
            return el('div', { class: 'color-bar-row', title: `${COLOR_NAMES[c]}: ${Math.round(need * 100)}% of your colored mana symbols, ${Math.round(have * 100)}% of your lands make it` },
                el('img', { class: 'mana', src: manaSymbolUrl(c), alt: COLOR_NAMES[c], width: 14, height: 14 }),
                el('div', { class: 'bar-track' },
                    el('div', { class: `bar-need c-${c}`, style: { width: `${Math.round(need * 100)}%` } }),
                    el('div', { class: 'bar-have', style: { left: `${Math.min(100, Math.round(have * 100))}%` } })));
        })) : null;

    morphChildren($('#build-side'), [
        commanderHeader(s.you.commander),
        el('div', { class: `deck-counter ${statusClass}` },
            el('div', { class: 'counter-num' }, String(n.total), el('span', {}, ` / ${deckSize}`)),
            el('div', { class: 'counter-text' }, statusText),
            el('div', { class: 'counter-breakdown muted' },
                `1 commander · ${plural(n.keptSpells.length, 'spell')} · ${plural(n.keptLands.length, 'nonbasic land')} · ${plural(n.basicsCount, 'basic')}`,
                n.conspiracies.length ? ` (+ ${plural(n.conspiracies.length, 'Conspiracy', )} in the command zone)` : '')),
        ...[essentialsPanel(n.kept, 1)].filter(Boolean).map((p) => el('div', { class: 'panel' }, p)),
        el('div', { class: 'panel' },
            el('div', { class: 'panel-title' }, 'Mana base'),
            el('div', { class: 'land-target' },
                el('div', {}, el('div', { class: 'big' }, String(n.landsTotal)), el('div', { class: 'muted small' }, 'total lands')),
                el('div', { class: 'land-rec' },
                    el('div', {}, 'Recommended: ', el('strong', {}, String(n.rec.lands))),
                    el('div', { class: 'muted small' }, `Avg mana value ${n.rec.avgManaValue.toFixed(2)} · ${n.rec.rampCount} Early Ramp`)),
                stepper(n.landsTotal, (v) => setLandTarget(v), 'Total lands', n.keptLands.length + n.mdfcLands)),
            towerCard() ? el('label', { class: 'tower-row', title: 'Command Tower taps for any color in your commander\'s identity. It counts as one of your lands.' },
                el('input', { type: 'checkbox', checked: !!S.build.tower, onchange: (e) => toggleTower(e.target.checked) }),
                el('span', {}, 'Command Tower'),
                el('span', { class: 'muted small' }, towerDefault() ? 'auto-included for 2+ colors' : 'optional')) : null,
            el('div', { class: 'basics' }, basicsRows),
            el('button', { class: 'btn btn-wide', type: 'button', onclick: () => setLandTarget(n.rec.lands) }, `Use recommended (${n.rec.lands} lands)`),
            sourceBars),
        el('div', { class: 'panel' }, curvePanel(n.kept, 1),
            el('div', { class: 'type-line muted small' }, Object.entries(typeCounts(n.kept)).map(([t, c]) => `${c} ${t}`).join(' · '))),
        el('div', { class: 'finish-row' },
            el('button', { class: 'btn btn-quiet', type: 'button', onclick: autoFit, title: 'Use recommended lands and cut the weakest cards' }, 'Auto-build'),
            el('button', { class: 'btn btn-gold btn-big', type: 'button', disabled: n.diff < 0, onclick: finishDeck },
                n.diff === 0 ? 'Finish deck' : n.diff > 0 ? `Finish with ${n.total} cards` : `${n.total} / ${deckSize}`))]);
}

function stepper(value, onChange, label, min = 0) {
    const guard = (v) => { if (!buildLocked()) onChange(v); };
    const input = el('input', { type: 'number', min, max: 99, value, 'aria-label': label, inputmode: 'numeric',
        onchange: (e) => guard(Math.max(min, Math.min(99, parseInt(e.target.value, 10) || 0))) });
    return el('div', { class: 'stepper' },
        el('button', { type: 'button', 'aria-label': `Decrease ${label}`, onclick: () => guard(Math.max(min, value - 1)) }, '−'),
        input,
        el('button', { type: 'button', 'aria-label': `Increase ${label}`, onclick: () => guard(Math.min(99, value + 1)) }, '+'));
}

/** Add or remove Command Tower; one basic makes room for it (or fills its slot) so the size stays put. */
function toggleTower(on) {
    if (buildLocked() || !towerCard() || !!S.build.tower === on) return;
    S.build.tower = on;
    const colors = Object.keys(S.build.basics).filter((c) => S.build.basics[c] > 0);
    if (on && colors.length) {
        const biggest = colors.reduce((a, b) => (S.build.basics[a] >= S.build.basics[b] ? a : b));
        S.build.basics[biggest] -= 1;
    } else if (!on) {
        const main = identityColors()[0];
        S.build.basics[main] = (S.build.basics[main] || 0) + 1;
    }
    changed();
}

/** Set the total land count; basics get re-split by color. */
function setLandTarget(totalLands) {
    if (buildLocked()) return;
    const s = S.server;
    const n = buildNumbers();
    S.build.basics = recommendBasics({ commander: s.you.commander, spells: n.keptSpells, nonbasicLands: n.keptLands,
        deckSize: s.settings.deckSize, targetLands: Math.max(n.keptLands.length, totalLands) }).basics;
    changed();
}

/** The cut advisor's plan for the kept cards: [{ round, name, reasons }]. */
function cutPlan(n = buildNumbers()) {
    const s = S.server;
    return planCuts({ spells: n.keptSpells, nonbasicLands: n.keptLands, basicsCount: n.basicsCount,
        deckSize: s.settings.deckSize, targets: s.you.targets, commander: s.you.commander }).cuts;
}

function applyCuts(cuts) {
    for (const c of cuts) { S.build.cut.add(c.round); S.build.why.set(c.round, c.reasons); }
}

function applySuggestedCuts() {
    if (buildLocked()) return;
    const n = buildNumbers();
    const cuts = cutPlan(n);
    if (!cuts.length) { toast(n.diff < 0 ? 'You need more cards, not fewer.' : 'Nothing to cut: you are at the target size.'); return; }
    applyCuts(cuts);
    const how = matchMedia('(hover: none)').matches ? 'Tap the ? on a card' : 'Hover a card';
    toast(`Suggested ${plural(cuts.length, 'cut')}. ${how} to see why; click any card to swap.`);
    changed();
}

function autoFit() {
    if (buildLocked()) return;
    const s = S.server;
    S.build.cut.clear();
    S.build.why.clear();
    let n = buildNumbers();
    S.build.basics = recommendBasics({ commander: s.you.commander, spells: n.keptSpells, nonbasicLands: n.keptLands,
        deckSize: s.settings.deckSize, targetLands: Math.max(n.keptLands.length, n.rec.lands) }).basics;
    n = buildNumbers();
    if (n.diff > 0) {
        applyCuts(cutPlan(n));
    } else if (n.diff < 0) {
        // Not enough spells: fill the gap with basics in the same color ratio.
        S.build.basics = recommendBasics({ commander: s.you.commander, spells: n.keptSpells, nonbasicLands: n.keptLands,
            deckSize: s.settings.deckSize, targetLands: n.landsTotal - n.diff }).basics;
    }
    changed();
}

async function finishDeck() {
    const n = buildNumbers();
    if (n.diff < 0) return;
    const deckSize = S.server.settings.deckSize;
    if (n.diff > 0 && !confirm(`Finish with ${n.total} cards instead of ${deckSize}?\n\n`
        + `${deckSize} cards is optimal: a smaller deck draws your best cards more often, so cutting is strongly encouraged. `
        + 'A bigger deck mostly makes sense for self-mill decks that could mill themselves out.\n\n'
        + `A deck this big wants about ${n.rec.landsIfKeptAll} lands (you have ${n.landsTotal}).`)) return;
    const btn = $('.finish-row .btn-gold');
    btn.disabled = true;
    btn.textContent = 'Saving…';
    try {
        const keep = n.keptAll.map((c) => c.round);
        const deck = await draftApi.finalize(S.draftId, S.playerId, keep, S.build.basics, !!S.build.tower);
        S.server.deck = deck;
        S.editing = false;
        toast(deck.autoBuilt ? 'Time ran out: your deck was finished automatically.' : 'Deck saved!', deck.autoBuilt ? 'warn' : 'gold');
        if (!deck.autoBuilt) confetti(innerWidth / 2, innerHeight / 3, 80);
        S.revealDeck = !deck.autoBuilt;
        mountDone();
        poll();
    } catch (e) {
        toast(e.message, 'error', 5000);
        btn.disabled = false;
        btn.textContent = 'Finish deck';
    }
}

// ======================================================================
// DONE VIEW
// ======================================================================
function mountDone() {
    S.view = 'done';
    setBackdrop(S.server?.you?.commander);
    closeDrawer();
    hidePreview();
    const s = S.server;
    const deck = s.deck;
    if (!deck) { mountBuild(); return; }
    document.title = `${s.you.commander.name} · Commander Draft`;
    const shareUrl = new URL('deck.html', location.href);
    shareUrl.search = `?code=${deck.code}`;
    const canEdit = s.phase === 'building' && !deck.autoBuilt && !buildLocked();
    swapScreen(app, el('div', { class: 'done-layout' },
        el('header', { class: 'topbar' },
            el('a', { class: 'brand', href: './', title: 'Commander Draft home' }, el('img', { src: 'images/randomizer-icon.png', alt: '' }), 'EDH Draft'),
            el('div', { class: 'round-info' }, el('span', { class: 'phase-chip ready' }, 'Deck complete')),
            el('div', { class: 'players-strip', id: 'players-strip' }),
            accountSlot(),
            el('a', { class: 'btn', href: './' }, 'New game')),
        deck.autoBuilt ? el('div', { class: 'notice' }, 'Time ran out during deck building, so your deck was finished automatically from your last changes.') : null,
        el('div', { id: 'deck-view' }),
        el('section', { class: 'others', id: 'others' })));
    renderDeckView($('#deck-view'), deck, {
        shareUrl: shareUrl.toString(),
        reveal: S.revealDeck ? deckSummary(deck) : null,
        onEdit: canEdit ? () => { S.editing = true; S.build = null; initBuildState(); mountBuild(); } : null,
    });
    S.revealDeck = false;
    updateDonePlayers();
}

/** The stamp that lands on a freshly finished deck: each essential met (or how far off), and the curve. */
function deckSummary(deck) {
    const cards = deck.cards || [];
    const rows = S.server?.you?.targets ? essentialStatus(cards, S.server.you.targets, 1).filter((r) => !r.hidden && r.target) : [];
    return [
        ...rows.map((r) => ({ label: r.label, ok: r.status === 'met' || r.status === 'plenty', text: `${r.have}/${r.target}` })),
        { label: 'Curve', text: averageManaValue(cards.filter((c) => !isLand(c))).toFixed(1) },
    ];
}

function updateDonePlayers() {
    const s = S.server;
    renderPlayersStrip($('#players-strip'), s.players, 'build');
    const others = s.players.filter((p) => !p.isYou);
    const host = $('#others');
    if (!host || !others.length) return;
    host.replaceChildren(el('h2', {}, 'Other players'), el('div', { class: 'others-grid' }, others.map((p) => {
        const link = p.deckCode ? new URL(`deck.html?code=${p.deckCode}`, location.href).toString() : null;
        return el(link ? 'a' : 'div', { class: `other-card ${p.finalized ? '' : 'pending'}`, href: link, target: link ? '_blank' : null },
            el('div', { class: 'other-art', style: { backgroundImage: `url("${p.commander?.artCrop || ''}")` } }),
            el('div', { class: 'other-text' }, el('strong', {}, p.name), el('span', {}, p.commander?.name || ''),
                el('span', { class: 'muted small' }, p.finalized ? 'View deck →' : 'Still building…')));
    })));
}

// Expose for debugging and browser tests.
window.__draft = S;

// Playtest flags (press D): what the player saw this round, for the flag's snapshot.
initDebugFlags(() => {
    const s = S.server || {};
    const offers = S.view === 'draft' ? (S.offers.get(s.round) || s.offers || []) : [];
    return {
        draftId: S.draftId, playerId: S.playerId, view: S.view, round: s.round,
        special: s.roundInfo?.special?.key || (s.roundKind === 'land' ? 'land' : null),
        specialName: s.roundInfo?.special?.name || (s.roundKind === 'land' ? 'Land pick' : null),
        offers: offers.map((c) => c.name), selected: S.selectedIndex, tip: S.lastTip,
    };
});
