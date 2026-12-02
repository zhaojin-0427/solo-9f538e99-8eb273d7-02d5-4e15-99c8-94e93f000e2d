"""API 端到端测试：FastAPI TestClient + 临时 SQLite。"""
import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_PATH", str(tmp_path / "test_pantilt.db"))
    with TestClient(app) as c:
        yield c


def create_handover(client, lower=-900, upper=900, heading=45):
    r = client.post(
        "/api/sessions",
        json={"lower_limit": lower, "upper_limit": upper, "handover_heading": heading},
    )
    assert r.status_code == 201, r.text
    return r.json()


def test_create_session_lists_initial_possible_and_margins(client):
    state = create_handover(client)
    assert state["session_id"] == 1
    assert state["possible_cumulative_angles"] == [-675, -315, 45, 405, 765]
    assert state["possible_count"] == 5
    assert state["max_clockwise"] == 135
    assert state["max_counterclockwise"] == 225
    assert state["records"] == []


def test_create_session_rejects_impossible_handover_heading(client):
    r = client.post(
        "/api/sessions",
        json={"lower_limit": 10, "upper_limit": 20, "handover_heading": 30},
    )
    assert r.status_code == 422
    assert r.json()["detail"]["error"] == "handover_inconsistent"


def test_create_session_rejects_bad_limits_and_heading_range(client):
    r = client.post(
        "/api/sessions",
        json={"lower_limit": 900, "upper_limit": -900, "handover_heading": 45},
    )
    assert r.status_code == 422

    r = client.post(
        "/api/sessions",
        json={"lower_limit": -900, "upper_limit": 900, "handover_heading": 360},
    )
    assert r.status_code == 422


