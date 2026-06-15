from __future__ import annotations

import argparse
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, median
from typing import Iterable


STOP_LOSS_PCT = -5.0
SEVERE_STOP_LOSS_PCT = -7.0
STOP_MIN_HOLD_SECONDS = 4.0
BASE_TIMEOUT_MINUTES = 10.0
PROTECTED_TIMEOUT_MINUTES = 60.0
PROTECT_TRIGGER_PCT = 20.0
PROTECT_SELL_FRACTION = 0.15
PARTIAL_TPS = [(100.0, 0.15), (250.0, 0.20), (500.0, 0.20)]
RUNNER_MIN_PEAK_PCT = 75.0
RUNNER_TRAIL_DRAWDOWN = 0.45
BIG_RUNNER_MIN_PEAK_PCT = 200.0
BIG_RUNNER_TRAIL_DRAWDOWN = 0.60
MIN_TRAIL_CURRENT_PNL_PCT = 10.0


@dataclass(frozen=True)
class Observation:
    observed_at: datetime
    price: float
    source: str


@dataclass(frozen=True)
class SimulatedTrade:
    ca: str
    entry_time: datetime
    entry_price: float
    actual_final_pnl_pct: float | None
    actual_peak_pnl_pct: float | None
    simulated_final_pnl_pct: float
    simulated_peak_pnl_pct: float
    simulated_exit_reason: str
    protected: bool
    observation_source: str


def parse_dt(value: str) -> datetime:
    text = str(value)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def pct_change(entry_price: float, price: float) -> float:
    if entry_price <= 0:
        return 0.0
    return (price - entry_price) / entry_price * 100.0


def summarize(values: Iterable[float]) -> dict[str, float]:
    items = [float(v) for v in values if v is not None]
    if not items:
        return {"count": 0, "avg": 0.0, "median": 0.0, "min": 0.0, "max": 0.0}
    return {
        "count": float(len(items)),
        "avg": mean(items),
        "median": median(items),
        "min": min(items),
        "max": max(items),
    }


def load_transaction_observations(
    conn: sqlite3.Connection,
    ca: str,
    start_time: datetime,
    entry_price_usd: float,
) -> list[Observation]:
    start_us = int(start_time.timestamp() * 1_000_000)
    rows = conn.execute(
        """
        SELECT timestamp_us, price
        FROM transactions
        WHERE ca = ? AND timestamp_us >= ? AND price > 0
        ORDER BY timestamp_us ASC
        """,
        (ca, start_us),
    ).fetchall()
    if not rows:
        return []

    first_tick_price = float(rows[0]["price"] or 0.0)
    if first_tick_price <= 0 or entry_price_usd <= 0:
        return []
    multiplier = entry_price_usd / first_tick_price
    observations: list[Observation] = []
    for row in rows:
        tick_price = float(row["price"] or 0.0)
        if tick_price > 0:
            observations.append(
                Observation(
                    datetime.fromtimestamp(int(row["timestamp_us"]) / 1_000_000, tz=timezone.utc),
                    tick_price * multiplier,
                    "TRANSACTION_TICK_NORMALIZED",
                )
            )
    return observations


def load_dex_observations(conn: sqlite3.Connection, ca: str, start_time: datetime) -> list[Observation]:
    rows = conn.execute(
        """
        SELECT observed_at, price
        FROM price_observations
        WHERE ca = ? AND observed_at >= ?
        ORDER BY observed_at ASC
        """,
        (ca, start_time.isoformat()),
    ).fetchall()
    observations: list[Observation] = []
    for row in rows:
        price = float(row["price"] or 0.0)
        if price > 0:
            observations.append(Observation(parse_dt(row["observed_at"]), price, "DEXSCREENER"))
    return observations


