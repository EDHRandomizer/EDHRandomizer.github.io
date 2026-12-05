// Everything before the first pick: home -> lobby -> perks -> commander -> launch.
// Playing alone is a lobby with one player, so solo and multiplayer share every step.
import { draftApi } from './api.js?v=2470f082';
import { sessionApi } from './sessionApi.js?v=2470f082';
import { $, copyText, el, manaSymbolUrl, preloadImages, swapScreen, toast } from './ui.js?v=2470f082';
import { deckHistory, forgetDeck } from './history.js?v=2470f082';
import { icon, perkIcon } from './icons.js?v=2470f082';
import { account, accountSlot } from './account.js?v=2470f082';
import { deletePreset, forgetLastSettings, lastSettings, presets, rememberSettings, savePreset, syncPrefs } from './prefs.js?v=2470f082';

const POLL_MS = 1500;
const HEARTBEAT_MS = 10000;     // presence: the server counts a player as online for 90s after a heartbeat
const MAX_PLAYERS = 8;
const COLORS = ['W', 'U', 'B', 'R', 'G'];
const COLOR_NAMES = { W: 'White', U: 'Blue', B: 'Black', R: 'Red', G: 'Green' };
const NAME_KEY = 'edh_draft_name';
const LAST_GAME_KEY = 'edh_last_game';

const DRAFT_DEFAULTS = { deckSize: 60, spellRounds: 40, landRounds: 10, pickSeconds: 16, landSeconds: 10, buildSeconds: 60, bracket: 2,
    includeGameChangers: false, adaptive: false, specialRounds: true, balance: 'light', noExtraTurns: true,
    // Advanced (mirrors api/draft_engine.py DEFAULT_SETTINGS: every default is how the draft has always played)
    optionsPerRound: 3, solRingGameChanger: true, weightInclusion: true, weightSynergy: true, weightPrice: true,
    typeBalance: true, rampCurve: true, roundVariety: true, offColorFetchFilter: true, specialFrequency: 'normal', thinCounterspells: true,
    disabledSpecials: ['jptech', 'scangtech'], specialExtraTime: true, commanderFit: true, popularityCurve: true, hints: true,
    newCommanderBias: 'normal', newCardBias: 'light', tutorRate: 0.2, blessings: true };
// Special round types a host can switch off (api/special_rounds.py SPECIAL_ROUNDS, minus the retired Speed Round).
const SPECIAL_TYPES = [['new_cards', 'New Cards', 'common'], ['essentials', 'Essentials Round', 'common'],
    ['mana_value', 'X-Drop Round', 'common'], ['commander_staples', 'Commander Staples', 'common'], ['high_synergy', 'High Synergy', 'common'],
    ['premium_lands', 'Premium Lands', 'common'], ['mdfc_lands', 'MDFC Lands', 'uncommon'], ['hidden_gems', 'Hidden Gems', 'uncommon'], ['refined', 'Refined Recommendations', 'uncommon'],
    ['expensive', '$$$ Round', 'uncommon'], ['blind', 'Blind Pick', 'uncommon'], ['scangtech', 'ScangTech', 'uncommon'], ['jptech', 'JpTech', 'uncommon'],
    ['silver_border', 'Silver-Border', 'uncommon'], ['wincons', 'Win Conditions', 'uncommon'], ['test_cards', 'Playtest Cards', 'rare'],
    ['conspiracy', 'Conspiracy', 'rare'], ['gamechangers', 'Game Changer', 'rare'], ['banned', 'Banned!', 'mythic'], ['final', 'Final Round (last pick)', 'mythic']];
const NEW_BIAS = [['off', 'Off'], ['light', 'Light'], ['normal', 'Normal'], ['strong', 'Strong']];
const TUTOR_RATE = [[0, '0 · No tutors'], [0.1, '0.1'], [0.2, '0.2 (default)'], [0.35, '0.35'], [0.5, '0.5'], [0.75, '0.75'], [1, '1 · Normal rate']];
const FREQUENCY = [['low', 'Fewer (30% per pick)'], ['normal', 'Normal (55% per pick)'], ['high', 'More (75% per pick)']];
const BALANCE = [['off', 'Off'], ['light', 'Light'], ['full', 'Full']];
const BALANCE_STRENGTH = { off: 0, light: 0.5, full: 1 };      // mirrors api/commander_power.py
const BRACKETS = [['any', 'Any bracket'], [1, '1 · Exhibition'], [2, '2 · Core'], [3, '3 · Upgraded'], [4, '4 · Optimized'], [5, '5 · cEDH']];
const recommendedSpells = (deckSize) => Math.round((deckSize - 1) * 0.6) + 5;    // 40 at 60 cards
const BASIC_DEFAULTS = { perksCount: 3, commanderPeriod: 'month', commanderSeconds: 90, perksSeconds: 20 };
const DEFAULT_OFF = new Set(DRAFT_DEFAULTS.disabledSpecials);       // ScangTech and JpTech are one playgroup's lists
/** A full settings object: saved or preset settings over the defaults (so new options get their default). */
const withDefaults = (st) => ({ ...BASIC_DEFAULTS, ...(st || {}), draft: { ...DRAFT_DEFAULTS, ...(st?.draft || {}) } });
const PERIODS = [['week', 'This week'], ['month', 'This month'], ['2year', 'Last 2 years']];

const L = {
    app: null, code: '', playerId: '', session: null, view: null, pollTimer: null, failures: 0,
    onDraft: null, busy: false, selected: null, colors: new Set(), generating: false, genError: false, launching: false,
    settingsTimer: null, spellsTouched: false, healthChecked: false, heartbeatTimer: null, advancedOpen: false,
};

function startHeartbeat() {
    if (L.heartbeatTimer) return;
    const beat = () => { if (L.code && L.playerId && L.view !== 'draft') sessionApi.heartbeat(L.code, L.playerId).catch(() => {}); };
    L.heartbeatTimer = setInterval(beat, HEARTBEAT_MS);
}

function stopHeartbeat() {
    clearInterval(L.heartbeatTimer);
    L.heartbeatTimer = null;
}

// ---------- seats (which player you are in which game) ----------
const seatKey = (code) => `edh_session_${code}`;
export function seatFor(code) {
    try { return JSON.parse(localStorage.getItem(seatKey(code)) || 'null')?.playerId || ''; } catch { return ''; }
}
function rememberSeat(code, playerId) {
    localStorage.setItem(seatKey(code), JSON.stringify({ playerId, timestamp: Date.now() }));
    localStorage.setItem(LAST_GAME_KEY, code);
}

function setGameUrl(code) {
    const url = new URL(location.href);
    const api = url.searchParams.get('api');
    url.search = '';
    if (code) url.searchParams.set('game', code);
    if (api) url.searchParams.set('api', api);
    history.replaceState(null, '', url);
}

export function gameLink(code) {
    const url = new URL('./', location.href);
    url.search = `?game=${code}`;
    const api = new URLSearchParams(location.search).get('api');
    if (api) url.searchParams.set('api', api);
    return url.toString();
}

// ---------- entry ----------
/** A page left open across a deploy would keep running old code against the new server. Outside the
 * draft itself (where your state lives on the server anyway), reload as soon as a new version is live. */
const RELOAD_VIEWS = new Set(['home', 'join', 'lobby', 'perks', 'commander', 'missing', 'kicked']);
async function checkSiteVersion() {
    const built = window.__siteVersion;
    if (!built || !RELOAD_VIEWS.has(L.view) || document.hidden) return;
    try {
        const live = (await (await fetch(`version.txt?t=${Date.now()}`, { cache: 'no-store' })).text()).trim();
        const typing = document.activeElement?.matches?.('input, textarea, select');
        if (live && live !== built && !typing) location.reload();
    } catch { /* offline: try again later */ }
}

export function startLobby(app, { code, onDraft }) {
    L.app = app;
    setInterval(checkSiteVersion, 15000);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) checkSiteVersion(); });
    // Presets and last settings from your account arrived: show them in the settings you're hosting.
    window.addEventListener('edh-prefs', () => { if (L.view === 'lobby' && isHost() && !document.querySelector('#settings-grid :focus')) renderSettings(); });
    // Signing in or out, or changing your name, updates the name on the home and join screens.
    window.addEventListener('edh-account', () => {
        if (L.view === 'home' && !document.querySelector('.home-main input:focus')) renderHome();
        else if (L.view === 'join' && !document.querySelector('#join-name:focus')) renderJoin(L.code);
    });
    L.onDraft = onDraft;
    if (code) enterGame(code.toUpperCase());
    else renderHome();
}

async function enterGame(code, playerId = seatFor(code)) {
    L.code = code;
    setGameUrl(code);
    if (!playerId) { renderJoin(code); return; }
    L.app.replaceChildren(loading('Joining the game…'));
    try {
        const res = await sessionApi.rejoin(code, playerId);
        L.playerId = playerId;
        rememberSeat(code, playerId);
        apply(res.sessionData);
        schedulePoll();
    } catch (e) {
        if (e.status === 404 && /player/i.test(e.message)) renderJoin(code);
        else if (e.status === 404) renderMissing(code);
        else renderJoin(code, e.message);
    }
}

function loading(text) {
    return el('div', { class: 'center-screen' }, el('div', { class: 'spinner' }), el('p', {}, text));
}

function brandBar(...right) {
    return el('header', { class: 'topbar flow-topbar' },
        el('a', { class: 'brand', href: './' }, el('img', { src: 'images/randomizer-icon.png', alt: '' }), 'EDH Draft'),
        el('div', { class: 'topbar-spacer' }), ...right, accountSlot());
}

function steps(active) {
    const names = ['Lobby', 'Perks', 'Commander', 'Draft', 'Build'];
    return el('ol', { class: 'flow-steps', 'aria-label': 'Game progress' }, names.map((n, i) =>
        el('li', { class: `${i === active ? 'active' : ''} ${i < active ? 'done' : ''}`, 'aria-current': i === active ? 'step' : null },
            el('span', { class: 'step-num' }, i < active ? icon('check', 13) : String(i + 1)), n)));
}

/** Signed in, you play under your account name (set on the My decks page); otherwise the name typed here. */
const accountName = () => (account.signedIn() && account.profile()?.name) || '';
/** Signed in with a linked Moxfield / Archidekt username: the other players see your name as a link to it. */
function profileLink() {
    const p = account.signedIn() ? account.profile() : null;
    if (!p) return undefined;
    const site = ['moxfield', 'archidekt'].includes(p.nameFrom) && p[p.nameFrom] ? p.nameFrom : p.moxfield ? 'moxfield' : p.archidekt ? 'archidekt' : null;
    return site ? { site, user: p[site] } : undefined;
}
const PROFILE_SITES = { moxfield: ['Moxfield', (u) => `https://moxfield.com/users/${encodeURIComponent(u)}`],
    archidekt: ['Archidekt', (u) => `https://archidekt.com/u/${encodeURIComponent(u)}`] };
