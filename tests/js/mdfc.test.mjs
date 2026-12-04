import { test } from 'node:test';
import assert from 'node:assert/strict';
import { isMdfcLand, recommendBasics } from '../../docs/js/draft/deckMath.js';

const mdfc = { name: 'Turntimber Symbiosis', type: 'Sorcery', typeLine: 'Sorcery // Land', cmc: 7, manaCost: '{4}{G}{G}{G}', producedMana: ['G'], oracleText: '' };
const spell = (i) => ({ name: `S${i}`, type: 'Creature', typeLine: 'Creature — Elf', cmc: 2, manaCost: '{1}{G}' });

test('a spell // land MDFC counts as a land; a plain or transform card does not', () => {
    assert.equal(isMdfcLand(mdfc), true);
    assert.equal(isMdfcLand(spell(1)), false);
    assert.equal(isMdfcLand({ type: 'Land', typeLine: 'Land' }), false);
    assert.equal(isMdfcLand({ type: 'Creature', typeLine: 'Legendary Creature — God // Legendary Artifact' }), false);
});

test('MDFC lands take basic slots in the recommended mana base', () => {
    const commander = { colorIdentity: ['G'], manaCost: '{2}{G}' };
    const spells = Array.from({ length: 30 }, (_, i) => spell(i));
    const plain = recommendBasics({ commander, spells, nonbasicLands: [], deckSize: 60 });
    const withMdfc = recommendBasics({ commander, spells: [...spells, mdfc, { ...mdfc, name: 'Other' }], nonbasicLands: [], deckSize: 60 });
    const sum = (b) => Object.values(b).reduce((a, n) => a + n, 0);
    assert.equal(sum(plain.basics) - sum(withMdfc.basics), 2);
});
