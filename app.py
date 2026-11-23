"""快递取件助手 - Streamlit 网页入口

启动：streamlit run app.py

职责：只负责页面渲染和交互；AI 解析、图片识别、数据库读写全部复用
services.py / database.py / schemas.py，不在这里重复实现业务逻辑。

T04 流程：AI 解析/识别先出预览并留底原始结果，人工核对修改后
点「确认并保存入库」；修改、确认、取消都不会重新请求 AI，
页面上只有「解析预览 / 识别预览」按钮会调用模型。
"""
import hashlib
import os

import streamlit as st

st.set_page_config(page_title="快递取件助手", page_icon="📦", layout="centered")

# services.py 在 import 阶段会校验 .env 并创建 AI 客户端，缺配置会抛 SystemExit。
# 在 Streamlit 里必须接住，否则服务进程会直接退出。
try:
    from database import SessionLocal, init_db
    from services import (
        parse_sms,
        recognize_image,
        create_package,
        import_packages,
        list_packages,
        search_packages,
        complete_package,
        delete_package,
        group_by_station,
        check_missing_fields,
        FIELDS,
        MISSING,
        ModelCallError,
    )
    from schemas import (
        ParsedPackage,
        STATUS_PENDING,
        STATUS_COMPLETED,
        SOURCE_AI_SMS,
        SOURCE_IMAGE,
        SOURCE_MANUAL,
    )
    from core.excel_importer import (
        ImportValidationError,
        parse_excel_with_sheet,
        validate_rows,
    )
    from core.models import ResultFormatError, validate_result
    from core.qa import QAError, answer_from_document
except SystemExit as e:
    st.error(f"配置缺失：{e}")
    st.stop()
except Exception as e:
    st.error(f"应用初始化失败：{e}")
    st.stop()


@st.cache_resource
def bootstrap():
    """首次启动建表，之后复用同一份数据库连接池。"""
    init_db()


bootstrap()

SOURCE_LABELS = {
    "image": "📸 图片识别",
    "ai_sms": "🤖 AI 解析",
    "manual": "✍️ 手动录入",
    "excel": "Excel 批量导入",
}

STATUS_LABELS = {
    STATUS_PENDING: "待取件",
    STATUS_COMPLETED: "已取件",
}


def get_db():
    """每次脚本执行新建一个 Session，用完自动关闭。"""
    return SessionLocal()


def flash(kind: str, message: str) -> None:
    """暂存提示，配合 st.rerun() 在下一轮页面显示。"""
    st.session_state["_flash"] = (kind, message)


def ai_error_message(error: Exception, fallback: str) -> str:
    """把 AI 相关异常翻译成用户能看懂的提示，不展示异常原文。"""
    if isinstance(error, ResultFormatError):
        return "返回格式不合格：AI 没有按约定返回 5 个字段，请重试或改用手动录入。"
    if isinstance(error, ModelCallError):
        return "调用 AI 失败，请检查网络或配置后重试。"
    return fallback


def render_parsed(parsed: ParsedPackage) -> None:
    """只读渲染一份 AI 解析结果（用作留底），并提示缺失的必需字段。"""
    st.table([{"字段": FIELDS[key], "内容": getattr(parsed, key)} for key in FIELDS])
    lacks = check_missing_fields(parsed)
    if lacks:
        st.warning("缺少必需字段：" + "、".join(lacks) + "，请手动补全")


def clear_edit_fields(prefix: str) -> None:
    """清掉一组编辑控件的会话值；下次渲染时重新从 AI 结果初始化。"""
    for field in FIELDS:
        st.session_state.pop(f"{prefix}_edit_{field}", None)


