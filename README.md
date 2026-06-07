# OpenClaw HR Ops Dashboard Demo

这是一个招聘运营自动化看板 Demo。仓库只包含业务看板、后端调度、Demo 数据和本 Demo 使用的 Agent workspace；OpenClaw 主工程作为外部依赖单独配置。

## 项目关系

```text
marivis-web-demo
  ├─ frontend/                 React + Vite 看板
  ├─ backend/                  FastAPI API 和 Agent 调度
  ├─ data/openclaw/            Demo 输入数据和运行输出目录
  └─ workspace/agents/         本 Demo 的 OpenClaw Agent 定义和 skills

openclaw
  └─ external checkout         外部 OpenClaw 主工程，由本 Demo 调用
```

本仓库不需要包含 OpenClaw 主工程。使用者需要自己准备一个 OpenClaw checkout，然后在 `.env` 里配置它的路径。

## Skills 放在哪里

本 Demo 的 skills 放在本仓库的 Agent workspace 里：

```text
workspace/agents/data-agent/skills/recruitment-pipeline-def/SKILL.md
workspace/agents/validation-agent/skills/data-validation-skill/SKILL.md
workspace/agents/action-agent/skills/email-notification-skill/SKILL.md
```

Agent prompt 放在：

```text
workspace/agents/data-agent/AGENTS.md
workspace/agents/validation-agent/AGENTS.md
workspace/agents/action-agent/AGENTS.md
```

使用者不需要把这些 skills 复制到 OpenClaw 主工程里；保持在本仓库 `workspace/agents/**/skills/` 即可。后端会读取本仓库的 `workspace/agents/`，再通过 OpenClaw CLI/Gateway 调用对应 Agent。

## 环境变量

复制模板：

```bash
cp .env.example .env
```

需要配置的变量：

```env
# Dashboard backend
MARIVIS_HOST=127.0.0.1
MARIVIS_PORT=9000

# Frontend dev server proxy
VITE_BACKEND_URL=http://127.0.0.1:9000

# External OpenClaw checkout
OPENCLAW_ROOT=/path/to/openclaw
OPENCLAW_CLI=/path/to/openclaw/node_modules/.bin/openclaw
OPENCLAW_STATE_DIR=/path/to/openclaw/.local-state
OPENCLAW_CONFIG_PATH=/path/to/openclaw/.local-state/openclaw.json
OPENCLAW_HOME=/path/to/openclaw/.local-home
OPENCLAW_GATEWAY_URL=http://127.0.0.1:18789

# Tencent Docs JSON source
TENCENT_DOC_FILE_ID=your_tencent_doc_file_id

# Optional. Usually read from the OpenClaw checkout's own .env.
OPENCLAW_GATEWAY_TOKEN=
```

## 安装依赖

后端使用 `uv`，依赖包在 `pyproject.toml` 中维护：`fastapi`、`uvicorn[standard]`。

```bash
UV_CACHE_DIR=.uv-cache uv sync
```

一行可直接粘贴的后端安装 + 启动命令：

```bash
UV_CACHE_DIR=.uv-cache uv sync && UV_CACHE_DIR=.uv-cache uv run uvicorn backend.app.main:app --host 127.0.0.1 --port 9000
```

前端使用 npm：

```bash
cd frontend
npm install
cd ..
```

OpenClaw 主工程请按 OpenClaw 自己的 README 安装依赖。只要 `.env` 里的 `OPENCLAW_ROOT` 和 `OPENCLAW_CLI` 指向正确即可。

## 启动顺序

建议开 3 个终端。

### 终端 A：启动看板后端

```bash
UV_CACHE_DIR=.uv-cache uv run uvicorn backend.app.main:app --host 127.0.0.1 --port 9000
```

访问：

```text
http://127.0.0.1:9000
```

### 终端 B：启动 OpenClaw Gateway

进入你的 OpenClaw 主工程目录，然后启动 Gateway：

```bash
env \
  OPENCLAW_STATE_DIR=/path/to/openclaw/.local-state \
  OPENCLAW_CONFIG_PATH=/path/to/openclaw/.local-state/openclaw.json \
  OPENCLAW_HOME=/path/to/openclaw/.local-home \
  OPENCLAW_GATEWAY_TOKEN=your_gateway_token \
  node openclaw.mjs gateway run --port 18789 --verbose
```

如果 OpenClaw 主工程已经有自己的 `.env`，也可以从那里读取 token：

```bash
env \
  OPENCLAW_STATE_DIR=/path/to/openclaw/.local-state \
  OPENCLAW_CONFIG_PATH=/path/to/openclaw/.local-state/openclaw.json \
  OPENCLAW_HOME=/path/to/openclaw/.local-home \
  OPENCLAW_GATEWAY_TOKEN=$(grep '^OPENCLAW_GATEWAY_TOKEN=' /path/to/openclaw/.env | cut -d= -f2-) \
  node openclaw.mjs gateway run --port 18789 --verbose
```

### 终端 C：前端开发服务，可选

如果只看集成后的页面，可以不启动这个，直接访问后端 `http://127.0.0.1:9000`。

如果要改前端并热更新：

```bash
cd frontend
npm run dev
```

访问：

```text
http://127.0.0.1:5173
```

Vite 会按 `.env` 里的 `VITE_BACKEND_URL` 把 `/api` 转发到后端。

### 公网 Tunnel，可选

```bash
cloudflared tunnel --url http://127.0.0.1:9000
```

## 前端构建

如果要让 FastAPI 直接托管最新前端静态文件：

```bash
cd frontend
npm run build
cd ..
```

构建产物在：

```text
frontend/dist/
```

`frontend/dist/` 是构建产物，默认不提交。

## Demo 按钮含义

- 动画演示 Demo：只展示模拟数据如何推进，不调用真实 Agent。
- 调用 Agent 流程：验证本地 OpenClaw Gateway 和 Agent 调用是否可用。
- 在线文档 Agent 流程：先通过腾讯文档 API 下载 JSON，再走完整 Agent 链路。
- 失败案例演示：验证多 Agent 框架里的 Validation Agent 是否能发现并推动修复错误数据。

## 关键 API

- `GET /api/openclaw/state`：读取当前看板状态。
- `GET /api/simulate/status`：读取模拟流水线状态。
- `POST /api/simulate/step`：推进动画 Demo。
- `POST /api/simulate/reset`：重置 Demo。
- `POST /api/simulate/fast-forward`：快进到月底。
- `POST /api/simulate/goto`：跳转到指定模拟时间。
- `POST /api/simulate/agent-flow`：调用正常 Agent 链路。
- `POST /api/simulate/tencent-doc-agent-flow`：调用在线腾讯文档 Agent 链路。
- `POST /api/simulate/validation-failure-demo`：调用失败案例 Agent 链路。
- `GET /api/agents/status`：读取 Agent 定义状态。

## Git 提交范围

应该提交：

```text
backend/
frontend/src/
frontend/index.html
frontend/package.json
frontend/package-lock.json
frontend/tsconfig*.json
frontend/vite.config.ts
workspace/agents/**/AGENTS.md
workspace/agents/**/skills/**/SKILL.md
data/openclaw/local_source/recruitment_event_stream.json
data/openclaw/validation_failure/validation_failure_cases.json
pyproject.toml
uv.lock
.env.example
.gitignore
README.md
```

不提交：

```text
.env
.venv/
.uv-cache/
frontend/node_modules/
frontend/dist/
data/openclaw/runtime/
data/openclaw/output/
data/openclaw/online_source/
data/openclaw/email_logs/
workspace/agents/**/.openclaw/
workspace/agents/**/runtime/
```
