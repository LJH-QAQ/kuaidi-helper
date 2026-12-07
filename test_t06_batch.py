"""快递助手 T06：Excel 解析、整批校验、精确去重与事务回滚测试。"""
import unittest
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

from openpyxl import Workbook
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from core.excel_importer import (
    IMPORT_FIELDS,
    ImportValidationError,
    parse_excel,
    parse_excel_with_sheet,
    validate_rows,
)
from database import Base, Package
from services import create_package, import_packages


def sample(index: int, **overrides) -> dict:
    row = {
        "tracking_number": f"SF{index:06d}",
        "station": f"驿站{index}",
        "recipient": f"收件人{index}",
        "pickup_code": f"CODE-{index}",
        "deadline": "3日内",
        "raw_text": f"第{index}条原始短信,含\"引号\"\n以及换行",
        "source": "excel",
    }
    row.update(overrides)
    return row


def excel_bytes(rows=(), header=IMPORT_FIELDS) -> bytes:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "快递资料"
    worksheet.append(list(header))
    for row in rows:
        worksheet.append([row.get(name) for name in IMPORT_FIELDS])
    output = BytesIO()
    workbook.save(output)
    return output.getvalue()


class ExcelImporterTests(unittest.TestCase):
    def test_parse_preserves_comma_quote_and_newline(self):
        content = excel_bytes([sample(index) for index in range(1, 21)])

        sheet_name, rows = parse_excel_with_sheet(content)

        self.assertEqual(sheet_name, "快递资料")
        self.assertEqual(len(rows), 20)
        self.assertEqual(rows, parse_excel(content))
        self.assertEqual(rows[0]["raw_text"], sample(1)["raw_text"])
        self.assertIn("\n", rows[0]["raw_text"])

    def test_wrong_and_duplicate_headers_are_rejected(self):
        header = list(IMPORT_FIELDS)
        header[1] = header[0]

        with self.assertRaises(ImportValidationError) as caught:
            parse_excel(excel_bytes([sample(1)], header=header))

        message = str(caught.exception)
        self.assertIn("重复列名", message)
        self.assertIn("表头必须按顺序", message)

    def test_formula_cell_is_rejected(self):
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.append(list(IMPORT_FIELDS))
        worksheet.append([sample(1).get(name) for name in IMPORT_FIELDS])
        worksheet["A2"] = "=1+1"
        output = BytesIO()
        workbook.save(output)

        with self.assertRaisesRegex(ImportValidationError, "公式单元格"):
            parse_excel(output.getvalue())

    def test_merged_cell_is_rejected(self):
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.append(list(IMPORT_FIELDS))
        worksheet.append([sample(1).get(name) for name in IMPORT_FIELDS])
        worksheet.merge_cells("A2:B2")
        output = BytesIO()
        workbook.save(output)

        with self.assertRaisesRegex(ImportValidationError, "合并单元格"):
            parse_excel(output.getvalue())

    def test_middle_blank_row_is_kept_for_validation(self):
        workbook = Workbook()
        worksheet = workbook.active
        worksheet.append(list(IMPORT_FIELDS))
        worksheet.append([sample(1).get(name) for name in IMPORT_FIELDS])
        worksheet.append([None] * len(IMPORT_FIELDS))
        worksheet.append([sample(2).get(name) for name in IMPORT_FIELDS])
        output = BytesIO()
        workbook.save(output)
        rows = parse_excel(output.getvalue())

        self.assertEqual(len(rows), 3)
        with self.assertRaises(ImportValidationError) as caught:
            validate_rows(rows)
        self.assertIn("第 3 行 · 整行为空", str(caught.exception))

    def test_only_header_has_clear_result(self):
        rows = parse_excel(excel_bytes())

        self.assertEqual(rows, [])
        with self.assertRaisesRegex(ImportValidationError, "没有可导入的资料"):
            validate_rows(rows)

    def test_missing_raw_text_and_number_are_not_repaired(self):
        rows = [sample(index) for index in range(1, 9)]
        rows[1]["deadline"] = 3
        rows[7]["raw_text"] = None
        original = [dict(row) for row in rows]

        with self.assertRaises(ImportValidationError) as caught:
            validate_rows(rows)

        message = str(caught.exception)
        self.assertIn("第 3 行 · 取件时限应为文本", message)
        self.assertIn("第 9 行 · 原始短信不能为空", message)
        self.assertEqual(rows, original)

    def test_validation_errors_pinpoint_sheet_row_and_field(self):
        # T11 选做：第 8 条资料缺原文 → 工作表第 9 行（第一行是表头）
        rows = [sample(index) for index in range(1, 8)]
        rows.append(sample(8, raw_text=None))

        with self.assertRaises(ImportValidationError) as caught:
            validate_rows(rows, sheet_name="快递资料")

        message = str(caught.exception)
        self.assertIn("工作表「快递资料」第 9 行 · 原始短信不能为空", message)
        self.assertNotIn("第 10 行", message)


class BatchImportTests(unittest.TestCase):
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

    def tearDown(self):
        self.engine.dispose()
        self.temp_dir.cleanup()

    def test_import_then_repeat_skips_all_seven_field_duplicates(self):
        rows = [sample(1), sample(1), sample(2)]
        with self.Session() as db:
            first = import_packages(db, 1, rows)
            second = import_packages(db, 1, rows)

            self.assertEqual(
                first,
                {"added": 2, "skipped": 1, "before": 0, "after": 2},
            )
            self.assertEqual(
                second,
                {"added": 0, "skipped": 3, "before": 2, "after": 2},
            )
            self.assertEqual(db.query(Package).count(), 2)

    def test_same_station_with_different_source_can_be_saved(self):
        rows = [sample(1), sample(1, source="another_source")]

        with self.Session() as db:
            result = import_packages(db, 1, rows)

            self.assertEqual(result["added"], 2)
            self.assertEqual(result["skipped"], 0)
            self.assertEqual(db.query(Package).count(), 2)

    def test_invalid_row_prevents_whole_batch(self):
        rows = [sample(1), sample(2, raw_text=None)]

        with self.Session() as db:
            with self.assertRaises(ImportValidationError):
                import_packages(db, 1, rows)
            self.assertEqual(db.query(Package).count(), 0)

    def test_database_error_rolls_back_partial_inserts(self):
        with self.engine.begin() as connection:
            connection.exec_driver_sql(
                """
                CREATE TRIGGER fail_second_pickup
                BEFORE INSERT ON packages
                WHEN NEW.pickup_code = 'FAIL'
                BEGIN
                    SELECT RAISE(ABORT, 'intentional test failure');
                END
                """
            )

        with self.Session() as db:
            import_packages(db, 1, [sample(0)])
            with self.assertRaises(IntegrityError):
                import_packages(
                    db,
                    1,
                    [sample(1), sample(2, pickup_code="FAIL")],
                )
            self.assertEqual(db.query(Package).count(), 1)
            self.assertEqual(
                db.query(Package).filter_by(pickup_code="CODE-1").count(),
                0,
            )

    def test_original_single_save_still_works(self):
        row = sample(1)
        with self.Session() as db:
            package = create_package(
                db=db,
                user_id=1,
                tracking_number=row["tracking_number"],
                station=row["station"],
                recipient=row["recipient"],
                pickup_code=row["pickup_code"],
                deadline=row["deadline"],
                source=row["source"],
                raw_text=row["raw_text"],
            )

            self.assertIsNotNone(package.id)
            self.assertEqual(db.query(Package).count(), 1)
            self.assertEqual(package.raw_text, row["raw_text"])


if __name__ == "__main__":
    unittest.main()
