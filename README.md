# 安心保 Insurance Mall

保险商城 + AI 智能客服（Agent）全栈项目，包含前端商城、后端 Agent 服务与一套基于 Docker Compose 的基础设施（PostgreSQL、Milvus、MinIO、etcd、Attu）。

## 目录结构

```text
.
├── agent-service/     # 后端 AI Agent 服务（FastAPI + LangGraph + LangChain + Milvus）
│   ├── app/           # 应用代码（main.py 为入口）
│   ├── pyproject.toml # 依赖与 uv 配置
│   ├── .env.example   # 环境变量样例（复制为 .env 后填入真实 Key）
│   └── notebooks/     # 学习笔记本（独立私有仓库，见下方说明）
├── frontend/          # 前端商城与客服页面（React + TypeScript + Vite + Ant Design）
│   ├── src/           # 页面与组件
│   └── .env.example   # 前端环境变量样例
└── deploy/            # 部署编排
    ├── docker-compose.yml        # postgres / etcd / minio / milvus / attu
    ├── postgres/init/            # 业务库与 Agent 库初始化 SQL
    └── milvus/user.yaml.example  # Milvus 凭据配置样例（含 DashScope Key，勿提交）
```

## 技术栈

| 层 | 技术 |
| --- | --- |
| 前端 | React 18、TypeScript、Vite、Ant Design、Nginx |
| 后端 | Python 3.14、FastAPI、LangGraph / LangChain、DeepSeek（OpenAI 兼容） |
| 存储 | PostgreSQL 16（业务库 + checkpoint）、Milvus 3（向量库）、MinIO（对象存储） |
| 部署 | Docker Compose |

## 本地启动

### 1. 基础设施

```bash
cd deploy
cp milvus/user.yaml.example milvus/user.yaml   # 填入你的 DashScope API Key
docker compose up -d
```

### 2. 后端 Agent 服务

```bash
cd agent-service
cp .env.example .env                            # 填入 DEEPSEEK_API_KEY
uv sync
uv run uvicorn app.main:app --reload --port 8001
```

### 3. 前端

```bash
cd frontend
cp .env.example .env.local                      # 按需覆盖后端地址
npm install
npm run dev
```

访问 <http://localhost:5173>。

## 密钥与本地文件约定

以下文件包含真实凭据或本地产物，**均已通过 `.gitignore` 排除**，仓库中只保留 `.example` 模板：

- `agent-service/.env` — DeepSeek API Key、数据库密码等
- `deploy/milvus/user.yaml` — DashScope API Key
- `agent-service/.venv/`、`frontend/node_modules/`、`frontend/dist/` — 依赖与构建产物

首次克隆后按上文 `cp` 命令生成即可。

## 学习笔记本（独立私有仓库）

`agent-service/notebooks/` 存放 day03–day10 的 LangChain / LangGraph / RAG / MCP 学习笔记本，
**不包含在本仓库中**，而是维护在独立的私有仓库：

<https://github.com/dym123456xdf/insurance-notebooks>

克隆后如需使用笔记本，在本仓库根目录执行：

```bash
git clone https://github.com/dym123456xdf/insurance-notebooks.git agent-service/notebooks
```

该目录已在 `.gitignore` 中排除，因此主仓库的 `git status` 不会追踪它。
