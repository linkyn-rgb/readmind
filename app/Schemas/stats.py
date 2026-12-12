"""阅读统计的出入参（第 11 步 11.1）。

`GET /user/stats` 一次给齐统计页要的数字：
五项 KPI（时长 / 天数 / 读完 / 在读 / 平均分）+ 五维图。

五维图 = 五个父类（种子数据里 parent_id 为空的那五个：感情 / 科幻 / 悬疑 / 历史 / 幻想）
各自的累计阅读时长；书挂在子类上，往上归到父类。
"""
from datetime import date

from pydantic import BaseModel


class RadarItem(BaseModel):
    """五维图的一个轴。"""
    category_id: int          # 父类 id（categories 表里 parent_id 为空的五个之一）
    name: str                 # 父类名字
    seconds: int              # 这个父类下（含所有子类）的累计阅读秒数；没读过 = 0


class UserStatsOut(BaseModel):
    """统计页顶部那排数字 + 五维图（12-10 拍定的五项口径）。"""
    total_seconds: int        # 累计阅读时长（秒，全部历史）
    reading_days: int         # 有阅读记录的天数（按天去重，全部历史）
    finished_books: int       # 读完的书数（进度到最后一章；半本书 total=0，不算）
    reading_books: int        # 在读的书数（书架里、0 < 进度 < 总章数）
    avg_rating: float | None  # 自己打过的平均分；一条评价都没有 → null
    review_count: int         # 评价条数（平均分要配着条数看才有意义）
    radar: list[RadarItem]    # 五维图，固定 5 条、按父类 id 升序


class DailySeconds(BaseModel):
    """11.2 月度统计里的一天。"""
    date: date                # 本地日期（序列化成 "2026-12-01"）
    seconds: int              # 当天累计阅读秒数；没读 = 0


class MonthlyStatsOut(BaseModel):
    """11.2 月度阅读：请求那个月的每一天，缺的补 0。"""
    year: int
    month: int
    total_seconds: int                 # 当月合计（= days 里 seconds 之和）
    days: list[DailySeconds]           # 当月 28–31 条，按日期升序
