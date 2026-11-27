"""GitHub MCP repo ingestion against a fake get_file_contents (no network)."""

from __future__ import annotations

import json

import pytest

from rag.ingest import github
from rag.ingest.loaders import load_portfolio

TREE = {
    "/": [{"type": "file", "path": "README.md", "size": 40}, {"type": "dir", "path": "src"},
          {"type": "dir", "path": "node_modules"}, {"type": "file", "path": "logo.png", "size": 10}],
    "src": [{"type": "file", "path": "src/app.py", "size": 30}, {"type": "file", "path": "src/huge.py", "size": 10_000_000}],
    "node_modules": [{"type": "file", "path": "node_modules/x.js", "size": 5}],
}
FILES = {"README.md": "# Churn model\nCelery workers and FastAPI.", "src/app.py": "from celery import Celery\napp = Celery()\n"}


def fake_server(calls: list):
    async def call(tool: str, args: dict) -> list[dict]:
        calls.append((tool, args))
        path = args["path"]
        if path in TREE:
            return [{"type": "text", "text": json.dumps(TREE[path])}]
        return [{"type": "text", "text": "successfully downloaded"}, {"type": "resource", "uri": f"repo://{path}", "text": FILES[path]}]

    return call


async def test_fetch_walks_tree_skips_vendor_binaries_and_large_files():
    calls: list = []
    files = await github.fetch_repo("octo", "churn", fake_server(calls))
    assert set(files) == {"README.md", "src/app.py"}
    assert all(t == "get_file_contents" for t, _ in calls)
    assert not any(a["path"].startswith("node_modules") for _, a in calls)


async def test_ingest_writes_portfolio_layout_that_the_loader_reads(tmp_path):
    (tmp_path / "projects.json").write_text("[]", encoding="utf-8")
    out = await github.ingest_repo("tester", "octo", "churn", call=fake_server([]), project_title="Churn model",
                                   persona_dir=tmp_path, reindex=False)
    assert out["project"] == "gh-churn"
    docs = load_portfolio(tmp_path)
    by_type = {d.meta["type"] for d in docs if d.meta.get("project") == "gh-churn"}
    assert by_type == {"readme", "code"}
    assert all(d.meta["project_title"] == "Churn model" for d in docs)
    # re-ingesting the same repo replaces its manifest entry instead of duplicating it
    await github.ingest_repo("tester", "octo", "churn", call=fake_server([]), persona_dir=tmp_path, reindex=False)
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert len([m for m in manifest if m["project"] == "gh-churn"]) == 1


async def test_unsafe_paths_and_names_are_refused(tmp_path):
    with pytest.raises(github.GitHubIngestError):
        github.write_repo(tmp_path, "octo", "churn", {"../../evil.py": "x"})
    with pytest.raises(github.GitHubIngestError):
        github.write_repo(tmp_path, "octo/../x", "churn", {"a.py": "x"})


def test_base64_json_file_payload_is_decoded():
    import base64

    items = [{"type": "text", "text": json.dumps({"content": base64.b64encode(b"print(1)").decode(), "encoding": "base64"})}]
    assert github._file_text(items) == "print(1)"
