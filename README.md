# ReadMind

基于 **FastAPI** 的图书发现与推荐平台，前端静态页已接入真实接口。

AI 推荐的主线是“模型做语义理解与权衡，检索/评分仍由自己的数据完成”：
LLM 负责提词、判断检索意图、排序和写一句推荐理由；关键词路、语义路、RRF 融合、候选池过滤和评分都在本地代码里。

## 技术栈

FastAPI + Uvicorn · SQLAlchemy 2.0 + MySQL（PyMySQL）· Alembic · Pydantic v2 · JWT（PyJWT）+ bcrypt · Redis · 阿里云百炼（qwen3.7-plus / text-embedding-v4，API Key 可选）· 原生 HTML/CSS/JS 前端

## 当前进度

| 模块 | 状态 |
| --- | --- |
| 认证：注册 / 登录 / 登出（JWT + Redis 黑名单） | ✅ |
| 图书：列表 / 搜索 / 详情 / 借阅榜 | ✅（不开放 HTTP 写入，数据用 scripts 导入） |
| 分类 / 来源 / 标签（标签只跟图书出参） | ✅ |
| 书架：四区过滤 / 加 / 软删除 / 分区排序 | ✅ |
| 借阅：借出 / 续借 / 归还 / Redis 借阅榜 / 行锁 | ✅ |
| 正文：目录 / 单章 / 试读 / 进度 / 阅读时长 | ✅ |
| 评价：写入 / 列表 / 50% 难度门槛 / 唯一约束 | ✅ |
| 规则推荐：热门 / 个性化 / 口味缓存 | ✅ |
| AI 荐书：提词 → 双路召回 → RRF → 候选池 → 排序 + 理由 | ✅（无 Key 自动走画像池兜底） |
| 统计：KPI 五项 + 五维图 + 月度按天统计 | ✅ |
| 用户资料 / 偏好 / 头像 | ✅ |
| 前端：登录/注册、图书、搜索、分类、书架、借阅、阅读器、AI、资料、统计 | ✅ 已接真实接口 |

数据层共 **14 张表**：原有 13 张（含 3 张多对多中间表）+ `book_embeddings` 向量表。

## 本地运行

```bash
# 1. 建库
mysql -uroot -p -e "CREATE DATABASE library_stream DEFAULT CHARSET utf8mb4;"

# 2. 安装依赖
pip install -r requirements.txt

# 3. 配置
# 在项目根目录放 .env（当前代码按运行目录读取 .env），字段可参考 app/.env.example
# 数据库、JWT、Redis 必填项见 .env.example；DASHSCOPE_API_KEY 可以先留空

# 4. 建表 / 迁移
alembic upgrade head
# 已有旧库但没有 alembic_version 时，首次只需标记一次：
# alembic stamp head

# 5. 启动
uvicorn main:app --reload
```

启动后：

- 前端：<http://127.0.0.1:8000/>（会跳到 `/static/login.html`）
- Swagger：<http://127.0.0.1:8000/docs>

> 没有 Redis 时：注册 / 登录 / 图书等大部分接口可用；登出、热搜、借阅榜、喜好缓存会走降级，部分推荐接口会慢几秒。
> 没有 `DASHSCOPE_API_KEY` 时：`POST /ai/recommend` 直接走画像池规则排序，不调用外部 API。

## 前端

- `login.html`：登录 + 注册（账号、密码、昵称、手机、邮箱）。
- `preview.html`：登录后的主应用，包含首页、分类、书架、借阅、阅读器、资料和统计。
- 接口统一走 `static/api.js`；页面同源加载，不需要 CORS。
- JWT 存在 `localStorage`；401 时清 token 并回到登录页。
- 首页推荐、分类、搜索、书架、借阅、正文、AI、资料、统计都来自后端接口。
- 顶部「注册」开关在登录页内切换，不单独建注册页。

## 日志

- `POST /logs` 接收前端日志，请求体 `{ "logs": [...] }`，每批最多 50 条。
- 前端 `api.js` 自动收集 `console.log/info/warn/error/debug`、`window.error`、`unhandledrejection` 和 API 请求失败。
- 2 秒批量上报，页面隐藏时用 `sendBeacon` 补发。
- 客户端写入 `logs/client.log`，单个文件超过 5MB 自动轮转为 `client.log.1`；服务端写入 `logs/server.log`。
- 前端和服务端都会脱敏 JWT、password、token、authorization、api_key、secret 等字段。
- 服务端日志同时写 `logs/server.log`：捕获 Uvicorn 启动/访问日志和应用 logger，JSON 行、5MB 轮转。
- `/logs` 已加进程内限流：每 IP 每分钟最多 600 条；多 worker 不共享计数，正式上线建议再放到 Redis/网关层。

## 数据库迁移

`main.py` 不再自动建表，表结构统一由 Alembic 管理。模型改了之后：

```bash
alembic revision --autogenerate -m "描述这次变更"
alembic upgrade head
alembic check
```

