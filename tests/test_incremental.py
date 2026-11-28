"""连续补单的求解状态复用与失效测试。

覆盖：
  * 同组连续补单走增量路径，逐小时结果与全量求解一致（含无解组单号清单）；
  * 无解不缓存，下一次补单回退全量；
  * 更正/撤销后缓存与已提交单据不符，不会错误复用；
  * 写入失败回滚后缓存仍与库内单据一致；
  * 重启（清空进程内状态）后回退全量；
  * 合组/超出组原有范围回退全量；
  * 缓存签名被外部改动（模拟库内单据变化）后回退全量；
  * 损坏状态被拒绝并回退全量。
"""

import pytest

from app import service, solver as solver_mod
from app.solver import extend_state, solve_group


def _post(client, no, start, end, amount, station="ST001"):
    r = client.post("/tickets", json={
        "ticket_no": no, "station_id": station,
        "start": start, "end": end, "amount_tenth_mm": amount,
    })
    assert r.status_code == 201, r.text
    return r.json()


def _query(client, start, end, station="ST001"):
    r = client.get(f"/stations/{station}/hours", params={"start": start, "end": end})
    assert r.status_code == 200, r.text
    return r.json()


def _iso(hour, base="2026-01-01T00:00:00Z"):
    from app.timeutil import hour_to_iso, parse_iso_hour
    return hour_to_iso(parse_iso_hour(base) + hour)


def _full_solve_hours(tickets, start, end):
    """独立于服务缓存，用求解器对全部有效单据重新分组/全量求解。

    测试里的 start_hour/end_hour 是相对 2026-01-01T00:00:00Z 的小时，
    这里统一平移到绝对 epoch 小时，与 GET 查询返回的 key 对齐。
    """
    from app.timeutil import parse_iso_hour
    base = parse_iso_hour("2026-01-01T00:00:00Z")
    active = [
        {**t, "start_hour": t["start_hour"] + base, "end_hour": t["end_hour"] + base}
        for t in tickets if t["status"] == "active"
    ]
    comps = service._build_components(active)
    by_no = {t["ticket_no"]: t for t in active}
    out = {}
    infeasible = []
    for c in comps:
        res = solve_group([by_no[no] for no in c["ticket_nos"]])
        feasible, covered, hour_result = res
        if not feasible:
            infeasible.append(sorted(c["ticket_nos"]))
            for h in covered:
                out[h] = ("infeasible", None)
        else:
            for h, v in hour_result.items():
                out[h] = v
    return out, infeasible


def _snapshot(client, tickets, start_hour, end_hour):
    from app.timeutil import parse_iso_hour
    base = parse_iso_hour("2026-01-01T00:00:00Z")
    q = _query(client, _iso(start_hour), _iso(end_hour))
    got = {}
    for h in q["hours"]:
        got[parse_iso_hour(h["hour"])] = (h["status"], h["amount_tenth_mm"])
    expected, infeasible = _full_solve_hours(tickets, start_hour, end_hour)
    expected_at = {
        base + h: expected.get(base + h, ("no_ticket", None))
        for h in range(start_hour, end_hour)
    }
    assert got == expected_at
    assert sorted(i for i in infeasible) == sorted(
        sorted(g["ticket_nos"]) for g in q["infeasible_groups"]
    )


@pytest.fixture()
def counters(monkeypatch):
    """统计服务内部的全量求解与增量扩展调用次数（不统计测试自己的对照求解）。"""
    stats = {"full": 0, "extend": 0, "floyd": 0}
    real_solve = service.solve_group
    real_extend = service.extend_state
    real_floyd = solver_mod._floyd_warshall
    floyd_calls = [0]

    def solve(tickets):
        stats["full"] += 1
        before = floyd_calls[0]
        result = real_solve(tickets)
        stats["floyd"] += floyd_calls[0] - before
        return result

    def extend(state, ticket):
        result = real_extend(state, ticket)
        stats["extend"] += 1  # 仅统计真正成功的复用
        return result

    def floyd(matrix):
        floyd_calls[0] += 1
        return real_floyd(matrix)

    monkeypatch.setattr(service, "solve_group", solve)
    monkeypatch.setattr(service, "extend_state", extend)
    monkeypatch.setattr(solver_mod, "_floyd_warshall", floyd)
    return stats


