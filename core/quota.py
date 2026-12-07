"""每用户每日 AI 调用配额：计数持久化到数据库，服务重启不会清零。"""
import os
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import AIUsage

DEFAULT_DAILY_LIMIT = 30
_BEIJING = timezone(timedelta(hours=8))


class QuotaExceeded(Exception):
    """当天配额已用完。"""


def daily_limit() -> int:
    """从 AI_DAILY_LIMIT 读取上限，未配置或非法时用默认值。"""
    raw = os.environ.get("AI_DAILY_LIMIT", "").strip()
    if not raw:
        return DEFAULT_DAILY_LIMIT
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_DAILY_LIMIT
    return max(value, 0)


def today_key() -> str:
    """按北京时间划分自然日，避免云服务器按 UTC 在早上 8 点重置。"""
    return datetime.now(_BEIJING).date().isoformat()


def _row(db: Session, user_id: int, day: str):
    return (
        db.query(AIUsage)
        .filter(AIUsage.user_id == user_id, AIUsage.day == day)
        .first()
    )


def used_today(db: Session, user_id: int) -> int:
    row = _row(db, user_id, today_key())
    return row.count if row else 0


def remaining(db: Session, user_id: int) -> int:
    return max(daily_limit() - used_today(db, user_id), 0)


def _ensure_row(db: Session, user_id: int, day: str) -> None:
    """当天没有计数行就建一条；并发插入冲突时忽略并回滚。"""
    if _row(db, user_id, day) is not None:
        return
    db.add(AIUsage(user_id=user_id, day=day, count=0))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()


def consume(db: Session, user_id: int, amount: int = 1) -> int:
    """占用 amount 次配额，返回剩余次数；不够时抛 QuotaExceeded。

    用带条件的原子 UPDATE 判断，避免两个请求同时把次数刷超。
    """
    limit = daily_limit()
    if limit <= 0:
        raise QuotaExceeded("今日 AI 次数已用完")
    day = today_key()
    _ensure_row(db, user_id, day)
    updated = (
        db.query(AIUsage)
        .filter(
            AIUsage.user_id == user_id,
            AIUsage.day == day,
            AIUsage.count + amount <= limit,
        )
        .update({AIUsage.count: AIUsage.count + amount}, synchronize_session=False)
    )
    db.commit()
    if not updated:
        raise QuotaExceeded("今日 AI 次数已用完")
    return remaining(db, user_id)


def refund(db: Session, user_id: int, amount: int = 1) -> None:
    """AI 调用失败时退还次数；不会把计数减成负数。"""
    (
        db.query(AIUsage)
        .filter(
            AIUsage.user_id == user_id,
            AIUsage.day == today_key(),
            AIUsage.count >= amount,
        )
        .update({AIUsage.count: AIUsage.count - amount}, synchronize_session=False)
    )
    db.commit()
