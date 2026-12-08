"""Playtest flags: saved with a snapshot of the round, listed and deleted through the draft API."""
from api import debug_flags, draft
from tests.test_special_rounds import eng, offers_for  # noqa: F401  (pytest fixture)


def test_flag_saves_the_round_snapshot_and_can_be_listed_and_deleted(eng):  # noqa: F811
    engine, clock = eng
    draft.set_engine(engine)
    d, s = offers_for(engine, clock, {'kind': 'spell', 'special': 'expensive', 'params': {}})
    name = s['offers'][0]['name']
    status, res = draft.route('POST', '/api/draft/flags', {}, {
        'draftId': d, 'playerId': 'p0', 'round': 0, 'category': 'card', 'card': name,
        'note': 'Too cheap for a $$$ round', 'client': {'view': 'draft'}})
    assert status == 200 and res['ok']

    status, listed = draft.route('GET', '/api/draft/flags', {}, {})
    flag = listed['flags'][0]
    assert flag['card'] == name and flag['note'] == 'Too cheap for a $$$ round' and flag['category'] == 'card'
    srv = flag['server']
    assert srv['roundInfo']['special']['key'] == 'expensive'
    assert name in [c['name'] for c in srv['offers']] and all('price' in c for c in srv['offers'])
    assert "'p0'" not in str(flag) and "'P0'" not in str(flag)          # no player ids or names

    draft.route('POST', '/api/draft/flags/delete', {}, {'ids': [flag['id']]})
    assert draft.route('GET', '/api/draft/flags', {}, {})[1]['flags'] == []


def test_flag_still_saves_when_the_draft_is_gone_and_old_flags_are_pruned(eng, monkeypatch):  # noqa: F811
    engine, _ = eng
    draft.set_engine(engine)
    monkeypatch.setattr(debug_flags, 'MAX_FLAGS', 3)
    for i in range(5):
        assert draft.route('POST', '/api/draft/flags', {}, {'draftId': 'NOPE', 'round': 2, 'note': str(i)})[0] == 200
    notes = [f['note'] for f in draft.route('GET', '/api/draft/flags', {}, {})[1]['flags']]
    assert len(notes) == 3
