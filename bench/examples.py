"""Exports a few benchmark cases to examples/ for `culprit replay`: python -m bench.examples

They were picked to show different faults and systems, and one of them is a case that Culprit gets wrong.
"""

from __future__ import annotations

import pandas as pd

from bench.prepare import BINS, CACHE
from culprit.replay import EXAMPLES

CASES = {
    "train-ticket-order-delay": "re2tt_ts-order-service_delay_1",
    "train-ticket-auth-cpu": "re2tt_ts-auth-service_cpu_3",
    "train-ticket-auth-bug": "re3tt_ts-auth-service_f1_2",  # Culprit blames another service here
    "sock-shop-carts-bug": "re3ss_carts_f1_1",
    "sock-shop-orders-memory": "re2ss_orders_mem_1",
    "online-boutique-checkout-loss": "re2ob_checkoutservice_loss_1",
}

if __name__ == "__main__":
    EXAMPLES.mkdir(exist_ok=True)
    for name, case in CASES.items():
        signals = pd.read_parquet(CACHE / f"{case}.parquet")
        signals.index = (signals.index - BINS // 2).rename("step")
        path = EXAMPLES / f"{name}.csv.gz"
        signals.to_csv(path, float_format="%.6g", compression={"method": "gzip", "mtime": 0})
        print(f"{name}: {signals.shape[0]} steps, {signals.shape[1]} signals, {path.stat().st_size // 1024} KB")
