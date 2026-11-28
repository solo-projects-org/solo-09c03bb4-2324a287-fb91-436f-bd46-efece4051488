"""端到端 API 测试：登记、单据生命周期、分组、增量重算、原子语义。"""


def _post_ticket(client, no, start, end, amount, station="ST001"):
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


def test_outage_validation_and_72h_cap(client, outage):
    r = client.post("/outages", json={
        "station_id": "S1",
        "start": "2026-01-01T00:00:00Z",
        "end": "2026-01-04T01:00:00Z",  # 73 小时
    })
    assert r.status_code == 400 and "72" in r.json()["detail"]

    r = client.post("/outages", json={
        "station_id": "S1",
        "start": "2026-01-01T01:30:00Z",  # 非整点
        "end": "2026-01-01T03:00:00Z",
    })
    assert r.status_code == 422

    r = client.post("/outages", json={
        "station_id": "S1",
        "start": "2026-01-01T03:00:00Z",  # 缺时区
        "end": "2026-01-01T04:00:00",
    })
    assert r.status_code == 422

    outage("S1", "2026-01-01T00:00:00Z", "2026-01-04T00:00:00Z")  # 恰好 72h
    # 重叠拒绝
    r = client.post("/outages", json={
        "station_id": "S1",
        "start": "2026-01-03T00:00:00Z",
        "end": "2026-01-05T00:00:00Z",
    })
    assert r.status_code == 400
    # 紧邻不重叠可以
    r = client.post("/outages", json={
        "station_id": "S1",
        "start": "2026-01-04T00:00:00Z",
        "end": "2026-01-05T00:00:00Z",
    })
    assert r.status_code == 201


def test_ticket_must_be_inside_outage_and_non_negative(client, outage):
    outage()
    r = client.post("/tickets", json={
        "ticket_no": "T1", "station_id": "ST001",
        "start": "2026-01-02T23:00:00Z", "end": "2026-01-03T01:00:00Z",
        "amount_tenth_mm": 5,
    })
    assert r.status_code == 400  # 终点超出断档

    r = client.post("/tickets", json={
        "ticket_no": "T1", "station_id": "ST001",
        "start": "2026-01-01T00:00:00Z", "end": "2026-01-01T00:00:00Z",
        "amount_tenth_mm": 5,
    })
    assert r.status_code == 400  # 空区间

    r = client.post("/tickets", json={
        "ticket_no": "T1", "station_id": "ST001",
        "start": "2026-01-01T00:00:00Z", "end": "2026-01-01T01:00:00Z",
        "amount_tenth_mm": -1,
    })
    assert r.status_code == 422


def test_full_flow_unique_non_unique_no_ticket(client, outage):
    outage()
    # A: [0,2)=6（0.6mm），B: [1,3)=6，C: [0,1)=2 -> 逐小时全部唯一 2/4/2
    _post_ticket(client, "A", "2026-01-01T00:00:00Z", "2026-01-01T02:00:00Z", 6)
    _post_ticket(client, "B", "2026-01-01T01:00:00Z", "2026-01-01T03:00:00Z", 6)
    q = _query(client, "2026-01-01T00:00:00Z", "2026-01-01T03:00:00Z")
    assert [h["status"] for h in q["hours"]] == ["non_unique"] * 3  # 只有 A、B 时可平移

    _post_ticket(client, "C", "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z", 2)
    q = _query(client, "2026-01-01T00:00:00Z", "2026-01-01T03:00:00Z")
    assert [(h["status"], h["amount_tenth_mm"]) for h in q["hours"]] == [
        ("unique", 2), ("unique", 4), ("unique", 2),
    ]
    assert q["hours"][0]["amount_mm"] == 0.2
    assert q["infeasible_groups"] == []

    # 同组三单应归为一个 group
    groups = client.get("/groups", params={"station_id": "ST001"}).json()
    assert len(groups) == 1
    assert groups[0]["ticket_nos"] == ["A", "B", "C"]
    assert groups[0]["status"] == "feasible"

    # 无单覆盖的小时标 no_ticket；断档外标 outside_outage
    q = _query(client, "2026-01-01T03:00:00Z", "2026-01-01T05:00:00Z")
    assert [h["status"] for h in q["hours"]] == ["no_ticket", "no_ticket"]
    q = _query(client, "2026-01-03T00:00:00Z", "2026-01-03T02:00:00Z")
    assert [h["status"] for h in q["hours"]] == ["outside_outage", "outside_outage"]


