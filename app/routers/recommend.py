import json
import logging
import math

from fastapi import APIRouter,Depends,HTTPException,status
from redis.exceptions import RedisError
from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm import selectinload

from app.core import ai as ai_core
from app.core.config import settings
from app.core.dep import get_db
from app.core.redis import top_search_hot
from app.core.redis import incr_search_hot, top_borrow_rank
from app.models.Book import Book
from sqlalchemy import select, func
from app.models.Review import Review
from app.models.BorrowRecord import BorrowRecord
from app.models.Shelf import user_book
from app.models.BookEmbedding import BookEmbedding
from app.models.Category import Category
from app.models.Tags import Tags
from app.Schemas.book import bookout, listbook
from app.Schemas.recommend import AIRecommendItem, AIRecommendOut, AIRecommendRequest
from app.core.dep import get_current_user
from app.core.redis import get_taste_tags, set_taste_tags, use_ai_quota
from app.models.Tags import book_tags
from app.models.User import User
logger = logging.getLogger(__name__)
router = APIRouter()

# 推荐（第 10 步，设计文档 §7.5）。/recommend/* 用这个独立 router，main.py 另挂 prefix="/recommend"；
# 不要再往上面的 router 上加路径 —— 它被 /search 占着。
#   GET /recommend/hot      游客，已完成（10.1）
#   GET /recommend/personal 登录，10.2 —— 口径见下方注释
hot_router = APIRouter()
# AI 推荐挂到 /ai：POST /ai/recommend（设计文档 §4.10 / §11）
ai_router = APIRouter()

@router.get("/hot")
def hot():
    try:
        row=top_search_hot()
        return [{"keyword":kw , "count": int(co)} for kw, co in row]
    except RedisError:
        logger.warning("热搜读取失败，返回空列表")
        return []

def _borrowed_book_ids(db:Session, book_ids:list[int]) -> set[int]:
    if not book_ids:
            return set()   # 空列表别发 SQL（in_() 空集合的行为在不同版本上不保险）
    rows = db.scalars(
            select(BorrowRecord.book_id)
            .where(BorrowRecord.book_id.in_(book_ids))   # 只查本页这几本
            .where(BorrowRecord.returned_at.is_(None))    # 未归还才算借走
            .distinct()                                   # 一本书可能有多条历史记录，只留一个 id
        ).all()
    return set(rows)
@hot_router.get("/hot", response_model=listbook)
def hot_books(db:Session=Depends(get_db)):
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

# ── 10.2 个性化推荐 GET /recommend/personal（登录）──────────────────────────
# 口径全部拍定于 2026-12-01：
#   ① taste_tags = Redis Set，成员 = tag id，来源 = 本人【借阅 ∪ 评价】过的书所挂标签
#   ② 类型符合度 = 候选书命中 taste_tags 的标签【个数】
#   ③ 热度 = 借阅榜 book:borrow_rank（搜索按词计数，拿不到按书热度，暂不用）
#   ④ 综合分 = rating/5 × 0.6 + 热度/池内最大热度 × 0.4；无评分按中性 3.0 参与
#   ⑤ 候选池排除：本人借阅过的（含进行中）/ 在书架的 / 评价过的书
#   ⑥ 冷启动（没借过没评过）→ 200 {"items": [], "total": 0}，不回落热门
#   ⑦ Top 20 不分页，出参 {items, total}，每项 bookout（status/rating 照 hot 的口径填）
#   ⑧ 缓存：TTL 7 天；刷新点 = 借书 / 还书 / 评价 三处 clear_taste_tags(user_id)
#      —— 这三处调用写在 borrows.py / review.py 里（业务），Redis 挂了记 warning、别回滚主流程
#
# Redis 三个纯包装已就位（app/core/redis.py）：get_taste_tags / set_taste_tags / clear_taste_tags
# 接口本身从这里往下写。
def _taste_tag_ids(db: Session, user_id: int) -> set[int]:
    """口味档案的数据源：本人借阅 ∪ 评价过的书 → 这些书挂的 tag id 集合。"""
    borrowed = select(BorrowRecord.book_id).where(BorrowRecord.user_id == user_id)
    reviewed = select(Review.book_id).where(Review.user_id == user_id)
    rows = db.scalars(
        select(book_tags.c.tags_id)
        .where(book_tags.c.book_id.in_(borrowed.union(reviewed)))
        .distinct()
    ).all()
    return {int(t) for t in rows}

