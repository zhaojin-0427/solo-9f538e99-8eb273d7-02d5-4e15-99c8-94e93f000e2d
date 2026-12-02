"""核心推算逻辑。

交班时数显只有方位（累计角 mod 360 的非负余数），累计角本身未知，
只能限定在上下限之间、且与交班方位同余的一组整数里。
每登记一笔（停下时的方位 + 本次转角估计范围），就把可能集合往前推一步：
对上一刻每个可能累计角 c，本次转角 d 取 [delta_min, delta_max] 内整数，
c + d 必须仍落在上下限内、且方位与登记一致。

整串记录复核：从交班状态出发逐笔重放，任一时刻可能集合为空即无解，
此时最早使集合变空的那笔就是"最早对不上的那笔"。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence

HEADING_MOD = 360


@dataclass(frozen=True)
class Record:
    """一笔登记：停下时的方位 + 本次转角估计范围（顺正逆负，整数度）。"""

    heading: int
    delta_min: int
    delta_max: int


def heading_of(cumulative_angle: int) -> int:
    """累计角对应的方位：除以 360 的非负余数。"""
    return cumulative_angle % HEADING_MOD


def _ceil_div(a: int, b: int) -> int:
    return -((-a) // b)


def initial_possible(lower: int, upper: int, handover_heading: int) -> list[int]:
    """交班时刻的可能累计角：lower <= c <= upper 且 c ≡ handover_heading (mod 360)。"""
    k_min = _ceil_div(lower - handover_heading, HEADING_MOD)
    k_max = (upper - handover_heading) // HEADING_MOD
    return [handover_heading + HEADING_MOD * k for k in range(k_min, k_max + 1)]


def step_possible(
    possible: Sequence[int],
    heading: int,
    delta_min: int,
    delta_max: int,
    lower: int,
    upper: int,
) -> list[int]:
    """按一笔登记推进一步，返回新的可能累计角（升序）。"""
    if not possible:
        return []
    # 每个 c 转出连续区间 [c+delta_min, c+delta_max]，先合并区间再按同余筛选
    intervals = sorted((c + delta_min, c + delta_max) for c in possible)
    merged: list[list[int]] = []
    for lo, hi in intervals:
        if merged and lo <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    out: list[int] = []
    for lo, hi in merged:
        lo = max(lo, lower)
        hi = min(hi, upper)
        if lo > hi:
            continue
        k = _ceil_div(lo - heading, HEADING_MOD)
        v = heading + HEADING_MOD * k
        while v <= hi:
            out.append(v)
            v += HEADING_MOD
    return out


@dataclass
class Evaluation:
    """整串复核结果。

    states[i] 为第 i 笔入账后的可能累计角（states[0] 为交班时刻）。
    first_conflict_seq 为最早对不上的记录序号（1 起；0 表示交班方位本身
    与上下限矛盾），无冲突为 None。
    """

    states: list[list[int]]
    first_conflict_seq: Optional[int]

    @property
    def current(self) -> list[int]:
        return self.states[-1]


def evaluate(
    lower: int,
    upper: int,
    handover_heading: int,
    records: Sequence[Record],
) -> Evaluation:
    """按入账时的整串记录从头复核。"""
    states = [initial_possible(lower, upper, handover_heading)]
    if not states[0]:
        return Evaluation(states, 0)
    for seq, rec in enumerate(records, start=1):
        nxt = step_possible(
            states[-1], rec.heading, rec.delta_min, rec.delta_max, lower, upper
        )
        states.append(nxt)
        if not nxt:
            return Evaluation(states, seq)
    return Evaluation(states, None)


def safe_margins(possible: Sequence[int], lower: int, upper: int) -> tuple[int, int]:
    """对所有可能累计角都不越限的最大转角：(顺转, 逆转)，均为非负整数度。

    顺转余量受最大可能累计角制约：upper - max(possible)；
    逆转余量受最小可能累计角制约：min(possible) - lower。
    """
    if not possible:
        raise ValueError("possible 为空，无解状态下没有安全余量")
    return upper - max(possible), min(possible) - lower
