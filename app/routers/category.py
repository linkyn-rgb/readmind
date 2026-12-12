"""分类与来源接口（第 2 步）：两个只读列表。

两个 APIRouter：
    router         → 在 main.py 挂成 /categories，返回题材树
    source_router  → 在 main.py 挂成 /sources，返回固定的 5 条来源
两个接口都不要求登录。
"""
from fastapi import APIRouter,Depends
from app.Schemas.categoryout import Categoryout
from app.Schemas.sources import Sources as sourceout
from app.database import get_db
from sqlalchemy.orm import Session
from app.models import Category,Source
from sqlalchemy import select
router=APIRouter()
source_router=APIRouter()   # 单独一个 router：挂不同前缀（/categories vs /sources）

@router.get("",response_model=list[Categoryout])
def list_categories(db:Session=Depends(get_db)):
    """返回题材树（只返回顶层大类，子类嵌在 children 里）。"""
    # 分类一共 41 条：一次全查出来，在内存里按 parent_id 拼树，比写递归 SQL 简单
    rows = db.scalars(select(Category).order_by(Category.id)).all()
    # 先把每行包成 dict 节点（dict 才能塞 children；直接改 ORM 对象不安全）
    nodes = {
    c.id: {"id": c.id, "name": c.name, "parent_id": c.parent_id, "children": []}
    for c in rows
}
    roots = [n for n in nodes.values() if n["parent_id"] is None]   # parent_id 为空的是顶层
    for n in nodes.values():                                        # 把每个节点挂到它的父节点下
        if n["parent_id"] is not None:
            nodes[n["parent_id"]]["children"].append(n)

    return roots

@source_router.get("",response_model=list[sourceout])
def list_source(db:Session=Depends(get_db)):
    """来源列表：固定 5 条，直接按 id 排序全返回。"""
    sources = db.scalars(select(Source).order_by(Source.id)).all()
    return sources
