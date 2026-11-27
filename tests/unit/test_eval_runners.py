"""Pure-logic checks for the evaluation runners (no models, no network)."""

from __future__ import annotations

import csv
import json

from evals.runners import gigsim_outcomes, pairwise_panel
from evals.runners.ablation import ABLATIONS


def test_each_ablation_removes_exactly_one_component():
    full = ABLATIONS["full"].__dict__
    for name, p in ABLATIONS.items():
        if name == "full":
            continue
        diff = [k for k, v in p.__dict__.items() if v != full[k]]
        assert len(diff) == 1, (name, diff)


def test_wilson_interval_and_outcome_aggregation():
    assert gigsim_outcomes.wilson(0, 0) is None
    lo, hi = gigsim_outcomes.wilson(3, 10)
    assert lo < 0.3 < hi
    jobs = {"j1": {"category": "web", "connects_cost": 10}, "j2": {"category": "web", "connects_cost": 6},
            "j3": {"category": "ml", "connects_cost": 4}}
    rows = [{"job_id": "j1", "persona": "p", "submitted": True, "outcome": "replied"},
            {"job_id": "j2", "persona": "p", "submitted": True, "outcome": "ignored"},
            {"job_id": "j3", "persona": "p", "submitted": False}]
    out = gigsim_outcomes.aggregate(rows, jobs)
    assert out["overall"]["submitted"] == 2 and out["overall"]["reply_rate"] == 0.5
    assert out["overall"]["connects_per_reply"] == 16
    assert out["by_category"]["ml"]["reply_rate"] is None


def test_sign_test_and_kappa():
    assert pairwise_panel.sign_test(0, 0) is None
    assert pairwise_panel.sign_test(5, 5) == 1.0
    assert pairwise_panel.sign_test(10, 0) < 0.01
    assert pairwise_panel.cohen_kappa(["a", "b", "a"], ["a", "b", "a"]) == 1.0


def test_panel_roundtrip_is_blind_and_scores_correctly(tmp_path):
    def rows(tag):
        return "\n".join(json.dumps({"job_id": j, "drafted": True, "text": f"{tag} proposal for {j}"}) for j in ("j-00001", "j-00002", "j-00003"))

    (tmp_path / "a.jsonl").write_text(rows("SYSTEM_A"), encoding="utf-8")
    (tmp_path / "b.jsonl").write_text(rows("SYSTEM_B"), encoding="utf-8")
    panel = tmp_path / "panel"
    key = pairwise_panel.make(tmp_path / "a.jsonl", tmp_path / "b.jsonl", "v8", "v0", raters=2, panel_dir=panel)
    for sheet in panel.glob("sheet_rater*.csv"):
        text = sheet.read_text(encoding="utf-8")
        assert "v8" not in text.split("\n", 1)[1] and "v0" not in text.split("\n", 1)[1]
        lines = [ln for ln in text.splitlines(keepends=True) if not ln.startswith("#")]
        filled = []
        for r in csv.DictReader(lines):
            # every rater prefers whichever side holds SYSTEM_A
            r["preferred"] = "1" if "SYSTEM_A" in r["proposal_1"] else "2"
            filled.append(r)
        with sheet.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=pairwise_panel.FIELDS)
            w.writeheader()
            w.writerows(filled)
    out = pairwise_panel.score(panel, results_dir=tmp_path / "res")
    assert len(key["pairs"]) == 3
    assert out["pair_majority"]["v8_wins"] == 3 and out["pair_majority"]["v0_wins"] == 0
    assert all(a["kappa"] == 1.0 for a in out["rater_agreement"].values())
