import test from 'node:test';
import assert from 'node:assert/strict';
import { typeStatus, reachChance, paceNeeds,
    ESSENTIALS, curveStatus, essentialCounts, essentialStatus, essentialsOf, offerChips, pickTip, targetExplanation,
} from '../../docs/js/draft/tips.js';

const card = (name, roles = [], cmc = 2, type = 'Creature') => ({ name, roles, cmc, type });
const targets = {
    essentials: { ramp: { target: 6 }, advantage: { target: 6 }, removal: { target: 6 }, wipe: { target: 2 } },
    curve: [0, 4, 9, 8, 6, 3, 2, 1], averageManaValue: 3.0, commanderCmc: 4, idealRampCmc: [2],
};
const many = (n, f) => Array.from({ length: n }, (_, i) => f(i));

test('essentials: ramp, card advantage, removal visible; board wipes hidden; lands never count', () => {
    assert.deepEqual(ESSENTIALS.map((e) => e.key), ['ramp', 'advantage', 'removal', 'wipe']);
    assert.deepEqual(ESSENTIALS.filter((e) => e.hidden).map((e) => e.key), ['wipe']);
    assert.deepEqual(essentialsOf(card('Counterspell', ['counter'])), []);
    assert.deepEqual(essentialsOf(card('Fetch', ['ramp'], 0, 'Land')), []);
    assert.deepEqual(essentialCounts([card('a', ['ramp', 'advantage']), card('b', ['removal'])]), { ramp: 1, advantage: 1, removal: 1, wipe: 0 });
});

test('status: behind only after 40%; wipes are never "behind", only "too many"', () => {
    const pool = [card('r1', ['ramp']), ...many(8, (i) => card(`d${i}`, ['advantage']))];
    assert.equal(essentialStatus(pool, targets, 0.2).find((s) => s.key === 'removal').status, 'ok');
    const mid = essentialStatus(pool, targets, 0.6);
    assert.equal(mid.find((s) => s.key === 'removal').status, 'behind');
    assert.equal(mid.find((s) => s.key === 'advantage').status, 'plenty');
    assert.equal(mid.find((s) => s.key === 'wipe').status, 'ok');
    const wipes = essentialStatus(many(3, (i) => card(`w${i}`, ['wipe'], 4)), targets, 0.6);
    assert.equal(wipes.find((s) => s.key === 'wipe').status, 'toomany');
});

test('never a tip for board wipes, even when the deck has none', () => {
    const pool = [...many(6, (i) => card(`r${i}`, ['ramp'])), ...many(6, (i) => card(`a${i}`, ['advantage'])),
        ...many(6, (i) => card(`x${i}`, ['removal'])), ...many(12, (i) => card(`c${i}`, [], 2 + (i % 3)))];
    const offers = [card('Wrath', ['wipe'], 4), card('Bear', [], 2), card('Ox', [], 3)];
    const tip = pickTip({ pool, offers, targets, round: 30, spellRounds: 40 });
    assert.ok(!tip || tip.index !== 0);
});

test('no tips in the first 20% of the draft', () => {
    assert.equal(pickTip({ pool: many(5, (i) => card(`c${i}`, [], 4)), offers: [card('A', [], 4), card('B', [], 1)], targets, round: 6, spellRounds: 40 }), null);
});

test('missing essential from 40%: points at the card, preferring ramp that curves into the commander', () => {
    const pool = many(30, (i) => card(`c${i}`, [], 1 + (i % 3)));
    const offers = [card('Big Rock', ['ramp'], 3), card('Signet', ['ramp'], 2), card('Ox')];
    const tip = pickTip({ pool, offers, targets, round: 30, spellRounds: 40, commanderName: 'Kenrith' });
    assert.equal(tip.kind, 'need');
    assert.equal(tip.index, 1);
    assert.match(tip.text, /cast Kenrith a turn early/);
});

test('warns about stacking cards at the commander\'s mana value, already at 25% of the draft', () => {
    const pool = [...many(6, (i) => card(`four${i}`, [], 4)), card('a', [], 2), card('b', [], 3)];
    const offers = [card('Another Four', [], 4), card('Two Drop', [], 2), card('Five', [], 5)];
    const tip = pickTip({ pool, offers, targets, round: 10, spellRounds: 40, commanderName: 'Kenrith' });
    assert.equal(tip.kind, 'curve');
    assert.notEqual(tip.index, 0);
    assert.match(tip.text, /same mana cost as Kenrith/);
});

test('curve tip when the deck is top-heavy and a cheaper option exists', () => {
    const pool = [...many(6, (i) => card(`r${i}`, ['ramp'], 5)), ...many(6, (i) => card(`d${i}`, ['advantage'], 5)),
        ...many(6, (i) => card(`x${i}`, ['removal'], 5)), ...many(6, (i) => card(`big${i}`, [], 6))];
    const offers = [card('Titan', [], 6), card('Bear', [], 2), card('Dragon', [], 5)];
    const tip = pickTip({ pool, offers, targets, round: 26, spellRounds: 40 });
    assert.equal(tip.kind, 'curve');
    assert.equal(tip.index, 1);
});

