# Culina 部署指南

`deploy/` 保存 Docker Compose 编排、部署环境变量示例和 MinIO 构建配置。应用镜像文件放在对应服务目录：

- 后端镜像：`../backend/Dockerfile`
- 前端镜像：`../frontend/Dockerfile`
- 前端 nginx 配置：`../frontend/nginx.conf`
- MinIO 镜像：`minio/Dockerfile`

## 服务组成

Culina 提供两套 Docker Compose 编排：

### 1. 标准版（`docker-compose.yml`）

适合完整启用对象存储与语义向量检索的部署，启动以下服务：

- `mysql`：MySQL 8.4 数据库
- `minio`：对象存储，保存上传图片和 AI 生成图片
- `qdrant`：家庭搜索向量索引
- `migrate`：一次性初始化任务，等待 MySQL 就绪后串行执行 `alembic upgrade head` 并退出
- `backend`：FastAPI 后端服务，等待 `migrate` 完成后以 `CULINA_AUTO_MIGRATE=false` 启动（单独运行镜像时默认仍可自动迁移）
- `frontend`：nginx 托管 Vite 构建产物，并代理 `/api`（包括实时语音 WebSocket）到后端

### 2. 极简自托管版（`docker-compose.lite.yml`）

适合家庭 NAS / 单机低资源自托管场景，移除 `minio` 与 `qdrant`，仅启动 4 个服务：

- `mysql`：MySQL 8.4 数据库
- `migrate`：一次性 Alembic 迁移任务
- `backend`：默认开启 `MEDIA_STORAGE_BACKEND=local`（持久化至卷 `culina_lite_media_data`）、`SEARCH_VECTOR_BACKEND=disabled`（纯 MySQL 关键词检索，不轮询 Qdrant、不标记检索降级）、`MODEL_USAGE_MODE=simple` 与 `DB_POOL_SIZE=8` / `DB_MAX_OVERFLOW=12`
- `frontend`：nginx 前端与同源 `/api` 代理

极简版在生产环境无需配置 `MINIO_ROOT_PASSWORD` 和 `QDRANT_API_KEY`。启动与停止命令：

```bash
npm run deploy:lite:up
npm run deploy:lite:logs
npm run deploy:lite:down
```

也可以在 `deploy/` 目录直接运行：

```bash
docker compose -f docker-compose.lite.yml up -d --build
docker compose -f docker-compose.lite.yml down
```

注意：标准版与极简版使用各自独立的命名卷（`culina_*` 与 `culina_lite_*`），可直接复用同一份 `deploy/.env`（极简版编排已固定 `MEDIA_STORAGE_BACKEND=local`、`MEDIA_LOCAL_ROOT=/app/storage/media` 与 `SEARCH_VECTOR_BACKEND=disabled`，确保上传文件始终落入持久卷且不会因 `.env` 中的标准版项尝试连接 MinIO 或 Qdrant）。

## 配置

首次部署前，先复制一份本地配置：

```bash
cp deploy/.env.example deploy/.env
```

本地体验可以直接使用默认值。生产环境请至少修改：

- `ENVIRONMENT`
- `JWT_SECRET`（建议至少 32 字符强随机值）
- `MYSQL_PASSWORD`
- `MYSQL_ROOT_PASSWORD`
- `MINIO_ROOT_PASSWORD`
- `QDRANT_API_KEY`（启用 Qdrant 时必填强随机值）
- `FRONTEND_ORIGIN`（必须为 `https://` 源）
- `FAMILY_MODEL_CREDENTIAL_ACTIVE_KEY_ID` 与 `FAMILY_MODEL_CREDENTIAL_KEYS_JSON`
- `INITIAL_ADMIN_USERNAME`
- `INITIAL_ADMIN_PASSWORD`
- `INITIAL_ADMIN_DISPLAY_NAME`
- `INITIAL_FAMILY_NAME`

如果浏览器通过前端 nginx 同源访问后端，保持 `VITE_API_BASE_URL` 为空即可。只有后端 API 暴露在独立公网地址时，才需要设置这个变量。

## 启动

在仓库根目录运行：

```bash
npm run deploy:up
```

也可以进入 `deploy/` 目录直接运行：

```bash
docker compose up -d --build
```

MinIO 从官方仓库的固定提交构建，对应原有 `RELEASE.2023-11-06T22-26-08Z` 版本。首次构建需要下载 Go 工具链镜像和模块依赖，后续复用 Docker 构建缓存；生产部署与媒体权限 smoke 使用同一构建配置。

启动后访问：

```text
http://localhost:8080
```

如果 `8080` 端口已被占用，可以在 `deploy/.env` 中修改 `FRONTEND_PORT`。

MinIO 控制台默认映射到 `http://localhost:9001`。S3 API 默认映射到 `localhost:9000`，只用于本地后端开发；bucket 保持私有，浏览器图片统一使用后端签发的短时 `/api/media/{media_id}/content` capability URL。nginx 不再把 `/media/...` 直接代理到 MinIO。

图片文件上限由 `MEDIA_MAX_UPLOAD_BYTES` 统一配置，默认 30 MiB。nginx 启动时额外预留 1 MiB 用于 multipart 请求开销，后端按文件实际字节数校验；两层超限均返回 JSON 413。修改上限后需同步重建前后端容器；升级本次配置需重新构建 frontend 镜像，以包含 nginx 启动脚本。

Qdrant 宿主机端口仅绑定 `127.0.0.1:${QDRANT_PORT:-6333}`，供本地开发使用；容器内后端继续通过 `http://qdrant:6333` 访问。`QDRANT_API_KEY` 同时注入 Qdrant 服务端和后端客户端，生产环境应设置独立强随机值。修改 key 后使用 `docker compose up -d qdrant backend` 同步更新两个容器；只重启容器不会更新环境变量。本地直连 Qdrant 的后端也必须配置相同的 key。升级时需重新创建 Qdrant 容器以应用本机端口绑定，已有索引卷会保留。

