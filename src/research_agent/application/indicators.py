"""指标导入、版本登记与当时可见性查询。"""

import json
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

from ..adapters.records import Data, digest, encode, stamp, transaction
from ..clock import Clock
from ..domain.indicators import ImportObservations, IndicatorSpec, RegisterIndicator
from ..domain.market import CN
from ..domain.plans import RecordError
from ..indicators.expression import evaluate

_OBSERVED_AT = {"STEI-0945": time(9, 45), "STEI-1000": time(10)}


class Indicators:
    """所有计算引用被冻结的指标定义和明确的数据截止点。"""

    def __init__(self, home: Path, owner: str, clock: Clock) -> None:
        self.home, self.owner, self.clock = home, owner, clock

    def ingest(self, request: ImportObservations) -> Data:
        """幂等导入观测值和历史修订。"""
        now = self.clock.now()
        with transaction(self.home, write=True) as db:
            added = 0
            for row in request.items:
                earliest = datetime.combine(
                    row.session_date,
                    _OBSERVED_AT.get(row.feature, time(15)),
                    CN,
                )
                if row.available_at and not earliest <= row.available_at <= now:
                    raise RecordError("INDICATOR_AVAILABILITY_INVALID", 422)
                anchor = stamp(row.available_at) if row.available_at else None
                value = format(row.value.normalize(), "f")
                identity = digest(
                    encode(
                        [
                            self.owner,
                            row.feature,
                            row.session_date.isoformat(),
                            row.visibility,
                            anchor,
                            value,
                            row.source,
                        ]
                    )
                )[:32]
                added += db.execute(
                    "INSERT OR IGNORE INTO indicator_observation VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        identity,
                        self.owner,
                        row.feature,
                        row.session_date.isoformat(),
                        row.visibility,
                        anchor,
                        value,
                        row.source,
                        stamp(now),
                    ),
                ).rowcount
        return {"added": added, "provided": len(request.items)}

    def list(self) -> list[Data]:
        """返回指定指标的各版本。"""
        with transaction(self.home) as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT id,name,version,spec_digest,created_at FROM indicator_version
                WHERE owner_id=? ORDER BY name,version DESC LIMIT 200""",
                    (self.owner,),
                )
            ]

    def save(self, request: RegisterIndicator, key: str) -> Data:
        """显式保存指标，保留历史版本与同键重试语义。"""
        now = stamp(self.clock.now())
        spec = request.spec.model_dump(mode="json")
        payload = digest(encode(request.model_dump(mode="json")))
        with transaction(self.home, write=True) as db:
            receipt = db.execute(
                "SELECT * FROM command_receipt WHERE owner_id=? AND request_id=?",
                (self.owner, key),
            ).fetchone()
            if receipt:
                if (
                    receipt["operation"] != "indicator-save"
                    or receipt["payload_digest"] != payload
                ):
                    raise RecordError("IDEMPOTENCY_CONFLICT")
                return json.loads(receipt["result_json"])
            current = db.execute(
                "SELECT coalesce(max(version),0) FROM indicator_version WHERE owner_id=? AND name=?",
                (self.owner, request.spec.name),
            ).fetchone()[0]
            if current != request.expected_version:
                raise RecordError("VERSION_CONFLICT")
            identity, fingerprint = uuid4().hex, digest(encode(spec))
            output = {
                "id": identity,
                "version": current + 1,
                "name": request.spec.name,
                "spec": spec,
                "spec_digest": fingerprint,
            }
            db.execute(
                "INSERT INTO indicator_version VALUES (?,?,?,?,?,?,?)",
                (
                    identity,
                    self.owner,
                    request.spec.name,
                    current + 1,
                    encode(spec),
                    fingerprint,
                    now,
                ),
            )
            db.execute(
                "INSERT INTO command_receipt VALUES (?,?,?,?,?,?)",
                (self.owner, key, "indicator-save", payload, encode(output), now),
            )
            return output

    def preview(
        self,
        spec: IndicatorSpec,
        day: date,
        as_of: datetime,
        *,
        reconstructed: bool = False,
    ) -> Data:
        """按截止点计算指定日期，历史重建模式需显式选择。"""
        cutoff = min(as_of, self.clock.now())
        values: dict[str, Data] = {}
        features = {
            name for term in spec.conditions for name in (term.feature, term.other) if name
        }
        with transaction(self.home) as db:
            for name in features:
                rows = db.execute(
                    """SELECT id,value,visibility,available_at,source FROM indicator_observation
                    WHERE owner_id=? AND feature=? AND session_date=? AND
                    ((visibility='VERIFIED' AND available_at<=?)
                    OR (? AND visibility='RECONSTRUCTED' AND recorded_at<=?))
                    ORDER BY visibility='VERIFIED' DESC,available_at DESC,rowid DESC LIMIT 2""",
                    (
                        self.owner,
                        name,
                        day.isoformat(),
                        stamp(cutoff),
                        reconstructed,
                        stamp(cutoff),
                    ),
                ).fetchall()
                if not rows:
                    continue
                if (
                    len(rows) == 2
                    and rows[0]["visibility"] == rows[1]["visibility"] == "VERIFIED"
                    and rows[0]["available_at"] == rows[1]["available_at"]
                    and Decimal(rows[0]["value"]) != Decimal(rows[1]["value"])
                ):
                    continue
                values[name] = dict(rows[0])
        return {
            "session_date": day.isoformat(),
            "as_of": stamp(cutoff),
            "mode": "RECONSTRUCTION" if reconstructed else "AS_OF",
            **evaluate(spec, values),
        }

    def spec(self, identity: str) -> IndicatorSpec:
        """读取用户拥有的不可变指标版本。"""
        with transaction(self.home) as db:
            row = db.execute(
                "SELECT spec_json,spec_digest FROM indicator_version WHERE id=? AND owner_id=?",
                (identity, self.owner),
            ).fetchone()
        if not row:
            raise RecordError("INDICATOR_NOT_FOUND", 404)
        if digest(encode(json.loads(row[0]))) != row[1]:
            raise RecordError("INDICATOR_CHANGED")
        return IndicatorSpec.model_validate_json(row[0])
