"""借阅接口（第 6 步）。

契约正本 = 设计文档 §三 借阅。四个接口：

    GET  /borrows              我的借阅流水（进行中在前，已归还在后）
    POST /borrows              借一本书（同一事务里自动把它加进书架）
    POST /borrows/{id}/renew   续借（无请求体，直接返回更新后的这条流水）
    POST /borrows/{id}/return  还书（无请求体，同上）

四个接口都要求登录：参数里的 user: User = Depends(get_current_user)。
查询条件一律带 user_id == user.id，所以只能看到 / 操作自己的流水。
"""
from fastapi import APIRouter,HTTPException,Depends,status,Query
from sqlalchemy.orm import Session
from sqlalchemy import select
from app.database import get_db
from app.models.BorrowRecord import BorrowRecord
from app.Schemas.borrow_record import borrowrecord_create,borrowrecord_out
from app.models.Book import Book
from app.models.User import User
from app.models.Shelf import user_book
from sqlalchemy.orm import selectinload   # 防 N+1 用的，目前还没接上
from app.core.dep import get_current_user
from app.core.redis import incr_borrow_rank, clear_taste_tags
from datetime import datetime,timedelta
from app.Schemas.borrow_record import borrowstatus
from redis.exceptions import RedisError
from app.models.Chapter import Chapter
import math
import logging
logger = logging.getLogger(__name__)
router=APIRouter()

def classify(row:BorrowRecord):
    """把一条借阅流水换算成 3 个「派生字段」。

    返回 (is_early_return, days_borrowed, status)，调用方按这个顺序解包。
    这三个值库里都没有列（设计文档 §二：表上只存数字，状态现算），
    所以每次出参都要重新算一遍，不能存下来。

    注意：函数里的局部变量 status 和文件顶部 import 的 fastapi.status 同名。
    局部变量只在本函数内遮蔽模块名，别处 status.HTTP_xxx 不受影响；
    但读代码时别被它绕进去。
    """
    now=datetime.now()            # 此刻（本地时间，和库里 borrowed_at/due_at 同一个钟）
    end=row.returned_at or now    # 已还 → 算到归还时刻；未还 → 算到此刻
    if row.returned_at is None:
        # 未归还只有两种状态：过了应还时刻 = 逾期，否则 = 借阅中
        if now>=row.due_at:
            status=borrowstatus.OVERDUE
        else:
            status=borrowstatus.BORROWING
        # math.ceil：不足一天按 1 天算（10-29 你定的口径）
        days_borrowed = math.ceil((end - row.borrowed_at).total_seconds() / 86400)
        is_early_return=False     # 还没还，「提前归还」无从谈起
    else:
        days_borrowed= math.ceil((end - row.borrowed_at).total_seconds() / 86400)
        status=borrowstatus.RETURNED
        is_early_return=row.returned_at<row.due_at   # 归还时刻早于应还时刻才算提前
    return (is_early_return,days_borrowed,status)

@router.get("/",response_model=list[borrowrecord_out])
def get_borrows(user:User=Depends(get_current_user),db:Session=Depends(get_db)):
    """我的借阅流水：先拼「进行中」，再拼「已归还」。

    - 进行中（returned_at 为空）：按 due_at 升序 —— 快到期的排前面；
    - 已归还：按 returned_at 降序 —— 最近还的排前面。
    两段共用一个 base 查询（已经 where 了 user_id），只是条件相反。

    response_model 是 list[borrowrecord_out]；但 schema 里那 3 个派生字段
    在 ORM 行上不存在，所以不能直接 return ORM 列表 ——
    先 model_validate 成 schema 实例，再把 classify 算出的值补进去。
    """
    out=[]
    base = (select(BorrowRecord)
            .where(BorrowRecord.user_id == user.id)          # 只查自己
            .options(selectinload(BorrowRecord.book)))       # 预加载书，防 N+1
    borrowing = db.scalars(
        base.where(BorrowRecord.returned_at.is_(None))
            .order_by(BorrowRecord.due_at.asc())             # 进行中：按到期升序
    ).all()
    for r in borrowing:
        br=classify(r)
        item = borrowrecord_out.model_validate(r)
        item.is_early_return,item.days_borrowed,item.status=br   # 按 classify 的返回顺序解包
        out.append(item)
    returned = db.scalars(
        base.where(BorrowRecord.returned_at.is_not(None))
            .order_by(BorrowRecord.returned_at.desc())       # 已归还：按归还时间降序
    ).all()
    for r in returned:
        br=classify(r)
        item = borrowrecord_out.model_validate(r)
        item.is_early_return,item.days_borrowed,item.status=br
        out.append(item)
    return out