test('no tip when the deck is on track', () => {
    const t = { ...targets, commanderCmc: 9 };
    // 28 of 40 picks (70%) spread close to the typical curve, essentials on pace
    const pool = [...many(3, (i) => card(`one${i}`, [], 1)), ...many(6, (i) => card(`r${i}`, ['ramp'], 2)),
        ...many(6, (i) => card(`d${i}`, ['advantage'], 3)), ...many(4, (i) => card(`x${i}`, ['removal'], 2)),
        ...many(5, (i) => card(`four${i}`, [], 4)), ...many(2, (i) => card(`five${i}`, [], 5)), card('six', [], 6), card('x5', ['removal'], 3)];
    assert.equal(pickTip({ pool, offers: [card('A', [], 2), card('B', [], 3), card('C', [], 4)], targets: t, round: 28, spellRounds: 40 }), null);
});

test('offer chips: needed / plenty essentials, too-many wipes, ramp that curves into the commander, crowded costs', () => {
    const rampPool = many(9, (i) => card(`r${i}`, ['ramp'], i % 2 ? 2 : 3));
    assert.deepEqual(offerChips(card('Rock', ['ramp'], 1), rampPool, targets, 0.6).filter((c) => c.key === 'ramp').map((c) => c.status), ['plenty']);
    assert.equal(offerChips(card('Bolt', ['removal'], 1), rampPool, targets, 0.6)[0].status, 'need');
    assert.deepEqual(offerChips(card('Wrath', ['wipe'], 4), [], targets, 0.6).filter((c) => c.key === 'wipe'), []);
    assert.equal(offerChips(card('Wrath', ['wipe'], 4), many(2, (i) => card(`w${i}`, ['wipe'], 1)), targets, 0.6)[0].status, 'toomany');
    assert.ok(offerChips(card('Signet', ['ramp'], 2), [], targets, 0.3).some((c) => c.label === 'Curves into commander'));
    const fours = many(6, (i) => card(`f${i}`, [], 4));
    assert.ok(offerChips(card('Four', [], 4), fours, targets, 0.3).some((c) => c.label === 'Same mana cost as commander'));
});

test("same-cost warning waits until a few cards share the commander's mana value", () => {
    const two = many(2, (i) => card(`f${i}`, [], 4));
    assert.ok(!offerChips(card('Four', [], 4), two, { ...targets, curve: [0, 0, 0, 0, 0, 0, 0, 0] }, 0.3).some((c) => c.key === 'curve'));
    const three = many(3, (i) => card(`f${i}`, [], 4));
    assert.ok(offerChips(card('Four', [], 4), three, { ...targets, curve: [0, 0, 0, 0, 0, 0, 0, 0] }, 0.3)
        .some((c) => c.label === 'Same mana cost as commander'));
});

test('answers (removal, instants) at the commander cost never get the same-cost warning or count toward it', () => {
    const flat = { ...targets, curve: [0, 0, 0, 0, 0, 0, 0, 0] };
    const sameCost = (chips) => chips.some((c) => c.label === 'Same mana cost as commander');
    const creatures = many(3, (i) => card(`f${i}`, [], 4));
    assert.ok(!sameCost(offerChips(card('Kill', ['removal'], 4), creatures, flat, 0.3)));
    assert.ok(!sameCost(offerChips({ ...card('Fog', [], 4), type: 'Instant' }, creatures, flat, 0.3)));
    const answers = many(3, (i) => card(`r${i}`, ['removal'], 4));
    assert.ok(!sameCost(offerChips(card('Four', [], 4), answers, flat, 0.3)));
    assert.ok(sameCost(offerChips(card('Four', [], 4), creatures, flat, 0.3)));
});

test('any flooded mana value gets a warning', () => {
    const twos = many(8, (i) => card(`t${i}`, [], 2));
    assert.ok(offerChips(card('Bear', [], 2), twos, targets, 0.3).some((c) => c.label === 'Lots of 2-drops'));
    assert.ok(!offerChips(card('Bear', [], 2), twos.slice(0, 2), targets, 0.3).some((c) => c.label === 'Lots of 2-drops'));
});

test('curve status discounts the commander\'s own mana value', () => {
    const cs = curveStatus([], targets, 1);
    assert.equal(cs.expected[4], 6 * 0.75);
    assert.equal(cs.expected[3], 8);
});

test('target explanation names the bracket and commander average', () => {
    const t = { target: 4, per99: 6, commanderPer99: 6, genericPer99: 10, source: 'commander' };
    const text = targetExplanation(ESSENTIALS[0], t, 'Krenko, Mob Boss', 60, 'Bracket 2 · Core');
    assert.match(text, /Bracket 2 · Core Krenko, Mob Boss decks on EDHREC run about 6 per 100/);
    assert.match(text, /60-card deck: about 4/);
});


