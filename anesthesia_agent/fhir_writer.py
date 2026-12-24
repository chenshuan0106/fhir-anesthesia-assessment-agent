"""將評估結果組成 FHIR transaction Bundle（ASA Observation + RiskAssessment）。

所有寫回資源皆為 preliminary 狀態，代表尚待麻醉科醫師確認。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from .models import AsaResult, PatientSnapshot, ScoreResult

AGENT_DEVICE_DISPLAY = "FHIR Anesthesia Assessment Agent"
MAX_BASIS = 50


def _basis(s: PatientSnapshot) -> list[dict[str, str]]:
    """評估所依據的來源資源（僅含有被分類命中的診斷）。"""
    refs: list[str] = []
    relevant = [c for c in s.conditions if c.categories]
    sources = [c.source for c in relevant]
    sources += [src for m in s.medications for src in (m.sources or [m.source])]
    sources += [a.source for a in s.allergies] + [m.source for m in s.measurements.values()]
    for src in sources:
        if src and src not in refs:
            refs.append(src)
    return [{"reference": r} for r in refs[:MAX_BASIS]]


def build_transaction(
    s: PatientSnapshot,
    asa: AsaResult,
    scores: list[ScoreResult],
    summary: str,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    ts = now.isoformat(timespec="seconds")
    subject = {"reference": f"Patient/{s.patient_id}"}
    performer = {"display": AGENT_DEVICE_DISPLAY}
    asa_url = f"urn:uuid:{uuid.uuid4()}"
    ra_url = f"urn:uuid:{uuid.uuid4()}"
    if asa.suggested_class is None:
        asa_value: dict[str, Any] = {"dataAbsentReason": {
            "coding": [{"system": "http://terminology.hl7.org/CodeSystem/data-absent-reason", "code": "unknown"}],
            "text": asa.label,
        }}
    else:
        # 只能確定「至少」此等級，不給代碼，避免下游系統當成確定的分級
        asa_value = {"valueCodeableConcept": {"text": asa.label}}

    asa_obs = {
        "resourceType": "Observation",
        "status": "preliminary",
        "category": [{
            "coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                "code": "survey",
            }]
        }],
        "code": {"text": "ASA physical status classification"},
        "subject": subject,
        "effectiveDateTime": ts,
        "issued": ts,
        "performer": [performer],
        **asa_value,
        "note": [{"text": "系統建議，待麻醉科醫師確認。依據：" + "；".join(asa.reasons)}],
        "interpretation": [{"text": "需人工判讀" if asa.needs_review else "系統建議"}],
    }

    predictions = []
    for sc in scores:
        p: dict[str, Any] = {
            "outcome": {"text": sc.estimated_risk or sc.name},
            "qualitativeRisk": {"text": sc.risk_category},
            "rationale": f"{sc.name} {sc.score_text}" + (f"；{sc.note}" if sc.note else ""),
        }
        if sc.probability is not None:
            p["probabilityDecimal"] = sc.probability
        predictions.append(p)

    risk = {
        "resourceType": "RiskAssessment",
        "status": "preliminary",
        "subject": subject,
        "occurrenceDateTime": ts,
        "code": {"text": "Pre-anesthesia risk assessment"},
        "method": {"text": "ASA suggestion, RCRI, STOP-BANG, Apfel (rule-based)"},
        "performer": performer,
        "basis": [{"reference": asa_url}, *_basis(s)],
        "prediction": predictions,
        "note": [{"text": summary}],
    }

    return {
        "resourceType": "Bundle",
        "type": "transaction",
        "entry": [
            {"fullUrl": asa_url, "resource": asa_obs, "request": {"method": "POST", "url": "Observation"}},
            {"fullUrl": ra_url, "resource": risk, "request": {"method": "POST", "url": "RiskAssessment"}},
        ],
    }


def created_locations(response_bundle: dict[str, Any]) -> list[str]:
    out = []
    for e in response_bundle.get("entry", []):
        loc = (e.get("response") or {}).get("location")
        if loc:
            # 去掉 _history 版本資訊
            out.append(loc.split("/_history")[0])
    return out
