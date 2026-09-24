"""從 FHIR R4 伺服器蒐集麻醉評估所需資料，整理成 PatientSnapshot。"""
from __future__ import annotations

import asyncio
from datetime import date, datetime
from typing import Optional

from .fhir_client import FhirClient
from .models import AllergyItem, ConditionItem, Measurement, MedicationItem, PatientSnapshot
from .terminology import (
    ANESTHESIA_RELEVANT_ALLERGENS,
    BP_PANEL_CODES,
    CONDITION_CATEGORIES,
    HISTORY_CATEGORIES,
    LOINC,
    MEDICATION_CATEGORIES,
    MEDICATION_CATEGORY_PRIORITY,
    NON_CLINICAL_SEMANTIC_TAGS,
    OBSERVATION_CODES,
    SMOKING_CURRENT,
    SMOKING_FORMER,
    SMOKING_NEVER,
    SNOMED,
    match_categories,
)

LOINC_TO_KEY = {code: key for key, codes in OBSERVATION_CODES.items() for code in codes}
EXCLUDED_VERIFICATION = {"refuted", "entered-in-error"}
INACTIVE_CLINICAL = {"inactive", "resolved", "remission"}


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------
def parse_fhir_date(value: Optional[str]) -> Optional[date]:
    """FHIR date/dateTime/instant → date（支援 YYYY、YYYY-MM）。"""
    if not value:
        return None
    try:
        if "T" in value:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
        parts = value.split("-")
        y = int(parts[0])
        m = int(parts[1]) if len(parts) > 1 else 1
        d = int(parts[2]) if len(parts) > 2 else 1
        return date(y, m, d)
    except (ValueError, IndexError):
        return None


def cc_text(cc: Optional[dict]) -> str:
    if not cc:
        return ""
    if cc.get("text"):
        return cc["text"]
    for c in cc.get("coding", []):
        if c.get("display"):
            return c["display"]
    for c in cc.get("coding", []):
        if c.get("code"):
            return c["code"]
    return ""


def cc_codes(cc: Optional[dict]) -> list[dict]:
    return (cc or {}).get("coding", [])


def ref(resource: dict) -> Optional[str]:
    if resource.get("resourceType") and resource.get("id"):
        return f"{resource['resourceType']}/{resource['id']}"
    return None


def status_code(cc: Optional[dict]) -> Optional[str]:
    codes = cc_codes(cc)
    return codes[0].get("code") if codes else None


def calc_age(birth: Optional[date], on: date) -> Optional[int]:
    if not birth:
        return None
    return on.year - birth.year - ((on.month, on.day) < (birth.month, birth.day))


def format_name(patient: dict) -> Optional[str]:
    names = patient.get("name") or []
    if not names:
        return None
    n = next((x for x in names if x.get("use") == "official"), names[0])
    if n.get("text"):
        return n["text"]
    return " ".join([*n.get("given", []), n.get("family", "")]).strip() or None


# --------------------------------------------------------------------------
# 單位正規化
# --------------------------------------------------------------------------
def normalize(key: str, value: float, unit: str) -> tuple[float, str]:
    u = (unit or "").strip()
    ul = u.lower()
    if key == "height":
        if ul == "m":
            return value * 100, "cm"
        if ul in ("[in_i]", "in"):
            return value * 2.54, "cm"
        return value, "cm"
    if key == "weight":
        if ul in ("[lb_av]", "lb", "lbs"):
            return value * 0.45359237, "kg"
        if ul == "g":
            return value / 1000, "kg"
        return value, "kg"
    if key == "hemoglobin":
        if ul == "g/l":
            return value / 10, "g/dL"
        if ul == "mmol/l":
            return value * 1.611, "g/dL"
        return value, "g/dL"
    if key == "creatinine":
        if ul in ("umol/l", "µmol/l", "μmol/l"):
            return value / 88.4, "mg/dL"
        return value, "mg/dL"
    if key == "glucose":
        if ul == "mmol/l":
            return value * 18.016, "mg/dL"
        return value, "mg/dL"
    if key == "platelets":
        # 10*3/uL == 10*9/L == K/uL；若以 /uL 表示則除以 1000
        if ul in ("/ul", "/mm3", "1/ul"):
            return value / 1000, "10^3/uL"
        return value, "10^3/uL"
    if key == "temperature" and ul in ("[degf]", "degf", "°f"):
        return (value - 32) * 5 / 9, "Cel"
    if key == "hba1c" and ul == "mmol/mol":
        return value / 10.929 + 2.15, "%"
    return value, u


