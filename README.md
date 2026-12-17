# insurance-line-bot（合併版）

智慧保險 LINE 助理 Bot：Python + FastAPI，部署於 Google Cloud Run。

本專案是兩版的合併：

- **insurance-line-bot 版**（主體）：Gemini 條款問答、多保單目錄與路由、
  多輪對話記憶、Flex Message 選單、保單照片 AI 辨識建檔（寫入 Google Sheets）、
  保單健診統計與 AI 建議、專人聯絡登記。
- **先前部署版**（保留）：關鍵字搜尋 fallback（未設定 `GEMINI_API_KEY` 或
  Gemini 呼叫失敗時，以條款原文段落＋來源頁碼回覆）、`/webhook` 路徑、
  `/health` 健康檢查、GCP 一鍵設定與 GitHub Actions 部署流程。

## 功能

- 📖 多保單條款問答：依 `data/policies.json` 管理多份條款 PDF，自動判斷問題
  指向哪張保單，每則回覆標示「查詢依據」，只依條款內容回答並附免責聲明。
  無 Gemini 金鑰時自動退回關鍵字搜尋（中文 bigram 計分，附頁碼）。
- 💬 多輪對話記憶：依 LINE user_id 隔離、限制輪數、切換保單自動清空，
  支援「忘記對話／清除記憶／重新開始」。
- 📸 保單照片辨識：下載 LINE 圖片 → Gemini 結構化擷取 → 每項險種拆列寫入
  Google Sheets「保單明細」工作表（需 `GEMINI_API_KEY` 與 `GOOGLE_SHEET_ID`）。
- 📊 保單健診：依繳別換算推估年繳保費、統計各類保額，Gemini 產生健診重點；
  無金鑰時仍回傳統計摘要。資料以 LINE userId（每位好友唯一）隔離，
  圖表卡標示「這是 ○○ 的保單健診」（LINE 顯示名稱，取不到用「您」）；
  Sheets 明細尾端欄位記錄顯示名稱供辨識，唯一鍵仍是 LINE User ID。
- 🎯 個人保障直答：打「住院日額／實支實付／癌症給付／身故保障／我的保額」
  等非主選單問題，用該好友建檔的保障彙總（實際給付優先）或保單明細
  直接回答金額並標來源；查無資料明講並引導截圖建檔，不跳條款選單。
  明確條款問題（提到條款/商品名/保險公司或已鎖定商品）才進條款問答；
  保險相關但無法判斷意圖先給「查我的保障／查商品條款／找顧問」確認選項；
  與保險無關的問題（如圍棋教學）明說「這方面我沒有資訊」一則，不硬套確認卡。
- 💬 一輪一包回覆：每位好友每輪只送一則（文字併入卡片、多卡合成 carousel），
  送完停下來等好友點選/回覆，不連續轟炸、不背景 push 第二包；
  事件觸發只通知顧問，好友向通知只走每日排程且同一人合併一包。
- 🧭 保單規劃：依性別、年齡、年預算、家庭狀況與已有保障引導問答，規則引擎給優先序、建議額度與預算分配並對應商品；問答只存 session、完成即清除。
- 💡 為什麼需要保險：風險轉嫁觀念、沒有保險的費用情境（引用衛福部/癌症基金會/主計總處數據並標來源）、常見疑慮換位思考（年輕用不到/保險騙人/太貴/有健保就夠/沒用到浪費），自由輸入疑慮也可回應；不恐嚇、不推薦特定商品。
- 🧾 保費體檢／無痛換約：掃描建檔保單標示終身醫療、還本/儲蓄佔保費高、重複醫療附約等冗餘/低 CP 值險種（保費佔比 vs 保額佔比），機會成本情境試算（假設明標、非保證）；換約前強制健康告知檢核，有體況強烈警告切勿先解舊單。
- 👨‍👩‍👧 家庭保單關係網：新增家庭成員、保單指定被保險人/要保人歸戶、全家保障總覽與缺口、要保人≠被保險人的豁免附約缺口檢查。
- 📦 理賠申請懶人包：輸入診斷證明書字眼或傳診斷書照片，比對建檔保單列出可申請公司/保單與試算、每家需備文件、診斷書必須關鍵字、申請步驟與 2 年請求權時效提醒。
- 🧭 Flex Message 主選單、保單選擇選單、專人聯絡登記（寫入「諮詢需求」工作表）。

