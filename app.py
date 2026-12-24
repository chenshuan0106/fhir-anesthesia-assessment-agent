"""FastAPI 服務：提供麻醉評估 REST API，並可作為 Dify Agent 的自訂工具（OpenAPI）。"""
from __future__ import annotations

import dataclasses
import hmac
import time
from datetime import date
from pathlib import Path
from html import escape
from typing import Callable, Optional

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.openapi.utils import get_openapi
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from anesthesia_agent import audit
from anesthesia_agent.agent import AnesthesiaAssessmentAgent, assess_snapshot
from anesthesia_agent.config import Settings
from anesthesia_agent.examples import EXAMPLES, example_request, example_snapshot
from anesthesia_agent.fhir_client import FhirError
from anesthesia_agent.models import (
    AssessmentRequest,
    AssessmentResult,
    PatientSnapshot,
    Questionnaire,
    SurgeryInfo,
)
from anesthesia_agent.smart import (
    COOKIE_NAME,
    DEFAULT_SCOPES,
    PENDING_TTL,
    STATE_COOKIE,
    SmartError,
    SmartManager,
    SmartSession,
    iss_allowed,
)

audit.protect_logs()

app = FastAPI(
    title="FHIR Anesthesia Assessment Agent",
    version="0.1.0",
    description="讀取 FHIR R4 病人資料，產生麻醉前評估（ASA 建議、RCRI、STOP-BANG、Apfel、警示與用藥建議）。",
)


def get_settings() -> Settings:
    return Settings.from_env()


_smart_manager = SmartManager()


def get_smart() -> SmartManager:
    return _smart_manager


def current_smart(request: Request, smart: SmartManager = Depends(get_smart)) -> Optional[SmartSession]:
    """目前瀏覽器的 SMART 工作階段（未經 SMART 啟動則為 None）。"""
    return smart.session(request.cookies.get(COOKIE_NAME))


def get_agent_factory() -> Callable[[Settings], AnesthesiaAssessmentAgent]:
    return AnesthesiaAssessmentAgent


def get_agent(
    settings: Settings = Depends(get_settings),
    session: Optional[SmartSession] = Depends(current_smart),
    factory: Callable[[Settings], AnesthesiaAssessmentAgent] = Depends(get_agent_factory),
) -> AnesthesiaAssessmentAgent:
    """SMART 啟動時改用該次授權的 FHIR 伺服器與存取權杖。"""
    if session:
        settings = dataclasses.replace(settings, fhir_base_url=session.iss, fhir_auth_token=session.access_token)
    return factory(settings)


def require_api_key(
    authorization: Optional[str] = Header(None),
    settings: Settings = Depends(get_settings),
    session: Optional[SmartSession] = Depends(current_smart),
) -> None:
    """若設定 AGENT_API_KEY，病人資料端點需帶 `Authorization: Bearer <key>`；經 SMART 授權的工作階段除外。"""
    if session or not settings.agent_api_key:
        return
    token = (authorization or "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(token, settings.agent_api_key):
        raise HTTPException(status_code=401, detail="Invalid or missing API key")


def _check_smart_patient(session: Optional[SmartSession], patient_id: str) -> None:
    """SMART 權杖只授權啟動時的那位病人。"""
    if session and patient_id != session.patient_id:
        raise HTTPException(
            status_code=403,
            detail=f"此 SMART 授權只限病人 {session.patient_id}，要評估其他病人請從 EHR 重新啟動",
        )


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
    session: Optional[SmartSession] = Depends(current_smart),
) -> PatientSnapshot:
    _check_smart_patient(session, patient_id)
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
async def assess(
    req: AssessmentRequest,
    agent: AnesthesiaAssessmentAgent = Depends(get_agent),
    session: Optional[SmartSession] = Depends(current_smart),
) -> AssessmentResult:
    _check_smart_patient(session, req.patient_id)
    if session and req.write_back:
        raise HTTPException(status_code=403, detail="SMART 授權為唯讀，不能寫回 FHIR")
    try:
        return await agent.run(req)
    except FhirError as e:
        raise _fhir_http_error(e)


# 範例病人全部是虛構資料，不連 FHIR，也不需要 API 金鑰
@app.get("/examples", tags=["examples"], summary="列出內建的虛構範例病人")
async def list_examples() -> list[dict]:
    return [
        {"id": e.id, "title": e.title, "look_for": e.look_for, "surgery": e.surgery, "questionnaire": e.questionnaire}
        for e in EXAMPLES.values()
    ]


@app.post(
    "/examples/{example_id}/assessments",
    response_model=AssessmentResult,
    tags=["examples"],
    summary="評估一位範例病人；可改用自訂的手術與問卷答案",
)
async def assess_example(
    example_id: str,
    surgery: Optional[SurgeryInfo] = Body(None),
    questionnaire: Optional[Questionnaire] = Body(None),
) -> AssessmentResult:
    example = EXAMPLES.get(example_id)
    if example is None:
        raise HTTPException(status_code=404, detail="沒有這位範例病人")
    return assess_snapshot(example_snapshot(example), example_request(example, surgery, questionnaire))


