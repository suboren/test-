from app.conversation_memory import ConversationMemoryManager
from app.insurance_ai import mask_policy_number
from app.policy_registry import PolicyRegistry
from app.text_utils import to_line_text


def make_registry(monkeypatch, llm_result=None):
    reg = PolicyRegistry("data/policies.json")
    calls = []

    def fake_llm(question, candidates):
        calls.append([c["policy_id"] for c in candidates])
        return reg.policies.get(llm_result) if llm_result else None

    monkeypatch.setattr(reg, "_llm_route", fake_llm)
    return reg, calls


def test_keyword_match_routes_without_llm(monkeypatch):
    reg, calls = make_registry(monkeypatch)
    policy, switched = reg.route_question("u1", "富邦愛實在的等待期是幾天？")
    assert policy["policy_id"] == "fubon_cancer_2025"
    assert switched is False
    assert calls == []


def test_generic_question_uses_locked_policy_without_llm(monkeypatch):
    reg, calls = make_registry(monkeypatch)
    reg.set_user_policy("u1", "cathay_med_2025")
    policy, switched = reg.route_question("u1", "住院一天賠多少？")
    assert policy["policy_id"] == "cathay_med_2025"
    assert switched is False
    assert calls == []


def test_auto_switch_flag(monkeypatch):
    reg, _ = make_registry(monkeypatch)
    reg.set_user_policy("u1", "cathay_med_2025")
    policy, switched = reg.route_question("u1", "那富邦的呢？")
    assert policy["policy_id"] == "fubon_cancer_2025"
    assert switched is True


def test_unknown_question_without_lock_defaults_to_only_available_pdf(monkeypatch):
    # 合併版行為：無法判斷且未鎖定時，若只有一份條款 PDF 實際上架
    # （目前為新光 XDD_1_CT.pdf），直接選它，不要求使用者先選保單。
    reg, calls = make_registry(monkeypatch, llm_result=None)
    policy, _ = reg.route_question("u2", "等待期幾天？")
    assert policy["policy_id"] == "shinkong_xdd_2025"
    assert len(calls) == 1


def test_memory_clears_on_policy_switch_and_caps_turns():
    mem = ConversationMemoryManager(max_turns=2)
    mem.sync_policy_context("u1", "A")
    for i in range(5):
        mem.append_turn("u1", f"q{i}", f"a{i}")
    assert len(mem.get_history("u1")) == 4
    assert mem.sync_policy_context("u1", "B") is True
    assert mem.get_history("u1") == []


def test_memory_isolated_per_user():
    mem = ConversationMemoryManager()
    mem.append_turn("u1", "q", "a")
    assert mem.get_history("u2") == []


def test_mask_policy_number():
    assert mask_policy_number("AB12345678") == "******5678"
    assert mask_policy_number(None) == ""


def test_to_line_text_strips_markdown_and_truncates():
    out = to_line_text("## 標題\n**重點**\n- 項目")
    assert out == "標題\n重點\n• 項目"
    assert len(to_line_text("字" * 6000)) <= 4900
