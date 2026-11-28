"""未开放饮水点剩余停用时间：观测入库与交班估计。

估计是纯函数式读取——只依赖某交班时刻之前 received_at 的观测，不修改历史，
因此同一班次重跑结果一致；新一班因纳入补报而得到更新的结论。
"""

from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import select

from src.business.reopening import (
    Observation,
    build_episodes,
    estimate_openings,
    filter_observations,
    fit_survival,
)
from src.config.settings import Session
from src.models.reopening import FieldObservation, ReopeningReport
from src.services.audit import record

KINDS = ("closed", "inspection", "opened")


def _to_business(model: FieldObservation) -> Observation:
    return Observation(
        point_id=model.point_id,
        kind=model.kind,
        recorded_at=model.recorded_at,
        received_at=model.received_at,
    )


def _load_observations(db) -> list[Observation]:
    models = db.scalars(select(FieldObservation).order_by(FieldObservation.id)).all()
    return [_to_business(model) for model in models]


def list_observations():
    with Session() as db:
        models = db.scalars(
            select(FieldObservation).order_by(FieldObservation.received_at, FieldObservation.id)
        ).all()
        return [_observation_view(model) for model in models]


def ingest_observations(items: list[dict], actor: str) -> int:
    """接收一批现场同步记录，做基本字段校验后去重入库。"""
    if not items:
        raise HTTPException(422, "没有可入库的现场记录。")
    parsed: list[tuple] = []
    seen: set[tuple] = set()
    for index, item in enumerate(items, start=1):
        kind = item.get("kind")
        if kind not in KINDS:
            raise HTTPException(422, f"第 {index} 条记录类型应为 closed / inspection / opened。")
        try:
            recorded_at = _parse_dt(item.get("recorded_at"))
            received_at = _parse_dt(item.get("received_at"))
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, f"第 {index} 条记录的时刻格式无效。") from exc
        point_id = (item.get("point_id") or "").strip()
        if not point_id or len(point_id) > 120:
            raise HTTPException(422, f"第 {index} 条记录缺少有效的饮水点编号。")
        key = (point_id, kind, recorded_at, received_at)
        if key in seen:
            raise HTTPException(422, f"第 {index} 条记录与本批另一条完全重复。")
        seen.add(key)
        parsed.append(FieldObservation(
            point_id=point_id, kind=kind, recorded_at=recorded_at,
            received_at=received_at, source=item.get("source") or "现场同步",
        ))
    with Session.begin() as db:
        existing = {
            (row.point_id, row.kind, row.recorded_at, row.received_at)
            for row in db.scalars(select(FieldObservation)).all()
        }
        fresh = [row for row in parsed
                 if (row.point_id, row.kind, row.recorded_at, row.received_at) not in existing]
        db.add_all(fresh)
        record(db, actor, "observations_ingested", f"{len(fresh)}/{len(parsed)}")
    return len(fresh)


def seed_demo(actor: str = "seed-demo") -> int:
    """灌入固定随机种子的演示现场记录（含断网乱序与一条交班后补报）。"""
    from src.business.reopening_demo import demo_observations

    items = [
        {
            "point_id": obs.point_id, "kind": obs.kind,
            "recorded_at": obs.recorded_at.isoformat(),
            "received_at": obs.received_at.isoformat(),
            "source": "演示同步",
        }
        for obs in demo_observations()
    ]
    try:
        return ingest_observations(items, actor)
    except HTTPException as exc:
        if exc.status_code == 422 and "完全重复" in str(exc.detail):
            return 0
        raise


def handoff_report(handoff_at: datetime, actor: str, point_ids: list[str] | None = None) -> dict:
    """生成交班估计并留痕；同班次重跑读取同样的接收快照，结论保持一致。"""
    with Session.begin() as db:
        observations = _load_observations(db)
        visible = filter_observations(observations, handoff_at)
        try:
            episodes = build_episodes(visible, handoff_at)
            curve = fit_survival(episodes)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

        if point_ids:
            open_points = [
                obs for obs in visible
                if obs.kind == "closed" and obs.point_id in set(point_ids)
            ]
            missing = set(point_ids) - {obs.point_id for obs in open_points}
            if missing:
                raise HTTPException(422, f"这些点位在交班前没有停用记录：{', '.join(sorted(missing))}。")
        else:
            open_points = None

        estimates = estimate_openings(observations, handoff_at, open_points=open_points)
        rows = [_estimate_view(item) for item in estimates]
        report = ReopeningReport(
            handoff_at=handoff_at, actor=actor,
            sample_size=curve.sample_size, events=curve.events, censored=curve.censored, rows=rows,
        )
        db.add(report)
        db.flush()
        record(db, actor, "reopening_report", report.id)
        report_view = _report_view(report)
    return report_view


def list_reports():
    with Session() as db:
        reports = db.scalars(select(ReopeningReport).order_by(ReopeningReport.created_at.desc())).all()
        return [_report_view(report) for report in reports]


def _parse_dt(value) -> datetime:
    if isinstance(value, datetime):
        return value.replace(tzinfo=None) if value.tzinfo else value
    if not isinstance(value, str):
        raise ValueError("时刻必须是 ISO 8601 字符串。")
    parsed = datetime.fromisoformat(value)
    return parsed.replace(tzinfo=None) if parsed.tzinfo else parsed


def parse_handoff(value: str) -> datetime:
    """解析交班时刻，非法格式转成 422 而不是 500。"""
    try:
        return _parse_dt(value)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, "交班时刻需为 ISO 8601 格式，例如 2026-11-25T18:00。") from exc


def _observation_view(model: FieldObservation) -> dict:
    return {
        "id": model.id, "point_id": model.point_id, "kind": model.kind,
        "recorded_at": model.recorded_at.isoformat(),
        "received_at": model.received_at.isoformat(),
        "source": model.source,
    }


def _estimate_view(item) -> dict:
    return {
        "point_id": item.point_id,
        "closed_at": item.closed_at.isoformat(),
        "idle_minutes": item.idle_minutes,
        "at_risk": item.at_risk,
        "remaining_minutes": item.remaining_minutes,
        "reason": item.reason,
    }


def _report_view(report: ReopeningReport) -> dict:
    return {
        "id": report.id,
        "handoff_at": report.handoff_at.isoformat(),
        "actor": report.actor,
        "sample_size": report.sample_size,
        "events": report.events,
        "censored": report.censored,
        "rows": report.rows,
        "created_at": report.created_at.isoformat(),
    }
