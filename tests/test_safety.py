"""病人安全回歸測試：來自 2026-12-24 的對抗性測試。

核心要求：系統沒看懂或沒讀到的東西必須告訴使用者，不得靜默略過。
"""
from __future__ import annotations

from datetime import date

import httpx
import pytest

from anesthesia_agent.agent import AnesthesiaAssessmentAgent, assess_snapshot
from anesthesia_agent.extract import _smoking_from, build_snapshot
from anesthesia_agent.fhir_client import FhirClient, FhirError
from anesthesia_agent.models import AssessmentRequest, SurgeryInfo

REF = date(2026, 10, 1)
LOINC = "http://loinc.org"
ATC = "http://www.whocc.no/atc"
ADULT = {"resourceType": "Patient", "id": "x", "gender": "male", "birthDate": "1966-01-01"}


def cond(text, **extra):
    return {"resourceType": "Condition", "id": "c", "code": {"text": text},
            "clinicalStatus": {"coding": [{"code": "active"}]}, **extra}


def med(text, atc=None):
    cc = {"text": text}
    if atc:
        cc["coding"] = [{"system": ATC, "code": atc}]
    return {"resourceType": "MedicationRequest", "id": text, "status": "active", "medicationCodeableConcept": cc}


def obs(loinc, value, unit, when="2026-09-30", oid="o"):
    return {"resourceType": "Observation", "id": oid, "status": "final",
            "code": {"coding": [{"system": LOINC, "code": loinc}]}, "effectiveDateTime": when,
            "valueQuantity": {"value": value, "unit": unit}}


def run(conds=(), meds=(), allergies=(), observations=(), patient=ADULT, **surgery):
    snap = build_snapshot(patient, list(conds), list(meds), list(allergies), list(observations), REF)
    return assess_snapshot(snap, AssessmentRequest(patient_id="x", surgery=SurgeryInfo(**surgery)))


def alerts(r, *severities):
    return [a.message for a in r.alerts if a.severity in severities]


# ---------------- 用藥 ----------------
@pytest.mark.parametrize("name,category", [
    ("可邁丁錠", "vitamin_k_antagonist"), ("拜瑞妥膜衣錠", "doac"), ("保栓通膜衣錠", "antiplatelet"),
    ("Bokey 100mg", "antiplatelet"), ("伯基腸溶微粒膠囊", "antiplatelet"), ("Lantus SoloStar", "insulin"),
    ("NovoRapid", "insulin"), ("Jardiance 10mg", "sglt2_inhibitor"), ("Forxiga 10mg", "sglt2_inhibitor"),
    ("Xigduo XR", "sglt2_inhibitor"), ("恩排糖", "sglt2_inhibitor"), ("Rybelsus 7mg", "glp1_agonist"),
    ("Diovan 80mg", "ace_inhibitor_arb"), ("Concor 5mg", "beta_blocker"), ("Arixtra", "fondaparinux"),
])
def test_taiwan_brand_names(name, category):
    assert category in run(meds=[med(name)]).patient.medications[0].categories


def test_unknown_medication_is_never_silent():
    r = run(meds=[med("某未知藥品 5mg")], anesthesia_type="neuraxial")
    message = next(a for a in r.alerts if a.category == "未辨識用藥")
    assert message.severity == "high" and "某未知藥品 5mg" in message.message
    assert "某未知藥品 5mg" in r.summary
    # 有未辨識的藥時，不能斷定病人沒有使用胰島素
    insulin = next(i for i in r.scores[0].items if i.label == "使用胰島素治療")
    assert insulin.met is None


def test_medication_without_readable_name_is_listed():
    r = run(meds=[{"resourceType": "MedicationRequest", "id": "9", "status": "active",
                   "medicationReference": {"reference": "Medication/missing"}}])
    assert "無法讀取藥名：MedicationRequest/9" in " ".join(alerts(r, "moderate", "high"))


def test_combination_product_gets_every_component_advice():
    r = run(meds=[med("釋多糖", atc="A10BD15"), med("Soliqua")])
    assert {"sglt2_inhibitor", "insulin", "glp1_agonist"} <= {m.category for m in r.medication_advice}


def test_same_drug_keeps_the_coded_classification():
    r = run(meds=[med("Brand Z"), med("Brand Z", atc="B01AF01")])
    assert r.patient.medications[0].categories == ["doac"] and not r.patient.unrecognized_medications


def test_topical_products_are_not_treated_as_systemic():
    r = run(meds=[med("Timolol 0.5% eye drops"), med("Hydrocortisone 1% cream")])
    assert r.medication_advice == [] and not r.patient.unrecognized_medications
    assert "Timolol" in " ".join(alerts(r, "info"))


# ---------------- 診斷 ----------------
@pytest.mark.parametrize("text", [
    "Diabetes insipidus", "Herpangina", "Heat stroke", "No history of diabetes", "否認糖尿病", "Pregnancy test negative",
])
def test_lookalike_or_negated_text_is_not_a_diagnosis(text):
    r = run([cond(text)])
    assert r.patient.conditions[0].categories == []
    assert r.asa.suggested_class is None
    assert text in r.summary  # 不分類，但要列出


