"""Local ID/password accounts for dashboard history."""
from hashlib import pbkdf2_hmac, sha256
import secrets
import time
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import delete, update
from sqlalchemy.exc import IntegrityError

from .db import Account, AccountSession
from .dashboard import HistoryError, HistoryValidationError


# AIDC usage profiles, never administrative permissions.
AccountType = Literal['operator', 'tenant']


class AccountOption(BaseModel):
    accountType: AccountType
    label: str
    description: str


ACCOUNT_OPTIONS = (
    AccountOption(accountType='operator', label='운영자',
                  description='데이터센터 구축비와 운영비를 분석합니다.'),
    AccountOption(accountType='tenant', label='사용자',
                  description='GPU와 데이터센터 이용 요금을 예측합니다.'),
)


class Credentials(BaseModel):
    model_config = ConfigDict(extra='forbid')
    username: str = Field(min_length=1, max_length=64, pattern=r'^[\p{L}\p{N}_.-]+$')
    password: SecretStr = Field(min_length=8, max_length=128)
    accountType: AccountType | None = Field(
        default=None, description='운영자(operator) 또는 사용자(tenant). 생략하면 기존 유형을 유지합니다.')


class AccountProfile(BaseModel):
    username: str
    accountType: AccountType | None


class LoginResult(BaseModel):
    access_token: str
    token_type: str = 'bearer'
    accountType: AccountType | None


bearer = HTTPBearer(auto_error=False)
SESSION_SECONDS = 24 * 60 * 60


def token_digest(token):
    return sha256(token.encode()).hexdigest()


def derive(password, salt):
    return pbkdf2_hmac('sha256', password.get_secret_value().encode(), salt, 600_000)


def unauthorized():
    return HTTPException(401, '로그인이 필요하거나 인증 정보가 올바르지 않습니다',
                         headers={'WWW-Authenticate': 'Bearer', 'Cache-Control': 'no-store'})


def account_routes(database, firebase_member, firebase_enabled):
    routes = APIRouter(prefix='/v1/auth', tags=['history accounts'],
                       responses={422: {'model': HistoryValidationError}})

    def current_session(credentials: HTTPAuthorizationCredentials = Depends(bearer)):
        if credentials is None:
            raise unauthorized()
        if firebase_enabled or '.' in credentials.credentials:
            return firebase_member(credentials.credentials)
        with database.session() as db:
            session = db.get(AccountSession, token_digest(credentials.credentials))
            if session is None or session.expires_at <= time.time():
                raise unauthorized()
            return session

    @routes.get('/account-types', response_model=list[AccountOption])
    def account_types():
        return ACCOUNT_OPTIONS

    @routes.post('/register', status_code=201, response_model=AccountProfile,
                 responses={409: {'model': HistoryError}})
    def register(body: Credentials):
        if firebase_enabled:
            raise HTTPException(409, 'Firebase에서 가입해 주세요.')
        salt = secrets.token_bytes(16)
        with database.session() as db:
            db.add(Account(username=body.username, salt=salt, verifier=derive(body.password, salt),
                           account_type=body.accountType))
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                if db.get(Account, body.username) is None:
                    raise
                raise HTTPException(409, '이미 사용 중인 아이디입니다') from None
        return AccountProfile(username=body.username, accountType=body.accountType)

    @routes.post('/login', response_model=LoginResult,
                 responses={401: {'model': HistoryError}, 409: {'model': HistoryError}})
    def login(body: Credentials, response: Response):
        if firebase_enabled:
            raise HTTPException(409, 'Firebase에서 로그인해 주세요.')
        with database.session() as db:
            account = db.get(Account, body.username)
            candidate = derive(body.password, account.salt if account else bytes(16))
            if account is None or not secrets.compare_digest(candidate, account.verifier):
                raise unauthorized()
            if account.account_type is None:
                if body.accountType is not None:
                    # Only the first authenticated choice wins, even for simultaneous logins.
                    db.execute(update(Account)
                               .where(Account.username == account.username, Account.account_type.is_(None))
                               .values(account_type=body.accountType)
                               .execution_options(synchronize_session=False))
                # Another login may have selected a type during password verification.
                db.refresh(account, ['account_type'])
            if body.accountType is not None and account.account_type != body.accountType:
                raise HTTPException(409, '가입한 계정 유형과 다릅니다. 유형을 다시 선택해 주세요.',
                                    headers={'Cache-Control': 'no-store'})
            token = secrets.token_urlsafe(32)
            now = time.time()
            db.execute(delete(AccountSession).where(AccountSession.expires_at <= now))
            db.add(AccountSession(digest=token_digest(token), username=account.username,
                                  expires_at=now + SESSION_SECONDS))
            db.commit()
        response.headers['Cache-Control'] = 'no-store'
        return LoginResult(access_token=token, accountType=account.account_type)

    @routes.get('/me', response_model=AccountProfile, responses={401: {'model': HistoryError}})
    def me(response: Response, session=Depends(current_session)):
        with database.session() as db:
            account = db.get(Account, session.username)
            if account is None:
                raise unauthorized()
            response.headers['Cache-Control'] = 'no-store'
            return AccountProfile(username=account.username, accountType=account.account_type)

    @routes.post('/logout', status_code=204, responses={401: {'model': HistoryError}})
    def logout(session=Depends(current_session)):
        if not isinstance(session, AccountSession):
            raise HTTPException(409, 'Firebase 클라이언트에서 로그아웃해 주세요.')
        with database.session() as db:
            db.execute(delete(AccountSession).where(AccountSession.digest == session.digest))
            db.commit()
        return Response(status_code=204)

    return routes, current_session
