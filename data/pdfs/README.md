# 條款 PDF（部署步驟 6）

把兩份保險條款 PDF 放到這個資料夾（`data/pdfs/`），再 push 到 GitHub，
部署後 Bot 就能用關鍵字查詢條款內容。

## 建議檔名

用清楚、穩定的檔名，查詢結果會顯示來源檔名與頁碼，例如：

- `medical-insurance-terms.pdf`
- `life-insurance-terms.pdf`

## 隱私警告

目前 GitHub repo `suboren/test-` 是**公開**的，放進來的 PDF 任何人都能下載。
請只放可以公開的條款文件，不要放含有個人資料的保單、要保書或身分證件。
若條款不適合公開，請先把 repo 改為私有，或改用雲端儲存並調整程式。
