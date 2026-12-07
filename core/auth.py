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
from datetime import datetime

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from database import User

HASH_ITERATIONS = 240_000
TOKEN_TTL_SECONDS = 7 * 24 * 3600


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
) -> tuple[User | None, str | None]:
    """注册账号：首个账号免邀请码并成为 admin，之后必须凭邀请码。"""
    username = username.strip()
    problem = username_problem(username) or password_problem(password)
    if problem:
        return None, problem

    is_first = db.query(User).count() == 0
    if not is_first:
        codes = allowed_invite_codes()
        if not codes:
            return None, "管理员还没有配置邀请码，暂不开放注册"
        if invite_code.strip() not in codes:
            return None, "邀请码不正确"

    user = User(
        username=username,
        password_hash=hash_password(password),
        role="admin" if is_first else "user",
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
    """校验用户名密码；成功时更新最近登录时间。"""
    user = db.query(User).filter(User.username == username.strip()).first()
    if user is None or not verify_password(password, user.password_hash):
        return None
    user.last_login_at = datetime.utcnow()
    db.commit()
    return user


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
