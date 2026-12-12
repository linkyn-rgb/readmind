# ReadMind

基于 **FastAPI** 的图书阅读平台后端。

AI 推荐是主线之一：模型只负责把用户的话翻译成库里的标签和分类，挑书始终由自己的数据完成——不给大模型套壳。

> 仓库按施工顺序**逐步并入**，不是完整工程。当前包含认证、图书、分类与来源、书架、借阅，以及全部 12 张表的数据层；正文、评价、推荐、统计随后并入。

## 技术栈

FastAPI + Uvicorn · SQLAlchemy 2.0 + MySQL（PyMySQL）· Pydantic v2 · JWT（PyJWT）+ bcrypt · Redis

## 当前进度

| 步骤 | 模块 | 状态 |
| --- | --- | --- |
| 1 | 认证：注册 / 登录 / 登出 | ✅ 已并入 |
| 2 | 图书：列表 / 搜索 / 详情 / 新增 / 借阅榜 | ✅ 已并入 |
| 2–8 | 数据层：12 张表与关联 | ✅ 已并入 |
| 3 | 分类 / 来源 | ✅ 已并入 |
| 5 | 书架：查 / 加 / 删、四区过滤 | ✅ 已并入 |
| 6 | 借阅：借出 / 续借 / 归还 | ✅ 已并入 |
| 4 / 7–9 | 标签接口 / 正文 / 评价 | ⬜ 待并入 |
| 10–11 | 推荐 / 统计 | ⬜ 待开始 |

## 已实现接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/auth/register` | 注册，返回新用户信息；账号重复 → 400 |
| POST | `/auth/login` | 登录，返回 JWT（`access_token` + `token_type`） |
| POST | `/auth/logout` | 登出，把该 token 的 `jti` 写入 Redis 黑名单；幂等 |
| GET | `/books/` | 图书列表：分页，支持 `category_id` / `source_id` 筛选 |
| GET | `/books/search?q=` | 按书名或作者模糊搜索 |
| GET | `/books/{id}` | 图书详情：含题材 / 来源 / 标签、派生借阅状态、平均评分 |
| POST | `/books/` | 新增图书：`title` / `author` 必填，可传 `category_ids` / `source_ids` |
| GET | `/books/ranking` | 借阅榜：Redis 计数取前 N（第 9 步 9.4） |
| GET | `/categories` | 分类树（自关联，节点自带 `children`） |
| GET | `/sources` | 来源列表 |
| GET | `/user/books` | 我的书架，`?section=wish/reading/finished/paused` 过滤 |
| POST | `/user/books/{id}` | 加入书架 |
| DELETE | `/user/books/{id}` | 移出书架 |
| GET | `/borrows/` | 我的借阅流水：进行中在前，已归还在后 |
| POST | `/borrows/` | 借书：`book_id` + `days`（3 / 7 / 14 / 30），同一事务里加进书架 |
| POST | `/borrows/{id}/renew` | 续借 |
| POST | `/borrows/{id}/return` | 还书 |

## 本地运行

```bash
# 1. 建库
mysql -uroot -p -e "CREATE DATABASE library_stream DEFAULT CHARSET utf8mb4;"

# 2. 安装依赖
pip install -r requirements.txt

# 3. 配置：复制 app/.env.example 为 app/.env，填数据库密码和 SECRET_KEY
#    环境变量优先级高于 .env 文件

# 4. 启动
uvicorn main:app --reload
```

启动后打开 <http://127.0.0.1:8000/docs>，右上角 Authorize 可直接走 OAuth2 密码流登录。

> 登出依赖 Redis；本地没起 Redis 时只有登出会失败，注册与登录不受影响。

## 几条原则

- **认证 / 授权 / 数据隔离三分**：401 是「没身份」，403 是「有身份没资格」，404 是「不是你的，我不告诉你它存在」。
- **密码只存 bcrypt 哈希**；bcrypt 上限 72 字节，超出显式报错而不是静默截断。
- **`user_id` 永远从 token 里取**，不接受客户端传入。
- **JWT 带 `jti`**：登出时把编号写进黑名单，TTL 等于该 token 的剩余有效期。
- **Redis 降级统一 fail-open**：查黑名单失败放行，写黑名单失败登出照常成功。

## 目录

```
main.py                 入口：创建应用、挂载路由、建表
app/
  database.py           引擎 / Session / 基类 / get_db 依赖
  core/                 配置、bcrypt + JWT、鉴权依赖、Redis 连接池
  models/               12 张表的 ORM 模型与中间表
  routers/              auth（认证）、book（图书）、category（分类与来源）、
                        user（书架）、borrows（借阅）
  Schemas/              register、book、categoryout / sources、shelf、borrow_record
```

## 说明

`models/__init__.py` 是全量导出：不 import 的模型不会进 `Base.metadata`，建表时会漏表。

图书出参已补齐题材 / 来源 / 标签嵌套、派生 `status` 与 `rating`，列表支持分类 / 来源筛选。

书架和借阅的「状态」都不建表存：书架四区（想读 / 在读 / 已读完 / 暂停）按阅读进度和借阅情况现算，借阅的借阅中 / 逾期 / 已还按 `due_at`、`returned_at` 现算——表上只存数字，状态永远从数据推出来。
