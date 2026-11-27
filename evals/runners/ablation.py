"""Ablation of the shipped retrieval pipeline (R&D question B), one component at a time.

The shipped pipeline (V8) = requirement decomposition -> hybrid (dense + BM25, RRF) over structured chunks
-> cross-encoder rerank -> corrective loop (grade, re-query when weak, refuse when none).
Each ablation removes exactly one component and keeps everything else:

  full            the shipped pipeline (same scoring as rag/variants/v8_crag.py)
  no_decomposition  one query: the whole job post, instead of one retrieval per requirement
  no_bm25           dense only (no lexical leg, no RRF)
  no_dense          BM25 only
  no_rerank         cross-encoder still GRADES (so CRAG still works) but no longer REORDERS: fusion order kept
  no_crag           no grade / re-query / refuse loop (equals V3)
  no_struct_chunks  fixed 700-char windows instead of structure-aware chunks

Results by persona and job type (same job types as rag_eval.py) go to evals/results/ablation.json,
per job to evals/results/ablation_per_job.csv.

  python -m evals.runners.ablation                 # all ablations, all personas
  python -m evals.runners.ablation --limit 40 --ablations full no_rerank
"""

from __future__ import annotations

import argparse
import csv
import json
import time
from collections import defaultdict
from dataclasses import dataclass

from evals.runners.rag_eval import PERSONAS, RES, eval_set, job_types, load_jobs, metrics
from rag.index.models import CFG, embed, rerank_scores
from rag.index.store import Hit, PortfolioIndex, get_index
from rag.variants.base import extract_requirements, job_text, merge_requirements, rrf


@dataclass(frozen=True)
class Pipeline:
    decomposition: bool = True
    dense: bool = True
    bm25: bool = True
    rerank: bool = True
    crag: bool = True
    chunks: str = "struct"  # struct | fixed


ABLATIONS: dict[str, Pipeline] = {
    "full": Pipeline(),
    "no_decomposition": Pipeline(decomposition=False),
    "no_bm25": Pipeline(bm25=False),
    "no_dense": Pipeline(dense=False),
    "no_rerank": Pipeline(rerank=False),
    "no_crag": Pipeline(crag=False),
    "no_struct_chunks": Pipeline(chunks="fixed"),
}


def candidates(index: PortfolioIndex, p: Pipeline, query: str, qvec, n: int = 20, pool: int = 25) -> list[Hit]:
    cs = index.struct if p.chunks == "struct" else index.fixed
    legs: list[list[Hit]] = []
    if p.dense:
        legs.append(cs.dense(qvec, pool))
    if p.bm25:
        legs.append(cs.lexical(query, pool))
    if not legs:
        raise ValueError("pipeline needs at least one retrieval leg")
    if len(legs) == 1:
        return legs[0][:n]
    fused = rrf([[h.chunk_id for h in leg] for leg in legs])
    by = {h.chunk_id: h for leg in legs for h in leg}
    return [Hit(c, fused[c], by[c].text, by[c].meta) for c in sorted(fused, key=lambda c: -fused[c])[:n]]


def scored(req: str, cands: list[Hit], reorder: bool, n: int = 8) -> list[Hit]:
    """Cross-encoder scores on every candidate; reorder by them only when the rerank component is on."""
    if not cands:
        return []
    s = rerank_scores(req, [c.text[:1500] for c in cands])
    out = [Hit(c.chunk_id, float(sc), c.text, c.meta) for c, sc in zip(cands, s, strict=False)]
    if reorder:
        out.sort(key=lambda h: -h.score)
    return out[:n]


