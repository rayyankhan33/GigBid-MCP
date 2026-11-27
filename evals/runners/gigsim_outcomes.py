"""GigSim outcome metrics (B4 "Outcome"): simulated reply and hire rate on a fixed job set,
by persona and by job category, with 95% Wilson intervals and Connects spent per reply.

Either runs the fixed job set through the real bid graph (delegates to proposal_eval, which drafts,
auto-approves inside the simulator only, submits and advances GigSim's clock), or re-aggregates an
existing proposal_eval rows file so no model calls are needed:

  MODEL_PROFILE=gemma python -m evals.runners.gigsim_outcomes --limit 10
  python -m evals.runners.gigsim_outcomes --from-rows evals/results/proposal_eval_gemma_v8_gemma_rows.jsonl

Writes evals/results/gigsim_outcomes[_<tag>].json.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RES = ROOT / "evals" / "results"
REPLIED = ("replied", "interview", "hired")


def wilson(k: int, n: int, z: float = 1.96) -> list[float] | None:
    if n == 0:
        return None
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return [round((c - h) / d, 4), round((c + h) / d, 4)]


def aggregate(rows: list[dict], jobs: dict[str, dict]) -> dict:
    def block(sub: list[dict]) -> dict:
        submitted = [r for r in sub if r.get("submitted")]
        n = len(submitted)
        replies = sum(r.get("outcome") in REPLIED for r in submitted)
        hires = sum(r.get("outcome") == "hired" for r in submitted)
        connects = sum(int(jobs.get(r["job_id"], {}).get("connects_cost") or 0) for r in submitted)
        return {"jobs": len(sub), "submitted": n, "replies": replies, "hires": hires,
                "reply_rate": round(replies / n, 4) if n else None, "reply_rate_ci95": wilson(replies, n),
                "hire_rate": round(hires / n, 4) if n else None, "hire_rate_ci95": wilson(hires, n),
                "connects_spent": connects, "connects_per_reply": round(connects / replies, 2) if replies else None}

    by_persona, by_cat = defaultdict(list), defaultdict(list)
    for r in rows:
        by_persona[r.get("persona", "?")].append(r)
        by_cat[jobs.get(r["job_id"], {}).get("category", "unknown")].append(r)
    return {"overall": block(rows), "by_persona": {k: block(v) for k, v in sorted(by_persona.items())},
            "by_category": {k: block(v) for k, v in sorted(by_cat.items())}}


def load_jobs() -> dict[str, dict]:
    return {j["job_id"]: j for j in json.loads((ROOT / "gigsim/data/jobs.json").read_text(encoding="utf-8"))}


def main(from_rows: list[str], limit: int, tag: str) -> dict:
    jobs = load_jobs()
    if from_rows:
        rows = [json.loads(line) for f in from_rows for line in Path(f).read_text(encoding="utf-8").splitlines() if line.strip()]
        source = from_rows
    else:
        from evals.runners.proposal_eval import run as proposal_run

        res = asyncio.run(proposal_run(limit=limit, tag=tag or "outcomes"))
        name = f"proposal_eval_{tag or 'outcomes'}_{res['profile']}_rows.jsonl"
        rows = [json.loads(x) for x in (RES / name).read_text(encoding="utf-8").splitlines() if x.strip()]
        source = [f"evals/results/{name}"]
    out = {"definition": "simulated client outcomes on a fixed GigSim job set; rates over submitted proposals",
           "source_rows": source, **aggregate(rows, jobs)}
    RES.mkdir(parents=True, exist_ok=True)
    (RES / f"gigsim_outcomes{'_' + tag if tag else ''}.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    o = out["overall"]
    print(f"submitted={o['submitted']} reply_rate={o['reply_rate']} {o['reply_rate_ci95']} hire_rate={o['hire_rate']} "
          f"connects/reply={o['connects_per_reply']}")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-rows", nargs="*", default=[])
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--tag", default="")
    a = ap.parse_args()
    main(a.from_rows, a.limit, a.tag)
