// Client for the game lobby (api/sessions.py). A game is a lobby of 1-8 players.
import { API_BASE } from '../apiBase.js?v=ae1cc958';
import { requestJson } from './http.js?v=ae1cc958';

const BASE = `${API_BASE}/sessions`;
const post = (path, body, timeout) => requestJson(`${BASE}${path}`, { method: 'POST', body, timeout });

export const sessionApi = {
    create: (playerName, { perksCount, commanderPeriod, commanderSeconds, draft } = {}) =>
        post('/create', { playerName, perksCount, commanderPeriod, commanderSeconds, draftSettings: draft }),
    join: (sessionCode, playerName) => post('/join', { sessionCode, playerName }),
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
