"""多用户改造回归测试：账号隔离、登录锁定、AI 配额、分页导出、软删除与管理员。"""
import os
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from openpyxl import load_workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import core.qa as qa
from core import auth, quota
from database import AIUsage, Base, LoginAttempt, Package, QAHistory, SessionLocal, User
from services import (
    VersionConflictError,
    admin_overview,
    build_packages_excel,
    complete_package,
    count_packages,
    create_package,
    delete_package,
    delete_user_and_data,
    export_all_packages,
    get_package,
    list_deleted_packages,
    list_calendar_records,
    list_packages,
    list_qa_candidates,
    list_users_with_stats,
    package_status_counts,
    restore_package,
    search_packages,
    update_package,
)


class DbTestCase(unittest.TestCase):
    """每个测试用独立的临时 SQLite 库，不碰项目数据。"""

    def setUp(self):
        self.temp_dir = TemporaryDirectory()
        db_path = Path(self.temp_dir.name) / "test.db"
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
        self.env = patch.dict(
            os.environ,
            {"INVITE_CODE": "class-code", "AI_DAILY_LIMIT": "3"},
        )
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.engine.dispose()
        self.temp_dir.cleanup()

    def make_user(
        self, username="alice", password="pass1234", invite="", student_id=None
    ):
        with self.Session() as db:
            user, problem = auth.register_user(
                db,
                username,
                password,
                invite,
                display_name=f"{username}同学",
                student_id=student_id or f"S-{username}",
            )
            self.assertIsNone(problem)
            self.assertIsNotNone(user)
            return user

    def make_package(
        self,
        user_id,
        tracking_number="SF1",
        station="驿站A",
        pickup_code="A1",
        raw_text=None,
    ):
        with self.Session() as db:
            return create_package(
                db,
                user_id,
                tracking_number,
                station,
                pickup_code,
                raw_text=raw_text,
            )


class SessionConfigTests(unittest.TestCase):
    def test_app_session_keeps_attributes_after_commit(self):
        """登录/注册出 with 块后还要读 user.status，会话不能提交即过期。"""
        self.assertFalse(SessionLocal.kw.get("expire_on_commit", True))


class IsolationTests(DbTestCase):
    def test_packages_are_private_to_owner(self):
        alice = self.make_user("alice")
        bob = self.make_user("bob", invite="class-code")
        alice_pkg = self.make_package(alice.id, "SF-ALICE", "东门驿站", "A-100")
        bob_pkg = self.make_package(bob.id, "SF-BOB", "西门驿站", "B-200")

        with self.Session() as db:
            self.assertEqual([p.id for p in list_packages(db, bob.id)], [bob_pkg.id])
            self.assertEqual(count_packages(db, bob.id), 1)
            self.assertEqual(search_packages(db, bob.id, "SF-ALICE"), [])
            self.assertIsNone(get_package(db, bob.id, alice_pkg.id))
            self.assertIsNone(
                update_package(db, bob.id, alice_pkg.id, expected_version=1, station="篡改")
            )
            self.assertFalse(delete_package(db, bob.id, alice_pkg.id))
            self.assertIsNotNone(get_package(db, alice.id, alice_pkg.id))

        with self.Session() as db:
            raw = db.get(Package, alice_pkg.id)
            self.assertIsNone(raw.deleted_at)
            self.assertEqual(raw.station, "东门驿站")

    def test_qa_cannot_read_other_users_record(self):
        alice = self.make_user("alice")
        bob = self.make_user("bob", invite="class-code")
        alice_pkg = self.make_package(alice.id, "SF-ALICE", "东门驿站", "A-100")

        with patch.object(qa, "SessionLocal", self.Session):
            self.assertIsNone(qa.get_job(alice_pkg.id, bob.id))
            record = qa.get_job(alice_pkg.id, alice.id)
            self.assertIsNotNone(record)
            self.assertEqual(record["id"], alice_pkg.id)


