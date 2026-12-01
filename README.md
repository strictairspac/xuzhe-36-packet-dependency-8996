# 盐径青砖·窑温巡查账本并行补录

基础设施 / 数据库 · MySQL Binlog 逻辑时钟与并行应用排程 · 小型纯后端服务

盐径青砖的 8 人烧制班每天用窑温巡检账本确认烧制曲线。副本维护后，值班员收到一段 mysqlbinlog 事务序号和巡查账目，需判断能否在签班前补齐。人工相加忽略并行收益、重复写同一窑号有顺序冲突，保序提交又会让较短事务提前结束后仍占用工位。签班员按回执选择可用工位数，或为下一班保留更长补录窗口。

## 模块

1. 窑温补录日志清单
2. 逻辑时钟与账目依赖
3. 并行工位提交回放
4. 签班补录窗口核定
5. 窑温读数账本与误录恢复单

## 核心机制

取 last_committed 前缀和每个窑号最近一次写入作为依赖，按事务顺序分派到有限工位，用最小堆推进应用完成时间。保序模式下已应用事务直到连续提交才释放工位。比较单工位、配置工位以及取消工位和分派顺序限制后的依赖临界路径；用 MySQL JSON_TABLE 独立读回日志计数和耗时。

固定一份 binlog 连续区间，从已应用水位开始，耗时由导入清单提供。模型以提交事件释放依赖，覆盖巡检账户写冲突和保序等待；不连接实际副本或更改复制配置。

### 窑温读数账本

导入清单除 `kiln_accounts`（动过哪些窑）外，另带两种读数：批次级 `initial_readings` 记录基线事务号下每个窑的起始读数，事务级 `commit_readings` 记录该笔提交后各窑的读数。两者都可省略以兼容旧清单；提供时必须覆盖本笔事务动过的全部窑号。

每个读数写入只追加的 `kiln_ledger`（`entry_kind` 为 `initial`/`commit`/`restore`），并以 `kiln_state` 维护每个窑的当前读数与版本号。每行带 `dedupe_key` 唯一键，同一批次或同一恢复单重放时不会重复入账。

### 误录恢复

`POST /api/recoveries` 选窑号和截止号，把该窑恢复到“截止号该笔提交后的读数”。

- 截止号之后被同一笔事务改过的窑一起回退，牵出的窑继续追，直到不再出现新窑。已被前一张恢复单撤回的事务不再牵连其他窑。
- 每张恢复单先按当前账本生成计划（`plan.affected`、`plan.targets`、`plan.withdrawn_sequences`），并在计划时记录涉及各窑的版本指纹。
- worker 入账时在单事务内锁定全部涉及窑：只要任一窑在计划后有了新账，版本对不上，整单不写、改回 `pending` 并按最新账本重算，避免半提交。
- 恢复单与批次入账都经过同一状态锁与去重键，重试不会重复入账。
- `GET /api/recoveries/{id}` 回读本单改了哪些窑及各自读数（`changed`），含未改动项（`inspected`）与完整 `plan`；未入账或失败的恢复单在 `reason` 中给出原因。
- `GET /api/kilns` 查看当前读数与版本，`GET /api/kilns/{kiln}/journal` 查看单窑全部账目（含被撤回行）。

恢复单由 worker 优先于普通回放任务处理；`POST /api/recoveries/{id}/retry` 可把失败单重新排队。

## 启动

```bash
cp .env.example .env
docker compose up --build -d --wait
docker compose exec -T backend python -m scripts.seed_demo
```

API 网关 `http://127.0.0.1:18275`。直接后端端口为 `19275`，数据库端口为 `17775`。
查看 `/health`、`/api/profile` 和 `/openapi.json`。各端口默认仅监听本地回环地址。

| 服务 | 职责 |
|---|---|
| gateway | NGINX API 反向代理 |
| backend | Python 3.11、FastAPI、Pydantic、SQLAlchemy |
| worker | SQL 持久队列、业务执行和运行证据 |
| db | MySQL 8.0 / 输入、任务、证据和审计 |
| redis | Worker 心跳与依赖健康 |

## 演示权限

三个账户共用本地演示密码 `Xuzhe-lab-2026`。关闭 `SEED_DEMO` 后启动时跳过演示种子。
如需接入其他客户端，使用实际配置覆盖示例签名密钥及数据库口令。

| 账户 | 能力 |
|---|---|
| `viewer@demo.local` | 读取输入、任务和下载已完成证据 |
| `operator@demo.local` | 读取并提交输入和执行任务 |
| `admin@demo.local` | 以上权限及读取审计记录 |

