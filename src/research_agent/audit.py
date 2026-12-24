"""只输出预定义事件和技术计数，避免自由文本泄漏。"""

import json
import logging
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path


class Event(StrEnum):
    """D01 可对外公开的事件类型。"""

    READY = "ready"
    BACKUP = "backup_created"
    RESTORE = "restored"
    FAILED = "operation_failed"


class AuditFormatter(logging.Formatter):
    """忽略原始消息、异常堆栈、参数和所有未登记字段。"""

    def format(self, record: logging.LogRecord) -> str:
        """生成固定字段的单行 JSON。"""
        event = getattr(record, "event", None)
        data = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": logging.getLevelName(record.levelno),
            "event": event.value if isinstance(event, Event) else "redacted",
        }
        for field in ("schema_version", "applied_count"):
            value = getattr(record, field, None)
            if type(value) is int and value >= 0:
                data[field] = value
        return json.dumps(data, ensure_ascii=False)


def audit(directory: Path, event: Event, **counts: int) -> None:
    """追加一条安全的本地操作日志，写入后关闭文件。"""
    logger = logging.Logger("research_agent.audit")
    level = logging.ERROR if event == Event.FAILED else logging.INFO
    handler = logging.FileHandler(directory / "events.jsonl", encoding="utf-8")
    try:
        handler.setFormatter(AuditFormatter())
        logger.addHandler(handler)
        logger.log(level, "", extra={"event": event, **counts})
    finally:
        handler.close()
