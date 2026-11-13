"""AI 输出格式检查：对模型交回来的数据做"验收"

只依赖基础 Python，不依赖 FastAPI / Pydantic，方便单独测试。

注意区分三件事：
- 这里检查的是"AI 交作业的格式"（缺字段、类型不对、乱加字段 → 属于异常）
- services.py 的 check_missing_fields 检查的是"业务上缺信息"
  （原文没写、值为"未提及" → 属于正常，提醒用户补全即可）
- T04 起人工确认入库前（app.py 的 confirm_and_save）也会复用
  validate_result，复查用户修改后的五字段，两处共用同一套检查
"""

# AI 必须交齐的 5 个字段（顺序与提示词一致）
REQUIRED_FIELDS = (
    "tracking_number",
    "station",
    "recipient",
    "pickup_code",
    "deadline",
)


class ResultFormatError(Exception):
    """AI 返回的数据格式不合格（区别于网络/接口调用失败）"""


def validate_result(result) -> dict:
    """检查 AI 返回的结果是否符合约定，合格则原样返回。

    检查规则：
    - 结果必须是字典（挡住列表、字符串、数字等）
    - 5 个必需字段必须齐全（缺字段不算提取成功）
    - 每个字段都必须是非空字符串（挡住 null、数字、空白内容）
    - 不允许出现约定之外的字段

    不做任何"补救"：不补字段、不转换类型，不合格直接抛 ResultFormatError。
    """
    if not isinstance(result, dict):
        raise ResultFormatError(f"结果应为字典，实际是 {type(result).__name__}")

    missing = [name for name in REQUIRED_FIELDS if name not in result]
    if missing:
        raise ResultFormatError("缺少字段：" + "、".join(missing))

    extra = [name for name in result if name not in REQUIRED_FIELDS]
    if extra:
        raise ResultFormatError("出现约定之外的字段：" + "、".join(extra))

    for name in REQUIRED_FIELDS:
        value = result[name]
        if not isinstance(value, str):
            raise ResultFormatError(f"{name} 应为字符串，实际是 {type(value).__name__}")
        if not value.strip():
            raise ResultFormatError(f"{name} 不能是空白内容")

    return result
