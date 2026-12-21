"""Carol Rich Menu V2.1 Menu Registry（唯一權威定義）。

規格：LINE_BOT_RICH_MENU_V2.1_DEVELOPMENT_SPEC.md 第 2、4、6、6.4 節。
Rich Menu JSON、Flex 主選單、Quick Reply、網頁選單與文字指令都應由此
定義生成/對照，不可各自硬編碼六格標籤、副標、配色或 canonical action。

注意：``premium_calculator`` 指主選單「保費試算」格，預設關閉；
商品比較流程內既有的官方費率試算（輸入「30歲 男 比較住院日額」等）
不在此開關範圍內，保留不刪。
"""
from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple
from urllib.parse import parse_qsl

SCHEMA_VERSION = 1
MENU_VERSION = "2.1"
CHAT_BAR_TEXT = "功能選單"
RICH_MENU_NAME = "main-richmenu-v2.1"
RICH_MENU_WIDTH = 2500
RICH_MENU_HEIGHT = 1686
RICH_MENU_SELECTED = True

# LINE postback.data 上限 300 字元；超過視為異常輸入拒絕。
MAX_POSTBACK_DATA_LENGTH = 300

FEATURES: Dict[str, bool] = {
    "advanced_menu": False,       # 雙頁籤備選設計，預設不發布
    "premium_calculator": False,  # 主選單保費試算格，費率核實前不開放
    "claim_guide": True,          # 中下格預設理賠指南
}

# 六格順序即 Rich Menu 閱讀順序（左上→右上→左下→右下）。
# color 為規格 2.2 粉彩配色；icon 為圖示種類（底圖/網頁選單共用語意）。
MENUS: List[dict] = [
    {
        "key": "checkup",
        "slot": "top_left",
        "label": "保單健診",
        "subtitle": "保障缺口一次看",
        "action": "menu_checkup",
        "handler": "checkup.start",
        "color": "#DFECE2",
        "icon": "shield-check",
        "emoji": "📊",
    },
    {
        "key": "claim_calc",
        "slot": "top_middle",
        "label": "理賠試算",
        "subtitle": "預估可理賠金額",
        "action": "menu_claim_calc",
        "handler": "claim_calc.start",
        "color": "#DCE9F5",
        "icon": "calculator",
        "emoji": "🧮",
    },
    {
        "key": "product_compare",
        "slot": "top_right",
        "label": "商品比較",
        "subtitle": "自選兩款並排比較",
        "action": "menu_product_cmp",
        "handler": "product_compare.start",
        "color": "#E9E3F5",
        "icon": "scale",
        "emoji": "⚖️",
    },
    {
        "key": "my_policies",
        "slot": "bottom_left",
        "label": "我的保單",
        "subtitle": "查詢明細・更新資料",
        "action": "menu_my_policies",
        "handler": "my_policies.start",
        "color": "#F6ECD5",
        "icon": "folder",
        "emoji": "📁",
    },
    {
        "key": "claim_guide",
        "slot": "bottom_middle",
        "label": "理賠指南",
        "subtitle": "申請流程・文件清單",
        "action": "menu_claim_guide",
        "handler": "claim_guide.start",
        "color": "#F6E5D8",
        "icon": "book-open",
        "emoji": "📖",
    },
    {
        "key": "advisor",
        "slot": "bottom_right",
        "label": "找顧問",
        "subtitle": "真人專業協助",
        "action": "menu_advisor",
        "handler": "advisor.start",
        "color": "#F3DFE7",
        "icon": "user-round",
        "emoji": "👨‍💼",
    },
]

# 保費試算格定義（feature flag 開啟時取代中下格理賠指南；預設不進 payload）。
PREMIUM_MENU: dict = {
    "key": "premium_calc",
    "slot": "bottom_middle",
    "label": "保費試算",
    "subtitle": "輸入條件查參考保費",
    "action": "menu_premium_calc",
    "handler": "premium_calc.start",
    "color": "#F6E5D8",
    "icon": "calculator",
    "emoji": "💰",
    "requires_feature": "premium_calculator",
}

