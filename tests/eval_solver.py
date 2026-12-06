#!/usr/bin/env python3
"""How often does the hidden solver get the right answer?

Runs the solver (prompts/solver.md) on every problem in tests/problems.json,
then asks the fast model to judge whether its 【答案】 matches the reference
answer. Needs DEEPSEEK_API_KEY in .env and spends real tokens.

    python3 tests/eval_solver.py                 all problems
    python3 tests/eval_solver.py --only seq      ids containing "seq"
    python3 tests/eval_solver.py --model deepseek-flash --effort low
                                                 test another model or effort, for
                                                 example the one that writes instant answers
    python3 tests/eval_solver.py --mock          plumbing check, no key, no network

The full solutions are written to data/eval/<time>.md so the misses can be read.
Add your own problems to tests/problems.json: the more real Gaokao problems with
known answers in there, the more this number means.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tutor.agent import Agent, parse_solution  # noqa: E402
from tutor.config import Settings, estimate_cost_usd  # noqa: E402
from tutor.llm import DeepSeek, LLMError  # noqa: E402
from tutor.store import Session, Store  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", help="run only problems whose id contains this text")
    parser.add_argument("--mock", action="store_true", help="use the scripted stand-in instead of DeepSeek")
    parser.add_argument("--model", help="model to test instead of SOLVER_MODEL")
    parser.add_argument("--effort", help="thinking effort to test instead of SOLVER_EFFORT (low | high | max)")
    args = parser.parse_args()

    settings = Settings()
    if args.model:
        settings.solver_model = args.model
    if args.effort:
        settings.solver_effort = args.effort
    if args.mock:
        from tutor.mock_upstream import start_mock

        _, settings.base_url = start_mock(delay=0)
        settings.api_key = "demo"
    elif not settings.api_key:
        sys.exit("No DEEPSEEK_API_KEY in .env. Add one, or run with --mock to check the plumbing.")

    llm = DeepSeek(settings.api_key, settings.base_url, settings.request_timeout)
    agent = Agent(settings, Store(settings.data_dir / "eval"), llm)
    judge_prompt = (settings.prompts_dir / "judge.md").read_text(encoding="utf-8").strip()

    problems = json.loads((ROOT / "tests" / "problems.json").read_text(encoding="utf-8"))
    if args.only:
        problems = [p for p in problems if args.only in p["id"]]
    if not problems:
        sys.exit("No problems matched.")

    tally = Session("eval", "eval", "")  # only used to add up token usage
    report = ["# Solver evaluation", "", "solver: %s (effort %s)" % (settings.solver_model, settings.solver_effort), ""]
    right = 0
    print("%-24s %-8s %6s  %s" % ("problem", "verdict", "secs", "solver's confidence"))
    for item in problems:
        started = time.time()
        usage = {}
        try:
            solution = agent.solve_text(item["problem"], usage)
            tally.add_usage(settings.solver_model, usage)
            answer = parse_solution(solution).get("答案", "") or solution[-600:]
            judge_usage = {}
            verdict_text = llm.complete(
                [
                    {"role": "system", "content": judge_prompt},
                    {"role": "user", "content": "【题目】\n%s\n\n【标准答案】\n%s\n\n【待判答案】\n%s" % (item["problem"], item["answer"], answer)},
                ],
                settings.tutor_model, thinking=True, effort="low", usage=judge_usage,
            )
            tally.add_usage(settings.tutor_model, judge_usage)
            first_line = verdict_text.splitlines()[0] if verdict_text else ""
            verdict = "wrong" if "不一致" in first_line else ("right" if "一致" in first_line else "unclear")
        except LLMError as err:
            solution, verdict_text, verdict = "", err.message_zh, "error"
        seconds = time.time() - started
        right += verdict == "right"
        confidence = parse_solution(solution).get("把握", "-")
        print("%-24s %-8s %6.1f  %s" % (item["id"], verdict, seconds, confidence))
        report += ["## %s: %s" % (item["id"], verdict), "", item["problem"], "", "**Reference answer:** " + item["answer"], "",
                   "**Judge:** " + verdict_text.replace("\n", " "), "", solution, ""]

    cost = estimate_cost_usd(tally.usage)
    summary = "%d of %d right" % (right, len(problems))
    if cost is not None:
        summary += ", about $%.4f at off-peak prices" % cost
    print("\n" + summary)
    if args.mock:
        print("(--mock: the stand-in only knows one problem, so this number means nothing.)")

    out_dir = settings.data_dir / "eval"
    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / (time.strftime("%Y%m%d-%H%M%S") + ".md")
    out.write_text("\n".join(report + ["", summary, ""]), encoding="utf-8")
    print("Full solutions: " + str(out))


if __name__ == "__main__":
    main()
