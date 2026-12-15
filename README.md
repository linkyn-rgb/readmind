# ReadMind

ReadMind 是一个把“发现下一本书”做成完整阅读体验的全栈项目：你可以搜书、借书、试读、记录进度，也可以直接对 AI 说“最近想读点轻松的”，让它从馆藏里挑一本。

它不是把问题丢给大模型的聊天框。推荐真正发生在系统内部：模型负责理解意图、扩写检索词和最后排序；书是否存在、是否借过、是否在架、分类和标签是什么，全部由本地数据回答。AI 应该理解你，而不是替你编造一本书。

项目按演示规模控制：40 本馆藏，其中 15 本有正文；数据通过 `scripts/` 本地导入，不开放公开写书接口。前端是暖色暗调的个人书架，后端是 FastAPI + MySQL + Redis，AI 用阿里云百炼的 qwen3.7-plus 和 text-embedding-v4。

技术栈：FastAPI · SQLAlchemy 2.0 · MySQL / PyMySQL · Alembic · Pydantic v2 · JWT + bcrypt · Redis · 阿里云百炼 · 原生 HTML/CSS/JS。

## AI 荐书

`POST /ai/recommend` 的目标不是“生成一本书”，而是从现有馆藏里找到最合适的一本。用户只要说一句自然语言，系统会把它拆成几步：

- **理解**：模型把用户的话转成阅读意图和检索词，再映射到库里真实存在的分类和标签；模型不能凭空造词。
- **召回**：关键词路负责标签、分类和书名/作者匹配；语义路把用户的话做 embedding，和书的向量算 cosine；两路用 RRF 融合成候选池。
- **过滤**：借过的、已在书架的、评价过的书不再推荐；候选池里只有当前可借的馆藏书。
- **排序和理由**：模型只从候选池里选最多 5 本，并给每条推荐写一句短理由。理由是解释，不是新的推荐来源。

之所以不直接让模型“凭知识推荐”，是因为一个图书推荐产品首先应该诚实：推荐结果必须来自自己的目录、能借、能读、能解释。模型负责理解和取舍，书是否存在、是否可借、分类和标签是什么，由本地数据回答。

降级也是这套设计的一部分：

- 没有 `DASHSCOPE_API_KEY`，或提词 / 意图失败：整条链路走画像池的规则排序，接口仍返回 200，并标记 `fallback=true`。
- query 向量化或语义路失败：只走关键词路，并在日志里记录降级原因。
- 最终排序失败：按 RRF 顺序返回候选，理由允许缺失，不把请求变成 500。
- 每个用户每天 20 次；Redis 故障时额度计数 fail-open，不因为缓存挂了就把人挡在门外。

向量存放在 `book_embeddings` 表里。书向量文本由书名、作者、分类、标签和章节标题拼接而成；同一文本 hash 和同一模型会跳过重算，改标签时只重算那一本。

```bash
python scripts/build_embeddings.py --dry-run
python scripts/build_embeddings.py
```

## 其余功能

书架、借阅、试读和正文阅读共同构成 AI 推荐需要的上下文：想读、在读、已读完、借阅中、逾期、已归还、试读剩余时间、阅读进度和阅读时长都在服务端现算，前端不自己拼状态。借书、续借、还书、试读、进度和阅读日志都有对应的权限判断与状态机。

账号、资料和统计目前够用：JWT 登录和登出黑名单、昵称 / 简介 / 头像 / 偏好、阅读目标、月度柱状图、年度热力图和五维偏好图都已接通。前端登录后直接使用真实接口，不再有 mock 数据。

日志方面，前端会自动收集 `console.*`、`window.error`、未捕获 Promise 和 API 失败，批量发到 `POST /logs`；客户端日志写 `logs/client.log`，服务端 Uvicorn 和应用日志写 `logs/server.log`，都做了脱敏和 5MB 轮转。

## 运行

需要本机有 MySQL 和 Redis。首次准备：

```bash
pip install -r requirements.txt
# 复制 app/.env.example 为项目根目录 .env，填好数据库和 Redis
alembic upgrade head
python scripts/import_seed.py
# 需要正文时再运行：python scripts/fetch_chapters.py
```

启动：

```bash
uvicorn main:app --reload
```

- 前端：<http://127.0.0.1:8000/>
- Swagger：<http://127.0.0.1:8000/docs>

没有 `DASHSCOPE_API_KEY` 时可以正常启动，AI 会走画像池兜底；没有 Redis 时，登录、图书等大部分功能仍然可用，部分推荐缓存和借阅榜会降级。

## 验证

外部回归套件目前 **48 passed / 0 xfailed**，覆盖认证、图书、书架、借阅、正文状态机、评价、推荐、统计、资料、日志上报与限流、Redis 降级和 AI 推荐兜底。前端另用 jsdom 做过页面冒烟，登录、书架、借阅、分类、统计、阅读器和 AI 兜底都能渲染，控制台无报错。

真实百炼 API 的 embedding 和 AI 推荐调用已经跑通；真实 MySQL 并发压测还没有最终验收。
