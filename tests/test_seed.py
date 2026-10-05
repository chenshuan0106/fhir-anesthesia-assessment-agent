"""示範病人建立腳本：寫入內容需能重現 HAPI 病人 4202 的評估結果。"""
from __future__ import annotations

import json

import httpx
import pytest

from anesthesia_agent.agent import assess_snapshot
from anesthesia_agent.extract import build_snapshot
from anesthesia_agent.models import AssessmentRequest, SurgeryInfo
from anesthesia_agent.seed import DEFAULT_PATIENT_ID, build_bundle, seed
from tests.test_regressions import REF


def test_bundle_uses_idempotent_puts_with_alphanumeric_ids():
    b = build_bundle()
    assert b["type"] == "transaction"
    urls = [e["request"]["url"] for e in b["entry"]]
    assert all(e["request"]["method"] == "PUT" for e in b["entry"])
    assert urls[0] == f"Patient/{DEFAULT_PATIENT_ID}"
    assert len(set(urls)) == len(urls)
    assert all(not u.split("/")[1].isdigit() for u in urls)
    for e in b["entry"][1:]:
        assert e["resource"]["subject"]["reference"] == f"Patient/{DEFAULT_PATIENT_ID}"


def test_seeded_patient_reproduces_4202_assessment():
    resources = [e["resource"] for e in build_bundle()["entry"]]
    by = lambda t: [r for r in resources if r["resourceType"] == t]  # noqa: E731
    snap = build_snapshot(
        by("Patient")[0], by("Condition"), by("MedicationRequest") + by("MedicationStatement"), [], [], REF
    )
    r = assess_snapshot(snap, AssessmentRequest(patient_id=DEFAULT_PATIENT_ID, surgery=SurgeryInfo(high_risk_surgery=True)))
    assert snap.name == "Arunoday Saikia" and snap.age == 62
    assert r.asa.suggested_class == 3
    assert any("雙重 RAAS" in a.message for a in r.alerts)
    lisinopril = next(m for m in snap.medications if m.name == "Lisinopril 10 MG")
    assert len(lisinopril.sources) == 2


@pytest.mark.anyio
async def test_seed_posts_transaction(settings):
    sent = {}

    def handler(request: httpx.Request) -> httpx.Response:
        sent["method"], sent["url"] = request.method, str(request.url)
        sent["body"] = json.loads(request.content)
        return httpx.Response(200, json={"resourceType": "Bundle", "type": "transaction-response", "entry": []})

    n = await seed(settings, "demo-x", transport=httpx.MockTransport(handler))
    assert n == 10
    assert sent["method"] == "POST" and sent["url"].rstrip("/") == settings.fhir_base_url
    assert sent["body"]["entry"][0]["request"]["url"] == "Patient/demo-x"