def test_append_record_updates_state(client):
    state = create_handover(client)
    sid = state["session_id"]
    r = client.post(
        f"/api/sessions/{sid}/records",
        json={"heading": 160, "delta_min": 100, "delta_max": 130},
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert len(body["records"]) == 1
    assert body["records"][0]["seq"] == 1
    assert body["possible_cumulative_angles"] == [-560, -200, 160, 520, 880]
    assert body["max_clockwise"] == 20
    assert body["max_counterclockwise"] == 340


def test_append_conflict_reports_earliest_seq_and_does_not_book(client):
    state = create_handover(client)
    sid = state["session_id"]
    r1 = client.post(
        f"/api/sessions/{sid}/records",
        json={"heading": 160, "delta_min": 100, "delta_max": 130},
    )
    assert r1.status_code == 201

    # 第二笔无解
    bad = client.post(
        f"/api/sessions/{sid}/records",
        json={"heading": 10, "delta_min": -30, "delta_max": -10},
    )
    assert bad.status_code == 409
    detail = bad.json()["detail"]
    assert detail["error"] == "no_solution"
    assert detail["earliest_failing_seq"] == 2
    assert detail["failing_record"]["seq"] == 2
    assert detail["possible_cumulative_angles_before"] == [-560, -200, 160, 520, 880]

    # 本次修改不入账：台账仍是 1 笔，状态停在 R1 之后
    got = client.get(f"/api/sessions/{sid}").json()
    assert [r["seq"] for r in got["records"]] == [1]
    assert got["possible_cumulative_angles"] == [-560, -200, 160, 520, 880]


def test_range_straddling_zero_rejected(client):
    state = create_handover(client)
    sid = state["session_id"]
    r = client.post(
        f"/api/sessions/{sid}/records",
        json={"heading": 100, "delta_min": -10, "delta_max": 20},
    )
    assert r.status_code == 422
    assert client.get(f"/api/sessions/{sid}").json()["records"] == []


def test_delta_min_greater_than_max_rejected(client):
    state = create_handover(client)
    r = client.post(
        f"/api/sessions/{state['session_id']}/records",
        json={"heading": 100, "delta_min": 50, "delta_max": 10},
    )
    assert r.status_code == 422


def test_correct_old_record_then_append_new_reading(client):
    state = create_handover(client)
    sid = state["session_id"]
    client.post(
        f"/api/sessions/{sid}/records",
        json={"heading": 160, "delta_min": 100, "delta_max": 130},
    )
    client.post(
        f"/api/sessions/{sid}/records",
        json={"heading": 60, "delta_min": -120, "delta_max": -100},
    )

    # 更正第 1 笔：(160,[100,130]) -> (170,[90,130])，整串仍自洽
    r = client.put(
        f"/api/sessions/{sid}/records/1",
        json={"heading": 170, "delta_min": 90, "delta_max": 130},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["records"][0]["heading"] == 170
    assert body["records"][0]["delta_min"] == 90
    assert body["possible_cumulative_angles"] == [-660, -300, 60, 420, 780]

    # 更正旧记录后仍可追加新读数
    r3 = client.post(
        f"/api/sessions/{sid}/records",
        json={"heading": 300, "delta_min": 240, "delta_max": 270},
    )
    assert r3.status_code == 201, r3.text
    body3 = r3.json()
    assert [rec["seq"] for rec in body3["records"]] == [1, 2, 3]
    assert body3["possible_cumulative_angles"] == [-420, -60, 300, 660]
    assert body3["max_clockwise"] == 240
    assert body3["max_counterclockwise"] == 480


def test_correction_that_breaks_later_record_is_rejected_and_keeps_old(client):
    state = create_handover(client)
    sid = state["session_id"]
    client.post(
        f"/api/sessions/{sid}/records",
        json={"heading": 160, "delta_min": 100, "delta_max": 130},
    )
    client.post(
        f"/api/sessions/{sid}/records",
        json={"heading": 60, "delta_min": -120, "delta_max": -100},
    )

    # 把第 1 笔改成方位 150：第 2 笔最早对不上
    r = client.put(
        f"/api/sessions/{sid}/records/1",
        json={"heading": 150, "delta_min": 100, "delta_max": 130},
    )
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["earliest_failing_seq"] == 2
    assert detail["failing_record"]["seq"] == 2
    assert detail["failing_record"]["heading"] == 60

    # 原第 1 笔未被修改
    got = client.get(f"/api/sessions/{sid}").json()
    assert got["records"][0]["heading"] == 160
    assert got["records"][0]["delta_min"] == 100
    assert got["possible_cumulative_angles"] == [-660, -300, 60, 420, 780]


def test_correction_of_nonexistent_seq_404(client):
    state = create_handover(client)
    r = client.put(
        f"/api/sessions/{state['session_id']}/records/9",
        json={"heading": 100, "delta_min": 10, "delta_max": 20},
    )
    assert r.status_code == 404


def test_session_not_found_404(client):
    assert client.get("/api/sessions/999").status_code == 404
    assert client.post(
        "/api/sessions/999/records",
        json={"heading": 100, "delta_min": 10, "delta_max": 20},
    ).status_code == 404


def test_list_sessions_and_docs(client):
    create_handover(client)
    create_handover(client, lower=0, upper=720, heading=0)
    r = client.get("/api/sessions")
    assert r.status_code == 200
    summaries = r.json()
    assert len(summaries) == 2
    assert summaries[1]["record_count"] == 0

    docs = client.get("/docs")
    assert docs.status_code == 200
    openapi = client.get("/openapi.json")
    assert openapi.status_code == 200
    paths = openapi.json()["paths"]
    assert "/api/sessions" in paths
    assert "/api/sessions/{session_id}/records" in paths
    assert "/api/sessions/{session_id}/records/{seq}" in paths


def test_root_redirects_to_docs(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code in (302, 307)
    assert r.headers["location"] == "/docs"


def test_persistence_across_client_restart(tmp_path, monkeypatch):
    db_file = tmp_path / "persist.db"
    monkeypatch.setenv("DATABASE_PATH", str(db_file))
    with TestClient(app) as c1:
        created = c1.post(
            "/api/sessions",
            json={"lower_limit": -900, "upper_limit": 900, "handover_heading": 45},
        ).json()
        sid = created["session_id"]
        c1.post(
            f"/api/sessions/{sid}/records",
            json={"heading": 160, "delta_min": 100, "delta_max": 130},
        )

    # 新客户端（模拟容器/进程重启）后数据仍在
    with TestClient(app) as c2:
        r = c2.get(f"/api/sessions/{sid}")
        assert r.status_code == 200
        body = r.json()
        assert [rec["seq"] for rec in body["records"]] == [1]
        assert body["possible_cumulative_angles"] == [-560, -200, 160, 520, 880]
