"""업로드 미리보기 ~ 사용자 확정 사이의 서버 측 상태(intake 세션) 저장소.

- 원본 파일 바이트는 저장하지 않는다(추출 결과·해시·메타데이터만).
- JSON 파일 1개 = 세션 1개, 원자적 교체 저장. 만료(TTL)된 세션은 조회 시 정리한다.
- 같은 프로세스 안의 동시 확정 요청은 잠금으로 직렬화한다(BE2 inline worker 와 같은 단일 프로세스 가정).
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
import time
import uuid
from pathlib import Path

_ID_RE = re.compile(r"^[0-9a-f]{32}$")
_LOCK = threading.RLock()


class SessionNotFound(Exception):
    pass


class SessionExpired(Exception):
    pass


class IntakeStore:
    def __init__(self, root: Path | str | None = None, ttl_seconds: int = 3600):
        self.root = Path(root or os.getenv("BE1_INTAKE_DIR") or Path(tempfile.gettempdir()) / "be1_intake")
        self.root.mkdir(parents=True, exist_ok=True)
        self.ttl = ttl_seconds

    def _path(self, intake_id: str) -> Path:
        if not _ID_RE.match(intake_id or ""):
            raise SessionNotFound(intake_id)
        return self.root / f"{intake_id}.json"

    def create(self, payload: dict) -> dict:
        now = time.time()
        session = {**payload, "intake_id": uuid.uuid4().hex, "created_at": now, "expires_at": now + self.ttl,
                   "status": "awaiting_selection"}
        self.save(session)
        self.cleanup()
        return session

    def save(self, session: dict) -> None:
        path = self._path(session["intake_id"])
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(session, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)

    def get(self, intake_id: str) -> dict:
        path = self._path(intake_id)
        if not path.exists():
            raise SessionNotFound(intake_id)
        session = json.loads(path.read_text(encoding="utf-8"))
        if session["status"] != "confirmed" and session["expires_at"] < time.time():
            path.unlink(missing_ok=True)
            raise SessionExpired(intake_id)
        return session

    def lock(self):
        return _LOCK

    def cleanup(self) -> int:
        removed, now = 0, time.time()
        for p in self.root.glob("*.json"):
            try:
                s = json.loads(p.read_text(encoding="utf-8"))
                # 확정된 세션도 TTL 의 24배가 지나면 정리 (분석 결과는 BE2 DB 에 남는다)
                limit = s["expires_at"] + (self.ttl * 24 if s.get("status") == "confirmed" else 0)
                if limit < now:
                    p.unlink(missing_ok=True)
                    removed += 1
            except (OSError, ValueError, KeyError):
                continue
        return removed
