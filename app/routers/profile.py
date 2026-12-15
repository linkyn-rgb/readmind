"""用户资料接口：profile / preferences / avatar。"""
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from sqlalchemy.orm import Session

from app.core.dep import get_current_user
from app.database import get_db
from app.models.User import User
from app.Schemas.profile import (
    UserPreferencesOut,
    UserPreferencesUpdate,
    UserProfileOut,
    UserProfileUpdate,
)

router = APIRouter()

AVATAR_DIR = Path(__file__).resolve().parents[2] / "static" / "avatars"
MAX_AVATAR_BYTES = 2 * 1024 * 1024
AVATAR_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}


@router.get("/profile", response_model=UserProfileOut)
def get_profile(user: User = Depends(get_current_user)):
    """返回当前用户资料。"""
    return user


@router.put("/profile", response_model=UserProfileOut)
def update_profile(
    body: UserProfileUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """按白名单更新资料。"""
    payload = body.model_dump(exclude_unset=True)
    for key, value in payload.items():
        # 非空列不允许置空；bio / goal 可以清空。
        if key in {"nickname", "email", "phone"} and value is None:
            continue
        setattr(user, key, value)
    db.commit()
    db.refresh(user)
    return user


@router.put("/preferences", response_model=UserPreferencesOut)
def update_preferences(
    body: UserPreferencesUpdate,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """更新提醒和通知开关。"""
    user.remind = body.remind
    user.notify = body.notify
    db.commit()
    db.refresh(user)
    return UserPreferencesOut(remind=user.remind, notify=user.notify)


@router.post("/avatar")
async def upload_avatar(
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """上传头像：校验类型和大小，文件名由服务端生成。"""
    extension = AVATAR_EXTENSIONS.get(file.content_type or "")
    if extension is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail={"code": "AVATAR_TYPE_INVALID", "message": "头像只支持 JPG / PNG / WebP"},
        )
    content = await file.read()
    if len(content) > MAX_AVATAR_BYTES:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail={"code": "AVATAR_TOO_LARGE", "message": "头像不能超过 2MB"},
        )
    AVATAR_DIR.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid4().hex}{extension}"
    (AVATAR_DIR / filename).write_bytes(content)
    user.avatar = f"/static/avatars/{filename}"
    db.commit()
    db.refresh(user)
    return {"avatar": user.avatar}
