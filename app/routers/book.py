"""图书接口（第 2 步）：列表 / 搜索 / 榜单 / 详情 / 新增（删除待做）。

挂载前缀 = /books。路由顺序有讲究：固定的 /search、/ranking 必须写在 /{book_id} 前面，
否则 "search" 会被当成 book_id 去解析（见文件中部注释）。

列表接口目前是公开的（不要求登录）；新增 / 删除也没有权限校验。
"""
from fastapi import APIRouter,HTTPException,Depends,status,Query
from sqlalchemy.orm import Session
from sqlalchemy import select
from app.database import get_db
from app.models.Book import Book,Category,Source,book_categories,book_sources
from app.models.BorrowRecord import BorrowRecord   # 只 import 模型，不 import borrows 路由（路由之间不互相依赖）
from app.Schemas.book import bookout,bookcreate,listbook
from app.models.Review import Review             # 榜单要算平均分（第 9 步 9.4）
from app.core.redis import incr_search_hot, top_borrow_rank
from redis.exceptions import RedisError
from sqlalchemy.orm import selectinload   # 防 N+1：批量出参带关联时用（列表 / 搜索 / 榜单）
from sqlalchemy import func
import logging
logger = logging.getLogger(__name__)
router=APIRouter()


def _borrowed_book_ids(db:Session, book_ids:list[int]) -> set[int]:
    """status 派生字段的数据源：这批书里「当前有未归还借阅」的 id 集合。

    ── 为什么是派生，不是 books 表的一列 ──────────────────────────────────
    「在架 / 借走了」不是书自己的属性，取决于 borrows 表里有没有人借着还没还。
    存成 books 的一列，就得在 借 / 还 / 续借 / 逾期 四个地方同步维护，
    漏一处就永久错位；当场查一次 borrows，才是唯一事实来源。
    （和 bookout.rating、书架 classify 是同一个套路：表存事实，接口组装。）

    ── 为什么传 book_ids 限制范围，而不是全表查 ───────────────────────────
    列表接口一次最多 size 本，只查这几本的借阅状态就够。两条硬理由：
      ① 全表扫在书多起来以后是纯浪费；
      ② 更重要的是不许在循环里「每本书查一次」——那是 N+1（11-17 书架刚踩过）。
    调用方一次性把整页 id 传进来，这里一条 SQL 拿完。

    ── 为什么返回 set ────────────────────────────────────────────────────
    判断「这本书在不在里面」是 O(1)，列表里每本直接 `in` 即可。

    ── 索引情况（现在够用，将来要留意）──────────────────────────────────
    borrows 现有的两条联合索引都以 user_id 打头（供「我的借阅」查），
    这条按 book_id 过滤 + returned_at 判空的查询走不上它们。
    现在库里 3 条借阅记录，全表扫无感；等榜单 / 推荐也要按书查状态时，
    再加一条 (book_id, returned_at) 索引。— 现在别提前加。

    ── 语义边界 ──────────────────────────────────────────────────────────
    只有 returned_at IS NULL 才算「借走了」：
      有 returned_at（已还）      → 不在集合里 → 在架
      没有 returned_at（未还/逾期）→ 在集合里   → 借走了
    逾期未还仍是 out：书在读者手里，架上没有。这和书架四区「逾期不算在读」
    不冲突 —— 那是从读者视角看，这里是从书架视角看。
    """
    if not book_ids:
        return set()   # 空列表别发 SQL（in_() 空集合的行为在不同版本上不保险）
    rows = db.scalars(
        select(BorrowRecord.book_id)
        .where(BorrowRecord.book_id.in_(book_ids))   # 只查本页这几本
        .where(BorrowRecord.returned_at.is_(None))    # 未归还才算借走
        .distinct()                                   # 一本书可能有多条历史记录，只留一个 id
    ).all()
    return set(rows)

@router.get("/",response_model=listbook)
def list_book(page:int=Query(1,ge=1),size:int=Query(20,ge=1,le=100),category_id:int | None=None,source_id: int | None=None,db:Session=Depends(get_db)):
    """图书列表：分页 + 按题材 / 来源筛选。"""
    stmt = select(Book)

    if category_id is not None:
        # 点大类也要能看到子类的书 → 先把整棵分类树拉进内存，再收集这个分类的所有子孙 id
        rows = db.execute(select(Category.id, Category.parent_id)).all()
        children = {}
        for cid, pid in rows:
            children.setdefault(pid, []).append(cid)   # {父id: [子id, ...]}

        category_ids = [category_id]
        i = 0
        while i < len(category_ids):                   # 边遍历边往列表里加 = BFS 收集所有子孙
            category_ids.extend(children.get(category_ids[i], []))
            i += 1

        stmt = stmt.where(
            Book.id.in_(select(book_categories.c.book_id).where(book_categories.c.category_id.in_(category_ids))))

    if source_id is not None:
        stmt = stmt.where(
            Book.id.in_(select(book_sources.c.book_id).where(book_sources.c.source_id == source_id)))

    num = db.scalar(select(func.count()).select_from(stmt.subquery()))   # 总数单独查（分页要用）
    book = db.scalars(stmt.options(
        selectinload(Book.categories),   # 出参带 categories/sources/tags → 三条各一次预加载
        selectinload(Book.sources),      # 不预加载就是每本书三次懒加载（N+1）
        selectinload(Book.tags),
    ).order_by(Book.id).limit(size).offset((page-1)*size)).all()

    # 派生 status：先一条 SQL 查出本页所有书的借阅状态，再逐本打标 —— 循环里不碰库。
    # 直接 return book 的话 status 会是 None（ORM 对象没这个属性），所以这里先转成
    # bookout 再把 status 补上去；model_copy 只改这一个字段，其余字段保持校验后的值。
    borrowed=_borrowed_book_ids(db,[b.id for b in book])
    items=[
        bookout.model_validate(b).model_copy(update={"status":"out" if b.id in borrowed else "ok"})
        for b in book
    ]
    return {"items":items,"total":num}

