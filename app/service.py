"""业务服务层：校验、单据分组、增量重算与查询。

增量重算策略
------------
每次单据补交/更正/撤销后，只对“受影响的组”重算：
  1. 取该站全部有效单据重新做连通分量（区间重叠即同组，传递相连也同组）；
  2. 单号在变更集合内的旧组判为受影响，删除其 groups/results 行；
  3. 新分量若与某个未受影响旧组的单号集合完全一致，直接沿用，不重判；
  4. 其余新分量各自独立求解并写入；拆出的多个组在这里分别重判。
全程在一个 SQLite 事务内完成，任何一步失败整体回滚。
"""

from typing import List, Optional, Set

from . import db
from .errors import DomainError
from .solver import solve_group
from .timeutil import hour_to_iso, now_iso, parse_iso_hour

MAX_OUTAGE_HOURS = 72


# ---------------------------------------------------------------- 基础查询

def _outages(conn, station_id: str) -> List[dict]:
    rows = conn.execute(
        "SELECT * FROM outages WHERE station_id=? ORDER BY start_hour",
        (station_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _active_tickets(conn, station_id: str) -> List[dict]:
    rows = conn.execute(
        "SELECT * FROM tickets WHERE station_id=? AND status='active' ORDER BY start_hour, ticket_no",
        (station_id,),
    ).fetchall()
    return [dict(r) for r in rows]


def _all_ticket_nos_for_station(conn, station_id: str) -> Set[str]:
    rows = conn.execute(
        "SELECT ticket_no FROM tickets WHERE station_id=?", (station_id,)
    ).fetchall()
    return {r["ticket_no"] for r in rows}


def _assert_inside_outage(conn, station_id: str, start_hour: int, end_hour: int) -> None:
    row = conn.execute(
        "SELECT 1 FROM outages WHERE station_id=? AND start_hour<=? AND end_hour>=? LIMIT 1",
        (station_id, start_hour, end_hour),
    ).fetchone()
    if row is None:
        raise DomainError(
            f"单据区间 [{hour_to_iso(start_hour)}, {hour_to_iso(end_hour)}) "
            f"不在站 {station_id} 已登记的任何断档内"
        )


# ---------------------------------------------------------------- 分组

def _build_components(tickets: List[dict]) -> List[dict]:
    """区间重叠（含传递）的单据归为同一连通分量。"""
    ordered = sorted(tickets, key=lambda t: (t["start_hour"], t["end_hour"]))
    components: List[dict] = []
    for t in ordered:
        merged_into: List[dict] = []
        for comp in components:
            # 半开区间重叠：t.start < comp.end 且 comp.start < t.end
            if t["start_hour"] < comp["end_hour"] and comp["start_hour"] < t["end_hour"]:
                merged_into.append(comp)
        if not merged_into:
            components.append({
                "start_hour": t["start_hour"],
                "end_hour": t["end_hour"],
                "ticket_nos": [t["ticket_no"]],
            })
            continue
        target = merged_into[0]
        target["start_hour"] = min(target["start_hour"], t["start_hour"])
        target["end_hour"] = max(target["end_hour"], t["end_hour"])
        target["ticket_nos"].append(t["ticket_no"])
        for other in merged_into[1:]:
            target["start_hour"] = min(target["start_hour"], other["start_hour"])
            target["end_hour"] = max(target["end_hour"], other["end_hour"])
            target["ticket_nos"].extend(other["ticket_nos"])
            components.remove(other)
    for comp in components:
        comp["ticket_nos"] = sorted(comp["ticket_nos"])
    return components


# ---------------------------------------------------------------- 增量重算

def _recompute_station(conn, station_id: str, changed_nos: Set[str]) -> None:
    tickets = _active_tickets(conn, station_id)
    new_components = _build_components(tickets)

    old_groups = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM groups WHERE station_id=? ORDER BY group_id", (station_id,)
        ).fetchall()
    ]
    old_by_id = {g["group_id"]: g for g in old_groups}

    # 含变更单号的新分量（撤销时该集合为空，因为撤销单已不在有效单中）
    changed_comps = [
        c for c in new_components if set(c["ticket_nos"]) & changed_nos
    ]
    changed_hours: Set[int] = set()
    for c in changed_comps:
        changed_hours.update(range(c["start_hour"], c["end_hour"]))

    # 受影响旧组：组内含变更单号（更正/撤销），或与受影响新分量的小时范围相交
    # （新单并入旧组时，旧组单号里还没有这张新单，只能靠小时相交识别）
    affected_ids: Set[int] = set()
    affected_hours: Set[int] = set()
    for g in old_groups:
        nos = set(g["ticket_nos"].split(",")) if g["ticket_nos"] else set()
        overlap_changed_hours = any(
            h in changed_hours for h in range(g["start_hour"], g["end_hour"])
        )
        if (nos & changed_nos) or overlap_changed_hours:
            affected_ids.add(g["group_id"])
            affected_hours.update(range(g["start_hour"], g["end_hour"]))
    # 新分量扩展到的小时也要纳入删除范围（新单把组范围撑大的情况）
    affected_hours |= changed_hours

    if affected_hours:
        conn.execute(
            "DELETE FROM results WHERE station_id=? AND hour IN (%s)"
            % ",".join("?" * len(affected_hours)),
            [station_id, *sorted(affected_hours)],
        )
    if affected_ids:
        conn.execute(
            "DELETE FROM groups WHERE group_id IN (%s)" % ",".join("?" * len(affected_ids)),
            list(affected_ids),
        )

    # 未受影响旧组：单号集合一致的新分量直接沿用，不重判
    reusable = [g for gid, g in old_by_id.items() if gid not in affected_ids]
    stamp = now_iso()
    ticket_by_no = {t["ticket_no"]: t for t in tickets}

    for comp in new_components:
        new_set = set(comp["ticket_nos"])
        reused = None
        for g in reusable:
            old_set = set(g["ticket_nos"].split(",")) if g["ticket_nos"] else set()
            if (
                old_set == new_set
                and g["start_hour"] == comp["start_hour"]
                and g["end_hour"] == comp["end_hour"]
            ):
                reused = g
                break
        if reused is not None:
            reusable.remove(reused)
            continue

        comp_tickets = [ticket_by_no[no] for no in comp["ticket_nos"]]
        feasible, covered_hours, hour_result = solve_group(comp_tickets)
        status = "feasible" if feasible else "infeasible"
        cur = conn.execute(
            "INSERT INTO groups(station_id, start_hour, end_hour, status, ticket_nos, updated_at)"
            " VALUES(?,?,?,?,?,?)",
            (
                station_id,
                comp["start_hour"],
                comp["end_hour"],
                status,
                ",".join(comp["ticket_nos"]),
                stamp,
            ),
        )
        group_id = cur.lastrowid
        if not feasible:
            for h in covered_hours:
                conn.execute(
                    "INSERT INTO results(station_id, hour, group_id, status, amount_tenth_mm)"
                    " VALUES(?,?,?,?,?)",
                    (station_id, h, group_id, "infeasible", None),
                )
        else:
            for h, (hstatus, amount) in hour_result.items():
                conn.execute(
                    "INSERT INTO results(station_id, hour, group_id, status, amount_tenth_mm)"
                    " VALUES(?,?,?,?,?)",
                    (station_id, h, group_id, hstatus, amount),
                )


