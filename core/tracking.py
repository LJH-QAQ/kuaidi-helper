"""快递100 物流查询：自动识别快递公司 + 查询实时轨迹。

配置（.env 或 Streamlit Secrets）：
KUAIDI100_KEY=...
KUAIDI100_CUSTOMER=...
"""
import hashlib
import json
import os
from typing import Any, Optional

import requests

AUTO_URL = "https://www.kuaidi100.com/autonumber/auto"
QUERY_URL = "https://poll.kuaidi100.com/poll/query.do"
TIMEOUT = 10

STATE_TEXT = {
    "0": "在途",
    "1": "已揽收",
    "2": "疑难件",
    "3": "已签收",
    "4": "退签",
    "5": "派送中",
    "6": "退回",
    "7": "转投",
    "8": "清关",
    "10": "待清关",
    "11": "清关中",
    "12": "已清关",
    "13": "清关异常",
    "14": "拒签",
}

# 下拉框用：comCode -> 显示名
COMPANY_OPTIONS = [
    ("shunfeng", "顺丰速运"),
    ("yuantong", "圆通速递"),
    ("zhongtong", "中通快递"),
    ("shentong", "申通快递"),
    ("yunda", "韵达快递"),
    ("jd", "京东物流"),
    ("jtexpress", "极兔速递"),
    ("ems", "EMS"),
    ("youzhengguonei", "邮政快递包裹"),
    ("debangwuliu", "德邦快递"),
    ("zhaijisong", "宅急送"),
    ("annengwuliu", "安能物流"),
    ("bestexpress", "百世快递"),
    ("youshuwuliu", "优速快递"),
]

# 单号前缀 -> (comCode, 显示名)
PREFIX_RULES = [
    ("SF", "shunfeng", "顺丰速运"),
    ("YT", "yuantong", "圆通速递"),
    ("ZTO", "zhongtong", "中通快递"),
    ("STO", "shentong", "申通快递"),
    ("YD", "yunda", "韵达快递"),
    ("JD", "jd", "京东物流"),
    ("JT", "jtexpress", "极兔速递"),
    ("DBL", "debangwuliu", "德邦快递"),
    ("EMS", "ems", "EMS"),
    ("YZ", "youzhengguonei", "邮政快递包裹"),
]


def guess_company(tracking_number: str) -> Optional[dict[str, str]]:
    """按单号前缀本地猜快递公司，猜不出返回 None。"""
    num = tracking_number.strip().upper().replace(" ", "")
    for prefix, com, name in PREFIX_RULES:
        if num.startswith(prefix):
            return {"comCode": com, "comName": name}
    return None



class TrackingError(Exception):
    """查询失败：配置缺失、网络异常或接口返回错误。"""


def _credentials() -> tuple[str, str]:
    key = os.environ.get("KUAIDI100_KEY", "").strip()
    customer = os.environ.get("KUAIDI100_CUSTOMER", "").strip()
    if not key or not customer:
        raise TrackingError(
            "未配置快递100：请在 .env 或 Streamlit Secrets 中填写 "
            "KUAIDI100_KEY 和 KUAIDI100_CUSTOMER"
        )
    return key, customer


def detect_companies(tracking_number: str) -> list[dict[str, Any]]:
    """根据单号猜快递公司，返回 [{comCode, comName, ...}]。

    先用本地前缀规则，猜不出再调用快递100 识别接口。
    """
    local = guess_company(tracking_number)
    if local:
        return [local]

    key, _ = _credentials()
    try:
        resp = requests.post(
            AUTO_URL,
            data={"key": key, "num": tracking_number},
            timeout=TIMEOUT,
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception:
        return []

    # 新版接口直接返回数组，旧版接口返回 {"auto": [...]}，两种都兼容
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        return payload.get("auto") or []
    return []


def query_tracking(
    tracking_number: str,
    com: Optional[str] = None,
    phone: str = "",
) -> dict[str, Any]:
    """查询物流轨迹；com 为空时自动识别快递公司。"""
    key, customer = _credentials()
    tracking_number = tracking_number.strip()
    if not tracking_number:
        raise TrackingError("请先填写快递单号")

    com_name = ""
    if not com:
        candidates = detect_companies(tracking_number)
        if not candidates:
            raise TrackingError("识别不出快递公司，请手动指定或核对单号")
        com = candidates[0]["comCode"]
        com_name = candidates[0].get("comName", "")

    param = json.dumps(
        {
            "com": com,
            "num": tracking_number,
            "phone": phone.strip(),
            "resultv2": "1",
            "show": "0",
            "order": "desc",
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )
    sign = hashlib.md5(
        (param + key + customer).encode("utf-8")
    ).hexdigest().upper()

    try:
        resp = requests.post(
            QUERY_URL,
            data={"customer": customer, "sign": sign, "param": param},
            timeout=TIMEOUT,
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception as e:
        raise TrackingError("物流查询失败，请稍后重试") from e

    if payload.get("returnCode") not in (None, "200") or payload.get("result") is False:
        raise TrackingError(payload.get("message") or "查询无结果，请核对单号")

    items = payload.get("data") or []
    state = str(payload.get("state", ""))
    return {
        "com": com,
        "com_name": com_name,
        "state": state,
        "state_text": STATE_TEXT.get(state, "状态未知"),
        "items": items,
    }
