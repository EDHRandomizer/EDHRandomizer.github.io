// "My decks & stats": the decks saved to your (optional) account, and what they say about how you draft.
import { account, accountConfig, accountRequest, accountSlot, signOut, updateProfile } from './account.js?v=259ca8b5';
import { icon } from './icons.js?v=259ca8b5';
import { colorPipsHtml, el, manaSymbolUrl, toast } from './ui.js?v=259ca8b5';

const app = document.getElementById('app');
const main = el('main', { class: 'decks-main' });
const COLOR_NAMES = { W: 'White', U: 'Blue', B: 'Black', R: 'Red', G: 'Green', C: 'Colorless' };
const COUNT_NAMES = { 0: 'Colorless', 1: 'Mono', 2: 'Two-color', 3: 'Three-color', 4: 'Four-color', 5: 'Five-color' };
const when = (s) => new Date(s * 1000).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });

app.replaceChildren(
    el('header', { class: 'topbar' },
        el('a', { class: 'brand', href: './' }, el('img', { src: 'images/randomizer-icon.png', alt: '' }), 'EDH Draft'),
        el('div', { class: 'round-info' }, el('span', { class: 'phase-chip ready' }, 'My decks')),
        el('div', { class: 'topbar-spacer' }),
        accountSlot(),
        el('a', { class: 'btn btn-gold', href: './' }, 'New draft')),
    main);

function message(title, text, ...extra) {
    main.replaceChildren(el('div', { class: 'center-screen' }, el('h1', {}, title), el('p', { class: 'muted' }, text), ...extra));
}

async function load() {
    const cfg = await accountConfig();
    if (!cfg.enabled) {
        message('Accounts aren\'t switched on', 'Your finished decks are still listed on the draft home page, saved in this browser.',
            el('a', { class: 'btn', href: './' }, 'Back to Commander Draft'));
        return;
    }
    if (!account.signedIn()) {
        message('Sign in to keep your decks', 'Signing in is optional. It keeps every deck you finish, on any device, and shows your draft stats here. Use Sign in at the top right.');
        return;
    }
    main.replaceChildren(el('div', { class: 'center-screen' }, el('div', { class: 'spinner' })));
    try {
        render(await accountRequest('/decks'));
    } catch (e) {
        if (e.status === 401) load();
        else message('Couldn\'t load your decks', e.message, el('button', { class: 'btn', type: 'button', onclick: load }, 'Try again'));
    }
}

function statTile(value, label) {
    return el('div', { class: 'stat-tile' }, el('strong', {}, String(value)), el('span', { class: 'muted small' }, label));
}

function colorBars(stats) {
    const entries = Object.entries(stats.colors || {}).filter(([, n]) => n > 0);
    if (!entries.length) return null;
    const max = Math.max(...entries.map(([, n]) => n));
    return el('section', { class: 'stats-card' }, el('h2', {}, 'Colors you draft'),
        el('div', { class: 'color-bars' }, entries.sort((a, b) => b[1] - a[1]).map(([c, n]) =>
            el('div', { class: 'color-bar', title: `${COLOR_NAMES[c]}: ${n} deck${n === 1 ? '' : 's'}` },
                el('img', { class: 'mana', src: manaSymbolUrl(c), alt: COLOR_NAMES[c], width: 18, height: 18 }),
                el('span', { class: 'color-track' }, el('span', { class: `color-fill fill-${c}`, style: { '--f': String(n / max) } })),
                el('span', { class: 'color-n' }, String(n))))),
        el('p', { class: 'muted small' }, Object.entries(stats.colorCounts || {}).map(([k, n]) => `${COUNT_NAMES[k] || `${k}-color`} ${n}`).join(' · ')));
}

function topList(title, items, link) {
    if (!items?.length) return null;
    return el('section', { class: 'stats-card' }, el('h2', {}, title),
        el('ol', { class: 'top-list' }, items.map((it) => el('li', {},
            link ? el('a', { href: link(it.name), target: '_blank', rel: 'noopener' }, it.name) : el('span', {}, it.name),
            el('span', { class: 'muted' }, `×${it.count}`)))));
}

