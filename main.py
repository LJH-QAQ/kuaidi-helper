"""快递取件助手 — FastAPI 入口

启动：uvicorn main:app --reload --host 0.0.0.0 --port 8000
"""
import io
from pathlib import Path
from datetime import datetime

from fastapi import FastAPI, Depends, HTTPException, UploadFile, File, Form
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session
from starlette.requests import Request

from core.models import ResultFormatError
from database import init_db, get_db, Package
from schemas import (
    ParsedPackage,
    PackageResponse,
    ManualCreateRequest,
    UpdatePackageRequest,
    CompleteRequest,
    APIResponse,
    SOURCE_AI_SMS,
    SOURCE_IMAGE,
    SOURCE_MANUAL,
    STATUS_PENDING,
    STATUS_COMPLETED,
    MISSING,
)
from services import (
    parse_sms,
    recognize_image,
    create_package,
    list_packages,
    get_package,
    complete_package,
    update_package,
    delete_package,
    group_by_station,
    check_missing_fields,
    save_from_sms,
    save_from_image,
    FIELDS,
    ModelCallError,
)

# ── 初始化 ──
BASE_DIR = Path(__file__).parent
init_db()  # 首次运行自动建表

app = FastAPI(
    title="快递取件助手",
    description="批量提取快递取件信息，按驿站分组汇总并提醒",
    version="1.0.0",
)