def test_consecutive_backfill_is_incremental_and_matches_full(client, outage, counters):
    outage(end="2026-01-04T00:00:00Z")  # 72 小时
    _post(client, "BASE", _iso(0), _iso(72), 72)
    assert counters["full"] == 1
    assert counters["floyd"] == 1

    tickets = [{"ticket_no": "BASE", "station_id": "ST001", "start_hour": 0,
                "end_hour": 72, "amount_tenth_mm": 72, "status": "active"}]
    # 全部落在 [0,72) 组内，逐张补交
    plan = [
        ("A", 0, 2, 3), ("B", 1, 3, 4), ("C", 2, 5, 6), ("D", 10, 12, 2),
        ("E", 30, 33, 1), ("F", 60, 72, 10), ("G", 0, 1, 0), ("H", 71, 72, 0),
        ("I", 20, 25, 5), ("J", 5, 10, 2),
    ]
    for no, s, e, a in plan:
        _post(client, no, _iso(s), _iso(e), a)
        tickets.append({"ticket_no": no, "station_id": "ST001", "start_hour": s,
                        "end_hour": e, "amount_tenth_mm": a, "status": "active"})
        assert counters["full"] == 1, f"{no} 不应触发全量求解"
        assert counters["floyd"] == 1, f"{no} 不应触发 Floyd-Warshall"
        _snapshot(client, tickets, 0, 72)
    assert counters["extend"] == len(plan)


def test_incremental_infeasible_result_and_fallback(client, outage, counters):
    outage(end="2026-01-03T00:00:00Z")
    _post(client, "A", _iso(0), _iso(2), 10)
    tickets = [{"ticket_no": "A", "station_id": "ST001", "start_hour": 0,
                "end_hour": 2, "amount_tenth_mm": 10, "status": "active"}]
    # B、C 在组内，且与 A 矛盾 -> 增量路径可判定无解
    _post(client, "B", _iso(0), _iso(1), 3)
    tickets.append({"ticket_no": "B", "start_hour": 0, "end_hour": 1,
                    "amount_tenth_mm": 3, "status": "active", "station_id": "ST001"})
    assert counters["extend"] == 1
    _post(client, "C", _iso(1), _iso(2), 3)
    tickets.append({"ticket_no": "C", "start_hour": 1, "end_hour": 2,
                    "amount_tenth_mm": 3, "status": "active", "station_id": "ST001"})
    assert counters["extend"] == 2
    assert counters["full"] == 1

    q = _query(client, _iso(0), _iso(2))
    assert q["hours"][0]["status"] == "infeasible"
    assert q["infeasible_groups"][0]["ticket_nos"] == ["A", "B", "C"]

    # 无解组未缓存状态：下一张即使落在组内也必须全量求解
    _post(client, "D", _iso(0), _iso(2), 0)
    assert counters["full"] == 2
    assert counters["extend"] == 2
    tickets.append({"ticket_no": "D", "start_hour": 0, "end_hour": 2,
                    "amount_tenth_mm": 0, "status": "active", "station_id": "ST001"})
    _snapshot(client, tickets, 0, 2)


def test_correction_then_backfill_matches_full(client, outage, counters):
    outage()
    _post(client, "BASE", _iso(0), _iso(6), 6)
    _post(client, "A", _iso(0), _iso(2), 3)
    assert counters["extend"] == 1

    # 更正 A：组内单据变化，命中签名校验，不得再用旧状态增量
    r = client.patch("/tickets/A", json={"amount_tenth_mm": 0})
    assert r.status_code == 200
    assert counters["full"] == 2  # 更正本身全量重算
    assert counters["extend"] == 1

    tickets = [
        {"ticket_no": "BASE", "station_id": "ST001", "start_hour": 0,
         "end_hour": 6, "amount_tenth_mm": 6, "status": "active"},
        {"ticket_no": "A", "station_id": "ST001", "start_hour": 0,
         "end_hour": 2, "amount_tenth_mm": 0, "status": "active"},
    ]
    # 更正后的组已有与新数据相符的状态，下一张组内补单可以复用（增量）
    _post(client, "B", _iso(2), _iso(4), 2)
    assert counters["full"] == 2
    assert counters["extend"] == 2
    tickets.append({"ticket_no": "B", "station_id": "ST001", "start_hour": 2,
                    "end_hour": 4, "amount_tenth_mm": 2, "status": "active"})
    _snapshot(client, tickets, 0, 6)


