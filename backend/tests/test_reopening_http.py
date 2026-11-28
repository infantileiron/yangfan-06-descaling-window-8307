"""端到端 HTTP 测试：内存 SQLite + 依赖覆盖，验证剩余时间估计接口链路。"""

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("JWT_SECRET", "test-secret")

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from src.business.reopening_demo import HANDOFF_AT, LATE_REPORT
from src.main import app
from src.models.audit import Event
from src.models.base import Base
from src.models.reopening import FieldObservation, ReopeningReport
from src.routes.dependencies import current_account
from src.services import audit, reopening


class ReopeningHttpTests(unittest.TestCase):
    def setUp(self):
        engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(
            engine,
            tables=[FieldObservation.__table__, ReopeningReport.__table__, Event.__table__],
        )
        test_session = sessionmaker(engine, expire_on_commit=False)
        self._old = {reopening: reopening.Session, audit: audit.Session}
        reopening.Session = test_session
        audit.Session = test_session

        self.account = type("A", (), {"email": "reviewer@demo.local", "role": "reviewer"})()
        app.dependency_overrides[current_account] = lambda: self.account
        self.client = TestClient(app)

    def tearDown(self):
        app.dependency_overrides.clear()
        reopening.Session = self._old[reopening]
        audit.Session = self._old[audit]

    def test_full_handoff_flow_over_http(self):
        # 无记录时先看空列表。
        self.assertEqual(self.client.get("/api/reopening/observations").json(), [])

        # 复核员无权播种（仅分析员）。
        self.account.role = "reviewer"
        denied = self.client.post("/api/reopening/seed")
        self.assertEqual(denied.status_code, 403)

        # 切到分析员播种演示现场记录。
        self.account.role = "analyst"
        seeded = self.client.post("/api/reopening/seed")
        self.assertEqual(seeded.status_code, 201)
        self.assertGreater(seeded.json()["ingested"], 0)

        observations = self.client.get("/api/reopening/observations").json()
        self.assertTrue(any(o["kind"] == "inspection" for o in observations))

        # 生成交班估计（任意登录角色均可）。
        self.account.role = "viewer"
        payload = {"handoff_at": HANDOFF_AT.isoformat(),
                   "point_ids": ["QL-P01", "QL-P02", "QL-P03", "QL-P04"]}
        first = self.client.post("/api/reopening/reports", json=payload)
        self.assertEqual(first.status_code, 201, first.text)
        first_body = first.json()
        by_point = {row["point_id"]: row for row in first_body["rows"]}
        self.assertEqual(set(by_point), set(payload["point_ids"]))
        self.assertIsNotNone(by_point["QL-P01"]["remaining_minutes"])

        # 重跑旧班次：同样的接收快照，行内容必须一致。
        second = self.client.post("/api/reopening/reports", json=payload).json()
        self.assertEqual(second["rows"], first_body["rows"])

        # 非法交班时刻 -> 422。
        bad = self.client.post("/api/reopening/reports", json={"handoff_at": "nope"})
        self.assertEqual(bad.status_code, 422)

        # 未知点位 -> 422。
        missing = self.client.post(
            "/api/reopening/reports",
            json={"handoff_at": HANDOFF_AT.isoformat(), "point_ids": ["GHOST"]},
        )
        self.assertEqual(missing.status_code, 422)

        # 新一班（补报已到达）：P04 已开放，仅估计仍停用的 P01。
        next_body = self.client.post(
            "/api/reopening/reports",
            json={"handoff_at": LATE_REPORT.isoformat(), "point_ids": ["QL-P01"]},
        ).json()
        self.assertEqual([r["point_id"] for r in next_body["rows"]], ["QL-P01"])

        reports = self.client.get("/api/reopening/reports").json()
        self.assertEqual(len(reports), 3)

    def test_observation_ingest_validation(self):
        self.account.role = "analyst"
        ok = self.client.post("/api/reopening/observations", json={"items": [
            {"point_id": "X1", "kind": "closed",
             "recorded_at": "2026-11-25T10:00", "received_at": "2026-11-25T10:05"},
        ]})
        self.assertEqual(ok.status_code, 201, ok.text)
        bad_kind = self.client.post("/api/reopening/observations", json={"items": [
            {"point_id": "X2", "kind": "exploded",
             "recorded_at": "2026-11-25T10:00", "received_at": "2026-11-25T10:05"},
        ]})
        self.assertEqual(bad_kind.status_code, 422)


if __name__ == "__main__":
    unittest.main()
