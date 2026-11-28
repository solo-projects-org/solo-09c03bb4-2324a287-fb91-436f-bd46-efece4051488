"""小时雨量分配求解器（差分约束 + Floyd-Warshall，无外部求解器依赖）。

模型（一组共用小时的单据）
--------------------------
把组内所有区间端点和被覆盖的小时 h 收集为边界点 b_0 < b_1 < ... < b_m，
定义前缀量 P_k = 区间 [b_0, b_k) 的累计雨量（单位 0.1mm 的非负整数）。

每张单据 [s, e) 总量 a 给出等式 P(e) - P(s) = a，拆成两条差分约束：
    P(e) - P(s) <=  a
    P(s) - P(e) <= -a
每小时非负且单调不减给出：
    P(k) - P(k-1) >= 0  即  P(k-1) - P(k) <= 0
起点 P(0) = 0：P(0) <= 0 与 -P(0) <= 0。

约束矩阵是网络矩阵（全幺模），线性可行解的顶点即整数解，因此无需单独
做整数规划：差分约束图无正环 <=> 存在非负整数分配。

用 Floyd-Warshall 求任意两点最紧上界 d[i][j]（P_j - P_i <= d[i][j]）：
  * d[i][i] < 0 表示存在正环，整组无解；
  * 有解时，小时 h（P(h+1)-P(h)=x_h）的取值范围：
        下界 = -d[j][i]，上界 = d[i][j]   （i=idx(h), j=idx(h+1)）
    下界==上界：所有可行分配在该小时取值相同 -> unique
    下界 < 上界：存在多种可行分配 -> non_unique

增量扩展
--------
组内补一张完全落在组范围内的新单时，边界点集合不变，只需在已有闭包矩阵
上插入一条新约束边。把“插入边 (u,v,w)”后的新闭包写成

    d'[i][j] = min(d[i][j], d[i][u] + w + d[v][j])

即可在 O(n²) 时间内精确更新全源最短路（n 为组内边界点数）。一条单据拆成
两条有向边，顺序插入两次，整体仍是 O(n²)。随后由 d' 重新判定每小时上下界，
与对该组全部单据做一次全量 Floyd-Warshall 的结果一致。
"""

from typing import Dict, Iterable, List, Optional, Sequence, Tuple

NEG_INF = None  # 用 None 表示 -∞（无边可达）

STATE_VERSION = 1


class SolveResult(tuple):
    """三元组 (feasible, covered_hours, hour_result)，附带可复用的求解状态。

    仍可按 `feasible, covered, hour_result = solve_group(...)` 解包，兼容原有调用；
    `.state` 为可行组的可选 JSON 化状态（边界点 + 闭包矩阵），不可行组为 None。
    """

    def __new__(cls, feasible, covered_hours, hour_result, state=None):
        obj = super().__new__(cls, (feasible, covered_hours, hour_result))
        obj.state = state
        return obj


def _floyd_warshall(matrix: List[List]) -> List[List]:
    n = len(matrix)
    d = [row[:] for row in matrix]
    for k in range(n):
        dk = d[k]
        for i in range(n):
            dik = d[i][k]
            if dik is None:
                continue
            di = d[i]
            for j in range(n):
                dkj = dk[j]
                if dkj is None:
                    continue
                cand = dik + dkj
                if di[j] is None or cand < di[j]:
                    di[j] = cand
    return d


def _add_edge_closure(matrix: List[List], u: int, v: int, w: int) -> List[List]:
    """在闭包矩阵上插入边 P_v - P_u <= w，O(n²) 精确更新闭包。

    前提：matrix 已是某张约束图的全源最短路闭包。
    """
    n = len(matrix)
    # 必须引用旧矩阵：新闭包由旧闭包与这条边唯一组成
    col_u = [matrix[i][u] for i in range(n)]
    row_v = matrix[v]
    new = [row[:] for row in matrix]
    for i in range(n):
        a = col_u[i]
        if a is None:
            continue
        base = a + w
        new_row = new[i]
        for j in range(n):
            b = row_v[j]
            if b is None:
                continue
            cand = base + b
            cur = new_row[j]
            if cur is None or cand < cur:
                new_row[j] = cand
    return new


def _has_negative_diagonal(matrix: List[List]) -> bool:
    for i, row in enumerate(matrix):
        value = row[i]
        if value is not None and value < 0:
            return True
    return False


