"""SMART App Launch 端對端測試（模擬授權伺服器 + 模擬 FHIR 伺服器）。"""
from __future__ import annotations

import base64
import dataclasses
import hashlib
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

import app as app_module
from anesthesia_agent.agent import AnesthesiaAssessmentAgent
from anesthesia_agent.smart import COOKIE_NAME, SmartManager, pkce_pair
from tests.conftest import BASE, PID

ISS = BASE
AUTHORIZE = "http://auth.test/authorize"
TOKEN = "http://auth.test/token"
ACCESS_TOKEN = "smart-token-123"


class FakeAuthServer:
    def __init__(self, discovery="well-known", patient=PID):
        self.discovery = discovery
        self.patient = patient
        self.token_requests: list[dict] = []
        self.challenge: str | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == f"{ISS}/.well-known/smart-configuration":
            if self.discovery != "well-known":
                return httpx.Response(404)
            return httpx.Response(200, json={"authorization_endpoint": AUTHORIZE, "token_endpoint": TOKEN})
        if url == f"{ISS}/metadata":
            return httpx.Response(200, json={"resourceType": "CapabilityStatement", "rest": [{"security": {"extension": [{
                "url": "http://fhir-registry.smarthealthit.org/StructureDefinition/oauth-uris",
                "extension": [{"url": "authorize", "valueUri": AUTHORIZE}, {"url": "token", "valueUri": TOKEN}],
            }]}}]})
        if url == TOKEN and request.method == "POST":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.token_requests.append(form)
            digest = hashlib.sha256(form["code_verifier"].encode()).digest()
            if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != self.challenge:
                return httpx.Response(400, json={"error": "invalid_grant"})
            body = {"access_token": ACCESS_TOKEN, "token_type": "Bearer", "expires_in": 3600,
                    "scope": "launch patient/Observation.read"}
            if self.patient:
                body["patient"] = self.patient
            return httpx.Response(200, json=body)
        return httpx.Response(404)


@pytest.fixture
def smart_env(settings, transport, fake_fhir):
    auth = FakeAuthServer()
    s = dataclasses.replace(settings, agent_api_key="k1", fhir_auth_token=None)
    app_module.app.dependency_overrides[app_module.get_settings] = lambda: s
    manager = SmartManager(transport=httpx.MockTransport(auth.handler))
    app_module.app.dependency_overrides[app_module.get_smart] = lambda: manager
    app_module.app.dependency_overrides[app_module.get_agent_factory] = (
        lambda: lambda st: AnesthesiaAssessmentAgent(st, fhir_transport=transport)
    )
    client = TestClient(app_module.app, follow_redirects=False)
    yield client, auth, fake_fhir
    app_module.app.dependency_overrides.clear()


def _launch(client, auth, **params):
    r = client.get("/smart/launch", params={"iss": ISS, **params})
    assert r.status_code == 302, r.text
    q = {k: v[0] for k, v in parse_qs(urlparse(r.headers["location"]).query).items()}
    auth.challenge = q["code_challenge"]
    return r, q


def _login(client, auth):
    _, q = _launch(client, auth, launch="ehr-launch-1")
    r = client.get("/smart/callback", params={"code": "auth-code", "state": q["state"]})
    assert r.status_code == 302 and r.headers["location"] == "/ui/", r.text
    return r


def test_ehr_launch_redirects_to_authorize_with_pkce(smart_env):
    client, auth, _ = smart_env
    r, q = _launch(client, auth, launch="ehr-launch-1")
    assert r.headers["location"].startswith(AUTHORIZE + "?")
    assert q["response_type"] == "code"
    assert q["client_id"] == "anesthesia-assessment-agent"
    assert q["redirect_uri"] == "http://testserver/smart/callback"
    assert q["aud"] == ISS and q["launch"] == "ehr-launch-1"
    assert q["code_challenge_method"] == "S256"
    scopes = q["scope"].split()
    assert scopes[0] == "launch"
    assert "patient/Observation.read" in scopes
    assert not any(s.endswith(".write") or s.endswith("*") for s in scopes)  # 只申請唯讀


def test_standalone_launch_asks_for_patient(smart_env):
    client, auth, _ = smart_env
    _, q = _launch(client, auth)
    assert q["scope"].split()[0] == "launch/patient"
    assert "launch" not in q


