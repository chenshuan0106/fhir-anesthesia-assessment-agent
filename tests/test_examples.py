"""內建範例病人：說明必須和實際評估結果一致，且不需要網路或 API 金鑰。"""
from __future__ import annotations

import dataclasses

import pytest
from fastapi.testclient import TestClient

import app as app_module
from anesthesia_agent.agent import assess_snapshot
from anesthesia_agent.examples import EXAMPLES, example_request, example_snapshot


@pytest.fixture
def client(settings):
    s = dataclasses.replace(settings, agent_api_key="k1", fhir_base_url="http://unreachable.invalid")
    app_module.app.dependency_overrides[app_module.get_settings] = lambda: s
    yield TestClient(app_module.app)
    app_module.app.dependency_overrides.clear()


def _assess(example_id):
    e = EXAMPLES[example_id]
    return assess_snapshot(example_snapshot(e), example_request(e))


def _high(r):
    return [a.message for a in r.alerts if a.severity == "high"]


def test_similar_drugs():
    r = _assess("similar-drugs")
    assert any("Lisinopril" in m and "losartan" in m for m in _high(r))
    assert any("Creatinine、K" in a.message for a in r.alerts if a.severity == "moderate")
    assert r.asa.label == "至少 ASA III"


def test_blood_thinner():
    r = _assess("blood-thinner")
    assert len(_high(r)) == 1 and "拜瑞妥" in _high(r)[0] and "神經軸" in _high(r)[0]
    assert "doac" in {m.category for m in r.medication_advice}


def test_high_potassium():
    r = _assess("high-potassium")
    assert any("K 6.4" in m for m in _high(r))
    assert len([a for a in r.alerts if a.severity != "info"]) >= 5
    assert next(s for s in r.scores if s.name == "RCRI").unknown_items == 0


def test_unknown_drug():
    r = _assess("unknown-drug")
    assert len(_high(r)) == 1 and "不認得" in _high(r)[0]
    item = next(i for i in r.scores[0].items if i.label == "使用胰島素治療")
    assert item.met is None


def test_almost_empty():
    r = _assess("almost-empty")
    assert r.asa.label == "ASA 無法判定" and _high(r) == []
    assert any("沒有過敏紀錄" in a.message for a in r.alerts if a.severity == "moderate")
    assert all(s.unknown_items >= 2 for s in r.scores)


def test_child():
    r = _assess("child")
    assert r.scores == [] and r.asa.label == "ASA 無法判定"
    assert next(a for a in r.alerts if a.severity == "high").category == "不適用"
    assert {"height", "weight", "spo2"} <= set(r.patient.measurements)


def test_endpoints_need_no_key_or_network(client):
    listed = client.get("/examples").json()
    assert [e["id"] for e in listed] == list(EXAMPLES) and all(len(e["look_for"]) == 3 for e in listed)
    for e in listed:
        r = client.post(f"/examples/{e['id']}/assessments", json={"surgery": e["surgery"], "questionnaire": e["questionnaire"]})
        assert r.status_code == 200 and r.json()["patient"]["name"].startswith("範例病人")
    assert client.post("/examples/nobody/assessments", json={}).status_code == 404
    # 真實病人的端點仍需金鑰
    assert client.post("/assessments", json={"patient_id": "child"}).status_code == 401


def test_changing_answers_changes_the_result(client):
    def stop_bang(questionnaire):
        body = client.post("/examples/almost-empty/assessments", json={"questionnaire": questionnaire}).json()
        return next(s for s in body["scores"] if s["name"] == "STOP-BANG")
    before, after = stop_bang({}), stop_bang({"snoring": True, "tired": False, "observed_apnea": False, "neck_circumference_cm": 36})
    assert after["score"] == before["score"] + 1 and after["unknown_items"] == before["unknown_items"] - 4


def test_examples_are_not_exposed_to_the_llm_tool(client):
    assert not any("example" in p for p in client.get("/openapi-dify.json").json()["paths"])
