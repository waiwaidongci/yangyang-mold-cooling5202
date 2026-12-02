# 模具脱模等待时长预估

望原餐具代工坊注塑组的纯后端工作流。换模后按件壁厚、模温、冷却通道流量和保压量排脱模等待，厚壁与高模温叠加容易压过经验公式。向排产岗提供脱模等待估计、误差切片和可能超过预留的厚壁件。

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18261/healthz
curl --fail http://127.0.0.1:18261/api/workflow
```

直接访问 API 使用端口 19261，通过网关使用 18261，PostgreSQL 映射至 17761。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `demold-m12-cycle.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-mold-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、装载机台/质检台账、确认对号、提交评分与计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要、对号结果和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/demold-cycles` 定位 `demold-m12-cycle.csv`。自有批次通过 `POST /api/demold-cycles` 以名称和 JSON 行导入。CSV 文件通过 `POST /api/demold-cycles/csv?name=<文件名>` 上传，请求类型为 `text/csv`。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。通过 `GET /api/runs/{id}/triage` 分页取得待复核项。
5. 审核员检查 极端随机树回归 指标 `holdout_mae`。门槛为 ≤ 8，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18261/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-mold-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 下游接口

批准后可从 `GET /api/runs/{id}/release/work-plan` 获取分流后的交班计划。下游可按 `mode=all|routine|review` 筛选，并以 `limit` 和 `offset` 分页。每次分页都返回发布批次 SHA-256。

## 机台与质检对号

机台和质检各自按自己的件号记台账；同一件在两个台账里可能落在不同编号下。

1. 值班员用 `POST /api/parts/records` 一次装载 `machine`、`qc` 与 `slips` 三类行。机台行带模次 `cycle_no` 和全部成型参数，质检行只带秒数（模次可选），复测单 `slips` 以 `slip_no` 为原号，`claimed` 表示已领。
2. 晚到的对号记录用 `POST /api/parts/matches` 确认，把机台件号与质检件号认成同一件。同一组件号合并后，其各自申报的模次也并为同一模次。
3. `GET /api/parts` 返回当前对号结果与分组，可用 `fit_cycles` 传入待评分模型已用于拟合的模次。未传时按模次做确定性留出切分。
4. `POST /api/parts/scores` 冻结一次评分：按模次整组进训练或留出，留出件每件只评一次，并把当时的分组与读数写进快照。重复提交同一 `Idempotency-Key` 直接回读旧快照，不按最新对号重算；`GET /api/parts/scores/{id}` 同样回读原快照。

规则要点：

- 同一模次绝不跨训练与留出；留出件若被对号连到已用于拟合的模次，整个模次组退出留出，响应里的 `withdrawn_holdout_cycles` 列出退出的模次。
- 两张已领复测单被晚到对号认成同一件时，两张按原号保留回执，该件只评一次；秒数不一致时该件进入待定，等质检定值，不拆成两条评分。
- 质检读数优先于复测单与机台读数；同一件有多条质检记录时以最新 `recorded_at` 定值，唯独无法判定先后才视为分歧待定。
- 对号确认与评分写操作共用事务级咨询锁，先提交者为准，后到者看到新状态。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `wall_mm` | 0.4–12 |
| `mold_temp_c` | 12–150 |
| `coolant_lpm` | 1–60 |
| `hold_bar` | 5–240 |
| `demold_seconds` | 1–240 |

调优字段为 `trees`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛、样本，以及 `partmatch.py` 的机台/质检对号与按模次分组评分。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询；对号与评分见 `routes/parts.py`、`services/parts.py`、`models/parts.py`。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
