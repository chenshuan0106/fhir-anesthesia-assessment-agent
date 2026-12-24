"""
麻醉前風險評估規則（純函式，不做任何 I/O）。

包含：
- ASA 身體狀態分級「建議」（依 ASA 2020 範例的規則化近似，須醫師確認）
- RCRI（Revised Cardiac Risk Index; Lee 1999，風險值採 Duceppe 2017 CCS 更新）
- STOP-BANG（阻塞型睡眠呼吸中止篩檢; Chung 2008/2016）
- Apfel 簡化 PONV 評分（Apfel 1999）
- 困難氣道提示、檢驗/生命徵象警示、術前用藥調整提示、禁食指示
"""
from __future__ import annotations

from datetime import timedelta
from typing import Callable, Optional

from .models import (
    Alert,
    AsaResult,
    MedicationAdvice,
    PatientSnapshot,
    Questionnaire,
    ScoreItem,
    ScoreResult,
    SurgeryInfo,
)
from .terminology import (
    ACEI_PATTERN,
    ACUITY_PATTERN,
    ARB_PATTERN,
    ASA_JUDGEMENT_CATEGORIES,
    CONDITION_LABELS_ZH,
    MEDICATION_CATEGORY_PRIORITY,
)

RECENT_EVENT_WINDOW = timedelta(days=90)
STALE_LAB_DAYS = 90
ANTIHYPERTENSIVE_CATEGORIES = ("ace_inhibitor_arb", "beta_blocker", "diuretic")
# 會影響腎功能或鉀離子的藥物類別
RENAL_RISK_MED_CATEGORIES = ("ace_inhibitor_arb", "diuretic", "sglt2_inhibitor")
ADULT_AGE = 18
MEDICATION_RESOURCES = ("MedicationRequest", "MedicationStatement")

# 危急值門檻：(指標, 顯示名稱, 高警示條件, 中警示條件, 說明)
# 為通用參考值，未經臨床驗證；上線前須由麻醉科與檢驗科核定。
CRITICAL_LOW_HIGH: tuple[tuple[str, str, str, tuple, tuple, bool, str], ...] = (
    # key, 分類, 單位, (高:低於, 高:高於), (中:低於, 中:高於), 只適用成人, 說明
    ("heart_rate", "心率", "/min", (40, 130), (45, 120), True, "請評估心律與循環狀態"),
    ("respiratory_rate", "呼吸", "/min", (8, 30), (10, 24), True, "請評估呼吸狀態"),
    ("spo2", "血氧", "%", (90, None), (94, None), False, "血氧偏低"),
    ("temperature", "體溫", "°C", (35, 39), (36, 38), False, "請評估感染、體溫調節與是否延後擇期手術"),
    ("glucose", "血糖", "mg/dL", (54, 300), (70, 200), False, "請評估血糖處置"),
    ("potassium", "電解質", "mmol/L", (3.0, 6.0), (3.5, 5.0), False, "有心律不整風險"),
    ("sodium", "電解質", "mmol/L", (125, 155), (130, 150), False, "請評估原因與矯正速度"),
    ("lvef", "心臟功能", "%", (30, None), (40, None), False, "左心室射出分率下降，請會診心臟科"),
    ("aptt", "凝血", "s", (None, 60), (None, 40), False, "延長，請對照院內參考值並確認是否使用抗凝血劑"),
    ("egfr", "腎功能", "", (15, None), (30, None), False, "注意腎排除藥物（如 rocuronium、morphine）劑量"),
    ("creatinine", "腎功能", "mg/dL", (None, 5.0), (None, 2.0), False, "腎功能異常"),
)
VALUE_NAMES = {
    "heart_rate": "心率", "respiratory_rate": "呼吸速率", "spo2": "SpO2", "temperature": "體溫", "glucose": "血糖",
    "potassium": "K", "sodium": "Na", "lvef": "LVEF", "aptt": "aPTT", "egfr": "eGFR", "creatinine": "Creatinine",
}


def _fmt(v: Optional[float], unit: str = "") -> str:
    if v is None:
        return "無資料"
    s = f"{v:.1f}".rstrip("0").rstrip(".")
    return f"{s} {unit}".strip()


def _recent(snapshot: PatientSnapshot, category: str) -> Optional[bool]:
    """該類事件是否發生在參考日前 90 天內。None 代表日期不明，無法判斷。"""
    earliest = snapshot.reference_date - RECENT_EVENT_WINDOW
    unknown = False
    for c in snapshot.conditions:
        if category not in c.categories:
            continue
        if c.onset is None:
            unknown = True
        elif c.onset >= earliest and c.onset <= snapshot.reference_date:
            return True
        elif c.onset < earliest <= (c.onset_latest or c.onset):
            unknown = True  # 只記到年或月，涵蓋了 90 天的界線
    return None if unknown else False


