"""`make demo`: one GigSim job end to end in a single process, printed to the terminal.

Runs the real bid graph (parallel analysis, decision, pricing, writer, claim verification, critic,
compliance) against an in-process GigSim and in-memory MCP servers, stops at the approval interrupt,
and prints the draft with the evidence behind each claim and the dry_run preview. Nothing is
submitted unless --approve is passed (then it is submitted to the in-process simulator only).

  MODEL_PROFILE=fake python scripts/demo.py                    # offline, deterministic
  MODEL_PROFILE=gemma python scripts/demo.py --persona data_analyst --job j-00401
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("MODEL_PROFILE", "fake")
os.environ.setdefault("MCP_TRANSPORT", "inproc")
os.environ.setdefault("GIGSIM_ERROR_RATE", "0")
os.environ.setdefault("GIGSIM_RATE_LIMIT", "100000")
os.environ.setdefault("MARKETPLACE_RPM", "100000")


def first_bid_job(persona: str) -> str:
    rows = [json.loads(x) for x in (ROOT / f"evals/datasets/dev/{persona}.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    return next(r["job_id"] for r in rows if r["decision"] == "bid" and not r["is_duplicate"])


async def main(persona: str, job_id: str | None, approve: bool) -> None:
    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.types import Command

    from agent.graphs.bid_graph import build_bid_graph
    from evals.runners.decision_eval import setup_inprocess_gigsim

    setup_inprocess_gigsim()
    job_id = job_id or first_bid_job(persona)
    profile = json.loads((ROOT / f"data/personas/{persona}/profile.json").read_text(encoding="utf-8"))
    graph = build_bid_graph(checkpointer=InMemorySaver())
    tid = f"demo:{persona}:{job_id}"
    cfg = {"configurable": {"thread_id": tid}, "recursion_limit": 60}
    print(f"[{os.environ['MODEL_PROFILE']}] {persona} / {job_id}")
    async for upd in graph.astream({"thread_id": tid, "user_id": f"demo-{persona}", "account": persona, "job": {"job_id": job_id},
                                    "profile": profile, "skip_dedup": True}, cfg, stream_mode="updates"):
        for node in upd:
            print(f"  -> {node}")
    snap = await graph.aget_state(cfg)
    st = snap.values
    dec = st.get("decision") or {}
    print(f"\ndecision: {dec.get('action')}  reasons: {dec.get('reasons')}")
    if not snap.next:
        print(f"no approval needed (status {st.get('status')})")
        return
    text = (st.get("compliance_verdict") or {}).get("fixed_text") or (st.get("draft") or {}).get("cover_letter_verified", "")
    print(f"price: {(st.get('price') or {}).get('amount')}  compliance: {(st.get('compliance_verdict') or {}).get('status')}\n")
    print(text)
    print("\nclaims -> evidence:")
    for c in (st.get("verification") or {}).get("claims", [])[:12]:
        print(f"  [{c.get('label')}] {c.get('claim', '')[:90]} -> {c.get('evidence_ids', [])[:2]}")
    if snap.tasks and snap.tasks[0].interrupts:
        preview = snap.tasks[0].interrupts[0].value.get("dry_run")
        print(f"\ndry_run preview: {json.dumps(preview, default=str)[:400]}")
    if approve:
        async for _ in graph.astream(Command(resume={"action": "approve", "user_id": "demo"}), cfg, stream_mode="updates"):
            pass
        print(f"\nsubmitted to the in-process simulator: {(await graph.aget_state(cfg)).values.get('submission')}")
    else:
        print("\nwaiting for approval (pass --approve to submit to the in-process simulator)")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--persona", default="ml_engineer")
    ap.add_argument("--job", default=None)
    ap.add_argument("--approve", action="store_true")
    a = ap.parse_args()
    asyncio.run(main(a.persona, a.job, a.approve))