/** A player's name, linked to their Moxfield / Archidekt profile when they have one. */
function playerNameEl(p) {
    const site = p.link && PROFILE_SITES[p.link.site];
    if (!site) return el('span', { class: 'player-name' }, p.name);
    return el('a', { class: 'player-name player-profile', href: site[1](p.link.user), target: '_blank', rel: 'noopener',
        title: `${p.link.user} on ${site[0]}` }, p.name, el('span', { class: 'profile-site' }, site[0]));
}
const nameValue = () => (accountName() || localStorage.getItem(NAME_KEY) || '').slice(0, 20);
function nameInput(id) {
    if (accountName()) {
        return el('div', { class: 'playing-as', id },
            el('span', { class: 'muted' }, 'Playing as'), el('strong', {}, accountName()),
            el('a', { class: 'small', href: 'decks.html#profile' }, 'Change'));
    }
    return el('input', { id, type: 'text', maxlength: 20, placeholder: 'Your name', value: nameValue(), autocomplete: 'nickname',
        oninput: (e) => localStorage.setItem(NAME_KEY, e.target.value.trim()) });
}

// ======================================================================
// HOME
// ======================================================================
function renderHome(error = '') {
    stopPoll();
    L.view = 'home';
    document.title = 'Commander Draft';
    const last = localStorage.getItem(LAST_GAME_KEY);
    const codeInput = el('input', { id: 'join-code', type: 'text', maxlength: 5, placeholder: 'ABCDE', autocomplete: 'off',
        'aria-label': 'Game code', class: 'code-input', oninput: (e) => { e.target.value = e.target.value.toUpperCase().replace(/[^A-Z0-9]/g, ''); } });
    const createBtn = el('button', { class: 'btn btn-gold btn-big', id: 'create-game', type: 'button', onclick: createGame }, 'Create game');
    const joinBtn = el('button', { class: 'btn btn-big', id: 'join-game', type: 'button', onclick: () => joinGame(codeInput.value) }, 'Join');
    codeInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') joinGame(codeInput.value); });

    swapScreen(L.app, el('div', { class: 'flow home' },
        brandBar(),
        el('main', { class: 'home-main' },
            el('section', { class: 'home-hero' },
                el('img', { class: 'home-logo', src: 'images/randomizer-icon.png', alt: '', width: 96, height: 96 }),
                el('h1', {}, 'Commander Draft'),
                el('p', { class: 'muted' }, 'Roll perks, get a random commander, then build your deck from three-card offers. Play alone or send the link to friends: everyone drafts at the same time.')),
            error ? el('div', { class: 'notice error', role: 'alert' }, error) : null,
            el('div', { class: 'home-name' }, el('label', { for: 'home-name' }, 'Your name'), nameInput('home-name')),
            el('div', { class: 'home-cards' },
                el('section', { class: 'home-card' },
                    el('h2', {}, 'New game'),
                    el('p', { class: 'muted' }, 'You set the rules and share the link. Want to play alone? Just press Start in the lobby.'),
                    createBtn),
                el('section', { class: 'home-card' },
                    el('h2', {}, 'Join a game'),
                    el('p', { class: 'muted' }, 'Enter the 5-letter code from the host\'s link.'),
                    el('div', { class: 'join-row' }, codeInput, joinBtn))),
            last && seatFor(last) ? el('p', { class: 'home-resume' }, el('a', { href: gameLink(last) }, `Return to your last game (${last}) →`)) : null,
            el('ol', { class: 'home-how' },
                howStep(icon('dice', 22), 'Perks', 'Everyone rolls perks that bend the rules for them.'),
                howStep(icon('crown', 22), 'Commander', 'Pick one of a few random commanders.'),
                howStep(icon('cards', 22), 'Draft', 'Take one of three cards every round, in sync with the table.'),
                howStep(icon('wrench', 22), 'Build', 'Cut to size, add basics, share your deck.')),
            pastDecks())));
    (nameValue() ? createBtn : $('#home-name'))?.focus();
}

/** A small strip of the decks you've finished in this browser. */
function pastDecks() {
    const decks = deckHistory();
    if (!decks.length) return null;
    const when = (ms) => new Date(ms).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
    const section = el('section', { class: 'past-decks' },
        el('div', { class: 'past-head' }, el('h2', {}, 'Your past decks'),
            account.signedIn()
                ? el('a', { class: 'small', href: 'decks.html' }, 'All your decks & stats →')
                : el('span', { class: 'muted small' }, 'Saved in this browser · deck links last 90 days')),
        el('div', { class: 'past-row' }, decks.map((d, i) => el('a', {
            class: 'past-deck', href: `deck.html?code=${encodeURIComponent(d.code)}`, style: { animationDelay: `${i * 40}ms` },
            title: `${d.commander} · ${d.cards} cards · code ${d.code}` },
        el('span', { class: 'past-art', style: { backgroundImage: `url("${d.art}")` } }),
        el('span', { class: 'past-text' },
            el('strong', {}, d.commander.split(',')[0]),
            el('span', { class: 'muted small' }, `${when(d.at)} · ${d.code}`)),
        el('button', { class: 'past-forget', type: 'button', title: 'Remove from this list', 'aria-label': `Remove ${d.commander} from your past decks`,
            onclick: (e) => { e.preventDefault(); forgetDeck(d.code); e.currentTarget.closest('.past-deck').remove(); } }, icon('close', 14))))));
    return section;
}

function howStep(icon, title, text) {
    return el('li', {}, el('span', { class: 'how-icon', 'aria-hidden': 'true' }, icon), el('strong', {}, title), el('span', { class: 'muted' }, text));
}

async function createGame() {
    if (L.busy) return;
    L.busy = true;
    const btn = $('#create-game');
    btn.disabled = true;
    btn.textContent = 'Creating…';
    try {
        const start = withDefaults(lastSettings());          // new games start from the settings you used last
        const res = await sessionApi.create(nameValue() || 'Player 1', { ...start, link: profileLink() });
        L.code = res.sessionCode;
        L.playerId = res.playerId;
        rememberSeat(L.code, L.playerId);
        setGameUrl(L.code);
        apply(res.sessionData);
        schedulePoll();
    } catch (e) {
        toast(e.message || 'Could not create a game', 'error', 5000);
        btn.disabled = false;
        btn.textContent = 'Create game';
    } finally {
        L.busy = false;
    }
}

async function joinGame(raw) {
    const code = (raw || '').trim().toUpperCase();
    if (code.length !== 5) { toast('Game codes are 5 letters and numbers', 'warn'); return; }
    if (seatFor(code)) { enterGame(code); return; }
    if (L.busy) return;
    L.busy = true;
    try {
        const res = await sessionApi.join(code, nameValue(), profileLink());
        L.code = code;
        L.playerId = res.playerId;
        rememberSeat(code, res.playerId);
        setGameUrl(code);
        apply(res.sessionData);
        schedulePoll();
    } catch (e) {
        if (L.view === 'join') renderJoin(code, e.message);
        else toast(e.status === 404 ? `No game with code ${code}` : e.message, 'error', 5000);
    } finally {
        L.busy = false;
    }
}

function renderJoin(code, error = '') {
    stopPoll();
    L.view = 'join';
    L.code = code;
    const btn = el('button', { class: 'btn btn-gold btn-big', id: 'join-confirm', type: 'button', onclick: () => joinGame(code) }, 'Join game');
    const input = nameInput('join-name');
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') joinGame(code); });
    swapScreen(L.app, el('div', { class: 'flow' }, brandBar(),
        el('main', { class: 'center-screen join-screen' },
            el('div', { class: 'code-badge large' }, code),
            el('h1', {}, 'Join this game'),
            error ? el('div', { class: 'notice error', role: 'alert' }, error) : null,
            el('div', { class: 'join-form' }, input, btn),
            el('a', { class: 'muted small', href: './' }, 'Start your own game instead'))));
    input.focus();
}

function renderMissing(code) {
    stopPoll();
    L.view = 'missing';
    swapScreen(L.app, el('div', { class: 'flow' }, brandBar(),
        el('main', { class: 'center-screen' },
            el('h1', {}, 'Game not found'),
            el('p', { class: 'muted' }, `There's no game with code ${code}. It may have expired.`),
            el('a', { class: 'btn btn-gold', href: './' }, 'Start a new game'))));
}

// ======================================================================
// POLLING + ROUTING
// ======================================================================
function stopPoll() { clearTimeout(L.pollTimer); L.pollTimer = null; }

function schedulePoll(ms = POLL_MS) {
    clearTimeout(L.pollTimer);
    L.pollTimer = setTimeout(poll, ms);
}

async function poll() {
    if (!L.code || !L.playerId || L.view === 'draft') return;
    try {
        const session = await sessionApi.get(L.code);
        L.failures = 0;
        $('#conn-banner')?.remove();
        apply(session);
    } catch (e) {
        L.failures += 1;
        if (e.status === 404 && L.failures >= 3) { renderMissing(L.code); return; }
        if (L.failures >= 2 && !$('#conn-banner')) {
            document.body.append(el('div', { id: 'conn-banner', role: 'status' }, 'Reconnecting to the game server…'));
        }
    }
    if (L.view !== 'draft') schedulePoll(L.failures ? Math.min(5000, POLL_MS * (L.failures + 1)) : POLL_MS);
}

const me = () => L.session?.players.find((p) => p.id === L.playerId) || null;
const activePlayers = () => (L.session?.players || []).filter((p) => !p.isKicked);
const isHost = () => L.session?.hostId === L.playerId;
const playerLabel = (p) => (p.id === L.playerId ? `${p.name} (you)` : p.name);

function apply(session) {
    if (L.view === 'draft') return;     // the draft owns the page now (late responses are ignored)
    // Presence (`online`) is only computed on reads; keep the last known flags across write responses.
    const known = new Map((L.session?.players || []).map((p) => [p.id, p.online]));
    for (const p of session.players || []) if (p.online === undefined) p.online = known.get(p.id) ?? true;
    L.session = session;
    if (session.serverNow) L.clockOffset = session.serverNow * 1000 - Date.now();
    const mine = me();
    if (!mine) { renderJoin(L.code, 'You are no longer in this game. Join again?'); return; }
    if (mine.isKicked) { renderKicked(); return; }
    startHeartbeat();
    if (session.draftId) { show('launch', mountLaunch, updateLaunch); return; }
    const state = session.state;
    if (state === 'waiting' || state === 'rolling') show('lobby', mountLobby, updateLobby);
    // Everyone locked in (the commander timer may have locked in for you while you were still
    // looking at your perks): go straight to the launch, which starts the draft.
    else if (state === 'complete' || state === 'drafting') show('launch', mountLaunch, updateLaunch);
    // Perks are dealt: everyone reads theirs and readies up; commander selection starts for all at once.
    else if (state === 'perks') show('perks', mountPerks, updatePerks);
    else show('commander', mountCommander, updateCommander);
    renderHostAway();
}

