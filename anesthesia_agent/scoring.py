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
from typing import Optional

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
from .terminology import CONDITION_LABELS_ZH

RECENT_EVENT_WINDOW = timedelta(days=90)
STALE_LAB_DAYS = 90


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
# ASA
# --------------------------------------------------------------------------
def suggest_asa(s: PatientSnapshot, surgery: SurgeryInfo) -> AsaResult:
    level = 1
    reasons: list[str] = []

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

    if not reasons:
        reasons.append("ASA I：FHIR 紀錄中未發現系統性疾病（請確認資料完整性）")

    roman = "I II III IV V VI".split()[level - 1]
    return AsaResult(
        suggested_class=level,
        emergency=surgery.emergency,
        label=f"ASA {roman}{' E' if surgery.emergency else ''}",
        reasons=reasons,
    )


# --------------------------------------------------------------------------
# RCRI
# --------------------------------------------------------------------------
RCRI_RISK = {0: 0.039, 1: 0.060, 2: 0.101, 3: 0.150}


def rcri(s: PatientSnapshot, surgery: SurgeryInfo) -> ScoreResult:
    creat = s.value("creatinine")
    insulin = s.meds_in("insulin")
    items = [
        ScoreItem(label="高風險手術（腹腔/胸腔/鼠蹊上血管）", met=surgery.high_risk_surgery, evidence=surgery.procedure),
        ScoreItem(label="缺血性心臟病", met=s.has("ischemic_heart_disease")),
        ScoreItem(label="心衰竭病史", met=s.has("heart_failure")),
        ScoreItem(label="腦血管疾病病史", met=s.has("cerebrovascular_disease")),
        ScoreItem(label="使用胰島素治療", met=bool(insulin), evidence=", ".join(m.name for m in insulin) or None),
        ScoreItem(
            label="術前 Creatinine > 2.0 mg/dL",
            met=None if creat is None else creat > 2.0,
            evidence=_fmt(creat, "mg/dL"),
        ),
    ]
    score = sum(1 for i in items if i.met)
    unknown = sum(1 for i in items if i.met is None)
    p = RCRI_RISK[min(score, 3)]
    category = "低" if score == 0 else "中" if score <= 2 else "高"
    return ScoreResult(
        name="RCRI",
        score=score,
        max_score=6,
        unknown_items=unknown,
        risk_category=category,
        estimated_risk=f"術後 30 天心肌梗塞、心跳停止或死亡約 {p * 100:.1f}%",
        probability=p,
        items=items,
        reference="Lee TH, Circulation 1999; Duceppe E, Can J Cardiol 2017",
    )


# --------------------------------------------------------------------------
# STOP-BANG
# --------------------------------------------------------------------------
def stop_bang(s: PatientSnapshot, q: Questionnaire) -> ScoreResult:
    bmi = s.bmi
    neck = q.neck_circumference_cm
    items = [
        ScoreItem(label="S 大聲打鼾", met=q.snoring),
        ScoreItem(label="T 白天疲倦", met=q.tired),
        ScoreItem(label="O 被觀察到呼吸中止", met=q.observed_apnea),
        ScoreItem(label="P 高血壓", met=s.has("hypertension")),
        ScoreItem(label="B BMI > 35", met=None if bmi is None else bmi > 35, evidence=_fmt(bmi)),
        ScoreItem(label="A 年齡 > 50", met=None if s.age is None else s.age > 50, evidence=str(s.age) if s.age is not None else None),
        ScoreItem(label="N 頸圍 > 40 cm", met=None if neck is None else neck > 40, evidence=_fmt(neck, "cm") if neck else None),
        ScoreItem(label="G 男性", met=None if s.gender not in ("male", "female") else s.gender == "male"),
    ]
    score = sum(1 for i in items if i.met)
    unknown = sum(1 for i in items if i.met is None)

    def cat(n: int) -> str:
        return "低" if n <= 2 else "中" if n <= 4 else "高"

    # STOP ≥ 2 且（男性 / BMI>35 / 頸圍>40）亦屬高風險
    stop_yes = sum(1 for i in items[:4] if i.met)
    high_combo = stop_yes >= 2 and any(i.met for i in (items[4], items[6], items[7]))
    category = "高" if high_combo else cat(score)
    if unknown and not high_combo and cat(score) != cat(score + unknown):
        category = f"{cat(score)}～{cat(score + unknown)}（{unknown} 項待問卷補齊）"
    if s.has("obstructive_sleep_apnea"):
        category += "；已有 OSA 診斷"
    return ScoreResult(
        name="STOP-BANG",
        score=score,
        max_score=8,
        unknown_items=unknown,
        risk_category=category,
        items=items,
        reference="Chung F, Anesthesiology 2008; Chest 2016",
    )


