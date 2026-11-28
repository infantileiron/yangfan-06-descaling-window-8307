"""验证未开放饮水点剩余停用时间估计的口径。

运行：backend 目录下执行  python -m unittest discover -s tests -v
"""

import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.business.reopening import (
    MIN_AT_RISK,
    Observation,
    build_episodes,
    estimate_openings,
    filter_observations,
    fit_survival,
    median_remaining,
)


def dt(minute: int, hour: int = 0, day: int = 1) -> datetime:
    # 用 timedelta 归一化，允许 minute 超过 59（模拟较长的停用与补报间隔）。
    return datetime(2026, 11, day, hour, 0) + timedelta(minutes=minute)


def closed(point, t, received=None):
    return Observation(point, "closed", t, received or t)


def inspection(point, t, received=None):
    return Observation(point, "inspection", t, received or t)


def opened(point, t, received=None):
    return Observation(point, "opened", t, received or t)


def completed_episodes(durations):
    """构造给定完整时长的除垢片段（无删失）。"""
    base = dt(0)
    return [
        type("E", (), {
            "point_id": f"P{i}",
            "closed_at": base,
            "duration_minutes": d,
            "opened": True,
            "last_seen_at": base + timedelta(minutes=d),
        })()
        for i, d in enumerate(durations)
    ]


class OutOfOrderReplayTests(unittest.TestCase):
    def test_uses_field_time_not_receive_order(self):
        # 开放记录先到、停用记录后到（断网乱序），仍应按现场时刻还原出一次完整除垢。
        observations = [
            opened("S1", dt(30), received=dt(5)),
            closed("S1", dt(10), received=dt(20)),
        ]
        episodes = build_episodes(observations, dt(40))
        self.assertEqual(len(episodes), 1)
        self.assertTrue(episodes[0].opened)
        self.assertEqual(episodes[0].duration_minutes, 20)

    def test_only_observations_received_before_handoff_count(self):
        handoff = dt(60)
        observations = [
            closed("S1", dt(0), received=dt(1)),
            # 开放在交班之后才补报上来：本班不可见。
            opened("S1", dt(30), received=dt(90)),
        ]
        visible = filter_observations(observations, handoff)
        episodes = build_episodes(visible, handoff)
        self.assertEqual(len(episodes), 1)
        self.assertFalse(episodes[0].opened)
        self.assertEqual(episodes[0].duration_minutes, 0)

    def test_rerun_old_shift_is_unchanged_by_late_report(self):
        observations = [
            closed("S1", dt(0), received=dt(1)),
            opened("S1", dt(30), received=dt(90)),  # 补报
        ]
        handoff = dt(60)
        first = estimate_openings(observations, handoff)
        second = estimate_openings(observations, handoff)
        self.assertEqual(first, second)
        # 补报未被使用，S1 仍是未开放的删失片段。
        self.assertEqual(first[0].point_id, "S1")
        self.assertIsNone(first[0].remaining_minutes)

    def test_new_shift_can_use_late_report(self):
        observations = [
            closed("S1", dt(0), received=dt(1)),
            opened("S1", dt(30), received=dt(90)),
        ]
        # 新一班交班时刻晚于补报到达，开放时间进入样本。
        episodes = build_episodes(filter_observations(observations, dt(100)), dt(100))
        self.assertTrue(episodes[0].opened)
        self.assertEqual(episodes[0].duration_minutes, 30)


class CensoringTests(unittest.TestCase):
    def test_still_closed_point_is_right_censored_at_last_inspection(self):
        observations = [
            closed("S1", dt(0), received=dt(1)),
            inspection("S1", dt(25), received=dt(26)),
            inspection("S1", dt(40), received=dt(41)),
        ]
        episodes = build_episodes(observations, dt(60))
        self.assertEqual(len(episodes), 1)
        ep = episodes[0]
        self.assertFalse(ep.opened)
        # 已知停用分钟是下限：取最后一次巡检，而不是交班时刻。
        self.assertEqual(ep.duration_minutes, 40)
        self.assertEqual(ep.last_seen_at, dt(40))

    def test_mixed_events_and_censoring(self):
        observations = [
            closed("A", dt(0)), opened("A", dt(20)),
            closed("B", dt(0)), inspection("B", dt(15)),
            closed("C", dt(0)), opened("C", dt(40)),
        ]
        episodes = build_episodes(observations, dt(60))
        by_id = {ep.point_id: ep for ep in episodes}
        self.assertTrue(by_id["A"].opened)
        self.assertTrue(by_id["C"].opened)
        self.assertFalse(by_id["B"].opened)
        self.assertEqual(by_id["B"].duration_minutes, 15)


