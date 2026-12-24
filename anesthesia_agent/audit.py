"""使用軌跡：記錄每次評估的版本與結果概況，不含病人識別資料或病歷內容。

以 assessment_id 對應使用者看到的那份評估。設定 AUDIT_LOG_FILE 時逐行寫入 JSON。
"""
from __future__ import annotations

import json
import logging
import re
from collections import Counter
from typing import Optional

from .models import AssessmentResult

audit_log = logging.getLogger("anesthesia.audit")
audit_log.setLevel(logging.INFO)
audit_log.propagate = False


def configure(path: Optional[str]) -> None:
    if not path or any(getattr(h, "baseFilename", None) for h in audit_log.handlers):
        return
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    audit_log.addHandler(handler)


def record(result: AssessmentResult) -> None:
    severities = Counter(a.severity for a in result.alerts)
    entry = {
        "assessment_id": result.provenance.assessment_id if result.provenance else None,
        "generated_at": result.provenance.generated_at.isoformat() if result.provenance else None,
        "rules_version": result.provenance.rules_version if result.provenance else None,
        "asa_label": result.asa.label,
        "alerts": {k: severities.get(k, 0) for k in ("high", "moderate", "info")},
        "alert_categories": sorted({a.category for a in result.alerts if a.severity != "info"}),
        "data_gap_resources": sorted({g.resource for g in result.patient.data_gaps}),
        "unrecognized_medications": len(result.patient.unrecognized_medications),
        "unclassified_conditions": len(result.patient.unclassified_conditions),
        "narrative": {
            "status": result.narrative.status,
            "model": result.narrative.model,
            "deployment": result.narrative.deployment,
            "reasons": result.narrative.reasons,
        } if result.narrative else None,
        "write_back": result.write_back.success if result.write_back else None,
    }
    audit_log.info(json.dumps(entry, ensure_ascii=False))


class RedactPatientIds(logging.Filter):
    """從 uvicorn 連線紀錄移除病人 ID 與 SMART 授權參數。"""

    _PATIENT = re.compile(r"(/patients/)[^/?\s]+")
    _SMART_QUERY = re.compile(r"(/smart/[a-z]+)\?\S*")

    def _clean(self, value: object) -> object:
        if not isinstance(value, str):
            return value
        return self._SMART_QUERY.sub(r"\1?[已隱藏]", self._PATIENT.sub(r"\1[已隱藏]", value))

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(self._clean(a) for a in record.args)
        record.msg = self._clean(record.msg)
        return True


def protect_logs() -> None:
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, RedactPatientIds) for f in access.filters):
        access.addFilter(RedactPatientIds())
    # httpx 在 INFO 會印出含病人 ID 的 FHIR 查詢網址
    logging.getLogger("httpx").setLevel(logging.WARNING)
