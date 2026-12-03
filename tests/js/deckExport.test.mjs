import test from 'node:test';
import assert from 'node:assert/strict';
import { deckListFor } from '../../docs/js/draft/deckMath.js';

const deck = {
    commander: { name: 'Esika, God of the Tree // The Prismatic Bridge' },
    cards: [{ name: 'Sol Ring', type: 'Artifact', cmc: 1 }, { name: 'Cultivate', type: 'Sorcery', cmc: 3 }],
    basics: { G: 6, R: 5 },
    commandZone: [{ name: 'Power Play', type: 'Other' }],
};

test('Moxfield gets Arena-style sections, Conspiracies in the sideboard', () => {
    assert.equal(deckListFor('moxfield', deck), [
        'Commander', '1 Esika, God of the Tree // The Prismatic Bridge', '',
        'Deck', '1 Cultivate', '1 Sol Ring', '5 Mountain', '6 Forest', '',
        'Sideboard', '1 Power Play'].join('\n'));
    assert.ok(!deckListFor('moxfield', { ...deck, commandZone: [] }).includes('Sideboard'));
});

test('Archidekt gets categories: the commander and a sideboard for Conspiracies', () => {
    assert.equal(deckListFor('archidekt', deck), [
        '1x Esika, God of the Tree // The Prismatic Bridge [Commander]',
        '1x Cultivate', '1x Sol Ring', '5x Mountain', '6x Forest', '1x Power Play [Sideboard]'].join('\n'));
});

test('copies of an any-number card merge into one line', async () => {
    const { deckListText } = await import('../../docs/js/draft/deckMath.js');
    const rat = { name: 'Relentless Rats', type: 'Creature', cmc: 3, anyNumber: 0 };
    const text = deckListText({ name: 'Marrow-Gnawer' }, [rat, rat, rat, { name: 'Sol Ring', type: 'Artifact', cmc: 1 }], { B: 2 });
    assert.equal(text, ['1 Marrow-Gnawer', '3 Relentless Rats', '1 Sol Ring', '2 Swamp'].join('\n'));
});

test('the cut advisor never cuts an any-number card', async () => {
    const { planCuts } = await import('../../docs/js/draft/cutAdvisor.js');
    const rat = { name: 'Relentless Rats', type: 'Creature', cmc: 3, anyNumber: 0, round: 1, source: 'edhrec', inclusionRate: 0.01 };
    const others = Array.from({ length: 5 }, (_, i) => ({ name: `Card ${i}`, type: 'Creature', cmc: 2, round: 10 + i, source: 'edhrec', inclusionRate: 0.5 }));
    const { cuts } = planCuts({ spells: [...Array(10).fill(rat), ...others], deckSize: 10 });
    assert.ok(cuts.length && cuts.every((c) => c.name !== 'Relentless Rats'));
});
