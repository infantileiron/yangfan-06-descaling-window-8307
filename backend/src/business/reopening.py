"""估算尚未开放饮水点的剩余停用时间（右删失的 Kaplan–Meier 生存分析）。

现场断网会把记录打乱后再同步上来，因此每条观测同时带「现场时刻」与「接收时刻」：

- 还原每次除垢时只按现场时刻排序，与记录到达服务端的先后无关；
- 某次交班只允许使用该交班时刻之前收到的观测，事后补报的开放时间不会改写旧班次，
  重跑同一班次得到相同估计；
- 到最后一次巡检仍未开放的点位构成右删失：已知停用分钟只是真实时长的下限，
  删失时间取「最后一次巡检时刻 − 停用开始时刻」；
- 对一个已经停用 d 分钟的点位，条件剩余时间分布为 S(t+d)/S(d)，取其中位数；
- 风险集太小或生存曲线降不到 0.5 时不给数字，留待人工判断。
"""

from dataclasses import dataclass
from datetime import datetime
from math import ceil

# 风险集（仍处于停用、尚未观察到结局的除垢次数）少于该数即视为样本撑不起估计。
MIN_AT_RISK = 5


@dataclass(frozen=True)
class Observation:
    """一条同步上来的现场记录。

    kind 取值：
    - "closed"：巡检确认点位停用、一次除垢开始（现场时刻 recorded_at）；
    - "inspection"：巡检时点位仍停用，用于确定未开放点位的删失时刻；
    - "opened"：点位恢复开放（现场时刻 recorded_at）。
    received_at 是记录到达服务端的时刻，断网补报时会晚于 recorded_at。
    """

    point_id: str
    kind: str
    recorded_at: datetime
    received_at: datetime


@dataclass(frozen=True)
class Episode:
    """一次完整还原出的除垢（停用→开放）或仍在进行的停用。"""

    point_id: str
    closed_at: datetime
    duration_minutes: int
    opened: bool
    last_seen_at: datetime


@dataclass(frozen=True)
class ReopeningEstimate:
    """交班页对单个未开放点位的结论。"""

    point_id: str
    closed_at: datetime
    idle_minutes: int
    at_risk: int
    remaining_minutes: int | None
    reason: str


# --------------------------------------------------------------------------- #
# 观测筛选与除垢还原
# --------------------------------------------------------------------------- #
def filter_observations(observations: list[Observation], handoff_at: datetime) -> list[Observation]:
    """只保留交班时刻之前收到的观测。

    补报（received_at 晚于 handoff_at）对当前班次不可见，因此重跑旧班次时，
    即便后来开放时间已经入库，也不会改变当时的结论。
    """
    return [obs for obs in observations if obs.received_at <= handoff_at]


def build_episodes(observations: list[Observation], handoff_at: datetime) -> list[Episode]:
    """按现场时刻还原每个点位的除垢过程，返回带结局标记的停用片段。

    已观测到开放的片段为完整样本；最后一次巡检仍停用的片段为右删失样本，
    其已知停用分钟只作为真实时长的下限。
    """
    by_point: dict[str, list[Observation]] = {}
    for obs in observations:
        by_point.setdefault(obs.point_id, []).append(obs)

    episodes: list[Episode] = []
    for point_id, records in by_point.items():
        # 乱序同步：以现场时刻为准排序；现场时刻相同时用接收时刻保证结果确定。
        ordered = sorted(records, key=lambda obs: (obs.recorded_at, obs.received_at))
        start: Observation | None = None
        last_seen: Observation | None = None
        for obs in ordered:
            if obs.kind == "closed":
                if start is not None:
                    raise ValueError(
                        f"点位 {point_id} 在 {start.recorded_at.isoformat()} 停用后未恢复开放，"
                        "又出现新的停用记录，台账缺少开放事件。"
                    )
                start = obs
                last_seen = obs
            elif obs.kind == "inspection":
                if start is None:
                    raise ValueError(f"点位 {point_id} 的巡检记录缺少对应的停用开始事件。")
                last_seen = obs
            elif obs.kind == "opened":
                if start is None:
                    raise ValueError(f"点位 {point_id} 出现开放记录，但没有对应的停用开始事件。")
                if obs.recorded_at < start.recorded_at:
                    raise ValueError(f"点位 {point_id} 的开放时刻早于停用时刻，现场记录顺序矛盾。")
                episodes.append(
                    Episode(
                        point_id=point_id,
                        closed_at=start.recorded_at,
                        duration_minutes=_minutes_between(start.recorded_at, obs.recorded_at),
                        opened=True,
                        last_seen_at=obs.recorded_at,
                    )
                )
                start = None
                last_seen = None
            else:
                raise ValueError(f"点位 {point_id} 出现无法识别的记录类型：{obs.kind}。")
        if start is not None:
            # 交班时仍未开放：右删失，删失时刻取最后一次看到它停用的现场时刻。
            episodes.append(
                Episode(
                    point_id=point_id,
                    closed_at=start.recorded_at,
                    duration_minutes=_minutes_between(start.recorded_at, last_seen.recorded_at),
                    opened=False,
                    last_seen_at=last_seen.recorded_at,
                )
            )
    # 按时长排序，便于生存曲线在相等时长处稳定处理。
    return sorted(episodes, key=lambda ep: (ep.duration_minutes, ep.point_id))


