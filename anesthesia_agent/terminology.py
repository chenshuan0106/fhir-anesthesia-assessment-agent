"""
麻醉評估使用的臨床代碼集（LOINC / SNOMED CT / ICD-10 / ATC）。

比對策略：
1. ICD-10（含 ICD-10-CM）以「去掉小數點後的前綴」比對。
2. SNOMED CT 以代碼精確比對。
3. 若代碼無法命中，再以 display / text 的關鍵字（中英文）比對。

注意：代碼集為常見子集，上線前請依院內術語伺服器 / TW Core IG 檢核與擴充。
"""
from __future__ import annotations

from dataclasses import dataclass, field

SNOMED = "http://snomed.info/sct"
LOINC = "http://loinc.org"
UCUM = "http://unitsofmeasure.org"


@dataclass(frozen=True)
class CodeSet:
    icd10_prefixes: tuple[str, ...] = ()
    snomed: frozenset[str] = field(default_factory=frozenset)
    atc_prefixes: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    # 文字含有這些字時不以關鍵字判定命中（例如 prediabetes 不算 diabetes）
    exclude_keywords: tuple[str, ...] = ()


# --------------------------------------------------------------------------
# 疾病 / 病史分類
# --------------------------------------------------------------------------
CONDITION_CATEGORIES: dict[str, CodeSet] = {
    "hypertension": CodeSet(
        icd10_prefixes=("I10", "I11", "I12", "I13", "I15", "I16"),
        snomed=frozenset({"38341003", "59621000"}),
        keywords=("hypertension", "hypertensive", "高血壓"),
        exclude_keywords=("pulmonary", "ocular", "intracranial", "portal", "肺高壓", "肺動脈"),
    ),
    "diabetes": CodeSet(
        icd10_prefixes=("E08", "E09", "E10", "E11", "E13"),
        snomed=frozenset({
            "73211009", "44054006", "46635009",
            "127013003",        # diabetic renal disease
            "90781000119102",   # microalbuminuria due to type 2 DM
            "157141000119108",  # proteinuria due to type 2 DM
            "368581000119106",  # neuropathy due to type 2 DM
            "422034002",        # retinopathy due to type 2 DM
        }),
        keywords=("diabetes", "diabetic", "糖尿病"),
        exclude_keywords=("prediabet", "pre-diabet", "糖尿病前期"),
    ),
    "ischemic_heart_disease": CodeSet(
        icd10_prefixes=("I20", "I21", "I22", "I23", "I24", "I25"),
        snomed=frozenset({"414545008", "53741008", "22298006", "194828000"}),
        keywords=("coronary", "myocardial infarction", "angina", "冠狀動脈", "心肌梗塞", "心絞痛"),
    ),
    "myocardial_infarction": CodeSet(
        icd10_prefixes=("I21", "I22"),
        snomed=frozenset({"22298006"}),
        keywords=("myocardial infarction", "心肌梗塞"),
    ),
    "heart_failure": CodeSet(
        icd10_prefixes=("I50", "I110", "I130", "I132"),
        snomed=frozenset({"84114007", "42343007"}),
        keywords=("heart failure", "心衰竭", "心臟衰竭"),
    ),
    "cerebrovascular_disease": CodeSet(
        icd10_prefixes=("I60", "I61", "I62", "I63", "I64", "I69", "G45", "G46"),
        snomed=frozenset({"230690007", "266257000", "422504002"}),
        keywords=("stroke", "transient ischemic", "cerebral infarction", "中風", "腦梗塞", "短暫性腦缺血"),
    ),
    "chronic_kidney_disease": CodeSet(
        # 慢性腎病、腎絲球疾病與糖尿病/高血壓腎病變
        icd10_prefixes=("N00", "N01", "N02", "N03", "N04", "N05", "N06", "N07", "N08",
                        "N18", "N19", "E102", "E112", "E132", "I12", "I13"),
        snomed=frozenset({
            "709044004", "46177005", "90708001",
            "431855005", "431856006", "433144002", "431857002", "433146000",  # CKD stage 1-5
            "127013003",  # diabetic renal disease
            "77182004",   # membranous glomerulonephritis
            "90781000119102", "157141000119108",
        }),
        keywords=("chronic kidney", "kidney disease", "renal disease", "renal failure", "nephropathy",
                  "glomerulonephritis", "nephrotic", "nephritis", "慢性腎", "腎病", "腎絲球", "腎炎", "腎衰竭"),
    ),
    "dialysis": CodeSet(
        icd10_prefixes=("N186", "Z992", "Z49"),
        snomed=frozenset({"46177005"}),
        keywords=("dialysis", "end stage renal", "洗腎", "透析", "末期腎"),
    ),
    "obstructive_sleep_apnea": CodeSet(
        icd10_prefixes=("G4733",),
        snomed=frozenset({"78275009"}),
        keywords=("sleep apnea", "sleep apnoea", "睡眠呼吸中止"),
    ),
    "copd": CodeSet(
        icd10_prefixes=("J43", "J44"),
        snomed=frozenset({"13645005"}),
        keywords=("copd", "chronic obstructive", "慢性阻塞性肺"),
    ),
    "asthma": CodeSet(
        icd10_prefixes=("J45",),
        snomed=frozenset({"195967001"}),
        keywords=("asthma", "氣喘"),
    ),
    "atrial_fibrillation": CodeSet(
        icd10_prefixes=("I48",),
        snomed=frozenset({"49436004"}),
        keywords=("atrial fibrillation", "心房顫動"),
    ),
    "valvular_heart_disease": CodeSet(
        icd10_prefixes=("I05", "I06", "I07", "I08", "I34", "I35", "I36", "I37"),
        snomed=frozenset({"368009", "60573004"}),
        keywords=("aortic stenosis", "mitral stenosis", "valve disease", "valvular", "瓣膜"),
    ),
    "pulmonary_hypertension": CodeSet(
        icd10_prefixes=("I27",),
        snomed=frozenset({"70995007"}),
        keywords=("pulmonary hypertension", "肺高壓", "肺動脈高壓"),
    ),
    "cirrhosis": CodeSet(
        icd10_prefixes=("K703", "K74"),
        snomed=frozenset({"19943007"}),
        keywords=("cirrhosis", "肝硬化"),
    ),
    "pacemaker": CodeSet(
        icd10_prefixes=("Z950",),
        keywords=("pacemaker", "心律調節器", "節律器"),
    ),
    "obesity": CodeSet(
        icd10_prefixes=("E66",),
        snomed=frozenset({"414916001"}),
        keywords=("obesity", "肥胖"),
    ),
    "pregnancy": CodeSet(
        icd10_prefixes=("Z33", "O"),
        snomed=frozenset({"77386006"}),
        keywords=("pregnan", "懷孕", "妊娠"),
    ),
    "malignant_hyperthermia": CodeSet(
        icd10_prefixes=("T883",),
        snomed=frozenset({"405501007"}),
        keywords=("malignant hyperthermia", "惡性高熱"),
    ),
    "difficult_airway": CodeSet(
        icd10_prefixes=("T884",),
        keywords=("difficult intubation", "difficult airway", "插管困難", "困難氣道"),
    ),
    "ponv_history": CodeSet(
        keywords=("postoperative nausea", "ponv", "術後噁心"),
    ),
    "motion_sickness": CodeSet(
        icd10_prefixes=("T753",),
        snomed=frozenset({"37031009"}),
        keywords=("motion sickness", "暈車", "暈船", "暈動"),
    ),
}

