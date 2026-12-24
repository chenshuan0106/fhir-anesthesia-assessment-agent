"""從 FHIR R4 伺服器蒐集麻醉評估所需資料，整理成 PatientSnapshot。"""
from __future__ import annotations

import asyncio
from calendar import monthrange
from datetime import date, datetime, timezone
from typing import Optional

from .fhir_client import FhirClient
from .models import AllergyItem, ConditionItem, DataGap, Measurement, MedicationItem, PatientSnapshot
from .terminology import (
    ALWAYS_WARN_CATEGORIES,
    ANESTHESIA_RELEVANT_ALLERGENS,
    HISTORY_CATEGORIES,
    LOINC,
    MEDICATION_CATEGORY_PRIORITY,
    NO_KNOWN_ALLERGY_SNOMED,
    NON_CLINICAL_SEMANTIC_TAGS,
    NOT_A_DIAGNOSIS,
    BP_PANEL_CODES,
    OBSERVATION_CODES,
    SMOKING_CURRENT,
    SMOKING_FORMER,
    SMOKING_NEVER,
    SNOMED,
    is_topical,
    match_condition,
    match_medication,
)

LOINC_TO_KEY = {code: key for key, codes in OBSERVATION_CODES.items() for code in codes}
EXCLUDED_VERIFICATION = {"refuted", "entered-in-error"}
UNCONFIRMED_VERIFICATION = {"unconfirmed", "provisional", "differential"}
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


def latest_fhir_date(value: Optional[str]) -> Optional[date]:
    """只到年或月的日期，回傳該期間的最後一天。"""
    d = parse_fhir_date(value)
    if d is None or "T" in value:
        return d
    parts = value.split("-")
    if len(parts) == 1:
        return date(d.year, 12, 31)
    if len(parts) == 2:
        return date(d.year, d.month, monthrange(d.year, d.month)[1])
    return d


def fhir_timestamp(value: Optional[str]) -> Optional[datetime]:
    """用來排定先後的時間點；只有日期者視為當天開始。"""
    d = parse_fhir_date(value)
    if d is None:
        return None
    if "T" in value:
        t = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)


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
class UnitError(ValueError):
    """單位無法辨識，或換算後不是生理上可能的數值。"""


def _same(v: float) -> float:
    return v


_PER_MIN = ("/min", "1/min", "{beats}/min", "beats/min", "beats/minute", "{breaths}/min", "breaths/min", "breaths/minute", "bpm", "次/分")
_K_PER_UL = ("10*3/ul", "10^3/ul", "x10^3/ul", "x10*3/ul", "x10e3/ul", "k/ul", "1000/ul", "x1000/ul", "10*3/mm3", "10^3/mm3",
             "10*9/l", "10^9/l", "x10^9/l", "10e9/l", "giga/l")
_MMOL_L = {"mmol/l": _same, "meq/l": _same}