# 六格以外的 canonical action（規格 6.2 子集：本專案已實作者）。
EXTRA_ACTION_HANDLERS: Dict[str, str] = {
    "menu_clauses": "products.clauses",        # 條款查詢（不強迫選兩款）
    "menu_premium_calc": "premium_calc.start",  # flag 關閉時回誠實說明
    "flow_cancel": "session.cancel",           # 取消進行中流程
    "policy_upload": "my_policies.upload",     # 同步/上傳保單資料
    # 保單健診子功能（規格 7.3：快速健診免填個資為預設入口）
    "checkup_quick": "checkup.quickStart",     # 快速健診（免填個資、不持久保存）
    "qc_set": "checkup.quickAnswer",           # 快速健診作答（f/v/rev）
    "checkup_saved": "checkup.savedPolicies",  # 使用我的保單健診（需私訊+同意）
    # 個資管理與自主刪除（規格 6.2、7.7）
    "privacy_manage": "privacy.manage",
    "privacy_clear_temp": "privacy.clearTemp",
    "privacy_delete_review": "privacy.reviewDeletion",
    "privacy_delete_confirm": "privacy.confirmDeletion",
    "privacy_delete_cancel": "privacy.cancelDeletion",
    "privacy_delete_status": "privacy.deletionStatus",
}

# 各 action 允許的額外參數與格式（act 以外）。未列者不得帶任何參數；
# 未知鍵或格式不符一律拒絕，不信任用戶端傳入的 ID（伺服器端另驗所屬者）。
_TOKEN_RE = r"[A-Za-z0-9_-]{16,64}"
ACTION_PARAMS: Dict[str, Dict[str, str]] = {
    "qc_set": {"f": r"(med|cancer|accident|life)",
               "v": r"(none|below|mid|ok|unknown)",
               "rev": r"[0-9]{1,3}"},
    "privacy_delete_review": {"scope": r"(checkup_reports|all_saved_personal_data)"},
    "privacy_delete_confirm": {"cid": _TOKEN_RE},
    "privacy_delete_cancel": {"cid": _TOKEN_RE},
}
# 必填參數
ACTION_REQUIRED_PARAMS: Dict[str, frozenset] = {
    action: frozenset(spec) for action, spec in ACTION_PARAMS.items()
}

ACTION_HANDLERS: Dict[str, str] = {
    **{m["action"]: m["handler"] for m in MENUS},
    **EXTRA_ACTION_HANDLERS,
}
CANONICAL_ACTIONS = frozenset(ACTION_HANDLERS)

# 舊 postback action= 相容映射（規格 6.4 + 既有程式盤點）。
# 未列在此表的 action=（compare_*、plan_answer 等細部流程）不攔截，
# 由既有 handler 原樣處理。
LEGACY_ACTION_MAP: Dict[str, str] = {
    "run_policy_checkup": "checkup_saved",  # 舊「立即健診」按鈕：維持直接用已建檔保單健診
    "start_claim_assist": "menu_claim_calc",
    "start_preclaim": "menu_claim_calc",
    "claim_pack_start": "menu_claim_calc",
    "product_categories": "menu_product_cmp",
    "terms_query": "menu_clauses",
    "contact_advisor": "menu_advisor",
    "sync_policies": "policy_upload",
    # 舊「確定刪除」卡：只開啟個資管理選擇頁，不可直接執行刪除（規格 6.4、7.7.2）
    "delete_my_data_confirm": "privacy_manage",
}

# V2.1 新增/改義的文字指令 → canonical action（精確比對）。
# 既有文字（理賠預審、同步保單、條款查詢、找顧問、主選單、查我的保障）
# 維持原行為，不在此表改義。
TEXT_ACTION_MAP: Dict[str, str] = {
    "理賠試算": "menu_claim_calc",
    "理賠指南": "menu_claim_guide",
    "理賠懶人包": "menu_claim_guide",
    "商品比較": "menu_product_cmp",
    "我的保單": "menu_my_policies",
    "快速健診": "checkup_quick",
    # 個資：自然語言只開啟個資管理頁，不可直接刪除（規格 7.7.2）
    "個資管理": "privacy_manage",
    "刪除個人資料": "privacy_manage",
    "刪除健診紀錄": "privacy_manage",
    "刪除我的資料": "privacy_manage",
    "刪除資料": "privacy_manage",
    "清除本次資料": "privacy_clear_temp",
    "查詢刪除進度": "privacy_delete_status",
}

