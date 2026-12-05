// Spectating: what the rest of the table is drafting, live but out of the way.
// The player chips in the top bar show each opponent's latest pick; clicking a chip opens
// a drawer with everything that player has drafted so far, sorted by mana value.
import { draftApi } from './api.js?v=481c5a5a';
import { isLand, manaCurve } from './deckMath.js?v=481c5a5a';
import { icon } from './icons.js?v=481c5a5a';
import { $, attachPreview, colHead, colorPipsHtml, curveChart, el, hidePreview } from './ui.js?v=481c5a5a';

const TABLE_MS = 2500;
const DRAWER_MS = 3000;

const T = { ctx: null, data: null, timer: null, openId: null, drawerTimer: null, drawerData: null };

/** ctx: { draftId, playerId, phase(): string, onUpdate(): void } */
export function startTable(ctx) {
    T.ctx = ctx;
    if (!T.timer) refresh();
}

export function stopTable() {
    clearTimeout(T.timer);
    T.timer = null;
}

async function refresh() {
    clearTimeout(T.timer);
    T.timer = null;
    if (!T.ctx) return;
    try {
        T.data = await draftApi.table(T.ctx.draftId, T.ctx.playerId);
        T.ctx.onUpdate?.();
    } catch { /* spectating is best-effort */ }
    if (['prep', 'drafting', 'building'].includes(T.ctx.phase())) T.timer = setTimeout(refresh, TABLE_MS);
}

export const tablePlayer = (id) => T.data?.players.find((p) => p.id === id) || null;

/** The small "latest pick" thumbnail shown on an opponent's chip. */
export function latestPickThumb(id) {
    const info = tablePlayer(id);
    const card = info?.recent?.[0];
    if (!card) return null;
    const thumb = el('span', { class: 'chip-pick', title: `Latest pick: ${card.name}` }, el('img', { src: card.image, alt: '' }));
    attachPreview(thumb, card);
    return thumb;
}

// ---------- drawer ----------
export function openDrawer(playerId) {
    if (!T.ctx || playerId === T.ctx.playerId) return;
    T.openId = playerId;
    T.drawerData = null;
    let drawer = $('#spectate');
    if (!drawer) {
        drawer = el('aside', { id: 'spectate', class: 'drawer', role: 'dialog', 'aria-modal': 'false', tabindex: '-1' });
        document.body.append(drawer);
        document.addEventListener('keydown', (e) => { if (e.key === 'Escape' && T.openId) closeDrawer(); });
        // Stay out of the way: any click outside the drawer (other than on a player chip) closes it.
        document.addEventListener('click', (e) => {
            if (T.openId && !e.target.closest('#spectate, .player-chip, .card-preview')) closeDrawer();
        });
    }
    const info = tablePlayer(playerId);
    drawer.setAttribute('aria-label', `${info?.name || 'Player'}'s picks`);
    drawer.replaceChildren(drawerHead(info), el('div', { class: 'drawer-body' }, el('div', { class: 'spinner small' })));
    requestAnimationFrame(() => drawer.classList.add('open'));
    drawer.focus();
    loadDrawer();
}

export function closeDrawer() {
    T.openId = null;
    clearTimeout(T.drawerTimer);
    hidePreview();
    $('#spectate')?.classList.remove('open');
}

async function loadDrawer() {
    clearTimeout(T.drawerTimer);
    const id = T.openId;
    if (!id || !T.ctx) return;
    try {
        const data = await draftApi.playerPicks(T.ctx.draftId, T.ctx.playerId, id);
        if (T.openId !== id) return;
        const sig = data.cards.map((c) => c.round).join(',');
        if (sig !== T.drawerData?.sig) {
            T.drawerData = { ...data, sig };
            renderDrawer(data);
        }
    } catch { /* keep what we have */ }
    if (T.openId === id && ['prep', 'drafting', 'building'].includes(T.ctx.phase())) T.drawerTimer = setTimeout(loadDrawer, DRAWER_MS);
}

function drawerHead(info, data = null) {
    const p = data?.player || info || {};
    const cmd = p.commander || {};
    return el('header', { class: 'drawer-head', style: { backgroundImage: `linear-gradient(180deg, rgba(10,12,20,.2), rgba(10,12,20,.95)), url("${cmd.artCrop || ''}")` } },
        el('button', { class: 'icon-btn drawer-close', type: 'button', 'aria-label': 'Close', onclick: closeDrawer }, icon('close', 16)),
        el('div', { class: 'eyebrow' }, p.name || 'Player'),
        el('div', { class: 'drawer-cmd' }, cmd.name || '', el('span', { class: 'ci', html: colorPipsHtml(cmd.colorIdentity, 15) })),
        p.theme ? el('span', { class: 'tag tag-gold' }, icon('compass', 13), p.theme.name) : null);
}

function renderDrawer(data) {
    const drawer = $('#spectate');
    if (!drawer) return;
    const cards = data.cards || [];
    const spells = cards.filter((c) => !isLand(c));
    const cols = new Map();
    for (const c of cards) {
        const key = isLand(c) ? 'Lands' : (Math.floor(c.cmc || 0) >= 7 ? '7+' : String(Math.floor(c.cmc || 0)));
        if (!cols.has(key)) cols.set(key, []);
        cols.get(key).push(c);
    }
    const order = [...cols.keys()].sort((a, b) => (a === 'Lands') - (b === 'Lands') || parseInt(a, 10) - parseInt(b, 10));
    const newest = cards.reduce((m, c) => ((c.round % 1000) >= ((m?.round ?? -1) % 1000) ? c : m), null);
    drawer.replaceChildren(drawerHead(null, data), el('div', { class: 'drawer-body' },
        el('div', { class: 'drawer-stats muted small' }, `${cards.length} picks · ${spells.length} spells · ${cards.length - spells.length} lands`),
        spells.length ? curveChart(manaCurve(cards), { height: 36 }) : null,
        cards.length ? el('div', { class: 'drawer-cols' }, order.map((key) => el('section', { class: 'deck-col' },
            colHead(key === 'Lands' ? 'Lands' : `${key} mana`, cols.get(key).length),
            el('div', { class: 'stack' }, cols.get(key).map((c) => {
                const item = el('div', { class: `stack-card ${c === newest ? 'newest' : ''}`, title: c.name },
                    el('img', { src: c.image, alt: c.name, loading: 'lazy' }));
                attachPreview(item, c);
                return item;
            })))))
            : el('p', { class: 'muted' }, 'No picks yet.')));
}