@router.get("/search",response_model=list[bookout])
def search_book(q:str,db:Session=Depends(get_db)):
    """按书名或作者模糊搜索（contains → LIKE '%q%'）。没分页，做搜索页时再补。

    出参加 response_model：不挂的话会直接把 ORM 对象吐出去，books 表一加列
    就自动多返回字段，和列表 / 详情的口径对不上。status 也在这里补，
    否则搜索结果里的书状态是空的，和列表页说法不一。
    """
    # 出参里带 categories / sources / tags → 必须三点预加载，否则每本书各自懒加载（N+1）。
    # 搜索不分页，命中多少本就加载多少，这里的预加载比列表页更要紧。
    book=db.scalars(
        select(Book)
        .where(Book.title.contains(q) | Book.author.contains(q))
        .options(selectinload(Book.categories),selectinload(Book.sources),selectinload(Book.tags))
    ).all()
    if q.strip() and book:
        try:
            incr_search_hot(q)
        except RedisError:
            logger.warning("热搜计数失败：q=%s", q)
    borrowed=_borrowed_book_ids(db,[b.id for b in book])
    return [
        bookout.model_validate(b).model_copy(update={"status":"out" if b.id in borrowed else "ok"})
        for b in book
    ]

# 固定的 /search、/ranking 必须写在 /{book_id} 前面；反过来写的话 "search" 会被当成 book_id
@router.get("/ranking",response_model=listbook)
def ranking(db:Session=Depends(get_db)):
    """借阅榜：Redis 按借阅次数排的 Top 20，平均分 ≥ 4.0 才有资格上榜。

    契约（设计文档 §7.3）：
        items  bookout 列表，顺序 = 榜上顺序（借得多的在前）
        total  过滤后的条数 —— Redis 只有借过的书，没有全量总数，所以不分页
        空榜 / Redis 挂 → 200 {"items": [], "total": 0}，不 500
    """
    # ① 读榜：top_borrow_rank(20) → [(book_id, 次数), ...]，已按次数降序
    #    RedisError → 记 warning，直接返回 {"items": [], "total": 0}
    try:
        top=top_borrow_rank(20)
        ids = [book_id for book_id, _ in top]
        books = db.scalars(
            select(Book)
            .where(Book.id.in_(ids))
            .options(
                selectinload(Book.categories),   # 出参带关联 → 三条各一次预加载，防 N+1
                selectinload(Book.sources),
                selectinload(Book.tags),
            )
        ).all()
        book_map = {b.id: b for b in books}
        rows = db.execute(
        select(Review.book_id, func.avg(Review.rating))
        .where(Review.book_id.in_(ids))
        .group_by(Review.book_id)
    ).all()
        rating_map = {book_id: float(avg) for book_id, avg in rows}
        items = []
        borrowed = _borrowed_book_ids(db, ids)
        for book_id, _ in top:                    # 按榜的顺序遍历（降序）
            book = book_map.get(book_id)
            if book is None:                      # 库里已删的书，跳过
                continue

            rating = rating_map.get(book_id)
            if rating is None or rating < 4.0:    # 没评价过 / 分数不够，不上榜
                continue

            item = bookout.model_validate(book)
            item = item.model_copy(update={
                "status": "out" if book_id in borrowed else "ok",   # borrowed = _borrowed_book_ids 返回的集合
                "rating": rating,                                    # 已算好的平均分，顺手填
            })
            items.append(item)
        return {"items":items,"total":len(items)}
    except RedisError as e:
        logger.warning("借阅榜读取失败：%s",e)
        return {"items": [], "total": 0}
    # ② 批量算评分：一条 select(Review.book_id, func.avg(Review.rating))
    #    .where(Review.book_id.in_(ids)).group_by(Review.book_id) 查完这批书，别一本一本查
    # ③ 过滤：rating is not None and rating >= 4.0 —— 没评价过的书不上榜；
    #    榜里有、库里已删的书直接跳过
    # ④ 组装：按 ① 的顺序取书（别按查询返回的顺序），转 bookout；
    #    status 和列表/详情口径一致：_borrowed_book_ids() 一次查完再逐本打标

    # ⑤ 返回 {"items": items, "total": len(items)}