_SLOTS = (
    "top_left", "top_middle", "top_right",
    "bottom_left", "bottom_middle", "bottom_right",
)
_COLUMN_X = (0, 833, 1666)
_COLUMN_WIDTH = (833, 833, 834)
_ROW_Y = (0, 843)
_ROW_HEIGHT = 843
_COLOR_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


def postback_data(action: str) -> str:
    """canonical action 的 postback data 字串。"""
    return f"act={action}"


def menu_by_action(action: str) -> Optional[dict]:
    for menu in MENUS:
        if menu["action"] == action:
            return menu
    if action == PREMIUM_MENU["action"]:
        return PREMIUM_MENU
    return None


def bounds_for_slot(slot: str) -> dict:
    """槽位 → Rich Menu bounds（欄寬 833/833/834、列高 843/843）。"""
    index = _SLOTS.index(slot)
    col, row = index % 3, index // 3
    return {
        "x": _COLUMN_X[col],
        "y": _ROW_Y[row],
        "width": _COLUMN_WIDTH[col],
        "height": _ROW_HEIGHT,
    }


def _payload_menus(features: Dict[str, bool]) -> List[dict]:
    """依 feature flag 決定實際上選單的六格（中下格二選一）。"""
    menus = []
    for menu in MENUS:
        if menu["slot"] == "bottom_middle" and features.get("premium_calculator"):
            menus.append(PREMIUM_MENU)
        else:
            menus.append(menu)
    return menus


def validate_registry(menus: Optional[List[dict]] = None,
                      features: Optional[Dict[str, bool]] = None) -> List[str]:
    """檢查 registry 一致性；回傳錯誤清單，空清單表示通過。"""
    menus = MENUS if menus is None else menus
    features = FEATURES if features is None else features
    errors: List[str] = []

    for name in ("advanced_menu", "premium_calculator", "claim_guide"):
        if not isinstance(features.get(name), bool):
            errors.append(f"feature {name} 必須是 bool")

    if len(menus) != 6:
        errors.append(f"主選單必須恰好六格，目前 {len(menus)} 格")
    slots = [m.get("slot") for m in menus]
    if sorted(slots) != sorted(_SLOTS):
        errors.append(f"六個槽位必須各出現一次，目前 {slots}")
    actions = [m.get("action") for m in menus]
    if len(set(actions)) != len(actions):
        errors.append(f"action 不可重複：{actions}")

    for menu in menus:
        label = menu.get("label") or ""
        subtitle = menu.get("subtitle") or ""
        action = menu.get("action") or ""
        if not label or len(label) > 20:
            errors.append(f"{action or '?'} label 為空或超過 20 字")
        if not subtitle:
            errors.append(f"{action or '?'} subtitle 為空")
        if action not in CANONICAL_ACTIONS:
            errors.append(f"{action or '?'} 不在 canonical allowlist")
        if not menu.get("handler"):
            errors.append(f"{action or '?'} 缺少 handler")
        if not _COLOR_RE.match(menu.get("color") or ""):
            errors.append(f"{action or '?'} color 不是 #RRGGBB")
        if not menu.get("icon"):
            errors.append(f"{action or '?'} 缺少 icon kind")
        if len(postback_data(action)) > MAX_POSTBACK_DATA_LENGTH:
            errors.append(f"{action} postback data 超過長度上限")

    # bounds 完整覆蓋畫布且不重疊（槽位正確時必然成立，仍實測防改壞常數）
    try:
        rects = [bounds_for_slot(s) for s in slots]
    except ValueError:
        rects = []
    if len(rects) == 6:
        total = sum(r["width"] * r["height"] for r in rects)
        if total != RICH_MENU_WIDTH * RICH_MENU_HEIGHT:
            errors.append("bounds 未完整覆蓋 2500x1686 畫布")
        for i, a in enumerate(rects):
            for b in rects[i + 1:]:
                overlap = (
                    a["x"] < b["x"] + b["width"] and b["x"] < a["x"] + a["width"]
                    and a["y"] < b["y"] + b["height"] and b["y"] < a["y"] + a["height"]
                )
                if overlap:
                    errors.append(f"bounds 重疊：{a} / {b}")

    payload_actions = [m["action"] for m in _payload_menus(features)] \
        if menus is MENUS else actions
    if not features.get("premium_calculator") \
            and "menu_premium_calc" in payload_actions:
        errors.append("premium_calculator 關閉時保費試算不可出現在 payload")
    if not features.get("claim_guide") \
            and not features.get("premium_calculator"):
        errors.append("claim_guide 與 premium_calculator 不可同時關閉（中下格無內容）")
    return errors


