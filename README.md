# OpenClaw HR Ops Dashboard Demo

这是一个招聘运营自动化看板 Demo。仓库本身只放业务看板、后端调度、Demo 数据和 Agent workspace，不直接包含 OpenClaw 主工程。

## 项目关系

```text
marivis-web-demo
  ├─ frontend/                 React + Vite 看板
  ├─ backend/                  FastAPI API 和 Agent 调度
  ├─ data/openclaw/            Demo 输入数据和运行输出目录
  └─ workspace/agents/         本 Demo 的 OpenClaw Agent 定义和 skills

openclaw
  └─ /Users/alex/openclaw      外部 OpenClaw 主工程，由本 Demo 调用
```

本仓库不会上传 `/Users/alex/openclaw`。OpenClaw 需要单独 clone/安装，并通过 `.env` 告诉 Demo 它在哪里。

## Skills 放在哪里

本 Demo 的 skills 已经放在本仓库的 Agent workspace 里面：

```text
workspace/agents/data-agent/skills/recruitment-pipeline-def/SKILL.md
workspace/agents/validation-agent/skills/data-validation-skill/SKILL.md
workspace/agents/action-agent/skills/email-notification-skill/SKILL.md
```

这些 skills 和对应的 Agent prompt 一起提交：

```text
workspace/agents/data-agent/AGENTS.md
workspace/agents/validation-agent/AGENTS.md
workspace/agents/action-agent/AGENTS.md
```

后端读取 Agent 定义的位置是：

```text
workspace/agents/
```

也就是说，别人拿到这个仓库后，不需要把 skills 放进 `/Users/alex/openclaw` 里面；保持在本仓库的 `workspace/agents/**/skills/` 即可。后端会把任务发给 OpenClaw CLI/Gateway，Agent 执行时按这个 workspace 的定义处理。

## 环境文件

本地使用 `.env`，仓库上传 `.env.example`。

```bash
cd /Users/alex/.codex/marivis-web-demo
cp .env.example .env
```

当前本机 Demo 的 `.env` 示例：

```env
MARIVIS_HOST=127.0.0.1
MARIVIS_PORT=9000
VITE_BACKEND_URL=http://127.0.0.1:9000

OPENCLAW_ROOT=/Users/alex/openclaw
OPENCLAW_CLI=/Users/alex/openclaw/node_modules/.bin/openclaw
OPENCLAW_STATE_DIR=/Users/alex/openclaw/.local-state
OPENCLAW_CONFIG_PATH=/Users/alex/openclaw/.local-state/openclaw.json
OPENCLAW_HOME=/Users/alex/openclaw/.local-home
OPENCLAW_GATEWAY_URL=http://127.0.0.1:18789

TENCENT_DOC_FILE_ID=DZGZnaVhETkhyc3NT
OPENCLAW_GATEWAY_TOKEN=
```

说明：

- `.env` 是本地文件，不提交。
- `.env.example` 会提交，用来说明需要哪些变量。
- `OPENCLAW_GATEWAY_TOKEN` 通常不用写在本仓库 `.env`，后端会优先从 `/Users/alex/openclaw/.env` 读取。
- 腾讯文档 API 的真实 token 不在本仓库维护，通常在本机 `mcporter` 配置里。

## 安装依赖

后端使用 `uv`：

```bash
cd /Users/alex/.codex/marivis-web-demo
UV_CACHE_DIR=.uv-cache uv sync
```

前端使用 npm：

```bash
cd /Users/alex/.codex/marivis-web-demo/frontend
npm install
```

OpenClaw 主工程单独安装：

```bash
cd /Users/alex/openclaw
npm install
```

如果 OpenClaw 使用 pnpm，则按 OpenClaw 自己的 README 执行对应安装命令。

## 启动顺序

建议开 3 个终端。

### 终端 A：启动看板后端

```bash
cd /Users/alex/.codex/marivis-web-demo
UV_CACHE_DIR=.uv-cache uv run uvicorn backend.app.main:app --host 127.0.0.1 --port 9000
```

访问：

```text
http://127.0.0.1:9000
```

### 终端 B：启动 OpenClaw Gateway

```bash
cd /Users/alex/openclaw

env \
  OPENCLAW_STATE_DIR=/Users/alex/openclaw/.local-state \
  OPENCLAW_CONFIG_PATH=/Users/alex/openclaw/.local-state/openclaw.json \
  OPENCLAW_HOME=/Users/alex/openclaw/.local-home \
  OPENCLAW_GATEWAY_TOKEN=$(grep '^OPENCLAW_GATEWAY_TOKEN=' /Users/alex/openclaw/.env | cut -d= -f2-) \
  node openclaw.mjs gateway run --port 18789 --verbose
```

### 终端 C：前端开发服务，可选

如果只看集成后的页面，可以不启动这个，直接访问后端 `http://127.0.0.1:9000`。

如果要改前端并热更新：

```bash
cd /Users/alex/.codex/marivis-web-demo/frontend
npm run dev
```

访问：

```text
http://127.0.0.1:5173
```

Vite 会按 `.env` 里的 `VITE_BACKEND_URL` 把 `/api` 转发到后端。

### 终端 D：公网 Tunnel，可选

```bash
cloudflared tunnel --url http://127.0.0.1:9000
```

## 前端构建

如果要让 FastAPI 直接托管最新前端静态文件：

```bash
cd /Users/alex/.codex/marivis-web-demo/frontend
npm run build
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
