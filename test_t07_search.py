"""快递助手 T07：关键词、驿站及组合检索测试。"""
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from database import Base, Package
from services import search_packages


class PackageSearchTests(unittest.TestCase):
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
        rows = [
            {
                "tracking_number": "SF100%_\\A",
                "station": "东华路12号菜鸟驿站",
                "recipient": "Alice",
                "pickup_code": "A-001",
                "deadline": "3日内",
                "raw_text": "请凭 AlphaCode 取件",
                "source": "excel",
            },
            {
                "tracking_number": "SF200",
                "station": "北京市海淀区驿站",
                "recipient": "南山公司",
                "pickup_code": "B-002",
                "deadline": "hidden-deadline",
                "raw_text": "普通短信",
                "source": "manual",
            },
            {
                "tracking_number": "SF300",
                "station": "校园服务中心驿站",
                "recipient": "Bob",
                "pickup_code": "C-003",
                "deadline": "3日内",
                "raw_text": "货架 北区",
                "source": "excel",
            },
            {
                "tracking_number": "SF400",
                "station": "东华路分店",
                "recipient": "Carol",
                "pickup_code": "D-004",
                "deadline": "3日内",
                "raw_text": "另一个包裹",
                "source": "manual",
            },
        ]
        with self.Session() as db:
            db.add_all([Package(user_id=1, **row) for row in rows])
            db.commit()

    def tearDown(self):
        self.engine.dispose()
        self.temp_dir.cleanup()

    def search(self, keyword="", station=""):
        with self.Session() as db:
            return search_packages(db, 1, keyword=keyword, station=station)

    def test_keyword_searches_business_fields_and_raw_text(self):
        cases = (
            ("SF200", ["SF200"]),
            ("alice", ["SF100%_\\A"]),
            ("C-003", ["SF300"]),
            ("alphacode", ["SF100%_\\A"]),
            ("东华路12号", ["SF100%_\\A"]),
        )
        for keyword, expected in cases:
            with self.subTest(keyword=keyword):
                self.assertEqual(
                    [pkg.tracking_number for pkg in self.search(keyword=keyword)],
                    expected,
                )
        self.assertEqual(self.search(keyword="hidden-deadline"), [])

    def test_keyword_is_a_literal_contiguous_match(self):
        self.assertEqual(len(self.search(keyword="货架 北区")), 1)
        self.assertEqual(self.search(keyword="货架  北区"), [])
        for keyword in ("%", "_", "\\", "100%_\\A"):
            with self.subTest(keyword=keyword):
                self.assertEqual(
                    [pkg.tracking_number for pkg in self.search(keyword=keyword)],
                    ["SF100%_\\A"],
                )

    def test_station_only_searches_station_field(self):
        self.assertEqual(self.search(station="南山"), [])
        self.assertEqual(
            [pkg.tracking_number for pkg in self.search(station=" 北京 ")],
            ["SF200"],
        )

    def test_keyword_and_station_use_and_and_id_desc(self):
        results = self.search(keyword=" SF ", station=" 东华路 ")
        self.assertEqual(
            [pkg.tracking_number for pkg in results],
            ["SF400", "SF100%_\\A"],
        )
        self.assertEqual(self.search(keyword="Alice", station="校园"), [])

    def test_blank_conditions_return_nothing_and_do_not_modify_data(self):
        with self.Session() as db:
            before = db.query(Package).count()
            self.assertEqual(search_packages(db, 1, "  ", "\t"), [])
            self.assertEqual(db.query(Package).count(), before)
            self.assertEqual(db.query(Package).count(), 4)


if __name__ == "__main__":
    unittest.main()
