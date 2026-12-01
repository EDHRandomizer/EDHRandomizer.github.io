// Finished deck view: used at the end of a draft and on the public share page (deck.html).
import { BASIC_FOR_COLOR, averageManaValue, deckListText, groupByType, isLand, manaCurve } from './deckMath.js';
import { attachPreview, colorPipsHtml, copyText, curveChart, el, formatPrice, manaCostHtml, toast } from './ui.js';

const basicImage = (color) =>
    `https://api.scryfall.com/cards/named?format=image&version=normal&exact=${encodeURIComponent(BASIC_FOR_COLOR[color])}`;

export function renderDeckView(root, deck, { shareUrl, onEdit = null } = {}) {
    const cards = deck.cards || [];
    const basics = deck.basics || {};
    const basicsCount = Object.values(basics).reduce((a, b) => a + b, 0);
    const spells = cards.filter((c) => !isLand(c));
    const landsTotal = cards.filter(isLand).length + basicsCount;
    const listText = deck.deckList || deckListText(deck.commander, cards, basics);
    const price = cards.reduce((s, c) => s + (Number(c.price) || 0), 0) + (Number(deck.commander.price) || 0);

    const actions = el('div', { class: 'deck-actions' },
        el('button', { class: 'btn btn-gold', type: 'button', onclick: async () => {
            if (await copyText(listText)) toast('Deck list copied. Paste it into your TTS deck importer.', 'gold');
        } }, '📋 Copy deck list'),
        shareUrl ? el('button', { class: 'btn', type: 'button', onclick: async () => {
            if (await copyText(shareUrl)) toast('Share link copied');
        } }, '🔗 Copy share link') : null,
        el('button', { class: 'btn', type: 'button', onclick: () => {
            const blob = new Blob([listText + '\n'], { type: 'text/plain' });
            const a = el('a', { href: URL.createObjectURL(blob), download: `${deck.commander.name.split(',')[0].replace(/[^\w\s-]/g, '')} draft.txt` });
            document.body.append(a); a.click(); a.remove();
        } }, '⬇ Download .txt'),
        onEdit ? el('button', { class: 'btn btn-quiet', type: 'button', onclick: onEdit }, '✎ Edit deck') : null);

    const cmdImg = el('img', { class: 'deck-cmd-img', src: deck.commander.image, alt: deck.commander.name });
    attachPreview(cmdImg, deck.commander);

    const groups = groupByType(cards).map(([type, list]) => [type, list]);
    const landGroupIdx = groups.findIndex(([t]) => t === 'Land');
    const basicEntries = Object.entries(basics).filter(([, n]) => n > 0);
    if (basicEntries.length && landGroupIdx < 0) groups.push(['Land', []]);

    const columns = el('div', { class: 'deck-columns' }, groups.map(([type, list]) => {
        const count = list.length + (type === 'Land' ? basicsCount : 0);
        return el('section', { class: 'deck-col' },
            el('h3', {}, type, el('span', { class: 'count' }, String(count))),
            el('div', { class: 'stack' },
                list.map((c) => {
                    const item = el('div', { class: 'stack-card' }, el('img', { src: c.image, alt: c.name, loading: 'lazy' }));
                    attachPreview(item, c);
                    return item;
                }),
                type === 'Land' ? basicEntries.map(([color, n]) => el('div', { class: 'stack-card basic' },
                    el('img', { src: basicImage(color), alt: BASIC_FOR_COLOR[color], loading: 'lazy' }),
                    el('span', { class: 'qty' }, `×${n}`))) : null));
    }));

    const listView = el('details', { class: 'list-view' }, el('summary', {}, 'Text list'),
        el('pre', {}, listText));

    const tts = el('details', { class: 'tts-help' }, el('summary', {}, 'How do I play this in Tabletop Simulator?'),
        el('ol', {},
            el('li', {}, 'Click ', el('strong', {}, 'Copy deck list'), '.'),
            el('li', {}, 'In TTS, open any MTG deck importer (e.g. the Card Importer on the EDH table) and paste the list.'),
            el('li', {}, 'The first line is your commander; pull it out and put it in your command zone.')));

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
                curveChart(manaCurve(cards), { height: 56 }),
                actions)),
        columns, cut, listView, tts));
}

function statBox(value, label) {
    return el('div', { class: 'stat' }, el('div', { class: 'stat-value' }, value), el('div', { class: 'stat-label' }, label));
}