def test_revoke_then_backfill_matches_full(client, outage, counters):
    outage()
    _post(client, "BASE", _iso(0), _iso(6), 6)
    _post(client, "A", _iso(0), _iso(2), 3)
    assert counters["extend"] == 1

    r = client.delete("/tickets/A")
    assert r.status_code == 200
    assert counters["full"] == 2
    assert counters["extend"] == 1

    tickets = [{"ticket_no": "BASE", "station_id": "ST001", "start_hour": 0,
                "end_hour": 6, "amount_tenth_mm": 6, "status": "active"},
               {"ticket_no": "A", "station_id": "ST001", "start_hour": 0,
                "end_hour": 2, "amount_tenth_mm": 3, "status": "revoked"}]
    # 撤销后组单号集合与缓存不符，新补单只能用撤销后重算的状态（增量）
    _post(client, "B", _iso(4), _iso(6), 2)
    assert counters["full"] == 2
    assert counters["extend"] == 2
    tickets.append({"ticket_no": "B", "station_id": "ST001", "start_hour": 4,
                    "end_hour": 6, "amount_tenth_mm": 2, "status": "active"})
    _snapshot(client, tickets, 0, 6)


def test_write_failure_does_not_poison_cache(client, outage, counters, monkeypatch):
    outage()
    _post(client, "BASE", _iso(0), _iso(6), 6)
    _post(client, "A", _iso(0), _iso(2), 3)
    assert counters["extend"] == 1

    real_recompute = service._recompute_station

    def compute_then_fail(conn, station_id, changed_nos, new_ticket_no=None):
        real_recompute(conn, station_id, changed_nos, new_ticket_no)
        raise RuntimeError("simulated failure before COMMIT")

    monkeypatch.setattr(service, "_recompute_station", compute_then_fail)
    r = client.post("/tickets", json={
        "ticket_no": "B", "station_id": "ST001",
        "start": _iso(2), "end": _iso(4), "amount_tenth_mm": 2,
    })
    assert r.status_code == 500
    monkeypatch.setattr(service, "_recompute_station", real_recompute)

    # B 未入账；缓存未被替换，仍与库内 BASE/A 相符
    assert client.get("/tickets/B").status_code == 404
    tickets = [
        {"ticket_no": "BASE", "station_id": "ST001", "start_hour": 0,
         "end_hour": 6, "amount_tenth_mm": 6, "status": "active"},
        {"ticket_no": "A", "station_id": "ST001", "start_hour": 0,
         "end_hour": 2, "amount_tenth_mm": 3, "status": "active"},
    ]
    _snapshot(client, tickets, 0, 6)

    # 失败后的下一张补单可以复用（增量，未触发全量），且结果与全量一致
    _post(client, "C", _iso(2), _iso(4), 1)
    assert counters["full"] == 1 and counters["floyd"] == 1

    tickets.append({"ticket_no": "C", "station_id": "ST001", "start_hour": 2,
                    "end_hour": 4, "amount_tenth_mm": 1, "status": "active"})
    _snapshot(client, tickets, 0, 6)


def test_restart_without_state_falls_back_to_full(client, outage, counters):
    outage()
    _post(client, "BASE", _iso(0), _iso(6), 6)
    _post(client, "A", _iso(0), _iso(2), 3)
    assert counters["extend"] == 1

    service._solve_cache.clear()  # 相当于进程重启
    _post(client, "B", _iso(2), _iso(4), 2)
    assert counters["full"] == 2 and counters["extend"] == 1
    tickets = [
        {"ticket_no": "BASE", "station_id": "ST001", "start_hour": 0,
         "end_hour": 6, "amount_tenth_mm": 6, "status": "active"},
        {"ticket_no": "A", "station_id": "ST001", "start_hour": 0,
         "end_hour": 2, "amount_tenth_mm": 3, "status": "active"},
        {"ticket_no": "B", "station_id": "ST001", "start_hour": 2,
         "end_hour": 4, "amount_tenth_mm": 2, "status": "active"},
    ]
    _snapshot(client, tickets, 0, 6)


