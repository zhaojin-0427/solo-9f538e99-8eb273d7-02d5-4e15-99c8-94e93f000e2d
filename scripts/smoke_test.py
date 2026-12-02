#!/usr/bin/env python3
"""部署后冒烟/走查脚本（仅用标准库）。

对已启动的 API 跑一遍完整交班核对流程并断言关键结果：
  建台账 -> 两笔自洽登记 -> 一笔无解登记被拒并指出最早笔 ->
  更正旧记录引发后续冲突被拒且不改账 -> 更正为自洽值 -> 更正后追加新读数 ->
  /docs 可打开。

用法：
  python3 scripts/smoke_test.py [BASE_URL]
默认 BASE_URL=http://localhost:8000
退出码 0 表示全部断言通过。
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://localhost:8000"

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
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body = e.read().decode()
        try:
            return e.code, json.loads(body)
        except json.JSONDecodeError:
            return e.code, {"raw": body}


def main() -> int:
    print(f"对 {BASE} 执行交班核对走查\n" + "=" * 60)

    code, s = call("POST", "/api/sessions", {
        "lower_limit": -900, "upper_limit": 900, "handover_heading": 45,
    })
    check("创建台账返回 201", code == 201, f"got {code} {s}")
    sid = s["session_id"]
    check("交班初始可能累计角", s["possible_cumulative_angles"] == [-675, -315, 45, 405, 765],
          str(s["possible_cumulative_angles"]))
    check("交班初始余量 顺135/逆225",
          (s["max_clockwise"], s["max_counterclockwise"]) == (135, 225),
          f"{s['max_clockwise']}/{s['max_counterclockwise']}")

    code, s = call("POST", f"/api/sessions/{sid}/records",
                   {"heading": 160, "delta_min": 100, "delta_max": 130})
    check("第1笔登记 201", code == 201, f"got {code} {s}")
    check("第1笔后可能角", s["possible_cumulative_angles"] == [-560, -200, 160, 520, 880],
          str(s["possible_cumulative_angles"]))
    check("第1笔后余量 顺20/逆340",
          (s["max_clockwise"], s["max_counterclockwise"]) == (20, 340))

    code, s = call("POST", f"/api/sessions/{sid}/records",
                   {"heading": 60, "delta_min": -120, "delta_max": -100})
    check("第2笔登记 201（逆转）", code == 201, f"got {code} {s}")
    check("第2笔后可能角", s["possible_cumulative_angles"] == [-660, -300, 60, 420, 780],
          str(s["possible_cumulative_angles"]))
    check("第2笔后余量 顺120/逆240",
          (s["max_clockwise"], s["max_counterclockwise"]) == (120, 240))

    code, s = call("POST", f"/api/sessions/{sid}/records",
                   {"heading": 10, "delta_min": -30, "delta_max": -10})
    check("无解追加返回 409", code == 409, f"got {code} {s}")
    d = s.get("detail", {})
    check("409 指出最早对不上的第3笔", d.get("earliest_failing_seq") == 3, str(d))

    code, got = call("GET", f"/api/sessions/{sid}")
    check("失败笔未入账（仍 2 笔）", code == 200 and [r["seq"] for r in got["records"]] == [1, 2],
          str(got.get("records")))

    code, s = call("PUT", f"/api/sessions/{sid}/records/1",
                   {"heading": 150, "delta_min": 100, "delta_max": 130})
    check("矛盾更正返回 409", code == 409, f"got {code} {s}")
    check("矛盾更正定位到第2笔", s.get("detail", {}).get("earliest_failing_seq") == 2, str(s))

    code, got = call("GET", f"/api/sessions/{sid}")
    r1 = got["records"][0]
    check("被拒更正未改原记录（R1 仍方位160）", r1["heading"] == 160 and r1["delta_min"] == 100,
          str(r1))

    code, s = call("PUT", f"/api/sessions/{sid}/records/1",
                   {"heading": 170, "delta_min": 90, "delta_max": 130})
    check("自洽更正返回 200", code == 200, f"got {code} {s}")
    check("更正后整串仍推出同一集合",
          s["possible_cumulative_angles"] == [-660, -300, 60, 420, 780],
          str(s["possible_cumulative_angles"]))

    code, s = call("POST", f"/api/sessions/{sid}/records",
                   {"heading": 300, "delta_min": 240, "delta_max": 270})
    check("更正后追加第3笔 201", code == 201, f"got {code} {s}")
    check("追加后可能角", s["possible_cumulative_angles"] == [-420, -60, 300, 660],
          str(s["possible_cumulative_angles"]))
    check("最终余量 顺240/逆480",
          (s["max_clockwise"], s["max_counterclockwise"]) == (240, 480),
          f"{s['max_clockwise']}/{s['max_counterclockwise']}")

    with urllib.request.urlopen(BASE + "/docs", timeout=10) as resp:
        docs_html = resp.read().decode()
    check("/docs 可打开且使用本地 Swagger 资源",
          resp.status == 200 and "/static/swagger-ui/swagger-ui-bundle.js" in docs_html)

    print("=" * 60)
    print(f"全部 {len(checks)} 项检查通过 ✅  （台账 session_id={sid}）")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except AssertionError as e:
        print(f"\n走查失败: {e}", file=sys.stderr)
        raise SystemExit(1)