def _measured(s: PatientSnapshot, key: str) -> str:
    """數值的時間標示，讓使用者看得出是不是舊資料。"""
    m = s.measurements.get(key)
    if m is None:
        return ""
    if m.effective is None:
        return "（檢查日期不明）"
    if m.days_old is not None and m.days_old > 0:
        return f"（{m.effective.isoformat()}，{m.days_old} 天前）"
    return f"（{m.effective.isoformat()}）"


def _stale(s: PatientSnapshot, key: str) -> bool:
    m = s.measurements.get(key)
    return bool(m and m.days_old is not None and m.days_old > STALE_LAB_DAYS)


def _acute(s: PatientSnapshot) -> list[str]:
    return list(dict.fromkeys(
        c.text for c in s.conditions if c.active and not c.unconfirmed and ACUITY_PATTERN.search(c.text)
    ))


def is_minor(s: PatientSnapshot) -> bool:
    return s.age is not None and s.age < ADULT_AGE


# --------------------------------------------------------------------------
# 評分項目小工具：明確區分「FHIR 有紀錄」「FHIR 無紀錄」「資料缺漏」
# --------------------------------------------------------------------------
def _cond_item(s: PatientSnapshot, label: str, category: str) -> ScoreItem:
    hits = [c.text for c in s.conditions if category in c.categories]
    if hits:
        return ScoreItem(label=label, met=True, source="fhir", evidence="、".join(hits))
    if s.maybe(category):
        texts = "、".join(c.text for c in s.conditions if category in c.possible_categories)
        return ScoreItem(label=label, met=None, source="missing", evidence=f"未確診：{texts}")
    if s.unavailable("Condition"):
        return ScoreItem(label=label, met=None, source="missing", evidence="診斷資料讀取不完整，無法判斷")
    return ScoreItem(label=label, met=False, source="no_record", evidence="FHIR 無相關紀錄，暫視為陰性")


def _value_item(label: str, value: Optional[float], met: Callable[[float], bool], evidence: str) -> ScoreItem:
    if value is None:
        return ScoreItem(label=label, met=None, source="missing", evidence="FHIR 無資料")
    return ScoreItem(label=label, met=met(value), source="fhir", evidence=evidence)


def _creatinine_item(s: PatientSnapshot, label: str) -> ScoreItem:
    """過期的異常值仍列為陽性；過期的正常值不能當作目前正常。"""
    value = s.value("creatinine")
    if value is None:
        return ScoreItem(label=label, met=None, source="missing", evidence="FHIR 無資料")
    evidence = f"{_fmt(value, 'mg/dL')}{_measured(s, 'creatinine')}"
    if value <= 2.0 and _stale(s, "creatinine"):
        return ScoreItem(label=label, met=None, source="missing", evidence=f"{evidence}，已過期，不能代表目前腎功能")
    return ScoreItem(label=label, met=value > 2.0, source="fhir", evidence=evidence)


def _insulin_item(s: PatientSnapshot) -> ScoreItem:
    label = "使用胰島素治療"
    if insulin := s.meds_in("insulin"):
        return ScoreItem(label=label, met=True, source="fhir", evidence="、".join(m.name for m in insulin))
    if s.unavailable(*MEDICATION_RESOURCES):
        return ScoreItem(label=label, met=None, source="missing", evidence="用藥資料讀取不完整，無法判斷")
    if unknown := s.unrecognized_medications:
        return ScoreItem(label=label, met=None, source="missing", evidence=f"有未辨識的用藥（{'、'.join(unknown)}），無法排除")
    return ScoreItem(label=label, met=False, source="no_record", evidence="FHIR 無胰島素用藥紀錄，暫視為陰性")


def _answer_item(label: str, answer: Optional[bool], source: str = "questionnaire") -> ScoreItem:
    if answer is None:
        return ScoreItem(label=label, met=None, source="missing", evidence="未提供")
    return ScoreItem(label=label, met=answer, source=source)


def _gender_item(s: PatientSnapshot, label: str, gender: str) -> ScoreItem:
    if s.gender not in ("male", "female"):
        return ScoreItem(label=label, met=None, source="missing", evidence="FHIR 無性別資料")
    return ScoreItem(label=label, met=s.gender == gender, source="fhir", evidence=s.gender)


def _hypertension_item(s: PatientSnapshot) -> ScoreItem:
    """STOP-BANG P 為「高血壓或接受高血壓治療」。

    無高血壓診斷但使用降壓藥時無法確定：ACEI/ARB、利尿劑也常用於腎臟或心臟保護，故列為待確認。
    """
    label = "P 高血壓（或接受治療）"
    item = _cond_item(s, label, "hypertension")
    if item.met:
        return item
    meds = [m.name for cat in ANTIHYPERTENSIVE_CATEGORIES for m in s.meds_in(cat)]
    if meds:
        return ScoreItem(
            label=label,
            met=None,
            source="missing",
            evidence=f"無高血壓診斷，但使用 {'、'.join(meds)}（可能為腎臟/心臟保護），請確認",
        )
    return item


