// Pure deck-building math: no DOM, no network. Unit-tested with `node --test`.

export const COLORS = ['W', 'U', 'B', 'R', 'G'];
export const BASIC_FOR_COLOR = { W: 'Plains', U: 'Island', B: 'Swamp', R: 'Mountain', G: 'Forest', C: 'Wastes' };
export const COLOR_NAMES = { W: 'White', U: 'Blue', B: 'Black', R: 'Red', G: 'Green', C: 'Colorless' };
export const TYPE_ORDER = ['Creature', 'Planeswalker', 'Battle', 'Instant', 'Sorcery', 'Artifact', 'Enchantment', 'Land', 'Other'];

export const isLand = (card) => card.type === 'Land';

/** Mana symbols in a cost string: "{2}{W}{U/B}" -> ["2","W","U/B"]. */
export function parseManaCost(cost) {
    if (!cost) return [];
    return [...cost.matchAll(/\{([^}]+)\}/g)].map((m) => m[1]);
}

/** Colored pips per color. Hybrid/phyrexian-hybrid pips count half for each color. */
export function colorPips(card) {
    const pips = { W: 0, U: 0, B: 0, R: 0, G: 0 };
    const faces = (card.manaCost || '').split('//');
    for (const sym of parseManaCost(faces[0])) {
        const colors = sym.split('/').filter((s) => COLORS.includes(s));
        for (const c of colors) pips[c] += 1 / colors.length;
    }
    return pips;
}

/** X spells (Fireball, Hydroid Krasis): their printed mana value says nothing about when you cast them. */
export const isXSpell = (card) => /\{X\}/i.test((card?.manaCost || '').split('//')[0]);
/** Cards that count toward the mana curve: nonland, non-X spells. */
export const onCurve = (card) => !isLand(card) && !isXSpell(card) && !card.offCurve;   // offCurve: cost reducers (Chandra's Incinerator, affinity, convoke…)

export function manaCurve(cards, maxBucket = 7) {
    const curve = new Array(maxBucket + 1).fill(0);
    for (const c of cards) {
        if (!onCurve(c)) continue;
        curve[Math.min(maxBucket, Math.floor(c.cmc || 0))] += 1;
    }
    return curve;
}

export function typeCounts(cards) {
    const counts = {};
    for (const c of cards) counts[c.type] = (counts[c.type] || 0) + 1;
    return counts;
}

export function groupByType(cards) {
    const groups = new Map(TYPE_ORDER.map((t) => [t, []]));
    for (const c of cards) (groups.get(c.type) || groups.get('Other')).push(c);
    for (const list of groups.values()) list.sort((a, b) => (a.cmc - b.cmc) || a.name.localeCompare(b.name));
    return [...groups.entries()].filter(([, list]) => list.length);
}

export function averageManaValue(cards) {
    const spells = cards.filter(onCurve);
    if (!spells.length) return 0;
    return spells.reduce((s, c) => s + (c.cmc || 0), 0) / spells.length;
}

const RAMP_TEXT = /search your library for (?:a|an|up to \w+|two) (?:basic )?(?:land|forest|plains|island|swamp|mountain)|put (?:a|up to \w+) land cards? .*onto the battlefield/i;

/** Cheap mana rocks, mana dorks and land-fetching ramp. */
export function isRamp(card) {
    if (isLand(card) || (card.cmc || 0) > 3) return false;
    if ((card.roles || []).includes('ramp')) return true;   // Scryfall oracle tag (server-provided)
    if ((card.producedMana || []).length) return true;
    return RAMP_TEXT.test(card.oracleText || '');
}

export const CONDITIONAL_ANY = 0.75;   // Exotic Orchard, Reflecting Pool, Thriving lands' chosen color
export const RESTRICTED_ANY = 0.5;     // "Spend this mana only..." (Cavern of Souls, Unclaimed Territory)
const BASIC_TYPES = { plains: 'W', island: 'U', swamp: 'B', mountain: 'R', forest: 'G' };

// ---------- what a land makes ----------
const ADD_SYMBOLS = /\{([WUBRG])\}/g;

/**
 * How much a land counts as a source of each color in `identity` (0..1 per color).
 * Plain lands and duals: 1 for each color. Command Tower / City of Brass: 1 for every color.
 * Conditional "any color" lands (Exotic Orchard, Reflecting Pool, a Thriving land's chosen color): 0.75.
 * Restricted mana (Cavern of Souls): 0.5. Fetch lands: 1 for each basic type they can find.
 */
export function landSources(card, identity) {
    const out = {};
    const text = card.oracleText || '';
    const produced = (card.producedMana || []).filter((c) => identity.includes(c));
    const set = (c, v) => { if (identity.includes(c)) out[c] = Math.max(out[c] || 0, v); };

    if (produced.length) {
        const anyColor = /any color|any one color|any type|chosen color|commander's color identity/i.test(text);
        const explicit = new Set([...text.matchAll(ADD_SYMBOLS)].map((m) => m[1]));
        if (!anyColor) {
            for (const c of produced) set(c, 1);
        } else {
            const restricted = /spend this mana only|spend that mana only/i.test(text);
            const unconditional = /commander's color identity/i.test(text)
                || (/add one mana of any color/i.test(text) && !/could produce|chosen color|choose a color/i.test(text));
            const anyWeight = restricted ? RESTRICTED_ANY : unconditional ? 1 : CONDITIONAL_ANY;
            for (const c of produced) set(c, explicit.has(c) ? 1 : anyWeight);
        }
        return out;
    }
    // Fetch lands: what they can find.
    const fetch = text.match(/search your library for ([^.]*)/i);
    if (fetch && /land|plains|island|swamp|mountain|forest/i.test(fetch[1])) {
        const types = [...fetch[1].matchAll(/plains|island|swamp|mountain|forest/gi)].map((m) => BASIC_TYPES[m[0].toLowerCase()]);
        if (types.length) types.forEach((c) => set(c, 1));
        else if (/basic land/i.test(fetch[1])) identity.forEach((c) => set(c, 1));   // Evolving Wilds, Fabled Passage
    }
    return out;
}

