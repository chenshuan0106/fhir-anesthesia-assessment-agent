"""
麻醉評估使用的臨床代碼集（LOINC / SNOMED CT / ICD-10 / ATC）。

比對策略：
1. ICD-10（含 ICD-10-CM）以「去掉小數點後的前綴」比對。
2. SNOMED CT 以代碼精確比對。
3. 若代碼無法命中，再以 display / text 的關鍵字（中英文）比對；
   診斷文字會先判斷否定（no history of、否認）與未確診（rule out、疑似）語意。

安全原則：沒有認出來的診斷與藥物，一律由上層明確列出，不得靜默略過。

注意：代碼集為常見子集，上線前請依院內術語伺服器 / TW Core IG 檢核與擴充。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

SNOMED = "http://snomed.info/sct"
LOINC = "http://loinc.org"
UCUM = "http://unitsofmeasure.org"


@dataclass(frozen=True)
class CodeSet:
    icd10_prefixes: tuple[str, ...] = ()
    snomed: frozenset[str] = field(default_factory=frozenset)
    atc_prefixes: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()
    # 比對前先從文字移除的相似詞（例如 diabetes insipidus 不是糖尿病）
    exclude_phrases: tuple[str, ...] = ()


# --------------------------------------------------------------------------
# 疾病 / 病史分類
# --------------------------------------------------------------------------
CONDITION_CATEGORIES: dict[str, CodeSet] = {
    "hypertension": CodeSet(
        icd10_prefixes=("I10", "I11", "I12", "I13", "I15", "I16"),
        snomed=frozenset({"38341003", "59621000"}),
        keywords=("hypertension", "hypertensive", "htn", "高血壓"),
        exclude_phrases=(
            "pulmonary arterial hypertension", "pulmonary artery hypertension", "pulmonary hypertension",
            "pulmonary venous hypertension", "ocular hypertension", "intracranial hypertension",
            "portal hypertension", "portal hypertensive", "white coat hypertension",
        ),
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
        keywords=("diabetes", "diabetic", "t1dm", "t2dm", "dm", "糖尿病"),
        exclude_phrases=(
            "diabetes insipidus", "pre-diabetes", "pre-diabetic", "pre diabetes", "non-diabetic",
            "糖尿病前期", "非糖尿病",
        ),
    ),
    "ischemic_heart_disease": CodeSet(
        icd10_prefixes=("I20", "I21", "I22", "I23", "I24", "I25", "Z951", "Z955"),  # Z95.1 CABG、Z95.5 支架
        snomed=frozenset({"414545008", "53741008", "22298006", "194828000"}),
        keywords=(
            "coronary", "myocardial infarction", "myocardial ischemia", "ischemic heart", "angina",
            "stemi", "nstemi", "cad", "cabg", "冠狀動脈", "冠心病", "冠心症", "心肌梗塞", "心肌梗死", "心肌缺氧", "心絞痛", "狹心症",
        ),
        exclude_phrases=("ludwig's angina", "ludwig’s angina", "ludwig angina", "vincent's angina", "vincent angina"),
    ),
    "myocardial_infarction": CodeSet(
        icd10_prefixes=("I21", "I22"),
        snomed=frozenset({"22298006"}),
        keywords=("myocardial infarction", "stemi", "nstemi", "心肌梗塞", "心肌梗死"),
    ),
    "heart_failure": CodeSet(
        icd10_prefixes=("I50", "I110", "I130", "I132"),
        snomed=frozenset({"84114007", "42343007"}),
        keywords=("heart failure", "chf", "hfref", "hfpef", "心衰竭", "心臟衰竭", "鬱血性心"),
    ),
    "cerebrovascular_disease": CodeSet(
        icd10_prefixes=("I60", "I61", "I62", "I63", "I64", "I69", "G45", "G46", "Z8673"),
        snomed=frozenset({"230690007", "266257000", "422504002"}),
        keywords=(
            "stroke", "transient ischemic", "transient ischaemic", "tia", "cva", "cerebral infarct",
            "cerebrovascular", "intracerebral hemorrhage", "subarachnoid hemorrhage",
            "中風", "腦梗塞", "腦出血", "短暫性腦缺血",
        ),
        exclude_phrases=("heat stroke", "heatstroke", "stroke volume"),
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
                  "glomerulonephritis", "nephrotic", "nephritis", "ckd", "慢性腎", "腎病", "腎絲球", "腎炎", "腎衰竭"),
    ),
    "dialysis": CodeSet(
        icd10_prefixes=("N186", "Z992", "Z49"),
        snomed=frozenset({"46177005"}),
        keywords=("dialysis", "hemodialysis", "haemodialysis", "on hd", "end stage renal", "end-stage renal", "esrd", "洗腎", "透析", "末期腎"),
    ),
    "obstructive_sleep_apnea": CodeSet(
        icd10_prefixes=("G4733",),
        snomed=frozenset({"78275009"}),
        keywords=("sleep apnea", "sleep apnoea", "osa", "睡眠呼吸中止"),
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
        icd10_prefixes=("I05", "I06", "I07", "I08", "I34", "I35", "I36", "I37", "Z952", "Z953", "Z954"),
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
        keywords=("pregnan", "preeclampsia", "pre-eclampsia", "eclampsia", "gestational", "gdm", "懷孕", "妊娠", "子癲"),
    ),
    # 含家族史：有家族史者麻醉用藥同樣需要避開誘發藥物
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

# 麻醉高影響、原本未涵蓋的重大診斷
CONDITION_CATEGORIES.update({
    "sepsis_shock": CodeSet(
        icd10_prefixes=("A40", "A41", "R652", "R57", "T811"),
        snomed=frozenset({"91302008", "76571007", "27942005"}),
        keywords=("sepsis", "septic", "septicemia", "shock", "敗血", "休克"),
        exclude_phrases=("electric shock", "shock wave", "shockwave", "culture shock", "震波"),
    ),
    "acute_respiratory_failure": CodeSet(
        icd10_prefixes=("J80", "J960", "J962"),
        snomed=frozenset({"67782005", "409622000", "65710008"}),
        keywords=("acute respiratory distress", "acute respiratory failure", "ards", "急性呼吸窘迫", "急性呼吸衰竭"),
    ),
    "dic": CodeSet(
        icd10_prefixes=("D65",),
        snomed=frozenset({"67406007"}),
        keywords=("disseminated intravascular coagulation", "瀰漫性血管內凝血", "散播性血管內凝血"),
    ),
    "bleeding_disorder": CodeSet(
        icd10_prefixes=("D66", "D67", "D680", "D681", "D682"),
        keywords=("hemophilia", "haemophilia", "von willebrand", "血友病", "類血友病"),
    ),
    "venous_thromboembolism": CodeSet(
        icd10_prefixes=("I26", "I82"),
        snomed=frozenset({"59282003", "128053003"}),
        keywords=("pulmonary embol", "deep vein thrombosis", "deep venous thrombosis", "dvt", "肺栓塞", "深部靜脈栓塞", "深層靜脈栓塞"),
    ),
    "aortic_disease": CodeSet(
        icd10_prefixes=("I71",),
        keywords=("aortic aneurysm", "aortic dissection", "主動脈瘤", "主動脈剝離"),
    ),
    "myasthenia_gravis": CodeSet(
        icd10_prefixes=("G700",),
        snomed=frozenset({"91637004"}),
        keywords=("myasthenia gravis", "重症肌無力"),
    ),
    "muscular_dystrophy": CodeSet(
        icd10_prefixes=("G710", "G711", "G712"),
        snomed=frozenset({"73297009", "76670001"}),
        keywords=("muscular dystrophy", "myotonic dystrophy", "myotonia", "myopathy", "肌肉失養", "肌肉萎縮症", "肌強直"),
        exclude_phrases=("cardiomyopathy",),
    ),
    "epilepsy": CodeSet(
        icd10_prefixes=("G40", "G41"),
        snomed=frozenset({"84757009"}),
        keywords=("epilepsy", "status epilepticus", "癲癇"),
    ),
    "adrenal_disease": CodeSet(
        icd10_prefixes=("E271", "E272", "E273", "E274"),
        keywords=("pheochromocytoma", "adrenal insufficiency", "addison", "嗜鉻細胞瘤", "腎上腺功能不全", "腎上腺機能不全"),
    ),
})

# 本系統的規則不足以替這些診斷決定 ASA 分級，只能回報「至少」等級
ASA_JUDGEMENT_CATEGORIES = frozenset({
    "bleeding_disorder", "venous_thromboembolism", "aortic_disease",
    "myasthenia_gravis", "muscular_dystrophy", "epilepsy", "adrenal_disease",
})
# 未確診也要當成存在來提醒（漏掉的代價遠高於誤報）
ALWAYS_WARN_CATEGORIES = frozenset({"malignant_hyperthermia", "difficult_airway"})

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
    "malignant_hyperthermia": "惡性高熱病史或家族史",
    "difficult_airway": "困難氣道/插管困難病史",
    "ponv_history": "術後噁心嘔吐病史",
    "motion_sickness": "暈動症",
    "sepsis_shock": "敗血症/休克",
    "acute_respiratory_failure": "急性呼吸衰竭/ARDS",
    "dic": "瀰漫性血管內凝血",
    "bleeding_disorder": "先天性出血疾病",
    "venous_thromboembolism": "靜脈血栓栓塞",
    "aortic_disease": "主動脈瘤/剝離",
    "myasthenia_gravis": "重症肌無力",
    "muscular_dystrophy": "肌肉病變/肌肉失養症",
    "epilepsy": "癲癇",
    "adrenal_disease": "腎上腺疾病",
}


# --------------------------------------------------------------------------
# 藥物分類（ATC + 學名關鍵字）
# --------------------------------------------------------------------------
MEDICATION_CATEGORIES: dict[str, CodeSet] = {
    # 台灣商品名為常見子集，須由藥師核對；沒列到的藥會被標示為「未辨識」，不會靜默略過。
    "vitamin_k_antagonist": CodeSet(
        atc_prefixes=("B01AA",),
        keywords=("warfarin", "coumadin", "acenocoumarol", "cofarin", "orfarin", "可邁丁", "歐服寧", "華法林"),
    ),
    "doac": CodeSet(
        atc_prefixes=("B01AE07", "B01AF"),
        keywords=("apixaban", "rivaroxaban", "edoxaban", "dabigatran", "eliquis", "xarelto", "lixiana", "pradaxa",
                  "艾必克凝", "拜瑞妥", "里先安", "普栓達"),
    ),
    "heparin": CodeSet(
        atc_prefixes=("B01AB",),
        keywords=("heparin", "enoxaparin", "dalteparin", "nadroparin", "tinzaparin", "clexane", "innohep", "fraxiparine", "克立生", "肝素"),
    ),
    # 半衰期與 LMWH 不同，不能套用 LMWH 的停藥時間
    "fondaparinux": CodeSet(atc_prefixes=("B01AX05",), keywords=("fondaparinux", "arixtra")),
    "antiplatelet": CodeSet(
        atc_prefixes=("B01AC", "N02BA01", "N02BA51"),
        keywords=("aspirin", "acetylsalicylic", "clopidogrel", "ticagrelor", "prasugrel", "cilostazol", "ticlopidine",
                  "dipyridamole", "plavix", "brilinta", "efient", "pletaal", "bokey", "tapal", "persantin", "aggrenox", "ticlid", "licodin",
                  "阿斯匹", "阿司匹", "保栓通", "百無凝", "抑凝安", "普達錠", "伯基"),
    ),
    "insulin": CodeSet(
        atc_prefixes=("A10A",),
        keywords=("insulin", "lantus", "toujeo", "basaglar", "levemir", "tresiba", "novorapid", "novomix", "humalog",
                  "apidra", "ryzodeg", "fiasp", "soliqua", "xultophy", "humulin", "insulatard", "actrapid",
                  "胰島素", "蘭德仕", "糖德仕", "瑞和密爾", "諾胰保", "諾和瑞", "諾和密斯", "優泌樂"),
    ),
    "sglt2_inhibitor": CodeSet(
        # A10BD 為複方：以下代碼含 SGLT2 抑制劑
        atc_prefixes=("A10BK", "A10BD15", "A10BD16", "A10BD19", "A10BD20", "A10BD21", "A10BD23", "A10BD24", "A10BD25", "A10BD27"),
        keywords=("gliflozin", "forxiga", "farxiga", "jardiance", "canaglu", "invokana", "steglatro", "xigduo",
                  "glyxambi", "qtern", "synjardy", "福適佳", "恩排糖", "可拿糖", "穩適妥", "釋多糖", "糖順平", "恩美糖"),
    ),
    "glp1_agonist": CodeSet(
        atc_prefixes=("A10BJ", "A10BX16", "A10AE54", "A10AE56"),
        keywords=("semaglutide", "liraglutide", "dulaglutide", "exenatide", "lixisenatide", "tirzepatide", "ozempic",
                  "rybelsus", "wegovy", "mounjaro", "trulicity", "victoza", "saxenda", "soliqua", "xultophy",
                  "胰妥讚", "瑞倍適", "週纖達", "猛健樂", "易週糖", "胰妥善", "善纖達"),
    ),
    "oral_hypoglycemic": CodeSet(
        atc_prefixes=("A10B",),
        keywords=("metformin", "glimepiride", "gliclazide", "glipizide", "glibenclamide", "gliptin", "pioglitazone",
                  "acarbose", "repaglinide", "glucophage", "januvia", "janumet", "trajenta", "amaryl", "galvus",
                  "庫魯化", "佳糖維", "捷糖穩", "瑪爾胰"),
    ),
    "ace_inhibitor_arb": CodeSet(
        atc_prefixes=("C09",),
        keywords=(
            "captopril", "enalapril", "lisinopril", "ramipril", "perindopril", "fosinopril", "imidapril", "benazepril",
            "quinapril", "trandolapril", "tritace", "zestril", "renitec", "心達舒",
            "losartan", "valsartan", "irbesartan", "candesartan", "telmisartan", "olmesartan", "azilsartan",
            "sacubitril", "diovan", "cozaar", "hyzaar", "micardis", "olmetec", "aprovel", "blopress", "exforge",
            "twynsta", "sevikar", "entresto", "得安穩", "可悅您", "好悅您", "必康平", "雅脈", "安普諾維", "博脈舒",
            "易安穩", "舒脈康", "健安心",
        ),
    ),
    "beta_blocker": CodeSet(
        atc_prefixes=("C07",),
        keywords=("olol", "carvedilol", "labetalol", "concor", "dilatrend", "betaloc", "inderal", "nebilet", "tenormin",
                  "康肯", "達利全", "舒壓寧", "恩特來", "耐比洛"),
    ),
    "diuretic": CodeSet(
        atc_prefixes=("C03",),
        keywords=("furosemide", "hydrochlorothiazide", "spironolactone", "indapamide", "torsemide", "bumetanide",
                  "chlorthalidone", "lasix", "aldactone", "natrilix"),
    ),
    "statin": CodeSet(
        atc_prefixes=("C10AA",),
        keywords=("atorvastatin", "rosuvastatin", "simvastatin", "pravastatin", "pitavastatin", "fluvastatin",
                  "lipitor", "crestor", "livalo", "立普妥", "冠脂妥"),
    ),
    "maoi": CodeSet(
        atc_prefixes=("N06AF", "N06AG", "N04BD"),
        keywords=("phenelzine", "tranylcypromine", "moclobemide", "selegiline", "rasagiline", "azilect"),
    ),
    "systemic_corticosteroid": CodeSet(
        atc_prefixes=("H02AB",),
        keywords=("prednisolone", "prednisone", "methylprednisolone", "hydrocortisone", "dexamethasone", "cortisone",
                  "compesolon", "medrol", "康速龍", "類固醇"),
    ),
}

# 外用、眼用、吸入等局部給藥：不套用全身性藥物的停藥建議，但仍會列出
TOPICAL_PATTERN = re.compile(
    r"eye ?drop|ophthalmic|ear ?drop|\botic\b|nasal|cream|ointment|\bgel\b|lotion|topical|inhal|"
    r"眼藥|點眼|眼用|眼液|耳滴|乳膏|軟膏|凝膠|外用|噴鼻|鼻噴|吸入",
    re.IGNORECASE,
)
TOPICAL_ATC_PREFIXES = ("S01", "S02", "S03", "D0", "D1", "R01A", "R03A", "R03B")

ACEI_PATTERN = re.compile(r"[a-z]+pril\b|tritace|zestril|renitec|心達舒", re.IGNORECASE)
ARB_PATTERN = re.compile(
    r"[a-z]+sartan\b|diovan|cozaar|hyzaar|micardis|olmetec|aprovel|blopress|exforge|twynsta|sevikar|entresto|"
    r"得安穩|可悅您|好悅您|必康平|雅脈|安普諾維|博脈舒|易安穩|舒脈康|健安心",
    re.IGNORECASE,
)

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
    "bleeding_disorder",
    "venous_thromboembolism",
    "myasthenia_gravis",
    "muscular_dystrophy",
    "epilepsy",
})

# SNOMED 語意標籤：非疾病本體的紀錄。不影響 ASA 完整性，但仍列在資料限制中
# 診斷文字顯示急性或嚴重：認得出病名也不能只當成輕症
ACUITY_PATTERN = re.compile(
    r"\b(acute|severe|unstable|crisis|decompensated|uncontrolled|exacerbation|ketoacidosis|hyperosmolar|morbid|arrest|"
    r"malignant hypertension|accelerated hypertension)\b|stage (?:4|5|iv|v)\b|"
    r"急性|嚴重|不穩定|危象|失代償|控制不良|酮酸|惡化|惡性高血壓|末期",
    re.IGNORECASE,
)

NON_CLINICAL_SEMANTIC_TAGS = ("(situation)", "(finding)", "(person)", "(social concept)", "(regime/therapy)", "(procedure)")

# 較具體的類別優先（例如 SGLT2 / GLP-1 應先於一般口服降血糖藥）
MEDICATION_CATEGORY_PRIORITY = [
    "vitamin_k_antagonist",
    "doac",
    "heparin",
    "fondaparinux",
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
SMOKING_NEVER = frozenset({"266919005", "8392000", "160618006"})

NO_KNOWN_ALLERGY_SNOMED = frozenset({"716186003", "409137002"})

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


def _norm_icd(code: str) -> str:
    return code.replace(".", "").upper().strip()


def _code_hit(codings: list[dict], cs: CodeSet) -> bool:
    for c in codings:
        system = (c.get("system") or "").lower()
        code = c.get("code") or ""
        if not code:
            continue
        if cs.snomed and system == SNOMED and code in cs.snomed:
            return True
        if cs.icd10_prefixes and "icd-10" in system and _norm_icd(code).startswith(cs.icd10_prefixes):
            return True
        if cs.atc_prefixes and "atc" in system and code.upper().startswith(cs.atc_prefixes):
            return True
    return False


def match_medication(codings: list[dict], text: str) -> set[str]:
    """藥物分類：代碼優先，其次學名/商品名（子字串比對，涵蓋複方）。"""
    haystack = " ".join([text or "", *((c.get("display") or "") for c in codings)]).lower()
    return {
        name
        for name, cs in MEDICATION_CATEGORIES.items()
        if _code_hit(codings, cs) or any(k in haystack for k in cs.keywords)
    }


def is_topical(codings: list[dict], text: str) -> bool:
    haystack = " ".join([text or "", *((c.get("display") or "") for c in codings)])
    if TOPICAL_PATTERN.search(haystack):
        return True
    return any(
        "atc" in (c.get("system") or "").lower() and (c.get("code") or "").upper().startswith(TOPICAL_ATC_PREFIXES)
        for c in codings
    )


# ---- 診斷文字的語意判斷 ----------------------------------------------------
_FAMILY = r"family history|\bfhx?\b|家族史|家族病史"
_NEG_BEFORE = re.compile(
    rf"\b(no|not|denies|denied|without|never)\b|negative for|absence of|\bnon-|否認|沒有|未發現|無(?!症狀|痛)|{_FAMILY}"
)
_MAYBE_BEFORE = re.compile(
    r"suspect|suspicion|possible|probable|rule out|r/o|query|screening for|at risk|risk of|\?|疑似|懷疑|可能|排除|篩檢|風險"
)
_NEG_AFTER = re.compile(r"\bnegative\b|ruled out|excluded|陰性|已排除")
_MAYBE_AFTER = re.compile(r"suspect|possible|probable|to be confirmed|\brisk\b|screening|\?|待確認|待排除|風險|篩檢|家族史")
_CLAUSE_SPLIT = re.compile(r"[,;。，；()（）\n]|\bbut\b|\bhowever\b|但")
NOT_A_DIAGNOSIS = re.compile(
    rf"^\s*(no\b|denies\b|denied\b|negative\b|否認|沒有|無(?!症狀|痛)|未發現|screening\b|encounter for\b|{_FAMILY})", re.IGNORECASE
)


def _keyword_regex(keyword: str) -> re.Pattern:
    # 英文關鍵字需在字首（避免 herpangina → angina）；4 字以內的縮寫需完整相符（避免 tia → ...tial）
    if not keyword.isascii():
        return re.compile(re.escape(keyword))
    tail = r"(?![a-z0-9])" if len(keyword) <= 5 and " " not in keyword else ""
    return re.compile(rf"(?<![a-z0-9]){re.escape(keyword)}{tail}")


_KEYWORD_RE = {
    name: tuple(_keyword_regex(k) for k in cs.keywords) for name, cs in CONDITION_CATEGORIES.items()
}


def _text_assertion(text: str, name: str, cs: CodeSet) -> Optional[str]:
    """回傳 'present' / 'possible' / 'negated'，沒有提到則為 None。"""
    text = text.lower()
    for phrase in cs.exclude_phrases:
        text = text.replace(phrase, " ")
    found: set[str] = set()
    for clause in _CLAUSE_SPLIT.split(text):
        for rx in _KEYWORD_RE[name]:
            for m in rx.finditer(clause):
                before, after = clause[: m.start()], clause[m.end():]
                if name == "malignant_hyperthermia" and re.search(_FAMILY, before + after):
                    found.add("present")
                elif _MAYBE_BEFORE.search(before) or _MAYBE_AFTER.search(after):
                    found.add("possible")
                elif _NEG_BEFORE.search(before) or _NEG_AFTER.search(after):
                    found.add("negated")
                else:
                    found.add("present")
    return next((a for a in ("present", "possible", "negated") if a in found), None)


def match_condition(codings: list[dict], text: str) -> tuple[set[str], set[str]]:
    """診斷分類，回傳 (確定的分類, 可能的分類)。代碼視為確定；文字依否定/未確診語意判斷。"""
    present: set[str] = set()
    possible: set[str] = set()
    texts = {t for t in [text, *((c.get("display") or "") for c in codings)] if t}
    for name, cs in CONDITION_CATEGORIES.items():
        assertions = {_text_assertion(t, name, cs) for t in texts}
        # 文字明確寫「疑似/排除」時，即使有代碼也只算可能（門診常以疑似診斷申報代碼）
        if "possible" in assertions and "present" not in assertions:
            possible.add(name)
        elif _code_hit(codings, cs) or "present" in assertions:
            present.add(name)
    return present, possible
