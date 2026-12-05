// Optional sign-in with Google. It only keeps your finished decks and shows your draft stats: the game itself
// never looks at it, and nothing appears at all until the server has a Google Client ID configured.
import { API_BASE } from '../apiBase.js?v=621bea21';
import { requestJson } from './http.js?v=621bea21';
import { deckHistory } from './history.js?v=621bea21';
import { icon } from './icons.js?v=621bea21';
import { el, toast } from './ui.js?v=621bea21';

const TOKEN_KEY = 'edh_auth';
const PROFILE_KEY = 'edh_auth_profile';
const CONFIG_KEY = 'edh_auth_config';
const GIS_SRC = 'https://accounts.google.com/gsi/client';

const post = (path, body) => requestJson(`${API_BASE}/account${path}`, { method: 'POST', body, timeout: 12000 });

const read = (key, store = localStorage) => { try { return JSON.parse(store.getItem(key) || 'null'); } catch { return null; } };
const write = (key, value, store = localStorage) => {
    try { value == null ? store.removeItem(key) : store.setItem(key, JSON.stringify(value)); } catch { /* storage blocked */ }
};

export const account = {
    token: () => read(TOKEN_KEY),
    profile: () => read(PROFILE_KEY),
    signedIn: () => !!read(TOKEN_KEY),
};

// ---------------------------------------------------------------- config (is sign-in set up on the server?)
let configJob = null;
export function accountConfig() {
    const cached = read(CONFIG_KEY, sessionStorage);
    if (cached) return Promise.resolve(cached);
    configJob ||= requestJson(`${API_BASE}/account/config`, { timeout: 8000 })
        .then((c) => { write(CONFIG_KEY, c, sessionStorage); return c; })
        .catch(() => ({ enabled: false }));                 // an older server, or offline: no sign-in, no fuss
    return configJob;
}

// ---------------------------------------------------------------- state changes reach every account slot
const slots = new Set();
function changed() {
    for (const slot of [...slots]) {
        if (!slot.isConnected && slot.dataset.mounted) { slots.delete(slot); continue; }
        renderSlot(slot);
    }
    window.dispatchEvent(new CustomEvent('edh-account'));
}

function setSession(token, profile) {
    write(TOKEN_KEY, token);
    write(PROFILE_KEY, profile);
    changed();
}

/** A sign-in that the server no longer knows (expired, signed out elsewhere, account deleted). */
function dropSession() {
    write(TOKEN_KEY, null);
    write(PROFILE_KEY, null);
    changed();
}

async function signedInWith(result) {
    setSession(result.token, result.profile);
    // Bring along the decks this browser already remembers.
    const codes = deckHistory().map((d) => d.code);
    let imported = 0;
    if (codes.length) {
        try { imported = (await post('/claim', { token: result.token, codes })).saved.length; } catch { /* they can be saved later */ }
    }
    toast(`Signed in as ${result.profile.name}.${imported ? ` ${imported} deck${imported === 1 ? '' : 's'} from this browser saved to your account.` : ''}`, 'gold', 5000);
}

export async function signOut() {
    const token = account.token();
    dropSession();
    try { window.google?.accounts?.id?.disableAutoSelect(); } catch { /* not loaded */ }
    if (token) post('/signout', { token }).catch(() => {});
}

/** Save a finished deck to the account (no-op when signed out). Saving again updates an edited deck. */
export async function saveDeckToAccount(code) {
    const token = account.token();
    if (!token || !code) return false;
    try {
        const res = await post('/claim', { token, codes: [code] });
        return res.saved.includes(code);
    } catch (e) {
        if (e.status === 401) dropSession();
        return false;
    }
}

export async function accountRequest(path, body = {}) {
    const token = account.token();
    if (!token) throw Object.assign(new Error('Sign in to see this'), { status: 401 });
    try {
        return await post(path, { ...body, token });
    } catch (e) {
        if (e.status === 401) dropSession();
        throw e;
    }
}

/** Change your name in games or your linked Moxfield / Archidekt usernames. */
export async function updateProfile(changes) {
    const res = await accountRequest('/profile', changes);
    write(PROFILE_KEY, { ...account.profile(), ...res.profile });
    changed();
    return res.profile;
}

// Once per page: check the saved sign-in is still good (and pick up a new name or picture).
let checked = false;
function checkSession() {
    if (checked || !account.token()) return;
    checked = true;
    post('/me', { token: account.token() })
        .then((r) => { write(PROFILE_KEY, r.profile); changed(); })
        .catch((e) => { if (e.status === 401) dropSession(); });
}

// ---------------------------------------------------------------- Google Identity Services, loaded only on demand
let gisJob = null;
function loadGis() {
    gisJob ||= new Promise((resolve, reject) => {
        if (window.google?.accounts?.id) { resolve(); return; }
        const s = document.createElement('script');
        s.src = GIS_SRC;
        s.async = true;
        s.onload = () => resolve();
        s.onerror = () => { gisJob = null; reject(new Error('Could not load Google sign-in')); };
        document.head.append(s);
    });
    return gisJob;
}