## 业务交班剧本

1. 访问 `http://127.0.0.1:18275/health`，确认数据库与 worker 就绪。
2. POST `/api/auth/login` 取得操作员 JWT。随后的鉴权请求使用 `Authorization: Bearer <access_token>`。
3. GET `/api/batches` 获取交班样本 ID，再 GET `/api/batches/{id}` 读取输入和校验和。
4. POST `/api/batches` 保存这次交班快照，请求示例如下。
5. POST `/api/runs` 携带 `{"input_id":"<新批次 ID>"}` 创建后台执行。
6. GET `/api/runs/{id}` 直到状态为 `succeeded`。用 KILN-SHIFT-1129 复演窑温账本，比较串行 165 ms 和三 worker 的 100 ms 并交接阻塞依赖。
7. GET `/api/runs/{id}/export` 下载 JSON。管理员可以从 `/api/audit` 查到创建、排队和完成记录。
8. 发现误录时 POST `/api/recoveries` 选窑号与截止号，再 GET `/api/recoveries/{id}` 回读本次改动的窑与读数。

```json
{
  "label": "交班验证",
  "data": {
    "replay_ticket": "KILN-SHIFT-1129",
    "baseline_sequence": 100,
    "workers": 3,
    "preserve_commit_order": true,
    "window_ms": 110,
    "initial_readings": {
      "KILN-5": 1180,
      "KILN-7": 1190,
      "KILN-9": 1200
    },
    "transactions": [
      {
        "sequence_number": 101,
        "last_committed": 100,
        "apply_ms": 55,
        "kiln_accounts": ["KILN-5"],
        "commit_readings": {"KILN-5": 1184}
      },
      {
        "sequence_number": 102,
        "last_committed": 100,
        "apply_ms": 10,
        "kiln_accounts": ["KILN-7"],
        "commit_readings": {"KILN-7": 1195}
      },
      {
        "sequence_number": 103,
        "last_committed": 100,
        "apply_ms": 30,
        "kiln_accounts": ["KILN-9"],
        "commit_readings": {"KILN-9": 1206}
      },
      {
        "sequence_number": 104,
        "last_committed": 100,
        "apply_ms": 40,
        "kiln_accounts": ["KILN-7"],
        "commit_readings": {"KILN-7": 1199}
      },
      {
        "sequence_number": 105,
        "last_committed": 103,
        "apply_ms": 25,
        "kiln_accounts": ["KILN-5", "KILN-9"],
        "commit_readings": {"KILN-5": 1188, "KILN-9": 1211}
      },
      {
        "sequence_number": 106,
        "last_committed": 104,
        "apply_ms": 5,
        "kiln_accounts": ["KILN-7"],
        "commit_readings": {"KILN-7": 1204}
      }
    ]
  }
}
```

误录恢复请求如下：把 `KILN-5` 恢复到第 101 号提交后的读数。105 号提交同时改过 `KILN-9`，因此 `KILN-9` 也会一并回退，响应中的 `plan.affected` 会列出两者。

```json
{"kiln_account": "KILN-5", "cutoff_sequence": 101}
```

## 目录与配置

- `backend/src/domain/` 包含业务规格、输入、样本、机制实现和恢复闭包（`recovery.py`）。
- `backend/src/routes/`、`services/`、`repositories/` 对应接口、执行和存取；`repositories/ledger.py` 是读数账本，`repositories/recoveries.py` 是恢复单。
- `backend/src/models.py` 定义用户、批次、任务、运行证据、审计，以及 `log_transactions`、`kiln_ledger`、`kiln_state`、`recoveries`、`recovery_entries` 表。
- `backend/src/constants.py` 和 OpenAPI 定义角色与运行状态。任务状态依次为 queued、running、succeeded 或 failed；恢复单状态为 pending、applying、applied、conflict 或 failed。
- `.env.example` 包含回环端口、数据库驱动、Redis 地址、JWT 与 seed 配置；`DB_HOST`/`DB_TCP_PORT` 可指向容器外的数据库。
- 开发时可以用 `docker compose up -d --build backend worker` 单独迭代 Python 服务。BI 或其他下游可读取导出的 JSON。
- 测试：`cd backend && python -m pytest tests`。数据库用例需要可达数据库并设置 `RUN_DB_TESTS=1`。
- 停止并清除本次演示数据使用 `docker compose down -v --remove-orphans`。

## 许可证

本批项目使用 MIT License，见 LICENSE。
