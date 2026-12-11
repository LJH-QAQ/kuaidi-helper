"""核心业务逻辑：LLM 短信解析、Vision 图像识别、数据库 CRUD、业务校验

所有函数只依赖 database.py 和 schemas.py，不依赖 FastAPI，方便单独测试。
"""
import base64
import json
import os
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI
from openpyxl import Workbook
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from core.excel_importer import IMPORT_FIELDS, validate_rows
from core.models import validate_result
from core.prompts import SMS_PARSE_PROMPT, VISION_PARSE_PROMPT
from database import AIUsage, LoginAttempt, Package, QAHistory, User
from schemas import (
    ParsedPackage,
    PackageResponse,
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
    "tracking_number": "快递编号（运单号）",
    "station": "快递驿站",
    "recipient": "收件人",
    "pickup_code": "取件码",
    "deadline": "取件时限",
}
MISSING = "未提及"
CORE_FIELDS = ("station", "pickup_code")  # 保存必需：驿站 + 取件码


# ═══════════════════════════════════════════════════════════════
# AI 解析层：调用 LLM，输入自然语言/图片，输出 ParsedPackage
# ═══════════════════════════════════════════════════════════════

class ModelCallError(Exception):
    """调用 AI 或解析其返回内容失败（区别于“格式不合格”）"""


class VersionConflictError(Exception):
    """编辑所基于的版本已被其他人修改，需要刷新后重试。"""


def request_model(
    messages: list[dict],
    model_name: str = text_model,
    timeout: float | None = None,
) -> str:
    """发送一次对话请求，返回 AI 的原始文本；失败统一抛 ModelCallError。"""
    try:
        if timeout is None:
            response = client.chat.completions.create(
                model=model_name, messages=messages
            )
        else:
            response = client.chat.completions.create(
                model=model_name, messages=messages, timeout=timeout
            )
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
    raw_text = request_model(messages, model_name=vision_model, timeout=60.0)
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
# 时间与滞留：库里的 UTC 时间统一转本地，并计算待取件滞留时长
# ═══════════════════════════════════════════════════════════════

# 面向国内用户固定北京时间：云服务器默认 UTC，直接用系统时区会慢 8 小时
_LOCAL_TZ = timezone(timedelta(hours=8))
STALE_AFTER = timedelta(hours=24)


def as_local(value: datetime | None) -> datetime | None:
    """数据库存的是 UTC 朴素时间，展示和比较前统一转成北京时间。"""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(_LOCAL_TZ)


def local_now() -> datetime:
    """当前北京时间（带时区），日历和导出统一用它判断“今天”。"""
    return datetime.now(_LOCAL_TZ)


def format_local(value: datetime | None, fmt: str = "%Y-%m-%d %H:%M") -> str:
    """按本地时区格式化时间；空值显示为 -。"""
    local = as_local(value)
    return local.strftime(fmt) if local else "-"


