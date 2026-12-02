"""并发追加回归测试。

复现任务中的缺陷：两笔（或多笔）读数同时追加到同一本台账时，旧实现各自从
同一份旧笔数算出 ``next_seq = len(existing) + 1``，随后在
``UNIQUE(session_id, seq)`` 上撞约束，抛出未处理的 ``sqlite3.IntegrityError``
并返回 500；或者拿旧串复核出误导性的 409。

修复后：同一台账的追加/更正按"每本台账一把锁"串行，锁内重新读取实际笔序、
分配连续笔号并按入账后的整串复核。本文件覆盖：

- 两笔自洽（含方位/范围完全相同）的并发追加都入账，笔号连续；
- 多笔同一读数并发时绝不出现 5xx，只有第一笔能成立，其余按真实笔序得 409；
- 一坚一冲的并发对：恰有一笔 201、一笔 409，409 定位与冲突前候选角和实际
  入账笔序一致，已入账记录保留；
- 不同台账的写锁互不阻塞（一本在临界区里，另一本照常追加）。
"""
from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from app.locking import write_locks
from app.main import app

# 标准剧情台账：[-900, 900]，交班方位 45，初始可能角
S0 = [-675, -315, 45, 405, 765]
# 第 1 笔经典顺转读数
R_A = {"heading": 160, "delta_min": 100, "delta_max": 130}
S1_AFTER_A = [-560, -200, 160, 520, 880]
# 与 R_A 串起来才成立的逆转第 2 笔
R_B = {"heading": 60, "delta_min": -120, "delta_max": -100}
S2_AFTER_AB = [-660, -300, 60, 420, 780]
# 任何前缀都接不上的冲突读数
R_BAD = {"heading": 10, "delta_min": -30, "delta_max": -10}
# 与自身串联仍自洽的读数（重复登记同方位、同范围也应照记）
R_DUP_OK = {"heading": 30, "delta_min": -20, "delta_max": 0}
S_AFTER_DUP_OK = [-690, -330, 30, 390, 750]
# 零转角、方位与交班一致：重复多少笔集合都不变
R_ZERO = {"heading": 45, "delta_min": 0, "delta_max": 0}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "concurrency.db"))
    # 并发用例要把 500 当作响应状态码断言，而不是让异常在工作线程里炸掉。
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def create_session(client: TestClient) -> int:
    r = client.post(
        "/api/sessions",
        json={"lower_limit": -900, "upper_limit": 900, "handover_heading": 45},
    )
    assert r.status_code == 201, r.text
    return r.json()["session_id"]


