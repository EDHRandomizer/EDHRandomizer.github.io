// Deck essentials + pick tips. Pure logic (no DOM), unit-tested with `node --test`.
//
// Essentials are the "vegetables" every Commander deck needs (agreed list): Early Ramp, card
// advantage and removal. Board wipes are tracked but hidden: they're never "needed", we only
// warn when a deck has too many. Counterspells don't count toward anything.
// Roles come from the server (Scryfall oracle tags + rules in api/card_roles.py); targets
// come from EDHREC's average deck for the commander at the chosen bracket, scaled to deck size.

export const ESSENTIALS = [
    { key: 'ramp', label: 'Early Ramp', roles: ['ramp'],
        blurb: 'Lasting extra mana that costs 3 or less (4 or less if your commander\'s decks run a high curve), so it lands before your big turns: mana rocks, mana creatures and spells that put lands onto the battlefield. Later ramp, one-shot rituals and one-time Treasures don\'t count.' },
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

const isXSpell = (c) => /\{X\}/i.test((c?.manaCost || '').split('//')[0]);
const onCurve = (c) => !isLand(c) && !isXSpell(c) && !c.offCurve;   // X spells and cost reducers stay off the curve

const avgMv = (cards) => {
    const spells = cards.filter(onCurve);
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

// Answers (removal, wipes, counterspells, fogs, protection, other instant-speed responses) are cast on
// other players' turns or when needed, so they don't fight the commander for its turn: they still count on
// the curve but never trigger the "same mana cost as your commander" warning.
export function isAnswer(card) {
    const roles = card.roles || [];
    if (roles.includes('removal') || roles.includes('wipe')) return true;
    return /Instant/.test(card.type || card.typeLine || '');   // counterspells, fogs, protection, tricks
}

/** Curve analysis: counts per mana value vs. the commander's typical curve at this point of the draft. */
export function curveStatus(pool, targets, progress) {
    const spells = pool.filter(onCurve);
    const counts = new Array(8).fill(0);
    for (const c of spells) counts[bucket(c)] += 1;
    const cmdCmc = Math.min(7, targets?.commanderCmc ?? -1);
    const expected = (targets?.curve || new Array(8).fill(0)).map((n, i) => {
        // The commander already occupies its own mana value, so the deck wants fewer cards there.
        const share = i === cmdCmc ? 0.75 : 1;
        return n * share * progress;
    });
    // Non-answer cards at the commander's own mana value: the ones that compete for its turn.
    const cmdCount = cmdCmc >= 0 ? spells.filter((c) => bucket(c) === cmdCmc && !isAnswer(c)).length : 0;
    return { counts, expected, cmdCmc, cmdCount, avg: avgMv(spells), spells: spells.length };
}

const CROWD_SLACK = (late) => (late ? 1 : 1.5);
const SAME_COST_MIN = 3;   // only warn about the commander's own mana value once you already have a few there

/**
 * Tip for the current pick, or null.
 *   pool, offers, targets, round, spellRounds; commanderName is optional (for nicer text).
 * Curve advice starts at 20% of the draft; essentials advice at 40% (louder after 70%).
 */
/** Ramp at a cost that casts the commander a turn early; not ramp that only pays off later (firebending, tapped Treasure). */
const curvesIn = (card, ideal) => ideal.has(Math.floor(card.cmc || 0)) && !(card.roles || []).includes('slowramp');

// ---------- pace tips: creatures and card advantage ----------
// The two things a deck can't do without (no board, or no cards in hand). Simulated drafts with real pools
// showed the chance an offer holds one stays steady all draft, so the risk is only falling behind. The server
// sends that chance per commander (targets.offerOdds, api/draft_engine.py offer_odds).
export const PACE = {
    firstPick: 5,      // the opening picks stay free
    take: 2 / 3,       // you'll also want other cards: assume you take one in 2 of 3 offers that have one
    confidence: 0.85,  // tip when passing this pick drops your chance to reach the target below this
    lastChance: 0.5,   // stronger wording when even taking every one you see probably won't get there
};

/** Chance of finding `need` more in `picks` picks, when each offer holds one with chance q and you take it at `take`. */
export function reachChance(q, picks, need, take = PACE.take) {
    if (need <= 0) return 1;
    const p = Math.max(0, Math.min(1, q * take));
    let dist = new Array(need + 1).fill(0);
    dist[0] = 1;
    for (let i = 0; i < picks; i++) {
        const next = new Array(need + 1).fill(0);
        for (let k = 0; k <= need; k++) {
            next[Math.min(need, k + 1)] += dist[k] * p;
            next[k] += dist[k] * (1 - p);
        }
        dist = next;
    }
    return dist[need];
}

/** Creatures and card advantage at risk of ending short, with the chance of making it if you pass this pick. */
export function paceNeeds({ pool, targets, round, spellRounds, deckSize = 60 }) {
    const odds = targets?.offerOdds;
    if (!odds || round < PACE.firstPick - 1 || round >= spellRounds) return [];
    const spells = pool.filter((c) => !isLand(c));
    const slots = Math.max(0, deckSize - (targets.recommendedLands || Math.round(deckSize * 0.4)));
    const creatureTarget = Math.round(typeStatus(pool, targets.typeWeights, slots).find((t) => t.type === 'Creature')?.target || 0);
    const kinds = [
        { key: 'creature', label: 'creatures', one: 'creature', target: creatureTarget, q: odds.creature,
            have: spells.filter((c) => c.type === 'Creature').length, fits: (c) => c.type === 'Creature' },
        { key: 'advantage', label: 'card advantage', one: 'card advantage', target: targets.essentials?.advantage?.target || 0,
            q: odds.advantage, have: essentialCounts(pool).advantage, fits: (c) => essentialsOf(c).includes('advantage') },
    ];
    const after = spellRounds - round - 1;          // picks left once this one is passed
    return kinds.filter((k) => k.target > 0 && k.q > 0 && k.have < k.target).map((k) => ({
        ...k,
        chance: reachChance(k.q, after, k.target - k.have),
        bestCase: reachChance(k.q, after + 1, k.target - k.have, 1),
    })).filter((k) => k.chance < PACE.confidence).sort((a, b) => a.chance - b.chance);
}

function paceTip(args, offers, commanderName) {
    for (const need of paceNeeds(args)) {
        const fits = offers.map((c, i) => [c, i]).filter(([c]) => need.fits(c));
        if (!fits.length) continue;
        const [card, index] = fits.sort(([a], [b]) => (b.synergy || 0) - (a.synergy || 0))[0];
        const scarce = need.q < 0.5 ? ` ${need.label[0].toUpperCase()}${need.label.slice(1)} is scarce for ${commanderName} (about 1 offer in ${Math.round(1 / need.q)}).` : '';
        const text = need.bestCase < PACE.lastChance
            ? `You have ${need.have} of ~${need.target} ${need.label} and you'll likely end up short: take every one you see. ${card.name} is one.`
            : `You have ${need.have} of ~${need.target} ${need.label}.${scarce} Take ${card.name} now or you'll likely run short.`;
        return { kind: 'pace', index, essential: need.key === 'advantage' ? 'advantage' : null,
            ribbon: need.key === 'creature' ? 'Needs creatures' : 'Needs card advantage', text };
    }
    return null;
}

export function pickTip({ pool, offers, targets, round, spellRounds, commanderName = 'your commander', deckSize = 60 }) {
    if (!offers?.length || !targets || round >= spellRounds) return null;
    const pace = paceTip({ pool, targets, round, spellRounds, deckSize }, offers, commanderName);
    if (pace) return pace;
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
            const [card, index] = fits.find(([c]) => need.key === 'ramp' && curvesIn(c, ideal)) || fits[0];
            const curveBonus = need.key === 'ramp' && curvesIn(card, ideal)
                ? ` At ${card.cmc} mana it lets you cast ${commanderName} a turn early.` : '';
            return { kind: 'need', index, essential: need.key, ribbon: `Needs ${need.label.toLowerCase()}`,
                text: `You have ${need.have} of ~${need.target} ${need.label.toLowerCase()}. ${card.name} would help.${curveBonus}` };
        }
    }

    // 2) Curve: crowding at the commander's mana value, other crowded costs, or a heavy curve.
    const cs = curveStatus(pool, targets, progress);
    if (cs.spells >= 4) {
        const crowded = (b) => cs.counts[b] >= cs.expected[b] + CROWD_SLACK(late);
        // Only really thin spots count: under half of what's typical by now and 3+ short.
        const underfilled = (b) => cs.counts[b] <= cs.expected[b] * 0.5 && cs.expected[b] - cs.counts[b] >= 3;
        const offerBuckets = offers.map((c) => (onCurve(c) ? bucket(c) : -1));
        const cmdCrowded = cs.cmdCmc >= 0 && cs.cmdCount >= SAME_COST_MIN && cs.cmdCount >= cs.expected[cs.cmdCmc] + CROWD_SLACK(late);
        const alternative = (skip) => {
            const options = offers.map((c, i) => i).filter((i) => offerBuckets[i] >= 0 && !skip(offerBuckets[i]));
            options.sort((a, b) => (underfilled(offerBuckets[b]) - underfilled(offerBuckets[a])) || (offerBuckets[a] - offerBuckets[b]));
            return options[0];
        };

        if (cmdCrowded && offers.some((c, i) => offerBuckets[i] === cs.cmdCmc && !isAnswer(c))) {
            const alt = alternative((b) => b === cs.cmdCmc);
            if (alt !== undefined) {
                return { kind: 'curve', index: alt, ribbon: 'Different cost',
                    text: `You already have ${cs.cmdCount} cards with the same mana cost as ${commanderName} (${cs.cmdCmc}). ${offers[alt].name} keeps your turns from colliding.` };
            }
        }
        const gapIndex = offers.findIndex((c, i) => offerBuckets[i] >= 0 && underfilled(offerBuckets[i])
            && offerBuckets.some((b, j) => j !== i && b >= 0 && crowded(b)));
        if (gapIndex >= 0) {
            const b = offerBuckets[gapIndex];
            return { kind: 'curve', index: gapIndex, ribbon: `Low ${b === 7 ? '7+' : b}-drop count`,
                text: `Your curve is thin at ${b === 7 ? '7+' : b} mana (${cs.counts[b]} so far, ~${Math.round(cs.expected[b])} typical by now). ${offers[gapIndex].name} fills it.` };
        }
        if (targets.averageManaValue && cs.avg > targets.averageManaValue + 0.35) {
            const costs = offers.map((c, i) => (offerBuckets[i] < 0 ? 99 : c.cmc || 0));
            const cheapest = costs.indexOf(Math.min(...costs));
            const priciest = Math.max(...costs.filter((x) => x < 99));
            if (cheapest >= 0 && priciest - costs[cheapest] >= 1) {
                return { kind: 'curve', index: cheapest, ribbon: 'Cheaper',
                    text: `Your curve is getting heavy (average ${cs.avg.toFixed(1)} vs ~${targets.averageManaValue.toFixed(1)} typical). ${offers[cheapest].name} is cheaper.` };
            }
        }
    }
    return null;
}

