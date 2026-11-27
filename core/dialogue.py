"""T09：快递问答的对话上下文（不依赖 Streamlit，便于离线测试）。

只保留完成连续追问必需的几条线索：当前资料、最近一次有效搜索的显示顺序、
当前谈论范围、当前包裹线索、最近最多两轮成功问答。
"""
import re

SCOPE_RECORD = "当前资料"
SCOPE_LIST = "候选资料列表"
MAX_HISTORY = 2

RECORD_KEY = "qa_record_id"
SCOPE_KEY = "t09_scope"
CANDIDATES_KEY = "t09_candidates"
SEARCH_READY_KEY = "t09_search_ready"
PENDING_KEY = "t09_pending"
HINT_KEY = "t09_package_hint"
HISTORY_KEY = "t09_history"
RESULT_KEY = "qa_result"
ERROR_KEY = "qa_error"
NEEDS_SEARCH_KEY = "t09_needs_new_search"
ACTION_KEY = "t09_action"
NOTICE_KEY = "t09_notice"

PENDING_SCOPE = "scope"
PENDING_PACKAGE = "package"

_SECOND_PATTERN = re.compile(r"第\s*(?:二|2)\s*(?:个|份)")


def is_second_request(text: str) -> bool:
    """“第二个呢？”“第2份呢”这类指代；不含明确对象时都要先澄清。"""
    return bool(_SECOND_PATTERN.search(text or ""))


def scope(state):
    return state.get(SCOPE_KEY, SCOPE_RECORD)


def set_scope(state, value) -> None:
    state[SCOPE_KEY] = value


def clear_answer(state) -> None:
    state.pop(RESULT_KEY, None)
    state.pop(ERROR_KEY, None)


def history(state) -> list:
    return [dict(item) for item in state.get(HISTORY_KEY, [])]


def clear_history(state) -> None:
    state.pop(HISTORY_KEY, None)


def pending(state):
    return state.get(PENDING_KEY)


def clear_pending(state) -> None:
    state.pop(PENDING_KEY, None)


def package_hint(state) -> str:
    return state.get(HINT_KEY, "")


def needs_search(state) -> bool:
    return bool(state.get(NEEDS_SEARCH_KEY))


def set_notice(state, message: str) -> None:
    state[NOTICE_KEY] = message


def candidates(state) -> list:
    """最近一次有效搜索的候选资料，按页面显示顺序排列。"""
    if not state.get(SEARCH_READY_KEY):
        return []
    return list(state.get(CANDIDATES_KEY, []))


def candidates_ready(state) -> bool:
    """只有本次有效搜索确有结果时，才允许切到候选资料列表范围。"""
    return bool(state.get(SEARCH_READY_KEY)) and bool(state.get(CANDIDATES_KEY))


def remember_search(state, records) -> None:
    """保存搜索结果的显示顺序；第 1 项不等于数据库 id=1。"""
    state[CANDIDATES_KEY] = [
        {"id": pkg.id, "label": f"#{pkg.id} · {pkg.station} · {pkg.pickup_code}"}
        for pkg in records
    ]
    state[SEARCH_READY_KEY] = True
    state.pop(NEEDS_SEARCH_KEY, None)
    clear_answer(state)
    clear_history(state)
    clear_pending(state)
    state.pop(HINT_KEY, None)


def invalidate_search(state) -> None:
    """搜索条件变化：旧列表、旧答案和旧上下文一律作废，切回旧词也不恢复。"""
    state.pop(CANDIDATES_KEY, None)
    state[SEARCH_READY_KEY] = False
    clear_answer(state)
    clear_history(state)
    clear_pending(state)
    state.pop(HINT_KEY, None)


def select_record(state, record_id) -> None:
    """真正切换到一条资料：旧答案、旧包裹线索和短历史全部清掉。"""
    state[RECORD_KEY] = record_id
    state[SCOPE_KEY] = SCOPE_RECORD
    clear_answer(state)
    clear_history(state)
    clear_pending(state)
    state.pop(HINT_KEY, None)


def on_record_change(state) -> None:
    """页面选择框换了一条资料时的清理（与程序内切换使用同一套规则）。"""
    state[SCOPE_KEY] = SCOPE_RECORD
    clear_answer(state)
    clear_history(state)
    clear_pending(state)
    state.pop(HINT_KEY, None)
    state.pop("qa_inputs_changed", None)


def resolve_second(state):
    """按显示顺序取第 2 项，返回 (record_id, 结果)。

    结果只有三种：ok / missing（不足两条）/ expired（列表已失效）。
    """
    if not state.get(SEARCH_READY_KEY):
        return None, "expired"
    items = list(state.get(CANDIDATES_KEY, []))
    if len(items) < 2:
        return None, "missing"
    return items[1]["id"], "ok"


def choose_clarification(state, choice: str) -> str:
    """处理指代澄清：list=搜索结果里的第二份资料，package=这份资料里的第二个包裹。"""
    if choice == "list":
        record_id, result = resolve_second(state)
        clear_pending(state)
        if record_id is None:
            return result
        select_record(state, record_id)
        return "ok"

    state[PENDING_KEY] = PENDING_PACKAGE
    clear_answer(state)
    return "package"


def submit_package_clue(state, clue: str, raw_text: str) -> bool:
    """在原文里核对用户补充的取件码/快递编号；找不到就继续问，不臆造。"""
    clue = (clue or "").strip()
    if not clue or clue not in (raw_text or ""):
        return False
    state[HINT_KEY] = clue
    clear_pending(state)
    return True


def record_success(state, question: str, answer: dict) -> bool:
    """只把有有效证据的成功问答写入短历史，最多保留最近两轮。"""
    if not isinstance(answer, dict) or not answer.get("evidence"):
        return False
    items = list(state.get(HISTORY_KEY, []))
    items.append(
        {
            "question": question,
            "answer": answer.get("answer", ""),
            "package_hint": state.get(HINT_KEY, ""),
        }
    )
    state[HISTORY_KEY] = items[-MAX_HISTORY:]
    return True


def reset_topic(state) -> None:
    """开启新话题：回到“请先搜索快递资料”，旧资料与旧包裹上下文全部清空。"""
    for key in (
        RECORD_KEY,
        "qa_question",
        RESULT_KEY,
        ERROR_KEY,
        HISTORY_KEY,
        HINT_KEY,
        PENDING_KEY,
        CANDIDATES_KEY,
        SEARCH_READY_KEY,
        ACTION_KEY,
        "qa_inputs_changed",
    ):
        state.pop(key, None)
    state[SCOPE_KEY] = SCOPE_RECORD
    state[NEEDS_SEARCH_KEY] = True
