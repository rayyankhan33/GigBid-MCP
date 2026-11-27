"""Blind pairwise human panel (B4 "Proposal quality").

Classmates rate anonymised proposals two at a time: same job, two systems (e.g. V8 vs V0, or the two
X2 arms), randomised left/right order, no system names. One CSV per rater; the key stays with you.

  1) make the sheet from two proposal_eval rows files (proposals are paired by job_id):
     python -m evals.runners.pairwise_panel make --a evals/results/proposal_eval_gemma_v8_gemma_rows.jsonl \
         --b evals/results/proposal_eval_v0_gemma_rows.jsonl --name-a v8 --name-b v0 --raters 3
     -> evals/human_panel/sheet_rater{1..N}.csv (each rater gets their own shuffled order) + evals/human_panel/key.json

  2) raters fill the `preferred` column with 1, 2 or tie (and optionally a short reason), then:
     python -m evals.runners.pairwise_panel score
     -> evals/results/pairwise_panel.json: win rate per system, two-sided sign test (ties dropped),
        per-rater results and pairwise rater agreement (Cohen's kappa on 1/2/tie).
"""

from __future__ import annotations

import argparse
import csv
import json
import random
from collections import Counter
from itertools import combinations
from math import comb
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PANEL = ROOT / "evals" / "human_panel"
RES = ROOT / "evals" / "results"
FIELDS = ["pair_id", "job_title", "job_description", "proposal_1", "proposal_2", "preferred", "reason"]
INSTRUCTIONS = ("Read the job, then both proposals. Write 1 or 2 in `preferred` for the proposal you would more likely reply to "
                "as the client, or 'tie'. Judge relevance, specificity and credibility; ignore length unless it hurts clarity.")


def _rows(path: Path) -> dict[str, dict]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            if r.get("drafted") and r.get("text"):
                out[r["job_id"]] = r
    return out


def make(a: Path, b: Path, name_a: str, name_b: str, raters: int, seed: int = 7, max_pairs: int | None = None,
         panel_dir: Path = PANEL) -> dict:
    jobs = {j["job_id"]: j for j in json.loads((ROOT / "gigsim/data/jobs.json").read_text(encoding="utf-8"))}
    ra, rb = _rows(a), _rows(b)
    shared = sorted(set(ra) & set(rb))[: max_pairs or None]
    if not shared:
        raise SystemExit("no job has a drafted proposal in both files")
    rng = random.Random(seed)
    key: dict = {"systems": {"a": name_a, "b": name_b}, "sources": {"a": str(a), "b": str(b)}, "seed": seed, "pairs": {}}
    pairs = []
    for i, jid in enumerate(shared):
        pid = f"P{i + 1:03d}"
        a_first = rng.random() < 0.5
        key["pairs"][pid] = {"job_id": jid, "proposal_1": "a" if a_first else "b", "proposal_2": "b" if a_first else "a"}
        texts = (ra[jid]["text"], rb[jid]["text"]) if a_first else (rb[jid]["text"], ra[jid]["text"])
        pairs.append({"pair_id": pid, "job_title": jobs.get(jid, {}).get("title", ""),
                      "job_description": (jobs.get(jid, {}).get("description", ""))[:1500],
                      "proposal_1": texts[0], "proposal_2": texts[1], "preferred": "", "reason": ""})
    panel_dir.mkdir(parents=True, exist_ok=True)
    for n in range(1, raters + 1):
        order = pairs[:]
        rng.shuffle(order)
        with (panel_dir / f"sheet_rater{n}.csv").open("w", newline="", encoding="utf-8") as f:
            f.write(f"# {INSTRUCTIONS}\n")
            w = csv.DictWriter(f, fieldnames=FIELDS)
            w.writeheader()
            w.writerows(order)
    (panel_dir / "key.json").write_text(json.dumps(key, indent=2), encoding="utf-8")
    print(f"{len(pairs)} pairs -> {raters} sheets in {panel_dir}")
    return key