def render_edit_fields(parsed: ParsedPackage, prefix: str, disabled: bool = False) -> dict:
    """T04 人工校对台：渲染五个可编辑字段（固定 key），返回当前草稿。

    AI 原始结果只作输入框初值；编辑值由带固定 key 的控件保存在
    st.session_state 里，脚本重跑也不会丢，更不会触发 AI 请求。
    """
    col_a, col_b = st.columns(2)
    return {
        "tracking_number": col_a.text_input(
            "快递编号",
            value=parsed.tracking_number,
            key=f"{prefix}_edit_tracking_number",
            disabled=disabled,
        ),
        "station": col_b.text_input(
            "快递驿站",
            value=parsed.station,
            key=f"{prefix}_edit_station",
            disabled=disabled,
        ),
        "pickup_code": col_a.text_input(
            "取件码",
            value=parsed.pickup_code,
            key=f"{prefix}_edit_pickup_code",
            disabled=disabled,
        ),
        "recipient": col_b.text_input(
            "收件人",
            value=parsed.recipient,
            key=f"{prefix}_edit_recipient",
            disabled=disabled,
        ),
        "deadline": col_a.text_input(
            "取件时限",
            value=parsed.deadline,
            key=f"{prefix}_edit_deadline",
            disabled=disabled,
        ),
    }


def clear_package_search() -> None:
    """搜索条件变化后作废旧结果；即使改回原值也必须重新搜索。"""
    state_keys = (
        "package_search_results",
        "package_search_done",
        "package_search_error",
    )
    had_search_state = any(key in st.session_state for key in state_keys)
    for key in state_keys:
        st.session_state.pop(key, None)
    if had_search_state:
        st.session_state["package_search_changed"] = True


def clear_qa_result() -> None:
    """问答输入变化后作废旧回答，改回旧值也不会自动恢复。"""
    st.session_state.pop("qa_result", None)
    st.session_state.pop("qa_error", None)
    st.session_state["qa_inputs_changed"] = True


def confirm_and_save(
    edited: dict, source: str, raw_text: str | None, prefix: str
) -> None:
    """人工确认后的入库检查与保存（T04 的「确认结果」）。

    检查顺序：
    1. 驿站、取件码是核心字段，留空不允许保存（草稿保留，提示补全）
    2. 其余字段留空按业务约定记"未提及"（与手动录入同规则）
    3. 组装后的五字段复用 core/models.py 的 validate_result（T03 检查员）
    全程不调用 AI；失败保留草稿，成功后清空本次会话状态。
    """
    if not edited["station"].strip() or not edited["pickup_code"].strip():
        st.error("快递驿站和取件码是必填项，请补全后再确认保存。")
        return

    confirmed = {field: value.strip() or MISSING for field, value in edited.items()}
    try:
        validate_result(confirmed)
    except ResultFormatError as e:
        st.error(f"确认结果不合格：{e}")
        return

    try:
        with get_db() as db:
            pkg = create_package(db=db, source=source, raw_text=raw_text, **confirmed)
    except Exception as e:
        st.error(f"保存失败：{e}")
        return

    st.session_state.pop(f"{prefix}_parsed", None)
    st.session_state.pop(f"{prefix}_source_ref", None)
    clear_edit_fields(prefix)
    flash("success", f"✅ 已人工确认入库：{pkg.station} · {pkg.pickup_code}")
    st.rerun()


# ── 顶部标题与操作提示 ──
st.title("📦 快递取件助手")
pending_flash = st.session_state.pop("_flash", None)
if pending_flash:
    kind, message = pending_flash
    getattr(st, kind)(message)

# ── 读取数据并展示统计 ──
try:
    with get_db() as db:
        all_packages = list_packages(db)  # 全部记录：待取件 + 已取件
        pending = [p for p in all_packages if p.status == STATUS_PENDING]
        completed = [p for p in all_packages if p.status == STATUS_COMPLETED]
except Exception as e:
    # 读取失败必须明说，不能伪装成“暂无记录”（T05 保存第 7 条）
    st.error(f"读取失败：{e}")
    st.stop()

stat_pending, stat_completed = st.columns(2)
stat_pending.metric("待取件", len(pending))
stat_completed.metric("已取件", len(completed))

# ── 缺字段提醒 ──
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
        warnings.append(f"#{pkg.id}（{pkg.station}）缺少：{'、'.join(lacks)}")
if warnings:
    st.warning("以下记录缺少必需字段：\n\n" + "\n".join(f"- {item}" for item in warnings))

# ── 四个录入入口 ──
tab_image, tab_sms, tab_manual, tab_excel = st.tabs(
    ["📸 图片识别", "📋 AI 短信解析", "✍️ 手动填写", "Excel 批量导入"]
)

