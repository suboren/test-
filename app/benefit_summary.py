"""保障彙總（實際給付）資料層。

健診舊口徑把每張保單的「保額」直接加總，與實際給付彙總差距很大
（例：壽險保額加總 137.8 萬 vs 一般身故給付 723.83 萬），會誤判缺口。
本模組提供結構化「保障彙總」：使用者上傳保障彙總圖辨識或文字輸入建檔後，
健診優先以給付類別（身故/意外/醫療實支/癌症/重大傷病/長照/住院日額）
呈現與判斷；無彙總時才用保額加總，並明確標示口徑。
金額一律存元（float）；區間以 amount_min/amount_max 表示，
unit: lump（一次給付/限額）| daily（日額）| monthly（月給付）| yearly（年給付）。
個人數字只存在使用者自己的紀錄，不寫死在程式碼。
"""
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

CATEGORIES = ["身故保障", "意外保障", "醫療實支", "癌症保障",
              "重大傷病", "長期照護", "住院日額", "其他給付"]

HEADLINE_RULES: Dict[str, Tuple[List[str], Optional[Tuple[float, float]]]] = {
    "身故保障": (["一般身故", "身故"], (3_000_000, 5_000_000)),
    "意外保障": (["意外身故", "意外失能"], (2_000_000, 3_000_000)),
    "醫療實支": (["雜費限額", "雜費", "醫療限額"], (200_000, 300_000)),
    "癌症保障": (["癌症初次", "初次罹癌", "癌症手術"], (1_000_000, 2_000_000)),
    "重大傷病": (["特定傷病", "重大疾病", "重大傷病"], (1_000_000, 2_000_000)),
    "長期照護": (["長期照護", "長照"], None),
    "住院日額": (["疾病住院日額", "住院日額"], None),
}

_LABEL_RULES: List[Tuple[str, List[str]]] = [
    ("癌症保障", ["癌症", "防癌"]),
    ("重大傷病", ["重大傷病", "重大疾病", "特定傷病"]),
    ("長期照護", ["長期照護", "長照", "失能扶助"]),
    ("醫療實支", ["實支", "雜費", "病房費", "門診手術", "住院手術",
                  "重大手術", "醫療限額", "終身醫療"]),
    ("意外保障", ["意外", "燒燙傷", "骨折"]),
    ("住院日額", ["住院日額", "日額"]),
    ("身故保障", ["身故", "壽險", "喪葬"]),
]


def classify_label(label: str) -> str:
    # 身故變體（癌症身故等）屬身故保障，不可搶走癌症初次給付的代表額；
    # 意外開頭的失能扶助屬意外保障，與長照失能扶助區分。
    if "意外身故" in label or label.startswith("意外"):
        return "意外保障"
    if "身故" in label:
        return "身故保障"
    for category, keywords in _LABEL_RULES:
        if any(kw in label for kw in keywords):
            return category
    return "其他給付"


@dataclass
class BenefitItem:
    category: str
    label: str
    amount_min: float
    amount_max: Optional[float] = None
    unit: str = "lump"

    @property
    def amount(self) -> float:
        return self.amount_max if self.amount_max is not None else self.amount_min

    def to_dict(self) -> Dict[str, Any]:
        return {"category": self.category, "label": self.label,
                "amount_min": self.amount_min, "amount_max": self.amount_max,
                "unit": self.unit}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "BenefitItem":
        return cls(
            category=str(d.get("category") or classify_label(str(d.get("label", "")))),
            label=str(d.get("label", "")),
            amount_min=float(d.get("amount_min") or 0),
            amount_max=(float(d["amount_max"]) if d.get("amount_max") is not None else None),
            unit=str(d.get("unit") or "lump"))


