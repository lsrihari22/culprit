"""Optional: a language model writes up an incident, and every statement is checked against the evidence.

The model never chooses the suspect. It is given the finished report and returns short statements, each with the ids of
the evidence it rests on. A statement is only kept if that evidence exists, covers every service the statement names,
and contains every number in it. What cannot be checked is the reasoning between those facts, and the UI says so.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, ValidationError

from culprit.config import Settings

Report = dict[str, Any]
SUSPECTS = 3  # that the model gets to see

INSTRUCTIONS = """\
You write the summary of an outage for the engineer on call. You get the ranked suspects and the evidence for each one.

Write 2 to 4 statements. Start with the most likely root cause and what is wrong with it. Then say what that did to \
other services, if the evidence shows it. If the confidence is "close", say that the second suspect is nearly as likely.

Rules for statements:
- One sentence each, in plain words.
- List the ids of the evidence that each statement rests on, for every service it names. Never write an id in the text.
- Copy numbers exactly as the evidence gives them, as digits with their unit. Do not calculate new ones.
- Do not state a cause the evidence does not show. Say "points to" when you are inferring.

Then give 2 or 3 checks that would confirm or rule out the first suspect. One sentence each. Name something new to \
look at, such as recent deploys, its logs, the network or the machine it runs on. Do not repeat the measurements."""


class Statement(BaseModel):
    text: str
    evidence: list[str]


class Writeup(BaseModel):
    statements: list[Statement]
    checks: list[str]


class ExplainError(Exception):
    """The model could not be reached or gave no usable answer. The report is complete without it."""


def explain(report: Report, settings: Settings) -> dict[str, Any]:
    if settings.explain not in PROVIDERS:
        raise ExplainError("No language model is set up. Set EXPLAIN to claude or ollama")
    ask, default_model = PROVIDERS[settings.explain]
    model = settings.explain_model or default_model
    writeup, answered_by = ask(prompt(report), model, settings)
    kept, dropped = check(writeup, report)
    return {
        "model": answered_by,
        "statements": [s.model_dump() for s in kept],
        "dropped": [{"text": s.text, "reason": reason} for s, reason in dropped],
        "checks": writeup.checks[:3],
    }


def prompt(report: Report) -> str:
    facts = {
        "confidence": report["confidence"],
        "suspects": [
            {
                "service": s["service"],
                "evidence": [
                    {
                        "id": e["id"],
                        "text": e["text"],
                        **({"connections": e["connections"]} if e["connections"] else {}),
                    }
                    for e in s["evidence"]
                ],
            }
            for s in report["suspects"][:SUSPECTS]
        ],
    }
    return json.dumps(facts, indent=1)


# --- Checking ---------------------------------------------------------------------------------------------------------

UNITS = {
    "%": "%", "percent": "%",
    "x": "x", "times": "x",
    "ms": "ms", "millisecond": "ms", "milliseconds": "ms",
    "s": "s", "second": "s", "seconds": "s",
}  # fmt: skip
WORDS = {"two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
NUMBER = re.compile(r"(?<![\w.,-])(\d[\d,]*(?:\.\d+)?)\s*(%|[A-Za-z]+)?")
NUMBER_WORD = re.compile(
    rf"\b({'|'.join(WORDS)})(?= (?:{'|'.join(u for u in UNITS if u.isalpha())}|of|connections)\b)", re.I
)
# All evidence is about something that went up, so a statement that something went down has nothing behind it.
FALLING = re.compile(r"\b(fell|falling|dropped|decreased?|decreasing|declined?|reduced|lower(?:ed)?|improved)\b", re.I)


def check(writeup: Writeup, report: Report) -> tuple[list[Statement], list[tuple[Statement, str]]]:
    kept, dropped = [], []
    for statement in writeup.statements:
        problem = find_problem(statement, report)
        if problem:
            dropped.append((statement, problem))
        else:
            kept.append(statement)
    return kept, dropped


def find_problem(statement: Statement, report: Report) -> str | None:
    evidence = {e["id"]: (s["service"], e) for s in report["suspects"] for e in s["evidence"]}
    unknown = [id_ for id_ in statement.evidence if id_ not in evidence]
    if unknown:
        return f"cites evidence that does not exist: {', '.join(unknown)}"
    if not statement.evidence:
        return "cites no evidence"
    cited = [evidence[id_] for id_ in statement.evidence]

    covered = {service for service, _ in cited}
    covered |= {name for _, e in cited for connection in e["connections"] for name in connection.split(">")}
    text = statement.text
    for id_ in statement.evidence:
        text = text.replace(id_, "")
    for service in sorted(report["services"], key=len, reverse=True):
        text, found = mention(service).subn("", text)
        if found and service not in covered:
            return f"names {service}, which its evidence does not cover"

    known = [number for _, e in cited for number in numbers(e["text"])]
    for value, unit, precision in numbers(text):
        if not any(unit == u and abs(value - v) <= precision / 2 + 1e-9 for v, u, _ in known):
            return f"says {value:g}{unit if unit != 'count' else ''}, which is not in its evidence"
    if FALLING.search(text):
        return "says something went down, which the evidence does not show"
    return None


def mention(service: str) -> re.Pattern[str]:
    """Finds a service in a text, also when "checkoutservice" is written as "Checkout service"."""
    letters = r"[\s-]?".join(re.escape(c) for c in service if c != "-")
    return re.compile(rf"(?<![\w-]){letters}(?![\w-])", re.I)


def numbers(text: str) -> list[tuple[float, str, float]]:
    """Every number as (value, unit, precision). Milliseconds become seconds, so that 1200 ms equals 1.2 s."""
    text = NUMBER_WORD.sub(lambda m: str(WORDS[m[1].lower()]), text)
    found = []
    for digits, word in NUMBER.findall(text):
        value = float(digits.replace(",", ""))
        precision = 10.0 ** -len(digits.partition(".")[2])
        unit = UNITS.get(word.lower(), "count")
        if unit == "ms":
            value, precision, unit = value / 1000, precision / 1000, "s"
        found.append((value, unit, precision))
    return found


# --- Models -----------------------------------------------------------------------------------------------------------


def ask_claude(question: str, model: str, settings: Settings) -> tuple[Writeup, str]:
    try:
        import anthropic
    except ImportError as error:
        raise ExplainError("Install the extra for Claude: pip install culprit[claude]") from error
    try:
        response = anthropic.Anthropic(timeout=120).beta.messages.parse(
            model=model,
            max_tokens=16000,
            # If the safety system declines a request, the API answers with another Claude model instead.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "low"},
            output_format=Writeup,
            system=INSTRUCTIONS,
            messages=[{"role": "user", "content": question}],
        )
    except ValidationError as error:
        raise ExplainError("Claude's answer was cut off") from error
    except anthropic.AuthenticationError as error:
        raise ExplainError("Claude refused the API key") from error
    except anthropic.APIStatusError as error:
        raise ExplainError(f"Claude answered with status {error.status_code}") from error
    except anthropic.APIConnectionError as error:
        raise ExplainError("Claude could not be reached") from error
    except anthropic.AnthropicError as error:  # for example no credentials at all
        raise ExplainError(str(error)) from error
    if response.stop_reason != "end_turn" or response.parsed_output is None:
        raise ExplainError(f"Claude gave no usable answer ({response.stop_reason})")
    return response.parsed_output, response.model


def ask_ollama(question: str, model: str, settings: Settings) -> tuple[Writeup, str]:
    body = {
        "model": model,
        "messages": [{"role": "system", "content": INSTRUCTIONS}, {"role": "user", "content": question}],
        "format": Writeup.model_json_schema(),
        "stream": False,
        "think": False,
        "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 800},
    }
    request = urllib.request.Request(
        f"{settings.ollama_url}/api/chat", json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            answer = json.load(response)["message"]["content"]
        return Writeup.model_validate_json(answer), model
    except urllib.error.HTTPError as error:
        raise ExplainError(f"Ollama answered with status {error.code}. Is {model} pulled?") from error
    except OSError as error:
        raise ExplainError("Ollama could not be reached, or took too long") from error
    except (KeyError, ValueError) as error:
        raise ExplainError("Ollama's answer was cut off") from error


PROVIDERS: dict[str, tuple[Callable[[str, str, Settings], tuple[Writeup, str]], str]] = {
    "claude": (ask_claude, "claude-opus-5-6"),
    "ollama": (ask_ollama, "qwen3:4b"),
}