# key → (標準單位, 可接受的單位與換算, 生理上可能的範圍)
UNITS: dict[str, tuple[str, dict, tuple[float, float]]] = {
    "height": ("cm", {"cm": _same, "公分": _same, "m": lambda v: v * 100, "[in_i]": lambda v: v * 2.54, "in": lambda v: v * 2.54}, (30, 260)),
    "weight": ("kg", {"kg": _same, "公斤": _same, "g": lambda v: v / 1000,
                      **dict.fromkeys(("[lb_av]", "lb", "lbs"), lambda v: v * 0.45359237)}, (0.3, 500)),
    "bmi": ("kg/m2", dict.fromkeys(("kg/m2", "kg/m^2", "kg/m²"), _same), (5, 150)),
    "systolic_bp": ("mm[Hg]", dict.fromkeys(("mm[hg]", "mmhg", "mm hg"), _same), (20, 350)),
    "diastolic_bp": ("mm[Hg]", dict.fromkeys(("mm[hg]", "mmhg", "mm hg"), _same), (5, 250)),
    "heart_rate": ("/min", dict.fromkeys(_PER_MIN, _same), (10, 400)),
    "respiratory_rate": ("/min", dict.fromkeys(_PER_MIN, _same), (1, 120)),
    "spo2": ("%", dict.fromkeys(("%", "%{o2}", "percent"), _same), (20, 100)),
    "temperature": ("Cel", {**dict.fromkeys(("cel", "c", "°c", "degc", "deg c", "℃"), _same),
                            **dict.fromkeys(("[degf]", "degf", "°f", "f", "℉"), lambda v: (v - 32) * 5 / 9)}, (20, 46)),
    "hemoglobin": ("g/dL", {"g/dl": _same, "g/l": lambda v: v / 10, "mmol/l": lambda v: v * 1.611}, (1, 30)),
    "platelets": ("10^3/uL", {**dict.fromkeys(_K_PER_UL, _same), **dict.fromkeys(("/ul", "1/ul", "/mm3"), lambda v: v / 1000)}, (0, 5000)),
    "inr": ("", dict.fromkeys(("", "1", "{inr}", "inr", "{ratio}", "ratio"), _same), (0.3, 30)),
    "aptt": ("s", dict.fromkeys(("s", "sec", "secs", "second", "seconds", "秒"), _same), (5, 400)),
    "potassium": ("mmol/L", _MMOL_L, (1, 12)),
    "sodium": ("mmol/L", _MMOL_L, (80, 200)),
    "creatinine": ("mg/dL", {"mg/dl": _same, "umol/l": lambda v: v / 88.4}, (0.05, 50)),
    "egfr": ("mL/min/1.73m2", dict.fromkeys(("ml/min", "ml/min/{1.73_m2}", "ml/min/1.73m2", "ml/min/1.73 m2", "ml/min/1.73m^2", "ml/min/1.73m²"), _same), (0, 250)),
    "glucose": ("mg/dL", {"mg/dl": _same, "mmol/l": lambda v: v * 18.016}, (5, 2500)),
    "hba1c": ("%", {**dict.fromkeys(("%", "%{hemoglobina1c}", "%{hb}", "% of total hgb"), _same), "mmol/mol": lambda v: v / 10.929 + 2.15}, (2, 25)),
    "lvef": ("%", {"%": _same}, (1, 95)),
}


def normalize(key: str, value: float, *units: str) -> tuple[float, str]:
    """換算成標準單位。單位不明或數值不合理時拋出 UnitError，不猜測。"""
    canonical, accepted, (low, high) = UNITS[key]
    for unit in units or ("",):
        u = (unit or "").strip().lower().replace("µ", "u").replace("μ", "u")
        if u in accepted and (u or key == "inr"):
            converted = accepted[u](value)
            if not low <= converted <= high:
                raise UnitError(f"數值不合理（{value:g} {unit}）")
            return converted, canonical
    shown = next((u for u in units if u), "未提供單位")
    raise UnitError(f"單位無法辨識（{value:g} {shown}）")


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
    categories, possible = match_condition(cc_codes(code), text)
    unconfirmed = status_code(res.get("verificationStatus")) in UNCONFIRMED_VERIFICATION or bool(possible - categories)
    if status_code(res.get("verificationStatus")) in UNCONFIRMED_VERIFICATION:
        possible |= categories
        categories = set()
    # 惡性高熱、困難氣道即使未確診也當成存在來提醒
    categories |= possible & ALWAYS_WARN_CATEGORIES
    if not active:
        # 已痊癒的診斷（例如過去的懷孕、急性腎損傷）不算目前疾病，只保留病史類
        categories &= HISTORY_CATEGORIES
        possible &= HISTORY_CATEGORIES
    onset = res.get("onsetDateTime") or (res.get("onsetPeriod") or {}).get("start")
    return ConditionItem(
        text=text,
        categories=sorted(categories),
        possible_categories=sorted(possible - categories),
        unconfirmed=unconfirmed,
        clinical_status=clinical,
        active=active,
        onset=parse_fhir_date(onset),
        onset_latest=latest_fhir_date(onset),
        recorded=parse_fhir_date(res.get("recordedDate")),
        source=ref(res),
    )


