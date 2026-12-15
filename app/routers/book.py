"""图书接口：列表 / 搜索 / 榜单 / 详情。"""
from fastapi import APIRouter,HTTPException,Depends,status,Query
from sqlalchemy.orm import Session
from sqlalchemy import select
from app.database import get_db
from app.models.Book import Book,Category,book_categories,book_sources
from app.models.BorrowRecord import BorrowRecord
from app.models.Chapter import Chapter
from app.Schemas.book import bookout,listbook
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


def _chapter_counts(db: Session, book_ids: list[int]) -> dict[int, int]:
    """批量取章节数；0 表示半本书。"""
    if not book_ids:
        return {}
    rows = db.execute(
        select(Chapter.book_id, func.count())
        .where(Chapter.book_id.in_(book_ids))
        .group_by(Chapter.book_id)
    ).all()
    return {book_id: int(count) for book_id, count in rows}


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
    counts=_chapter_counts(db,[b.id for b in book])
    items=[
        bookout.model_validate(b).model_copy(update={
            "status":"out" if b.id in borrowed else "ok",
            "chapter_count":counts.get(b.id,0),
        })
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
    counts=_chapter_counts(db,[b.id for b in book])
    return [
        bookout.model_validate(b).model_copy(update={
            "status":"out" if b.id in borrowed else "ok",
            "chapter_count":counts.get(b.id,0),
        })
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
        counts = _chapter_counts(db, ids)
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
                "chapter_count": counts.get(book_id, 0),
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
    # 详情页补齐平均评分和章节数。
    rating=db.scalar(select(func.avg(Review.rating)).where(Review.book_id==book_id))
    chapter_count=db.scalar(select(func.count()).where(Chapter.book_id==book_id))
    return bookout.model_validate(books).model_copy(
        update={
            "status":"out" if book_id in borrowed else "ok",
            "rating":float(rating) if rating is not None else None,
            "chapter_count":int(chapter_count or 0),
        }
    )