def test_merge_and_range_exceed_fall_back_to_full(client, outage, counters):
    outage()
    _post(client, "A", _iso(0), _iso(2), 3)
    _post(client, "B", _iso(4), _iso(6), 3)
    assert counters["full"] == 2  # 两张不相连，各自全量
    # 桥接单与两张都不相连（端点相接不算重叠）-> 仍是独立组，不合并
    # 改为真正跨界：[3,5) 与 B 重叠但超出 A 的组范围，仍是全量
    _post(client, "C", _iso(3), _iso(5), 2)
    assert counters["full"] == 3 and counters["extend"] == 0

    # 明目张胆的合组：D[1,4) 同时与 A、B、C 重叠 -> 全量
    _post(client, "D", _iso(1), _iso(4), 2)
    assert counters["full"] == 4 and counters["extend"] == 0

    # 超出组原有范围的扩展：E[5,7) 落在断档内、贴着 B 组 [3,6) 之后
    _post(client, "E", _iso(5), _iso(7), 0)
    assert counters["full"] == 5 and counters["extend"] == 0


def test_tampered_signature_causes_full_solve(client, outage, counters):
    outage()
    _post(client, "BASE", _iso(0), _iso(6), 6)
    _post(client, "A", _iso(0), _iso(2), 3)
    assert counters["extend"] == 1

    # 模拟库内单据在服务不知情下变化：缓存签名与当前已提交数据不符
    key = service._cache_key("ST001")
    entries = service._solve_cache[key]
    for entry in entries.values():
        entry["tickets"] = {"BASE": (0, 6, 999)}

    _post(client, "B", _iso(2), _iso(4), 2)
    assert counters["full"] == 2 and counters["extend"] == 1


def test_corrupt_state_falls_back_to_full(client, outage, counters):
    outage()
    _post(client, "BASE", _iso(0), _iso(6), 6)
    assert counters["full"] == 1
    key = service._cache_key("ST001")
    for entry in service._solve_cache[key].values():
        entry["state"]["v"] = 999  # 版本不符

    _post(client, "A", _iso(0), _iso(2), 3)
    assert counters["full"] == 2 and counters["extend"] == 0


# ---------------------------------------------------------------- 求解器级对照

def _t(no, s, e, a):
    return {"ticket_no": no, "start_hour": s, "end_hour": e, "amount_tenth_mm": a}


def test_extend_state_matches_full_solve_randomized():
    import random

    rng = random.Random(20261128)
    for _ in range(300):
        n = rng.randint(2, 12)
        base = [_t("BASE", 0, n, rng.randint(0, 30))]
        # 先构造若干落在组内的历史单据
        for i in range(rng.randint(0, 4)):
            s = rng.randint(0, n - 1)
            e = rng.randint(s + 1, n)
            base.append(_t(f"P{i}", s, e, rng.randint(0, 20)))
        failed = solve_group(base)
        if not failed[0]:
            continue
        solved = failed
        s = rng.randint(0, n - 1)
        e = rng.randint(s + 1, n)
        new = _t("NEW", s, e, rng.randint(0, 20))
        incremental = extend_state(solved.state, new)
        full = solve_group(base + [new])
        assert incremental == full
        assert (incremental.state is None) == (not incremental[0])


def test_extend_state_rejects_corrupt_or_out_of_range_state():
    solved = solve_group([_t("BASE", 0, 4, 5)])
    bad = {"v": 1, "boundaries": [0, 1], "covered": [0], "dist": [[0, None]]}
    with pytest.raises(ValueError):
        extend_state(bad, _t("X", 0, 1, 1))
    with pytest.raises(ValueError):
        extend_state(solved.state, _t("OUT", 4, 8, 1))  # 端点不在状态边界
    with pytest.raises(ValueError):
        extend_state({"v": 1}, _t("X", 0, 1, 1))
