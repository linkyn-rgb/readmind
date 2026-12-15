"""前端日志接口：接收浏览器控制台输出和异常。"""
import json
import logging
import re
from collections import deque
from datetime import datetime
from pathlib import Path
from threading import Lock
from time import monotonic

from fastapi import APIRouter, HTTPException, Request, status

from app.Schemas.logs import ClientLogBatch

router = APIRouter()
logger = logging.getLogger(__name__)

# 客户端日志文件、轮转阈值和进程内限流参数
LOG_DIR = Path(__file__).resolve().parents[2] / "logs"
LOG_FILE = LOG_DIR / "client.log"
MAX_LOG_BYTES = 5 * 1024 * 1024
RATE_LIMIT_ENTRIES = 600
RATE_LIMIT_WINDOW = 60

# 同一进程内按 IP 记录最近的日志条数
_rate_lock = Lock()
_rate_hits: dict[str, deque[float]] = {}

# JWT 和三段式敏感键值对，落盘前替换掉
_JWT_RE = re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
_SECRET_RE = re.compile(
    r"(?i)\b(password|passwd|token|authorization|api[_-]?key|secret)\b\s*[:=]\s*([^\s,;]+)"
)


def _redact(value: str | None) -> str | None:
    """把日志里的 JWT 和敏感键值对替换成占位符。"""
    # 没有值就不用处理
    if value is None:
        return None
    # 先替换完整 JWT，再替换 password=... 这类键值对
    value = _JWT_RE.sub("[REDACTED_JWT]", value)
    return _SECRET_RE.sub(r"\1=[REDACTED]", value)


def _write(lines: list[str]) -> None:
    """把一批 JSON 行追加到客户端日志文件。"""
    # 首次写入时创建目录
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    # 超出大小上限时先轮转一个旧文件
    if LOG_FILE.exists() and LOG_FILE.stat().st_size > MAX_LOG_BYTES:
        LOG_FILE.replace(LOG_DIR / "client.log.1")
    # 追加写入，每条占一行
    with LOG_FILE.open("a", encoding="utf-8") as file:
        file.write("\n".join(lines) + "\n")


def _allow(ip: str | None, count: int) -> bool:
    """判断这个 IP 在当前时间窗内还能不能继续上报。"""
    # 拿不到 IP 或空批次时直接放行
    if not ip or count <= 0:
        return True
    # 记录当前时刻，后续用滑动窗口判断
    now = monotonic()
    with _rate_lock:
        hits = _rate_hits.setdefault(ip, deque())
        # 丢掉窗口外的旧记录
        while hits and now - hits[0] > RATE_LIMIT_WINDOW:
            hits.popleft()
        # 再来这一批会超出额度就拒绝
        if len(hits) + count > RATE_LIMIT_ENTRIES:
            return False
        # 额度够就记下这一批的条数
        hits.extend([now] * count)
        return True


@router.post("", status_code=status.HTTP_202_ACCEPTED)
def ingest_logs(batch: ClientLogBatch, request: Request):
    """接收一批日志并追加到 logs/client.log。"""
    # 空批次不用写文件
    if not batch.logs:
        return {"accepted": 0}

    # 记录服务端接收时间和客户端 IP
    received_at = datetime.now().isoformat(timespec="seconds")
    client_ip = request.client.host if request.client else None
    # 按 IP 限流，超限直接 429
    if not _allow(client_ip, len(batch.logs)):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "LOG_RATE_LIMITED", "message": "日志上报过于频繁"},
            headers={"Retry-After": str(RATE_LIMIT_WINDOW)},
        )
    user_agent = request.headers.get("user-agent")

    # 每条日志补上接收方信息，并统一脱敏
    lines = [
        json.dumps(
            {
                "received_at": received_at,
                "client_ip": client_ip,
                "user_agent": user_agent,
                "level": item.level,
                "message": _redact(item.message),
                "source": _redact(item.source),
                "stack": _redact(item.stack),
                "url": _redact(item.url),
                "client_time": item.timestamp.isoformat() if item.timestamp else None,
            },
            ensure_ascii=False,
        )
        for item in batch.logs
    ]

    # 写文件失败时不让日志接口拖垮页面，只记服务端日志
    try:
        _write(lines)
    except OSError as exc:
        logger.error("客户端日志写入失败: %s", exc)
        return {"accepted": 0}

    return {"accepted": len(lines)}