def format_duration(delta: timedelta | None) -> str:
    """把时长写成“N 天 N 小时”或“N 小时 N 分钟”。"""
    if delta is None:
        return "-"
    total_minutes = max(int(delta.total_seconds() // 60), 0)
    days, rest = divmod(total_minutes, 24 * 60)
    hours, minutes = divmod(rest, 60)
    if days:
        return f"{days} 天 {hours} 小时"
    if hours:
        return f"{hours} 小时 {minutes} 分钟"
    return f"{minutes} 分钟"


def arrival_at(pkg) -> datetime | None:
    """入库时间：arrival_time 优先，旧数据缺失时回退到创建时间。"""
    return as_local(
        getattr(pkg, "arrival_time", None) or getattr(pkg, "created_at", None)
    )


def pickup_at(pkg) -> datetime | None:
    """取件时间；未取件时为 None。"""
    return as_local(getattr(pkg, "completed_at", None))


def aging_info(pkg, now: datetime | None = None) -> tuple[timedelta | None, bool]:
    """返回 (滞留时长, 是否超过 24 小时)；已取件不算滞留。"""
    if getattr(pkg, "status", None) == STATUS_COMPLETED:
        return None, False
    start = arrival_at(pkg)
    if start is None:
        return None, False
    current = as_local(now) or datetime.now(_LOCAL_TZ)
    elapsed = current - start
    return elapsed, elapsed > STALE_AFTER


def pending_sort_key(pkg, now: datetime | None = None):
    """待取件按入库时间从早到晚排，缺失时间的排最后。"""
    start = arrival_at(pkg)
    return (start is None, start.timestamp() if start else float("inf"))


def find_duplicate(
    db: Session,
    user_id: int,
    tracking_number: str,
    pickup_code: str,
    exclude_id: int | None = None,
):
    """按编号 + 取件码查重；编号为“未提及”时不参与去重。只在本人资料里查。"""
    if tracking_number == MISSING or not tracking_number or not pickup_code:
        return None
    query = db.query(Package).filter(
        Package.user_id == user_id,
        Package.tracking_number == tracking_number,
        Package.pickup_code == pickup_code,
        Package.deleted_at.is_(None),
    )
    if exclude_id is not None:
        query = query.filter(Package.id != exclude_id)
    return query.order_by(Package.id.desc()).first()


# ═══════════════════════════════════════════════════════════════
# 数据库 CRUD 层
# ═══════════════════════════════════════════════════════════════

def create_package(
    db: Session,
    user_id: int,
    tracking_number: str,
    station: str,
    pickup_code: str,
    recipient: str = MISSING,
    deadline: str = MISSING,
    source: str = SOURCE_MANUAL,
    raw_text: str | None = None,
    arrival_time: datetime | None = None,
) -> Package:
    """创建一条包裹记录，归属指定用户"""
    pkg = Package(
        user_id=user_id,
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


def import_packages(db: Session, user_id: int, rows: list[dict]) -> dict:
    """七字段完全相同的记录跳过，整批只提交一次，失败全部回滚。

    去重范围只限本人已有资料，不同用户可以导入同一批数据。
    """
    validate_rows(rows)
    try:
        before = (
            db.query(Package)
            .filter(Package.user_id == user_id, Package.deleted_at.is_(None))
            .count()
        )
        seen = {
            tuple(getattr(pkg, name) for name in IMPORT_FIELDS)
            for pkg in db.query(Package)
            .filter(Package.user_id == user_id, Package.deleted_at.is_(None))
            .all()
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
                    user_id=user_id,
                    **{name: row[name] for name in IMPORT_FIELDS},
                    arrival_time=datetime.utcnow(),
                    status=STATUS_PENDING,
                )
            )
            seen.add(key)
            added += 1

        db.flush()
        after = (
            db.query(Package)
            .filter(Package.user_id == user_id, Package.deleted_at.is_(None))
            .count()
        )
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


def list_packages(
    db: Session,
    user_id: int,
    status: str | None = None,
    limit: int | None = None,
    offset: int = 0,
) -> list[Package]:
    """列出某个用户的包裹，可按状态过滤；limit/offset 用于分页。

    排序加 id 兜底，避免入库时间相同导致翻页重复或漏项。
    """
    query = db.query(Package).filter(
        Package.user_id == user_id, Package.deleted_at.is_(None)
    )
    query = query.order_by(Package.created_at.desc(), Package.id.desc())
    if status:
        query = query.filter(Package.status == status)
    if offset:
        query = query.offset(offset)
    if limit is not None:
        query = query.limit(limit)
    return query.all()


def count_packages(db: Session, user_id: int, status: str | None = None) -> int:
    """统计某个用户的包裹总数，可按状态过滤。"""
    query = db.query(Package).filter(
        Package.user_id == user_id, Package.deleted_at.is_(None)
    )
    if status:
        query = query.filter(Package.status == status)
    return query.count()


def package_status_counts(db: Session, user_id: int) -> dict[str, int]:
    """顶部统计用：一次分组查询得到待取件、已取件和总数。"""
    rows = (
        db.query(Package.status, func.count(Package.id))
        .filter(Package.user_id == user_id, Package.deleted_at.is_(None))
        .group_by(Package.status)
        .all()
    )
    counts = dict(rows)
    return {
        "pending": counts.get(STATUS_PENDING, 0),
        "completed": counts.get(STATUS_COMPLETED, 0),
        "total": sum(counts.values()),
    }


def list_calendar_records(db: Session, user_id: int) -> list:
    """日历用轻量投影：只取渲染需要的列，不加载 raw_text 等大字段。"""
    return (
        db.query(
            Package.id,
            Package.station,
            Package.pickup_code,
            Package.status,
            Package.arrival_time,
            Package.created_at,
            Package.completed_at,
        )
        .filter(Package.user_id == user_id, Package.deleted_at.is_(None))
        .order_by(Package.id)
        .all()
    )


def list_qa_candidates(db: Session, user_id: int) -> list:
    """问答候选：只取展示所需字段，且原文不能为空。"""
    return (
        db.query(Package.id, Package.station, Package.pickup_code)
        .filter(
            Package.user_id == user_id,
            Package.deleted_at.is_(None),
            Package.raw_text.is_not(None),
            func.trim(Package.raw_text) != "",
        )
        .order_by(Package.created_at.desc(), Package.id.desc())
        .all()
    )


EXPORT_HEADERS = (
    "编号",
    "快递编号",
    "驿站",
    "收件人",
    "取件码",
    "取件时限",
    "状态",
    "来源",
    "入库时间",
    "取件时间",
    "原始短信",
)
_STATUS_TEXT = {"pending": "待取件", "completed": "已取件"}
_SOURCE_TEXT = {
    "image": "图片识别",
    "ai_sms": "AI 解析",
    "manual": "手动录入",
    "excel": "Excel 导入",
}


def build_packages_excel(
    packages: list[Package],
    username_map: dict[int, str] | None = None,
) -> bytes:
    """把包裹记录导出成 xlsx 字节流；传入用户映射时额外加“用户”列。"""
    headers = list(EXPORT_HEADERS)
    if username_map is not None:
        headers.insert(0, "用户")

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "历史资料"
    sheet.append(headers)
    for pkg in packages:
        row = [
            pkg.id,
            pkg.tracking_number,
            pkg.station,
            pkg.recipient,
            pkg.pickup_code,
            pkg.deadline,
            _STATUS_TEXT.get(pkg.status, pkg.status),
            _SOURCE_TEXT.get(pkg.source, pkg.source),
            format_local(arrival_at(pkg)),
            format_local(pickup_at(pkg)),
            pkg.raw_text or "",
        ]
        if username_map is not None:
            row.insert(0, username_map.get(pkg.user_id, str(pkg.user_id)))
        sheet.append(row)

    sheet.freeze_panes = "A2"
    widths = (8, 20, 22, 10, 12, 16, 10, 10, 18, 18, 40)
    if username_map is not None:
        widths = (12,) + widths
    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[sheet.cell(row=1, column=index).column_letter].width = width
    buffer = BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def list_users_with_stats(db: Session) -> list[tuple[User, int]]:
    """管理员用：所有用户及各自的包裹数（一次分组查询，不做 N+1）。"""
    users = db.query(User).order_by(User.id).all()
    counts = dict(
        db.query(Package.user_id, func.count(Package.id))
        .filter(Package.deleted_at.is_(None))
        .group_by(Package.user_id)
        .all()
    )
    return [(user, counts.get(user.id, 0)) for user in users]


def admin_overview(db: Session) -> dict[str, int]:
    """管理员首页的三个总数（包裹不含已删除）。"""
    return {
        "users": db.query(User).count(),
        "packages": db.query(Package).filter(Package.deleted_at.is_(None)).count(),
        "qa": db.query(QAHistory).count(),
    }


def export_all_packages(db: Session) -> bytes:
    """管理员全量备份：所有用户未删除的包裹，带用户名列。"""
    users = {user.id: user.username for user in db.query(User).all()}
    packages = (
        db.query(Package)
        .filter(Package.deleted_at.is_(None))
        .order_by(Package.user_id, Package.id)
        .all()
    )
    return build_packages_excel(packages, username_map=users)


def delete_user_and_data(db: Session, user_id: int) -> bool:
    """管理员彻底删除一个账号及其全部数据（包裹、问答、配额、登录失败记录）。

    用于给同学一个退出途径；删除后无法恢复，调用方必须先做二次确认。
    """
    user = db.get(User, user_id)
    if user is None:
        return False
    db.query(Package).filter(Package.user_id == user_id).delete(
        synchronize_session=False
    )
    db.query(QAHistory).filter(QAHistory.user_id == user_id).delete(
        synchronize_session=False
    )
    db.query(AIUsage).filter(AIUsage.user_id == user_id).delete(
        synchronize_session=False
    )
    db.query(LoginAttempt).filter(LoginAttempt.username == user.username).delete(
        synchronize_session=False
    )
    db.delete(user)
    db.commit()
    return True


def list_deleted_packages(db: Session) -> list[Package]:
    """管理员用：所有用户已软删除的记录，最近删除的在前。"""
    return (
        db.query(Package)
        .filter(Package.deleted_at.is_not(None))
        .order_by(Package.deleted_at.desc(), Package.id.desc())
        .all()
    )


def restore_package(db: Session, package_id: int) -> bool:
    """管理员恢复一条软删除记录；恢复后回到原用户的历史资料里。"""
    updated = (
        db.query(Package)
        .filter(Package.id == package_id, Package.deleted_at.is_not(None))
        .update(
            {"deleted_at": None, "version": Package.version + 1},
            synchronize_session=False,
        )
    )
    db.commit()
    return updated > 0


def search_packages(
    db: Session, user_id: int, keyword: str = "", station: str = ""
) -> list[Package]:
    """在本人资料里按关键词和驿站查找候选记录；特殊字符按字面匹配，全程只读。"""
    keyword = keyword.strip()
    station = station.strip()
    if not keyword and not station:
        return []

    query = db.query(Package).filter(
        Package.user_id == user_id, Package.deleted_at.is_(None)
    )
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


def get_package(db: Session, user_id: int, package_id: int) -> Package | None:
    """按 ID 查本人单条记录；别人的或已删除的 id 一律当作不存在"""
    return (
        db.query(Package)
        .filter(
            Package.id == package_id,
            Package.user_id == user_id,
            Package.deleted_at.is_(None),
        )
        .first()
    )


def complete_package(db: Session, user_id: int, package_id: int) -> Package | None:
    """标记已取件"""
    pkg = get_package(db, user_id, package_id)
    if pkg and pkg.status == STATUS_PENDING:
        pkg.status = STATUS_COMPLETED
        pkg.completed_at = datetime.utcnow()
        pkg.version = (pkg.version or 1) + 1
        db.commit()
        db.refresh(pkg)
    return pkg


def update_package(
    db: Session,
    user_id: int,
    package_id: int,
    expected_version: int | None = None,
    **kwargs,
) -> Package | None:
    """编辑本人包裹（只更新非 None 字段）。

    expected_version 用于并发校验：版本已被别人改过就抛 VersionConflictError，
    避免后保存的人悄悄覆盖先保存的修改。
    """
    pkg = get_package(db, user_id, package_id)
    if not pkg:
        return None

    values = {
        key: value
        for key, value in kwargs.items()
        if key not in ("id", "user_id", "deleted_at", "version")
        and value is not None
        and hasattr(pkg, key)
    }
    query = db.query(Package).filter(
        Package.id == package_id,
        Package.user_id == user_id,
        Package.deleted_at.is_(None),
    )
    if expected_version is not None:
        query = query.filter(Package.version == expected_version)

    updated = query.update(
        {**values, "version": Package.version + 1},
        synchronize_session=False,
    )
    db.commit()
    if updated == 0:
        raise VersionConflictError()
    db.expire_all()
    return db.get(Package, package_id)


def delete_package(db: Session, user_id: int, package_id: int) -> bool:
    """软删除本人一条记录；数据仍保留，管理员可在后台恢复。"""
    updated = (
        db.query(Package)
        .filter(
            Package.id == package_id,
            Package.user_id == user_id,
            Package.deleted_at.is_(None),
        )
        .update(
            {"deleted_at": datetime.utcnow(), "version": Package.version + 1},
            synchronize_session=False,
        )
    )
    db.commit()
    return updated > 0


def save_qa_history(
    db: Session,
    user_id: int,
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
        user_id=user_id,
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


def list_qa_history(
    db: Session, user_id: int, package_id: int, limit: int = 2
) -> list[QAHistory]:
    """按时间正序返回本人某份资料最近的 limit 轮问答，便于直接展示。"""
    rows = (
        db.query(QAHistory)
        .filter(
            QAHistory.user_id == user_id,
            QAHistory.package_id == package_id,
        )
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
