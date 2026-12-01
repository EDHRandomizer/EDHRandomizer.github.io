import test from 'node:test';
import assert from 'node:assert/strict';
import { essentialCounts, essentialStatus, essentialsOf, offerChips, pickTip, targetExplanation, ESSENTIALS } from '../../docs/js/draft/tips.js';

const card = (name, roles = [], cmc = 2, type = 'Creature') => ({ name, roles, cmc, type });
const targets = {
    essentials: { ramp: { target: 6 }, advantage: { target: 6 }, removal: { target: 6 }, wipe: { target: 2 } },
    curve: [0, 4, 9, 8, 6, 3, 2, 1], averageManaValue: 3.0,
};

test('essentials are ramp, card advantage, removal and wipes; lands and unknown roles never count', () => {
    assert.deepEqual(ESSENTIALS.map((e) => e.key), ['ramp', 'advantage', 'removal', 'wipe']);
    assert.deepEqual(essentialsOf(card('Counterspell', ['counter'])), []);
    assert.deepEqual(essentialsOf(card('Fetch', ['ramp'], 0, 'Land')), []);
    assert.deepEqual(essentialCounts([card('a', ['ramp', 'advantage']), card('b', ['removal'])]), { ramp: 1, advantage: 1, removal: 1, wipe: 0 });
});

test('status: behind only after 40% of the draft, met and plenty when at target', () => {
    const pool = [card('r1', ['ramp']), ...Array.from({ length: 8 }, (_, i) => card(`d${i}`, ['advantage']))];
    const early = essentialStatus(pool, targets, 0.2);
    assert.equal(early.find((s) => s.key === 'removal').status, 'ok');
    const mid = essentialStatus(pool, targets, 0.6);
    assert.equal(mid.find((s) => s.key === 'removal').status, 'behind');
    assert.equal(mid.find((s) => s.key === 'advantage').status, 'plenty');
});

test('no tips in the first 40% of the draft', () => {
    const offers = [card('Removal', ['removal']), card('Bear')];
    assert.equal(pickTip({ pool: [], offers, targets, round: 10, spellRounds: 40 }), null);
});

test('late in the draft, a missing essential gets a tip pointing at the card that fills it', () => {
    const pool = Array.from({ length: 30 }, (_, i) => card(`c${i}`));
    const offers = [card('Bear'), card('Swords', ['removal'], 1), card('Ox')];
    const tip = pickTip({ pool, offers, targets, round: 30, spellRounds: 40 });
    assert.equal(tip.kind, 'need');
    assert.equal(tip.index, 1);
    assert.match(tip.text, /Swords would help/);
});

test('curve tip when the deck is top-heavy and a cheap option exists', () => {
    const essentialsDone = [
        ...Array.from({ length: 6 }, (_, i) => card(`r${i}`, ['ramp'], 5)),
        ...Array.from({ length: 6 }, (_, i) => card(`d${i}`, ['advantage'], 5)),
        ...Array.from({ length: 6 }, (_, i) => card(`x${i}`, ['removal'], 5)),
        ...Array.from({ length: 2 }, (_, i) => card(`w${i}`, ['wipe'], 5)),
        ...Array.from({ length: 6 }, (_, i) => card(`big${i}`, [], 6)),
    ];
    const offers = [card('Titan', [], 6), card('Bear', [], 2), card('Dragon', [], 5)];
    const tip = pickTip({ pool: essentialsDone, offers, targets, round: 26, spellRounds: 40 });
    assert.equal(tip.kind, 'curve');
    assert.equal(tip.index, 1);
});

test('no tip when the deck is on track', () => {
    const pool = [
        ...Array.from({ length: 5 }, (_, i) => card(`r${i}`, ['ramp'])),
        ...Array.from({ length: 5 }, (_, i) => card(`d${i}`, ['advantage'])),
        ...Array.from({ length: 5 }, (_, i) => card(`x${i}`, ['removal'])),
        card('w', ['wipe'], 4),
        ...Array.from({ length: 12 }, (_, i) => card(`c${i}`, [], 3)),
    ];
    assert.equal(pickTip({ pool, offers: [card('A'), card('B', [], 3), card('C', [], 4)], targets, round: 28, spellRounds: 40 }), null);
});

test('offer chips mark needed and plenty roles', () => {
    const pool = Array.from({ length: 9 }, (_, i) => card(`r${i}`, ['ramp']));
    const chips = offerChips(card('Rock', ['ramp']), pool, targets, 0.6);
    assert.deepEqual(chips.map((c) => [c.key, c.status]), [['ramp', 'plenty']]);
    const need = offerChips(card('Bolt', ['removal']), pool, targets, 0.6);
    assert.equal(need[0].status, 'need');
});

test('target explanation mentions the commander average when available', () => {
    const t = { target: 4, per99: 6, commanderPer99: 6, genericPer99: 10, source: 'commander' };
    const text = targetExplanation(ESSENTIALS[0], t, 'Krenko, Mob Boss', 60);
    assert.match(text, /Krenko, Mob Boss decks on EDHREC run about 6 per 100/);
    assert.match(text, /60-card deck: about 4/);
});
