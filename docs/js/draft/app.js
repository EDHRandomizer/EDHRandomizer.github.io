// Arena draft page controller: setup -> synced draft rounds -> deck building -> finished deck.
import { draftApi } from './api.js';
import {
    BASIC_FOR_COLOR, COLOR_NAMES, COLORS, averageManaValue, deckListText, groupByType, isLand, manaCurve,
    recommendBasics, recommendedLandCount, suggestCuts, typeCounts,
} from './deckMath.js';
import {
    $, attachPreview, colorPipsHtml, copyText, curveChart, el, escapeHtml, formatPrice, hidePreview,
    manaCostHtml, manaSymbolUrl, toast,
} from './ui.js';
import { renderDeckView } from './deckView.js';
import { renderSetup } from './setup.js';

const app = $('#app');
const params = new URLSearchParams(location.search);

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
    editing: false,
};

// ---------- boot ----------
if (!S.draftId) {
    renderSetup(app, async ({ playerName, commander, settings }) => {
        const res = await draftApi.startSolo(playerName, commander, settings);
        const url = new URL(location.href);
        url.search = `?draft=${res.draftId}&player=${res.playerId}`;
        localStorage.setItem(`edh_draft_${res.draftId}`, res.playerId);
        location.assign(url.toString());
    });
} else {
    if (!S.playerId) S.playerId = localStorage.getItem(`edh_draft_${S.draftId}`) || '';
    else localStorage.setItem(`edh_draft_${S.draftId}`, S.playerId);
    app.replaceChildren(loadingScreen('Joining the draft…'));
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
            document.body.append(el('div', { id: 'conn-banner' }, 'Reconnecting to the draft server…'));
        }
        schedulePoll(Math.min(5000, 800 * S.failures));
        return;
    }
    schedulePoll(nextPollDelay());
}

function nextPollDelay() {
    const s = S.server;
    if (!s) return 1000;
    if (s.phase === 'drafting') {
        const untilStart = (s.roundStartedAt - serverNow()) * 1000;
        if (untilStart > 0) return Math.max(80, Math.min(untilStart + 60, 1000));
        return S.pickingRound === s.round ? 600 : 1000;
    }
    if (s.phase === 'building') return 3000;
    return 10000;
}

// ---------- state application ----------
function applyState(s) {
    const prev = S.server;
    S.server = s;
    if (!s.you) {
        showError('You are not in this draft', 'Open the link from your own lobby or start a new draft.');
        return;
    }
    if (s.offers) S.offers.set(s.round, s.offers);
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
    }
    S.needPool = Object.entries(s.picks || {}).some(([r, p]) => p.index >= 0 && !S.poolCards.has(Number(r)));

    if (s.phase === 'drafting') {
        if (S.view !== 'draft') mountDraft();
        updateDraft(prev);
    } else if (s.phase === 'building' && (!s.deck || S.editing)) {
        if (S.view !== 'build') mountBuild();
        updateBuildPlayers();
    } else {
        if (S.view !== 'done') mountDone();
        else updateDonePlayers();
    }
}

/** The player's drafted cards so far, in pick order. */
function currentPool() {
    return [...S.poolCards.values()].sort((a, b) => a.round - b.round);
}

function showError(title, message) {
    clearTimeout(S.pollTimer);
    S.view = 'error';
    app.replaceChildren(el('div', { class: 'center-screen' },
        el('h1', {}, title), el('p', { class: 'muted' }, message),
        el('a', { class: 'btn btn-gold', href: 'draft.html' }, 'Start a new draft')));
}