def test_transitive_grouping(client, outage):
    outage()
    # A[0,2) 与 B[1,3) 相连，B 与 D[3,5) 不相连（端点相接不算重叠）
    # C[2,4) 同时接 B 和 D -> 四张单传递归同组
    _post_ticket(client, "A", "2026-01-01T00:00:00Z", "2026-01-01T02:00:00Z", 4)
    _post_ticket(client, "B", "2026-01-01T01:00:00Z", "2026-01-01T03:00:00Z", 4)
    _post_ticket(client, "C", "2026-01-01T02:00:00Z", "2026-01-01T04:00:00Z", 4)
    _post_ticket(client, "D", "2026-01-01T03:00:00Z", "2026-01-01T05:00:00Z", 4)
    # 另有一张完全不相连的单 E[6,7)
    _post_ticket(client, "E", "2026-01-01T06:00:00Z", "2026-01-01T07:00:00Z", 9)
    groups = client.get("/groups", params={"station_id": "ST001"}).json()
    assert len(groups) == 2
    big = next(g for g in groups if len(g["ticket_nos"]) == 4)
    assert big["ticket_nos"] == ["A", "B", "C", "D"]
    small = next(g for g in groups if len(g["ticket_nos"]) == 1)
    assert small["ticket_nos"] == ["E"]
    # E 是单小时单 => 唯一 9
    q = _query(client, "2026-01-01T06:00:00Z", "2026-01-01T07:00:00Z")
    assert q["hours"][0]["status"] == "unique"
    assert q["hours"][0]["amount_tenth_mm"] == 9


def test_infeasible_group_blank_with_ticket_nos_others_serve(client, outage):
    outage()
    # 无解组：A[0,2)=10 与 B[0,1)=3、C[1,2)=3 矛盾
    _post_ticket(client, "A", "2026-01-01T00:00:00Z", "2026-01-01T02:00:00Z", 10)
    _post_ticket(client, "B", "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z", 3)
    _post_ticket(client, "C", "2026-01-01T01:00:00Z", "2026-01-01T02:00:00Z", 3)
    # 独立别组：D[4,5)=7 单小时 => 唯一，照常供数
    _post_ticket(client, "D", "2026-01-01T04:00:00Z", "2026-01-01T05:00:00Z", 7)

    q = _query(client, "2026-01-01T00:00:00Z", "2026-01-01T05:00:00Z")
    statuses = {h["hour"]: h["status"] for h in q["hours"]}
    assert statuses["2026-01-01T00:00:00Z"] == "infeasible"
    assert statuses["2026-01-01T01:00:00Z"] == "infeasible"
    assert statuses["2026-01-01T04:00:00Z"] == "unique"
    assert q["hours"][-1]["amount_tenth_mm"] == 7
    # 无值
    for h in q["hours"][:2]:
        assert h["amount_tenth_mm"] is None and h["amount_mm"] is None
    assert len(q["infeasible_groups"]) == 1
    assert q["infeasible_groups"][0]["ticket_nos"] == ["A", "B", "C"]


def test_correction_and_revoke_incremental_recompute(client, outage):
    outage()
    _post_ticket(client, "A", "2026-01-01T00:00:00Z", "2026-01-01T02:00:00Z", 6)
    _post_ticket(client, "B", "2026-01-01T01:00:00Z", "2026-01-01T03:00:00Z", 6)
    _post_ticket(client, "C", "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z", 2)
    q = _query(client, "2026-01-01T00:00:00Z", "2026-01-01T03:00:00Z")
    assert [h["amount_tenth_mm"] for h in q["hours"]] == [2, 4, 2]

    # 更正 C 的量：C=0 -> x0=0, x1=6, x2=0
    r = client.patch("/tickets/C", json={"amount_tenth_mm": 0})
    assert r.status_code == 200 and r.json()["amount_tenth_mm"] == 0
    q = _query(client, "2026-01-01T00:00:00Z", "2026-01-01T03:00:00Z")
    assert [(h["status"], h["amount_tenth_mm"]) for h in q["hours"]] == [
        ("unique", 0), ("unique", 6), ("unique", 0),
    ]

    # 更正区间：把 C 改到 [2,3)=0，组结构不变但钉的是 x2
    r = client.patch("/tickets/C", json={
        "start": "2026-01-01T02:00:00Z",
        "end": "2026-01-01T03:00:00Z",
    })
    assert r.status_code == 200
    q = _query(client, "2026-01-01T00:00:00Z", "2026-01-01T03:00:00Z")
    assert [(h["status"], h["amount_tenth_mm"]) for h in q["hours"]] == [
        ("unique", 0), ("unique", 6), ("unique", 0),
    ]

    # 撤销 C：回到 A+B 的可平移情形，全部 non_unique；原小时定值被清除
    r = client.delete("/tickets/C")
    assert r.status_code == 200 and r.json()["status"] == "revoked"
    q = _query(client, "2026-01-01T00:00:00Z", "2026-01-01T03:00:00Z")
    assert [h["status"] for h in q["hours"]] == ["non_unique"] * 3
    assert all(h["amount_tenth_mm"] is None for h in q["hours"])

    # 重复撤销 409；撤销单不能更正
    assert client.delete("/tickets/C").status_code == 409
    assert client.patch("/tickets/C", json={"amount_tenth_mm": 1}).status_code == 409


