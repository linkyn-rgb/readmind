"""用户路由（第 5 步）：我的书架。

挂载前缀在 main.py：prefix="/user"，所以实际路径是 /user/books、/user/books/{book_id}。
（文件顶部原来写的 /user/stats 还没做。）

三个接口都要求登录，且只操作自己的数据：user: User = Depends(get_current_user)。
"""
from fastapi import APIRouter,HTTPException,Depends,status
from sqlalchemy.orm import Session
from sqlalchemy import select, or_
from app.database import get_db
from app.models.Shelf import user_book, Readinglogs
from app.models.User import User
from app.models.Book import Book
from app.models.Chapter import Chapter
from app.models.BorrowRecord import BorrowRecord
from app.Schemas.shelf import user_book_out, shelfsection   # 枚举住在 schema 里，这里只引用
from sqlalchemy.orm import selectinload   # 防 N+1 用的，目前还没接上
from app.core.dep import get_current_user
from datetime import datetime, timezone
from sqlalchemy import func
router=APIRouter()
@router.get("/books",response_model=list[user_book_out])
def user_book_list(section:shelfsection | None=None,include_trials:bool=False,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    """我的书架：按四区过滤并排序；include_trials=true 时附带试读行。"""
    stmt = (
        select(user_book)
        .where(user_book.user_id == user.id)
        .options(selectinload(user_book.book))
        .order_by(user_book.added_at.desc())
    )
    if include_trials:
        stmt = stmt.where(or_(user_book.in_shelf.is_(True), user_book.trial_started_at.is_not(None)))
    else:
        stmt = stmt.where(user_book.in_shelf.is_(True))
    stm = db.scalars(stmt).all()
    book_ids = [r.book_id for r in stm]
    now = datetime.now()

    # 每本书总章数。
    total = dict(
        db.execute(
            select(Chapter.book_id, func.count())
            .where(Chapter.book_id.in_(book_ids))
            .group_by(Chapter.book_id)
        ).all()
    )
    # 未还且未到期才算在读。
    active_book_ids = set(
        db.scalars(
            select(BorrowRecord.book_id).where(
                BorrowRecord.user_id == user.id,
                BorrowRecord.book_id.in_(book_ids),
                BorrowRecord.returned_at.is_(None),
                BorrowRecord.due_at > now,
            )
        ).all()
    )

    # 在读 / 已读完按累计阅读秒数排。
    reading_totals = dict(
        db.execute(
            select(Readinglogs.book_id, func.sum(Readinglogs.seconds))
            .where(Readinglogs.user_id == user.id)
            .group_by(Readinglogs.book_id)
        ).all()
    )
    # 暂停区：未还的取应还时间，已还的取归还时间。
    unreturned_due: dict[int, datetime] = {}
    returned_at: dict[int, datetime] = {}
    if book_ids:
        for borrow in db.scalars(
            select(BorrowRecord).where(
                BorrowRecord.user_id == user.id,
                BorrowRecord.book_id.in_(book_ids),
            )
        ).all():
            if borrow.returned_at is None:
                current = unreturned_due.get(borrow.book_id)
                unreturned_due[borrow.book_id] = (
                    max(current, borrow.due_at) if current is not None else borrow.due_at
                )
            else:
                current = returned_at.get(borrow.book_id)
                returned_at[borrow.book_id] = (
                    max(current, borrow.returned_at) if current is not None else borrow.returned_at
                )

    def _timestamp(value: datetime | None) -> float:
        """统一转时间戳，避免 aware / naive 时间直接比较。"""
        return value.timestamp() if value is not None else 0.0

    groups: dict[shelfsection, list[tuple[user_book, user_book_out]]] = {
        section_value: [] for section_value in (
            shelfsection.WISH,
            shelfsection.READING,
            shelfsection.FINISHED,
            shelfsection.PAUSED,
        )
    }
    trial_rows: list[tuple[user_book, user_book_out]] = []
    for row in stm:
        sec = classify(row, total.get(row.book_id, 0), row.book_id in active_book_ids)
        if sec is None:
            if include_trials and section is None and not row.in_shelf and row.trial_started_at is not None:
                item = user_book_out.model_validate(row)
                item.section = None
                trial_rows.append((row, item))
            continue
        if section is not None and sec != section:
            continue
        item = user_book_out.model_validate(row)
        item.section = sec
        groups[sec].append((row, item))

    for sec, rows in groups.items():
        if sec == shelfsection.WISH:
            rows.sort(
                key=lambda pair: (_timestamp(pair[0].added_at), pair[0].book_id),
                reverse=True,
            )
        elif sec in (shelfsection.READING, shelfsection.FINISHED):
            rows.sort(
                key=lambda pair: (
                    -int(reading_totals.get(pair[0].book_id, 0) or 0),
                    pair[0].book.title or "",
                    pair[0].book_id,
                )
            )
        else:  # PAUSED
            rows.sort(
                key=lambda pair: (
                    _timestamp(
                        unreturned_due.get(pair[0].book_id)
                        or returned_at.get(pair[0].book_id)
                    ),
                    pair[0].book_id,
                ),
                reverse=True,
            )

    # 按四区固定顺序输出，试读行放在最后。
    order = (
        shelfsection.WISH,
        shelfsection.READING,
        shelfsection.FINISHED,
        shelfsection.PAUSED,
    )
    trial_rows.sort(
        key=lambda pair: _timestamp(pair[0].trial_started_at),
        reverse=True,
    )
    return [item for sec in order for _, item in groups[sec]] + [item for _, item in trial_rows]
def classify(row:user_book, total: int, has_active_borrow: bool):
    """根据进度判断这本书属于书架哪个区（四区全现算，库里不存）。

    三个参数都由调用方算好传进来，函数本身不碰库：
        row                 user_book 行，只用 in_shelf / progress_seq 两个字段
        total               这本书的章节总数；书架里理论上没有半本书（加书架时已拦 400），
                            真出现就按 0 走 → 落到「想读」，不崩
        has_active_borrow   「借阅中」= 未归还（returned_at 为空）且未到期（due_at > 现在）；
                            逾期未还**不算**，正文已经读不了，跟提前还了一样归「读过没读完」

    判断顺序（先完成度，再看借阅）：
        in_shelf = False          → None      不在书架，不属于任何区
        progress_seq == 0         → WISH      想读
        progress_seq == total     → FINISHED  已读完（口径：到最后一章即算读完，不看 progress_ratio）
        0 < seq < total，有借阅中  → READING   在读
        0 < seq < total，无借阅中  → PAUSED    读过但没读完（含已归还、逾期未还）
        seq > total（脏数据）      → None      兜底，别让它静默混进某个区

    契约正本 = 设计文档 §二 user_books「书架四个区怎么算」。
    """
    if not row.in_shelf:
        return None
    if row.progress_seq==0:
        return shelfsection.WISH
    if row.progress_seq==total :
        return shelfsection.FINISHED
    if total>row.progress_seq :
        if has_active_borrow:
            return shelfsection.READING
        else:
            return shelfsection.PAUSED
    else:
        return None
    
@router.post("/books/{book_id}",response_model=user_book_out)
def user_book_create(book_id:int,user:User=Depends(get_current_user),db:Session=Depends(get_db)):
    """把书加入书架。"""
    res=db.get(Book,book_id)
    if res is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,detail="找不到此书")
    # 半本书不能加入书架。
    if db.scalar(select(Chapter.id).where(Chapter.book_id==book_id).limit(1)) is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail={"code": "BOOK_NO_CONTENT", "message": "这本书暂无正文"},
        )
    # 先查「我 + 这本书」这一行：书架是 user_id × book_id 唯一，所以最多一行
    row=db.scalar(select(user_book).where(user_book.book_id==book_id).where(user_book.user_id==user.id))
    if row is None:
        row=user_book(
            user_id=user.id,
            book_id=book_id,
            in_shelf=True,                         # 加入书架这个动作本身就等于 True
            added_at=datetime.now(timezone.utc),   # NOT NULL，必须给；UTC + aware
            progress_seq=0,                        # NOT NULL，一章没读
            progress_ratio=0.0,                    # NOT NULL
        )
        db.add(row)
    elif not row.in_shelf:
        # 以前试读 / 移出过：行还在，复用，不插第二行（唯一约束也会拦）
        row.in_shelf=True
        if row.added_at is None:
            row.added_at = datetime.now(timezone.utc)
    else:
        raise HTTPException(status.HTTP_409_CONFLICT,detail="已存在此书")
    db.commit()                                    # 插和改共用这一条尾巴
    db.refresh(row)
    return row                                     # 出参是单个，不是 list

@router.delete("/books/{book_id}",status_code=status.HTTP_204_NO_CONTENT)
def delete_book(book_id:int,user:User=Depends(get_current_user),db:Session=Depends(get_db)):
    """移出书架（软删除）。"""
    row=db.scalar(select(user_book).where(user_book.user_id==user.id).where(user_book.book_id==book_id))
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,detail="资源不存在")
    if not row.in_shelf:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="书架里没有这本书")
    # 在借或已有进度时不能移出。
    active=db.scalar(
        select(BorrowRecord.id)
        .where(
            BorrowRecord.user_id==user.id,
            BorrowRecord.book_id==book_id,
            BorrowRecord.returned_at.is_(None),
        )
        .limit(1)
    )
    if active is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail={"code": "SHELF_IS_BORROWING", "message": "这本书正在借阅中，无法移出书架"},
        )
    if row.progress_seq>0 or row.progress_ratio>0:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail={"code": "SHELF_HAS_PROGRESS", "message": "这本书已有阅读进度，无法移出书架"},
        )
    row.in_shelf=False
    db.commit()