@router.get("/{book_id}",response_model=bookout)
def get_book(book_id:int,db:Session=Depends(get_db)):
    """图书详情；不存在返回 404。"""
    books=db.get(Book,book_id)
    if books is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,detail="不存在此书")
    # 详情只有一本书，集合里最多一个元素；仍然走同一个函数，别为「只有一本」另写一条查询。
    # 注意：这里和列表的差别只是数量，判断口径必须一致，否则同一本书在两个页面上
    # 会一会儿「在架」一会儿「借走了」。
    borrowed=_borrowed_book_ids(db,[book_id])
    return bookout.model_validate(books).model_copy(
        update={"status":"out" if book_id in borrowed else "ok"}
    )

@router.post("/",response_model=bookout)
def create_book(data:bookcreate,db:Session=Depends(get_db)):
    """新增图书：先确认分类 / 来源都存在，再挂到关系上（中间表由 SQLAlchemy 自动写）。"""
    payload=data.model_dump()
    # 分类 / 来源不是 books 表的列，是中间表上的关系 → 先拆出来。
    # pop 会从 dict 里删掉这两个键，剩下的键才全是 Book 自己的列，Book(**payload) 才不会因为
    # 多出 category_ids/source_ids 参数报 TypeError。
    category_ids=payload.pop("category_ids",[])
    source_ids=payload.pop("source_ids",[])
    # 去重：同一个 id 传两遍会在关系列表里 append 两个相同对象，
    # commit 时往中间表插两条一样的 (book_id, category_id)，撞复合主键 → 500。
    # dict.fromkeys 去重且保序；调用方给重复 id 不是错，静默收敛即可。
    category_ids=list(dict.fromkeys(category_ids))
    source_ids=list(dict.fromkeys(source_ids))
    book=Book(**payload)   # 只构造对象，还没进数据库；此时 book.id 是 None

    # ── 为什么要检验 id 存在 ─────────────────────────────────────────────
    # 原则：永远不要信任客户端输入。接口是独立契约，/docs 上谁都敲得动，
    # 不存在的 id 有很现实的路子钻进来：
    #   ① 自己在 Swagger 手敲一个 999 测；
    #   ② 前端手里是旧列表，后台已经把分类删了/合并了；
    #   ③ 前端有 bug（把书的 id 塞进了 category_ids、数组下标错位）；
    #   ④ 并发：拉到分类列表之后，那个分类正好被删掉。
    # 前端校验只为体验（早点提示），后端校验才是正确性的最后一道 —— 这层不能省。
    #
    # ── 为什么先校验、后 append，而不是直接把 id 写进中间表 ──────────────────
    # 不校验就写：提交时才撞上外键 → 1452 → 500，用户看到的是"服务器炸了"，
    # 而错的其实是调用方给了一个不存在的 id。
    # 先 db.get：查不到立刻 400（调用方的错 → 400；服务端自己出错才是 500）。
    for cid in category_ids:
        category=db.get(Category,cid)          # 按主键查，走索引；同 session 查过的会命中身份映射、不重复发 SQL
        if category is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST,detail="分类不存在")
        # append 的是「对象」，不是 id：关系列表里装的是 Category 实体。
        # SQLAlchemy 一直在盯着这个列表，commit 时自动生成 INSERT INTO book_categories，
        # 不用手写中间表语句 —— 中间表没有业务字段，才有资格被这样托管
        # （对照 user_book：它带进度/试读时间，是"关联对象"，不能走 secondary）。
        book.categories.append(category)
    for sid in source_ids:
        source=db.get(Source,sid)
        if source is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST,detail="来源不存在")
        book.sources.append(source)

    # ── 所有判断都必须在 commit 之前 ───────────────────────────────────────
    # 万一中途某个 400 抛出去，前面 append 的东西一个都没提交 → 事务丢弃，
    # 库里不会留下"书建好了、分类只挂了一半"的脏数据（10-18 实测过）。
    db.add(book)      # 把对象放进 session，等 commit 一起写
    db.commit()       # 书 + 两张中间表的关联在同一个事务里落库：要么全成，要么全不成
    db.refresh(book)  # commit 会过期化对象，重新读一遍拿到数据库生成/刷新的值（id 等）
    # 刚建出来的书不可能已有借阅记录 → 状态确定是「在架」。
    # 这里直接写 'ok' 而不是去查 borrows：新建的书在同一个事务里刚落库，
    # 查一遍得到的结果必然是空，多一条 SQL 没有意义。
    return bookout.model_validate(book).model_copy(update={"status":"ok"})

# 删除接口先注释掉：books 和中间的 book_categories 没有配级联，
# 直接删会因外键约束报 1451，得先清中间表 / 关联行
# @router.delete("/{book_id}")
# def delete_book(book_id:int,db:Session=Depends(get_db)):
#     book=db.get(Book,book_id)
#     if book is None:raise HTTPException(status.HTTP_404_NOT_FOUND,detail="不存在此书")
#     db.delete(book)
#     db.commit()
    # 列表页的 bookout 带 categories/sources/tags，逐本懒加载会 N+1：
    # 需要 .options(selectinload(Book.categories)) 之类，先记着
    #.options(selectinload(Book.category))
