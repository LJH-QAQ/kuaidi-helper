"""Pydantic 数据结构：解析结果与响应 DTO，与 Web 框架解耦"""
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field

# ── AI 解析 / 识别的输出（从参考代码提取的 5 个字段） ──


class ParsedPackage(BaseModel):
    """AI 解析出来的结构化字段（对应参考代码里的 JSON 结构）"""
    tracking_number: str = Field(default="未提及", description="快递编号")
    station: str = Field(default="未提及", description="快递驿站")
    recipient: str = Field(default="未提及", description="收件人")
    pickup_code: str = Field(default="未提及", description="取件码")
    deadline: str = Field(default="未提及", description="取件时限")


# ── 响应 ──


class PackageResponse(BaseModel):
    """数据库记录完整响应"""
    id: int
    tracking_number: str
    station: str
    recipient: str
    pickup_code: str
    deadline: str
    arrival_time: Optional[datetime] = None
    source: str
    status: str
    raw_text: Optional[str] = None
    created_at: datetime
    completed_at: Optional[datetime] = None

    class Config:
        from_attributes = True  # 允许从 ORM 对象转换


# ── 常量 ──

MISSING = "未提及"

SOURCE_IMAGE = "image"
SOURCE_AI_SMS = "ai_sms"
SOURCE_MANUAL = "manual"

STATUS_PENDING = "pending"
STATUS_COMPLETED = "completed"
