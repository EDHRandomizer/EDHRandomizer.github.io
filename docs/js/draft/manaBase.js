// Mana base math: how many sources of each color a deck needs, and how many its lands provide.
// Pure (no DOM); unit-tested with `node --test`.
//
// Model ("how many sources do I need", the same idea as Frank Karsten's mana base tables):
//   A spell that needs P pips of a color on turn T is "on time" if, among the 7 + T cards you've
//   seen by then (multiplayer Commander draws on turn 1), at least P are sources of that color.
//   With S sources in a library of N cards that's a hypergeometric probability; the requirement is
//   the smallest S that gets you there CONFIDENCE (90%) of the time.
// Per color the need is the larger of
//   - your commander: castable on curve (its mana value turn) - the hard minimum, and
//   - your spells of that color: a typical early demanding one (75th percentile of their
//     requirements, so one odd 1-drop doesn't dominate), softened when you only have a couple
//     of cards in that color (a splash needs fewer sources).

import { COLORS, apportion, colorPips, isLand, isMdfcLand, landSources, onCurve, recommendedLandCount } from './deckMath.js?v=2470f082';

export { landSources };

export const CONFIDENCE = 0.9;
// ---------- probability ----------
const LOG_FACT = [0];
function logFact(n) {
    for (let i = LOG_FACT.length; i <= n; i++) LOG_FACT[i] = LOG_FACT[i - 1] + Math.log(i);
    return LOG_FACT[n];
}
const logChoose = (n, k) => (k < 0 || k > n ? -Infinity : logFact(n) - logFact(k) - logFact(n - k));

/** P(at least `atLeast` successes) drawing `draws` cards from `population` with `successes` in it. */
export function probAtLeast(population, successes, draws, atLeast) {
    if (atLeast <= 0) return 1;
    const total = logChoose(population, draws);
    let p = 0;
    for (let x = atLeast; x <= Math.min(successes, draws); x++) {
        p += Math.exp(logChoose(successes, x) + logChoose(population - successes, draws - x) - total);
    }
    return Math.min(1, p);
}

/** Smallest number of sources so `pips` of a color are available by `turn` with CONFIDENCE. */
export function sourcesNeeded(library, pips, turn, confidence = CONFIDENCE) {
    if (pips <= 0) return 0;
    const seen = Math.min(library, 7 + Math.max(1, turn));
    for (let s = pips; s <= library; s++) if (probAtLeast(library, s, seen, pips) >= confidence) return s;
    return library;
}

// ---------- what the deck needs ----------
const wholePips = (card) => {
    const p = colorPips(card);
    return Object.fromEntries(COLORS.map((c) => [c, Math.floor(p[c] + 1e-9)]));   // hybrid pips can be paid with either color
};
const spellTurn = (card, pips) => Math.max(1, Math.floor(card.cmc || 0), Object.values(pips).reduce((a, b) => a + b, 0));

function percentile(values, q) {
    if (!values.length) return 0;
    const sorted = [...values].sort((a, b) => a - b);
    return sorted[Math.max(0, Math.ceil(q * sorted.length) - 1)];
}

/**
 * Sources needed per color: { color: { need, commander, spells, cards } }.
 * `deckSize` includes the commander; the library is everything else.
 */
export function colorRequirements({ commander, spells, deckSize }) {
    const identity = (commander.colorIdentity || []).filter((c) => COLORS.includes(c));
    const library = Math.max(20, deckSize - 1);
    const cmdPips = wholePips(commander);
    const cmdTurn = spellTurn(commander, cmdPips);
    const out = {};
    for (const c of identity) {
        const reqs = [];
        for (const card of spells) {
            if (isLand(card) || !onCurve(card)) continue;
            const pips = wholePips(card);
            if (pips[c] > 0) reqs.push(sourcesNeeded(library, pips[c], spellTurn(card, pips)));
        }
        const fromCommander = sourcesNeeded(library, cmdPips[c], cmdTurn);
        const splash = Math.min(1, 0.5 + reqs.length / 8);           // 1 card: x0.625, 4+ cards: full
        const fromSpells = Math.round(percentile(reqs, 0.75) * splash);
        out[c] = { need: Math.max(fromCommander, fromSpells, 1), commander: fromCommander, spells: fromSpells, cards: reqs.length };
    }
    return out;
}

/**
 * The land-round helper. `lands` are the lands picked so far; `landPicksLeft` more land picks are
 * coming; the rest of the land slots will be basics, which get split toward the shortest colors.
 * Returns rows per color with have / need / projected (with basics) and a status.
 */
export function manaBaseStatus({ commander, pool, deckSize, landPicksLeft = 0 }) {
    const identity = (commander.colorIdentity || []).filter((c) => COLORS.includes(c));
    const spells = pool.filter((c) => !isLand(c));
    const lands = [...pool.filter(isLand), ...spells.filter(isMdfcLand)];   // spell // land cards fill land slots too
    const req = colorRequirements({ commander, spells, deckSize });
    const totalLands = recommendedLandCount(spells, deckSize).lands;
    const basics = Math.max(0, totalLands - lands.length - landPicksLeft);

    const have = Object.fromEntries(identity.map((c) => [c, 0]));
    for (const land of lands) for (const [c, v] of Object.entries(landSources(land, identity))) have[c] += v;
    const deficit = Object.fromEntries(identity.map((c) => [c, Math.max(0, req[c].need - have[c])]));
    const basicSplit = apportion(basics, Object.values(deficit).some((d) => d > 0) ? deficit
        : Object.fromEntries(identity.map((c) => [c, req[c].need])));

    const rows = identity.map((c) => {
        const projected = have[c] + (basicSplit[c] || 0);
        const need = Math.min(req[c].need, totalLands);
        const short = Math.max(0, need - projected);
        const status = short <= 0 ? 'good' : short <= Math.max(1, need * 0.15) ? 'caution' : 'bad';
        return { color: c, have: Math.round(have[c] * 4) / 4, need, basics: basicSplit[c] || 0, projected, short, status, ...req[c], need };
    });
    return { rows, totalLands, basics, landsPicked: lands.length };
}

/** Colors a land would help with right now (short colors it makes), most-needed first. */
export function landHelps(card, status, identity) {
    const src = landSources(card, identity);
    return status.rows.filter((r) => r.short > 0 && (src[r.color] || 0) > 0)
        .sort((a, b) => b.short - a.short).map((r) => ({ color: r.color, weight: src[r.color] }));
}
