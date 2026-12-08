// Playtest flags. Press D (or open the page with ?debug=1, e.g. on a phone) to show a small flag button.
// The flag opens a tiny menu: pick the card (or the whole round), what kind of problem it is, and a note.
// The server saves it with a snapshot of the round (api/debug_flags.py); scripts/flags.py lists them.
import { draftApi } from './api.js?v=ab93b07c';
import { iconSvg } from './icons.js?v=ab93b07c';
import { el, toast } from './ui.js?v=ab93b07c';

const KEY = 'edh_debug';
const CATEGORIES = [
    ['card', 'Doesn\'t belong here'],
    ['odds', 'Too often / too rare'],
    ['label', 'Wrong label or role'],
    ['tip', 'Bad tip or advice'],
    ['ui', 'Looks off'],
    ['other', 'Other'],
];

let ctx = () => ({});
let button = null;
let menu = null;

const on = () => localStorage.getItem(KEY) === '1';

function setOn(value) {
    localStorage.setItem(KEY, value ? '1' : '0');
    if (!value) closeMenu();
    if (button) button.hidden = !value;
    else if (value) mountButton();
}

function mountButton() {
    button = el('button', { class: 'flag-btn', type: 'button', title: 'Flag this moment (debug)', 'aria-label': 'Flag this moment',
        html: iconSvg('flag', 18), onclick: () => (menu ? closeMenu() : openMenu()) });
    document.body.append(button);
}

function closeMenu() {
    menu?.remove();
    menu = null;
}

/** What was on screen, as text: the offer row with its chips and ribbons, the tip, the round banner. */
function screenText() {
    const pick = (sel) => document.querySelector(sel)?.innerText?.replace(/\s+\n/g, '\n').trim().slice(0, 1500) || undefined;
    return { offers: pick('#offers'), banner: pick('#stage-banner'), sidebar: pick('#sidebar') };
}

function openMenu() {
    const c = ctx();
    const cards = c.offers || [];
    let card = null;
    let category = 'card';
    const note = el('textarea', { class: 'flag-note', rows: '3', placeholder: 'What\'s wrong? What would you change?' });
    const cardInput = el('input', { class: 'flag-card-input', type: 'text', placeholder: 'Card name (optional)' });

    const chipRow = (items, isOn, choose) => {
        const row = el('div', { class: 'flag-chips' });
        const draw = () => row.replaceChildren(...items.map(([value, label]) =>
            el('button', { type: 'button', class: `flag-chip${isOn(value) ? ' on' : ''}`, onclick: () => { choose(value); draw(); } }, label)));
        draw();
        return row;
    };

    const save = async () => {
        const body = {
            draftId: c.draftId, playerId: c.playerId, round: c.round ?? -1, category,
            card: card || cardInput.value.trim() || null, note: note.value.trim(),
            client: { view: c.view, round: c.round, special: c.special, offers: cards, selected: c.selected,
                tip: c.tip, version: window.__siteVersion, viewport: `${innerWidth}x${innerHeight}`, screen: screenText() },
        };
        saveBtn.disabled = true;
        try {
            await draftApi.flag(body);
            toast('Flag saved', 'gold', 1800);
            closeMenu();
        } catch (e) {
            saveBtn.disabled = false;
            toast(`Flag not saved: ${e.message || e}`, 'error');
        }
    };
    const saveBtn = el('button', { type: 'button', class: 'flag-save', onclick: save }, 'Save flag');
    note.addEventListener('keydown', (e) => {
        e.stopPropagation();                                   // typing never picks cards or toggles debug
        if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) save();
        if (e.key === 'Escape') closeMenu();
    });
    cardInput.addEventListener('keydown', (e) => e.stopPropagation());

    const where = c.view === 'draft'
        ? `Round ${(c.round ?? 0) + 1}${c.specialName ? ` · ${c.specialName}` : ''}`
        : (c.view || 'Page');
    menu = el('div', { class: 'flag-menu', role: 'dialog', 'aria-label': 'Flag this moment' },
        el('div', { class: 'flag-head' }, el('strong', {}, 'Flag'), el('span', { class: 'muted' }, where),
            el('button', { type: 'button', class: 'flag-x', 'aria-label': 'Close', html: iconSvg('close', 14), onclick: closeMenu })),
        cards.length
            ? chipRow([[null, 'Whole round'], ...cards.map((n) => [n, n])], (v) => v === card, (v) => { card = v; })
            : cardInput,
        chipRow(CATEGORIES, (v) => v === category, (v) => { category = v; }),
        note,
        saveBtn);
    document.body.append(menu);
    note.focus();
}

/** getContext() -> { draftId, playerId, view, round, special, specialName, offers: [names], selected, tip } */
export function initDebugFlags(getContext) {
    ctx = getContext;
    if (new URLSearchParams(location.search).get('debug') === '1') localStorage.setItem(KEY, '1');
    if (on()) mountButton();
    document.addEventListener('keydown', (e) => {
        if (e.key.toLowerCase() !== 'd' || e.ctrlKey || e.metaKey || e.altKey || e.repeat) return;
        if (e.target.closest?.('input, textarea, select, [contenteditable]')) return;
        setOn(!on());
    });
    document.addEventListener('pointerdown', (e) => {
        if (menu && !menu.contains(e.target) && !button?.contains(e.target)) closeMenu();
    });
}
