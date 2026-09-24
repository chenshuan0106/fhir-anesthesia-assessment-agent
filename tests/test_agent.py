"""端對端：模擬 FHIR 伺服器 → 快照 → 評估 → 寫回。"""
from __future__ import annotations

import json

import httpx
import pytest

from anesthesia_agent.agent import AnesthesiaAssessmentAgent
from anesthesia_agent.models import AssessmentRequest, Questionnaire, SurgeryInfo
from anesthesia_agent.terminology import ASA_SNOMED
from tests.conftest import PID, SURGERY_DATE


def _request(**kw):
    return AssessmentRequest(
        patient_id=PID,
        surgery=SurgeryInfo(
            procedure="Laparoscopic colectomy",
            scheduled_date=SURGERY_DATE,
            high_risk_surgery=True,
            postoperative_opioids=True,
        ),
        questionnaire=Questionnaire(snoring=True),
        **kw,
    )


@pytest.mark.anyio
async def test_snapshot_extraction(settings, transport, fake_fhir):
    snap = await AnesthesiaAssessmentAgent(settings, fhir_transport=transport).snapshot(PID, SURGERY_DATE)

    assert snap.name == "王大明"
    assert snap.age == 72
    # refuted 的氣喘被排除
    assert [c.text for c in snap.conditions] == ["Essential hypertension", "Type 2 diabetes mellitus", "NSTEMI", "Obstructive sleep apnea"]
    assert "myocardial_infarction" in snap.conditions[2].categories
    # 單位轉換：m→cm、umol/L→mg/dL
    assert snap.measurements["height"].value == 170
    assert snap.measurements["creatinine"].value == pytest.approx(2.3, abs=0.01)
    assert snap.bmi == pytest.approx(36.0, abs=0.1)
    # 取最新 Hb，並計算資料天數
    assert snap.measurements["hemoglobin"].value == 11.2
    assert snap.measurements["hemoglobin"].days_old == 13
    # 血壓 panel component（第二頁分頁也有抓到）
    assert snap.measurements["systolic_bp"].value == 185
    assert snap.measurements["potassium"].value == 5.3
    assert snap.smoking_status == "former"
    # 藥物：ATC、_include 的 Medication、純文字
    cats = {m.name: m.categories for m in snap.medications}
    assert cats == {
        "insulin glargine": ["insulin"],
        "Eliquis 5mg": ["doac"],
        "Dapagliflozin 10 mg": ["sglt2_inhibitor"],
    }
    # resolved 的過敏被排除
    assert [a.substance for a in snap.allergies] == ["Rocuronium"]
    assert snap.allergies[0].anesthesia_relevant

    # 帶了 Bearer token
    assert all(r.headers["authorization"] == "Bearer secret-token" for r in fake_fhir.requests)


@pytest.mark.anyio
async def test_full_assessment(settings, transport, fake_fhir):
    result = await AnesthesiaAssessmentAgent(settings, fhir_transport=transport).run(_request())

    assert result.asa.suggested_class == 4
    assert result.asa.label == "ASA IV"
    assert any("心肌梗塞" in r for r in result.asa.reasons)

    scores = {s.name: s for s in result.scores}
    assert scores["RCRI"].score == 4  # 高風險手術 + IHD + insulin + Cr>2
    assert scores["RCRI"].probability == 0.15
    assert scores["STOP-BANG"].score == 5
    assert scores["STOP-BANG"].unknown_items == 3
    assert scores["STOP-BANG"].risk_category.startswith("高")
    assert scores["Apfel PONV"].score == 2  # 不吸菸 + 術後鴉片類
    # PONV 病史未知 → 以範圍表示、不給單一機率
    assert scores["Apfel PONV"].max_possible_score == 3
    assert scores["Apfel PONV"].probability is None
    assert scores["Apfel PONV"].risk_category == "中～高"
    assert "39.0%–61.0%" in scores["Apfel PONV"].estimated_risk

    high = [a.category for a in result.alerts if a.severity == "high"]
    assert {"過敏", "抗凝/抗血小板", "血壓"} <= set(high)
    moderate = [a.message for a in result.alerts if a.severity == "moderate"]
    assert any("Hb 11.2" in m for m in moderate)
    assert any("K 5.3" in m for m in moderate)
    assert result.alerts[0].severity == "high"

    assert {m.category for m in result.medication_advice} == {"insulin", "doac", "sglt2_inhibitor"}
    assert any("OSA" in a for a in result.airway)
    assert "ASA IV" in result.summary and "王大明" in result.summary
    assert result.write_back is None and result.narrative is None
    assert fake_fhir.transactions == []


@pytest.mark.anyio
async def test_write_back_transaction(settings, transport, fake_fhir):
    result = await AnesthesiaAssessmentAgent(settings, fhir_transport=transport).run(_request(write_back=True))

    assert result.write_back.success
    assert result.write_back.created == ["Observation/100", "RiskAssessment/101"]

    (bundle,) = fake_fhir.transactions
    assert bundle["type"] == "transaction"
    obs, risk = (e["resource"] for e in bundle["entry"])
    assert obs["status"] == risk["status"] == "preliminary"
    assert obs["valueCodeableConcept"]["coding"][0]["code"] == ASA_SNOMED[4][0]
    assert risk["subject"]["reference"] == f"Patient/{PID}"
    assert risk["basis"][0]["reference"] == bundle["entry"][0]["fullUrl"]
    basis = {b["reference"] for b in risk["basis"]}
    assert "Condition/c3" in basis and "Condition/c5" not in basis
    assert [p["probabilityDecimal"] for p in risk["prediction"] if "probabilityDecimal" in p] == [0.15]


@pytest.mark.anyio
async def test_narrative_via_dify_excludes_identifiers(settings, transport):
    sent = {}

    def dify(request: httpx.Request) -> httpx.Response:
        sent["url"] = str(request.url)
        sent["auth"] = request.headers["authorization"]
        sent["body"] = json.loads(request.content)
        return httpx.Response(200, json={"answer": "摘要內容"})

    agent = AnesthesiaAssessmentAgent(settings, fhir_transport=transport, dify_transport=httpx.MockTransport(dify))
    result = await agent.run(_request(include_narrative=True))

    assert result.narrative == "摘要內容"
    assert sent["url"] == "http://dify.test/v1/chat-messages"
    assert sent["auth"] == "Bearer dify-key"
    assert "王大明" not in sent["body"]["query"]
    assert "1954-03-10" not in sent["body"]["query"]


@pytest.mark.anyio
async def test_narrative_failure_is_non_fatal(settings, transport):
    agent = AnesthesiaAssessmentAgent(
        settings, fhir_transport=transport, dify_transport=httpx.MockTransport(lambda r: httpx.Response(500))
    )
    result = await agent.run(_request(include_narrative=True))
    assert result.narrative is None
    assert result.asa.suggested_class == 4