// ======================================================================
// DRAFT VIEW
// ======================================================================
function mountDraft() {
    S.view = 'draft';
    S.renderedRound = -1;
    const s = S.server;
    app.replaceChildren(el('div', { class: 'draft-layout' },
        el('header', { class: 'topbar' },
            el('a', { class: 'brand', href: 'index.html' }, el('img', { src: 'images/randomizer-icon.png', alt: '' }), 'Arena Draft'),
            el('div', { class: 'round-info', id: 'round-info' }),
            el('div', { class: 'timer-text', id: 'timer-text', hidden: !s.settings.pickSeconds, role: 'timer', 'aria-live': 'off' }),
            el('div', { class: 'players-strip', id: 'players-strip' })),
        el('div', { class: 'timer', id: 'timer', hidden: !s.settings.pickSeconds },
            el('div', { class: 'timer-fill', id: 'timer-fill' })),
        el('main', { class: 'stage' },
            el('div', { class: 'stage-banner', id: 'stage-banner' }),
            el('div', { class: 'offers', id: 'offers' }),
            el('div', { class: 'stage-foot', id: 'stage-foot' })),
        el('aside', { class: 'sidebar', id: 'sidebar' })));
    renderSidebar();
    requestAnimationFrame(tickTimer);
}

function updateDraft(prev) {
    const s = S.server;
    renderRoundInfo();
    renderPlayersStrip($('#players-strip'), s.players, 'draft');

    const started = serverNow() >= s.roundStartedAt;
    if (s.round !== S.renderedRound && s.offers && started) {
        S.renderedRound = s.round;
        renderOffers(s.offers, s.round);
    } else if (s.round !== S.renderedRound && !started && S.renderedRound < 0) {
        // Only before the first round; between rounds the last pick stays on screen.
        renderUpcoming();
    }
    const pick = s.picks?.[s.round];
    if (pick && S.renderedRound === s.round) markPicked(pick.index, pick.auto);

    const poolSize = currentPool().length;
    if (!prev || poolSize !== $('#sidebar')?.dataset.count) renderSidebar();
    renderStageFoot();
}

function renderRoundInfo() {
    const s = S.server;
    const spellRounds = s.settings.spellRounds;
    const isLandRound = s.round >= spellRounds;
    const n = isLandRound ? s.round - spellRounds + 1 : s.round + 1;
    const total = isLandRound ? s.settings.landRounds : spellRounds;
    $('#round-info').innerHTML = `
        <span class="phase-chip ${isLandRound ? 'land' : ''}">${isLandRound ? 'Land pick' : 'Pick'}</span>
        <strong>${n}</strong><span class="muted"> / ${total}</span>
        <div class="progress" aria-hidden="true"><div style="width:${(100 * s.round) / s.totalRounds}%"></div></div>`;
}

function renderPlayersStrip(host, players, mode) {
    if (!host || players.length < 2) { if (host) host.replaceChildren(); return; }
    host.replaceChildren(...players.map((p) => {
        const done = mode === 'draft' ? p.pickedThisRound : p.finalized;
        const label = mode === 'draft' ? (done ? 'Picked' : 'Picking…') : (done ? 'Deck done' : 'Building…');
        return el('div', { class: `player-chip ${done ? 'done' : ''} ${p.isYou ? 'you' : ''}`, title: `${p.name}: ${label}` },
            el('div', { class: 'avatar', style: { backgroundImage: `url("${p.commander?.artCrop || ''}")` } }),
            el('div', { class: 'player-chip-text' }, el('span', { class: 'pname' }, p.isYou ? `${p.name} (you)` : p.name),
                el('span', { class: 'pstatus' }, label)),
            el('span', { class: 'check', 'aria-hidden': 'true' }, done ? '✓' : ''));
    }));
}

function rarityClass(card) {
    return `rarity-${(card.rarity || 'common').toLowerCase()}`;
}

function cardBadges(card) {
    const badges = [];
    if ((card.synergy || 0) >= 0.2) badges.push(el('span', { class: 'badge synergy', title: 'EDHRec synergy with your commander' }, `+${Math.round(card.synergy * 100)}% synergy`));
    else if ((card.inclusionRate || 0) >= 0.3) badges.push(el('span', { class: 'badge staple', title: 'Share of decks with this commander that play it' }, `In ${Math.round(card.inclusionRate * 100)}% of decks`));
    const price = formatPrice(card.price);
    if (price) badges.push(el('span', { class: `badge price ${Number(card.price) >= 10 ? 'pricey' : ''}` }, price));
    if (card.source === 'scryfall') badges.push(el('span', { class: 'badge wild', title: 'Popular card in your colors (not on your commander\'s EDHRec page)' }, 'Wildcard'));
    return badges;
}

