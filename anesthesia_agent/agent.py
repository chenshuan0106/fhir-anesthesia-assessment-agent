"""麻醉評估 agent：蒐集 FHIR 資料 → 計算風險 → 產生摘要 →（可選）寫回 FHIR。"""
from __future__ import annotations

import logging
from datetime import date
from typing import Optional

import httpx

from .config import Settings
from .extract import fetch_snapshot
from .fhir_client import FhirClient, FhirError
from .fhir_writer import build_transaction, created_locations
from .models import AssessmentRequest, AssessmentResult, PatientSnapshot, WriteBackResult
from .narrative import build_summary, dify_narrative
from .scoring import (
    airway_flags,
    apfel,
    build_alerts,
    fasting_instructions,
    medication_advice,
    rcri,
    stop_bang,
    suggest_asa,
)

log = logging.getLogger(__name__)


def assess_snapshot(snapshot: PatientSnapshot, req: AssessmentRequest) -> AssessmentResult:
    """純計算：不需網路即可由快照得到完整評估結果。"""
    asa = suggest_asa(snapshot, req.surgery)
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
        fasting_instructions=fasting_instructions(snapshot),
        summary=build_summary(snapshot, req.surgery, asa, scores, airway, alerts, meds),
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
                if self.settings.dify_base_url and self.settings.dify_api_key:
                    payload = result.model_dump(
                        mode="json", exclude={"patient": {"name", "birth_date"}, "summary": True, "disclaimer": True}
                    )
                    result.narrative = await dify_narrative(
                        self.settings.dify_base_url,
                        self.settings.dify_api_key,
                        payload,
                        transport=self._dify_transport,
                    )
                else:
                    log.info("未設定 ANESTHESIA_DIFY_API_KEY，略過 LLM 敘述")

            if req.write_back:
                bundle = build_transaction(snapshot, result.asa, result.scores, result.summary)
                try:
                    resp = await fhir.transaction(bundle)
                    result.write_back = WriteBackResult(success=True, created=created_locations(resp))
                except (FhirError, httpx.HTTPError) as e:
                    result.write_back = WriteBackResult(success=False, error=str(e))
        return result
