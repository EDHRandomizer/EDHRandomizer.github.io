// Finished deck view: used at the end of a draft and on the public share page (deck.html).
import { BASIC_FOR_COLOR, averageManaValue, isMdfcLand, deckListFor, deckListText, groupByType, isLand, manaCurve } from './deckMath.js?v=2470f082';
import { icon } from './icons.js?v=2470f082';
import { sfx } from './sound.js?v=2470f082';
import { SHOW_PRICES, attachPreview, colHead, colorPipsHtml, copyText, curveChart, el, formatPrice, manaCostHtml, toast } from './ui.js?v=2470f082';

const VIEW_KEY = 'edh_deck_view';   // 'curve' (default) or 'type'
const EXPORT_SITES = [['moxfield', 'Moxfield', 'https://moxfield.com/'], ['archidekt', 'Archidekt', 'https://archidekt.com/']];

const basicImage = (color) =>
    `https://api.scryfall.com/cards/named?format=image&version=normal&exact=${encodeURIComponent(BASIC_FOR_COLOR[color])}`;

export function renderDeckView(root, deck, { shareUrl, onEdit = null, reveal = null } = {}) {
    const animate = !!reveal && !matchMedia('(prefers-reduced-motion: reduce)').matches;
    let dealt = 0;          // reveal: cards cascade into their columns one after another
    const cards = deck.cards || [];
    const basics = deck.basics || {};
    const basicsCount = Object.values(basics).reduce((a, b) => a + b, 0);
    const spells = cards.filter((c) => !isLand(c));
    const mdfcLands = cards.filter(isMdfcLand).length;      // spell // land cards count as lands too
    const landsTotal = cards.filter(isLand).length + basicsCount + mdfcLands;
    const listText = deck.deckList || deckListText(deck.commander, cards, basics);
    const price = SHOW_PRICES ? cards.reduce((s, c) => s + (Number(c.price) || 0), 0) + (Number(deck.commander.price) || 0) : 0;

    const actions = el('div', { class: 'deck-actions' },
        el('button', { class: 'btn btn-gold', type: 'button', onclick: async () => {
            if (await copyText(listText)) toast('Deck list copied. Paste it into your TTS deck importer.', 'gold');
        } }, icon('copy', 16), 'Copy deck list'),
        shareUrl ? el('button', { class: 'btn', type: 'button', onclick: async () => {
            if (await copyText(shareUrl)) toast('Share link copied');
        } }, icon('link', 16), 'Copy share link') : null,
        el('button', { class: 'btn', type: 'button', onclick: () => {
            const blob = new Blob([listText + '\n'], { type: 'text/plain' });
            const a = el('a', { href: URL.createObjectURL(blob), download: `${deck.commander.name.split(',')[0].replace(/[^\w\s-]/g, '')} draft.txt` });
            document.body.append(a); a.click(); a.remove();
        } }, icon('download', 16), 'Download .txt'),
        ...EXPORT_SITES.map(([site, label, url]) => el('button', { class: 'btn', type: 'button', onclick: async () => {
            if (await copyText(deckListFor(site, deck))) {
                toast(`Copied for ${label}. Opening ${label}: start a new deck and paste it into Import.`, 'gold', 5000);
                window.open(url, '_blank', 'noopener');
            }
        } }, icon('copy', 16), `Copy for ${label}`)),
        onEdit ? el('button', { class: 'btn btn-quiet', type: 'button', onclick: onEdit }, icon('edit', 16), 'Edit deck') : null);

    const cmdImg = el('img', { class: 'deck-cmd-img', src: deck.commander.image, alt: deck.commander.name });
    attachPreview(cmdImg, deck.commander);

    const basicEntries = Object.entries(basics).filter(([, n]) => n > 0);
    const columns = el('div', { class: 'deck-columns' });
    let mode = localStorage.getItem(VIEW_KEY) === 'type' ? 'type' : 'curve';

    // Columns: by mana value (default) or by card type. Lands always get their own column.
    function groupsFor(m) {
        const lands = cards.filter(isLand);
        if (m === 'type') return groupByType(cards.filter((c) => !isLand(c))).concat([['Land', lands]]);
        const buckets = new Map();
        for (const c of cards.filter((c) => !isLand(c)).sort((a, b) => (a.cmc - b.cmc) || a.name.localeCompare(b.name))) {
            const b = Math.min(7, Math.floor(c.cmc || 0));
            if (!buckets.has(b)) buckets.set(b, []);
            buckets.get(b).push(c);
        }
        return [...buckets.entries()].sort((a, b) => a[0] - b[0])
            .map(([b, list]) => [`${b === 7 ? '7+' : b} mana`, list]).concat([['Land', lands]]);
    }

    function renderColumns() {
        columns.replaceChildren(...groupsFor(mode).filter(([title, list]) => list.length || (title === 'Land' && basicsCount)).map(([title, list]) => {
            const isLandCol = title === 'Land';
            const count = list.length + (isLandCol ? basicsCount : 0);
            if (!count) return null;
            return el('section', { class: 'deck-col' },
                colHead(isLandCol ? 'Lands' : title, count),
                el('div', { class: 'stack' },
                    stacked(list).map(([c, n]) => {
                        const item = el('div', { class: 'stack-card', style: animate ? { '--d': `${Math.min(dealt++ * 22, 1500)}ms` } : null },
                            el('img', { src: c.image, alt: c.name, loading: 'lazy' }),
                            n > 1 ? el('span', { class: 'qty' }, `×${n}`) : null);
                        attachPreview(item, c);
                        return item;
                    }),
                    isLandCol ? basicEntries.map(([color, n]) => el('div', { class: 'stack-card basic' },
                        el('img', { src: basicImage(color), alt: BASIC_FOR_COLOR[color], loading: 'lazy' }),
                        el('span', { class: 'qty' }, `×${n}`))) : null));
        }).filter(Boolean));
        for (const b of toggle.querySelectorAll('button')) b.setAttribute('aria-pressed', String(b.dataset.mode === mode));
    }

    const toggle = el('div', { class: 'view-toggle', role: 'group', 'aria-label': 'Group cards by' },
        [['curve', 'By mana value'], ['type', 'By type']].map(([m, label]) => el('button', {
            type: 'button', class: 'btn', 'data-mode': m,
            onclick: () => { mode = m; localStorage.setItem(VIEW_KEY, m); renderColumns(); },
        }, label)));
    renderColumns();

    const listView = el('details', { class: 'list-view' }, el('summary', {}, 'Text list'),
        el('pre', {}, listText));

    const tts = el('details', { class: 'tts-help' }, el('summary', {}, 'How do I play this in Tabletop Simulator?'),
        el('ol', {},
            el('li', {}, 'Click ', el('strong', {}, 'Copy deck list'), '.'),
            el('li', {}, 'In TTS, open any MTG deck importer (e.g. the Card Importer on the EDH table) and paste the list.'),
            el('li', {}, 'The first line is your commander; pull it out and put it in your command zone.')));

    const sites = el('details', { class: 'tts-help' }, el('summary', {}, 'How do I move this to Moxfield or Archidekt?'),
        el('ol', {},
            el('li', {}, 'Click ', el('strong', {}, 'Copy for Moxfield'), ' or ', el('strong', {}, 'Copy for Archidekt'), '. The site opens in a new tab.'),
            el('li', {}, 'Create a new deck there, open its Import, and paste. Your commander is already marked as the commander.'),
            el('li', {}, 'Neither site has a command zone, so any Conspiracies go in the sideboard, where they don\'t count toward the deck. Move them to your command zone when you play.')));

    const cut = deck.cut?.length ? el('details', { class: 'cut-view' }, el('summary', {}, `Sideboard · ${deck.cut.length} cut card${deck.cut.length === 1 ? '' : 's'}`),
        el('div', { class: 'cut-grid' }, deck.cut.map((c) => {
            const item = el('div', { class: 'cut-card' }, el('img', { src: c.image, alt: c.name, loading: 'lazy' }));
            attachPreview(item, c);
            return item;
        }))) : null;

    root.replaceChildren(el('div', { class: 'deck-view' },
        el('div', { class: 'deck-hero' },
            cmdImg,
            el('div', { class: 'deck-hero-text' },
                el('div', { class: 'eyebrow' }, `Drafted by ${deck.playerName || 'a player'}`),
                el('h1', {}, deck.commander.name),
                el('div', { class: 'deck-hero-meta', html: `${manaCostHtml(deck.commander.manaCost, 18)} <span class="ci">${colorPipsHtml(deck.commander.colorIdentity, 18)}</span>` }),
                el('div', { class: 'deck-stats' },
                    statBox(String(1 + cards.length + basicsCount), 'cards'),
                    statBox(String(spells.length), 'spells'),
                    statBox(String(landsTotal), 'lands'),
                    statBox(averageManaValue(spells).toFixed(2), 'avg mana value'),
                    price ? statBox(formatPrice(price), 'est. price') : null),
                reveal ? el('div', { class: 'deck-stamp', 'aria-label': 'Deck summary' }, reveal.map((r) => el('span', { class: r.ok ? 'ok' : r.ok === false ? 'short' : '' },
                    r.label, ' ', r.ok ? icon('check', 13) : el('strong', {}, r.text)))) : null,
                curveChart(manaCurve(cards), { height: 56 }),
                actions,
                deck.code ? el('div', { class: 'deck-code', title: 'The short code the Tabletop Simulator importer uses to load this deck' },
                    el('span', { class: 'deck-code-label' }, 'Deck code'),
                    el('code', {}, deck.code),
                    el('button', { class: 'btn btn-quiet', type: 'button', onclick: async () => {
                        if (await copyText(deck.code)) toast('Deck code copied');
                    } }, 'Copy')) : null)),
        (deck.commandZone || []).length ? el('section', { class: 'command-zone' },
            el('h3', {}, 'Command zone', el('span', { class: 'muted small' }, ' · Conspiracies start here and don\'t count toward your deck')),
            el('div', { class: 'cut-grid' }, deck.commandZone.map((c) => {
                const item = el('div', { class: 'cut-card' }, el('img', { src: c.image, alt: c.name, loading: 'lazy' }));
                attachPreview(item, c);
                return item;
            }))) : null,
        toggle, columns, cut, listView, tts, sites));
    if (animate) playReveal(root.firstChild);
}

