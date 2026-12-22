"""统计路由（第 11 步）：阅读统计页的数据源。

挂载在 main.py：prefix="/user"，所以真实路径是 /user/stats。
第 11 步三块：11.1 GET /user/stats（本文件）→ 11.2 GET /user/stats/monthly → 11.3 书架四区排序。

口径（12-10 拍定，见设计文档 §7.6）：
- total_seconds     = reading_logs.seconds 求和（全部历史）
- reading_days      = 有阅读记录的天数，按天去重（全部历史）
- finished_books    = user_books.progress_seq == 该书总章数（半本书 total=0，不算）
- reading_books     = 书架里（in_shelf=true）、0 < progress_seq < 总章数 的书数
- avg_rating        = 自己 reviews.rating 的平均值，没有评价 → null
- review_count      = 评价条数
- radar             = 五个父类的累计阅读秒数（书挂子类，往上归父类）
"""
import calendar
from datetime import date, datetime

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.dep import get_current_user
from app.database import get_db
from app.models import Category, Chapter, Readinglogs, Review, User, book_categories, user_book
from app.Schemas.shelf import readinglogs_out
from app.Schemas.stats import DailySeconds, MonthlyStatsOut, RadarItem, UserStatsOut

router = APIRouter()


@router.get("/reading-logs", response_model=list[readinglogs_out])
def user_reading_logs(
    year: int | None = Query(default=None, ge=2000, le=2100),
    limit: int | None = Query(default=None, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """返回本人的阅读流水，可按年份过滤，支持可选分页。"""
    stmt = (
        select(Readinglogs)
        .where(Readinglogs.user_id == user.id)
        .options(selectinload(Readinglogs.book))
        .order_by(Readinglogs.started_at, Readinglogs.id)
    )
    if year is not None:
        stmt = stmt.where(
            Readinglogs.started_at >= datetime(year, 1, 1),
            Readinglogs.started_at < datetime(year + 1, 1, 1),
        )
    if limit is not None:
        stmt = stmt.limit(limit)
    if offset:
        stmt = stmt.offset(offset)
    return db.scalars(stmt).all()


@router.get("/stats", response_model=UserStatsOut)
def user_stats(db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    """当前用户的阅读统计（仅本人）：五项 KPI + 五维图。

    组装顺序建议：
        0. 总章数子查询（读完 / 在读两条都要用）
        1. 时长 + 天数 一条
        2. 读完本数
        3. 在读本数
        4. 平均分 + 条数
        5. 五维图：按父类聚合的秒数 + 五个父类的 id/name
        6. 拼 UserStatsOut 返回
    """
    book_total = (
    select(Chapter.book_id.label("book_id"), func.count().label("cnt"))
    .group_by(Chapter.book_id)
    .subquery()
    )
    total_seconds, reading_days = db.execute(
    select(
        func.coalesce(func.sum(Readinglogs.seconds), 0),
        func.count(func.distinct(func.date(Readinglogs.started_at))),
    ).where(Readinglogs.user_id == user.id)
    ).one()
    finished_books = db.scalar(
    select(func.count())
    .select_from(user_book)
    .join(book_total, book_total.c.book_id == user_book.book_id)
    .where(
        user_book.user_id == user.id,
        user_book.progress_seq == book_total.c.cnt,
        )
    )
    reading_books = db.scalar(
    select(func.count())
    .select_from(user_book)
    .join(book_total, book_total.c.book_id == user_book.book_id)
    .where(
        user_book.user_id == user.id,
        user_book.in_shelf.is_(True),
        user_book.progress_seq > 0,
        user_book.progress_seq < book_total.c.cnt,
    )
    )
    avg_rating, review_count = db.execute(
    select(func.avg(Review.rating), func.count(Review.id))
    .where(Review.user_id == user.id)
    ).one()
    radar_seconds = dict(db.execute(
    select(
        func.coalesce(Category.parent_id, Category.id),
        func.sum(Readinglogs.seconds),
    )
    .select_from(Readinglogs)
    .join(book_categories, book_categories.c.book_id == Readinglogs.book_id)
    .join(Category, Category.id == book_categories.c.category_id)
    .where(Readinglogs.user_id == user.id)
    .group_by(func.coalesce(Category.parent_id, Category.id))
    ).all())
    root_rows = db.execute(
    select(Category.id, Category.name)
    .where(Category.parent_id.is_(None))
    .order_by(Category.id)
    ).all()
    radar=[]
    for cid,name in root_rows:
        seconds=radar_seconds.get(cid, 0)
        items=RadarItem(category_id=cid, name=name, seconds=int(seconds))
        radar.append(items)
    ri=UserStatsOut(total_seconds=int(total_seconds),
                    radar=radar,
                    finished_books=finished_books,
                    reading_books=reading_books,
                    avg_rating=avg_rating,
                    review_count=review_count,reading_days=reading_days)
    return ri


@router.get("/stats/monthly", response_model=MonthlyStatsOut)
def user_monthly_stats(
    year: int = Query(ge=2000, le=2100, description="年份，如 2026"),
    month: int = Query(ge=1, le=12, description="月份 1–12"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """返回某月每天的阅读时长。"""
    # 按本地 naive 时间划分月份。
    start = datetime(year, month, 1)
    end = datetime(year + 1, 1, 1) if month == 12 else datetime(year, month + 1, 1)

    # MySQL / SQLite 的 date() 返回类型不同，这里统一转换。
    rows = db.execute(
        select(func.date(Readinglogs.started_at), func.sum(Readinglogs.seconds))
        .where(
            Readinglogs.user_id == user.id,
            Readinglogs.started_at >= start,
            Readinglogs.started_at < end,
        )
        .group_by(func.date(Readinglogs.started_at))
    ).all()
    seconds_map: dict[date, int] = {}
    for day_value, seconds in rows:
        if isinstance(day_value, str):
            day_value = datetime.strptime(day_value, "%Y-%m-%d").date()
        seconds_map[day_value] = int(seconds or 0)

    _, days_in_month = calendar.monthrange(year, month)
    days = [
        DailySeconds(
            date=date(year, month, day),
            seconds=seconds_map.get(date(year, month, day), 0),
        )
        for day in range(1, days_in_month + 1)
    ]
    return MonthlyStatsOut(
        year=year,
        month=month,
        total_seconds=sum(day.seconds for day in days),
        days=days,
    )
