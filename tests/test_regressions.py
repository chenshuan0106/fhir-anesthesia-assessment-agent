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
    assert r.asa.needs_review and r.asa.label == "至少 ASA III"
    assert r.patient.unclassified_conditions == ["Chronic sinusitis (disorder)"]
    # 非疾病的 finding 不影響分級，但仍要列出
    assert "Prediabetes (finding)" in r.patient.other_findings


def test_asa_one_is_flagged_as_unverified():
    snap = build_snapshot({"resourceType": "Patient", "id": "x"}, [], [], [], [], REF)
    r = assess_snapshot(snap, AssessmentRequest(patient_id="x"))
    assert r.asa.suggested_class is None and r.asa.needs_review
    assert "沒有紀錄不等於沒有疾病" in r.asa.reasons[0]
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


# --------------------------------------------------------------------------
# HAPI 病人 4202 實際回應（2026/09/24 本機重測）
# --------------------------------------------------------------------------
def text_cond(cid, text, clinical="active"):
    return {
        "resourceType": "Condition",
        "id": cid,
        "code": {"text": text},
        "clinicalStatus": {"coding": [{"code": clinical}]},
    }


def text_med(rtype, mid, text):
    return {"resourceType": rtype, "id": mid, "status": "active", "medicationCodeableConcept": {"text": text}}


HAPI_4202 = dict(
    patient={"resourceType": "Patient", "id": "4202", "gender": "male", "birthDate": "1964-03-15"},
    conditions=[
        text_cond("4205", "kidney biopsy (membranous nephropathy) - 2 years ago", "resolved"),
        text_cond("4207", "laparoscopic cholecystectomy - 5 years ago", "resolved"),
        text_cond("4208", "diabetic nephropathy stage 3a"),
        text_cond("4210", "membranous nephropathy"),
    ],
    meds=[
        text_med("MedicationRequest", "100441", "Lisinopril 10 MG"),
        text_med("MedicationRequest", "100456", "Lisinopril 10 MG"),
        text_med("MedicationStatement", "4212", "empagliflozin 10mg daily"),
        text_med("MedicationStatement", "4214", "losartan 50mg daily"),
        text_med("MedicationStatement", "4216", "torsemide 10mg daily"),
    ],
)


def _hapi_4202():
    d = HAPI_4202
    snap = build_snapshot(d["patient"], d["conditions"], d["meds"], [], [], REF)
    req = AssessmentRequest(
        patient_id="4202",
        surgery=SurgeryInfo(scheduled_date=REF, high_risk_surgery=True, postoperative_opioids=True),
        questionnaire=Questionnaire(snoring=True, mallampati=2, neck_circumference_cm=42),
    )
    return assess_snapshot(snap, req)


def test_hapi_4202_matches_verified_output():
    r = _hapi_4202()
    assert r.asa.suggested_class == 3
    assert [c.categories for c in r.patient.conditions] == [
        [], [], ["chronic_kidney_disease", "diabetes"], ["chronic_kidney_disease"]
    ]


def test_hapi_4202_dual_raas_blockade_alert():
    r = _hapi_4202()
    alert = next(a for a in r.alerts if "雙重 RAAS" in a.message)
    assert alert.severity == "high"
    assert "Lisinopril 10 MG" in alert.message and "losartan 50mg daily" in alert.message


def test_single_raas_agent_has_no_dual_alert():
    snap = build_snapshot(HAPI_4202["patient"], [], [text_med("MedicationRequest", "1", "losartan 50mg")], [], [], REF)
    r = assess_snapshot(snap, AssessmentRequest(patient_id="4202"))
    assert not any("雙重 RAAS" in a.message for a in r.alerts)


def test_hapi_4202_stop_bang_p_is_uncertain_not_negative():
    r = _hapi_4202()
    sb = next(s for s in r.scores if s.name == "STOP-BANG")
    p = next(i for i in sb.items if i.label.startswith("P "))
    assert p.met is None and p.source == "missing"
    assert "torsemide" in p.evidence
    assert (sb.score, sb.max_possible_score) == (4, 8)


def test_hapi_4202_missing_renal_labs_escalated():
    r = _hapi_4202()
    missing = {a.message.split("；")[0]: a.severity for a in r.alerts if a.category == "資料缺漏"}
    assert missing["查無 Creatinine、K 檢驗結果"] == "moderate"
    assert missing["查無 Hb 檢驗結果"] == "info"
    assert any("HbA1c" in a.message for a in r.alerts)
    # moderate 的缺漏列在【注意事項】，不在【資料限制】重複
    limits = next(line for line in r.summary.splitlines() if line.startswith("【資料限制】"))
    assert "查無 Creatinine、K" not in limits
    assert r.summary.count("查無 Creatinine、K 檢驗結果") == 1
