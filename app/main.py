"""云台交班核对 API。

操作流（均可在 /docs 的 Swagger UI 里走通）：
1. POST /api/sessions            录入累计角上下限 + 交班方位；
2. POST /api/sessions/{id}/records        逐次登记停下方位与转角估计范围；
3. PUT  /api/sessions/{id}/records/{seq} 更正旧记录（整串重新复核）；
4. GET  /api/sessions/{id}       查看当前可能累计角与顺/逆安全余量。

任何写入都先按"入账后的整串记录"完整重放复核：无解则返回 409 并指出
最早对不上的那笔，本次修改不落库。
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import db, solver
from .schemas import RecordIn, RecordOut, SessionCreate, SessionState, SessionSummary

STATIC_DIR = Path(__file__).resolve().parent / "static"


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    yield


app = FastAPI(
    title="有线云台交班核对 API",
    description=(
        "数显只给方位（累计角 mod 360 的非负余数）。录入累计角上下限与交班方位后，"
        "逐笔登记停下方位和本次转角估计范围（顺转为正、逆转为负，整数度）。"
        "服务端按整串记录推算当前所有可能累计角，并给出对所有可能都不越限的"
        "顺转/逆转最大余量。更正旧记录与追加新读数都会按整串记录重新复核，"
        "无解时指出最早对不上的那笔且本次修改不入账。"
    ),
    version="1.0.0",
    lifespan=lifespan,
    # /docs 改为使用本地 vendored 的 Swagger UI 资源（见下方路由），
    # 这样 Docker 环境里浏览器无需访问 CDN 也能打开 /docs。
    docs_url=None,
    redoc_url=None,
)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/docs", include_in_schema=False)
def custom_docs() -> Any:
    return get_swagger_ui_html(
        openapi_url="/openapi.json",
        title="有线云台交班核对 API · Swagger UI",
        swagger_js_url="/static/swagger-ui/swagger-ui-bundle.js",
        swagger_css_url="/static/swagger-ui/swagger-ui.css",
        swagger_favicon_url="/static/swagger-ui/favicon-32x32.png",
    )


@app.get("/", include_in_schema=False)
def root() -> RedirectResponse:
    return RedirectResponse(url="/docs")


def _record_out(row: Any) -> RecordOut:
    return RecordOut(
        seq=row["seq"],
        heading=row["heading"],
        delta_min=row["delta_min"],
        delta_max=row["delta_max"],
        updated_at=row["updated_at"],
    )


def _build_state(session_row: Any, record_rows: list[Any]) -> SessionState:
    records = [
        solver.Record(r["heading"], r["delta_min"], r["delta_max"]) for r in record_rows
    ]
    ev = solver.evaluate(
        session_row["lower_limit"],
        session_row["upper_limit"],
        session_row["handover_heading"],
        records,
    )
    # 能落库的串都经过完整复核，这里不应出现冲突。
    if ev.first_conflict_seq is not None:
        raise HTTPException(
            status_code=500,
            detail={"error": "internal_inconsistency", "earliest_failing_seq": ev.first_conflict_seq},
        )
    possible = ev.current
    clockwise, counterclockwise = solver.safe_margins(
        possible, session_row["lower_limit"], session_row["upper_limit"]
    )
    return SessionState(
        session_id=session_row["id"],
        lower_limit=session_row["lower_limit"],
        upper_limit=session_row["upper_limit"],
        handover_heading=session_row["handover_heading"],
        records=[_record_out(r) for r in record_rows],
        possible_cumulative_angles=possible,
        possible_count=len(possible),
        max_clockwise=clockwise,
        max_counterclockwise=counterclockwise,
    )


def _get_session_or_404(session_id: int) -> Any:
    row = db.get_session(session_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"台账 {session_id} 不存在")
    return row


def _conflict(ev: solver.Evaluation, failing_seq: int, failing: RecordOut) -> HTTPException:
    return HTTPException(
        status_code=409,
        detail={
            "error": "no_solution",
            "message": (
                f"第 {failing_seq} 笔记录与此前整串记录矛盾，整串无解；"
                "本次修改未入账，台账保持原样。"
            ),
            "earliest_failing_seq": failing_seq,
            "failing_record": failing.model_dump(),
            "possible_cumulative_angles_before": ev.states[failing_seq - 1],
        },
    )


@app.post("/api/sessions", response_model=SessionState, status_code=201, tags=["台账"])
def create_session(payload: SessionCreate) -> SessionState:
    """录入累计角上下限和交班方位，建立一本核对台账。"""
    initial = solver.initial_possible(
        payload.lower_limit, payload.upper_limit, payload.handover_heading
    )
    if not initial:
        raise HTTPException(
            status_code=422,
            detail={
                "error": "handover_inconsistent",
                "message": (
                    f"交班方位 {payload.handover_heading} 在上下限 "
                    f"[{payload.lower_limit}, {payload.upper_limit}] 内没有任何同余累计角，"
                    "请核对上下限或交班方位。"
                ),
            },
        )
    session_id = db.create_session(
        payload.lower_limit, payload.upper_limit, payload.handover_heading
    )
    row = db.get_session(session_id)
    return _build_state(row, [])


@app.get("/api/sessions", response_model=list[SessionSummary], tags=["台账"])
def list_sessions() -> list[SessionSummary]:
    """列出所有台账。"""
    return [
        SessionSummary(
            session_id=r["id"],
            lower_limit=r["lower_limit"],
            upper_limit=r["upper_limit"],
            handover_heading=r["handover_heading"],
            record_count=r["record_count"],
        )
        for r in db.list_sessions()
    ]


@app.get("/api/sessions/{session_id}", response_model=SessionState, tags=["台账"])
def get_session(session_id: int) -> SessionState:
    """查看台账：整串记录、当前可能累计角、顺/逆最大余量。"""
    session_row = _get_session_or_404(session_id)
    return _build_state(session_row, db.list_records(session_id))


@app.post(
    "/api/sessions/{session_id}/records",
    response_model=SessionState,
    status_code=201,
    tags=["记录"],
)
def append_record(session_id: int, payload: RecordIn) -> SessionState:
    """逐次登记一笔：停下方位 + 本次转角估计范围。

    先把新读数接到整串末尾完整复核；若无解，返回 409 和最早对不上的笔号，
    且本笔不写入。
    """
    session_row = _get_session_or_404(session_id)
    existing = db.list_records(session_id)
    next_seq = len(existing) + 1

    candidate_rows = [
        solver.Record(r["heading"], r["delta_min"], r["delta_max"]) for r in existing
    ] + [solver.Record(payload.heading, payload.delta_min, payload.delta_max)]
    ev = solver.evaluate(
        session_row["lower_limit"],
        session_row["upper_limit"],
        session_row["handover_heading"],
        candidate_rows,
    )
    if ev.first_conflict_seq is not None:
        failing = RecordOut(
            seq=ev.first_conflict_seq,
            heading=payload.heading,
            delta_min=payload.delta_min,
            delta_max=payload.delta_max,
        )
        raise _conflict(ev, ev.first_conflict_seq, failing)

    db.insert_record(
        session_id, next_seq, payload.heading, payload.delta_min, payload.delta_max
    )
    return _build_state(session_row, db.list_records(session_id))


@app.put(
    "/api/sessions/{session_id}/records/{seq}",
    response_model=SessionState,
    tags=["记录"],
)
def correct_record(session_id: int, seq: int, payload: RecordIn) -> SessionState:
    """更正第 seq 笔旧记录。

    更正后按整串记录（含该笔之后的所有新读数）从头复核；任一笔记不上就
    返回 409 并指出最早对不上的那笔，原记录保持不变。
    """
    session_row = _get_session_or_404(session_id)
    target = db.get_record(session_id, seq)
    if target is None:
        raise HTTPException(status_code=404, detail=f"第 {seq} 笔记录不存在")

    rows = db.list_records(session_id)
    candidate_records: list[solver.Record] = []
    for r in rows:
        if r["seq"] == seq:
            candidate_records.append(
                solver.Record(payload.heading, payload.delta_min, payload.delta_max)
            )
        else:
            candidate_records.append(
                solver.Record(r["heading"], r["delta_min"], r["delta_max"])
            )

    ev = solver.evaluate(
        session_row["lower_limit"],
        session_row["upper_limit"],
        session_row["handover_heading"],
        candidate_records,
    )
    if ev.first_conflict_seq is not None:
        failing_seq = ev.first_conflict_seq
        if failing_seq == seq:
            failing = RecordOut(
                seq=seq,
                heading=payload.heading,
                delta_min=payload.delta_min,
                delta_max=payload.delta_max,
            )
        else:
            fr = rows[failing_seq - 1]
            failing = _record_out(fr)
        raise _conflict(ev, failing_seq, failing)

    db.update_record(
        session_id, seq, payload.heading, payload.delta_min, payload.delta_max
    )
    return _build_state(session_row, db.list_records(session_id))