class KaplanMeierTests(unittest.TestCase):
    def test_survival_without_censoring_is_empirical_cdf(self):
        durations = [10, 10, 20, 20, 20, 40]
        curve = fit_survival(completed_episodes(durations))
        # t=10：6 人中 2 人开放 -> S=4/6；t=20：4 人中 3 人开放 -> S=4/6*1/4；t=40 -> 0
        self.assertAlmostEqual(curve.survival_at(10), 4 / 6)
        self.assertAlmostEqual(curve.survival_at(20), 4 / 6 * 1 / 4)
        self.assertAlmostEqual(curve.survival_at(40), 0.0)
        self.assertEqual(curve.events, 6)
        self.assertEqual(curve.censored, 0)

    def test_censoring_keeps_later_estimate_above_naive_share(self):
        # 一个在 t=15 删失的样本不应被当成 t=15 的开放事件。
        episodes = completed_episodes([10, 20, 40])
        base = dt(0)
        episodes.append(type("E", (), {
            "point_id": "CX", "closed_at": base, "duration_minutes": 15,
            "opened": False, "last_seen_at": base + timedelta(minutes=15),
        })())
        curve = fit_survival(episodes)
        # t=10：4 人风险，1 事件 -> 0.75；删失发生在 15，t=20 时风险集只剩 2 人。
        self.assertAlmostEqual(curve.survival_at(10), 0.75)
        self.assertAlmostEqual(curve.survival_at(20), 0.75 * (1 - 1 / 2))
        self.assertEqual(curve.censored, 1)

    def test_risk_set_counts_known_durations(self):
        episodes = completed_episodes([10, 20, 20, 40])
        base = dt(0)
        episodes.append(type("E", (), {
            "point_id": "CX", "closed_at": base, "duration_minutes": 15,
            "opened": False, "last_seen_at": base + timedelta(minutes=15),
        })())
        curve = fit_survival(episodes)
        self.assertEqual(curve.at_risk_at(0), 5)
        self.assertEqual(curve.at_risk_at(12), 4)   # t=10 开放者已离开
        self.assertEqual(curve.at_risk_at(16), 3)   # 删失者在 15 后离开


class MedianRemainingTests(unittest.TestCase):
    def _curve(self, durations):
        return fit_survival(completed_episodes(durations))

    def test_median_from_fresh_start(self):
        # 12 个完整样本，S(10)=7/12>0.5、S(20)=1/12<=0.5，中位数取第 20 分钟。
        durations = [10] * 5 + [20] * 6 + [40]
        curve = self._curve(durations)
        remaining, reason = median_remaining(curve, 0)
        self.assertEqual(remaining, 20)

    def test_conditional_median_given_already_idle(self):
        # 已停用 10 分钟（S(10)=7/12），条件中位数在 S 降到其一半时取得。
        durations = [10] * 5 + [20] * 6 + [40]
        curve = self._curve(durations)
        remaining, _ = median_remaining(curve, 10)
        # 目标 S=0.5*S(10) 在 t=20 达到 -> 剩余 10 分钟。
        self.assertEqual(remaining, 10)

    def test_insufficient_risk_set_returns_none(self):
        durations = [10, 20, 30]  # 仅 3 个样本，低于 MIN_AT_RISK
        curve = self._curve(durations)
        remaining, reason = median_remaining(curve, 0)
        self.assertIsNone(remaining)
        self.assertIn("风险集", reason)
        self.assertLess(MIN_AT_RISK, 6)

    def test_curve_never_reaches_half_returns_none(self):
        # 大量删失把曲线托在 0.5 以上，无法定位中位数 -> 人工判断。
        episodes = completed_episodes([40, 40])  # 2 个事件
        base = dt(0)
        for i in range(8):  # 8 个在 t=50 删失，曲线在 t=40 仅降到 0.8
            episodes.append(type("E", (), {
                "point_id": f"C{i}", "closed_at": base, "duration_minutes": 50,
                "opened": False, "last_seen_at": base + timedelta(minutes=50),
            })())
        curve = fit_survival(episodes)
        remaining, reason = median_remaining(curve, 0)
        # t=40 时 S 从 1.0 直接降到 0.8，始终 > 0.5。
        self.assertIsNone(remaining)
        self.assertIn("人工判断", reason)


