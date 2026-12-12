"""用户路由（第 5 步）：我的书架。

挂载前缀在 main.py：prefix="/user"，所以实际路径是 /user/books、/user/books/{book_id}。
（文件顶部原来写的 /user/stats 还没做。）

三个接口都要求登录，且只操作自己的数据：user: User = Depends(get_current_user)。
"""
from fastapi import APIRouter,HTTPException,Depends,status
from sqlalchemy.orm import Session
from sqlalchemy import select
from app.database import get_db
from app.models.Shelf import user_book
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
def user_book_list(section:shelfsection | None=None,db:Session=Depends(get_db),user:User=Depends(get_current_user)):
    """我的书架：返回当前用户「在书架」的书，?section= 可按四区过滤。

    section 是可选枚举（wish / reading / finished / paused）；
    FastAPI 会在进函数前把 ?section=abc 这类非法值拦成 422。
    """

    # ── 怎么读这一大串：它是在「描述查询」，还没有执行 ──────────────────────
    # select(user_book)   → 我要 user_book 这张表的行（整行对象，不是单列）
    # .where(...)         → 加筛选条件，可以串多个，之间是 AND
    # .options(...)       → 加载策略，不改变查出什么行，只改变"关联数据怎么取"
    # .order_by(...)      → 排序
    # 真正发 SQL 的是最后那一句 .all()（db.scalars 只是把结果流变成可迭代）
    stm=db.scalars(select(user_book)
    .where(user_book.user_id == user.id)            # 只查自己：user 来自 token（Depends），别人的书架碰不到
    .where(user_book.in_shelf.is_(True))            # 只要在书架的；试读过的行在表里但 in_shelf=False，书架不该出现
    .options(selectinload(user_book.book))          # 预加载书：先一条 SQL 把相关 Book 全捞回来，避免"每行再查一次"（N+1）
    .order_by(user_book.added_at.desc())            # 最近加入的排前面（想读区的顺序；在读/已读完以后按时长排）
    ).all()                                         # scalars 给结果流，.all() 才真正执行 SQL 并变成 list
    book_ids = [r.book_id for r in stm]
    now = datetime.now()
    # 可选过滤：section 已被 FastAPI 解析成枚举，传 ?section=abc 在进函数前就 422 了。
    # 注意这是"先把行全取回来，再在 Python 里筛"——因为"属于哪个区"没有存成字段，只能现算。
    total=dict(db.execute(
    select(Chapter.book_id, func.count())
    .where(Chapter.book_id.in_(book_ids))
    .group_by(Chapter.book_id)
    ).all())
    active_book_ids = set(db.scalars(
    select(BorrowRecord.book_id).where(
        BorrowRecord.user_id == user.id,
        BorrowRecord.book_id.in_(book_ids),
        BorrowRecord.returned_at.is_(None),
        BorrowRecord.due_at > now,
    )
).all())
    out = []
    for r in stm:
        sec = classify(r, total.get(r.book_id, 0), r.book_id in active_book_ids)                       # 每行只算一次区名
        if section is not None and sec != section: # 传了区、又不是这个区 → 跳过
            continue
        item = user_book_out.model_validate(r)     # ORM 对象 → schema 实例
        item.section = sec                         # 填区名
        out.append(item)
    # 返回 schema 实例列表：每行已带 section，response_model 只输出声明的字段
    return out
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
    """把一本书加入书架。

    行为分三种：
        - 这行不存在         → 新建（in_shelf=True，added_at=此刻）
        - 行存在但不在书架   → 复用这一行，只把 in_shelf 置真（保留阅读进度）
        - 行存在且已在书架   → 409，不重复加

    书不存在 → 404。
    """
    res=db.get(Book,book_id)
    if res is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,detail="找不到此书")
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
    """把一本书移出书架（不是删库里的书）。

    返回 204 No Content，没有响应体。
    这段逻辑和设计文档还不完全一致，现状是：
        - 行不存在       → 404
        - 不在书架       → 404
        - 已经有阅读进度 → 409「已读，无法删除」
        - 否则           → 真删这一行（db.delete）
    ⚠️ 设计文档里书架行是「永不删」的（试读凭证也跟着这行），
    以后可能该改成只把 in_shelf 置 False，而不是 db.delete。
    """
    row=db.scalar(select(user_book).where(user_book.user_id==user.id).where(user_book.book_id==book_id))
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,detail="此书不存在")
    if not row.in_shelf:
        raise HTTPException(404, detail="书架里没有这本书")
    if row.progress_seq>0 or row.progress_ratio>0:
        raise HTTPException(status.HTTP_409_CONFLICT,detail="已读，无法删除")
    db.delete(row)
    db.commit()