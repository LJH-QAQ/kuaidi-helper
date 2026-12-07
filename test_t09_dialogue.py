"""快递助手 T09：连续追问、候选列表定位、澄清与短历史测试。

全部使用临时数据库和模拟模型，不调用真实课程 API，也不修改 packages.db。
"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core import dialogue, qa
from database import Base, Package
from services import list_qa_history, save_qa_history


class DialogueStateTests(unittest.TestCase):
    """只测上下文状态，不调用模型、不读写数据库。"""

    def setUp(self):
        self.state = {}
        self.records = [
            SimpleNamespace(id=7, station="东华路12号菜鸟驿站", pickup_code="6-3-A18"),
            SimpleNamespace(id=9, station="学府路8号菜鸟驿站", pickup_code="8-2-1024"),
            SimpleNamespace(id=11, station="校园服务中心驿站", pickup_code="B-002"),
        ]

    def test_second_uses_display_order_not_database_id(self):
        dialogue.remember_search(self.state, self.records)

        record_id, result = dialogue.resolve_second(self.state)

        self.assertEqual((record_id, result), (9, "ok"))
        self.assertTrue(dialogue.candidates_ready(self.state))
        self.assertEqual(dialogue.scope(self.state), dialogue.SCOPE_RECORD)

    def test_missing_and_expired_second(self):
        self.assertEqual(dialogue.resolve_second(self.state), (None, "expired"))

        dialogue.remember_search(self.state, self.records[:1])
        self.assertEqual(dialogue.resolve_second(self.state), (None, "missing"))

        dialogue.invalidate_search(self.state)
        self.assertEqual(dialogue.resolve_second(self.state), (None, "expired"))

    def test_search_change_invalidates_old_answer_and_history(self):
        dialogue.remember_search(self.state, self.records)
        dialogue.select_record(self.state, 7)
        dialogue.record_success(
            self.state, "取件码是多少？", {"answer": "6-3-A18", "evidence": ["6-3-A18"]}
        )
        self.state[dialogue.RESULT_KEY] = ("旧资料", "旧答案")

        dialogue.invalidate_search(self.state)

        self.assertFalse(dialogue.candidates_ready(self.state))
        self.assertEqual(dialogue.resolve_second(self.state), (None, "expired"))
        self.assertNotIn(dialogue.RESULT_KEY, self.state)
        self.assertEqual(dialogue.history(self.state), [])

    def test_clarify_list_switches_record_and_clears_old_context(self):
        dialogue.remember_search(self.state, self.records)
        dialogue.select_record(self.state, 7)
        self.state[dialogue.HISTORY_KEY] = [{"question": "旧问题"}]
        self.state[dialogue.HINT_KEY] = "6-3-A18"
        self.state[dialogue.RESULT_KEY] = ("旧资料", "旧答案")

        result = dialogue.choose_clarification(self.state, "list")

        self.assertEqual(result, "ok")
        self.assertEqual(self.state[dialogue.RECORD_KEY], 9)
        self.assertEqual(dialogue.scope(self.state), dialogue.SCOPE_RECORD)
        self.assertNotIn(dialogue.HISTORY_KEY, self.state)
        self.assertNotIn(dialogue.HINT_KEY, self.state)
        self.assertNotIn(dialogue.RESULT_KEY, self.state)

    def test_clarify_package_requires_clue_from_raw_text(self):
        dialogue.select_record(self.state, 7)
        raw_text = "取件码 6-3-A18，3 日内到东华路12号菜鸟驿站取件。"

        self.assertEqual(
            dialogue.choose_clarification(self.state, "package"), "package"
        )
        self.assertEqual(dialogue.pending(self.state), dialogue.PENDING_PACKAGE)

        self.assertFalse(dialogue.submit_package_clue(self.state, "9-9-9999", raw_text))
        self.assertEqual(dialogue.pending(self.state), dialogue.PENDING_PACKAGE)

        self.assertTrue(dialogue.submit_package_clue(self.state, "6-3-A18", raw_text))
        self.assertIsNone(dialogue.pending(self.state))
        self.assertEqual(dialogue.package_hint(self.state), "6-3-A18")

    def test_history_keeps_two_successful_rounds_only(self):
        answer = {"answer": "3日内", "evidence": ["3日内"]}
        no_evidence = {"answer": "无法从这份原文确认", "evidence": []}

        self.assertFalse(dialogue.record_success(self.state, "空证据", no_evidence))
        self.assertEqual(dialogue.history(self.state), [])

        for index in range(3):
            self.assertTrue(
                dialogue.record_success(self.state, f"问题{index}", answer)
            )

        self.assertEqual(
            [item["question"] for item in dialogue.history(self.state)],
            ["问题1", "问题2"],
        )

    def test_reset_topic_clears_context_and_requires_new_search(self):
        dialogue.remember_search(self.state, self.records)
        dialogue.select_record(self.state, 7)
        dialogue.record_success(
            self.state, "取件码是多少？", {"answer": "6-3-A18", "evidence": ["6-3-A18"]}
        )
        self.state[dialogue.HINT_KEY] = "6-3-A18"
        self.state[dialogue.PENDING_KEY] = dialogue.PENDING_SCOPE
        self.state["qa_question"] = "旧问题"

        dialogue.reset_topic(self.state)

        self.assertTrue(dialogue.needs_search(self.state))
        self.assertEqual(dialogue.candidates(self.state), [])
        self.assertEqual(dialogue.history(self.state), [])
        self.assertIsNone(self.state.get(dialogue.RECORD_KEY))
        self.assertIsNone(self.state.get("qa_question"))
        self.assertIsNone(dialogue.pending(self.state))

    def test_is_second_request(self):
        for text in ("第二个呢？", "第2份呢", "第二 个"):
            with self.subTest(text=text):
                self.assertTrue(dialogue.is_second_request(text))
        for text in ("取件码是多少？", "第一份呢"):
            with self.subTest(text=text):
                self.assertFalse(dialogue.is_second_request(text))


class DialogueRequestTests(unittest.TestCase):
    """验证追问线索确实进入了模型请求，且 T08 的引文校验没有退步。"""

    def setUp(self):
        self.temp_dir = TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "dialogue.db"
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

        self.raw_text = (
            "【菜鸟驿站】您有2个包裹：包裹一，取件码6-3-A18，3日内取件；"
            "包裹二，取件码B-002，7日内取件。"
        )
        with self.Session() as db:
            package = Package(
                user_id=1,
                tracking_number="SF001",
                station="东华路12号菜鸟驿站",
                recipient="李华",
                pickup_code="6-3-A18",
                deadline="3日内",
                raw_text=self.raw_text,
                source="ai_sms",
            )
            db.add(package)
            db.commit()
            self.record_id = package.id

    def tearDown(self):
        self.session_patch.stop()
        self.engine.dispose()
        self.temp_dir.cleanup()

    def reply(self, requests, answer):
        def _reply(**kwargs):
            requests.append(json.loads(kwargs["messages"][1]["content"]))
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=json.dumps(
                                {
                                    "answer": answer,
                                    "evidence": [answer],
                                    "uncertainty": "",
                                },
                                ensure_ascii=False,
                            )
                        )
                    )
                ]
            )

        return _reply

    def test_history_and_package_hint_reach_model(self):
        requests = []
        client = Mock()
        client.chat.completions.create.side_effect = self.reply(requests, "3日内")
        history = [
            {
                "question": "包裹一（6-3-A18）什么时候取件？",
                "answer": "3日内",
                "package_hint": "6-3-A18",
            }
        ]

        with patch.object(qa, "_get_client_and_model", return_value=(client, "mock")):
            _, result = qa.answer_from_document(
                self.record_id,
                "那什么时候取件？",
                1,
                history=history,
                package_hint="6-3-A18",
            )

        self.assertEqual(requests[0]["raw_text"], self.raw_text)
        self.assertEqual(requests[0]["question"], "那什么时候取件？")
        self.assertEqual(requests[0]["history"], history)
        self.assertEqual(requests[0]["package_hint"], "6-3-A18")
        self.assertEqual(result["evidence"], ["3日内"])

    def test_same_followup_uses_previous_package_clue(self):
        requests = []

        def reply_by_clue(**kwargs):
            request = json.loads(kwargs["messages"][1]["content"])
            requests.append(request)
            quote = "7日内" if request.get("package_hint") == "B-002" else "3日内"
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=json.dumps(
                                {"answer": quote, "evidence": [quote], "uncertainty": ""},
                                ensure_ascii=False,
                            )
                        )
                    )
                ]
            )

        client = Mock()
        client.chat.completions.create.side_effect = reply_by_clue
        with patch.object(qa, "_get_client_and_model", return_value=(client, "mock")):
            answers = []
            for hint in ("6-3-A18", "B-002"):
                _, result = qa.answer_from_document(
                    self.record_id, "那什么时候取件？", 1, package_hint=hint
                )
                answers.append(result["answer"])

        self.assertEqual(answers, ["3日内", "7日内"])
        self.assertEqual(
            [request["package_hint"] for request in requests], ["6-3-A18", "B-002"]
        )

    def test_without_context_keeps_t08_request_shape(self):
        requests = []
        client = Mock()
        client.chat.completions.create.side_effect = self.reply(requests, "6-3-A18")

        with patch.object(qa, "_get_client_and_model", return_value=(client, "mock")):
            qa.answer_from_document(self.record_id, "取件码是什么？", 1)

        self.assertEqual(set(requests[0]), {"raw_text", "question"})

    def test_fake_evidence_still_rejected(self):
        client = Mock()
        client.chat.completions.create.return_value = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=json.dumps(
                            {
                                "answer": "明天到",
                                "evidence": ["从未出现的引文"],
                                "uncertainty": "",
                            },
                            ensure_ascii=False,
                        )
                    )
                )
            ]
        )

        with patch.object(qa, "_get_client_and_model", return_value=(client, "mock")):
            with self.assertRaisesRegex(qa.QAError, "不属于原文"):
                qa.answer_from_document(self.record_id, "什么时候到？", 1)


class QAHistoryStoreTests(unittest.TestCase):
    """问答留档：只记录有引文的成功回答，并按资料取最近两轮。"""

    def setUp(self):
        self.temp_dir = TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "history.db"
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

    def tearDown(self):
        self.engine.dispose()
        self.temp_dir.cleanup()

    def test_keeps_latest_two_rounds_in_order(self):
        with self.Session() as db:
            for index in range(3):
                saved = save_qa_history(
                    db,
                    1,
                    5,
                    f"问题{index}",
                    {
                        "answer": f"答案{index}",
                        "evidence": [f"答案{index}"],
                        "uncertainty": "",
                    },
                )
                self.assertIsNotNone(saved)

            rows = list_qa_history(db, 1, 5, limit=2)

            self.assertEqual([row.question for row in rows], ["问题1", "问题2"])
            self.assertEqual([row.answer for row in rows], ["答案1", "答案2"])

    def test_answer_without_evidence_is_not_saved(self):
        with self.Session() as db:
            saved = save_qa_history(
                db,
                1,
                5,
                "空证据",
                {"answer": "无法从这份原文确认", "evidence": [], "uncertainty": ""},
            )

            self.assertIsNone(saved)
            self.assertEqual(list_qa_history(db, 1, 5), [])

    def test_history_is_scoped_to_package(self):
        with self.Session() as db:
            for package_id in (5, 6):
                save_qa_history(
                    db,
                    1,
                    package_id,
                    f"资料{package_id}",
                    {"answer": "3日内", "evidence": ["3日内"], "uncertainty": ""},
                )

            rows = list_qa_history(db, 1, 5, limit=2)

            self.assertEqual([row.question for row in rows], ["资料5"])


if __name__ == "__main__":
    unittest.main()