def simulate_trade(
    ca: str,
    entry_time: datetime,
    entry_price: float,
    observations: list[Observation],
    actual_final_pnl_pct: float | None,
    actual_peak_pnl_pct: float | None,
) -> SimulatedTrade | None:
    if entry_price <= 0 or not observations:
        return None

    remaining = 1.0
    realized_pnl = 0.0
    peak_pnl = 0.0
    protected = False
    sold_keys: set[str] = set()
    exit_reason = "LAST_OBSERVATION"
    last_pnl = 0.0
    observation_source = observations[0].source

    for obs in observations:
        age_seconds = max(0.0, (obs.observed_at - entry_time).total_seconds())
        pnl = pct_change(entry_price, obs.price)
        last_pnl = pnl
        peak_pnl = max(peak_pnl, pnl)

        if pnl <= SEVERE_STOP_LOSS_PCT or (age_seconds >= STOP_MIN_HOLD_SECONDS and pnl <= STOP_LOSS_PCT):
            realized_pnl += remaining * pnl
            remaining = 0.0
            exit_reason = "STOP_LOSS"
            break

        if not protected and pnl >= PROTECT_TRIGGER_PCT:
            sell_fraction = min(PROTECT_SELL_FRACTION, remaining)
            realized_pnl += sell_fraction * pnl
            remaining -= sell_fraction
            protected = True
            sold_keys.add("moonshot_protect")

        if protected:
            for threshold, sell_fraction_cfg in PARTIAL_TPS:
                key = f"tp_{threshold:g}"
                if pnl >= threshold and key not in sold_keys and remaining > 0:
                    sell_fraction = min(sell_fraction_cfg, remaining)
                    realized_pnl += sell_fraction * pnl
                    remaining -= sell_fraction
                    sold_keys.add(key)

            drawdown_from_peak = 0.0
            if peak_pnl > pnl:
                drawdown_from_peak = (peak_pnl - pnl) / (100.0 + peak_pnl)
            if remaining > 0 and peak_pnl >= BIG_RUNNER_MIN_PEAK_PCT:
                if drawdown_from_peak >= BIG_RUNNER_TRAIL_DRAWDOWN and pnl >= MIN_TRAIL_CURRENT_PNL_PCT:
                    realized_pnl += remaining * pnl
                    remaining = 0.0
                    exit_reason = "MOONSHOT_BIG_RUNNER_TRAIL"
                    break
            elif remaining > 0 and peak_pnl >= RUNNER_MIN_PEAK_PCT:
                if drawdown_from_peak >= RUNNER_TRAIL_DRAWDOWN and pnl >= MIN_TRAIL_CURRENT_PNL_PCT:
                    realized_pnl += remaining * pnl
                    remaining = 0.0
                    exit_reason = "MOONSHOT_RUNNER_TRAIL"
                    break

        timeout_minutes = PROTECTED_TIMEOUT_MINUTES if protected else BASE_TIMEOUT_MINUTES
        if remaining > 0 and age_seconds >= timeout_minutes * 60.0:
            realized_pnl += remaining * pnl
            remaining = 0.0
            exit_reason = "TIMEOUT"
            break

    if remaining > 0:
        realized_pnl += remaining * last_pnl

    return SimulatedTrade(
        ca=ca,
        entry_time=entry_time,
        entry_price=entry_price,
        actual_final_pnl_pct=actual_final_pnl_pct,
        actual_peak_pnl_pct=actual_peak_pnl_pct,
        simulated_final_pnl_pct=realized_pnl,
        simulated_peak_pnl_pct=peak_pnl,
        simulated_exit_reason=exit_reason,
        protected=protected,
        observation_source=observation_source,
    )


