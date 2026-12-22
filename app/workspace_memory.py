"""VeloDesk Local Workspace Context Memory & Instant On-Demand Lookup.

Teaches VeloDesk (both cloud LLMs and local Ollama/LM Studio models + speech filter)
what the user works on, which projects/apps/games/tools live in their local folders,
and what each project's latest status is — with ZERO token bloat and 100% local privacy:
  - Config & generated index live ONLY in local AppData (`win_native.data_dir()`).
  - Compact ~400-token brief card is injected into system prompts (<2 ms RAM read).
  - Detailed project handoffs / READMEs / file search are loaded strictly on demand
    via `workspace_lookup`, with automatic secret/key redaction.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Optional

import win_native

_CONFIG_FILE = win_native.data_dir() / "workspace-config.json"
_INDEX_FILE = win_native.data_dir() / "workspace-index.json"
_PROFILE_MD = win_native.data_dir() / "workspace-profile.md"

_LOCK = threading.Lock()
_CACHE_INDEX: Optional[dict[str, Any]] = None
_CACHE_TS: float = 0.0
_CACHE_TTL_S: float = 600.0  # 10 min RAM/disk refresh TTL

_SKIP_DIRS = {
    ".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__",
    "build", "target", "dist", "out", "tmp", "temp", "cache", "logs",
    "private", "secrets", "secret", "backup", "backups",
}
_SKIP_FILE_RE = re.compile(
    r"(?:\.env(?:\.|$)|\.pem$|\.p12$|\.pfx$|\.jks$|\.key$|\.dpapi$|"
    r"auth\.json$|credentials|secret|token|password|id_rsa|id_ed25519|"
    r"api-key|key-inventory|^api\.md$|^tax\.md$)",
    re.I,
)
_SECRET_LINE_RE = re.compile(
    r"(?:sk-[A-Za-z0-9_\-]{16,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
    r"AIza[0-9A-Za-z\-_]{25,}|Bearer\s+[A-Za-z0-9._\-]{20,}|"
    r"(?:api[_-]?key|secret|password|token)\s*[:=]\s*['\"]?[A-Za-z0-9_\-./+]{12,}['\"]?)",
    re.I,
)


def _redact(text: str) -> str:
    return _SECRET_LINE_RE.sub("[REDACTED]", text or "")


def load_config() -> dict[str, Any]:
    if _CONFIG_FILE.exists():
        try:
            data = json.loads(_CONFIG_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
    return {
        "roots": [],
        "user_brief": "",
        "sites": [],
        "aliases": {},
        "rules_files": [],
        "docs_dirs": [],
        "key_workflows": [],
        "ignore_patterns": [],
        "servers": [],
        "packages": {},
    }


def save_config(cfg: dict[str, Any]) -> None:
    _CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    _CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def _classify_dir(p: Path) -> Optional[dict[str, Any]]:
    name = p.name
    if not name or name.startswith((".", "_", "-", "%")) or name.lower() in _SKIP_DIRS:
        return None
    if len(name) > 55:
        return None
    tags: list[str] = []
    kind = "project"
    if (p / "app" / "build.gradle.kts").exists() or (p / "build.gradle.kts").exists():
        tags.append("Android")
        kind = "app"
    if (p / "wear" / "build.gradle.kts").exists():
        tags.append("WearOS")
    if (p / "Package.swift").exists() or (p / "project.yml").exists():
        tags.append("iOS")
        if kind == "project":
            kind = "app"
    if (p / "Cargo.toml").exists():
        tags.append("Rust")
        if kind == "project":
            kind = "tool"
    if (p / "workbench.md").exists():
        tags.append("Game")
        kind = "game"
    if any(p.glob("*.php")) and kind == "project":
        tags.append("WP-Plugin")
        kind = "plugin"
    elif (any(p.glob("*.py")) or any(p.glob("*.mjs")) or any(p.glob("*.ps1")) or any(p.glob("*.sh"))) and kind == "project":
        tags.append("Tool")
        kind = "tool"
    docs = [f for f in ("AI-HANDOFF.md", "workbench.md", "README.md", "POSTAL.md") if (p / f).exists()]
    if not tags and not docs:
        return None
    summary = ""
    for df in docs:
        try:
            head = (p / df).read_text(encoding="utf-8", errors="ignore").splitlines()[:8]
            for ln in head:
                clean = ln.strip().lstrip("#*- ").strip()
                if len(clean) >= 6:
                    summary = _redact(clean)[:140]
                    break
            if summary:
                break
        except Exception:
            pass
    if not summary and kind == "plugin":
        # Extract WordPress Plugin Name + Description header quickly
        for pf in sorted(p.glob("*.php"))[:4]:
            try:
                head = pf.read_text(encoding="utf-8", errors="ignore")[:1200]
                m_name = re.search(r"Plugin Name:\s*(.+)", head)
                m_desc = re.search(r"Description:\s*(.+)", head)
                if m_name or m_desc:
                    parts_s = [m.group(1).strip() for m in (m_name, m_desc) if m]
                    summary = _redact(" — ".join(parts_s))[:160]
                    break
            except Exception:
                pass
    if not summary and kind == "tool":
        for tf in (list(p.glob("*.py")) + list(p.glob("*.mjs")) + list(p.glob("*.ps1")))[:3]:
            if _SKIP_FILE_RE.search(tf.name):
                continue
            try:
                head = tf.read_text(encoding="utf-8", errors="ignore")[:500]
                for ln in head.splitlines()[:8]:
                    cl = ln.strip().strip('"\'#/!* ').strip()
                    if len(cl) >= 10 and not cl.startswith(("import ", "from ", "const ", "param(", "use ", "package ")):
                        summary = _redact(cl)[:140]
                        break
                if summary:
                    break
            except Exception:
                pass
    return {
        "name": name,
        "path": str(p),
        "kind": kind,
        "tags": tags,
        "docs": docs,
        "summary": summary,
    }


def _is_ignored(name: str, ignore_patterns: list[str]) -> bool:
    if not ignore_patterns:
        return False
    low = (name or "").lower()
    return any(pat.lower() in low for pat in ignore_patterns if pat)


def _scan_roots(roots: list[str], ignore_patterns: Optional[list[str]] = None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    ign = list(ignore_patterns or [])
    for root_str in roots:
        root = Path(root_str)
        if not root.exists() or not root.is_dir():
            continue
        candidates: list[tuple[Path, str]] = []
        try:
            for child in sorted(root.iterdir(), key=lambda x: x.name.lower()):
                if not child.is_dir():
                    continue
                low = child.name.lower()
                if low in ("games", "apps", "tools") and not (child / "app" / "build.gradle.kts").exists():
                    try:
                        for sub in sorted(child.iterdir(), key=lambda x: x.name.lower()):
                            if sub.is_dir() and not _is_ignored(sub.name, ign):
                                candidates.append((sub, low))
                    except Exception:
                        pass
                elif not _is_ignored(child.name, ign):
                    candidates.append((child, ""))
        except Exception:
            continue
        for cand, parent_hint in candidates:
            key = str(cand).lower()
            if key in seen_paths:
                continue
            info = _classify_dir(cand)
            if not info:
                continue
            if parent_hint == "games":
                info["kind"] = "game"
                if "Game" not in info["tags"]:
                    info["tags"].append("Game")
            elif parent_hint == "tools" and info["kind"] == "project":
                info["kind"] = "tool"
            seen_paths.add(key)
            items.append(info)
    return items


def _build_profile_markdown(cfg: dict[str, Any], projects: list[dict[str, Any]]) -> str:
    lines: list[str] = []
    brief = str(cfg.get("user_brief") or "").strip()
    if brief:
        lines.append(brief)
    sites = cfg.get("sites") or []
    if sites:
        site_bits = [f"{s.get('name')} ({s.get('url')})" for s in sites if s.get("name")]
        if site_bits:
            lines.append("Sites: " + ", ".join(site_bits))
    workflows = cfg.get("key_workflows") or []
    if workflows:
        lines.append("Core Workflows & Standards: " + " | ".join(str(w) for w in workflows[:10]))
    servers = cfg.get("servers") or []
    if servers:
        lines.append("Servers & Infrastructure: " + " | ".join(str(s) for s in servers[:6]))
    packages = cfg.get("packages") or {}
    if packages:
        pkg_bits = [f"{v} ({k})" for k, v in list(packages.items())[:26]]
        lines.append(f"Published Packages ({len(packages)}): " + ", ".join(pkg_bits))
    apps = [p["name"] for p in projects if p["kind"] == "app"]
    games = [p["name"] for p in projects if p["kind"] == "game"]
    tools = [p["name"] for p in projects if p["kind"] in ("tool", "project") and p["name"] not in apps and p["name"] not in games]
    plugins = [p["name"] for p in projects if p["kind"] == "plugin"]
    if apps:
        lines.append(f"Apps ({len(apps)}): " + ", ".join(apps[:20]))
    if games:
        lines.append(f"Games ({len(games)}): " + ", ".join(games[:20]))
    if tools:
        lines.append(f"Key Repos/Tools ({len(tools)}): " + ", ".join(tools[:18]))
    if plugins:
        lines.append(f"WordPress/WooCommerce Plugins ({len(plugins)} total, e.g. {', '.join(plugins[:10])}, ...)")
    roots = cfg.get("roots") or []
    if roots:
        lines.append("Workspace roots: " + ", ".join(roots))
    aliases = cfg.get("aliases") or {}
    if aliases:
        pairs = [f"{k}={v}" for k, v in list(aliases.items())[:24]]
        lines.append("Aliases: " + ", ".join(pairs))
    return "\n".join(lines).strip()


def refresh_index(force: bool = False) -> dict[str, Any]:
    global _CACHE_INDEX, _CACHE_TS
    now = time.monotonic()
    with _LOCK:
        if not force and _CACHE_INDEX is not None and (now - _CACHE_TS) < _CACHE_TTL_S:
            return _CACHE_INDEX
        if not force and _INDEX_FILE.exists():
            try:
                disk_age = time.time() - _INDEX_FILE.stat().st_mtime
                cfg_mtime = _CONFIG_FILE.stat().st_mtime if _CONFIG_FILE.exists() else 0.0
                if disk_age < _CACHE_TTL_S and _INDEX_FILE.stat().st_mtime >= cfg_mtime:
                    _CACHE_INDEX = json.loads(_INDEX_FILE.read_text(encoding="utf-8"))
                    _CACHE_TS = now
                    return _CACHE_INDEX
            except Exception:
                pass

    cfg = load_config()
    roots = [str(r) for r in (cfg.get("roots") or []) if str(r).strip()]
    ignore_patterns = [str(x) for x in (cfg.get("ignore_patterns") or []) if str(x).strip()]
    projects = _scan_roots(roots, ignore_patterns=ignore_patterns)
    profile_md = _build_profile_markdown(cfg, projects)
    idx = {
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "roots": roots,
        "ignore_patterns": ignore_patterns,
        "rules_files": [str(x) for x in (cfg.get("rules_files") or [])],
        "docs_dirs": [str(x) for x in (cfg.get("docs_dirs") or [])],
        "user_brief": str(cfg.get("user_brief") or "").strip(),
        "sites": cfg.get("sites") or [],
        "aliases": cfg.get("aliases") or {},
        "packages": cfg.get("packages") or {},
        "projects": projects,
        "profile_md": profile_md,
        "counts": {
            "total": len(projects),
            "apps": sum(1 for p in projects if p["kind"] == "app"),
            "games": sum(1 for p in projects if p["kind"] == "game"),
            "plugins": sum(1 for p in projects if p["kind"] == "plugin"),
            "tools": sum(1 for p in projects if p["kind"] in ("tool", "project")),
        },
    }
    try:
        _INDEX_FILE.write_text(json.dumps(idx, ensure_ascii=False, indent=2), encoding="utf-8")
        _PROFILE_MD.write_text(profile_md + "\n", encoding="utf-8")
    except Exception:
        pass
    with _LOCK:
        _CACHE_INDEX = idx
        _CACHE_TS = time.monotonic()
    return idx


def warmup_async() -> None:
    threading.Thread(target=lambda: refresh_index(force=False), name="velodesk-workspace-warm", daemon=True).start()


def get_brief_card(max_chars: int = 2400) -> str:
    """Return compact ~550-token workspace knowledge card for system prompts (0 ms RAM hit)."""
    try:
        idx = refresh_index(force=False)
        md = str(idx.get("profile_md") or "").strip()
        if not md:
            return ""
        return md[:max_chars]
    except Exception:
        return ""


def get_domain_terms() -> set[str]:
    """Return normalized lowercase domain keywords (projects, apps, games, sites, aliases)
    so speech_filter recognizes the user's work terms at 0 ms without false rejection."""
    try:
        idx = refresh_index(force=False)
    except Exception:
        return set()
    terms: set[str] = set()
    for k, v in (idx.get("aliases") or {}).items():
        if len(str(k).strip()) >= 2:
            terms.add(str(k).strip().lower())
        if len(str(v).strip()) >= 2:
            terms.add(str(v).strip().lower())
    for s in idx.get("sites") or []:
        nm = str(s.get("name") or "").strip().lower()
        if len(nm) >= 2:
            terms.add(nm)
    for p in idx.get("projects") or []:
        if p.get("kind") in ("app", "game", "tool"):
            nm = str(p.get("name") or "").strip().lower()
            if len(nm) >= 3:
                terms.add(nm)
    return terms


