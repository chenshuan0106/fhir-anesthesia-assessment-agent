# fhir-anesthesia-assessment-agent

A FHIR-based agent for supporting preoperative anesthesia assessment.

串接 FHIR R4 的麻醉前評估 agent：自動從院內 FHIR 伺服器蒐集病人資料，計算麻醉風險，產生給麻醉科醫師的中文摘要，並可將結果以 `preliminary` 狀態寫回 FHIR。可獨立以 REST API / CLI 使用，也可以作為 **Dify Agent 的自訂工具**，讓 LLM 在對話中呼叫。

> ⚠️ **研究原型，未經臨床驗證，不可用於真實病人照護。** 規則、商品名對照與危急值門檻都沒有經過臨床人員核定，系統可能遺漏或誤判。只能使用合成資料。
>
> 生成式 AI 的使用依衛福部《醫療機構應用生成式人工智慧指引》設計，對照與未完成事項見 [`docs/genai-guideline.md`](docs/genai-guideline.md)。

## 安全原則

- **不靜默遺漏：** 認不得的藥物與診斷、讀不到的資源、單位不明或不合理的檢驗值，一律列出。
- **不把「沒有紀錄」當成「沒有問題」：** 沒有依據時 ASA 顯示「無法判定」，不推論為 ASA I；沒有過敏紀錄會提醒詢問病人。
- **ASA 只給最低等級：** 病歷文字看不出嚴重度，所以一律是「至少 ASA X」。
- **不替病人填答案：** 沒有回答的問卷與手術資訊視為未知。
- **未滿 18 歲不套用成人評分與門檻。**

## 流程

```
            ┌──────────────── FHIR R4 Server ────────────────┐
            │ Patient  Condition  MedicationRequest/Statement │
            │ AllergyIntolerance  Observation (vitals/labs)   │
            └───────────────┬───────────────────▲─────────────┘
                   1. 平行查詢 │                   │ 5.（預設關閉）寫回
                            ▼                   │   Observation(ASA) + RiskAssessment
  2. 萃取 PatientSnapshot（代碼比對、單位換算、取最新值）
                            ▼
  3. 規則式評分：ASA 最低等級 / RCRI / STOP-BANG / Apfel / 氣道 / 警示 / 用藥調整 / 禁食
                            ▼
  4. 中文摘要（固定格式） ＋（選用）經自動檢查的生成式 AI 敘述
```

## 評估內容

| 項目 | 資料來源 | 說明 |
|---|---|---|
| ASA 最低等級 | Condition、BMI、HbA1c、Creatinine、LVEF、吸菸 | 依 ASA 範例規則化近似，只回報「至少」等級；敗血症/休克、近 3 個月 MI/CVA → IV；發生日期不明、未確診或未辨識的診斷另列待確認 |
| RCRI | Condition、胰島素用藥、Creatinine、手術類別 | 風險值採 Duceppe 2017（CCS）：0→3.9%、1→6.0%、2→10.1%、≥3→15% |
| STOP-BANG | 高血壓、BMI、年齡、性別 ＋ 問卷（打鼾/疲倦/呼吸中止/頸圍） | 缺問卷時顯示風險範圍與待補項目數 |
| Apfel PONV | 性別、吸菸狀態、PONV/暈動症病史、術後鴉片類 | 0–4 分 → 10/21/39/61/79% |
| 氣道 | 困難插管病史、Mallampati、BMI、OSA、懷孕 | 困難氣道準備提示 |
| 警示 | 過敏、抗凝/抗血小板、未辨識用藥、血壓、心率、呼吸、體溫、SpO2、Hb、血小板、INR、aPTT、K、Na、腎功能、血糖、LVEF、惡性高熱、神經肌肉疾病、MAOI… | 分 high / moderate / info，附檢驗日期。**門檻為通用參考值，未經臨床核定** |
| 用藥調整 | MedicationRequest / MedicationStatement（ATC 或學名） | Warfarin、DOAC、LMWH、抗血小板、胰島素、SGLT2i、GLP-1 RA、ACEI/ARB、β-blocker 等 |
| 禁食指示 | — | ASA 禁食指引；GLP-1 RA、糖尿病額外提醒 |

代碼集（LOINC、SNOMED CT、ICD-10/ICD-10-CM、ATC ＋ 中英文關鍵字）集中在 [`anesthesia_agent/terminology.py`](anesthesia_agent/terminology.py)，可依院內術語或 TW Core IG 擴充。

## Windows 一鍵啟動

