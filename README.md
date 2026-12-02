# 有线云台交班核对 API

交班时有线云台的数显只给**方位**（累计角除以 360 的非负余数），而摄影员需要知道：
在不知道真实累计角的情况下，**顺转、逆转各还能安全转多少度**（对所有可能的累计角都不越
累计角上下限）。

本服务用 FastAPI + SQLite 实现核对台账：录入累计角上下限与交班方位 → 逐笔登记
"停下时方位 + 本次转角估计范围" → 按整串记录推算当前所有可能累计角 → 给出顺/逆最大
安全转角。更正旧记录和追加新读数都会**按入账时的整串记录从头复核**；整串无解时返回
`409` 并指出**最早对不上的那笔**，本次修改不落库。

同一本台账的并发追加按**每本台账一把锁**串行化：锁内重读实际笔序、分配连续笔号、
按"先入账的记录 + 新读数"的整串复核，因此两笔同时到达也会按实际入账笔序依次成立
（笔号连续、方位与转角范围相同也照记），不会再因抢同一个 `seq` 而报 500；与先入账
记录冲突的新读数得到 `409`（含最早冲突笔号与冲突前候选角），已入账记录保留。不同
台账各用各的锁，一本在复核时其他台账仍可追加。

## 业务规则

- 累计角 `c` 为整数；方位 `heading = c mod 360`（Python 取模，结果恒为 `0..359`）。
- 累计角有录入的上下限 `[lower_limit, upper_limit]`（含端点，整数度）。
- 每笔记录：停下时方位 `heading ∈ [0,359]`，以及本次转角的**估计范围**
  `[delta_min, delta_max]`（整数）。
- 每次只朝一个方向转：范围必须整体 `≥ 0`（顺转，正）或整体 `≤ 0`（逆转，负），
  不允许横跨 0；`delta_min ≤ delta_max`。
- 推算时范围内每个整数转角都视为可能（估计范围是闭区间）。
- 安全余量（对所有当前可能累计角都成立）：
  - 顺转最大转角 `max_clockwise = upper_limit − max(可能累计角)`
  - 逆转最大转角 `max_counterclockwise = min(可能累计角) − lower_limit`

## 推算与冲突判定

交班时刻可能集合：

```
S0 = { h0 + 360k | k ∈ Z, lower ≤ h0 + 360k ≤ upper }
```

第 i 笔把集合推进一步（先把每个 c 的可达整数区间 `[c+δmin, c+δmax]` 合并，
再与 `[lower, upper]` 取交、按 `heading_i mod 360` 筛同余值）：

```
Si = { c' | c ∈ S(i-1), d ∈ [δmin_i, δmax_i] ∩ Z,
       lower ≤ c' ≤ upper, c' ≡ heading_i (mod 360) }
```

逐笔重放，第一个使 `Si` 为空的序号就是 `earliest_failing_seq`（最早对不上的那笔）。
追加前、更正后都先构造"入账后的整串"跑同一套复核，**通过才写 SQLite**，因此失败操作
不会污染台账。

## 目录结构

```
.
├── app/
│   ├── main.py        # FastAPI 路由、/docs（本地 Swagger 资源）、错误响应
│   ├── solver.py      # 纯推算：可能集合、整串复核、安全余量（无 IO，易测）
│   ├── db.py          # SQLite 层（stdlib sqlite3，路径由 DATABASE_PATH 控制）
│   ├── locking.py     # 按 session_id 粒度的写锁注册表（并发追加/更正串行化）
│   ├── schemas.py     # Pydantic 入参/出参与业务校验
│   └── static/swagger-ui/  # 本地 vendored Swagger UI，/docs 不依赖 CDN
├── tests/             # pytest：solver 13 + API 14 + 并发追加 6，共 33 项
├── scripts/smoke_test.py        # 部署后零依赖走查/冒烟脚本（21 项断言）
├── scripts/concurrency_check.py # 并发追加核验（30 项断言：两笔都入/只入一笔/压测/跨台账）
├── requirements.txt / requirements-dev.txt
├── Dockerfile
├── docker-compose.yml
└── README.md
```

## 用 Docker Compose 启动（交付环境）

前置：安装 Docker Engine 与 Docker Compose v2。

```bash
docker compose up --build -d
```

启动后：

- Swagger 文档（可直接在页面上 Try it out 走完全流程）：<http://localhost:8000/docs>
- OpenAPI 描述：<http://localhost:8000/openapi.json>
- 健康检查：compose 内置 healthcheck 访问 `/docs`；也可 `curl http://localhost:8000/api/sessions`
- SQLite 数据保存在命名卷 `pantilt-data`（容器内 `/data/pantilt.db`），
  `docker compose down` 不删卷；如需清账：`docker compose down -v`

