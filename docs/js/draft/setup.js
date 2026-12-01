// Solo draft setup: choose a commander (3 random from EDHRec's rankings, or any by name) and settings.
import { $, $$, colorPipsHtml, el, escapeHtml, toast } from './ui.js';

const RANKINGS_CSV = 'data/top_commanders_2year.csv';

export function edhrecSlug(name) {
    return name.split(' // ')[0]
        .normalize('NFD').replace(/[̀-ͯ]/g, '')
        .toLowerCase().replace(/[^a-z0-9\s-]/g, '').trim().replace(/[\s-]+/g, '-');
}

function parseCsv(text) {
    const rows = [];
    let row = [], field = '', quoted = false;
    for (let i = 0; i < text.length; i++) {
        const ch = text[i];
        if (quoted) {
            if (ch === '"' && text[i + 1] === '"') { field += '"'; i++; }
            else if (ch === '"') quoted = false;
            else field += ch;
        } else if (ch === '"') quoted = true;
        else if (ch === ',') { row.push(field); field = ''; }
        else if (ch === '\n' || ch === '\r') {
            if (ch === '\r' && text[i + 1] === '\n') i++;
            row.push(field); rows.push(row); row = []; field = '';
        } else field += ch;
    }
    if (field || row.length) { row.push(field); rows.push(row); }
    const [header, ...data] = rows;
    return data.filter((r) => r.length === header.length).map((r) => Object.fromEntries(header.map((h, i) => [h, r[i]])));
}

let commandersPromise;
function loadCommanders() {
    commandersPromise ??= fetch(RANKINGS_CSV).then((r) => r.text()).then((t) => parseCsv(t).map((r) => ({
        // Ranks past 100 come from EDHRec's paginated lists, which only say "Colorless" (unknown).
        name: r.Name, rank: Number(r.Rank), colors: (r.Colors || '').split(',').filter((c) => /^[WUBRG]$/.test(c)),
    })));
    return commandersPromise;
}

const imageFor = (name, version = 'normal') =>
    `https://api.scryfall.com/cards/named?format=image&version=${version}&exact=${encodeURIComponent(name)}`;