@dataclass
class BenefitSummary:
    user_id: str
    items: List[BenefitItem] = field(default_factory=list)
    source: str = "manual"
    updated_at: str = ""
    # 報表 meta（選填，向後相容）：年繳保費台幣（含外幣換算）、保單張數。
    # 有值時健診 KPI 優先採用，避免外幣保費被當台幣加總的錯誤口徑。
    annual_premium_twd: Optional[float] = None
    policy_count: Optional[int] = None

    def __bool__(self) -> bool:
        return bool(self.items)

    def by_category(self) -> Dict[str, List[BenefitItem]]:
        out: Dict[str, List[BenefitItem]] = {}
        for cat in CATEGORIES:
            rows = [i for i in self.items if i.category == cat]
            if rows:
                out[cat] = rows
        return out

    def headline(self, category: str) -> Optional[BenefitItem]:
        rows = [i for i in self.items if i.category == category]
        if not rows:
            return None
        keywords, _ = HEADLINE_RULES.get(category, ([], None))
        for kw in keywords:
            matched = [i for i in rows
                       if i.unit == "lump" and kw in i.label]
            if matched:
                return max(matched, key=lambda i: i.amount)
        lump = [i for i in rows if i.unit == "lump"]
        return max(lump, key=lambda i: i.amount) if lump else rows[0]

    def to_dict(self) -> Dict[str, Any]:
        return {"user_id": self.user_id, "source": self.source,
                "updated_at": self.updated_at,
                "annual_premium_twd": self.annual_premium_twd,
                "policy_count": self.policy_count,
                "items": [i.to_dict() for i in self.items]}

    @classmethod
    def from_dict(cls, d: Optional[Dict[str, Any]], user_id: str = "") -> Optional["BenefitSummary"]:
        if not d or not d.get("items"):
            return None
        return cls(user_id=str(d.get("user_id") or user_id),
                   items=[BenefitItem.from_dict(i) for i in d["items"]],
                   source=str(d.get("source") or "manual"),
                   updated_at=str(d.get("updated_at") or ""),
                   annual_premium_twd=(float(d["annual_premium_twd"])
                                       if d.get("annual_premium_twd") else None),
                   policy_count=(int(d["policy_count"])
                                 if d.get("policy_count") else None))


def format_amount(item: BenefitItem) -> str:
    def one(v: float) -> str:
        if item.unit == "daily":
            return f"{v:,.0f} 元"
        if abs(v) >= 10_000:
            s = f"{v / 10_000:,.2f}".rstrip("0").rstrip(".")
            return f"{s} 萬元"
        return f"{v:,.0f} 元"
    if item.amount_max is not None and item.amount_max != item.amount_min:
        text = f"{one(item.amount_min)}~{one(item.amount_max)}"
    else:
        text = one(item.amount_min)
    if item.unit == "daily":
        text += "/天"
    elif item.unit == "monthly":
        text += "/月"
    elif item.unit == "yearly":
        text += "/年"
    return text


def format_benefit_summary_text(summary: BenefitSummary) -> str:
    lines = ["🛡️ 保障彙總（實際給付口徑）"]
    for category, rows in summary.by_category().items():
        lines.append(f"【{category}】")
        for item in rows:
            lines.append(f"• {item.label}：{format_amount(item)}")
    lines.append("※ 依您建檔的保障彙總，實際給付以保單條款為準。")
    return "\n".join(lines)


_AMOUNT_RE = re.compile(
    r"([0-9]+(?:\.[0-9]+)?)\s*(億|萬|千)?\s*元?\s*(?:[~～\-–—至]\s*"
    r"([0-9]+(?:\.[0-9]+)?)\s*(億|萬|千)?)?")
_UNIT_MULT = {"億": 100_000_000, "萬": 10_000, "千": 1_000}


def _to_yuan(number: str, unit: Optional[str], fallback_unit: Optional[str]) -> float:
    return float(number) * _UNIT_MULT.get(unit or fallback_unit or "", 1)


_PII_LABEL_KEYWORDS = ("身分證", "身份證", "保單號", "姓名", "要保人", "被保險人",
                       "地址", "電話", "手機", "出生", "生日", "受益人")
_MAX_AMOUNT_YUAN = 1_000_000_000  # 合理上限，擋辨識多打位數