test('every chip has a tone and a hover tip, and every card gets at least one chip', () => {
    const plain = { name: 'Plain', type: 'Creature', cmc: 3, roles: [] };
    const chips = offerChips(plain, [], targets, 0.1);
    assert.equal(chips.length, 1);
    assert.equal(chips[0].tone, 'info');
    const many = offerChips(card('Rock', ['ramp'], 2), [], targets, 0.6);
    assert.ok(many.every((c) => ['good', 'neutral', 'caution', 'bad', 'info'].includes(c.tone) && c.tip));
});

test('card types: lenient warnings only for big gaps', () => {
    const tw = { Creature: 0.5, Instant: 0.25, Sorcery: 0.25 };
    const fewCreatures = [...many(10, (i) => ({ ...card(`i${i}`, [], 2), type: 'Instant' })), ...many(2, (i) => card(`c${i}`, [], 2))];
    const st = typeStatus(fewCreatures, tw);
    assert.equal(st.find((t) => t.type === 'Creature').status, 'low');
    assert.equal(typeStatus(fewCreatures.slice(0, 6), tw).find((t) => t.type === 'Creature').status, 'ok');   // too early to say
});

test('suggestion ribbons name the reason (a thin curve is not "cheaper")', () => {
    const pool = [...many(5, (i) => card(`one${i}`, [], 1)), ...many(6, (i) => card(`two${i}`, [], 2))];
    const offers = [card('Two', [], 2), card('Three', [], 3), card('Two B', [], 2)];
    const tip = pickTip({ pool, offers, targets: { ...targets, commanderCmc: 9 }, round: 16, spellRounds: 40 });
    assert.equal(tip?.ribbon, 'Low 3-drop count');
});


test('X spells stay off the curve', () => {
    const fireball = { name: 'Fireball', roles: ['removal'], cmc: 1, manaCost: '{X}{R}', type: 'Sorcery' };
    const cs = curveStatus([fireball, card('Bear', [], 2)], targets, 1);
    assert.equal(cs.counts[1], 0);
    assert.equal(cs.spells, 1);
    const ones = many(8, (i) => card(`o${i}`, [], 1));
    assert.ok(!offerChips(fireball, ones, targets, 0.5).some((c) => c.key === 'curve'));
});


test('cost reducers stay off the curve', () => {
    const incinerator = { name: "Chandra's Incinerator", roles: [], cmc: 6, manaCost: '{5}{R}', type: 'Creature', offCurve: true };
    assert.equal(curveStatus([incinerator], targets, 1).counts[6], 0);
});

test('pace: reach chance matches the binomial', () => {
    assert.equal(reachChance(0.5, 10, 0), 1);
    assert.ok(Math.abs(reachChance(0.5, 2, 2, 1) - 0.25) < 1e-9);
    assert.ok(reachChance(0.25, 30, 5) > reachChance(0.25, 20, 5));
});

test('pace tips: card advantage for a Krenko-like deck, creatures for a creature deck, never in the first picks', () => {
    const krenko = { ...targets, essentials: { ...targets.essentials, advantage: { target: 5 } }, recommendedLands: 24,
        typeWeights: { Creature: 0.5, Instant: 0.15, Sorcery: 0.15, Artifact: 0.1, Enchantment: 0.1 },
        offerOdds: { creature: 0.84, advantage: 0.23 } };
    const creatures = (n) => many(n, (i) => card(`c${i}`));
    const draw = card('Skullclamp', ['advantage'], 1, 'Artifact');
    const offers = [card('Goblin', [], 2), draw, card('Shock', ['removal'], 1, 'Instant')];
    // Pick 4: too early, whatever the deck looks like.
    assert.equal(pickTip({ pool: creatures(3), offers, targets: krenko, round: 3, spellRounds: 40 })?.kind === 'pace', false);
    // Pick 15 with plenty of creatures and no card advantage: take the Skullclamp.
    const tip = pickTip({ pool: creatures(10), offers, targets: krenko, round: 14, spellRounds: 40, commanderName: 'Krenko' });
    assert.equal(tip.kind, 'pace');
    assert.equal(tip.index, 1);
    assert.match(tip.text, /0 of ~5 card advantage.*scarce for Krenko \(about 1 offer in 4\)/);
    // Pick 20 with 2 creatures out of ~18: creatures first.
    const noCa = [card('Goblin', [], 2), card('Shock', ['removal'], 1, 'Instant')];
    const low = pickTip({ pool: [...creatures(2), ...many(5, (i) => card(`d${i}`, ['advantage'], 2, 'Sorcery'))], offers: noCa,
        targets: krenko, round: 19, spellRounds: 40 });
    assert.equal(low.ribbon, 'Needs creatures');
    // On pace: no pace tip.
    const fine = paceNeeds({ pool: [...creatures(8), ...many(3, (i) => card(`d${i}`, ['advantage'], 2, 'Sorcery'))], targets: krenko, round: 14, spellRounds: 40 });
    assert.deepEqual(fine, []);
});