> 端口可在 `docker-compose.yml` 的 `ports` 改宿主映射。

## 在 /docs 走通操作（推荐剧情，数值已手工核算）

下面用一个完整剧情演示；也可以直接在 `/docs` 里按同样的请求体逐个 Try it out。
设服务地址 `B=http://localhost:8000`（本地裸跑或 `docker compose` 映射后相同）。

**① 录入累计角上下限与交班方位**（`POST /api/sessions`）

```bash
curl -X POST $B/api/sessions -H 'Content-Type: application/json' \
  -d '{"lower_limit": -900, "upper_limit": 900, "handover_heading": 45}'
```

返回 `201`，初始可能累计角 `[-675,-315,45,405,765]`，余量 `顺135 / 逆225`。

**② 登记第 1 笔**：顺转估计 100~130°，停下方位 160（`POST /api/sessions/{id}/records`）

```bash
curl -X POST $B/api/sessions/1/records -H 'Content-Type: application/json' \
  -d '{"heading": 160, "delta_min": 100, "delta_max": 130}'
```

可能角收窄为 `[-560,-200,160,520,880]`，余量变为 `顺20 / 逆340`。

**③ 登记第 2 笔**：逆转估计 −120~−100°，停下方位 60

```bash
curl -X POST $B/api/sessions/1/records -H 'Content-Type: application/json' \
  -d '{"heading": 60, "delta_min": -120, "delta_max": -100}'
```

可能角 `[-660,-300,60,420,780]`，余量 `顺120 / 逆240`。

**④ 登记一笔对不上的读数**：方位 10、逆转 −30~−10

```bash
curl -i -X POST $B/api/sessions/1/records -H 'Content-Type: application/json' \
  -d '{"heading": 10, "delta_min": -30, "delta_max": -10}'
```

返回 `409`，体里 `earliest_failing_seq: 3`，并附该笔之前的可能角
`[-660,-300,60,420,780]`；再 `GET /api/sessions/1` 可见台账仍只有 2 笔——**本次修改未入账**。

**⑤ 更正旧记录**（`PUT /api/sessions/1/records/{seq}`）：把第 1 笔改成方位 150

```bash
curl -i -X PUT $B/api/sessions/1/records/1 -H 'Content-Type: application/json' \
  -d '{"heading": 150, "delta_min": 100, "delta_max": 130}'
```

整串复核发现**第 2 笔**最早对不上（`earliest_failing_seq: 2`，409），原第 1 笔保持
方位 160 不变。

**⑥ 改成自洽的更正值**：第 1 笔改为方位 170、转角 90~130

```bash
curl -X PUT $B/api/sessions/1/records/1 -H 'Content-Type: application/json' \
  -d '{"heading": 170, "delta_min": 90, "delta_max": 130}'
```

返回 `200`，整串重新自洽，可能角回到 `[-660,-300,60,420,780]`（`updated_at` 记录更正时间）。

**⑦ 更正后继续追加新读数**：第 3 笔顺转 240~270、方位 300

```bash
curl -X POST $B/api/sessions/1/records -H 'Content-Type: application/json' \
  -d '{"heading": 300, "delta_min": 240, "delta_max": 270}'
```

最终可能角 `[-420,-60,300,660]`，**顺转最大余量 240°、逆转最大余量 480°**。

**⑧ 查看台账与列表**

```bash
curl $B/api/sessions/1     # 整串记录 + 当前可能角 + 余量
curl $B/api/sessions       # 全部台账摘要
```

一键冒烟（等价于上面的断言流程，可在部署后跑）：

```bash
python3 scripts/smoke_test.py http://localhost:8000
```

### 并发追加：两笔同时到达的两种结局（本次修复重点）

修复前，两个并发 `POST .../records` 会各自从同一份旧笔数算出 `seq=1`，
后写入者撞 `UNIQUE(session_id, seq)`，抛未处理的 `sqlite3.IntegrityError`
→ **HTTP 500**（压测日志中稳定复现于 `app/main.py` 的 `db.insert_record`）；
也可能拿旧串复核出与实际笔序不符的 409。修复后追加/更正都在**该台账专用锁**
内完成"重读笔序 → 整串复核 → 分配连续笔号 → 写入"，并对唯一约束冲突做
重读重核兜底。

一键并发核验（对运行中的服务，`docker compose` 起在 8000 即可直接跑）：

```bash
python3 scripts/concurrency_check.py http://localhost:8000
# 30 项断言：两笔相同且可串联的读数并发 -> 都 201、笔号 [1,2]；
# 一坚一冲并发 -> 恰一笔 201、一笔 409（含 earliest_failing_seq 与
# possible_cumulative_angles_before），已入账记录保留；
# 8 笔相同读数压测 -> 无 5xx、仅第 1 笔入账；两本台账并发 -> 互不阻塞。
```

