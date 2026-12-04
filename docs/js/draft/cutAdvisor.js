// Cut advisor: which spells to cut so a deck lands on its target size, and why. Pure logic (no DOM),
// unit-tested with `node --test`.
//
// Every spell gets a "keep value" from several signals, and the plan cuts the lowest one, then scores
// the rest again (so the deck's curve and essentials are judged as they are after each cut: it never
// strips all your removal just because each piece looked weak on its own). The signals:
//   - mana cost: expensive cards cost more to keep, more so when the deck is already top-heavy
//   - curve: a mana value with far more cards than the commander's typical curve
//   - text tags from the server: far-ahead payoffs ("if you control ten or more"), narrow hosers,
//     graveyard hate, fogs, plain bodies with only keywords
//   - win conditions (alternate wins, Craterhoof-style pumps, extra combats, big drains) are never
//     suggested while anything else can go: the draft wants decks that can end games
//   - hard to cast: three or more pips of one color in a three-plus color deck
//   - essentials (ramp, card advantage, removal): protected while the deck is at or below its target,
//     barely protected once there are plenty; too many board wipes counts against the extras
//   - EDHREC: synergy and inclusion on the commander's page. Cards that aren't on the page (silver
//     border, New Cards, list-round picks) are judged as an average card, never as a weak one, and
//     a low inclusion rate alone is only ever a tiebreaker.
//   - raw power: Game Changers and cards played everywhere (EDHREC rank) are kept; so are cards the market
//     prices high (strong new cards whose EDHREC numbers haven't caught up yet)
//   - new cards (out less than about a year): their low EDHREC inclusion is not held against them
//   - bulk: cards that sell for pennies (and that EDHREC doesn't rate) are easy cuts, wherever they sit on the
//     curve, so cuts don't only come off the top
import { COLORS, colorPips, isLand, isXSpell } from './deckMath.js?v=715f4278';
import { ESSENTIALS, essentialCounts, essentialsOf } from './tips.js?v=715f4278';

// Typical non-land curve per 99 cards (buckets 0..7+): used when the commander has no targets.
const GENERIC_CURVE = [1, 8, 16, 15, 10, 6, 3.5, 2.5];
const NUMBER_WORDS = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten'];
const word = (n) => NUMBER_WORDS[n] || String(n);
const pct = (x) => `${Math.round(x * 100)}%`;
const shortName = (name = '') => name.split(',')[0].split(' // ')[0];

const TAG_REASONS = {
    threshold: [0.6, 'Win-more: it does little until you are already far ahead.'],
    hoser: [0.7, 'Narrow: it only works against one color, which you may never face.'],
    graveyardHate: [0.35, 'Situational: graveyard hate does nothing in games where no one uses their graveyard.'],
    fog: [0.4, 'Situational: a fog only buys a turn, it never advances your game.'],
    vanilla: [0.5, 'Plain body: just stats and keywords, nothing that affects the game.'],
};

/** Cards that end games (alternate wins, Craterhoof-style pumps, extra combats, big drains): never suggested
 * as cuts while anything else can go. 'overrun' / 'extraCombat' are the tags of drafts started before 'wincon'. */
export const isWinCondition = (card) => (card.cutTags || []).some((t) => t === 'wincon' || t === 'overrun' || t === 'extraCombat');

/** Whether EDHREC has data for this card on the commander's page. */
export const onCommanderPage = (card) => card.source === 'edhrec' || (card.inclusionRate || 0) > 0 || !!card.synergy;

/** Out less than about a year: EDHREC's numbers for it are still low because few decks have caught up. */
const NEW_CARD_DAYS = 365;
export function isNewCard(card, now = Date.now()) {
    const t = Date.parse(card.releasedAt || '');
    return Number.isFinite(t) && now - t < NEW_CARD_DAYS * 864e5;
}

const BULK_PRICE = 0.5;     // under this a card is bulk: almost no one wants it

/** Raw power from the market price: strong cards cost more (a rough signal, so it tops out early). */
function priceBonus(card) {
    const p = Number(card.price) || 0;
    return p >= 15 ? 0.35 : p >= 6 ? 0.25 : p >= 2.5 ? 0.12 : 0;
}

/** How much EDHREC likes the card for this commander (higher = keep). */
const edhrecValue = (card) => 1.6 * (card.synergy || 0) + Math.min(card.inclusionRate || 0, 0.6);

function median(values) {
    if (!values.length) return 0;
    const s = [...values].sort((a, b) => a - b);
    const m = Math.floor(s.length / 2);
    return s.length % 2 ? s[m] : (s[m - 1] + s[m]) / 2;
}

/** Mana value for cost purposes: X spells cost more than printed, cost reducers less. */
function effectiveCost(card) {
    const cmc = card.cmc || 0;
    if (isXSpell(card)) return cmc + 2;
    if (card.offCurve) return Math.max(0, cmc - 2);
    return cmc;
}

