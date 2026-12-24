"""麻醉評估 agent：蒐集 FHIR 資料 → 計算風險 → 產生摘要 →（可選）寫回 FHIR。"""
from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Optional

import httpx

from . import audit, genai
from .config import Settings
from .extract import fetch_snapshot
from .fhir_client import FhirClient, FhirError
from .fhir_writer import build_transaction, created_locations
from .models import AssessmentRequest, AssessmentResult, PatientSnapshot, Provenance, WriteBackResult
from .narrative import build_summary
from .scoring import (
    airway_flags,
    apfel,
    build_alerts,
    fasting_instructions,
    is_minor,
    medication_advice,
    rcri,
    stop_bang,
    suggest_asa,
)


def assess_snapshot(snapshot: PatientSnapshot, req: AssessmentRequest) -> AssessmentResult:
    """純計算：不需網路即可由快照得到完整評估結果。"""
    asa = suggest_asa(snapshot, req.surgery)
    # RCRI、STOP-BANG、Apfel 皆為成人評分
    if is_minor(snapshot):
        sb, scores = None, []
    else:
        sb = stop_bang(snapshot, req.questionnaire)
        scores = [rcri(snapshot, req.surgery), sb, apfel(snapshot, req.questionnaire, req.surgery)]
    airway = airway_flags(snapshot, req.questionnaire, sb)
    alerts = build_alerts(snapshot, req.surgery)
    meds = medication_advice(snapshot)
    return AssessmentResult(
        patient=snapshot,
        surgery=req.surgery,
        asa=asa,
        scores=scores,
        airway=airway,
        alerts=alerts,
        medication_advice=meds,
        fasting_instructions=fasting_instructions(snapshot, req.surgery),
        summary=build_summary(snapshot, req.surgery, asa, scores, airway, alerts, meds),
        provenance=Provenance(assessment_id=str(uuid.uuid4()), generated_at=datetime.now(timezone.utc)),
    )


class AnesthesiaAssessmentAgent:
    def __init__(
        self,
        settings: Settings,
        fhir_transport: Optional[httpx.AsyncBaseTransport] = None,
        dify_transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.settings = settings
        self._fhir_transport = fhir_transport
        self._dify_transport = dify_transport
        audit.configure(settings.audit_log_file)

    def _client(self) -> FhirClient:
        return FhirClient(
            self.settings.fhir_base_url,
            token=self.settings.fhir_auth_token,
            timeout=self.settings.fhir_timeout,
            transport=self._fhir_transport,
        )

    async def snapshot(self, patient_id: str, ref_date: Optional[date] = None) -> PatientSnapshot:
        async with self._client() as fhir:
            return await fetch_snapshot(fhir, patient_id, ref_date)

    async def run(self, req: AssessmentRequest) -> AssessmentResult:
        async with self._client() as fhir:
            snapshot = await fetch_snapshot(fhir, req.patient_id, req.surgery.scheduled_date)
            result = assess_snapshot(snapshot, req)

            if req.include_narrative:
                result.narrative = await genai.generate(self.settings, result, transport=self._dify_transport)

            if req.write_back:
                result.write_back = await self._write_back(fhir, result)
        audit.record(result)
        return result

    async def _write_back(self, fhir: FhirClient, result: AssessmentResult) -> WriteBackResult:
        if not self.settings.allow_write_back:
            return WriteBackResult(success=False, error="寫回 FHIR 預設關閉；需由管理者設定 ALLOW_WRITE_BACK=true")
        try:
            resp = await fhir.transaction(build_transaction(result.patient, result.asa, result.scores, result.summary))
            return WriteBackResult(success=True, created=created_locations(resp))
        except (FhirError, httpx.HTTPError) as e:
            return WriteBackResult(success=False, error=str(e))