# --------------------------------------------------------------------------
# Apfel
# --------------------------------------------------------------------------
APFEL_RISK = {0: 0.10, 1: 0.21, 2: 0.39, 3: 0.61, 4: 0.79}


def apfel(s: PatientSnapshot, q: Questionnaire, surgery: SurgeryInfo) -> ScoreResult:
    ponv = None
    if q.history_ponv or q.motion_sickness or s.has("ponv_history") or s.has("motion_sickness"):
        ponv = True
    elif q.history_ponv is False and q.motion_sickness is False:
        ponv = False
    items = [
        ScoreItem(label="女性", met=None if s.gender not in ("male", "female") else s.gender == "female"),
        ScoreItem(label="不吸菸", met=None if s.smoking_status == "unknown" else s.smoking_status != "current"),
        ScoreItem(label="PONV 或暈動症病史", met=ponv),
        ScoreItem(label="術後使用鴉片類藥物", met=surgery.postoperative_opioids),
    ]
    score = sum(1 for i in items if i.met)
    unknown = sum(1 for i in items if i.met is None)
    p = APFEL_RISK[score]
    return ScoreResult(
        name="Apfel PONV",
        score=score,
        max_score=4,
        unknown_items=unknown,
        risk_category="低" if score <= 1 else "中" if score == 2 else "高",
        estimated_risk=f"術後噁心嘔吐機率約 {p * 100:.0f}%" + (f"（{unknown} 項資料不足，可能低估）" if unknown else ""),
        probability=p,
        items=items,
        reference="Apfel CC, Anesthesiology 1999",
    )


# --------------------------------------------------------------------------
# 氣道
# --------------------------------------------------------------------------
def airway_flags(s: PatientSnapshot, q: Questionnaire, sb: ScoreResult) -> list[str]:
    flags = []
    if s.has("difficult_airway"):
        flags.append("曾有困難插管/困難氣道紀錄，建議備妥困難氣道設備（影像喉頭鏡、聲門上呼吸道等）")
    if q.mallampati and q.mallampati >= 3:
        flags.append(f"Mallampati {q.mallampati} 級，插管困難風險增加")
    if (bmi := s.bmi) is not None and bmi >= 35:
        flags.append(f"BMI {_fmt(bmi)}，面罩通氣/插管困難與去飽和風險增加")
    if s.has("obstructive_sleep_apnea") or sb.risk_category.startswith("高"):
        flags.append("OSA 或 STOP-BANG 高風險：注意面罩通氣困難、減少鴉片類藥物並加強術後呼吸監測")
    if s.has("pregnancy"):
        flags.append("懷孕：氣道水腫與吸入性肺炎風險增加")
    if q.mallampati is None:
        flags.append("尚未記錄 Mallampati 分級，請於麻醉前訪視評估")
    return flags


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

    # 資料完整性
    for key, label in (("hemoglobin", "Hb"), ("platelets", "血小板"), ("creatinine", "Creatinine"), ("potassium", "K")):
        m = s.measurements.get(key)
        if m is None:
            add("info", "資料缺漏", f"查無 {label} 檢驗結果")
        elif m.days_old is not None and m.days_old > STALE_LAB_DAYS:
            add("info", "資料時效", f"{label} 為 {m.days_old} 天前結果，建議更新")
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
    out = []
    for m in s.medications:
        if m.categories:
            cat = m.categories[0]
            out.append(MedicationAdvice(medication=m.name, category=cat, advice=MEDICATION_ADVICE[cat]))
    return out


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
