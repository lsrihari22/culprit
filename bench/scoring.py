"""Service-level scores with RCAEval's definitions."""

from __future__ import annotations

from collections.abc import Sequence


def to_service(name: str) -> str:
    """A candidate is "<service>" or "<service>_<metric>". A database counts as part of its service, as in RCAEval."""
    return name.split("_")[0].replace("-db", "")


def service_ranking(candidates: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(to_service(c) for c in candidates))


def position(ranking: Sequence[str], answer: str) -> int | None:
    """1 for the first place. None if the answer is not in the ranking."""
    services = service_ranking(ranking)
    answer = to_service(answer)
    return services.index(answer) + 1 if answer in services else None


def summarise(positions: Sequence[int | None]) -> dict[str, float]:
    n = len(positions)
    hit = {k: sum(p is not None and p <= k for p in positions) / n for k in range(1, 6)}
    return {"n": n, "ac1": hit[1], "ac3": hit[3], "avg5": sum(hit.values()) / 5}
