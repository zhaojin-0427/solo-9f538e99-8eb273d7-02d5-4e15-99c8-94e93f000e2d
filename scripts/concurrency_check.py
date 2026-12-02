#!/usr/bin/env python3
"""并发追加核验脚本（仅用标准库）。

针对已启动的服务验证"两次读数同时追加到同一本台账"的修复：

  A. 两笔自洽读数（方位与转角范围完全相同、且串联仍有解）同时追加：
     两笔都应 201 入账，笔号连续为 [1, 2]，重复读数不被去重；
  B. 一坚一冲两笔同时追加：恰有一笔 201（顺转读数入账为第 1 笔）、
     一笔 409；409 必须给出 earliest_failing_seq 与冲突前候选角，
     且已入账记录保留；
  C. 8 笔相同的"仅单独成立"读数并发：不得出现 5xx，只有第 1 笔入账，
     其余按实际笔序在第 2 笔复核冲突（409）；
  D. 两本台账各发两笔并发追加：全部 201，各自笔号连续、数据互不串扰。

用法：
  python3 scripts/concurrency_check.py [BASE_URL]
默认 BASE_URL=http://localhost:8000（与 docker-compose 映射一致）。
退出码 0 表示全部断言通过。
"""
from __future__ import annotations

import json
import sys
import threading
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://localhost:8000"

# 与 tests/test_concurrent_append.py 同一组手工核算数值
S0 = [-675, -315, 45, 405, 765]
R_A = {"heading": 160, "delta_min": 100, "delta_max": 130}
S1_A = [-560, -200, 160, 520, 880]
R_BAD = {"heading": 10, "delta_min": -30, "delta_max": -10}
R_DUP_OK = {"heading": 30, "delta_min": -20, "delta_max": 0}
S_DUP_OK = [-690, -330, 30, 390, 750]
R_ZERO = {"heading": 45, "delta_min": 0, "delta_max": 0}

checks: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    checks.append(name)
    mark = "PASS" if cond else "FAIL"
    print(f"[{mark}] {name}" + (f" -- {detail}" if detail and not cond else ""))
    if not cond:
        raise AssertionError(f"断言失败: {name} {detail}")


