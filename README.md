# 有线云台交班核对 API

交班时有线云台的数显只给**方位**（累计角除以 360 的非负余数），而摄影员需要知道：
在不知道真实累计角的情况下，**顺转、逆转各还能安全转多少度**（对所有可能的累计角都不越
累计角上下限）。

本服务用 FastAPI + SQLite 实现核对台账：录入累计角上下限与交班方位 → 逐笔登记
"停下时方位 + 本次转角估计范围" → 按整串记录推算当前所有可能累计角 → 给出顺/逆最大
安全转角。更正旧记录和追加新读数都会**按入账时的整串记录从头复核**；整串无解时返回
`409` 并指出**最早对不上的那笔**，本次修改不落库。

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
│   ├── schemas.py     # Pydantic 入参/出参与业务校验
│   └── static/swagger-ui/  # 本地 vendored Swagger UI，/docs 不依赖 CDN
├── tests/             # pytest：solver 固定数值用例 + API 端到端（27 项）
├── scripts/smoke_test.py   # 部署后零依赖走查/冒烟脚本（21 项断言）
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

## 本地开发与自测

```bash
python3 -m pip install -r requirements.txt -r requirements-dev.txt
export DATABASE_PATH=./pantilt.db   # 可选，默认就是 ./pantilt.db
python3 -m uvicorn app.main:app --reload --port 8000

# 测试（在仓库根目录）
python3 -m pytest tests/ -q
```

测试覆盖：solver 的手工核算固定数值、边界同余、冲突笔定位、更正连锁；API 的建账、
追加、409 不入账、更正成功/失败、更正后追加、404/422、/docs、以及跨"进程重启"的
SQLite 持久化。

## 数据与配置

- 所有数据在单个 SQLite 文件中，两张表：`sessions`（上下限、交班方位）与
  `records`（`session_id` + `seq` 唯一，按 `seq` 排序即入账顺序）。
- 环境变量 `DATABASE_PATH` 控制数据库文件路径；目录不存在会自动创建。
- 更正为原地更新该行并写 `updated_at`；不保留历史版本（如需审计留痕可后续加
  `record_revisions` 表）。

## 实际验证情况

- `python3 -m pytest tests/ -q`：**27 项全部通过**（solver 14 + API 13）。
- 用真实 uvicorn 进程 + curl 完整走了一遍上面的 8 步剧情，返回数值与手工核算逐一对上；
  关键状态码实测：建账/追加 `201`、成功更正 `200`、无解 `409`、非法入参 `422`、
  不存在 `404`、`/` 307 → `/docs`。
- `python3 scripts/smoke_test.py` 对运行中的服务：**21 项断言全部通过**。
- `/docs` 及其引用的 Swagger UI JS/CSS/图标均由本服务本地提供（HTTP 200），
  无 CDN 依赖；`/openapi.json` 含全部 5 个业务路径。
- `requirements.txt` 在全新目标目录 `pip install` 解析安装成功；SQLite 嵌套路径
  自动建库建表验证通过；`python3 -m compileall app tests` 通过。
- `docker-compose.yml` 已通过 YAML 解析检查（服务、端口、命名卷、healthcheck 齐全）。

## 待补 / 环境限制

- 本交付所在的沙箱**没有安装 Docker/Compose 也没有容器守护进程与 sudo**，因此
  `docker compose up --build` 的实际镜像构建与容器启动未能在本机执行；Dockerfile
  基于 `python:3.12-slim`、仅装三个依赖、以非交互方式启动 uvicorn，逻辑与本地
  Python 3.11 实测一致。请在装有 Docker 的环境执行 `docker compose up --build -d`
  做最后一次冒烟（随后可跑 `python3 scripts/smoke_test.py`，或直接在 `/docs` 操作）。
- 未做鉴权/多用户与并发写控制；定位是单班组、单机核对工具，SQLite 单文件足够。
  若要多人同时录入，可再加 API Token 与写串行化。
- 更正旧记录目前是原地覆盖，未保留更正前的历史版本；任务要求的"复核与不入账"
  已满足，审计追溯可作为后续增强。
