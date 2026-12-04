"""Follow stolen money from one reported payment through the accounts it moved to."""
import csv
from datetime import datetime
from pathlib import Path

# Made-up transfers. To use other data, produce a CSV with the same columns.
# shortcut: the whole file is read on every search; large data (D5 has millions of rows) needs a database indexed by sender.
SAMPLE = Path(__file__).with_name("trail_sample.csv")
LEFT_THE_BANKS = {"ATM", "CRYPTO"}  # channels after which the money cannot be frozen


def load(path: Path = SAMPLE) -> list:
    with open(path, newline="", encoding="utf-8") as f:
        return [{**row, "amount": int(row["amount"])} for row in csv.DictReader(f)]


def trace(transfers: list, ref: str):
    """Walk forward in time from payment `ref`. None if there is no such payment.

    Assumes the stolen money is the first to leave an account that received it, so the figures are estimates.
    """
    ordered = sorted(transfers, key=lambda t: t["time"])
    start = next((i for i, t in enumerate(ordered) if t["ref"] == ref), None)
    if start is None:
        return None
    first = ordered[start]
    victim, began = first["from"], datetime.fromisoformat(first["time"])
    held, hop, bank, steps = {}, {victim: 0}, {}, []
    gone = returned = 0

    for t in ordered[start:]:
        stolen = t["amount"] if t is first else min(held.get(t["from"], 0), t["amount"])
        if not stolen:
            continue
        if t is not first:
            held[t["from"]] -= stolen
        number = hop[t["from"]] + 1
        out = t["channel"] in LEFT_THE_BANKS
        if out:
            gone += stolen
        elif t["to"] == victim:
            returned += stolen
        else:
            held[t["to"]] = held.get(t["to"], 0) + stolen
            hop.setdefault(t["to"], number)
            bank[t["to"]] = t["to_bank"]
        minutes = int((datetime.fromisoformat(t["time"]) - began).total_seconds() // 60)
        steps.append({**t, "hop": number, "stolen": stolen, "minutes": minutes, "left_banks": out})

    freeze = sorted(
        ({"account": a, "bank": bank[a], "amount": v, "hop": hop[a]} for a, v in held.items() if v),
        key=lambda x: -x["amount"],
    )
    return {
        "ref": ref,
        "victim": victim,
        "time": first["time"],
        "lost": first["amount"],
        "still_held": sum(x["amount"] for x in freeze),
        "gone": gone,
        "returned": returned,
        "steps": steps,
        "freeze": freeze,
    }
