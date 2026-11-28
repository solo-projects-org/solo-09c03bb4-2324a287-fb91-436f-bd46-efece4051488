"""FastAPI 入口。"""

from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse

from . import db, service
from .errors import DomainError
from .schemas import (
    GroupOut,
    OutageIn,
    OutageOut,
    QueryResponse,
    TicketIn,
    TicketOut,
    TicketUpdate,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(
    title="水文数仓小时雨量补算服务",
    version="1.0.0",
    lifespan=lifespan,
    description=(
        "雨量站断电期间，人工累计单与补回遥测单重叠时的小时雨量补算。\n\n"
        "- 雨量单位：amount_tenth_mm，0.1 毫米的非负整数倍（15 = 1.5mm）\n"
        "- 时间单位：UTC 整点 ISO-8601（Z 结尾），区间均为半开 [start, end)\n"
        "- 共用小时的单据归为一组（传递相连同组），组内逐小时判定唯一/多解/无解"
    ),
)


@app.exception_handler(DomainError)
def _domain_error_handler(request, exc: DomainError):
    return JSONResponse(status_code=exc.status, content={"detail": exc.message})


@app.get("/health")
def health():
    return {"status": "ok"}


# ---------------- 断档登记 ----------------

@app.post("/outages", response_model=OutageOut, status_code=201, tags=["断档"])
def register_outage(payload: OutageIn):
    return service.register_outage(payload.model_dump())


@app.get("/outages/{station_id}", response_model=list[OutageOut], tags=["断档"])
def list_outages(station_id: str):
    return service.list_outages(station_id)


# ---------------- 单据 ----------------

@app.post("/tickets", response_model=TicketOut, status_code=201, tags=["单据"])
def submit_ticket(payload: TicketIn):
    return service.submit_ticket(payload.model_dump())


@app.patch("/tickets/{ticket_no}", response_model=TicketOut, tags=["单据"])
def update_ticket(ticket_no: str, payload: TicketUpdate):
    return service.update_ticket(ticket_no, payload.model_dump(exclude_unset=True))


@app.delete("/tickets/{ticket_no}", response_model=TicketOut, tags=["单据"])
def revoke_ticket(ticket_no: str):
    return service.revoke_ticket(ticket_no)


@app.get("/tickets/{ticket_no}", response_model=TicketOut, tags=["单据"])
def get_ticket(ticket_no: str):
    return service.get_ticket(ticket_no)


# ---------------- 结果查询 ----------------

@app.get("/stations/{station_id}/hours", response_model=QueryResponse, tags=["结果"])
def query_hours(
    station_id: str,
    start: str = Query(..., description="起始 UTC 整点，含"),
    end: str = Query(..., description="结束 UTC 整点，不含"),
):
    return service.query_hours(station_id, start, end)


@app.get("/groups", response_model=list[GroupOut], tags=["结果"])
def list_groups(station_id: Optional[str] = Query(default=None)):
    return service.list_groups(station_id)
