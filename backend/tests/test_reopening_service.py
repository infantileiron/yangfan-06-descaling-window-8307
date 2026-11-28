"""服务层集成测试：用 SQLite 内存库替换真实关系库，验证完整交班链路。"""

import os
import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# settings 在导入时即读取环境变量，先给占位值，测试中再替换 Session。
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("JWT_SECRET", "test-secret")

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlalchemy.orm import sessionmaker

from src.business.reopening_demo import HANDOFF_AT, LATE_REPORT
from src.models.base import Base
from src.models.reopening import FieldObservation, ReopeningReport
from src.services import audit, reopening


class ReopeningServiceTests(unittest.TestCase):
    def setUp(self):
        # 替换全局 Session，使服务层落到独立的内存 SQLite；
        # StaticPool 让所有会话共享同一连接，内存表才不会随连接消失。
        engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(engine)
        test_session = sessionmaker(engine, expire_on_commit=False)
        # 各服务模块在导入时即绑定 Session，需分别替换。
        self._old_sessions = {reopening: reopening.Session, audit: audit.Session}
        reopening.Session = test_session
        audit.Session = test_session
        self.engine = engine

    def tearDown(self):
        reopening.Session = self._old_sessions[reopening]
        audit.Session = self._old_sessions[audit]
        self.engine.dispose()

    def test_seed_handoff_rerun_and_late_report(self):
        added = reopening.seed_demo("analyst@demo.local")
        self.assertGreater(added, 0)
        # 重复播种应幂等，不产生重复记录。
        self.assertEqual(reopening.seed_demo("analyst@demo.local"), 0)
        observations = reopening.list_observations()
        self.assertTrue(any(o["kind"] == "inspection" for o in observations))
        self.assertTrue(any(o["received_at"] > HANDOFF_AT.isoformat() for o in observations))

        point_ids = ["QL-P01", "QL-P02", "QL-P03", "QL-P04"]
        first = reopening.handoff_report(HANDOFF_AT, "reviewer@demo.local", point_ids)
        # 重跑旧班次：同样的接收快照 -> 行内容完全一致。
        second = reopening.handoff_report(HANDOFF_AT, "reviewer@demo.local", point_ids)
        self.assertEqual(first["rows"], second["rows"])
        self.assertEqual(first["sample_size"], second["sample_size"])
        self.assertGreaterEqual(first["censored"], 1)
        by_point = {row["point_id"]: row for row in first["rows"]}
        # 交班时四个点位都未开放；P04 的开放是补报，旧班次仍给出估计而非已开放。
        self.assertEqual(set(by_point), set(point_ids))
        self.assertIsNotNone(by_point["QL-P01"]["remaining_minutes"])

        # 新一班纳入补报：P04 已开放，不再作为待估点位。
        next_rows = reopening.handoff_report(LATE_REPORT, "reviewer@demo.local", ["QL-P01"])["rows"]
        self.assertEqual([row["point_id"] for row in next_rows], ["QL-P01"])

        reports = reopening.list_reports()
        self.assertEqual(len(reports), 3)

    def test_unknown_point_rejected(self):
        reopening.seed_demo("analyst@demo.local")
        with self.assertRaises(Exception) as ctx:
            reopening.handoff_report(HANDOFF_AT, "x", ["NOT-EXIST"])
        self.assertEqual(ctx.exception.status_code, 422)

    def test_invalid_handoff_timestamp(self):
        with self.assertRaises(Exception) as ctx:
            reopening.parse_handoff("not-a-time")
        self.assertEqual(ctx.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()
