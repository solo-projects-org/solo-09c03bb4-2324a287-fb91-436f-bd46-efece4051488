# 水文数仓 · 小时雨量补算服务

雨量站断电期间，人工量桶的**累计单**与补回的**遥测单**可能覆盖同一小时。
本服务按站登记断电断档，接收累计单（可补交/更正/撤销），自动把共用小时的单据
归组，并在每组内判定逐小时雨量：所有可行非负整数分配取值相同才填值，多解则
标明不唯一，无解则整组留空并列单号。FastAPI + SQLite，Docker Compose 一键启动。

## 约定

| 项 | 约定 |
|---|---|
| 时间 | 全部 UTC 整点，ISO-8601（`Z` 结尾），区间一律半开 `[start, end)`（含起点不含终点） |
| 雨量 | `amount_tenth_mm`：0.1 毫米的非负整数倍，如 `15` = 1.5 mm；响应同时给出 `amount_mm` |
| 断档 | 按站号登记，最长 72 小时；同站断档不得重叠（紧邻可以） |
| 单据 | 单号全局唯一；区间必须落在该站某个断档内；可更正、可撤销（撤销保留记录） |

## 分组与求解规则

- **分组**：同一站有效单据中，区间重叠的归为一组；间接（传递）重叠也归同组。
- **逐小时判定**（每组独立）：
  - `unique`：满足组内全部单据总量约束的所有非负整数分配，在该小时取值相同 → 填该值；
  - `non_unique`：存在多种可行分配且取值不唯一 → 不填值，标明不唯一；
  - `infeasible`：组约束无解（如子区间总量之和超过父区间）→ **整组留空**，并在查询结果
    的 `infeasible_groups` 中列出组内单号；其他组照常供数；
  - `no_ticket`：小时在断档内但无任何单据覆盖；`outside_outage`：不在任何断档内。
- **增量重算**：补交/更正/撤销只重算受影响的组；撤销桥梁单据导致拆组时，拆出的各组
  各自重判；未受影响的组原样沿用（`group_id` 不变）。
- **原子性**：单据写入与结果重算在同一个 SQLite 事务（`BEGIN IMMEDIATE`）内提交，
  任何一步失败整体回滚，库内状态不变。

### 连续补单的求解状态复用（同进程）

同一服务进程内连续给同一组补单时，若同时满足：

1. 上一张已成功入账（事务已 `COMMIT`）；
2. 上次该组回算有解（无解或失败不缓存状态）；
3. 组内有效单据此后未被更正、撤销（用逐单“单号 + 区间 + 雨量”签名与当前已提交
   数据比对）；
4. 新单完全落在组原有范围内（组内小时连续，端点已存在于上次求解状态）；

则不再做全量 Floyd–Warshall，而是把新单拆成的两条差分约束依次插入上次的闭包矩阵：

```
d'[i][j] = min(d[i][j], d[i][u] + w + d[v][j])
```

两次插入各 O(n²)（n = 组内边界点数 = 组内小时数 + 1），即新增约束的求解开销
**至多随组内小时数的平方增长**。逐小时 `unique/non_unique/infeasible` 与无解组单号
清单由更新后的闭包重新判定，结果与全量求解一致（随机对照用例覆盖）。

回退全量求解的情形：合组、单据超出组原有范围、进程重启（进程内状态为空）、
状态缺失/损坏/版本不符、组内单据签名与已提交数据不符。缓存只在事务提交成功后
替换；写入失败回滚时旧缓存与回滚后的库内单据仍然一致。因此任何时刻被复用的状态
都与当前已提交单据相符。

### 求解器原理（差分约束，无外部求解器依赖）

对一组单据，取所有区间端点与被覆盖小时为边界点 b₀<…<bₘ，定义前缀累计量
Pₖ（非负整数）。每张单据 `[s,e)=a` 给出 `P(e)-P(s)=a`，拆成两条差分约束；
小时非负与单调给出 `P(k-1)-P(k)≤0`；再固定 `P(b₀)=0`。

