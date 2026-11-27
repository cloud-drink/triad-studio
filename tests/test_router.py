import random

from studio.router import HopCounter, ai_mentions, parse_mentions, plan_recipients, random_order


def test_parse_single_and_alias():
    assert parse_mentions("@claude 你好") == ["claude"]
    assert parse_mentions("@agy 看看") == ["antigravity"]
    assert parse_mentions("@Gemini 看看") == ["antigravity"]


def test_parse_multiple_keeps_order_and_dedupes():
    assert parse_mentions("@codex 先说 @claude 再说 @codex") == ["codex", "claude"]


def test_parse_all():
    assert parse_mentions("@全部 讨论一下") == ["claude", "codex", "antigravity"]
    assert parse_mentions("@all hi") == ["claude", "codex", "antigravity"]


def test_parse_ignores_email_and_unknown():
    assert parse_mentions("发到 a@claude.com 吧 @bob") == []


def test_plan_with_mentions_is_not_random():
    agents, randomized = plan_recipients("@codex hi", "multi")
    assert agents == ["codex"] and randomized is False


def test_random_multi_covers_15_orders():
    rng = random.Random(0)
    seen = {tuple(random_order("multi", rng)) for _ in range(3000)}
    assert len(seen) == 15
    assert all(1 <= len(s) <= 3 and len(set(s)) == len(s) for s in seen)


def test_random_single():
    rng = random.Random(1)
    for _ in range(50):
        assert len(random_order("single", rng)) == 1


def test_plan_without_mentions_is_random():
    agents, randomized = plan_recipients("大家好", "multi", random.Random(2))
    assert randomized is True and 1 <= len(agents) <= 3


def test_ai_mentions_excludes_self():
    assert ai_mentions("claude", "@claude @codex 你怎么看") == ["codex"]


def test_hop_counter():
    h = HopCounter()
    assert [h.step(2), h.step(2), h.step(2)] == [True, True, False]
    h.reset()
    assert h.step(2) is True


def test_parse_mention_after_cjk_but_not_email():
    assert parse_mentions("请@claude 看看") == ["claude"]
    assert parse_mentions("联系 a@claude.com") == []