def test_group_split_on_revoke_each_rejudged(client, outage):
    outage()
    # A[0,2)=4, B[1,3)=4 相连同组；D[3,5) 与 B 端点相接不重叠 -> 本就两组
    _post_ticket(client, "A", "2026-01-01T00:00:00Z", "2026-01-01T02:00:00Z", 4)
    _post_ticket(client, "B", "2026-01-01T01:00:00Z", "2026-01-01T03:00:00Z", 4)
    _post_ticket(client, "L", "2026-01-01T02:00:00Z", "2026-01-01T04:00:00Z", 4)
    _post_ticket(client, "D", "2026-01-01T03:00:00Z", "2026-01-01T05:00:00Z", 4)
    groups = client.get("/groups", params={"station_id": "ST001"}).json()
    assert len(groups) == 1 and groups[0]["ticket_nos"] == ["A", "B", "D", "L"]

    # 撤销桥梁 L -> 拆成两组：A+B 与 D，各自重判
    client.delete("/tickets/L")
    groups = client.get("/groups", params={"station_id": "ST001"}).json()
    assert len(groups) == 2
    assert {tuple(g["ticket_nos"]) for g in groups} == {("A", "B"), ("D",)}
    # D 是 [3,5) 总量 4 跨两小时 => non_unique
    q = _query(client, "2026-01-01T03:00:00Z", "2026-01-01T05:00:00Z")
    assert [h["status"] for h in q["hours"]] == ["non_unique", "non_unique"]


def test_unaffected_group_kept_when_other_group_changes(client, outage):
    outage()
    # 组1：E[6,7)=9 唯一；组2：A/B/C 唯一解
    _post_ticket(client, "E", "2026-01-01T06:00:00Z", "2026-01-01T07:00:00Z", 9)
    _post_ticket(client, "A", "2026-01-01T00:00:00Z", "2026-01-01T02:00:00Z", 6)
    _post_ticket(client, "B", "2026-01-01T01:00:00Z", "2026-01-01T03:00:00Z", 6)
    _post_ticket(client, "C", "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z", 2)

    before = client.get("/groups").json()
    e_group = next(g for g in before if g["ticket_nos"] == ["E"])
    # 更正 A：只影响 A/B/C 组，E 组 group_id 应保持不变（沿用不重判）
    client.patch("/tickets/A", json={"amount_tenth_mm": 8})
    after = client.get("/groups").json()
    e_group_after = next(g for g in after if g["ticket_nos"] == ["E"])
    assert e_group_after["group_id"] == e_group["group_id"]

    q = _query(client, "2026-01-01T06:00:00Z", "2026-01-01T07:00:00Z")
    assert q["hours"][0]["amount_tenth_mm"] == 9


def test_duplicate_ticket_no_and_404(client, outage):
    outage()
    _post_ticket(client, "A", "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z", 5)
    r = client.post("/tickets", json={
        "ticket_no": "A", "station_id": "ST001",
        "start": "2026-01-01T01:00:00Z", "end": "2026-01-01T02:00:00Z",
        "amount_tenth_mm": 5,
    })
    assert r.status_code == 409
    assert client.get("/tickets/NOPE").status_code == 404
    assert client.patch("/tickets/NOPE", json={"amount_tenth_mm": 1}).status_code == 404


def test_atomicity_on_write_failure(client, outage, monkeypatch):
    outage()
    _post_ticket(client, "A", "2026-01-01T00:00:00Z", "2026-01-01T02:00:00Z", 6)

    # 让重算过程中的写入抛错：单据已 INSERT 但事务必须整体回滚
    from app import service

    real = service.solve_group

    def boom(tickets):
        raise RuntimeError("simulated storage failure")

    monkeypatch.setattr(service, "solve_group", boom)
    r = client.post("/tickets", json={
        "ticket_no": "B", "station_id": "ST001",
        "start": "2026-01-01T01:00:00Z", "end": "2026-01-01T03:00:00Z",
        "amount_tenth_mm": 6,
    })
    assert r.status_code == 500
    monkeypatch.setattr(service, "solve_group", real)

    # B 不应残留；A 的结果保持原样
    assert client.get("/tickets/B").status_code == 404
    q = _query(client, "2026-01-01T00:00:00Z", "2026-01-01T02:00:00Z")
    assert [h["status"] for h in q["hours"]] == ["non_unique", "non_unique"]
    groups = client.get("/groups").json()
    assert len(groups) == 1 and groups[0]["ticket_nos"] == ["A"]


def test_two_stations_isolated(client, outage):
    outage("ST001", "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z")
    outage("ST002", "2026-01-01T00:00:00Z", "2026-01-02T00:00:00Z")
    _post_ticket(client, "A", "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z", 5, station="ST001")
    # ST002 同小时无单
    q = _query(client, "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z", station="ST002")
    assert q["hours"][0]["status"] == "no_ticket"
    q = _query(client, "2026-01-01T00:00:00Z", "2026-01-01T01:00:00Z", station="ST001")
    assert q["hours"][0]["status"] == "unique"
