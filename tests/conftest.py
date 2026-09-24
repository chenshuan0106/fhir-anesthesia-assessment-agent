"""測試用的模擬 FHIR 伺服器（httpx.MockTransport）與範例病人資料。"""
from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from anesthesia_agent.config import Settings

BASE = "http://fhir.test/fhir"
SURGERY_DATE = date(2026, 10, 1)
PID = "p1"

ICD10CM = "http://hl7.org/fhir/sid/icd-10-cm"
SCT = "http://snomed.info/sct"
LOINC = "http://loinc.org"
ATC = "http://www.whocc.no/atc"


def _cond(cid, system, code, display, onset=None, verification="confirmed", clinical="active"):
    r = {
        "resourceType": "Condition",
        "id": cid,
        "subject": {"reference": f"Patient/{PID}"},
        "code": {"coding": [{"system": system, "code": code, "display": display}]},
        "clinicalStatus": {"coding": [{"code": clinical}]},
        "verificationStatus": {"coding": [{"code": verification}]},
    }
    if onset:
        r["onsetDateTime"] = onset
    return r


def _obs(oid, code, value, unit, when, display=""):
    return {
        "resourceType": "Observation",
        "id": oid,
        "status": "final",
        "code": {"coding": [{"system": LOINC, "code": code, "display": display}]},
        "effectiveDateTime": when,
        "valueQuantity": {"value": value, "unit": unit},
    }


PATIENT = {
    "resourceType": "Patient",
    "id": PID,
    "name": [{"use": "official", "text": "王大明"}],
    "gender": "male",
    "birthDate": "1954-03-10",
}

CONDITIONS = [
    _cond("c1", ICD10CM, "I10", "Essential hypertension"),
    _cond("c2", SCT, "44054006", "Type 2 diabetes mellitus"),
    _cond("c3", ICD10CM, "I21.4", "NSTEMI", onset="2026-08-01"),
    _cond("c4", ICD10CM, "G47.33", "Obstructive sleep apnea"),
    _cond("c5", ICD10CM, "J45.909", "Asthma", verification="refuted"),
]

MEDICATION = {
    "resourceType": "Medication",
    "id": "m-apixaban",
    "code": {"coding": [{"system": ATC, "code": "B01AF02", "display": "apixaban"}], "text": "Eliquis 5mg"},
}

MED_REQUESTS = [
    {
        "resourceType": "MedicationRequest",
        "id": "mr1",
        "status": "active",
        "medicationCodeableConcept": {"coding": [{"system": ATC, "code": "A10AE04", "display": "insulin glargine"}]},
    },
    {
        "resourceType": "MedicationRequest",
        "id": "mr2",
        "status": "active",
        "medicationReference": {"reference": "Medication/m-apixaban"},
    },
    MEDICATION,
]

MED_STATEMENTS = [
    {
        "resourceType": "MedicationStatement",
        "id": "ms1",
        "status": "active",
        "medicationCodeableConcept": {"text": "Dapagliflozin 10 mg"},
    }
]

ALLERGIES = [
    {
        "resourceType": "AllergyIntolerance",
        "id": "a1",
        "criticality": "high",
        "code": {"text": "Rocuronium"},
        "reaction": [{"manifestation": [{"text": "Anaphylaxis"}]}],
    },
    {
        "resourceType": "AllergyIntolerance",
        "id": "a2",
        "clinicalStatus": {"coding": [{"code": "resolved"}]},
        "code": {"text": "Penicillin"},
    },
]

OBS_PAGE_1 = [
    _obs("o1", "8302-2", 1.70, "m", "2026-09-20"),
    _obs("o2", "29463-7", 104, "kg", "2026-09-20"),
    {
        "resourceType": "Observation",
        "id": "o3",
        "status": "final",
        "code": {"coding": [{"system": LOINC, "code": "85354-9"}]},
        "effectiveDateTime": "2026-09-20",
        "component": [
            {"code": {"coding": [{"system": LOINC, "code": "8480-6"}]}, "valueQuantity": {"value": 185, "unit": "mm[Hg]"}},
            {"code": {"coding": [{"system": LOINC, "code": "8462-4"}]}, "valueQuantity": {"value": 95, "unit": "mm[Hg]"}},
        ],
    },
    _obs("o4", "718-7", 11.2, "g/dL", "2026-09-18"),
    _obs("o5", "718-7", 14.0, "g/dL", "2025-01-01"),  # 較舊的值，應被忽略
]
OBS_PAGE_2 = [
    _obs("o6", "777-3", 210, "10*3/uL", "2026-09-18"),
    _obs("o7", "2160-0", 203, "umol/L", "2026-09-18"),  # = 2.3 mg/dL
    _obs("o8", "2823-3", 5.3, "mmol/L", "2026-09-18"),
    _obs("o9", "4548-4", 8.6, "%", "2026-08-01"),
    {
        "resourceType": "Observation",
        "id": "o10",
        "status": "final",
        "code": {"coding": [{"system": LOINC, "code": "72166-2"}]},
        "effectiveDateTime": "2026-09-01",
        "valueCodeableConcept": {"coding": [{"system": SCT, "code": "8517006", "display": "Ex-smoker"}]},
    },
]


def bundle(resources, next_url=None):
    b = {"resourceType": "Bundle", "type": "searchset", "entry": [{"resource": r} for r in resources]}
    if next_url:
        b["link"] = [{"relation": "next", "url": next_url}]
    return b


class FakeFhir:
    """記錄收到的請求，並依路徑回傳固定資料。"""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.transactions: list[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path.removeprefix("/fhir").strip("/")
        if request.method == "POST" and path == "":
            body = json.loads(request.content)
            self.transactions.append(body)
            return httpx.Response(200, json={
                "resourceType": "Bundle",
                "type": "transaction-response",
                "entry": [
                    {"response": {"status": "201 Created", "location": f"{e['request']['url']}/{i + 100}/_history/1"}}
                    for i, e in enumerate(body["entry"])
                ],
            })
        if path == f"Patient/{PID}":
            return httpx.Response(200, json=PATIENT)
        if path.startswith("Patient/"):
            return httpx.Response(404, json={"resourceType": "OperationOutcome", "issue": [{"diagnostics": "not found"}]})
        if path == "Condition":
            return httpx.Response(200, json=bundle(CONDITIONS))
        if path == "MedicationRequest":
            return httpx.Response(200, json=bundle(MED_REQUESTS))
        if path == "MedicationStatement":
            return httpx.Response(200, json=bundle(MED_STATEMENTS))
        if path == "AllergyIntolerance":
            return httpx.Response(200, json=bundle(ALLERGIES))
        if path == "Observation":
            return httpx.Response(200, json=bundle(OBS_PAGE_1, next_url=f"{BASE}/obs-page-2"))
        if path == "obs-page-2":
            return httpx.Response(200, json=bundle(OBS_PAGE_2))
        return httpx.Response(404)


@pytest.fixture
def fake_fhir():
    return FakeFhir()


@pytest.fixture
def transport(fake_fhir):
    return httpx.MockTransport(fake_fhir.handler)


@pytest.fixture
def settings():
    return Settings(
        fhir_base_url=BASE,
        fhir_auth_token="secret-token",
        fhir_timeout=5,
        agent_api_key=None,
        public_base_url=None,
        dify_base_url="http://dify.test",
        dify_api_key="dify-key",
    )


@pytest.fixture
def anyio_backend():
    return "asyncio"
