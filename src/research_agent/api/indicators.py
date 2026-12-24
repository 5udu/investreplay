"""指标草稿、导入、版本及试算接口。"""

from datetime import date

from fastapi import FastAPI
from pydantic import AwareDatetime, Field

from ..adapters.records import Data, encode
from ..application.indicators import Indicators
from ..domain.indicators import ImportObservations, IndicatorSpec, RegisterIndicator
from ..domain.plans import Key
from ..indicators.expression import draft
from ..settings import StrictModel
from .research import WriteKey


class Formula(StrictModel):
    """把可支持的中文比较语句解析为待确认指标。"""

    name: str = Field(min_length=1, max_length=100)
    formula: str = Field(min_length=1, max_length=1500)


class Preview(StrictModel):
    """试算一个明确的交易日和截止时间。"""

    session_date: date
    as_of: AwareDatetime
    reconstructed: bool = False


class PreviewDraft(Preview):
    """允许用户在保存前试算。"""

    spec: IndicatorSpec


def mount_indicators(app: FastAPI, indicators: Indicators) -> None:
    """注册指标接口。"""

    @app.get("/v1/indicators")
    def list_indicators() -> Data:
        return {"items": indicators.list()}

    @app.post("/v1/indicators/draft")
    def propose(body: Formula) -> Data:
        return {"spec": draft(body.name, body.formula).model_dump(mode="json")}

    @app.post("/v1/indicators/preview")
    def preview(body: Data) -> Data:
        request = PreviewDraft.model_validate_json(encode(body))
        return indicators.preview(
            request.spec,
            request.session_date,
            request.as_of,
            reconstructed=request.reconstructed,
        )

    @app.post("/v1/indicators/observations", status_code=201)
    def observations(body: Data) -> Data:
        return indicators.ingest(ImportObservations.model_validate_json(encode(body)))

    @app.post("/v1/indicators", status_code=201)
    def save(body: Data, key: WriteKey) -> Data:
        return indicators.save(RegisterIndicator.model_validate_json(encode(body)), key)

    @app.get("/v1/indicators/{indicator_id}")
    def get_indicator(indicator_id: Key) -> Data:
        return {"spec": indicators.spec(indicator_id).model_dump(mode="json")}

    @app.post("/v1/indicators/{indicator_id}/preview")
    def preview_version(indicator_id: Key, body: Data) -> Data:
        request = Preview.model_validate_json(encode(body))
        return indicators.preview(
            indicators.spec(indicator_id),
            request.session_date,
            request.as_of,
            reconstructed=request.reconstructed,
        )
