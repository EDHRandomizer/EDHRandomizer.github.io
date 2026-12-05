// Shared DOM helpers for the draft pages.
import { parseManaCost } from './deckMath.js?v=481c5a5a';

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
        else if (k.startsWith('on') && typeof v === 'function') { node.addEventListener(k.slice(2), v); node.__on = true; }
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
/** A deck column's header: "2 mana" shows the {2} mana symbol and the count reads "8×", centered at the thirds. */
export function colHead(title, count) {
    const m = /^(\d+)(\+?) mana$/.exec(title);
    const label = m
        ? el('span', { class: 'col-mv', title: `${m[1]}${m[2]} mana`, 'aria-label': `${m[1]}${m[2]} mana` },
            el('img', { class: 'mana', src: manaSymbolUrl(m[1]), alt: '', width: 22, height: 22 }), m[2] ? el('span', { class: 'col-plus' }, '+') : null)
        : el('span', { class: 'col-name' }, title);
    const n = String(count);
    return el('h3', { class: 'col-head' }, label, el('span', { class: 'count' }, /^\d+$/.test(n) ? `${n}×` : n));
}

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
    target.__on = true;          // (morphChildren keeps it only when its data-key says it's the same card)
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
                // Bars scale and the marker slides (transforms, so they glide on the GPU when the counts change).
                target ? el('div', { class: 'curve-target', style: { transform: `translateY(-${Math.round((target[i] / max) * height)}px)` } }) : null,
                el('div', { class: 'curve-bar', style: { height: `${height}px`, '--f': String(Math.max(2, Math.round((n / max) * height)) / height) } })),
            label ? el('div', { class: 'curve-label' }, lastLabel(i)) : null)));
}

/** Scale a target curve (8 buckets for the whole deck) to how far through the draft we are. */
export function scaledCurve(target, fraction) {
    return (target || []).map((n) => n * Math.max(0, Math.min(1, fraction)));
}


// ======================================================================
// Smooth updates: patch the DOM in place (so bars grow and numbers count instead of redrawing),
// and swap whole screens with a crossfade.
// ======================================================================
const reducedMotion = () => matchMedia('(prefers-reduced-motion: reduce)').matches;
const KEEP_CLASSES = new Set(['landing', 'absorb']);          // added by animations after a render: leave them be
const REPLAY_CLASSES = ['grew', 'reached', 'flash'];           // one-shot animations: restart them when asked again
const keyOf = (n) => (n.nodeType === 1 ? n.getAttribute('data-key') : null);

/**
 * Make `parent`'s children match `next` (as el() builds them), reusing the nodes already there:
 * matched by data-key where set, otherwise by position. Nodes with listeners are only reused when their
 * data-key matches (same card, same handlers); [data-transient] nodes (a "+1" in flight) are left alone.
 */
export function morphChildren(parent, next) {
    const nodes = next.flat().filter((n) => n !== null && n !== undefined && n !== false)
        .map((n) => (n instanceof Node ? n : document.createTextNode(String(n))));
    const olds = [...parent.childNodes].filter((o) => !(o.nodeType === 1 && o.hasAttribute('data-transient')));
    const keyed = new Map(olds.filter(keyOf).map((o) => [keyOf(o), o]));
    const unkeyed = olds.filter((o) => !keyOf(o));
    const used = new Set();
    let u = 0;
    const result = nodes.map((n) => {
        const k = keyOf(n);
        const o = k ? keyed.get(k) : unkeyed[u++];
        if (o && !used.has(o) && morphNode(o, n)) { used.add(o); return o; }
        return n;
    });
    olds.forEach((o) => { if (!used.has(o)) o.remove(); });
    let prev = null;
    for (const node of result) {
        const want = prev ? prev.nextSibling : parent.firstChild;
        if (node !== want) parent.insertBefore(node, want);
        prev = node;
    }
}

function morphNode(o, n) {
    if (o.nodeType !== n.nodeType) return false;
    if (o.nodeType === 3) { if (o.data !== n.data) tweenText(o, n.data); return true; }
    if (o.nodeType !== 1 || o.tagName !== n.tagName || /^(INPUT|SELECT|TEXTAREA)$/.test(o.tagName)) return false;
    if ((o.__on || n.__on) && !(keyOf(n) && keyOf(o) === keyOf(n))) return false;
    for (const { name } of [...o.attributes]) if (name !== 'class' && !n.hasAttribute(name)) o.removeAttribute(name);
    for (const { name, value } of [...n.attributes]) if (name !== 'class' && o.getAttribute(name) !== value) o.setAttribute(name, value);
    const keep = [...o.classList].filter((c) => KEEP_CLASSES.has(c));
    const want = [...n.classList, ...keep];
    if (REPLAY_CLASSES.some((c) => n.classList.contains(c) && o.classList.contains(c))) {
        o.setAttribute('class', want.filter((c) => !REPLAY_CLASSES.includes(c)).join(' '));
        void o.offsetWidth;             // restart the animation
    }
    if (want.length || o.hasAttribute('class')) {
        if (o.getAttribute('class') !== want.join(' ')) o.setAttribute('class', want.join(' '));
    }
    morphChildren(o, [...n.childNodes]);
    return true;
}