// ---------- card types (lenient: a nudge, never a must) ----------
export const CARD_TYPES = ['Creature', 'Instant', 'Sorcery', 'Artifact', 'Enchantment', 'Planeswalker'];
const TYPE_PLURAL = { Creature: 'creatures', Instant: 'instants', Sorcery: 'sorceries', Artifact: 'artifacts',
    Enchantment: 'enchantments', Planeswalker: 'planeswalkers' };
export const typePlural = (t) => TYPE_PLURAL[t] || `${t.toLowerCase()}s`;

/**
 * Your spells' card-type mix vs. the commander's average deck. Only flags big gaps once you
 * have 10+ spells: 'low' (under 60% of typical and 3+ short) or 'high' (over 160% and 4+ over).
 */
/** `spellSlots`: nonland cards in the finished deck; each type's `target` is its share of those. */
export function typeStatus(pool, typeWeights, spellSlots = 0) {
    const spells = pool.filter((c) => !isLand(c));
    const n = spells.length;
    const total = CARD_TYPES.reduce((a, t) => a + (typeWeights?.[t] || 0), 0) || 1;
    return CARD_TYPES.map((type) => {
        const share = (typeWeights?.[type] || 0) / total;
        const have = spells.filter((c) => c.type === type).length;
        const expected = share * n;
        let status = 'ok';
        if (n >= 10 && have < expected * 0.6 && expected - have >= 3) status = 'low';
        else if (n >= 10 && have > expected * 1.6 && have - expected >= 4) status = 'high';
        return { type, plural: typePlural(type), share, have, expected, target: share * spellSlots, status };
    }).filter((t) => t.share >= 0.03 || t.have > 0);
}

