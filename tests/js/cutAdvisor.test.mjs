// Run with: node --test tests/js
import test from 'node:test';
import assert from 'node:assert/strict';
import { judgeCard, planCuts } from '../../docs/js/draft/cutAdvisor.js';

const COMMANDER = { name: 'Omnath, Locus of All', colorIdentity: ['W', 'U', 'B', 'R', 'G'] };
const TARGETS = {
    essentials: { ramp: { target: 6 }, advantage: { target: 6 }, removal: { target: 6 }, wipe: { target: 2 } },
    curve: [0.6, 4.8, 9.6, 9, 6, 3.6, 2.1, 1.5], averageManaValue: 3.1,
};
let round = 0;
const card = (name, cmc, extra = {}) => ({
    name, cmc, manaCost: `{${cmc}}`, type: 'Creature', round: round++, source: 'edhrec', synergy: 0.05, inclusionRate: 0.2, ...extra,
});
// A healthy base: close to the target curve, essentials met, everything on the commander's page.
const base = () => [
    ...Array.from({ length: 4 }, (_, i) => card(`kill${i}`, 1, { roles: ['removal'], type: 'Instant' })),
    card('kill4', 4, { roles: ['removal'] }), card('kill5', 4, { roles: ['removal'] }),
    ...Array.from({ length: 6 }, (_, i) => card(`ramp${i}`, 2, { roles: ['ramp'] })),
    ...Array.from({ length: 3 }, (_, i) => card(`two${i}`, 2)),
    ...Array.from({ length: 6 }, (_, i) => card(`draw${i}`, 3, { roles: ['advantage'] })),
    ...Array.from({ length: 3 }, (_, i) => card(`three${i}`, 3)),
    ...Array.from({ length: 4 }, (_, i) => card(`four${i}`, 4)),
    card('five0', 5), card('five1', 5), card('five2', 5), card('six', 6), card('seven', 7),
];
const plan = (spells, deckSize = spells.length + 25 - 1) =>
    planCuts({ spells, basicsCount: 24, deckSize, targets: TARGETS, commander: COMMANDER }).cuts;

test('expensive, situational and narrow cards go before plain low-inclusion ones', () => {
    const spells = base();
    const hoof = card('Fog', 5, { type: 'Instant', cutTags: ['fog'] });
    const big = card('Big Dragon', 8);
    const hoser = card('Red Hoser', 2, { cutTags: ['hoser'] });
    const quiet = card('Quiet Two', 2, { synergy: 0, inclusionRate: 0.02 });
    spells.push(hoof, big, hoser, quiet);
    const cuts = plan(spells, spells.length + 25 - 4);       // four over
    assert.deepEqual(cuts.map((c) => c.name).sort(), ['Big Dragon', 'Fog', 'Red Hoser', 'seven']);
    assert.match(cuts.find((c) => c.name === 'Fog').reasons.join(' '), /fog/);
    assert.match(cuts.find((c) => c.name === 'Big Dragon').reasons.join(' '), /Costs 8 mana/);
    assert.match(cuts.find((c) => c.name === 'Red Hoser').reasons.join(' '), /one color/);
});

test('cards that are not on the EDHREC page are judged as average, not as weak', () => {
    const spells = base();
    const silver = card('Silver Border Thing', 3, { source: 'scryfall', synergy: 0, inclusionRate: 0 });
    const fresh = card('Brand New Card', 3, { source: 'new', synergy: 0, inclusionRate: 0 });
    const weak = card('Barely Played', 3, { synergy: -0.06, inclusionRate: 0.02 });
    spells.push(silver, fresh, weak);
    const cuts = plan(spells, spells.length + 25 - 1);
    assert.deepEqual(cuts.map((c) => c.name), ['Barely Played']);
    assert.match(cuts[0].reasons.join(' '), /Anti-synergy/);
});

test('low inclusion alone never beats a real problem', () => {
    const spells = base();
    spells.push(card('Niche Pick', 2, { synergy: 0, inclusionRate: 0.01 }), card('Seven Drop', 7, { inclusionRate: 0.3 }));
    const first = plan(spells, spells.length + 25 - 1)[0];
    assert.match(first.name, /seven/i);                     // a seven-drop goes first, not the niche two-drop
});

test('essentials under target are protected; the surplus is not', () => {
    const spells = base().filter((c) => !c.name.startsWith('kill')).concat(
        [card('Only Removal', 6, { roles: ['removal'] })]);
    spells.push(card('Six Filler', 6));
    const cuts = plan(spells, spells.length + 25 - 2).map((c) => c.name);
    assert.ok(!cuts.includes('Only Removal'));               // costs 6 like the others, but it is the deck's only answer
    assert.ok(cuts.includes('seven') && cuts.some((n) => /six/i.test(n)));
});

