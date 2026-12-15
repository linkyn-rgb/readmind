"""服务端日志：把应用和 Uvicorn 日志写到 logs/server.log。"""
import json
import logging
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

# 日志目录、文件名和单文件轮转阈值
LOG_DIR = Path(__file__).resolve().parents[2] / "logs"
SERVER_LOG_FILE = LOG_DIR / "server.log"
MAX_LOG_BYTES = 5 * 1024 * 1024


class JsonFormatter(logging.Formatter):
    """把 logging.LogRecord 转成单行 JSON。"""

    def format(self, record: logging.LogRecord) -> str:
        """拼出 server.log 的一行记录。"""
        # 统一用当前时间作为接收时间，避免依赖日志源时钟
        return json.dumps(
            {
                "received_at": datetime.now().isoformat(timespec="seconds"),
                "level": record.levelname,
                "logger": record.name,
                "message": record.getMessage(),
                "exception": self.formatException(record.exc_info) if record.exc_info else None,
            },
            ensure_ascii=False,
        )


def setup_server_logging() -> None:
    """挂载文件 handler；重复调用不会重复挂。"""
    # 日志目录不存在时先创建
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    # 5MB 轮转，保留一个旧文件
    handler = RotatingFileHandler(
        SERVER_LOG_FILE,
        maxBytes=MAX_LOG_BYTES,
        backupCount=1,
        encoding="utf-8",
    )
    handler.setFormatter(JsonFormatter())
    handler.setLevel(logging.INFO)
    handler._readmind_server_handler = True

    # 根 logger 收应用日志；Uvicorn 有自己的 handler，单独挂
    logging.getLogger().setLevel(logging.INFO)
    # uvicorn.error 会向 uvicorn 传播，不需要重复挂
    for name in ("", "uvicorn", "uvicorn.access"):
        logger = logging.getLogger(name)
        # 用标记避免重复调用时挂多个相同 handler
        if not any(getattr(existing, "_readmind_server_handler", False) for existing in logger.handlers):
            logger.addHandler(handler)
