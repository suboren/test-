# 富邦商品爬蟲與候選上架報告

- 抓取時間（UTC）：2026-12-19T10:14:34.900314+00:00
- 官方來源：https://www.fubon.com/life/investor/public-info1?c=commodity
- 取得方式：解析公開揭露頁 SSR Nuxt payload（`__NUXT_DATA__`），依 `blockTitle` 只取「02 契約條款」區段；PDF 連結依官網 JS `getDownloadUrl` 邏輯，以 payload 的 `fileId` 與檔名組成 `/life/api/v1/files/{id}/open/{檔名}.pdf`。未列舉或猜測 file id，未下載 PDF。
- 富邦契約條款：407 筆；其中 242 筆 payload 有 `hookedProductCode`。
- 合併後 `data/crawled_products.json`：國泰 384 筆 + 富邦 407 筆 = 791 筆。
- 注意：公開揭露「契約條款」可能包含停售／舊商品；本次未取得 267 項現售商品清單做 join。商品搜尋頁 SSR payload 不含清單，前端 mount 後才抓資料，因此候選清單不可宣稱全為現售。

## 分類統計

- contract_role：MAIN 252、RIDER 55、ENDORSEMENT 70、ADDITIONAL 30
- 團體（is_group）：89 筆
- needs_review：242 筆
- statutory_type：HEALTH 140、LIFE 88、ACCIDENT 29、ANNUITY 27、UNKNOWN 123
- 候選上架（個人 MAIN/RIDER、needs_review=false、confidence>=0.8）：163 筆（MAIN 136、RIDER 27）
- 候選 statutory_type：HEALTH 47、LIFE 78、ACCIDENT 5、ANNUITY 25、UNKNOWN 8

候選清單：`data/fubon_approved_candidates.json`（`publish_status=candidate`，未加入 `data/approved_products.json`，Carol 目前查不到這批富邦商品）。

## 富邦範例（前 5 筆）

- 富邦人壽外幣計價真吉富變額壽險（代碼：UOV）— https://www.fubon.com/life/api/v1/files/13704/open/%E5%AF%8C%E9%82%A6%E4%BA%BA%E5%A3%BD%E5%A4%96%E5%B9%A3%E8%A8%88%E5%83%B9%E7%9C%9F%E5%90%89%E5%AF%8C%E8%AE%8A%E9%A1%8D%E5%A3%BD%E9%9A%AA.pdf
- 富邦人壽真吉富變額壽險（代碼：UOU）— https://www.fubon.com/life/api/v1/files/13703/open/%E5%AF%8C%E9%82%A6%E4%BA%BA%E5%A3%BD%E7%9C%9F%E5%90%89%E5%AF%8C%E8%AE%8A%E9%A1%8D%E5%A3%BD%E9%9A%AA.pdf
- 富邦人壽外幣計價真鑫富變額壽險（代碼：UOT）— https://www.fubon.com/life/api/v1/files/13702/open/%E5%AF%8C%E9%82%A6%E4%BA%BA%E5%A3%BD%E5%A4%96%E5%B9%A3%E8%A8%88%E5%83%B9%E7%9C%9F%E9%91%AB%E5%AF%8C%E8%AE%8A%E9%A1%8D%E5%A3%BD%E9%9A%AA.pdf
- 富邦人壽真鑫富變額壽險（代碼：UOS）— https://www.fubon.com/life/api/v1/files/13701/open/%E5%AF%8C%E9%82%A6%E4%BA%BA%E5%A3%BD%E7%9C%9F%E9%91%AB%E5%AF%8C%E8%AE%8A%E9%A1%8D%E5%A3%BD%E9%9A%AA.pdf
- 富邦人壽美富豐采外幣保險（代碼：FEA）— https://www.fubon.com/life/api/v1/files/13649/open/%E5%AF%8C%E9%82%A6%E4%BA%BA%E5%A3%BD%E7%BE%8E%E5%AF%8C%E8%B1%90%E9%87%87%E5%A4%96%E5%B9%A3%E4%BF%9D%E9%9A%AA.pdf

## 候選範例（前 10 筆）

- 富邦人壽外幣計價真吉富變額壽險（MAIN，代碼：UOV，標籤：壽險）
- 富邦人壽真吉富變額壽險（MAIN，代碼：UOU，標籤：壽險）
- 富邦人壽外幣計價真鑫富變額壽險（MAIN，代碼：UOT，標籤：壽險）
- 富邦人壽真鑫富變額壽險（MAIN，代碼：UOS，標籤：壽險）
- 富邦人壽美富紅盛外幣分紅終身壽險（MAIN，代碼：FPI，標籤：壽險）
- 富邦人壽永裕一生外幣利率變動型終身壽險（MAIN，代碼：FBY，標籤：壽險）
- 富邦人壽紅運心傳外幣分紅終身壽險（MAIN，代碼：FPG，標籤：壽險）
- 富邦人壽真馨守護防癌終身健康保險（MAIN，代碼：CIB，標籤：癌症險）
- 富邦人壽豪愛守護防癌終身健康保險（MAIN，代碼：CIA，標籤：癌症險）
- 富邦人壽美裕富足外幣利率變動型終身壽險（MAIN，代碼：FBV，標籤：壽險）