test('the plan rescores after each cut instead of gutting one category', () => {
    const spells = base();
    for (let i = 0; i < 4; i += 1) spells.push(card(`Wipe ${i}`, 4, { roles: ['wipe'], type: 'Sorcery' }));
    const cuts = plan(spells, spells.length + 25 - 4);
    const wipesCut = cuts.filter((c) => c.name.startsWith('Wipe')).length;
    assert.equal(wipesCut, 2);                                // 4 wipes, target 2: cut down to 2, no further
    assert.match(cuts.find((c) => c.name.startsWith('Wipe')).reasons.join(' '), /Too many board wipes/);
});

test('hard-to-cast and plain bodies are explained', () => {
    const ctx = { n: 30, counts: new Array(8).fill(4), expected: new Array(8).fill(4), topHeavy: 2, topExpected: 3, avg: 3, typicalAvg: 3,
        essentials: {}, essentialTargets: {}, neutralEdhrec: 0.3, identity: ['W', 'U', 'B', 'R'], commanderName: 'X' };
    const j = judgeCard(card('Phyrexian Obliterator', 4, { manaCost: '{B}{B}{B}{B}' }), ctx);
    assert.match(j.reasons.join(' '), /Hard to cast: needs BBBB in a four-color deck/);
    const v = judgeCard(card('Vanilla Bear', 3, { cutTags: ['vanilla'] }), ctx);
    assert.match(v.reasons.join(' '), /Plain body/);
});

test('every cut has a reason and nothing is cut at or under size', () => {
    const spells = base();
    const cuts = plan(spells, spells.length + 25 - 2);
    assert.equal(cuts.length, 2);
    for (const c of cuts) assert.ok(c.reasons.length >= 1 && c.reasons.every((r) => typeof r === 'string' && r.length > 10));
    assert.deepEqual(plan(spells, spells.length + 25), []);
});

test('win conditions are never suggested while anything else can go', () => {
    const spells = base();
    spells.push(card('Craterhoof Behemoth', 8, { cutTags: ['wincon'], inclusionRate: 0.01, synergy: -0.05 }),
        card('Old Overrun', 5, { type: 'Sorcery', cutTags: ['overrun'] }),          // tag from drafts before 'wincon'
        card('Felidar Sovereign', 6, { cutTags: ['wincon', 'threshold'] }));
    const cuts = plan(spells, spells.length + 25 - 5).map((c) => c.name);
    assert.equal(cuts.length, 5);
    for (const name of ['Craterhoof Behemoth', 'Old Overrun', 'Felidar Sovereign']) assert.ok(!cuts.includes(name), name);
    const only = [card('Win A', 7, { cutTags: ['wincon'] }), card('Win B', 3, { cutTags: ['wincon'] })];
    assert.deepEqual(plan(only, only.length + 25 - 1).map((c) => c.name), ['Win A']);   // nothing else left: cheapest stays
});

test('a strong new expensive card is kept over bulk cards and weak fits', () => {
    const spells = base();
    const recent = new Date(Date.now() - 60 * 864e5).toISOString().slice(0, 10);
    const capstone = card('Improvisation Capstone', 7, { type: 'Sorcery', releasedAt: recent, price: '12.53', edhrecRank: 2152, synergy: 0, inclusionRate: 0.01 });
    const bulk = card('Bulk Three', 3, { price: '0.15', synergy: 0, inclusionRate: 0.03 });
    const weak = card('Meh Four', 4, { synergy: -0.01, inclusionRate: 0.03 });
    spells.push(capstone, bulk, weak);
    const cuts = plan(spells, spells.length + 25 - 3).map((c) => c.name);
    assert.ok(!cuts.includes('Improvisation Capstone'), cuts.join(', '));
    assert.ok(cuts.includes('Bulk Three') && cuts.includes('Meh Four'), cuts.join(', '));
});

test('bulk cards get their own reason; bulk essentials and unpriced cards do not', () => {
    const bulk = card('Bulk Three', 3, { price: '0.15', synergy: 0, inclusionRate: 0.03 });
    const cuts = plan([...base(), bulk], base().length + 1 + 25 - 2);
    const hit = cuts.find((c) => c.name === 'Bulk Three');
    assert.ok(hit && /Bulk card: it sells for \$0\.15/.test(hit.reasons.join(' ')), JSON.stringify(cuts));
    const ctxCuts = plan([...base(), card('Bulk Ramp', 2, { price: '0.1', roles: ['ramp'] }), card('No Price', 3)], base().length + 2 + 25 - 2);
    for (const c of ctxCuts) assert.ok(!/Bulk card/.test(c.reasons.join(' ')) || c.name === 'Bulk Three', JSON.stringify(c));
});
