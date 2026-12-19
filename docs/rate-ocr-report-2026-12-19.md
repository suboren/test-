# OCR 搶救 15 款字型損壞費率表報告（方案1，2026-12-19）

本機 tesseract 5.3.4（chi_tra+eng）+ pdftoppm 300dpi，免費本機工具。
OCR 列一律待人工審核（source=ocr_reviewed 待審），未進試算；
人工抽查每款至少 10 格與原 PDF 圖比對後才可上架。

## 國泰人壽|國泰人壽醫護康愛防癌定期健康保險（外溢型）
- PDF cathay_health-illness_dpc_DM.pdf，OCR 頁 [4]，抽出 24 列，狀態 needs_review
- ✅ age_increasing：24 列遞增檢查
- ✅ gender_columns：男 12 列、女 12 列
- ✅ format：異常 0 格
- ⚠️ example_match：無 DM 範例可對照
- ❌ completeness：年齡 10~65，缺口 [(10, 15), (15, 20), (20, 25), (25, 30), (30, 35), (35, 40), (40, 45), (45, 50), (50, 55), (55, 60), (60, 65)]

## 國泰人壽|國泰人壽好康愛防癌定期保險（外溢型）
- PDF cathay_health-illness_fmc_DM.pdf，OCR 頁 [3]，抽出 32 列，狀態 ocr_reviewed_待人工審核
- ✅ age_increasing：32 列遞增檢查
- ✅ gender_columns：男 16 列、女 16 列
- ✅ format：異常 0 格
- ⚠️ example_match：無 DM 範例可對照
- ✅ completeness：年齡 10~25，缺口 []

## 國泰人壽|國泰人壽豪康愛防癌定期保險（外溢型）
- PDF cathay_health-illness_mfb_DM.pdf，OCR 頁 [3]，抽出 32 列，狀態 ocr_reviewed_待人工審核
- ✅ age_increasing：32 列遞增檢查
- ✅ gender_columns：男 16 列、女 16 列
- ✅ format：異常 0 格
- ⚠️ example_match：無 DM 範例可對照
- ✅ completeness：年齡 10~25，缺口 []

## 國泰人壽|國泰人壽樂鍾心特定傷病定期健康保險（外溢型）
- PDF cathay_health-illness_sc2_DM.pdf，OCR 頁 [2]，抽出 32 列，狀態 needs_review
- ❌ age_increasing：('M', 'DEFAULT', None) 54歲 1810 → 55歲 1220 大幅下降
- ✅ gender_columns：男 16 列、女 16 列
- ✅ format：異常 0 格
- ⚠️ example_match：無 DM 範例可對照
- ❌ completeness：年齡 42~70，缺口 [(42, 46), (50, 52), (52, 54), (55, 58), (59, 62), (65, 70)]

## 國泰人壽|國泰人壽滿溢鍾心重大傷病定期保險（外溢型）
- PDF cathay_health-illness_zcqzcr_DM.pdf，OCR 頁 [3]，抽出 34 列，狀態 ocr_reviewed_待人工審核
- ✅ age_increasing：34 列遞增檢查
- ✅ gender_columns：男 17 列、女 17 列
- ✅ format：異常 0 格
- ⚠️ example_match：無 DM 範例可對照
- ✅ completeness：年齡 10~26，缺口 []

## 國泰人壽|國泰人壽安心守護A型長期照顧終身保險（外溢型）（實物給付型保險商品）
- PDF cathay_health-long-term-care_vsc_DM.pdf，OCR 頁 [4]，抽出 18 列，狀態 needs_review
- ✅ age_increasing：18 列遞增檢查
- ✅ gender_columns：男 9 列、女 9 列
- ✅ format：異常 0 格
- ⚠️ example_match：無 DM 範例可對照
- ❌ completeness：年齡 15~60，缺口 [(15, 20), (20, 25), (25, 30), (30, 35), (35, 40), (40, 45), (45, 50), (50, 60)]

## 國泰人壽|國泰人壽安心守護B型長期照顧終身健康保險（外溢型）（實物給付型保險商品）
- PDF cathay_health-long-term-care_vsd_DM.pdf，OCR 頁 [4]，抽出 20 列，狀態 needs_review
- ✅ age_increasing：20 列遞增檢查
- ✅ gender_columns：男 10 列、女 10 列
- ✅ format：異常 0 格
- ⚠️ example_match：無 DM 範例可對照
- ❌ completeness：年齡 15~60，缺口 [(15, 20), (20, 25), (25, 30), (30, 35), (35, 40), (40, 45), (45, 50), (50, 55), (55, 60)]

## 國泰人壽|國泰人壽倍心守護公教長期照顧終身健康保險（外溢型）（實物給付型保險商品）
- PDF cathay_health-long-term-care_zh8_DM.pdf，OCR 頁 [4]，抽出 16 列，狀態 needs_review
- ✅ age_increasing：16 列遞增檢查
- ✅ gender_columns：男 8 列、女 8 列
- ✅ format：異常 0 格
- ⚠️ example_match：無 DM 範例可對照
- ❌ completeness：年齡 10~65，缺口 [(10, 15), (15, 20), (20, 30), (30, 35), (35, 40), (40, 60), (60, 65)]