@router.post("/",response_model=borrowrecord_out)
def post_borrow(data:borrowrecord_create,user:User=Depends(get_current_user),db:Session=Depends(get_db)):
    """借书：校验 → 建流水 → 把书加进书架 → 同一事务提交。

    入参只有 book_id 和 days（days 被 Literal[3,7,14,30] 卡死）。
    其余字段全部服务端生成，客户端传不进来。

    错误：
        409  这本书我已经借着没还（同一本书同时只能有一条未还流水）
        404  书不存在
    借书顺带把书加进书架（in_shelf=True）：书架行有就复用/置真，没有就新建。
    """
    now=datetime.now()
    # 锁 book 行，避免并发重复借阅。
    book = db.scalar(select(Book).where(Book.id == data.book_id).with_for_update())
    if book is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,detail="不存在此书")
    # ⑵ 同一本书不能同时借两次：查「我 + 这本书 + 没还」的流水
    row=db.scalar(select(BorrowRecord).where(BorrowRecord.book_id==data.book_id,BorrowRecord.user_id==user.id).where(BorrowRecord.returned_at.is_(None)))
    if row is not None:
        raise HTTPException(status.HTTP_409_CONFLICT,detail="本书已借阅")
    # 半本书不能借。
    if db.scalar(select(Chapter.id).where(Chapter.book_id==data.book_id).limit(1)) is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail={"code": "BOOK_NO_CONTENT", "message": "这本书暂无正文"},
        )
    # ⑶ 建流水：due_at 必须服务端算，绝不能让客户端传到期日
    borrow=BorrowRecord(
    user_id=user.id,                          # 依赖给的 User 对象 → 取 id
    book_id=data.book_id,                     # 表单里的书号
    borrowed_at=now,                          # 借出时刻
    due_at=now + timedelta(days=data.days),   # 到期 = 借出 + N 天
    renew_count=0,                            # 新借的，没续过
    )
    # ⑷ 借阅和书架必须在同一个事务里提交：借成了书却没进书架 = 脏数据。
    #    这里只改对象、都攒着，最后统一 commit。
    shelf_row = db.scalar(select(user_book)
                      .where(user_book.user_id == user.id,
                             user_book.book_id == data.book_id))
    if shelf_row is None:
        # 从没碰过这本书：新建一行，直接标记为在书架
        shelf_row = user_book(user_id=user.id, book_id=data.book_id,
                          in_shelf=True, added_at=now,
                          progress_seq=0, progress_ratio=0.0)
        db.add(shelf_row)
    elif not shelf_row.in_shelf:
        # 以前试读过 / 移出过书架：行还在，把 in_shelf 置真复用，别插第二行
        shelf_row.in_shelf = True
        if shelf_row.added_at is None:
            shelf_row.added_at = now
    # ⑸ 兜底校验借期。其实 borrowrecord_create 的 Literal 已经在进函数前 422 挡过，
    #    正常走不到 else；保留它是为了万一以后改 schema 忘了这里。
    if data.days in [3,7,14,30]:
        db.add(borrow)
        db.commit()          # 流水 + 书架行在同一个事务里落库
        db.refresh(borrow)   # commit 后对象过期，重读拿到自增 id / 库里的值
    else:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT,detail="请重新选择")
    try:
        incr_borrow_rank(borrow.book_id)
    except RedisError:
        logger.warning("借阅榜计数失败:book_id=%s", borrow.book_id)
    # 口味档案刷新点（10.2）：借书后口味变了，删缓存、下次请求重算
    try:
        clear_taste_tags(user.id)
    except RedisError:
        logger.warning("口味档案刷新失败:user_id=%s", user.id)
    # ⑹ 出参：先转 schema，再补三个派生字段（和 GET 同一套写法）
    br=classify(borrow)
    item = borrowrecord_out.model_validate(borrow)
    item.is_early_return,item.days_borrowed,item.status=br
    return item