def _finalize(
    name: str,
    items: list[ScoreItem],
    max_score: int,
    category_of: Callable[[int], str],
    reference: str,
    risk_of: Optional[Callable[[int], float]] = None,
    risk_label: str = "",
) -> ScoreResult:
    """計算分數範圍；有資料不足時以範圍呈現，不給單一機率。"""
    score = sum(1 for i in items if i.met)
    unknown = [i.label for i in items if i.met is None]
    no_record = [i.label for i in items if i.source == "no_record"]
    high = score + len(unknown)

    lo_cat, hi_cat = category_of(score), category_of(high)
    category = lo_cat if lo_cat == hi_cat else f"{lo_cat}～{hi_cat}"

    estimated, probability = None, None
    if risk_of:
        lo_p, hi_p = risk_of(score), risk_of(high)
        if lo_p == hi_p:
            estimated, probability = f"{risk_label}約 {lo_p * 100:.1f}%", lo_p
        else:
            estimated = f"{risk_label}約 {lo_p * 100:.1f}%–{hi_p * 100:.1f}%"

    notes = []
    if unknown:
        notes.append(f"{len(unknown)} 項資料不足（{'、'.join(unknown)}），分數以範圍表示")
    if no_record:
        notes.append(f"{len(no_record)} 項因 FHIR 無紀錄暫視為陰性（{'、'.join(no_record)}），請於訪視確認")

    return ScoreResult(
        name=name,
        score=score,
        max_possible_score=high,
        max_score=max_score,
        unknown_items=len(unknown),
        no_record_items=len(no_record),
        risk_category=category,
        estimated_risk=estimated,
        probability=probability,
        items=items,
        note="；".join(notes) or None,
        reference=reference,
    )


# --------------------------------------------------------------------------
# ASA
# --------------------------------------------------------------------------
ROMAN = ("I", "II", "III", "IV", "V", "VI")


def suggest_asa(s: PatientSnapshot, surgery: SurgeryInfo) -> AsaResult:
    """只回報有紀錄支持的等級。

    - 沒有找到任何 ASA II 以上的依據時，不推論為 ASA I（沒有紀錄不等於健康），回報「無法判定」。
    - 病歷文字看不出嚴重度與控制狀況，因此一律回報「至少」等級，不給確定分級。
    """
    suffix = " E" if surgery.emergency else ""
    if is_minor(s):
        return AsaResult(
            emergency=surgery.emergency,
            label=f"ASA 無法判定{suffix}",
            reasons=[f"病人 {s.age} 歲：本系統的規則只適用成人，請由麻醉科醫師直接評估"],
            needs_review=True,
        )

    level = 1
    reasons: list[str] = []
    pending: list[str] = []

    def bump(to: int, why: str) -> None:
        nonlocal level
        level = max(level, to)
        reasons.append(f"ASA {ROMAN[to - 1]}：{why}")

    bmi = s.bmi
    hba1c = s.value("hba1c")
    creat = s.value("creatinine")
    lvef = s.value("lvef")

    # ASA IV：持續威脅生命的嚴重全身性疾病
    for cat in ("sepsis_shock", "acute_respiratory_failure", "dic"):
        if s.has(cat):
            bump(4, CONDITION_LABELS_ZH[cat])
    for cat, name in (("myocardial_infarction", "心肌梗塞"), ("cerebrovascular_disease", "中風/TIA")):
        recent = _recent(s, cat)
        if recent:
            bump(4, f"近 3 個月內{name}")
        elif recent is None:
            pending.append(f"{name}的發生日期不明，若在術前 3 個月內屬 ASA IV")
    if lvef is not None and lvef < 30:
        bump(4, f"左心室射出分率嚴重下降（LVEF {_fmt(lvef, '%')}）{_measured(s, 'lvef')}")

    # ASA III：嚴重全身性疾病
    for cat in ("ischemic_heart_disease", "heart_failure", "cerebrovascular_disease", "copd",
                "cirrhosis", "pacemaker", "valvular_heart_disease", "pulmonary_hypertension", "dialysis"):
        if s.has(cat):
            bump(3, CONDITION_LABELS_ZH[cat])
    if lvef is not None and 30 <= lvef < 40:
        bump(3, f"射出分率中度下降（LVEF {_fmt(lvef, '%')}）{_measured(s, 'lvef')}")
    if bmi is not None and bmi >= 40:
        bump(3, f"病態肥胖（BMI {_fmt(bmi)}）")
    if s.has("diabetes") and hba1c is not None and hba1c >= 8.0:
        bump(3, f"糖尿病控制不佳（HbA1c {_fmt(hba1c, '%')}）{_measured(s, 'hba1c')}")
    if s.has("diabetes") and s.has("chronic_kidney_disease"):
        bump(3, "糖尿病合併腎臟疾病（標的器官損傷）")
    if creat is not None and creat > 2.0:
        bump(3, f"腎功能明顯異常（Creatinine {_fmt(creat, 'mg/dL')}）{_measured(s, 'creatinine')}")

    # ASA II：輕度全身性疾病
    for cat in ("hypertension", "diabetes", "asthma", "chronic_kidney_disease", "atrial_fibrillation",
                "obstructive_sleep_apnea", "pregnancy", "obesity"):
        if s.has(cat):
            bump(2, CONDITION_LABELS_ZH[cat])
    if bmi is not None and 30 <= bmi < 40:
        bump(2, f"肥胖（BMI {_fmt(bmi)}）")
    if s.smoking_status == "current":
        bump(2, "目前吸菸")

    # 有病但規則無法決定等級
    for cat in sorted(ASA_JUDGEMENT_CATEGORIES):
        if s.has(cat):
            bump(2, f"{CONDITION_LABELS_ZH[cat]}（至少 II，嚴重度需醫師判斷）")
            pending.append(f"{CONDITION_LABELS_ZH[cat]}的嚴重度")
    if s.unclassified_conditions:
        pending.append(f"未能辨識的診斷：{'、'.join(s.unclassified_conditions)}")
    if s.unconfirmed_conditions:
        pending.append(f"未確診的診斷：{'、'.join(s.unconfirmed_conditions)}")
    if acute := _acute(s):
        pending.append(f"急性或嚴重程度：{'、'.join(acute)}")
    if s.unavailable("Condition"):
        pending.append("診斷資料讀取不完整")

    reasons += [f"待確認：{p}" for p in pending]
    if level == 1:
        reasons.insert(0, "FHIR 中沒有足以判定分級的依據；沒有紀錄不等於沒有疾病，不推論為 ASA I")
        return AsaResult(
            emergency=surgery.emergency, label=f"ASA 無法判定{suffix}", reasons=reasons, needs_review=True
        )
    return AsaResult(
        suggested_class=level,
        emergency=surgery.emergency,
        label=f"至少 ASA {ROMAN[level - 1]}{suffix}",
        reasons=reasons,
        needs_review=bool(pending),
    )