def call(method: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(
        BASE + path,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"} if data else {},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            return e.code, json.loads(body)
        except json.JSONDecodeError:
            return e.code, {"raw": body}


def create_session() -> int:
    code, s = call("POST", "/api/sessions", {
        "lower_limit": -900, "upper_limit": 900, "handover_heading": 45,
    })
    check("建台账 201", code == 201, f"got {code} {s}")
    return int(s["session_id"])


def parallel(sid: int, payloads: list[dict]) -> list[tuple[int, dict]]:
    """Barrier 齐发，返回与 payloads 同序的 (status, body)。"""
    results: list[tuple[int, dict] | None] = [None] * len(payloads)
    barrier = threading.Barrier(len(payloads))

    def worker(i: int, p: dict) -> None:
        barrier.wait()
        results[i] = call("POST", f"/api/sessions/{sid}/records", p)

    threads = [threading.Thread(target=worker, args=(i, p)) for i, p in enumerate(payloads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive(), "并发请求线程超时"
    return [r for r in results if r is not None]  # type: ignore[misc]


def get_session(sid: int) -> dict:
    code, body = call("GET", f"/api/sessions/{sid}")
    check("查账 GET 200", code == 200, f"got {code} {body}")
    return body


def scenario_both_book() -> None:
    print("\n场景 A：两笔相同且可串联的读数同时追加 -> 两笔都入账")
    sid = create_session()
    outcomes = parallel(sid, [dict(R_DUP_OK), dict(R_DUP_OK)])
    codes = [c for c, _ in outcomes]
    check("两笔均返回 201（无 5xx）", codes == [201, 201], f"codes={codes} bodies={outcomes}")

    got = get_session(sid)
    seqs = [r["seq"] for r in got["records"]]
    check("笔号连续为 [1, 2]", seqs == [1, 2], str(seqs))
    check("相同方位/范围照记为两行",
          [(r["heading"], r["delta_min"], r["delta_max"]) for r in got["records"]]
          == [(30, -20, 0), (30, -20, 0)], str(got["records"]))
    check("两笔复核后的候选角", got["possible_cumulative_angles"] == S_DUP_OK,
          str(got["possible_cumulative_angles"]))
    check("余量 顺150/逆210",
          (got["max_clockwise"], got["max_counterclockwise"]) == (150, 210),
          f"{got['max_clockwise']}/{got['max_counterclockwise']}")


def scenario_only_one() -> None:
    print("\n场景 B：一坚一冲两笔同时追加 -> 只能入一笔，冲突给 409 明细")
    sid = create_session()
    outcomes = parallel(sid, [dict(R_A), dict(R_BAD)])
    codes = sorted(c for c, _ in outcomes)
    check("状态码恰为一个 201、一个 409（无 500）", codes == [201, 409], f"codes={codes}")

    ok = next(b for c, b in outcomes if c == 201)
    check("入账的是顺转读数且笔号为 1",
          ok["records"][0]["seq"] == 1 and ok["records"][0]["heading"] == 160,
          str(ok.get("records")))

    detail = next(b for c, b in outcomes if c == 409)["detail"]
    check("409 error=no_solution", detail.get("error") == "no_solution", str(detail))
    check("409 冲突读数方位为 10", detail.get("failing_record", {}).get("heading") == 10,
          str(detail))
    if detail.get("earliest_failing_seq") == 2:
        check("A 先入账：最早冲突笔号=2，冲突前候选角=R_A 后集合",
              detail.get("possible_cumulative_angles_before") == S1_A,
              str(detail.get("possible_cumulative_angles_before")))
    else:
        check("B 先抢锁：最早冲突笔号=1，冲突前候选角=交班集合",
              detail.get("earliest_failing_seq") == 1
              and detail.get("possible_cumulative_angles_before") == S0,
              str(detail))

    got = get_session(sid)
    check("已入账记录保留：台账仍只有第 1 笔 R_A",
          [r["seq"] for r in got["records"]] == [1]
          and got["records"][0]["heading"] == 160
          and got["possible_cumulative_angles"] == S1_A,
          str(got["records"]))


def scenario_hammer() -> None:
    print("\n场景 C：8 笔相同 R_A 并发压测 -> 绝不 500，仅首笔入账")
    sid = create_session()
    outcomes = parallel(sid, [dict(R_A) for _ in range(8)])
    codes = [c for c, _ in outcomes]
    check("全部响应均非 5xx", all(c < 500 for c in codes), f"codes={codes}")
    check("恰好一笔 201", codes.count(201) == 1, f"codes={codes}")
    conflict = [b["detail"] for c, b in outcomes if c == 409]
    check("其余 7 笔均 409 且定位第 2 笔、给冲突前候选角",
          len(conflict) == 7
          and all(d.get("earliest_failing_seq") == 2
                  and d.get("possible_cumulative_angles_before") == S1_A
                  for d in conflict),
          str([(d.get("earliest_failing_seq"), d.get("possible_cumulative_angles_before"))
               for d in conflict]))
    got = get_session(sid)
    check("压测后台账只有连续第 1 笔",
          [r["seq"] for r in got["records"]] == [1]
          and got["possible_cumulative_angles"] == S1_A,
          str(got["records"]))


def scenario_cross_session() -> None:
    print("\n场景 D：两本台账同时追加 -> 互不阻塞、各自连续")
    s1 = create_session()
    s2 = create_session()
    barrier = threading.Barrier(4)
    b1: list[tuple[int, dict]] = []
    b2: list[tuple[int, dict]] = []

    def post(sid: int, payload: dict, bucket: list[tuple[int, dict]]) -> None:
        barrier.wait()
        bucket.append(call("POST", f"/api/sessions/{sid}/records", payload))

    threads = [
        threading.Thread(target=post, args=(s1, dict(R_DUP_OK), b1)),
        threading.Thread(target=post, args=(s1, dict(R_DUP_OK), b1)),
        threading.Thread(target=post, args=(s2, dict(R_ZERO), b2)),
        threading.Thread(target=post, args=(s2, dict(R_ZERO), b2)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
        assert not t.is_alive()

    check("台账1 两笔均 201", sorted(c for c, _ in b1) == [201, 201], str(b1))
    check("台账2 两笔均 201", sorted(c for c, _ in b2) == [201, 201], str(b2))
    g1 = get_session(s1)
    g2 = get_session(s2)
    check("台账1 笔号 [1,2] 且候选角正确",
          [r["seq"] for r in g1["records"]] == [1, 2]
          and g1["possible_cumulative_angles"] == S_DUP_OK, str(g1["records"]))
    check("台账2 笔号 [1,2] 且候选角保持交班集合",
          [r["seq"] for r in g2["records"]] == [1, 2]
          and g2["possible_cumulative_angles"] == S0, str(g2["records"]))


def main() -> int:
    print(f"对 {BASE} 执行并发追加核验" + "=" * 56)
    try:
        with urllib.request.urlopen(BASE + "/docs", timeout=10) as resp:
            docs_ok = resp.status == 200
        check("/docs 可访问", docs_ok)
        scenario_both_book()
        scenario_only_one()
        scenario_hammer()
        scenario_cross_session()
    except AssertionError as e:
        print(f"\n并发核验失败: {e}", file=sys.stderr)
        return 1
    except urllib.error.URLError as e:
        print(f"\n无法连接 {BASE}: {e}\n请先 `docker compose up --build -d` 或启动 uvicorn。",
              file=sys.stderr)
        return 2

    print("=" * 56)
    print(f"全部 {len(checks)} 项并发核验通过 ✅")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