/** If the host vanished (closed the tab, lost wifi), anyone can take over so the game isn't stuck. */
function renderHostAway() {
    const s = L.session;
    const host = s.players.find((p) => p.id === s.hostId);
    const away = !isHost() && !s.draftId && (!host || host.isKicked || host.online === false);
    let banner = $('#host-away');
    if (!away) { banner?.remove(); return; }
    const flow = $('.flow');
    if (!flow) return;
    if (!banner) {
        banner = el('div', { id: 'host-away', class: 'host-away', role: 'status' },
            el('span', {}, `${host?.name || 'The host'} seems to be away.`),
            el('button', { class: 'btn btn-gold', type: 'button', onclick: claimHost }, 'Take over as host'));
        flow.querySelector('.flow-topbar')?.after(banner);
    }
}

async function claimHost() {
    try {
        apply(await sessionApi.claimHost(L.code, L.playerId));
        $('#host-away')?.remove();
        toast('You\'re the host now', 'gold');
        if (L.view === 'lobby') renderSettings();
    } catch (e) {
        toast(e.message, 'warn');
        poll();
    }
}

function show(view, mount, update) {
    if (L.view !== view) {
        L.view = view;
        mount();
    }
    update();
}

function renderKicked() {
    stopPoll();
    L.view = 'kicked';
    swapScreen(L.app, el('div', { class: 'flow' }, brandBar(),
        el('main', { class: 'center-screen' },
            el('h1', {}, 'You were removed from this game'),
            el('p', { class: 'muted' }, 'The host removed you. You can rejoin if it was a mistake.'),
            el('div', { class: 'row-gap' },
                el('button', { class: 'btn btn-gold', type: 'button', onclick: () => enterGame(L.code, L.playerId) }, 'Rejoin'),
                el('a', { class: 'btn', href: './' }, 'Leave')))));
}

// ======================================================================
// LOBBY
// ======================================================================
function mountLobby() {
    document.title = `Lobby ${L.code} · Commander Draft`;
    const link = gameLink(L.code);
    swapScreen(L.app, el('div', { class: 'flow lobby' },
        brandBar(el('div', { class: 'code-badge', title: 'Game code' }, L.code)),
        steps(0),
        el('main', { class: 'lobby-main' },
            el('section', { class: 'panel-card lobby-players' },
                el('div', { class: 'panel-head' }, el('h2', {}, 'Players'), el('span', { class: 'muted', id: 'player-count' })),
                el('ul', { class: 'player-list', id: 'player-list' }),
                el('div', { class: 'invite' },
                    el('div', { class: 'invite-label' }, 'Invite friends with this link'),
                    el('div', { class: 'invite-row' },
                        el('input', { type: 'text', readonly: true, value: link, 'aria-label': 'Game link', onfocus: (e) => e.target.select() }),
                        el('button', { class: 'btn', type: 'button', onclick: async () => { if (await copyText(link)) toast('Link copied'); } }, 'Copy')),
                    el('p', { class: 'muted small' }, 'Playing alone? Just press Start.')),
                el('div', { id: 'health-note' }),
                el('div', { class: 'lobby-start', id: 'lobby-start' })),
            el('section', { class: 'panel-card lobby-settings' },
                el('div', { class: 'panel-head' }, el('h2', {}, 'Game settings'), el('span', { class: 'muted small', id: 'settings-owner' })),
                el('div', { class: 'settings-grid', id: 'settings-grid' }),
                el('p', { class: 'muted small settings-summary', id: 'settings-summary' })))));
    renderSettings();
    checkHealth();
    syncPrefs();
}

function updateLobby() {
    const s = L.session;
    const players = activePlayers();
    $('#player-count').textContent = `${players.length} / ${MAX_PLAYERS}`;
    // Polling calls this every second: only rebuild the list when it changed, and only animate new players.
    const list = $('#player-list');
    const sig = JSON.stringify([s.hostId, isHost(), players.map((p) => [p.id, p.name, p.number, p.online, p.link?.user])]);
    const editing = document.activeElement?.classList.contains('name-edit');
    if (list.dataset.sig !== sig && !editing) {
        const seen = new Set((list.dataset.ids || '').split(',').filter(Boolean));
        list.dataset.sig = sig;
        list.dataset.ids = players.map((p) => p.id).join(',');
        list.replaceChildren(...players.map((p) => {
        const mine = p.id === L.playerId;
        return el('li', { class: `player-row ${mine ? 'you' : ''} ${seen.has(String(p.id)) ? '' : 'enter'}` },
            el('span', { class: 'player-avatar', style: { '--hue': String((p.number || 1) * 47 % 360) } }, (p.name || '?').slice(0, 1).toUpperCase()),
            mine ? el('input', { class: 'name-edit', type: 'text', maxlength: 20, value: p.name, 'aria-label': 'Your name',
                onchange: (e) => renameMe(e.target.value) }) : playerNameEl(p),
            p.online === false ? el('span', { class: 'tag tag-away', title: 'Hasn\'t checked in for a while' }, 'Away') : null,
            p.id === s.hostId ? el('span', { class: 'tag tag-gold' }, 'Host') : null,
            mine ? el('span', { class: 'tag' }, 'You') : null,
            isHost() && !mine ? el('button', { class: 'icon-btn', type: 'button', title: `Remove ${p.name}`, 'aria-label': `Remove ${p.name}`,
                onclick: () => kick(p) }, icon('close', 14)) : null);
        }));
    }
    // Keep the name box intact while it's being edited.
    const focused = document.activeElement;
    if (focused?.classList.contains('name-edit')) return;
    const grid = $('#settings-grid');
    if (!isHost() || grid?.dataset.host !== String(isHost())) renderSettings();
    renderStart();
}

function renderStart() {
    const host = $('#lobby-start');
    if (!host) return;
    const hostPlayer = L.session.players.find((p) => p.id === L.session.hostId);
    if (L.session.state === 'rolling') { host.replaceChildren(el('div', { class: 'waiting-line' }, el('span', { class: 'spinner small' }), ' Rolling perks…')); return; }
    if (isHost()) {
        const n = activePlayers().length;
        host.replaceChildren(el('button', { class: 'btn btn-gold btn-big btn-wide', id: 'start-game', type: 'button', onclick: startGame },
            n === 1 ? 'Start solo game' : `Start game with ${n} players`));
    } else {
        host.replaceChildren(el('div', { class: 'waiting-line' }, el('span', { class: 'pulse-dot' }), ` Waiting for ${hostPlayer?.name || 'the host'} to start…`));
    }
}

async function renameMe(name) {
    const clean = name.trim().slice(0, 20);
    if (!clean) return;
    localStorage.setItem(NAME_KEY, clean);
    try { apply(await sessionApi.updateName(L.code, L.playerId, clean)); } catch (e) { toast(e.message, 'error'); }
}

async function kick(p) {
    if (!confirm(`Remove ${p.name} from the game?`)) return;
    try { apply((await sessionApi.kick(L.code, L.playerId, p.id)).sessionData); } catch (e) { toast(e.message, 'error'); }
}

async function startGame() {
    const btn = $('#start-game');
    if (btn) { btn.disabled = true; btn.textContent = 'Starting…'; }
    clearTimeout(L.settingsTimer);
    try {
        await flushSettings();
        apply(await sessionApi.start(L.code, L.playerId));
    } catch (e) {
        toast(e.message || 'Could not start', 'error', 5000);
        renderStart();
    }
}

// ---------- settings ----------
function currentSettings() {
    const st = L.session.settings || {};
    return { perksCount: st.perksCount ?? 3, commanderPeriod: st.commanderPeriod || 'month',
        commanderSeconds: st.commanderSeconds ?? 90, perksSeconds: st.perksSeconds ?? 20, draft: { ...DRAFT_DEFAULTS, ...(st.draft || {}) } };
}

function field(label, control, hint) {
    return el('label', { class: 'field' }, el('span', { class: 'field-label' }, label), control, hint ? el('span', { class: 'field-hint muted' }, hint) : null);
}

function select(id, options, value, disabled) {
    return el('select', { id, disabled }, options.map(([v, t]) => el('option', { value: String(v), selected: String(v) === String(value) }, t)));
}

function toggle(id, label, checked, disabled, hint) {
    return el('label', { class: 'toggle', title: hint || null },
        el('input', { id, type: 'checkbox', checked, disabled }), el('span', { class: 'toggle-ui', 'aria-hidden': 'true' }), el('span', {}, label));
}

/** One advanced option: its control, then a plain explanation of exactly what the system behind it does. */
function option(control, ...paragraphs) {
    return el('div', { class: 'adv-option' }, control, el('div', { class: 'adv-desc' }, ...paragraphs.map((t) => el('p', {}, t))));
}

function advToggle(id, label, checked, ro, ...paragraphs) {
    return option(toggle(id, label, checked, ro), ...paragraphs);
}

function advGroup(title, ...options) {
    return el('section', { class: 'adv-group' }, el('h3', {}, title), ...options);
}

// Advanced settings: key -> how to read it from the form. Anything not listed here is a basic setting.
const ADVANCED_FIELDS = {
    spellRounds: ['#set-spells', 'num'], landRounds: ['#set-lands', 'num'], landSeconds: ['#set-land-time', 'num'],
    buildSeconds: ['#set-build', 'num'], optionsPerRound: ['#set-options', 'num'], balance: ['#set-balance', 'value'],
    includeGameChangers: ['#set-gc', 'check'], solRingGameChanger: ['#set-solring', 'check'], noExtraTurns: ['#set-noturns', 'check'],
    offColorFetchFilter: ['#set-fetch', 'check'], thinCounterspells: ['#set-counters', 'check'], weightInclusion: ['#set-w-inclusion', 'check'], weightSynergy: ['#set-w-synergy', 'check'],
    weightPrice: ['#set-w-price', 'check'], typeBalance: ['#set-w-types', 'check'], rampCurve: ['#set-w-ramp', 'check'],
    roundVariety: ['#set-w-variety', 'check'], adaptive: ['#set-adaptive', 'check'], commanderFit: ['#set-cmd-fit', 'check'],
    popularityCurve: ['#set-cmd-curve', 'check'], specialRounds: ['#set-special', 'check'], specialFrequency: ['#set-special-freq', 'value'],
    specialExtraTime: ['#set-special-time', 'check'], hints: ['#set-hints', 'check'],
    newCommanderBias: ['#set-new-cmd', 'value'], newCardBias: ['#set-new-cards', 'value'], tutorRate: ['#set-tutors', 'value'], blessings: ['#set-blessings', 'check'],
};

function changedAdvanced(draft) {
    // Card picks follow the deck size, so they only count as changed when they differ from that.
    const base = { ...DRAFT_DEFAULTS, spellRounds: recommendedSpells(draft.deckSize) };
    const off = new Set(draft.disabledSpecials || []);
    const specials = SPECIAL_TYPES.filter(([k]) => off.has(k) !== DEFAULT_OFF.has(k)).length;
    return Object.keys(ADVANCED_FIELDS).filter((k) => String(draft[k]) !== String(base[k])).length + specials;
}