function renderOffers(offers, round) {
    hidePreview();
    const host = $('#offers');
    host.classList.remove('waiting');
    host.dataset.autoNotified = '';
    host.replaceChildren(...offers.map((card, i) => {
        const flip = card.imageBack ? el('button', {
            class: 'flip-btn', type: 'button', title: 'Show other face', 'aria-label': `Show other face of ${card.name}`,
            onclick: (e) => { e.stopPropagation(); e.currentTarget.closest('.offer').classList.toggle('flipped'); },
        }, '⟲') : null;
        const btn = el('button', {
            class: `offer ${rarityClass(card)}`, type: 'button', style: { animationDelay: `${i * 90}ms` },
            'aria-label': `Pick ${card.name}${card.typeLine ? `, ${card.typeLine}` : ''} (key ${i + 1})`,
            onclick: () => pickCard(i, round),
        },
        el('div', { class: 'offer-card' },
            el('img', { class: 'face front', src: card.image, alt: card.name, draggable: 'false' }),
            card.imageBack ? el('img', { class: 'face back', src: card.imageBack, alt: `${card.name} (back)`, draggable: 'false' }) : null),
        el('div', { class: 'offer-meta' }, ...cardBadges(card)),
        el('span', { class: 'offer-key', 'aria-hidden': 'true' }, String(i + 1)), flip);
        return btn;
    }));
    const kind = S.server.roundKind === 'land' ? 'Choose a land for your mana base' : 'Choose a card for your deck';
    $('#stage-banner').innerHTML = `<span>${kind}</span>`;
    if (round === S.server.settings.spellRounds && S.server.settings.landRounds) {
        toast('Land rounds! Pick nonbasic lands for your mana base.', 'gold', 4000);
    }
}

function renderUpcoming() {
    const s = S.server;
    const host = $('#offers');
    host.classList.add('waiting');
    const k = s.settings.optionsPerRound;
    host.replaceChildren(...Array.from({ length: k }, () => el('div', { class: 'offer placeholder' }, el('div', { class: 'card-back' }))));
    if (s.round === 0) {
        $('#stage-banner').innerHTML = '<span>The draft is about to begin</span>';
    }
}

function markPicked(index, auto) {
    const offers = [...document.querySelectorAll('#offers .offer')];
    offers.forEach((o, i) => {
        o.disabled = true;
        o.classList.toggle('picked', i === index);
        o.classList.toggle('dismissed', i !== index);
    });
    if (auto && !$('#offers').dataset.autoNotified) {
        $('#offers').dataset.autoNotified = '1';
        toast('Time ran out, so a card was picked for you.', 'warn');
    }
}

async function pickCard(index, round) {
    const s = S.server;
    if (s.phase !== 'drafting' || round !== s.round || S.pickingRound === round) return;
    if (serverNow() < s.roundStartedAt - 0.2) return;
    S.pickingRound = round;
    markPicked(index, false);
    try {
        const res = await draftApi.pick(S.draftId, S.playerId, round, index);
        if (res.pickAccepted === false) toast('Your pick arrived too late. A card was picked for you.', 'warn');
        applyState(res);
        renderSidebar(true);
        schedulePoll(nextPollDelay());
    } catch (e) {
        S.pickingRound = -1;
        toast(e.message || 'Pick failed', 'error');
        poll();
    }
}

document.addEventListener('keydown', (e) => {
    if (S.view !== 'draft' || e.target.closest('input, textarea, select')) return;
    const n = Number(e.key);
    if (n >= 1 && n <= (S.server?.offers?.length || 0)) pickCard(n - 1, S.server.round);
});

function renderStageFoot() {
    const s = S.server;
    const foot = $('#stage-foot');
    if (!foot) return;
    const started = serverNow() >= s.roundStartedAt;
    const picked = !!s.picks?.[s.round];
    const waitingOn = s.players.filter((p) => !p.pickedThisRound && !p.isYou).map((p) => p.name);
    if (!started) foot.textContent = s.round === 0 ? '' : 'Next pick…';
    else if (picked && waitingOn.length) foot.textContent = `Waiting for ${waitingOn.join(', ')}…`;
    else if (picked) foot.textContent = 'Next pick…';
    else if (matchMedia('(hover: none)').matches) foot.textContent = 'Swipe to compare, tap a card to pick it';
    else foot.textContent = `Click a card or press 1–${s.offers?.length || 3}`;
}

