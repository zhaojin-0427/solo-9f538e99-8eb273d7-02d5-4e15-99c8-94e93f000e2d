"""核心推算逻辑的单元测试，含手工核算的固定数值。"""
from app import solver


def test_heading_is_nonnegative_remainder():
    assert solver.heading_of(0) == 0
    assert solver.heading_of(359) == 359
    assert solver.heading_of(360) == 0
    assert solver.heading_of(-1) == 359
    assert solver.heading_of(-560) == 160
    assert solver.heading_of(1800) == 0


def test_initial_possible_hand_computed():
    # 上下限 [-900, 900]，交班方位 45：
    # 45 + 360k，k=-2..2 -> -675,-315,45,405,765
    assert solver.initial_possible(-900, 900, 45) == [-675, -315, 45, 405, 765]


def test_initial_possible_single_value():
    assert solver.initial_possible(0, 0, 0) == [0]
    assert solver.initial_possible(360, 360, 0) == [360]
    # 下限处的同余边界：-700 ≡ 20 (mod 360)，下一个 -340 落在上界上
    assert solver.initial_possible(-700, -340, 20) == [-700, -340]
    # 上界再收 1 度，-340 被排除，只剩 -700
    assert solver.initial_possible(-700, -341, 20) == [-700]


def test_initial_possible_empty_when_heading_contradicts_limits():
    assert solver.initial_possible(10, 20, 30) == []


def test_step_record1_hand_computed():
    possible = solver.initial_possible(-900, 900, 45)
    # 顺转估计 [100,130]，停下方位 160
    nxt = solver.step_possible(possible, 160, 100, 130, -900, 900)
    assert nxt == [-560, -200, 160, 520, 880]


def test_safe_margins_after_record1():
    possible = [-560, -200, 160, 520, 880]
    cw, ccw = solver.safe_margins(possible, -900, 900)
    assert (cw, ccw) == (20, 340)


def test_step_record2_consistent_counterclockwise():
    s1 = [-560, -200, 160, 520, 880]
    # 逆转估计 [-120,-100]，停下方位 60
    s2 = solver.step_possible(s1, 60, -120, -100, -900, 900)
    assert s2 == [-660, -300, 60, 420, 780]
    assert solver.safe_margins(s2, -900, 900) == (120, 240)


def test_conflicting_append_detected_at_seq_2():
    records = [
        solver.Record(160, 100, 130),
        solver.Record(10, -30, -10),  # 任何可能路径都到不了方位 10
    ]
    ev = solver.evaluate(-900, 900, 45, records)
    assert ev.first_conflict_seq == 2
    assert ev.states[1] == [-560, -200, 160, 520, 880]
    assert ev.states[2] == []


def test_correction_of_record1_breaks_later_record2():
    # 原串：R1=(160,[100,130]) R2=(60,[-120,-100]) 自洽
    good = [solver.Record(160, 100, 130), solver.Record(60, -120, -100)]
    assert solver.evaluate(-900, 900, 45, good).first_conflict_seq is None

    # 把 R1 改成方位 150 后，R2 变成最早对不上的那笔
    corrected = [solver.Record(150, 100, 130), solver.Record(60, -120, -100)]
    ev = solver.evaluate(-900, 900, 45, corrected)
    assert ev.first_conflict_seq == 2
    assert ev.states[1] == [-570, -210, 150, 510, 870]


def test_correction_of_record1_keeps_chain_consistent():
    corrected = [solver.Record(170, 90, 130), solver.Record(60, -120, -100)]
    ev = solver.evaluate(-900, 900, 45, corrected)
    assert ev.first_conflict_seq is None
    assert ev.current == [-660, -300, 60, 420, 780]


def test_zero_rotation_keeps_matching_headings():
    # 零转角时累计角不变；45 与 405 的方位都是 45，都应保留
    s = [45, 405]
    nxt = solver.step_possible(s, 45, 0, 0, -1000, 1000)
    assert nxt == [45, 405]


def test_full_chain_append_after_correction():
    # 更正后的串再追加 R3=(300,[240,270])
    records = [
        solver.Record(170, 90, 130),
        solver.Record(60, -120, -100),
        solver.Record(300, 240, 270),
    ]
    ev = solver.evaluate(-900, 900, 45, records)
    assert ev.first_conflict_seq is None
    assert ev.current == [-420, -60, 300, 660]
    assert solver.safe_margins(ev.current, -900, 900) == (240, 480)


def test_margins_always_nonnegative_for_bookable_state():
    records = [solver.Record(160, 100, 130)]
    ev = solver.evaluate(-900, 900, 45, records)
    cw, ccw = solver.safe_margins(ev.current, -900, 900)
    assert cw >= 0 and ccw >= 0