def parallel_posts(
    client: TestClient, session_id: int, payloads: list[dict]
) -> list[tuple[int, dict]]:
    """用 Barrier 让所有请求在同一时刻发出，返回与 payloads 同序的结果。"""
    results: list[tuple[int, dict] | None] = [None] * len(payloads)
    barrier = threading.Barrier(len(payloads))

    def worker(index: int, payload: dict) -> None:
        barrier.wait()
        resp = client.post(f"/api/sessions/{session_id}/records", json=payload)
        try:
            body = resp.json()
        except ValueError:
            body = {"raw_text": resp.text}
        results[index] = (resp.status_code, body)

    threads = [
        threading.Thread(target=worker, args=(i, p), name=f"append-{i}")
        for i, p in enumerate(payloads)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive(), f"并发请求线程 {t.name} 超时未结束"
    return [r for r in results if r is not None]  # type: ignore[return-value]


def test_two_identical_self_consistent_readings_both_booked_contiguous(client):
    """两笔方位/转角范围完全相同且能依次成立：分别入账，笔号 1、2。"""
    sid = create_session(client)
    outcomes = parallel_posts(client, sid, [R_DUP_OK, dict(R_DUP_OK)])

    assert [code for code, _ in outcomes] == [201, 201], outcomes
    got = client.get(f"/api/sessions/{sid}").json()
    assert [r["seq"] for r in got["records"]] == [1, 2]
    assert [
        (r["heading"], r["delta_min"], r["delta_max"]) for r in got["records"]
    ] == [(30, -20, 0), (30, -20, 0)]
    assert got["possible_cumulative_angles"] == S_AFTER_DUP_OK
    assert (got["max_clockwise"], got["max_counterclockwise"]) == (150, 210)


def test_concurrent_identical_non_chaining_readings_no_500_only_first_books(client):
    """8 笔相同的 R_A 同时追加：旧实现必撞 seq 唯一约束出 500；

    修复后第一笔 201 入账，其余 7 笔按实际笔序复核在第 2 笔冲突得 409，
    台账始终只有连续的第 1 笔。
    """
    sid = create_session(client)
    outcomes = parallel_posts(client, sid, [dict(R_A) for _ in range(8)])

    codes = [code for code, _ in outcomes]
    assert all(code < 500 for code in codes), outcomes
    assert codes.count(201) == 1, outcomes
    conflict_bodies = [body for code, body in outcomes if code == 409]
    assert len(conflict_bodies) == 7
    for body in conflict_bodies:
        detail = body["detail"]
        assert detail["error"] == "no_solution"
        assert detail["earliest_failing_seq"] == 2
        assert detail["failing_record"]["seq"] == 2
        assert detail["possible_cumulative_angles_before"] == S1_AFTER_A

    got = client.get(f"/api/sessions/{sid}").json()
    assert [r["seq"] for r in got["records"]] == [1]
    assert got["records"][0]["heading"] == 160
    assert got["possible_cumulative_angles"] == S1_AFTER_A


def test_concurrent_compatible_and_conflicting_pair_one_books_one_409(client):
    """一坚一冲同时追加：恰一笔入账、一笔 409；409 内容与实际入账顺序一致。"""
    sid = create_session(client)
    outcomes = parallel_posts(client, sid, [R_A, R_BAD])

    assert sorted(code for code, _ in outcomes) == [201, 409], outcomes
    ok_body = next(body for code, body in outcomes if code == 201)
    assert ok_body["records"][0]["seq"] == 1
    assert ok_body["records"][0]["heading"] == 160

    detail = next(body for code, body in outcomes if code == 409)["detail"]
    assert detail["error"] == "no_solution"
    assert detail["failing_record"]["heading"] == 10
    if detail["earliest_failing_seq"] == 2:
        # 顺转笔先入账：冲突发生在新的第 2 笔，冲突前候选角为 R_A 之后的集合
        assert detail["possible_cumulative_angles_before"] == S1_AFTER_A
    else:
        # 冲突笔先抢到锁：它作为第 1 笔与交班状态就矛盾，冲突前是交班集合
        assert detail["earliest_failing_seq"] == 1
        assert detail["possible_cumulative_angles_before"] == S0

    # 无论调度顺序如何，已入账的 R_A 都保留，冲突笔绝不落库
    got = client.get(f"/api/sessions/{sid}").json()
    assert [r["seq"] for r in got["records"]] == [1]
    assert got["records"][0]["heading"] == 160
    assert got["possible_cumulative_angles"] == S1_AFTER_A


def test_two_order_dependent_readings_fired_together_never_500_and_chain_when_ordered(
    client,
):
    """经典 A→B 顺序自洽、逆序不自洽。并发时不得 500：

    - 若 A 先入账，B 随后按 [A, B] 复核通过，两笔连续入账；
    - 若 B 先拿到锁，B 作为第 1 笔与交班状态矛盾得 409（不落库），
      A 随后正常入账。两种调度都必须是API的合法、可解释结果。
    另用串行方式确定性地复现"A 后 B"两笔都入账。
    """
    sid = create_session(client)
    outcomes = parallel_posts(client, sid, [R_A, R_B])
    codes = sorted(code for code, _ in outcomes)
    assert codes in ([201, 201], [201, 409]), outcomes
    assert all(code < 500 for code in codes)

    got = client.get(f"/api/sessions/{sid}").json()
    seqs = [r["seq"] for r in got["records"]]
    if seqs == [1, 2]:
        assert [(r["heading"], r["delta_min"], r["delta_max"]) for r in got["records"]] == [
            (160, 100, 130),
            (60, -120, -100),
        ]
        assert got["possible_cumulative_angles"] == S2_AFTER_AB
    else:
        assert seqs == [1]
        assert got["records"][0]["heading"] == 160
        assert got["possible_cumulative_angles"] == S1_AFTER_A

    # 串行确定性剧情：新台账上 A 然后 B，必须两笔连续成立
    sid2 = create_session(client)
    r1 = client.post(f"/api/sessions/{sid2}/records", json=R_A)
    assert r1.status_code == 201, r1.text
    r2 = client.post(f"/api/sessions/{sid2}/records", json=R_B)
    assert r2.status_code == 201, r2.text
    body = r2.json()
    assert [r["seq"] for r in body["records"]] == [1, 2]
    assert body["possible_cumulative_angles"] == S2_AFTER_AB


def test_appends_to_different_sessions_run_in_parallel(client):
    """4 个并发请求分属两本台账：各自连续笔号，互不干扰。"""
    s1 = create_session(client)
    s2 = create_session(client)
    payloads = [R_DUP_OK, dict(R_DUP_OK), R_ZERO, dict(R_ZERO)]
    # 前两个打 s1，后两个打 s2：手工分组发
    results: dict[int, list[tuple[int, dict]]] = {}
    barrier = threading.Barrier(4)

    def post(sid: int, payload: dict, bucket: list, index: int) -> None:
        barrier.wait()
        resp = client.post(f"/api/sessions/{sid}/records", json=payload)
        bucket.append((resp.status_code, resp.json()))

    b1: list[tuple[int, dict]] = []
    b2: list[tuple[int, dict]] = []
    threads = [
        threading.Thread(target=post, args=(s1, R_DUP_OK, b1, 0)),
        threading.Thread(target=post, args=(s1, dict(R_DUP_OK), b1, 1)),
        threading.Thread(target=post, args=(s2, R_ZERO, b2, 0)),
        threading.Thread(target=post, args=(s2, dict(R_ZERO), b2, 1)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive()

    assert sorted(code for code, _ in b1) == [201, 201]
    assert sorted(code for code, _ in b2) == [201, 201]
    g1 = client.get(f"/api/sessions/{s1}").json()
    g2 = client.get(f"/api/sessions/{s2}").json()
    assert [r["seq"] for r in g1["records"]] == [1, 2]
    assert g1["possible_cumulative_angles"] == S_AFTER_DUP_OK
    assert [r["seq"] for r in g2["records"]] == [1, 2]
    assert g2["possible_cumulative_angles"] == S0


def test_session_locks_are_granular_per_session(client):
    """锁注册表按 session_id 区分：同一本一把锁，不同台账不同锁。

    并实测：持有 s1 的写锁模拟"复核临界区"时，s2 的追加照常完成，
    而 s1 的追加排队，锁释放后 s1 才入账。
    """
    assert write_locks.get(1) is write_locks.get(1)
    assert write_locks.get(1) is not write_locks.get(2)

    s1 = create_session(client)
    s2 = create_session(client)

    held = write_locks.get(s1)
    held.acquire()
    waiter: dict[str, object] = {}

    def append_s1() -> None:
        resp = client.post(f"/api/sessions/{s1}/records", json=R_DUP_OK)
        waiter["status"] = resp.status_code
        waiter["body"] = resp.json()

    t = threading.Thread(target=append_s1)
    t.start()
    try:
        # 给等待线程一点时间阻塞到锁上
        t.join(timeout=2)
        assert t.is_alive(), "s1 的追加应在其台账锁上等待"

        # 另一本台账不受影响，立即完成追加
        r2 = client.post(f"/api/sessions/{s2}/records", json=R_ZERO)
        assert r2.status_code == 201, r2.text
        assert [r["seq"] for r in r2.json()["records"]] == [1]
    finally:
        held.release()

    t.join(timeout=10)
    assert not t.is_alive()
    assert waiter.get("status") == 201
    got = client.get(f"/api/sessions/{s1}").json()
    assert [r["seq"] for r in got["records"]] == [1]
    assert got["records"][0]["heading"] == 30
