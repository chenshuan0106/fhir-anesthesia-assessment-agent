"""FastAPI 服務：提供麻醉評估 REST API，並可作為 Dify Agent 的自訂工具（OpenAPI）。"""
from __future__ import annotations

import hmac
from datetime import date
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from anesthesia_agent.agent import AnesthesiaAssessmentAgent
from anesthesia_agent.config import Settings
from anesthesia_agent.fhir_client import FhirError
from anesthesia_agent.models import AssessmentRequest, AssessmentResult, PatientSnapshot

app = FastAPI(
    title="FHIR Anesthesia Assessment Agent",
    version="0.1.0",
    description="讀取 FHIR R4 病人資料，產生麻醉前評估（ASA 建議、RCRI、STOP-BANG、Apfel、警示與用藥建議）。",
)


def get_settings() -> Settings:
    return Settings.from_env()


def get_agent(settings: Settings = Depends(get_settings)) -> AnesthesiaAssessmentAgent:
    return AnesthesiaAssessmentAgent(settings)


def require_api_key(
    authorization: Optional[str] = Header(None),
    settings: Settings = Depends(get_settings),
) -> None:
    """若設定 AGENT_API_KEY，所有病人資料端點都需帶 `Authorization: Bearer <key>`。"""
    if not settings.agent_api_key:
        return
    token = (authorization or "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(token, settings.agent_api_key):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


def _fhir_http_error(e: FhirError) -> HTTPException:
    status = e.status_code if e.status_code in (404, 504) else 502
    return HTTPException(status_code=status, detail=str(e))


STATIC_DIR = Path(__file__).parent / "static"
app.mount("/ui", StaticFiles(directory=STATIC_DIR, html=True), name="ui")


@app.get("/", include_in_schema=False)
async def index() -> RedirectResponse:
    """網頁介面。"""
    return RedirectResponse("/ui/")


@app.get("/health", tags=["system"])
async def health() -> dict:
    return {"status": "ok"}


@app.get(
    "/patients/{patient_id}/snapshot",
    response_model=PatientSnapshot,
    operation_id="getPatientSnapshot",
    summary="取得病人麻醉相關 FHIR 資料摘要（病史、用藥、過敏、生命徵象、檢驗）",
    dependencies=[Depends(require_api_key)],
    tags=["assessment"],
)
async def patient_snapshot(
    patient_id: str,
    reference_date: Optional[date] = Query(None, description="計算年齡與資料時效的基準日，預設今天"),
    agent: AnesthesiaAssessmentAgent = Depends(get_agent),
) -> PatientSnapshot:
    try:
        return await agent.snapshot(patient_id, reference_date)
    except FhirError as e:
        raise _fhir_http_error(e)


@app.post(
    "/assessments",
    response_model=AssessmentResult,
    operation_id="assessAnesthesiaRisk",
    summary="對指定病人執行麻醉前評估，回傳 ASA 建議、風險分數、警示、用藥調整與禁食指示",
    dependencies=[Depends(require_api_key)],
    tags=["assessment"],
)
async def assess(req: AssessmentRequest, agent: AnesthesiaAssessmentAgent = Depends(get_agent)) -> AssessmentResult:
    try:
        return await agent.run(req)
    except FhirError as e:
        raise _fhir_http_error(e)


@app.get("/openapi-dify.json", include_in_schema=False)
async def openapi_for_dify(request: Request, settings: Settings = Depends(get_settings)) -> dict:
    """給 Dify「自訂工具」匯入用的 OpenAPI schema（含 servers，只保留評估端點）。"""
    schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=[r for r in app.routes if getattr(r, "tags", None) == ["assessment"]],
    )
    schema["servers"] = [{"url": settings.public_base_url or str(request.base_url).rstrip("/")}]
    return schema