def parse_medication(res: dict, medications_by_ref: dict[str, dict]) -> MedicationItem:
    cc = res.get("medicationCodeableConcept")
    if cc is None and (mref := (res.get("medicationReference") or {}).get("reference")):
        med = medications_by_ref.get(mref)
        if med is None and mref.startswith("#"):
            med = next((c for c in res.get("contained", []) if f"#{c.get('id')}" == mref), None)
        cc = (med or {}).get("code") or {"text": (res.get("medicationReference") or {}).get("display", "")}
    # 讀不到藥名也不能丟掉，否則使用者不會知道有這筆用藥
    name = cc_text(cc) or f"（無法讀取藥名：{ref(res) or '來源不明'}）"
    topical = is_topical(cc_codes(cc), name)
    hits = set() if topical else match_medication(cc_codes(cc), name)
    if hits & {"sglt2_inhibitor", "glp1_agonist"}:
        # 同時會命中 A10B 口服降血糖藥前綴，保留停藥時間較早的分類
        hits.discard("oral_hypoglycemic")
    return MedicationItem(
        name=name,
        categories=[c for c in MEDICATION_CATEGORY_PRIORITY if c in hits],
        topical=topical,
        status=res.get("status"),
        source=ref(res),
    )


def is_no_known_allergy(res: dict) -> bool:
    code = res.get("code")
    if any(c.get("system") == SNOMED and c.get("code") in NO_KNOWN_ALLERGY_SNOMED for c in cc_codes(code)):
        return True
    text = cc_text(code).lower()
    return any(k in text for k in ("no known", "nkda", "nka", "無已知", "無過敏", "無藥物過敏"))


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
    severe = (
        res.get("criticality") == "high"
        or any(r.get("severity") == "severe" for r in res.get("reaction", []))
        or any("anaphyla" in x.lower() or "過敏性休克" in x for x in reactions)
    )
    return AllergyItem(
        substance=substance,
        criticality=res.get("criticality"),
        reactions=reactions,
        anesthesia_relevant=any(a in lowered for a in ANESTHESIA_RELEVANT_ALLERGENS),
        severe=severe,
        source=ref(res),
    )


def _loinc_codes(cc: Optional[dict]) -> list[str]:
    return [c.get("code") for c in cc_codes(cc) if (c.get("system") or "") == LOINC and c.get("code")]


OBSERVATION_LABELS = {
    "height": "身高", "weight": "體重", "bmi": "BMI", "systolic_bp": "收縮壓", "diastolic_bp": "舒張壓",
    "heart_rate": "心率", "spo2": "SpO2", "respiratory_rate": "呼吸速率", "temperature": "體溫", "hemoglobin": "Hb",
    "platelets": "血小板", "inr": "INR", "aptt": "aPTT", "potassium": "K", "sodium": "Na", "creatinine": "Creatinine",
    "egfr": "eGFR", "glucose": "血糖", "hba1c": "HbA1c", "lvef": "LVEF",
}


