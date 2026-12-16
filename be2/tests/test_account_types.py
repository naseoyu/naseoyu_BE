"""Account types select a usage profile without granting access to another user's history."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
import time

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError

from be2_backend import accounts
from be2_backend.api import create_app
from be2_backend.config import Settings
from be2_backend.db import Account, AccountSession, Database

AUTH = '/v1/auth'
CREDENTIALS = {'username': '테스트01', 'password': 'test passphrase'}


def client_for(db):
    settings = Settings(database_url=db.url, inline_worker=False, _env_file=None)
    return TestClient(create_app(settings, db))


@pytest.fixture
def backend(tmp_path):
    db = Database(f'sqlite:///{tmp_path / "accounts.db"}')
    db.migrate()
    with client_for(db) as client:
        yield client, db


def bearer(token):
    return {'Authorization': 'Bearer ' + token}


def test_public_choices_and_invalid_types(backend):
    client, db = backend
    options = client.get(AUTH + '/account-types')
    assert options.status_code == 200
    assert [(x['accountType'], x['label']) for x in options.json()] == [
        ('operator', '운영자'), ('tenant', '사용자')]
    assert client.get(AUTH + '/me').status_code == 401
    for path in ('/register', '/login'):
        for invalid in ('admin', 'user', '', 1, ['operator']):
            res = client.post(AUTH + path, json={**CREDENTIALS, 'accountType': invalid})
            assert res.status_code == 422
            assert CREDENTIALS['password'] not in res.text
    with db.session() as session:
        assert session.scalar(select(func.count()).select_from(Account)) == 0


@pytest.mark.parametrize('kind,other', [('operator', 'tenant'), ('tenant', 'operator')])
def test_account_type_registration_login_and_me(backend, kind, other):
    client, db = backend
    body = {**CREDENTIALS, 'accountType': kind}
    wrong = {**CREDENTIALS, 'accountType': other}
    profile = {'username': body['username'], 'accountType': kind}
    registered = client.post(AUTH + '/register', json=body)
    assert registered.status_code == 201 and registered.json() == profile
    assert client.post(AUTH + '/register', json=wrong).status_code == 409
    assert client.post(AUTH + '/login', json={**wrong, 'password': 'not correct'}).status_code == 401
    conflict = client.post(AUTH + '/login', json=wrong)
    assert conflict.status_code == 409 and 'access_token' not in conflict.json()
    with db.session() as session:
        assert session.scalar(select(func.count()).select_from(AccountSession)) == 0
    for login in (body, CREDENTIALS):
        result = client.post(AUTH + '/login', json=login)
        assert result.status_code == 200 and result.json()['accountType'] == kind
        headers = bearer(result.json()['access_token'])
        me = client.get(AUTH + '/me', headers=headers)
        assert me.headers['cache-control'] == 'no-store' and me.json() == profile
        assert client.post(AUTH + '/logout', headers=headers).status_code == 204
        assert client.get(AUTH + '/me', headers=headers).status_code == 401


def test_legacy_account_migration_and_first_verified_choice(tmp_path):
    db = Database(f'sqlite:///{tmp_path / "legacy.db"}')
    config = Config()
    config.set_main_option('script_location', str(Path(accounts.__file__).parent / 'migrations'))
    salt = bytes(16)
    verifier = accounts.derive(SecretStr(CREDENTIALS['password']), salt)
    params = {'name': CREDENTIALS['username'], 'salt': salt, 'verifier': verifier,
              'digest': accounts.token_digest('old-session'), 'expiry': time.time() + 3600}
    with db.engine.begin() as connection:
        config.attributes['connection'] = connection
        command.upgrade(config, 'be2_0004')
        connection.execute(text('INSERT INTO history_accounts (username,salt,verifier) '
                                'VALUES (:name,:salt,:verifier)'), params)
        connection.execute(text('INSERT INTO history_sessions (digest,username,expires_at) '
                                'VALUES (:digest,:name,:expiry)'), params)
        connection.execute(text("INSERT INTO dashboard_revisions (history_id,revision,payload,username) "
                                "VALUES ('saved',1,'{}',:name)"), params)
    db.migrate()
    db.check_schema()
    with client_for(db) as client:
        headers = bearer('old-session')
        assert client.post(AUTH + '/login', json=CREDENTIALS).json()['accountType'] is None
        chosen = {**CREDENTIALS, 'accountType': 'tenant'}
        assert client.post(AUTH + '/login', json={**chosen, 'password': 'bad password'}).status_code == 401
        assert client.get(AUTH + '/me', headers=headers).json()['accountType'] is None
        assert client.post(AUTH + '/login', json=chosen).json()['accountType'] == 'tenant'
        assert client.get(AUTH + '/me', headers=headers).json()['accountType'] == 'tenant'
    with db.engine.connect() as connection:
        assert connection.scalar(text("SELECT username FROM dashboard_revisions WHERE history_id='saved'")) == params['name']
        assert connection.exec_driver_sql('PRAGMA foreign_key_check').all() == []
        with pytest.raises(IntegrityError):
            connection.execute(text("UPDATE history_accounts SET account_type='admin'"))


def test_simultaneous_first_choices_only_bind_once(backend, monkeypatch):
    client, db = backend
    assert client.post(AUTH + '/register', json=CREDENTIALS).status_code == 201
    both_read = Barrier(2, timeout=10)
    derive = accounts.derive

    def derive_together(password, salt):
        both_read.wait()
        return derive(password, salt)

    monkeypatch.setattr(accounts, 'derive', derive_together)

    def login(kind):
        return kind, client.post(AUTH + '/login', json={**CREDENTIALS, 'accountType': kind})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(login, ('operator', 'tenant')))
    assert sorted(res.status_code for _, res in results) == [200, 409]
    winner = next(kind for kind, res in results if res.status_code == 200)
    with db.session() as session:
        assert session.get(Account, CREDENTIALS['username']).account_type == winner
        assert session.scalar(select(func.count()).select_from(AccountSession)) == 1


def test_legacy_login_sees_type_chosen_during_password_check(backend, monkeypatch):
    client, db = backend
    assert client.post(AUTH + '/register', json=CREDENTIALS).status_code == 201
    derive = accounts.derive

    def choose_during_check(password, salt):
        with db.session() as other:
            other.get(Account, CREDENTIALS['username']).account_type = 'operator'
            other.commit()
        return derive(password, salt)

    monkeypatch.setattr(accounts, 'derive', choose_during_check)
    result = client.post(AUTH + '/login', json=CREDENTIALS)
    assert result.status_code == 200
    assert result.json()['accountType'] == 'operator'
