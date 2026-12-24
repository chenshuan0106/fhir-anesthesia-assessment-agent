"""內建範例病人：全部為虛構資料，不需要網路，走和真實病人相同的評估流程。

每位範例附上「看什麼」的白話說明，供學習與展示使用；說明的內容由測試確認和實際結果一致。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Callable, Optional

from .extract import build_snapshot
from .models import AssessmentRequest, Questionnaire, SurgeryInfo
from .seed import build_bundle
from .terminology import LOINC

Resource = dict[str, Any]


def _patient(name: str, gender: str, age: int, today: date) -> Resource:
    birth = date(today.year - age, 1, 1)
    return {"resourceType": "Patient", "name": [{"text": name}], "gender": gender, "birthDate": birth.isoformat()}


def _condition(text: str) -> Resource:
    return {"resourceType": "Condition", "code": {"text": text}, "clinicalStatus": {"coding": [{"code": "active"}]}}


def _medication(text: str) -> Resource:
    return {"resourceType": "MedicationRequest", "status": "active", "medicationCodeableConcept": {"text": text}}


def _allergy(text: str, reaction: Optional[str] = None) -> Resource:
    r: Resource = {"resourceType": "AllergyIntolerance", "code": {"text": text}}
    if reaction:
        r["reaction"] = [{"manifestation": [{"text": reaction}]}]
    return r


def _result(loinc: str, value: float, unit: str, today: date, days_ago: int = 3) -> Resource:
    return {
        "resourceType": "Observation",
        "status": "final",
        "code": {"coding": [{"system": LOINC, "code": loinc}]},
        "effectiveDateTime": (today - timedelta(days=days_ago)).isoformat(),
        "valueQuantity": {"value": value, "unit": unit},
    }


@dataclass(frozen=True)
class Example:
    id: str
    title: str
    look_for: tuple[str, ...]
    resources: Callable[[date], list[Resource]]
    surgery: SurgeryInfo = field(default_factory=SurgeryInfo)
    questionnaire: Questionnaire = field(default_factory=Questionnaire)


def _similar_drugs(today: date) -> list[Resource]:
    resources = [e["resource"] for e in build_bundle("similar-drugs")["entry"]]
    return [_patient("範例病人一", "male", 62, today), *(r for r in resources if r["resourceType"] != "Patient")]


def _blood_thinner(today: date) -> list[Resource]:
    return [
        _patient("範例病人二", "female", 74, today),
        _condition("Atrial fibrillation"),
        _condition("Essential hypertension"),
        # 刻意只有中文商品名、沒有代碼：台灣病歷常見的寫法
        _medication("拜瑞妥膜衣錠 15 毫克"),
        _medication("Concor 5mg"),
        _allergy("No known allergies"),
        _result("8480-6", 142, "mmHg", today), _result("8462-4", 78, "mmHg", today), _result("59408-5", 96, "%", today),
        _result("8302-2", 155, "cm", today), _result("29463-7", 58, "kg", today),
        _result("718-7", 12.6, "g/dL", today), _result("777-3", 180, "10*3/uL", today),
        _result("2160-0", 1.1, "mg/dL", today), _result("2823-3", 4.2, "mmol/L", today),
    ]


def _high_potassium(today: date) -> list[Resource]:
    return [
        _patient("範例病人三", "male", 58, today),
        _condition("Chronic kidney disease stage 4"),
        _condition("Type 2 diabetes mellitus"),
        _medication("Lantus SoloStar"),
        _medication("Diovan 80mg"),
        _allergy("Penicillin", "Rash"),
        _result("8480-6", 158, "mmHg", today), _result("8462-4", 88, "mmHg", today), _result("59408-5", 97, "%", today),
        _result("8302-2", 170, "cm", today), _result("29463-7", 76, "kg", today),
        _result("718-7", 9.4, "g/dL", today), _result("777-3", 205, "10*3/uL", today),
        _result("2160-0", 4.8, "mg/dL", today), _result("2823-3", 6.4, "mmol/L", today),
        _result("2345-7", 224, "mg/dL", today), _result("4548-4", 9.1, "%", today, 40),
    ]


def _unknown_drug(today: date) -> list[Resource]:
    return [
        _patient("範例病人四", "female", 66, today),
        _condition("Essential hypertension"),
        _medication("院內藥碼 ZZ-0001（虛構）"),
        _medication("Cozaar 50mg"),
        _allergy("No known allergies"),
        _result("8480-6", 136, "mmHg", today), _result("8462-4", 80, "mmHg", today), _result("59408-5", 98, "%", today),
        _result("8302-2", 158, "cm", today), _result("29463-7", 62, "kg", today),
        _result("718-7", 13.1, "g/dL", today), _result("777-3", 230, "10*3/uL", today),
        _result("2160-0", 0.8, "mg/dL", today), _result("2823-3", 4.0, "mmol/L", today),
    ]


def _almost_empty(today: date) -> list[Resource]:
    return [_patient("範例病人五", "male", 45, today)]


def _child(today: date) -> list[Resource]:
    return [
        _patient("範例病人六", "male", 4, today),
        _condition("Asthma"),
        _medication("Budesonide inhaler"),
        _allergy("No known allergies"),
        _result("59408-5", 98, "%", today), _result("8302-2", 102, "cm", today), _result("29463-7", 16, "kg", today),
    ]


EXAMPLES: dict[str, Example] = {
    e.id: e
    for e in (
        Example(
            "similar-drugs",
            "兩種作用相似的藥一起吃",
            (
                "紅色警示：Lisinopril 和 Losartan 作用相似，一起吃可能傷腎、讓血鉀太高。",
                "黃色警示：他有腎臟病，卻查不到腎功能和血鉀的檢驗。",
                "ASA 寫「至少 III」：同時有糖尿病和腎臟病，實際可能更嚴重。",
            ),
            _similar_drugs,
            SurgeryInfo(procedure="腹腔鏡大腸切除", high_risk_surgery=True, postoperative_opioids=True, anesthesia_type="general"),
            Questionnaire(snoring=True, neck_circumference_cm=42, mallampati=2),
        ),
        Example(
            "blood-thinner",
            "吃抗凝血劑，要做半身麻醉",
            (
                "紅色警示：拜瑞妥會讓血不容易凝固，做半身麻醉前要確認停多久了。",
                "「用藥與禁食」分頁：有各種藥停多久的參考。",
                "檢驗大多正常，危險在用藥，不在數字。",
            ),
            _blood_thinner,
            SurgeryInfo(procedure="全膝關節置換", high_risk_surgery=False, postoperative_opioids=True, anesthesia_type="neuraxial"),
            Questionnaire(snoring=False, tired=False, observed_apnea=False, neck_circumference_cm=34,
                          history_ponv=False, motion_sickness=True, mallampati=2),
        ),
        Example(
            "high-potassium",
            "腎臟不好，血鉀太高",
            (
                "紅色警示：血鉀 6.4，可能引起心律不整，通常要先處理。",
                "一次出現很多警示：先看紅色，再看黃色。",
                "三個分數：資料比較齊，範圍就比較小。",
            ),
            _high_potassium,
            SurgeryInfo(procedure="動靜脈瘻管手術", high_risk_surgery=False, postoperative_opioids=False, anesthesia_type="regional"),
            Questionnaire(snoring=True, tired=True, observed_apnea=False, neck_circumference_cm=41,
                          history_ponv=False, motion_sickness=False, mallampati=3),
        ),
        Example(
            "unknown-drug",
            "有程式不認得的藥",
            (
                "紅色警示「未辨識用藥」：程式看不懂這個藥，所以老實說沒有檢查。",
                "RCRI 的「使用胰島素治療」寫「未知」：不認得的藥可能就是胰島素，不能當作沒有。",
                "其他檢驗都正常，但不能因此放心。",
            ),
            _unknown_drug,
            SurgeryInfo(procedure="白內障手術", high_risk_surgery=False, postoperative_opioids=False),
            Questionnaire(snoring=False, tired=False, observed_apnea=False, neck_circumference_cm=33,
                          history_ponv=False, motion_sickness=False, mallampati=1),
        ),
        Example(
            "almost-empty",
            "資料幾乎是空的",
            (
                "ASA 寫「無法判定」：沒有紀錄，不代表身體健康。",
                "黃色警示：沒有過敏紀錄，要直接問病人。",
                "三個分數的斜線很多：代表大部分都不知道。",
            ),
            _almost_empty,
        ),
        Example(
            "child",
            "四歲小孩",
            (
                "紅色警示「不適用」：這些規則是給大人用的，程式不會硬算。",
                "三個分數都沒有計算，ASA 也寫「無法判定」。",
                "身高體重和血氧還是會列出來，在「病史與資料」分頁。",
            ),
            _child,
            SurgeryInfo(procedure="扁桃腺切除", anesthesia_type="general"),
        ),
    )
}


def example_snapshot(example: Example, today: Optional[date] = None):
    today = today or date.today()
    resources = example.resources(today)
    for i, r in enumerate(resources):
        r["id"] = example.id if r["resourceType"] == "Patient" else f"example-{i}"
    of = lambda *types: [r for r in resources if r["resourceType"] in types]  # noqa: E731
    return build_snapshot(
        of("Patient")[0],
        of("Condition"),
        of("MedicationRequest", "MedicationStatement"),
        of("AllergyIntolerance"),
        of("Observation"),
        today,
    )


def example_request(
    example: Example, surgery: Optional[SurgeryInfo] = None, questionnaire: Optional[Questionnaire] = None
) -> AssessmentRequest:
    return AssessmentRequest(
        patient_id=example.id,
        surgery=surgery or example.surgery,
        questionnaire=questionnaire or example.questionnaire,
    )