def extract_observations(
    observations: list[dict], ref_date: date
) -> tuple[dict[str, Measurement], str, list[DataGap]]:
    """取每種量測的最新值，並判斷吸菸狀態。讀不懂的結果記錄在 gaps。"""
    latest: dict[str, tuple[Optional[datetime], Measurement]] = {}
    gaps: dict[tuple, DataGap] = {}
    smoking = "unknown"
    smoking_at: Optional[datetime] = None

    def gap(key: str, kind: str, message: str) -> None:
        gaps.setdefault((key, kind), DataGap(resource="Observation", message=message))

    def consider(key: str, holder: dict, when: Optional[str], source: Optional[str]) -> None:
        label = OBSERVATION_LABELS[key]
        vq = holder.get("valueQuantity") or {}
        if vq.get("value") is None:
            if "component" not in holder and not holder.get("dataAbsentReason"):
                gap(key, "format", f"{label} 有一筆結果不是數值格式，未採用（{source or '來源不明'}）")
            return
        try:
            value, unit = normalize(key, float(vq["value"]), vq.get("unit") or "", vq.get("code") or "")
        except UnitError as e:
            gap(key, "unit", f"{label} 有一筆結果的{e}，未採用（{source or '來源不明'}）")
            return
        eff, at = parse_fhir_date(when), fhir_timestamp(when)
        item = Measurement(
            value=round(value, 2),
            unit=unit,
            effective=eff,
            days_old=(ref_date - eff).days if eff else None,
            source=source,
        )
        current = latest.get(key)
        if current is None or (at and (current[0] is None or at > current[0])):
            latest[key] = (at, item)
        elif at == current[0] and item.value != current[1].value:
            gap(key, f"conflict-{at}", f"{label} 同一時間有不同結果（{current[1].value:g}、{item.value:g} {unit}），無法判斷何者較新，請查閱原始報告")

    for obs in observations:
        if obs.get("resourceType") not in (None, "Observation") or obs.get("status") in ("entered-in-error", "cancelled"):
            continue
        when = obs.get("effectiveDateTime") or (obs.get("effectivePeriod") or {}).get("start") or obs.get("issued")
        source = ref(obs)
        codes = _loinc_codes(obs.get("code"))

        if "72166-2" in codes:
            status, at = _smoking_from(obs.get("valueCodeableConcept")), fhir_timestamp(when)
            if status != "unknown" and (smoking == "unknown" or (at and (smoking_at is None or at > smoking_at))):
                smoking, smoking_at = status, at
            continue

        for code in codes:
            if key := LOINC_TO_KEY.get(code):
                consider(key, obs, when, source)
                break

        # 血壓 panel 等的 component
        for comp in obs.get("component", []):
            for code in _loinc_codes(comp.get("code")):
                if key := LOINC_TO_KEY.get(code):
                    consider(key, comp, when, source)
                    break
    return {k: m for k, (_, m) in latest.items()}, smoking, list(gaps.values())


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
    if any(k in text for k in ("former", "ex-smoker", "ex smoker", "quit", "已戒", "戒菸")):
        return "former"
    if any(k in text for k in ("never", "non-smoker", "nonsmoker", "non smoker", "does not smoke", "從不", "不吸菸", "不抽菸", "無吸菸", "未吸菸")):
        return "never"
    if any(k in text for k in ("smoker", "吸菸", "抽菸")):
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
            first = merged[key]
            if m.source and m.source not in first.sources:
                first.sources.append(m.source)
            # 其中一筆有代碼、另一筆只有藥名時，保留有認出來的分類
            hits = {*first.categories, *m.categories}
            first.categories = [c for c in MEDICATION_CATEGORY_PRIORITY if c in hits]
        else:
            merged[key] = m.model_copy(update={"sources": [m.source] if m.source else []})
    return list(merged.values())


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(items))


def split_unclassified(conditions: list[ConditionItem]) -> tuple[list[str], list[str]]:
    """沒認出來的 active 紀錄 → (可能是疾病、會影響 ASA 的診斷, 其他 finding 或否定敘述)。"""
    diagnoses, findings = [], []
    for c in conditions:
        if not c.active or c.categories or c.unconfirmed:
            continue
        is_finding = c.text.lower().endswith(NON_CLINICAL_SEMANTIC_TAGS) or NOT_A_DIAGNOSIS.search(c.text)
        (findings if is_finding else diagnoses).append(c.text)
    return _unique(diagnoses), _unique(findings)