def _minutes_between(start: datetime, end: datetime) -> int:
    minutes = (end - start).total_seconds() / 60.0
    if minutes < 0:
        raise ValueError("现场记录的结束时刻早于开始时刻。")
    return max(0, round(minutes))


# --------------------------------------------------------------------------- #
# Kaplan–Meier 生存曲线
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class SurvivalCurve:
    """阶梯生存函数，times[i] 与 survival[i] 一一对应（times 严格递增）。"""

    times: list[int]
    survival: list[float]
    at_risk: list[int]
    episodes: tuple[Episode, ...]
    sample_size: int
    events: int
    censored: int

    def survival_at(self, t: int) -> float:
        """S(t)：停用持续到第 t 分钟仍未开放的概率（右连续阶梯取值）。"""
        value = 1.0
        for time, prob in zip(self.times, self.survival):
            if time <= t:
                value = prob
            else:
                break
        return value

    def at_risk_at(self, t: int) -> int:
        """第 t 分钟时风险集大小（已知时长不短于 t 的除垢次数）。

        完整样本在开放时刻前、右删失样本在其最后巡检时刻前都属于风险集，
        因此直接统计已知时长达到 t 的片段即可。
        """
        return sum(1 for ep in self.episodes if ep.duration_minutes >= t)


def fit_survival(episodes: list[Episode]) -> SurvivalCurve:
    """用乘积极限（Kaplan–Meier）拟合停用时长生存曲线。

    完整样本在开放时刻贡献一次事件，右删失样本在其最后巡检时刻移出风险集；
    同一时刻既有开放又有删失时，先计入开放再移出删失。
    """
    if not episodes:
        raise ValueError("没有可用于拟合的除垢记录。")

    event_times = sorted({ep.duration_minutes for ep in episodes if ep.opened})
    at_risk_total = len(episodes)
    times: list[int] = []
    survival: list[float] = []
    at_risk_log: list[int] = []
    probability = 1.0
    events = sum(1 for ep in episodes if ep.opened)
    censored = len(episodes) - events

    for t in event_times:
        active = sum(1 for ep in episodes if ep.duration_minutes >= t)
        deaths = sum(1 for ep in episodes if ep.opened and ep.duration_minutes == t)
        # 删失在同一时刻于事件之后处理，故风险集仍包含本时刻开放的样本。
        probability *= 1.0 - deaths / active
        times.append(t)
        survival.append(probability)
        at_risk_log.append(active)

    return SurvivalCurve(
        times=times,
        survival=survival,
        at_risk=at_risk_log,
        episodes=tuple(episodes),
        sample_size=at_risk_total,
        events=events,
        censored=censored,
    )


# --------------------------------------------------------------------------- #
# 条件剩余时间中位数
# --------------------------------------------------------------------------- #
def median_remaining(curve: SurvivalCurve, idle_minutes: int) -> tuple[int | None, str]:
    """已停用 idle_minutes 分钟时，剩余停用时间的条件中位数。

    条件生存函数 S(t | 已停用 d) = S(d+t)/S(d)，中位数取其首次降到 0.5 及以下
    对应的剩余分钟。风险集不足或曲线无法降到 0.5 时返回 None，交人工判断。
    """
    base = curve.survival_at(idle_minutes)
    at_risk = curve.at_risk_at(idle_minutes)
    if at_risk < MIN_AT_RISK:
        return None, f"风险集仅 {at_risk} 次（下限 {MIN_AT_RISK} 次），样本不足以支撑中位数。"
    if base <= 0.0:
        return None, "当前停用时长已超出历史观测范围，无可用的条件分布。"

    target = 0.5 * base
    for t, prob in zip(curve.times, curve.survival):
        remaining = t - idle_minutes
        if remaining > 0 and prob <= target:
            return remaining, "条件剩余时间中位数。"
    return None, "生存曲线在观测范围内未降到中位线，开放时间可能超出历史经验，留待人工判断。"


def estimate_openings(
    observations: list[Observation],
    handoff_at: datetime,
    open_points: list[Observation] | None = None,
) -> list[ReopeningEstimate]:
    """交班主入口：用交班前可见的观测估计各未开放点位的剩余停用时间。

    open_points 可传入当前班次确认仍停用的点位（closed 观测）；缺省时直接取
    还原后仍未开放的片段。所有结论只依赖 handoff_at 之前收到的数据。
    """
    visible = filter_observations(observations, handoff_at)
    episodes = build_episodes(visible, handoff_at)
    curve = fit_survival(episodes)

    pending = [ep for ep in episodes if not ep.opened]
    if open_points is not None:
        pending_ids = {obs.point_id for obs in open_points}
        pending = [ep for ep in pending if ep.point_id in pending_ids]

    estimates: list[ReopeningEstimate] = []
    for ep in pending:
        idle = _minutes_between(ep.closed_at, handoff_at)
        remaining, reason = median_remaining(curve, idle)
        estimates.append(
            ReopeningEstimate(
                point_id=ep.point_id,
                closed_at=ep.closed_at,
                idle_minutes=idle,
                at_risk=curve.at_risk_at(idle),
                remaining_minutes=None if remaining is None else int(ceil(remaining)),
                reason=reason,
            )
        )
    return sorted(estimates, key=lambda item: item.point_id)
