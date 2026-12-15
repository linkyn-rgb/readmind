"""章节接口（第 7 步）。

契约正本 = 设计文档 §三 正文与进度：

    GET /books/{id}/chapters        → 章节目录（只有 seq + title，不含正文）
    GET /books/{id}/chapters/{seq}  → 单章正文（seq + title + content）

权限：目录不要求登录；正文要登录，且只有「借阅中」或「试读中」可读，
其余状态按设计文档 §0.5 返回 400 / 403（错误体 §0.8）。
"""
from fastapi import APIRouter,HTTPException,Depends,status,Query
from sqlalchemy.orm import Session
from sqlalchemy import select,func
from app.database import get_db
from app.models.Book import Book
from app.models.Chapter import Chapter
from app.Schemas.chapter import ChapterDetail,ChapterOut
from app.Schemas.shelf import progress_update,readinglogs_create
from app.models.User import User
from app.models.Shelf import user_book,Readinglogs
from app.core.permissions import ReadingState
from sqlalchemy.orm import selectinload   # 防 N+1 用的，目前还没接上
from app.core.dep import get_current_user
from sqlalchemy.orm import load_only
from app.core.permissions import get_reading_state
from datetime import datetime

router=APIRouter()

@router.get("/{id}/chapters",response_model=list[ChapterOut])
def chapters_list(id:int,db:Session=Depends(get_db)):
    """某本书的章节目录：按 seq 升序，不返回正文。"""
    if db.get(Book, id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="不存在此书")
    rows = db.scalars(
    select(Chapter)
    .options(load_only(Chapter.seq, Chapter.title))   # 目录不要正文：content 不查
    .where(Chapter.book_id == id)
    .order_by(Chapter.seq.asc())
    ).all()
    return rows
@router.get("/{id}/chapters/{seq}",response_model=ChapterDetail)
def chapter(id:int,seq:int,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    """单章正文：(book_id, seq) 唯一，查不到返回 404。

    seq 是「书内的第几章」，不是 chapters 表的主键 id —
    所以这里用 book_id + seq 两个条件查，不能 db.get(Chapter, seq)。
    """
    book=db.get(Book,id)
    if book is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    state = get_reading_state(db, user.id, id)
    if state == ReadingState.HALF_BOOK:
        raise HTTPException(
        status.HTTP_400_BAD_REQUEST,
        detail={"code": "BOOK_NO_CONTENT", "message": "这本书暂无正文"},
        )
    elif state == ReadingState.NOT_STARTED:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail={"code": "TRIAL_NOT_STARTED", "message": "还没开始试读，试读或借阅后可阅读"},
        )
    elif state == ReadingState.TRIAL_EXPIRED:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail={"code": "TRIAL_EXPIRED", "message": "试读已结束，借阅后可继续阅读"},
        )
    elif state == ReadingState.OVERDUE:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail={"code": "BORROW_OVERDUE", "message": "借阅已逾期，请先归还再借"},
        )
    elif state == ReadingState.RETURNED:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail={"code": "NOT_BORROWED", "message": "这本书没有借阅中，借阅后可继续阅读"},
        )
    row = db.scalar(
        select(Chapter).where(
            Chapter.book_id == id,
            Chapter.seq == seq,
        )
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,detail="章节不存在")
    return row

@router.post("/{id}/open")
def open_chapter(id:int,user:User=Depends(get_current_user),db:Session=Depends(get_db)):
    # 锁 book 行，避免并发试用。
    book = db.scalar(select(Book).where(Book.id == id).with_for_update())
    if book is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,detail="资源不存在")
    state = get_reading_state(db, user.id, id)
    if state == ReadingState.HALF_BOOK:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail={"code": "BOOK_NO_CONTENT", "message": "这本书暂无正文"},
        )
    elif state in (ReadingState.TRIAL_EXPIRED, ReadingState.OVERDUE, ReadingState.RETURNED):
        # 试读过期 / 逾期未还 / 借过已还 —— 试读机会都用掉了
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail={"code": "TRIAL_USED", "message": "这本书的试读机会已用掉"},
        )
    shelf_row = db.scalar(
    select(user_book).where(
        user_book.user_id == user.id,
        user_book.book_id == id,
        )
    )
    # 只有「从没试读过」才写库；试读中 / 借阅中都是幂等成功，一行不碰
    if state == ReadingState.NOT_STARTED:
        now=datetime.now()
        if shelf_row is None:
            shelf_row = user_book(
                user_id=user.id,
                book_id=id,
                trial_started_at=now,
                in_shelf=False,      # 试读行不进书架；已有行就保持原值
            )
            db.add(shelf_row)
        else:
            shelf_row.trial_started_at = now
        db.commit()
        db.refresh(shelf_row)   # 拿回自增 id / 默认值
    return {"trial_started_at": shelf_row.trial_started_at if shelf_row else None}

