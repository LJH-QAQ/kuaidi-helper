"""核心业务逻辑：LLM 短信解析、Vision 图像识别、数据库 CRUD、业务校验

所有函数只依赖 database.py 和 schemas.py，不依赖 FastAPI，方便单独测试。
"""
import base64
import json
import os
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI
from sqlalchemy import or_
from sqlalchemy.orm import Session

from core.excel_importer import IMPORT_FIELDS, validate_rows
from core.models import validate_result
from core.prompts import SMS_PARSE_PROMPT, VISION_PARSE_PROMPT
from database import Package, QAHistory
from schemas import (
    ParsedPackage,
    PackageResponse,
    SOURCE_IMAGE,
    SOURCE_AI_SMS,
    SOURCE_MANUAL,
    STATUS_PENDING,
    STATUS_COMPLETED,
)

# ── 安全配置：同参考代码，.env 仅留本机 ──
load_dotenv(Path(__file__).with_name(".env"), override=False)
required = ("COURSE_API_KEY", "COURSE_BASE_URL", "COURSE_MODEL")
missing = [name for name in required if not os.environ.get(name, "").strip()]
if missing:
    raise SystemExit("缺少配置：" + "、".join(missing) + "。请按示例运行说明配置，不展示密钥。")

client = OpenAI(
    api_key=os.environ["COURSE_API_KEY"],
    base_url=os.environ["COURSE_BASE_URL"],
    timeout=30.0,
    max_retries=0,
)
text_model = os.environ["COURSE_MODEL"]

# Vision 模型单独配置（用同一个 API Key，但模型不同）
vision_model = os.environ.get("COURSE_VISION_MODEL", "gpt-4o-mini")

# ── 提示词 ──
# 已集中到 core/prompts.py：要调整提取规则先改那里，本文件只负责调用。

# ── 字段元信息（从参考代码复用） ──
FIELDS = {
    "tracking_number": "快递编号",
    "station": "快递驿站",
    "recipient": "收件人",
    "pickup_code": "取件码",
    "deadline": "取件时限",
}
MISSING = "未提及"
CORE_FIELDS = ("tracking_number", "station", "recipient", "pickup_code")  # 取件必需


# ═══════════════════════════════════════════════════════════════
# AI 解析层：调用 LLM，输入自然语言/图片，输出 ParsedPackage
# ═══════════════════════════════════════════════════════════════

class ModelCallError(Exception):
    """调用 AI 或解析其返回内容失败（区别于“格式不合格”）"""


def request_model(messages: list[dict], model_name: str = text_model) -> str:
    """发送一次对话请求，返回 AI 的原始文本；失败统一抛 ModelCallError。"""
    try:
        response = client.chat.completions.create(model=model_name, messages=messages)
    except Exception as e:
        raise ModelCallError("调用 AI 失败，请检查网络或配置后重试") from e

    output_text = response.choices[0].message.content
    if not isinstance(output_text, str) or not output_text.strip():
        raise ModelCallError("AI 没有返回有效内容")
    return output_text


def parse_result(raw_text: str):
    """把 AI 返回的文本解析成 JSON 数据；AI 偶尔会包一层 ```json，这里做容错。"""
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        cleaned = "\n".join(lines[1:-1]).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as e:
        raise ModelCallError("AI 返回的内容不是有效 JSON") from e


def parse_sms(sms_text: str) -> ParsedPackage:
    """调用 LLM 解析一条快递短信 → 结构化 5 字段

    流程：请求模型 → 解析 JSON → 校验格式 → 组装 ParsedPackage。
    格式不合格抛 ResultFormatError，调用/解析失败抛 ModelCallError。
    """
    messages = [
        {"role": "system", "content": SMS_PARSE_PROMPT},
        {"role": "user", "content": sms_text},
    ]
    raw_text = request_model(messages)
    info = validate_result(parse_result(raw_text))
    return ParsedPackage(**info)


def recognize_image(image_bytes: bytes, mime_type: str = "image/jpeg") -> ParsedPackage:
    """调用 Vision API 识别一张图片 → 结构化 5 字段

    Args:
        image_bytes: 图片二进制内容
        mime_type: 图片 MIME 类型，默认 image/jpeg
    """
    b64 = base64.b64encode(image_bytes).decode("utf-8")
    data_url = f"data:{mime_type};base64,{b64}"

    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": VISION_PARSE_PROMPT},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        }
    ]
    raw_text = request_model(messages, model_name=vision_model)
    info = validate_result(parse_result(raw_text))
    return ParsedPackage(**info)


# ═══════════════════════════════════════════════════════════════
# 业务校验层（从参考代码复用）
# ═══════════════════════════════════════════════════════════════

def check_missing_fields(parsed: ParsedPackage) -> list[str]:
    """检查必需字段是否缺失，返回缺失的中文字段名列表"""
    lacks = []
    for key in CORE_FIELDS:
        if getattr(parsed, key) == MISSING:
            lacks.append(FIELDS[key])
    return lacks


# ═══════════════════════════════════════════════════════════════
# 数据库 CRUD 层
# ═══════════════════════════════════════════════════════════════

def create_package(
    db: Session,
    tracking_number: str,
    station: str,
    pickup_code: str,
    recipient: str = MISSING,
    deadline: str = MISSING,
    source: str = SOURCE_MANUAL,
    raw_text: str | None = None,
    arrival_time: datetime | None = None,
) -> Package:
    """创建一条包裹记录"""
    pkg = Package(
        tracking_number=tracking_number or MISSING,
        station=station or MISSING,
        recipient=recipient or MISSING,
        pickup_code=pickup_code or MISSING,
        deadline=deadline or MISSING,
        source=source,
        raw_text=raw_text,
        arrival_time=arrival_time or datetime.utcnow(),
        status=STATUS_PENDING,
    )
    db.add(pkg)
    db.commit()
    db.refresh(pkg)
    return pkg


