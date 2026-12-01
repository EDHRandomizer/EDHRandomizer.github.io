// Deck essentials + pick tips. Pure logic (no DOM), unit-tested with `node --test`.
//
// Essentials are the "vegetables" every Commander deck needs (agreed list): ramp, card
// advantage, removal and board wipes. Counterspells don't count toward any of them.
// Roles come from the server (Scryfall oracle tags + rules in api/card_roles.py); targets
// come from EDHREC's average deck for the commander, scaled to the deck size.

export const ESSENTIALS = [
    { key: 'ramp', label: 'Ramp', roles: ['ramp'],
        blurb: 'Lasting extra mana: mana rocks, mana creatures and spells that put lands onto the battlefield. One-shot rituals don\'t count.' },
    { key: 'advantage', label: 'Card advantage', roles: ['advantage'],
        blurb: 'Cards that leave you with more cards: real draw, impulse draw, wheels and returning cards to hand. Cantrips and loot effects only replace themselves, so they don\'t count.' },
    { key: 'removal', label: 'Removal', roles: ['removal'],
        blurb: 'Targeted answers to a permanent: destroy, exile, damage, edicts and bounce. Counterspells don\'t count.' },
    { key: 'wipe', label: 'Board wipes', roles: ['wipe'],
        blurb: 'Mass removal (including one-sided wipes and mass bounce) that resets the board when you fall behind.' },
];

const isLand = (c) => c.type === 'Land';

/** Which essentials a card fills (lands never count). */
export function essentialsOf(card) {
    if (!card || isLand(card)) return [];
    const roles = new Set(card.roles || []);
    return ESSENTIALS.filter((e) => e.roles.some((r) => roles.has(r))).map((e) => e.key);
}

export function essentialCounts(cards) {
    const counts = Object.fromEntries(ESSENTIALS.map((e) => [e.key, 0]));
    for (const c of cards) for (const k of essentialsOf(c)) counts[k] += 1;
    return counts;
}

/** Human explanation of a target, for the hover tooltip. */
export function targetExplanation(essential, target, commanderName, deckSize) {
    const t = target || {};
    const scaled = `Scaled to your ${deckSize}-card deck: about ${t.target}.`;
    const generic = `General guideline: about ${t.genericPer99} per 100 cards.`;
    if (t.source === 'commander' && t.commanderPer99 != null) {
        const clamped = Math.abs((t.per99 ?? 0) - t.commanderPer99) > 0.5 ? ` (we cap unusual averages at ${t.per99})` : '';
        return `${essential.label}: ${essential.blurb} ${commanderName} decks on EDHREC run about ${Math.round(t.commanderPer99)} per 100 cards${clamped}. ${scaled} ${generic}`;
    }
    return `${essential.label}: ${essential.blurb} ${generic} ${scaled}`;
}

const avgMv = (cards) => {
    const spells = cards.filter((c) => !isLand(c));
    return spells.length ? spells.reduce((s, c) => s + (c.cmc || 0), 0) / spells.length : 0;
};

/**
 * Status of each essential given draft progress.
 * progress = share of spell picks already made (0..1).
 */
export function essentialStatus(pool, targets, progress) {
    const counts = essentialCounts(pool);
    return ESSENTIALS.map((e) => {
        const target = targets?.essentials?.[e.key]?.target ?? 0;
        const have = counts[e.key];
        const pace = target * progress;
        let status = 'ok';
        if (have >= target) status = have >= target + 2 ? 'plenty' : 'met';
        else if (progress >= 0.4 && have < pace - 0.75) status = 'behind';
        return { ...e, have, target, status };
    });
}

/**
 * Tip for the current pick, or null. Quiet early in the draft; more willing to speak later.
 *   pool       - cards picked so far
 *   offers     - the cards on offer this round
 *   targets    - server targets ({essentials, curve, averageManaValue})
 *   round      - current round index
 *   spellRounds- number of spell rounds
 */
export function pickTip({ pool, offers, targets, round, spellRounds }) {
    if (!offers?.length || !targets || round >= spellRounds) return null;
    const progress = round / spellRounds;
    if (progress < 0.4) return null;
    const late = progress >= 0.7;
    const remaining = spellRounds - round;
    const status = essentialStatus(pool, targets, progress);

    // 1) A missing essential that one of the offered cards fills.
    const needs = status
        .filter((s) => s.have < s.target)
        .map((s) => ({ ...s, gap: s.target * progress - s.have, urgency: (s.target - s.have) / Math.max(1, remaining) }))
        .filter((s) => (late ? s.gap > 0 : s.gap >= 1.5) || s.urgency >= 0.5)
        .sort((a, b) => b.urgency - a.urgency || b.gap - a.gap);
    for (const need of needs) {
        const idx = offers.findIndex((c) => essentialsOf(c).includes(need.key));
        if (idx >= 0) {
            return {
                kind: 'need', index: idx, essential: need.key,
                text: `You have ${need.have} of ~${need.target} ${need.label.toLowerCase()}. ${offers[idx].name} would help.`,
            };
        }
    }

    // 2) Curve getting heavy: point at a clearly cheaper option.
    const spells = pool.filter((c) => !isLand(c));
    if (spells.length >= 6 && targets.averageManaValue) {
        const avg = avgMv(spells);
        const highEnd = spells.filter((c) => (c.cmc || 0) >= 5).length;
        const highTarget = (targets.curve || []).slice(5).reduce((a, b) => a + b, 0);
        const heavy = avg > targets.averageManaValue + 0.45 || highEnd > highTarget * progress + (late ? 1 : 2);
        if (heavy) {
            const costs = offers.map((c) => (isLand(c) ? 99 : c.cmc || 0));
            const cheapest = costs.indexOf(Math.min(...costs));
            if (cheapest >= 0 && Math.max(...costs.filter((x) => x < 99)) - costs[cheapest] >= 2 && costs[cheapest] <= 3) {
                return {
                    kind: 'curve', index: cheapest,
                    text: `Your curve is getting heavy (average ${avg.toFixed(1)} vs ~${targets.averageManaValue.toFixed(1)} typical). ${offers[cheapest].name} is cheaper.`,
                };
            }
        }
    }
    return null;
}

/** Per-offer essential chips: [{key, label, status}] where status is need | ok | plenty. */
export function offerChips(card, pool, targets, progress) {
    const status = Object.fromEntries(essentialStatus(pool, targets, progress).map((s) => [s.key, s]));
    return essentialsOf(card).map((key) => {
        const s = status[key];
        let chip = 'ok';
        if (s.status === 'behind') chip = 'need';
        else if (s.have >= s.target + 1 && s.target > 0) chip = 'plenty';
        return { key, label: s.label, status: chip, have: s.have, target: s.target };
    });
}
