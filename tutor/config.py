"""Settings.

Values come from the `.env` file next to server.py; real environment variables
override it. Nothing here needs a third-party package.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, Optional

ROOT = Path(__file__).resolve().parent.parent

# USD per 1M tokens, off-peak, from https://api-docs.deepseek.com/quick_start/pricing
# (read on 2026-12-05). Peak hours (09:00-12:00 and 14:00-18:00 Beijing time on
# weekdays) cost twice as much. Only used for the cost estimate in --debug.
PRICES_USD_PER_M = {
    "deepseek-flash": {"hit": 0.003, "miss": 0.15, "out": 0.60},
    "deepseek-v4-pro": {"hit": 0.022, "miss": 0.66, "out": 1.98},
}


def load_dotenv(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


class Settings:
    def __init__(self, env: Optional[Dict[str, str]] = None) -> None:
        merged = load_dotenv(ROOT / ".env")
        merged.update(os.environ)
        if env:
            merged.update(env)

        def get(name: str, default: str) -> str:
            value = merged.get(name, "").strip()
            return value if value else default

        self.api_key = get("DEEPSEEK_API_KEY", "")
        self.base_url = get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")

        # Whose key pays for the model.
        #   server  the key above, from .env (the default)
        #   user    the free version: every student pastes their own DeepSeek key in the
        #           page and it travels with each request. The key above is then never
        #           used, so the person running the server pays no token fees.
        self.key_mode = "user" if get("KEY_MODE", "server").lower() in ("user", "own", "byok", "free") else "server"

        # The solver works the whole problem once, out of the student's sight.
        self.solver_model = get("SOLVER_MODEL", "deepseek-v4-pro")
        self.solver_effort = get("SOLVER_EFFORT", "high")  # low | high | max

        # The tutor talks to the student every turn, so it has to be quick.
        self.tutor_model = get("TUTOR_MODEL", "deepseek-flash")
        self.tutor_thinking = get("TUTOR_THINKING", "on").lower() in ("on", "1", "true", "yes")
        self.tutor_effort = get("TUTOR_EFFORT", "low")

        # Reads photos. Of DeepSeek's two models only deepseek-flash accepts images.
        self.vision_model = get("VISION_MODEL", "deepseek-flash")

        # The draft: a short solution from the fast model, started at the same moment
        # as the solver. It gives the tutor something to check against within seconds,
        # and is replaced by the solver's full solution when that arrives.
        self.draft_enabled = get("DRAFT", "on").lower() in ("on", "1", "true", "yes")
        self.draft_model = get("DRAFT_MODEL", self.tutor_model)
        self.draft_effort = get("DRAFT_EFFORT", "low")

        # Figures are drawn only when the student asks for one (看图像). The solver's
        # solution carries a description of the figure; if a student asks before the
        # solver has finished, the fast model writes a quick one for what the problem gives.
        self.figure_enabled = get("FIGURE", "on").lower() in ("on", "1", "true", "yes")

        # 批改: marking a full written solution is judged against the solver's solution,
        # so it waits for that (falling back to the draft), and thinks harder than a chat turn.
        self.grade_wait_seconds = int(get("GRADE_WAIT_SECONDS", "45"))
        self.grade_effort = get("GRADE_EFFORT", "high")

        # 错题本: days until a problem that needed help comes back for a re-do, by how
        # many times in a row it has since been solved unaided.
        self.review_intervals = [float(x) for x in get("REVIEW_INTERVAL_DAYS", "1,4").split(",") if x.strip()]

        self.app_name = get("APP_NAME", "高考数学引导老师")
        self.host = get("HOST", "127.0.0.1")
        self.port = int(get("PORT", "8000"))
        # How long a tutor reply waits for a reference (draft or full) before going on without one.
        self.reference_wait_seconds = int(get("REFERENCE_WAIT_SECONDS", "6"))

        # The answer service. 看答案 never waits: if the solver has not finished, the
        # fast model writes the answer itself at this effort, and the solver's solution
        # is used afterwards to check it (and correct it if the two disagree).
        self.answer_effort = get("ANSWER_EFFORT", "low")  # low | high | max
        # Hard problems have taken the solver over four minutes, so the check waits a long time.
        self.verify_wait_seconds = int(get("VERIFY_WAIT_SECONDS", "300"))
        # on = the answer button unlocks only after one written step or two hints.
        self.reveal_lock = get("REVEAL_LOCK", "off").lower() in ("on", "1", "true", "yes")
        # Longest silence allowed on a model connection before giving up.
        self.request_timeout = int(get("REQUEST_TIMEOUT_SECONDS", "120"))
        self.data_dir = Path(get("DATA_DIR", str(ROOT / "data")))
        self.prompts_dir = ROOT / "prompts"
        self.public_dir = ROOT / "public"
        self.demo = False
        self.debug = False


def estimate_cost_usd(usage: Dict[str, Dict[str, int]]) -> Optional[float]:
    """Off-peak cost of a session's token usage, or None if a model has no listed price."""
    total = 0.0
    for model, u in usage.items():
        price = PRICES_USD_PER_M.get(model)
        if price is None:
            return None
        hit = u.get("cache_hit", 0)
        miss = max(u.get("prompt", 0) - hit, 0)
        total += (hit * price["hit"] + miss * price["miss"] + u.get("completion", 0) * price["out"]) / 1e6
    return round(total, 5)
