// Deck essentials + pick tips. Pure logic (no DOM), unit-tested with `node --test`.
//
// Essentials are the "vegetables" every Commander deck needs (agreed list): ramp, card
// advantage and removal. Board wipes are tracked but hidden: they're never "needed", we only
// warn when a deck has too many. Counterspells don't count toward anything.
// Roles come from the server (Scryfall oracle tags + rules in api/card_roles.py); targets
// come from EDHREC's average deck for the commander at the chosen bracket, scaled to deck size.

export const ESSENTIALS = [
    { key: 'ramp', label: 'Ramp', roles: ['ramp'],
        blurb: 'Lasting extra mana: mana rocks, mana creatures and spells that put lands onto the battlefield. One-shot rituals and one-time Treasures don\'t count.' },
    { key: 'advantage', label: 'Card advantage', roles: ['advantage'],
        blurb: 'Cards that leave you with more cards: real draw, impulse draw, wheels and returning cards to hand. Cantrips and loot effects only replace themselves, so they don\'t count.' },
    { key: 'removal', label: 'Removal', roles: ['removal'],
        blurb: 'Targeted answers to a permanent: destroy, exile, damage, edicts and bounce. Counterspells don\'t count.' },
    { key: 'wipe', label: 'Board wipes', roles: ['wipe'], hidden: true,
        blurb: 'Mass removal (including one-sided wipes and mass bounce). Not something to chase in a draft, but too many make a deck that only reacts.' },
];

const isLand = (c) => c.type === 'Land';
const bucket = (c) => Math.min(7, Math.floor(c.cmc || 0));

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
export function targetExplanation(essential, target, commanderName, deckSize, bracketLabel = null) {
    const t = target || {};
    const scaled = `Scaled to your ${deckSize}-card deck: about ${t.target}.`;
    const generic = `General guideline: about ${t.genericPer99} per 100 cards.`;
    const who = bracketLabel ? `${bracketLabel} ${commanderName} decks` : `${commanderName} decks`;
    if (essential.hidden) {
        return `${essential.label}: ${essential.blurb} ${who} on EDHREC run about ${Math.round(t.commanderPer99 ?? t.genericPer99 ?? 0)} per 100 cards (${t.target} for your deck).`;
    }
    if (t.source === 'commander' && t.commanderPer99 != null) {
        const clamped = Math.abs((t.per99 ?? 0) - t.commanderPer99) > 0.5 ? ` (we cap unusual averages at ${t.per99})` : '';
        return `${essential.label}: ${essential.blurb} ${who} on EDHREC run about ${Math.round(t.commanderPer99)} per 100 cards${clamped}. ${scaled} ${generic}`;
    }
    return `${essential.label}: ${essential.blurb} ${generic} ${scaled}`;
}

const avgMv = (cards) => {
    const spells = cards.filter((c) => !isLand(c));
    return spells.length ? spells.reduce((s, c) => s + (c.cmc || 0), 0) / spells.length : 0;
};

/**
 * Status of each essential given draft progress (share of spell picks made, 0..1).
 * Hidden essentials (board wipes) are only ever 'ok' or 'toomany'.
 */
export function essentialStatus(pool, targets, progress) {
    const counts = essentialCounts(pool);
    return ESSENTIALS.map((e) => {
        const target = targets?.essentials?.[e.key]?.target ?? 0;
        const have = counts[e.key];
        let status = 'ok';
        if (e.hidden) status = have > target ? 'toomany' : 'ok';
        else if (have >= target) status = have >= target + 2 ? 'plenty' : 'met';
        else if (progress >= 0.4 && have < target * progress - 0.75) status = 'behind';
        return { ...e, have, target, status };
    });
}

/** Curve analysis: counts per mana value vs. the commander's typical curve at this point of the draft. */
export function curveStatus(pool, targets, progress) {
    const spells = pool.filter((c) => !isLand(c));
    const counts = new Array(8).fill(0);
    for (const c of spells) counts[bucket(c)] += 1;
    const cmdCmc = Math.min(7, targets?.commanderCmc ?? -1);
    const expected = (targets?.curve || new Array(8).fill(0)).map((n, i) => {
        // The commander already occupies its own mana value, so the deck wants fewer cards there.
        const share = i === cmdCmc ? 0.75 : 1;
        return n * share * progress;
    });
    return { counts, expected, cmdCmc, avg: avgMv(spells), spells: spells.length };
}

const CROWD_SLACK = (late) => (late ? 1 : 1.5);
const SAME_COST_MIN = 3;   // only warn about the commander's own mana value once you already have a few there

/**
 * Tip for the current pick, or null.
 *   pool, offers, targets, round, spellRounds; commanderName is optional (for nicer text).
 * Curve advice starts at 20% of the draft; essentials advice at 40% (louder after 70%).
 */
