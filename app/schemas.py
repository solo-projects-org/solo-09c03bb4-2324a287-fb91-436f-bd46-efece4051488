"""Pydantic 请求/响应模型。"""

from typing import List, Optional

from pydantic import BaseModel, Field


class OutageIn(BaseModel):
    station_id: str = Field(..., min_length=1, max_length=64, examples=["ST001"])
    start: str = Field(..., description="断档起点 UTC 整点 ISO-8601，含", examples=["2026-01-01T00:00:00Z"])
    end: str = Field(..., description="断档终点 UTC 整点 ISO-8601，不含", examples=["2026-01-03T00:00:00Z"])


class OutageOut(BaseModel):
    station_id: str
    start: str
    end: str
    hours: int
    created_at: str


class TicketIn(BaseModel):
    ticket_no: str = Field(..., min_length=1, max_length=64, examples=["T1001"])
    station_id: str = Field(..., min_length=1, max_length=64, examples=["ST001"])
    start: str = Field(..., description="单据区间起点 UTC 整点，含", examples=["2026-01-01T00:00:00Z"])
    end: str = Field(..., description="单据区间终点 UTC 整点，不含", examples=["2026-01-01T03:00:00Z"])
    amount_tenth_mm: int = Field(
        ..., ge=0, description="累计雨量，单位 0.1 毫米的非负整数倍，如 15 表示 1.5 毫米"
    )


class TicketUpdate(BaseModel):
    start: Optional[str] = None
    end: Optional[str] = None
    amount_tenth_mm: Optional[int] = Field(default=None, ge=0)


class TicketOut(BaseModel):
    ticket_no: str
    station_id: str
    start: str
    end: str
    amount_tenth_mm: int
    amount_mm: float
    status: str
    created_at: str
    updated_at: str


class HourResult(BaseModel):
    station_id: str
    hour: str
    status: str = Field(..., description="unique=已定值；non_unique=多解不唯一；infeasible=所在组无解；no_ticket=无单覆盖；outside_outage=不在任何断档内")
    amount_tenth_mm: Optional[int] = None
    amount_mm: Optional[float] = None
    group_id: Optional[int] = None


class InfeasibleGroup(BaseModel):
    group_id: int
    ticket_nos: List[str]
    start: str
    end: str


class QueryResponse(BaseModel):
    station_id: str
    start: str
    end: str
    hours: List[HourResult]
    infeasible_groups: List[InfeasibleGroup]


class GroupOut(BaseModel):
    group_id: int
    station_id: str
    start: str
    end: str
    status: str
    ticket_nos: List[str]
    updated_at: str