def _candidate_book_ids(db, user_id, tag_ids) -> list[int]:
    borrowed  = select(BorrowRecord.book_id).where(BorrowRecord.user_id == user_id)
    on_shelf  = select(user_book.book_id).where(user_book.user_id == user_id,
                                           user_book.in_shelf.is_(True))
    reviewed  = select(Review.book_id).where(Review.user_id == user_id)
    tasted    = select(book_tags.c.book_id).where(book_tags.c.tags_id.in_(list(tag_ids)))
    rows = db.scalars(
     select(Book.id)
    .where(Book.id.in_(tasted))
    .where(Book.id.not_in(borrowed))
    .where(Book.id.not_in(on_shelf))
    .where(Book.id.not_in(reviewed))
        ).all()
    return [int(b) for b in rows]

def _rank_candidates(db, candidate_ids) -> list[bookout]:
    if not candidate_ids:
        return []
    rows = db.execute(
    select(Review.book_id, func.avg(Review.rating))
    .where(Review.book_id.in_(candidate_ids))
    .group_by(Review.book_id)
    ).all()
    rating_map = {book_id: float(avg) for book_id, avg in rows}
    try:
        heat_map = {book_id: score for book_id, score in top_borrow_rank(40)}
    except RedisError:
        logger.warning("借阅榜读取失败，热度按 0 算")
        heat_map = {}
    scores = {}
    pool_max = max((heat_map.get(bid, 0) for bid in candidate_ids), default=0)
    for bid in candidate_ids:
        r=rating_map.get(bid)
        if r is None:
            r_score=3.0
        else:
            r_score=r
        heat = heat_map.get(bid, 0)
        scores[bid]=r_score / 5 * 0.6 + (heat / pool_max * 0.4 if pool_max else 0)
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))[:20]
    top_ids = [bid for bid, _ in ranked]
    books = db.scalars(
    select(Book)
    .where(Book.id.in_(top_ids))
    .options(
        selectinload(Book.categories),
        selectinload(Book.sources),
        selectinload(Book.tags),
    )
    ).all()
    book_map = {b.id: b for b in books}
    items=[]
    borrowed = _borrowed_book_ids(db,top_ids)
    for book_id, _ in ranked:
        rating=rating_map.get(book_id)
        book = book_map.get(book_id)
        if book is None:
            continue
        bt=bookout.model_validate(book)
        item = bt.model_copy(update={
                        "status": "out" if book_id in borrowed else "ok",   # borrowed = _borrowed_book_ids 返回的集合
                        "rating": rating,                                    # 已算好的平均分，顺手填
                    })
        items.append(item)
    return items

def _personal_items(db: Session, user_id: int) -> list[bookout]:
    """个性化推荐：口味缓存 + 候选池 + 规则排序。"""
    try:
        tag_ids = get_taste_tags(user_id)
    except RedisError:
        logger.warning("口味档案读取失败，降级现算:user_id=%s", user_id)
        tag_ids = _taste_tag_ids(db, user_id)
    else:
        if not tag_ids:
            tag_ids = _taste_tag_ids(db, user_id)
            try:
                set_taste_tags(user_id, tag_ids)
            except RedisError:
                logger.warning("口味档案写回失败:user_id=%s", user_id)
    candidate_ids = _candidate_book_ids(db, user_id, tag_ids)
    return _rank_candidates(db, candidate_ids)