约束图是网络矩阵（全幺模），线性可行解顶点即整数解，因此：

- Floyd–Warshall 求任意两点最紧上界，对角元 `<0` 即存在正环 → 整组无解；
- 有解时，小时 h 的雨量 xₕ=P(h+1)-P(h) 的全局下界/上界由最短路给出，
  下界等于上界 → 所有分配取值相同（unique），否则 non_unique。

组规模受 72 小时断档限制（边界点 ≤ 73），O(n³) 开销可忽略。

## API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/health` | 健康检查 |
| POST | `/outages` | 登记断档 `{station_id,start,end}` |
| GET | `/outages/{station_id}` | 查询某站全部断档 |
| POST | `/tickets` | 补交累计单 `{ticket_no,station_id,start,end,amount_tenth_mm}` |
| PATCH | `/tickets/{ticket_no}` | 更正（仅区间/雨量，可部分字段） |
| DELETE | `/tickets/{ticket_no}` | 撤销（保留单据，状态置 revoked） |
| GET | `/tickets/{ticket_no}` | 查单据 |
| GET | `/stations/{station_id}/hours?start=..&end=..` | 逐小时结果（含无解组单号清单） |
| GET | `/groups?station_id=..` | 分组情况（可选站过滤） |

完整交互文档：启动后访问 `http://localhost:8000/docs`（Swagger）。

### 典型响应

逐小时查询：

```json
{
  "station_id": "ST001",
  "start": "2026-01-01T00:00:00Z",
  "end": "2026-01-01T03:00:00Z",
  "hours": [
    {"station_id": "ST001", "hour": "2026-01-01T00:00:00Z", "status": "unique",
     "amount_tenth_mm": 2, "amount_mm": 0.2, "group_id": 1}
  ],
  "infeasible_groups": [
    {"group_id": 2, "ticket_nos": ["X", "Y", "Z"],
     "start": "2026-01-01T00:00:00Z", "end": "2026-01-01T02:00:00Z"}
  ]
}
```

错误统一为 `{"detail": "原因"}`，422=请求格式/校验错误，400=业务规则冲突，
404=单据不存在，409=单号重复/撤销态冲突。

## Docker Compose 启动

```bash
docker compose up --build -d
docker compose logs -f          # 观察启动
curl http://localhost:8000/health
bash scripts/api_examples.sh    # 跑一遍完整接口示例
bash scripts/backfill_demo.sh   # 连续补单（增量求解）示例
```

`scripts/backfill_demo.sh` 用同一站点连续补交：先补一张覆盖整段断档的组底单
（首次全量求解），再逐张补完全落在组范围内的单据（每张只做增量求解），随后
补一张越出组范围的新单、更正组内一张单据，最后再连续补两张，逐步打印逐小时
结果与分组。服务端状态失效时会自动回退全量求解，接口响应不变。

SQLite 数据文件位于命名卷 `rain-data` 的 `/data/rain.db`（WAL 模式）。
停止与清理：

```bash
docker compose down            # 保留数据卷
docker compose down -v         # 连数据卷一起删除
```

## 本地开发与自测

```bash
python3 -m venv .venv          # 若无 pip，先 python get-pip.py --user --break-system-packages
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt
RAIN_DB_PATH=/tmp/rain.db .venv/bin/uvicorn app.main:app --reload
.venv/bin/python -m pytest -q  # 29 个用例：求解器/增量 18 + 端到端 11
```

## 目录结构

```
app/
  main.py       FastAPI 路由与异常处理
  service.py    校验、分组、增量重算、查询（事务边界）
  solver.py     差分约束 + Floyd-Warshall 求解器
  db.py         SQLite 连接、建表、写锁
  schemas.py    Pydantic 模型
  timeutil.py   UTC 整点解析/格式化
tests/          pytest（求解器/增量状态复用 + API 端到端，含原子性回滚用例）
scripts/api_examples.sh    curl 全流程示例
scripts/backfill_demo.sh   curl 连续补单（增量）示例
Dockerfile / docker-compose.yml
```
