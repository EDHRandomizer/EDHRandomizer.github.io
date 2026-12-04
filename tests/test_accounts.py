import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api import accounts  # noqa: E402
from api.accounts import AccountError, Accounts, check_claims, deck_stats, deck_summary  # noqa: E402
from api.kvstore import MemoryStore  # noqa: E402

CID = 'test-client.apps.googleusercontent.com'


def deck(code, commander='Krenko, Mob Boss', ci=('R',), names=('Goblin Bombardment', 'Skirk Prospector'), created=1000):
    return {'code': code, 'name': f'{commander} Draft', 'createdAt': created,
            'commander': {'name': commander, 'colorIdentity': list(ci), 'image': 'x.jpg'},
            'cards': [{'name': n, 'cmc': 2, 'type': 'Creature'} for n in names] + [{'name': 'Mountain Thing', 'cmc': 0, 'type': 'Land'}],
            'basics': {'R': 20}}


@pytest.fixture
def acc(monkeypatch):
    monkeypatch.setenv('GOOGLE_CLIENT_ID', CID)
    store = MemoryStore()
    a = Accounts(store, lambda code: store.get(f'deck:{code}'), clock=lambda: 5000)
    monkeypatch.setattr(accounts, 'verify_google', lambda cred: {
        'aud': CID, 'iss': 'https://accounts.google.com', 'exp': '9999999999', 'sub': cred,
        'given_name': 'Steve', 'picture': 'https://lh3.googleusercontent.com/p', 'email': 'never@stored.example'})
    accounts.set_accounts(a)
    yield a
    accounts.set_accounts(None)


def test_sign_in_keeps_no_email_and_signs_out(acc):
    res = acc.sign_in_google('123')
    assert res['profile']['name'] == 'Steve'
    stored = acc.store.get('acct:g123')
    assert 'never@stored.example' not in stored
    assert acc.me(res['token'])['profile']['decks'] == 0
    acc.sign_out(res['token'])
    with pytest.raises(AccountError):
        acc.me(res['token'])


def test_claims_are_checked():
    good = {'aud': CID, 'iss': 'accounts.google.com', 'exp': '200', 'sub': '1'}
    assert check_claims(good, CID, 100)
    for bad in ({'aud': 'other'}, {'iss': 'evil.example'}, {'exp': '50'}, {'sub': ''}):
        with pytest.raises(AccountError):
            check_claims({**good, **bad}, CID, 100)


def test_sign_in_is_off_without_a_client_id(acc, monkeypatch):
    monkeypatch.setenv('GOOGLE_CLIENT_ID', '')
    with pytest.raises(AccountError) as e:
        acc.sign_in_google('123')
    assert e.value.status == 404
    assert accounts.route('GET', '/api/account/config', {}) == (200, {'enabled': False, 'clientId': None})


def test_claim_saves_decks_and_keeps_their_links(acc):
    acc.store.set('deck:AAAA1111', json.dumps(deck('AAAA1111')), ex=60)
    acc.store.set('deck:BBBB2222', json.dumps(deck('BBBB2222', 'Atraxa', ('W', 'U', 'B', 'G'), created=2000)), ex=60)
    token = acc.sign_in_google('7')['token']
    out = acc.claim(token, ['aaaa1111', 'BBBB2222', 'NOPE0000'])
    assert out['saved'] == ['AAAA1111', 'BBBB2222'] and out['missing'] == ['NOPE0000']
    assert 'deck:AAAA1111' not in acc.store._expires          # the share link no longer expires
    listing = acc.decks(token)
    assert [d['code'] for d in listing['decks']] == ['BBBB2222', 'AAAA1111']   # newest first
    assert listing['stats']['decks'] == 2 and listing['stats']['colors']['R'] == 1 and listing['stats']['colors']['W'] == 1
    acc.claim(token, ['AAAA1111'])                               # again: replaced, not duplicated
    assert len(acc.decks(token)['decks']) == 2
    acc.forget(token, 'AAAA1111')
    assert [d['code'] for d in acc.decks(token)['decks']] == ['BBBB2222']


def test_accounts_are_separate_and_deletable(acc):
    acc.store.set('deck:AAAA1111', json.dumps(deck('AAAA1111')))
    a = acc.sign_in_google('1')['token']
    b = acc.sign_in_google('2')['token']
    acc.claim(a, ['AAAA1111'])
    assert acc.decks(b)['decks'] == []
    acc.delete_account(a)
    assert acc.store.get('acct:g1') is None and acc.store.hgetall('acct:g1:decks') == {}
    with pytest.raises(AccountError):
        acc.decks(a)
    assert acc.store.get('deck:AAAA1111')                       # the public deck link itself stays


