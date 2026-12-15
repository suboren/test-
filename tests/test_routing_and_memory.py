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
    policy, switched = reg.route_question("u1", "那富邦愛實在的呢？")
    assert policy["policy_id"] == "fubon_cancer_2025"
    assert switched is True


def test_unknown_question_without_lock_asks_to_select(monkeypatch):
    # 條款 PDF 皆已上架：無法判斷且未鎖定時不猜測，回 None 請使用者先選保單。
    reg, calls = make_registry(monkeypatch, llm_result=None)
    policy, _ = reg.route_question("u2", "等待期幾天？")
    assert policy is None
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


def test_same_insurer_multiple_products_route_by_category(monkeypatch):
    reg, calls = make_registry(monkeypatch)
    cases = {
        "國泰美金儲蓄壽險宣告利率多少？": "cathay_usd_life_2026",
        "國泰的醫療險住院實支實付上限多少？": "cathay_hospital_2026",
        "國泰真康順手術賠多少？": "cathay_med_2025",
        "富邦美金儲蓄險解約金怎麼算？": "fubon_usd_life_2026",
        "富邦住院醫療實支實付怎麼賠？": "fubon_hospital_2026",
        "富邦愛實在防癌給付多少？": "fubon_cancer_2025",
        "美添增鑫的增值回饋分享金怎麼算？": "cathay_usd_life_2026",
        "鑫安實在的等待期幾天？": "fubon_hospital_2026",
    }
    for i, (q, expected) in enumerate(cases.items()):
        policy, _ = reg.route_question(f"route-{i}", q)
        assert policy is not None and policy["policy_id"] == expected, q
    assert calls == []  # 計分路由不呼叫 LLM


def test_bare_insurer_name_is_ambiguous(monkeypatch):
    reg, calls = make_registry(monkeypatch, llm_result=None)
    policy, _ = reg.route_question("u9", "國泰的呢？")
    assert policy is None
    assert len(calls) == 1  # 同分交給 LLM，仍無法判斷回 None 請使用者選