class LoginProtectionTests(DbTestCase):
    def test_locks_after_five_failures_and_reset_unlocks(self):
        user = self.make_user("alice", "oldpass123")

        with self.Session() as db:
            for _ in range(4):
                auth.register_login_failure(db, "alice")
            self.assertEqual(auth.login_lock_seconds(db, "alice"), 0)

            auth.register_login_failure(db, "alice")
            self.assertGreater(auth.login_lock_seconds(db, "alice"), 0)

            self.assertIsNone(auth.reset_password(db, user.id, "newpass123"))
            self.assertEqual(auth.login_lock_seconds(db, "alice"), 0)
            self.assertIsNotNone(auth.authenticate(db, "alice", "newpass123"))
            self.assertIsNone(auth.authenticate(db, "alice", "oldpass123"))

    def test_successful_login_clears_failure_record(self):
        self.make_user("alice", "pass1234")

        with self.Session() as db:
            for _ in range(3):
                auth.register_login_failure(db, "alice")
            self.assertIsNotNone(auth.authenticate(db, "alice", "pass1234"))
            auth.clear_login_failures(db, "alice")
            self.assertEqual(
                db.query(LoginAttempt).filter(LoginAttempt.username == "alice").count(),
                0,
            )
            self.assertEqual(auth.login_lock_seconds(db, "alice"), 0)


class QuotaTests(DbTestCase):
    def test_limit_is_per_user_and_persistent(self):
        alice = self.make_user("alice")
        bob = self.make_user("bob", invite="class-code")

        with self.Session() as db:
            self.assertEqual(quota.consume(db, alice.id), 2)
            self.assertEqual(quota.consume(db, alice.id), 1)
            self.assertEqual(quota.consume(db, alice.id), 0)
            with self.assertRaises(quota.QuotaExceeded):
                quota.consume(db, alice.id)
            self.assertEqual(quota.remaining(db, alice.id), 0)

            self.assertEqual(quota.consume(db, bob.id), 2)
            self.assertEqual(quota.remaining(db, bob.id), 2)

    def test_zero_limit_disables_ai(self):
        alice = self.make_user("alice")
        with patch.dict(os.environ, {"AI_DAILY_LIMIT": "0"}):
            with self.Session() as db:
                with self.assertRaises(quota.QuotaExceeded):
                    quota.consume(db, alice.id)

    def test_refund_returns_failed_call(self):
        alice = self.make_user("alice")
        with self.Session() as db:
            self.assertEqual(quota.consume(db, alice.id), 2)
            quota.refund(db, alice.id)
            self.assertEqual(quota.remaining(db, alice.id), 3)

            # 计数为 0 时再退款不会变成负数
            quota.refund(db, alice.id)
            self.assertEqual(quota.remaining(db, alice.id), 3)

            quota.consume(db, alice.id)
            quota.consume(db, alice.id)
            quota.consume(db, alice.id)
            self.assertEqual(quota.remaining(db, alice.id), 0)


class PagingExportTests(DbTestCase):
    def test_pagination_covers_all_records_without_duplicates(self):
        alice = self.make_user("alice")
        for index in range(25):
            self.make_package(
                alice.id,
                tracking_number=f"SF{index:03d}",
                station=f"驿站{index}",
                pickup_code=f"C-{index:03d}",
            )

        seen = set()
        with self.Session() as db:
            self.assertEqual(count_packages(db, alice.id), 25)
            for offset in (0, 10, 20):
                page = list_packages(db, alice.id, limit=10, offset=offset)
                seen.update(pkg.id for pkg in page)
            self.assertEqual(len(seen), 25)

    def test_excel_export_headers_rows_and_soft_delete(self):
        alice = self.make_user("alice")
        first = self.make_package(alice.id, "SF001", "驿站A", "A-1")
        self.make_package(alice.id, "SF002", "驿站B", "B-2")

        with self.Session() as db:
            records = list_packages(db, alice.id)
            sheet = load_workbook(BytesIO(build_packages_excel(records))).active
            self.assertEqual(sheet.max_row, 3)
            self.assertEqual(sheet.cell(row=1, column=1).value, "编号")
            export = load_workbook(BytesIO(export_all_packages(db))).active
            self.assertEqual(export.cell(row=1, column=1).value, "用户")
            self.assertEqual(export.cell(row=2, column=1).value, "alice")
            self.assertEqual(export.max_row, 3)

            delete_package(db, alice.id, first.id)

            filtered = load_workbook(BytesIO(export_all_packages(db))).active
            self.assertEqual(filtered.max_row, 2)
            self.assertEqual(admin_overview(db)["packages"], 1)