# --------------------------------------------------------------------------
# RCRI
# --------------------------------------------------------------------------
RCRI_RISK = {0: 0.039, 1: 0.060, 2: 0.101, 3: 0.150}


def rcri(s: PatientSnapshot, surgery: SurgeryInfo) -> ScoreResult:
    items = [
        ScoreItem(
            label="高風險手術（腹腔/胸腔/鼠蹊上血管）",
            met=surgery.high_risk_surgery,
            source="missing" if surgery.high_risk_surgery is None else "request",
            evidence=surgery.procedure or "未提供",
        ),
        _cond_item(s, "缺血性心臟病", "ischemic_heart_disease"),
        _cond_item(s, "心衰竭病史", "heart_failure"),
        _cond_item(s, "腦血管疾病病史", "cerebrovascular_disease"),
        _insulin_item(s),
        _creatinine_item(s, "術前 Creatinine > 2.0 mg/dL"),
    ]
    return _finalize(
        "RCRI",
        items,
        6,
        lambda n: "低" if n == 0 else "中" if n <= 2 else "高",
        "Lee TH, Circulation 1999; Duceppe E, Can J Cardiol 2017",
        risk_of=lambda n: RCRI_RISK[min(n, 3)],
        risk_label="術後 30 天心肌梗塞、心跳停止或死亡",
    )


# --------------------------------------------------------------------------
# STOP-BANG
# --------------------------------------------------------------------------
def stop_bang(s: PatientSnapshot, q: Questionnaire) -> ScoreResult:
    bmi = s.bmi
    neck = q.neck_circumference_cm
    items = [
        _answer_item("S 大聲打鼾", q.snoring),
        _answer_item("T 白天疲倦", q.tired),
        _answer_item("O 被觀察到呼吸中止", q.observed_apnea),
        _hypertension_item(s),
        _value_item("B BMI > 35", bmi, lambda v: v > 35, _fmt(bmi)),
        _value_item("A 年齡 > 50", s.age, lambda v: v > 50, f"{s.age} 歲"),
        ScoreItem(label="N 頸圍 > 40 cm", met=None, source="missing", evidence="未提供")
        if neck is None
        else ScoreItem(label="N 頸圍 > 40 cm", met=neck > 40, source="questionnaire", evidence=_fmt(neck, "cm")),
        _gender_item(s, "G 男性", "male"),
    ]
    result = _finalize(
        "STOP-BANG",
        items,
        8,
        lambda n: "低" if n <= 2 else "中" if n <= 4 else "高",
        "Chung F, Anesthesiology 2008; Chest 2016",
    )
    # STOP ≥ 2 且（男性 / BMI>35 / 頸圍>40）亦屬高風險，不受未知項目影響
    stop_yes = sum(1 for i in items[:4] if i.met)
    if stop_yes >= 2 and any(i.met for i in (items[4], items[6], items[7])):
        result.risk_category = "高"
    if s.has("obstructive_sleep_apnea"):
        result.risk_category += "；已有 OSA 診斷"
    return result