def test_common_wording_still_matches():
    r = run([cond("Type 2 diabetes mellitus without complications"), cond("Essential hypertension with pulmonary edema"),
             cond("CAD s/p PCI")])
    assert [c.categories for c in r.patient.conditions] == [["diabetes"], ["hypertension"], ["ischemic_heart_disease"]]


def test_unconfirmed_diagnosis_is_flagged_not_counted():
    for c in (cond("Rule out myocardial infarction"), cond("疑似心肌梗塞"),
              cond("Myocardial infarction", verificationStatus={"coding": [{"code": "provisional"}]}, onsetDateTime="2026-09-20")):
        r = run([c])
        assert r.asa.suggested_class is None and r.asa.needs_review
        assert any(a.category == "未確診" for a in r.alerts)
        assert next(i for i in r.scores[0].items if i.label == "缺血性心臟病").met is None


def test_recorded_date_is_not_event_date():
    r = run([cond("Old myocardial infarction 2010", recordedDate="2026-09-20")])
    assert r.asa.suggested_class == 3 and r.asa.needs_review
    assert any(a.category == "日期不明" for a in r.alerts)


def test_year_only_onset_is_uncertain_when_it_may_be_recent():
    assert run([cond("Stroke", onsetDateTime="2026")]).asa.needs_review
    assert not run([cond("Stroke", onsetDateTime="2020")]).asa.needs_review


@pytest.mark.parametrize("text", [
    "Diabetic ketoacidosis", "Hypertensive crisis", "Morbid obesity", "CKD stage 5 on HD", "Unstable angina", "惡性高血壓",
])
def test_recognised_disease_with_severe_wording_is_escalated(text):
    r = run([cond(text)])
    assert r.asa.label.startswith("至少") and r.asa.needs_review
    assert any("急性或嚴重" in m and text in m for m in alerts(r, "high"))


@pytest.mark.parametrize("text", ["Septic shock", "敗血症", "Acute respiratory distress syndrome"])
def test_life_threatening_disease_is_asa_4(text):
    r = run([cond(text)])
    assert r.asa.suggested_class == 4 and alerts(r, "high")


@pytest.mark.parametrize("text", ["Myasthenia gravis", "Duchenne muscular dystrophy", "Pheochromocytoma"])
def test_high_impact_disease_alerts_and_reports_minimum(text):
    r = run([cond(text)])
    assert r.asa.label == "至少 ASA II" and alerts(r, "high")


def test_unknown_diagnosis_blocks_asa():
    r = run([cond("Some rare disease")])
    assert r.asa.label == "ASA 無法判定"
    assert any("Some rare disease" in x for x in r.asa.reasons) and "Some rare disease" in r.summary


@pytest.mark.parametrize("text", ["Family history of malignant hyperthermia", "疑似惡性高熱"])
def test_malignant_hyperthermia_risk_always_warns(text):
    assert any("惡性高熱" in m for m in alerts(run([cond(text)]), "high"))


# ---------------- 危急值 ----------------
@pytest.mark.parametrize("loinc,value,unit,word", [
    ("8480-6", 70, "mmHg", "低血壓"), ("2345-7", 40, "mg/dL", "血糖"), ("8310-5", 40, "Cel", "體溫"),
    ("3173-2", 90, "s", "aPTT"), ("10230-1", 20, "%", "LVEF"), ("2951-2", 118, "mmol/L", "Na"),
    ("9279-1", 36, "/min", "呼吸"), ("8867-4", 35, "/min", "心率"), ("2160-0", 6.0, "mg/dL", "Creatinine"),
])
def test_critical_values_raise_high_alert(loinc, value, unit, word):
    r = run(observations=[obs(loinc, value, unit)])
    assert any(word in m and "2026-09-30" in m for m in alerts(r, "high"))


def test_unknown_unit_or_impossible_value_is_reported_not_used():
    for o in (obs("718-7", 120, ""), obs("718-7", 7, "g/mL"), obs("718-7", 120, "g/dL")):
        r = run(observations=[o])
        assert "hemoglobin" not in r.patient.measurements
        assert any("Hb" in m and "未採用" in m for m in alerts(r, "moderate"))


def test_text_result_is_reported():
    o = obs("2823-3", 0, "")
    del o["valueQuantity"]
    o["valueString"] = "6.8 H"
    assert any("K 有一筆結果不是數值格式" in m for m in alerts(run(observations=[o]), "moderate"))


def test_latest_result_uses_time_not_only_date():
    r = run(observations=[obs("718-7", 13, "g/dL", "2026-09-30T08:00:00+08:00", "a"),
                          obs("718-7", 7, "g/dL", "2026-09-30T20:00:00+08:00", "b")])
    assert r.patient.measurements["hemoglobin"].value == 7