class SoftDeleteAndVersionTests(DbTestCase):
    def test_delete_hides_record_and_admin_can_restore(self):
        alice = self.make_user("alice")
        pkg = self.make_package(alice.id, "SF001", "驿站A", "A-1")

        with self.Session() as db:
            self.assertTrue(delete_package(db, alice.id, pkg.id))
            self.assertEqual(count_packages(db, alice.id), 0)
            self.assertEqual(list_packages(db, alice.id), [])
            self.assertEqual(search_packages(db, alice.id, "SF001"), [])
            self.assertIsNone(get_package(db, alice.id, pkg.id))
            self.assertIsNotNone(db.get(Package, pkg.id).deleted_at)
            self.assertEqual(len(list_deleted_packages(db)), 1)

        with patch.object(qa, "SessionLocal", self.Session):
            self.assertIsNone(qa.get_job(pkg.id, alice.id))

        with self.Session() as db:
            self.assertTrue(restore_package(db, pkg.id))
            self.assertEqual(count_packages(db, alice.id), 1)
            self.assertEqual(list_deleted_packages(db), [])

    def test_stale_edit_is_rejected(self):
        alice = self.make_user("alice")
        pkg = self.make_package(alice.id, "SF001", "驿站A", "A-1")
        base_version = pkg.version

        with self.Session() as db:
            update_package(
                db, alice.id, pkg.id, expected_version=base_version, station="驿站B"
            )
            self.assertEqual(get_package(db, alice.id, pkg.id).station, "驿站B")
            with self.assertRaises(VersionConflictError):
                update_package(
                    db, alice.id, pkg.id, expected_version=base_version, station="旧值"
                )

    def test_complete_package_invalidates_old_edit_version(self):
        alice = self.make_user("alice")
        pkg = self.make_package(alice.id, "SF001", "驿站A", "A-1")

        with self.Session() as db:
            stale_version = get_package(db, alice.id, pkg.id).version
            complete_package(db, alice.id, pkg.id)
            with self.assertRaises(VersionConflictError):
                update_package(
                    db,
                    alice.id,
                    pkg.id,
                    expected_version=stale_version,
                    station="覆盖",
                )


class ProjectionQueryTests(DbTestCase):
    def test_counts_calendar_and_qa_candidates_are_lightweight(self):
        alice = self.make_user("alice")
        keep = self.make_package(
            alice.id, "SF001", "驿站A", "A-1", raw_text="凭取件码领取"
        )
        self.make_package(alice.id, "SF002", "驿站B", "B-2", raw_text="   ")
        done = self.make_package(
            alice.id, "SF003", "驿站C", "C-3", raw_text="已完成"
        )
        removed = self.make_package(
            alice.id, "SF004", "驿站D", "D-4", raw_text="已删除"
        )

        with self.Session() as db:
            complete_package(db, alice.id, done.id)
            delete_package(db, alice.id, removed.id)

        with self.Session() as db:
            self.assertEqual(
                package_status_counts(db, alice.id),
                {"pending": 2, "completed": 1, "total": 3},
            )

            calendar_rows = list_calendar_records(db, alice.id)
            self.assertEqual(len(calendar_rows), 3)
            self.assertFalse(hasattr(calendar_rows[0], "raw_text"))
            self.assertEqual(
                sorted(row.station for row in calendar_rows),
                ["驿站A", "驿站B", "驿站C"],
            )

            qa_rows = list_qa_candidates(db, alice.id)
            self.assertEqual([row.id for row in qa_rows], [done.id, keep.id])