# --------------------------------------------------------------------------
# 資源 → 模型
# --------------------------------------------------------------------------
def parse_condition(res: dict) -> Optional[ConditionItem]:
    if status_code(res.get("verificationStatus")) in EXCLUDED_VERIFICATION:
        return None
    code = res.get("code")
    text = cc_text(code) or "未命名診斷"
    clinical = status_code(res.get("clinicalStatus"))
    active = clinical not in INACTIVE_CLINICAL
    categories = match_categories(cc_codes(code), text, CONDITION_CATEGORIES)
    if not active:
        # 已痊癒的診斷（例如過去的懷孕、急性腎損傷）不算目前疾病，只保留病史類
        categories &= HISTORY_CATEGORIES
    return ConditionItem(
        text=text,
        categories=sorted(categories),
        clinical_status=clinical,
        active=active,
        onset=parse_fhir_date(res.get("onsetDateTime") or (res.get("onsetPeriod") or {}).get("start") or res.get("recordedDate")),
        source=ref(res),
    )


def _classify_medication(codings: list[dict], text: str) -> list[str]:
    hits = match_categories(codings, text, MEDICATION_CATEGORIES)
    # SGLT2 / GLP-1 同時會命中 A10B 口服降血糖藥前綴，保留較具體的分類
    if hits & {"sglt2_inhibitor", "glp1_agonist"}:
        hits.discard("oral_hypoglycemic")
    return [c for c in MEDICATION_CATEGORY_PRIORITY if c in hits]


def parse_medication(res: dict, medications_by_ref: dict[str, dict]) -> Optional[MedicationItem]:
    cc = res.get("medicationCodeableConcept")
    if cc is None and (mref := (res.get("medicationReference") or {}).get("reference")):
        med = medications_by_ref.get(mref)
        if med is None and mref.startswith("#"):
            med = next((c for c in res.get("contained", []) if f"#{c.get('id')}" == mref), None)
        cc = (med or {}).get("code") or {"text": (res.get("medicationReference") or {}).get("display", "")}
    name = cc_text(cc)
    if not name:
        return None
    return MedicationItem(
        name=name,
        categories=_classify_medication(cc_codes(cc), name),
        status=res.get("status"),
        source=ref(res),
    )


def parse_allergy(res: dict) -> Optional[AllergyItem]:
    if status_code(res.get("verificationStatus")) in EXCLUDED_VERIFICATION:
        return None
    if status_code(res.get("clinicalStatus")) in ("inactive", "resolved"):
        return None
    substance = cc_text(res.get("code")) or "未命名過敏原"
    reactions = [
        cc_text(m)
        for r in res.get("reaction", [])
        for m in r.get("manifestation", [])
        if cc_text(m)
    ]
    lowered = substance.lower()
    return AllergyItem(
        substance=substance,
        criticality=res.get("criticality"),
        reactions=reactions,
        anesthesia_relevant=any(a in lowered for a in ANESTHESIA_RELEVANT_ALLERGENS),
        source=ref(res),
    )


def _loinc_codes(cc: Optional[dict]) -> list[str]:
    return [c.get("code") for c in cc_codes(cc) if (c.get("system") or "") == LOINC and c.get("code")]


def extract_observations(observations: list[dict], ref_date: date) -> tuple[dict[str, Measurement], str]:
    """取每種量測的最新值，並判斷吸菸狀態。"""
    latest: dict[str, Measurement] = {}
    smoking = "unknown"
    smoking_date: Optional[date] = None

    def consider(key: str, vq: dict, eff: Optional[date], source: Optional[str]) -> None:
        if vq.get("value") is None:
            return
        value, unit = normalize(key, float(vq["value"]), vq.get("unit") or vq.get("code") or "")
        current = latest.get(key)
        if current is None or (eff and (current.effective is None or eff > current.effective)):
            latest[key] = Measurement(
                value=round(value, 2),
                unit=unit,
                effective=eff,
                days_old=(ref_date - eff).days if eff else None,
                source=source,
            )

    for obs in observations:
        if obs.get("status") in ("entered-in-error", "cancelled"):
            continue
        eff = parse_fhir_date(obs.get("effectiveDateTime") or (obs.get("effectivePeriod") or {}).get("start") or obs.get("issued"))
        source = ref(obs)
        codes = _loinc_codes(obs.get("code"))

        if "72166-2" in codes:
            status = _smoking_from(obs.get("valueCodeableConcept"))
            if status != "unknown" and (smoking_date is None or (eff and eff > smoking_date)):
                smoking, smoking_date = status, eff
            continue

        for code in codes:
            if (key := LOINC_TO_KEY.get(code)) and "valueQuantity" in obs:
                consider(key, obs["valueQuantity"], eff, source)
                break

        # 血壓 panel 的 component
        if any(c in BP_PANEL_CODES for c in codes) or obs.get("component"):
            for comp in obs.get("component", []):
                for code in _loinc_codes(comp.get("code")):
                    if (key := LOINC_TO_KEY.get(code)) and "valueQuantity" in comp:
                        consider(key, comp["valueQuantity"], eff, source)
    return latest, smoking


