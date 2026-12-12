# 开发日志

按施工顺序记录每个模块的收尾状态。设计文档负责「要做成什么样」，这里只记「已经做到哪」。最新在上。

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