指令：「選單／幫助」開主選單、「切換保單」選商品、「保單健診」看分析、
「忘記對話」清記憶；直接打關鍵字或問題即可查條款。

## 專案結構

```
insurance-line-bot/
├── app/
│   ├── main.py                 # FastAPI 進入點、/webhook（別名 /callback）、事件分派
│   ├── config.py               # 環境變數集中管理、Gemini client 延遲建立
│   ├── insurance_ai.py         # Gemini 條款問答、照片辨識
│   ├── policy_registry.py      # 保單目錄、路由、Gemini Files 快取
│   ├── pdf_search.py           # 關鍵字搜尋 fallback（無金鑰時）
│   ├── conversation_memory.py  # 多輪對話記憶
│   ├── flex_menus.py           # Flex Message 選單
│   ├── policy_analytics.py     # 保費換算與保障統計
│   ├── policy_checkup.py       # AI 健診建議
│   ├── sheets_exporter.py      # Google Sheets 讀寫（ADC / 服務帳戶）
│   └── text_utils.py
├── data/
│   ├── policies.json           # 保單目錄（商品、關鍵字、PDF 路徑）
│   └── pdfs/                   # 條款 PDF（repo 公開，勿放個人資料）
├── tests/
├── setup_gcp.sh                # GCP 一鍵設定（步驟 4）
├── set_line_webhook.sh         # 設定 LINE Webhook（步驟 8）
├── docs/DEPLOYMENT_CHECKLIST.md
├── Dockerfile
└── requirements.txt
```

## 環境變數

見 `.env.example`。重點：

- 必填：`LINE_CHANNEL_SECRET`、`LINE_CHANNEL_ACCESS_TOKEN`
  （正式環境由 Secret Manager 注入，不要寫進 repo）
- 選用：`GEMINI_API_KEY`（未設定時 AI 問答／照片辨識停用，條款查詢走關鍵字搜尋）
- 選用：`GEMINI_MODEL`（預設 `gemini-3.8-flash`；`gemini-2.5-flash` 已停用）
- 選用：`GOOGLE_SHEET_ID`（未設定時照片建檔與保單健診停用）；
  試算表需分享給 Cloud Run runtime service account（編輯者）

## 本機執行

```bash
pip install -r requirements.txt
cp .env.example .env   # 填入自己的金鑰，.env 不要 commit
uvicorn app.main:app --reload --port 8080
curl localhost:8080/health
pytest -q
```

## 部署

完整步驟見 [docs/DEPLOYMENT_CHECKLIST.md](docs/DEPLOYMENT_CHECKLIST.md)。
摘要：Cloud Shell 執行 `bash setup_gcp.sh` → 寫入 LINE（與選用 Gemini）密鑰到
Secret Manager → GitHub Actions Variables 設定 5 個 GCP 變數（選用
`GOOGLE_SHEET_ID`、`GEMINI_MODEL`）→ 條款 PDF 放 `data/pdfs/` 並在
`data/policies.json` 登記 → push 到 `main` 自動測試＋部署 →
`bash set_line_webhook.sh` 設定 Webhook → LINE 後台開啟 Webhook、關閉自動回應。

部署注意事項：

- Cloud Run 使用 `--no-cpu-throttling --min-instances 1 --max-instances 1`：
  webhook 先回 200 再於背景呼叫 Gemini，CPU 一律分配才不會卡住；
  單一實例讓對話記憶與保單鎖定狀態一致（代價是常駐實例費用）。
- `GEMINI_API_KEY` 在 Secret Manager 有啟用版本時 workflow 才會掛載，
  尚未寫入也能正常部署（關鍵字搜尋 fallback）。
- `/healthz` 會被 run.app 前端攔截，健康檢查請用 `/health`。

## 營運與合規

- 🔒 隱私告知與同意：新好友收到告知卡（蒐集目的、資料種類、保存期間、
  存放位置、AI 處理、權利、聯絡方式）；未同意前保單健診、照片建檔、
  理賠預審、找顧問、推薦碼綁定會先引導同意，公開條款查詢不受影響。
  同意紀錄存 DB `consents` 表；「隱私權」隨時查看告知內容。
- 🗑️ 刪除我的資料：二次確認後刪除試算表保單明細/諮詢需求列、DB 用戶/
  保單/事件/標籤/預審紀錄與同意紀錄，顧問身分與推薦碼一併解除、
  綁定客戶解綁，回覆刪除筆數。