/** A freshly finished deck: cards cascade in, the curve grows, the stats count up, then the summary stamps down. */
function playReveal(view) {
    view.classList.add('revealing');
    view.querySelectorAll('.deck-hero .curve-col').forEach((c, i) => c.style.setProperty('--i', String(i)));
    for (const v of view.querySelectorAll('.deck-stats .stat-value')) {
        const m = /^(\D*)([\d,]*\.?\d+)(.*)$/.exec(v.textContent);
        if (!m) continue;
        const end = parseFloat(m[2].replace(/,/g, ''));
        const decimals = (m[2].split('.')[1] || '').length;
        const t0 = performance.now() + 150;
        const step = (now) => {
            const p = Math.min(1, Math.max(0, (now - t0) / 1100));
            const n = end * (1 - (1 - p) ** 3);
            v.textContent = `${m[1]}${n.toLocaleString(undefined, { minimumFractionDigits: decimals, maximumFractionDigits: decimals })}${m[3]}`;
            if (p < 1) requestAnimationFrame(step);
        };
        requestAnimationFrame(step);
    }
    if (view.querySelector('.deck-stamp')) setTimeout(sfx.stamp, 1350);
    setTimeout(() => view.classList.remove('revealing'), 3500);
}

/** [card, copies]: any-number cards (Relentless Rats) are listed once per copy but shown as one stack. */
function stacked(list) {
    const by = new Map();
    for (const c of list) by.set(c.name, [c, (by.get(c.name)?.[1] || 0) + 1]);
    return [...by.values()];
}

function statBox(value, label) {
    return el('div', { class: 'stat' }, el('div', { class: 'stat-value' }, value), el('div', { class: 'stat-label' }, label));
}
