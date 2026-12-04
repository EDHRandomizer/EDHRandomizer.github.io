// Client for the game lobby (api/sessions.py). A game is a lobby of 1-8 players.
import { API_BASE } from '../apiBase.js?v=39903666';
import { requestJson } from './http.js?v=39903666';

const BASE = `${API_BASE}/sessions`;
const post = (path, body, timeout) => requestJson(`${BASE}${path}`, { method: 'POST', body, timeout });

export const sessionApi = {
    create: (playerName, { perksCount, commanderPeriod, commanderSeconds, draft, link } = {}) =>
        post('/create', { playerName, perksCount, commanderPeriod, commanderSeconds, draftSettings: draft, link }),
    join: (sessionCode, playerName, link) => post('/join', { sessionCode, playerName, link }),
    rejoin: (sessionCode, playerId) => post('/rejoin', { sessionCode, playerId }),
    get: (sessionCode) => requestJson(`${BASE}/${encodeURIComponent(sessionCode)}`, { timeout: 10000 }),
    updateName: (sessionCode, playerId, playerName) => post('/update-name', { sessionCode, playerId, playerName }),
    updateSettings: (sessionCode, playerId, patch) => post('/update-settings', { sessionCode, playerId, ...patch }),
    start: (sessionCode, playerId) => post('/start', { sessionCode, playerId }),
    markPerksSeen: (sessionCode, playerId) => post('/mark-perks-seen', { sessionCode, playerId }),
    generateCommanders: (sessionCode, playerId, colors) =>
        post('/generate-commanders', { sessionCode, playerId, colors }, 60000),
    selectCommander: (sessionCode, playerId, index) => post('/select-commander', { sessionCode, playerId, index }, 8000),
    lockCommander: (sessionCode, playerId, index) => post('/lock-commander', { sessionCode, playerId, index }),
    forceAdvance: (sessionCode, playerId) => post('/force-advance', { sessionCode, playerId }),
    kick: (sessionCode, playerId, kickPlayerId) => post('/kick', { sessionCode, playerId, kickPlayerId }),
    heartbeat: (sessionCode, playerId) => post('/heartbeat', { sessionCode, playerId }, 8000),
    claimHost: (sessionCode, playerId) => post('/claim-host', { sessionCode, playerId }),
};