@router.put("/{id}/progress")
def progress(id:int,progress:progress_update,user:User=Depends(get_current_user),db:Session=Depends(get_db)):
    book = db.get(Book, id)
    if book is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,detail="资源不存在")
    # ── 资格：只有试读中 / 借阅中能写进度 ──────────────────────────
    state = get_reading_state(db, user.id, id)
    if state == ReadingState.HALF_BOOK:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail={"code": "BOOK_NO_CONTENT", "message": "这本书暂无正文"},
        )
    elif state == ReadingState.NOT_STARTED:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail={"code": "TRIAL_NOT_STARTED", "message": "还没开始试读，试读或借阅后可阅读"},
        )
    elif state == ReadingState.TRIAL_EXPIRED:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail={"code": "TRIAL_EXPIRED", "message": "试读已结束，借阅后可继续阅读"},
        )
    elif state == ReadingState.OVERDUE:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail={"code": "BORROW_OVERDUE", "message": "借阅已逾期，请先归还再借"},
        )
    elif state == ReadingState.RETURNED:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail={"code": "NOT_BORROWED", "message": "已归还，没有试读次数，借阅后可继续阅读"},
        )
    total = db.scalar(
    select(func.count())
    .select_from(Chapter)
    .where(Chapter.book_id == id)
    )
    if total<progress.seq:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,detail="章节序号超出范围")
    # ── 只增不减：seq 变大照写；同章只涨不降；seq 倒退整次忽略 ──────
    shelf_row = db.scalar(
        select(user_book).where(
            user_book.user_id == user.id,
            user_book.book_id == id,
        )
    )
    if shelf_row is None:
        # 状态说「试读中 / 借阅中」却没有行，属于数据漂移（借书和建行本该同事务）：补一行自愈
        shelf_row = user_book(
            user_id=user.id,
            book_id=id,
            in_shelf=True,
            trial_started_at=None,
            progress_seq=0,
            progress_ratio=0.0,
        )
        db.add(shelf_row)
    if progress.seq > shelf_row.progress_seq:
        shelf_row.progress_seq = progress.seq
        shelf_row.progress_ratio = progress.ratio
    elif progress.seq == shelf_row.progress_seq and progress.ratio > shelf_row.progress_ratio:
        shelf_row.progress_ratio = progress.ratio
    db.commit()
    db.refresh(shelf_row)
    return {"seq": shelf_row.progress_seq, "ratio": shelf_row.progress_ratio}

@router.post("/{id}/reading")
def reading_log(id:int,body:readinglogs_create,user:User=Depends(get_current_user),db:Session=Depends(get_db)):
    book = db.get(Book, id)
    if book is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,detail="资源不存在")
    # ── 资格：只有试读中 / 借阅中能上报阅读 ────────────────────────
    state = get_reading_state(db, user.id, id)
    if state == ReadingState.HALF_BOOK:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail={"code": "BOOK_NO_CONTENT", "message": "这本书暂无正文"},
        )
    elif state == ReadingState.NOT_STARTED:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail={"code": "TRIAL_NOT_STARTED", "message": "还没开始试读，试读或借阅后可阅读"},
        )
    elif state == ReadingState.TRIAL_EXPIRED:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail={"code": "TRIAL_EXPIRED", "message": "试读已结束，借阅后可继续阅读"},
        )
    elif state == ReadingState.OVERDUE:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail={"code": "BORROW_OVERDUE", "message": "借阅已逾期，请先归还再借"},
        )
    elif state == ReadingState.RETURNED:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail={"code": "NOT_BORROWED", "message": "已归还，没有试读次数，借阅后可继续阅读"},
        )
    seconds = int((body.ended_at - body.started_at).total_seconds())
    log = Readinglogs(
    user_id=user.id,          # token 来的
    book_id=id,               # 路径来的
    started_at=body.started_at,
    ended_at=body.ended_at,
    seconds=seconds,
    )                         # 服务端算
    db.add(log)
    db.commit()
    db.refresh(log)               # 拿回自增 id 
    return {"id": log.id, "seconds": log.seconds}