"""快递取件助手 - Streamlit 网页入口

启动：streamlit run app.py

职责：只负责页面渲染和交互；AI 解析、图片识别、数据库读写全部复用
services.py / database.py / schemas.py，不在这里重复实现业务逻辑。
"""
import os

import streamlit as st

st.set_page_config(page_title="快递取件助手", page_icon="📦", layout="centered")

# services.py 在 import 阶段会校验 .env 并创建 AI 客户端，缺配置会抛 SystemExit。
# 在 Streamlit 里必须接住，否则服务进程会直接退出。
try:
    from database import SessionLocal, init_db
    from services import (
        parse_sms,
        save_from_image,
        create_package,
        list_packages,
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
        SOURCE_MANUAL,
    )
    from core.models import ResultFormatError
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
    """渲染 AI 解析结果，并提示缺失的必需字段。"""
    st.table([{"字段": FIELDS[key], "内容": getattr(parsed, key)} for key in FIELDS])
    lacks = check_missing_fields(parsed)
    if lacks:
        st.warning("缺少必需字段：" + "、".join(lacks) + "，请手动补全")


# ── 顶部标题与操作提示 ──
st.title("📦 快递取件助手")
pending_flash = st.session_state.pop("_flash", None)
if pending_flash:
    kind, message = pending_flash
    getattr(st, kind)(message)

# ── 读取数据并展示统计 ──
with get_db() as db:
    pending = list_packages(db, status=STATUS_PENDING)
    completed = list_packages(db, status=STATUS_COMPLETED)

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

# ── 三个录入入口 ──
tab_image, tab_sms, tab_manual = st.tabs(["📸 图片识别", "📋 AI 短信解析", "✍️ 手动填写"])

# 入口一：图片识别（点按钮才调用 AI，避免上传触发重复请求）
with tab_image:
    with st.form("image_form"):
        uploaded = st.file_uploader(
            "上传取件截图",
            type=["png", "jpg", "jpeg", "gif", "webp"],
        )
        image_submit = st.form_submit_button("识别并入库", type="primary")

    if uploaded is not None:
        st.image(uploaded, caption=uploaded.name, width=320)

    if image_submit:
        if uploaded is None:
            st.error("请先选择一张图片")
        else:
            try:
                with st.spinner("AI 识别中…"):
                    with get_db() as db:
                        pkg, _ = save_from_image(
                            db,
                            uploaded.getvalue(),
                            uploaded.type or "image/jpeg",
                        )
                flash("success", f"✅ 已入库：{pkg.station} · {pkg.pickup_code}")
                st.rerun()
            except Exception as e:
                st.error(ai_error_message(e, "识别失败，请稍后重试。"))

# 入口二：AI 短信解析（先预览，确认后保存）
with tab_sms:
    sms_text = st.text_area(
        "粘贴快递取件短信",
        height=150,
        placeholder="例如：【菜鸟驿站】您的快递已到达东华路12号菜鸟驿站，取件码：6-3-A18。",
        key="sms_text",
    )

    if st.button("解析预览", type="primary", disabled=not sms_text.strip()):
        try:
            with st.spinner("AI 解析中…"):
                parsed = parse_sms(sms_text)
            st.session_state["sms_parsed"] = parsed
            st.session_state["sms_source_text"] = sms_text
        except Exception as e:
            st.session_state.pop("sms_parsed", None)
            st.error(ai_error_message(e, "解析失败，请稍后重试。"))

    parsed = st.session_state.get("sms_parsed")
    if parsed:
        render_parsed(parsed)
        text_changed = st.session_state.get("sms_source_text") != sms_text
        if text_changed:
            st.info("短信内容已修改，请重新点击「解析预览」后再保存。")
        if st.button("保存入库", type="secondary", disabled=text_changed):
            try:
                with get_db() as db:
                    pkg = create_package(
                        db=db,
                        tracking_number=parsed.tracking_number,
                        station=parsed.station,
                        pickup_code=parsed.pickup_code,
                        recipient=parsed.recipient,
                        deadline=parsed.deadline,
                        source=SOURCE_AI_SMS,
                        raw_text=st.session_state.get("sms_source_text"),
                    )
                st.session_state.pop("sms_parsed", None)
                st.session_state.pop("sms_source_text", None)
                flash("success", f"✅ 已入库：{pkg.station} · {pkg.pickup_code}")
                st.rerun()
            except Exception as e:
                st.error(f"保存失败：{e}")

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

st.caption(
    "数据源：SQLite"
    f" · 文本模型：{os.environ.get('COURSE_MODEL', '-')}"
    f" · 视觉模型：{os.environ.get('COURSE_VISION_MODEL', '未配置')}"
)
