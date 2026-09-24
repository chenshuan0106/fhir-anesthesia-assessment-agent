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

import re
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
from .terminology import CONDITION_LABELS_ZH, MEDICATION_CATEGORY_PRIORITY

RECENT_EVENT_WINDOW = timedelta(days=90)
STALE_LAB_DAYS = 90
ANTIHYPERTENSIVE_CATEGORIES = ("ace_inhibitor_arb", "beta_blocker", "diuretic")
# 會影響腎功能或鉀離子的藥物類別
RENAL_RISK_MED_CATEGORIES = ("ace_inhibitor_arb", "diuretic", "sglt2_inhibitor")
ACEI_PATTERN = re.compile(r"[a-z]+pril\b", re.IGNORECASE)
ARB_PATTERN = re.compile(r"[a-z]+sartan\b", re.IGNORECASE)


def _fmt(v: Optional[float], unit: str = "") -> str:
    if v is None:
        return "無資料"
    s = f"{v:.1f}".rstrip("0").rstrip(".")
    return f"{s} {unit}".strip()


def _recent(snapshot: PatientSnapshot, category: str) -> bool:
    """該類事件的發生/紀錄日期是否在參考日前 90 天內。"""
    for c in snapshot.conditions:
        if category in c.categories and c.onset:
            delta = snapshot.reference_date - c.onset
            if timedelta(0) <= delta <= RECENT_EVENT_WINDOW:
                return True
    return False


# --------------------------------------------------------------------------
# 評分項目小工具：明確區分「FHIR 有紀錄」「FHIR 無紀錄」「資料缺漏」
# --------------------------------------------------------------------------
def _cond_item(s: PatientSnapshot, label: str, category: str) -> ScoreItem:
    hits = [c.text for c in s.conditions if category in c.categories]
    if hits:
        return ScoreItem(label=label, met=True, source="fhir", evidence="、".join(hits))
    return ScoreItem(label=label, met=False, source="no_record", evidence="FHIR 無相關紀錄，暫視為陰性")


def _value_item(label: str, value: Optional[float], met: Callable[[float], bool], evidence: str) -> ScoreItem:
    if value is None:
        return ScoreItem(label=label, met=None, source="missing", evidence="FHIR 無資料")
    return ScoreItem(label=label, met=met(value), source="fhir", evidence=evidence)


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
def suggest_asa(s: PatientSnapshot, surgery: SurgeryInfo) -> AsaResult:
    level = 1
    reasons: list[str] = []
    needs_review = False

    def bump(to: int, why: str) -> None:
        nonlocal level
        level = max(level, to)
        reasons.append(f"ASA {'I II III IV V VI'.split()[to - 1]}：{why}")

    bmi = s.bmi
    hba1c = s.value("hba1c")
    creat = s.value("creatinine")
    lvef = s.value("lvef")

    # ASA IV：近 3 個月內 MI / CVA / TIA、嚴重射出分率下降
    if _recent(s, "myocardial_infarction"):
        bump(4, "近 3 個月內心肌梗塞")
    if _recent(s, "cerebrovascular_disease"):
        bump(4, "近 3 個月內中風/TIA")
    if lvef is not None and lvef < 30:
        bump(4, f"左心室射出分率嚴重下降（LVEF {_fmt(lvef, '%')}）")

    # ASA III：嚴重全身性疾病
    for cat in ("ischemic_heart_disease", "heart_failure", "cerebrovascular_disease", "copd",
                "cirrhosis", "pacemaker", "valvular_heart_disease", "pulmonary_hypertension", "dialysis"):
        if s.has(cat):
            bump(3, CONDITION_LABELS_ZH[cat])
    if lvef is not None and 30 <= lvef < 40:
        bump(3, f"射出分率中度下降（LVEF {_fmt(lvef, '%')}）")
    if bmi is not None and bmi >= 40:
        bump(3, f"病態肥胖（BMI {_fmt(bmi)}）")
    if s.has("diabetes") and hba1c is not None and hba1c >= 8.0:
        bump(3, f"糖尿病控制不佳（HbA1c {_fmt(hba1c, '%')}）")
    if s.has("diabetes") and s.has("chronic_kidney_disease"):
        bump(3, "糖尿病合併腎臟疾病（標的器官損傷）")
    if creat is not None and creat > 2.0:
        bump(3, f"腎功能明顯異常（Creatinine {_fmt(creat, 'mg/dL')}）")

    # ASA II：輕度全身性疾病
    for cat in ("hypertension", "diabetes", "asthma", "chronic_kidney_disease", "atrial_fibrillation",
                "obstructive_sleep_apnea", "pregnancy", "obesity"):
        if s.has(cat):
            bump(2, CONDITION_LABELS_ZH[cat])
    if bmi is not None and 30 <= bmi < 40:
        bump(2, f"肥胖（BMI {_fmt(bmi)}）")
    if s.smoking_status == "current":
        bump(2, "目前吸菸")

    if s.unclassified_conditions:
        needs_review = True
        names = "、".join(s.unclassified_conditions[:5])
        more = f" 等 {len(s.unclassified_conditions)} 筆" if len(s.unclassified_conditions) > 5 else ""
        reasons.append(f"待確認：{names}{more} 未能自動分類，ASA 可能被低估，請醫師判讀")
    if level == 1:
        needs_review = True
        reasons.insert(0, "ASA I：FHIR 中未辨識出系統性疾病；無紀錄不等於無疾病，請於麻醉前訪視確認")

    roman = "I II III IV V VI".split()[level - 1]
    return AsaResult(
        suggested_class=level,
        emergency=surgery.emergency,
        label=f"ASA {roman}{' E' if surgery.emergency else ''}",
        reasons=reasons,
        needs_review=needs_review,
    )