def build_rich_menu_payload(features: Optional[Dict[str, bool]] = None) -> dict:
    """由 registry 生成 LINE Rich Menu create payload（規格第 5 節）。"""
    features = FEATURES if features is None else features
    errors = validate_registry(features=features)
    if errors:
        raise ValueError("menu registry 驗證失敗：" + "；".join(errors))
    return {
        "size": {"width": RICH_MENU_WIDTH, "height": RICH_MENU_HEIGHT},
        "selected": RICH_MENU_SELECTED,
        "name": RICH_MENU_NAME,
        "chatBarText": CHAT_BAR_TEXT,
        "areas": [
            {
                "bounds": bounds_for_slot(menu["slot"]),
                "action": {
                    "type": "postback",
                    "label": menu["label"],
                    "data": postback_data(menu["action"]),
                    "displayText": menu["label"],
                },
            }
            for menu in _payload_menus(features)
        ],
    }


def parse_postback(data: Optional[str]) -> Tuple[Optional[str], Dict[str, str], Optional[str]]:
    """統一 Action Router 的 postback 解析。

    回傳 ``(canonical_action or None, params, error or None)``：

    - ``act=<canonical>``：allowlist 內回 canonical；未知 act 回 error。
    - ``action=<legacy>``：在 LEGACY_ACTION_MAP 內回映射後 canonical；
      其他既有細部流程（compare_*、plan_answer 等）回 ``(None, params, None)``
      表示不攔截，交既有 handler 原樣處理。
    - 空值、超長、格式錯誤、重複鍵、act/action 並存：回 error，
      呼叫端應回友善可恢復訊息，不可空白或動態執行任意 action。
    """
    if data is None or not str(data).strip():
        return None, {}, "empty"
    raw = str(data).strip()
    if len(raw) > MAX_POSTBACK_DATA_LENGTH:
        return None, {}, "too_long"
    try:
        pairs = parse_qsl(raw, keep_blank_values=True, strict_parsing=True)
    except ValueError:
        return None, {}, "malformed"
    if not pairs or any(not key for key, _value in pairs):
        return None, {}, "malformed"
    keys = [key for key, _value in pairs]
    if len(set(keys)) != len(keys):
        return None, {}, "duplicate_key"
    params = dict(pairs)

    if "act" in params and "action" in params:
        return None, params, "conflicting_action"
    if "act" in params:
        act = params["act"]
        if act not in CANONICAL_ACTIONS:
            return None, params, "unknown_action"
        spec = ACTION_PARAMS.get(act, {})
        extra = set(params) - {"act"}
        if extra - set(spec):
            return None, params, "unexpected_param"
        if ACTION_REQUIRED_PARAMS.get(act, frozenset()) - extra:
            return None, params, "missing_param"
        for key, pattern in spec.items():
            if key in params and not re.fullmatch(pattern, params[key]):
                return None, params, "invalid_param"
        return act, params, None
    if "action" in params:
        legacy = params["action"]
        if legacy in LEGACY_ACTION_MAP:
            return LEGACY_ACTION_MAP[legacy], params, None
        if not legacy:
            return None, params, "missing_action"
        return None, params, None  # 既有細部流程，不攔截
    return None, params, "missing_action"
