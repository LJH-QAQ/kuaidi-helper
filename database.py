"""数据库层：纯 SQLAlchemy，不绑定任何 Web 框架"""
import os
from datetime import datetime
from pathlib import Path

from sqlalchemy import create_engine, Column, Integer, String, DateTime, Text
from sqlalchemy.orm import sessionmaker, declarative_base

# SQLite 文件放在项目根目录
DB_PATH = Path(__file__).with_name("packages.db")
DATABASE_URL = f"sqlite:///{DB_PATH}"

# engine：连接池，SQLite 多线程需要 check_same_thread=False
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False},
    echo=False,
)

# Session 工厂
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# 声明基类
Base = declarative_base()


class Package(Base):
    """快递包裹模型"""
    __tablename__ = "packages"

    id = Column(Integer, primary_key=True, index=True)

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


class QAHistory(Base):
    """问答留档模型：每次有原文引文的成功问答存一条"""
    __tablename__ = "qa_history"

    id = Column(Integer, primary_key=True, index=True)
    package_id = Column(Integer, nullable=False, index=True, comment="对应快递资料 id")
    question = Column(Text, nullable=False, comment="用户问题")
    answer = Column(Text, nullable=False, comment="模型回答")
    evidence = Column(Text, nullable=False, default="", comment="原文引文（JSON 列表）")
    uncertainty = Column(Text, nullable=False, default="", comment="不确定性说明")
    package_hint = Column(String(128), nullable=False, default="", comment="当前包裹线索")
    created_at = Column(DateTime, default=datetime.utcnow, comment="记录创建时间")


def init_db():
    """建表（首次运行或模型变更时调用）"""
    Base.metadata.create_all(bind=engine)


def get_db():
    """FastAPI Depends 依赖注入：每次请求 yield 一个 session，用完自动关闭"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