def import_packages(db: Session, rows: list[dict]) -> dict:
    """七字段完全相同的记录跳过，整批只提交一次，失败全部回滚。"""
    validate_rows(rows)
    try:
        before = db.query(Package).count()
        seen = {
            tuple(getattr(pkg, name) for name in IMPORT_FIELDS)
            for pkg in db.query(Package).all()
        }
        added = 0
        skipped = 0
        for row in rows:
            key = tuple(row[name] for name in IMPORT_FIELDS)
            if key in seen:
                skipped += 1
                continue
            db.add(
                Package(
                    **{name: row[name] for name in IMPORT_FIELDS},
                    arrival_time=datetime.utcnow(),
                    status=STATUS_PENDING,
                )
            )
            seen.add(key)
            added += 1

        db.flush()
        after = db.query(Package).count()
        db.commit()
    except Exception:
        db.rollback()
        raise

    return {
        "added": added,
        "skipped": skipped,
        "before": before,
        "after": after,
    }


def list_packages(db: Session, status: str | None = None) -> list[Package]:
    """列出所有包裹，可按状态过滤"""
    query = db.query(Package).order_by(Package.created_at.desc())
    if status:
        query = query.filter(Package.status == status)
    return query.all()


def search_packages(db: Session, keyword: str = "", station: str = "") -> list[Package]:
    """按关键词和驿站查找候选记录；特殊字符按字面匹配，全程只读。"""
    keyword = keyword.strip()
    station = station.strip()
    if not keyword and not station:
        return []

    query = db.query(Package)
    if keyword:
        fields = (
            Package.tracking_number,
            Package.station,
            Package.recipient,
            Package.pickup_code,
            Package.raw_text,
        )
        query = query.filter(
            or_(*(field.icontains(keyword, autoescape=True) for field in fields))
        )
    if station:
        query = query.filter(Package.station.icontains(station, autoescape=True))
    return query.order_by(Package.id.desc()).all()


def get_package(db: Session, package_id: int) -> Package | None:
    """按 ID 查单条"""
    return db.query(Package).filter(Package.id == package_id).first()


def complete_package(db: Session, package_id: int) -> Package | None:
    """标记已取件"""
    pkg = get_package(db, package_id)
    if pkg and pkg.status == STATUS_PENDING:
        pkg.status = STATUS_COMPLETED
        pkg.completed_at = datetime.utcnow()
        db.commit()
        db.refresh(pkg)
    return pkg


def update_package(db: Session, package_id: int, **kwargs) -> Package | None:
    """编辑包裹信息（只更新非 None 字段）"""
    pkg = get_package(db, package_id)
    if not pkg:
        return None
    for key, value in kwargs.items():
        if value is not None and hasattr(pkg, key):
            setattr(pkg, key, value)
    db.commit()
    db.refresh(pkg)
    return pkg


def delete_package(db: Session, package_id: int) -> bool:
    """删除一条记录"""
    pkg = get_package(db, package_id)
    if pkg:
        db.delete(pkg)
        db.commit()
        return True
    return False


def save_qa_history(
    db: Session,
    package_id: int,
    question: str,
    answer: dict,
    package_hint: str = "",
) -> QAHistory | None:
    """成功问答留档；没有原文引文的回答不入库，避免把猜测记成事实。"""
    evidence = answer.get("evidence") or []
    if not evidence:
        return None

    row = QAHistory(
        package_id=package_id,
        question=question,
        answer=answer.get("answer", ""),
        evidence=json.dumps(evidence, ensure_ascii=False),
        uncertainty=answer.get("uncertainty", ""),
        package_hint=package_hint or "",
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def list_qa_history(db: Session, package_id: int, limit: int = 2) -> list[QAHistory]:
    """按时间正序返回某份资料最近的 limit 轮问答，便于直接展示。"""
    rows = (
        db.query(QAHistory)
        .filter(QAHistory.package_id == package_id)
        .order_by(QAHistory.id.desc())
        .limit(limit)
        .all()
    )
    return list(reversed(rows))


def group_by_station(packages: list[Package]) -> dict[str, list[PackageResponse]]:
    """按驿站分组（从参考代码复用的核心逻辑，输出改成 Pydantic 结构）"""
    groups: dict[str, list[PackageResponse]] = {}
    for pkg in packages:
        station = pkg.station or MISSING
        groups.setdefault(station, []).append(PackageResponse.model_validate(pkg))
    return groups


# ═══════════════════════════════════════════════════════════════
# 便捷函数：一条调用完成「AI 解析 + 入库」
# ═══════════════════════════════════════════════════════════════

def save_from_sms(db: Session, sms_text: str) -> tuple[Package, ParsedPackage]:
    """入口二 AI 模式：解析短信 → 入库"""
    parsed = parse_sms(sms_text)
    pkg = create_package(
        db=db,
        tracking_number=parsed.tracking_number,
        station=parsed.station,
        pickup_code=parsed.pickup_code,
        recipient=parsed.recipient,
        deadline=parsed.deadline,
        source=SOURCE_AI_SMS,
        raw_text=sms_text,
    )
    return pkg, parsed


def save_from_image(db: Session, image_bytes: bytes, mime_type: str = "image/jpeg") -> tuple[Package, ParsedPackage]:
    """入口一：识别图片 → 入库"""
    parsed = recognize_image(image_bytes, mime_type)
    pkg = create_package(
        db=db,
        tracking_number=parsed.tracking_number,
        station=parsed.station,
        pickup_code=parsed.pickup_code,
        recipient=parsed.recipient,
        deadline=parsed.deadline,
        source=SOURCE_IMAGE,
    )
    return pkg, parsed
