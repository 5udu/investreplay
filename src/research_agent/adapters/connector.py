"""从已有行情适配器生成不可变、可复核的本地行情记录。"""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from ..domain.market import FIELDS, MarketRow, Snapshot, SnapshotRequest
from ..domain.plans import RecordError
from ..settings import Settings
from .market import read_market
from .records import Data, digest, encode


@dataclass(frozen=True)
class EvidenceRow:
    """数据版本由内容确定，未知采集时间不伪造。"""

    source_id: str
    event_time: datetime
    available_at: datetime | None
    retrieved_at: datetime | None
    data_version: str
    provenance: str
    quality: str
    value: MarketRow


class Connector(Protocol):
    """业务层绑定数据集和授权范围。"""

    def fetch(
        self, request: SnapshotRequest, scope: list[str]
    ) -> tuple[list[EvidenceRow], list[str] | None, list[str]]: ...


def normalize(source: str, row: MarketRow) -> EvidenceRow:
    """保留缺失状态，不将缺报补为零。"""
    version = digest(encode(row.model_dump(mode="json", exclude={"ingested_at"})))
    quality = row.status
    if quality == "TRADED":
        quality = (
            "UNKNOWN_TIME"
            if row.available_at is None
            else (
                "MISSING" if all(getattr(row, f) is None for f in FIELDS) else "VERIFIED_TIME"
            )
        )
    return EvidenceRow(
        source,
        row.event_time,
        row.available_at,
        row.ingested_at,
        version,
        f"{source}/{row.symbol}/{row.kind}",
        quality,
        row,
    )


@dataclass(frozen=True)
class MarketConnector:
    """复用本地来源校验，重复版本仅保留最新采集记录。"""

    settings: Settings

    def fetch(
        self, request: SnapshotRequest, scope: list[str]
    ) -> tuple[list[EvidenceRow], list[str] | None, list[str]]:
        """读取指定交易日及名单内的报价。"""
        rows, comparison, warnings = read_market(
            self.settings, request.dataset, request.trade_date, scope
        )
        unique = {}
        symbols = set(scope)
        for row in rows:
            if row.symbol not in symbols:
                raise RecordError("SOURCE_OUTSIDE_SCOPE")
            record = normalize(request.dataset, row)
            old = unique.get(record.data_version)
            if old is None or (record.retrieved_at or row.event_time) > (
                old.retrieved_at or row.event_time
            ):
                unique[record.data_version] = record
        return list(unique.values()), comparison, warnings


def freeze(snapshot: Snapshot) -> Data:
    """只对授权投影后的快照生成清单及内容指纹。"""
    records = []
    for row in snapshot.rows:
        record = normalize(snapshot.dataset, row)
        records.append(
            dict(
                source_id=record.source_id,
                event_time=row.event_time.isoformat(),
                available_at=row.available_at.isoformat() if row.available_at else None,
                retrieved_at=row.ingested_at.isoformat() if row.ingested_at else None,
                data_version=record.data_version,
                provenance=record.provenance,
                quality=record.quality,
            )
        )
    return {
        "snapshot_digest": digest(encode(snapshot.model_dump(mode="json"))),
        "records": records,
    }
