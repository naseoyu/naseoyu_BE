"""Excel 함수의 Python 재현 (모델 수식을 같은 결과로 계산하기 위한 최소 구현)."""
from __future__ import annotations

import calendar
import math
from datetime import date, timedelta


def add_months(d: date, n: int) -> date:
    y, m = divmod(d.month - 1 + n, 12)
    return date(d.year + y, m + 1, 1)


def eomonth(d: date, n: int) -> date:
    """EOMONTH(d, n): n개월 뒤 달의 마지막 날."""
    first = add_months(date(d.year, d.month, 1), n)
    return date(first.year, first.month, calendar.monthrange(first.year, first.month)[1])


def first_after(d: date) -> date:
    """Excel 에서 `EOMONTH(...)+1` 로 쓰이는 다음 날."""
    return d + timedelta(days=1)


def days_in_month(d: date) -> int:
    return calendar.monthrange(d.year, d.month)[1]


def excel_round(x: float, digits: int = 0) -> float:
    """ROUND: 0.5 는 0 에서 먼 쪽으로 (Python round 의 은행가 반올림과 다름)."""
    factor = 10.0 ** digits
    v = abs(x) * factor
    # 이진 부동소수점 표현 오차(…49999999) 보정: Excel 처럼 15 유효자리로 먼저 정리
    v = float(f"{v:.15g}")
    r = math.floor(v + 0.5)
    return math.copysign(r / factor, x) if r else 0.0


def excel_roundup(x: float, digits: int = 0) -> float:
    """ROUNDUP: 0 에서 먼 쪽으로 올림. 15 유효자리 정리 후 계산(1080.0000000000002 -> 1080)."""
    factor = 10.0 ** digits
    v = float(f"{abs(x) * factor:.15g}")
    return math.copysign(math.ceil(v) / factor, x)


def excel_rounddown(x: float, digits: int = 0) -> float:
    """ROUNDDOWN: 0 쪽으로 버림."""
    factor = 10.0 ** digits
    v = float(f"{abs(x) * factor:.15g}")
    return math.copysign(math.floor(v) / factor, x)


def vlookup_approx(value: float, table: list[tuple[float, float]]) -> float:
    """VLOOKUP(value, table, 2, TRUE): 첫 열이 value 이하인 마지막 행의 값. 오름차순 가정."""
    result = None
    for key, val in table:
        if key <= value:
            result = val
        else:
            break
    if result is None:
        raise ValueError(f"VLOOKUP: {value} 는 표의 최소값보다 작습니다 (#N/A)")
    return result