Alembic 和 FastAPI 读取同一份 `.env`。`alembic_version` 是迁移记录表，不计入业务表。

## AI 荐书

接口：`POST /ai/recommend`（登录；请求体 `{prompt}`；每人每天 20 次）。

固定编排（不做自由 Agent loop）：

```text
用户一段话
 ├─ AI 第一趟：提词 + 意图（池内词必须来自库里的标签/分类）
 ├─ 关键词路：标签/分类精确匹配；自由词 LIKE 书名/作者
 ├─ 语义路：query 向量与书向量算 cosine → topK
 ├─ RRF 融合 → 候选池（排除借过 / 在架 / 评过）
 └─ AI 第二趟：从候选里选 5 本 + 每条理由 ≤30 字
```

降级口径：

- 提词失败 / 未配置 Key：整条落画像池规则排序（200，`fallback=true`）
- query 向量化或语义路失败：只走关键词路（`degraded=["embedding_failed"]`）
- 最终排序失败：按 RRF 顺序出最多 5 本，理由可缺；日志记录降级
- 限流超限：429 `AI_RATE_LIMITED`；Redis 故障时额度计数 fail-open

### 生成书向量

```bash
.venv\Scripts\python.exe scripts\build_embeddings.py --dry-run
.venv\Scripts\python.exe scripts\build_embeddings.py
```

- 书向量文本 = 书名 + 作者 + 分类名 + 标签名 + 章节标题
- 同一文本 hash + 同一模型：重跑自动跳过
- 改一本书的标签：只重算那一本
- 没有 Key 时脚本会提示并退出，不会破坏已有向量

## 已实现接口（摘要）

- 认证：`POST /auth/register`、`POST /auth/login`、`POST /auth/logout`（历史遗留还挂在 `/user/*`）
- 图书：`GET /books/`、`GET /books/search`、`GET /books/ranking`、`GET /books/{id}`
- 分类 / 来源：`GET /categories`、`GET /sources`
- 书架：`GET /user/books?section=&include_trials=true`、`POST /user/books/{id}`、`DELETE /user/books/{id}`（软删除）
- 借阅：`GET/POST /borrows`、`POST /borrows/{id}/renew`、`POST /borrows/{id}/return`
- 正文：`GET /books/{id}/chapters`、`GET /books/{id}/chapters/{seq}`、`POST /books/{id}/open`、`PUT /books/{id}/progress`、`POST /books/{id}/reading`
- 评价：`POST /reviews`、`GET /books/{id}/reviews`
- 推荐：`GET /search/hot`、`GET /recommend/hot`、`GET /recommend/personal`、`POST /ai/recommend`
- 统计：`GET /user/stats`、`GET /user/stats/monthly`、`GET /user/reading-logs`
- 资料：`GET/PUT /user/profile`、`PUT /user/preferences`、`POST /user/avatar`
- 日志：`POST /logs`（前端控制台输出与异常上报）

## 几条原则

- **认证 / 授权 / 数据隔离三分**：401 是“没身份”，403 是“有身份没资格”，404 是“不是你的，我不告诉你它存在”。
- **密码只存 bcrypt 哈希**；bcrypt 上限 72 字节，超出显式报错而不是静默截断。
- **`user_id` 永远从 token 里取**，不接受客户端传入。
- **JWT 带 `jti`**：登出时把编号写进黑名单，TTL 等于该 token 的剩余有效期。
- **Redis 降级统一 fail-open**：查黑名单失败放行，写黑名单失败登出照常成功。
- **状态现算不落库**：书架四区、借阅状态、书的在架/借出、平均评分都由数据推导。

## 目录

```text
main.py                 入口：创建应用、挂载路由
alembic.ini             Alembic 配置
alembic/                迁移 env 与 versions
app/
  database.py           引擎 / Session / 基类 / get_db 依赖
  core/                 配置、bcrypt + JWT、鉴权依赖、Redis 连接池、AI 客户端
  models/               14 张表的 ORM 模型与中间表
  routers/              auth / book / category / user / borrows / chapters /
                        review / recommend / stats / profile
  Schemas/              各接口出入参
scripts/                种子导入、正文抓取、书向量生成
logs/                   运行时生成的 client.log / server.log（gitignore）
static/                 前端静态页与 api.js
```

## 验证

外部回归套件覆盖认证、图书、书架、借阅、正文状态机、评价、推荐、统计、资料、日志上报与限流、Redis 降级、AI 推荐兜底与模拟链路。当前结果：**48 passed, 0 xfailed**。

前端用 `jsdom` 做了实际页面冒烟：登录、注册切换、40 本馆藏、书架、借阅、分类、统计、阅读器和 AI 兜底都能渲染，控制台无报错。

> 已知未完成 / 待验收：真实数据库上的并发压测、真实 Qwen API 的首次联网验收。图书写入不开放 HTTP 接口，后续数据迭代用 `scripts/` 本地导入。
