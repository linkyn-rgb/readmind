"""项目入口：创建 FastAPI 应用并挂载路由。

建表/变更用 Alembic：
    alembic upgrade head
启动：
    uvicorn main:app --reload
"""
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.routers import book,auth,category,user,borrows,chapters,review,recommend,stats,profile,logs
from app.core.logging import setup_server_logging

# 服务端日志写 logs/server.log；必须在启动前挂好 handler
setup_server_logging()
app=FastAPI()   # 应用实例；启动命令是 uvicorn main:app --reload


@app.middleware("http")
async def security_headers(request, call_next):
    """所有响应加基础安全头；CSP 需要配合内联脚本策略，暂不启用。"""
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    return response


# 挂路由。注意 auth.router 挂了两次：/user 和 /auth 两套前缀都能访问登录注册，
# 后面接前端时最好只留一套（目前前端用的是哪个就留哪个）
app.include_router(auth.router,prefix="/user",tags=["user"])
app.include_router(book.router,prefix="/books",tags=["book"])
app.include_router(auth.router,prefix="/auth",tags=["auth"])
app.include_router(category.router,prefix="/categories",tags=["category"])
app.include_router(category.source_router,prefix="/sources",tags=["source"])
app.include_router(user.router,prefix="/user",tags=["shelf"])
app.include_router(stats.router,prefix="/user",tags=["stats"])
app.include_router(profile.router,prefix="/user",tags=["profile"])
app.include_router(borrows.router,prefix="/borrows",tags=["borrow"])
app.include_router(chapters.router,prefix="/books",tags=["chapter"])
app.include_router(review.router,prefix="/reviews",tags=["review"])
app.include_router(review.book_router,prefix="/books",tags=["review"])
app.include_router(recommend.router, prefix="/search", tags=["recommend"])
app.include_router(recommend.hot_router, prefix="/recommend", tags=["recommend"])
app.include_router(recommend.ai_router, prefix="/ai", tags=["recommend"])
# 前端日志接收；服务端日志不走 HTTP，直接写文件
app.include_router(logs.router, prefix="/logs", tags=["logs"])

# 前端静态页：http://127.0.0.1:8000/static/login.html
app.mount("/static", StaticFiles(directory=Path(__file__).resolve().parent / "static"), name="static")


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/static/login.html")