## 國泰人壽|國泰人壽新真大心PLUS住院醫療健康保險附約（外溢型）
- PDF cathay_health-surgery_b94_DM.pdf，OCR 頁 [3]，抽出 10 列，狀態 needs_review
- ❌ age_increasing：('M', 'DEFAULT', None) 0歲 188 → 60歲 1485 跳升逾3倍，疑似OCR多一位數
- ✅ gender_columns：男 5 列、女 5 列
- ✅ format：異常 0 格
- ⚠️ example_match：無 DM 範例可對照
- ❌ completeness：年齡 0~79，缺口 [(19, 60)]

## 國泰人壽|國泰人壽真永健PLUS住院日額健康保險附約（外溢型）
- PDF cathay_health-surgery_cq4_DM.pdf，OCR 頁 [2]，抽出 32 列，狀態 needs_review
- ❌ age_increasing：('M', 'DEFAULT', None) 0歲 290 → 5歲 121 大幅下降
- ✅ gender_columns：男 16 列、女 16 列
- ✅ format：異常 0 格
- ⚠️ example_match：無 DM 範例可對照
- ❌ completeness：年齡 0~80，缺口 [(74, 80)]

## 國泰人壽|國泰人壽樂心安住院醫療定期保險(外溢型)
- PDF cathay_health-surgery_dcc_DM.pdf，OCR 頁 [4]，抽出 32 列，狀態 needs_review
- ❌ age_increasing：('F', 'DEFAULT', None) 65歲 23 → 66歲 2569 跳升逾3倍，疑似OCR多一位數
- ✅ gender_columns：男 16 列、女 16 列
- ✅ format：異常 0 格
- ⚠️ example_match：無 DM 範例可對照
- ✅ completeness：年齡 55~70，缺口 []

## 國泰人壽|國泰人壽康泰無憂PLUS住院醫療終身健康保險（外溢型）
- PDF cathay_health-surgery_ds6_DM.pdf，OCR 頁 [4]，抽出 26 列，狀態 needs_review
- ✅ age_increasing：26 列遞增檢查
- ✅ gender_columns：男 13 列、女 13 列
- ✅ format：異常 0 格
- ⚠️ example_match：無 DM 範例可對照
- ❌ completeness：年齡 20~39，缺口 [(31, 39)]

## 國泰人壽|國泰人壽睛彩人生PLUS手術醫療健康保險附約（外溢型）
- PDF cathay_health-surgery_pp2_DM.pdf，OCR 頁 [3]，抽出 14 列，狀態 needs_review
- ❌ age_increasing：('F', 'DEFAULT', None) 75歲 890 → 80歲 770 大幅下降
- ✅ gender_columns：男 7 列、女 7 列
- ✅ format：異常 0 格
- ⚠️ example_match：無 DM 範例可對照
- ❌ completeness：年齡 40~80，缺口 [(54, 65)]

## 國泰人壽|國泰人壽新GO心保障100定期壽險
- PDF cathay_life-caring_k84_DM.pdf，OCR 頁 [3]，抽出 2 列，狀態 ocr_reviewed_待人工審核
- ✅ age_increasing：2 列遞增檢查
- ✅ gender_columns：男 1 列、女 1 列
- ✅ format：異常 0 格
- ⚠️ example_match：無 DM 範例可對照
- ✅ completeness：年齡 88~88，缺口 []

## 國泰人壽|國泰人壽微馨福小額終身壽險
- PDF cathay_life-caring_kc3_DM.pdf，OCR 頁 [2]，抽出 28 列，狀態 needs_review
- ✅ age_increasing：28 列遞增檢查
- ✅ gender_columns：男 14 列、女 14 列
- ✅ format：異常 0 格
- ⚠️ example_match：無 DM 範例可對照
- ❌ completeness：年齡 12~51，缺口 [(12, 16), (16, 20), (20, 24), (24, 27), (32, 36), (36, 40), (40, 43), (43, 51)]


## 重要限制（整頁 OCR 第一版）

- 本報告為整頁 psm6 + 每列取前兩個金額（男/女第一欄）的保守抽取；
  多年期表（10/15/20/30 年期等）其餘欄位未抽，列數/格數不完整，
  因此即使 5 項檢查全過也僅標「待人工審核」，不可直接上架。
- 逐款深入檢查（裁切費率表區域、psm4、pdftotext 表頭互補）結論：
  15 款全部可抽；整頁 psm6 會因左右欄交錯掉欄（樂鍾心、新真大心、
  安心守護、倍心守護、睛彩人生、微馨福等），裁切後幾乎全解，
  樂鍾心/新真大心需 psm4。樂鍾心、樂心安、新GO心文字層數字其實完整，
  原 parser 失敗是欄位規格問題。新GO心主表在第 4 頁（note 頁碼錯誤），
  且有「歲滿期」欄需 plan 編碼；好康愛限女性、豪康愛限男性；
  倍心守護同頁另有團險表需 plan 區分；微馨福 DM 只有 20 年期表。
- 數字誤讀非零（例 774→714、754→7154、899→399），年齡序列+
  單調性+範例保費反算可攔下；異常格標 needs_review，不自動修正。
- 範例交叉驗證成功例：好康愛 40 歲 20 年期 327×100 萬=32,700；
  豪康愛 361×100=36,100；滿溢鍾心 776×200=155,200；
  新真大心 298×20 日額×0.96=5,722；真永健 30–34 歲男 189/每百元日額，
  日額 1,000 年繳 1,890 與 DM 範例一致。
- 下一步：裁切座標以 pdftotext -bbox 定位「年繳費率表/單位」自動裁切，
  psm6 列數不符自動重跑 psm4，逐欄抽多年期後再跑 5 項檢查+人工抽 10 格。
