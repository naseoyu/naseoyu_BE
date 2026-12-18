"""BE 1 데모 실행기.

  python demo.py                      # 가상 'steady' 데이터, Mock LLM
  python demo.py --scenario volatile  # 변동성 큰 가상 데이터
  python demo.py --file sample_data/sample_cost.json
  python demo.py --llm openai         # .env 의 OPENAI_API_KEY / OPENAI_MODEL 사용
  python demo.py --json               # 최종 결과 JSON 전체 출력
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from be1_agent.agent import stream_agent
from be1_agent.analysis.mock_data import SCENARIOS, generate_mock_data
from be1_agent.core.config import ConfigError, Settings


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="AI Data Center Cost Agent (BE 1) demo")
    ap.add_argument("--scenario", choices=list(SCENARIOS), default="steady")
    ap.add_argument("--file", type=Path, help="입력 JSON 파일 (지정하면 scenario 무시)")
    ap.add_argument("--llm", choices=["auto", "mock", "openai"], default="mock")
    ap.add_argument("--json", action="store_true", help="최종 결과 JSON 전체 출력")
    args = ap.parse_args()

    try:
        base = Settings.from_env()
    except ConfigError as exc:
        print(f"설정 오류: {exc}")
        return 2
    settings = Settings(**{**base.__dict__, "llm_mode": args.llm})

    data = (
        json.loads(args.file.read_text(encoding="utf-8")) if args.file else generate_mock_data(args.scenario)
    )

    result = None
    print("=== 진행 이벤트 (BE 2 가 SSE 로 전달할 내용) ===")
    for event in stream_agent(data, settings=settings):
        detail = f" {event['detail']}" if event["detail"] else ""
        print(f"[{event['sequence']:02d}] {event['stage']:<22} {event['status']:<9} {event['message']}{detail}")
        if event["final"]:
            result = event["result"]

    assert result is not None
    print(f"\n=== 결과: status={result['status']} id={result['analysis_id']} ===")
    if result["error"]:
        print("오류:", result["error"]["code"], result["error"]["message"])
        for d in result["error"]["details"]:
            print("  -", d)
        return 1

    print("\n[후보별 검증 오차 (낮을수록 좋음)]")
    for c in result["candidates"]:
        params = ", ".join(f"{k}={v}" for k, v in c["params"].items()) or "-"
        mark = "  <- 선택" if (c["tool"], c["params"]) == (result["selected_model"]["tool"], result["selected_model"]["params"]) else ""
        print(f"  R{c['round']} {c['tool']:<15} {params:<16} MAE={c['mae']:>12,.0f}  RMSE={c['rmse']:>12,.0f}{mark}")

    print("\n[Agent 판단 근거]")
    for d in result["decision_log"]:
        print(f"  - {d['step']}: {d['decision']} | {d['reason']}")

    if result["warnings"]:
        print("\n[경고]")
        for w in result["warnings"]:
            print("  -", w)

    print(f"\n[리포트 출처: {result['report']['source']} / model={result['report']['model']}]\n")
    print(result["report"]["text"])

    if args.json:
        print("\n=== 최종 JSON ===")
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