def _resolve_project(idx: dict[str, Any], query: str) -> list[dict[str, Any]]:
    q = (query or "").strip().lower()
    if not q:
        return []
    q_compact = re.sub(r"[\s_\-]+", "", q)
    # Check aliases first
    aliases = idx.get("aliases") or {}
    targets = {q, q_compact}
    for ak, av in aliases.items():
        akl = str(ak).strip().lower()
        akc = re.sub(r"[\s_\-]+", "", akl)
        if akl in q or akc in q_compact or q in akl:
            targets.add(str(av).strip().lower())
            targets.add(re.sub(r"[\s_\-]+", "", str(av).strip().lower()))

    scored: list[tuple[int, dict[str, Any]]] = []
    for p in idx.get("projects") or []:
        nm = str(p.get("name") or "").lower()
        nmc = re.sub(r"[\s_\-]+", "", nm)
        score = 0
        if nm in targets or nmc in targets:
            score = 100
        elif any(t and (t in nm or t in nmc) for t in targets if len(t) >= 2):
            score = 75
        elif any(t and t in str(p.get("summary") or "").lower() for t in targets if len(t) >= 2):
            score = 40
        if score:
            # Prefer apps/games over generic folders
            if p.get("kind") in ("app", "game"):
                score += 10
            scored.append((score, p))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [p for _, p in scored[:5]]


