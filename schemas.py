"""Pydantic 接口契约：请求 DTO + 响应 DTO，与 Web 框架解耦"""
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

# ── AI 解析 / 识别的输出（从参考代码提取的 5 个字段） ──


class ParsedPackage(BaseModel):
    """AI 解析出来的结构化字段（对应参考代码里的 JSON 结构）"""
    tracking_number: str = Field(default="未提及", description="快递编号")
    station: str = Field(default="未提及", description="快递驿站")
    recipient: str = Field(default="未提及", description="收件人")
    pickup_code: str = Field(default="未提及", description="取件码")
    deadline: str = Field(default="未提及", description="取件时限")


# ── 请求 ──


class SMSParseRequest(BaseModel):
    """入口二 AI 模式：用户粘贴一条短信让 LLM 解析"""
    text: str = Field(..., min_length=1, description="快递取件短信原文")


class ManualCreateRequest(BaseModel):
    """入口二手动模式：用户手动填写取件信息"""
    tracking_number: Optional[str] = Field(default=None, description="快递编号（可选）")
    station: str = Field(..., min_length=1, description="快递驿站名称")
    pickup_code: str = Field(..., min_length=1, description="取件码")
    recipient: Optional[str] = Field(default=None, description="收件人（可选）")
    deadline: Optional[str] = Field(default=None, description="取件时限（可选）")
    arrival_time: Optional[datetime] = Field(default=None, description="到件时间，不填则自动用当前时间")


class CompleteRequest(BaseModel):
    """标记已取件"""
    id: int


class UpdatePackageRequest(BaseModel):
    """编辑已有包裹信息"""
    tracking_number: Optional[str] = None
    station: Optional[str] = None
    pickup_code: Optional[str] = None
    recipient: Optional[str] = None
    deadline: Optional[str] = None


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


class PackageListResponse(BaseModel):
    """包裹列表（带驿站分组）"""
    total: int
    pending_count: int
    completed_count: int
    groups: dict[str, list[PackageResponse]]


class APIResponse(BaseModel):
    """统一响应包装"""
    success: bool = True
    data: Optional[dict | list | str] = None
    message: Optional[str] = None


# ── 常量 ──

MISSING = "未提及"

SOURCE_IMAGE = "image"
SOURCE_AI_SMS = "ai_sms"
SOURCE_MANUAL = "manual"

STATUS_PENDING = "pending"
STATUS_COMPLETED = "completed"