@hot_router.get("/personal",response_model=listbook)
def personal_books(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = _personal_items(db, user.id)
    return {"items": rows, "total": len(rows)}


# ── 10.3 AI 推荐 POST /ai/recommend ───────────────────────────────────────────
# 提词 → 关键词 + 语义 → RRF → 排序与理由；无 Key 走画像池兜底。

AI_EXTRACT_SYSTEM = (
    "你是图书推荐系统的检索意图解析器。只输出 JSON 对象，"
    "不要输出 Markdown、解释或多余字段。"
)
AI_RANK_SYSTEM = (
    "你是图书推荐排序器。只能从给定候选里选书，不能编造 book_id 或书名。"
    "只输出 JSON 对象，不要输出 Markdown 或解释。"
)


def _pool_names(db: Session) -> list[str]:
    """池内词：标签名 + 分类名。"""
    # 父类名也放进池内词，方便“历史”这类大类词命中。
    tag_names = db.scalars(select(Tags.name)).all()
    category_names = db.scalars(select(Category.name)).all()
    return sorted({str(name) for name in [*tag_names, *category_names] if name})


def _category_map(db: Session) -> dict[int, Category]:
    return {category.id: category for category in db.scalars(select(Category)).all()}


def _book_term_names(book: Book, category_map: dict[int, Category]) -> set[str]:
    """一本书可匹配的标签/分类词集合（分类会把父类名也带上）。"""
    names = {tag.name.lower() for tag in book.tags if tag.name}
    for category in book.categories:
        current: Category | None = category
        seen: set[int] = set()
        while current is not None and current.id not in seen:
            seen.add(current.id)
            names.add(current.name.lower())
            current = category_map.get(current.parent_id) if current.parent_id else None
    return names


def _ai_candidate_books(db: Session, user_id: int) -> list[Book]:
    """AI 候选池：排除本人借过（含历史）、在书架、评过的书。"""
    borrowed = select(BorrowRecord.book_id).where(BorrowRecord.user_id == user_id)
    on_shelf = select(user_book.book_id).where(
        user_book.user_id == user_id,
        user_book.in_shelf.is_(True),
    )
    reviewed = select(Review.book_id).where(Review.user_id == user_id)
    stmt = (
        select(Book)
        .where(
            Book.id.not_in(borrowed),
            Book.id.not_in(on_shelf),
            Book.id.not_in(reviewed),
        )
        .options(
            selectinload(Book.categories),
            selectinload(Book.tags),
            selectinload(Book.chapters),
        )
    )
    return list(db.scalars(stmt).all())


def _extract_terms(db: Session, prompt: str) -> tuple[list[str], list[str], bool]:
    """AI 第一趟：提取池内词、自由词和 LIKE 开关。"""
    pool_names = _pool_names(db)
    user_prompt = (
        f"用户需求：{prompt}\n"
        "可选池内词（标签/分类名，只能从下列原词中选择）：\n"
        f"{json.dumps(pool_names, ensure_ascii=False)}\n"
        '输出 JSON：{"pool_terms": ["..."], "free_terms": ["..."], "like_fallback": true}\n'
        "规则：pool_terms 只能来自上面的列表；free_terms 是需要按书名/作者模糊匹配的词；"
        "like_fallback 表示池内词全部零命中时，是否也把这些词用于书名/作者匹配。"
    )
    result = ai_core.chat_json(AI_EXTRACT_SYSTEM, user_prompt, temperature=0.1, max_tokens=800)

    allowed = {name.lower(): name for name in pool_names}
    raw_pool = result.get("pool_terms", [])
    raw_free = result.get("free_terms", [])
    if not isinstance(raw_pool, list) or not isinstance(raw_free, list):
        raise ai_core.AIError("提词结果字段不是数组")

    pool_terms: list[str] = []
    for raw in raw_pool:
        if not isinstance(raw, str):
            continue
        canonical = allowed.get(raw.strip().lower())
        if canonical and canonical not in pool_terms:
            pool_terms.append(canonical)

    free_terms: list[str] = []
    for raw in raw_free:
        if not isinstance(raw, str):
            continue
        term = raw.strip()
        if term and term not in free_terms:
            free_terms.append(term)

    like_fallback = bool(result.get("like_fallback", False))
    if not pool_terms and not free_terms:
        raise ai_core.AIError("提词结果为空")
    return pool_terms, free_terms, like_fallback


def _keyword_ranking(
    books: list[Book],
    pool_terms: list[str],
    free_terms: list[str],
    like_fallback: bool,
    category_map: dict[int, Category],
) -> list[int]:
    """关键词路：池内词命中标签/分类，自由词 LIKE 书名/作者，按命中数降序。"""
    pool = {term.lower() for term in pool_terms}
    free = [term.lower() for term in free_terms]
    pool_scores: dict[int, int] = {}
    pool_hits_total = 0

    for book in books:
        names = _book_term_names(book, category_map)
        hits = len(pool & names)
        if hits:
            pool_scores[book.id] = hits
            pool_hits_total += hits

    # 池内词零命中时，才把池内词拿去 LIKE。
    if like_fallback and pool_hits_total == 0:
        for term in pool_terms:
            lowered = term.lower()
            if lowered not in free:
                free.append(lowered)

    scored: list[tuple[int, int]] = []
    for book in books:
        title = (book.title or "").lower()
        author = (book.author or "").lower()
        free_hits = sum(1 for term in free if term in title or term in author)
        total_hits = pool_scores.get(book.id, 0) + free_hits
        if total_hits:
            scored.append((total_hits, book.id))

    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    return [book_id for _, book_id in scored]


def _cosine(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right))
    left_norm = math.sqrt(sum(a * a for a in left))
    right_norm = math.sqrt(sum(b * b for b in right))
    if left_norm == 0 or right_norm == 0:
        return 0.0
    return dot / (left_norm * right_norm)