export function pickTip({ pool, offers, targets, round, spellRounds, commanderName = 'your commander' }) {
    if (!offers?.length || !targets || round >= spellRounds) return null;
    const progress = round / spellRounds;
    if (progress < 0.2) return null;
    const late = progress >= 0.7;
    const remaining = spellRounds - round;
    const ideal = new Set(targets.idealRampCmc || []);

    // 1) A missing essential that one of the offered cards fills (from 40% of the draft).
    if (progress >= 0.4) {
        const needs = essentialStatus(pool, targets, progress)
            .filter((s) => !s.hidden && s.have < s.target)
            .map((s) => ({ ...s, gap: s.target * progress - s.have, urgency: (s.target - s.have) / Math.max(1, remaining) }))
            .filter((s) => (late ? s.gap > 0 : s.gap >= 1.5) || s.urgency >= 0.5)
            .sort((a, b) => b.urgency - a.urgency || b.gap - a.gap);
        for (const need of needs) {
            const fits = offers.map((c, i) => [c, i]).filter(([c]) => essentialsOf(c).includes(need.key));
            if (!fits.length) continue;
            // Prefer ramp that curves into the commander.
            const [card, index] = fits.find(([c]) => need.key === 'ramp' && ideal.has(Math.floor(c.cmc || 0))) || fits[0];
            const curveBonus = need.key === 'ramp' && ideal.has(Math.floor(card.cmc || 0))
                ? ` At ${card.cmc} mana it lets you cast ${commanderName} a turn early.` : '';
            return { kind: 'need', index, essential: need.key,
                text: `You have ${need.have} of ~${need.target} ${need.label.toLowerCase()}. ${card.name} would help.${curveBonus}` };
        }
    }

    // 2) Curve: crowding at the commander's mana value, other crowded costs, or a heavy curve.
    const cs = curveStatus(pool, targets, progress);
    if (cs.spells >= 4) {
        const crowded = (b) => cs.counts[b] >= cs.expected[b] + CROWD_SLACK(late);
        const underfilled = (b) => cs.counts[b] < cs.expected[b] - 0.5;
        const offerBuckets = offers.map((c) => (isLand(c) ? -1 : bucket(c)));
        const alternative = (skip) => {
            const options = offers.map((c, i) => i).filter((i) => offerBuckets[i] >= 0 && !skip(offerBuckets[i]));
            options.sort((a, b) => (underfilled(offerBuckets[b]) - underfilled(offerBuckets[a])) || (offerBuckets[a] - offerBuckets[b]));
            return options[0];
        };

        if (cs.cmdCmc >= 0 && cs.counts[cs.cmdCmc] >= SAME_COST_MIN && crowded(cs.cmdCmc) && offerBuckets.includes(cs.cmdCmc)) {
            const alt = alternative((b) => b === cs.cmdCmc);
            if (alt !== undefined) {
                return { kind: 'curve', index: alt,
                    text: `You already have ${cs.counts[cs.cmdCmc]} cards with the same mana cost as ${commanderName} (${cs.cmdCmc}). ${offers[alt].name} keeps your turns from colliding.` };
            }
        }
        const gapIndex = offers.findIndex((c, i) => offerBuckets[i] >= 0 && underfilled(offerBuckets[i])
            && offerBuckets.some((b, j) => j !== i && b >= 0 && crowded(b)));
        if (gapIndex >= 0) {
            const b = offerBuckets[gapIndex];
            return { kind: 'curve', index: gapIndex,
                text: `Your curve is thin at ${b === 7 ? '7+' : b} mana (${cs.counts[b]} so far, ~${Math.round(cs.expected[b])} typical by now). ${offers[gapIndex].name} fills it.` };
        }
        if (targets.averageManaValue && cs.avg > targets.averageManaValue + 0.35) {
            const costs = offers.map((c, i) => (offerBuckets[i] < 0 ? 99 : c.cmc || 0));
            const cheapest = costs.indexOf(Math.min(...costs));
            const priciest = Math.max(...costs.filter((x) => x < 99));
            if (cheapest >= 0 && priciest - costs[cheapest] >= 1) {
                return { kind: 'curve', index: cheapest,
                    text: `Your curve is getting heavy (average ${cs.avg.toFixed(1)} vs ~${targets.averageManaValue.toFixed(1)} typical). ${offers[cheapest].name} is cheaper.` };
            }
        }
    }
    return null;
}

/**
 * Chips for one offered card: essentials it fills (need | ok | plenty; wipes only warn when
 * there are too many), plus curve warnings (same cost as the commander / crowded cost) and
 * "curves into your commander" for well-costed ramp.
 */
export function offerChips(card, pool, targets, progress) {
    const status = Object.fromEntries(essentialStatus(pool, targets, progress).map((s) => [s.key, s]));
    const chips = [];
    for (const key of essentialsOf(card)) {
        const s = status[key];
        if (s.hidden) {
            if (s.have >= s.target) chips.push({ key, label: s.label, status: 'toomany', have: s.have, target: s.target });
            continue;
        }
        let chip = 'ok';
        if (s.status === 'behind') chip = 'need';
        else if (s.have >= s.target + 1 && s.target > 0) chip = 'plenty';
        chips.push({ key, label: s.label, status: chip, have: s.have, target: s.target });
    }
    if (!isLand(card) && targets) {
        const ideal = new Set(targets.idealRampCmc || []);
        if (essentialsOf(card).includes('ramp') && ideal.has(Math.floor(card.cmc || 0))) {
            chips.push({ key: 'curve', label: 'Curves into commander', status: 'good' });
        }
        if (progress >= 0.2) {
            const cs = curveStatus(pool, targets, progress);
            const b = bucket(card);
            const flooded = cs.counts[b] >= cs.expected[b] + CROWD_SLACK(progress >= 0.7);
            if (b === cs.cmdCmc && cs.counts[b] >= SAME_COST_MIN && flooded) {
                chips.push({ key: 'curve', label: 'Same mana cost as commander', status: 'warn', have: cs.counts[b], target: Math.round(cs.expected[b]) });
            } else if (b !== cs.cmdCmc && flooded) {
                chips.push({ key: 'curve', label: `Lots of ${b === 7 ? '7+' : b}-drops`, status: 'warn', have: cs.counts[b], target: Math.round(cs.expected[b]) });
            }
        }
    }
    return chips;
}
