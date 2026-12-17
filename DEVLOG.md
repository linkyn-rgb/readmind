# 开发日志

按施工顺序记录每个模块的收尾状态。设计文档负责「要做成什么样」，这里只记「已经做到哪」。最新在上。

## 2026-12-16 · 多轮聊天 / 推荐书卡

- 新增 `POST /ai/chat`：当前页面最近 6 轮消息，第一趟 LLM 同时做 `chat / recommend / clarify / off_topic` 路由和找书词提取；只有 `recommend` 继续走现有候选、双路召回、RRF 和推荐生成。
- 新增 `AIChatMessage / AIChatRequest / AIChatOut` Schema；聊天与推荐共用每日 20 次额度，`off_topic` 只回一句并拉回阅读。
- 前端 AI 弹窗改为多轮对话：`aiHistory` 只在当前页面内存保留；聊天回复渲染为气泡，推荐返回带封面、书名、理由的书卡。
- 书卡点击打开现有抽屉，并同步 `preview.html?book=ID`；刷新/分享按参数自动打开对应书。
- 修复 AI 发送按钮把 `PointerEvent` 当消息发送的问题；AI 搜索面板的发送按钮和回车也接到全屏聊天。
- 测试：外部回归 60 passed；真实联调 `你好` → `chat`，`推荐一本轻松的书` → `recommend` 返回 5 本并渲染 5 张书卡，点击后抽屉和 URL 都正确。
- 调试：`off_topic` 固定由服务端回复；多轮请求带 `seen_book_ids` 排除已推荐书；未登录打开 `?book=ID` 时通过 sessionStorage 保留目标书，登录后自动打开。
- 推荐理由：Prompt 要求完整短句、≤30 字、少复述标签；代码按句末标点截断，没有完整理由的书不收录，不再用 RRF 补满 5 本。真实测试正常路径不再出现空理由/半句话，但排名超时兜底仍无理由，留作下一步。
- 排序上下文：去掉候选的全部章节标题，排序候选从 20 降到 12；先保持 30 秒超时，用 10 次真实聊天验证。结果 7/10 成功且理由完整，3/10 仍是排序读超时 → RRF 兜底（全 5 本无理由），超时未消除。
- 去人机化：聊天系统提示改为“像朋友、简短、不用客服腔”，推荐理由要求口语化、少用“本书/必读/神作”，并禁止 reply 主动列书卡之外的具体书名。
- 超时提到 45 秒后，同组 10 次真实聊天全部成功、理由完整，耗时约 35.6—57.1 秒；但额外 2 次抽查仍有 1 次排序读超时，45 秒只是降低概率，不是彻底消除。
- 提速：`chat_json` 默认 `enable_thinking=false`，并复用 `httpx.Client` 连接；同组 10 次真实聊天降到 6.6—13.0 秒、0 次 fallback、0 个空理由。3 个查询被路由成 clarify，用户已接受这个行为。

## 2026-12-17 · AI 响应提速

- 优化：`chat_json` 默认关闭思考模式（`enable_thinking=false`），去掉 qwen3.7-plus 默认产生的 reasoning tokens；`app/core/ai.py` 改为复用 `httpx.Client` 连接，避免每次模型调用重新握手。45 秒超时保留。
- 结果：同一组 10 次真实聊天从 35.6—57.1 秒降到 6.6—13.0 秒；10/10 成功、0 次 fallback、0 个空理由、返回 1—5 本；其中 3 个查询从推荐变成 clarify，用户确认接受。
- 测试：后端回归 62 passed；`enable_thinking` 默认值新增回归测试。
- P2 收尾：AI 候选池和画像兜底排除半本书；无 Key / 路由失败不再用关键词硬推书；聊天历史校验用户/助手交替，并给助手回复加 HMAC 签名（改写返回 422）；补聊天历史和失败路径测试；聊天弹层补 dialog/log/aria-label，首页 AI 入口可键盘操作。后端回归 70 passed，真实多轮“你好 → 推荐一本轻松的书”及篡改历史 422 验证通过。
- 路由 Prompt 已和早期实验版不同（多了历史、口吻和安全约束），实验 87.5% 只作方向；当前以真实 10 次 + 多轮/篡改/失败路径样本作为线上验收。

## 2026-12-15 · 第 10/11 步收尾：AI 荐书 / 月度统计 / 书架排序 / 资料接口

