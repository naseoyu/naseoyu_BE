"""Verify FE identities without storing ID tokens or a service-account key."""
from dataclasses import dataclass
from hashlib import sha256
from threading import local
from urllib.parse import quote
import time

from cachecontrol import CacheControl
from fastapi import HTTPException
from google.auth import exceptions
from google.auth.transport.requests import Request
from google.oauth2 import id_token
import requests
from sqlalchemy.exc import IntegrityError

from .accounts import unauthorized
from .db import Account

_transport = local()


def _certificate_request(url, **kwargs):
    # Google 공개 인증서만 HTTP 캐시한다. 사용자 프로필과 토큰은 캐시하지 않는다.
    if not hasattr(_transport, 'request'):
        _transport.request = Request(session=CacheControl(requests.Session()))
    return _transport.request(url, timeout=5, **kwargs)


def _read_role(token, project, database_id, uid):
    # FE와 같은 이름의 Firestore DB 및 사용자별 읽기 규칙을 사용한다.
    url = (f'https://firestore.googleapis.com/v1/projects/{project}/databases/{database_id}'
           f'/documents/users/{quote(uid, safe="")}')
    response = requests.get(url, headers={'Authorization': f'Bearer {token}'},
                            timeout=5, allow_redirects=False)
    if response.status_code == 401:
        raise unauthorized()
    if response.status_code == 403:
        raise HTTPException(403, 'Firebase 프로필 읽기 권한을 확인하세요.')
    if response.status_code == 404:
        raise HTTPException(409, 'Firebase 프로필을 먼저 생성해 주세요.')
    if response.status_code != 200:
        raise HTTPException(503, 'Firebase 프로필을 조회할 수 없습니다.')
    fields = response.json()['fields']
    if fields['uid']['stringValue'] != uid:
        raise unauthorized()
    role = fields.get('accountType', {}).get('stringValue')
    if role not in ('operator', 'tenant'):
        raise HTTPException(409, '로그인 화면에서 이용 유형을 선택하세요.')
    return role


@dataclass(frozen=True)
class FirebaseMember:
    username: str
    account_type: str


def resolve_member(token, settings, database):
    project = settings.firebase_project_id
    if not project or not settings.firestore_database_id:
        raise HTTPException(503, 'BE2 Firebase 프로젝트 및 데이터베이스 설정을 확인하세요.')
    try:
        claims = id_token.verify_firebase_token(token, _certificate_request, audience=project)
        uid = claims['sub']
        if (claims['iss'] != f'https://securetoken.google.com/{project}'
                or not isinstance(uid, str) or not 1 <= len(uid) <= 128
                or uid in ('.', '..') or '/' in uid or claims['auth_time'] > time.time()):
            raise unauthorized()
    except exceptions.TransportError:
        raise HTTPException(503, 'Firebase 인증서를 가져올 수 없습니다.') from None
    except (ValueError, TypeError, KeyError, exceptions.GoogleAuthError):
        raise unauthorized() from None
    try:
        role = _read_role(token, project, settings.firestore_database_id, uid)
    except (requests.RequestException, KeyError, ValueError, TypeError, AttributeError):
        raise HTTPException(503, 'Firebase 프로필을 확인하지 못했습니다.') from None

    # 기존 계정명에 허용되지 않는 ':'로 회원 이력을 구분한다. 비밀번호나 토큰은 저장하지 않는다.
    name = 'fb:' + sha256(f'{project}/{uid}'.encode()).hexdigest()[:60]
    with database.session() as db:
        account = db.get(Account, name)
        if account is None:
            db.add(Account(username=name, salt=b'', verifier=b'', account_type=role))
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                account = db.get(Account, name)
                if account is None:
                    raise
        if account is not None and account.account_type != role:
            raise HTTPException(409, '기존 이력과 Firebase 이용 유형이 일치하지 않습니다.')
    return FirebaseMember(name, role)
