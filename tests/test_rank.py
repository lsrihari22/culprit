import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from bench.run import engine_hash
from culprit.rank import rank
from culprit.replay import EXAMPLES, load

ANSWERS = {
    "train-ticket-order-delay": "ts-order-service",
    "train-ticket-auth-cpu": "ts-auth-service",
    "sock-shop-carts-bug": "carts",
    "sock-shop-orders-memory": "orders",
    "online-boutique-checkout-loss": "checkoutservice",
}


@pytest.mark.parametrize(("name", "answer"), ANSWERS.items())
def test_finds_the_cause_in_recorded_outages(name, answer):
    assert rank(load(name), 0)[0].service == answer


def test_known_weakness_is_still_documented_correctly():
    """The README says this one goes wrong. If it ever goes right, the README needs an update."""
    names = [s.service for s in rank(load("train-ticket-auth-bug"), 0)]
    assert names[0] != "ts-auth-service"
    assert "ts-auth-service" in names[:3]


def test_every_example_is_covered():
    assert {p.name.removesuffix(".csv.gz") for p in EXAMPLES.glob("*")} == {*ANSWERS, "train-ticket-auth-bug"}


def test_names_do_not_matter():
    """The ranking must follow the signals only, never what a service is called."""
    signals = load("sock-shop-carts-bug")
    services = {part for c in signals.columns for part in c.rsplit("_", 1)[0].split(">")}
    new = {name: f"s{i:03}" for i, name in enumerate(sorted(services, reverse=True))}

    def rename(column: str) -> str:
        owner, signal = column.rsplit("_", 1)
        return ">".join(new[part] for part in owner.split(">")) + "_" + signal

    original = [new[s.service] for s in rank(signals, 0) if s.score > 0]
    renamed = [s.service for s in rank(signals.rename(columns=rename), 0) if s.score > 0]
    assert original == renamed


def table(**columns: tuple[float, float]) -> pd.DataFrame:
    """20 steps of each signal at a first level, then 20 at a second."""
    index = pd.RangeIndex(-20, 20)
    return pd.DataFrame({c: np.repeat([b, a], 20) for c, (b, a) in columns.items()}, index=index, dtype=float)


def test_service_in_the_middle_of_slow_connections_is_blamed():
    signals = table(
        **{
            "web>api_client": (20, 220),
            "web>api_server": (10, 110),  # api is slow only because its own calls are
            "api>db_client": (5, 105),
            "api>db_server": (4, 4),
            "web>static_client": (3, 3),
            "web>static_server": (2, 2),
        }
    )
    assert rank(signals, 0)[0].service == "api"


def test_errors_passed_on_from_a_callee_do_not_count_against_the_caller():
    signals = table(
        **{
            "web_error": (0, 50),
            "api_error": (0, 50),
            "web>api_calls": (100, 100),
            "web>api_errors": (0, 50),
            "web>static_calls": (100, 100),
            "web>static_errors": (0, 0),
        }
    )
    assert rank(signals, 0)[0].service == "api"


def test_quiet_system_gives_no_evidence():
    assert all(s.score == 0 for s in rank(table(a_cpu=(5, 5), b_latency=(10, 10)), 0))


def test_needs_data_from_both_sides():
    with pytest.raises(ValueError, match="before and after"):
        rank(table(a_cpu=(1, 2)), -20)


@pytest.mark.parametrize("group", ["dev", "held-out"])
def test_published_results_belong_to_this_version_of_the_ranking(group):
    results = json.loads((Path("bench/results") / f"{group}.json").read_text())
    assert results["engine"] == engine_hash(), f"rank.py changed. Run: python -m bench.run {group}"
