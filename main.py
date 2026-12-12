"""项目入口：创建 FastAPI 应用、挂载路由、建表。

这个是逐步并入的切片：当前包含第 1 步「用户认证」、第 2 步「图书」、
第 3 步「分类与来源」、第 5 步「书架」和第 6 步「借阅」。
其余模块随步骤并入本仓库。

启动（在仓库根目录、激活虚拟环境之后）：
    uvicorn main:app --reload
Swagger 文档：http://127.0.0.1:8000/docs
"""
from fastapi import FastAPI

from app.routers import auth,book,category,user,borrows
from app.database import engine,base
from app import models

app = FastAPI(
    title="Library Stream",
    description="图书阅读平台后端 —— 当前开放用户认证、图书、分类与来源、书架与借阅模块",
    version="0.3.0",
)

# 完整项目里 auth.router 曾同时挂在 /user 和 /auth 两套前缀下；
# 这里只保留 /auth，一套前缀更好维护。
app.include_router(auth.router, prefix="/auth", tags=["auth"])
app.include_router(book.router, prefix="/books", tags=["book"])
app.include_router(category.router, prefix="/categories", tags=["category"])
app.include_router(category.source_router, prefix="/sources", tags=["source"])
app.include_router(user.router, prefix="/user", tags=["shelf"])
app.include_router(borrows.router, prefix="/borrows", tags=["borrow"])

# 开发期靠它同步表结构；接真实数据之前要换成 Alembic 迁移
# ⚠️ drop_all 会删掉全部表，任何时候都不要打开
base.metadata.create_all(bind=engine)