function renderSettings() {
    const grid = $('#settings-grid');
    if (!grid) return;
    const host = isHost();
    const { perksCount, draft, commanderPeriod, commanderSeconds, perksSeconds } = currentSettings();
    const ro = !host;
    const off = new Set(draft.disabledSpecials || []);
    $('#settings-owner').textContent = host ? 'You\'re the host' : 'Set by the host';
    grid.dataset.host = String(host);
    const changed = changedAdvanced(draft);
    const advanced = el('details', { class: 'advanced-settings', id: 'advanced-settings', open: L.advancedOpen || null,
        ontoggle: (e) => { L.advancedOpen = e.target.open; } },
        el('summary', {}, 'Advanced settings',
            el('span', { class: 'muted small adv-count', id: 'adv-count' }, changed ? `${changed} changed from default` : 'All defaults')),
        el('p', { class: 'muted small adv-intro' }, 'Every rule that shapes the draft, each with what it does. The defaults are how the draft normally plays; turn things off for a plainer, more random draft.'),
        host ? el('button', { class: 'btn btn-quiet adv-reset', type: 'button', onclick: resetAdvanced }, 'Reset advanced to defaults') : null,

        advGroup('Draft length and timers',
            option(field('Card picks', el('input', { id: 'set-spells', type: 'number', min: 1, max: 99, value: draft.spellRounds, disabled: ro })),
                'How many non-land picks the draft has. Special rounds count toward this number. It follows the deck size (40 picks for 60 cards, 64 for 100) until you change it yourself. You draft more cards than the deck needs and cut the weakest at the end.'),
            option(field('Land picks', el('input', { id: 'set-lands', type: 'number', min: 0, max: 15, value: draft.landRounds, disabled: ro })),
                'Picks after the card picks where every offer is a nonbasic land in your colors (duals, utility lands, fetches). Basic lands are added for free during deck building to fill the rest of your mana base.'),
            option(field('Cards per offer', select('set-options', [[2, '2 cards'], [3, '3 cards'], [4, '4 cards'], [5, '5 cards']], draft.optionsPerRound ?? 3, ro)),
                'How many cards you choose between each pick. Perks that add extra options stack on top of this.'),
            option(field('Land pick timer', select('set-land-time', [[5, '5 seconds'], [10, '10 seconds'], [15, '15 seconds'], [20, '20 seconds'], [30, '30 seconds'], [0, 'No timer']], draft.landSeconds ?? 10, ro)),
                'Seconds per land pick. When it runs out you get the offered land the most decks with your commander play.'),
            option(field('Deck building', select('set-build', [[60, '1 minute'], [90, '1.5 minutes'], [120, '2 minutes'], [180, '3 minutes'], [0, 'No timer']], draft.buildSeconds, ro)),
                'Time at the end to cut cards and settle your basics. If it runs out, your deck is finished for you automatically.')),

        advGroup('Card pool: what can show up',
            advToggle('set-gc', 'Allow Game Changers', !!draft.includeGameChangers, ro,
                'Off (default): cards on the official Commander Game Changers list (Rhystic Study, Cyclonic Rift, Demonic Tutor…) are removed from every normal offer. The "Game Changer" special round still shows them on purpose.',
                'On: they are offered like any other card.'),
            advToggle('set-solring', 'Treat Sol Ring as a Game Changer', draft.solRingGameChanger !== false, ro,
                'Sol Ring is not on the official list, but it is the strongest mana rock in the format and lands in nearly every deck, so by default the draft treats it as one: when Game Changers are off, Sol Ring is never offered.',
                'Turn this off to let Sol Ring show up even with Game Changers off. Has no effect when Game Changers are allowed.'),
            advToggle('set-noturns', 'Ban extra-turn cards', draft.noExtraTurns !== false, ro,
                'Removes every card that takes an extra turn (Time Warp, Nexus of Fate, Expropriate… about 50 cards) from every offer, including special rounds. The list is rebuilt weekly from Scryfall, so new extra-turn cards are caught automatically.'),
            advToggle('set-counters', 'Thin out counterspells', draft.thinCounterspells !== false, ro,
                'Some commanders\' decks run a lot of counterspells (Eluge, Talrand, Baral), so drafting straight from their EDHREC page would hand you counterspells every few picks. With this on, only commanders with more counterspells than average are affected: an average blue commander\'s pool is about 5.3% counterspells (anything that counters a spell or ability), and pools above that are scaled down to that average, roughly 6 counterspells offered over a 40-pick draft. Eluge (about 9.5%), Talrand (13.5%) and Baral (34%) are brought down to 5.3%; average pools and below are left alone.',
                'Off: counterspells show up as often as the commander\'s decks play them.'),
            advToggle('set-fetch', 'Hide off-color fetch lands', draft.offColorFetchFilter !== false, ro,
                'A fetch land that searches for basic land types outside your colors (Verdant Catacombs in a red-green deck, which can only find a Forest) is mostly a worse land for you, so it is filtered out. Fetches that find any basic (Evolving Wilds, Fabled Passage) are always allowed.')),

        advGroup('How offers are chosen',
            el('p', { class: 'muted small adv-intro' }, 'Each pick, every eligible card for your commander gets a weight, and the offer is a weighted random draw. These rules each multiply that weight. With all of them off, every card on your commander\'s EDHREC page is equally likely.'),
            advToggle('set-w-inclusion', 'Favor cards your commander\'s decks actually play', draft.weightInclusion !== false, ro,
                'Uses the inclusion rate on your commander\'s EDHREC page (the share of its decks that run the card). Cards in at least 15% of decks get full weight. Below that, weight drops toward 0.2x for cards almost nobody plays with this commander. Very common staples (over 60%) are damped slightly, down to 0.75x at 100%, so the same few cards don\'t dominate.'),
            advToggle('set-w-synergy', 'Favor high-synergy cards', draft.weightSynergy !== false, ro,
                'EDHREC synergy measures how much more often a card is played with this commander than in other decks of its colors. Positive synergy raises the weight by up to 1.75x (at +50% synergy). Negative synergy, meaning generic cards this commander plays less than usual, lowers it down to 0.5x.'),
            advToggle('set-w-price', 'Make pricey cards rarer', draft.weightPrice !== false, ro,
                'Cards up to $6 are unaffected. Above that, weight is $6 divided by the price: $10 is 0.6x, $15 is 0.4x, $30 is 0.2x, $60 is 0.1x. This keeps the pool closer to what a typical deck can afford. Most special rounds ($$$, Blind Pick, New Cards…) draw their cards evenly and ignore these weights.'),
            advToggle('set-w-types', 'Balance card types', draft.typeBalance !== false, ro,
                'Your commander\'s EDHREC average deck has a typical type mix (for example 30% creatures, 15% instants). As offers go out, the draft tracks which types you\'ve been shown and gently nudges under-shown types up and over-shown ones down, from 0.8x to 1.25x, so the offers roughly follow that mix. It never makes up for card types you passed on.'),
            advToggle('set-w-ramp', 'Boost ramp that curves into your commander', draft.rampCurve !== false, ro,
                'If your commander costs 3 to 5 mana, ramp at the mana value that lets you cast it a turn early is 1.35x as likely: 2-mana ramp for 4-drops, 1- or 3-mana ramp for 3- and 5-drops.'),
            advToggle('set-w-variety', 'Mix card types within an offer', draft.roundVariety !== false, ro,
                'After the weighted draw, the draft prefers an offer of different card types (say a creature, an instant and an artifact) over three of the same type, whenever enough types were drawn. Off: the top draws are offered as they come.'),
            advToggle('set-adaptive', 'Adapt offers to your picks (Recommander)', draft.adaptive === true, ro,
                'Off by default. When on, after each pick your drafted cards are sent to Recommander, which scores the remaining pool for your deck. Cards it recommends get boosted and cards it doesn\'t list slowly fade (down to 0.5x). The effect grows over the first 15 picks and is weakened when Recommander knows few of the cards in your pool.',
                'It tends to help players who already drafted well, which widened skill gaps, so it starts off.'),
            advToggle('set-blessings', 'Blessings (Relentless Rats & co.)', draft.blessings !== false, ro,
                'Some cards break the one-copy rule ("A deck can have any number of cards named Relentless Rats"; Seven Dwarves up to 7, Nazgûl up to 9). If one is on your commander’s EDHREC page, you may be blessed with it when the draft starts, shown to the whole table on the countdown (Blessing of the Rat, of the Hare, of the Nazgûl). The chance is 25% plus 70% of the share of that commander’s decks running the card: Lord of the Nazgûl 83%, Marrow-Gnawer 78%, Finneas 67%, Baylen 48%, The Ur-Sphinx 44%, and about 30% where the card is a rare pick. 64 commanders qualify.',
                'Blessed: every card pick (special rounds too, not land picks) adds the card as a bonus option, until you reach its limit. Each copy is a pick, so 20 Hare Apparent take 20 picks. The first 3 picks include a card from the pile deck’s EDHREC page (rabbit payoffs, rat lords); after that, the more copies you take, the more of each offer comes from that archetype (half at 4 copies, at most all but one card). Off: these cards are offered like any other card, one copy only.'),
            option(field('Tutor rate', select('set-tutors', TUTOR_RATE, draft.tutorRate ?? 0.2, ro)),
                'Multiplies the offer weight of every card that searches your library for a nonland card: any-card tutors (Demonic Tutor, Diabolic Intent, transmute), card-type tutors (Worldly Tutor, Chord of Calling, Green Sun’s Zenith, Fabricate, Mystical Tutor, Survival of the Fittest), narrow toolbox tutors (Stoneforge Mystic, Ranger-Captain of Eos, aura and planeswalker tutors, "search for an Elf"), graveyard tutors (Entomb, Buried Alive), and lands or spells that also find a nonland card (Urza’s Saga, Archdruid’s Charm). About 550 cards.',
                'Not affected: land tutors (Cultivate, Three Visits, fetch lands, Crop Rotation) and cards that only find copies of themselves or a named card (Squadron Hawk). 0.2 (default) makes a tutor a fifth as likely as its EDHREC stats say; 0 never offers one; 1 leaves them alone. Normal offers only: special rounds show their lists as they are. Many of the strongest tutors are Game Changers, which are already left out unless Game Changers are on.'),
            option(field('Favor cards from new sets', select('set-new-cards', NEW_BIAS, draft.newCardBias || 'light', ro)),
                'Cards first printed in the 3 newest releases get the same multiplier as new commanders: at Light (default) 1.5x for the newest release, 1.23x and 1.1x for the two before; Normal is 2x / 1.45x / 1.2x; Strong 3x / 1.9x / 1.4x. Reprints do not count.'),
            option(field('Commander balancing', select('set-balance', BALANCE, draft.balance || 'light', ro)),
                'Each commander has a power score (from EDHREC bracket data, salt, card quality, mana values, tutors and engine text, rebuilt weekly). Compared with the other commanders at the table, a weaker commander\'s offers lean toward its most-played and pricier cards; a stronger one\'s lean toward its less-played, cheaper cards. It never adds generic staples or changes perks.',
                'Light is half strength (default), Full is full strength: at full, a weak commander\'s top cards come up about 2.7x as often. Off: no balancing. Solo drafts are never balanced. Hover the small dot on each commander on the locked-in screen to see its power.')),

        advGroup('Commander choices',
            advToggle('set-cmd-curve', 'Center commander choices on mid-popularity', draft.popularityCurve !== false, ro,
                'Random commanders come from the top 1,400 on EDHREC (in the "Commanders from" period). By default the pick is weighted on a bell curve centered on rank 600, so you mostly see solid, playable commanders rather than the same top 50 or obscure ones. Perks can shift the center.',
                'Off: every commander in the top 1,400 is equally likely.'),
            advToggle('set-cmd-fit', 'Show draft-unfriendly commanders less', draft.commanderFit !== false, ro,
                'Looks at how each commander\'s decks are actually built (EDHREC\'s theme tags). Counterspells, extra turns and combo only cost a commander a lot when they are THE way to build it, clearly ahead of its best other build: Baral, Kinnan or Narset come up about 40% as often, the most extreme about 30%. When there is a real alternative (Eluge and Talrand as spellslinger, Urza as artifacts), a popular unfun build costs only a little, 15% at most.',
                'Control gets a slight nudge at most (up to 30% when a commander is nearly always built as control). Stax is not held against anyone. Of the top 1,400 commanders about 15 drop below 60% and about 50 below 80%; over 85% are untouched. Rebuilt weekly.',
                'Off: they come up as often as their popularity says.'),
            option(field('Favor commanders from new sets', select('set-new-cmd', NEW_BIAS, draft.newCommanderBias || 'normal', ro)),
                'Commanders first printed in the 3 newest releases (with their Commander decks) come up more. Normal: the newest release is 2x as likely, the one before 1.45x, the third 1.2x; Light is 1.5x / 1.23x / 1.1x; Strong is 3x / 1.9x / 1.4x. Older commanders are untouched.',
                'New commanders also feel the popularity curve only halfway (their popularity moves halfway toward the average), so a big new hit shows up more than the curve alone allows, though still less than a mid-ranked new commander. At Normal about 1 roll in 6 includes a commander from the newest set (1 in 12 with this off). The release list is rebuilt weekly.')),

        advGroup('Special rounds',
            advToggle('set-special', 'Special rounds', draft.specialRounds !== false, ro,
                'Surprise rounds for the whole table at once ($$$ Round, Blind Pick, New Cards…). They replace normal card picks and count toward the pick total. From the third pick on, each pick has a chance to become one (never two in a row more than a third of the time). The last pick is always the Final Round.'),
            option(field('How often', select('set-special-freq', FREQUENCY, draft.specialFrequency || 'normal', ro)),
                'The chance each eligible pick becomes a special round. Normal gives about 16 special rounds in a 40-pick draft.'),
            advToggle('set-special-time', 'Extra reading time for unusual rounds', draft.specialExtraTime !== false, ro,
                'Silver-Border, Playtest, Conspiracy, Game Changer and Banned! rounds show cards most players haven\'t seen, so their pick timer is doubled. Off: every round uses the normal pick timer.'),
            option(el('div', { class: 'field' }, el('span', { class: 'field-label' }, 'Round types'),
                el('div', { class: 'special-types' }, SPECIAL_TYPES.map(([key, name, rarity]) => el('label', { class: `check rarity-${rarity}`, title: `${rarity[0].toUpperCase()}${rarity.slice(1)} special round` },
                    el('input', { type: 'checkbox', 'data-special': key, checked: !off.has(key), disabled: ro }), el('span', {}, name),
                    el('span', { class: 'rar-gem', 'aria-hidden': 'true' }))))),
                'Untick a type to never roll it; the others share its chances. Unticking every type leaves only the Final Round (if kept).')),

        advGroup('Helpers',
            advToggle('set-hints', 'Show drafting hints', draft.hints !== false, ro,
                'The tags on offered cards (Ramp, Fills a gap, Too many…) and the side panels that track your essentials, mana curve and card types against your commander\'s average deck. Off: just the cards and your pool, for a purist draft.')));

    grid.replaceChildren(
        host ? presetsBar() : null,
        field('Perks per player', select('set-perks', [[0, 'No perks'], ...[1, 2, 3, 4, 5, 6].map((n) => [n, `${n} perk${n > 1 ? 's' : ''}`])], perksCount, ro)),
        field('Commanders from', select('set-period', PERIODS, commanderPeriod, ro), 'Which EDHREC popularity ranking random commanders come from'),
        field('Perk reading time', select('set-perks-time', [[10, '10 seconds'], [20, '20 seconds'], [30, '30 seconds'], [45, '45 seconds'], [60, '1 minute'], [0, 'Until everyone is ready']], perksSeconds, ro),
            'Then everyone moves on to commanders, ready or not'),
        field('Commander timer', select('set-cmd-time', [[60, '1 minute'], [90, '1.5 minutes'], [120, '2 minutes'], [180, '3 minutes'], [0, 'No timer']], commanderSeconds, ro)),
        field('Deck size', select('set-deck', [[60, '60 cards'], [80, '80 cards'], [100, '100 cards']], draft.deckSize, ro)),
        field('Power level', select('set-bracket', BRACKETS, draft.bracket, ro), 'Which EDHREC decks the cards come from'),
        field('Pick timer', select('set-pick', [[10, '10 seconds'], [16, '16 seconds'], [20, '20 seconds'], [30, '30 seconds'], [45, '45 seconds'], [0, 'No timer']], draft.pickSeconds, ro)),
        advanced);
    if (host) {
        grid.querySelectorAll('select, input').forEach((node) => node.addEventListener('change', onSettingChange));
        $('#set-spells').addEventListener('input', () => { L.spellsTouched = true; });
    }
    updateSummary(draft);
}

