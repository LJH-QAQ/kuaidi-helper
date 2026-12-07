"""根据一条已保存快递资料的原文回答问题，并检查模型给出的引文。"""
import json

from core.prompts import DOCUMENT_QA_PROMPT
from database import Package, SessionLocal
from schemas import PackageResponse

MAX_DOC_CHARS = 12000
NO_EVIDENCE_ANSWER = "无法从这份原文确认"
ANSWER_FIELDS = {"answer", "evidence", "uncertainty"}


class QAError(Exception):
    """问答输入、模型响应或原文引文不符合要求。"""


def get_job(record_id, user_id):
    """按 T08 契约读取属于当前用户的单条记录；别人的记录当作不存在。"""
    with SessionLocal() as db:
        package = (
            db.query(Package)
            .filter(
                Package.id == record_id,
                Package.user_id == user_id,
                Package.deleted_at.is_(None),
            )
            .first()
        )
        if package is None:
            return None
        return PackageResponse.model_validate(package).model_dump()


def _get_client_and_model():
    """延迟复用现有模型配置，避免导入本模块时就检查环境变量。"""
    from services import client, text_model

    return client, text_model


def prepare_context(record_id, question, user_id):
    """读取并检查问答上下文，返回记录字典和去掉首尾空格的问题。"""
    if not isinstance(question, str) or not question.strip():
        raise QAError("问题不能为空")

    document = get_job(record_id, user_id)
    if document is None:
        raise QAError("没有找到这条快递资料")

    raw_text = document.get("raw_text")
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise QAError("这条记录没有可供问答的原文")
    if len(raw_text) > MAX_DOC_CHARS:
        raise QAError(f"原文超过 {MAX_DOC_CHARS} 个字符的上限")

    return document, question.strip()


def request_answer(raw_text, question, history=None, package_hint=""):
    """把一份原文和问题提交给模型，返回模型的 JSON 文本。

    history / package_hint 只用于理解追问里的省略和指代；
    没有它们时，请求内容与 T08 完全一致。
    """
    payload = {"raw_text": raw_text, "question": question}
    if history:
        payload["history"] = history
    if package_hint:
        payload["package_hint"] = package_hint

    messages = [
        {"role": "system", "content": DOCUMENT_QA_PROMPT},
        {
            "role": "user",
            "content": json.dumps(payload, ensure_ascii=False),
        },
    ]
    try:
        client, model = _get_client_and_model()
        response = client.chat.completions.create(model=model, messages=messages)
        return response.choices[0].message.content
    except (Exception, SystemExit):
        raise QAError("调用模型失败") from None


def validate_answer(payload, raw_text):
    """检查回答 JSON 的三个字段，并逐条核对引文是否来自原文。"""
    try:
        result = json.loads(payload)
    except (TypeError, json.JSONDecodeError):
        raise QAError("模型返回内容不是有效 JSON") from None

    if not isinstance(result, dict):
        raise QAError("模型回答必须是 JSON 对象")
    if set(result) != ANSWER_FIELDS:
        raise QAError("模型回答必须且只能包含 answer、evidence、uncertainty")

    answer = result["answer"]
    evidence = result["evidence"]
    uncertainty = result["uncertainty"]
    if not isinstance(answer, str) or not answer.strip():
        raise QAError("answer 必须是非空字符串")
    if not isinstance(evidence, list):
        raise QAError("evidence 必须是字符串列表")
    if not isinstance(uncertainty, str):
        raise QAError("uncertainty 必须是字符串")

    for quote in evidence:
        if not isinstance(quote, str) or not quote.strip():
            raise QAError("原文引文不能为空")
        if quote not in raw_text:
            raise QAError("模型回答包含不属于原文的引文")

    validated = {
        "answer": answer,
        "evidence": evidence,
        "uncertainty": uncertainty,
    }
    if not evidence:
        validated["answer"] = NO_EVIDENCE_ANSWER
    return validated


def answer_from_document(
    record_id, question, user_id, history=None, package_hint=""
):
    """完成读取原文、请求模型和引文校验，不修改数据库。"""
    document, cleaned_question = prepare_context(record_id, question, user_id)
    payload = request_answer(
        document["raw_text"],
        cleaned_question,
        history=history,
        package_hint=package_hint,
    )
    return document, validate_answer(payload, document["raw_text"])