CONDITION_LABELS_ZH: dict[str, str] = {
    "hypertension": "高血壓",
    "diabetes": "糖尿病",
    "ischemic_heart_disease": "缺血性心臟病",
    "myocardial_infarction": "心肌梗塞病史",
    "heart_failure": "心衰竭",
    "cerebrovascular_disease": "腦血管疾病（中風/TIA）",
    "chronic_kidney_disease": "腎臟疾病（慢性腎病/腎病變）",
    "dialysis": "末期腎病/透析",
    "obstructive_sleep_apnea": "阻塞型睡眠呼吸中止",
    "copd": "慢性阻塞性肺病",
    "asthma": "氣喘",
    "atrial_fibrillation": "心房顫動",
    "valvular_heart_disease": "瓣膜性心臟病",
    "pulmonary_hypertension": "肺高壓",
    "cirrhosis": "肝硬化",
    "pacemaker": "心律調節器",
    "obesity": "肥胖",
    "pregnancy": "懷孕",
    "malignant_hyperthermia": "惡性高熱病史",
    "difficult_airway": "困難氣道/插管困難病史",
    "ponv_history": "術後噁心嘔吐病史",
    "motion_sickness": "暈動症",
}


# --------------------------------------------------------------------------
# 藥物分類（ATC + 學名關鍵字）
# --------------------------------------------------------------------------
MEDICATION_CATEGORIES: dict[str, CodeSet] = {
    "vitamin_k_antagonist": CodeSet(
        atc_prefixes=("B01AA",), keywords=("warfarin", "coumadin", "acenocoumarol")
    ),
    "doac": CodeSet(
        atc_prefixes=("B01AE07", "B01AF"),
        keywords=("apixaban", "rivaroxaban", "edoxaban", "dabigatran", "eliquis", "xarelto", "lixiana", "pradaxa"),
    ),
    "heparin": CodeSet(
        atc_prefixes=("B01AB",), keywords=("heparin", "enoxaparin", "dalteparin", "fondaparinux", "clexane")
    ),
    "antiplatelet": CodeSet(
        atc_prefixes=("B01AC",),
        keywords=("aspirin", "clopidogrel", "ticagrelor", "prasugrel", "cilostazol", "plavix", "brilinta", "efient"),
    ),
    "insulin": CodeSet(atc_prefixes=("A10A",), keywords=("insulin",)),
    "sglt2_inhibitor": CodeSet(
        atc_prefixes=("A10BK",),
        keywords=("dapagliflozin", "empagliflozin", "canagliflozin", "ertugliflozin"),
    ),
    "glp1_agonist": CodeSet(
        atc_prefixes=("A10BJ",),
        keywords=("semaglutide", "liraglutide", "dulaglutide", "exenatide", "tirzepatide", "ozempic", "wegovy", "mounjaro", "trulicity"),
    ),
    "oral_hypoglycemic": CodeSet(
        atc_prefixes=("A10B",),
        keywords=("metformin", "glimepiride", "gliclazide", "glipizide", "sitagliptin", "linagliptin", "pioglitazone"),
    ),
    "ace_inhibitor_arb": CodeSet(
        atc_prefixes=("C09",),
        keywords=(
            "captopril", "enalapril", "lisinopril", "ramipril", "perindopril", "fosinopril", "imidapril",
            "losartan", "valsartan", "irbesartan", "candesartan", "telmisartan", "olmesartan", "azilsartan",
            "sacubitril",
        ),
    ),
    "beta_blocker": CodeSet(
        atc_prefixes=("C07",),
        keywords=("olol", "carvedilol", "labetalol"),
    ),
    "diuretic": CodeSet(
        atc_prefixes=("C03",),
        keywords=("furosemide", "hydrochlorothiazide", "spironolactone", "indapamide", "torsemide"),
    ),
    "statin": CodeSet(
        atc_prefixes=("C10AA",),
        keywords=("atorvastatin", "rosuvastatin", "simvastatin", "pravastatin", "pitavastatin", "fluvastatin"),
    ),
    "maoi": CodeSet(
        atc_prefixes=("N06AF", "N06AG"), keywords=("phenelzine", "tranylcypromine", "moclobemide", "selegiline")
    ),
    "systemic_corticosteroid": CodeSet(
        atc_prefixes=("H02AB",),
        keywords=("prednisolone", "prednisone", "methylprednisolone", "hydrocortisone", "dexamethasone"),
    ),
}

