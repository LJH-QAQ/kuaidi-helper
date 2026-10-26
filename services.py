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
from sqlalchemy.orm import Session

from database import Package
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

# ── 从参考代码提取的 System Prompt ──
PARSE_TASK = """你是一个快递取件信息整理助手。请从用户提供的快递取件短信中，提取以下 5 个字段：

1. tracking_number —— 快递编号
2. station         —— 快递驿站（驿站/快递柜名称，尽量带上地址）
3. recipient       —— 收件人
4. pickup_code     —— 取件码
5. deadline        —— 取件时限（如：24小时内、3日内）

规则：
- 严格依据原文，不要猜测或补充原文没有的信息
- 如果某个字段在原文中没有提到，统一填"未提及"
- 只输出 JSON，不要输出任何其他文字（不要加解释、不要加 markdown 代码块）

输出格式示例：
{"tracking_number":"SF1023847592","station":"东华路12号菜鸟驿站","recipient":"李华","pickup_code":"6-3-A18","deadline":"3日内"}"""

# Vision 识别任务（和短信解析用相同的 5 个字段）
VISION_TASK = """你是一个快递取件信息整理助手。请从用户提供的图片中，识别并提取以下 5 个字段：

1. tracking_number —— 快递编号
2. station         —— 快递驿站（驿站/快递柜名称，尽量带上地址）
3. recipient       —— 收件人
4. pickup_code     —— 取件码
5. deadline        —— 取件时限（如：24小时内、3日内）

规则：
- 严格依据图片中实际显示的内容，不要猜测或补充图片没有的信息
- 如果某个字段图片中没有提到，统一填"未提及"
- 只输出 JSON，不要输出任何其他文字（不要加解释、不要加 markdown 代码块）

输出格式示例：
{"tracking_number":"SF1023847592","station":"东华路12号菜鸟驿站","recipient":"李华","pickup_code":"6-3-A18","deadline":"3日内"}"""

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

def parse_json_output(text: str) -> dict:
    """把 AI 输出解析成字典；AI 偶尔会包一层 ```json，这里做容错（从参考代码复用）"""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        cleaned = "\n".join(lines[1:-1]).strip()
    return json.loads(cleaned)


def parse_sms(sms_text: str) -> ParsedPackage:
    """调用 LLM 解析一条快递短信 → 结构化 5 字段"""
    messages = [
        {"role": "system", "content": PARSE_TASK},
        {"role": "user", "content": sms_text},
    ]
    response = client.chat.completions.create(model=text_model, messages=messages)
    output_text = response.choices[0].message.content
    info = parse_json_output(output_text)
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
                {"type": "text", "text": VISION_TASK},
                {"type": "image_url", "image_url": {"url": data_url}},
            ],
        }
    ]
    response = client.chat.completions.create(model=vision_model, messages=messages)
    output_text = response.choices[0].message.content
    info = parse_json_output(output_text)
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


def list_packages(db: Session, status: str | None = None) -> list[Package]:
    """列出所有包裹，可按状态过滤"""
    query = db.query(Package).order_by(Package.created_at.desc())
    if status:
        query = query.filter(Package.status == status)
    return query.all()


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
