"""快递助手 T08：原文问答测试，使用临时数据库和模拟模型。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core import qa
from database import Base, Package


class PackageQATests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "qa.db"
        self.engine = create_engine(
            f"sqlite:///{db_path.as_posix()}",
            connect_args={"check_same_thread": False},
        )
        Base.metadata.create_all(self.engine)
        self.Session = sessionmaker(
            autocommit=False,
            autoflush=False,
            bind=self.engine,
        )
        self.session_patch = patch.object(qa, "SessionLocal", self.Session)
        self.session_patch.start()

        self.original = "取件码：6-3-A18\n请在3日内到东华路12号菜鸟驿站取件。"
        with self.Session() as db:
            first = Package(
                user_id=1,
                tracking_number="SF001",
                station="东华路12号菜鸟驿站",
                recipient="李华",
                pickup_code="6-3-A18",
                deadline="3日内",
                raw_text=self.original,
                source="ai_sms",
            )
            second = Package(
                user_id=1,
                tracking_number="SF002",
                station="校园服务中心驿站",
                recipient="王敏",
                pickup_code="B-002",
                deadline="当日",
                raw_text="取件码：B-002。",
                source="excel",
            )
            db.add_all([first, second])
            db.commit()
            self.record_id = first.id
            self.other_id = second.id

    def tearDown(self):
        self.session_patch.stop()
        self.engine.dispose()
        self.temp_dir.cleanup()

    def response(self, evidence, answer="取件码是 6-3-A18。", uncertainty=""):
        return json.dumps(
            {"answer": answer, "evidence": evidence, "uncertainty": uncertainty},
            ensure_ascii=False,
        )

    def test_selected_document_and_model_message(self):
        with self.Session() as db:
            before = [(p.id, p.raw_text) for p in db.query(Package).all()]

        client = Mock()
        client.chat.completions.create.return_value = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=self.response(["6-3-A18"]))
                )
            ]
        )
        with patch.object(
            qa, "_get_client_and_model", return_value=(client, "mock-model")
        ):
            document, result = qa.answer_from_document(self.record_id, "  取件码？  ", 1)

        self.assertEqual(document["id"], self.record_id)
        self.assertEqual(document["source"], "ai_sms")
        self.assertEqual(document["station"], "东华路12号菜鸟驿站")
        self.assertEqual(result["evidence"], ["6-3-A18"])
        client.chat.completions.create.assert_called_once()
        call = client.chat.completions.create.call_args.kwargs
        self.assertEqual(call["model"], "mock-model")
        messages = call["messages"]
        self.assertEqual([msg["role"] for msg in messages], ["system", "user"])
        self.assertEqual(
            json.loads(messages[1]["content"]),
            {"raw_text": self.original, "question": "取件码？"},
        )
        with self.Session() as db:
            self.assertEqual(
                [(p.id, p.raw_text) for p in db.query(Package).all()], before
            )

    def test_switch_document_reads_its_own_source(self):
        with patch.object(
            qa,
            "request_answer",
            return_value=self.response(["B-002"], "取件码是 B-002。"),
        ):
            document, _ = qa.answer_from_document(self.other_id, "取件码？", 1)
        self.assertEqual(
            (document["id"], document["source"], document["station"]),
            (self.other_id, "excel", "校园服务中心驿站"),
        )

    def test_no_evidence_masks_unsupported_answer(self):
        result = qa.validate_answer(
            self.response([], "今天一定能取件。", "原文没有说明"),
            self.original,
        )
        self.assertEqual(result["answer"], "无法从这份原文确认")
        self.assertEqual(result["evidence"], [])
        self.assertEqual(result["uncertainty"], "原文没有说明")

    def test_invalid_responses(self):
        missing = json.loads(self.response(["6-3-A18"]))
        del missing["uncertainty"]
        extra = json.loads(self.response(["6-3-A18"]))
        extra["extra"] = "不允许"
        invalid_payloads = (
            "不是 JSON",
            json.dumps([]),
            json.dumps(missing),
            json.dumps(extra),
            self.response([""]),
            self.response(["  "]),
            self.response(["不属于原文"]),
            self.response(["6-3-A18"], "  "),
            self.response("6-3-A18"),
            self.response([17]),
            self.response(["6-3-A18"], uncertainty=None),
        )
        for payload in invalid_payloads:
            with self.subTest(payload=payload), self.assertRaises(qa.QAError):
                qa.validate_answer(payload, self.original)

    def test_invalid_inputs_never_call_model(self):
        with patch.object(qa, "request_answer") as ask:
            for record_id, question in [(self.record_id, "  "), (-1, "问题？")]:
                with self.subTest(record_id=record_id), self.assertRaises(qa.QAError):
                    qa.answer_from_document(record_id, question, 1)
            for text in ["   ", "字" * (qa.MAX_DOC_CHARS + 1)]:
                with patch.object(qa, "get_job", return_value={"raw_text": text}):
                    with self.assertRaises(qa.QAError):
                        qa.answer_from_document(self.record_id, "问题？", 1)
            ask.assert_not_called()

    def test_document_length_boundary(self):
        original = "字" * qa.MAX_DOC_CHARS
        with patch.object(qa, "get_job", return_value={"raw_text": original}):
            with patch.object(
                qa, "request_answer", return_value=self.response(["字"], "原文有字。")
            ):
                _, result = qa.answer_from_document(self.record_id, "原文有什么？", 1)
        self.assertEqual(result["evidence"], ["字"])
        self.assertGreaterEqual(qa.MAX_DOC_CHARS, 2909)

    def test_model_failure_has_plain_message(self):
        with patch.object(
            qa, "_get_client_and_model", side_effect=RuntimeError("模拟内部配置")
        ):
            with self.assertRaisesRegex(qa.QAError, "调用模型失败") as err:
                qa.answer_from_document(self.record_id, "问题？", 1)
        self.assertNotIn("模拟内部配置", str(err.exception))


if __name__ == "__main__":
    unittest.main()