def _build_model(tickets: Sequence[dict]):
    """由一组单据构造边界点、被覆盖小时与初始约束矩阵（未做闭包）。"""
    boundaries = set()
    covered: set = set()
    for t in tickets:
        s, e = t["start_hour"], t["end_hour"]
        boundaries.add(s)
        boundaries.add(e)
        for h in range(s, e):
            boundaries.add(h)
            boundaries.add(h + 1)
            covered.add(h)

    b = sorted(boundaries)
    idx = {v: i for i, v in enumerate(b)}
    n = len(b)

    # 初始化为无边（-∞），对角线为 0（P_i - P_i <= 0）
    d: List[List] = [[None] * n for _ in range(n)]
    for i in range(n):
        d[i][i] = 0

    def add_constraint(x: int, y: int, w: int) -> None:
        """P_y - P_x <= w。"""
        i, j = idx[x], idx[y]
        if d[i][j] is None or w < d[i][j]:
            d[i][j] = w

    # 固定起点 P(b0)=0：对角元已初始化为 0，即 P(b0)-P(b0) <= 0（正反同向）

    # 单调性：P(k-1) - P(k) <= 0
    for k in range(1, n):
        add_constraint(b[k], b[k - 1], 0)

    # 单据等式
    for t in tickets:
        s, e, a = t["start_hour"], t["end_hour"], t["amount_tenth_mm"]
        add_constraint(s, e, a)      # P_e - P_s <= a
        add_constraint(e, s, -a)     # P_s - P_e <= -a

    return b, sorted(covered), idx, d


def _hour_results(matrix: List[List], idx: Dict[int, int], covered: Iterable[int]) -> Dict[int, Tuple[str, Optional[int]]]:
    result: Dict[int, Tuple[str, Optional[int]]] = {}
    for h in sorted(covered):
        i, j = idx[h], idx[h + 1]
        upper = matrix[i][j]        # x_h <= 上界
        lower = -matrix[j][i]       # x_h >= 下界（单调边保证有限）
        if lower == upper:
            result[h] = ("unique", int(lower))
        else:
            result[h] = ("non_unique", None)
    return result


def solve_group(
    tickets: Sequence[dict],
) -> SolveResult:
    """对一组单据做全量求解。

    tickets: [{"ticket_no", "start_hour", "end_hour", "amount_tenth_mm"}, ...]
    返回 (feasible, covered_hours, hour_result)，并带 `.state`：
      hour_result: {hour: (status, amount_tenth_mm)}
        status 为 "unique" 时 amount 为确定值；"non_unique" 时 amount 为 None
      不可行时 covered_hours 仍返回（供上层整组留空并列单号），state 为 None。
    """
    b, covered, idx, d = _build_model(tickets)
    d = _floyd_warshall(d)

    if _has_negative_diagonal(d):
        return SolveResult(False, covered, {}, None)

    hour_result = _hour_results(d, idx, covered)
    state = {
        "v": STATE_VERSION,
        "boundaries": b,
        "covered": covered,
        "dist": d,
    }
    return SolveResult(True, covered, hour_result, state)


def _validate_state(state: dict) -> Tuple[List[int], List[List], List[int]]:
    """校验并取出可复用状态；损坏/版本不符时抛 ValueError，由上层回退全量求解。"""
    if not isinstance(state, dict) or state.get("v") != STATE_VERSION:
        raise ValueError("unsupported solve state")
    boundaries = state.get("boundaries")
    dist = state.get("dist")
    covered = state.get("covered")
    if not isinstance(boundaries, list) or not isinstance(dist, list) or not isinstance(covered, list):
        raise ValueError("malformed solve state")
    n = len(boundaries)
    if n == 0 or len(dist) != n or any(not isinstance(row, list) or len(row) != n for row in dist):
        raise ValueError("malformed solve state matrix")
    if any(boundaries[k] >= boundaries[k + 1] for k in range(n - 1)):
        raise ValueError("boundaries are not strictly increasing")
    if _has_negative_diagonal(dist):
        raise ValueError("infeasible solve state")
    return boundaries, dist, covered


def extend_state(state: dict, ticket: dict) -> SolveResult:
    """把一张完全落在已有组范围内的新单增量并入上次求解状态。

    状态须来自可行组（solve_group(...).state 或本函数返回值）。新单的所有
    端点必须已存在于状态边界点中（组覆盖连续，组内区间天然满足）。
    开销 O(n²)；返回与对该组全部单据全量求解一致的判定结果。

    状态缺失/损坏/端点不在范围内时抛 ValueError，调用方应改走全量求解。
    """
    boundaries, dist, covered = _validate_state(state)
    idx = {v: i for i, v in enumerate(boundaries)}

    s = ticket.get("start_hour")
    e = ticket.get("end_hour")
    a = ticket.get("amount_tenth_mm")
    if s not in idx or e not in idx or not isinstance(a, int) or a < 0:
        raise ValueError("ticket is outside the solve state or malformed")
    if e <= s:
        raise ValueError("empty ticket interval")

    # 单据等式拆成两条有向边；每条插入后都检查正环，若已不可行立即返回。
    d = _add_edge_closure(dist, idx[s], idx[e], a)
    if _has_negative_diagonal(d):
        return SolveResult(False, sorted(covered), {}, None)
    d = _add_edge_closure(d, idx[e], idx[s], -a)
    if _has_negative_diagonal(d):
        return SolveResult(False, sorted(covered), {}, None)

    hour_result = _hour_results(d, idx, covered)
    new_state = {
        "v": STATE_VERSION,
        "boundaries": boundaries,
        "covered": covered,
        "dist": d,
    }
    return SolveResult(True, sorted(covered), hour_result, new_state)
