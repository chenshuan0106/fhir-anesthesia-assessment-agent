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