# 静态文件（CSS/JS）和模板
app.mount("/static", StaticFiles(directory=str(BASE_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


# ═══════════════════════════════════════════════════════════════
# 页面路由：渲染 HTML
# ═══════════════════════════════════════════════════════════════

@app.get("/", response_class=HTMLResponse)
async def index(request: Request, db: Session = Depends(get_db)):
    """首页：展示待取件列表 + 分组汇总"""
    pending = list_packages(db, status=STATUS_PENDING)
    completed = list_packages(db, status=STATUS_COMPLETED)
    groups = group_by_station(pending)

    # 提醒检查
    warnings = []
    for pkg in pending:
        lacks = check_missing_fields(
            ParsedPackage(
                tracking_number=pkg.tracking_number,
                station=pkg.station,
                recipient=pkg.recipient,
                pickup_code=pkg.pickup_code,
                deadline=pkg.deadline,
            )
        )
        if lacks:
            warnings.append(f"#{pkg.id} 缺少：{'、'.join(lacks)}")

    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "groups": groups,
            "pending_count": len(pending),
            "completed_count": len(completed),
            "warnings": warnings,
        },
    )


# ═══════════════════════════════════════════════════════════════
# API 路由：AI 解析 / 图像识别
# ═══════════════════════════════════════════════════════════════

@app.post("/api/parse-sms", response_model=APIResponse)
async def api_parse_sms(text: str = Form(...)):
    """入口二 AI 模式：只解析短信（预览，不入库）"""
    try:
        parsed = parse_sms(text)
        lacks = check_missing_fields(parsed)
        return APIResponse(
            success=True,
            data={
                "parsed": parsed.model_dump(),
                "missing_fields": lacks,
            },
            message="解析成功",
        )
    except ResultFormatError:
        return APIResponse(success=False, message="返回格式不合格，请重试或改用手动录入")
    except ModelCallError:
        return APIResponse(success=False, message="调用 AI 失败，请检查网络后重试")
    except Exception:
        return APIResponse(success=False, message="解析失败，请稍后重试")


@app.post("/api/save-sms", response_model=APIResponse)
async def api_save_sms(text: str = Form(...), db: Session = Depends(get_db)):
    """入口二 AI 模式：解析 + 入库"""
    try:
        pkg, parsed = save_from_sms(db, text)
        lacks = check_missing_fields(parsed)
        return APIResponse(
            success=True,
            data={
                "package": PackageResponse.model_validate(pkg).model_dump(),
                "missing_fields": lacks,
            },
            message=f"已记录，缺少字段：{'、'.join(lacks) if lacks else '无'}",
        )
    except ResultFormatError:
        return APIResponse(success=False, message="返回格式不合格，请重试或改用手动录入")
    except ModelCallError:
        return APIResponse(success=False, message="调用 AI 失败，请检查网络后重试")
    except Exception:
        return APIResponse(success=False, message="保存失败，请稍后重试")


@app.post("/api/recognize-image", response_model=APIResponse)
async def api_recognize_image(
    file: UploadFile = File(...),
    save: bool = Form(False),  # 是否直接入库，默认只预览
    db: Session = Depends(get_db),
):
    """入口一：上传图片 → Vision 识别"""
    # 校验文件类型
    allowed = ("image/jpeg", "image/png", "image/gif", "image/webp")
    if file.content_type not in allowed:
        return APIResponse(success=False, message=f"不支持的图片类型：{file.content_type}")

    try:
        image_bytes = await file.read()
        if save:
            pkg, parsed = save_from_image(db, image_bytes, file.content_type)
            lacks = check_missing_fields(parsed)
            return APIResponse(
                success=True,
                data={
                    "package": PackageResponse.model_validate(pkg).model_dump(),
                    "missing_fields": lacks,
                },
                message="图片已识别并入库",
            )
        else:
            parsed = recognize_image(image_bytes, file.content_type)
            lacks = check_missing_fields(parsed)
            return APIResponse(
                success=True,
                data={
                    "parsed": parsed.model_dump(),
                    "missing_fields": lacks,
                },
                message="识别成功（预览，未入库）",
            )
    except ResultFormatError:
        return APIResponse(success=False, message="返回格式不合格，请重试或改用手动录入")
    except ModelCallError:
        return APIResponse(success=False, message="调用 AI 失败，请检查网络后重试")
    except Exception:
        return APIResponse(success=False, message="识别失败，请稍后重试")


# ═══════════════════════════════════════════════════════════════
# API 路由：手动录入
# ═══════════════════════════════════════════════════════════════

@app.post("/api/manual-create", response_model=APIResponse)
async def api_manual_create(req: ManualCreateRequest, db: Session = Depends(get_db)):
    """入口二手动模式：手动填写取件信息 → 入库"""
    pkg = create_package(
        db=db,
        tracking_number=req.tracking_number or MISSING,
        station=req.station,
        pickup_code=req.pickup_code,
        recipient=req.recipient or MISSING,
        deadline=req.deadline or MISSING,
        source=SOURCE_MANUAL,
        arrival_time=req.arrival_time,
    )
    return APIResponse(
        success=True,
        data={"package": PackageResponse.model_validate(pkg).model_dump()},
        message="已保存",
    )


# ═══════════════════════════════════════════════════════════════
# API 路由：查询 / 更新 / 已取件
# ═══════════════════════════════════════════════════════════════

@app.get("/api/packages", response_model=APIResponse)
async def api_list_packages(status: str | None = None, db: Session = Depends(get_db)):
    """查询包裹列表"""
    packages = list_packages(db, status=status)
    response = [PackageResponse.model_validate(p).model_dump() for p in packages]
    return APIResponse(success=True, data=response)


@app.get("/api/packages/grouped", response_model=APIResponse)
async def api_grouped_packages(status: str | None = None, db: Session = Depends(get_db)):
    """按驿站分组查询"""
    packages = list_packages(db, status=status)
    groups = group_by_station(packages)
    return APIResponse(
        success=True,
        data={
            "total": len(packages),
            "groups": {k: [p.model_dump() for p in v] for k, v in groups.items()},
        },
    )


@app.get("/api/packages/{pkg_id}", response_model=APIResponse)
async def api_get_package(pkg_id: int, db: Session = Depends(get_db)):
    """查询单条"""
    pkg = get_package(db, pkg_id)
    if not pkg:
        return APIResponse(success=False, message="未找到该记录")
    return APIResponse(success=True, data=PackageResponse.model_validate(pkg).model_dump())


@app.post("/api/packages/{pkg_id}/complete", response_model=APIResponse)
async def api_complete(pkg_id: int, db: Session = Depends(get_db)):
    """标记已取件"""
    pkg = complete_package(db, pkg_id)
    if not pkg:
        return APIResponse(success=False, message="未找到该记录")
    return APIResponse(
        success=True,
        data=PackageResponse.model_validate(pkg).model_dump(),
        message="已标记为已取件",
    )


@app.post("/api/packages/{pkg_id}/update", response_model=APIResponse)
async def api_update(pkg_id: int, req: UpdatePackageRequest, db: Session = Depends(get_db)):
    """编辑包裹信息"""
    pkg = update_package(db, pkg_id, **req.model_dump(exclude_unset=True))
    if not pkg:
        return APIResponse(success=False, message="未找到该记录")
    return APIResponse(
        success=True,
        data=PackageResponse.model_validate(pkg).model_dump(),
        message="已更新",
    )


@app.delete("/api/packages/{pkg_id}", response_model=APIResponse)
async def api_delete(pkg_id: int, db: Session = Depends(get_db)):
    """删除一条记录"""
    ok = delete_package(db, pkg_id)
    if not ok:
        return APIResponse(success=False, message="未找到该记录")
    return APIResponse(success=True, message="已删除")


# ═══════════════════════════════════════════════════════════════
# 工具路由
# ═══════════════════════════════════════════════════════════════

@app.get("/health")
async def health():
    """健康检查"""
    return {"status": "ok", "time": datetime.utcnow().isoformat()}
