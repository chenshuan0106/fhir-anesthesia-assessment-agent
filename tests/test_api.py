"""FastAPI 端點測試。"""
from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

import app as app_module
from anesthesia_agent.agent import AnesthesiaAssessmentAgent
from tests.conftest import PID


@pytest.fixture
def client(settings, transport):
    def make(api_key=None):
        s = dataclasses.replace(settings, agent_api_key=api_key)
        app_module.app.dependency_overrides[app_module.get_settings] = lambda: s
        app_module.app.dependency_overrides[app_module.get_agent] = lambda: AnesthesiaAssessmentAgent(s, fhir_transport=transport)
        return TestClient(app_module.app)

    yield make
    app_module.app.dependency_overrides.clear()


def test_health(client):
    assert client().get("/health").json() == {"status": "ok"}


def test_assessment_endpoint(client):
    r = client().post("/assessments", json={"patient_id": PID, "surgery": {"scheduled_date": "2026-10-01"}})
    assert r.status_code == 200
    body = r.json()
    assert body["asa"]["suggested_class"] == 4
    assert body["disclaimer"]


def test_unknown_patient_returns_404(client):
    r = client().get("/patients/nobody/snapshot")
    assert r.status_code == 404


def test_api_key_required_when_configured(client):
    c = client(api_key="k1")
    assert c.get(f"/patients/{PID}/snapshot").status_code == 401
    assert c.get(f"/patients/{PID}/snapshot", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert c.get(f"/patients/{PID}/snapshot", headers={"Authorization": "Bearer k1"}).status_code == 200
    assert c.get("/health").status_code == 200


def test_dify_openapi_schema(client):
    schema = client().get("/openapi-dify.json").json()
    assert schema["servers"][0]["url"] == "http://testserver"
    ops = {op["operationId"] for path in schema["paths"].values() for op in path.values()}
    assert ops == {"getPatientSnapshot", "assessAnesthesiaRisk"}


def test_web_ui_served(client):
    c = client()
    r = c.get("/", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/ui/"
    page = c.get("/ui/")
    assert page.status_code == 200
    assert "麻醉前評估" in page.text
    # 內建示範資料可被解析，且欄位與 API 回應一致
    import json, re
    demo = json.loads(re.search(r'<script type="application/json" id="demoData">(.*?)</script>', page.text, re.S).group(1))
    from anesthesia_agent.models import AssessmentResult
    assert AssessmentResult.model_validate(demo).asa.suggested_class == 3


def test_web_ui_does_not_change_api_auth(client):
    c = client(api_key="k1")
    assert c.get("/ui/").status_code == 200
    assert c.post("/assessments", json={"patient_id": PID}).status_code == 401