export const LANDS_AT_60 = 24;
export const LANDS_AT_100 = 39;

/**
 * Recommended total land count: 24 lands at 60 cards and 39 at 100,
 * linear in between (32 at 80).
 */
export const isConspiracy = (card) => /Conspiracy/.test(card?.typeLine || '');

/**
 * Lands for a deck: 24 at 60 cards, 39 at 100, scaled to the target size. If you keep more spells than a
 * deck of that size has room for (finishing bigger, e.g. for self-mill), the lands grow with them.
 */
export function recommendedLandCount(spells, deckSize) {
    const avg = averageManaValue(spells);
    const ramp = spells.filter(isRamp).length;
    const base = Math.floor(LANDS_AT_60 + ((deckSize - 60) * (LANDS_AT_100 - LANDS_AT_60)) / 40 + 0.5);   // 24 at 60, 39 at 100
    const slots = deckSize - 1 - base;
    const lands = spells.length > slots ? Math.round((spells.length * base) / slots) : base;
    return { lands, avgManaValue: avg, rampCount: ramp };
}

/** Split `count` into integers proportional to `weights` (largest remainder). */
export function apportion(count, weights) {
    const keys = Object.keys(weights).filter((k) => weights[k] > 0);
    const out = Object.fromEntries(Object.keys(weights).map((k) => [k, 0]));
    const total = keys.reduce((s, k) => s + weights[k], 0);
    if (!total || count <= 0) return out;
    const exact = keys.map((k) => [k, (count * weights[k]) / total]);
    let used = 0;
    for (const [k, v] of exact) { out[k] = Math.floor(v); used += out[k]; }
    exact.sort((a, b) => (b[1] % 1) - (a[1] % 1));
    for (let i = 0; used < count; i = (i + 1) % exact.length, used++) out[exact[i][0]] += 1;
    return out;
}

/**
 * Recommend basics for a deck.
 * - total lands from recommendedLandCount (or `targetLands` if the player set one)
 * - basics = total lands - nonbasic lands kept
 * - color split follows colored pips (commander weighted x3), minus colors the nonbasics already make
 */
export function recommendBasics({ commander, spells, nonbasicLands, deckSize, targetLands = null }) {
    const identity = (commander.colorIdentity || []).filter((c) => COLORS.includes(c));
    const rec = recommendedLandCount(spells, deckSize);
    const totalLands = targetLands ?? rec.lands;
    const basicsTotal = Math.max(0, totalLands - nonbasicLands.length);

    if (!identity.length) {
        return { ...rec, totalLands, basics: { C: basicsTotal }, pips: {}, sources: {} };
    }

    const pips = Object.fromEntries(identity.map((c) => [c, 0]));
    const addPips = (card, weight) => {
        const p = colorPips(card);
        for (const c of identity) pips[c] += p[c] * weight;
    };
    for (const s of spells) addPips(s, 1);
    addPips(commander, 3);
    // A color in the identity should never get zero sources.
    for (const c of identity) pips[c] = Math.max(pips[c], 0.5);

    const sources = Object.fromEntries(identity.map((c) => [c, 0]));
    for (const land of nonbasicLands) {
        for (const [c, v] of Object.entries(landSources(land, identity))) sources[c] += v;
    }

    // Desired sources per color across all lands, then subtract what nonbasics provide.
    const desired = apportion(totalLands, pips);
    const need = Object.fromEntries(identity.map((c) => [c, Math.max(0.25, desired[c] - sources[c])]));
    const basics = apportion(basicsTotal, need);
    return { ...rec, totalLands, basics, pips, sources };
}

/** Score for suggesting cuts: EDHRec synergy and popularity (higher = keep). */
export function keepScore(card) {
    return 1.5 * (card.synergy || 0) + (card.inclusionRate || 0) + (card.autoPicked ? -0.05 : 0);
}

/** Suggest which spells to cut so the deck lands on `deckSize`. Returns rounds to cut. */
export function suggestCuts({ spells, nonbasicLands, basicsCount, deckSize }) {
    const total = 1 + spells.length + nonbasicLands.length + basicsCount;
    const excess = total - deckSize;
    if (excess <= 0) return [];
    return [...spells].sort((a, b) => keepScore(a) - keepScore(b)).slice(0, excess).map((c) => c.round);
}

export function deckTotal({ keptCards, basics }) {
    return 1 + keptCards.length + Object.values(basics).reduce((s, n) => s + (n || 0), 0);
}

export function deckListText(commander, cards, basics) {
    const lines = [`1 ${commander.name}`];
    const sorted = [...cards].sort((a, b) =>
        (TYPE_ORDER.indexOf(a.type) - TYPE_ORDER.indexOf(b.type)) || (a.cmc - b.cmc) || a.name.localeCompare(b.name));
    for (const c of sorted) lines.push(`1 ${c.name}`);
    for (const color of ['W', 'U', 'B', 'R', 'G', 'C']) {
        if (basics[color]) lines.push(`${basics[color]} ${BASIC_FOR_COLOR[color]}`);
    }
    return lines.join('\n');
}