# 入口一：图片识别（识别预览 → 人工核对修改 → 确认入库；点按钮才调用 AI）
with tab_image:
    with st.form("image_form"):
        uploaded = st.file_uploader(
            "上传取件截图",
            type=["png", "jpg", "jpeg", "gif", "webp"],
        )
        image_submit = st.form_submit_button("识别预览", type="primary")

    if uploaded is not None:
        st.image(uploaded, caption=uploaded.name, width=320)

    # 换了图片：旧识别结果立即作废，避免旧图的字段串进新图
    image_ref = (uploaded.name, uploaded.size) if uploaded is not None else None
    if image_ref != st.session_state.get("image_source_ref"):
        st.session_state.pop("image_parsed", None)
        st.session_state.pop("image_source_ref", None)
        clear_edit_fields("image")

    # 页面上只有这个按钮会请求 AI；修改、确认、取消都不会重新调用模型
    if image_submit:
        if uploaded is None:
            st.error("请先选择一张图片")
        else:
            try:
                with st.spinner("AI 识别中…"):
                    parsed = recognize_image(
                        uploaded.getvalue(),
                        uploaded.type or "image/jpeg",
                    )
                st.session_state["image_parsed"] = parsed
                st.session_state["image_source_ref"] = image_ref
                st.session_state["image_extract_failed"] = False
                clear_edit_fields("image")
                st.rerun()
            except Exception as e:
                # 失败留旧结果仅供查看，禁止确认，直到重新识别成功（T04 第 6 条）
                st.session_state["image_extract_failed"] = True
                st.error(ai_error_message(e, "识别失败，请稍后重试。"))

    img_parsed = st.session_state.get("image_parsed")
    if img_parsed:
        image_blocked = bool(st.session_state.get("image_extract_failed"))
        if image_blocked:
            st.warning("上一次识别没有成功，当前显示的是更早的结果。请重新识别成功后再确认。")

        with st.expander("AI 原始识别结果（留底，只读）"):
            st.caption(f"对应图片：{uploaded.name}")
            render_parsed(img_parsed)

        st.markdown("**请核对并修改以下字段，再点「确认并保存入库」：**")
        edited = render_edit_fields(img_parsed, "image", disabled=image_blocked)

        col_save, col_cancel = st.columns(2)
        if col_save.button("确认并保存入库", type="primary", disabled=image_blocked):
            confirm_and_save(edited, source=SOURCE_IMAGE, raw_text=None, prefix="image")
        if col_cancel.button("取消本次结果"):
            st.session_state.pop("image_parsed", None)
            st.session_state.pop("image_source_ref", None)
            st.session_state.pop("image_extract_failed", None)
            clear_edit_fields("image")
            st.rerun()

# 入口二：AI 短信解析（解析预览 → 人工核对修改 → 确认入库）
with tab_sms:
    sms_text = st.text_area(
        "粘贴快递取件短信",
        height=150,
        placeholder="例如：【菜鸟驿站】您的快递已到达东华路12号菜鸟驿站，取件码：6-3-A18。",
        key="sms_text",
    )

    # 页面上只有这个按钮会请求 AI；修改、确认、取消都不会重新调用模型
    if st.button("解析预览", type="primary", disabled=not sms_text.strip()):
        try:
            with st.spinner("AI 解析中…"):
                parsed = parse_sms(sms_text)
            st.session_state["sms_parsed"] = parsed
            st.session_state["sms_source_ref"] = sms_text  # 结果绑定本次原文
            st.session_state["sms_extract_failed"] = False
            clear_edit_fields("sms")  # 新一次提取覆盖旧草稿
        except Exception as e:
            # 请求失败保留旧草稿仅供查看，禁止确认，直到重新解析成功（T04 第 6 条）
            st.session_state["sms_extract_failed"] = True
            st.error(ai_error_message(e, "解析失败，请稍后重试。"))

    sms_parsed = st.session_state.get("sms_parsed")
    if sms_parsed:
        # 原文改了但没重新解析：旧结果不能冒充新原文的结果（T04 第 6 条）
        text_changed = st.session_state.get("sms_source_ref") != sms_text
        blocked = bool(st.session_state.get("sms_extract_failed"))
        if text_changed:
            st.warning("短信内容已修改，下面这份结果对应的是修改前的原文；请重新点击「解析预览」。")
        elif blocked:
            st.warning("上一次解析没有成功，当前显示的是更早的结果。请重新解析成功后再确认。")

        with st.expander("AI 原始解析结果（留底，只读）"):
            st.caption("对应原文：" + (st.session_state.get("sms_source_ref") or "（未记录）"))
            render_parsed(sms_parsed)

        st.markdown("**请核对并修改以下字段，再点「确认并保存入库」：**")
        edited = render_edit_fields(sms_parsed, "sms", disabled=text_changed or blocked)

        col_save, col_cancel = st.columns(2)
        if col_save.button("确认并保存入库", type="primary", disabled=text_changed or blocked):
            confirm_and_save(
                edited,
                source=SOURCE_AI_SMS,
                raw_text=st.session_state.get("sms_source_ref"),
                prefix="sms",
            )
        if col_cancel.button("取消本次结果"):
            # 清除原文绑定、AI 结果和编辑值；顶部输入框保留，方便直接重试
            st.session_state.pop("sms_parsed", None)
            st.session_state.pop("sms_source_ref", None)
            st.session_state.pop("sms_extract_failed", None)
            clear_edit_fields("sms")
            st.rerun()