在檔案總管雙擊專案資料夾裡的 **`start.bat`**，會依序：

1. `git pull --ff-only` 更新程式碼（沒有 git 或無法更新時，用目前版本繼續）
2. 檢查 `.venv` 虛擬環境；不存在或無法使用（例如從另一台電腦複製來的）就自動重建
3. 安裝 `requirements.txt` 的套件
4. 沒有 `.env` 時從 `.env.example` 建立
5. 啟動服務並開啟 `http://localhost:8000/`；在視窗按 Ctrl+C 停止

`start.bat` 以自己所在的資料夾為專案位置，放在不同電腦、不同路徑都能用。`.venv` 與 `.env` 每台電腦各自建立，不要在電腦之間複製或用雲端硬碟同步。

## 快速開始

```bash
pip install -r requirements.txt
cp .env.example .env        # 設定 FHIR_BASE_URL 等

# REST API
uvicorn app:app --reload --port 8000
# 互動式文件：http://localhost:8000/docs

# CLI
python -m anesthesia_agent.cli <patient_id> \
  --procedure "Laparoscopic colectomy" --date 2026-10-01 \
  --high-risk-surgery --opioids --mallampati 2
```

Docker：

```bash
docker build -t fhir-anesthesia-agent .
docker run --env-file .env -p 8000:8000 fhir-anesthesia-agent
```

## SMART on FHIR 啟動

