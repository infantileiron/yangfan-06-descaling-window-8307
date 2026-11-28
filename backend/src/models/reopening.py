from datetime import datetime

from sqlalchemy import JSON, DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base, new_id, utcnow


class FieldObservation(Base):
    """断网同步上来的单条现场记录（停用 / 巡检 / 开放）。

    每条同时保存现场时刻 recorded_at 与接收时刻 received_at：
    还原除垢顺序按 recorded_at，某班次可见性按 received_at 与交班时刻比较。
    重算历史班次只读取当时已接收的记录，因此结论可复现、不被补报改写。
    """

    __tablename__ = "field_observations"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    point_id: Mapped[str] = mapped_column(String(120), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    recorded_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    received_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    source: Mapped[str] = mapped_column(String(120), default="现场同步")
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


class ReopeningReport(Base):
    """一次交班对未开放点位剩余停用时间的估计结论（含人工兜底原因）。"""

    __tablename__ = "reopening_reports"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    handoff_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    actor: Mapped[str] = mapped_column(String(160))
    sample_size: Mapped[int]
    events: Mapped[int]
    censored: Mapped[int]
    rows: Mapped[list] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
