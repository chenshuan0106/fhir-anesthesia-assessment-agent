"""請求 / 病人快照 / 評估結果的資料模型。"""
from __future__ import annotations

from datetime import date
from typing import Literal, Optional

from pydantic import BaseModel, Field

DISCLAIMER = (
    "本評估由系統依 FHIR 紀錄自動產生，僅供麻醉前訪視參考，"
    "ASA 分級與所有建議須由麻醉科醫師親自確認，不能取代臨床判斷。"
)


# --------------------------------------------------------------------------
# 請求
# --------------------------------------------------------------------------
class SurgeryInfo(BaseModel):
    procedure: Optional[str] = Field(None, description="預定術式名稱")
    scheduled_date: Optional[date] = Field(None, description="預定手術日期（YYYY-MM-DD），用於計算年齡與資料時效")
    high_risk_surgery: bool = Field(
        False, description="RCRI 高風險手術：腹腔內、胸腔內或鼠蹊上血管手術"
    )
    emergency: bool = Field(False, description="是否為緊急手術（ASA 加註 E）")
    anesthesia_type: Literal["general", "regional", "neuraxial", "sedation", "unknown"] = "general"
    postoperative_opioids: Optional[bool] = Field(None, description="術後是否預期使用鴉片類止痛（Apfel 評分）")


class Questionnaire(BaseModel):
    """FHIR 通常沒有的主觀資料，可由術前問卷 / 訪視補充。"""

    snoring: Optional[bool] = Field(None, description="大聲打鼾（STOP-BANG S）")
    tired: Optional[bool] = Field(None, description="白天疲倦嗜睡（STOP-BANG T）")
    observed_apnea: Optional[bool] = Field(None, description="被觀察到睡眠中呼吸停止（STOP-BANG O）")
    neck_circumference_cm: Optional[float] = Field(None, description="頸圍（公分）")
    history_ponv: Optional[bool] = Field(None, description="過去術後噁心嘔吐")
    motion_sickness: Optional[bool] = Field(None, description="暈車/暈船")
    mallampati: Optional[int] = Field(None, ge=1, le=4, description="Mallampati 分級 1-4")
    functional_capacity_ge_4_mets: Optional[bool] = Field(None, description="可爬兩層樓梯（≥4 METs）")


class AssessmentRequest(BaseModel):
    patient_id: str = Field(..., description="FHIR Patient.id")
    surgery: SurgeryInfo = Field(default_factory=SurgeryInfo)
    questionnaire: Questionnaire = Field(default_factory=Questionnaire)
    include_narrative: bool = Field(False, description="是否呼叫 LLM（Dify）產生敘述摘要")
    write_back: bool = Field(False, description="是否將結果以 preliminary 狀態寫回 FHIR")


# --------------------------------------------------------------------------
# 病人快照（由 FHIR 資源萃取）
# --------------------------------------------------------------------------
class Measurement(BaseModel):
    value: float
    unit: str
    effective: Optional[date] = None
    days_old: Optional[int] = None
    source: Optional[str] = Field(None, description="FHIR 參照，例如 Observation/123")


class ConditionItem(BaseModel):
    text: str
    categories: list[str] = []
    clinical_status: Optional[str] = None
    active: bool = Field(True, description="False 代表已 resolved / inactive / remission，只保留病史類分類")
    onset: Optional[date] = None
    source: Optional[str] = None


class MedicationItem(BaseModel):
    name: str
    categories: list[str] = []
    status: Optional[str] = None
    source: Optional[str] = None
    sources: list[str] = Field([], description="同一藥名的所有來源紀錄（已合併重複）")


class AllergyItem(BaseModel):
    substance: str
    criticality: Optional[str] = None
    reactions: list[str] = []
    anesthesia_relevant: bool = False
    source: Optional[str] = None


class PatientSnapshot(BaseModel):
    patient_id: str
    name: Optional[str] = None
    gender: Optional[str] = None
    birth_date: Optional[date] = None
    age: Optional[int] = None
    reference_date: date
    conditions: list[ConditionItem] = []
    unclassified_conditions: list[str] = Field(
        [], description="仍為 active、但無法自動分類的診斷，可能影響 ASA，需人工確認"
    )
    medications: list[MedicationItem] = []
    allergies: list[AllergyItem] = []
    measurements: dict[str, Measurement] = {}
    smoking_status: Literal["current", "former", "never", "unknown"] = "unknown"

    def has(self, category: str) -> bool:
        return any(category in c.categories for c in self.conditions)

    def meds_in(self, category: str) -> list[MedicationItem]:
        return [m for m in self.medications if category in m.categories]

    def value(self, key: str) -> Optional[float]:
        m = self.measurements.get(key)
        return m.value if m else None

    @property
    def bmi(self) -> Optional[float]:
        if (b := self.value("bmi")) is not None:
            return b
        h, w = self.value("height"), self.value("weight")
        if h and w:
            return round(w / (h / 100) ** 2, 1)
        return None


# --------------------------------------------------------------------------
# 評估結果
# --------------------------------------------------------------------------
ItemSource = Literal["fhir", "no_record", "questionnaire", "request", "missing"]


class ScoreItem(BaseModel):
    label: str
    met: Optional[bool] = Field(None, description="True/False；None 代表資料不足")
    source: ItemSource = Field(
        "missing",
        description="fhir=FHIR 有紀錄；no_record=FHIR 無紀錄而視為陰性（未經確認）；"
        "questionnaire=問卷；request=請求參數；missing=資料不足",
    )
    evidence: Optional[str] = None


class ScoreResult(BaseModel):
    name: str
    score: int = Field(..., description="已確認陽性的項目數（最低可能分數）")
    max_possible_score: int = Field(..., description="若所有資料不足項目皆為陽性時的分數")
    max_score: int
    unknown_items: int = 0
    no_record_items: int = Field(0, description="因 FHIR 無紀錄而視為陰性的項目數")
    risk_category: str
    estimated_risk: Optional[str] = None
    probability: Optional[float] = Field(None, description="0-1 估計機率；有資料不足項目時為 None，避免假精確")
    items: list[ScoreItem] = []
    note: Optional[str] = None
    reference: Optional[str] = None

    @property
    def score_text(self) -> str:
        if self.unknown_items:
            return f"{self.score}–{self.max_possible_score}/{self.max_score} 分"
        return f"{self.score}/{self.max_score} 分"


class AsaResult(BaseModel):
    suggested_class: int = Field(..., ge=1, le=6)
    emergency: bool = False
    label: str
    reasons: list[str] = []
    needs_review: bool = Field(False, description="有未能分類的診斷或關鍵資料不足，建議分級可能被低估")
    confirmed: bool = Field(False, description="永遠為 False，須由麻醉科醫師確認")


class Alert(BaseModel):
    severity: Literal["high", "moderate", "info"]
    category: str
    message: str


class MedicationAdvice(BaseModel):
    medication: str
    category: str
    advice: str


class WriteBackResult(BaseModel):
    success: bool
    created: list[str] = []
    error: Optional[str] = None


class AssessmentResult(BaseModel):
    patient: PatientSnapshot
    surgery: SurgeryInfo
    asa: AsaResult
    scores: list[ScoreResult]
    airway: list[str]
    alerts: list[Alert]
    medication_advice: list[MedicationAdvice]
    fasting_instructions: list[str]
    summary: str
    narrative: Optional[str] = None
    write_back: Optional[WriteBackResult] = None
    disclaimer: str = DISCLAIMER