/**
 * Chips for one offered card. Every chip has a tone with one meaning everywhere:
 *   good    (green)  helps your deck right now
 *   neutral (gray)   fine, you're on track
 *   caution (yellow) you're getting a lot of these
 *   bad     (red)    too many already
 *   info    (blue)   a fact about the card (synergy, popularity)
 * and a short `tip` for the hover text. Every card gets at least one chip.
 */
export function offerChips(card, pool, targets, progress) {
    const status = Object.fromEntries(essentialStatus(pool, targets, progress).map((s) => [s.key, s]));
    const chips = [];
    for (const key of essentialsOf(card)) {
        const s = status[key];
        const name = s.label.toLowerCase();
        if (s.hidden) {
            if (s.have >= s.target) {
                chips.push({ key, label: s.label, status: 'toomany', tone: 'bad', have: s.have, target: s.target,
                    tip: `Too many: you already have ${s.have} ${name}; decks like yours run about ${s.target}.` });
            }
            continue;
        }
        if (s.status === 'behind') {
            chips.push({ key, label: s.label, status: 'need', tone: 'good', have: s.have, target: s.target,
                tip: `Your deck needs this: ${s.have} ${name} so far, aim for about ${s.target}.` });
        } else if (s.have >= s.target + 1 && s.target > 0) {
            chips.push({ key, label: s.label, status: 'plenty', tone: 'caution', have: s.have, target: s.target,
                tip: `You already have plenty: ${s.have} ${name} (about ${s.target} is typical).` });
        } else {
            chips.push({ key, label: s.label, status: 'ok', tone: 'neutral', have: s.have, target: s.target,
                tip: `${s.label}: ${s.have} of about ${s.target} so far. You're on track.` });
        }
    }
    if (!isLand(card) && targets) {
        const ideal = new Set(targets.idealRampCmc || []);
        if (essentialsOf(card).includes('ramp') && curvesIn(card, ideal)) {
            chips.push({ key: 'curve', label: 'Curves into commander', status: 'good', tone: 'good',
                tip: 'Early Ramp at this cost lets you cast your commander a turn early.' });
        }
        if (progress >= 0.2 && onCurve(card)) {
            const cs = curveStatus(pool, targets, progress);
            const b = bucket(card);
            const slack = CROWD_SLACK(progress >= 0.7);
            const flooded = cs.counts[b] >= cs.expected[b] + slack;
            const way = cs.counts[b] >= cs.expected[b] + slack + 3;
            const mv = b === 7 ? '7+' : b;
            const cmdFlooded = cs.cmdCount >= SAME_COST_MIN && cs.cmdCount >= cs.expected[b] + slack;
            if (b === cs.cmdCmc && isAnswer(card)) {
                // Answers don't compete for the commander's turn: no warning.
            } else if (b === cs.cmdCmc && cmdFlooded) {
                chips.push({ key: 'curve', label: 'Same mana cost as commander', status: 'warn',
                    tone: cs.cmdCount >= cs.expected[b] + slack + 3 ? 'bad' : 'caution',
                    have: cs.cmdCount, target: Math.round(cs.expected[b]),
                    tip: `You already have ${cs.cmdCount} cards at ${mv} mana (not counting removal and other answers), the same as your commander, so they compete for the same turn.` });
            } else if (b !== cs.cmdCmc && flooded) {
                chips.push({ key: 'curve', label: `Lots of ${mv}-drops`, status: 'warn', tone: way ? 'bad' : 'caution',
                    have: cs.counts[b], target: Math.round(cs.expected[b]),
                    tip: `You already have ${cs.counts[b]} cards at ${mv} mana (about ${Math.round(cs.expected[b])} is typical by now).` });
            } else if (progress >= 0.4 && cs.counts[b] <= cs.expected[b] * 0.5 && cs.expected[b] - cs.counts[b] >= 3) {
                chips.push({ key: 'curve', label: `Low ${mv}-drop count`, status: 'fill', tone: 'good',
                    have: cs.counts[b], target: Math.round(cs.expected[b]),
                    tip: `You only have ${cs.counts[b]} cards at ${mv} mana (about ${Math.round(cs.expected[b])} is typical by now).` });
            }
        }
        const low = typeStatus(pool, targets.typeWeights).find((t) => t.type === card.type && t.status === 'low');
        if (low && chips.length < 3) {
            chips.push({ key: 'type', label: `More ${low.plural}?`, status: 'fill', tone: 'good',
                tip: `You have ${low.have} ${low.plural}; decks with this commander usually have about ${Math.round(low.expected)} by now.` });
        }
    }
    // Something interesting about every card.
    if ((card.synergy || 0) >= 0.2) {
        chips.push({ key: 'info', label: `+${Math.round(card.synergy * 100)}% synergy`, status: 'info', tone: 'info',
            tip: 'Synergy: how much more often decks with your commander play this card than other decks in these colors.' });
    } else if ((card.inclusionRate || 0) >= 0.25) {
        chips.push({ key: 'info', label: `In ${Math.round(card.inclusionRate * 100)}% of decks`, status: 'info', tone: 'info',
            tip: 'How many EDHREC decks with your commander play this card.' });
    }
    if (!chips.length) {
        let label = `${card.type || 'Card'} · ${Math.floor(card.cmc || 0)} mana`;
        let tip = 'Card type and mana value.';
        if ((card.synergy || 0) > 0.02) { label = `+${Math.round(card.synergy * 100)}% synergy`; tip = 'Synergy with your commander on EDHREC.'; }
        else if ((card.inclusionRate || 0) > 0) { label = `In ${Math.max(1, Math.round(card.inclusionRate * 100))}% of decks`; tip = 'How many EDHREC decks with your commander play this card.'; }
        else if (card.source === 'scryfall') { label = 'Wildcard'; tip = "A popular card in your colors that isn't on your commander's EDHREC page."; }
        chips.push({ key: 'info', label, status: 'info', tone: 'info', tip });
    }
    return chips;
}

export const CHIP_LEGEND = [
    ['good', 'Helps your deck right now'],
    ['neutral', 'Fine, you\'re on track'],
    ['caution', 'Getting a lot of these'],
    ['bad', 'Too many already'],
    ['info', 'Fact about the card'],
];
