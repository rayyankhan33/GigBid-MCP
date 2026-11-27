"""Repo ingestion through the official GitHub MCP server (A5, B1).

GigBid never clones or scrapes GitHub: it asks GitHub's own MCP server (`GITHUB_MCP_URL`, default
https://api.githubcopilot.com/mcp/) for a repo's README and code files with the read-only tool
`get_file_contents`, authenticated with a fine-grained, read-only `GITHUB_MCP_TOKEN`. Only tools in
`tool_allowlist.github_ingest` (agent/config.yaml) may be called.

Files land in the persona's portfolio folder with the same layout as the provided repos
(data/personas/<persona>/repos/<repo>/...), a manifest entry and a projects.json entry, then the
index is refreshed incrementally (only new chunks are embedded).

  python -m rag.ingest.github --persona ml_engineer --owner octocat --repo hello-world
  POST /portfolio/github {"owner": "...", "repo": "...", "project_title": "..."}   (apps/api/routers/settings.py)

Repo text is untrusted evidence: it is indexed as data and never executed or followed as instructions.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import re
from collections.abc import Awaitable, Callable
from datetime import date
from pathlib import Path, PurePosixPath

from rag.ingest.loaders import CODE_EXT, CODE_NAMES

# (tool, args) -> list of MCP content items as dicts: {"type": "text", "text": ...} or {"type": "resource", "text": ..., "uri": ...}
CallTool = Callable[[str, dict], Awaitable[list[dict]]]

SKIP_DIRS = {".git", ".github", "node_modules", "dist", "build", "vendor", "__pycache__", ".venv", "venv", "site-packages", ".next"}
NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")


class GitHubIngestError(RuntimeError):
    pass


def _cfg() -> tuple[set[str], dict]:
    from agent.llm import CFG

    allowed = {q.split(".", 1)[1] for q in CFG["tool_allowlist"].get("github_ingest", []) if q.startswith("github.")}
    return allowed, CFG.get("github_ingest", {})


def mcp_caller(url: str | None = None, token: str | None = None) -> CallTool:
    """A call_tool function backed by the GitHub MCP server over Streamable HTTP."""
    from agent.llm import CFG

    srv = CFG["mcp"]["servers"]["github"]
    url = url or os.getenv(srv["url_env"], srv["default"])
    token = token or os.getenv(srv.get("token_env", "GITHUB_MCP_TOKEN"), "")
    if not token:
        raise GitHubIngestError("GITHUB_MCP_TOKEN is not set (fine-grained, read-only token for public repos)")

    async def call(tool: str, args: dict) -> list[dict]:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client

        async with streamablehttp_client(url, headers={"Authorization": f"Bearer {token}"}) as (read, write, _):
            async with ClientSession(read, write) as s:
                await s.initialize()
                res = await s.call_tool(tool, args)
        items = []
        for c in res.content:
            if getattr(c, "type", "") == "resource":
                r = c.resource
                items.append({"type": "resource", "uri": str(getattr(r, "uri", "")), "text": getattr(r, "text", None),
                              "blob": getattr(r, "blob", None)})
            else:
                items.append({"type": "text", "text": getattr(c, "text", "")})
        if res.isError:
            raise GitHubIngestError(" ".join(i.get("text") or "" for i in items)[:300])
        return items

    return call


def _listing(items: list[dict]) -> list[dict] | None:
    """A directory listing (list of {name, path, type, size}) if the response is one."""
    for it in items:
        txt = it.get("text")
        if not txt:
            continue
        try:
            data = json.loads(txt)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(data, list) and all(isinstance(x, dict) and "path" in x for x in data):
            return data
    return None


def _file_text(items: list[dict]) -> str | None:
    """File content from a get_file_contents response (embedded resource, or a JSON object with base64 content)."""
    for it in items:
        if it.get("type") == "resource":
            if it.get("text") is not None:
                return it["text"]
            if it.get("blob"):
                try:
                    return base64.b64decode(it["blob"]).decode("utf-8", errors="ignore")
                except ValueError:
                    return None
    for it in items:
        txt = it.get("text") or ""
        try:
            data = json.loads(txt)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(data, dict) and "content" in data:
            if data.get("encoding") == "base64":
                return base64.b64decode(data["content"]).decode("utf-8", errors="ignore")
            return str(data["content"])
    return None


def _wanted(path: str) -> bool:
    name = PurePosixPath(path).name
    return name.lower() == "readme.md" or PurePosixPath(path).suffix in CODE_EXT or name in CODE_NAMES


def _safe_rel(path: str) -> str:
    p = PurePosixPath(path.lstrip("/"))
    if p.is_absolute() or ".." in p.parts or not p.parts:
        raise GitHubIngestError(f"refusing unsafe path from server: {path!r}")
    return p.as_posix()


async def fetch_repo(owner: str, repo: str, call: CallTool, ref: str | None = None, max_files: int = 40,
                     max_bytes: int = 100_000, max_depth: int = 3) -> dict[str, str]:
    """Breadth-first walk of the repo through get_file_contents; returns {relative path: text}."""
    allowed, _ = _cfg()
    if "get_file_contents" not in allowed:
        raise PermissionError("github.get_file_contents is not in tool_allowlist.github_ingest")
    base = {"owner": owner, "repo": repo, **({"ref": ref} if ref else {})}
    queue: list[tuple[str, int]] = [("/", 0)]
    wanted: list[str] = []
    while queue and len(wanted) < max_files * 3:
        path, depth = queue.pop(0)
        entries = _listing(await call("get_file_contents", {**base, "path": path})) or []
        for e in sorted(entries, key=lambda x: (x.get("type") != "file", x.get("path", ""))):
            p, typ = e.get("path", ""), e.get("type")
            if typ == "dir" and depth + 1 < max_depth and PurePosixPath(p).name not in SKIP_DIRS:
                queue.append((p, depth + 1))
            elif typ == "file" and _wanted(p) and int(e.get("size") or 0) <= max_bytes:
                wanted.append(p)
    # README first, then shallow files before deep ones
    wanted.sort(key=lambda p: (PurePosixPath(p).name.lower() != "readme.md", p.count("/"), p))
    out: dict[str, str] = {}
    for p in wanted[:max_files]:
        text = _file_text(await call("get_file_contents", {**base, "path": p}))
        if text and text.strip():
            out[_safe_rel(p)] = text[:max_bytes]
    if not out:
        raise GitHubIngestError(f"no README or code files found in {owner}/{repo}")
    return out


def write_repo(persona_dir: Path, owner: str, repo: str, files: dict[str, str], project_title: str = "",
               industry: str = "", project_id: str | None = None) -> dict:
    """Write fetched files in the portfolio layout and register them in manifest.json / projects.json."""
    if not (NAME_RE.match(owner) and NAME_RE.match(repo)):
        raise GitHubIngestError("owner and repo must be plain GitHub names")
    persona_dir = Path(persona_dir)
    pid = project_id or "gh-" + re.sub(r"[^a-z0-9]+", "-", repo.lower()).strip("-")[:40]
    rdir = persona_dir / "repos" / f"gh-{owner}-{repo}".lower()
    for rel, text in files.items():
        dest = rdir / _safe_rel(rel)
        if rdir.resolve() not in dest.resolve().parents:
            raise GitHubIngestError(f"path escapes repo folder: {rel}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
    today = date.today().strftime("%Y-%m")
    rel_dir = rdir.relative_to(persona_dir).as_posix()
    mpath = persona_dir / "manifest.json"
    manifest = json.loads(mpath.read_text(encoding="utf-8")) if mpath.exists() else []
    manifest = [m for m in manifest if m.get("path") != rel_dir]
    manifest.append({"item_id": f"repo:{pid}", "type": "repo", "path": rel_dir, "project": pid, "date": today,
                     "client_industry": industry or None, "source": f"github:{owner}/{repo}", "synthetic": False})
    mpath.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    ppath = persona_dir / "projects.json"
    projects = json.loads(ppath.read_text(encoding="utf-8")) if ppath.exists() else []
    if not any(p.get("id") == pid for p in projects):
        projects.append({"id": pid, "title": project_title or f"{owner}/{repo}", "date": today, "industry": industry or None,
                         "source": f"github:{owner}/{repo}"})
        ppath.write_text(json.dumps(projects, indent=2), encoding="utf-8")
    return {"project": pid, "path": rel_dir, "files": sorted(files)}


async def ingest_repo(persona: str, owner: str, repo: str, call: CallTool | None = None, project_title: str = "",
                      industry: str = "", ref: str | None = None, persona_dir: Path | None = None, reindex: bool = True) -> dict:
    from rag.index.store import PERSONA_DIR

    _, gcfg = _cfg()
    files = await fetch_repo(owner, repo, call or mcp_caller(), ref=ref, max_files=int(gcfg.get("max_files", 40)),
                             max_bytes=int(gcfg.get("max_file_bytes", 100_000)), max_depth=int(gcfg.get("max_depth", 3)))
    out = write_repo(persona_dir or PERSONA_DIR / persona, owner, repo, files, project_title, industry)
    if reindex and persona_dir is None:
        from rag.index.store import refresh_index

        out["chunks"] = len(refresh_index(persona).struct.chunks)
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Ingest a GitHub repo into a portfolio through the GitHub MCP server")
    ap.add_argument("--persona", required=True)
    ap.add_argument("--owner", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--title", default="")
    ap.add_argument("--industry", default="")
    ap.add_argument("--ref", default=None)
    a = ap.parse_args()
    print(json.dumps(asyncio.run(ingest_repo(a.persona, a.owner, a.repo, project_title=a.title, industry=a.industry, ref=a.ref)), indent=2))
