"""建立（或還原）一位示範用的測試病人，內容與 HAPI 測試病人 4202 相同。

公開測試站（例如 hapi.fhir.org）會定期清除資料。以固定 ID 用 PUT 寫入，
資料被清掉時再執行一次即可還原，重複執行也不會產生重複資料。

用法：
    python -m anesthesia_agent.seed                  # 寫到 .env 的 FHIR_BASE_URL，會先詢問確認
    python -m anesthesia_agent.seed --yes            # 不詢問
    python -m anesthesia_agent.seed --patient-id my-test-1

只可寫入測試用 FHIR 伺服器，切勿對正式院內伺服器執行。
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from typing import Any

from .config import Settings
from .fhir_client import FhirClient, FhirError

DEFAULT_PATIENT_ID = "anesthesia-demo-1"
CLINICAL = "http://terminology.hl7.org/CodeSystem/condition-clinical"
VERIFICATION = "http://terminology.hl7.org/CodeSystem/condition-ver-status"

CONDITIONS = [
    ("c1", "kidney biopsy (membranous nephropathy) - 2 years ago", "resolved"),
    ("c2", "laparoscopic cholecystectomy - 5 years ago", "resolved"),
    ("c3", "diabetic nephropathy stage 3a", "active"),
    ("c4", "membranous nephropathy", "active"),
]
# Lisinopril 刻意建立兩筆處方，用來驗證重複用藥合併
MEDICATIONS = [
    ("MedicationRequest", "m1", "Lisinopril 10 MG"),
    ("MedicationRequest", "m2", "Lisinopril 10 MG"),
    ("MedicationStatement", "m3", "empagliflozin 10mg daily"),
    ("MedicationStatement", "m4", "losartan 50mg daily"),
    ("MedicationStatement", "m5", "torsemide 10mg daily"),
]


def build_bundle(patient_id: str = DEFAULT_PATIENT_ID) -> dict[str, Any]:
    subject = {"reference": f"Patient/{patient_id}"}
    resources: list[dict[str, Any]] = [{
        "resourceType": "Patient",
        "id": patient_id,
        "name": [{"use": "official", "text": "Arunoday Saikia", "family": "Saikia", "given": ["Arunoday"]}],
        "gender": "male",
        "birthDate": "1964-03-15",
    }]
    for suffix, text, status in CONDITIONS:
        resources.append({
            "resourceType": "Condition",
            "id": f"{patient_id}-{suffix}",
            "subject": subject,
            "code": {"text": text},
            "clinicalStatus": {"coding": [{"system": CLINICAL, "code": status}]},
            "verificationStatus": {"coding": [{"system": VERIFICATION, "code": "confirmed"}]},
        })
    for rtype, suffix, text in MEDICATIONS:
        med: dict[str, Any] = {
            "resourceType": rtype,
            "id": f"{patient_id}-{suffix}",
            "status": "active",
            "subject": subject,
            "medicationCodeableConcept": {"text": text},
        }
        if rtype == "MedicationRequest":
            med["intent"] = "order"
        resources.append(med)

    return {
        "resourceType": "Bundle",
        "type": "transaction",
        "entry": [
            {"resource": r, "request": {"method": "PUT", "url": f"{r['resourceType']}/{r['id']}"}}
            for r in resources
        ],
    }


async def seed(settings: Settings, patient_id: str, transport=None) -> int:
    bundle = build_bundle(patient_id)
    async with FhirClient(
        settings.fhir_base_url, token=settings.fhir_auth_token, timeout=settings.fhir_timeout, transport=transport
    ) as fhir:
        await fhir.transaction(bundle)
    return len(bundle["entry"])


def main() -> None:
    p = argparse.ArgumentParser(description="建立示範用的麻醉評估測試病人")
    p.add_argument("--patient-id", default=DEFAULT_PATIENT_ID, help=f"病人 ID（預設 {DEFAULT_PATIENT_ID}，需含英文字母）")
    p.add_argument("--yes", action="store_true", help="不詢問直接寫入")
    args = p.parse_args()

    if args.patient_id.isdigit():
        sys.exit("病人 ID 需包含英文字母，多數 FHIR 伺服器（含 HAPI）不接受純數字的自訂 ID。")

    settings = Settings.from_env()
    print(f"將寫入 FHIR 伺服器：{settings.fhir_base_url}")
    print(f"病人 ID：{args.patient_id}（1 位病人、{len(CONDITIONS)} 筆診斷、{len(MEDICATIONS)} 筆用藥）")
    if not args.yes:
        answer = input("這是測試用伺服器嗎？確定寫入請輸入 y：").strip().lower()
        if answer != "y":
            sys.exit("已取消，沒有寫入任何資料。")

    try:
        n = asyncio.run(seed(settings, args.patient_id))
    except FhirError as e:
        sys.exit(f"寫入失敗：{e}")
    print(f"完成，已寫入 {n} 筆資源。")
    print(f"在介面輸入病人 ID「{args.patient_id}」後按「執行評估」。")


if __name__ == "__main__":
    main()
