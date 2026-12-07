"""账号与登录的纯逻辑层：密码哈希、邀请码注册、会话令牌签名。

不依赖 Streamlit，方便单独测试；页面渲染留在 app.py。
"""
import base64
import binascii
import hashlib
import hmac
import os
import secrets
import time
from datetime import datetime, timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import LoginAttempt, User

HASH_ITERATIONS = 240_000
TOKEN_TTL_SECONDS = 7 * 24 * 3600

# 登录防爆破：15 分钟内连续失败 5 次，锁定 5 分钟
MAX_LOGIN_FAILURES = 5
LOGIN_FAILURE_WINDOW = timedelta(minutes=15)
LOGIN_LOCK_DURATION = timedelta(minutes=5)


def hash_password(password: str) -> str:
    """返回 pbkdf2_sha256$迭代次数$盐$摘要，每个密码单独加盐。"""
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, HASH_ITERATIONS
    )
    return f"pbkdf2_sha256${HASH_ITERATIONS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """恒定时间比对密码，格式异常一律视为不匹配。"""
    try:
        scheme, iterations, salt_hex, digest_hex = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode("utf-8"),
            bytes.fromhex(salt_hex),
            int(iterations),
        )
    except (AttributeError, ValueError, binascii.Error):
        return False
    return hmac.compare_digest(digest.hex(), digest_hex)


def allowed_invite_codes() -> list[str]:
    """支持 INVITE_CODE 单个，或 INVITE_CODES 逗号分隔多个。"""
    raw = os.environ.get("INVITE_CODES") or os.environ.get("INVITE_CODE") or ""
    return [code.strip() for code in raw.split(",") if code.strip()]


def username_problem(username: str) -> str | None:
    if not 2 <= len(username) <= 32:
        return "用户名需要 2-32 个字符"
    if any(char.isspace() for char in username):
        return "用户名不能包含空格"
    return None


def password_problem(password: str) -> str | None:
    if len(password) < 6:
        return "密码至少 6 位"
    if len(password) > 128:
        return "密码不能超过 128 位"
    return None


def register_user(
    db: Session,
    username: str,
    password: str,
    invite_code: str = "",
    display_name: str = "",
    student_id: str = "",
) -> tuple[User | None, str | None]:
    """注册账号：首个账号免邀请码并成为 admin；同一学号的第一个账号直接可用，
    再注册的第二个账号需要管理员审核。"""
    username = username.strip()
    display_name = display_name.strip()
    student_id = student_id.strip()
    problem = username_problem(username) or password_problem(password)
    if problem:
        return None, problem
    if not display_name:
        return None, "请填写真实姓名"
    if len(display_name) > 32:
        return None, "姓名不能超过 32 个字符"
    if not student_id:
        return None, "请填写学号"
    if len(student_id) > 32:
        return None, "学号不能超过 32 个字符"

    is_first = db.query(User).count() == 0
    if not is_first:
        codes = allowed_invite_codes()
        if not codes:
            return None, "管理员还没有配置邀请码，暂不开放注册"
        if invite_code.strip() not in codes:
            return None, "邀请码不正确"

    # 同一学号的第一个账号直接可用；再注册第二个账号才交给管理员审核
    same_student_exists = (
        db.query(User).filter(User.student_id == student_id).count() > 0
    )
    status = "active" if (is_first or not same_student_exists) else "pending"

    user = User(
        username=username,
        password_hash=hash_password(password),
        display_name=display_name,
        student_id=student_id,
        role="admin" if is_first else "user",
        status=status,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return None, "这个用户名已被使用"
    db.refresh(user)
    return user, None


def authenticate(db: Session, username: str, password: str) -> User | None:
    """校验用户名密码；只有正常状态才更新最近登录时间。"""
    user = db.query(User).filter(User.username == username.strip()).first()
    if user is None or not verify_password(password, user.password_hash):
        return None
    if user.status == "active":
        user.last_login_at = datetime.utcnow()
        db.commit()
    return user


def set_user_status(db: Session, user_id: int, status: str) -> str | None:
    """管理员审核/停用账号：pending → active / rejected，active ↔ disabled。"""
    if status not in {"pending", "active", "disabled", "rejected"}:
        return "不支持的状态"
    user = db.get(User, user_id)
    if user is None:
        return "用户不存在"
    user.status = status
    db.commit()
    return None


def pending_count(db: Session) -> int:
    """待管理员审核的注册申请数量。"""
    return db.query(User).filter(User.status == "pending").count()


def login_lock_seconds(db: Session, username: str) -> int:
    """返回该用户名剩余的锁定秒数；没有锁定时返回 0。"""
    row = (
        db.query(LoginAttempt)
        .filter(LoginAttempt.username == username.strip())
        .first()
    )
    if row is None or row.locked_until is None:
        return 0
    remaining = (row.locked_until - datetime.utcnow()).total_seconds()
    return max(int(remaining), 0)


def register_login_failure(db: Session, username: str) -> None:
    """记录一次失败；15 分钟内累计 5 次就锁定 5 分钟。"""
    username = username.strip()
    now = datetime.utcnow()
    row = (
        db.query(LoginAttempt)
        .filter(LoginAttempt.username == username)
        .first()
    )
    if row is None:
        row = LoginAttempt(username=username, failed_count=0)
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            # 并发下另一个请求已插入，取回那一行继续累计
            db.rollback()
            row = (
                db.query(LoginAttempt)
                .filter(LoginAttempt.username == username)
                .first()
            )
            if row is None:
                return

    if row.first_failed_at is None or now - row.first_failed_at > LOGIN_FAILURE_WINDOW:
        row.failed_count = 0
        row.first_failed_at = now
    row.failed_count += 1
    if row.failed_count >= MAX_LOGIN_FAILURES:
        row.locked_until = now + LOGIN_LOCK_DURATION
        row.failed_count = 0
        row.first_failed_at = None
    db.commit()


def clear_login_failures(db: Session, username: str) -> None:
    """登录成功后清掉失败记录，避免影响下次。"""
    (
        db.query(LoginAttempt)
        .filter(LoginAttempt.username == username.strip())
        .delete(synchronize_session=False)
    )
    db.commit()


def change_password(
    db: Session, user_id: int, old_password: str, new_password: str
) -> str | None:
    """校验旧密码后更新为新密码；成功返回 None，失败返回中文原因。"""
    user = db.get(User, user_id)
    if user is None:
        return "账号不存在，请重新登录"
    if not verify_password(old_password, user.password_hash):
        return "旧密码不正确"
    problem = password_problem(new_password)
    if problem:
        return problem
    user.password_hash = hash_password(new_password)
    db.commit()
    return None


def reset_password(db: Session, user_id: int, new_password: str) -> str | None:
    """管理员重置他人密码：不需要旧密码，顺带解除登录锁定。"""
    user = db.get(User, user_id)
    if user is None:
        return "用户不存在"
    problem = password_problem(new_password)
    if problem:
        return problem
    user.password_hash = hash_password(new_password)
    db.commit()
    clear_login_failures(db, user.username)
    return None


def issue_token(user_id: int, secret: str, ttl_seconds: int = TOKEN_TTL_SECONDS) -> str:
    """签发一个带过期时间的 HMAC 令牌，放进 Cookie。"""
    expires = int(time.time()) + ttl_seconds
    payload = f"{user_id}.{expires}"
    signature = hmac.new(
        secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return base64.urlsafe_b64encode(f"{payload}.{signature}".encode()).decode()


def read_token(token: str, secret: str) -> int | None:
    """校验令牌签名与有效期，返回用户 id；任何异常都视为未登录。"""
    try:
        payload = base64.urlsafe_b64decode(token.encode()).decode()
        user_id, expires, signature = payload.split(".")
        expected = hmac.new(
            secret.encode("utf-8"), f"{user_id}.{expires}".encode(), hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(signature, expected):
            return None
        if int(expires) < time.time():
            return None
        return int(user_id)
    except (ValueError, UnicodeDecodeError, binascii.Error):
        return None