def test_full_flow_assesses_with_smart_token(smart_env):
    client, auth, fake_fhir = smart_env
    r = _login(client, auth)
    assert COOKIE_NAME in r.headers["set-cookie"] and "httponly" in r.headers["set-cookie"].lower()
    tok = auth.token_requests[0]
    assert tok["grant_type"] == "authorization_code" and tok["redirect_uri"] == "http://testserver/smart/callback"

    ctx = client.get("/smart/context").json()
    assert ctx == {"active": True, "patient_id": PID, "fhir_base_url": ISS, "scope": "launch patient/Observation.read"}
    assert ACCESS_TOKEN not in str(ctx)  # 權杖不外流到瀏覽器

    # 有 SMART 工作階段時不需 API 金鑰，且以 SMART 權杖讀 FHIR
    res = client.post("/assessments", json={"patient_id": PID, "surgery": {"scheduled_date": "2026-10-01"}})
    assert res.status_code == 200, res.text
    assert res.json()["asa"]["suggested_class"] == 4
    assert fake_fhir.requests and all(q.headers["authorization"] == f"Bearer {ACCESS_TOKEN}" for q in fake_fhir.requests)


def test_smart_session_is_limited_to_launch_patient_and_read_only(smart_env):
    client, auth, _ = smart_env
    _login(client, auth)
    r = client.post("/assessments", json={"patient_id": "someone-else"})
    assert r.status_code == 403 and PID in r.json()["detail"]
    assert client.get("/patients/someone-else/snapshot").status_code == 403
    r = client.post("/assessments", json={"patient_id": PID, "write_back": True})
    assert r.status_code == 403


def test_without_smart_session_api_key_still_required(smart_env):
    client, _, _ = smart_env
    assert client.get("/smart/context").json() == {"active": False}
    assert client.post("/assessments", json={"patient_id": PID}).status_code == 401


def test_logout_ends_session(smart_env):
    client, auth, _ = smart_env
    _login(client, auth)
    assert client.post("/smart/logout").status_code == 204
    assert client.get("/smart/context").json() == {"active": False}


def test_invalid_state_and_denied_authorization(smart_env):
    client, auth, _ = smart_env
    r = client.get("/smart/callback", params={"code": "x", "state": "forged"})
    assert r.status_code == 400 and "與這個瀏覽器不符" in r.text
    r = client.get("/smart/callback", params={"error": "access_denied", "error_description": "user said no"})
    assert r.status_code == 400 and "user said no" in r.text


def test_state_cannot_be_reused(smart_env):
    client, auth, _ = smart_env
    _, q = _launch(client, auth, launch="l")
    assert client.get("/smart/callback", params={"code": "c", "state": q["state"]}).status_code == 302
    assert client.get("/smart/callback", params={"code": "c", "state": q["state"]}).status_code == 400


def test_discovery_falls_back_to_capability_statement(smart_env):
    client, auth, _ = smart_env
    auth.discovery = "metadata"
    r, _ = _launch(client, auth, launch="l")
    assert r.headers["location"].startswith(AUTHORIZE + "?")


def test_token_without_patient_is_rejected(smart_env):
    client, auth, _ = smart_env
    auth.patient = None
    _, q = _launch(client, auth, launch="l")
    r = client.get("/smart/callback", params={"code": "c", "state": q["state"]})
    assert r.status_code == 400 and "病人" in r.text


def test_unreachable_server_shows_error_page(settings):
    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    app_module.app.dependency_overrides[app_module.get_smart] = lambda: SmartManager(transport=httpx.MockTransport(refuse))
    try:
        app_module.app.dependency_overrides[app_module.get_settings] = lambda: settings
        r = TestClient(app_module.app, follow_redirects=False).get("/smart/launch", params={"iss": settings.fhir_base_url})
    finally:
        app_module.app.dependency_overrides.clear()
    assert r.status_code == 502 and "無法連線" in r.text


def test_pkce_pair_is_s256():
    verifier, challenge = pkce_pair()
    assert 43 <= len(verifier) <= 128
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenge == expected


def test_launch_rejects_unlisted_fhir_server(smart_env):
    client, auth, _ = smart_env
    for iss in ("http://169.254.169.254/latest", "https://launch.smarthealthit.org.evil.test/fhir",
                "https://launch.smarthealthit.org@evil.test/fhir", "file:///etc/passwd"):
        assert client.get("/smart/launch", params={"iss": iss}).status_code == 403, iss


def test_callback_must_come_from_the_browser_that_started(smart_env):
    client, auth, _ = smart_env
    _, q = _launch(client, auth, launch="l")
    other = TestClient(app_module.app, follow_redirects=False)
    r = other.get("/smart/callback", params={"code": "c", "state": q["state"]})
    assert r.status_code == 400 and COOKIE_NAME not in r.headers.get("set-cookie", "")
    # 原本的瀏覽器仍可完成
    assert client.get("/smart/callback", params={"code": "c", "state": q["state"]}).status_code == 302