实时语音会话通过同源 `/api/ai/realtime/.../ws` 建立 WebSocket。nginx 转发 Upgrade/Connection，并使用 360 秒读写超时覆盖默认 300 秒会话上限。连接认证使用 45 秒单用途 ticket 的 WebSocket 子协议，不把普通 access token 或 ticket 放进 URL。

nginx access log 只记录不含查询字符串的 `$uri`；后端容器同时关闭 Uvicorn access log，避免媒体 capability 被上游重复记录。应用异常日志也只记录 path。

## 查看日志

```bash
npm run deploy:logs
```

或：

```bash
cd deploy
docker compose logs -f
```

## 停止

```bash
npm run deploy:down
```

该命令会停止容器，但保留命名卷。MySQL 数据保存在 `culina_mysql_data`，图片对象保存在 `culina_minio_data`。

## 初始管理员

后端启动时，如果数据库中没有任何用户，会根据 `deploy/.env` 中的 `INITIAL_ADMIN_*` 和 `INITIAL_FAMILY_*` 配置自动创建初始家庭和 Owner 管理员。已有用户时不会覆盖现有数据。

## 迁移旧本地图片

旧版本会把图片写入后端本地目录。切换到 MinIO 后，先确保 MySQL 和 MinIO 已启动，然后在仓库根目录运行：

```bash
npm run backend:migrate-media
```

脚本会读取 `media_assets.file_path` 中仍指向本地文件的记录，把文件上传到 MinIO，并把 `file_path` 更新为 MinIO object key。迁移成功后，前端图片访问统一走后端签发的短时 `/api/media/{media_id}/content` capability URL，不经 nginx 直接暴露 MinIO。


## AI Run 租约版本的首次升级

`c5d6e7f8a9b0` 新增 `ai_run_execution_leases`。首次发布这项变更时：

1. 停止接收新的聊天/恢复请求，尽量让正在执行的业务提交结束。
2. **停止全部旧版后端执行进程**，不要与没有 fence 的旧版本滚动混跑。旧线程可能已经向外部模型发出请求，停止进程不代表请求未计费。
3. 执行 Alembic migration（Compose 后端入口会执行），再启动全部新版本实例。
4. 验证后台 `ai-run-recovery` 扫描正常，关注 `Recovered abandoned AI run` 和 `AI Run recovery scan failed` 日志。回收器不会自动调用模型或重跑业务。

默认 `AI_RUN_LEASE_SECONDS=90`、`AI_RUN_HEARTBEAT_SECONDS=15`、`AI_RUN_RECOVERY_INTERVAL_SECONDS=10`。租约至少覆盖三个心跳周期；心跳和扫描间隔必须为正值。修改时需显式传入后端容器环境。数据库正常且无持续锁冲突时，失联记录通常在最后一次成功心跳后约 90～100 秒收口；未领取记录与恢复 claim 也有宽限期。普通待审批/待输入无需持续心跳。

结果未知会进入 failed 并告知未自动重发、手动重试可能再次计费。待确认项、已提交业务和已有结果卡保留；取消中的孤儿任务会完成取消。不要直接批量重置状态或重放旧 prompt。

回滚同样先停止所有新版本执行进程；旧版本运行时不再提供上述恢复与 fence 保证。不要让新版本进程在租约表被降级删除后继续运行。

真实锁验证需要专用 MySQL 测试库（库名以 `_test` 结尾）：

```bash
cd backend
# CULINA_TEST_MYSQL_URL 通过受控环境注入，不写入仓库。
.venv/bin/python -m pytest -q tests/ai_infra/test_run_execution_mysql.py tests/ai_infra/test_human_input_resume_mysql_concurrency.py
```

这些测试不调用真实模型。内存 SQLite 测试不能证明 InnoDB 锁、跨实例时钟或真实并发行为；共享单连接的 SQLite fixture 不启动后台心跳，以免提交其他 Session 的事务。

## Provider 上游实时流式版本

本项不增加数据库迁移；更新后端依赖并重启后端。`httpcore==1.0.9` 是原 httpx 底层依赖的显式版本约束，流式出口代理通过其公开 NetworkBackend 保留 CONNECT 后的目标域名证书验证。升级 httpcore 时需同时跑 `test_provider_stream_tls.py`。

- 配置 `FAMILY_MODEL_EGRESS_PROXY_URL` 时，代理必须支持指向**已授权 IP:port** 的 CONNECT（HTTPS 目标）和 absolute-form 请求（HTTP 目标）；不能依赖目标域名重新做 DNS。原始域名仍用于 Host/SNI 和证书校验。如果代理 ACL 只接受域名 CONNECT，发布前需调整受控出口规则，不得通过关闭证书校验或恢复未固定 DNS 绕过。
- 上游需支持 identity 编码和标准 SSE 结束标记；非合规压缩响应、超限、截断或非法 SSE 会失败关闭，不自动重发。计费记录保持 uncertain，正常结束且缺少 usage 才沿用 estimated 结算。
- 沿用现有连接/读取超时配置。响应头返回前的取消仍受连接/请求超时约束；进入响应体后，取消轮询在调用线程运行，空闲读取也能主动中断。浏览器断线仍不取消持久 Run。
- 本地回归覆盖直连、HTTP 出口代理和 HTTPS 出口代理的真实 socket/TLS 行为，不能代替实际部署代理/CDN 是否额外缓冲的验收。发布后可用无副作用短提示词检查首字到达时间；未知结果不要自动重试探测。