# --------------------------------------------------------------------------
# Apfel
# --------------------------------------------------------------------------
APFEL_RISK = {0: 0.10, 1: 0.21, 2: 0.39, 3: 0.61, 4: 0.79}


def apfel(s: PatientSnapshot, q: Questionnaire, surgery: SurgeryInfo) -> ScoreResult:
    fhir_ponv = [c.text for c in s.conditions if {"ponv_history", "motion_sickness"} & set(c.categories)]
    if fhir_ponv:
        ponv = ScoreItem(label="PONV 或暈動症病史", met=True, source="fhir", evidence="、".join(fhir_ponv))
    elif q.history_ponv or q.motion_sickness:
        ponv = ScoreItem(label="PONV 或暈動症病史", met=True, source="questionnaire")
    elif q.history_ponv is False and q.motion_sickness is False:
        ponv = ScoreItem(label="PONV 或暈動症病史", met=False, source="questionnaire")
    else:
        ponv = ScoreItem(label="PONV 或暈動症病史", met=None, source="missing", evidence="問卷未填")

    if s.smoking_status == "unknown":
        nonsmoker = ScoreItem(label="不吸菸", met=None, source="missing", evidence="FHIR 無吸菸狀態")
    else:
        nonsmoker = ScoreItem(label="不吸菸", met=s.smoking_status != "current", source="fhir", evidence=s.smoking_status)

    items = [
        _gender_item(s, "女性", "female"),
        nonsmoker,
        ponv,
        _answer_item("術後使用鴉片類藥物", surgery.postoperative_opioids, source="request"),
    ]
    return _finalize(
        "Apfel PONV",
        items,
        4,
        lambda n: "低" if n <= 1 else "中" if n == 2 else "高",
        "Apfel CC, Anesthesiology 1999",
        risk_of=lambda n: APFEL_RISK[n],
        risk_label="術後噁心嘔吐機率",
    )


# --------------------------------------------------------------------------
# 氣道
# --------------------------------------------------------------------------
def airway_flags(s: PatientSnapshot, q: Questionnaire, sb: Optional[ScoreResult]) -> list[str]:
    risks = []
    if s.has("difficult_airway"):
        risks.append("曾有困難插管/困難氣道紀錄，建議備妥困難氣道設備（影像喉頭鏡、聲門上呼吸道等）")
    if q.mallampati and q.mallampati >= 3:
        risks.append(f"Mallampati {q.mallampati} 級，插管困難風險增加")
    if (bmi := s.bmi) is not None and bmi >= 35:
        risks.append(f"BMI {_fmt(bmi)}，面罩通氣/插管困難與去飽和風險增加")
    if s.has("obstructive_sleep_apnea") or (sb and sb.risk_category.startswith("高")):
        risks.append("OSA 或 STOP-BANG 高風險：注意面罩通氣困難、減少鴉片類藥物並加強術後呼吸監測")
    if s.has("pregnancy"):
        risks.append("懷孕：氣道水腫與吸入性肺炎風險增加")

    info = []
    if q.mallampati is None:
        info.append("尚未記錄 Mallampati 分級，請於麻醉前訪視評估")
    elif q.mallampati <= 2:
        info.append(f"Mallampati {q.mallampati} 級（問卷），未達困難插管警示門檻")
    if not risks:
        info.append("FHIR 與問卷中沒有困難氣道危險因子的紀錄，不代表氣道正常；須實際評估張口度、頸部活動度等")
    return risks + info