def _semantic_ranking(db: Session, books: list[Book], prompt: str) -> list[int]:
    """语义路：query 向量 → 与已有书向量算 cosine → topK。"""
    candidate_ids = [book.id for book in books]
    if not candidate_ids:
        return []
    embeddings = db.scalars(
        select(BookEmbedding).where(BookEmbedding.book_id.in_(candidate_ids))
    ).all()
    if not embeddings:
        raise ai_core.AIError("没有可用的书向量，请先运行 scripts/build_embeddings.py")
    query_vector = ai_core.embed_texts([prompt])[0]
    scored = [
        (_cosine(query_vector, embedding.vector or []), embedding.book_id)
        for embedding in embeddings
    ]
    scored = [pair for pair in scored if pair[0] > 0]
    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    return [book_id for _, book_id in scored[:20]]


def _rrf_rank(keyword_ids: list[int], semantic_ids: list[int]) -> list[int]:
    """RRF：两条召回各自按名次贡献 1/(60+rank)，不调权重、不归一化。"""
    scores: dict[int, float] = {}
    for rank, book_id in enumerate(keyword_ids, 1):
        scores[book_id] = scores.get(book_id, 0.0) + 1.0 / (60 + rank)
    for rank, book_id in enumerate(semantic_ids, 1):
        scores[book_id] = scores.get(book_id, 0.0) + 1.0 / (60 + rank)
    return [book_id for book_id, _ in sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))]


def _bookout_map(db: Session, book_ids: list[int]) -> dict[int, bookout]:
    """给 AI 最终选中的书补齐 rating / status / 关联，统一用 bookout 形状。"""
    if not book_ids:
        return {}
    books = db.scalars(
        select(Book)
        .where(Book.id.in_(book_ids))
        .options(
            selectinload(Book.categories),
            selectinload(Book.sources),
            selectinload(Book.tags),
        )
    ).all()
    rating_rows = db.execute(
        select(Review.book_id, func.avg(Review.rating))
        .where(Review.book_id.in_(book_ids))
        .group_by(Review.book_id)
    ).all()
    rating_map = {book_id: float(avg) for book_id, avg in rating_rows}
    borrowed = _borrowed_book_ids(db, book_ids)
    result: dict[int, bookout] = {}
    for book in books:
        item = bookout.model_validate(book).model_copy(
            update={
                "status": "out" if book.id in borrowed else "ok",
                "rating": rating_map.get(book.id),
            }
        )
        result[book.id] = item
    return result


def _llm_rerank(
    db: Session,
    prompt: str,
    books: list[Book],
    rrf_ids: list[int],
) -> tuple[list[int], dict[int, str | None]]:
    """AI 最后一趟：从候选中选 5 本，并给每本 ≤30 字理由。"""
    candidate_map = {book.id: book for book in books}
    visible_ids = [
        book_id
        for book_id in rrf_ids[: settings.AI_RERANK_CANDIDATES]
        if book_id in candidate_map
    ]
    if not visible_ids:
        raise ai_core.AIError("排序候选为空")
    visible_set = set(visible_ids)

    context = []
    for book_id in visible_ids:
        book = candidate_map[book_id]
        context.append(
            {
                "book_id": book.id,
                "title": book.title,
                "author": book.author,
                "categories": [category.name for category in book.categories],
                "tags": [tag.name for tag in book.tags],
                "chapters": [
                    chapter.title
                    for chapter in sorted(book.chapters, key=lambda item: item.seq)
                ],
            }
        )

    user_prompt = (
        f"用户需求：{prompt}\n"
        "候选书（只能从这里选，不能编造 book_id 或书名）：\n"
        f"{json.dumps(context, ensure_ascii=False)}\n"
        '输出 JSON：{"recommendations": [{"book_id": 1, "reason": "不超过30字的理由"}]}\n'
        "最多选 5 本，按与用户原话的语义贴合度降序；理由必须基于用户原话和候选信息，"
        "不要编造书里没有的情节。"
    )
    result = ai_core.chat_json(AI_RANK_SYSTEM, user_prompt, temperature=0.2, max_tokens=1200)
    raw = result.get("recommendations")
    if not isinstance(raw, list):
        raise ai_core.AIError("排序结果缺少 recommendations 数组")

    ordered: list[int] = []
    reasons: dict[int, str | None] = {}
    for entry in raw:
        if len(ordered) >= 5:
            break
        if not isinstance(entry, dict):
            continue
        try:
            book_id = int(entry.get("book_id"))
        except (TypeError, ValueError):
            continue
        if book_id not in visible_set or book_id in ordered:
            continue
        reason_raw = entry.get("reason")
        reason = None
        if isinstance(reason_raw, str):
            reason = reason_raw.strip()[:30] or None
        ordered.append(book_id)
        reasons[book_id] = reason

    if not ordered:
        raise ai_core.AIError("排序结果没有合法 book_id")

    # 模型给的书不足 5 本时，按 RRF 顺序补齐。
    for book_id in rrf_ids:
        if len(ordered) >= 5:
            break
        if book_id in visible_set and book_id not in ordered:
            ordered.append(book_id)
            reasons[book_id] = None
    return ordered[:5], reasons


