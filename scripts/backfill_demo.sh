#!/usr/bin/env bash
# 连续补单（增量）示例。演示：
#   1) 先补一张覆盖整段断档的组底单，触发一次全量求解；
#   2) 之后逐张补交完全落在组范围内的单据，每张只做增量求解
#      （服务端复用上次求解状态，开销 O(组内小时数²)）；
#   3) 补一张越出组原有范围的新单 -> 自动回退全量求解，结果仍正确；
#   4) 更正组内单据 -> 旧状态作废，后续补单只复用与已提交单据相符的状态。
#
# 用法：
#   ./scripts/backfill_demo.sh                       # 默认 http://localhost:8000
#   BASE_URL=http://127.0.0.1:8000 ./scripts/backfill_demo.sh
#
# 依赖：curl、python3（仅用于格式化输出）。
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8000}"
S="BF001"
T0="2026-02-01T00:00:00Z"
T1="2026-02-01T01:00:00Z"
T2="2026-02-01T02:00:00Z"
T3="2026-02-01T03:00:00Z"
T4="2026-02-01T04:00:00Z"
T6="2026-02-01T06:00:00Z"
T7="2026-02-01T07:00:00Z"
T8="2026-02-01T08:00:00Z"
T10="2026-02-01T10:00:00Z"

say() { printf '\n\033[1;36m== %s ==\033[0m\n' "$*"; }
pretty() { python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin), ensure_ascii=False, indent=2))'; }
post_ticket() {
  local no="$1" start="$2" end="$3" amount="$4"
  curl -fsS -X POST "$BASE_URL/tickets" -H 'Content-Type: application/json' -d "{
    \"ticket_no\": \"$no\", \"station_id\": \"$S\",
    \"start\": \"$start\", \"end\": \"$end\", \"amount_tenth_mm\": $amount
  }" >/dev/null
  echo "  已补交 $no [$start, $end) = $amount (0.1mm)"
}
show_hours() {
  curl -fsS "$BASE_URL/stations/$S/hours?start=$1&end=$2" \
    | python3 -c '
import json, sys
d = json.load(sys.stdin)
for h in d["hours"]:
    print("  %s  %-12s %s" % (
        h["hour"],
        h["status"],
        "" if h["amount_tenth_mm"] is None else str(h["amount_tenth_mm"]) + " (0.1mm)",
    ))
if d["infeasible_groups"]:
    print("  无解组：", [g["ticket_nos"] for g in d["infeasible_groups"]])
'
}

say "0. 健康检查"
curl -fsS "$BASE_URL/health"; echo

say "1. 登记 16 小时断档（每张补单都必须落在断档内）"
curl -fsS -X POST "$BASE_URL/outages" -H 'Content-Type: application/json' -d "{
  \"station_id\": \"$S\", \"start\": \"$T0\", \"end\": \"2026-02-01T16:00:00Z\"
}" >/dev/null
echo "  断档已登记 [$T0, 16:00) = 16 小时"

say "2. 补一张覆盖 8 小时的组底单（首次求解 => 全量）"
post_ticket "G0" "$T0" "$T8" 20
show_hours "$T0" "$T8"

say "3. 连续补 6 张完全落在组范围内的单据（每张仅增量求解）"
post_ticket "G1" "$T0" "$T2" 5      # x0+x1 = 5
post_ticket "G2" "$T2" "$T4" 6      # x2+x3 = 6
post_ticket "G3" "$T4" "$T6" 4      # x4+x5 = 4
post_ticket "G4" "$T6" "$T8" 5      # x6+x7 = 5；四对合计 20，与 G0 一致
post_ticket "G5" "$T0" "$T1" 2      # x0 = 2 -> x1 = 3
post_ticket "G6" "$T3" "$T4" 1      # x3 = 1 -> x2 = 5
show_hours "$T0" "$T8"

say "4. 补一张越出组原有范围的新单（与组内区间重叠）=> 回退全量求解"
# [7:00,10:00) 与 G4[6,8) 重叠，插入后组范围扩展到 10:00，边界点集合改变
post_ticket "H1" "$T7" "$T10" 3
show_hours "$T0" "$T10"

say "5. 更正组内单据 G5 的雨量 => 受影响组全量重算，旧求解状态作废"
curl -fsS -X PATCH "$BASE_URL/tickets/G5" -H 'Content-Type: application/json' \
  -d '{"amount_tenth_mm": 4}' >/dev/null
echo "  G5 已由 2 改为 4（x0=4, x1=1，仍与 G1=5 相容）"
show_hours "$T0" "$T10"

say "6. 更正后的连续补单：只复用与已提交单据相符的状态（增量）"
post_ticket "G7" "$T0" "$T2" 5
post_ticket "G8" "$T2" "$T4" 6
show_hours "$T0" "$T10"

say "7. 查询分组（同组传递相连；变更后的组 group_id 会更新）"
curl -fsS "$BASE_URL/groups?station_id=$S" | pretty

echo
echo "示例完成。服务在同一进程内对同组连续补单复用求解状态；"
echo "重启、合组、超出组范围或状态失效时自动回退全量求解，结果不变。"