@router.post("/{id}/renew",response_model=borrowrecord_out)
def renew_book(id:int,user:User=Depends(get_current_user),db:Session=Depends(get_db)):
    """续借：把 due_at 往后推，renew_count +1。

    只有同时满足下面两条才给续：
        1) 续借次数还没到 3（renew_count < 3）；
        2) 距离逾期不超过 12 小时（datetime.now() - due_at < 12h；
           注意这个差是「现在减到期」，没逾期时是负数，也满足）。
    已归还的书不能再续。

    错误：
        404  流水不存在，或不是自己的
        409  已归还 / 续借次数满 3 / 逾期超过 12 小时

    实现细节：续借一律在 due_at 上 +30 天 —— 这是定好的续借规则，
    和当初借的 3/7/14/30 天无关，不是临时占位。
    """
    # 查询同时带 id 和 user_id：别人的流水查出来就是 None，直接 404（不泄露存在性）
    # 锁流水，避免并发续借。
    row = db.scalar(
    select(BorrowRecord).where(
        BorrowRecord.id == id,
        BorrowRecord.user_id == user.id,
        ).with_for_update()
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,detail="找不到此书")
    if row.returned_at is None:
        if datetime.now()-row.due_at<timedelta(hours=12) and row.renew_count<3:
            row.due_at = row.due_at + timedelta(days=30)
            row.renew_count = row.renew_count + 1
            db.commit()
            db.refresh(row)
            # 派生字段要按续借后的新 due_at 重算，不能沿用旧值
            br=classify(row)
            item = borrowrecord_out.model_validate(row)
            item.is_early_return,item.days_borrowed,item.status=br
            return item
        else:
            raise HTTPException(status.HTTP_409_CONFLICT,detail="逾期超12小时或续借次数超过三次,请重新借阅")
    else:
        raise HTTPException(status.HTTP_409_CONFLICT,detail="已归还，请重新借阅")
@router.post("/{id}/return",response_model=borrowrecord_out)
def return_book(id:int,user:User=Depends(get_current_user),db:Session=Depends(get_db)):
    """还书：把 returned_at 填成此刻。

    只允许还「还没还」的那一条；已经还过再还 → 409。
    提前归还也照常写 returned_at，是否提前由 classify 比较
    returned_at 和 due_at 现算（is_early_return），表上不存这个布尔值。

    错误：
        404  流水不存在，或不是自己的
        409  已经还过了
    """
    # 锁流水，避免并发重复还书。
    row = db.scalar(
    select(BorrowRecord).where(
        BorrowRecord.id == id,
        BorrowRecord.user_id == user.id,
        ).with_for_update()
    )
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND,detail="未找到此书")
    if row.returned_at is None:
        row.returned_at = datetime.now()
        db.commit()
        db.refresh(row)
        # 口味档案刷新点（10.2）：还书后口味变了，删缓存、下次请求重算
        try:
            clear_taste_tags(user.id)
        except RedisError:
            logger.warning("口味档案刷新失败:user_id=%s", user.id)
        br=classify(row)          # 归还后 status 应该是 RETURNED
        item = borrowrecord_out.model_validate(row)
        item.is_early_return,item.days_borrowed,item.status=br
        return item
    else:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="已经还过了")