const bucketOf = (cost) => Math.min(7, Math.floor(cost));
const bucketLabel = (b) => (b >= 7 ? '7+ mana cards' : `${word(b)}-drops`);

/** Everything about the deck the per-card judgement needs; rebuilt after every cut. */
function deckContext(spells, { targets, commander }) {
    const n = spells.length || 1;
    const curveTarget = (targets?.curve?.length ? targets.curve : GENERIC_CURVE);
    const curveSum = curveTarget.reduce((a, b) => a + b, 0) || 1;
    const expected = curveTarget.map((x) => (x / curveSum) * n);
    const counts = new Array(8).fill(0);
    let costSum = 0;
    for (const c of spells) {
        const cost = effectiveCost(c);
        counts[bucketOf(cost)] += 1;
        costSum += cost;
    }
    // Essentials targets come from the server already scaled to the deck size.
    const essentialTargets = Object.fromEntries(ESSENTIALS.map((e) => [e.key, targets?.essentials?.[e.key]?.target ?? 0]));
    const typicalAvg = targets?.averageManaValue
        ?? curveTarget.reduce((s, x, i) => s + i * x, 0) / curveSum;
    const onPage = spells.filter(onCommanderPage).map(edhrecValue);
    return {
        n, counts, expected,
        topHeavy: counts[6] + counts[7], topExpected: expected[6] + expected[7],
        avg: costSum / n, typicalAvg,
        essentials: essentialCounts(spells), essentialTargets,
        neutralEdhrec: onPage.length ? median(onPage) : 0.15,
        identity: COLORS.filter((c) => (commander?.colorIdentity || []).includes(c)),
        commanderName: shortName(commander?.name),
    };
}

/**
 * Judge one card in the context of the deck. Returns { value, reasons }: value is how much the card is
 * worth keeping (higher = keep), reasons are the problems with it, most important first.
 */
export function judgeCard(card, ctx) {
    const reasons = [];
    const add = (weight, text) => { if (weight > 0) reasons.push({ weight, text }); };
    let value = 0;

    // --- EDHREC: real data when the card is on the commander's page, an average card otherwise ---
    const fresh = isNewCard(card);
    if (onCommanderPage(card) && fresh) {
        value += Math.max(edhrecValue(card), ctx.neutralEdhrec);      // too new for EDHREC: never below average
    } else if (onCommanderPage(card)) {
        const v = edhrecValue(card);
        value += v;
        const syn = card.synergy || 0;
        const inc = card.inclusionRate || 0;
        if (syn < -0.02) {
            add(Math.max(0.15, ctx.neutralEdhrec - v), `Anti-synergy: ${ctx.commanderName} decks play it ${pct(-syn)} less than other decks that could.`);
        } else if (inc < 0.12 && syn < 0.05 && v < ctx.neutralEdhrec - 0.05) {
            // Only a minor reason on its own: a low inclusion rate is a tiebreaker, never the whole case.
            add(Math.min(0.3, ctx.neutralEdhrec - v), `Loosely tied to ${ctx.commanderName}: in ${pct(inc)} of its decks${syn > 0.005 ? `, ${pct(syn)} synergy` : ''}.`);
        }
    } else {
        value += ctx.neutralEdhrec;     // not on the page (silver border, new cards, list rounds): no penalty
    }

    // --- raw power ---
    if (card.gameChanger) value += 0.5;
    const rank = card.edhrecRank || Infinity;
    const rankBonus = rank <= 150 ? 0.35 : rank <= 600 ? 0.2 : rank <= 2000 ? 0.08 : 0;
    value += Math.max(rankBonus, priceBonus(card));

    // --- mana cost and curve ---
    const cost = effectiveCost(card);
    if (cost >= 5) {
        let pen = 0.16 * (cost - 4);
        const over = ctx.topHeavy - ctx.topExpected;
        let why = `Costs ${card.cmc}${isXSpell(card) ? ' plus X' : ''} mana: expensive cards sit in your hand and are the easiest cuts.`;
        if (cost >= 6 && over > 0.5) {
            pen += Math.min(0.7, 0.25 + 0.1 * over);
            why = `Costs ${card.cmc}${isXSpell(card) ? ' plus X' : ''} mana and the top end is crowded: ${ctx.topHeavy} cards at 6+ mana, about ${Math.round(ctx.topExpected)} is typical.`;
        }
        if (ctx.avg > ctx.typicalAvg + 0.2) {
            pen += 0.25;
            why += ` Your average mana value (${ctx.avg.toFixed(2)}) is above ${ctx.commanderName}'s typical ${ctx.typicalAvg.toFixed(2)}.`;
        }
        add(pen, why);
        value -= pen;
    }
    const b = bucketOf(cost);
    if (b <= 5) {
        const extra = ctx.counts[b] - ctx.expected[b];
        if (extra > 1) {
            const pen = Math.min(0.4, 0.12 * extra);
            add(pen, `Crowded mana value: ${ctx.counts[b]} ${bucketLabel(b)}, about ${Math.round(ctx.expected[b])} is typical.`);
            value -= pen;
        }
    }

    // --- bulk: a card that sells for pennies, isn't an essential, and that EDHREC doesn't rate ---
    const price = card.price == null || card.price === '' ? null : Number(card.price);
    const essential = essentialsOf(card).length > 0;
    if (price != null && price < BULK_PRICE && !essential && !isWinCondition(card) && !card.gameChanger && rankBonus === 0
        && (!onCommanderPage(card) || edhrecValue(card) < ctx.neutralEdhrec + 0.1)) {
        add(0.25, `Bulk card: it sells for $${price.toFixed(2)}, a sign few players rate it.`);
        value -= 0.25;
    }

    // --- what the card does ---
    for (const tag of card.cutTags || []) {
        const [pen, text] = TAG_REASONS[tag] || [];
        if (!pen) continue;
        if (tag === 'vanilla' && (card.cmc || 0) < 2) continue;
        if (tag === 'threshold' && isWinCondition(card)) continue;
        add(pen, text);
        value -= pen;
    }

    // --- hard to cast ---
    if (ctx.identity.length >= 3) {
        const pips = colorPips(card);
        const [color, raw] = Object.entries(pips).sort((a, b) => b[1] - a[1])[0];
        const most = Math.floor(raw);
        if (most >= 3) {
            const pen = 0.2 + 0.1 * (most - 3) + 0.05 * (ctx.identity.length - 3);
            add(pen, `Hard to cast: needs ${color.repeat(most)} in a ${word(ctx.identity.length)}-color deck.`);
            value -= pen;
        }
    }

    // --- essentials: protect what the deck needs, not the surplus ---
    for (const key of essentialsOf(card)) {
        const have = ctx.essentials[key];
        const target = ctx.essentialTargets[key];
        const label = ESSENTIALS.find((e) => e.key === key)?.label.toLowerCase();
        if (key === 'wipe') {
            if (target && have > target) {
                const pen = 0.2 * (have - target);
                add(pen, `Too many board wipes: you have ${have}, about ${Math.round(target)} is plenty.`);
                value -= pen;
            } else value += 0.6;
        } else if (!target || have <= target) value += 0.7;
        else if (have <= target + 2) value += 0.35;
        else {
            value += 0.1;
            add(0.05, `Plenty of ${label}: you have ${have}, the target is ${Math.round(target)}.`);
        }
    }

    // --- you didn't choose it ---
    if (card.autoPicked) {
        add(0.1, 'Auto-picked when your timer ran out.');
        value -= 0.1;
    }

    reasons.sort((a, b) => b.weight - a.weight);
    return { value, reasons: reasons.map((r) => r.text) };
}