也可以在 `/docs` 里用两个浏览器标签同时 Try it out，或用 curl 齐发。
**两笔都能入账**（方位/范围相同也照记；`P=(heading=30, δ=[-20,0])` 与自身
串联仍有解，两笔齐发后笔号为 1、2，候选角 `[-690,-330,30,390,750]`）：

```bash
B=http://localhost:8000
SID=$(curl -s -X POST $B/api/sessions -H 'Content-Type: application/json' \
  -d '{"lower_limit":-900,"upper_limit":900,"handover_heading":45}' \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["session_id"])')
P='{"heading":30,"delta_min":-20,"delta_max":0}'
curl -s -o /tmp/a1.json -w 'req1 %{http_code}\n' -X POST $B/api/sessions/$SID/records \
  -H 'Content-Type: application/json' -d "$P" &
curl -s -o /tmp/a2.json -w 'req2 %{http_code}\n' -X POST $B/api/sessions/$SID/records \
  -H 'Content-Type: application/json' -d "$P" &
wait
curl -s $B/api/sessions/$SID   # 查账：records 为 seq 1、2 两行相同读数
```

**只能入一笔**（先入账的 `R_A=(160,[100,130])` 与冲突读数
`R_Bad=(10,[-30,-10])` 齐发）：顺转笔 `201` 入为第 1 笔；冲突笔返回
`409`，`earliest_failing_seq=2`、`failing_record.seq=2`、
`possible_cumulative_angles_before=[-560,-200,160,520,880]`；
`GET /api/sessions/{id}` 仍只有第 1 笔。若冲突笔恰好先抢到锁，它会作为
第 1 笔与交班状态矛盾而得到 `earliest_failing_seq=1`、冲突前候选角为交班
集合 `[-675,-315,45,405,765]`，随后顺转笔照常入账——两种调度下台账都
正确、无 500。

## API 一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/api/sessions` | 录入 `lower_limit`、`upper_limit`、`handover_heading` 建台账（201） |
| `GET` | `/api/sessions` | 台账列表（含每本笔数） |
| `GET` | `/api/sessions/{id}` | 台账详情：整串记录、当前可能累计角、顺/逆余量 |
| `POST` | `/api/sessions/{id}/records` | 追加一笔登记；整串复核失败返回 409 且不写入 |
| `PUT` | `/api/sessions/{id}/records/{seq}` | 更正第 `seq` 笔；按整串复核，失败返回 409 且不改原记录 |
| `GET` | `/docs` | 本地资源版 Swagger UI |
| `GET` | `/openapi.json` | OpenAPI 描述 |

状态码约定：`201` 创建/追加成功；`200` 更正/查询成功；`404` 台账或笔号不存在；
`422` 入参不合法（方位越界、上下限颠倒、转角区间颠倒或横跨 0、交班方位与上下限
无同余角）；`409` 整串无解，`detail` 含 `error="no_solution"`、
`earliest_failing_seq`、`failing_record`、`possible_cumulative_angles_before`。
并发追加在台账锁内按实际笔序复核：同台账的两笔能依次成立就分别得到连续笔号；
冲突笔统一 `409` 且不落库。仅当同一 SQLite 文件被进程外写入者持续撞掉笔号唯一
约束、重读重核 3 次仍失败时，追加返回 `503`（`error="append_serialization_conflict"`，
本次未入账、可重试）；正常 Compose 单进程部署不会出现。

## 本地开发与自测

```bash
python3 -m pip install -r requirements.txt -r requirements-dev.txt
export DATABASE_PATH=./pantilt.db   # 可选，默认就是 ./pantilt.db
python3 -m uvicorn app.main:app --reload --port 8000

# 测试（在仓库根目录）
python3 -m pytest tests/ -q
```

测试覆盖：solver 的手工核算固定数值、边界同余、冲突笔定位、更正连锁（13 项）；
API 的建账、追加、409 不入账、更正成功/失败、更正后追加、404/422、/docs、以及跨
"进程重启"的 SQLite 持久化（14 项）；`tests/test_concurrent_append.py` 用
Barrier 齐发线程覆盖并发追加回归（6 项）：相同自洽读数两笔都入且笔号连续、
8 笔同读数压测无 500 且只入首笔、一坚一冲并发的 201/409 分工与两种锁调度顺序、
跨台账并行、锁按 session 粒度隔离。

## 数据与配置

- 所有数据在单个 SQLite 文件中，两张表：`sessions`（上下限、交班方位）与
  `records`（`session_id` + `seq` 唯一，按 `seq` 排序即入账顺序）。
