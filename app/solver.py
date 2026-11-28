"""小时雨量分配求解器。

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
"""

from typing import Dict, List, Sequence, Tuple

NEG_INF = None  # 用 None 表示 -∞（无边可达）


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


def solve_group(
    tickets: Sequence[dict],
) -> Tuple[bool, List[int], Dict[int, Tuple[str, int]]]:
    """对一组单据求解。

    tickets: [{"ticket_no", "start_hour", "end_hour", "amount_tenth_mm"}, ...]
    返回 (feasible, covered_hours, hour_result)
      hour_result: {hour: (status, amount_tenth_mm)}
        status 为 "unique" 时 amount 为确定值；"non_unique" 时 amount 为 None
      不可行时 covered_hours 仍返回（供上层整组留空并列单号）。
    """
    boundaries = set()
    covered: set[int] = set()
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

    d = _floyd_warshall(d)

    # 正环判定
    for i in range(n):
        if d[i][i] is not None and d[i][i] < 0:
            return False, sorted(covered), {}

    hour_result: Dict[int, Tuple[str, int]] = {}
    for h in sorted(covered):
        i, j = idx[h], idx[h + 1]
        upper = d[i][j]          # x_h <= 上界
        lower = -d[j][i]         # x_h >= 下界
        if lower == upper:
            hour_result[h] = ("unique", int(lower))
        else:
            hour_result[h] = ("non_unique", None)
    return True, sorted(covered), hour_result