# 入口三：手动填写
with tab_manual:
    with st.form("manual_form"):
        col_a, col_b = st.columns(2)
        tracking_number = col_a.text_input("快递编号（可选）", placeholder="SF1023847592")
        station = col_b.text_input("快递驿站 *", placeholder="东华路12号菜鸟驿站")
        pickup_code = col_a.text_input("取件码 *", placeholder="6-3-A18")
        recipient = col_b.text_input("收件人（可选）", placeholder="李华")
        deadline = col_a.text_input("取件时限（可选）", placeholder="3日内")
        manual_submit = st.form_submit_button("保存", type="primary")

    if manual_submit:
        if not station.strip() or not pickup_code.strip():
            st.error("快递驿站和取件码是必填项")
        else:
            try:
                with get_db() as db:
                    pkg = create_package(
                        db=db,
                        tracking_number=tracking_number.strip() or MISSING,
                        station=station.strip(),
                        pickup_code=pickup_code.strip(),
                        recipient=recipient.strip() or MISSING,
                        deadline=deadline.strip() or MISSING,
                        source=SOURCE_MANUAL,
                    )
                flash("success", f"✅ 已保存：{pkg.station} · {pkg.pickup_code}")
                st.rerun()
            except Exception as e:
                st.error(f"保存失败：{e}")

