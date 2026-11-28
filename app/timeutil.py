"""UTC 整点时间工具：对外 ISO-8601 字符串，对内用 epoch hour（整数）。"""

from datetime import datetime, timezone

from .errors import DomainError


def parse_iso_hour(value: str) -> int:
    """把 ISO-8601 时间解析为 UTC epoch 整点小时；必须带时区且恰好落在整点。"""
    if not isinstance(value, str):
        raise DomainError("时间必须是 ISO-8601 字符串", 422)
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise DomainError(f"无法解析时间 {value!r}，需要 ISO-8601，如 2026-01-01T00:00:00Z", 422) from exc
    if dt.tzinfo is None:
        raise DomainError(f"时间 {value!r} 缺少时区信息，UTC 请用 Z 结尾", 422)
    dt = dt.astimezone(timezone.utc)
    if (dt.minute, dt.second, dt.microsecond) != (0, 0, 0):
        raise DomainError(f"时间 {value!r} 不是 UTC 整点", 422)
    return int(dt.timestamp() // 3600)


def hour_to_iso(hour: int) -> str:
    """epoch hour -> ISO-8601（Z 结尾）。"""
    dt = datetime.fromtimestamp(hour * 3600, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def now_iso() -> str:
    return datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
