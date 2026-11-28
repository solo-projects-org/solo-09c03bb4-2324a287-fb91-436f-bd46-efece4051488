#!/usr/bin/env bash
# 可直接调用的 API 示例（curl）。
# 用法：
#   ./scripts/api_examples.sh                 # 默认 http://localhost:8000
#   BASE_URL=http://127.0.0.1:8000 ./scripts/api_examples.sh
#
# 场景：站 ST001 断电 48 小时。人工累计单与补回遥测单覆盖同一小时，
# 演示 唯一解 / 多解不填 / 无解整组留空 / 更正 / 撤销 / 增量重算。
set -euo pipefail

BASE_URL="${BASE_URL:-http://localhost:8000}"
S="ST001"
T0="2026-01-01T00:00:00Z"
T1="2026-01-01T01:00:00Z"
T2="2026-01-01T02:00:00Z"
T3="2026-01-01T03:00:00Z"
T5="2026-01-01T05:00:00Z"

say() { printf '\n\033[1;36m== %s ==\033[0m\n' "$*"; }

say "0. 健康检查"
curl -fsS "$BASE_URL/health"; echo

say "1. 登记断档（48 小时，UTC 整点，半开区间，最长允许 72h）"
curl -fsS -X POST "$BASE_URL/outages" -H 'Content-Type: application/json' -d "{
  \"station_id\": \"$S\",
  \"start\": \"$T0\",
  \"end\": \"2026-01-03T00:00:00Z\"
}"; echo

say "2. 补交三张累计单（amount_tenth_mm 单位 0.1mm：6=0.6mm, 2=0.2mm）"
# 人工量桶单 A：[00:00,02:00) 共 0.6mm
curl -fsS -X POST "$BASE_URL/tickets" -H 'Content-Type: application/json' -d "{
  \"ticket_no\": \"A\", \"station_id\": \"$S\",
  \"start\": \"$T0\", \"end\": \"$T2\", \"amount_tenth_mm\": 6
}"; echo
# 补回的遥测单 B：[01:00,03:00) 共 0.6mm，与 A 共用 01:00 这一小时
curl -fsS -X POST "$BASE_URL/tickets" -H 'Content-Type: application/json' -d "{
  \"ticket_no\": \"B\", \"station_id\": \"$S\",
  \"start\": \"$T1\", \"end\": \"$T3\", \"amount_tenth_mm\": 6
}"; echo
# 再补 C：[00:00,01:00) 共 0.2mm，把第一个小时钉死，整组随之唯一（2/4/2）
curl -fsS -X POST "$BASE_URL/tickets" -H 'Content-Type: application/json' -d "{
  \"ticket_no\": \"C\", \"station_id\": \"$S\",
  \"start\": \"$T0\", \"end\": \"$T1\", \"amount_tenth_mm\": 2
}"; echo

say "3. 查逐小时结果（此时三小时全部 unique：0.2 / 0.4 / 0.2 mm）"
curl -fsS "$BASE_URL/stations/$S/hours?start=$T0&end=$T3"; echo

say "4. 查看分组（A/B/C 共用小时且传递相连 => 同组）"
curl -fsS "$BASE_URL/groups?station_id=$S"; echo

say "5. 更正 C：雨量改为 0（组内重判，结果变成 0 / 0.6 / 0 mm）"
curl -fsS -X PATCH "$BASE_URL/tickets/C" -H 'Content-Type: application/json' -d '{
  "amount_tenth_mm": 0
}'; echo
curl -fsS "$BASE_URL/stations/$S/hours?start=$T0&end=$T3"; echo

say "6. 撤销 C（只重算受影响组；回到 A+B，逐小时多解 => non_unique 不填值）"
curl -fsS -X DELETE "$BASE_URL/tickets/C"; echo
curl -fsS "$BASE_URL/stations/$S/hours?start=$T0&end=$T3"; echo

say "7. 制造一组无解：X[0,2)=1.0mm，但子单 Y、Z 各 0.3mm（总量对不上）"
curl -fsS -X POST "$BASE_URL/tickets" -H 'Content-Type: application/json' -d "{
  \"ticket_no\": \"X\", \"station_id\": \"$S\",
  \"start\": \"$T0\", \"end\": \"$T2\", \"amount_tenth_mm\": 10
}"; echo
curl -fsS -X POST "$BASE_URL/tickets" -H 'Content-Type: application/json' -d "{
  \"ticket_no\": \"Y\", \"station_id\": \"$S\",
  \"start\": \"$T0\", \"end\": \"$T1\", \"amount_tenth_mm\": 3
}"; echo
curl -fsS -X POST "$BASE_URL/tickets" -H 'Content-Type: application/json' -d "{
  \"ticket_no\": \"Z\", \"station_id\": \"$S\",
  \"start\": \"$T1\", \"end\": \"$T2\", \"amount_tenth_mm\": 3
}"; echo

say "8. 无解组整组留空并列单号；同时另一张独立单 D 照常供数"
curl -fsS -X POST "$BASE_URL/tickets" -H 'Content-Type: application/json' -d "{
  \"ticket_no\": \"D\", \"station_id\": \"$S\",
  \"start\": \"2026-01-01T04:00:00Z\", \"end\": \"2026-01-01T05:00:00Z\",
  \"amount_tenth_mm\": 7
}"; echo
curl -fsS "$BASE_URL/stations/$S/hours?start=$T0&end=$T5"; echo

say "9. 无单覆盖的小时标 no_ticket（断档外为 outside_outage）"
curl -fsS "$BASE_URL/stations/$S/hours?start=2026-01-01T05:00:00Z&end=2026-01-01T07:00:00Z"; echo

echo
echo "全部示例调用完成。交互式文档：$BASE_URL/docs"