# ---------------------------------------------------------------- 断档登记

def register_outage(payload: dict) -> dict:
    station_id = payload["station_id"]
    start_hour = parse_iso_hour(payload["start"])
    end_hour = parse_iso_hour(payload["end"])
    if end_hour <= start_hour:
        raise DomainError("断档终点必须晚于起点（半开区间，含起点不含终点）")
    if end_hour - start_hour > MAX_OUTAGE_HOURS:
        raise DomainError(f"断档最长 {MAX_OUTAGE_HOURS} 小时，本次申请 {end_hour - start_hour} 小时")

    with db.write_lock():
        conn = db.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            for o in _outages(conn, station_id):
                if start_hour < o["end_hour"] and o["start_hour"] < end_hour:
                    raise DomainError(
                        f"与已登记断档 [{hour_to_iso(o['start_hour'])}, "
                        f"{hour_to_iso(o['end_hour'])}) 重叠"
                    )
            stamp = now_iso()
            conn.execute(
                "INSERT INTO outages(station_id, start_hour, end_hour, created_at)"
                " VALUES(?,?,?,?)",
                (station_id, start_hour, end_hour, stamp),
            )
            conn.execute("COMMIT")
            return {
                "station_id": station_id,
                "start": hour_to_iso(start_hour),
                "end": hour_to_iso(end_hour),
                "hours": end_hour - start_hour,
                "created_at": stamp,
            }
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def list_outages(station_id: str) -> List[dict]:
    conn = db.connect()
    try:
        out = []
        for o in _outages(conn, station_id):
            out.append({
                "station_id": o["station_id"],
                "start": hour_to_iso(o["start_hour"]),
                "end": hour_to_iso(o["end_hour"]),
                "hours": o["end_hour"] - o["start_hour"],
                "created_at": o["created_at"],
            })
        return out
    finally:
        conn.close()