def _smoking_from(cc: Optional[dict]) -> str:
    for c in cc_codes(cc):
        if c.get("system") == SNOMED:
            if c.get("code") in SMOKING_CURRENT:
                return "current"
            if c.get("code") in SMOKING_FORMER:
                return "former"
            if c.get("code") in SMOKING_NEVER:
                return "never"
    text = cc_text(cc).lower()
    if "former" in text or "ex-smoker" in text or "已戒" in text:
        return "former"
    if "never" in text or "從不" in text or "不吸菸" in text:
        return "never"
    if "smoker" in text or "吸菸" in text:
        return "current"
    return "unknown"


def _norm_name(name: str) -> str:
    return " ".join(name.casefold().split())


def merge_medications(meds: list[MedicationItem]) -> list[MedicationItem]:
    """同名藥物（不同 MedicationRequest / Statement）合併成一筆，保留所有來源。"""
    merged: dict[str, MedicationItem] = {}
    for m in meds:
        key = _norm_name(m.name)
        if key in merged:
            if m.source and m.source not in merged[key].sources:
                merged[key].sources.append(m.source)
        else:
            merged[key] = m.model_copy(update={"sources": [m.source] if m.source else []})
    return list(merged.values())


def unclassified(conditions: list[ConditionItem]) -> list[str]:
    """active 但未分類、且看起來是臨床疾病（非社會/行政性 finding）的診斷。"""
    out: list[str] = []
    for c in conditions:
        if c.active and not c.categories and not c.text.lower().endswith(NON_CLINICAL_SEMANTIC_TAGS):
            if c.text not in out:
                out.append(c.text)
    return out


def build_snapshot(
    patient: dict,
    conditions: list[dict],
    med_resources: list[dict],
    allergies: list[dict],
    observations: list[dict],
    ref_date: date,
) -> PatientSnapshot:
    medications_by_ref = {ref(r): r for r in med_resources if r.get("resourceType") == "Medication"}
    meds = merge_medications([
        m
        for r in med_resources
        if r.get("resourceType") in ("MedicationRequest", "MedicationStatement")
        and (m := parse_medication(r, medications_by_ref))
    ])
    measurements, smoking = extract_observations(observations, ref_date)
    birth = parse_fhir_date(patient.get("birthDate"))
    parsed_conditions = [c for r in conditions if r.get("resourceType") == "Condition" and (c := parse_condition(r))]
    return PatientSnapshot(
        patient_id=patient.get("id", ""),
        name=format_name(patient),
        gender=patient.get("gender"),
        birth_date=birth,
        age=calc_age(birth, ref_date),
        reference_date=ref_date,
        conditions=parsed_conditions,
        unclassified_conditions=unclassified(parsed_conditions),
        medications=meds,
        allergies=[a for r in allergies if r.get("resourceType") == "AllergyIntolerance" and (a := parse_allergy(r))],
        measurements=measurements,
        smoking_status=smoking,
    )


async def fetch_snapshot(client: FhirClient, patient_id: str, ref_date: Optional[date] = None) -> PatientSnapshot:
    """平行查詢病人相關 FHIR 資源並整理成快照。"""
    ref_date = ref_date or date.today()
    obs_codes = ",".join(
        f"{LOINC}|{c}" for c in [*LOINC_TO_KEY.keys(), *BP_PANEL_CODES]
    )
    patient, conditions, med_req, med_stmt, allergies, observations = await asyncio.gather(
        client.read("Patient", patient_id),
        client.search("Condition", {"patient": patient_id, "_count": 100}),
        client.search(
            "MedicationRequest",
            {"patient": patient_id, "status": "active", "_include": "MedicationRequest:medication", "_count": 100},
        ),
        client.search("MedicationStatement", {"patient": patient_id, "status": "active", "_count": 100}),
        client.search("AllergyIntolerance", {"patient": patient_id, "_count": 100}),
        client.search("Observation", {"patient": patient_id, "code": obs_codes, "_sort": "-date", "_count": 200}),
    )
    return build_snapshot(patient, conditions, [*med_req, *med_stmt], allergies, observations, ref_date)
