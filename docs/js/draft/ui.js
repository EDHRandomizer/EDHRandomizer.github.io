// Shared DOM helpers for the draft pages.
import { parseManaCost } from './deckMath.js';

// Prices are hidden everywhere for now (kept for possible special "$$$" rounds later).
export const SHOW_PRICES = false;

export const $ = (sel, root = document) => root.querySelector(sel);
export const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

export function escapeHtml(s) {
    return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

export function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
        if (v === undefined || v === null || v === false) continue;
        if (k === 'class') node.className = v;
        else if (k === 'style' && typeof v === 'object') {
            for (const [prop, val] of Object.entries(v)) {
                if (prop.startsWith('--')) node.style.setProperty(prop, val);   // CSS custom properties
                else node.style[prop] = val;
            }
        }
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2), v);
        else if (k === 'html') node.innerHTML = v;
        else node.setAttribute(k, v === true ? '' : v);
    }
    for (const child of children.flat()) {
        if (child === null || child === undefined || child === false) continue;
        node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
}

/** Scryfall's mana symbol SVGs, e.g. {U/B} -> https://svgs.scryfall.io/card-symbols/UB.svg */
export function manaSymbolUrl(sym) {
    return `https://svgs.scryfall.io/card-symbols/${encodeURIComponent(sym.replace(/\//g, '').toUpperCase())}.svg`;
}

export function manaCostHtml(cost, size = 15) {
    const front = (cost || '').split('//')[0];
    return parseManaCost(front)
        .map((s) => `<img class="mana" src="${manaSymbolUrl(s)}" alt="{${escapeHtml(s)}}" width="${size}" height="${size}" loading="lazy">`)
        .join('');
}

export function colorPipsHtml(colors, size = 18) {
    const order = ['W', 'U', 'B', 'R', 'G'];
    const list = colors && colors.length ? [...colors].sort((a, b) => order.indexOf(a) - order.indexOf(b)) : ['C'];
    return list.map((c) => `<img class="mana" src="${manaSymbolUrl(c)}" alt="${c}" width="${size}" height="${size}">`).join('');
}

/** Fetch and decode images ahead of showing them, so cards appear whole instead of painting in.
 * Resolves when they're all ready, or after `waitMs` at the latest (a slow image never holds things up). */
const preloaded = new Map();
export function preloadImages(urls, waitMs = 0) {
    const jobs = [];
    for (const url of urls) {
        if (!url) continue;
        let job = preloaded.get(url);
        if (!job) {
            const img = new Image();
            img.decoding = 'async';
            img.src = url;
            job = (img.decode ? img.decode() : new Promise((ok) => { img.onload = ok; img.onerror = ok; })).catch(() => {});
            job.img = img;                  // keep the decoded image alive while it's likely to be shown
            preloaded.set(url, job);
            if (preloaded.size > 80) preloaded.delete(preloaded.keys().next().value);
        }
        jobs.push(job);
    }
    return Promise.race([Promise.all(jobs), new Promise((ok) => setTimeout(ok, waitMs))]);
}

export function formatPrice(price) {
    if (price === null || price === undefined || price === '') return '';
    const n = Number(price);
    return Number.isFinite(n) ? `$${n.toFixed(2)}` : '';
}

// ---------- floating card preview on hover ----------
let previewEl;
export function attachPreview(target, card, { tap = true, note = null } = {}) {
    if (!card || !card.image) return;
    target.addEventListener('mouseenter', (e) => showPreview(card, e, note));
    target.addEventListener('mousemove', movePreview);
    target.addEventListener('mouseleave', hidePreview);
    // Phones (no hover): a tap shows the card. Off where a tap already does something (build: cut a card).
    if (tap) {
        target.addEventListener('click', () => { if (matchMedia('(hover: none)').matches) showCardPopup(card, note); });
        target.style.cursor = 'pointer';
    }
}

/** A card shown full screen on top of everything. It goes away the moment you do anything else: a tap
 * anywhere (which only closes it, never presses what's underneath), a scroll, or a key. */