# ---------------------------------------------------------------- 单据写操作

def _ticket_row_to_out(r: dict) -> dict:
    return {
        "ticket_no": r["ticket_no"],
        "station_id": r["station_id"],
        "start": hour_to_iso(r["start_hour"]),
        "end": hour_to_iso(r["end_hour"]),
        "amount_tenth_mm": r["amount_tenth_mm"],
        "amount_mm": r["amount_tenth_mm"] / 10,
        "status": r["status"],
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def submit_ticket(payload: dict) -> dict:
    no = payload["ticket_no"]
    station_id = payload["station_id"]
    start_hour = parse_iso_hour(payload["start"])
    end_hour = parse_iso_hour(payload["end"])
    amount = payload["amount_tenth_mm"]
    if end_hour <= start_hour:
        raise DomainError("单据终点必须晚于起点（半开区间，含起点不含终点）")

    with db.write_lock():
        conn = db.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            exists = conn.execute(
                "SELECT 1 FROM tickets WHERE ticket_no=?", (no,)
            ).fetchone()
            if exists:
                raise DomainError(f"单号 {no} 已存在，补交请使用新单号；更正请走更正接口", 409)
            _assert_inside_outage(conn, station_id, start_hour, end_hour)
            stamp = now_iso()
            conn.execute(
                "INSERT INTO tickets(ticket_no, station_id, start_hour, end_hour,"
                " amount_tenth_mm, status, created_at, updated_at)"
                " VALUES(?,?,?,?,?,'active',?,?)",
                (no, station_id, start_hour, end_hour, amount, stamp, stamp),
            )
            _recompute_station(conn, station_id, {no})
            conn.execute("COMMIT")
            row = conn.execute("SELECT * FROM tickets WHERE ticket_no=?", (no,)).fetchone()
            return _ticket_row_to_out(dict(row))
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def update_ticket(ticket_no: str, payload: dict) -> dict:
    with db.write_lock():
        conn = db.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM tickets WHERE ticket_no=?", (ticket_no,)).fetchone()
            if row is None:
                raise DomainError(f"单号 {ticket_no} 不存在", 404)
            old = dict(row)
            if old["status"] != "active":
                raise DomainError(f"单号 {ticket_no} 已撤销，不能更正", 409)

            start_hour = parse_iso_hour(payload["start"]) if payload.get("start") is not None else old["start_hour"]
            end_hour = parse_iso_hour(payload["end"]) if payload.get("end") is not None else old["end_hour"]
            amount = payload.get("amount_tenth_mm")
            amount = old["amount_tenth_mm"] if amount is None else amount
            if end_hour <= start_hour:
                raise DomainError("单据终点必须晚于起点（半开区间，含起点不含终点）")
            _assert_inside_outage(conn, old["station_id"], start_hour, end_hour)

            stamp = now_iso()
            conn.execute(
                "UPDATE tickets SET start_hour=?, end_hour=?, amount_tenth_mm=?, updated_at=?"
                " WHERE ticket_no=?",
                (start_hour, end_hour, amount, stamp, ticket_no),
            )
            _recompute_station(conn, old["station_id"], {ticket_no})
            conn.execute("COMMIT")
            row = conn.execute("SELECT * FROM tickets WHERE ticket_no=?", (ticket_no,)).fetchone()
            return _ticket_row_to_out(dict(row))
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def revoke_ticket(ticket_no: str) -> dict:
    with db.write_lock():
        conn = db.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT * FROM tickets WHERE ticket_no=?", (ticket_no,)).fetchone()
            if row is None:
                raise DomainError(f"单号 {ticket_no} 不存在", 404)
            old = dict(row)
            if old["status"] != "active":
                raise DomainError(f"单号 {ticket_no} 已处于撤销状态", 409)
            stamp = now_iso()
            conn.execute(
                "UPDATE tickets SET status='revoked', updated_at=? WHERE ticket_no=?",
                (stamp, ticket_no),
            )
            _recompute_station(conn, old["station_id"], {ticket_no})
            conn.execute("COMMIT")
            row = conn.execute("SELECT * FROM tickets WHERE ticket_no=?", (ticket_no,)).fetchone()
            return _ticket_row_to_out(dict(row))
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()


def get_ticket(ticket_no: str) -> dict:
    conn = db.connect()
    try:
        row = conn.execute("SELECT * FROM tickets WHERE ticket_no=?", (ticket_no,)).fetchone()
        if row is None:
            raise DomainError(f"单号 {ticket_no} 不存在", 404)
        return _ticket_row_to_out(dict(row))
    finally:
        conn.close()


# ---------------------------------------------------------------- 查询

def query_hours(station_id: str, start_iso: str, end_iso: str) -> dict:
    start_hour = parse_iso_hour(start_iso)
    end_hour = parse_iso_hour(end_iso)
    if end_hour <= start_hour:
        raise DomainError("查询终点必须晚于起点")

    conn = db.connect()
    try:
        outages = _outages(conn, station_id)
        result_rows = {
            r["hour"]: dict(r)
            for r in conn.execute(
                "SELECT * FROM results WHERE station_id=? AND hour>=? AND hour<? ORDER BY hour",
                (station_id, start_hour, end_hour),
            ).fetchall()
        }
        infeasible_groups = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM groups WHERE station_id=? AND status='infeasible'"
                " AND start_hour<? AND end_hour>? ORDER BY group_id",
                (station_id, end_hour, start_hour),
            ).fetchall()
        ]

        hours_out: List[dict] = []
        for h in range(start_hour, end_hour):
            if h in result_rows:
                r = result_rows[h]
                amount = r["amount_tenth_mm"]
                hours_out.append({
                    "station_id": station_id,
                    "hour": hour_to_iso(h),
                    "status": r["status"],
                    "amount_tenth_mm": amount,
                    "amount_mm": None if amount is None else amount / 10,
                    "group_id": r["group_id"],
                })
                continue
            inside = any(o["start_hour"] <= h < o["end_hour"] for o in outages)
            hours_out.append({
                "station_id": station_id,
                "hour": hour_to_iso(h),
                "status": "no_ticket" if inside else "outside_outage",
                "amount_tenth_mm": None,
                "amount_mm": None,
                "group_id": None,
            })

        return {
            "station_id": station_id,
            "start": hour_to_iso(start_hour),
            "end": hour_to_iso(end_hour),
            "hours": hours_out,
            "infeasible_groups": [
                {
                    "group_id": g["group_id"],
                    "ticket_nos": g["ticket_nos"].split(",") if g["ticket_nos"] else [],
                    "start": hour_to_iso(g["start_hour"]),
                    "end": hour_to_iso(g["end_hour"]),
                }
                for g in infeasible_groups
            ],
        }
    finally:
        conn.close()


def list_groups(station_id: Optional[str] = None) -> List[dict]:
    conn = db.connect()
    try:
        if station_id:
            rows = conn.execute(
                "SELECT * FROM groups WHERE station_id=? ORDER BY station_id, group_id",
                (station_id,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM groups ORDER BY station_id, group_id").fetchall()
        return [
            {
                "group_id": r["group_id"],
                "station_id": r["station_id"],
                "start": hour_to_iso(r["start_hour"]),
                "end": hour_to_iso(r["end_hour"]),
                "status": r["status"],
                "ticket_nos": r["ticket_nos"].split(",") if r["ticket_nos"] else [],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]
    finally:
        conn.close()