- 环境变量 `DATABASE_PATH` 控制数据库文件路径；目录不存在会自动创建。
- 更正为原地更新该行并写 `updated_at`；不保留历史版本（如需审计留痕可后续加
  `record_revisions` 表）。

## 实际验证情况

本次并发修复后的实测（Python 3.11，依赖按 `requirements.txt` /
`requirements-dev.txt` 安装：FastAPI 0.165、Pydantic 2.14、pytest 9）：

- 修复前先复现了缺陷：对运行中的旧服务齐发 8 笔相同有效读数，服务日志出现
  `sqlite3.IntegrityError: UNIQUE constraint failed: records.session_id, records.seq`
  （`app/main.py` 追加处 → `app/db.py:insert_record`），客户端收到 **500**；
  两笔顺序相关的读数齐发时还观察到拿旧笔序复核出的误导性 409。
- `python3 -m pytest tests/ -q`：**33 项全部通过**（solver 13 + API 14 +
  并发追加 6）；并发测试文件连续重复 5 轮、全量连跑 2 轮均稳定通过；
  `python3 -m compileall app tests scripts` 通过。
- 用与 Dockerfile 相同的启动命令
  `python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000`
  （`DATABASE_PATH` 指向卷式目录下的 `pantilt.db`，等价于 compose 的
  `/data/pantilt.db` + 命名卷）跑真实进程：
  - `python3 scripts/concurrency_check.py http://localhost:8000`：
    **30 项断言全部通过**——两笔相同可串联读数并发均 `201`、笔号 `[1,2]`；
    一坚一冲并发恰为一个 `201` + 一个 `409`（实测 A 先入账时
    `earliest_failing_seq=2`、`possible_cumulative_angles_before=[-560,-200,160,520,880]`）；
    8 笔同读数压测无 5xx、仅第 1 笔入账、其余 7 笔 409 定位第 2 笔；
    两本台账各两笔并发全部 `201` 且笔号各自连续。
  - `python3 scripts/smoke_test.py http://localhost:8000`：原剧情
    **21 项断言全部通过**（含 409 定位、被拒更正不改账、更正后追加）。
  - curl 齐发演示两个指定场景，响应体与上面的手工核算数值逐一吻合；
    固定服务日志中 **0 条 Traceback / IntegrityError / 5xx**。
  - **持久化/卷沿用**：杀掉进程后用同一 `pantilt.db` 路径重启，`GET /api/sessions`
    中 8 本台账与全部记录（含并发演示的 seq 1、2 相同两行）原样在账，
    等价于 `docker compose down`（不带 `-v`）后 `up`，命名卷数据保留。
- `/docs`（HTTP 200）及其引用的本地 Swagger UI JS/CSS/图标均由本服务提供
  （均 HTTP 200），无 CDN 依赖；`/openapi.json` 含 4 个业务路径、5 个操作；
  `/` 307 → `/docs`。
- `docker-compose.yml` 通过 YAML 解析检查：服务、`8000:8000` 端口、
  `DATABASE_PATH=/data/pantilt.db`、命名卷 `pantilt-data:/data`、healthcheck
  齐全；Dockerfile 基于 `python:3.12-slim`、仅装三个依赖、CMD 即上面实测的
  uvicorn 命令。

## 待补 / 环境限制

- 本交付所在沙箱**没有安装 Docker/Compose、没有容器守护进程与 sudo**，且
  非特权用户的 user namespace 不可用（`unshare -Ur` 被拒），因此
  `docker compose up --build` 的实际镜像构建与容器启动无法在本机执行；
  已用与 Dockerfile 完全相同的 uvicorn 启动命令 + 卷式 SQLite 路径完成等价
  实测（含重启持久化）。请在装有 Docker 的环境执行
  `docker compose up --build -d`，然后运行
  `python3 scripts/concurrency_check.py http://localhost:8000` 与
  `python3 scripts/smoke_test.py http://localhost:8000` 做最后冒烟，
  或直接在 <http://localhost:8000/docs> 按新的并发章节 Try it out。
- 并发串行化目前是**单进程内的每台账线程锁**，与 Compose 的单 uvicorn
  worker 部署匹配；追加路径另有 SQLite `UNIQUE(session_id,seq)` 约束 +
  冲突后重读重核（最多 3 次，失败返 503）兜底，不会再把竞态以 500 抛出。
  若将来开多个 uvicorn worker 或多副本共用同一 SQLite 文件，建议把
  "读-复核-写"收进 `BEGIN IMMEDIATE` 事务或加 SQLite/外部写锁，并补
  API Token 与多用户审计。
- 更正旧记录目前是原地覆盖，未保留更正前的历史版本；任务要求的"复核与不入账"
  已满足，审计追溯可作为后续增强（如 `record_revisions` 表）。
