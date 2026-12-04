// Your game settings: the last ones you used as host (new games start from them) and named presets.
// Kept in this browser; signed in, they are also kept in your account so they follow you to any device.
import { account, accountRequest } from './account.js?v=9eff7eb8';

const KEY = 'edh_settings_prefs';
const MAX_PRESETS = 30;

function readLocal() {
    try {
        const p = JSON.parse(localStorage.getItem(KEY) || 'null');
        return p && typeof p === 'object' ? { last: p.last || null, presets: Array.isArray(p.presets) ? p.presets : [], at: p.at || 0 } : null;
    } catch { return null; }
}
let prefs = readLocal() || { last: null, presets: [], at: 0 };

function persist(sync = true) {
    prefs.at = Date.now();
    try { localStorage.setItem(KEY, JSON.stringify(prefs)); } catch { /* storage blocked */ }
    if (sync) pushSoon();
}

let pushTimer = null;
function pushSoon() {
    if (!account.signedIn()) return;
    clearTimeout(pushTimer);
    pushTimer = setTimeout(() => { accountRequest('/prefs', { prefs }).catch(() => {}); }, 800);
}

/** Signed in: whichever copy (this browser's or the account's) changed last wins. */
let pulled = false;
export async function syncPrefs() {
    if (pulled || !account.signedIn()) return;
    pulled = true;
    try {
        const remote = (await accountRequest('/prefs')).prefs;
        if (remote && (remote.at || 0) > prefs.at) {
            prefs = { last: remote.last || null, presets: Array.isArray(remote.presets) ? remote.presets : [], at: remote.at };
            persist(false);
            window.dispatchEvent(new CustomEvent('edh-prefs'));
        } else if (prefs.at) {
            pushSoon();
        }
    } catch { pulled = false; }
}
window.addEventListener('edh-account', () => { pulled = false; syncPrefs(); });

export const lastSettings = () => prefs.last;
export function rememberSettings(settings) { prefs.last = settings; persist(); }
export function forgetLastSettings() { prefs.last = null; persist(); }

export const presets = () => prefs.presets;
export function savePreset(name, settings) {
    const clean = String(name).trim().slice(0, 40);
    if (!clean) return false;
    prefs.presets = [{ name: clean, settings }, ...prefs.presets.filter((p) => p.name !== clean)].slice(0, MAX_PRESETS);
    persist();
    return true;
}
export function deletePreset(name) { prefs.presets = prefs.presets.filter((p) => p.name !== name); persist(); }