# --------------------------------------------------------------------------
# 警示
# --------------------------------------------------------------------------
def build_alerts(s: PatientSnapshot, surgery: SurgeryInfo) -> list[Alert]:
    alerts: list[Alert] = []
    add = lambda sev, cat, msg: alerts.append(Alert(severity=sev, category=cat, message=msg))  # noqa: E731
    v = s.value
    regional = surgery.anesthesia_type in ("regional", "neuraxial")
    minor = is_minor(s)

    # 先說明系統「沒看到什麼」，再列出看到的風險
    for g in s.data_gaps:
        add(g.severity, "資料不完整", g.message)
    if minor:
        add("high", "不適用", f"病人 {s.age} 歲：成人評分與血壓、心率、呼吸、Hb 門檻不適用，系統未評估這些項目；用藥建議也以成人為準")
    elif s.age is None:
        add("moderate", "不適用", "FHIR 沒有出生日期，無法確認病人是否為成人；以下以成人規則評估")
    if unknown := s.unrecognized_medications:
        add(
            # 麻醉方式未定時不能排除神經軸麻醉
            "moderate" if surgery.anesthesia_type in ("general", "sedation") else "high",
            "未辨識用藥",
            f"系統不認得或未涵蓋這些用藥，沒有檢查是否需要停藥：{'、'.join(unknown)}。請逐一確認是否為抗凝血、抗血小板或降血糖藥物",
        )
    if s.allergy_status == "no_record" and not s.unavailable("AllergyIntolerance"):
        add("moderate", "過敏", "FHIR 沒有過敏紀錄，這不代表沒有過敏，請直接詢問病人")
    if s.unconfirmed_conditions:
        add("moderate", "未確診", f"疑似或未確診，未計入分級與評分：{'、'.join(s.unconfirmed_conditions)}")
    for cat, name in (("myocardial_infarction", "心肌梗塞"), ("cerebrovascular_disease", "中風/TIA")):
        if not minor and _recent(s, cat) is None:
            add("moderate", "日期不明", f"{name}沒有明確的發生日期，請確認是否在術前 3 個月內")

    if acute := _acute(s):
        add("high", "急性或嚴重", f"診斷文字顯示急性或嚴重狀況：{'、'.join(acute)}。請確認目前是否穩定，以及是否延後擇期手術")

    # 麻醉高影響診斷
    if s.has("malignant_hyperthermia"):
        texts = "、".join(c.text for c in s.conditions if "malignant_hyperthermia" in c.categories)
        add("high", "惡性高熱", f"惡性高熱病史或家族史（{texts}）：避免揮發性吸入麻醉劑與 succinylcholine，採全靜脈麻醉並備妥 dantrolene")
    if s.has("sepsis_shock"):
        add("high", "循環", "敗血症或休克：請先評估循環復甦與手術時機")
    if s.has("acute_respiratory_failure"):
        add("high", "呼吸", "急性呼吸衰竭/ARDS：請評估氧合與術後通氣支持")
    if s.has("dic") or s.has("bleeding_disorder"):
        add("high", "凝血", "凝血功能疾病：請會診血液科，神經軸麻醉須特別審慎")
    if s.has("myasthenia_gravis"):
        add("high", "神經肌肉", "重症肌無力：對非去極化肌肉鬆弛劑敏感，須神經肌肉監測並評估術後通氣")
    if s.has("muscular_dystrophy"):
        add("high", "神經肌肉", "肌肉病變：避免 succinylcholine（高血鉀、橫紋肌溶解風險），並評估揮發性麻醉劑與心肺功能")
    if s.has("adrenal_disease"):
        add("high", "內分泌", "腎上腺疾病：嗜鉻細胞瘤須先完成術前阻斷，腎上腺功能不全須評估壓力劑量類固醇")
    if s.has("aortic_disease"):
        add("high", "心血管", "主動脈瘤或剝離：請確認大小、是否穩定與血壓控制目標")
    if s.has("venous_thromboembolism"):
        add("moderate", "血栓", "靜脈血栓栓塞：請確認發生時間與抗凝血治療計畫")
    if s.has("epilepsy"):
        add("moderate", "神經", "癲癇：確認控制狀況，抗癲癇藥手術當日通常續用")

    # 過敏：麻醉相關或嚴重者個別列出，其餘合併列出
    others = []
    for a in s.allergies:
        reaction = f"（反應：{'、'.join(a.reactions)}）" if a.reactions else ""
        if a.severe or a.anesthesia_relevant:
            add("high" if a.severe else "moderate", "過敏", f"{a.substance} 過敏{reaction}")
        else:
            others.append(f"{a.substance}{reaction}")
    if others:
        add("moderate", "過敏", f"其他過敏：{'、'.join(others)}")

    raas = [m.name for m in s.meds_in("ace_inhibitor_arb")]
    if any(ACEI_PATTERN.search(n) for n in raas) and any(ARB_PATTERN.search(n) for n in raas):
        add(
            "high",
            "藥物交互作用",
            f"同時使用 ACEI 與 ARB（{'、'.join(raas)}）：雙重 RAAS 阻斷增加高血鉀與急性腎損傷風險；"
            "請與處方醫師確認是否為換藥後未停用的重複紀錄，並於術前檢驗 K 與腎功能",
        )

    anticoag = list(dict.fromkeys(
        m.name
        for cat in ("vitamin_k_antagonist", "doac", "heparin", "fondaparinux", "antiplatelet")
        for m in s.meds_in(cat)
    ))
    if anticoag:
        extra = "；計畫區域/神經軸麻醉時須依 ASRA 指引確認停藥間隔" if regional else ""
        add("high", "抗凝/抗血小板", f"使用 {'、'.join(anticoag)}，需擬定停藥與橋接計畫{extra}")

    # 血壓
    sbp, dbp = v("systolic_bp"), v("diastolic_bp")
    if not minor and (sbp is not None or dbp is not None):
        bp = f"血壓 {_fmt(sbp)}/{_fmt(dbp)} mmHg{_measured(s, 'systolic_bp' if sbp is not None else 'diastolic_bp')}"
        if (sbp is not None and sbp >= 180) or (dbp is not None and dbp >= 110):
            add("high", "血壓", f"{bp}（≥180/110），擇期手術前應評估控制")
        elif sbp is not None and sbp < 90:
            add("high", "血壓", f"{bp}，低血壓，請立即評估循環狀態")

    # 其他數值
    for key, category, unit, (high_lo, high_hi), (mid_lo, mid_hi), adult_only, note in CRITICAL_LOW_HIGH:
        value = v(key)
        if value is None or (adult_only and minor):
            continue
        message = f"{VALUE_NAMES[key]} {_fmt(value, unit)}{_measured(s, key)}"
        if (high_lo is not None and value < high_lo) or (high_hi is not None and value > high_hi):
            add("high", category, f"{message}，嚴重異常，{note}")
        elif (mid_lo is not None and value < mid_lo) or (mid_hi is not None and value > mid_hi):
            add("moderate", category, f"{message}，異常，{note}")

    if (hb := v("hemoglobin")) is not None and (hb < 8 or not minor):
        message = f"Hb {_fmt(hb, 'g/dL')}{_measured(s, 'hemoglobin')}"
        if hb < 8:
            add("high", "貧血", f"{message}，嚴重貧血，評估備血/輸血")
        elif hb < (13.0 if s.gender == "male" else 12.0):
            add("moderate", "貧血", f"{message}，術前貧血（WHO 定義）")
    if (plt := v("platelets")) is not None:
        message = f"血小板 {_fmt(plt, '10^3/uL')}{_measured(s, 'platelets')}"
        if plt < 50:
            add("high", "血小板", f"{message}，出血風險高，神經軸麻醉通常禁忌")
        elif plt < 100:
            add("moderate", "血小板", f"{message}，偏低（神經軸麻醉需審慎評估）")
    if (inr := v("inr")) is not None and inr > 1.5:
        add("high" if inr > 2.0 else "moderate", "凝血", f"INR {_fmt(inr)}{_measured(s, 'inr')}，凝血功能異常")
    if (a1c := v("hba1c")) is not None and a1c >= 8.5:
        add("moderate", "血糖", f"HbA1c {_fmt(a1c, '%')}{_measured(s, 'hba1c')}，血糖控制不佳，擇期手術可考慮先改善")

    # 其他
    if s.has("pregnancy"):
        add("moderate", "懷孕", "懷孕：注意藥物致畸性、主動脈下腔靜脈壓迫與吸入風險")
    if s.age is not None and s.age >= 65:
        add("info", "高齡", f"年齡 {s.age} 歲：建議評估衰弱與術後譫妄風險")
    if s.has("pacemaker"):
        add("moderate", "植入式裝置", "心律調節器：術前確認裝置型號與設定，電燒時注意干擾")
    if s.smoking_status == "current":
        add("info", "吸菸", "目前吸菸：建議術前戒菸以降低呼吸道併發症")
    if s.meds_in("maoi"):
        add("high", "藥物交互作用", "使用 MAOI：避免 meperidine 與間接型交感神經作用劑（如 ephedrine）")
    if topical := [m.name for m in s.medications if m.topical]:
        add("info", "局部用藥", f"外用、眼用或吸入用藥，未套用停藥建議：{'、'.join(topical)}")
    if s.other_findings:
        add("info", "其他紀錄", f"未納入評估的非疾病紀錄：{'、'.join(s.other_findings)}")

    # 資料完整性：腎臟病或使用影響腎功能/鉀離子藥物者，缺 Creatinine / K 提升為 moderate
    renal_reasons = (["腎臟疾病"] if s.has("chronic_kidney_disease") or s.has("dialysis") else []) + [
        m.name for cat in RENAL_RISK_MED_CATEGORIES for m in s.meds_in(cat)
    ]
    missing_renal: list[str] = []
    for key, label in (("hemoglobin", "Hb"), ("platelets", "血小板"), ("creatinine", "Creatinine"), ("potassium", "K")):
        m = s.measurements.get(key)
        renal_lab = key in ("creatinine", "potassium") and bool(renal_reasons)
        if m is None:
            if renal_lab:
                missing_renal.append(label)
            else:
                add("info", "資料缺漏", f"查無 {label} 檢驗結果")
        elif _stale(s, key):
            add("moderate" if renal_lab else "info", "資料時效", f"{label} 為 {m.days_old} 天前結果，建議更新")
    if missing_renal:
        add(
            "moderate",
            "資料缺漏",
            f"查無 {'、'.join(missing_renal)} 檢驗結果；病人有{'、'.join(renal_reasons)}，建議術前檢驗",
        )
    if s.meds_in("vitamin_k_antagonist") and v("inr") is None:
        add("moderate", "資料缺漏", "使用 warfarin 類藥物，但查無 INR 結果")
    if s.has("diabetes") and v("hba1c") is None and v("glucose") is None:
        add("info", "資料缺漏", "糖尿病病人查無 HbA1c / 血糖結果，建議術前檢驗")
    if missing_vitals := [name for name, value in (("血壓", sbp), ("SpO2", v("spo2"))) if value is None]:
        add("info", "資料缺漏", f"查無{'、'.join(missing_vitals)}紀錄")
    if s.bmi is None:
        add("info", "資料缺漏", "查無身高/體重，無法計算 BMI")

    order = {"high": 0, "moderate": 1, "info": 2}
    return sorted(alerts, key=lambda a: order[a.severity])