function resetAdvanced() {
    const deck = Number($('#set-deck').value) || 60;
    for (const [key, [sel, kind]] of Object.entries(ADVANCED_FIELDS)) {
        const node = $(sel);
        const value = key === 'spellRounds' ? recommendedSpells(deck) : DRAFT_DEFAULTS[key];
        if (kind === 'check') node.checked = !!value; else node.value = String(value);
    }
    document.querySelectorAll('[data-special]').forEach((box) => { box.checked = !DEFAULT_OFF.has(box.dataset.special); });
    L.spellsTouched = false;
    onSettingChange({ target: {} });
}

function readSettings() {
    const num = (id, fallback) => { const v = parseInt($(id).value, 10); return Number.isFinite(v) ? v : fallback; };
    const bracketRaw = $('#set-bracket').value;
    const draft = {
        deckSize: num('#set-deck', 60), pickSeconds: num('#set-pick', 16),
        bracket: bracketRaw === 'any' ? 'any' : Number(bracketRaw),
        disabledSpecials: [...document.querySelectorAll('[data-special]')].filter((box) => !box.checked).map((box) => box.dataset.special),
    };
    for (const [key, [sel, kind]] of Object.entries(ADVANCED_FIELDS)) {
        draft[key] = kind === 'check' ? $(sel).checked : kind === 'num' ? num(sel, DRAFT_DEFAULTS[key]) : $(sel).value;
    }
    return { perksCount: num('#set-perks', 3), commanderPeriod: $('#set-period').value, commanderSeconds: num('#set-cmd-time', 90),
        perksSeconds: num('#set-perks-time', 20), draft };
}

function onSettingChange(e) {
    if (e.target.id === 'set-deck' && !L.spellsTouched) $('#set-spells').value = recommendedSpells(Number(e.target.value));
    const patch = readSettings();
    updateSummary(patch.draft);
    const count = $('#adv-count');
    if (count) { const n = changedAdvanced(patch.draft); count.textContent = n ? `${n} changed from default` : 'All defaults'; }
    clearTimeout(L.settingsTimer);
    L.settingsTimer = setTimeout(flushSettings, 250);
}

async function flushSettings() {
    if (!isHost() || !$('#settings-grid')) return;
    const patch = readSettings();
    try {
        const session = await sessionApi.updateSettings(L.code, L.playerId, patch);
        L.session = session;
        updateSummary(currentSettings().draft);
        rememberSettings(currentSettings());                 // your next game starts from these
    } catch (e) {
        toast(e.message, 'error');
    }
}

// ---------- presets: named settings you can load in any game you host ----------
async function applySettings(settings, message) {
    const full = withDefaults(settings);
    try {
        L.session = await sessionApi.updateSettings(L.code, L.playerId, full);
        L.spellsTouched = full.draft.spellRounds !== recommendedSpells(full.draft.deckSize);
        renderSettings();
        if (message) toast(message, 'gold');
        return true;
    } catch (e) { toast(e.message, 'error'); return false; }
}

function presetsBar() {
    const list = presets();
    const pick = el('select', { id: 'preset-pick', 'aria-label': 'Settings preset' },
        el('option', { value: '' }, list.length ? 'Load a preset…' : 'No presets yet'),
        list.map((p) => el('option', { value: p.name }, p.name)));
    pick.disabled = !list.length;
    const del = el('button', { class: 'btn btn-quiet small', type: 'button', disabled: true, title: 'Delete this preset',
        onclick: () => {
            const name = pick.value;
            if (!name || !confirm(`Delete the preset "${name}"?`)) return;
            deletePreset(name);
            renderSettings();
            toast(`Deleted "${name}"`);
        } }, icon('close', 14));
    pick.addEventListener('change', async () => {
        const preset = presets().find((p) => p.name === pick.value);
        del.disabled = !preset;
        if (preset && await applySettings(preset.settings, `Loaded "${preset.name}"`)) {
            rememberSettings(currentSettings());
            $('#preset-pick').value = preset.name;
            $('#preset-pick').nextElementSibling.disabled = false;
        }
    });
    return el('div', { class: 'presets-bar' },
        pick, del,
        el('button', { class: 'btn btn-quiet small', type: 'button', onclick: () => {
            const name = prompt('Name this preset (saving with an existing name replaces it):', pick.value || '');
            if (!name?.trim()) return;
            savePreset(name, currentSettings());
            renderSettings();
            $('#preset-pick').value = name.trim().slice(0, 40);
            toast(`Saved preset "${name.trim()}"`, 'gold');
        } }, icon('check', 14), 'Save as preset'),
        el('button', { class: 'btn btn-quiet small', type: 'button', title: 'Every setting back to the default; new games start from the defaults again',
            onclick: async () => {
                if (!confirm('Reset every setting to the defaults? New games will start from the defaults too.')) return;
                if (await applySettings(null, 'Settings reset to defaults')) forgetLastSettings();
            } }, 'Reset to defaults'));
}

function updateSummary(d) {
    const node = $('#settings-summary');
    if (!node) return;
    const lands = Math.floor(24 + (d.deckSize - 60) * 15 / 40 + 0.5);      // recommendedLandCount: 24 at 60, 39 at 100
    const cuts = Math.max(0, d.spellRounds + Math.min(d.landRounds, lands) - (d.deckSize - 1 - Math.max(0, lands - d.landRounds)));
    node.textContent = `${d.spellRounds} card picks + ${d.landRounds} land picks, then basics. With ~${lands} lands you'll cut about ${cuts} card${cuts === 1 ? '' : 's'} to reach ${d.deckSize}.`;
}

