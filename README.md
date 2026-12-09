# 胶片接缝数字化分流

雾桥电影资料馆扫描组的纯后端工作流。用接缝厚度偏差、翘曲与粘性判断微缩片需不需要走慢速修复通道。向扫描值班交接可读规则以及留出片段路由。

## 目录结构

```text
├── backend/                   构建 FastAPI 服务和后台计算进程
│   ├── migrations/            PostgreSQL 建表脚本，定义用户、数据集、计算任务和审核记录
│   ├── scripts/               装载演示账号和样本数据
│   │   └── seed_demo.py       创建演示用户并导入本项目的样本批次
│   ├── src/                   API 和后台任务共用的 Python 源码
│   │   ├── app.py             FastAPI 应用入口，挂载路由和中间件
│   │   ├── worker.py          后台进程入口，领取并执行队列中的计算任务
│   │   ├── domain/            胶片接缝数字化分流的输入约束、算法和样本生成逻辑
│   │   │   ├── contract.py    定义观测字段、取值范围和计算参数
│   │   │   ├── algorithm.py   实现剪枝分类树
│   │   │   └── fixture.py     生成演示用的合成观测数据
│   │   ├── models/            读写 PostgreSQL 中的用户、数据集、任务和审计记录
│   │   ├── routes/            提供登录、数据集导入、任务查询和结果审核接口
│   │   ├── schemas/           校验数据集和计算任务的请求字段
│   │   └── services/          处理数据导入、执行计算，并导出审核通过的结果
│   ├── Dockerfile             构建 API 和后台进程共用的镜像
│   └── requirements.txt       后端 Python 依赖
├── gateway/                   Nginx 入口配置，将 HTTP 请求转发至后端 API
└── docker-compose.yml         配置网关、API、后台进程、PostgreSQL 和 Redis
```

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18239/healthz
curl --fail http://127.0.0.1:18239/api/workflow
```

直接访问 API 使用端口 19239，通过网关使用 18239，PostgreSQL 映射至 17739。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `reel-F38-splices.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-film-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/film-splices` 定位 `reel-F38-splices.csv`。自有批次通过 `POST /api/film-splices` 以名称和 JSON 行导入。CSV 文件通过 `POST /api/film-splices/csv?name=<文件名>` 上传，请求类型为 `text/csv`。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。通过 `GET /api/runs/{id}/triage` 分页取得待复核项。
5. 审核员检查 剪枝分类树 指标 `holdout_recall`。门槛为 ≥ 0.68，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。
8. 发布清单内嵌 `slow_lane_handoff` 慢道交班单：同批同参数重试时，慢道份数、复核清单和逐片判路由固定随机种子复现，指纹 `fingerprint_sha256` 一致。慢道上报份数不超过留出实测慢道数的两倍；被封顶挤出的慢道片保留模型判路并在单内写明去向 `next_shift_manual_review_queue`。复核名额固定十五个，装不下的高风险片全部进入 `review.overflow` 并写清同一去向。模型漏掉的实测慢道片不会静默按普通道发布：它们必然出现在交班单 `slow_lane_entries` 与复核清单中，并在 `release.csv` 的 `slow_lane_handoff_state` 列标注为 `missed_slow_lane_listed`。交班单完整性校验失败时发布被阻断并写入 `release.blocked` 审计；旧任务报告缺少交班单时会按已保存产物重建（`source=reconstructed_from_artifact`），不丢任何记录。`GET /api/runs/{id}/triage` 与交班单共用同一份复核排序，分页返回名额、清单人数与溢出去向。

登录请求样例

```bash
curl --fail http://127.0.0.1:18239/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-film-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `seam_um` | 0–300 |
| `curl_mm` | 0–35 |
| `adhesive_score` | 0–100 |
| `slow_lane` | 0–1 |

调优字段为 `max_depth`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。`slow_lane.py` 生成慢道交班单（两倍封顶、十五复核名额、漏片必录）并提供发布完整性断言。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。
- `backend/tests/` 是不依赖数据库的 `unittest` 用例，覆盖交班单策略、重试一致性、发布阻断与旧报告重建：在 `backend/` 下执行 `python -m unittest discover -s tests -v`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
