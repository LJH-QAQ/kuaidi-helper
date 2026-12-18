"""快递取件助手 - Streamlit 网页入口

启动：streamlit run app.py

职责：只负责页面渲染和交互；AI 解析、图片识别、数据库读写全部复用
services.py / database.py / schemas.py，不在这里重复实现业务逻辑。

T04 流程：AI 解析/识别先出预览并留底原始结果，人工核对修改后
点「确认并保存入库」；修改、确认、取消都不会重新请求 AI，
页面上只有「解析预览 / 识别预览」按钮会调用模型。
"""
import calendar as pycalendar
import hashlib
import logging
import os
import secrets
from datetime import date
from io import BytesIO

import streamlit as st
from PIL import Image, ImageOps

st.set_page_config(page_title="快递取件助手", page_icon="📦", layout="centered")

logger = logging.getLogger(__name__)

# iPhone 默认拍 HEIC，Pillow 原生不支持；装上这个插件后才能读取并转成 JPEG 再送模型。
try:
    import pillow_heif

    pillow_heif.register_heif_opener()
except Exception:  # 未安装或平台不支持时忽略，仍可上传 PNG/JPG
    pass

# services.py 在 import 阶段会校验 .env 并创建 AI 客户端，缺配置会抛 SystemExit。
# 在 Streamlit 里必须接住，否则服务进程会直接退出。
try:
    from database import IS_POSTGRES, SessionLocal, User, init_db
    from services import (
        parse_sms,
        recognize_image,
        create_package,
        import_packages,
        list_packages,
        count_packages,
        build_packages_excel,
        search_packages,
        complete_package,
        update_package,
        delete_package,
        group_by_station,
        check_missing_fields,
        arrival_at,
        pickup_at,
        aging_info,
        format_duration,
        format_local,
        local_now,
        pending_sort_key,
        find_duplicate,
        FIELDS,
        MISSING,
        ModelCallError,
        save_qa_history,
        list_qa_history,
        export_all_packages,
        list_users_with_stats,
        admin_overview,
        delete_user_and_data,
        list_deleted_packages,
        restore_package,
        VersionConflictError,
        package_status_counts,
        list_calendar_records,
        list_qa_candidates,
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
    from core import auth, dialogue, quota
    from core.qa import QAError, answer_from_document, get_job as qa_get_job
    from core.quota import QuotaExceeded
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


def apply_page_style() -> None:
    """PPT 风格的浅色背景板：四角彩色光斑 + 细点阵 + 半透明卡片。

    只改视觉，不动任何业务逻辑；文字仍保持高对比度。
    """
    st.markdown(
        """
        <style>
        .stApp {
            background:
                radial-gradient(circle at 10% 6%, rgba(59, 130, 246, .18), transparent 36%),
                radial-gradient(circle at 92% 10%, rgba(16, 185, 129, .16), transparent 38%),
                radial-gradient(circle at 84% 94%, rgba(249, 115, 22, .14), transparent 40%),
                radial-gradient(circle at 6% 90%, rgba(139, 92, 246, .14), transparent 38%),
                linear-gradient(180deg, #f7fbff 0%, #ffffff 42%, #f7fdfa 100%);
            background-attachment: fixed;
        }
        .stApp::before {
            content: "";
            position: fixed;
            inset: 0;
            background-image: radial-gradient(rgba(15, 23, 42, .055) 1px, transparent 1px);
            background-size: 22px 22px;
            pointer-events: none;
            z-index: 0;
        }
        [data-testid="stHeader"] { background: transparent; }
        .block-container {
            max-width: 1080px;
            padding-top: 1.4rem;
            padding-bottom: 3rem;
            position: relative;
            z-index: 1;
        }
        .hero {
            position: relative;
            overflow: hidden;
            color: #fff;
            border-radius: 20px;
            padding: 22px 28px;
            margin: 4px 0 18px;
            background: linear-gradient(120deg, rgba(37, 99, 235, .96), rgba(14, 165, 233, .92) 45%, rgba(16, 185, 129, .92));
            box-shadow: 0 18px 40px rgba(37, 99, 235, .18);
        }
        .hero::after {
            content: "📦";
            position: absolute;
            right: 26px;
            top: 50%;
            transform: translateY(-50%) rotate(-8deg);
            font-size: 64px;
            opacity: .22;
        }
        .hero h2 { margin: 0; font-size: 1.6rem; color: #fff; }
        .hero p { margin: 6px 0 0; color: rgba(255, 255, 255, .9); font-size: .88rem; line-height: 1.5; }
        [data-testid="stVerticalBlockBorderWrapper"] {
            background: rgba(255, 255, 255, .8);
            border: 1px solid rgba(37, 99, 235, .14);
            border-radius: 16px;
            box-shadow: 0 10px 26px rgba(15, 23, 42, .06);
            backdrop-filter: blur(8px);
        }
        .stButton > button[kind="primary"] { border-radius: 10px; }
        [data-baseweb="tab-list"] button { color: #475569; }
        [data-baseweb="tab-list"] button[aria-selected="true"] { color: #2563eb; }
        .cal-grid {
            display: grid;
            grid-template-columns: repeat(7, 1fr);
            gap: 6px;
        }
        .cal-head {
            text-align: center;
            font-size: .78rem;
            color: #64748b;
            padding: 2px 0;
        }
        .cal-cell {
            min-height: 64px;
            border: 1px solid rgba(37, 99, 235, .14);
            border-radius: 10px;
            padding: 6px 8px;
            background: rgba(255, 255, 255, .85);
        }
        .cal-cell.empty {
            border: none;
            background: transparent;
        }
        .cal-cell.stale {
            border-color: rgba(220, 38, 38, .55);
            background: rgba(254, 242, 242, .92);
        }
        .cal-day { font-weight: 600; font-size: .82rem; color: #0f172a; }
        .cal-line { margin-top: 2px; font-size: .72rem; color: #2563eb; }
        .cal-stale { margin-top: 2px; font-size: .72rem; color: #dc2626; }
        @media (max-width: 640px) {
            .block-container {
                padding-left: .7rem;
                padding-right: .7rem;
                padding-top: .9rem;
            }
            .hero { padding: 16px 18px; border-radius: 16px; }
            .hero h2 { font-size: 1.25rem; }
            .hero::after { font-size: 44px; right: 14px; }
            [data-testid="stHorizontalBlock"] { flex-wrap: wrap; }
            [data-testid="stHorizontalBlock"] > div {
                min-width: 100% !important;
                flex: 1 1 100% !important;
            }
            .cal-cell { min-height: 46px; padding: 4px 5px; border-radius: 8px; }
            .cal-day { font-size: .74rem; }
            .cal-line, .cal-stale { font-size: .64rem; }
            .cal-head { font-size: .68rem; }
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


apply_page_style()

SOURCE_LABELS = {
    "image": "📸 图片识别",
    "ai_sms": "🤖 AI 解析",
    "manual": "✍️ 手动录入",
    "excel": "Excel 批量导入",
}

# 手机原图动辄十几 MB（尤其是 iPhone HEIC），先本地压缩再送模型，避免请求过大和费用失控
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_EDGE = 1600


def prepare_image(raw: bytes) -> bytes | None:
    """把上传的图片转成适合视觉模型的 JPEG：纠正方向、限制边长、压缩体积。

    支持 iPhone 的 HEIC/HEIF（依赖 pillow-heif 插件）。
    处理失败（文件损坏、格式不支持）返回 None，由调用方提示重试。
    """
    try:
        with Image.open(BytesIO(raw)) as img:
            img = ImageOps.exif_transpose(img)
            if img.mode != "RGB":
                img = img.convert("RGB")
            img.thumbnail((MAX_IMAGE_EDGE, MAX_IMAGE_EDGE))
            buffer = BytesIO()
            img.save(buffer, format="JPEG", quality=85, optimize=True)
        return buffer.getvalue()
    except Exception:
        return None


# 历史资料每页条数
HISTORY_PAGE_SIZE = 20

STATUS_LABELS = {
    STATUS_PENDING: "待取件",
    STATUS_COMPLETED: "已取件",
}

ACCOUNT_STATUS_LABELS = {
    "pending": "待审核",
    "active": "正常",
    "disabled": "已停用",
    "rejected": "已拒绝",
}


def get_db():
    """每次脚本执行新建一个 Session，用完自动关闭。"""
    return SessionLocal()


# ═══════════════════════════════════════════════════════════════
# 登录门禁：未登录时只渲染登录/注册，不读取任何包裹数据
# ═══════════════════════════════════════════════════════════════
try:
    import extra_streamlit_components as stx
except Exception:  # 组件缺失时退化为“仅当前会话有效”的登录
    stx = None

SESSION_COOKIE = "kdzs_session"
SESSION_DAYS = 7
COOKIE_MANAGER = stx.CookieManager(key="kdzs_cookie_manager") if stx else None


@st.cache_resource(show_spinner=False)
def auth_secret() -> str:
    """令牌签名密钥：优先用 APP_SECRET_KEY，否则每个进程随机生成。"""
    return os.environ.get("APP_SECRET_KEY", "").strip() or secrets.token_urlsafe(48)


def delete_session_cookie() -> None:
    """删除登录 Cookie；组件在 Cookie 已不存在时会抛 KeyError，这里忽略。"""
    if COOKIE_MANAGER is None:
        return
    try:
        COOKIE_MANAGER.delete(SESSION_COOKIE)
    except KeyError:
        pass


def resolve_user():
    """先看会话，再尝试用 Cookie 恢复登录态；返回 User 或 None。"""
    # 主动退出后，浏览器端删除 Cookie 是异步的，紧接着的重跑可能还能读到旧 Cookie。
    # 用会话标记拦住这次恢复，避免刚退出就被旧 Cookie 自动登回去。
    if st.session_state.get("auth_logged_out"):
        delete_session_cookie()
        return None

    user_id = st.session_state.get("auth_user_id")
    if user_id is None and COOKIE_MANAGER is not None:
        token = COOKIE_MANAGER.get(SESSION_COOKIE)
        if token:
            user_id = auth.read_token(token, auth_secret())
            if user_id:
                st.session_state["auth_user_id"] = user_id
            else:
                delete_session_cookie()
    if not user_id:
        return None
    with get_db() as db:
        return db.get(User, user_id)


def sign_in(user) -> None:
    """登录成功：写会话和 Cookie，然后整页重跑。"""
    st.session_state.pop("auth_logged_out", None)
    st.session_state["auth_user_id"] = user.id
    if COOKIE_MANAGER is not None:
        COOKIE_MANAGER.set(
            SESSION_COOKIE,
            auth.issue_token(user.id, auth_secret()),
            max_age=SESSION_DAYS * 24 * 3600,
        )
    st.rerun()


def render_auth_page() -> None:
    """登录 / 注册两页签；注册首个账号不需要邀请码。"""
    st.markdown(
        """
        <div class="hero">
          <h2>📦 快递取件助手</h2>
          <p>登录后每个人只能看到自己录入的包裹和问答记录。</p>
        </div>
        """,
        unsafe_allow_html=True,
    )

    tab_login, tab_register = st.tabs(["登录", "注册"])

    with tab_login:
        st.caption(
            "没有账号？点上方「注册」页签；第一次使用不需要邀请码。"
            "忘记密码请联系管理员重置。"
        )
        with st.form("login_form"):
            username = st.text_input("用户名")
            password = st.text_input("密码", type="password")
            submitted = st.form_submit_button(
                "登录", type="primary", use_container_width=True
            )
        if submitted:
            if not username.strip() or not password:
                st.error("请填写用户名和密码")
            else:
                with get_db() as db:
                    locked = auth.login_lock_seconds(db, username)
                if locked > 0:
                    minutes = max(1, (locked + 59) // 60)
                    st.error(
                        f"尝试次数过多，账号已临时锁定，请在 {minutes} 分钟后再试。"
                    )
                else:
                    with get_db() as db:
                        user = auth.authenticate(db, username, password)
                        if user is None:
                            auth.register_login_failure(db, username)
                    if user is None:
                        st.error("用户名或密码错误")
                    elif user.status == "pending":
                        st.warning("账号正在等待管理员审核，审核通过后即可登录。")
                    elif user.status == "rejected":
                        st.error("注册申请未通过，请联系管理员。")
                    elif user.status == "disabled":
                        st.error("账号已停用，请联系管理员。")
                    else:
                        with get_db() as db:
                            auth.clear_login_failures(db, username)
                        sign_in(user)

    with tab_register:
        st.caption(
            "第一次使用不需要邀请码：第一个注册的账号自动成为管理员。"
            "其他同学凭班级邀请码注册，注册后即可直接使用。"
        )
        if not auth.allowed_invite_codes():
            st.warning("当前未配置邀请码：只有第一个注册的账号可以直接创建（管理员）。")
        with st.form("register_form"):
            invite = st.text_input(
                "邀请码",
                placeholder="管理员提供的邀请码",
                help="请填写管理员提供的邀请码",
            )
            new_username = st.text_input("用户名")
            new_password = st.text_input("密码", type="password")
            repeat_password = st.text_input("确认密码", type="password")
            submitted = st.form_submit_button(
                "注册", type="primary", use_container_width=True
            )
        if submitted:
            if new_password != repeat_password:
                st.error("两次输入的密码不一致")
            else:
                with get_db() as db:
                    user, problem = auth.register_user(
                        db,
                        new_username,
                        new_password,
                        invite,
                        "",
                        "",
                    )
                if problem:
                    st.error(problem)
                else:
                    sign_in(user)


current_user = resolve_user()
if current_user is None:
    render_auth_page()
    st.stop()


def uid() -> int:
    """当前登录用户 id；页面里所有业务查询都要带上它。"""
    return int(st.session_state["auth_user_id"])


with st.sidebar:
    st.caption("当前账号")
    st.markdown(f"**{current_user.username}**")
    st.caption("管理员" if current_user.role == "admin" else "普通用户")
    st.caption(
        "数据存储：" + ("云端 Postgres" if IS_POSTGRES else "本地 SQLite（重启/换机不保留）")
    )
    quota_slot = st.sidebar.empty()


    def refresh_quota_display() -> None:
        """识别/解析后原地刷新剩余次数，不触发整页重跑。"""
        with get_db() as _db:
            left = quota.remaining(_db, current_user.id)
        quota_slot.caption(f"今日 AI 剩余：{left} / {quota.daily_limit()} 次")

    refresh_quota_display()

    with st.expander("修改密码"):
        with st.form("change_password_form"):
            old_password = st.text_input("旧密码", type="password")
            new_password = st.text_input("新密码（至少 6 位）", type="password")
            confirm_password = st.text_input("确认新密码", type="password")
            change_submit = st.form_submit_button("修改密码", use_container_width=True)
        if change_submit:
            if not old_password or not new_password:
                st.error("请填写旧密码和新密码")
            elif new_password != confirm_password:
                st.error("两次输入的新密码不一致")
            else:
                with get_db() as _db:
                    problem = auth.change_password(
                        _db, current_user.id, old_password, new_password
                    )
                if problem:
                    st.error(problem)
                else:
                    st.success("密码已修改，下次登录请用新密码。")
    if st.button("退出登录", use_container_width=True):
        st.session_state["auth_logged_out"] = True
        st.session_state.pop("auth_user_id", None)
        delete_session_cookie()
        st.rerun()


def flash(kind: str, message: str) -> None:
    """暂存提示，配合 st.rerun() 在下一轮页面显示。"""
    st.session_state["_flash"] = (kind, message)


def ai_error_message(error: Exception, fallback: str) -> str:
    """把 AI 相关异常翻译成用户能看懂的提示，不展示异常原文。"""
    if isinstance(error, ResultFormatError):
        return "返回格式不合格：AI 没有按约定返回 5 个字段，请重试或改用手动录入。"
    if isinstance(error, ModelCallError):
        cause = getattr(error, "__cause__", None)
        if cause is not None and "Timeout" in type(cause).__name__:
            return "AI 响应超时：图片或内容可能较大，请压缩图片或缩短文字后重试。"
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
            "快递编号（运单号）",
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
    dialogue.invalidate_search(st.session_state)
    if had_search_state:
        st.session_state["package_search_changed"] = True


def clear_qa_result() -> None:
    """问答输入变化后作废旧回答，改回旧值也不会自动恢复。"""
    st.session_state.pop("qa_result", None)
    st.session_state.pop("qa_error", None)
    st.session_state["qa_inputs_changed"] = True


def on_record_change() -> None:
    """换了一份资料：旧答案、旧包裹线索和短历史都不能留给新资料。"""
    dialogue.on_record_change(st.session_state)


def on_scope_change() -> None:
    """切换谈论范围时先清掉上一份展示答案，避免串台。"""
    dialogue.clear_answer(st.session_state)
    dialogue.clear_pending(st.session_state)
    st.session_state.pop(dialogue.NOTICE_KEY, None)


def run_dialogue_action(action: dict, qa_by_id: dict) -> None:
    """处理上一轮按钮提交的动作。

    这些动作必须在问答控件实例化之前执行，否则程序状态改了，
    选择框却还停在旧资料上，页面和程序就会各指一份。
    """
    ss = st.session_state
    kind = action.get("kind")

    if kind == "new_topic":
        dialogue.reset_topic(ss)
        dialogue.set_notice(ss, "已开启新话题，请先搜索快递资料。")
        return

    if kind == "clarify_list":
        result = dialogue.choose_clarification(ss, "list")
        if result == "ok":
            record = qa_by_id.get(ss.get(dialogue.RECORD_KEY))
            if record is not None:
                dialogue.set_notice(
                    ss,
                    "已切换到本次搜索的第 2 份资料："
                    f"#{record.id} · {record.station} · {record.pickup_code}",
                )
        elif result == "missing":
            dialogue.set_notice(ss, "本次搜索结果没有第二份资料。")
        else:
            dialogue.set_notice(ss, "上次搜索的候选列表已失效，请重新搜索后再试。")
        return

    if kind == "clarify_package":
        dialogue.choose_clarification(ss, "package")
        return

    if kind != "submit":
        return

    question = action.get("question", "")
    scope_now = action.get("scope", dialogue.SCOPE_RECORD)
    pending = dialogue.pending(ss)
    ss["qa_inputs_changed"] = False

    if pending == dialogue.PENDING_PACKAGE:
        record = qa_by_id.get(ss.get(dialogue.RECORD_KEY))
        raw_text = ""
        if record is not None:
            document = qa_get_job(record.id, uid())
            raw_text = document["raw_text"] if document else ""
        if dialogue.submit_package_clue(ss, question, raw_text):
            dialogue.set_notice(ss, f"已记下当前包裹线索：{dialogue.package_hint(ss)}")
        else:
            ss[dialogue.ERROR_KEY] = (
                "当前原文里没有找到这个取件码或快递编号，请核对后重新输入。"
            )
        return

    if pending == dialogue.PENDING_SCOPE:
        if "包裹" in question:
            dialogue.choose_clarification(ss, "package")
        elif "资料" in question or "搜索" in question:
            run_dialogue_action({"kind": "clarify_list"}, qa_by_id)
        else:
            dialogue.set_notice(
                ss,
                "请说明你指的是搜索结果里的第二份资料，还是这份资料里的第二个包裹。",
            )
        return

    if scope_now == dialogue.SCOPE_LIST:
        if dialogue.is_second_request(question):
            run_dialogue_action({"kind": "clarify_list"}, qa_by_id)
        else:
            dialogue.set_notice(
                ss,
                "当前谈论的是候选资料列表。请先说“第二个呢？”，或选择一份资料后再提问。",
            )
        return

    record_id = ss.get(dialogue.RECORD_KEY)
    if record_id not in qa_by_id:
        dialogue.set_notice(ss, "请先选择一份快递资料，再提问。")
        return

    if dialogue.is_second_request(question):
        dialogue.clear_answer(ss)
        ss[dialogue.PENDING_KEY] = dialogue.PENDING_SCOPE
        dialogue.set_notice(
            ss, "你指的是搜索结果里的第二份资料，还是这份资料里的第二个包裹？"
        )
        return

    ss.pop(dialogue.ERROR_KEY, None)
    ss.pop(dialogue.RESULT_KEY, None)
    try:
        with st.spinner("AI 正在根据原文回答…"):
            result = answer_from_document(
                record_id,
                question,
                uid(),
                history=dialogue.history(ss),
                package_hint=dialogue.package_hint(ss),
            )
    except QAError as exc:
        ss[dialogue.ERROR_KEY] = str(exc)
    except Exception:
        ss[dialogue.ERROR_KEY] = "问答失败，请稍后重试。"
    else:
        ss[dialogue.RESULT_KEY] = result
        if dialogue.record_success(ss, question, result[1]):
            try:
                with get_db() as db:
                    save_qa_history(
                        db,
                        uid(),
                        record_id,
                        question,
                        result[1],
                        package_hint=dialogue.package_hint(ss),
                    )
            except Exception:
                dialogue.set_notice(ss, "本轮回答已生成，但问答记录留档失败。")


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

    # 图片没有可保存的原始文本，存一份标注过的识别结果，供搜索和问答追溯
    if source == SOURCE_IMAGE and not raw_text:
        raw_text = "【图片识别结果，非截图原文】\n" + "\n".join(
            f"{FIELDS[key]}：{confirmed[key]}" for key in FIELDS
        )

    try:
        with get_db() as db:
            duplicate = find_duplicate(
                db, uid(), confirmed["tracking_number"], confirmed["pickup_code"]
            )
            if duplicate is not None:
                st.warning(
                    f"已存在相同记录 #{duplicate.id}："
                    f"{duplicate.station} · {duplicate.pickup_code}"
                    f"（{format_local(arrival_at(duplicate))} 入库，"
                    f"{STATUS_LABELS.get(duplicate.status, duplicate.status)}），"
                    "本次未保存。"
                )
                return
            pkg = create_package(
                db=db, user_id=uid(), source=source, raw_text=raw_text, **confirmed
            )
    except Exception:
        logger.exception("保存包裹失败")
        st.error("保存失败，请稍后重试。")
        return

    st.session_state.pop(f"{prefix}_parsed", None)
    st.session_state.pop(f"{prefix}_source_ref", None)
    clear_edit_fields(prefix)
    flash("success", f"✅ 已人工确认入库：{pkg.station} · {pkg.pickup_code}")
    st.rerun()


def calendar_counts(packages) -> tuple[dict, dict]:
    """按本地日期汇总入库与取件数量，供日历格子使用。"""
    arrivals: dict = {}
    pickups: dict = {}
    for pkg in packages:
        arrived = arrival_at(pkg)
        if arrived is not None:
            arrivals[arrived.date()] = arrivals.get(arrived.date(), 0) + 1
        picked = pickup_at(pkg)
        if picked is not None:
            pickups[picked.date()] = pickups.get(picked.date(), 0) + 1
    return arrivals, pickups


def render_record_detail(pkg, *, askable: bool = False) -> None:
    """统一的资料详情：五字段、来源时间与原文，搜索和历史共用。"""
    st.markdown(f"**快递编号：** {pkg.tracking_number}")
    st.markdown(f"**完整驿站：** {pkg.station}")
    st.markdown(f"**取件码：** {pkg.pickup_code}")
    st.caption(
        f"来源：{SOURCE_LABELS.get(pkg.source, pkg.source)}"
        f" ｜ 状态：{STATUS_LABELS.get(pkg.status, pkg.status)}"
        f" ｜ 入库时间：{format_local(arrival_at(pkg))}"
        f" ｜ 取件时间：{format_local(pickup_at(pkg))}"
    )
    st.table([{"字段": FIELDS[key], "内容": getattr(pkg, key)} for key in FIELDS])
    st.markdown("**查看原文：**")
    st.text(pkg.raw_text or "未记录（手动录入或图片识别没有原文）")
    if not askable:
        return
    if isinstance(pkg.raw_text, str) and pkg.raw_text.strip():
        if st.session_state.get(dialogue.RECORD_KEY) == pkg.id:
            st.caption("✅ 当前提问资料")
        elif st.button(
            "用这份资料提问",
            key=f"ask_record_{pkg.id}",
            use_container_width=True,
        ):
            st.session_state[dialogue.RECORD_KEY] = pkg.id
            on_record_change()
            st.rerun()
    else:
        st.caption("这条资料没有原文，暂不能提问。")


def render_extraction_review(
    parsed,
    *,
    prefix: str,
    source: str,
    raw_text: str | None,
    blocked: bool,
    warning: str,
    source_caption: str,
    result_title: str,
) -> None:
    """图片和短信共用的人工校对、确认与取消区。"""
    if warning:
        st.warning(warning)
    with st.expander(result_title):
        st.caption(source_caption)
        render_parsed(parsed)
    st.markdown("**请核对并修改以下字段，再点「确认并保存入库」：**")
    edited = render_edit_fields(parsed, prefix, disabled=blocked)

    col_save, col_cancel = st.columns(2)
    if col_save.button(
        "确认并保存入库",
        type="primary",
        disabled=blocked,
        key=f"{prefix}_confirm_save",
    ):
        confirm_and_save(edited, source=source, raw_text=raw_text, prefix=prefix)
    if col_cancel.button("取消本次结果", key=f"{prefix}_cancel_result"):
        st.session_state.pop(f"{prefix}_parsed", None)
        st.session_state.pop(f"{prefix}_source_ref", None)
        st.session_state.pop(f"{prefix}_extract_failed", None)
        clear_edit_fields(prefix)
        st.rerun()


# ── 顶部标题横幅与视图切换 ──
st.markdown(
    """
    <div class="hero">
      <h2>📦 快递取件助手</h2>
      <p>上排切换「取件视图 / 日历与统计 / 资料管理视图」：取件视图先看待取包裹、再搜原文；
      日历视图看入库与取件分布；资料管理视图负责录入和导入。切换只改变显示，搜索条件和问答都会保留。</p>
    </div>
    """,
    unsafe_allow_html=True,
)

pending_flash = st.session_state.pop("_flash", None)
if pending_flash:
    kind, message = pending_flash
    getattr(st, kind)(message)

# ── 读取数据并展示统计（两个视图共用同一份数据） ──
try:
    with get_db() as db:
        counts = package_status_counts(db, uid())
        pending = list_packages(db, uid(), status=STATUS_PENDING)
        calendar_records = list_calendar_records(db, uid())
        qa_packages = list_qa_candidates(db, uid())
except Exception:
    # 读取失败必须明说，不能伪装成“暂无记录”（T05 保存第 7 条）
    logger.exception("读取包裹列表失败")
    st.error("读取失败，请刷新页面后重试。")
    st.stop()

st.markdown(
    f"**待取件 {counts['pending']} 件 · 已取件 {counts['completed']} 件"
    f" · 共 {counts['total']} 件**"
)


tab_labels = ["📦 取件视图", "📅 日历与统计", "🗂 资料管理视图"]
is_admin = current_user.role == "admin"
if is_admin:
    tab_labels.append("🛠 管理员")
page_tabs = st.tabs(tab_labels)
tab_pickup, tab_calendar, tab_manage = page_tabs[:3]
tab_admin = page_tabs[3] if is_admin else None

with tab_pickup:
    # ── 取件视图：先看到待取件包裹，再搜索和核对原文 ──
    st.subheader("📦 待取件包裹")
    st.caption("取件码用大号字标出；核对无误后点「已取件」，删除放在次要位置。")
    if not pending:
        st.info("暂无待取件包裹 🎉")
    else:
        pending_sorted = sorted(pending, key=pending_sort_key)
        stale_count = sum(1 for pkg in pending_sorted if aging_info(pkg)[1])
        if stale_count:
            st.warning(f"有 {stale_count} 件包裹已滞留超过 24 小时，已排在最前面。")
        groups = group_by_station(pending_sorted)
        for station_name, packages in groups.items():
            open_key = f"station_open_{station_name}"
            st.session_state.setdefault(open_key, True)
            head_col, toggle_col = st.columns([5, 1], vertical_alignment="center")
            head_col.markdown(f"**📍 {station_name}** · 共 {len(packages)} 件")
            if toggle_col.button(
                "收起" if st.session_state[open_key] else "展开",
                key=f"toggle_{station_name}",
            ):
                st.session_state[open_key] = not st.session_state[open_key]
                st.rerun()

            if st.session_state[open_key]:
                for pkg in packages:
                    with st.container(border=True):
                        info_col, action_col = st.columns([3, 1], vertical_alignment="center")

                        with info_col:
                            st.markdown(f"### 取件码 `{pkg.pickup_code}`")
                            arrived = arrival_at(pkg)
                            elapsed, stale = aging_info(pkg)
                            if arrived is not None:
                                aging_text = f"入库 {arrived:%m-%d %H:%M}"
                                if elapsed is not None:
                                    aging_text += f" · 已滞留 {format_duration(elapsed)}"
                                if stale:
                                    st.markdown(f":red[{aging_text}]")
                                else:
                                    st.caption(aging_text)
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
                                    complete_package(db, uid(), pkg.id)
                                flash("success", f"✅ 已取件：{pkg.pickup_code}")
                                st.rerun()

                            with st.popover("编辑", use_container_width=True):
                                with st.form(f"edit_form_{pkg.id}"):
                                    edit_tracking = st.text_input(
                                        "快递编号（运单号）",
                                        pkg.tracking_number,
                                        key=f"edit_tracking_{pkg.id}",
                                    )
                                    edit_station = st.text_input(
                                        "驿站",
                                        pkg.station,
                                        key=f"edit_station_{pkg.id}",
                                    )
                                    edit_recipient = st.text_input(
                                        "收件人",
                                        pkg.recipient,
                                        key=f"edit_recipient_{pkg.id}",
                                    )
                                    edit_pickup = st.text_input(
                                        "取件码",
                                        pkg.pickup_code,
                                        key=f"edit_pickup_{pkg.id}",
                                    )
                                    edit_deadline = st.text_input(
                                        "取件时限",
                                        pkg.deadline,
                                        key=f"edit_deadline_{pkg.id}",
                                    )
                                    submitted = st.form_submit_button(
                                        "保存修改",
                                        type="primary",
                                        use_container_width=True,
                                    )
                                if submitted:
                                    updated = {
                                        "tracking_number": edit_tracking.strip() or MISSING,
                                        "station": edit_station.strip() or MISSING,
                                        "recipient": edit_recipient.strip() or MISSING,
                                        "pickup_code": edit_pickup.strip() or MISSING,
                                        "deadline": edit_deadline.strip() or MISSING,
                                    }
                                    if (
                                        updated["station"] == MISSING
                                        or updated["pickup_code"] == MISSING
                                    ):
                                        st.error("快递驿站和取件码是必填项，请补全后再保存。")
                                    else:
                                        try:
                                            validate_result(updated)
                                        except ResultFormatError as exc:
                                            st.error(f"修改结果不合格：{exc}")
                                        else:
                                            with get_db() as db:
                                                duplicate = find_duplicate(
                                                    db,
                                                    uid(),
                                                    updated["tracking_number"],
                                                    updated["pickup_code"],
                                                    exclude_id=pkg.id,
                                                )
                                                if duplicate is not None:
                                                    st.warning(
                                                        f"已存在相同记录 #{duplicate.id}："
                                                        f"{duplicate.station} · "
                                                        f"{duplicate.pickup_code}，未保存修改。"
                                                    )
                                                else:
                                                    try:
                                                        update_package(
                                                            db,
                                                            uid(),
                                                            pkg.id,
                                                            expected_version=pkg.version,
                                                            **updated,
                                                        )
                                                    except VersionConflictError:
                                                        st.warning(
                                                            "这条记录刚刚被其他人修改过，"
                                                            "请刷新页面查看最新内容后再改。"
                                                        )
                                                    else:
                                                        flash(
                                                            "success",
                                                            f"已更新：{updated['pickup_code']}",
                                                        )
                                                        st.rerun()

                            with st.popover("删除"):
                                st.write(f"确定删除「{pkg.pickup_code}」这条记录吗？")
                                if st.button(
                                    "确认删除",
                                    key=f"delete_{pkg.id}",
                                    type="primary",
                                ):
                                    with get_db() as db:
                                        delete_package(db, uid(), pkg.id)
                                    flash("success", f"已删除：{pkg.pickup_code}")
                                    st.rerun()

    # ── 搜索与原文问答：搜索条件、候选结果、所选资料和提问放在同一区 ──
    st.divider()
    st.subheader("🔎 搜索与原文问答")
    st.caption("关键词查询快递编号、驿站、收件人、取件码和原始短信；驿站条件只查询驿站字段。")

    col_keyword, col_station, col_search = st.columns(
        [2, 2, 1], vertical_alignment="bottom"
    )
    search_keyword = col_keyword.text_input(
        "关键词",
        placeholder="如：快递编号、取件码、收件人或短信内容",
        key="search_keyword",
        on_change=clear_package_search,
    )
    search_station = col_station.text_input(
        "快递驿站",
        placeholder="如：东华路、校园服务中心；留空不限驿站",
        key="search_station",
        on_change=clear_package_search,
    )
    search_requested = col_search.button(
        "搜索资料",
        key="package_search_button",
        type="primary",
        use_container_width=True,
    )

    if search_requested:
        st.session_state["package_search_changed"] = False
        for key in ("package_search_results", "package_search_done", "package_search_error"):
            st.session_state.pop(key, None)
        dialogue.invalidate_search(st.session_state)

        keyword = search_keyword.strip()
        station = search_station.strip()
        if not keyword and not station:
            st.info("请先输入关键词或快递驿站，再搜索。")
        else:
            try:
                with get_db() as db:
                    results = search_packages(
                        db, uid(), keyword=keyword, station=station
                    )
            except Exception:
                logger.exception("搜索包裹失败")
                st.session_state["package_search_error"] = "读取失败"
                st.error("读取失败，请稍后重试。")
            else:
                st.session_state["package_search_results"] = results
                st.session_state["package_search_done"] = True
                dialogue.remember_search(st.session_state, results)

    if st.session_state.get("package_search_changed"):
        st.info("条件已修改，请重新搜索。")

    if st.session_state.get("package_search_done"):
        results = st.session_state.get("package_search_results", [])
        st.markdown(f"**候选资料：{len(results)} 条**")
        st.caption("同一列从同一条左边线开始，方便逐行核对；点开一条可查看完整字段和原文。")
        if not results:
            st.info("没有匹配的快递资料。可以缩短关键词，或清空驿站条件后再搜索。")
        else:
            st.dataframe(
                [
                    {
                        "序号": index,
                        "取件码": pkg.pickup_code,
                        "驿站": pkg.station,
                        "收件人": pkg.recipient,
                        "快递编号": pkg.tracking_number,
                        "来源": SOURCE_LABELS.get(pkg.source, pkg.source),
                    }
                    for index, pkg in enumerate(results, start=1)
                ],
                width="stretch",
                hide_index=True,
            )
            for pkg in results:
                with st.expander(f"#{pkg.id} · {pkg.station} · {pkg.pickup_code}"):
                    render_record_detail(pkg, askable=True)

    # ── 原文问答：只有点击“回答”才调用模型；T09 增加连续追问上下文 ──
    st.markdown("**💬 接着问这份资料**")
    st.caption(
        "在上方候选里点「用这份资料提问」；回答会附上原文引文，方便核对。"
        "范围切换、连续追问和开启新话题收在「更多对话设置」里。"
    )

    if not qa_packages:
        st.session_state.pop(dialogue.RECORD_KEY, None)
        dialogue.clear_answer(st.session_state)
        dialogue.clear_history(st.session_state)
        dialogue.clear_pending(st.session_state)
        st.info("暂无带原文的已保存记录，请先通过短信解析或 Excel 导入资料。")
    else:
        qa_by_id = {p.id: p for p in qa_packages}

        # 选中的资料已不存在（例如被删除）：先清理，避免控件和状态各指一份
        if st.session_state.get(dialogue.RECORD_KEY) not in qa_by_id:
            st.session_state.pop(dialogue.RECORD_KEY, None)
            dialogue.clear_answer(st.session_state)
            dialogue.clear_history(st.session_state)
            dialogue.clear_pending(st.session_state)
            st.session_state.pop(dialogue.HINT_KEY, None)

        # 上一轮按钮留下的动作必须在控件实例化前处理，
        # 这样“第二个呢？”才能真正改写当前资料，而不是让控件和程序状态各指一份。
        pending_action = st.session_state.pop(dialogue.ACTION_KEY, None)
        if pending_action:
            run_dialogue_action(pending_action, qa_by_id)

        notice = st.session_state.pop(dialogue.NOTICE_KEY, None)
        if notice:
            st.info(notice)

        if dialogue.needs_search(st.session_state):
            st.info("请先搜索快递资料，再选择一条记录提问。")
        else:
            list_ready = dialogue.candidates_ready(st.session_state)
            scope_options = [dialogue.SCOPE_RECORD]
            if list_ready:
                scope_options.append(dialogue.SCOPE_LIST)
            if (
                st.session_state.get(dialogue.SCOPE_KEY) == dialogue.SCOPE_LIST
                and not list_ready
            ):
                st.session_state[dialogue.SCOPE_KEY] = dialogue.SCOPE_RECORD

            current = qa_by_id.get(st.session_state.get(dialogue.RECORD_KEY))
            if current is not None:
                st.caption(
                    f"当前谈论：#{current.id} · {current.station}"
                    f" · 取件码 {current.pickup_code}"
                )

            current_pending = dialogue.pending(st.session_state)

            with st.popover("⚙️ 更多对话设置"):
                st.caption("默认只对当前资料提问；范围切换、澄清和开启新话题都在这里。")
                st.radio(
                    "谈论范围",
                    scope_options,
                    key=dialogue.SCOPE_KEY,
                    horizontal=True,
                    on_change=on_scope_change,
                )

                if dialogue.scope(st.session_state) == dialogue.SCOPE_LIST:
                    items = dialogue.candidates(st.session_state)
                    st.caption("本次候选资料（按页面显示顺序，第 2 项不一定是数据库 id=2）：")
                    st.caption(
                        " → ".join(
                            f"{index}. {item['label']}"
                            for index, item in enumerate(items, start=1)
                        )
                    )
                elif current is None:
                    st.info("还没有选中资料：请在上方候选结果里点「用这份资料提问」。")

                if current_pending == dialogue.PENDING_SCOPE:
                    st.warning("你指的是搜索结果里的第二份资料，还是这份资料里的第二个包裹？")
                    col_list, col_package = st.columns(2)
                    if col_list.button("搜索结果里的第二份资料", key="t09_clarify_list"):
                        st.session_state[dialogue.ACTION_KEY] = {"kind": "clarify_list"}
                        st.rerun()
                    if col_package.button("这份资料里的第二个包裹", key="t09_clarify_package"):
                        st.session_state[dialogue.ACTION_KEY] = {"kind": "clarify_package"}
                        st.rerun()
                elif current_pending == dialogue.PENDING_PACKAGE:
                    st.info("请说出这份资料里的取件码或快递编号，我在当前原文中核对后再继续。")

                if st.button("开启新话题", key="t09_new_topic"):
                    st.session_state[dialogue.ACTION_KEY] = {"kind": "new_topic"}
                    st.rerun()

            if dialogue.scope(st.session_state) == dialogue.SCOPE_LIST:
                question_label = "对候选资料列表说一句"
                question_placeholder = "如：第二个呢？"
            elif current_pending == dialogue.PENDING_PACKAGE:
                question_label = "请补充取件码或快递编号"
                question_placeholder = "如：6-3-A18 或 SF20261116002"
            else:
                question_label = "你的问题"
                question_placeholder = "如：取件码是什么？需要在什么时候取件？"

            qa_question = st.text_area(
                question_label,
                placeholder=question_placeholder,
                key="qa_question",
                on_change=clear_qa_result,
            )

            ask_clicked = st.button(
                "回答",
                key="qa_submit",
                type="primary",
                disabled=not qa_question.strip(),
                use_container_width=True,
            )

            if ask_clicked:
                st.session_state[dialogue.ACTION_KEY] = {
                    "kind": "submit",
                    "question": qa_question.strip(),
                    "scope": dialogue.scope(st.session_state),
                }
                st.rerun()

            if st.session_state.get("qa_inputs_changed"):
                st.info("资料或问题已修改，请重新提问。")
            qa_error = st.session_state.get(dialogue.ERROR_KEY)
            if qa_error:
                st.error(qa_error + "\n\n问题已保留，可直接点「回答」重试。")

            qa_result = st.session_state.get(dialogue.RESULT_KEY)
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
                if dialogue.package_hint(st.session_state):
                    st.caption(f"当前包裹线索：{dialogue.package_hint(st.session_state)}")
                st.caption(
                    f"对应资料：#{qa_record['id']} · {qa_record['station']}"
                    f" · 来源：{SOURCE_LABELS.get(qa_record['source'], qa_record['source'])}"
                )
                with st.expander("查看原文"):
                    st.text(qa_record["raw_text"])

            # 最近两轮问答留档：刷新页面后仍能看到，不只依赖本次会话状态
            record_id_now = st.session_state.get(dialogue.RECORD_KEY)
            if record_id_now in qa_by_id:
                try:
                    with get_db() as db:
                        recent_rounds = list_qa_history(
                            db, uid(), record_id_now, limit=dialogue.MAX_HISTORY
                        )
                except Exception:
                    recent_rounds = []
                if recent_rounds:
                    with st.expander(
                        f"🕘 这份资料最近 {len(recent_rounds)} 轮问答记录"
                    ):
                        for index, row in enumerate(recent_rounds, start=1):
                            st.markdown(
                                f"**第 {index} 轮 · "
                                f"{format_local(row.created_at)}**"
                            )
                            st.markdown(f"问：{row.question}")
                            st.markdown(f"答：{row.answer}")
                            try:
                                evidence = (
                                    json.loads(row.evidence) if row.evidence else []
                                )
                            except (TypeError, ValueError):
                                evidence = []
                            if not isinstance(evidence, list):
                                evidence = []
                            if evidence:
                                st.markdown("原文引文：")
                                for quote in evidence:
                                    st.text(quote)
                            else:
                                st.caption("没有可支持的原文引文。")
                            if row.uncertainty:
                                st.caption(f"不确定性：{row.uncertainty}")
                            if row.package_hint:
                                st.caption(f"包裹线索：{row.package_hint}")
                            if index < len(recent_rounds):
                                st.divider()

with tab_calendar:
    st.subheader("📅 日历与统计")
    st.caption("按年和月查看入库、取件数量；红色格子表示有包裹入库超过 24 小时仍未取。")

    arrival_map, pickup_map = calendar_counts(calendar_records)
    timeline = [(pkg, arrival_at(pkg), pickup_at(pkg)) for pkg in calendar_records]

    record_dates = list(arrival_map) + list(pickup_map)
    years = sorted({value.year for value in record_dates} | {local_now().year})
    year_col, month_col = st.columns(2)
    selected_year = year_col.selectbox(
        "年份", years, index=len(years) - 1, key="calendar_year"
    )
    months_with_records = {
        value.month for value in record_dates if value.year == selected_year
    }
    current_month = local_now().month
    default_month = (
        current_month
        if current_month in months_with_records
        else max(months_with_records, default=current_month)
    )
    selected_month = month_col.selectbox(
        "月份",
        list(range(1, 13)),
        index=default_month - 1,
        format_func=lambda month: f"{month} 月",
        key=f"calendar_month_{selected_year}",
    )

    year_arrivals = sum(
        1 for _, arrived, _ in timeline if arrived and arrived.year == selected_year
    )
    year_pickups = sum(
        1 for _, _, picked in timeline if picked and picked.year == selected_year
    )
    metric_in, metric_out, metric_pending = st.columns(3)
    metric_in.metric(f"{selected_year} 年入库", year_arrivals)
    metric_out.metric(f"{selected_year} 年取件", year_pickups)
    metric_pending.metric("当前待取件", len(pending))

    monthly_arrivals = [
        sum(
            1
            for _, arrived, _ in timeline
            if arrived and arrived.year == selected_year and arrived.month == month
        )
        for month in range(1, 13)
    ]
    monthly_pickups = [
        sum(
            1
            for _, _, picked in timeline
            if picked and picked.year == selected_year and picked.month == month
        )
        for month in range(1, 13)
    ]
    st.markdown("**每月入库与取件数量**")
    st.bar_chart(
        {
            "月份": [f"{month} 月" for month in range(1, 13)],
            "入库": monthly_arrivals,
            "取件": monthly_pickups,
        },
        x="月份",
        y=["入库", "取件"],
        height=240,
    )

    stale_by_day: dict = {}
    for pkg in pending:
        _, stale = aging_info(pkg)
        arrived = arrival_at(pkg)
        if stale and arrived is not None:
            stale_by_day[arrived.date()] = stale_by_day.get(arrived.date(), 0) + 1

    st.markdown(f"**{selected_year} 年 {selected_month} 月**")
    grid = ['<div class="cal-grid">']
    for weekday in ("一", "二", "三", "四", "五", "六", "日"):
        grid.append(f'<div class="cal-head">{weekday}</div>')
    for week in pycalendar.monthcalendar(selected_year, selected_month):
        for day in week:
            if day == 0:
                grid.append('<div class="cal-cell empty"></div>')
                continue
            current_date = date(selected_year, selected_month, day)
            in_count = arrival_map.get(current_date, 0)
            out_count = pickup_map.get(current_date, 0)
            stale_day = stale_by_day.get(current_date, 0)
            cell_class = "cal-cell stale" if stale_day else "cal-cell"
            cell = [f'<div class="cal-day">{day}</div>']
            if in_count or out_count:
                cell.append(f'<div class="cal-line">入 {in_count} · 取 {out_count}</div>')
            if stale_day:
                cell.append(f'<div class="cal-stale">滞留 {stale_day}</div>')
            grid.append(f'<div class="{cell_class}">{"".join(cell)}</div>')
    grid.append("</div>")
    st.markdown("".join(grid), unsafe_allow_html=True)

    st.markdown("**每日明细**")
    month_first = date(selected_year, selected_month, 1)
    month_last = date(
        selected_year,
        selected_month,
        pycalendar.monthrange(selected_year, selected_month)[1],
    )
    activity_days = sorted(
        {value for value in record_dates if month_first <= value <= month_last},
        reverse=True,
    )
    if not activity_days:
        st.info("这个月还没有入库或取件记录。")
    else:
        default_day = (
            local_now().date()
            if local_now().date() in activity_days
            else activity_days[0]
        )
        selected_day = st.selectbox(
            "选择日期",
            activity_days,
            index=activity_days.index(default_day),
            format_func=lambda value: value.strftime("%Y-%m-%d"),
        )
        rows = []
        for pkg, arrived, picked in timeline:
            if (arrived and arrived.date() == selected_day) or (
                picked and picked.date() == selected_day
            ):
                elapsed, _ = aging_info(pkg)
                rows.append(
                    {
                        "取件码": pkg.pickup_code,
                        "驿站": pkg.station,
                        "状态": STATUS_LABELS.get(pkg.status, pkg.status),
                        "入库时间": format_local(arrived),
                        "取件时间": format_local(picked),
                        "滞留时长": (
                            format_duration(elapsed) if elapsed is not None else "-"
                        ),
                    }
                )
        st.dataframe(rows, width="stretch", hide_index=True)

with tab_manage:
    # ── 资料管理视图：录入、批量导入和历史资料 ──
    st.subheader("🗂 资料管理")
    st.caption("单份录入、批量导入和历史资料都在这一个视图；历史资料只读。")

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

    tab_single, tab_history = st.tabs(["单份录入", "历史资料"])

    with tab_single:
        input_mode = st.radio(
            "选择录入方式",
            ["📸 图片识别", "📋 AI 短信解析", "✍️ 手动填写"],
            horizontal=True,
            key="manage_input_mode",
        )

        # 方式一：图片识别（识别预览 → 人工核对修改 → 确认入库；点按钮才调用 AI）
        if input_mode == "📸 图片识别":
            uploaded = st.file_uploader(
                "上传取件截图",
                type=["png", "jpg", "jpeg", "gif", "webp", "heic", "heif"],
                key="image_uploader",
                help="支持手机相册截图；iPhone 的 HEIC 原图也可以直接上传。",
            )
            image_submit = st.button("识别预览", type="primary", key="image_submit")

            if uploaded is not None:
                st.image(uploaded, caption=uploaded.name, width=320)

            # 换了图片：旧识别结果立即作废，避免旧图的字段串进新图
            image_ref = (uploaded.name, uploaded.size) if uploaded is not None else None
            if image_ref != st.session_state.get("image_source_ref"):
                st.session_state.pop("image_parsed", None)
                st.session_state.pop("image_source_ref", None)
                clear_edit_fields("image")

            # 页面上只有这个按钮会请求 AI；修改、确认、取消都不会重新调用模型
            image_bytes = None
            if image_submit:
                if uploaded is None:
                    st.error("请先选择一张图片")
                elif uploaded.size > MAX_IMAGE_BYTES:
                    st.error("图片超过 20MB，请压缩或裁剪后再上传。")
                else:
                    # 先在本地转成压缩后的 JPEG（含 HEIC 支持），失败不扣次数
                    image_bytes = prepare_image(uploaded.getvalue())
                    if image_bytes is None:
                        st.error("图片读取失败，可能是格式不支持或文件损坏，请换一张或先截图再上传。")
                if image_bytes is not None:
                    try:
                        with get_db() as _db:
                            quota.consume(_db, uid())
                    except QuotaExceeded:
                        st.error(
                            f"今日 AI 次数已用完（每天 {quota.daily_limit()} 次），"
                            "请改用手动录入，明天再试。"
                        )
                    else:
                        try:
                            with st.spinner("AI 识别中…"):
                                parsed = recognize_image(image_bytes, "image/jpeg")
                            st.session_state["image_parsed"] = parsed
                            st.session_state["image_source_ref"] = image_ref
                            st.session_state["image_extract_failed"] = False
                            clear_edit_fields("image")
                            refresh_quota_display()
                        except Exception as e:
                            # 失败留旧结果仅供查看，禁止确认，直到重新识别成功（T04 第 6 条）
                            st.session_state["image_extract_failed"] = True
                            try:
                                with get_db() as _db:
                                    quota.refund(_db, uid())
                            except Exception:
                                pass
                            refresh_quota_display()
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

        # 方式二：AI 短信解析（解析预览 → 人工核对修改 → 确认入库）
        elif input_mode == "📋 AI 短信解析":
            sms_text = st.text_area(
                "粘贴快递取件短信",
                height=150,
                placeholder="例如：【菜鸟驿站】您的快递已到达东华路12号菜鸟驿站，取件码：6-3-A18。",
                key="sms_text",
            )

            # 页面上只有这个按钮会请求 AI；修改、确认、取消都不会重新调用模型
            if st.button("解析预览", type="primary", disabled=not sms_text.strip()):
                try:
                    with get_db() as _db:
                        quota.consume(_db, uid())
                except QuotaExceeded:
                    st.error(
                        f"今日 AI 次数已用完（每天 {quota.daily_limit()} 次），"
                        "请改用手动录入，明天再试。"
                    )
                else:
                    try:
                        with st.spinner("AI 解析中…"):
                            parsed = parse_sms(sms_text)
                        st.session_state["sms_parsed"] = parsed
                        st.session_state["sms_source_ref"] = sms_text  # 结果绑定本次原文
                        st.session_state["sms_extract_failed"] = False
                        clear_edit_fields("sms")  # 新一次提取覆盖旧草稿
                        refresh_quota_display()
                    except Exception as e:
                        # 请求失败保留旧草稿仅供查看，禁止确认，直到重新解析成功（T04 第 6 条）
                        st.session_state["sms_extract_failed"] = True
                        try:
                            with get_db() as _db:
                                quota.refund(_db, uid())
                        except Exception:
                            pass
                        refresh_quota_display()
                        st.error(ai_error_message(e, "解析失败，请稍后重试。"))

            sms_parsed = st.session_state.get("sms_parsed")
            if sms_parsed:
                # 原文改了但没重新解析：旧结果不能冒充新原文的结果（T04 第 6 条）
                text_changed = st.session_state.get("sms_source_ref") != sms_text
                blocked = bool(st.session_state.get("sms_extract_failed"))
                if text_changed:
                    warning = "短信内容已修改，下面这份结果对应的是修改前的原文；请重新点击「解析预览」。"
                elif blocked:
                    warning = "上一次解析没有成功，当前显示的是更早的结果。请重新解析成功后再确认。"
                else:
                    warning = ""
                render_extraction_review(
                    sms_parsed,
                    prefix="sms",
                    source=SOURCE_AI_SMS,
                    raw_text=st.session_state.get("sms_source_ref"),
                    blocked=text_changed or blocked,
                    warning=warning,
                    source_caption="对应原文："
                    + (st.session_state.get("sms_source_ref") or "（未记录）"),
                    result_title="AI 原始解析结果（留底，只读）",
                )

        # 方式三：手动填写
        else:
            with st.form("manual_form"):
                col_a, col_b = st.columns(2)
                tracking_number = col_a.text_input(
                    "快递编号（运单号，可选）",
                    placeholder="SF1023847592",
                    key="manual_tracking_number",
                )
                station = col_b.text_input(
                    "快递驿站 *",
                    placeholder="东华路12号菜鸟驿站",
                    key="manual_station",
                )
                pickup_code = col_a.text_input(
                    "取件码 *",
                    placeholder="6-3-A18",
                    key="manual_pickup_code",
                )
                recipient = col_b.text_input(
                    "收件人（可选）",
                    placeholder="李华",
                    key="manual_recipient",
                )
                deadline = col_a.text_input(
                    "取件时限（可选）",
                    placeholder="3日内",
                    key="manual_deadline",
                )
                manual_submit = st.form_submit_button("保存", type="primary")

            if manual_submit:
                if not station.strip() or not pickup_code.strip():
                    st.error("快递驿站和取件码是必填项")
                else:
                    try:
                        with get_db() as db:
                            pkg = create_package(
                                db=db,
                                user_id=uid(),
                                tracking_number=tracking_number.strip() or MISSING,
                                station=station.strip(),
                                pickup_code=pickup_code.strip(),
                                recipient=recipient.strip() or MISSING,
                                deadline=deadline.strip() or MISSING,
                                source=SOURCE_MANUAL,
                            )
                        flash("success", f"✅ 已保存：{pkg.station} · {pkg.pickup_code}")
                        st.rerun()
                    except Exception:
                        logger.exception("手动录入保存失败")
                        st.error("保存失败，填写内容已保留，请稍后重试。")

        # 批量导入入口收在单份录入页底部，默认收起
        excel_expander = st.expander("📥 批量导入（高级）：从 Excel 导入多条资料")

    # ── Excel 检查与预览 → 人工确认 → 单事务批量入库 ──
    with excel_expander:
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
                    validate_rows(excel_rows, sheet_name=sheet_name)
                except ImportValidationError as e:
                    st.session_state.pop("excel_import_result", None)
                    st.error(
                        "Excel 检查未通过，本批未写入任何资料。"
                        "请按下列提示修改表格，保存后重新上传：\n\n"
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
                            confirm_sheet, confirmed_rows = parse_excel_with_sheet(
                                uploaded_excel.getvalue()
                            )
                            validate_rows(confirmed_rows, sheet_name=confirm_sheet)
                            with get_db() as db:
                                result = import_packages(db, uid(), confirmed_rows)
                        except ImportValidationError as e:
                            st.error(
                                "文件重新检查未通过，未写入数据库。"
                                "请修改后重新上传：\n\n"
                                + "\n".join(f"- {error}" for error in e.errors)
                            )
                        except Exception:
                            logger.exception("批量导入失败")
                            st.error(
                                "批量导入失败，本批已回滚。请检查文件后重新上传。"
                            )
                        else:
                            st.session_state["excel_import_result"] = result
                            st.rerun()

    # ── 历史资料：按状态筛选 + 分页展示（只读），支持导出 Excel ──
    with tab_history:
        status_filter = st.radio(
            "记录状态",
            ["全部", "待取件", "已取件"],
            horizontal=True,
            key="history_status_filter",
        )
        status_value = {
            "全部": None,
            "待取件": STATUS_PENDING,
            "已取件": STATUS_COMPLETED,
        }[status_filter]

        # 换筛选条件时回到第 1 页，并作废上一次生成的导出文件
        if st.session_state.get("history_filter_seen") != status_filter:
            st.session_state["history_page"] = 1
            st.session_state["history_filter_seen"] = status_filter
            st.session_state.pop("history_export", None)

        with get_db() as db:
            total = count_packages(db, uid(), status_value)
            pages = max((total + HISTORY_PAGE_SIZE - 1) // HISTORY_PAGE_SIZE, 1)
            page = max(1, min(int(st.session_state.get("history_page", 1)), pages))
            st.session_state["history_page"] = page
            history_records = list_packages(
                db,
                uid(),
                status_value,
                limit=HISTORY_PAGE_SIZE,
                offset=(page - 1) * HISTORY_PAGE_SIZE,
            )

        st.markdown(f"**📚 历史资料（{status_filter} {total} 条）**")

        with st.expander("⬇️ 导出 Excel"):
            st.caption("导出当前筛选条件下的全部记录（不只是本页）。")
            if st.button("生成导出文件", key="history_export_prepare"):
                with get_db() as db:
                    export_records = list_packages(db, uid(), status_value)
                st.session_state["history_export"] = (
                    build_packages_excel(export_records),
                    f"快递资料_{status_filter}_{quota.today_key()}.xlsx",
                )
            export_file = st.session_state.get("history_export")
            if export_file:
                st.download_button(
                    "下载 Excel 文件",
                    data=export_file[0],
                    file_name=export_file[1],
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    key="history_export_download",
                )

        if not total:
            st.caption("暂无记录")
        else:
            col_prev, col_info, col_next = st.columns([1, 2, 1])
            if col_prev.button(
                "← 上一页",
                disabled=page <= 1,
                key="history_prev",
                use_container_width=True,
            ):
                st.session_state["history_page"] = page - 1
                st.rerun()
            col_info.caption(f"第 {page} / {pages} 页（每页 {HISTORY_PAGE_SIZE} 条）")
            if col_next.button(
                "下一页 →",
                disabled=page >= pages,
                key="history_next",
                use_container_width=True,
            ):
                st.session_state["history_page"] = page + 1
                st.rerun()

            st.dataframe(
                [
                    {
                        "编号": p.id,
                        "驿站": p.station,
                        "取件码": p.pickup_code,
                        "收件人": p.recipient,
                        "状态": STATUS_LABELS.get(p.status, p.status),
                        "来源": SOURCE_LABELS.get(p.source, p.source),
                        "入库时间": format_local(arrival_at(p)),
                        "取件时间": format_local(pickup_at(p)),
                    }
                    for p in history_records
                ],
                width="stretch",
                hide_index=True,
            )

            st.markdown("**点开一条记录可查看完整内容：**")
            for p in history_records:
                with st.expander(
                    f"#{p.id} · {p.station} · {p.pickup_code}"
                    f" · {STATUS_LABELS.get(p.status, p.status)}"
                ):
                    render_record_detail(p)

if is_admin:
    with tab_admin:
        st.subheader("🛠 管理员")
        st.caption("只有管理员账号能看到这个页签。")

        with get_db() as db:
            overview = admin_overview(db)
            user_rows = list_users_with_stats(db)
            deleted_rows = list_deleted_packages(db)
        pending_users = [(user, count) for user, count in user_rows if user.status == "pending"]
        usernames = {user.id: user.username for user, _ in user_rows}

        col_users, col_packages, col_qa = st.columns(3)
        col_users.metric("用户数", overview["users"])
        col_packages.metric("包裹总数", overview["packages"])
        col_qa.metric("问答记录", overview["qa"])

        if pending_users:
            st.markdown("**历史待审核账号**")
            for user, _ in pending_users:
                info_col, ok_col, no_col = st.columns([4, 1, 1])
                info_col.markdown(
                    f"用户名 `{user.username}` · {format_local(user.created_at)}"
                )
                if ok_col.button("通过", key=f"approve_{user.id}", type="primary"):
                    with get_db() as db:
                        auth.set_user_status(db, user.id, "active")
                    flash("success", f"已通过 {user.username} 的注册申请")
                    st.rerun()
                if no_col.button("拒绝", key=f"reject_{user.id}"):
                    with get_db() as db:
                        auth.set_user_status(db, user.id, "rejected")
                    flash("info", f"已拒绝 {user.username} 的注册申请")
                    st.rerun()

        st.markdown("**用户列表**")
        st.dataframe(
            [
                {
                    "ID": user.id,
                    "用户名": user.username,
                    "角色": "管理员" if user.role == "admin" else "普通用户",
                    "状态": ACCOUNT_STATUS_LABELS.get(user.status, user.status),
                    "包裹数": package_count,
                    "注册时间": format_local(user.created_at),
                    "最近登录": format_local(user.last_login_at),
                }
                for user, package_count in user_rows
            ],
            width="stretch",
            hide_index=True,
        )

        st.markdown("**停用 / 启用账号**")
        status_options = {
            f"#{user.id} · {user.username}"
            f" · {ACCOUNT_STATUS_LABELS.get(user.status, user.status)}": user.id
            for user, _ in user_rows
        }
        with st.form("admin_user_status"):
            status_target = st.selectbox("选择用户", list(status_options))
            col_disable, col_enable = st.columns(2)
            disable_submit = col_disable.form_submit_button("停用")
            enable_submit = col_enable.form_submit_button("启用")
        if disable_submit or enable_submit:
            target_id = status_options[status_target]
            if target_id == current_user.id:
                st.error("不能停用自己的账号")
            else:
                new_status = "disabled" if disable_submit else "active"
                with get_db() as db:
                    problem = auth.set_user_status(db, target_id, new_status)
                if problem:
                    st.error(problem)
                else:
                    flash("success", "账号状态已更新")
                    st.rerun()

        st.markdown("**重置用户密码**")
        user_options = {
            f"#{user.id} · {user.username}": user.id for user, _ in user_rows
        }
        with st.form("admin_reset_password"):
            target = st.selectbox("选择用户", list(user_options))
            new_pwd = st.text_input("新密码（至少 6 位）", type="password")
            confirm_pwd = st.text_input("确认新密码", type="password")
            reset_submit = st.form_submit_button("重置密码")
        if reset_submit:
            if not new_pwd:
                st.error("请填写新密码")
            elif new_pwd != confirm_pwd:
                st.error("两次输入的新密码不一致")
            else:
                with get_db() as db:
                    problem = auth.reset_password(db, user_options[target], new_pwd)
                if problem:
                    st.error(problem)
                else:
                    st.success(f"已重置 {target} 的密码，并解除其登录锁定。")

        st.markdown("**删除账号及其数据**")
        st.caption(
            "用于给同学一个退出途径：会永久删除该账号的包裹、问答、AI 用量和登录记录，"
            "删除后无法恢复。操作时需输入管理员代码（环境变量 ADMIN_CODE）确认。"
        )
        deletable = {
            f"#{user.id} · {user.username}": user.id
            for user, _ in user_rows
            if user.id != current_user.id
        }
        if not deletable:
            st.caption("暂无可删除的其他账号。")
        else:
            with st.form("admin_delete_user"):
                delete_target = st.selectbox("选择要删除的账号", list(deletable))
                admin_code_input = st.text_input(
                    "输入管理员代码确认删除", type="password"
                )
                delete_submit = st.form_submit_button("永久删除")
            if delete_submit:
                target_id = deletable[delete_target]
                expected = usernames.get(target_id, "")
                configured_code = os.environ.get("ADMIN_CODE", "").strip()
                if not configured_code:
                    st.error("尚未配置管理员代码（ADMIN_CODE），无法删除账号。")
                elif admin_code_input.strip() != configured_code:
                    st.error("管理员代码不正确，未删除。")
                else:
                    with get_db() as db:
                        deleted = delete_user_and_data(db, target_id)
                    if deleted:
                        flash("success", f"已删除账号 {expected} 及其全部数据")
                        st.rerun()
                    else:
                        st.error("账号不存在或已被删除。")

        st.markdown("**最近删除**")
        if not deleted_rows:
            st.caption("暂无已删除的记录。用户删除的记录会保留在这里，可恢复。")
        else:
            st.dataframe(
                [
                    {
                        "ID": p.id,
                        "用户": usernames.get(p.user_id, str(p.user_id)),
                        "驿站": p.station,
                        "取件码": p.pickup_code,
                        "删除时间": format_local(p.deleted_at),
                    }
                    for p in deleted_rows
                ],
                width="stretch",
                hide_index=True,
            )
            deleted_options = {
                f"#{p.id} · {usernames.get(p.user_id, p.user_id)}"
                f" · {p.station} · {p.pickup_code}": p.id
                for p in deleted_rows
            }
            with st.form("admin_restore_package"):
                restore_target = st.selectbox("选择要恢复的记录", list(deleted_options))
                restore_submit = st.form_submit_button("恢复记录")
            if restore_submit:
                with get_db() as db:
                    restore_package(db, deleted_options[restore_target])
                flash("success", "已恢复该记录")
                st.rerun()

        st.markdown("**全量备份**")
        st.caption("导出所有用户的所有包裹，带“用户”列，仅管理员可用。")
        if st.button("生成全量备份", key="admin_backup_prepare"):
            with get_db() as db:
                st.session_state["admin_backup"] = (
                    export_all_packages(db),
                    f"全部用户资料_{quota.today_key()}.xlsx",
                )
        backup = st.session_state.get("admin_backup")
        if backup:
            st.download_button(
                "下载备份 Excel",
                data=backup[0],
                file_name=backup[1],
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                key="admin_backup_download",
            )

st.caption(
    "数据存储：" + ("云端 Postgres" if IS_POSTGRES else "本地 SQLite")
    + f" · 文本模型：{os.environ.get('COURSE_MODEL', '-')}"
    + f" · 视觉模型：{os.environ.get('COURSE_VISION_MODEL', '未配置')}"
)
