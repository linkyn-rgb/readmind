# 种子数据（设计文档 §7.7，第 10 步前）

一次性导入用，**不进 `app/`**。JSON 里不放注释键，所有说明都在这个文件里。

## 文件

| 文件 | 形状 | 内容 | 状态 |
|---|---|---|---|
| `categories.json` | `[{name, children: [名字…]}]` | 5 大类 + 36 小类 | ✅ 按需求文档 §六 定稿 |
| `sources.json` | `[名字…]` | 固定 5 条来源 | ✅ 定稿 |
| `tags.json` | `[名字…]` | 标签池候选 71 个 | ⬜ 待你圈取舍 |
| `books.json` | `[{title, author, isbn, desc, cover, author_bio, categories, sources, tags}]` | 40 本（示例 2 条） | ⬜ 待你拍书单 |
| `chapters.json` | `{书名: [{seq, title, content}]}` | 约 15 本的正文 | ⬜ 待灌 |

`chapters.json` 里**有没有这本书的键，就是「有正文 / 半本」的唯一判据**——书单里不另存标记，两处写会写岔。

## 字段约束

| 字段 | 规则 |
|---|---|
| `categories` | 只能填 `categories.json` 里的**小类**名，一本 1–3 个 |
| `sources` | 只能填 `sources.json` 的 5 个名字，一本 0–2 个 |
| `tags` | 只能填 `tags.json` 池子里的，一本 **3–5 个** |
| `chapters[].seq` | 同一本书从 1 开始连续，库里 `(book_id, seq)` 唯一 |

## 导入顺序

1. `categories`：先插 5 个大类 → 拿回 id → 再插 36 个小类，填 `parent_id`
2. `sources`、`tags`：整池入库
3. `books`：插书 → 用名字换对象，填 `book_categories` / `book_sources` / `book_tags`
4. `chapters`：按书名找 `book_id`，插 `(book_id, seq, title, content)`

整段在一个事务里，任何一步报错全部回滚。

## 核对（设计文档 §7.7 第 5 步）

- `GET /categories` → 41 个节点
- `GET /books` → `total = 40`
- 半本 25 本
- 随机抽 5 本，标签数都在 3–5

## 两个硬约束（拍书单前先看）

1. **带正文的书必须是公版**（设计文档 §一：正文「只有公版书有」）。作者去世满 50 年；有译本的还要译者过世满 50 年——译者是单独的权利人。
2. **标签只喂推荐**，不做筛选入口；`tags.name` 有唯一约束，同义词入库前收成一个。