def test_route_needs_a_token(acc):
    status, payload = accounts.route('POST', '/api/account/decks', {})
    assert status == 401 and payload['error']


def test_stats():
    s = [deck_summary(deck('A', names=('Sol Ring', 'Goblin Bombardment')), 1),
         deck_summary(deck('B', 'Krenko, Mob Boss', names=('Sol Ring', 'Lightning Bolt')), 1),
         deck_summary(deck('C', 'Kenrith', ('W', 'U', 'B', 'R', 'G'), names=('Sol Ring',)), 1)]
    st = deck_stats(s)
    assert st['decks'] == 3
    assert st['cardsDrafted'] == 2 * 3 + 3 * 1 - 1     # kept picks (lands included), never basics
    assert st['topCommanders'][0] == {'name': 'Krenko, Mob Boss', 'count': 2}
    assert st['topCards'][0] == {'name': 'Sol Ring', 'count': 3}
    assert st['colors']['R'] == 3 and st['colors']['G'] == 1
    assert st['colorCounts'] == {'1': 2, '5': 1}
    assert deck_stats([]) == {'decks': 0}


def test_dev_login_only_with_the_flag_and_memory_store(acc, monkeypatch):
    from api import kvstore
    assert accounts.route('POST', '/api/account/dev-login', {'name': 'X'})[0] == 404
    monkeypatch.setenv('EDH_DEV_LOGIN', '1')
    monkeypatch.setattr(kvstore, '_STORE', object())                # a real (non-memory) store: still off
    assert accounts.route('POST', '/api/account/dev-login', {'name': 'X'})[0] == 404
    monkeypatch.setattr(kvstore, '_STORE', MemoryStore())
    status, payload = accounts.route('POST', '/api/account/dev-login', {'name': 'X'})
    assert status == 200 and payload['token']


def test_profile_name_and_linked_usernames(acc):
    token = acc.sign_in_google('9')['token']
    assert acc.me(token)['profile']['name'] == 'Steve'                    # Google first name by default
    p = acc.update_profile(token, {'moxfield': '@DeckMaster_9', 'archidekt': 'deck.master'})['profile']
    assert p['moxfield'] == 'DeckMaster_9' and p['archidekt'] == 'deck.master' and p['name'] == 'Steve'
    assert acc.update_profile(token, {'nameFrom': 'moxfield'})['profile']['name'] == 'DeckMaster_9'
    p = acc.update_profile(token, {'displayName': '  The   Goblin King ', 'nameFrom': 'displayName'})['profile']
    assert p['name'] == 'The Goblin King'
    assert acc.sign_in_google('9')['profile']['name'] == 'The Goblin King'  # signing in again keeps the choice
    for bad in ({'moxfield': 'no spaces please'}, {'displayName': 'x' * 21}, {'nameFrom': 'email'}):
        with pytest.raises(AccountError):
            acc.update_profile(token, bad)
    acc.update_profile(token, {'archidekt': ''})
    with pytest.raises(AccountError):                                     # can't play as a username you removed
        acc.update_profile(token, {'nameFrom': 'archidekt'})
    status, payload = accounts.route('POST', '/api/account/profile', {'token': token, 'nameFrom': 'google'})
    assert status == 200 and payload['profile']['name'] == 'Steve'


def test_prefs_are_saved_per_account_and_deleted_with_it(acc):
    a = acc.sign_in_google('1')['token']
    b = acc.sign_in_google('2')['token']
    assert acc.prefs(a)['prefs'] is None
    acc.prefs(a, {'last': {'perksCount': 2}, 'presets': [{'name': 'Chaos', 'settings': {'perksCount': 6}}]})
    assert acc.prefs(a)['prefs']['presets'][0]['name'] == 'Chaos' and acc.prefs(b)['prefs'] is None
    with pytest.raises(AccountError):
        acc.prefs(a, {'junk': 'x' * 50000})
    assert accounts.route('POST', '/api/account/prefs', {'token': a})[1]['prefs']['last'] == {'perksCount': 2}
    acc.delete_account(a)
    assert acc.store.get('acct:g1:prefs') is None