- 新增 `POST /ai/recommend`：LLM 提词/意图 → 关键词 + 语义双路召回 → RRF → 候选池 → LLM 排序 + 理由；固定编排，不做自由 Agent loop。
- 新增 `book_embeddings`（向量存 JSON）+ `scripts/build_embeddings.py`：按 source_hash 跳过、批量 ≤10、无 Key 时明确退出。
- 新增 `app/core/ai.py`：百炼 chat / embedding 最小客户端，Key 默认空；无 Key、提词失败、语义失败、排序失败、额度超限都有降级/日志，接口不返回 500。
- 新增 `GET /user/stats/monthly`：按本地 naive 时间按天聚合，没读的日子补 0；`GET /user/books` 按四个区的口径分别排序。
- 新增 `GET/PUT /user/profile`、`PUT /user/preferences`、`POST /user/avatar`：资料白名单更新、偏好开关、头像类型/大小校验与服务端文件名。
- 补齐横切缺口：图书详情 `rating`、`cover/author_bio`；半本书禁止借阅/加入书架；不存在的书章节目录 404；移出书架改软删；借书/续借/还书/开始试读加行锁。
- 移除公开 `POST /books/`：演示产品不开放 HTTP 写入，图书数据用 `scripts/` 本地导入迭代。
- 数据库：移除 `main.py` 的 `create_all`，接入 Alembic；初始迁移含 14 张业务表，现有库已 `stamp head`，`alembic check` 无差异。
- 前端：`main.py` 挂 `/static`，根路径跳登录；登录/注册、图书、搜索、分类、书架、借阅、阅读器、AI、资料、统计全部接真实接口；移除“新增图书”入口。
- 前端补充接口：图书 `chapter_count`；书架 `include_trials=true` + `in_shelf`；`GET /user/reading-logs`。
- 日志：`api.js` 收集 `console.*`、`window.error`、`unhandledrejection` 和 API 失败，批量 `POST /logs`；客户端写 `logs/client.log`，服务端写 `logs/server.log`，敏感字段脱敏，5MB 轮转；`/logs` 加每 IP 每分钟 600 条限流。
- 测试：外部回归套件 57 passed / 0 xfailed；jsdom 页面冒烟覆盖登录、40 本馆藏、书架、借阅、分类、统计、阅读器、AI 兜底和多轮聊天。
- 真实 Key 联调：40 本书向量已生成；`/ai/recommend` 真实调用返回 5 本，耗时约 30 秒；`AI_TIMEOUT_SECONDS` 默认从 3 秒调到 30 秒。
- 未做/待验收：真实 MySQL 并发压测、AI 耗时优化。

## 2026-12-13 · 第 3、5、6 步：分类与来源 / 书架 / 借阅并入

- 距上次并入隔了三周：这段时间主要在打磨**书架和借阅的状态分流与增删改查**。书架一行身兼三职（在不在书架 / 试读凭证 / 阅读进度），借阅要按 `due_at`、`returned_at` 现算「借阅中 / 逾期 / 已还」，续借上限 3 次、逾期 12 小时内仍可续、还书要回写书架——状态判断和增删改查互相牵制，改到能跑通才一起并入。
- 分类与来源：`GET /categories`（自关联树）、`GET /sources`
- 书架：`GET /user/books`（四区过滤）、`POST /user/books/{id}`、`DELETE /user/books/{id}`
- 借阅：`GET /borrows/`、`POST /borrows/`（同一事务里加进书架）、`POST /borrows/{id}/renew`、`POST /borrows/{id}/return`
- 图书补齐：出参嵌 categories / sources / tags，列表支持 `category_id` / `source_id` 筛选，详情补 `rating`，列表与详情补派生 `status`；`/books/ranking` 接上 Redis 借阅榜
- 顺带并入 `core/redis.py` 的口味档案接口（`taste_tags`，7 天 TTL）：借书、还书后清缓存，给后面的 AI 推荐用
- 暂未并入：标签接口、正文（章节）、评价、搜索热词与 AI 推荐、统计

## 2026-12-02 · 数据层：12 张表的模型并入

- 新增 7 个模型：`Category`（自关联树）、`Sources`、`Tags`、`Shelf`（`user_book` / `Readinglogs`）、`BorrowRecord`、`Chapter`、`Review`
- `Book` / `User` 补齐全套关系：多对多 `categories` / `sources` / `tags`，一对多 `shelves` / `readinglogs` / `borrow_records` / `chapters` / `reviews`
- 三张中间表：`book_categories`、`book_sources`、`book_tags`
- `models/__init__.py` 全量导出，`Base.metadata` 可建全部 12 张表
- 本笔只并模型；Schemas 与各模块路由随后并入，仓库当前仍只能跑认证 + 图书

## 2026-11-26 · 认证模块收尾

- 注册账号唯一性做了两道：预查给友好提示，并发下由唯一索引兜底（`IntegrityError` → 400）
- 登出补降级：写黑名单失败记 warning、fail-open 放行，与鉴权处口径一致
- 登出保持幂等：`oauth2_scheme` 只验签、不查黑名单
- 验收：重名 400 / 登出后旧 token 401 / 重复登出 200 / Redis 停机时登出 200

## 2026-11-19 · 图书（部分并入）

- `books` 表 + 五个接口：列表、搜索、详情、新增、榜单占位
- 校验：入参开 `extra="forbid"`，书名作者 `min_length=1`；分页响应用 `{items, total}`
- 不含依赖其他表的部分：分类 / 来源筛选（第 3 步）、`status`（第 6 步）、`rating`（第 8 步），随对应模块补回
- 实测：列表 / 详情 / 404 / 搜索 / 新增

## 2026-11-19 · 用户认证（初次并入）

- `users` 表：`account` 唯一且作为登录账号，`password` 只存 bcrypt 哈希
- 注册 / 登录 / 登出三接口；`security.py` 负责签发校验，`dep.py` 负责验签 → 查黑名单 → 查库
- 连接串改从环境变量 / `.env` 读取，仓库附 `.env.example`