/** Text that changes only in its numbers ("12 / 40", "avg 3.50") counts to the new values. */
const tweens = new WeakMap();
export function tweenText(node, to) {
    cancelAnimationFrame(tweens.get(node) || 0);
    const NUM = /(-?\d+(?:\.\d+)?)/;
    const a = node.data.split(NUM);
    const b = to.split(NUM);
    const same = a.length === b.length && a.every((t, i) => (i % 2 ? true : t === b[i]));
    if (!same || reducedMotion() || document.hidden) { node.data = to; return; }
    const start = performance.now();
    const dur = 480;
    const step = (now) => {
        const t = Math.min(1, (now - start) / dur);
        const e = 1 - (1 - t) ** 3;
        node.data = b.map((tok, i) => {
            if (!(i % 2)) return tok;
            const decimals = (tok.split('.')[1] || '').length;
            const v = Number(a[i]) + (Number(tok) - Number(a[i])) * e;
            return t === 1 ? tok : v.toFixed(decimals);
        }).join('');
        if (t < 1) tweens.set(node, requestAnimationFrame(step));
    };
    tweens.set(node, requestAnimationFrame(step));
}

/** Where the player's commander shows on each screen: it glides from one to the next. */
const SHARED_COMMANDER = '.cmd-option.selected .face.front, .launch-player.you .launch-card img, #sidebar .cmd-art, #build-side .cmd-art, .prep-layout .cmd-art, .done-layout .cmd-art';
let lastShared = null;

function sharedRect(root) {
    const node = root?.querySelector?.(SHARED_COMMANDER);
    const r = node?.getBoundingClientRect();
    if (!r || !r.width || r.bottom < 0 || r.top > innerHeight) return null;
    const src = node.currentSrc || node.src || (getComputedStyle(node).backgroundImage.match(/url\("?(.*?)"?\)/) || [])[1];
    return src ? { left: r.left, top: r.top, width: r.width, height: r.height, src, radius: getComputedStyle(node).borderRadius, at: performance.now() } : null;
}

/** Replace a whole screen: the old one fades out on top while the new one rises in. */
export function swapScreen(host, ...nodes) {
    const old = host.firstElementChild;
    const shared = sharedRect(old);
    if (shared) lastShared = shared;
    if (reducedMotion() || document.hidden || !old) {
        host.replaceChildren(...nodes);
        return;
    }
    const r = old.getBoundingClientRect();
    const ghostWrap = document.createElement('div');
    ghostWrap.className = 'screen-ghost';
    ghostWrap.setAttribute('aria-hidden', 'true');
    ghostWrap.inert = true;
    const ghost = old.cloneNode(true);
    ghost.querySelectorAll('[id]').forEach((n) => n.removeAttribute('id'));
    ghost.removeAttribute('id');
    ghost.querySelector(SHARED_COMMANDER)?.style.setProperty('visibility', 'hidden');
    Object.assign(ghost.style, { position: 'absolute', left: `${r.left}px`, top: `${r.top}px`, width: `${r.width}px`, margin: '0' });
    ghostWrap.append(ghost);
    host.replaceChildren(...nodes);
    document.body.append(ghostWrap);
    setTimeout(() => ghostWrap.remove(), 320);
    for (const n of nodes) {
        if (!(n instanceof Element)) continue;
        n.classList.add('screen-in');
        setTimeout(() => n.classList.remove('screen-in'), 460);
    }
    requestAnimationFrame(() => glideShared(host));
}

/** The commander's picture flies from where it last was to its place on the new screen. */
function glideShared(host) {
    const from = lastShared;
    const node = host.querySelector(SHARED_COMMANDER);
    if (!from || !node || performance.now() - from.at > 15000) return;
    const to = sharedRect(host);
    if (!to) return;
    lastShared = null;
    const g = document.createElement('div');
    g.className = 'share-glide';
    g.setAttribute('aria-hidden', 'true');
    const layer = (src, cls) => {
        const d = document.createElement('div');
        d.className = cls;
        d.style.backgroundImage = `url("${src}")`;
        return d;
    };
    g.append(layer(from.src, 'glide-from'), layer(to.src, 'glide-to'));
    document.body.append(g);
    node.style.visibility = 'hidden';
    const box = (b) => ({ left: `${b.left}px`, top: `${b.top}px`, width: `${b.width}px`, height: `${b.height}px`, borderRadius: b.radius || '8px' });
    const opts = { duration: 560, easing: 'cubic-bezier(.3,.7,.2,1)', fill: 'forwards' };
    g.animate([box(from), box(to)], opts).onfinish = () => { node.style.visibility = ''; g.remove(); };
    g.lastChild.animate([{ opacity: 0 }, { opacity: 0, offset: 0.35 }, { opacity: 1 }], opts);
}

// Hover tips ([data-tip], drawn by CSS) stay on screen: when one is about to show, center it on its element,
// nudge it back inside the window, and open it upward near the bottom edge.
if (typeof document !== 'undefined') {
    const placeTip = (e) => {
        const t = e.target?.closest?.('[data-tip]');
        if (!t) return;
        const r = t.getBoundingClientRect();
        const w = Math.min(270, innerWidth - 16);
        const left = Math.max(8, Math.min(r.left + r.width / 2 - w / 2, innerWidth - 8 - w));
        t.style.setProperty('--tip-x', `${Math.round(left - r.left)}px`);
        t.style.setProperty('--tip-w', `${w}px`);
        t.classList.toggle('tip-up', r.bottom + 170 > innerHeight && r.top > 200);
    };
    document.addEventListener('pointerover', placeTip, true);
    document.addEventListener('focusin', placeTip, true);
}