class HandoffEstimateTests(unittest.TestCase):
    def test_handoff_report_fields_and_manual_fallback(self):
        # 12 次历史除垢：删失把曲线托在中位线以上，当前另有 1 个未开放点位。
        observations = []
        for i, d in enumerate([40, 40]):  # 仅 2 次观测到开放
            observations.append(closed(f"E{i}", dt(0, day=2)))
            observations.append(opened(f"E{i}", dt(d, day=2)))
        for i in range(10):  # 10 次在第 50 分钟仍未开放（右删失）
            observations.append(closed(f"C{i}", dt(0, day=2)))
            observations.append(inspection(f"C{i}", dt(50, day=2)))
        # 当前班次点位：交班时已停用 30 分钟，最后一次巡检确认仍停用。
        observations.append(closed("NOW", dt(0, day=5), received=dt(1, day=5)))
        observations.append(inspection("NOW", dt(30, day=5), received=dt(31, day=5)))

        handoff = dt(45, day=5)
        # 只对当前班次确认仍停用的点位 NOW 出结论；历史删失片段不进交班清单。
        current = [Observation("NOW", "closed", dt(0, day=5), dt(1, day=5))]
        result = estimate_openings(observations, handoff, open_points=current)
        self.assertEqual(len(result), 1)
        item = result[0]
        self.assertEqual(item.point_id, "NOW")
        self.assertEqual(item.idle_minutes, 45)
        # 风险集充足（12 次历史时长都不短于 45），但曲线只降到 0.8，降不到中位线。
        self.assertGreaterEqual(item.at_risk, MIN_AT_RISK)
        self.assertIsNone(item.remaining_minutes)
        self.assertIn("人工判断", item.reason)

    def test_handoff_report_gives_median_when_supported(self):
        observations = []
        history = [20] * 8 + [60] * 8
        for i, d in enumerate(history):
            observations.append(closed(f"H{i}", dt(0, day=2)))
            observations.append(opened(f"H{i}", dt(d, day=2)))
        observations.append(closed("NOW", dt(0, day=5), received=dt(1, day=5)))
        handoff = dt(10, day=5)
        result = estimate_openings(observations, handoff)
        item = result[0]
        self.assertEqual(item.idle_minutes, 10)
        # S(10)=1.0，条件中位数即整体中位数（首次 S<=0.5 在 t=20），剩余 10 分钟。
        self.assertEqual(item.remaining_minutes, 10)


class ValidationTests(unittest.TestCase):
    def test_opened_without_closed_raises(self):
        with self.assertRaises(ValueError):
            build_episodes([opened("S1", dt(10))], dt(60))

    def test_double_closed_raises(self):
        with self.assertRaises(ValueError):
            build_episodes([closed("S1", dt(0)), closed("S1", dt(10))], dt(60))

    def test_inspection_without_closed_raises(self):
        with self.assertRaises(ValueError):
            build_episodes([inspection("S1", dt(10))], dt(60))

    def test_unknown_kind_raises(self):
        with self.assertRaises(ValueError):
            build_episodes([Observation("S1", "exploded", dt(0), dt(0))], dt(60))

    def test_empty_fit_raises(self):
        with self.assertRaises(ValueError):
            fit_survival([])


if __name__ == "__main__":
    unittest.main()
