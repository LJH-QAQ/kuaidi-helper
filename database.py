"""数据库层：纯 SQLAlchemy，不绑定任何 Web 框架

配置优先级：环境变量 DATABASE_URL > 本地开发库 packages_dev.db。
线上（Streamlit Cloud / 云服务器）必须配置 DATABASE_URL 指向 Postgres，
否则重启后数据会随容器临时文件系统一起丢失。
老的 packages.db 保持原样，不再被读写。
"""
import os
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import (
    create_engine,
    Column,
    Integer,
    String,
    DateTime,
    Text,
    UniqueConstraint,
    inspect,
    text,
)
from sqlalchemy.orm import sessionmaker, declarative_base

load_dotenv(Path(__file__).with_name(".env"), override=False)

# 本地开发默认用独立的新库，避免改动母本数据
DB_PATH = Path(__file__).with_name("packages_dev.db")
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip() or f"sqlite:///{DB_PATH}"

# 云数据库通常只给 postgresql://，显式换成 psycopg（v3）驱动
if DATABASE_URL.startswith(("postgresql://", "postgres://")):
    DATABASE_URL = DATABASE_URL.replace("postgres://", "postgresql://", 1)
    DATABASE_URL = DATABASE_URL.replace("postgresql://", "postgresql+psycopg://", 1)

IS_POSTGRES = DATABASE_URL.startswith("postgresql")

if IS_POSTGRES:
    # 云数据库空闲会断连：pre_ping 先探活，pool_recycle 主动回收
    engine = create_engine(
        DATABASE_URL,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=10,
        pool_recycle=1800,
        echo=False,
    )
else:
    engine = create_engine(
        DATABASE_URL,
        connect_args={"check_same_thread": False},
        pool_pre_ping=True,
        echo=False,
    )

# Session 工厂
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# 声明基类
Base = declarative_base()


class User(Base):
    """试用账号：注册需姓名/学号，未审核前不能登录"""
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(64), unique=True, nullable=False, index=True)
    password_hash = Column(String(255), nullable=False, comment="PBKDF2 哈希，不存明文")
    display_name = Column(
        String(64), nullable=False, default="", server_default="", comment="真实姓名"
    )
    student_id = Column(
        String(32), nullable=False, default="", server_default="", comment="学号"
    )
    role = Column(String(16), nullable=False, default="user", comment="user / admin")
    status = Column(
        String(16),
        nullable=False,
        default="active",
        server_default="active",
        comment="pending / active / disabled / rejected",
    )
    created_at = Column(DateTime, default=datetime.utcnow, comment="注册时间")
    last_login_at = Column(DateTime, nullable=True, comment="最近登录时间")


class LoginAttempt(Base):
    """登录失败计数：同一用户名短时间连续失败则临时锁定。"""
    __tablename__ = "login_attempts"

    id = Column(Integer, primary_key=True, index=True)
    username = Column(String(64), unique=True, nullable=False, index=True)
    failed_count = Column(Integer, nullable=False, default=0, comment="窗口内失败次数")
    first_failed_at = Column(DateTime, nullable=True, comment="本轮第一次失败时间")
    locked_until = Column(DateTime, nullable=True, comment="锁定截止时间（UTC）")


class InviteCode(Base):
    """一次性邀请码：每个码只能成功注册一个账号，用完即失效。"""
    __tablename__ = "invite_codes"

    id = Column(Integer, primary_key=True, index=True)
    code = Column(String(32), unique=True, nullable=False, index=True, comment="随机邀请码")
    created_by = Column(Integer, nullable=True, comment="生成该码的管理员 id")
    used_by = Column(Integer, nullable=True, index=True, comment="使用该码注册的用户 id")
    created_at = Column(DateTime, default=datetime.utcnow, comment="生成时间")
    used_at = Column(DateTime, nullable=True, comment="使用时间")


