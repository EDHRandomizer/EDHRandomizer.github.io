// Run with: node --test tests/js
import test from 'node:test';
import assert from 'node:assert/strict';
import {
    apportion, colorPips, deckListText, deckTotal, groupByType, isRamp, landSources, manaCurve,
    parseManaCost, recommendBasics, recommendedLandCount, suggestCuts,
} from '../../docs/js/draft/deckMath.js';

const spell = (name, cmc, manaCost, extra = {}) => ({ name, cmc, manaCost, type: 'Creature', ...extra });
const land = (name, producedMana = [], oracleText = '') => ({ name, cmc: 0, type: 'Land', producedMana, oracleText });

test('parses mana costs including hybrid', () => {
    assert.deepEqual(parseManaCost('{2}{W}{U/B}'), ['2', 'W', 'U/B']);
    assert.deepEqual(parseManaCost(''), []);
});

test('counts colored pips, hybrid as half, front face only', () => {
    assert.deepEqual(colorPips({ manaCost: '{1}{W}{W}{U/B}' }), { W: 2, U: 0.5, B: 0.5, R: 0, G: 0 });
    assert.deepEqual(colorPips({ manaCost: '{G} // {3}{U}' }).U, 0);
});

test('mana curve ignores lands and buckets 7+', () => {
    const curve = manaCurve([spell('a', 1, '{R}'), spell('b', 9, '{9}'), land('L')]);
    assert.equal(curve[1], 1);
    assert.equal(curve[7], 1);
    assert.equal(curve.reduce((a, b) => a + b), 2);
});

test('detects ramp', () => {
    assert.ok(isRamp(spell('Sol Ring', 1, '{1}', { type: 'Artifact', producedMana: ['C'] })));
    assert.ok(isRamp(spell('Rampant Growth', 2, '{1}{G}', { type: 'Sorcery', oracleText: 'Search your library for a basic land card, put that card onto the battlefield tapped' })));
    assert.ok(!isRamp(spell('Bear', 2, '{1}{G}')));
});

test('apportion sums exactly and follows weights', () => {
    const out = apportion(17, { W: 3, U: 1 });
    assert.equal(out.W + out.U, 17);
    assert.ok(out.W > out.U * 2);
    assert.deepEqual(apportion(0, { W: 1 }), { W: 0 });
});

test('land count grows with average mana value and shrinks with ramp', () => {
    const cheap = Array.from({ length: 35 }, (_, i) => spell(`c${i}`, 2, '{1}{G}'));
    const pricey = Array.from({ length: 35 }, (_, i) => spell(`p${i}`, 5, '{4}{G}'));
    assert.ok(recommendedLandCount(cheap, 60).lands < recommendedLandCount(pricey, 60).lands);
    const ramp = cheap.map((c) => ({ ...c, producedMana: ['G'] }));
    assert.ok(recommendedLandCount(ramp, 60).lands < recommendedLandCount(cheap, 60).lands);
    const rec = recommendedLandCount(cheap, 60).lands;
    assert.ok(rec >= 18 && rec <= 30, `60-card rec ${rec}`);
});

test('basics follow pips and account for nonbasic sources', () => {
    const commander = { name: 'Cmd', colorIdentity: ['W', 'U'], manaCost: '{W}{U}' };
    const spells = [
        ...Array.from({ length: 25 }, (_, i) => spell(`w${i}`, 3, '{2}{W}')),
        ...Array.from({ length: 10 }, (_, i) => spell(`u${i}`, 3, '{2}{U}')),
    ];
    const plain = recommendBasics({ commander, spells, nonbasicLands: [], deckSize: 60 });
    assert.equal(plain.basics.W + plain.basics.U, plain.totalLands);
    assert.ok(plain.basics.W > plain.basics.U);

    const blueLands = Array.from({ length: 4 }, (_, i) => land(`Island-ish ${i}`, ['U']));
    const withLands = recommendBasics({ commander, spells, nonbasicLands: blueLands, deckSize: 60 });
    assert.equal(withLands.basics.W + withLands.basics.U, withLands.totalLands - 4);
    assert.ok(withLands.basics.U < plain.basics.U);
});

test('player-chosen land target overrides the recommendation', () => {
    const commander = { name: 'Cmd', colorIdentity: ['R'], manaCost: '{R}' };
    const spells = Array.from({ length: 35 }, (_, i) => spell(`r${i}`, 3, '{2}{R}'));
    const out = recommendBasics({ commander, spells, nonbasicLands: [land('x', ['R'])], deckSize: 60, targetLands: 30 });
    assert.equal(out.basics.R, 29);
});

test('colorless commander gets Wastes', () => {
    const out = recommendBasics({ commander: { name: 'K', colorIdentity: [] }, spells: [spell('a', 3, '{3}')], nonbasicLands: [], deckSize: 60 });
    assert.ok(out.basics.C > 0);
});

test('fetch lands count as half sources of every identity color', () => {
    const fetch = land('Fetch', [], 'Search your library for a Plains or Island card');
    assert.deepEqual(landSources(fetch, ['W', 'U']), { W: 0.5, U: 0.5 });
});

test('suggested cuts remove the lowest-scoring spells to hit deck size', () => {
    const spells = Array.from({ length: 40 }, (_, i) => spell(`s${i}`, 2, '{G}', { round: i, synergy: i / 100 }));
    const cuts = suggestCuts({ spells, nonbasicLands: [], basicsCount: 24, deckSize: 60 });
    assert.deepEqual(cuts, [0, 1, 2, 3, 4]);
    assert.deepEqual(suggestCuts({ spells: spells.slice(0, 30), nonbasicLands: [], basicsCount: 10, deckSize: 60 }), []);
});

test('deck total and list text', () => {
    const cards = [spell('Zed', 3, '{2}{G}'), { ...spell('Bolt', 1, '{R}'), type: 'Instant' }, land('Mesa')];
    assert.equal(deckTotal({ keptCards: cards, basics: { G: 5, R: 0 } }), 9);
    assert.equal(deckListText({ name: 'Cmd' }, cards, { G: 5 }), '1 Cmd\n1 Zed\n1 Bolt\n1 Mesa\n5 Forest');
});

test('groups by type in display order', () => {
    const groups = groupByType([land('L'), spell('b', 2, ''), spell('a', 2, '')]);
    assert.deepEqual(groups.map(([t]) => t), ['Creature', 'Land']);
    assert.deepEqual(groups[0][1].map((c) => c.name), ['a', 'b']);
});
