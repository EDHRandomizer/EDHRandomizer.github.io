// Run with: node --test tests/js/*.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import {
    colorRequirements, landHelps, landSources, manaBaseStatus, probAtLeast, sourcesNeeded,
} from '../../docs/js/draft/manaBase.js';

const spell = (name, cmc, manaCost) => ({ name, cmc, manaCost, type: 'Creature' });
const land = (name, producedMana = [], oracleText = '') => ({ name, cmc: 0, type: 'Land', producedMana, oracleText });
const identity = ['W', 'U', 'R'];

test('land source weights', () => {
    assert.deepEqual(landSources(land('Volcanic Island', ['U', 'R'], '({T}: Add {U} or {R}.)'), identity), { U: 1, R: 1 });
    assert.deepEqual(landSources(land('Command Tower', ['W', 'U', 'B', 'R', 'G'],
        "{T}: Add one mana of any color in your commander's color identity."), identity), { W: 1, U: 1, R: 1 });
    assert.deepEqual(landSources(land('Exotic Orchard', ['W', 'U', 'B', 'R', 'G'],
        '{T}: Add one mana of any color that a land an opponent controls could produce.'), identity), { W: 0.75, U: 0.75, R: 0.75 });
    assert.deepEqual(landSources(land('Cavern of Souls', ['W', 'U', 'B', 'R', 'G', 'C'],
        '{T}: Add one mana of any color. Spend this mana only to cast a creature spell of the chosen type.'), identity), { W: 0.5, U: 0.5, R: 0.5 });
    assert.deepEqual(landSources(land('Evolving Wilds', [], 'Sacrifice Evolving Wilds: Search your library for a basic land card'), identity), { W: 1, U: 1, R: 1 });
    assert.deepEqual(landSources(land('Overgrown Tomb', ['B', 'G']), identity), {});
});

test('hypergeometric probability sanity', () => {
    assert.equal(probAtLeast(99, 10, 10, 0), 1);
    assert.ok(Math.abs(probAtLeast(10, 10, 3, 3) - 1) < 1e-9);
    assert.ok(probAtLeast(99, 18, 11, 1) >= 0.9);
    assert.ok(probAtLeast(99, 17, 11, 1) < 0.9);
});

test('sources needed grows with pips and shrinks with later turns', () => {
    assert.equal(sourcesNeeded(99, 1, 4), 18);
    assert.ok(sourcesNeeded(99, 2, 4) > sourcesNeeded(99, 1, 4));
    assert.ok(sourcesNeeded(99, 1, 2) > sourcesNeeded(99, 1, 6));
    assert.equal(sourcesNeeded(99, 0, 4), 0);
});

test('lots of cheap red spells want more red sources than a white splash', () => {
    const commander = { name: 'K', colorIdentity: ['W', 'R'], manaCost: '{3}{W}{R}', cmc: 5 };
    const spells = [...Array.from({ length: 15 }, (_, i) => spell(`r${i}`, 2, '{1}{R}')), spell('w', 3, '{2}{W}')];
    const req = colorRequirements({ commander, spells, deckSize: 60 });
    assert.ok(req.R.need > req.W.need);
    assert.ok(req.W.need >= req.W.commander);
    assert.equal(req.R.cards, 15);
});

test('status projects basics and flags short colors; lands that fix them get highlighted', () => {
    const commander = { name: 'K', colorIdentity: ['W', 'R'], manaCost: '{3}{W}{R}', cmc: 5 };
    const spells = Array.from({ length: 30 }, (_, i) => spell(`r${i}`, 2, '{R}{R}'));
    const status = manaBaseStatus({ commander, pool: spells, deckSize: 60, landPicksLeft: 20 });
    const red = status.rows.find((r) => r.color === 'R');
    assert.ok(red.short > 0);
    const mountainish = land('Mountain Dual', ['R', 'W']);
    assert.deepEqual(landHelps(mountainish, status, ['W', 'R']).map((h) => h.color)[0], 'R');

    const full = manaBaseStatus({ commander, pool: spells, deckSize: 60, landPicksLeft: 0 });
    assert.equal(full.basics, full.totalLands);
    assert.equal(full.rows.reduce((a, r) => a + r.basics, 0), full.totalLands);
});
