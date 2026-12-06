"""The 错题本: what a student's past problems say about where they are weak.

Everything here is plain arithmetic over saved sessions; no model is called.

Outcome of one finished problem:
  independent  solved with no hints (or a written solution marked at full marks)
  helped       solved, but with hints (or marked at 60% or more)
  revealed     the student looked at the answer (or was marked below 60%)
Weak points are the 考点 (taken from the solver's solution) with the worst record.
A problem that was helped or revealed comes back for a re-do after a day, then
after four more; two independent solves in a row retire it.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional, Sequence

DAY = 86400.0


def outcome(entry: Dict[str, Any]) -> str:
    if entry["solved"]:
        return "independent" if entry["hints_used"] == 0 else "helped"
    if entry["revealed"]:
        return "revealed"
    score = entry.get("score")
    if score and score.get("full"):
        return "helped" if score["got"] / score["full"] >= 0.6 else "revealed"
    return "open"


def split_points(text: str) -> List[str]:
    """The solver writes 考点 as one line separated by 、"""
    parts = [p.strip(" 。.;；") for p in text.replace("，", "、").replace(",", "、").split("、")]
    return [p for p in parts if p][:4]


def weak_points(entries: Sequence[Dict[str, Any]], limit: int = 8) -> List[Dict[str, Any]]:
    table: Dict[str, Dict[str, Any]] = {}
    for entry in entries:  # newest first
        result = outcome(entry)
        if result == "open":
            continue
        for point in split_points(entry["points"]):
            row = table.setdefault(point, {
                "point": point, "module": entry["module"], "difficulty": entry["difficulty"],
                "independent": 0, "helped": 0, "revealed": 0, "marks": [], "latest": entry["created"],
            })
            row[result] += 1
            row["marks"].append(result)
    rows = []
    for row in table.values():
        row["score"] = 2 * row["revealed"] + row["helped"] - row["independent"]
        row["marks"] = list(reversed(row["marks"]))[-10:]  # oldest to newest, last ten
        if row["score"] > 0:
            rows.append(row)
    rows.sort(key=lambda r: (-r["score"], -r["latest"]))
    return rows[:limit]


def due_for_redo(entries: Sequence[Dict[str, Any]], intervals_days: Sequence[float], now: Optional[float] = None) -> List[Dict[str, Any]]:
    now = time.time() if now is None else now
    by_root: Dict[str, List[Dict[str, Any]]] = {}
    for entry in entries:
        if outcome(entry) != "open":
            by_root.setdefault(entry.get("key") or entry["redo_of"] or entry["id"], []).append(entry)
    due = []
    for root, attempts in by_root.items():
        attempts.sort(key=lambda e: e["created"])
        results = [outcome(e) for e in attempts]
        if all(r == "independent" for r in results):
            continue  # never needed help: nothing to review
        streak = 0
        for result in reversed(results):
            if result != "independent":
                break
            streak += 1
        if streak >= len(intervals_days):
            continue  # retired
        last = attempts[-1]
        due_at = last["created"] + intervals_days[streak] * DAY
        if now >= due_at:
            due.append({
                "id": attempts[0]["id"], "title": attempts[0]["title"], "module": attempts[0]["module"],
                "attempts": len(attempts), "last_outcome": results[-1],
                "days_since": int((now - last["created"]) // DAY),
            })
    due.sort(key=lambda d: -d["days_since"])
    return due


def summarize(entries: Sequence[Dict[str, Any]], intervals_days: Sequence[float]) -> Dict[str, Any]:
    totals = {"independent": 0, "helped": 0, "revealed": 0, "open": 0}
    for entry in entries:
        totals[outcome(entry)] += 1
    listed = []
    for entry in entries[:60]:
        item = dict(entry)
        item["outcome"] = outcome(entry)
        listed.append(item)
    return {
        "totals": totals,
        "weak_points": weak_points(entries),
        "due": due_for_redo(entries, intervals_days),
        "entries": listed,
    }