# 入口四：Excel 检查与预览 → 人工确认 → 单事务批量入库
with tab_excel:
    st.markdown("上传已整理好的七列表格；上传和预览不会保存数据，也不会调用 AI。")
    st.caption(
        "表头顺序：tracking_number, station, recipient, pickup_code, "
        "deadline, raw_text, source"
    )
    uploaded_excel = st.file_uploader(
        "上传快递资料 Excel",
        type=["xlsx"],
        key="excel_uploader",
    )

    if uploaded_excel is None:
        st.session_state.pop("excel_source_ref", None)
        st.session_state.pop("excel_import_result", None)
        st.info("请选择 .xlsx 文件。第一行必须是标准表头，所有单元格都应为非空文本。")
    else:
        excel_content = uploaded_excel.getvalue()
        excel_ref = (
            uploaded_excel.name,
            hashlib.sha256(excel_content).hexdigest(),
        )
        if st.session_state.get("excel_source_ref") != excel_ref:
            st.session_state["excel_source_ref"] = excel_ref
            st.session_state.pop("excel_import_result", None)

        try:
            sheet_name, excel_rows = parse_excel_with_sheet(excel_content)
        except ImportValidationError as e:
            st.session_state.pop("excel_import_result", None)
            st.error(
                "Excel 读取失败：\n\n"
                + "\n".join(f"- {error}" for error in e.errors)
            )
        else:
            st.caption(f"工作表：{sheet_name}")
            st.metric("本批资料", len(excel_rows))
            if excel_rows:
                st.dataframe(
                    [
                        {
                            "序号": index,
                            **{FIELDS[name]: row.get(name) for name in FIELDS},
                        }
                        for index, row in enumerate(excel_rows, start=1)
                    ],
                    width="stretch",
                    hide_index=True,
                )
                st.markdown("**展开一条资料可查看完整原文和来源：**")
                for index, row in enumerate(excel_rows, start=1):
                    with st.expander(
                        f"第 {index} 条 · {row.get('station')} · {row.get('pickup_code')}"
                    ):
                        st.markdown("**原始短信：**")
                        st.text(row.get("raw_text") or "（空）")
                        st.markdown("**来源：**")
                        st.text(row.get("source") or "（空）")

            try:
                validate_rows(excel_rows)
            except ImportValidationError as e:
                st.session_state.pop("excel_import_result", None)
                st.error(
                    "本批资料不合格，整批不会入库：\n\n"
                    + "\n".join(f"- {error}" for error in e.errors)
                )
            else:
                st.success(f"本批 {len(excel_rows)} 条资料检查合格，确认后才会写入数据库。")
                import_result = st.session_state.get("excel_import_result")
                if import_result:
                    st.success(
                        f"批量导入完成：新增 {import_result['added']} 条，"
                        f"重复跳过 {import_result['skipped']} 条。"
                    )
                    result_columns = st.columns(4)
                    result_columns[0].metric("新增", import_result["added"])
                    result_columns[1].metric("重复跳过", import_result["skipped"])
                    result_columns[2].metric("导入前总数", import_result["before"])
                    result_columns[3].metric("导入后总数", import_result["after"])

                if st.button("确认批量导入", type="primary", key="excel_import_confirm"):
                    st.session_state.pop("excel_import_result", None)
                    try:
                        # 点击时重新读取和校验当前文件，不能直接使用旧预览结果。
                        _, confirmed_rows = parse_excel_with_sheet(
                            uploaded_excel.getvalue()
                        )
                        validate_rows(confirmed_rows)
                        with get_db() as db:
                            result = import_packages(db, confirmed_rows)
                    except ImportValidationError as e:
                        st.error(
                            "文件重新检查未通过，未写入数据库：\n\n"
                            + "\n".join(f"- {error}" for error in e.errors)
                        )
                    except Exception as e:
                        st.error(f"批量导入失败，本批已回滚：{e}")
                    else:
                        st.session_state["excel_import_result"] = result
                        st.rerun()

# ── 快递资料检索：只读查询，不调用 AI ──
st.divider()
st.subheader("🔎 快递资料检索")
st.caption("关键词查询快递编号、驿站、收件人、取件码和原始短信；驿站条件只查询驿站字段。")
search_keyword = st.text_input(
    "关键词",
    placeholder="如：快递编号、取件码、收件人或短信内容",
    key="search_keyword",
    on_change=clear_package_search,
)
search_station = st.text_input(
    "快递驿站",
    placeholder="如：东华路、校园服务中心；留空不限驿站",
    key="search_station",
    on_change=clear_package_search,
)
search_requested = st.button(
    "搜索快递资料",
    key="package_search_button",
    type="primary",
)

if search_requested:
    st.session_state["package_search_changed"] = False
    for key in ("package_search_results", "package_search_done", "package_search_error"):
        st.session_state.pop(key, None)

    keyword = search_keyword.strip()
    station = search_station.strip()
    if not keyword and not station:
        st.info("请先输入关键词或快递驿站，再搜索。")
    else:
        try:
            with get_db() as db:
                results = search_packages(db, keyword=keyword, station=station)
        except Exception as e:
            st.session_state["package_search_error"] = str(e)
            st.error(f"读取失败：{e}")
        else:
            st.session_state["package_search_results"] = results
            st.session_state["package_search_done"] = True

if st.session_state.get("package_search_changed"):
    st.info("条件已修改，请重新搜索。")