async function checkHealth() {
    // The local dev server is in-memory on purpose; only warn about real deployments.
    if (L.healthChecked || ['localhost', '127.0.0.1'].includes(location.hostname)) return;
    L.healthChecked = true;
    try {
        const health = await draftApi.health();
        if (health.multiplayerReady === false) {
            $('#health-note')?.replaceChildren(el('div', { class: 'notice warn small' },
                'Heads up: the game server is running without its database right now, so games may lose track of players.'));
        }
    } catch { /* best effort */ }
}

// ======================================================================
// PERKS
// ======================================================================
const PHASE_LABEL = { commander_selection: 'Commander', drafting: 'Draft' };

function perkCard(perk, i, { compact = false } = {}) {
    const rarity = (perk.rarity || 'common').toLowerCase();
    return el('article', { class: `perk-card rarity-${rarity} ${compact ? 'compact' : ''}`, style: { animationDelay: `${i * 140}ms` },
        title: compact ? `${perk.name}: ${perk.description || ''}` : null },
    el('div', { class: 'perk-top' },
        el('span', { class: 'perk-rarity' }, rarity),
        el('span', { class: `perk-phase phase-${perk.perkPhase === 'drafting' ? 'draft' : 'cmd'}` }, PHASE_LABEL[perk.perkPhase] || 'Draft')),
    el('div', { class: 'perk-icon', 'aria-hidden': 'true' }, perkIcon(perk, 30)),
    el('h3', { class: 'perk-name' }, perk.name),
    compact ? null : el('p', { class: 'perk-desc' }, perk.description || ''));
}

export function perkChips(perks) {
    return el('div', { class: 'perk-chips' }, (perks || []).map((p) => el('span', {
        class: `perk-chip rarity-${(p.rarity || 'common').toLowerCase()}`, title: `${p.name}: ${p.description || ''}`, tabindex: '0',
    }, perkIcon(p, 14), p.name)));
}

function mountPerks() {
    document.title = 'Your perks · Commander Draft';
    const mine = me();
    const perks = mine.perks || [];
    swapScreen(L.app, el('div', { class: 'flow perks' },
        brandBar(el('div', { class: 'code-badge' }, L.code)),
        steps(1),
        el('main', { class: 'perks-main' },
            el('header', { class: 'flow-head' },
                el('h1', {}, perks.length === 1 ? 'Your perk' : 'Your perks'),
                el('div', { class: 'perks-countdown', id: 'perks-countdown', hidden: true, role: 'timer', 'aria-label': 'Time to read your perks' },
                    el('div', { class: 'pc-num', id: 'perks-timer' }),
                    el('div', { class: 'pc-side' }, el('span', { class: 'pc-label' }, 'seconds to read'),
                        el('div', { class: 'pc-bar' }, el('div', { class: 'pc-fill', id: 'pc-fill' })))),
                el('p', { class: 'muted' }, 'Commander perks change which commanders you\'re offered. Draft perks kick in once the picks start. Ready up when you\'ve read them: commander selection starts once everyone is ready.')),
            perks.length ? el('div', { class: 'perk-hand' }, perks.map((p, i) => perkCard(p, i))) : el('p', { class: 'muted center' }, 'No perks for you this game.'),
            el('div', { class: 'ready-row', style: { animationDelay: `${perks.length * 140 + 200}ms` } },
                el('button', { class: 'btn btn-gold btn-big', id: 'perks-continue', type: 'button', onclick: perksSeen }, 'Ready'),
                el('div', { class: 'ready-board', id: 'ready-board', 'aria-live': 'polite' })),
            el('section', { class: 'table-perks', id: 'table-perks' }))));
    tickPerksTimer();
}

/** The backup timer: when it runs out, everyone goes to commander selection, ready or not. A big number
 * (redrawn only when the second changes) and a bar that drains on the compositor. */
function tickPerksTimer() {
    const box = $('#perks-countdown');
    if (!box || L.view !== 'perks') return;
    const deadline = L.session?.perksDeadline;
    box.hidden = !deadline;
    if (deadline) {
        const left = Math.max(0, deadline - serverNowMs() / 1000);
        const secs = Math.ceil(left);
        const num = $('#perks-timer');
        if (num.textContent !== String(secs)) {
            num.textContent = String(secs);
            num.classList.remove('tick');
            void num.offsetWidth;                 // restart the tick animation
            num.classList.add('tick');
        }
        box.classList.toggle('warn', left <= 10);
        box.classList.toggle('danger', left <= 5);
        const fill = $('#pc-fill');
        if (fill && fill.dataset.deadline !== String(deadline)) {
            fill.dataset.deadline = String(deadline);
            const total = Math.max(left, Number(L.session?.settings?.perksSeconds) || left || 1);
            fill.getAnimations().forEach((a) => a.cancel());
            fill.animate([{ transform: `scaleX(${left / total})` }, { transform: 'scaleX(0)' }], { duration: left * 1000, easing: 'linear', fill: 'forwards' });
        }
        if (left <= 0 && !L.perksExpiredPoll) { L.perksExpiredPoll = true; setTimeout(() => { L.perksExpiredPoll = false; poll(); }, 600); }
    }
    setTimeout(tickPerksTimer, 200);
}

function updatePerks() {
    const mine = me();
    const players = activePlayers();
    const waiting = players.filter((p) => !(p.hasSeenPerks || !(p.perks || []).length));
    const btn = $('#perks-continue');
    if (btn && mine.hasSeenPerks) {
        btn.disabled = true;
        btn.replaceChildren(icon('check', 18), waiting.length ? ` Ready · waiting for ${waiting.length}` : ' Ready');
    }
    const board = $('#ready-board');
    if (board) {
        const sig = players.map((p) => `${p.id}:${p.name}:${p.hasSeenPerks || !(p.perks || []).length}`).join('|');
        if (board.dataset.sig !== sig) {
            board.dataset.sig = sig;
            board.replaceChildren(...players.map((p) => {
                const ready = p.hasSeenPerks || !(p.perks || []).length;
                return el('span', { class: `ready-chip ${ready ? 'is-ready' : ''}`, title: ready ? `${p.name} is ready` : `${p.name} is reading their perks` },
                    ready ? icon('check', 13) : el('span', { class: 'ready-dot', 'aria-hidden': 'true' }),
                    p.id === L.playerId ? `${p.name} (you)` : p.name);
            }));
        }
    }
    if (isHost() && waiting.length && mine.hasSeenPerks && !$('#perks-skip') && board) {
        board.after(el('button', { class: 'btn btn-quiet small', id: 'perks-skip', type: 'button',
            onclick: async (e) => { e.target.disabled = true; try { apply(await sessionApi.forceAdvance(L.code, L.playerId)); } catch (err) { toast(err.message, 'error'); } } },
        'Start commander selection now'));
    }
    if (!waiting.length) $('#perks-skip')?.remove();
    const others = activePlayers().filter((p) => p.id !== L.playerId && (p.perks || []).length);
    const host = $('#table-perks');
    if (!host) return;
    host.replaceChildren(...(others.length ? [el('h2', {}, 'The rest of the table'),
        el('div', { class: 'table-perk-list' }, others.map((p) => el('div', { class: 'table-perk-row' },
            playerNameEl(p), perkChips(p.perks))))] : []));
}

async function perksSeen() {
    const btn = $('#perks-continue');
    btn.disabled = true;
    try {
        const res = await sessionApi.markPerksSeen(L.code, L.playerId);
        me().hasSeenPerks = true;
        apply(res?.sessionData || L.session);
    } catch (e) {
        toast(e.message, 'error');
        btn.disabled = false;
    }
}

// ======================================================================
// COMMANDER
// ======================================================================
function colorRule() {
    for (const p of me()?.perks || []) {
        const e = p.effects || {};
        if (e.colorFilterMode) return { mode: e.colorFilterMode, count: e.colorFilterCount || null, perk: p };
    }
    return null;
}

function colorRuleText(rule) {
    if (rule.mode === 'exclude') return `Choose ${rule.count || 1} color${(rule.count || 1) > 1 ? 's' : ''} your commander must not have.`;
    if (rule.mode === 'include') return `Choose ${rule.count || 1} color${(rule.count || 1) > 1 ? 's' : ''} your commander must have.`;
    return 'Choose your commander\'s exact colors. Choose none for a colorless commander.';
}

const commanderImage = (c) => c?.image_url || (c?.name ? `https://api.scryfall.com/cards/named?format=image&exact=${encodeURIComponent(c.name)}` : '');
const commanderArt = (c) => c?.art_crop || (c?.name ? `https://api.scryfall.com/cards/named?format=image&version=art_crop&exact=${encodeURIComponent(c.name)}` : '');

function mountCommander() {
    document.title = 'Choose your commander · Commander Draft';
    L.selected = null;
    swapScreen(L.app, el('div', { class: 'flow commander' },
        brandBar(el('div', { class: 'code-badge' }, L.code)),
        steps(2),
        el('main', { class: 'cmd-main' },
            el('header', { class: 'flow-head' },
                el('h1', {}, 'Choose your commander'),
                el('div', { class: 'cmd-timer', id: 'cmd-timer', hidden: true, role: 'timer' }),
                el('div', { id: 'my-perks' })),
            el('section', { class: 'cmd-stage', id: 'cmd-stage' }),
            el('aside', { class: 'panel-card cmd-table', id: 'cmd-table', 'aria-label': 'Other players' }))));
    const perks = me().perks || [];
    $('#my-perks').replaceChildren(perks.length ? perkChips(perks) : el('p', { class: 'muted' }, 'Pick the commander you want to draft around.'));
}

/** The commander timer runs from the moment the host starts: show it on the perks screen too. */
function startCommanderTimer() {
    if (L.session?.commanderDeadline && !L.timerRunning) {
        L.timerRunning = true;
        requestAnimationFrame(() => { L.timerRunning = false; tickCommanderTimer(); });
    }
}

function tickCommanderTimer() {
    const node = $('#cmd-timer');
    const deadline = L.session?.commanderDeadline;
    if (!node || !deadline || !['perks', 'commander'].includes(L.view)) return;
    const left = Math.max(0, deadline - Date.now() / 1000);
    const secs = Math.ceil(left);
    node.hidden = false;
    node.textContent = left > 0 ? `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, '0')} to choose` : 'Time\'s up: locking in…';
    node.classList.toggle('warn', left <= 20);
    node.classList.toggle('danger', left <= 5);
    // At zero, lock in whatever you selected (the server picks for you a few seconds later otherwise).
    if (L.view === 'commander' && left <= 0.3 && L.selected !== null && !me()?.commanderLocked && !L.autoLocked) {
        L.autoLocked = true;
        lockIn();
    }
    requestAnimationFrame(tickCommanderTimer);
}