# --------------------------------------------------------------------------
# 用藥調整提示
# --------------------------------------------------------------------------
MEDICATION_ADVICE = {
    "vitamin_k_antagonist": "Warfarin 通常術前 5 天停藥，術前一日確認 INR；是否橋接依血栓風險決定",
    "doac": "DOAC 停藥時間依藥物、腎功能與手術出血風險而定，通常 1–4 天；神經軸麻醉需更久（Xa 抑制劑約 72 小時，dabigatran 依腎功能可達 120 小時），以 ASRA 現行指引為準",
    "heparin": "LMWH：神經軸麻醉前預防劑量至少停 12 小時、治療劑量至少停 24 小時；未分段肝素依給藥途徑、劑量與 aPTT 決定",
    "fondaparinux": "Fondaparinux 半衰期長且由腎臟排除，不適用 LMWH 的停藥時間；停藥間隔須由醫師依 ASRA 現行指引與腎功能決定",
    "antiplatelet": "Aspirin 多數可續用（冠狀動脈支架者尤其）；clopidogrel/ticagrelor 約停 5 天、prasugrel 約 7 天，支架病人須會診心臟科",
    "insulin": "長效胰島素前一晚約給 75–80% 劑量，手術當日停用速效/餐前胰島素，術中監測血糖",
    "sglt2_inhibitor": "SGLT2 抑制劑術前 3 天停藥（ertugliflozin 4 天），注意正常血糖性酮酸中毒；複方製劑同樣適用",
    "glp1_agonist": "GLP-1 促效劑可能延遲胃排空：依院內規範評估停藥或術前 24 小時清流質，必要時胃部超音波評估",
    "oral_hypoglycemic": "口服降血糖藥手術當日早晨停用",
    "ace_inhibitor_arb": "ACEI/ARB 術前是否停用，現有證據不一致，請依院內規範與病人狀況決定；續用時留意誘導後低血壓",
    "beta_blocker": "β 阻斷劑應持續服用，勿突然停藥",
    "diuretic": "利尿劑手術當日早晨通常停用，注意電解質",
    "statin": "Statin 建議持續服用",
    "maoi": "MAOI 停藥需與精神科討論；續用時避免 meperidine 與間接型升壓劑",
    "systemic_corticosteroid": "長期類固醇使用：評估是否需壓力劑量類固醇",
}


