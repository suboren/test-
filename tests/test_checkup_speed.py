"""健診速度優化：圖表先送、摘要快取、Gemini 逾時 fallback。"""
import time
from types import SimpleNamespace

from app import main
from app.policy_analytics import summarize_user_policies

ROWS = [
    {"LINE User ID": "U1", "保險公司": "國泰人壽", "保單號碼": "******1234",
     "繳別": "年繳", "總保費": "120,942元", "險種名稱": "防癌終身健康保險",
     "主/附約": "主約", "保額/計畫別": "180萬元", "繳費年期": "20年"},
]


def _summary():
    return summarize_user_policies(ROWS, target_user_id="U1")


def test_summary_cache_hit_and_invalidate(monkeypatch):
    calls = [0]

    def fetch():
        calls[0] += 1
        return ROWS

    monkeypatch.setattr(main, "sheets_exporter",
                        SimpleNamespace(fetch_all_records=fetch))
    main._invalidate_checkup_cache()
    s1, _ = main._load_checkup_summary("U1")
    s2, _ = main._load_checkup_summary("U1")
    assert calls[0] == 1 and s1 is s2          # 快取命中不重讀 Sheets
    main._invalidate_checkup_cache("U1")       # 資料變更失效
    main._load_checkup_summary("U1")
    assert calls[0] == 2
    main._invalidate_checkup_cache()


def test_gemini_timeout_falls_back_to_rules(monkeypatch):
    monkeypatch.setattr(main, "CHECKUP_GEMINI_TIMEOUT", 0.05)
    monkeypatch.setattr(main, "generate_policy_checkup_guide",
                        lambda summary: time.sleep(1) or "太慢")
    t0 = time.perf_counter()
    text = main._checkup_guide_with_timeout(_summary())
    assert time.perf_counter() - t0 < 0.9     # 不等 Gemini 完成
    assert "真正的問題" in text                 # 規則式直接判斷模板


def test_gemini_fast_path_returns_ai_text(monkeypatch):
    monkeypatch.setattr(main, "generate_policy_checkup_guide",
                        lambda summary: "AI 建議")
    assert main._checkup_guide_with_timeout(_summary()) == "AI 建議"


def test_push_guide_uses_push_message(monkeypatch):
    monkeypatch.setattr(main, "generate_policy_checkup_guide",
                        lambda summary: "AI 建議內容")
    pushed = []
    api = SimpleNamespace(push_message=lambda req: pushed.append(req))
    main._push_checkup_guide(api, "U1", _summary())
    assert pushed and "AI 建議內容" in pushed[0].messages[0].text
