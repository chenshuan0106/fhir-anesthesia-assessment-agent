"""請求 / 病人快照 / 評估結果的資料模型。"""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

# 判斷規則或代碼集有變更時必須更新，讓每份評估都能追溯到當時的規則版本
RULES_VERSION = "2.0.0"

DISCLAIMER = (
    "研究原型，未經臨床驗證，不可用於真實病人照護。"
    "本評估由規則式程式依 FHIR 紀錄自動產生，可能遺漏或誤判；"
    "ASA 分級與所有建議須由麻醉科醫師親自確認，不能取代臨床判斷。"
)


# --------------------------------------------------------------------------
# 請求
# --------------------------------------------------------------------------
class SurgeryInfo(BaseModel):
    procedure: Optional[str] = Field(None, description="預定術式名稱")
    scheduled_date: Optional[date] = Field(None, description="預定手術日期（YYYY-MM-DD），用於計算年齡與資料時效")
    high_risk_surgery: Optional[bool] = Field(
        None, description="RCRI 高風險手術：腹腔內、胸腔內或鼠蹊上血管手術；未提供視為未知，不當作否"
    )
    emergency: bool = Field(False, description="是否為緊急手術（ASA 加註 E）")
    anesthesia_type: Literal["general", "regional", "neuraxial", "sedation", "unknown"] = "unknown"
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
    write_back: bool = Field(False, description="是否將結果以 preliminary 狀態寫回 FHIR（伺服器需設定 ALLOW_WRITE_BACK=true）")


# --------------------------------------------------------------------------
# 病人快照（由 FHIR 資源萃取）
# --------------------------------------------------------------------------
class Measurement(BaseModel):
    value: float
    unit: str
    effective: Optional[date] = None
    days_old: Optional[int] = None
    source: Optional[str] = Field(None, description="FHIR 參照，例如 Observation/123")


class DataGap(BaseModel):
    """沒有讀到、讀不完整或看不懂的資料。一律呈現給使用者，不得靜默略過。"""

    resource: str = Field(..., description="受影響的 FHIR 資源類型")
    severity: Literal["high", "moderate"] = "moderate"
    unavailable: bool = Field(False, description="True 代表整個資源讀不到或不完整")
    message: str


class ConditionItem(BaseModel):
    text: str
    categories: list[str] = []
    possible_categories: list[str] = Field([], description="疑似、待排除或未確診，不計為確定診斷")
    unconfirmed: bool = Field(False, description="verificationStatus 或文字顯示尚未確診")
    clinical_status: Optional[str] = None
    active: bool = Field(True, description="False 代表已 resolved / inactive / remission，只保留病史類分類")
    onset: Optional[date] = Field(None, description="發生日期（最早可能）；不以登錄日期代替")
    onset_latest: Optional[date] = Field(None, description="日期只到年或月時的最晚可能日期")
    recorded: Optional[date] = Field(None, description="登錄日期，不等於發生日期")
    source: Optional[str] = None


class MedicationItem(BaseModel):
    name: str
    categories: list[str] = Field([], description="空白代表系統不認得或未涵蓋，沒有檢查是否需停藥")
    topical: bool = Field(False, description="外用、眼用、吸入等局部給藥")
    status: Optional[str] = None
    source: Optional[str] = None
    sources: list[str] = Field([], description="同一藥名的所有來源紀錄（已合併重複）")


class AllergyItem(BaseModel):
    substance: str
    criticality: Optional[str] = None
    reactions: list[str] = []
    anesthesia_relevant: bool = False
    severe: bool = Field(False, description="高危險、嚴重反應或過敏性休克")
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
    unconfirmed_conditions: list[str] = Field([], description="疑似或未確診的診斷")
    other_findings: list[str] = Field([], description="未分類的 finding、否定敘述等非疾病紀錄")
    medications: list[MedicationItem] = []
    allergies: list[AllergyItem] = []
    allergy_status: Literal["recorded", "none_known", "no_record"] = Field(
        "no_record", description="no_record 代表 FHIR 沒有過敏紀錄，不等於無過敏"
    )
    data_gaps: list[DataGap] = []
    measurements: dict[str, Measurement] = {}
    smoking_status: Literal["current", "former", "never", "unknown"] = "unknown"

    def has(self, category: str) -> bool:
        return any(category in c.categories for c in self.conditions)

    def meds_in(self, category: str) -> list[MedicationItem]:
        return [m for m in self.medications if category in m.categories]

    def maybe(self, category: str) -> bool:
        return any(category in c.possible_categories for c in self.conditions)

    def unavailable(self, *resources: str) -> bool:
        return any(g.unavailable and g.resource in resources for g in self.data_gaps)

    @property
    def unrecognized_medications(self) -> list[str]:
        return [m.name for m in self.medications if not m.categories and not m.topical]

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
    suggested_class: Optional[int] = Field(None, ge=1, le=6, description="紀錄支持的最低等級，實際可能更高；None 代表資料不足以判定")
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


class Provenance(BaseModel):
    """每份評估的來源與版本，供追溯與稽核。"""

    assessment_id: str
    generated_at: datetime
    rules_version: str = RULES_VERSION
    method: str = "規則式程式（非生成式 AI）"


class NarrativeResult(BaseModel):
    """生成式 AI 敘述。未通過自動檢查時不提供內容。"""

    status: Literal["generated", "withheld", "unavailable", "disabled"]
    text: Optional[str] = None
    label: str = "生成式 AI 產生的草稿，可能有錯誤或虛構內容，須由醫事人員對照原始資料確認後才能使用"
    model: Optional[str] = Field(None, description="模型名稱與版本")
    deployment: Optional[str] = Field(None, description="部署型態，例如院內自架或雲端")
    generated_at: Optional[datetime] = None
    reasons: list[str] = Field([], description="停用、無法使用或攔下的原因")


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
    narrative: Optional[NarrativeResult] = None
    write_back: Optional[WriteBackResult] = None
    provenance: Optional[Provenance] = None
    disclaimer: str = DISCLAIMER