if st.session_state.get("package_search_done"):
    results = st.session_state.get("package_search_results", [])
    st.markdown(f"**候选快递资料：{len(results)} 条**")
    st.caption("以下是候选快递资料，请打开完整字段和原始短信核对，不代表已满足其他取件要求。")
    if not results:
        st.info("没有匹配的快递资料")
    for pkg in results:
        with st.expander(f"#{pkg.id} · {pkg.station} · {pkg.pickup_code}"):
            st.markdown(f"**快递编号：** {pkg.tracking_number}")
            st.markdown(f"**完整驿站：** {pkg.station}")
            st.markdown(f"**取件码：** {pkg.pickup_code}")
            st.caption(
                f"来源：{SOURCE_LABELS.get(pkg.source, pkg.source)}"
                f" ｜ 状态：{STATUS_LABELS.get(pkg.status, pkg.status)}"
            )
            st.table([{"字段": FIELDS[key], "内容": getattr(pkg, key)} for key in FIELDS])
            st.markdown("**原始短信：**")
            st.text(pkg.raw_text or "未记录（手动录入或图片识别没有原文）")
            st.caption(
                "保存时间："
                + (pkg.created_at.strftime("%Y-%m-%d %H:%M") if pkg.created_at else "-")
            )

# ── 原文问答：只有点击“回答”才调用模型 ──
st.divider()
st.subheader("💬 快递资料原文问答")
st.caption("选择一条带原文的已保存资料；回答会附上原文引文，方便核对。")
qa_packages = [
    p for p in all_packages
    if isinstance(p.raw_text, str) and p.raw_text.strip()
]

if not qa_packages:
    st.session_state.pop("qa_result", None)
    st.session_state.pop("qa_error", None)
    st.info("暂无带原文的已保存记录，请先通过短信解析或 Excel 导入资料。")
else:
    qa_by_id = {p.id: p for p in qa_packages}
    if (
        "qa_record_id" in st.session_state
        and st.session_state["qa_record_id"] not in qa_by_id
    ):
        st.session_state.pop("qa_record_id", None)
        clear_qa_result()

    st.selectbox(
        "选择快递资料",
        options=list(qa_by_id),
        format_func=lambda record_id: (
            f"#{record_id} · {qa_by_id[record_id].station}"
            f" · {qa_by_id[record_id].pickup_code}"
            f" · {SOURCE_LABELS.get(qa_by_id[record_id].source, qa_by_id[record_id].source)}"
        ),
        key="qa_record_id",
        on_change=clear_qa_result,
    )
    qa_question = st.text_area(
        "你的问题",
        placeholder="如：取件码是什么？需要在什么时候取件？",
        key="qa_question",
        on_change=clear_qa_result,
    )

    if st.button(
        "回答",
        key="qa_submit",
        type="primary",
        disabled=not qa_question.strip(),
    ):
        st.session_state.pop("qa_result", None)
        st.session_state.pop("qa_error", None)
        st.session_state["qa_inputs_changed"] = False
        try:
            with st.spinner("AI 正在根据原文回答…"):
                st.session_state["qa_result"] = answer_from_document(
                    st.session_state["qa_record_id"], qa_question
                )
        except QAError as e:
            st.session_state["qa_error"] = str(e)
        except Exception:
            st.session_state["qa_error"] = "问答失败，请稍后重试。"

    if st.session_state.get("qa_inputs_changed"):
        st.info("资料或问题已修改，请重新提问。")
    if st.session_state.get("qa_error"):
        st.error(st.session_state["qa_error"])

    qa_result = st.session_state.get("qa_result")
    if qa_result:
        qa_record, qa_answer = qa_result
        st.markdown(f"**回答：** {qa_answer['answer']}")
        st.markdown("**原文引文：**")
        if qa_answer["evidence"]:
            for quote in qa_answer["evidence"]:
                st.text(quote)
        else:
            st.info("没有可支持的原文引文。")
        st.caption(f"不确定性：{qa_answer['uncertainty'] or '未说明'}")
        st.caption(
            f"对应资料：#{qa_record['id']} · {qa_record['station']}"
            f" · 来源：{SOURCE_LABELS.get(qa_record['source'], qa_record['source'])}"
        )
        with st.expander("查看本次回答对应的完整原文"):
            st.text(qa_record["raw_text"])

# ── 待取件列表（按驿站分组） ──
st.subheader("📍 待取件包裹")
if not pending:
    st.info("暂无待取件包裹 🎉")