def _profile_fallback(db: Session, user: User, degraded: list[str]) -> AIRecommendOut:
    """AI 失败时用画像池兜底。"""
    items = _personal_items(db, user.id)[:5]
    ai_items = [
        AIRecommendItem.model_validate({**item.model_dump(), "reason": None})
        for item in items
    ]
    return AIRecommendOut(
        items=ai_items,
        total=len(ai_items),
        fallback=True,
        degraded=degraded,
    )


@ai_router.post("/recommend", response_model=AIRecommendOut)
def ai_recommend(
    body: AIRecommendRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """AI 荐书：登录可用，每日 20 次，失败有兜底。"""
    prompt = body.prompt.strip()
    if not prompt:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={"code": "PROMPT_EMPTY", "message": "推荐需求不能为空"},
        )

    # 没有 Key 直接走画像池。
    if not ai_core.is_configured():
        logger.info("AI 推荐降级：未配置 DASHSCOPE_API_KEY user_id=%s", user.id)
        return _profile_fallback(db, user, ["ai_unavailable"])

    # 每日限额；Redis 故障时放行。
    try:
        allowed, _ = use_ai_quota(user.id, settings.AI_MAX_DAILY_CALLS)
    except RedisError:
        logger.warning("AI 额度计数失败，fail-open:user_id=%s", user.id)
        allowed = True
    if not allowed:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "AI_RATE_LIMITED", "message": "今日 AI 推荐次数已用完"},
        )

    degraded: list[str] = []
    category_map = _category_map(db)
    try:
        pool_terms, free_terms, like_fallback = _extract_terms(db, prompt)
    except ai_core.AIError as exc:
        logger.warning("AI 提词失败，降级画像池 user_id=%s: %s", user.id, exc)
        return _profile_fallback(db, user, ["prompt_failed"])

    books = _ai_candidate_books(db, user.id)
    keyword_ids = _keyword_ranking(
        books, pool_terms, free_terms, like_fallback, category_map
    )
    try:
        semantic_ids = _semantic_ranking(db, books, prompt)
    except ai_core.AIError as exc:
        logger.warning("AI 语义路失败，只用关键词路 user_id=%s: %s", user.id, exc)
        semantic_ids = []
        degraded.append("embedding_failed")

    rrf_ids = _rrf_rank(keyword_ids, semantic_ids)
    if not rrf_ids:
        logger.info(
            "AI 推荐无候选 user_id=%s pool=%s free=%s",
            user.id,
            pool_terms,
            free_terms,
        )
        return AIRecommendOut(
            items=[],
            total=0,
            fallback=False,
            degraded=degraded,
        )

    fallback = False
    try:
        selected_ids, reason_map = _llm_rerank(db, prompt, books, rrf_ids)
    except ai_core.AIError as exc:
        logger.warning("AI 排序失败，使用 RRF 兜底 user_id=%s: %s", user.id, exc)
        selected_ids = rrf_ids[:5]
        reason_map = {}
        fallback = True
        degraded.append("ranking_failed")

    item_map = _bookout_map(db, selected_ids)
    items: list[AIRecommendItem] = []
    for book_id in selected_ids[:5]:
        base = item_map.get(book_id)
        if base is None:
            continue
        items.append(
            AIRecommendItem.model_validate(
                {**base.model_dump(), "reason": reason_map.get(book_id)}
            )
        )

    logger.info(
        "AI 推荐完成 user_id=%s fallback=%s degraded=%s items=%s",
        user.id,
        fallback,
        degraded,
        len(items),
    )
    return AIRecommendOut(
        items=items,
        total=len(items),
        fallback=fallback,
        degraded=degraded,
    )