def build_snapshot(
    patient: dict,
    conditions: list[dict],
    med_resources: list[dict],
    allergies: list[dict],
    observations: list[dict],
    ref_date: date,
    data_gaps: Optional[list[DataGap]] = None,
) -> PatientSnapshot:
    medications_by_ref = {ref(r): r for r in med_resources if r.get("resourceType") == "Medication"}
    meds = merge_medications([
        parse_medication(r, medications_by_ref)
        for r in med_resources
        if r.get("resourceType") in ("MedicationRequest", "MedicationStatement")
    ])
    measurements, smoking, obs_gaps = extract_observations(observations, ref_date)
    birth = parse_fhir_date(patient.get("birthDate"))
    parsed_conditions = [c for r in conditions if r.get("resourceType") == "Condition" and (c := parse_condition(r))]
    diagnoses, findings = split_unclassified(parsed_conditions)
    allergy_resources = [r for r in allergies if r.get("resourceType") == "AllergyIntolerance"]
    parsed_allergies = [a for r in allergy_resources if not is_no_known_allergy(r) and (a := parse_allergy(r))]
    none_known = any(is_no_known_allergy(r) and parse_allergy(r) for r in allergy_resources)
    return PatientSnapshot(
        patient_id=patient.get("id", ""),
        name=format_name(patient),
        gender=patient.get("gender"),
        birth_date=birth,
        age=calc_age(birth, ref_date),
        reference_date=ref_date,
        conditions=parsed_conditions,
        unclassified_conditions=diagnoses,
        unconfirmed_conditions=_unique([c.text for c in parsed_conditions if c.active and c.unconfirmed]),
        other_findings=findings,
        medications=meds,
        allergies=parsed_allergies,
        allergy_status="recorded" if parsed_allergies else "none_known" if none_known else "no_record",
        data_gaps=[*(data_gaps or []), *obs_gaps],
        measurements=measurements,
        smoking_status=smoking,
    )


RESOURCE_LABELS = {
    "Condition": "診斷",
    "MedicationRequest": "處方用藥",
    "MedicationStatement": "自述用藥",
    "AllergyIntolerance": "過敏",
    "Observation": "檢驗與生命徵象",
}


async def fetch_snapshot(client: FhirClient, patient_id: str, ref_date: Optional[date] = None) -> PatientSnapshot:
    """平行查詢病人相關 FHIR 資源並整理成快照。"""
    ref_date = ref_date or date.today()
    obs_codes = ",".join(
        f"{LOINC}|{c}" for c in [*LOINC_TO_KEY.keys(), *BP_PANEL_CODES]
    )
    med_include = lambda t: {"patient": patient_id, "status": "active", "_include": f"{t}:medication", "_count": 100}  # noqa: E731
    searches = {
        "Condition": {"patient": patient_id, "_count": 100},
        "MedicationRequest": med_include("MedicationRequest"),
        "MedicationStatement": med_include("MedicationStatement"),
        "AllergyIntolerance": {"patient": patient_id, "_count": 100},
        "Observation": {"patient": patient_id, "code": obs_codes, "_sort": "-date", "_count": 200},
    }
    patient, *results = await asyncio.gather(
        client.read("Patient", patient_id), *(client.search(t, params) for t, params in searches.items())
    )
    found = dict(zip(searches, results))
    gaps = [
        DataGap(
            resource=t,
            severity="high",
            unavailable=True,
            message=f"{RESOURCE_LABELS[t]}（{t}）讀取不完整：{r.problem}。相關項目不能視為沒有",
        )
        for t, r in found.items()
        if r.problem
    ]
    return build_snapshot(
        patient,
        found["Condition"].resources,
        [*found["MedicationRequest"].resources, *found["MedicationStatement"].resources],
        found["AllergyIntolerance"].resources,
        found["Observation"].resources,
        ref_date,
        gaps,
    )
