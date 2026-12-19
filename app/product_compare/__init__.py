"""LINE Bot 商品比較模組（對應 LINE-Bot-商品比較改版規格-v3.md）。

模組分工：
- models    : 商品資料模型、分類規則檢查（P2、P4、D2、D8）
- catalog   : 讀取商品、過濾可上架商品、中立挑選與隨機排序（P3、D3）
- claims    : 標準情境的理賠試算，數字全部由程式計算（D1）
- guard     : 檢查 AI 改寫結果，數字不符或出現保證用語就退回固定模板（D1）
- rephrase  : 呼叫 LLM 改寫成白話（可替換成 Gemini），失敗自動退回模板
- premium   : 參考保費查表，沒有資料就回「需試算」（D4）
- flex      : LINE Quick Reply / Flex 訊息（以 dict 產生，與 SDK 版本無關）
"""
