"""AI 推荐接口 schema。"""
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
