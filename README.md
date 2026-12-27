# UNIN

UNIN 是一个面向日常使用的影视缺失资源助手：从 NextFind 同步缺失影视，经 TMDB
确认身份、从 PT 站点搜索候选资源，由用户选择后提交到 qBittorrent，并持续显示下载
状态。

当前版本为 0.9.0，日常主流程为：

```text
缺失 -> 资源 -> 下载
```

仓库同时包含 `android-app/` 下的原生 Android 客户端，默认连接
`https://unin.tlovex.de/`，支持手机和平板响应式布局。可安装的本地分发包构建说明见
`android-app/README.md`；账号、会话和第三方服务凭据不会写入 APK。

缺失页的地区筛选与 NextFind 保持一致，固定使用 `欧美 / 大陆 / 港台 / 韩国 / 日本 /
亚太` 六组；国家码无法直接归组时再使用 NextFind 的原始语言字段判断。

“设置”页面集中管理 NextFind、TMDB、PT 站点和 qBittorrent 四类连接，也可为前三类
外部 HTTP 请求配置服务端出站代理。旧版独立审批、计划、执行、批次、自动化策略和
媒体入库控制面不再注册到运行时。

“自动化”页面提供缺失影视的周期搜索与受控下载：可设置执行间隔、重试、最低评分、
最低做种数、单资源体积和每日下载预算，并保存候选选择或拒绝原因。策略默认关闭且默认
为 dry-run；关闭 dry-run 后，只有同时设置 `ENABLE_QB_WRITE=true` 才会向 qBittorrent
提交满足条件的候选。电视剧自动化不依赖本地缺集列表，只接受可确认的全集包或完整季包，
明显单集资源不会自动提交；下载完成后的本地文件替换由用户处理。live 候选必须带有精确
匹配的 TMDB 或 IMDb 身份；qB POST 前会按最新策略复验，并以种子内容的实际体积检查单
资源和每日预算。缺少 TMDB ID 时只在 TMDB 返回唯一结果后继续；配置或身份风险不会自动
重试，临时网络错误使用指数退避。
手动启动自动搜索时，服务端会先返回持久化运行 ID，再在后台执行；失败任务的手动重试会
立即创建新的运行与任务记录，不会改写原运行历史。网页和 Android 客户端
按运行 ID 轮询进度，因此长任务不受反向代理请求超时影响，离开页面后也可恢复查看。

## 选种模拟与入库排查

网页端「自动化 → 策略模拟」按当前已保存的范围、站点与非评分条件，回看最近 7 天或 30 天的成功搜索。每部取最新一次，排除已确认入库及已有下载覆盖的条目。比较已保存策略与草稿时保留单片门槛，标明冷却中的样本。统计基于历史资源评分，不重新计算权重，也不预测即时做种、下载预算、排队或种子内容复检。一次最多分析 500 部、两万条候选。

「运行模拟」只查询数据库。「填入策略表单」会把草稿带回表单。保存策略或立即运行会提交表单，真实模式下可能产生下载。升级时不启用任何新选种规则。

- 评分先使用单片设置。没有单片设置时，可按 2000 年前、2000–2010、2011–2015、2016–2020 和 2021 年起五档配置门槛。未知年份使用基础分。
- 可选连续未命中降幅。已有至少 3 次未命中时，对非单片门槛一次性减去 0 至 0.10 分，最低为零。不会缩短重试时间。
- 可选连续集号核验只用于普通剧集。精确身份、从第 1 集开始的单季连续范围、已播完的季集总数及文件数须相符，不能有其他风险。新增识别路径在写入前逐个核对 v1 种子的视频文件名，集号缺失、重复、季号不符或缺少可核验清单时停止提交。
- 「监控 → 入库异常中心」按影视归并待确认、疑似停滞和下载错误，另列近 7 天的同步和清理事件。待确认超过 7 天标为超期，非暂停的传输或排队记录至少 24 小时没有状态更新才提示核查。页面不会执行入库、重试或删除。

## 技术结构

- FastAPI + SQLAlchemy 2 + Alembic
- Vue 3 + Pinia + Vue Router
- 默认 SQLite；PostgreSQL 可通过 Compose override 使用
- 模块化单体，不依赖 Redis、Celery 或独立 Worker

核心业务数据包括 `library_media`、`episodes`、`searches`、`release_candidates`、
`downloads`、自动化策略与运行任务，以及辅助的 `activity_log`。数据完整性使用普通
外键、唯一约束、检查约束和测试，不使用
快照 hash、哈希链、冻结 contract、baseline 或发布 gate。

Torrent info hash 是 BitTorrent 资源身份，不属于额外门禁。qB 写请求超时后会进入
`OUTCOME_UNKNOWN`，状态同步按 info hash 对账，以免直接重试造成重复提交。

## Docker 启动

复制示例配置后启动：

```powershell
Copy-Item .env.example .env
docker compose up --build -d
```

前端默认位于 `http://127.0.0.1:9527`，API 文档位于
`http://127.0.0.1:8000/api/docs`。首次打开页面时创建本地管理员，然后在“设置”页面
保存四类连接。

连接配置保存后即可用于 NextFind 同步、TMDB 识别、PT 搜索/取种和 qB 状态读取。
向 qBittorrent 添加任务是唯一额外的外部写入授权，需要在 `.env` 中设置：

```dotenv
ENABLE_QB_WRITE=true
```

Compose 包含一个应用内轻量调度器，但默认保持关闭；部署并检查完成后，再明确设置
`AUTOMATION_SCHEDULER_ENABLED=true`。调度器只支持单 Uvicorn 进程部署，不需要
Redis、Celery 或独立 Worker；即使调度器运行，自动化策略仍需在页面中单独启用。

qB 保存路径和分类都是可选项：路径留空时使用下载器默认路径，分类留空时使用候选资源
的 PT 站点标识。认证会话与 CSRF 校验始终保留；Token、密码和代理认证信息仅保存在
服务端持久卷或部署环境中，不返回给浏览器。

默认数据保存在 Docker 卷 `unin_data` 的 SQLite 文件中。需要 PostgreSQL 时使用：

```powershell
$env:POSTGRES_PASSWORD = 'replace-with-a-strong-password'
docker compose -f compose.yaml -f deploy/compose.postgres.yaml up --build -d
```

## 本地开发

后端：

```powershell
Set-Location backend
uv sync --extra dev
$env:DATABASE_URL = 'sqlite+aiosqlite:///./unin-dev.db'
uv run alembic upgrade head
uv run uvicorn app.main:app --reload
```

前端：

```powershell
Set-Location frontend
npm ci
npm run dev
```

验证：

```powershell
Set-Location backend
uv run pytest tests/test_simplified_daily_flow.py tests/test_simplified_migrations.py
uv run ruff check app tests
uv run mypy app

Set-Location ../frontend
npm test
npm run build
npm run lint
```

## 0.8 数据说明

0.9 是重构后的新数据模型，初始迁移只创建简化表，不尝试把旧审批和执行状态解释为新
日常状态。因此不要对 0.8 数据库直接运行 0.9 迁移。升级时先保留旧数据库备份，让
0.9 使用新的数据库；需要迁移的缺失影视可重新从 NextFind 同步。旧代码和迁移可从
Git 历史恢复。

详细范围和状态设计见 [简化版 MVP 设计](docs/simplified-mvp.md)。
