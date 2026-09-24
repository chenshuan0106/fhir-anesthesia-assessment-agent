"""評分規則單元測試（不經過 FHIR）。"""
from __future__ import annotations

from datetime import date

from anesthesia_agent.extract import normalize, parse_fhir_date
from anesthesia_agent.models import ConditionItem, Measurement, MedicationItem, PatientSnapshot, Questionnaire, SurgeryInfo
from anesthesia_agent.scoring import apfel, build_alerts, rcri, stop_bang, suggest_asa
from anesthesia_agent.terminology import CONDITION_CATEGORIES, MEDICATION_CATEGORIES, match_categories

REF = date(2026, 10, 1)


def snap(**kw) -> PatientSnapshot:
    base = dict(patient_id="x", gender="female", age=30, reference_date=REF)
    base.update(kw)
    return PatientSnapshot(**base)


def cond(*cats, onset=None) -> ConditionItem:
    return ConditionItem(text="dx", categories=list(cats), onset=onset)


def m(v, unit="") -> Measurement:
    return Measurement(value=v, unit=unit)


def test_healthy_patient_is_asa_1():
    asa = suggest_asa(snap(smoking_status="never"), SurgeryInfo())
    assert asa.suggested_class == 1 and asa.label == "ASA I"
    assert asa.confirmed is False


def test_asa_levels_and_emergency():
    assert suggest_asa(snap(conditions=[cond("hypertension")]), SurgeryInfo()).suggested_class == 2
    assert suggest_asa(snap(measurements={"bmi": m(41)}), SurgeryInfo()).suggested_class == 3
    s = snap(conditions=[cond("diabetes")], measurements={"hba1c": m(9.1)})
    assert suggest_asa(s, SurgeryInfo()).suggested_class == 3
    old_stroke = snap(conditions=[cond("cerebrovascular_disease", onset=date(2024, 1, 1))])
    assert suggest_asa(old_stroke, SurgeryInfo()).suggested_class == 3
    recent = snap(conditions=[cond("cerebrovascular_disease", onset=date(2026, 9, 1))])
    asa = suggest_asa(recent, SurgeryInfo(emergency=True))
    assert asa.suggested_class == 4 and asa.label == "ASA IV E"


def test_rcri_zero_and_unknown_creatinine():
    r = rcri(snap(), SurgeryInfo())
    assert r.score == 0 and r.unknown_items == 1 and r.max_possible_score == 1
    assert r.probability is None and "3.9%–6.0%" in r.estimated_risk
    assert r.risk_category == "低～中"
    # 病史項目：FHIR 無紀錄 → 視為陰性但標示 no_record
    assert r.no_record_items == 4
    assert {i.source for i in r.items[1:4]} == {"no_record"}
    assert "Creatinine" in r.note and "請於訪視確認" in r.note


def test_stop_bang_range_when_incomplete():
    r = stop_bang(snap(age=40, measurements={"bmi": m(24)}), Questionnaire())
    assert r.score == 0 and r.unknown_items == 4
    assert r.risk_category == "低～中" and r.max_possible_score == 4
    full = stop_bang(
        snap(age=40, measurements={"bmi": m(24)}),
        Questionnaire(snoring=False, tired=False, observed_apnea=False, neck_circumference_cm=34),
    )
    assert full.unknown_items == 0 and full.risk_category == "低"


def test_apfel_max():
    r = apfel(snap(smoking_status="never"), Questionnaire(motion_sickness=True), SurgeryInfo(postoperative_opioids=True))
    assert r.score == 4 and r.probability == 0.79 and r.risk_category == "高"


def test_alerts_malignant_hyperthermia_and_missing_labs():
    alerts = build_alerts(snap(conditions=[cond("malignant_hyperthermia")]), SurgeryInfo())
    assert alerts[0].severity == "high" and "dantrolene" in alerts[0].message
    assert any(a.category == "資料缺漏" for a in alerts)


def test_neuraxial_anticoagulant_warning():
    s = snap(medications=[MedicationItem(name="clopidogrel", categories=["antiplatelet"])])
    msg = next(a.message for a in build_alerts(s, SurgeryInfo(anesthesia_type="neuraxial")) if a.category == "抗凝/抗血小板")
    assert "ASRA" in msg


def test_terminology_matching():
    icd = [{"system": "http://hl7.org/fhir/sid/icd-10-cm", "code": "E11.65"}]
    assert "diabetes" in match_categories(icd, "", CONDITION_CATEGORIES)
    assert "hypertension" in match_categories([], "原發性高血壓", CONDITION_CATEGORIES)
    # nystatin 不該被當成 statin
    assert match_categories([], "Nystatin oral suspension", MEDICATION_CATEGORIES) == set()
    assert "ace_inhibitor_arb" in match_categories([], "Losartan 50mg", MEDICATION_CATEGORIES)


def test_unit_normalization_and_dates():
    assert normalize("hemoglobin", 120, "g/L") == (12.0, "g/dL")
    assert normalize("weight", 220, "[lb_av]")[0] == 220 * 0.45359237
    assert round(normalize("glucose", 10, "mmol/L")[0]) == 180
    assert parse_fhir_date("2026-05") == date(2026, 5, 1)
    assert parse_fhir_date("2026-05-02T23:30:00Z") == date(2026, 5, 2)
    assert parse_fhir_date("garbage") is None
