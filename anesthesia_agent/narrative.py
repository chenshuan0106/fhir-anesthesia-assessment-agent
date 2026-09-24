"""產生評估摘要：固定格式的中文摘要（永遠產生）＋可選的 LLM（Dify）敘述。"""
from __future__ import annotations

import json
import logging
from typing import Optional

import httpx

from .models import (
    Alert,
    AsaResult,
    MedicationAdvice,
    PatientSnapshot,
    ScoreResult,
    SurgeryInfo,
)
from .terminology import CONDITION_LABELS_ZH

log = logging.getLogger(__name__)

GENDER_ZH = {"male": "男", "female": "女", "other": "其他", "unknown": "未知"}

NARRATIVE_PROMPT = """你是一位資深麻醉科醫師的助理。以下是系統依 FHIR 紀錄自動計算的麻醉前評估結果（JSON）。
請用繁體中文撰寫一段給麻醉科醫師閱讀的術前評估摘要（約 200–300 字），包含：
1. 病人重點病史與目前用藥中與麻醉相關者
2. ASA 建議分級與主要風險分數的意義
3. 需優先處理的警示與術前準備建議
規則：只能使用 JSON 內的資訊，不得臆測或新增數據；不要使用 Markdown 符號；
結尾註明「本摘要由系統產生，須由麻醉科醫師確認」。

評估資料：
{payload}"""


def build_summary(
    s: PatientSnapshot,
    surgery: SurgeryInfo,
    asa: AsaResult,
    scores: list[ScoreResult],
    airway: list[str],
    alerts: list[Alert],
    med_advice: list[MedicationAdvice],
) -> str:
    lines: list[str] = []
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
    review = "，建議分級可能被低估，需人工判讀" if asa.needs_review and asa.suggested_class > 1 else ""
    lines.append(f"【ASA 建議】{asa.label}（待醫師確認{review}）")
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

    # moderate 等級的缺漏已列在【注意事項】，這裡只收 info 等級，避免重複
    limits = [a.message for a in alerts if a.category in ("資料缺漏", "資料時效") and a.severity == "info"]
    if s.unclassified_conditions:
        limits.append("未能自動分類的診斷：" + "、".join(s.unclassified_conditions))
    if asa.suggested_class == 1:
        limits.append("ASA I 僅代表 FHIR 中未辨識出系統性疾病，不代表病人無疾病")
    limits += [f"{sc.name}：{sc.note}" for sc in scores if sc.note]
    if limits:
        lines.append("【資料限制】" + "；".join(limits))
    return "\n".join(lines)


async def dify_narrative(
    base_url: str,
    api_key: str,
    payload: dict,
    user: str = "anesthesia-agent",
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> Optional[str]:
    """呼叫 Dify chat app 產生敘述；失敗時回傳 None，不影響主要評估結果。"""
    body = {
        "inputs": {},
        "query": NARRATIVE_PROMPT.format(payload=json.dumps(payload, ensure_ascii=False, default=str)),
        "user": user,
        "response_mode": "blocking",
    }
    try:
        async with httpx.AsyncClient(timeout=120.0, transport=transport) as client:
            r = await client.post(
                f"{base_url}/v1/chat-messages",
                headers={"Authorization": f"Bearer {api_key}"},
                json=body,
            )
        if r.status_code != 200:
            log.warning("Dify 回傳 HTTP %s", r.status_code)
            return None
        return r.json().get("answer")
    except (httpx.HTTPError, ValueError) as e:
        log.warning("Dify 呼叫失敗：%s", e)
        return None