function deckTile(d, i) {
    const tile = el('a', { class: 'saved-deck', href: `deck.html?code=${encodeURIComponent(d.code)}`, style: { animationDelay: `${Math.min(i, 20) * 30}ms` },
        title: `${d.name} · ${d.cardCount} cards · code ${d.code}` },
    el('span', { class: 'saved-art', style: { backgroundImage: d.commander.art ? `url("${d.commander.art}")` : 'none' } }),
    el('span', { class: 'saved-text' },
        el('strong', {}, d.commander.name || d.name),
        el('span', { class: 'saved-meta' }, el('span', { class: 'ci', html: colorPipsHtml(d.commander.colorIdentity, 15) }),
            el('span', { class: 'muted small' }, `${when(d.createdAt)} · ${d.cardCount} cards${d.avgManaValue ? ` · avg ${d.avgManaValue}` : ''}`))),
    el('button', { class: 'past-forget', type: 'button', title: 'Remove from your account', 'aria-label': `Remove ${d.commander.name} from your account`,
        onclick: async (e) => {
            e.preventDefault();
            if (!confirm(`Remove ${d.commander.name} (${d.code}) from your saved decks? Its share link keeps working.`)) return;
            try { await accountRequest('/forget', { code: d.code }); load(); } catch (err) { toast(err.message, 'error'); }
        } }, icon('close', 14)));
    return tile;
}

function render({ profile, decks, stats }) {
    document.title = `${profile.name}'s decks · Commander Draft`;
    if (!decks.length) {
        message('No saved decks yet', 'Finish a draft while signed in and it lands here, with your stats.',
            el('a', { class: 'btn btn-gold', href: './' }, 'Start a draft'));
        main.querySelector('.center-screen')?.append(siteLinks(profile) || '');
        main.append(profileCard(profile), dangerZone());
        scrollToProfile();
        return;
    }
    main.replaceChildren(
        el('section', { class: 'decks-hero' },
            el('h1', {}, `${profile.name}'s decks`),
            el('p', { class: 'muted' }, `Drafting since ${when(stats.firstDeck)}`), siteLinks(profile)),
        el('div', { class: 'stat-tiles' },
            statTile(stats.decks, stats.decks === 1 ? 'deck' : 'decks'),
            statTile(stats.cardsDrafted, 'cards drafted'),
            statTile(stats.avgManaValue || '–', 'average mana value')),
        el('div', { class: 'stats-grid' },
            colorBars(stats),
            topList('Favorite commanders', stats.topCommanders, (n) => `https://edhrec.com/commanders/${slug(n)}`),
            topList('Cards you keep taking', stats.topCards, (n) => `https://scryfall.com/search?q=${encodeURIComponent(`!"${n}"`)}`)),
        el('section', { class: 'saved-decks' }, el('h2', {}, 'Saved decks'),
            el('div', { class: 'saved-grid' }, decks.map(deckTile))),
        profileCard(profile),
        dangerZone());
    scrollToProfile();
}

function scrollToProfile() {
    if (location.hash === '#profile') requestAnimationFrame(() => document.getElementById('profile')?.scrollIntoView({ behavior: 'smooth', block: 'start' }));
}

const slug = (name) => name.split(' // ')[0].toLowerCase().normalize('NFKD').replace(/[̀-ͯ]/g, '').replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '');

function dangerZone() {
    return el('section', { class: 'account-danger' },
        el('button', { class: 'btn btn-quiet small', type: 'button', onclick: signOut }, 'Sign out'),
        el('button', { class: 'btn btn-quiet small danger-link', type: 'button', onclick: async () => {
            if (!confirm('Delete your account? This removes your saved decks list and stats for good. (Shared deck links keep working.)')) return;
            try { await accountRequest('/delete'); await signOut(); toast('Account deleted'); } catch (e) { toast(e.message, 'error'); }
        } }, 'Delete account'));
}

const PROFILE_URLS = { moxfield: (u) => `https://moxfield.com/users/${encodeURIComponent(u)}`, archidekt: (u) => `https://archidekt.com/u/${encodeURIComponent(u)}` };
const SITE_NAMES = { moxfield: 'Moxfield', archidekt: 'Archidekt' };

/** Links to your Moxfield / Archidekt profiles, under your name. */
function siteLinks(profile) {
    const links = Object.keys(SITE_NAMES).filter((k) => profile[k]).map((k) =>
        el('a', { class: 'site-link', href: PROFILE_URLS[k](profile[k]), target: '_blank', rel: 'noopener' }, `${SITE_NAMES[k]} · ${profile[k]}`));
    return links.length ? el('div', { class: 'site-links' }, links) : null;
}

