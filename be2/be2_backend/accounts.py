"""Local ID/password accounts for dashboard history."""
from hashlib import pbkdf2_hmac, sha256
import secrets
import time

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import delete
from sqlalchemy.exc import IntegrityError

from .db import Account, AccountSession
from .dashboard import HistoryError, HistoryValidationError


class Credentials(BaseModel):
    model_config = ConfigDict(extra='forbid')
    username: str = Field(min_length=1, max_length=64, pattern=r'^[\p{L}\p{N}_.-]+$')
    password: SecretStr = Field(min_length=8, max_length=128)


class LoginResult(BaseModel):
    access_token: str
    token_type: str = 'bearer'


bearer = HTTPBearer(auto_error=False)
SESSION_SECONDS = 24 * 60 * 60


def token_digest(token):
    return sha256(token.encode()).hexdigest()


def derive(password, salt):
    return pbkdf2_hmac('sha256', password.get_secret_value().encode(), salt, 600_000)


def unauthorized():
    return HTTPException(401, '로그인이 필요하거나 인증 정보가 올바르지 않습니다',
                         headers={'WWW-Authenticate': 'Bearer', 'Cache-Control': 'no-store'})


def account_routes(database):
    routes = APIRouter(prefix='/v1/auth', tags=['history accounts'],
                       responses={422: {'model': HistoryValidationError}})

    def current_session(credentials: HTTPAuthorizationCredentials = Depends(bearer)):
        if credentials is None:
            raise unauthorized()
        with database.session() as db:
            session = db.get(AccountSession, token_digest(credentials.credentials))
            if session is None or session.expires_at <= time.time():
                raise unauthorized()
            return session

    @routes.post('/register', status_code=201, responses={409: {'model': HistoryError}})
    def register(body: Credentials):
        salt = secrets.token_bytes(16)
        with database.session() as db:
            db.add(Account(username=body.username, salt=salt, verifier=derive(body.password, salt)))
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                if db.get(Account, body.username) is None:
                    raise
                raise HTTPException(409, '이미 사용 중인 아이디입니다') from None
        return {'username': body.username}

    @routes.post('/login', response_model=LoginResult, responses={401: {'model': HistoryError}})
    def login(body: Credentials, response: Response):
        with database.session() as db:
            account = db.get(Account, body.username)
            candidate = derive(body.password, account.salt if account else bytes(16))
            if account is None or not secrets.compare_digest(candidate, account.verifier):
                raise unauthorized()
            token = secrets.token_urlsafe(32)
            now = time.time()
            db.execute(delete(AccountSession).where(AccountSession.expires_at <= now))
            db.add(AccountSession(digest=token_digest(token), username=account.username,
                                  expires_at=now + SESSION_SECONDS))
            db.commit()
        response.headers['Cache-Control'] = 'no-store'
        return LoginResult(access_token=token)

    @routes.post('/logout', status_code=204, responses={401: {'model': HistoryError}})
    def logout(session=Depends(current_session)):
        with database.session() as db:
            db.execute(delete(AccountSession).where(AccountSession.digest == session.digest))
            db.commit()
        return Response(status_code=204)

    return routes, current_session