function tickTimer() {
    if (S.view !== 'draft') return;
    const s = S.server;
    const fill = $('#timer-fill');
    const now = serverNow();
    // Countdown overlay before the first round.
    const startIn = s.roundStartedAt - now;
    let overlay = $('#countdown');
    if (s.round === 0 && startIn > 0) {
        if (!overlay) overlay = $('.stage').appendChild(el('div', { id: 'countdown', class: 'countdown' }));
        const n = Math.ceil(startIn);
        if (overlay.dataset.n !== String(n)) {
            overlay.dataset.n = String(n);
            overlay.innerHTML = `<div class="countdown-label">Draft begins in</div><div class="countdown-num">${n}</div>`;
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
    if (fill && s.deadline) {
        const total = s.settings.pickSeconds;
        const left = Math.max(0, s.deadline - now);
        const frac = startIn > 0 ? 1 : left / total;
        fill.style.transform = `scaleX(${frac})`;
        const warn = startIn <= 0 && left <= 10;
        const danger = startIn <= 0 && left <= 5;
        for (const node of [$('#timer'), $('#timer-text')]) {
            node.classList.toggle('warn', warn);
            node.classList.toggle('danger', danger);
        }
        const text = startIn > 0 ? `${total}s` : `${Math.ceil(left)}s`;
        const tt = $('#timer-text');
        if (tt.textContent !== text) tt.textContent = text;
        const waiting = !!s.picks?.[s.round];
        const title = `${waiting ? '✓' : `⏳ ${text}`} · Pick ${s.round + 1}/${s.totalRounds} · Arena Draft`;
        if (document.title !== title) document.title = title;
    }
    requestAnimationFrame(tickTimer);
}

// ---------- sidebar (current pool) ----------
function commanderHeader(commander, extra = null) {
    return el('div', { class: 'cmd-header', style: { backgroundImage: `linear-gradient(180deg, rgba(10,12,20,.15), rgba(10,12,20,.92)), url("${commander.artCrop || ''}")` } },
        el('div', { class: 'cmd-label' }, 'Commander'),
        el('div', { class: 'cmd-name' }, commander.name),
        el('div', { class: 'cmd-meta', html: `${manaCostHtml(commander.manaCost, 16)}<span class="ci">${colorPipsHtml(commander.colorIdentity, 16)}</span>` }),
        extra);
}

function renderSidebar(flashNewest = false) {
    const side = $('#sidebar');
    if (!side) return;
    const s = S.server;
    const pool = currentPool();
    side.dataset.count = String(pool.length);
    const spells = pool.filter((c) => !isLand(c));
    const lands = pool.filter(isLand);
    const cmdEl = commanderHeader(s.you.commander);
    attachPreview(cmdEl, s.you.commander);
    const newest = pool.reduce((m, c) => (c.round > (m?.round ?? -1) ? c : m), null);

    side.replaceChildren(
        cmdEl,
        el('div', { class: 'side-stats' },
            stat('Spells', spells.length), stat('Lands', lands.length), stat('Avg MV', averageManaValue(spells).toFixed(2))),
        curveChart(manaCurve(pool), { height: 44 }),
        el('div', { class: 'side-list' }, groupByType(pool).map(([type, cards]) => el('section', { class: 'side-group' },
            el('h3', {}, `${type}`, el('span', { class: 'count' }, String(cards.length))),
            cards.map((c) => {
                const row = el('div', { class: `side-row ${flashNewest && c === newest ? 'flash' : ''}` },
                    el('span', { class: 'row-name' }, c.name),
                    c.autoPicked ? el('span', { class: 'auto-tag', title: 'Picked automatically when time ran out' }, 'auto') : null,
                    el('span', { class: 'row-cost', html: manaCostHtml(c.manaCost, 13) }));
                attachPreview(row, c);
                return row;
            })))),
        ...(pool.length ? [] : [el('p', { class: 'muted side-empty' }, 'Your picks will appear here.')]));
}

function stat(label, value) {
    return el('div', { class: 'stat' }, el('div', { class: 'stat-value' }, String(value)), el('div', { class: 'stat-label' }, label));
}

// ======================================================================
// BUILD VIEW
// ======================================================================
function initBuildState() {
    const s = S.server;
    const pool = currentPool();
    const prev = s.deck;
    const cut = new Set(prev ? prev.cut.map((c) => c.round) : []);
    let basics;
    if (prev) basics = { ...prev.basics };
    else {
        const spells = pool.filter((c) => !isLand(c));
        basics = recommendBasics({ commander: s.you.commander, spells, nonbasicLands: pool.filter(isLand), deckSize: s.settings.deckSize }).basics;
    }
    S.build = { cut, basics };
}

function buildNumbers() {
    const s = S.server;
    const pool = currentPool();
    const kept = pool.filter((c) => !S.build.cut.has(c.round));
    const keptSpells = kept.filter((c) => !isLand(c));
    const keptLands = kept.filter(isLand);
    const basicsCount = Object.values(S.build.basics).reduce((a, b) => a + (b || 0), 0);
    const total = 1 + kept.length + basicsCount;
    const rec = recommendedLandCount(keptSpells, s.settings.deckSize);
    return { pool, kept, keptSpells, keptLands, basicsCount, total, diff: total - s.settings.deckSize, rec,
        landsTotal: keptLands.length + basicsCount };
}

function identityColors() {
    const ci = COLORS.filter((c) => (S.server.you.commander.colorIdentity || []).includes(c));
    return ci.length ? ci : ['C'];
}

function mountBuild() {
    S.view = 'build';
    document.title = 'Deck building · Arena Draft';
    hidePreview();
    if (!S.build) initBuildState();
    const s = S.server;
    app.replaceChildren(el('div', { class: 'build-layout' },
        el('header', { class: 'topbar' },
            el('a', { class: 'brand', href: 'index.html' }, el('img', { src: 'images/randomizer-icon.png', alt: '' }), 'Arena Draft'),
            el('div', { class: 'round-info' }, el('span', { class: 'phase-chip build' }, 'Deck building'),
                el('span', { class: 'muted' }, ` Make it exactly ${s.settings.deckSize} cards`)),
            el('div', { class: 'players-strip', id: 'players-strip' })),
        el('main', { class: 'build-main' },
            el('section', { class: 'build-pool' },
                el('div', { class: 'build-toolbar' },
                    el('div', { class: 'build-help' }, el('strong', {}, 'Click a card to cut it.'),
                        el('span', { class: 'muted' }, ' Cut cards go to your sideboard. Basic lands are set on the right.')),
                    el('div', { class: 'toolbar-actions' },
                        el('button', { class: 'btn', type: 'button', onclick: applySuggestedCuts, title: 'Cut the cards with the lowest EDHRec synergy and popularity' }, '✂ Suggest cuts'),
                        el('button', { class: 'btn', type: 'button', onclick: () => { S.build.cut.clear(); renderBuild(); } }, 'Keep all'))),
                el('div', { id: 'build-groups' })),
            el('aside', { class: 'build-side', id: 'build-side' }))));
    renderBuild();
    updateBuildPlayers();
}

function updateBuildPlayers() {
    if (S.view === 'build') renderPlayersStrip($('#players-strip'), S.server.players, 'build');
}

function renderBuild() {
    renderBuildGroups();
    renderBuildSide();
}

function renderBuildGroups() {
    const host = $('#build-groups');
    const pool = currentPool();
    host.replaceChildren(...groupByType(pool).map(([type, cards]) => {
        const keptN = cards.filter((c) => !S.build.cut.has(c.round)).length;
        return el('section', { class: 'pool-group' },
            el('h3', {}, type, el('span', { class: 'count' }, cards.length === keptN ? String(cards.length) : `${keptN} / ${cards.length}`)),
            el('div', { class: 'pool-grid' }, cards.map((c) => {
                const cut = S.build.cut.has(c.round);
                const tile = el('button', {
                    class: `pool-card ${cut ? 'is-cut' : ''}`, type: 'button', 'aria-pressed': String(cut),
                    'aria-label': `${cut ? 'Restore' : 'Cut'} ${c.name}`,
                    onclick: () => { if (S.build.cut.has(c.round)) S.build.cut.delete(c.round); else S.build.cut.add(c.round); renderBuild(); },
                }, el('img', { src: c.image, alt: c.name, loading: 'lazy', draggable: 'false' }),
                cut ? el('span', { class: 'cut-tag' }, '✂ Cut') : null,
                c.autoPicked ? el('span', { class: 'auto-tag corner' }, 'auto') : null);
                attachPreview(tile, c);
                return tile;
            })));
    }));
}

function renderBuildSide() {
    const s = S.server;
    const n = buildNumbers();
    const deckSize = s.settings.deckSize;
    let statusText;
    let statusClass;
    if (n.diff > 0) { statusText = `Cut ${n.diff} more card${n.diff === 1 ? '' : 's'} (or remove basics)`; statusClass = 'over'; }
    else if (n.diff < 0) { statusText = `Add ${-n.diff} more (restore cards or add basics)`; statusClass = 'under'; }
    else { statusText = 'Your deck is ready'; statusClass = 'ready'; }

    const colors = identityColors();
    const rec = recommendBasics({ commander: s.you.commander, spells: n.keptSpells, nonbasicLands: n.keptLands, deckSize });

    const basicsRows = colors.map((c) => el('div', { class: 'basic-row' },
        el('img', { class: 'mana', src: manaSymbolUrl(c), alt: '', width: 20, height: 20 }),
        el('span', { class: 'basic-name' }, BASIC_FOR_COLOR[c]),
        stepper(S.build.basics[c] || 0, (v) => { S.build.basics[c] = v; renderBuildSide(); }, `${BASIC_FOR_COLOR[c]} count`)));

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

    const side = $('#build-side');
    side.replaceChildren(
        commanderHeader(s.you.commander),
        el('div', { class: `deck-counter ${statusClass}` },
            el('div', { class: 'counter-num' }, String(n.total), el('span', {}, ` / ${deckSize}`)),
            el('div', { class: 'counter-text' }, statusText),
            el('div', { class: 'counter-breakdown muted' },
                `1 commander · ${plural(n.keptSpells.length, 'spell')} · ${plural(n.keptLands.length, 'nonbasic land')} · ${plural(n.basicsCount, 'basic')}`)),
        el('div', { class: 'panel' },
            el('div', { class: 'panel-title' }, 'Mana base'),
            el('div', { class: 'land-target' },
                el('div', {}, el('div', { class: 'big' }, String(n.landsTotal)), el('div', { class: 'muted small' }, 'total lands')),
                el('div', { class: 'land-rec' },
                    el('div', {}, `Recommended: `, el('strong', {}, String(n.rec.lands))),
                    el('div', { class: 'muted small' }, `Avg mana value ${n.rec.avgManaValue.toFixed(2)} · ${n.rec.rampCount} ramp`)),
                stepper(n.landsTotal, (v) => setLandTarget(v), 'Total lands', Math.max(n.keptLands.length, 0))),
            el('div', { class: 'basics' }, basicsRows),
            el('button', { class: 'btn btn-wide', type: 'button', onclick: () => setLandTarget(n.rec.lands) }, `Use recommended (${n.rec.lands} lands)`),
            sourceBars),
        el('div', { class: 'panel' }, el('div', { class: 'panel-title' }, 'Mana curve'), curveChart(manaCurve(n.kept), { height: 50 }),
            el('div', { class: 'type-line muted small' }, Object.entries(typeCounts(n.kept)).map(([t, c]) => `${c} ${t}`).join(' · '))),
        el('div', { class: 'finish-row' },
            el('button', { class: 'btn btn-quiet', type: 'button', onclick: autoFit, title: 'Use recommended lands and cut the weakest cards' }, 'Auto-build'),
            el('button', { class: 'btn btn-gold btn-big', type: 'button', disabled: n.diff !== 0, onclick: finishDeck }, n.diff === 0 ? 'Finish deck' : `${n.total} / ${deckSize}`)));
}

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

function stepper(value, onChange, label, min = 0) {
    const input = el('input', { type: 'number', min, max: 99, value, 'aria-label': label, inputmode: 'numeric',
        onchange: (e) => onChange(Math.max(min, Math.min(99, parseInt(e.target.value, 10) || 0))) });
    return el('div', { class: 'stepper' },
        el('button', { type: 'button', 'aria-label': `Decrease ${label}`, onclick: () => onChange(Math.max(min, value - 1)) }, '−'),
        input,
        el('button', { type: 'button', 'aria-label': `Increase ${label}`, onclick: () => onChange(Math.min(99, value + 1)) }, '+'));
}

/** Set the total land count; basics get re-split by color. */
function setLandTarget(totalLands) {
    const s = S.server;
    const n = buildNumbers();
    const rec = recommendBasics({ commander: s.you.commander, spells: n.keptSpells, nonbasicLands: n.keptLands,
        deckSize: s.settings.deckSize, targetLands: Math.max(n.keptLands.length, totalLands) });
    S.build.basics = rec.basics;
    renderBuildSide();
}

function applySuggestedCuts() {
    const s = S.server;
    const n = buildNumbers();
    const spells = n.keptSpells;
    const cuts = suggestCuts({ spells, nonbasicLands: n.keptLands, basicsCount: n.basicsCount, deckSize: s.settings.deckSize });
    if (!cuts.length) { toast(n.diff < 0 ? 'You need more cards, not fewer.' : 'Nothing to cut — you are at the target size.'); return; }
    cuts.forEach((r) => S.build.cut.add(r));
    toast(`Suggested ${cuts.length} cut${cuts.length === 1 ? '' : 's'} (lowest synergy). Click any card to swap.`);
    renderBuild();
}

function autoFit() {
    const s = S.server;
    S.build.cut.clear();
    let n = buildNumbers();
    setLandTarget(n.rec.lands);
    n = buildNumbers();
    if (n.diff > 0) {
        suggestCuts({ spells: n.keptSpells, nonbasicLands: n.keptLands, basicsCount: n.basicsCount, deckSize: s.settings.deckSize })
            .forEach((r) => S.build.cut.add(r));
    } else if (n.diff < 0) {
        // Not enough spells: fill the gap with basics in the same color ratio.
        setLandTarget(n.landsTotal - n.diff);
    }
    renderBuild();
}

async function finishDeck() {
    const n = buildNumbers();
    if (n.diff !== 0) return;
    const btn = $('.finish-row .btn-gold');
    btn.disabled = true;
    btn.textContent = 'Saving…';
    try {
        const keep = n.kept.map((c) => c.round);
        const deck = await draftApi.finalize(S.draftId, S.playerId, keep, S.build.basics);
        S.server.deck = deck;
        S.editing = false;
        toast('Deck saved!', 'gold');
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
    document.title = `${S.server.you.commander.name} · Arena Draft`;
    hidePreview();
    const s = S.server;
    const deck = s.deck;
    if (!deck) { mountBuild(); return; }
    const shareUrl = new URL('deck.html', location.href);
    shareUrl.search = `?code=${deck.code}`;
    app.replaceChildren(el('div', { class: 'done-layout' },
        el('header', { class: 'topbar' },
            el('a', { class: 'brand', href: 'index.html' }, el('img', { src: 'images/randomizer-icon.png', alt: '' }), 'Arena Draft'),
            el('div', { class: 'round-info' }, el('span', { class: 'phase-chip ready' }, 'Deck complete')),
            el('div', { class: 'players-strip', id: 'players-strip' }),
            el('a', { class: 'btn', href: 'draft.html' }, 'New draft')),
        el('div', { id: 'deck-view' }),
        el('section', { class: 'others', id: 'others' })));
    renderDeckView($('#deck-view'), deck, {
        shareUrl: shareUrl.toString(),
        onEdit: s.phase === 'building' || s.phase === 'complete' ? () => { S.editing = true; S.build = null; initBuildState(); mountBuild(); } : null,
    });
    updateDonePlayers();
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

// Expose for debugging in the console.
window.__draft = S;
export { deckListText, escapeHtml, copyText };