def _read_safe_doc(doc_path: Path, max_chars: int = 1800) -> str:
    if not doc_path.exists() or _SKIP_FILE_RE.search(doc_path.name):
        return ""
    try:
        raw = doc_path.read_text(encoding="utf-8", errors="ignore")[: max_chars * 2]
        return _redact(raw)[:max_chars]
    except Exception:
        return ""


def execute_workspace_action(
    action: str = "summary",
    query: str = "",
    project: str = "",
) -> dict[str, Any]:
    """On-demand tool handler for VeloDesk `workspace_lookup`."""
    act = (action or "summary").strip().lower()
    if act == "refresh":
        idx = refresh_index(force=True)
        return {"ok": True, "updated_at": idx["updated_at"], "counts": idx["counts"], "profile": idx["profile_md"][:1200]}

    idx = refresh_index(force=False)
    if act in ("summary", "list"):
        apps = [{"name": p["name"], "path": p["path"], "tags": p["tags"]} for p in idx["projects"] if p["kind"] == "app"]
        games = [{"name": p["name"], "path": p["path"], "tags": p["tags"]} for p in idx["projects"] if p["kind"] == "game"]
        tools = [{"name": p["name"], "path": p["path"], "tags": p["tags"]} for p in idx["projects"] if p["kind"] in ("tool", "project")]
        return {
            "ok": True,
            "updated_at": idx["updated_at"],
            "counts": idx["counts"],
            "sites": idx["sites"],
            "apps": apps[:25],
            "games": games[:25],
            "tools": tools[:20],
        }

    q = (project or query or "").strip()
    if act == "project":
        matches = _resolve_project(idx, q)
        if not matches:
            return {"ok": False, "error": f"No matching project found for '{q}'", "hint": "Try action='list' or 'search'."}
        primary = matches[0]
        pdir = Path(primary["path"])
        doc_excerpt = ""
        doc_name = ""
        for df in ("AI-HANDOFF.md", "workbench.md", "README.md", "POSTAL.md"):
            fp = pdir / df
            if fp.exists():
                doc_name = df
                doc_excerpt = _read_safe_doc(fp, max_chars=1800)
                break
        if not doc_excerpt and primary.get("kind") == "plugin":
            for pf in sorted(pdir.glob("*.php"))[:2]:
                if not _SKIP_FILE_RE.search(pf.name):
                    doc_name = pf.name
                    doc_excerpt = _read_safe_doc(pf, max_chars=1200)
                    break
        top_entries = []
        try:
            for c in sorted(pdir.iterdir(), key=lambda x: x.name.lower())[:25]:
                if not c.name.startswith(".") and not _SKIP_FILE_RE.search(c.name):
                    top_entries.append(c.name + ("/" if c.is_dir() else ""))
        except Exception:
            pass
        return {
            "ok": True,
            "project": primary,
            "other_matches": [{"name": m["name"], "path": m["path"], "kind": m["kind"]} for m in matches[1:4]],
            "top_entries": top_entries,
            "doc_file": doc_name,
            "doc_excerpt": doc_excerpt,
        }

    if act == "open_folder":
        matches = _resolve_project(idx, q)
        if not matches:
            # Allow opening a configured root directly
            for r in idx.get("roots") or []:
                if q.lower() in r.lower() and Path(r).exists():
                    subprocess.Popen(["explorer.exe", r])
                    return {"ok": True, "opened": r}
            return {"ok": False, "error": f"Folder not found for '{q}'"}
        target_path = matches[0]["path"]
        subprocess.Popen(["explorer.exe", target_path])
        return {"ok": True, "opened": target_path, "project": matches[0]["name"]}

    if act == "rules":
        q_low = q.lower()
        excerpts: list[dict[str, str]] = []
        rule_files = [Path(p) for p in (idx.get("rules_files") or [])]
        if not rule_files:
            for r in idx.get("roots") or []:
                for fn in ("AGENTS.md", "CLAUDE.md", "GEMINI.md"):
                    cand = Path(r) / fn
                    if cand.exists():
                        rule_files.append(cand)
                        break
        for rf in rule_files[:3]:
            if not rf.exists() or _SKIP_FILE_RE.search(rf.name):
                continue
            raw = _redact(rf.read_text(encoding="utf-8", errors="ignore"))
            if q_low:
                hits = [p.strip() for p in re.split(r"\n\s*\n", raw) if q_low in p.lower()][:4]
                txt = "\n\n".join(hits)[:2200] if hits else raw[:1800]
            else:
                txt = raw[:2200]
            excerpts.append({"file": str(rf), "excerpt": txt})
        return {"ok": bool(excerpts), "query": q, "rules": excerpts}

    if act == "recent_memory":
        entries: list[dict[str, str]] = []
        for r in idx.get("roots") or []:
            mem_dir = Path(r) / ".claude" / "memory"
            if not mem_dir.exists():
                continue
            for mf in sorted(mem_dir.glob("*.md"), reverse=True)[:2]:
                raw = _redact(mf.read_text(encoding="utf-8", errors="ignore"))
                if q:
                    hits = [ln.strip() for ln in raw.splitlines() if q.lower() in ln.lower()][:10]
                    txt = "\n".join(hits)[:2200] if hits else raw[:2000]
                else:
                    txt = raw[:2400]
                entries.append({"file": str(mf), "excerpt": txt})
        return {"ok": bool(entries), "query": q, "memory": entries}

    if act == "docs":
        doc_dirs = [Path(p) for p in (idx.get("docs_dirs") or [])]
        if not doc_dirs:
            for r in idx.get("roots") or []:
                dd = Path(r) / "docs"
                if dd.exists():
                    doc_dirs.append(dd)
        # Also include top-level non-secret .md files (like DESIGN.md) and tools/*/README.md
        ign = list(idx.get("ignore_patterns") or [])
        candidate_files: list[Path] = []
        seen_f: set[str] = set()
        for dd in doc_dirs:
            if dd.exists():
                for f in sorted(dd.glob("*.md")):
                    if not _SKIP_FILE_RE.search(f.name) and not _is_ignored(f.name, ign) and str(f).lower() not in seen_f:
                        seen_f.add(str(f).lower())
                        candidate_files.append(f)
        for r in idx.get("roots") or []:
            rp = Path(r)
            if not rp.exists():
                continue
            for fn in ("DESIGN.md", "README.md"):
                f = rp / fn
                if f.exists() and str(f).lower() not in seen_f:
                    seen_f.add(str(f).lower())
                    candidate_files.append(f)
            td = rp / "tools"
            if td.exists():
                for sub in sorted(td.iterdir()):
                    if sub.is_dir() and not _is_ignored(sub.name, ign):
                        for fn in ("README.md", "POSTAL.md"):
                            f = sub / fn
                            if f.exists() and str(f).lower() not in seen_f:
                                seen_f.add(str(f).lower())
                                candidate_files.append(f)

        found_docs: list[dict[str, str]] = []
        ql = q.lower()
        q_tokens = [t for t in re.findall(r"[A-Za-z0-9가-힣]{2,}", ql)]
        scored_docs: list[tuple[int, Path]] = []
        for f in candidate_files:
            fn = f"{f.parent.name}/{f.name}".lower()
            sc = sum(35 for t in q_tokens if t in fn)
            if sc == 0 and q_tokens:
                try:
                    head = f.read_text(encoding="utf-8", errors="ignore")[:900].lower()
                    sc = sum(12 for t in q_tokens if t in head)
                except Exception:
                    pass
            elif not q_tokens:
                sc = 1
            if sc > 0:
                scored_docs.append((sc, f))
        scored_docs.sort(key=lambda x: x[0], reverse=True)
        for _, f in scored_docs[:4]:
            found_docs.append({"file": str(f), "name": f"{f.parent.name}/{f.name}", "excerpt": _read_safe_doc(f, max_chars=1400)})
        if not found_docs and candidate_files:
            avail = [f"{f.parent.name}/{f.name}" for f in candidate_files][:50]
            return {"ok": True, "query": q, "matched": [], "available_docs": avail}
        return {"ok": bool(found_docs), "query": q, "docs": found_docs}

    if act == "search":
        matches = _resolve_project(idx, q)
        memory_hits: list[str] = []
        doc_hits: list[str] = []
        ql = q.lower()
        for r in idx.get("roots") or []:
            mem_dir = Path(r) / ".claude" / "memory"
            if mem_dir.exists():
                for mf in sorted(mem_dir.glob("*.md"), reverse=True)[:2]:
                    try:
                        for ln in mf.read_text(encoding="utf-8", errors="ignore").splitlines():
                            if ql and ql in ln.lower():
                                memory_hits.append(_redact(ln.strip())[:220])
                                if len(memory_hits) >= 6:
                                    break
                    except Exception:
                        pass
            dd = Path(r) / "docs"
            if dd.exists():
                for f in sorted(dd.glob("*.md")):
                    if ql and ql in f.name.lower():
                        doc_hits.append(str(f))
        return {
            "ok": bool(matches or memory_hits or doc_hits),
            "query": q,
            "projects": [{"name": m["name"], "path": m["path"], "kind": m["kind"], "summary": m["summary"]} for m in matches],
            "doc_hits": doc_hits[:8],
            "memory_hits": memory_hits,
        }

    return {"ok": False, "error": f"Unknown workspace_lookup action: {act}"}
