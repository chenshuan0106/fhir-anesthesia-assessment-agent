"""固定格式的中文摘要（規則式，不使用生成式 AI）。"""
from __future__ import annotations

from .models import (
    Alert,
    AsaResult,
    MedicationAdvice,
    PatientSnapshot,
    ScoreResult,
    SurgeryInfo,
)
from .terminology import CONDITION_LABELS_ZH

GENDER_ZH = {"male": "男", "female": "女", "other": "其他", "unknown": "未知"}


def build_summary(
    s: PatientSnapshot,
    surgery: SurgeryInfo,
    asa: AsaResult,
    scores: list[ScoreResult],
    airway: list[str],
    alerts: list[Alert],
    med_advice: list[MedicationAdvice],
) -> str:
    lines: list[str] = ["【研究原型，不可用於真實病人照護】"]
    who = f"{s.name or '病人'}（{GENDER_ZH.get(s.gender or 'unknown', '未知')}，{s.age if s.age is not None else '?'} 歲"
    if (bmi := s.bmi) is not None:
        who += f"，BMI {bmi:.1f}"
    who += "）"
    lines.append(f"【病人】{who}")
    if surgery.procedure:
        lines.append(
            f"【手術】{surgery.procedure}"
            + (f"，{surgery.scheduled_date.isoformat()}" if surgery.scheduled_date else "")
            + ("，緊急手術" if surgery.emergency else "")
        )

    cats = sorted({c for cond in s.conditions for c in cond.categories})
    if cats:
        lines.append("【相關病史】" + "、".join(CONDITION_LABELS_ZH.get(c, c) for c in cats))
    note = "依紀錄推得的最低等級，實際可能更高，待醫師判定" if asa.suggested_class else "待醫師判定"
    lines.append(f"【ASA】{asa.label}（{note}）")
    pending = [r for r in asa.reasons if r.startswith("待確認：")]
    if pending:
        lines.append("【分級待確認】" + "；".join(r.removeprefix("待確認：") for r in pending))
    if not scores:
        lines.append("【風險分數】未計算：成人評分不適用於這位病人")
    for sc in scores:
        extra = f"，{sc.estimated_risk}" if sc.estimated_risk else ""
        lines.append(f"【{sc.name}】{sc.score_text}，風險 {sc.risk_category}{extra}")

    high = [a for a in alerts if a.severity == "high"]
    moderate = [a for a in alerts if a.severity == "moderate"]
    if high:
        lines.append("【重要警示】" + "；".join(a.message for a in high))
    if moderate:
        lines.append("【注意事項】" + "；".join(a.message for a in moderate))
    if airway:
        lines.append("【氣道】" + "；".join(airway))
    if med_advice:
        lines.append("【用藥調整】" + "；".join(f"{m.medication}：{m.advice}" for m in med_advice))

    # high / moderate 已列在前面兩段；其餘 info 全部列出，不挑選
    limits = [a.message for a in alerts if a.severity == "info"]
    if s.unclassified_conditions:
        limits.append("未能自動分類的診斷：" + "、".join(s.unclassified_conditions))
    if asa.suggested_class is None:
        limits.append("FHIR 中沒有足以判定 ASA 的依據，不代表病人無疾病")
    limits += [f"{sc.name}：{sc.note}" for sc in scores if sc.note]
    if limits:
        lines.append("【資料限制】" + "；".join(limits))
    return "\n".join(lines)