def benefit_summary_from_extracted(user_id: str, raw_items,
                                   source: str = "photo") -> BenefitSummary:
    """把 Gemini 截圖辨識的給付項目轉成模型並去識別化。

    raw_items 每項可為 dict 或物件，欄位 label / amount_min / amount_max /
    unit（金額元）。標籤先遮罩個資，含身分證/保單號/姓名等欄位或遮罩痕跡
    的項目整項丟棄，確保 DB 不存身分證與完整保單號碼；金額非正數或
    超出合理上限者丟棄；同 label 後者覆蓋前者。
    """
    from app.deidentify import MASKED, mask_text

    items: Dict[str, BenefitItem] = {}
    for raw in raw_items or []:
        get = (raw.get if isinstance(raw, dict)
               else lambda k, d=None: getattr(raw, k, d))
        label = mask_text(str(get("label") or "")).strip(" ：:，,、•·-")
        if not label or MASKED in label:
            continue
        if any(kw in label for kw in _PII_LABEL_KEYWORDS):
            continue
        if re.search(r"[A-Za-z][12]\d{8}", label):  # 身分證字號型態
            continue
        if re.search(r"\d{8,}", re.sub(r"[\s-]", "", label)):  # 完整保單號型態
            continue
        try:
            lo = float(get("amount_min") or 0)
            hi_raw = get("amount_max")
            hi = float(hi_raw) if hi_raw is not None else None
        except (TypeError, ValueError):
            continue
        if lo <= 0 or lo > _MAX_AMOUNT_YUAN:
            continue
        if hi is not None and (hi <= 0 or hi > _MAX_AMOUNT_YUAN):
            hi = None
        if hi is not None and hi < lo:
            lo, hi = hi, lo
        unit = str(get("unit") or "lump").strip().lower()
        if unit not in ("lump", "daily", "monthly", "yearly"):
            unit = "daily" if ("日額" in label or "每日" in label) else \
                "monthly" if "每月" in label else \
                "yearly" if "每年" in label else "lump"
        items[label] = BenefitItem(category=classify_label(label), label=label,
                                   amount_min=lo, amount_max=hi, unit=unit)
    return BenefitSummary(user_id=user_id, items=list(items.values()),
                          source=source)


def parse_benefit_summary_text(text: str, user_id: str,
                               source: str = "manual") -> BenefitSummary:
    """解析使用者文字建檔，每行「項目 金額」，例：一般身故 723.83萬、
    意外失能 40.5~360萬、疾病住院日額 6500~11500/天、長期照護每月 1.5~3萬。
    無法解析的行略過；同 label 後者覆蓋前者。"""
    items: Dict[str, BenefitItem] = {}
    annual_premium_twd: Optional[float] = None
    policy_count: Optional[int] = None
    for raw in (text or "").splitlines():
        line = raw.strip().strip("•·-、，,").replace(",", "")
        if not line:
            continue
        match = _AMOUNT_RE.search(line)
        if not match:
            continue
        label = line[:match.start()].strip(" ：:，,、")
        if not label:
            continue
        if label in ("年繳保費", "年繳總保費", "年繳保費台幣"):
            annual_premium_twd = _to_yuan(match.group(1), match.group(2),
                                          match.group(4))
            continue
        if label in ("保單張數", "已建檔保單"):
            policy_count = int(float(match.group(1)))
            continue
        unit = "lump"
        if "/天" in line or "／天" in line or "日額" in label or "每日" in label:
            unit = "daily"
        elif "/月" in line or "／月" in line or "每月" in label:
            unit = "monthly"
        elif "/年" in line or "／年" in line or "每年" in label:
            unit = "yearly"
        # 「6,500元~1.15萬」下限已明示元，不可繼承上限的萬
        lo_fallback = None if "元" in match.group(0).split("~")[0] \
            else match.group(4)
        lo = _to_yuan(match.group(1), match.group(2), lo_fallback)
        hi = (_to_yuan(match.group(3), match.group(4), match.group(2))
              if match.group(3) else None)
        if hi is not None and hi < lo:
            lo, hi = hi, lo
        items[label] = BenefitItem(category=classify_label(label), label=label,
                                   amount_min=lo, amount_max=hi, unit=unit)
    return BenefitSummary(user_id=user_id, items=list(items.values()),
                          source=source,
                          annual_premium_twd=annual_premium_twd,
                          policy_count=policy_count)
