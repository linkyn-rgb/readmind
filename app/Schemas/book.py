"""图书相关 Schema。"""
from pydantic import BaseModel,ConfigDict,Field
from app.Schemas.categoryout import Categoryout
from app.Schemas.sources import Sources
from app.Schemas.tags import tagsout


# 模型类（models）管「怎么存库」，Schema 管「接口收什么、返回什么」
class bookupdate(BaseModel):
    """部分更新用：所有字段可选，只传要改的。"""
    model_config = ConfigDict(extra="forbid")   # 传了没定义的字段直接 422，避免「以为改了其实没改」
    title: str | None = Field(default=None,min_length=1,max_length=200)    # 书名；不传 = 不改
    author: str | None = Field(default=None,min_length=1,max_length=200)   # 作者；不传 = 不改

class bookout(BaseModel):
    """图书列表项 / 详情（响应）。"""
    model_config = ConfigDict(from_attributes=True)   # 允许直接读 ORM 对象的属性（book.title），不用先转 dict
    id:int                                     # 书号
    title:str                                  # 书名
    author:str                                 # 作者
    isbn:str | None=None                       # ISBN；可能没有
    desc:str | None=None                       # 简介
    cover:str | None=None                      # 封面
    author_bio:str | None=None                 # 作者简介
    categories:list[Categoryout] | None=None   # 嵌套题材（树节点，自带 children）
    sources:list[Sources] | None=None          # 嵌套来源
    tags:list[tagsout] | None=None             # 嵌套标签
    # 平均评分；列表不填，详情由路由计算。
    rating:float | None=None
    chapter_count:int=0                      # 章节数；0 = 半本书

    # 派生字段：'ok' 在架 / 'out' 借出；列表和详情由路由填入。
    status:str | None=None

class listbook(BaseModel):
    """分页包装：items = 这一页的数据，total = 总数（前端算「共几页」用）。"""
    items:list[bookout]   # 这一页的书
    total:int             # 符合条件的总数（不是这一页的条数）

class book_brief(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id:int                    # 书号
    title:str                 # 书名
    author:str                # 作者
    cover:str | None = None   # 封面路径；库里的 cover 可空（还没上传封面的书），出参必须跟着放宽