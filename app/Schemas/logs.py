"""前端日志上报 schema。"""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ClientLogItem(BaseModel):
    """一条日志：控制台输出或 JS 异常。"""

    # 禁止客户端塞入多余字段
    model_config = ConfigDict(extra="forbid")

    # 日志级别和正文；正文限长，避免单条拖垮日志文件
    level: Literal["debug", "info", "warn", "error"] = "info"
    message: str = Field(max_length=4000)
    # 可选来源、堆栈、页面地址和时间
    source: str | None = Field(default=None, max_length=300)
    stack: str | None = Field(default=None, max_length=8000)
    url: str | None = Field(default=None, max_length=1000)
    timestamp: datetime | None = None


class ClientLogBatch(BaseModel):
    """批量上报，最多 50 条。"""

    # 禁止额外字段，单批最多 50 条
    model_config = ConfigDict(extra="forbid")

    logs: list[ClientLogItem] = Field(default_factory=list, max_length=50)