let gisReady = false;
async function googleButton(host, clientId) {
    await loadGis();
    if (!gisReady) {
        window.google.accounts.id.initialize({
            client_id: clientId,
            callback: async (resp) => {
                try { await signedInWith(await post('/google', { credential: resp.credential })); } catch (e) { toast(e.message || 'Sign-in failed', 'error', 5000); }
            },
            auto_select: false,
            cancel_on_tap_outside: true,
        });
        gisReady = true;
    }
    window.google.accounts.id.renderButton(host, { theme: 'filled_black', size: 'large', shape: 'pill', text: 'signin_with', logo_alignment: 'left' });
}

// ---------------------------------------------------------------- the top-bar slot
/** The sign-in button / your avatar, for a top bar. Renders nothing when sign-in isn't set up. */
export function accountSlot() {
    const slot = el('div', { class: 'account-slot' });
    slots.add(slot);
    renderSlot(slot);
    requestAnimationFrame(() => { slot.dataset.mounted = '1'; });
    return slot;
}

let openPanel = null;
function closePanel() {
    openPanel?.remove();
    openPanel = null;
    document.removeEventListener('pointerdown', outside, true);
    document.removeEventListener('keydown', onEsc, true);
}
const outside = (e) => { if (openPanel && !openPanel.contains(e.target) && !e.target.closest('.account-btn')) closePanel(); };
const onEsc = (e) => { if (e.key === 'Escape') closePanel(); };

function showPanel(slot, ...content) {
    closePanel();
    openPanel = el('div', { class: 'account-panel', role: 'dialog', 'aria-label': 'Account' }, ...content);
    slot.append(openPanel);
    document.addEventListener('pointerdown', outside, true);
    document.addEventListener('keydown', onEsc, true);
}

async function renderSlot(slot) {
    const cfg = await accountConfig();
    if (!cfg.enabled) { slot.replaceChildren(); slot.hidden = true; return; }
    slot.hidden = false;
    const profile = account.profile();
    if (account.signedIn() && profile) {
        checkSession();
        const avatar = profile.picture
            ? el('img', { class: 'account-avatar', src: profile.picture, alt: '', referrerpolicy: 'no-referrer' })
            : el('span', { class: 'account-avatar account-initial' }, (profile.name || '?').slice(0, 1).toUpperCase());
        const btn = el('button', { class: 'btn btn-quiet account-btn', type: 'button', 'aria-haspopup': 'dialog', title: `Signed in as ${profile.name}`,
            onclick: () => (openPanel ? closePanel() : showPanel(slot,
                el('div', { class: 'account-who' }, avatar.cloneNode(true), el('div', {}, el('strong', {}, profile.name),
                    el('span', { class: 'muted small' }, profile.decks != null ? `${profile.decks} saved deck${profile.decks === 1 ? '' : 's'}` : 'Signed in'))),
                el('a', { class: 'btn account-link', href: 'decks.html' }, icon('cards', 16), 'My decks & stats'),
                el('a', { class: 'btn btn-quiet account-link', href: 'decks.html#profile' }, 'Name & linked accounts'),
                el('button', { class: 'btn btn-quiet account-link', type: 'button', onclick: () => { closePanel(); signOut(); } }, 'Sign out'))) },
        avatar, el('span', { class: 'account-name' }, profile.name));
        slot.replaceChildren(btn);
        return;
    }
    const btn = el('button', { class: 'btn btn-quiet account-btn', type: 'button', 'aria-haspopup': 'dialog',
        onclick: () => {
            if (openPanel) { closePanel(); return; }
            const host = el('div', { class: 'account-google' });
            showPanel(slot,
                el('strong', {}, 'Sign in (optional)'),
                el('p', { class: 'muted small' }, 'Keeps every deck you finish, on any device, with your draft stats. Playing works exactly the same without it.'),
                host,
                el('p', { class: 'muted tiny' }, 'We keep only your first name and profile picture: no email. ', el('a', { href: 'privacy.html' }, 'Privacy policy')));
            if (cfg.devLogin && !cfg.clientId) {
                host.append(el('button', { class: 'btn btn-gold', type: 'button', onclick: async () => {
                    closePanel();
                    try { await signedInWith(await post('/dev-login', { name: 'Dev player' })); } catch (e) { toast(e.message, 'error'); }
                } }, 'Dev sign-in (local only)'));
            } else {
                host.append(el('div', { class: 'spinner small' }));
                googleButton(host, cfg.clientId).then(() => host.querySelector('.spinner')?.remove())
                    .catch((e) => { host.replaceChildren(el('span', { class: 'error-text small' }, e.message)); });
            }
        } }, 'Sign in');
    slot.replaceChildren(btn);
}