本服務實作 [SMART App Launch](https://hl7.org/fhir/smart-app-launch/)，可從任何支援 SMART 的 EHR 開啟，自動帶入當下的病人並完成評估。

**用 SMART Health IT 啟動器試用（免帳號、免醫院權限）：**

1. 啟動服務（雙擊 `start.bat` 或 `uvicorn app:app --port 8000`）。
2. 開啟 <https://launch.smarthealthit.org>，Launch Type 選 **Provider EHR Launch**，FHIR Version 選 **R4**，在 Patient(s) 選一位病人。
3. App's Launch URL 填 `http://localhost:8000/smart/launch`，按 **Launch**。
4. 介面右上角顯示「SMART · 已授權」，病人自動帶入並完成評估。

**流程與安全設計：**

| 項目 | 做法 |
|---|---|
| 啟動方式 | EHR launch（`/smart/launch?iss=…&launch=…`）與 standalone launch（`/smart/launch?iss=…`，由授權伺服器選病人） |
| 授權 | OAuth2 authorization code + PKCE（S256），公開用戶端，不需保存密鑰 |
| 端點探索 | `.well-known/smart-configuration`，找不到時改讀 CapabilityStatement 的 oauth-uris |
| 權限 | 只申請唯讀、限定病人的資源：Patient、Condition、MedicationRequest、MedicationStatement、Medication、AllergyIntolerance、Observation |
| 權杖保存 | 只存在伺服器端；瀏覽器只拿到 HttpOnly 的隨機工作階段 cookie，`/smart/context` 也不回傳權杖 |
| 病人限定 | SMART 工作階段只能評估啟動時的病人，其他病人 ID 一律 403；SMART 模式不允許寫回 FHIR |
| 其他保護 | `state` 只能使用一次且 10 分鐘內有效；權杖到期即失效 |

限制：工作階段存在單一程序的記憶體，適合展示與開發；多程序或正式部署需改用共用的工作階段儲存，並向院方註冊用戶端與回呼網址。

## 建立測試病人

公開測試站（`hapi.fhir.org`）會定期清除資料，之前上傳的測試病人可能消失。執行以下指令可建立或還原一位示範病人：

```bash
python -m anesthesia_agent.seed
```

- 寫入 `.env` 的 `FHIR_BASE_URL`，寫入前會顯示伺服器網址並要求確認（加 `--yes` 可略過）。
- 病人 ID 固定為 `anesthesia-demo-1`（可用 `--patient-id` 指定，需含英文字母），內容與 HAPI 測試病人 4202 相同：糖尿病腎病變、膜性腎病變，以及 Lisinopril（兩筆處方）、Losartan、Empagliflozin、Torsemide。
- 以 PUT 寫入固定 ID，重複執行不會產生重複資料。
- **只可對測試用伺服器執行，切勿寫入正式院內 FHIR。**

## 網頁介面

啟動服務後開啟 `http://localhost:8000/`（會導向 `/ui/`），就是給麻醉科醫師用的評估工作區。介面設計遵循 [MediPrisma](https://github.com/voho0000/medical-note-smart-on-fhir) 的 `DESIGN.md` 與色彩變數（Apache-2.0）：

- **上方**：輸入病人 ID 並執行評估；下方固定顯示病人姓名、年齡、術式與日期。
- **左側評估摘要**：ASA 最低等級與理由、需要處理的警示、三個風險分數。分數以格子呈現：實心＝已確認，斜線＝資料不足、可能為陽性。
- **右側明細**：評分明細（每一項標示來源：FHIR／無紀錄／問卷／手術資料／缺資料）、用藥與禁食時間軸、病史與資料限制、手術與問卷輸入、可複製的摘要文字。
- 手機（寬度小於 768px）改為單一面板，用上方切換列切換摘要與明細；支援深色模式。
- 內建六位虛構的範例病人（`anesthesia_agent/examples.py`），從上方選單選擇，不需要網路。每位附上「看什麼」的說明，也可以修改手術與問卷答案，觀察結果怎麼變。範例走和真實病人相同的評估流程。
- 網頁不會寫回 FHIR，也不使用生成式 AI。若服務設定了 `AGENT_API_KEY`，在「手術與問卷」分頁的連線欄位填入，金鑰只保存在該瀏覽器分頁。
- 評估失敗或更換病人時會清空畫面與問卷，避免看錯病人。

介面是單一 HTML 檔（`static/index.html`），不依賴外部 CDN 或字型，院內網路也能使用。

## API

| Method | Path | 說明 |
|---|---|---|
| `GET` | `/health` | 健康檢查 |
| `GET` | `/patients/{patient_id}/snapshot` | 病人麻醉相關資料摘要 |
| `POST` | `/assessments` | 執行完整評估 |
| `GET` | `/examples` | 列出內建的虛構範例病人 |
| `POST` | `/examples/{id}/assessments` | 評估範例病人；不連 FHIR，不需 API 金鑰 |
| `GET` | `/openapi-dify.json` | 給 Dify 自訂工具匯入的 OpenAPI schema |

`POST /assessments` 範例：

```json
{
  "patient_id": "123",
  "surgery": {
    "procedure": "Laparoscopic colectomy",
    "scheduled_date": "2026-10-01",
    "high_risk_surgery": true,
    "emergency": false,
    "anesthesia_type": "general",
    "postoperative_opioids": true
  },
  "questionnaire": { "snoring": true, "mallampati": 2, "neck_circumference_cm": 42 },
  "include_narrative": false,
  "write_back": false
}
```

回應包含 `asa`、`scores`（RCRI / STOP-BANG / Apfel，每項列出命中與資料不足的項目）、`airway`、`alerts`、`medication_advice`、`fasting_instructions`、`summary`（中文摘要）與 `disclaimer`。

### 如何解讀資料不足

| 欄位 | 意義 |
|---|---|
| `scores[].items[].source` | `fhir`＝FHIR 有紀錄；`no_record`＝FHIR 無紀錄，**暫視為陰性，需訪視確認**；`questionnaire`＝問卷；`request`＝請求參數；`missing`＝資料不足 |
| `scores[].score` / `max_possible_score` | 已確認陽性的分數／資料不足項目全為陽性時的分數。有資料不足時，摘要顯示為「1–2/6 分」，`risk_category` 顯示為「低～中」，`probability` 為 `null`，避免給出假精確的機率 |
| `scores[].note` | 列出資料不足與「無紀錄視為陰性」的項目 |
| `asa.suggested_class` | 紀錄支持的**最低**等級；`null` 代表無法判定 |
| `asa.needs_review` | 有未辨識、未確診、日期不明或嚴重度不明的診斷時為 `true`，內容列在 `asa.reasons` |
| `patient.data_gaps` | 沒讀到、讀不完整或看不懂的資料 |
| `patient.medications[].categories` | 空白且非局部用藥時，代表系統不認得，**沒有檢查是否需停藥** |
| `summary` 的【資料限制】 | 缺漏或過舊的檢驗、未分類的診斷、各分數的資料不足說明 |

其他規則：已 resolved／inactive 的診斷只保留病史類分類（心肌梗塞、中風、心衰竭、惡性高熱、困難氣道等），例如已結束的懷孕不會計入 ASA。同名藥物會合併為一筆，並保留所有來源（`medications[].sources`）；同一類藥物只給一次建議。

### 寫回 FHIR

預設關閉。管理者設定 `ALLOW_WRITE_BACK=true` 後，`write_back: true` 會以一個 transaction Bundle 建立：

- `Observation`（`status: preliminary`）：ASA 最低等級，只寫文字、不寫 SNOMED 分級代碼，避免被當成確定的分級；無法判定時寫入 `dataAbsentReason`
- `RiskAssessment`（`status: preliminary`）：各分數的 `prediction`（含 `probabilityDecimal`），`basis` 指回 ASA Observation 與評估所依據的 Condition / Medication / Observation

寫回失敗不影響評估結果，會在 `write_back.error` 回報。

## 串接 Dify Agent（僅限合成資料）

> 衛福部指引明載 AI 代理系統尚不列入適用對象，相關規範與適法性仍在探討。這項功能只供以合成資料實驗。

1. 部署本服務，設定 `PUBLIC_BASE_URL`（Dify 需能連線）與 `AGENT_API_KEY`。
2. Dify →「工具」→「自訂」→ 建立自訂工具，從 URL 匯入 `https://<your-host>/openapi-dify.json`。
3. 驗證方式選「API Key」，Header 為 `Authorization`，值為 `Bearer <AGENT_API_KEY>`。
4. 在 Agent 應用中加入 `assessAnesthesiaRisk` 與 `getPatientSnapshot` 兩個工具，即可用自然語言要求「幫病人 123 做麻醉前評估，明天做腹腔鏡大腸切除」。

匯入的 schema 不包含寫回 FHIR 與再次呼叫生成式 AI 的選項。

### 生成式 AI 敘述（選用，預設停用）

另建一個 Dify chat app，並設定 `ANESTHESIA_DIFY_BASE_URL`、`ANESTHESIA_DIFY_API_KEY`、`ANESTHESIA_LLM_MODEL`（模型名稱與版本）與 `ANESTHESIA_LLM_DEPLOYMENT`（部署型態）。四項都設定後，`include_narrative: true` 才會產生敘述。回應的 `narrative.status` 為：

- `generated`：通過自動檢查的草稿，仍須由醫事人員確認
- `withheld`：與規則引擎不一致而攔下，不提供內容，原因列在 `reasons`
- `unavailable`／`disabled`：模型無法使用或尚未設定

## 安全與隱私

- 設定 `AGENT_API_KEY` 保護含病人資料的端點；正式環境請置於院內網路並使用 HTTPS。
- FHIR 存取使用 `FHIR_AUTH_TOKEN`（Bearer）；如需 SMART Backend Services，可由外部取得 token 後注入。
- 連線紀錄會遮蔽病人 ID 與 SMART 授權參數。設定 `AUDIT_LOG_FILE` 可記錄每次評估的編號、規則版本與警示統計，不含病人識別資料。
- SMART 啟動只接受 `SMART_ALLOWED_ISS` 登記的 FHIR 伺服器，且必須由同一個瀏覽器完成授權。
- LLM 敘述建議使用院內自架 Dify / 模型。

## 開發

```bash
pip install -r requirements.txt -r requirements-dev.txt
pytest -q
```

測試使用 `httpx.MockTransport` 模擬 FHIR 伺服器（含分頁、`_include`、單位換算、refuted / resolved 紀錄排除、transaction 寫回），不需網路。

## 專案結構

```
app.py                         FastAPI 服務
anesthesia_agent/
  agent.py                     評估流程編排
  fhir_client.py               非同步 FHIR R4 client（read / search 分頁 / transaction）
  extract.py                   FHIR 資源 → PatientSnapshot
  terminology.py               臨床代碼集與比對
  scoring.py                   ASA / RCRI / STOP-BANG / Apfel / 警示 / 用藥 / 禁食
  narrative.py                 固定格式的中文摘要（規則式）
  genai.py                     生成式 AI 敘述：資料最小化、指令過濾、輸出檢查
  examples.py                  內建的虛構範例病人
  audit.py                     使用軌跡與連線紀錄遮蔽
  fhir_writer.py               寫回用 transaction Bundle
  models.py                    Pydantic 模型
  cli.py                       命令列工具
tests/                         pytest
```

## 參考文獻

- ASA Physical Status Classification System (2020)
- Lee TH, et al. *Circulation* 1999;100:1043–9（RCRI）；Duceppe E, et al. *Can J Cardiol* 2017;33:17–32
- Chung F, et al. *Anesthesiology* 2008;108:812–21；*Chest* 2016;149:631–8（STOP-BANG）
- Apfel CC, et al. *Anesthesiology* 1999;91:693–700
- ASA Practice Guidelines for Preoperative Fasting (2017, 2023)
- ASRA Pain Medicine: Regional Anesthesia in the Patient Receiving Antithrombotic or Thrombolytic Therapy (4th ed.)
