"""求解器单元测试：唯一解、多解、无解、传递组、边界 0.1mm。"""

from app.solver import solve_group


def t(no, s, e, a):
    return {"ticket_no": no, "start_hour": s, "end_hour": e, "amount_tenth_mm": a}


def test_single_ticket_total_spread_is_non_unique():
    # [0,3) 总量 6：可行分配有 (6,0,0)/(0,6,0)... 每小时都不唯一
    feasible, covered, hr = solve_group([t("A", 0, 3, 6)])
    assert feasible
    assert covered == [0, 1, 2]
    assert all(hr[h][0] == "non_unique" for h in covered)


def test_overlapping_tickets_pin_hour():
    # A: [0,2)=6, B: [1,3)=6 -> x1 固定 = x0+x1=6 且 x1+x2=6，可平移 -> 全 non_unique
    feasible, _, hr = solve_group([t("A", 0, 2, 6), t("B", 1, 3, 6)])
    assert feasible
    assert all(hr[h][0] == "non_unique" for h in (0, 1, 2))

    # 再加 C: [0,1)=2 -> x0 固定 2，从而 x1=4、x2=2 全部固定
    feasible, _, hr = solve_group([t("A", 0, 2, 6), t("B", 1, 3, 6), t("C", 0, 1, 2)])
    assert feasible
    assert hr[0] == ("unique", 2)
    assert hr[1] == ("unique", 4)
    assert hr[2] == ("unique", 2)


def test_zero_amount_ticket_pins_zeros():
    # [1,2)=0 把该小时钉死为 0；[0,3)=3 的总量只能落在 0、2 两点 -> 仍非唯一
    feasible, _, hr = solve_group([t("A", 0, 3, 3), t("Z", 1, 2, 0)])
    assert feasible
    assert hr[1] == ("unique", 0)
    assert hr[0] == ("non_unique", None)
    assert hr[2] == ("non_unique", None)

    # 再把 [2,3) 也钉 0，则 x0=3 唯一
    feasible, _, hr = solve_group([t("A", 0, 3, 3), t("Z1", 1, 2, 0), t("Z2", 2, 3, 0)])
    assert feasible
    assert hr == {0: ("unique", 3), 1: ("unique", 0), 2: ("unique", 0)}


def test_infeasible_over_amount():
    # [0,2)=10 但 [0,1)=3 且 [1,2)=3（子区间总量 6 < 10）-> 无解
    feasible, covered, hr = solve_group([t("A", 0, 2, 10), t("B", 0, 1, 3), t("C", 1, 2, 3)])
    assert not feasible
    assert covered == [0, 1]
    assert hr == {}


def test_infeasible_contradiction():
    # 同区间两张单总量不一致 -> 无解
    feasible, covered, _ = solve_group([t("A", 0, 2, 5), t("B", 0, 2, 6)])
    assert not feasible
    assert covered == [0, 1]


def test_minimum_unit_zero_point_one():
    # [0,1)=1 即 0.1mm，单小时单总量 => 唯一 1
    feasible, _, hr = solve_group([t("A", 0, 1, 1)])
    assert feasible
    assert hr[0] == ("unique", 1)


def test_disjoint_tickets_are_separate_components_via_service_like_input():
    # 求解器本身只看一组；这里验证不连通数据各自求解时行为独立
    f1, c1, h1 = solve_group([t("A", 0, 1, 4)])
    f2, c2, h2 = solve_group([t("B", 5, 6, 7)])
    assert f1 and f2
    assert h1[0] == ("unique", 4)
    assert h2[5] == ("unique", 7)
    assert c1 == [0] and c2 == [5]