/** Your name in games, and your linked usernames. */
function profileCard(profile) {
    const field = (key, label, placeholder, value) => el('label', { class: 'profile-field' },
        el('span', { class: 'profile-label' }, label,
            PROFILE_URLS[key] ? el('a', { class: 'open-site', 'data-site': key, target: '_blank', rel: 'noopener' }, `Open on ${SITE_NAMES[key]} ↗`) : null),
        el('input', { type: 'text', name: key, value, placeholder, maxlength: key === 'displayName' ? 20 : 40, autocomplete: 'off', spellcheck: 'false' }));
    const form = el('form', { class: 'profile-form' },
        el('div', { class: 'profile-fields' },
            field('moxfield', 'Moxfield username', 'e.g. goblinking', profile.moxfield),
            field('archidekt', 'Archidekt username', 'e.g. goblinking', profile.archidekt)),
        el('fieldset', { class: 'name-choice' }, el('legend', {}, 'Your name in games'),
            ...[['google', 'Google name'], ['displayName', 'Custom'], ['moxfield', 'Moxfield username'], ['archidekt', 'Archidekt username']].map(([value, label]) =>
                el('label', { class: 'name-option' },
                    el('input', { type: 'radio', name: 'nameFrom', value, checked: (profile.nameFrom || 'google') === value }),
                    el('span', {}, label), el('strong', { class: 'name-preview', 'data-for': value }))),
            field('displayName', 'Custom name', 'Any name, up to 20 characters', profile.displayName)),
        el('div', { class: 'profile-actions' },
            el('button', { class: 'btn btn-gold', type: 'submit' }, 'Save'),
            el('span', { class: 'muted small profile-status', role: 'status' })));
    const val = (name) => form.elements[name].value.trim().replace(/^@/, '');
    const refresh = () => {
        const shown = { google: profile.googleName, displayName: val('displayName'), moxfield: val('moxfield'), archidekt: val('archidekt') };
        for (const opt of form.querySelectorAll('.name-option')) {
            const radio = opt.querySelector('input');
            const name = shown[radio.value];
            opt.querySelector('.name-preview').textContent = name || (radio.value === 'displayName' ? 'type it below' : 'add it above');
            opt.classList.toggle('empty', !name);
            radio.disabled = !name && radio.value !== 'displayName';
            if (radio.disabled && radio.checked) form.querySelector('input[value="google"]').checked = true;
        }
        for (const a of form.querySelectorAll('.open-site')) {
            const user = val(a.dataset.site);
            a.hidden = !user || !/^[\w.-]+$/.test(user);
            if (!a.hidden) a.href = PROFILE_URLS[a.dataset.site](user);
        }
        form.querySelector('.profile-field:has([name=displayName])').hidden = form.elements.nameFrom.value !== 'displayName';
    };
    form.addEventListener('input', refresh);
    form.addEventListener('submit', async (e) => {
        e.preventDefault();
        const status = form.querySelector('.profile-status');
        const btn = form.querySelector('button[type=submit]');
        btn.disabled = true;
        status.textContent = 'Saving…';
        try {
            const p = await updateProfile({ moxfield: val('moxfield'), archidekt: val('archidekt'), displayName: val('displayName'), nameFrom: form.elements.nameFrom.value });
            status.textContent = '';
            toast(`Saved. You'll play as ${p.name}.`, 'gold');
        } catch (err) {
            status.textContent = err.message;
        } finally { btn.disabled = false; }
    });
    refresh();
    return el('section', { class: 'stats-card profile-card', id: 'profile' }, el('h2', {}, 'Your profile'),
        el('p', { class: 'muted small' }, 'Signed in, this is the name you join games with: no typing it every time.'), form);
}

let lastProfileKey = '';
window.addEventListener('edh-account', () => {
    // Saving your profile only renames things; signing in or out reloads the page.
    const key = account.signedIn() ? 'in' : 'out';
    if (key === lastProfileKey && key === 'in') {
        const p = account.profile();
        document.querySelector('.decks-hero h1')?.replaceChildren(`${p.name}'s decks`);
        document.querySelector('.site-links')?.remove();
        const links = siteLinks(p);
        if (links) (document.querySelector('.decks-hero') || document.querySelector('.decks-main > .center-screen'))?.append(links);
        return;
    }
    lastProfileKey = key;
    load();
});
lastProfileKey = account.signedIn() ? 'in' : 'out';
load();
