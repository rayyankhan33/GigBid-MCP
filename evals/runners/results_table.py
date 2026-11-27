"""Regenerate the B5 results table from committed results files (no model calls).

Columns: variant, evidence Recall@5, nDCG@10, unsupported claims per proposal (after verification),
judge score, GigSim reply rate, retrieval p95 and proposal p95 latency, cost per proposal.
Retrieval columns come from rag_variants.json; proposal columns from every proposal_eval_*.json whose
rag_variant matches (the latest-named file wins per variant unless --proposal-files pins them).
Missing measurements print as "n/m" (not measured), never as a guess.

  python -m evals.runners.results_table              # writes evals/results/results_table.md and prints it
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RES = ROOT / "evals" / "results"
LABELS = {"v0_naive": "V0 naive dense", "v1_decompose": "V1 decomposition", "v2_hybrid": "V2 hybrid", "v3_rerank": "V3 rerank",
          "v4_outcome": "V4 outcome-aware", "v5_multivector": "V5 multi-vector", "v8_crag": "V8 corrective RAG"}


def fmt(x, nd: int = 3) -> str:
    if x is None:
        return "n/m"
    return f"{x:.{nd}f}" if isinstance(x, float) else str(x)


def build(rag_file: Path, proposal_files: list[Path], shipped: str | None) -> tuple[str, list[str]]:
    rag = json.loads(rag_file.read_text(encoding="utf-8"))
    props: dict[str, tuple[Path, dict]] = {}
    for f in sorted(proposal_files):
        d = json.loads(f.read_text(encoding="utf-8"))
        props[d.get("rag_variant", "?")] = (f, d)
    cited = [str(rag_file.relative_to(ROOT).as_posix())]
    lines = ["| Variant | Evidence Recall@5 | nDCG@10 | Unsupported claims / proposal | Judge score (1-5) | GigSim reply rate "
             "| p95 retrieval (s) | p95 proposal (s) | Cost / proposal (USD) |",
             "|---|---|---|---|---|---|---|---|---|"]
    for v, x in rag["variants"].items():
        b = x["breakdown"]["ALL|all"]
        f, p = props.get(v, (None, None))
        o = (p or {}).get("overall", {})
        if f:
            cited.append(str(f.relative_to(ROOT).as_posix()))
        name = LABELS.get(v, v) + (" (ships)" if v == shipped else "")
        if v == shipped:
            name = f"**{name}**"
        lines.append(f"| {name} | {fmt(b['recall@5'])} | {fmt(b['ndcg@10'])} | {fmt(o.get('unsupported_after_per_proposal'))} | "
                     f"{fmt(o.get('judge_overall_mean'), 2)} | {fmt(o.get('reply_rate'), 2)} | {fmt(x['latency_s'].get('p95'), 2)} | "
                     f"{fmt(o.get('latency_p95_s'), 1)} | {fmt(o.get('cost_per_proposal_usd'), 4)} |")
    return "\n".join(lines), cited


def main() -> str:
    from rag.index.models import CFG

    ap = argparse.ArgumentParser()
    ap.add_argument("--rag-file", default=str(RES / "rag_variants.json"))
    ap.add_argument("--proposal-files", nargs="*", default=None)
    a = ap.parse_args()
    pf = [Path(p) for p in a.proposal_files] if a.proposal_files is not None else \
        [p for p in RES.glob("proposal_eval_*.json") if "planfirst" not in p.name]
    table, cited = build(Path(a.rag_file), pf, CFG["rag"]["variant"])
    md = table + "\n\nSources: " + ", ".join(f"`{c}`" for c in dict.fromkeys(cited)) + "\n"
    (RES / "results_table.md").write_text(md, encoding="utf-8")
    print(md)
    return md


if __name__ == "__main__":
    main()
