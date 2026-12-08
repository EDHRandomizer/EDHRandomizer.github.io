import { API_BASE } from '../apiBase.js?v=ab93b07c';
import { requestJson } from './http.js?v=ab93b07c';

const BASE = `${API_BASE}/draft`;
const request = (path, opts) => requestJson(`${BASE}${path}`, opts);
const q = (playerId) => `?player=${encodeURIComponent(playerId || '')}`;

export const draftApi = {
    startFromSession: (sessionCode, playerId) =>
        request('/start', { method: 'POST', body: { sessionCode, playerId }, timeout: 90000 }),
    commanderInfo: (commander) => request(`/commander-info?commander=${encodeURIComponent(commander || '')}`, { timeout: 12000 }),
    state: (draftId, playerId, includePool = false) =>
        request(`/state/${draftId}${q(playerId)}${includePool ? '&pool=1' : ''}`),
    prep: (draftId, playerId, archetype) =>
        request('/prep', { method: 'POST', body: { draftId, playerId, archetype }, timeout: 45000 }),
    pick: (draftId, playerId, round, index, index2 = null, indexes = null) =>
        request('/pick', { method: 'POST', body: { draftId, playerId, round, index, ...(index2 !== null ? { index2 } : {}), ...(indexes ? { indexes } : {}) } }),
    select: (draftId, playerId, round, index) =>
        request('/select', { method: 'POST', body: { draftId, playerId, round, index }, timeout: 6000 }),
    reroll: (draftId, playerId, round, seen) =>
        request('/reroll', { method: 'POST', body: { draftId, playerId, round, seen } }),
    table: (draftId, playerId) => request(`/table/${draftId}${q(playerId)}`, { timeout: 8000 }),
    playerPicks: (draftId, playerId, targetId) =>
        request(`/picks/${draftId}/${encodeURIComponent(targetId)}${q(playerId)}`, { timeout: 8000 }),
    saveBuild: (draftId, playerId, keepRounds, basics, commandTower) =>
        request('/save-build', { method: 'POST', body: { draftId, playerId, keepRounds, basics, commandTower }, timeout: 8000 }),
    finalize: (draftId, playerId, keepRounds, basics, commandTower, name) =>
        request('/finalize', { method: 'POST', body: { draftId, playerId, keepRounds, basics, commandTower, name } }),
    deck: (code) => request(`/deck/${encodeURIComponent(code)}`),
    flag: (body) => request('/flags', { method: 'POST', body, timeout: 10000 }),
    health: () => request('/health', { timeout: 6000 }),
};