# 即使已 resolved / inactive 仍具臨床意義的「病史」類別；其餘類別只計入 active 的診斷
HISTORY_CATEGORIES = frozenset({
    "ischemic_heart_disease",
    "myocardial_infarction",
    "heart_failure",
    "cerebrovascular_disease",
    "malignant_hyperthermia",
    "difficult_airway",
    "ponv_history",
    "motion_sickness",
    "pacemaker",
})

# SNOMED 語意標籤：這些多為社會/行政性紀錄，未分類時不需提醒人工確認
NON_CLINICAL_SEMANTIC_TAGS = ("(situation)", "(finding)", "(person)", "(social concept)", "(regime/therapy)", "(procedure)")

# 較具體的類別優先（例如 SGLT2 / GLP-1 應先於一般口服降血糖藥）
MEDICATION_CATEGORY_PRIORITY = [
    "vitamin_k_antagonist",
    "doac",
    "heparin",
    "antiplatelet",
    "insulin",
    "sglt2_inhibitor",
    "glp1_agonist",
    "oral_hypoglycemic",
    "ace_inhibitor_arb",
    "beta_blocker",
    "diuretic",
    "statin",
    "maoi",
    "systemic_corticosteroid",
]


# --------------------------------------------------------------------------
# 生命徵象 / 檢驗（LOINC）
# --------------------------------------------------------------------------
OBSERVATION_CODES: dict[str, tuple[str, ...]] = {
    # vitals
    "height": ("8302-2",),
    "weight": ("29463-7", "3141-9"),
    "bmi": ("39156-5",),
    "systolic_bp": ("8480-6",),
    "diastolic_bp": ("8462-4",),
    "heart_rate": ("8867-4",),
    "spo2": ("59408-5", "2708-6"),
    "respiratory_rate": ("9279-1",),
    "temperature": ("8310-5",),
    # labs
    "hemoglobin": ("718-7",),
    "platelets": ("777-3", "26515-7"),
    "inr": ("6301-6", "34714-6"),
    "aptt": ("3173-2", "14979-9"),
    "potassium": ("2823-3", "6298-4"),
    "sodium": ("2951-2", "2947-0"),
    "creatinine": ("2160-0", "38483-4"),
    "egfr": ("33914-3", "62238-1", "98979-8", "48642-3", "48643-1"),
    "glucose": ("2345-7", "2339-0"),
    "hba1c": ("4548-4", "17856-6"),
    "lvef": ("10230-1", "18043-0"),
    # social history
    "smoking_status": ("72166-2",),
}