def test_conflicting_same_time_results_are_reported():
    r = run(observations=[obs("718-7", 13, "g/dL", oid="a"), obs("718-7", 7, "g/dL", oid="b")])
    assert any("同一時間有不同結果" in m for m in alerts(r, "moderate"))


def test_stale_normal_creatinine_is_not_reassuring():
    item = lambda v: next(i for i in run(observations=[obs("2160-0", v, "mg/dL", "2012-01-01")]).scores[0].items if "Creatinine" in i.label)  # noqa: E731
    assert item(0.9).met is None and "已過期" in item(0.9).evidence
    assert item(3.0).met is True and "2012-01-01" in item(3.0).evidence


# ---------------- 過敏、吸菸、年齡 ----------------
def test_missing_allergy_record_is_highlighted():
    r = run()
    assert any("沒有過敏紀錄" in m for m in alerts(r, "moderate")) and "沒有過敏紀錄" in r.summary
    nka = {"resourceType": "AllergyIntolerance", "id": "n", "code": {"text": "No known allergies"}}
    r = run(allergies=[nka])
    assert r.patient.allergy_status == "none_known" and not any(a.category == "過敏" for a in r.alerts)


def test_every_allergy_appears_and_anaphylaxis_is_high():
    r = run(allergies=[
        {"resourceType": "AllergyIntolerance", "id": "1", "code": {"text": "花生"}},
        {"resourceType": "AllergyIntolerance", "id": "2", "code": {"text": "顯影劑"}, "reaction": [{"manifestation": [{"text": "Anaphylaxis"}]}]},
    ])
    assert any("花生" in m for m in alerts(r, "moderate")) and any("顯影劑" in m for m in alerts(r, "high"))


@pytest.mark.parametrize("text,expected", [("Non-smoker", "never"), ("Nonsmoker", "never"), ("Ex-smoker", "former"), ("Smoker", "current")])
def test_smoking_text(text, expected):
    assert _smoking_from({"text": text}) == expected


def test_adult_rules_are_not_applied_to_children():
    child = {**ADULT, "birthDate": "2023-05-01"}
    r = run([cond("Asthma")], observations=[obs("8480-6", 88, "mmHg"), obs("2345-7", 40, "mg/dL")], patient=child)
    assert r.scores == [] and r.asa.suggested_class is None
    assert any("成人評分" in m for m in alerts(r, "high"))
    assert any("血糖" in m for m in alerts(r, "high")) and not any("低血壓" in m for m in alerts(r, "high"))


# ---------------- 讀取失敗 ----------------
def _server(status_for=None, status=404):
    def handler(q):
        if "/Patient/" in q.url.path:
            return httpx.Response(200, json=ADULT)
        if status_for and q.url.path.endswith(status_for):
            return httpx.Response(status, json={})
        return httpx.Response(200, json={"resourceType": "Bundle"})
    return httpx.MockTransport(handler)


@pytest.mark.anyio
@pytest.mark.parametrize("resource,word", [
    ("MedicationStatement", "用藥"), ("Condition", "診斷"), ("AllergyIntolerance", "過敏"), ("Observation", "檢驗"),
])
async def test_unsupported_resource_continues_with_high_alert(settings, resource, word):
    r = await AnesthesiaAssessmentAgent(settings, fhir_transport=_server(resource)).run(AssessmentRequest(patient_id="x"))
    assert any(word in m and "讀取不完整" in m for m in alerts(r, "high"))
    if resource == "Condition":
        assert next(i for i in r.scores[0].items if i.label == "缺血性心臟病").met is None


@pytest.mark.anyio
@pytest.mark.parametrize("status", [401, 500, 503])
async def test_auth_or_server_failure_still_fails(settings, status):
    with pytest.raises(FhirError):
        await AnesthesiaAssessmentAgent(settings, fhir_transport=_server("Condition", status)).run(AssessmentRequest(patient_id="x"))


@pytest.mark.anyio
async def test_truncated_and_cross_host_pages_are_reported():
    seen = []

    def handler(nxt):
        def h(q):
            seen.append(q.url.host)
            return httpx.Response(200, json={"entry": [{"resource": {"resourceType": "Condition"}}], "link": [{"relation": "next", "url": nxt}]})
        return httpx.MockTransport(h)

    async with FhirClient("http://e/f", token="t", max_pages=3, transport=handler("http://e/f/next")) as c:
        r = await c.search("Condition", {})
        assert len(r.resources) == 3 and "超過 3 頁" in r.problem
    seen.clear()
    async with FhirClient("http://e/f", token="t", transport=handler("http://evil/next")) as c:
        r = await c.search("Condition", {})
        assert r.problem and seen == ["e"]  # 權杖不會送到其他主機


def test_emergency_is_not_assumed_fasted():
    assert any("飽胃" in x for x in run(emergency=True).fasting_instructions)


def test_unanswered_surgery_risk_is_unknown_not_low():
    item = run().scores[0].items[0]
    assert item.met is None and item.source == "missing"