class AIUsage(Base):
    """每用户每日 AI 调用计数：user_id + day 唯一，用于限额。"""
    __tablename__ = "ai_usage"
    __table_args__ = (UniqueConstraint("user_id", "day", name="uq_ai_usage_user_day"),)

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True, comment="归属用户 id")
    day = Column(String(10), nullable=False, index=True, comment="北京时间日期 YYYY-MM-DD")
    count = Column(Integer, nullable=False, default=0, comment="当天已用次数")


class Package(Base):
    """快递包裹模型：每条记录归属一个用户，所有查询必须带 user_id"""
    __tablename__ = "packages"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True, comment="归属用户 id")

    # 核心取件信息
    tracking_number = Column(String(128), nullable=False, default="未提及", comment="快递编号")
    station = Column(String(256), nullable=False, default="未提及", comment="快递驿站")
    recipient = Column(String(64), nullable=False, default="未提及", comment="收件人")
    pickup_code = Column(String(64), nullable=False, default="未提及", comment="取件码")
    deadline = Column(String(64), nullable=False, default="未提及", comment="取件时限")

    # 元信息
    arrival_time = Column(DateTime, nullable=True, comment="到件时间")
    source = Column(String(16), nullable=False, default="manual", comment="来源：image / ai_sms / manual")
    status = Column(String(16), nullable=False, default="pending", comment="状态：pending / completed")
    raw_text = Column(Text, nullable=True, comment="原始短信文本（调试用）")

    created_at = Column(DateTime, default=datetime.utcnow, comment="记录创建时间")
    completed_at = Column(DateTime, nullable=True, comment="取件完成时间")
    deleted_at = Column(DateTime, nullable=True, index=True, comment="删除时间；为空表示未删除")
    version = Column(
        Integer, nullable=False, default=1, server_default="1", comment="并发版本号"
    )


class QAHistory(Base):
    """问答留档模型：每次有原文引文的成功问答存一条"""
    __tablename__ = "qa_history"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, nullable=False, index=True, comment="归属用户 id")
    package_id = Column(Integer, nullable=False, index=True, comment="对应快递资料 id")
    question = Column(Text, nullable=False, comment="用户问题")
    answer = Column(Text, nullable=False, comment="模型回答")
    evidence = Column(Text, nullable=False, default="", comment="原文引文（JSON 列表）")
    uncertainty = Column(Text, nullable=False, default="", comment="不确定性说明")
    package_hint = Column(String(128), nullable=False, default="", comment="当前包裹线索")
    created_at = Column(DateTime, default=datetime.utcnow, comment="记录创建时间")


def _ensure_package_columns() -> None:
    """给已存在的 packages 表补列；create_all 不会修改老表结构。"""
    inspector = inspect(engine)
    if "packages" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("packages")}
    statements = []
    if "deleted_at" not in columns:
        statements.append("ALTER TABLE packages ADD COLUMN deleted_at TIMESTAMP")
    if "version" not in columns:
        statements.append(
            "ALTER TABLE packages ADD COLUMN version INTEGER NOT NULL DEFAULT 1"
        )
    if not statements:
        return
    with engine.begin() as conn:
        for statement in statements:
            conn.execute(text(statement))


def _ensure_user_columns() -> None:
    """给已存在的 users 表补姓名、学号、状态列；老账号默认正常可用。"""
    inspector = inspect(engine)
    if "users" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("users")}
    statements = []
    if "display_name" not in columns:
        statements.append(
            "ALTER TABLE users ADD COLUMN display_name VARCHAR(64) NOT NULL DEFAULT ''"
        )
    if "student_id" not in columns:
        statements.append(
            "ALTER TABLE users ADD COLUMN student_id VARCHAR(32) NOT NULL DEFAULT ''"
        )
    if "status" not in columns:
        statements.append(
            "ALTER TABLE users ADD COLUMN status VARCHAR(16) NOT NULL DEFAULT 'active'"
        )
    if not statements:
        return
    with engine.begin() as conn:
        for statement in statements:
            conn.execute(text(statement))


def init_db():
    """建表，并补齐老表缺少的列（首次运行或模型变更时调用）"""
    Base.metadata.create_all(bind=engine)
    _ensure_package_columns()
    _ensure_user_columns()
