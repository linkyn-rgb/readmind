"""用户资料、偏好与头像 schema。"""
from pydantic import BaseModel, ConfigDict, Field


class UserProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    account: str
    nickname: str
    bio: str | None = None
    email: str
    phone: str
    avatar: str | None = None
    goal: int | None = None
    remind: bool
    notify: bool


class UserProfileUpdate(BaseModel):
    """PUT /user/profile：只允许这些字段。"""
    model_config = ConfigDict(extra="forbid")

    nickname: str | None = Field(default=None, min_length=1, max_length=200)
    bio: str | None = Field(default=None, max_length=200)
    goal: int | None = Field(default=None, ge=0)
    email: str | None = Field(default=None, min_length=3, max_length=200)
    phone: str | None = Field(default=None, min_length=3, max_length=500)


class UserPreferencesOut(BaseModel):
    remind: bool
    notify: bool


class UserPreferencesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    remind: bool
    notify: bool