@app.get("/openapi-dify.json", include_in_schema=False)
async def openapi_for_dify(request: Request, settings: Settings = Depends(get_settings)) -> dict:
    """給 Dify「自訂工具」匯入用的 OpenAPI schema（含 servers，只保留評估端點）。"""
    schema = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=[r for r in app.routes if getattr(r, "tags", None) == ["assessment"]],
    )
    # 由 LLM 呼叫時不提供寫回與再次呼叫生成式 AI 的選項
    fields = schema["components"]["schemas"]["AssessmentRequest"]["properties"]
    for name in ("write_back", "include_narrative"):
        fields.pop(name, None)
    schema["servers"] = [{"url": settings.public_base_url or str(request.base_url).rstrip("/")}]
    return schema


# --------------------------------------------------------------------------
# SMART App Launch
# --------------------------------------------------------------------------
def _smart_error_page(message: str, status: int = 400) -> HTMLResponse:
    return HTMLResponse(
        f"""<!doctype html><html lang="zh-Hant"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SMART 啟動失敗</title>
<body style="font-family:system-ui,sans-serif;max-width:40rem;margin:3rem auto;padding:0 1rem;line-height:1.6">
<h1 style="font-size:1.2rem">SMART 啟動失敗</h1><p>{escape(message)}</p>
<p><a href="/ui/">回到麻醉前評估</a></p></body></html>""",
        status_code=status,
    )


@app.get("/smart/launch", include_in_schema=False)
async def smart_launch(
    request: Request,
    iss: Optional[str] = None,
    launch: Optional[str] = None,
    settings: Settings = Depends(get_settings),
    smart: SmartManager = Depends(get_smart),
) -> Response:
    """EHR launch（帶 iss 與 launch）或 standalone launch（只帶 iss，或都不帶則用 FHIR_BASE_URL）。"""
    iss = iss or settings.fhir_base_url
    if not iss_allowed(iss, (settings.fhir_base_url, *settings.smart_allowed_iss)):
        return _smart_error_page("這個 FHIR 伺服器不在允許清單，請由管理者加入 SMART_ALLOWED_ISS", 403)
    redirect_uri = settings.smart_redirect_uri or str(request.url_for("smart_callback"))
    try:
        url, state = await smart.authorize_url(
            iss,
            redirect_uri,
            settings.smart_client_id,
            settings.smart_scopes or DEFAULT_SCOPES,
            launch,
        )
    except SmartError as e:
        return _smart_error_page(str(e), 502)
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie(
        STATE_COOKIE, state, max_age=PENDING_TTL, httponly=True, samesite="lax", secure=request.url.scheme == "https"
    )
    return resp


@app.get("/smart/callback", include_in_schema=False, name="smart_callback")
async def smart_callback(
    request: Request,
    code: Optional[str] = None,
    state: Optional[str] = None,
    error: Optional[str] = None,
    error_description: Optional[str] = None,
    settings: Settings = Depends(get_settings),
    smart: SmartManager = Depends(get_smart),
) -> Response:
    if error:
        return _smart_error_page(f"授權未完成：{error_description or error}")
    if not code or not state:
        return _smart_error_page("缺少授權碼，請從 EHR 重新啟動")
    # 必須由發起授權的同一個瀏覽器完成，避免被誘導登入他人的工作階段而看錯病人
    if not hmac.compare_digest(request.cookies.get(STATE_COOKIE, "").encode(), state.encode()):
        return _smart_error_page("授權流程與這個瀏覽器不符或已逾時，請從 EHR 重新啟動")
    try:
        sid = await smart.complete(code, state, settings.smart_client_id)
    except SmartError as e:
        return _smart_error_page(str(e))
    session = smart.session(sid)
    resp = RedirectResponse("/ui/", status_code=302)
    resp.set_cookie(
        COOKIE_NAME,
        sid,
        max_age=max(int(session.expires_at - time.time()), 0) if session else None,
        httponly=True,
        samesite="lax",
        secure=request.url.scheme == "https",
    )
    resp.delete_cookie(STATE_COOKIE)
    return resp


@app.get("/smart/context", include_in_schema=False)
async def smart_context(session: Optional[SmartSession] = Depends(current_smart)) -> dict:
    """給網頁介面判斷是否由 SMART 啟動（不回傳權杖）。"""
    if not session:
        return {"active": False}
    return {"active": True, "patient_id": session.patient_id, "fhir_base_url": session.iss, "scope": session.scope}


@app.post("/smart/logout", include_in_schema=False)
async def smart_logout(request: Request, smart: SmartManager = Depends(get_smart)) -> Response:
    smart.end(request.cookies.get(COOKIE_NAME))
    resp = Response(status_code=204)
    resp.delete_cookie(COOKIE_NAME)
    return resp