/** The fallback explanation when nothing stands out: the card is simply the weakest fit left. */
function weakestFit(card, ctx) {
    if (!onCommanderPage(card)) return 'No clear weakness: it was the closest call left once the deck had to lose a card.';
    return `No clear weakness: it is the least played with ${ctx.commanderName} of what's left (in ${pct(card.inclusionRate || 0)} of its decks).`;
}

/**
 * Plan the cuts: { cuts: [{ round, name, reasons }] } in the order they were chosen. Only spells are cut
 * (lands follow the land target, conspiracies sit in the command zone).
 */
export function planCuts({ spells, nonbasicLands = [], basicsCount = 0, deckSize, targets = null, commander = null }) {
    const total = 1 + spells.length + nonbasicLands.length + basicsCount;
    let excess = total - deckSize;
    const left = spells.filter((c) => !isLand(c));
    const cuts = [];
    // Reasons quote the deck as the player sees it now, so the numbers agree from one card to the next
    // (the scoring itself looks at the deck as it is after each earlier cut).
    const start = deckContext(left, { targets, commander });
    while (excess > 0 && left.length) {
        const ctx = deckContext(left, { targets, commander });
        let worst = null;
        // Any-number cards (Relentless Rats) are a build the player chose; their copies are set with +/-.
        const open = left.filter((c) => c.anyNumber == null);
        if (!open.length) break;
        const pool = open.some((c) => !isWinCondition(c)) ? open.filter((c) => !isWinCondition(c)) : open;
        for (const card of pool) {
            const j = judgeCard(card, ctx);
            if (!worst || j.value < worst.value - 1e-9) worst = { card, ...j };
        }
        const shown = judgeCard(worst.card, start).reasons;
        const reasons = (shown.length ? shown : worst.reasons).slice(0, 2);
        if (!reasons.length) reasons.push(weakestFit(worst.card, ctx));
        cuts.push({ round: worst.card.round, name: worst.card.name, reasons });
        left.splice(left.indexOf(worst.card), 1);
        excess -= 1;
    }
    return { cuts };
}

/** Rounds to cut (the old interface). */
export function suggestCuts(args) {
    return planCuts(args).cuts.map((c) => c.round);
}
