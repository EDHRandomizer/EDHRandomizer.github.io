import { API_BASE } from '../apiBase.js';

const BASE = `${API_BASE}/draft`;

async function request(path, { method = 'GET', body, timeout = 15000 } = {}) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeout);
    try {
        const res = await fetch(`${BASE}${path}`, {
            method,
            headers: body ? { 'Content-Type': 'application/json' } : undefined,
            body: body ? JSON.stringify(body) : undefined,
            signal: controller.signal,
            cache: 'no-store',
        });
        let data;
        try { data = await res.json(); } catch { data = { message: `HTTP ${res.status}` }; }
        if (!res.ok || data.error) {
            const err = new Error(data.message || `HTTP ${res.status}`);
            err.status = res.status;
            throw err;
        }
        return data;
    } catch (e) {
        if (e.name === 'AbortError') throw new Error('The server took too long to respond');
        throw e;
    } finally {
        clearTimeout(timer);
    }
}

export const draftApi = {
    startSolo: (playerName, commander, settings) =>
        request('/start', { method: 'POST', body: { solo: true, playerName, commander, settings }, timeout: 90000 }),
    startFromSession: (sessionCode, playerId, settings) =>
        request('/start', { method: 'POST', body: { sessionCode, playerId, settings }, timeout: 90000 }),
    state: (draftId, playerId, includePool = false) =>
        request(`/state/${draftId}?player=${encodeURIComponent(playerId || '')}${includePool ? '&pool=1' : ''}`),
    pick: (draftId, playerId, round, index) =>
        request('/pick', { method: 'POST', body: { draftId, playerId, round, index } }),
    saveBuild: (draftId, playerId, keepRounds, basics, commandTower) =>
        request('/save-build', { method: 'POST', body: { draftId, playerId, keepRounds, basics, commandTower }, timeout: 8000 }),
    finalize: (draftId, playerId, keepRounds, basics, commandTower, name) =>
        request('/finalize', { method: 'POST', body: { draftId, playerId, keepRounds, basics, commandTower, name } }),
    deck: (code) => request(`/deck/${encodeURIComponent(code)}`),
};