def read_sheet(path: Path) -> dict[str, str]:
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines(keepends=True) if not ln.startswith("#")]
    out = {}
    for r in csv.DictReader(lines):
        v = (r.get("preferred") or "").strip().lower()
        if v in ("1", "2", "tie"):
            out[r["pair_id"]] = v
    return out


def sign_test(wins: int, losses: int) -> float | None:
    """Exact two-sided binomial sign test, p = 0.5, ties excluded."""
    n = wins + losses
    if n == 0:
        return None
    k = min(wins, losses)
    p = sum(comb(n, i) for i in range(k + 1)) / 2 ** n * 2
    return round(min(1.0, p), 4)


def cohen_kappa(x: list[str], y: list[str]) -> float | None:
    if not x:
        return None
    labels = sorted(set(x) | set(y))
    po = sum(a == b for a, b in zip(x, y, strict=True)) / len(x)
    cx, cy = Counter(x), Counter(y)
    pe = sum(cx[lab] * cy[lab] for lab in labels) / len(x) ** 2
    return round((po - pe) / (1 - pe), 4) if pe < 1 else 1.0


def score(panel_dir: Path = PANEL, results_dir: Path = RES) -> dict:
    key = json.loads((panel_dir / "key.json").read_text(encoding="utf-8"))
    sa, sb = key["systems"]["a"], key["systems"]["b"]
    sheets = sorted(panel_dir.glob("sheet_rater*.csv"))
    votes: dict[str, dict[str, str]] = {}  # rater -> pair -> "a" | "b" | "tie"
    for s in sheets:
        raw = read_sheet(s)
        votes[s.stem] = {pid: ("tie" if v == "tie" else key["pairs"][pid][f"proposal_{v}"]) for pid, v in raw.items() if pid in key["pairs"]}

    def tally(vs: list[str]) -> dict:
        c = Counter(vs)
        decided = c["a"] + c["b"]
        return {f"{sa}_wins": c["a"], f"{sb}_wins": c["b"], "ties": c["tie"], "votes": len(vs),
                f"{sa}_win_rate_excl_ties": round(c["a"] / decided, 4) if decided else None,
                "sign_test_p": sign_test(c["a"], c["b"])}

    all_votes = [v for r in votes.values() for v in r.values()]
    # majority per pair (pairs where raters split evenly count as a tie)
    majority = []
    for pid in key["pairs"]:
        c = Counter(r[pid] for r in votes.values() if pid in r)
        if c:
            top = c.most_common()
            majority.append("tie" if len(top) > 1 and top[0][1] == top[1][1] else top[0][0])
    agreement = {}
    for r1, r2 in combinations(sorted(votes), 2):
        common = sorted(set(votes[r1]) & set(votes[r2]))
        agreement[f"{r1}~{r2}"] = {"n": len(common), "kappa": cohen_kappa([votes[r1][p] for p in common], [votes[r2][p] for p in common])}
    out = {"systems": key["systems"], "pairs": len(key["pairs"]), "raters": len(votes),
           "all_votes": tally(all_votes), "pair_majority": tally(majority),
           "per_rater": {r: tally(list(v.values())) for r, v in votes.items()}, "rater_agreement": agreement,
           "note": "a = " + sa + ", b = " + sb + "; order was randomised per pair and per rater; raters never saw system names"}
    results_dir.mkdir(parents=True, exist_ok=True)
    (results_dir / "pairwise_panel.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(json.dumps(out["pair_majority"], indent=2))
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("make")
    m.add_argument("--a", required=True, type=Path)
    m.add_argument("--b", required=True, type=Path)
    m.add_argument("--name-a", default="a")
    m.add_argument("--name-b", default="b")
    m.add_argument("--raters", type=int, default=3)
    m.add_argument("--max-pairs", type=int, default=None)
    m.add_argument("--seed", type=int, default=7)
    sub.add_parser("score")
    a = ap.parse_args()
    if a.cmd == "make":
        make(a.a, a.b, a.name_a, a.name_b, a.raters, a.seed, a.max_pairs)
    else:
        score()
