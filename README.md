# 智能实验室预约系统

面向实验室与设备预约的 Python 全栈项目，将资源查询、预约、审核与 AI 知识问答结合，重点处理重复请求、并发时段冲突和响应中断后的重试。

## 主要功能

- **预约业务**：实验室与设备查询、预约申请、取消、管理员审核和过期待处理预约扫描。
- **认证与权限**：JWT 登录，普通用户与管理员角色控制。
- **Agent**：LangGraph 模型与工具循环，封装知识检索、实验室查询、设备查询、预约及日期获取等 5 个工具。
- **RAG**：Markdown 标题分块、BGE 向量化、Chroma 检索，内容指纹和版本化集合更新。
- **一致性**：用户与请求 ID 唯一约束、参数指纹、资源行锁与事务，重试复用预约结果。
- **交互与测试**：Vue 3、SSE 文本及工具状态展示；覆盖重复请求、冲突、事务回滚、响应中断和索引失败的测试代码。

## 技术栈

Python、FastAPI、Pydantic、SQLAlchemy、MySQL、JWT、LangChain、LangGraph、BGE、Chroma、Vue 3、Element Plus、SSE、unittest。

## 目录

```text
backend/app/         API、模型、权限、业务服务与 Agent
backend/data/kb/     Markdown 演示知识库
backend/tests/       预约一致性与知识库测试
backend/.env.example 配置模板
frontend/            Vue 3 页面与 API 联调
```

## 本地运行

准备 MySQL，创建空数据库及专用用户，并授予该数据库的必要权限。例如先创建数据库：

```sql
CREATE DATABASE lab_agent CHARACTER SET utf8mb4;
```

后端（Python 3.12 或兼容环境）：

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

编辑 `.env`：填入自己的 MySQL 用户、密码和数据库名，生成随机 `JWT_SECRET_KEY`，配置可用的 OpenAI 兼容模型接口。真实模型调用可能产生所选供应商费用。BGE 模型首次使用需要下载，下载失败会影响知识检索。

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

后端启动时自动建表，接口文档位于 `http://127.0.0.1:8000/docs`。前端另开终端：

```powershell
cd frontend
npm ci
npm run dev
```

Vite 默认将 `/api` 与 `/uploads` 代理到本机 8000 端口。注册用户后可使用普通用户功能；管理员权限由受信任的维护者设置，仓库不提供真实管理员账号或密码。

## 测试

后端环境配置完成后：

```powershell
cd backend
.\.venv\Scripts\python.exe -m pip install httpx
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

默认测试包含 SQLite 与模拟模型验证，不能据此推断真实 MySQL 并发结果。真实 MySQL 并发测试需显式设置 `LAB_AGENT_TEST_MYSQL=1`，并使用允许创建、删除临时测试数据库的专用本地测试账号；不要连接生产库运行。

## 配置与数据

仓库不包含 `.env`、用户上传文件、真实业务数据库、向量索引、模型权重和本地虚拟环境。知识库仅保留 Markdown 样例。预约前确认通过提示词引导，不代表已实现独立的服务端确认状态机。

## 分享说明

本仓库用于源码展示与本地运行。GitHub 链接可用于简历分享；在线演示需要另外部署后端、数据库与模型服务。
