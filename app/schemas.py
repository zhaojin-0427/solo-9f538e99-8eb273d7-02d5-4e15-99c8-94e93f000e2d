"""请求/响应模型与入参校验。"""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, model_validator


class SessionCreate(BaseModel):
    """录入交班时的累计角上下限与交班方位。"""

    lower_limit: int = Field(..., description="累计角下限（整数度，含）")
    upper_limit: int = Field(..., description="累计角上限（整数度，含）")
    handover_heading: int = Field(
        ..., ge=0, le=359, description="交班时数显方位，0..359（累计角 mod 360 的非负余数）"
    )

    @model_validator(mode="after")
    def _check_limits(self) -> "SessionCreate":
        if self.lower_limit > self.upper_limit:
            raise ValueError("累计角下限 lower_limit 不能大于上限 upper_limit")
        return self


class RecordIn(BaseModel):
    """登记一笔停下读数与本次转角的估计范围。

    每次只朝一个方向转：范围必须整体非负（顺转）或整体非正（逆转），
    不允许横跨 0。角度一律整数。
    """

    heading: int = Field(..., ge=0, le=359, description="停下时的数显方位，0..359")
    delta_min: int = Field(..., description="本次转角估计范围下端（顺转为正、逆转为负）")
    delta_max: int = Field(..., description="本次转角估计范围上端")

    @model_validator(mode="after")
    def _check_range(self) -> "RecordIn":
        if self.delta_min > self.delta_max:
            raise ValueError("delta_min 不能大于 delta_max")
        if self.delta_min < 0 < self.delta_max:
            raise ValueError("每次只朝一个方向转：转角估计范围不能横跨 0（顺转为正、逆转为负）")
        return self


class RecordOut(BaseModel):
    seq: int = Field(..., description="笔序号，从 1 开始")
    heading: int
    delta_min: int
    delta_max: int
    updated_at: str | None = None


class SessionSummary(BaseModel):
    session_id: int
    lower_limit: int
    upper_limit: int
    handover_heading: int
    record_count: int


class SessionState(BaseModel):
    """整串记录复核后的台账状态。"""

    session_id: int
    lower_limit: int
    upper_limit: int
    handover_heading: int
    records: list[RecordOut]
    possible_cumulative_angles: list[int] = Field(
        ..., description="根据整串记录列出的当前所有可能累计角（升序）"
    )
    possible_count: int
    max_clockwise: int = Field(
        ..., description="对所有可能累计角都不越限的顺转最大转角（非负整数度）"
    )
    max_counterclockwise: int = Field(
        ..., description="对所有可能累计角都不越限的逆转最大转角（非负整数度）"
    )


class ConflictDetail(BaseModel):
    error: Literal["no_solution"]
    message: str
    earliest_failing_seq: int = Field(
        ..., description="最早对不上的那笔序号（1 起）；本次修改未入账"
    )
    failing_record: RecordOut
    possible_cumulative_angles_before: list[int] = Field(
        ..., description="该笔之前整串记录推出的可能累计角"
    )