else:
    groups = group_by_station(pending)
    for station_name, packages in groups.items():
        st.markdown(f"**📍 {station_name}** · 共 {len(packages)} 件")
        for pkg in packages:
            with st.container(border=True):
                info_col, action_col = st.columns([3, 1])

                with info_col:
                    st.markdown(f"**取件码：** `{pkg.pickup_code}`")
                    details = []
                    if pkg.tracking_number != MISSING:
                        details.append(f"编号 {pkg.tracking_number}")
                    if pkg.recipient != MISSING:
                        details.append(f"收件人 {pkg.recipient}")
                    if pkg.deadline != MISSING:
                        details.append(f"时限 {pkg.deadline}")
                    st.caption(" ｜ ".join(details) if details else "无附加信息")
                    st.caption(f"来源：{SOURCE_LABELS.get(pkg.source, pkg.source)}")

                with action_col:
                    if st.button(
                        "已取件",
                        key=f"complete_{pkg.id}",
                        type="primary",
                        use_container_width=True,
                    ):
                        with get_db() as db:
                            complete_package(db, pkg.id)
                        flash("success", f"✅ 已取件：{pkg.pickup_code}")
                        st.rerun()

                    with st.popover("删除"):
                        st.write(f"确定删除「{pkg.pickup_code}」这条记录吗？")
                        if st.button(
                            "确认删除",
                            key=f"delete_{pkg.id}",
                            type="primary",
                        ):
                            with get_db() as db:
                                delete_package(db, pkg.id)
                            flash("success", f"已删除：{pkg.pickup_code}")
                            st.rerun()

# ── 已取件历史 ──
with st.expander(f"📜 已取件历史（{len(completed)}）"):
    if not completed:
        st.caption("暂无记录")
    else:
        st.dataframe(
            [
                {
                    "取件码": p.pickup_code,
                    "驿站": p.station,
                    "收件人": p.recipient,
                    "快递编号": p.tracking_number,
                    "取件时限": p.deadline,
                    "来源": SOURCE_LABELS.get(p.source, p.source),
                    "完成时间": (
                        p.completed_at.strftime("%Y-%m-%d %H:%M")
                        if p.completed_at
                        else "-"
                    ),
                }
                for p in completed
            ],
            width="stretch",
            hide_index=True,
        )

# ── 资料库：全部记录留档（可查看原文，不调用 AI、不修改记录） ──
with st.expander(f"📚 资料库（全部记录 {len(all_packages)} 条）"):
    if not all_packages:
        st.caption("暂无记录")
    else:
        st.dataframe(
            [
                {
                    "编号": p.id,
                    "驿站": p.station,
                    "取件码": p.pickup_code,
                    "状态": STATUS_LABELS.get(p.status, p.status),
                    "来源": SOURCE_LABELS.get(p.source, p.source),
                    "保存时间": (
                        p.created_at.strftime("%Y-%m-%d %H:%M")
                        if p.created_at
                        else "-"
                    ),
                }
                for p in all_packages
            ],
            width="stretch",
            hide_index=True,
        )

        st.markdown("**点开一条记录可查看完整内容：**")
        for p in all_packages:
            with st.expander(
                f"#{p.id} · {p.station} · {p.pickup_code}"
                f" · {STATUS_LABELS.get(p.status, p.status)}"
            ):
                st.table(
                    [{"字段": FIELDS[key], "内容": getattr(p, key)} for key in FIELDS]
                )
                st.markdown("**原始短信：**")
                st.text(p.raw_text or "未记录（手动录入或图片识别没有原文）")
                st.caption(
                    f"来源：{SOURCE_LABELS.get(p.source, p.source)}"
                    f" ｜ 保存时间："
                    f"{p.created_at.strftime('%Y-%m-%d %H:%M') if p.created_at else '-'}"
                    f" ｜ 状态：{STATUS_LABELS.get(p.status, p.status)}"
                )

st.caption(
    "数据源：SQLite"
    f" · 文本模型：{os.environ.get('COURSE_MODEL', '-')}"
    f" · 视觉模型：{os.environ.get('COURSE_VISION_MODEL', '未配置')}"
)