let popupEl = null;
export function showCardPopup(card, note = null) {
    hideCardPopup();
    const node = el('div', { class: 'card-popup', role: 'dialog', 'aria-label': card.name },
        el('div', { class: 'card-popup-cards' },
            el('img', { src: card.image, alt: card.name, draggable: 'false' }),
            card.imageBack ? el('img', { src: card.imageBack, alt: `${card.name} (back)`, draggable: 'false' }) : null),
        note ? noteNode(note) : null);
    const opened = performance.now();
    node.addEventListener('click', (e) => { e.stopPropagation(); if (performance.now() - opened > 300) hideCardPopup(); });
    node.addEventListener('touchmove', hideCardPopup, { passive: true });
    node.addEventListener('wheel', hideCardPopup, { passive: true });
    document.body.append(node);
    popupEl = node;
    addEventListener('keydown', hideCardPopup, { once: true, capture: true });
    addEventListener('scroll', hideCardPopup, { once: true, capture: true, passive: true });
    requestAnimationFrame(() => node.classList.add('show'));
}

export function hideCardPopup() {
    popupEl?.remove();
    popupEl = null;
}

/** A short explanation shown with a card (e.g. why the cut advisor picked it): { title, lines }. */
function noteNode(note) {
    return el('div', { class: 'preview-note' }, el('strong', {}, note.title),
        el('ul', {}, note.lines.map((line) => el('li', {}, line))));
}

function showPreview(card, e, note = null) {
    if (matchMedia('(hover: none)').matches) return;
    previewEl ??= document.body.appendChild(el('div', { class: 'card-preview', 'aria-hidden': 'true' }));
    previewEl.innerHTML = `<div class="preview-imgs"><img src="${card.image}" alt="">${card.imageBack ? `<img src="${card.imageBack}" alt="">` : ''}</div>`;
    if (note) previewEl.append(noteNode(note));
    previewEl.classList.add('show');
    movePreview(e);
}

function movePreview(e) {
    if (!previewEl) return;
    const w = previewEl.offsetWidth || 260;
    const h = previewEl.offsetHeight || 360;
    let x = e.clientX + 24;
    if (x + w > innerWidth - 8) x = e.clientX - w - 24;
    const y = Math.max(8, Math.min(innerHeight - h - 8, e.clientY - h / 2));
    previewEl.style.transform = `translate(${x}px, ${y}px)`;
}

export function hidePreview() {
    previewEl?.classList.remove('show');
}

// ---------- toasts ----------
export function toast(message, kind = 'info', ms = 3200) {
    let host = $('#toasts');
    if (!host) host = document.body.appendChild(el('div', { id: 'toasts', role: 'status', 'aria-live': 'polite' }));
    const t = el('div', { class: `toast toast-${kind}` }, message);
    host.append(t);
    requestAnimationFrame(() => t.classList.add('show'));
    setTimeout(() => { t.classList.remove('show'); setTimeout(() => t.remove(), 300); }, ms);
}

export async function copyText(text) {
    try {
        await navigator.clipboard.writeText(text);
        return true;
    } catch {
        const ta = el('textarea', { style: { position: 'fixed', opacity: '0' } });
        ta.value = text;
        document.body.append(ta);
        ta.select();
        const ok = document.execCommand('copy');
        ta.remove();
        return ok;
    }
}

/**
 * Small mana curve bar chart. `target` (same length as `curve`) draws a dashed marker per
 * column showing what a typical deck for this commander has at that mana value.
 */
export function curveChart(curve, { height = 56, label = true, target = null } = {}) {
    const max = Math.max(1, ...curve, ...(target || []));
    const lastLabel = (i) => (i === curve.length - 1 ? `${i}+` : String(i));
    return el('div', { class: 'curve', style: { height: `${height + (label ? 16 : 0)}px` }, role: 'img',
        'aria-label': `Mana curve: ${curve.map((n, i) => `${n} at ${lastLabel(i)}${target ? ` (typical ${Math.round(target[i])})` : ''}`).join(', ')}` },
        curve.map((n, i) => el('div', { class: 'curve-col', title: target ? `Mana value ${lastLabel(i)}: ${n} (typical ~${Math.round(target[i])})` : null },
            el('div', { class: 'curve-count' }, n ? String(n) : ''),
            el('div', { class: 'curve-track', style: { height: `${height}px` } },
                target ? el('div', { class: 'curve-target', style: { bottom: `${Math.round((target[i] / max) * height)}px` } }) : null,
                el('div', { class: 'curve-bar', style: { height: `${Math.round((n / max) * height)}px` } })),
            label ? el('div', { class: 'curve-label' }, lastLabel(i)) : null)));
}

/** Scale a target curve (8 buckets for the whole deck) to how far through the draft we are. */
export function scaledCurve(target, fraction) {
    return (target || []).map((n) => n * Math.max(0, Math.min(1, fraction)));
}