- 🧑‍💼 顧問白名單：設定環境變數 `AGENT_WHITELIST`（逗號分隔 LINE user id
  或共用邀請碼，GitHub Actions Variable 同名）後，新顧問註冊需在名單內
  或附邀請碼「顧問註冊 姓名 邀請碼」；現有顧問可用「產生邀請碼」發
  一次性邀請碼（7 天有效）。未設定白名單時維持開放註冊並 log 警告；
  現有已註冊顧問不受影響。
- 📨 推播額度管理：DB `push_log` 記錄每月 push 則數（Asia/Taipei 月份），
  上限 `PUSH_MONTHLY_LIMIT`（預設 200）；用量達 80% 先停低優先
  （沉睡喚醒/旅平卡位），保留給繳費提醒與顧問警報；達上限全停並 log。
  顧問輸入「額度」查本月用量。
- 🗄️ 健診資料來源：DB `policies` 優先（照片建檔即時同步、cron 每日
  Sheets→DB 同步），DB 無資料才讀 Sheets；兩路徑同一彙總口徑。
- 📄 條款版本：「條款版本」顯示三商品條款官方抓取日期
  （`data/terms_versions.json`，每月爬蟲更新；抓取失敗的商品誠實標示）。

## 法遵：去識別化與免責聲明（2026-12-16）

- ⚖️ 免責聲明：加入好友/首次同意卡為《個資告知與免責聲明》（請勿上傳
  身分證/病歷/完整保單封面、僅需險種明細頁、同意即授權 AI 去識別化
  分析、AI 非投保/理賠保證）；輸入「免責聲明」隨時查看完整版，
  各功能回覆維持免責附註。
- 🛡️ 文字去識別化（`app/deidentify.py`）：所有送 Gemini 的用戶文字
  （健診摘要、預審描述、規劃、疑慮、診斷關鍵字等；公開條款問答除外）
  先遮罩身分證字號、手機/電話、Email、地址、姓名欄位，保單號碼等
  長數字串保留末四碼；log 不印原文個資。中央入口在
  `app/config.py:generate_content(deidentify=True)`。
- 📸 圖片現況（誠實說明）：保單/診斷書照片目前仍以記憶體緩衝送
  Gemini 辨識、不存檔、處理完釋放（閱後即焚），辨識 prompt 明文禁止
  擷取身分證/生日/地址/電話，保單號碼僅存遮罩末四碼；上傳教學引導
  只拍保障內容一覽表並先塗掉個資。一般照片建檔若偵測為診斷證明書/
  病歷等醫療敏感文件會中斷並引導改用「理賠懶人包」（只擷取關鍵字）。
  **本地 OCR 尚未導入**：Cloud Run slim 映像加 Tesseract 需 apt 套件+
  中文語言包（映像變大、冷啟動變慢），PaddleOCR 更重（模型數百 MB、
  CPU 推論慢）；兩者皆免費開源、不需訂閱，但導入前需評估映像大小與
  辨識品質。未來路徑：地端 OCR 抓文字座標 → Regex 遮罩 →
  只傳脫敏純文字給 LLM，完全不傳原始圖片。
- 🔌 API 原則：新串接一律先用試用/免費額度，不訂閱付費方案。
  目前 Gemini 使用 AI Studio API key（免費/試用額度計費方式以 Google
  帳單為準）；商用上線前建議改付費 API 並確認 Zero Data Retention
  （零資料保留）設定與條款，**此為待辦、尚未完成**。
- 📝 DPA 待辦清單（需服務提供者本人處理，程式無法代辦）：
  與 Google（Gemini/Cloud）確認資料處理協議（DPA）與資料保留設定；
  與 LINE 確認官方帳號資料處理條款；若委外顧問接觸客戶資料，
  與顧問簽保密/個資處理約定。以上皆未簽署前不要對外宣稱已完成。
- 👥 LINE 後台權限建議：目前官方帳號為「手動聊天」模式，具後台權限
  者可翻閱歷史訊息與圖片。建議：限制後台成員權限（僅必要人員）、
  定期檢視成員名單；若改純自動化可評估「聊天機器人模式」，
  但會失去人工回覆能力，需管理者自行決定（後台設定不在程式範圍）。