BP_PANEL_CODES = ("85354-9", "55284-4")

VITAL_KEYS = {"height", "weight", "bmi", "systolic_bp", "diastolic_bp", "heart_rate", "spo2", "respiratory_rate", "temperature"}

SMOKING_CURRENT = frozenset({"449868002", "428041000124106", "77176002", "428071000124103", "428061000124105"})
SMOKING_FORMER = frozenset({"8517006"})
SMOKING_NEVER = frozenset({"266919005"})

# ASA 身體狀態分級（SNOMED CT finding），寫回 FHIR 時使用
ASA_SNOMED = {
    1: ("413495001", "ASA physical status class 1"),
    2: ("413496000", "ASA physical status class 2"),
    3: ("413497009", "ASA physical status class 3"),
    4: ("413498004", "ASA physical status class 4"),
    5: ("413499007", "ASA physical status class 5"),
    6: ("413500003", "ASA physical status class 6"),
}

# 麻醉相關、需特別注意的過敏原關鍵字
ANESTHESIA_RELEVANT_ALLERGENS = (
    "latex", "乳膠",
    "rocuronium", "vecuronium", "succinylcholine", "suxamethonium", "cisatracurium", "atracurium",
    "propofol", "etomidate", "ketamine", "midazolam",
    "morphine", "fentanyl", "pethidine", "meperidine", "opioid",
    "lidocaine", "bupivacaine", "ropivacaine", "local anesthetic", "局部麻醉",
    "penicillin", "cefazolin", "cephalosporin", "盤尼西林",
    "chlorhexidine", "iodine", "povidone", "優碘",
    "sugammadex", "neostigmine",
)


# 所有分類共通：家族史不是病人本身的疾病
GLOBAL_EXCLUDE_KEYWORDS = ("family history", "家族史")


def _norm_icd(code: str) -> str:
    return code.replace(".", "").upper().strip()


def match_categories(
    codings: list[dict],
    text: str,
    categories: dict[str, CodeSet],
) -> set[str]:
    """回傳一組 coding + 文字所命中的所有分類。"""
    hits: set[str] = set()
    lowered = (text or "").lower()
    displays = " ".join((c.get("display") or "").lower() for c in codings)
    haystack = f"{lowered} {displays}"

    for name, cs in categories.items():
        matched = False
        for c in codings:
            system = (c.get("system") or "").lower()
            code = c.get("code") or ""
            if not code:
                continue
            if cs.snomed and system == SNOMED and code in cs.snomed:
                matched = True
            elif cs.icd10_prefixes and "icd" in system and _norm_icd(code).startswith(cs.icd10_prefixes):
                matched = True
            elif cs.atc_prefixes and "atc" in system and code.upper().startswith(cs.atc_prefixes):
                matched = True
            if matched:
                break
        if not matched and cs.keywords:
            matched = any(k in haystack for k in cs.keywords) and not any(
                x in haystack for x in (*cs.exclude_keywords, *GLOBAL_EXCLUDE_KEYWORDS)
            )
        if matched:
            hits.add(name)
    return hits