def retrieve_one(index: PortfolioIndex, p: Pipeline, req: str, title: str) -> tuple[list[Hit], int]:
    good = float(CFG["rag"].get("crag_good_logit", 0.0))
    max_attempts = int(CFG["rag"].get("crag_max_attempts", 2)) if p.crag else 1
    query, attempts = req, 0
    while True:
        qv = embed([query], query=True)[0]
        hits = scored(req, candidates(index, p, query, qv, pool=25 + 15 * attempts), reorder=p.rerank)
        attempts += 1
        if not p.crag:
            return hits, attempts
        top = max((h.score for h in hits), default=-99.0)
        if top >= good:
            return [h for h in hits if h.score >= good - 2.0][:6], attempts
        if attempts >= max_attempts:
            return [], attempts  # refuse to claim
        query = f"{req} project delivered for a client"  # same deterministic rewrite as v8_crag


def retrieve(job: dict, index: PortfolioIndex, p: Pipeline, k: int = 10):
    reqs = extract_requirements(job) if p.decomposition else [job_text(job)]
    per_req, unsupported = {}, []
    for r in reqs:
        hits, _ = retrieve_one(index, p, r, job.get("title", ""))
        per_req[r] = hits
        if p.crag and not hits:
            unsupported.append(r)
    ranked, _ = merge_requirements({r: h for r, h in per_req.items() if h}, index, k)
    return ranked, unsupported


def run(names: list[str], personas: list[str], limit: int | None) -> dict:
    jobs = load_jobs()
    out: dict = {"definition": "one component removed at a time from the shipped V8 pipeline", "ablations": {}, "n_jobs": {}}
    rows = []
    for name in names:
        p = ABLATIONS[name]
        agg: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
        lat: list[float] = []
        for persona in personas:
            idx = get_index(persona)
            gold_rows = eval_set(persona, limit)
            out["n_jobs"][persona] = len(gold_rows)
            for g in gold_rows:
                job = jobs[g["job_id"]]
                t0 = time.perf_counter()
                ranked, unsupported = retrieve(job, idx, p)
                lat.append(time.perf_counter() - t0)
                m = metrics([pr for pr, _ in ranked], g["gold_evidence"])
                for jt in job_types(job, g):
                    for key in (f"{persona}|{jt}", f"ALL|{jt}"):
                        for mk, mv in m.items():
                            agg[key][mk].append(mv)
                rows.append({"ablation": name, "persona": persona, "job_id": g["job_id"], **{k: round(v, 4) for k, v in m.items()},
                             "unsupported_reqs": len(unsupported)})
        lat.sort()
        out["ablations"][name] = {
            "pipeline": p.__dict__,
            "breakdown": {k: {mk: round(sum(v) / len(v), 4) for mk, v in d.items()} | {"n": len(d["mrr"])} for k, d in sorted(agg.items())},
            "latency_s": {"p50": round(lat[len(lat) // 2], 4), "p95": round(lat[max(0, int(len(lat) * 0.95) - 1)], 4)} if lat else {},
        }
        o = out["ablations"][name]["breakdown"].get("ALL|all", {})
        print(f"{name:16s} R@5={o.get('recall@5', 0):.3f} MRR={o.get('mrr', 0):.3f} nDCG@10={o.get('ndcg@10', 0):.3f} n={o.get('n', 0)}")
    full = out["ablations"].get("full", {}).get("breakdown", {})
    if full:
        out["delta_vs_full"] = {
            name: {key: {mk: round(a["breakdown"][key][mk] - full[key][mk], 4) for mk in ("recall@5", "mrr", "ndcg@10")}
                   for key in a["breakdown"] if key in full}
            for name, a in out["ablations"].items() if name != "full"}
    RES.mkdir(parents=True, exist_ok=True)
    suffix = f"_limit{limit}" if limit else ""
    (RES / f"ablation{suffix}.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    if rows:
        with (RES / f"ablation_per_job{suffix}.csv").open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--ablations", nargs="*", default=list(ABLATIONS))
    ap.add_argument("--personas", nargs="*", default=PERSONAS)
    ap.add_argument("--limit", type=int, default=None)
    a = ap.parse_args()
    unknown = set(a.ablations) - set(ABLATIONS)
    if unknown:
        ap.error(f"unknown ablations {sorted(unknown)}; choose from {list(ABLATIONS)}")
    run(a.ablations, a.personas, a.limit)