class AdminTests(DbTestCase):
    def test_first_user_is_admin_and_stats_exclude_deleted(self):
        admin = self.make_user("boss", "admin123")
        bob = self.make_user("bob", "bob12345", invite="class-code")
        self.assertEqual(admin.role, "admin")
        self.assertEqual(bob.role, "user")

        self.make_package(admin.id, "SF001", "驿站A", "A-1")
        deleted = self.make_package(bob.id, "SF002", "驿站B", "B-2")
        self.make_package(bob.id, "SF003", "驿站C", "C-3")

        with self.Session() as db:
            delete_package(db, bob.id, deleted.id)
            overview = admin_overview(db)
            self.assertEqual(overview["users"], 2)
            self.assertEqual(overview["packages"], 2)

            stats = {
                user.username: count for user, count in list_users_with_stats(db)
            }
            self.assertEqual(stats, {"boss": 1, "bob": 1})

    def test_delete_user_removes_account_and_all_data(self):
        admin = self.make_user("boss", "admin123")
        bob = self.make_user("bob", "bob12345", invite="class-code")
        self.make_package(bob.id, "SF-BOB", "驿站A", "B-1")
        self.make_package(admin.id, "SF-BOSS", "驿站B", "A-1")

        with self.Session() as db:
            quota.consume(db, bob.id)
            db.add(
                QAHistory(
                    user_id=bob.id,
                    package_id=1,
                    question="到哪了",
                    answer="驿站A",
                    evidence="[]",
                )
            )
            db.commit()
            auth.register_login_failure(db, "bob")

            self.assertTrue(delete_user_and_data(db, bob.id))
            self.assertIsNone(db.get(User, bob.id))
            self.assertEqual(
                db.query(Package).filter(Package.user_id == bob.id).count(), 0
            )
            self.assertEqual(
                db.query(QAHistory).filter(QAHistory.user_id == bob.id).count(), 0
            )
            self.assertEqual(
                db.query(AIUsage).filter(AIUsage.user_id == bob.id).count(), 0
            )
            self.assertEqual(
                db.query(LoginAttempt)
                .filter(LoginAttempt.username == "bob")
                .count(),
                0,
            )
            # 其他用户的数据不受影响
            self.assertIsNotNone(db.get(User, admin.id))
            self.assertEqual(count_packages(db, admin.id), 1)

            # 重复删除返回 False
            self.assertFalse(delete_user_and_data(db, bob.id))

    def test_same_student_can_register_more_accounts_directly(self):
        admin = self.make_user("boss", "admin123")
        bob = self.make_user("bob", "bob12345", invite="class-code")
        self.assertEqual(admin.status, "active")
        self.assertEqual(bob.status, "active")
        self.assertEqual(bob.display_name, "bob同学")
        self.assertEqual(bob.student_id, "S-bob")

        # 同一学号再注册第二个账号：不再审核，注册后直接可用
        dup = self.make_user(
            "bob2", "bob12345", invite="class-code", student_id="S-bob"
        )
        self.assertEqual(dup.status, "active")

        with self.Session() as db:
            self.assertEqual(auth.pending_count(db), 0)
            again = auth.authenticate(db, "bob2", "bob12345")
            self.assertIsNotNone(again)
            self.assertEqual(again.status, "active")

            # 管理员仍可事后停用和恢复
            self.assertIsNone(auth.set_user_status(db, dup.id, "disabled"))
            self.assertEqual(db.get(User, dup.id).status, "disabled")
            self.assertIsNone(auth.set_user_status(db, dup.id, "active"))
            self.assertEqual(db.get(User, dup.id).status, "active")
            self.assertIsNotNone(auth.set_user_status(db, dup.id, "unknown"))

    def test_registration_only_needs_username_and_password(self):
        self.make_user("boss", "admin123")
        with self.Session() as db:
            # 姓名、学号都不填也能注册
            user, problem = auth.register_user(
                db, "carol", "carol1234", "class-code", "", ""
            )
            self.assertIsNone(problem)
            self.assertIsNotNone(user)
            self.assertEqual(user.display_name, "")
            self.assertEqual(user.student_id, "")
            self.assertEqual(user.status, "active")

            # 邀请码仍然有效
            user, problem = auth.register_user(
                db, "dave", "dave1234", "wrong-code", "", ""
            )
            self.assertIsNone(user)
            self.assertEqual(problem, "邀请码不正确")


if __name__ == "__main__":
    unittest.main()
