// Arena Draft hand-off from the multiplayer lobby (random_commander_game.html).
import { draftApi } from './api.js';

const STYLE = `
.arena-draft-panel { margin: 1rem auto 1.5rem; max-width: 860px; padding: 1.25rem 1.5rem; border-radius: 14px;
  background: #161c28; border: 1px solid rgba(226,179,65,.6); box-shadow: 0 10px 30px rgba(0,0,0,.35); text-align: center; color: #e8ecf4; }
.arena-draft-panel h3 { font-size: 1.35rem; margin: 0 0 .35rem; color: #f6d98a; }
.arena-draft-panel p { margin: 0 0 1rem; color: #c9d1e0; }
.arena-settings { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: .8rem; text-align: left; margin-bottom: 1rem; }
.arena-settings label { display: flex; flex-direction: column; gap: .3rem; font-size: .75rem; text-transform: uppercase; letter-spacing: .05em; color: #aab3c5; }
.arena-settings select, .arena-settings input[type=number] { padding: .45rem .5rem; border-radius: 6px; border: 1px solid #5a6167; background: #2a2f34; color: #fff; font-size: .95rem; }
.arena-settings .check { flex-direction: row; align-items: center; gap: .45rem; text-transform: none; font-size: .9rem; color: #fff; }
.arena-start { padding: .8rem 1.8rem; font-size: 1.05rem; font-weight: 700; border-radius: 10px; cursor: pointer;
  background: linear-gradient(180deg, #f0c75a, #c9952a); border: 1px solid #f4d27a; color: #1d1405; }
.arena-start:disabled { opacity: .6; cursor: wait; }
.arena-waiting { color: #f6d98a; font-weight: 600; }
.arena-error { color: #f8a5a5; margin-top: .6rem; min-height: 1.2em; }
.legacy-packs { margin-top: 1rem; }
.legacy-packs summary { cursor: pointer; text-align: center; color: #aab3c5; padding: .5rem; }
`;

export function goToDraft(draftId, playerId, sessionCode) {
    localStorage.setItem(`edh_draft_${draftId}`, playerId);
    const url = new URL('draft.html', location.href);
    url.search = new URLSearchParams({ draft: draftId, player: playerId, session: sessionCode || '' }).toString();
    if (location.search.includes('api=')) url.searchParams.set('api', new URLSearchParams(location.search).get('api'));
    location.assign(url.toString());
}

export function renderArenaDraftPanel(host, session, playerId) {
    if (!host) return;
    if (!document.getElementById('arena-draft-style')) {
        const style = document.createElement('style');
        style.id = 'arena-draft-style';
        style.textContent = STYLE;
        document.head.append(style);
    }
    const isHost = session.hostId === playerId;
    const players = session.players.filter((p) => !p.isKicked).length;

    if (!isHost) {
        host.innerHTML = `
            <h3>⚔️ Arena Draft</h3>
            <p>Every player drafts their own deck at the same time: pick 1 of 3 cards each round, on a shared timer.</p>
            <div class="arena-waiting">Waiting for the host to start the draft…</div>`;
        return;
    }

    host.innerHTML = `
        <h3>⚔️ Start the Arena Draft</h3>
        <p>${players} player${players === 1 ? '' : 's'} will draft at the same time: 1 of 3 cards per round, synced timer, then lands, basics and cuts.</p>
        <div class="arena-settings">
            <label>Deck size
                <select id="ad-deck-size"><option value="60" selected>60 cards</option><option value="80">80 cards</option><option value="100">100 cards</option></select></label>
            <label>Card picks <input id="ad-spell-rounds" type="number" min="1" max="99" value="40"></label>
            <label>Land picks <input id="ad-land-rounds" type="number" min="0" max="15" value="6"></label>
            <label>Pick timer
                <select id="ad-timer">
                    <option value="20">20 seconds</option><option value="30" selected>30 seconds</option><option value="45">45 seconds</option>
                    <option value="60">60 seconds</option><option value="90">90 seconds</option><option value="0">No timer</option>
                </select></label>
            <label>Power level
                <select id="ad-bracket">
                    <option value="any">Any</option><option value="2">Bracket 2 · Core</option><option value="3">Bracket 3 · Upgraded</option>
                    <option value="4">Bracket 4 · Optimized</option><option value="5">Bracket 5 · cEDH</option>
                </select></label>
            <label class="check"><input id="ad-gc" type="checkbox"> Include Game Changers</label>
        </div>
        <button class="arena-start" id="ad-start" type="button">⚔️ Start Arena Draft</button>
        <div class="arena-error" id="ad-error" role="alert"></div>`;

    const deckSize = host.querySelector('#ad-deck-size');
    const spellRounds = host.querySelector('#ad-spell-rounds');
    let touched = false;
    spellRounds.addEventListener('input', () => { touched = true; });
    deckSize.addEventListener('change', () => {
        if (!touched) spellRounds.value = Math.round((Number(deckSize.value) - 1) * 0.6) + 5;
    });

    host.querySelector('#ad-start').addEventListener('click', async (e) => {
        const btn = e.currentTarget;
        const err = host.querySelector('#ad-error');
        btn.disabled = true;
        btn.textContent = 'Building everyone’s card pools…';
        err.textContent = '';
        const bracket = host.querySelector('#ad-bracket').value;
        try {
            const res = await draftApi.startFromSession(session.sessionCode, playerId, {
                deckSize: Number(deckSize.value),
                spellRounds: Number(spellRounds.value),
                landRounds: Number(host.querySelector('#ad-land-rounds').value),
                pickSeconds: Number(host.querySelector('#ad-timer').value),
                bracket: bracket === 'any' ? 'any' : Number(bracket),
                includeGameChangers: host.querySelector('#ad-gc').checked,
            });
            goToDraft(res.draftId, playerId, session.sessionCode);
        } catch (ex) {
            err.textContent = ex.message || 'Could not start the draft';
            btn.disabled = false;
            btn.textContent = '⚔️ Start Arena Draft';
        }
    });
}
