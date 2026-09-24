"""2026/09/24 測試報告（HAPI 病人 4202，Synthea 格式資料）所發現問題的回歸測試。"""
from __future__ import annotations

from datetime import date

import httpx
import pytest
from fastapi.testclient import TestClient

import app as app_module
from anesthesia_agent.agent import AnesthesiaAssessmentAgent, assess_snapshot
from anesthesia_agent.extract import build_snapshot
from anesthesia_agent.models import AssessmentRequest, Questionnaire, SurgeryInfo

SCT = "http://snomed.info/sct"
REF = date(2026, 10, 1)


def cond(cid, code, display, clinical="active"):
    return {
        "resourceType": "Condition",
        "id": cid,
        "code": {"coding": [{"system": SCT, "code": code, "display": display}], "text": display},
        "clinicalStatus": {"coding": [{"code": clinical}]},
        "verificationStatus": {"coding": [{"code": "confirmed"}]},
        "onsetDateTime": "2015-06-01",
    }


def med(mid, text):
    return {"resourceType": "MedicationRequest", "id": mid, "status": "active", "medicationCodeableConcept": {"text": text}}


SYNTHEA_PATIENT = {"resourceType": "Patient", "id": "4202", "gender": "female", "birthDate": "1968-04-02"}
SYNTHEA_CONDITIONS = [
    cond("d1", "127013003", "Diabetic renal disease (disorder)"),
    cond("d2", "77182004", "Membranous glomerulonephritis (disorder)"),
    cond("d3", "15777000", "Prediabetes (finding)"),
    cond("d4", "72892002", "Normal pregnancy (finding)", clinical="resolved"),
    cond("d5", "160903007", "Full-time employment (finding)"),
    cond("d6", "40055000", "Chronic sinusitis (disorder)"),
]
SYNTHEA_MEDS = [
    med("m1", "lisinopril 10 MG Oral Tablet"),
    med("m2", "Lisinopril  10 MG  Oral Tablet"),
    med("m3", "Losartan 50 MG Oral Tablet"),
]


def _result():
    snap = build_snapshot(SYNTHEA_PATIENT, SYNTHEA_CONDITIONS, SYNTHEA_MEDS, [], [], REF)
    req = AssessmentRequest(
        patient_id="4202",
        surgery=SurgeryInfo(scheduled_date=REF, high_risk_surgery=True, postoperative_opioids=True),
        questionnaire=Questionnaire(snoring=True, mallampati=2, neck_circumference_cm=42),
    )
    return snap, assess_snapshot(snap, req)


def test_renal_conditions_are_classified():
    snap, _ = _result()
    cats = {c.text: c.categories for c in snap.conditions}
    assert cats["Diabetic renal disease (disorder)"] == ["chronic_kidney_disease", "diabetes"]
    assert cats["Membranous glomerulonephritis (disorder)"] == ["chronic_kidney_disease"]
    assert cats["Prediabetes (finding)"] == []  # 糖尿病前期不是糖尿病
    assert cats["Normal pregnancy (finding)"] == []  # 已 resolved 的懷孕不算
    assert not next(c for c in snap.conditions if c.source == "Condition/d4").active


def test_asa_no_longer_contradicts_history():
    _, r = _result()
    assert r.asa.suggested_class == 3
    assert any("糖尿病合併腎臟疾病" in x for x in r.asa.reasons)
    assert not any("未發現系統性疾病" in x for x in r.asa.reasons)
    # 未分類的臨床診斷需人工確認；社會性 finding 不列入
    assert r.asa.needs_review
    assert r.patient.unclassified_conditions == ["Chronic sinusitis (disorder)"]


def test_asa_one_is_flagged_as_unverified():
    snap = build_snapshot({"resourceType": "Patient", "id": "x"}, [], [], [], [], REF)
    r = assess_snapshot(snap, AssessmentRequest(patient_id="x"))
    assert r.asa.suggested_class == 1 and r.asa.needs_review
    assert "無紀錄不等於無疾病" in r.asa.reasons[0]
    assert "不代表病人無疾病" in r.summary


def test_no_record_vs_negative_and_ranges():
    _, r = _result()
    rcri = next(s for s in r.scores if s.name == "RCRI")
    by_label = {i.label: i for i in rcri.items}
    assert by_label["缺血性心臟病"].met is False and by_label["缺血性心臟病"].source == "no_record"
    assert by_label["缺血性心臟病"].evidence
    assert by_label["術前 Creatinine > 2.0 mg/dL"].met is None
    assert by_label["術前 Creatinine > 2.0 mg/dL"].source == "missing"
    assert (rcri.score, rcri.max_possible_score) == (1, 2)
    assert rcri.probability is None and rcri.score_text == "1–2/6 分"

    apfel = next(s for s in r.scores if s.name == "Apfel PONV")
    # 女性 + 術後鴉片類已知；吸菸狀態與 PONV 病史未知 → 不能只標「低」
    assert (apfel.score, apfel.max_possible_score) == (2, 4)
    assert apfel.risk_category == "中～高"


def test_duplicate_medications_merged_with_sources():
    snap, r = _result()
    lisinopril = [m for m in snap.medications if "lisinopril" in m.name.lower()]
    assert len(lisinopril) == 1
    assert lisinopril[0].sources == ["MedicationRequest/m1", "MedicationRequest/m2"]
    acei = [a for a in r.medication_advice if a.category == "ace_inhibitor_arb"]
    assert len(acei) == 1
    assert acei[0].medication == "lisinopril 10 MG Oral Tablet、Losartan 50 MG Oral Tablet"


def test_summary_includes_data_limitations():
    _, r = _result()
    limits = next(line for line in r.summary.splitlines() if line.startswith("【資料限制】"))
    for word in ("Hb", "血小板", "Creatinine", "BMI", "Chronic sinusitis", "RCRI"):
        assert word in limits
    assert "1–2/6 分" in r.summary


def test_mallampati_input_is_reported():
    _, r = _result()
    assert any("Mallampati 2 級" in a for a in r.airway)


def test_fhir_timeout_returns_504(settings):
    def timeout(request):
        raise httpx.ReadTimeout("timed out", request=request)

    app_module.app.dependency_overrides[app_module.get_agent] = lambda: AnesthesiaAssessmentAgent(
        settings, fhir_transport=httpx.MockTransport(timeout)
    )
    try:
        r = TestClient(app_module.app).post("/assessments", json={"patient_id": "4202"})
    finally:
        app_module.app.dependency_overrides.clear()
    assert r.status_code == 504
    assert "逾時" in r.json()["detail"]


@pytest.mark.anyio
async def test_fhir_connection_error_is_fhir_error(settings):
    from anesthesia_agent.fhir_client import FhirError

    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    agent = AnesthesiaAssessmentAgent(settings, fhir_transport=httpx.MockTransport(refuse))
    with pytest.raises(FhirError) as e:
        await agent.snapshot("4202")
    assert e.value.status_code == 502
