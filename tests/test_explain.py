import json

import pytest

from culprit.config import Settings
from culprit.explain import ExplainError, Statement, Writeup, check, explain, find_problem, numbers

REPORT = {
    "confidence": "clear",
    "services": ["orders", "orders-db", "payment", "web"],
    "suspects": [
        {
            "service": "orders",
            "evidence": [
                {
                    "id": "orders/1",
                    "text": "All 3 of its connections got slower, by 274 ms on average",
                    "connections": ["web>orders", "orders>orders-db", "orders>payment"],
                },
                {"id": "orders/2", "text": "Response time is 47x its normal level", "connections": []},
            ],
        },
        {"service": "web", "evidence": [{"id": "web/1", "text": "CPU use rose by 1,250%", "connections": []}]},
    ],
}


def problem(text: str, *evidence: str) -> str | None:
    return find_problem(Statement(text=text, evidence=list(evidence)), REPORT)


@pytest.mark.parametrize(
    ("text", "evidence"),
    [
        ("orders is the likely cause: its response time is 47x normal.", ["orders/2"]),
        ("All three of its connections, such as orders-db, got slower by 274 ms.", ["orders/1"]),
        ("Calls through orders take about 0.27 s longer.", ["orders/1"]),
        ("The web service used 1250% more CPU.", ["web/1"]),
        ("Everything points to orders.", ["orders/1", "orders/2"]),
    ],
)
def test_keeps_supported_statements(text, evidence):
    assert problem(text, *evidence) is None


@pytest.mark.parametrize(
    ("text", "evidence", "reason"),
    [
        ("orders is slow.", [], "cites no evidence"),
        ("orders is slow.", ["orders/9"], "does not exist"),
        ("payment is 47x slower.", ["orders/2"], "names payment"),
        ("orders-db ran out of memory.", ["orders/2"], "names orders-db"),
        ("orders is 48x slower.", ["orders/2"], "says 48x"),
        ("orders is 47% slower.", ["orders/2"], "says 47%"),
        ("Connections got slower by 274 s.", ["orders/1"], "says 274s"),
        ("orders is seven times slower.", ["orders/2"], "says 7x"),
        ("CPU use fell on web.", ["web/1"], "went down"),
    ],
)
def test_drops_unsupported_statements(text, evidence, reason):
    assert reason in (problem(text, *evidence) or "")


def test_a_service_name_inside_a_longer_one_is_not_a_mention():
    assert "names orders-db" in (problem("orders-db is slow", "web/1") or "")
    assert problem("webhooks are slow", "orders/2") is None


def test_a_service_name_can_be_spelled_differently():
    assert "names orders-db" in (problem("The Orders DB is slow", "web/1") or "")
    assert "names payment" in (problem("Payment is slow", "web/1") or "")


def test_numbers_know_their_units():
    assert numbers("1,200 ms, 3.5x, 40 percent and two of 7") == [
        (1.2, "s", 0.001),
        (3.5, "x", 0.1),
        (40, "%", 1),
        (2, "count", 1),
        (7, "count", 1),
    ]


def test_check_splits_the_answer():
    good, bad = Statement(text="orders is slow", evidence=["orders/2"]), Statement(text="web is down", evidence=[])
    assert check(Writeup(statements=[good, bad], checks=[]), REPORT) == ([good], [(bad, "cites no evidence")])


def test_says_what_to_do_without_a_model():
    with pytest.raises(ExplainError, match="Set EXPLAIN"):
        explain(REPORT, Settings(explain=""))


def test_claude_request_and_answer(monkeypatch):
    """Runs the real SDK against a fake server, so the request is built and the answer is parsed as in production."""
    anthropic = pytest.importorskip("anthropic")
    httpx = pytest.importorskip("httpx2")
    sent = {}
    writeup = {
        "statements": [{"text": "orders is 47x slower.", "evidence": ["orders/2"]}, {"text": "No.", "evidence": []}],
        "checks": ["Look at the last deploy of orders."],
    }

    def answer(request):
        sent.update(json.loads(request.content), beta=request.headers["anthropic-beta"])
        content = [{"type": "text", "text": json.dumps(writeup)}]
        usage = {"input_tokens": 1, "output_tokens": 1}
        body = {"id": "m", "type": "message", "role": "assistant", "model": "claude-opus-5-6", "content": content}
        return httpx.Response(200, json=body | {"stop_reason": stop, "stop_sequence": None, "usage": usage})

    real = anthropic.Anthropic
    client = httpx.Client(transport=httpx.MockTransport(answer))
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: real(api_key="test", http_client=client, **kw))

    stop = "end_turn"
    result = explain(REPORT, Settings(explain="claude"))
    assert result["model"] == "claude-opus-5-6"
    assert [s["text"] for s in result["statements"]] == ["orders is 47x slower."]
    assert result["dropped"] == [{"text": "No.", "reason": "cites no evidence"}]
    assert sent["output_config"]["format"]["type"] == "json_schema"
    assert sent["fallbacks"] == "default"
    assert "points" not in sent["messages"][0]["content"]

    stop = "refusal"
    with pytest.raises(ExplainError, match="refusal"):
        explain(REPORT, Settings(explain="claude"))