function updateCommander() {
    const mine = me();
    startCommanderTimer();
    renderCommanderTable();
    const stage = $('#cmd-stage');
    if (mine.commanderLocked) {
        if (stage.dataset.mode === 'locked') return;
        stage.dataset.mode = 'locked';
        const c = mine.commanderData || {};
        requestAnimationFrame(() => burst($('.locked-card'), 50));
        stage.replaceChildren(el('div', { class: 'locked-in' },
            el('img', { class: 'locked-card', src: commanderImage(c), alt: c.name || 'Your commander' }),
            el('div', {},
                el('div', { class: 'eyebrow' }, 'Locked in'),
                el('h2', {}, c.name || 'Your commander'),
                el('p', { class: 'muted', id: 'locked-wait' }, 'Waiting for everyone else to choose…'))));
        return;
    }
    const rule = colorRule();
    if (!mine.commandersGenerated) {
        if (L.genError) return;     // showing the error until the player retries
        if (rule && !L.generating) {
            if (stage.dataset.mode !== 'colors') renderColorPicker(stage, rule);
            return;
        }
        if (stage.dataset.mode !== 'rolling') {
            stage.dataset.mode = 'rolling';
            // Five card backs riffle through a fan (pure CSS): commanders being shuffled and dealt.
            stage.replaceChildren(el('div', { class: 'rolling' }, el('div', { class: 'card-back-stack shuffling' },
                ...Array.from({ length: 5 }, (_, i) => el('div', { class: 'card-back', style: { '--i': String(i) } }))),
            el('p', { class: 'rolling-text' }, 'Rolling your commanders', el('span', { class: 'dots' }, el('i'), el('i'), el('i')))));
        }
        if (!rule) generate([]);
        return;
    }
    const sig = (mine.commanders || []).map((c) => c.name).join('|');
    if (stage.dataset.mode === 'choices' && stage.dataset.sig === sig) return;
    stage.dataset.mode = 'choices';
    stage.dataset.sig = sig;
    renderChoices(stage, mine.commanders || []);
}

function renderColorPicker(stage, rule) {
    stage.dataset.mode = 'colors';
    const needed = rule.count || null;
    const btn = el('button', { class: 'btn btn-gold btn-big', id: 'roll-commanders', type: 'button', disabled: true, onclick: () => generate([...L.colors]) }, 'Roll commanders');
    const refresh = () => {
        stage.querySelectorAll('.color-toggle').forEach((b) => b.setAttribute('aria-pressed', String(L.colors.has(b.dataset.color))));
        btn.disabled = needed ? L.colors.size !== needed : (rule.mode !== 'exact' && !L.colors.size);
        btn.textContent = rule.mode === 'exact' && !L.colors.size ? 'Roll colorless commanders' : 'Roll commanders';
    };
    stage.replaceChildren(el('div', { class: 'color-picker' },
        el('div', { class: 'eyebrow' }, perkIcon(rule.perk, 14), rule.perk.name),
        el('h2', {}, colorRuleText(rule)),
        el('div', { class: 'color-row' }, COLORS.map((c) => el('button', {
            class: 'color-toggle', type: 'button', 'data-color': c, 'aria-pressed': 'false', 'aria-label': COLOR_NAMES[c],
            onclick: () => {
                if (L.colors.has(c)) L.colors.delete(c);
                else {
                    if (needed && L.colors.size >= needed) L.colors.delete([...L.colors][0]);
                    L.colors.add(c);
                }
                refresh();
            },
        }, el('img', { src: manaSymbolUrl(c), alt: '', width: 44, height: 44 }), el('span', {}, COLOR_NAMES[c])))),
        btn));
    refresh();
}

async function generate(colors) {
    if (L.generating) return;
    L.generating = true;
    const stage = $('#cmd-stage');
    stage.dataset.mode = '';
    updateCommander();
    try {
        const res = await sessionApi.generateCommanders(L.code, L.playerId, colors);
        // Keep shuffling until the commanders' images are ready (at most 1.5s), so they deal in whole.
        const mine = (res.players || []).find((p) => p.id === L.playerId);
        await preloadImages((mine?.commanders || []).flatMap((c) => [commanderImage(c), c.image_back]), 1500);
        apply(res);
    } catch (e) {
        if (e.status === 409) {                 // the table is still reading perks: go back and wait with them
            stage.dataset.mode = '';
            poll();
            return;
        }
        L.genError = true;
        stage.dataset.mode = 'error';
        stage.replaceChildren(el('div', { class: 'rolling' },
            el('p', { class: 'error-text' }, e.message || 'Could not roll commanders'),
            el('button', { class: 'btn btn-gold', type: 'button', onclick: () => { stage.dataset.mode = ''; L.genError = false; updateCommander(); } }, 'Try again')));
    } finally {
        L.generating = false;
    }
}

function renderChoices(stage, commanders) {
    const lockBtn = el('button', { class: 'btn btn-gold btn-big', id: 'lock-commander', type: 'button', disabled: true, onclick: lockIn }, 'Choose a commander');
    stage.replaceChildren(
        el('div', { class: `cmd-options n${Math.min(commanders.length, 8)}`,
            // one row up to 5 cards, two rows beyond (extra-choice perks); CSS sizes the cards to fill the space
            style: { '--cols': String(commanders.length <= 5 ? commanders.length : Math.ceil(commanders.length / 2)),
                     '--rows': String(commanders.length <= 5 ? 1 : 2) } }, commanders.map((c, i) => el('button', {
            class: 'cmd-option', type: 'button', style: { animationDelay: `${i * 110}ms` }, 'data-index': String(i),
            'aria-label': `${c.name}${c.rank ? `, EDHREC rank ${c.rank}` : ''}`,
            onclick: () => {
                L.selected = i;
                // The server remembers it: if time runs out (even with this tab closed) this is the one locked in.
                sessionApi.selectCommander(L.code, L.playerId, i).catch(() => {});
                stage.querySelectorAll('.cmd-option').forEach((b) => b.classList.toggle('selected', Number(b.dataset.index) === i));
                lockBtn.disabled = false;
                lockBtn.textContent = `Lock in ${c.name.split(',')[0]}`;
            },
            ondblclick: () => { L.selected = i; lockIn(); },
        },
        c.image_back ? el('div', { class: 'cmd-faces' },
            el('img', { class: 'face front', src: commanderImage(c), alt: c.name, draggable: 'false' }),
            el('img', { class: 'face back', src: c.image_back, alt: `${c.name} (back face)`, draggable: 'false' }),
            // A span, not a button: it sits inside the commander's own button.
            el('span', { class: 'flip-btn', role: 'button', tabindex: '0', title: 'Show other face', 'aria-label': `Show other face of ${c.name}`,
                onclick: (e) => { e.stopPropagation(); e.currentTarget.closest('.cmd-option').classList.toggle('flipped'); },
                ondblclick: (e) => e.stopPropagation(),
                onkeydown: (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); e.currentTarget.click(); } },
            }, icon('refresh', 15)))
            : el('img', { src: commanderImage(c), alt: c.name, draggable: 'false' }),
        el('div', { class: 'cmd-option-meta' },
            el('span', { class: 'muted' }, c.rank ? `#${c.rank} on EDHREC` : ''))))),
        el('div', { class: 'cmd-actions' }, lockBtn));
    fitChoices();
    requestAnimationFrame(fitChoices);
    // Back after a reload: show the commander this player had selected.
    const prior = me()?.selectedCommanderIndex;
    if (L.selected === null && Number.isInteger(prior) && prior >= 0 && prior < commanders.length) {
        stage.querySelector(`.cmd-option[data-index="${prior}"]`)?.click();
    }
}

/**
 * Lay the commander choices out as big as the screen allows: try 1, 2 and 3 rows and keep whichever gives
 * the widest cards, with every row, its rank line and the Lock in button on screen. (Phones: two columns, by CSS.)
 */
function fitChoices() {
    const grid = document.querySelector('.cmd-options');
    if (!grid || innerWidth <= 640) return;
    const n = grid.children.length;
    const gap = 19;                    // 1.2rem
    const meta = 34;                   // rank line under each card
    const below = 110;                 // Lock in button + breathing room
    const availW = grid.parentElement.clientWidth;
    const top = grid.getBoundingClientRect().top + scrollY;
    const availH = Math.max(320, innerHeight - top - below);
    let best = null;
    for (let rows = 1; rows <= Math.min(3, n); rows++) {
        const cols = Math.ceil(n / rows);
        if (rows > 1 && Math.ceil(n / (rows - 1)) === cols) continue;          // same layout as one row fewer
        const byWidth = (availW - (cols - 1) * gap) / cols;
        const byHeight = ((availH - (rows - 1) * gap) / rows - meta) * (488 / 680);
        const w = Math.min(byWidth, byHeight, 420);
        if (!best || w > best.w + 4) best = { rows, cols, w };
    }
    grid.style.setProperty('--cols', String(best.cols));
    grid.style.setProperty('--rows', String(best.rows));
    grid.style.setProperty('--card-w', `${Math.max(140, Math.floor(best.w))}px`);
}
let fitTimer = 0;
addEventListener('resize', () => { cancelAnimationFrame(fitTimer); fitTimer = requestAnimationFrame(fitChoices); });