export function renderSetup(root, onStart) {
    let selected = null;
    let spellRoundsTouched = false;
    const recommendedSpells = (deckSize) => Math.round((deckSize - 1) * 0.6) + 5;

    const choices = el('div', { class: 'cmd-choices', id: 'cmd-choices' });
    const nameInput = el('input', { id: 'player-name', type: 'text', maxlength: 20, placeholder: 'Your name', value: localStorage.getItem('edh_draft_name') || '' });
    const search = el('input', { id: 'cmd-search', type: 'text', list: 'cmd-list', placeholder: 'Or type any commander…', autocomplete: 'off' });
    const datalist = el('datalist', { id: 'cmd-list' });
    const maxRank = el('select', { id: 'max-rank', 'aria-label': 'Commander popularity' },
        [['100', 'Top 100'], ['300', 'Top 300'], ['1000', 'Top 1000'], ['5000', 'Any commander']].map(([v, t]) => el('option', { value: v, selected: v === '300' }, t)));

    const deckSize = el('select', { id: 'deck-size' }, [60, 80, 100].map((n) => el('option', { value: n }, `${n} cards`)));
    const spellRounds = el('input', { id: 'spell-rounds', type: 'number', min: 1, max: 99, value: 40 });
    const landRounds = el('input', { id: 'land-rounds', type: 'number', min: 0, max: 15, value: 10 });
    const timer = el('select', { id: 'pick-seconds' },
        [[10, '10 seconds'], [15, '15 seconds'], [20, '20 seconds'], [30, '30 seconds'], [45, '45 seconds'], [0, 'No timer']]
            .map(([v, t]) => el('option', { value: v, selected: v === 10 }, t)));
    const buildTimer = el('select', { id: 'build-seconds' },
        [[60, '1 minute'], [90, '1.5 minutes'], [120, '2 minutes'], [180, '3 minutes'], [0, 'No timer']]
            .map(([v, t]) => el('option', { value: v, selected: v === 60 }, t)));
    const adaptive = el('input', { id: 'adaptive', type: 'checkbox', checked: true });
    const bracket = el('select', { id: 'bracket' },
        [['any', 'Any (all EDHRec decks)'], [2, 'Bracket 2 · Core'], [3, 'Bracket 3 · Upgraded'], [4, 'Bracket 4 · Optimized'], [5, 'Bracket 5 · cEDH']]
            .map(([v, t]) => el('option', { value: v, selected: v === 2 }, t)));
    const gameChangers = el('input', { id: 'game-changers', type: 'checkbox' });
    const startBtn = el('button', { class: 'btn btn-gold btn-big', type: 'button', disabled: true, id: 'start-btn' }, 'Choose a commander');
    const summary = el('p', { class: 'muted small', id: 'draft-summary' });

    deckSize.addEventListener('change', () => {
        if (!spellRoundsTouched) spellRounds.value = recommendedSpells(Number(deckSize.value));
        updateSummary();
    });
    spellRounds.addEventListener('input', () => { spellRoundsTouched = true; updateSummary(); });
    landRounds.addEventListener('input', updateSummary);

    function updateSummary() {
        const ds = Number(deckSize.value), sr = Number(spellRounds.value) || 0, lr = Number(landRounds.value) || 0;
        const lands = Math.round(ds * 0.4);
        const cuts = Math.max(0, 1 + sr + Math.min(lr, lands) - (ds - Math.max(0, lands - lr)));
        summary.textContent = `${sr} card picks + ${lr} land picks, then add basics. With ~${lands} lands you'd cut about ${cuts} card${cuts === 1 ? '' : 's'} to reach ${ds}.`;
    }
    updateSummary();

    function select(cmd) {
        selected = cmd;
        $$('.cmd-choice', choices).forEach((n) => n.classList.toggle('selected', n.dataset.name === cmd.name));
        startBtn.disabled = false;
        startBtn.textContent = `Draft with ${cmd.name.split(',')[0]}`;
    }

    function choiceTile(cmd) {
        return el('button', { class: 'cmd-choice', type: 'button', 'data-name': cmd.name, onclick: () => select(cmd),
            'aria-label': `Choose ${cmd.name}` },
        el('img', { src: imageFor(cmd.name), alt: cmd.name, loading: 'lazy' }),
        el('div', { class: 'cmd-choice-meta', html: `${cmd.rank ? `<span class="muted">EDHRec #${cmd.rank}</span>` : '<span></span>'}<span>${cmd.colors.length ? colorPipsHtml(cmd.colors, 15) : ''}</span>` }));
    }

    async function roll() {
        const all = await loadCommanders();
        const limit = Number(maxRank.value);
        const pool = all.filter((c) => c.rank <= limit && !c.name.includes(' // '));
        const picks = [];
        while (picks.length < 3 && picks.length < pool.length) {
            const c = pool[Math.floor(Math.random() * pool.length)];
            if (!picks.includes(c)) picks.push(c);
        }
        choices.replaceChildren(...picks.map(choiceTile));
        selected = null;
        startBtn.disabled = true;
        startBtn.textContent = 'Choose a commander';
    }

    search.addEventListener('change', async () => {
        const name = search.value.trim();
        if (!name) return;
        const all = await loadCommanders();
        const hit = all.find((c) => c.name.toLowerCase() === name.toLowerCase());
        const cmd = hit || { name, rank: null, colors: [] };
        const tile = choiceTile(cmd);
        choices.replaceChildren(tile, ...[...choices.children].filter((n) => n.dataset.name !== cmd.name).slice(0, 2));
        select(cmd);
    });

    startBtn.addEventListener('click', async () => {
        if (!selected) return;
        const playerName = nameInput.value.trim() || 'You';
        localStorage.setItem('edh_draft_name', playerName);
        startBtn.disabled = true;
        root.querySelector('.setup-card').classList.add('busy');
        startBtn.replaceChildren(el('span', { class: 'spinner small' }), ' Building your card pool…');
        try {
            await onStart({
                playerName,
                commander: { name: selected.name, url: `https://edhrec.com/commanders/${edhrecSlug(selected.name)}` },
                settings: {
                    deckSize: Number(deckSize.value), spellRounds: Number(spellRounds.value), landRounds: Number(landRounds.value),
                    pickSeconds: Number(timer.value), buildSeconds: Number(buildTimer.value),
                    bracket: bracket.value === 'any' ? 'any' : Number(bracket.value),
                    includeGameChangers: gameChangers.checked, adaptive: adaptive.checked,
                },
            });
        } catch (e) {
            toast(e.message, 'error', 6000);
            root.querySelector('.setup-card').classList.remove('busy');
            startBtn.disabled = false;
            startBtn.textContent = `Draft with ${selected.name.split(',')[0]}`;
        }
    });

    const field = (label, control, hint) => el('label', { class: 'field' }, el('span', { class: 'field-label' }, label), control,
        hint ? el('span', { class: 'field-hint' }, hint) : null);

    root.replaceChildren(el('div', { class: 'setup-layout' },
        el('header', { class: 'setup-hero' },
            el('a', { class: 'brand', href: 'index.html' }, el('img', { src: 'images/randomizer-icon.png', alt: '' }), 'EDH Randomizer'),
            el('h1', {}, 'Arena Draft'),
            el('p', { class: 'lede' }, 'Pick a commander, then build its deck one pick at a time: three cards per round, one goes in your deck. Finish with land picks, basics, and a few cuts.'),
            el('p', { class: 'muted small' }, 'Drafting with friends? ', el('a', { href: 'random_commander_game.html' }, 'Create a lobby'), ' to roll perks, pick commanders and draft together.')),
        el('div', { class: 'setup-card' },
            el('section', {},
                el('div', { class: 'section-head' }, el('h2', {}, '1. Commander'),
                    el('div', { class: 'section-tools' }, maxRank, el('button', { class: 'btn', type: 'button', onclick: roll }, '🎲 Reroll'))),
                choices,
                el('div', { class: 'search-row' }, search, datalist)),
            el('section', {},
                el('h2', {}, '2. Draft settings'),
                el('div', { class: 'fields' },
                    field('Your name', nameInput),
                    field('Deck size', deckSize, 'Commander included'),
                    field('Pick timer', timer),
                    field('Deck building time', buildTimer, 'Then your deck is finished for you'),
                    field('Card picks', spellRounds, '3 options each'),
                    field('Land picks', landRounds, 'Nonbasic lands'),
                    field('Power level', bracket),
                    el('label', { class: 'field checkbox' }, gameChangers, el('span', {}, 'Include Game Changers')),
                    el('label', { class: 'field checkbox', title: 'After each pick, later offers lean toward cards that fit what you have drafted (powered by Recommander)' },
                        adaptive, el('span', {}, 'Offers adapt to my picks'))),
                summary),
            el('div', { class: 'setup-actions' }, startBtn))));

    roll();
    loadCommanders().then((all) => {
        datalist.replaceChildren(...all.slice(0, 2500).map((c) => el('option', { value: c.name })));
    }).catch(() => toast('Could not load commander rankings', 'error'));
    return { escapeHtml };
}