# --------------------------------------------------------------------------
# RCRI
# --------------------------------------------------------------------------
RCRI_RISK = {0: 0.039, 1: 0.060, 2: 0.101, 3: 0.150}


def rcri(s: PatientSnapshot, surgery: SurgeryInfo) -> ScoreResult:
    insulin = s.meds_in("insulin")
    items = [
        ScoreItem(
            label="高風險手術（腹腔/胸腔/鼠蹊上血管）",
            met=surgery.high_risk_surgery,
            source="request",
            evidence=surgery.procedure,
        ),
        _cond_item(s, "缺血性心臟病", "ischemic_heart_disease"),
        _cond_item(s, "心衰竭病史", "heart_failure"),
        _cond_item(s, "腦血管疾病病史", "cerebrovascular_disease"),
        ScoreItem(label="使用胰島素治療", met=True, source="fhir", evidence="、".join(m.name for m in insulin))
        if insulin
        else ScoreItem(label="使用胰島素治療", met=False, source="no_record", evidence="FHIR 無胰島素用藥紀錄，暫視為陰性"),
        _value_item(
            "術前 Creatinine > 2.0 mg/dL",
            s.value("creatinine"),
            lambda v: v > 2.0,
            _fmt(s.value("creatinine"), "mg/dL"),
        ),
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
def airway_flags(s: PatientSnapshot, q: Questionnaire, sb: ScoreResult) -> list[str]:
    risks = []
    if s.has("difficult_airway"):
        risks.append("曾有困難插管/困難氣道紀錄，建議備妥困難氣道設備（影像喉頭鏡、聲門上呼吸道等）")
    if q.mallampati and q.mallampati >= 3:
        risks.append(f"Mallampati {q.mallampati} 級，插管困難風險增加")
    if (bmi := s.bmi) is not None and bmi >= 35:
        risks.append(f"BMI {_fmt(bmi)}，面罩通氣/插管困難與去飽和風險增加")
    if s.has("obstructive_sleep_apnea") or sb.risk_category.startswith("高"):
        risks.append("OSA 或 STOP-BANG 高風險：注意面罩通氣困難、減少鴉片類藥物並加強術後呼吸監測")
    if s.has("pregnancy"):
        risks.append("懷孕：氣道水腫與吸入性肺炎風險增加")

    info = []
    if q.mallampati is None:
        info.append("尚未記錄 Mallampati 分級，請於麻醉前訪視評估")
    elif q.mallampati <= 2:
        info.append(f"Mallampati {q.mallampati} 級（問卷），未達困難插管警示門檻")
    if not risks:
        info.append("未發現困難氣道危險因子（仍須麻醉前實際評估張口度、頸部活動度等）")
    return risks + info


# --------------------------------------------------------------------------
# 警示
# --------------------------------------------------------------------------
def build_alerts(s: PatientSnapshot, surgery: SurgeryInfo) -> list[Alert]:
    alerts: list[Alert] = []
    add = lambda sev, cat, msg: alerts.append(Alert(severity=sev, category=cat, message=msg))  # noqa: E731
    v = s.value

    if s.has("malignant_hyperthermia"):
        add("high", "惡性高熱", "惡性高熱病史：避免揮發性吸入麻醉劑與 succinylcholine，採全靜脈麻醉並備妥 dantrolene")

    for a in s.allergies:
        if a.anesthesia_relevant or a.criticality == "high":
            reaction = f"（反應：{'、'.join(a.reactions)}）" if a.reactions else ""
            add("high" if a.criticality == "high" else "moderate", "過敏", f"{a.substance} 過敏{reaction}")

    raas = [m.name for m in s.meds_in("ace_inhibitor_arb")]
    if any(ACEI_PATTERN.search(n) for n in raas) and any(ARB_PATTERN.search(n) for n in raas):
        add(
            "high",
            "藥物交互作用",
            f"同時使用 ACEI 與 ARB（{'、'.join(raas)}）：雙重 RAAS 阻斷增加高血鉀與急性腎損傷風險；"
            "請與處方醫師確認是否為換藥後未停用的重複紀錄，並於術前檢驗 K 與腎功能",
        )

    anticoag = s.meds_in("vitamin_k_antagonist") + s.meds_in("doac") + s.meds_in("heparin") + s.meds_in("antiplatelet")
    if anticoag:
        names = "、".join(m.name for m in anticoag)
        extra = "；計畫區域/神經軸麻醉時須依 ASRA 指引確認停藥間隔" if surgery.anesthesia_type in ("regional", "neuraxial") else ""
        add("high", "抗凝/抗血小板", f"使用 {names}，需擬定停藥與橋接計畫{extra}")

    # 生命徵象
    sbp, dbp = v("systolic_bp"), v("diastolic_bp")
    if (sbp is not None and sbp >= 180) or (dbp is not None and dbp >= 110):
        add("high", "血壓", f"血壓 {_fmt(sbp)}/{_fmt(dbp)} mmHg（≥180/110），擇期手術前應評估控制")
    if (spo2 := v("spo2")) is not None:
        if spo2 < 90:
            add("high", "血氧", f"SpO2 {_fmt(spo2, '%')}，低血氧")
        elif spo2 < 94:
            add("moderate", "血氧", f"SpO2 {_fmt(spo2, '%')}，偏低")
    if (hr := v("heart_rate")) is not None and (hr > 120 or hr < 45):
        add("moderate", "心率", f"心率 {_fmt(hr, '/min')}，請評估心律")

    # 檢驗
    if (hb := v("hemoglobin")) is not None:
        threshold = 13.0 if s.gender == "male" else 12.0
        if hb < 8:
            add("high", "貧血", f"Hb {_fmt(hb, 'g/dL')}，嚴重貧血，評估備血/輸血")
        elif hb < threshold:
            add("moderate", "貧血", f"Hb {_fmt(hb, 'g/dL')}，術前貧血（WHO 定義）")
    if (plt := v("platelets")) is not None:
        if plt < 50:
            add("high", "血小板", f"血小板 {_fmt(plt, '10^3/uL')}，出血風險高，神經軸麻醉通常禁忌")
        elif plt < 100:
            add("moderate", "血小板", f"血小板 {_fmt(plt, '10^3/uL')}，偏低（神經軸麻醉需審慎評估）")
    if (inr := v("inr")) is not None and inr > 1.5:
        add("high" if inr > 2.0 else "moderate", "凝血", f"INR {_fmt(inr)}，凝血功能異常")
    if (k := v("potassium")) is not None:
        if k < 3.0 or k > 6.0:
            add("high", "電解質", f"K {_fmt(k, 'mmol/L')}，嚴重異常，有心律不整風險")
        elif k < 3.5 or k > 5.0:
            add("moderate", "電解質", f"K {_fmt(k, 'mmol/L')}，異常")
    if (na := v("sodium")) is not None and (na < 130 or na > 150):
        add("moderate", "電解質", f"Na {_fmt(na, 'mmol/L')}，異常")
    if (egfr := v("egfr")) is not None and egfr < 30:
        add("moderate", "腎功能", f"eGFR {_fmt(egfr)}，注意腎排除藥物（如 rocuronium、morphine）劑量")
    if (glu := v("glucose")) is not None and glu > 200:
        add("high" if glu > 300 else "moderate", "血糖", f"血糖 {_fmt(glu, 'mg/dL')}，偏高")
    if (a1c := v("hba1c")) is not None and a1c >= 8.5:
        add("moderate", "血糖", f"HbA1c {_fmt(a1c, '%')}，血糖控制不佳，擇期手術可考慮先改善")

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
        elif m.days_old is not None and m.days_old > STALE_LAB_DAYS:
            add("moderate" if renal_lab else "info", "資料時效", f"{label} 為 {m.days_old} 天前結果，建議更新")
    if missing_renal:
        add(
            "moderate",
            "資料缺漏",
            f"查無 {'、'.join(missing_renal)} 檢驗結果；病人有{'、'.join(renal_reasons)}，建議術前檢驗",
        )
    if s.has("diabetes") and s.value("hba1c") is None and s.value("glucose") is None:
        add("info", "資料缺漏", "糖尿病病人查無 HbA1c / 血糖結果，建議術前檢驗")
    if s.bmi is None:
        add("info", "資料缺漏", "查無身高/體重，無法計算 BMI")

    order = {"high": 0, "moderate": 1, "info": 2}
    return sorted(alerts, key=lambda a: order[a.severity])


# --------------------------------------------------------------------------
# 用藥調整提示
# --------------------------------------------------------------------------
MEDICATION_ADVICE = {
    "vitamin_k_antagonist": "Warfarin 通常術前 5 天停藥，術前一日確認 INR；是否橋接依血栓風險決定",
    "doac": "DOAC 通常術前停藥 1–3 天（依藥物、腎功能與手術出血風險；神經軸麻醉依 ASRA 延長至約 72 小時）",
    "heparin": "預防劑量 LMWH 於神經軸麻醉前至少 12 小時停用，治療劑量至少 24 小時",
    "antiplatelet": "Aspirin 多數可續用（冠狀動脈支架者尤其）；clopidogrel/ticagrelor 約停 5 天、prasugrel 約 7 天，支架病人須會診心臟科",
    "insulin": "長效胰島素前一晚約給 75–80% 劑量，手術當日停用速效/餐前胰島素，術中監測血糖",
    "sglt2_inhibitor": "SGLT2 抑制劑術前 3 天停藥（ertugliflozin 4 天），注意正常血糖性酮酸中毒",
    "glp1_agonist": "GLP-1 促效劑可能延遲胃排空：依院內規範評估停藥或術前 24 小時清流質，必要時胃部超音波評估",
    "oral_hypoglycemic": "口服降血糖藥手術當日早晨停用",
    "ace_inhibitor_arb": "ACEI/ARB 可考慮術前 24 小時停用，以減少誘導後低血壓",
    "beta_blocker": "β 阻斷劑應持續服用，勿突然停藥",
    "diuretic": "利尿劑手術當日早晨通常停用，注意電解質",
    "statin": "Statin 建議持續服用",
    "maoi": "MAOI 停藥需與精神科討論；續用時避免 meperidine 與間接型升壓劑",
    "systemic_corticosteroid": "長期類固醇使用：評估是否需壓力劑量類固醇",
}


def medication_advice(s: PatientSnapshot) -> list[MedicationAdvice]:
    """同一類藥物只給一次建議，列出該類所有藥名。"""
    by_cat: dict[str, list[str]] = {}
    for m in s.medications:
        if m.categories and m.name not in by_cat.setdefault(m.categories[0], []):
            by_cat[m.categories[0]].append(m.name)
    return [
        MedicationAdvice(medication="、".join(by_cat[cat]), category=cat, advice=MEDICATION_ADVICE[cat])
        for cat in MEDICATION_CATEGORY_PRIORITY
        if cat in by_cat
    ]


def fasting_instructions(s: PatientSnapshot) -> list[str]:
    lines = [
        "清流質（水、無渣果汁、黑咖啡/茶）：術前 2 小時前可飲用",
        "母乳：術前 4 小時",
        "配方奶、非人乳、輕食：術前 6 小時",
        "油炸、高脂或肉類餐點：術前 8 小時",
    ]
    if s.meds_in("glp1_agonist"):
        lines.append("使用 GLP-1 促效劑：胃排空延遲，可能需延長禁食或術前清流質飲食 24 小時")
    if s.has("diabetes"):
        lines.append("糖尿病病人可能有胃輕癱，注意吸入風險；禁食期間監測血糖")
    return lines
