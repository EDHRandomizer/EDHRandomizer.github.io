// Hand-off from the multiplayer lobby (random_commander_game.html) to the Arena Draft.
// When every commander is locked in, each client shows the line-up and asks the server to
// start the draft. The server builds it exactly once; everyone is then sent to draft.html.
import { API_BASE } from '../apiBase.js';
import { draftApi } from './api.js';

const STYLE = `
.draft-settings-host { margin-top: 1rem; padding-top: 1rem; border-top: 1px solid rgba(255,255,255,.1); }
.dsh-title { font-weight: 600; margin-bottom: .6rem; }
.dsh-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); gap: .6rem; }
.dsh-grid label { display: flex; flex-direction: column; gap: .25rem; font-size: .75rem; text-transform: uppercase; letter-spacing: .04em; opacity: .85; }
.dsh-grid select, .dsh-grid input { padding: .4rem .45rem; border-radius: 6px; border: 1px solid #5a6167; background: #2a2f34; color: #fff; font-size: .9rem; }
.dsh-check { display: flex; align-items: center; gap: .45rem; margin-top: .55rem; font-size: .88rem; cursor: pointer; }
.draft-launch-section { background: #12161f !important; border: 1px solid rgba(226,179,65,.5); }
.launch { text-align: center; padding: 1rem .5rem 1.5rem; color: #e8ecf4; }
.launch h2 { font-size: 1.6rem; margin: 0 0 .3rem; color: #f6d98a; }
.launch p { margin: 0; color: #aab3c5; }
.launch-lineup { display: flex; gap: 1rem; justify-content: center; flex-wrap: wrap; margin: 1.4rem 0; }
.launch-player { width: 160px; animation: launchIn .5s ease both; }
.launch-player img { width: 100%; border-radius: 4.6%; box-shadow: 0 10px 30px rgba(0,0,0,.45); }
.launch-player .lp-name { font-weight: 700; margin-top: .45rem; }
.launch-player.you img { box-shadow: 0 10px 30px rgba(0,0,0,.45), 0 0 0 2px #e2b341; }
.launch-status { display: inline-flex; align-items: center; gap: .6rem; font-weight: 600; color: #f6d98a; }
.launch-spinner { width: 18px; height: 18px; border-radius: 50%; border: 2px solid #39445a; border-top-color: #e2b341; animation: launchSpin .8s linear infinite; }
.launch-error { color: #f8a5a5; margin-top: .8rem; }
.launch-retry { margin-top: .8rem; padding: .6rem 1.4rem; border-radius: 8px; border: 1px solid #f4d27a; background: linear-gradient(180deg, #f0c75a, #c9952a); color: #1d1405; font-weight: 700; cursor: pointer; }
@keyframes launchSpin { to { transform: rotate(360deg); } }
@keyframes launchIn { from { opacity: 0; transform: translateY(14px); } to { opacity: 1; transform: none; } }
`;

function ensureStyle() {
    if (document.getElementById('arena-draft-style')) return;
    const style = document.createElement('style');
    style.id = 'arena-draft-style';
    style.textContent = STYLE;
    document.head.append(style);
}
ensureStyle();

export function goToDraft(draftId, playerId, sessionCode) {
    if (window.__goingToDraft) return;
    window.__goingToDraft = true;
    localStorage.setItem(`edh_draft_${draftId}`, playerId);
    const url = new URL('draft.html', location.href);
    url.search = new URLSearchParams({ draft: draftId, player: playerId, session: sessionCode || '' }).toString();
    const api = new URLSearchParams(location.search).get('api');
    if (api) url.searchParams.set('api', api);
    location.assign(url.toString());
}

const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

let launching = false;

/** Show the commander line-up and start the draft (safe to call from every client, repeatedly). */
export function renderDraftLaunch(host, session, playerId) {
    if (!host) return;
    if (session.draftId) { goToDraft(session.draftId, playerId, session.sessionCode); return; }
    const players = session.players.filter((p) => !p.isKicked);
    const d = (session.settings || {}).draft || {};
    host.innerHTML = `
        <div class="launch">
            <h2>Everyone's locked in!</h2>
            <p>${d.spellRounds ?? 40} card picks + ${d.landRounds ?? 6} land picks · ${d.pickSeconds ? `${d.pickSeconds}s per pick` : 'no pick timer'} · ${d.deckSize ?? 60}-card decks</p>
            <div class="launch-lineup">
                ${players.map((p, i) => `
                    <div class="launch-player ${p.id === playerId ? 'you' : ''}" style="animation-delay:${i * 120}ms">
                        <img src="${esc(p.commanderData?.image_url || '')}" alt="${esc(p.commanderData?.name || 'Commander')}">
                        <div class="lp-name">${esc(p.id === playerId ? 'You' : p.name)}</div>
                    </div>`).join('')}
            </div>
            <div class="launch-status" id="launch-status"><span class="launch-spinner"></span> Building everyone's card pools…</div>
            <div id="launch-error"></div>
        </div>`;
    startDraft(session, playerId);
}

async function startDraft(session, playerId, attempt = 0) {
    if (launching) return;
    launching = true;
    try {
        const res = await draftApi.startFromSession(session.sessionCode, playerId);
        if (res.draftId) { goToDraft(res.draftId, playerId, session.sessionCode); return; }
        // 202: another player's request is building the draft; the lobby poll will redirect us.
        launching = false;
        setTimeout(() => startDraft(session, playerId, attempt + 1), 2500);
    } catch (e) {
        launching = false;
        const err = document.getElementById('launch-error');
        if (attempt < 3) {
            setTimeout(() => startDraft(session, playerId, attempt + 1), 1500 * (attempt + 1));
            return;
        }
        if (err) {
            err.innerHTML = `<div class="launch-error">Couldn't start the draft: ${esc(e.message)}</div><button class="launch-retry" type="button">Try again</button>`;
            err.querySelector('button').addEventListener('click', () => { err.innerHTML = ''; startDraft(session, playerId, 0); });
        }
        const status = document.getElementById('launch-status');
        if (status) status.textContent = '';
    }
}

// Warn before a game starts if the server can't keep multiplayer state (no Redis connected).
(async function checkServerStorage() {
    try {
        const res = await fetch(`${API_BASE}/draft/health`, { cache: 'no-store' });
        const health = await res.json();
        if (health.multiplayerReady !== false) return;
        const banner = document.createElement('div');
        banner.setAttribute('role', 'alert');
        banner.style.cssText = 'background:#7a2d2d;color:#fff;padding:.6rem 1rem;text-align:center;font-weight:600;font-size:.9rem';
        banner.textContent = 'Heads up: the game server is running without its database right now, so multiplayer games may lose track of players. Solo drafts still work.';
        document.body.prepend(banner);
    } catch {
        /* health check is best-effort */
    }
})();
