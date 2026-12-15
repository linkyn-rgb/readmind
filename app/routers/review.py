from fastapi import APIRouter,HTTPException,Depends,status,Query
from sqlalchemy.orm import Session
from sqlalchemy import select,func
from app.database import get_db
from app.models.Book import Book
from app.models.Chapter import Chapter
from app.models.Shelf import user_book
from app.core.permissions import progress_fraction,get_reading_state,ReadingState
from app.models.User import User
from app.models.Review import Review
from app.Schemas.review import ReviewCreate,ReviewOut,ReviewerBrief,ReviewList
from sqlalchemy.orm import selectinload   # 防 N+1 用的，目前还没接上
from app.core.dep import get_current_user
from datetime import datetime
from sqlalchemy.exc import IntegrityError
from redis.exceptions import RedisError
from app.core.redis import clear_taste_tags
import logging

logger=logging.getLogger(__name__)
router=APIRouter()
book_router=APIRouter()

@router.post("",response_model=ReviewOut)
def review_create(review:ReviewCreate,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    # ── 状态判断 / 错误码（重复代码，Claude 写）──────────────────────────
    # 1) 书不存在 → 404；必须在 get_reading_state 之前判，
    #    否则打错 book_id 会被当成半本书返回 400（见 permissions.py 的提醒）
    book = db.get(Book, review.book_id)
    if book is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            detail={"code": "NOT_FOUND", "message": "资源不存在"},
        )

    # 2) 半本书 → 400。这条不判的话会落到下面的 fraction=0 → 403，错误码就错了
    state = get_reading_state(db, user.id, review.book_id)
    if state == ReadingState.HALF_BOOK:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail={"code": "BOOK_NO_CONTENT", "message": "这本书暂无正文"},
        )

    # 半本书已被上面挡掉，所以 total 一定 ≥ 1，不用再判 0
    total = db.scalar(
        select(func.count())
        .select_from(Chapter)
        .where(Chapter.book_id == review.book_id)
    )

    # 3) 进度门槛：书架行可能不存在（没试读也没借），按 0 算
    shelf_row = db.scalar(
        select(user_book).where(
            user_book.user_id == user.id,
            user_book.book_id == review.book_id,
        )
    )
    fraction = progress_fraction(
        shelf_row.progress_seq if shelf_row else 0,
        shelf_row.progress_ratio if shelf_row else 0.0,
        total,
    )
    if fraction < 0.5:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail={"code": "NOT_READ_ENOUGH", "message": "读完一半以上才能评价"},
        )

    # ── 下面是你写的：查重（已评过 → 409 REVIEW_EXISTS）→ 写库 ───────────
    now=datetime.now()
    exists = db.scalar(
    select(Review.id)
    .where(
        Review.user_id == user.id,
        Review.book_id == review.book_id,
    )
    .limit(1)
    )
    if exists is not None:
        raise HTTPException(status.HTTP_409_CONFLICT,detail={"code": "REVIEW_EXISTS", "message": "这本书已经评价过了"})
    row = Review(
    user_id=user.id,          # token 来的，客户端传不进来
    book_id=review.book_id,   # 请求体来的
    rating=review.rating,     # 1~5，ReviewCreate 已经卡过
    content=review.content,   # 已经去过首尾空白
    created_at=now,           # 用你上面那个 now；不传也行，模型有默认值
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT,detail={"code":"REVIEW_EXISTS","message":"已评价，请勿重复评价"})
    db.refresh(row)
    # 口味档案刷新点（10.2）：评价是比借阅更强的口味信号，删缓存、下次请求重算
    try:
        clear_taste_tags(user.id)
    except RedisError:
        logger.warning("口味档案刷新失败:user_id=%s", user.id)
    return row

@book_router.get("/{id}/reviews",response_model=ReviewList)
def get_review(id:int,page: int = Query(1, ge=1),size: int = Query(20, ge=1, le=100),db:Session=Depends(get_db)):
    itm=db.get(Book,id)
    if itm is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,detail={"code": "NOT_FOUND", "message": "资源不存在"})
    rows=db.scalars(
    select(Review)
    .where(Review.book_id == id)
    .options(selectinload(Review.user))    # 一条 SQL 把这一页的评价人全捞回来
    .order_by(Review.created_at.desc())
    .order_by(Review.created_at.desc(), Review.id.desc())
    .limit(size)
    .offset((page - 1) * size)
    ).all()
    total = db.scalar(
    select(func.count())
    .select_from(Review)
    .where(Review.book_id == id)
    )
    return {"items":rows,"total":total}