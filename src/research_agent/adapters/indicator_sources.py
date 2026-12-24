"""读取用户明确授权的本地 RHI、STEI 或规范化 CSV。"""

import csv
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal

from ..domain.indicators import ImportObservations, Observation

SourceFormat = Literal["normalized", "rhi-archive", "stei-close", "stei-0945", "stei-1000"]


def read_observations(file: Path, source_format: SourceFormat) -> ImportObservations:
    """导入已有研究数据，只有有佐证的记录声明首次可见。"""
    items = []
    with file.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):

            def append(
                feature: str,
                session: str,
                value: str | None,
                available: str = "",
                verified: bool = False,
                source: str = file.name,
            ) -> None:
                if value is None or not value.strip() or value.strip().lower() in {"nan", "na"}:
                    return
                items.append(
                    Observation(
                        feature=feature,
                        session_date=date.fromisoformat(session),
                        value=Decimal(value),
                        visibility="VERIFIED" if verified else "RECONSTRUCTED",
                        available_at=datetime.fromisoformat(available) if available else None,
                        source=source,
                    )
                )

            if source_format == "normalized":
                append(
                    row["feature"],
                    row["session_date"],
                    row["value"],
                    row.get("available_at", ""),
                    row.get("visibility") == "VERIFIED",
                    row["source"],
                )
            elif source_format == "rhi-archive":
                recorded = row.get("generated_at", "")
                append("RHI-P", row["date"], row.get("rhi_p"), recorded, bool(recorded))
                append(
                    "RHI-P-HOT",
                    row["date"],
                    row.get("heat_hot_threshold_p"),
                    recorded,
                    bool(recorded),
                )
                # 对账归档的 confirmed_at 会被后续发布重写，不能代作首次可见。
                append("RHI-C", row["date"], row.get("rhi_c"))
            else:
                append(source_format.upper(), row["date"], row.get("stei"))
            if len(items) > 5000:
                raise ValueError("单次最多导入 5000 个观测，请拆分文件")
    return ImportObservations(items=items)
