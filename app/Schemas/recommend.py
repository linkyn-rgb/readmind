"""AI 推荐接口 schema。"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.Schemas.book import bookout


class AIRecommendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prompt: str = Field(min_length=1, max_length=500)


class AIRecommendItem(bookout):
    reason: str | None = None


class AIRecommendOut(BaseModel):
    items: list[AIRecommendItem]
    total: int
    fallback: bool = False
    degraded: list[str] = Field(default_factory=list)


class AIChatMessage(BaseModel):
    """前端带上来的单条对话消息。"""

    model_config = ConfigDict(extra="forbid")

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=2000)
    token: str = Field(default="", max_length=128)


class AIChatRequest(BaseModel):
    """一轮聊天请求：当前页面保存最近 6 轮，最多 12 条。"""

    model_config = ConfigDict(extra="forbid")

    messages: list[AIChatMessage] = Field(min_length=1, max_length=12)
    seen_book_ids: list[int] = Field(default_factory=list, max_length=50)


class AIChatOut(BaseModel):
    """聊天接口返回：一句回复，找书时再附带书卡。"""

    mode: Literal["chat", "recommend", "clarify", "off_topic"]
    reply: str = ""
    items: list[AIRecommendItem] = Field(default_factory=list)
    total: int = 0
    fallback: bool = False
    degraded: list[str] = Field(default_factory=list)
    history_token: str = ""
    prompt_version: str = ""