function burst(node, count = 40) {
    if (!node || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    const r = node.getBoundingClientRect();
    const colors = ['#f6d98a', '#e2b341', '#46c08a', '#4a90e2', '#ef5b5b', '#b58cf0'];
    for (let i = 0; i < count; i++) {
        const bit = el('i', { class: 'confetti-bit', style: { left: `${r.left + r.width / 2}px`, top: `${r.top + r.height / 2}px`, background: colors[i % colors.length] } });
        document.body.append(bit);
        const a = Math.random() * Math.PI * 2;
        const d = 80 + Math.random() * 200;
        bit.animate([{ transform: 'translate(0,0)', opacity: 1 },
            { transform: `translate(${Math.cos(a) * d}px, ${Math.sin(a) * d + 140}px) rotate(${Math.random() * 720}deg)`, opacity: 0 }],
        { duration: 1000 + Math.random() * 500, easing: 'cubic-bezier(.2,.7,.4,1)', fill: 'forwards' }).onfinish = () => bit.remove();
    }
}

async function lockIn() {
    if (L.selected === null) return;
    const btn = $('#lock-commander');
    if (btn) { btn.disabled = true; btn.textContent = 'Locking in…'; }
    try {
        apply(await sessionApi.lockCommander(L.code, L.playerId, L.selected));
    } catch (e) {
        toast(e.message, 'error');
        if (btn) { btn.disabled = false; btn.textContent = 'Lock in'; }
    }
}

function renderCommanderTable() {
    const host = $('#cmd-table');
    if (!host) return;
    const players = activePlayers();
    const waiting = players.filter((p) => !p.commanderLocked);
    if (players.length < 2) { host.hidden = true; return; }
    host.hidden = false;
    host.replaceChildren(...[
        el('div', { class: 'panel-head' }, el('h2', {}, 'Table'), el('span', { class: 'muted small' }, `${players.length - waiting.length} / ${players.length} ready`)),
        el('ul', { class: 'table-list' }, players.map((p) => {
            const c = p.commanderLocked ? p.commanderData : null;
            return el('li', { class: `table-row ${p.commanderLocked ? 'ready' : ''}` },
                el('span', { class: 'table-art', style: c ? { backgroundImage: `url("${commanderArt(c)}")` } : null }, c ? '' : '?'),
                el('div', { class: 'table-text' },
                    el('strong', {}, playerLabel(p)),
                    el('span', { class: 'muted small' }, c ? c.name : (p.online === false ? 'Away' : ((p.perks || []).length && !p.hasSeenPerks ? 'Looking at perks…' : 'Choosing…')))),
                p.commanderLocked ? el('span', { class: 'check' }, icon('check', 14)) : el('span', { class: 'pulse-dot' }));
        })),
        isHost() && waiting.length && me().commanderLocked ? el('button', { class: 'btn btn-quiet btn-wide small', type: 'button', onclick: forceAdvance,
            title: 'Players who haven\'t chosen get a random commander' }, `Don't wait (random commander for ${waiting.map((p) => p.name).join(', ')})`) : null,
    ].filter(Boolean));
}

async function forceAdvance() {
    if (!confirm('Give everyone who hasn\'t chosen yet a random commander and start the draft?')) return;
    try { apply(await sessionApi.forceAdvance(L.code, L.playerId)); } catch (e) { toast(e.message, 'error'); }
}

// ======================================================================
// LAUNCH (everyone locked in -> build the draft -> hand off)
// ======================================================================
function mountLaunch() {
    document.title = 'Starting the draft · Commander Draft';
    L.draftReady = null;
    const solo = activePlayers().length <= 1;
    swapScreen(L.app, el('div', { class: 'flow launch' },
        brandBar(el('div', { class: 'code-badge' }, L.code)),
        steps(3),
        el('main', { class: 'center-screen launch-main' },
            // Title and countdown sit above the cards, so nothing covers the commanders or their notes.
            el('div', { class: 'launch-head' },
                el('h1', {}, solo ? 'Locked in' : 'Everyone\'s locked in'),
                el('div', { class: 'launch-progress', id: 'launch-status' },
                    el('div', { class: 'launch-progress-label' },
                        el('span', { id: 'launch-count' }), el('span', { class: 'muted', id: 'launch-note' }, 'Building card pools from EDHREC')),
                    el('div', { class: 'launch-bar', role: 'progressbar', 'aria-label': 'Draft starting' }, el('div', { id: 'launch-fill' })))),
            el('div', { id: 'launch-error' }),
            el('div', { class: 'launch-lineup', id: 'launch-lineup', style: { '--n': String(Math.max(1, activePlayers().length)) } }))));
    const balanceNotes = [];
    const infos = [];
    $('#launch-lineup').replaceChildren(...activePlayers().map((p, i) => {
        const themes = el('div', { class: 'launch-themes' }, el('span', { class: 'muted small' }, 'Loading…'));
        const standing = el('div', { class: 'launch-standing' });
        // Power and balancing are debug information: hidden unless the player presses D.
        const debug = el('div', { class: 'launch-debug' });
        debug.hidden = !L.debug;
        balanceNotes.push(debug);
        infos.push(loadThemes(p, themes, standing));
        return el('figure', { class: `launch-player ${p.id === L.playerId ? 'you' : ''}`, 'data-pid': p.id, style: { animationDelay: `${i * 120}ms` } },
            el('div', { class: 'launch-name' }, p.id === L.playerId ? 'You' : p.name),
            el('div', { class: 'launch-card' },
                el('img', { src: commanderImage(p.commanderData), alt: p.commanderData?.name || 'Commander' })),
            debug,                                              // under the card, left-aligned
            el('figcaption', {}, standing, themes));
    }));
    Promise.all(infos).then((list) => showBalance(list, balanceNotes));
    tickLaunch(performance.now());
}

/** Same rule as the server (api/commander_power.balance_tilts): compared with the table's average power. */
function balanceTilts(powers, level) {
    const strength = BALANCE_STRENGTH[level] ?? 0;
    const known = powers.filter((p) => p != null);
    if (!strength || known.length < 2) return powers.map(() => 0);
    const mean = known.reduce((a, b) => a + b, 0) / known.length;
    return powers.map((p) => (p == null ? 0 : -strength * (p - mean)));
}

function showBalance(infos, boxes) {
    const level = currentSettings().draft.balance || 'light';
    const powers = infos.map((info) => info?.power ?? null);
    const known = powers.filter((p) => p != null);
    const mean = known.length ? known.reduce((a, b) => a + b, 0) / known.length : null;
    const tilts = balanceTilts(powers, level);
    const num = (x) => `${x >= 0 ? '+' : '−'}${Math.abs(x).toFixed(2)}`;
    infos.forEach((info, i) => {
        const tilt = tilts[i];
        // Card offer weight is multiplied by e^(tilt x card quality), quality -1 (fringe, cheap) .. +1 (top, pricey).
        boxes[i].replaceChildren(
            el('div', {}, `power ${info?.power == null ? 'unknown' : num(info.power)}`,
                mean == null ? '' : ` · table avg ${num(mean)}`),
            el('div', {}, `balance ${level} · tilt ${num(tilt)}`),
            el('div', {}, `top cards ×${Math.exp(tilt).toFixed(2)} · fringe ×${Math.exp(-tilt).toFixed(2)}`));
    });
}

// Debug information (commander power and balancing multipliers) on the locked-in screen: press D.
document.addEventListener('keydown', (e) => {
    if (e.key.toLowerCase() !== 'd' || e.ctrlKey || e.metaKey || e.altKey || e.repeat) return;
    if (e.target.closest?.('input, textarea, select, [contenteditable]')) return;
    L.debug = !L.debug;
    document.querySelectorAll('.launch-debug').forEach((box) => { box.hidden = !L.debug; });
});

/** "What does this deck do": the commander's most-played EDHREC themes (e.g. Voltron · Theft · Equipment),
 *  its EDHREC popularity rank and its power tier. Resolves to the info (or null). */
async function loadThemes(player, host, standing) {
    const commander = player.commanderUrl || player.commanderData?.edhrec_url || player.commanderData?.name || '';
    let info = null;
    try {
        info = await draftApi.commanderInfo(commander);
    } catch { /* leave it empty */ }
    const themes = info?.themes || [];
    host.replaceChildren(...(themes.length
        ? [el('div', { class: 'launch-theme-tags' }, themes.map((t) => el('span', { class: 'launch-theme' }, t)))]
        : [el('span', { class: 'muted small' }, 'No common themes on EDHREC')]));
    standing.replaceChildren(
        ...(info?.rank ? [el('span', { class: 'launch-rank' }, `#${Number(info.rank).toLocaleString()} on EDHREC`)] : []));
    return info;
}

// Server time (the launch countdown is the same for everyone).
const serverNowMs = () => Date.now() + (L.clockOffset || 0);

// Multiplayer: count down to the server's launchAt (card pools build meanwhile), then start the draft.
// Alone (or an old game without launchAt): the bar eases toward the end over the usual build time
// (~1 - e^(-t/6s), at most 95%) and the draft starts as soon as the pools are ready.
const LAUNCH_EASE_MS = 6000;
const LAUNCH_COUNTDOWN_MS = 20000;
function tickLaunch(started) {
    const fill = $('#launch-fill');
    if (!fill || L.view !== 'launch') return;
    if (fill.style.width !== '100%') { fill.style.transform = 'scaleX(0)'; fill.style.width = '100%'; }   // grows by scaling: no layout per frame
    const launchAt = (L.session?.launchAt || 0) * 1000;
    const left = launchAt - serverNowMs();
    const ready = L.draftReady;
    const count = $('#launch-count');
    const note = $('#launch-note');
    if (left > 0) {
        fill.style.transform = `scaleX(${Math.min(1, 1 - left / LAUNCH_COUNTDOWN_MS).toFixed(4)})`;
        count.textContent = `Draft starts in ${Math.ceil(left / 1000)}`;
        note.textContent = ready ? ' · card pools ready' : ' · building card pools from EDHREC';
    } else if (launchAt && !ready && activePlayers().length > 1) {
        fill.style.transform = 'scaleX(1)';
        count.textContent = 'Almost ready';
        note.textContent = -left > 20000 ? ' · EDHREC is slow right now, hang on…' : ' · finishing the card pools';
    } else if (!ready) {
        // Alone (no countdown): the bar eases toward the end while the pools build (usually 5-15 seconds).
        const elapsed = performance.now() - started;
        fill.style.transform = `scaleX(${Math.min(0.95, 1 - Math.exp(-elapsed / LAUNCH_EASE_MS)).toFixed(4)})`;
        count.textContent = '';
        note.textContent = elapsed > 20000 ? 'Still building card pools, EDHREC is slow right now…' : 'Building card pools from EDHREC';
    }
    // Archetype Focus games go straight to choosing archetypes (that screen has its own timer).
    if (ready && (left <= 0 || ready.phase === 'prep')) {
        handOff(ready.draftId);
        return;
    }
    requestAnimationFrame(() => tickLaunch(started));
}

function updateLaunch() {
    // The server already has the draft (maybe our own start request is stuck on a dropped connection,
    // e.g. a phone that was in the background): the regular session poll is enough to go.
    if (!L.draftReady && L.session?.draftId) {
        L.draftReady = { draftId: L.session.draftId, phase: null };
        revealBlessings(L.session.draftId);
    }
    if (!L.draftReady) startDraft();
}

/** The draft is built: show the table who was blessed (api/draft_engine.py roll_blessing). */
async function revealBlessings(draftId) {
    if (L.blessingsShown === draftId) return;
    L.blessingsShown = draftId;
    try {
        const state = await draftApi.state(draftId, L.playerId);
        for (const p of state.players || []) {
            const cap = p.blessing && document.querySelector(`.launch-player[data-pid="${p.id}"] figcaption`);
            if (cap) cap.prepend(el('div', { class: 'lineup-blessing', title: `${p.blessing.name}: a bonus option on every card pick` },
                icon('spark', 13), p.blessing.title));
        }
    } catch { /* the draft screen shows it too */ }
}

const START_STALL_MS = 30000;      // a start request this old is presumed lost: send another one
async function startDraft(attempt = 0) {
    if (L.draftReady || (L.launching && Date.now() - L.launchSent < START_STALL_MS)) return;
    L.launching = true;
    L.launchSent = Date.now();
    try {
        const res = await draftApi.startFromSession(L.code, L.playerId);
        L.launching = false;
        if (res.draftId) { L.draftReady = { draftId: res.draftId, phase: res.phase }; revealBlessings(res.draftId); return; }
        setTimeout(() => startDraft(attempt + 1), 2000);    // another player is building it
    } catch (e) {
        L.launching = false;
        if (attempt < 3 && e.status !== 409) { setTimeout(() => startDraft(attempt + 1), 1500 * (attempt + 1)); return; }
        const host = $('#launch-error');
        $('#launch-status')?.replaceChildren();
        host?.replaceChildren(el('p', { class: 'error-text' }, `Couldn't start the draft: ${e.message}`),
            el('button', { class: 'btn btn-gold', type: 'button', onclick: () => { host.replaceChildren(); startDraft(0); } }, 'Try again'));
    }
}

function handOff(draftId) {
    if (L.view === 'draft') return;
    const fill = $('#launch-fill');
    if (fill) fill.style.transform = 'scaleX(1)';
    L.view = 'draft';
    stopPoll();
    stopHeartbeat();
    L.onDraft(draftId, L.playerId, L.code);
}