def medication_advice(s: PatientSnapshot) -> list[MedicationAdvice]:
    """同一類藥物只給一次建議，列出該類所有藥名；複方藥物的每個成分類別都要給建議。"""
    by_cat: dict[str, list[str]] = {}
    for m in s.medications:
        for cat in m.categories:
            if m.name not in by_cat.setdefault(cat, []):
                by_cat[cat].append(m.name)
    return [
        MedicationAdvice(medication="、".join(by_cat[cat]), category=cat, advice=MEDICATION_ADVICE[cat])
        for cat in MEDICATION_CATEGORY_PRIORITY
        if cat in by_cat
    ]


def fasting_instructions(s: PatientSnapshot, surgery: SurgeryInfo) -> list[str]:
    lines = [
        "清流質（水、無渣果汁、黑咖啡/茶）：術前 2 小時前可飲用",
        "母乳：術前 4 小時",
        "配方奶、非人乳、輕食：術前 6 小時",
        "油炸、高脂或肉類餐點：術前 8 小時",
    ]
    if surgery.emergency:
        lines.append("緊急手術：不能假設已完成禁食，請視為飽胃並評估吸入風險")
    if s.meds_in("glp1_agonist"):
        lines.append("使用 GLP-1 促效劑：胃排空延遲，可能需延長禁食或術前清流質飲食 24 小時")
    if s.has("diabetes"):
        lines.append("糖尿病病人可能有胃輕癱，注意吸入風險；禁食期間監測血糖")
    return lines
