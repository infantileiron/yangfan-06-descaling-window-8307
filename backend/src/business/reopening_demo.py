"""生成「未开放饮水点剩余停用时间」的现场同步演示数据。

模拟断网场景：每条记录有真实的现场时刻 recorded_at 和延迟到达的接收时刻
received_at，二者顺序刻意被打乱，用来验证还原逻辑只依赖现场时刻。
数据由固定随机种子生成，保证每次演示与重跑结果可复现。
"""

from datetime import datetime, timedelta
from random import Random

from .reopening import Observation

SEED = 112506
# 交班时刻：所有以此为界的估计只使用此前收到的记录。
HANDOFF_AT = datetime(2026, 11, 25, 18, 0)
# 交班后才补报的开放记录，演示「新一班可见、旧班次不可见」。
LATE_REPORT = datetime(2026, 11, 26, 9, 15)


def _timeline(rng: Random) -> list[Observation]:
    observations: list[Observation] = []
    origin = datetime(2026, 11, 20, 8, 0)

    # 已结束的历史除垢：开放时长呈两档，供生存曲线拟合出中位线。
    historical = [
        ("H01", 40, 12), ("H02", 55, 30), ("H03", 70, 8), ("H04", 85, 25),
        ("H05", 100, 18), ("H06", 120, 40), ("H07", 135, 15), ("H08", 150, 35),
        ("H09", 165, 22), ("H10", 180, 10), ("H11", 200, 28), ("H12", 220, 16),
        ("H13", 240, 33), ("H14", 260, 20), ("H15", 90, 45), ("H16", 110, 12),
    ]
    for point_id, duration, network_delay in historical:
        closed_at = origin + timedelta(minutes=rng.randint(0, 600))
        opened_at = closed_at + timedelta(minutes=duration)
        observations.append(Observation(point_id, "closed", closed_at, closed_at + timedelta(minutes=network_delay)))
        observations.append(Observation(point_id, "opened", opened_at, opened_at + timedelta(minutes=network_delay)))

    # 历史右删失：巡检时仍停用，已知时长只是下限。
    for point_id, known, network_delay in (("C01", 60, 14), ("C02", 95, 26), ("C03", 130, 11)):
        closed_at = origin + timedelta(minutes=rng.randint(0, 400))
        last_seen = closed_at + timedelta(minutes=known)
        observations.append(Observation(point_id, "closed", closed_at, closed_at + timedelta(minutes=network_delay)))
        observations.append(Observation(point_id, "inspection", last_seen, last_seen + timedelta(minutes=network_delay)))

    # 当前班次仍未开放的点位：交班时各已停用不同分钟数。
    pending = (
        ("QL-P01", 30),   # 风险集充足，可给中位数
        ("QL-P02", 55),
        ("QL-P03", 75),
    )
    for point_id, idle in pending:
        closed_at = HANDOFF_AT - timedelta(minutes=idle)
        observations.append(Observation(point_id, "closed", closed_at, closed_at + timedelta(minutes=5)))
        observations.append(
            Observation(point_id, "inspection", HANDOFF_AT - timedelta(minutes=10),
                        HANDOFF_AT - timedelta(minutes=8))
        )

    # 一个开放时间在交班后才补报的点位：旧班次视为删失，新一班转为完整样本。
    late_closed = HANDOFF_AT - timedelta(minutes=140)
    late_opened = HANDOFF_AT + timedelta(minutes=20)
    observations.append(Observation("QL-P04", "closed", late_closed, late_closed + timedelta(minutes=6)))
    observations.append(Observation("QL-P04", "opened", late_opened, LATE_REPORT))
    return observations


def demo_observations() -> list[Observation]:
    rng = Random(SEED)
    observations = _timeline(rng)
    # 刻意打乱到达顺序，模拟断网恢复后的乱序同步（接收顺序与现场时刻无关）。
    rng.shuffle(observations)
    return observations