def print_stats(label: str, values: list[float]) -> None:
    stats = summarize(values)
    print(
        f"{label}: n={int(stats['count'])} avg={stats['avg']:.2f}% "
        f"median={stats['median']:.2f}% min={stats['min']:.2f}% max={stats['max']:.2f}%"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Simulate the aggressive moonshot exit policy against local paper data.")
    parser.add_argument("--db", default=".local-data/bot1_v3_latest.sqlite", help="SQLite ledger path.")
    args = parser.parse_args()

    db_path = Path(args.db)
    if not db_path.exists():
        raise SystemExit(f"DB not found: {db_path}")

    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    safe_grade_rows = conn.execute(
        """
        SELECT ca, tier, classification, pnl_pct, peak_pnl_pct, min_pnl_pct
        FROM auto_grades
        WHERE decision = 'ENTRY' AND tier = 'TIER_S' AND peak_pnl_pct IS NOT NULL
        """
    ).fetchall()
    safe_peaks = [float(row["peak_pnl_pct"]) for row in safe_grade_rows]
    safe_finals = [float(row["pnl_pct"]) for row in safe_grade_rows if row["pnl_pct"] is not None]

    position_rows = conn.execute(
        """
        SELECT ca, entry_time, entry_price, final_pnl_pct, peak_pnl_pct
        FROM positions
        WHERE tier = 'TIER_S' AND entry_price > 0
        ORDER BY entry_time ASC
        """
    ).fetchall()
    simulated: list[SimulatedTrade] = []
    for row in position_rows:
        entry_time = parse_dt(row["entry_time"])
        entry_price = float(row["entry_price"])
        observations = load_transaction_observations(conn, row["ca"], entry_time, entry_price)
        if not observations:
            observations = load_dex_observations(conn, row["ca"], entry_time)
        trade = simulate_trade(
            ca=row["ca"],
            entry_time=entry_time,
            entry_price=entry_price,
            observations=observations,
            actual_final_pnl_pct=row["final_pnl_pct"],
            actual_peak_pnl_pct=row["peak_pnl_pct"],
        )
        if trade is not None:
            simulated.append(trade)

    print("SAFE ENTRY GRADE STATS (TIER_S ENTRY auto-grade)")
    print_stats("Observed peak", safe_peaks)
    print_stats("Observed final", safe_finals)
    if safe_peaks:
        negative = sum(1 for value in safe_peaks if value < 0)
        under_10 = sum(1 for value in safe_peaks if value < 10)
        under_20 = sum(1 for value in safe_peaks if value < 20)
        over_50 = sum(1 for value in safe_peaks if value >= 50)
        over_100 = sum(1 for value in safe_peaks if value >= 100)
        print(f"Negative peak: {negative}/{len(safe_peaks)} = {negative / len(safe_peaks) * 100:.2f}%")
        print(f"Peak < +10%: {under_10}/{len(safe_peaks)} = {under_10 / len(safe_peaks) * 100:.2f}%")
        print(f"Peak < +20%: {under_20}/{len(safe_peaks)} = {under_20 / len(safe_peaks) * 100:.2f}%")
        print(f"Peak >= +50%: {over_50}/{len(safe_peaks)} = {over_50 / len(safe_peaks) * 100:.2f}%")
        print(f"Peak >= +100%: {over_100}/{len(safe_peaks)} = {over_100 / len(safe_peaks) * 100:.2f}%")

    print("")
    print("AGGRESSIVE MOONSHOT SIMULATION (executed TIER_S positions with price observations)")
    actual_finals = [t.actual_final_pnl_pct for t in simulated if t.actual_final_pnl_pct is not None]
    actual_peaks = [t.actual_peak_pnl_pct for t in simulated if t.actual_peak_pnl_pct is not None]
    sim_finals = [t.simulated_final_pnl_pct for t in simulated]
    sim_peaks = [t.simulated_peak_pnl_pct for t in simulated]
    print_stats("Actual final", actual_finals)
    print_stats("Actual paper peak", actual_peaks)
    print_stats("Sim final", sim_finals)
    print_stats("Sim observed peak", sim_peaks)
    if simulated:
        protected_count = sum(1 for trade in simulated if trade.protected)
        tick_based = sum(1 for trade in simulated if trade.observation_source == "TRANSACTION_TICK_NORMALIZED")
        sim_wins = sum(1 for value in sim_finals if value > 0)
        actual_wins = sum(1 for value in actual_finals if value > 0)
        print(f"Protected trades: {protected_count}/{len(simulated)} = {protected_count / len(simulated) * 100:.2f}%")
        print(f"Tick-based simulations: {tick_based}/{len(simulated)} = {tick_based / len(simulated) * 100:.2f}%")
        print(f"Actual wins: {actual_wins}/{len(actual_finals)} = {actual_wins / len(actual_finals) * 100:.2f}%")
        print(f"Sim wins: {sim_wins}/{len(simulated)} = {sim_wins / len(simulated) * 100:.2f}%")

    print("")
    print("TOP OBSERVED MOONSHOT OPPORTUNITIES")
    for trade in sorted(simulated, key=lambda item: item.simulated_peak_pnl_pct, reverse=True)[:10]:
        actual = 0.0 if trade.actual_final_pnl_pct is None else trade.actual_final_pnl_pct
        print(
            f"{trade.ca} peak={trade.simulated_peak_pnl_pct:.1f}% "
            f"actual_final={actual:.1f}% sim_final={trade.simulated_final_pnl_pct:.1f}% "
            f"sim_exit={trade.simulated_exit_reason} source={trade.observation_source}"
        )

    conn.close()


if __name__ == "__main__":
    main()
