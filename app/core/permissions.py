"""阅读资格判断（第 7 步）。

这个文件只回答一件事：**当前用户对这本书处于什么状态**。
它不碰 HTTP、不写库、不抛 HTTPException —— 路由拿到状态后，
自己决定是放行还是抛 403 / 400。

状态与设计文档 §0.5 阅读资格矩阵一一对应：

    HALF_BOOK       chapters 里这本书 0 行
    NOT_STARTED     登录了，没借过，也没点过试读
    TRIAL_ACTIVE    试读过，24 小时内，且从没借过
    TRIAL_EXPIRED   试读过，超过 24 小时，且从没借过
    BORROWING       有未还借阅，且现在还没到 due_at
    OVERDUE         有未还借阅，且已经过了 due_at
    RETURNED        借过、当前没有未还（包括已归还）

判断顺序的口诀：**半本 > 借阅 > 试读**。
借阅记录一旦存在，试读状态就不参与判断（借过不再给试读）。
"""
from datetime import datetime, timedelta
from enum import StrEnum

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.BorrowRecord import BorrowRecord
from app.models.Chapter import Chapter
from app.models.Shelf import user_book


class ReadingState(StrEnum):
    """「我和这本书」的七种状态。只描述事实，不描述能不能读。"""

    HALF_BOOK = "half_book"          # 半本书：chapters 里这本书没有行
    NOT_STARTED = "not_started"      # 没试读、没借过
    TRIAL_ACTIVE = "trial_active"    # 试读中（24 小时内，且从没借过）
    TRIAL_EXPIRED = "trial_expired"  # 试读过期（超过 24 小时，且从没借过）
    BORROWING = "borrowing"          # 借阅中（未还，且未到期）
    OVERDUE = "overdue"              # 逾期未还
    RETURNED = "returned"            # 借过、当前没有未还（已归还）


def get_reading_state(
    db: Session,
    user_id: int,
    book_id: int,
    now: datetime | None = None,
) -> ReadingState:
    """算出当前用户对这本书的状态。

    参数：
        db       当前请求的 Session（只读，不改任何行）
        user_id  从 token 拿到的用户 id（绝不从请求体收）
        book_id  目标书
        now      判断时刻；不传就取一次 datetime.now()。
                 **只在函数开头取一次**，后面都用它，别在各分支里再取。

    三样东西已经查好，你只需要补判断：
        1. 这本书有没有正文（取一条 Chapter 的 id 就够，不用 count）
        2. 我和这本书的全部 BorrowRecord（一次取回，别分三次查）
        3. 我和这本书的 user_book 行（可能不存在；存在就看 trial_started_at）

    判断顺序：半本 > 借阅 > 试读（详见模块顶部）。

    ⚠️ 本函数不判断「书是否存在」：书不存在和半本书都查不到章节。
       调用方要先 `db.get(Book, book_id)` 判 404，再调本函数；
       否则打错 book_id 也会被当成半本书返回 400。
    """
    now = now or datetime.now()

    # ── 1. 这本书有没有正文 ──────────────────────────────────────────────
    # 取一条 Chapter.id 就够；不要 count，也不要 db.get(Chapter, ...)。
    first_chapter_id = db.scalar(
        select(Chapter.id)
        .where(Chapter.book_id == book_id)
        .limit(1)
    )
    if first_chapter_id is None:
        return ReadingState.HALF_BOOK
    # ── 2. 我和这本书的全部借阅记录 ──────────────────────────────────────
    # 一次取回来，在内存里分「有未还 / 只有已还」。
    borrow_rows = db.scalars(
        select(BorrowRecord).where(
            BorrowRecord.user_id == user_id,
            BorrowRecord.book_id == book_id,
        )
    ).all()
    unreturned = next(
        (r for r in borrow_rows if r.returned_at is None),
        None,
    )
    if unreturned is not None:
        if unreturned.due_at <= now:
            return ReadingState.OVERDUE
        return ReadingState.BORROWING
    if borrow_rows:
        return ReadingState.RETURNED

    # ── 3. 从没借过，才看试读；user_book 行可能不存在 ────────────────────
    shelf_row = db.scalar(
        select(user_book).where(
            user_book.user_id == user_id,
            user_book.book_id == book_id,
        )
    )

    if shelf_row is None or shelf_row.trial_started_at is None:
        return ReadingState.NOT_STARTED
    if shelf_row.trial_started_at+timedelta(hours=24)<=now:
        return ReadingState.TRIAL_EXPIRED
    else:
        return ReadingState.TRIAL_ACTIVE


def progress_fraction(seq: int, ratio: float, total_chapters: int) -> float:
    """把「当前章 + 章内位置」换算成全书进度，返回 0.0 ~ 1.0。

    seq             当前所在章序号，从 1 开始；0 = 没开始读
    ratio           这一章读到哪儿，0 ~ 1
    total_chapters  这本书的章节总数（chapters 表里 book_id 的行数）

    公式：(seq - 1 + ratio) / total_chapters

    纯计算：不查库、不抛 HTTP、不写库。
    ⚠️ 半本书由调用方先用 get_reading_state() 判 400；这里只保证不除零。
    """
    # 1) 没章节 / 没开始读 → 0.0
    if total_chapters <= 0 or seq <= 0:
        return 0.0

    # 2) 按公式算（注意是 seq - 1）
    fraction: float = (seq - 1 + ratio) / total_chapters   # TODO 你填

    # 3) 脏数据兜底：夹回 [0, 1]
    if fraction<0:
        return 0.0
    elif fraction>1:
        return 1.0
    else:
        return fraction          # TODO 你填
    