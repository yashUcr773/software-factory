#!/usr/bin/env python3
"""Software Factory helper CLI.

Deterministic plumbing for the Software Factory plugin: repo setup, change-request
(CR) state, git branches and commits, test locking, and the review gate
(tests, lint, typecheck, coverage, locked-test integrity).

Standard library only. Every command prints JSON to stdout so skills, agents and
workflows can parse the result. Exit code 0 means success / pass; 1 means a
failed check; 2 means a usage or environment error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = PLUGIN_ROOT / "templates"

FACTORY_DIR = ".factory"
RUNS_DIR = f"{FACTORY_DIR}/runs"
ACTIVE_FILE = f"{FACTORY_DIR}/active"
CONFIG_FILE = f"{FACTORY_DIR}/config.json"

STAGES = [
    "intake",          # CR created, branch cut
    "mapped",          # codebase map written
    "spec_drafted",    # grilling done, spec written, waiting for checkpoint 1
    "spec_approved",   # checkpoint 1 passed
    "tests_written",   # failing tests written, waiting for checkpoint 2
    "tests_approved",  # checkpoint 2 passed, tests locked
    "built",           # implementation + critique + gate passed, waiting for checkpoint 3
    "escalated",       # gate/critics still failing after max fix rounds
    "review_approved", # checkpoint 3 passed
    "recorded",        # docs, decisions, business rules written
    "done",
    "aborted",
]

TRANSITIONS = {
    "intake": {"mapped"},
    "mapped": {"spec_drafted", "mapped"},
    "spec_drafted": {"spec_drafted", "spec_approved"},
    "spec_approved": {"tests_written", "spec_drafted"},
    "tests_written": {"tests_written", "tests_approved", "spec_drafted"},
    "tests_approved": {"built", "escalated", "tests_written", "spec_drafted"},
    "escalated": {"built", "escalated", "tests_approved", "tests_written", "spec_drafted"},
    "built": {"review_approved", "tests_approved", "escalated", "tests_written", "spec_drafted"},
    "review_approved": {"recorded"},
    "recorded": {"done"},
    "done": set(),
    "aborted": set(),
}

# Stages during which locked tests may not be edited by subagents.
LOCKED_STAGES = {"tests_approved", "built", "escalated"}

CLAUDE_MD_START = "<!-- software-factory:start -->"
CLAUDE_MD_END = "<!-- software-factory:end -->"


class FactoryError(Exception):
    """A usage or environment problem: reported as JSON with exit code 2."""


# --------------------------------------------------------------------------- utils


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def emit(obj, code: int = 0):
    print(json.dumps(obj, indent=2, sort_keys=False))
    sys.exit(code)


def run(cmd, cwd: Path, check: bool = True, shell: bool = False, timeout: int | None = None):
    proc = subprocess.run(
        # errors="replace": git diff and test output can contain bytes that are not UTF-8
        # (for example a binary file git treats as text); they must never crash the gate.
        cmd, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace",
        shell=shell, timeout=timeout,
    )
    if check and proc.returncode != 0:
        shown = cmd if isinstance(cmd, str) else " ".join(cmd)
        raise FactoryError(f"command failed ({proc.returncode}): {shown}\n{proc.stderr.strip()}")
    return proc


def git(root: Path, *args, check: bool = True):
    return run(["git", *args], cwd=root, check=check)


def repo_root(start: Path | None = None) -> Path:
    start = start or Path.cwd()
    proc = run(["git", "rev-parse", "--show-toplevel"], cwd=start, check=False)
    if proc.returncode != 0:
        raise FactoryError(f"not inside a git repository: {start}")
    return Path(proc.stdout.strip())


def tail(text: str, lines: int = 60, chars: int = 6000) -> str:
    out = "\n".join(text.splitlines()[-lines:])
    return out[-chars:]


def slugify(text: str, max_len: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    slug = slug[:max_len].rstrip("-")
    return slug or "change"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def glob_to_regex(pattern: str) -> re.Pattern:
    """Translate a gitignore-style glob (with **) to a regex over posix paths."""
    i, out = 0, ""
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif pattern.startswith("**", i):
            out += ".*"
            i += 2
        elif pattern[i] == "*":
            out += "[^/]*"
            i += 1
        elif pattern[i] == "?":
            out += "[^/]"
            i += 1
        else:
            out += re.escape(pattern[i])
            i += 1
    return re.compile("^" + out + "$")


def matches_any(path: str, patterns) -> bool:
    return any(glob_to_regex(p).match(path) for p in patterns or [])


def deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


# --------------------------------------------------------------------------- config


def default_config() -> dict:
    return json.loads((TEMPLATES / "config.json").read_text())


def load_config(root: Path) -> dict:
    path = root / CONFIG_FILE
    if not path.exists():
        raise FactoryError(
            f"{CONFIG_FILE} not found. Run /software-factory:init in this repo first."
        )
    return deep_merge(default_config(), json.loads(path.read_text()))


def save_config(root: Path, cfg: dict):
    (root / CONFIG_FILE).write_text(json.dumps(cfg, indent=2) + "\n")


# --------------------------------------------------------------------------- state


def run_dir_for(root: Path, run: str | None) -> Path:
    if run:
        p = Path(run)
        if not p.is_absolute():
            # Accept "CR-001", "CR-001-slug" or ".factory/runs/CR-001-slug".
            if (root / p).is_dir():
                p = root / p
            else:
                hits = sorted((root / RUNS_DIR).glob(f"{run}*")) if (root / RUNS_DIR).exists() else []
                if not hits:
                    raise FactoryError(f"no run matches {run!r}")
                p = hits[0]
        return p
    active = root / ACTIVE_FILE
    if not active.exists():
        raise FactoryError("no active change request. Start one with /software-factory:factory <request>.")
    return root / active.read_text().strip()


def load_state(run_dir: Path) -> dict:
    path = run_dir / "state.json"
    if not path.exists():
        raise FactoryError(f"state.json missing in {run_dir}")
    return json.loads(path.read_text())


def save_state(run_dir: Path, state: dict):
    state["updated_at"] = now_iso()
    (run_dir / "state.json").write_text(json.dumps(state, indent=2) + "\n")


def next_cr_number(root: Path, branch_prefix: str = "cr/") -> int:
    """Next free CR number, counting run folders on this branch and CR branches
    (local and remote), so unmerged change requests are never renumbered."""
    nums = []
    runs = root / RUNS_DIR
    if runs.exists():
        for d in runs.iterdir():
            m = re.match(r"CR-(\d+)", d.name)
            if m:
                nums.append(int(m.group(1)))
    refs = git(root, "for-each-ref", "--format=%(refname:short)", "refs/heads", "refs/remotes", check=False).stdout
    pat = re.compile(r"(?:^|/)" + re.escape(branch_prefix) + r"(\d+)-")
    for ref in refs.splitlines():
        m = pat.search(ref)
        if m:
            nums.append(int(m.group(1)))
    return max(nums, default=0) + 1


# --------------------------------------------------------------------------- docs


def claude_md_block(cfg: dict) -> str:
    d = cfg["docs"]
    return f"""{CLAUDE_MD_START}
## Software Factory

This repo uses the Software Factory pipeline for feature work. Before changing behaviour:

- Business rules (source of truth): `{d['business_rules']}`. Read it before touching code that enforces a rule, and keep rule IDs (BR-n) stable.
- Change history, one doc per change request with a code-location map: `{d['changes_dir']}/README.md`
- Architecture and design decisions: `{d['decisions_dir']}/`
- Pipeline config (test, lint, typecheck and coverage commands): `.factory/config.json`; code conventions: `.factory/conventions.md`
- Per-request specs, test plans and reviews: `.factory/runs/CR-*/`

Start a change with `/software-factory:factory <request>`; resume with `/software-factory:factory resume`.
{CLAUDE_MD_END}"""


def ensure_docs(root: Path, cfg: dict) -> list[str]:
    created = []
    d = cfg["docs"]
    changes = root / d["changes_dir"]
    decisions = root / d["decisions_dir"]
    rules = root / d["business_rules"]
    for folder in (changes, decisions):
        folder.mkdir(parents=True, exist_ok=True)
    idx = changes / "README.md"
    if not idx.exists():
        idx.write_text(
            "# Change requests\n\nOne document per change request delivered through the Software Factory. "
            "Each one says what was asked, what was built, why, and where it lives in the code.\n\n"
            "| CR | Title | Date | Summary |\n|----|-------|------|---------|\n"
        )
        created.append(str(idx.relative_to(root)))
    didx = decisions / "README.md"
    if not didx.exists():
        didx.write_text(
            "# Decision records\n\nArchitecture and design decisions (ADRs). One file per decision: `ADR-NNN-slug.md`.\n\n"
            "| ADR | Title | CR | Status |\n|-----|-------|----|--------|\n"
        )
        created.append(str(didx.relative_to(root)))
    if not rules.exists():
        rules.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(TEMPLATES / "business-rules.md", rules)
        created.append(str(rules.relative_to(root)))

    claude_md = root / "CLAUDE.md"
    block = claude_md_block(cfg)
    if claude_md.exists():
        text = claude_md.read_text()
        if CLAUDE_MD_START in text and CLAUDE_MD_END in text:
            new = re.sub(
                re.escape(CLAUDE_MD_START) + r".*?" + re.escape(CLAUDE_MD_END),
                lambda _m: block,
                text,
                flags=re.S,
            )
        else:
            new = text.rstrip() + "\n\n" + block + "\n"
        if new != text:
            claude_md.write_text(new)
            created.append("CLAUDE.md (updated)")
    else:
        claude_md.write_text("# Project notes for Claude\n\n" + block + "\n")
        created.append("CLAUDE.md")
    return created


def next_id_in(text: str, prefix: str) -> str:
    nums = [int(n) for n in re.findall(rf"\b{prefix}-(\d+)\b", text)]
    return f"{prefix}-{max(nums, default=0) + 1:03d}"


# --------------------------------------------------------------------------- coverage


def _rel(root: Path, path: str) -> str:
    p = Path(path)
    if p.is_absolute():
        try:
            return p.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            return p.as_posix()
    posix = p.as_posix()
    return posix[2:] if posix.startswith("./") else posix


def parse_lcov(root: Path, text: str) -> dict:
    data, current = {}, None
    for line in text.splitlines():
        if line.startswith("SF:"):
            current = _rel(root, line[3:].strip())
            data.setdefault(current, {})
        elif line.startswith("DA:") and current is not None:
            parts = line[3:].split(",")
            ln, hits = int(parts[0]), int(float(parts[1]))
            data[current][ln] = max(hits, data[current].get(ln, 0))
        elif line.startswith("end_of_record"):
            current = None
    return data


def parse_cobertura(root: Path, text: str) -> dict:
    tree = ET.fromstring(text)
    sources = [s.text.strip() for s in tree.iter("source") if s.text and s.text.strip()]
    data = {}
    for cls in tree.iter("class"):
        fname = cls.get("filename", "")
        resolved = fname
        for src in sources:
            cand = Path(src) / fname
            if cand.exists():
                resolved = str(cand)
                break
            if (root / src / fname).exists():
                resolved = str(root / src / fname)
                break
        rel = _rel(root, resolved)
        lines = data.setdefault(rel, {})
        for ln in cls.iter("line"):
            n, hits = int(ln.get("number")), int(float(ln.get("hits", "0")))
            lines[n] = max(hits, lines.get(n, 0))
    return data


def parse_coverage_py_json(root: Path, text: str) -> dict:
    raw = json.loads(text)
    data = {}
    for path, info in raw.get("files", {}).items():
        rel = _rel(root, path)
        lines = {}
        for n in info.get("executed_lines", []):
            lines[int(n)] = 1
        for n in info.get("missing_lines", []):
            lines.setdefault(int(n), 0)
        data[rel] = lines
    return data


def parse_go_cover(root: Path, text: str) -> dict:
    module = ""
    gomod = root / "go.mod"
    if gomod.exists():
        m = re.search(r"^module\s+(\S+)", gomod.read_text(), re.M)
        if m:
            module = m.group(1).rstrip("/") + "/"
    data = {}
    for line in text.splitlines():
        if line.startswith("mode:") or not line.strip():
            continue
        m = re.match(r"(.+):(\d+)\.\d+,(\d+)\.\d+ \d+ (\d+)$", line.strip())
        if not m:
            continue
        path, start, end, count = m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4))
        if module and path.startswith(module):
            path = path[len(module):]
        lines = data.setdefault(_rel(root, path), {})
        for n in range(start, end + 1):
            lines[n] = max(count, lines.get(n, 0))
    return data


PARSERS = {
    "lcov": parse_lcov,
    "cobertura": parse_cobertura,
    "coverage-json": parse_coverage_py_json,
    "go": parse_go_cover,
}


def load_coverage(root: Path, cfg: dict) -> dict:
    cov = cfg["coverage"]
    fmt = cov.get("format")
    if fmt not in PARSERS:
        raise FactoryError(f"unsupported coverage format {fmt!r}; use one of {sorted(PARSERS)}")
    report = root / cov["report"]
    if not report.exists():
        raise FactoryError(f"coverage report not found at {cov['report']}")
    data = PARSERS[fmt](root, report.read_text())
    excl = cov.get("exclude") or []
    return {p: lines for p, lines in data.items() if not matches_any(p, excl)}


def total_percent(data: dict) -> tuple[float | None, int, int]:
    instrumented = sum(len(v) for v in data.values())
    hit = sum(1 for v in data.values() for h in v.values() if h > 0)
    if instrumented == 0:
        return None, 0, 0
    return round(100.0 * hit / instrumented, 2), hit, instrumented


def changed_lines(root: Path, base: str) -> dict:
    """Map path -> set of added/modified line numbers (new side) since base, incl. untracked."""
    out: dict[str, set] = {}
    diff = git(root, "diff", "-U0", "--no-color", "--no-ext-diff", base, "--", ".").stdout
    current = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            target = line[4:].strip()
            current = None if target == "/dev/null" else re.sub(r"^b/", "", target)
            if current:
                out.setdefault(current, set())
        elif line.startswith("@@") and current:
            m = re.search(r"\+(\d+)(?:,(\d+))?", line)
            if m:
                start, count = int(m.group(1)), int(m.group(2) or "1")
                out[current].update(range(start, start + count))
    untracked = git(root, "ls-files", "--others", "--exclude-standard").stdout.splitlines()
    for path in untracked:
        p = root / path
        if p.is_file():
            try:
                n = len(p.read_text(errors="ignore").splitlines())
            except OSError:
                continue
            out[path] = set(range(1, n + 1))
    return out


def changed_percent(data: dict, changed: dict, test_patterns, exclude) -> dict:
    hit = instrumented = 0
    per_file = {}
    for path, lines in changed.items():
        if matches_any(path, test_patterns) or matches_any(path, exclude):
            continue
        cov = data.get(path)
        if not cov:
            continue
        relevant = [n for n in lines if n in cov]
        if not relevant:
            continue
        h = sum(1 for n in relevant if cov[n] > 0)
        hit += h
        instrumented += len(relevant)
        per_file[path] = {
            "covered": h,
            "instrumented": len(relevant),
            "uncovered_lines": sorted(n for n in relevant if cov[n] == 0)[:50],
        }
    pct = round(100.0 * hit / instrumented, 2) if instrumented else None
    return {"percent": pct, "covered": hit, "instrumented": instrumented, "files": per_file}


# --------------------------------------------------------------------------- checks


def run_check(root: Path, name: str, cmd: str | None, timeout: int) -> dict:
    if not cmd:
        return {"name": name, "status": "skipped", "detail": "not configured"}
    try:
        proc = subprocess.run(
            cmd, cwd=str(root), shell=True, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"name": name, "status": "fail", "command": cmd, "detail": f"timed out after {timeout}s"}
    return {
        "name": name,
        "status": "pass" if proc.returncode == 0 else "fail",
        "command": cmd,
        "exit_code": proc.returncode,
        "output_tail": tail(proc.stdout + ("\n" + proc.stderr if proc.stderr else "")),
    }


def measure_coverage(root: Path, cfg: dict, timeout: int) -> tuple[dict, dict | None]:
    """Run the coverage command on a fresh report. Returns (check result, line data or None)."""
    cov = cfg["coverage"]
    cmd = cfg["commands"].get("coverage")
    if not cmd:
        status = "fail" if cov.get("enforce", True) else "skipped"
        return {"name": "coverage", "status": status, "detail": "commands.coverage not configured"}, None
    report = root / cov["report"]
    if report.exists():
        report.unlink()  # never read a stale report
    report.parent.mkdir(parents=True, exist_ok=True)  # some tools won't create it
    res = run_check(root, "coverage", cmd, timeout)
    if res["status"] == "fail":
        res["detail"] = "coverage command failed (tests failing or tool error)"
        return res, None
    try:
        data = load_coverage(root, cfg)
    except FactoryError as e:
        res.update(status="fail", detail=str(e))
        return res, None
    total, hit, instrumented = total_percent(data)
    res["total"] = {"percent": total, "covered": hit, "instrumented": instrumented}
    return res, data


def coverage_check(root: Path, cfg: dict, state: dict | None, timeout: int) -> dict:
    cov = cfg["coverage"]
    res, data = measure_coverage(root, cfg, timeout)
    if data is None:
        return res
    total = res["total"]["percent"]
    problems = []
    kind = cfg.get("repo_kind", "existing")
    if state and state.get("base_sha"):
        ch = changed_percent(
            data, changed_lines(root, state["base_sha"]), cfg["tests"]["patterns"], cov.get("exclude")
        )
        res["changed"] = ch
    else:
        ch = None
    if kind == "new":
        if total is not None and total < cov["min_total"]:
            problems.append(f"total coverage {total}% is below the {cov['min_total']}% minimum")
        res["rule"] = f"new repo: total >= {cov['min_total']}%"
    else:
        base = cov.get("baseline_total")
        if base is None:
            problems.append("no coverage baseline recorded; run `factory.py baseline`")
        elif total is not None and total + cov.get("tolerance", 0) < base:
            problems.append(f"total coverage {total}% dropped below the baseline {base}%")
        if ch and ch["percent"] is not None and ch["percent"] < cov["min_changed"]:
            problems.append(
                f"changed-line coverage {ch['percent']}% is below the {cov['min_changed']}% minimum"
            )
        res["rule"] = (
            f"existing repo: total >= baseline ({base}%) and changed lines >= {cov['min_changed']}%"
        )
    res["status"] = "fail" if problems else "pass"
    res["detail"] = "; ".join(problems) or "ok"
    return res


def locks_check(root: Path, state: dict) -> dict:
    locked = state.get("locked_tests") or {}
    if not locked:
        return {"name": "locked_tests", "status": "skipped", "detail": "no tests locked"}
    changed, missing = [], []
    for rel, digest in locked.items():
        p = root / rel
        if not p.exists():
            missing.append(rel)
        elif sha256_file(p) != digest:
            changed.append(rel)
    ok = not changed and not missing
    return {
        "name": "locked_tests",
        "status": "pass" if ok else "fail",
        "detail": "ok" if ok else "locked test files were modified or deleted after approval",
        "modified": changed,
        "deleted": missing,
    }


# --------------------------------------------------------------------------- commands


def cmd_init_repo(args):
    root = repo_root()
    fdir = root / FACTORY_DIR
    fdir.mkdir(exist_ok=True)
    (fdir / "runs").mkdir(exist_ok=True)
    created = []
    cfg_path = root / CONFIG_FILE
    if not cfg_path.exists():
        cfg = default_config()
        if args.kind:
            cfg["repo_kind"] = args.kind
        save_config(root, cfg)
        created.append(CONFIG_FILE)
    gi = fdir / ".gitignore"
    if not gi.exists():
        gi.write_text("# Local pointer to the change request in progress\nactive\ntmp/\n")
        created.append(f"{FACTORY_DIR}/.gitignore")
    cfg = load_config(root)
    created += ensure_docs(root, cfg)
    emit({"ok": True, "root": str(root), "created": created, "config": CONFIG_FILE})


def cmd_config(args):
    root = repo_root()
    cfg = load_config(root)
    if args.set:
        raw = json.loads((root / CONFIG_FILE).read_text())
        for item in args.set:
            key, _, val = item.partition("=")
            try:
                parsed = json.loads(val)
            except json.JSONDecodeError:
                parsed = val
            node = raw
            parts = key.split(".")
            for p in parts[:-1]:
                node = node.setdefault(p, {})
            node[parts[-1]] = parsed
        save_config(root, raw)
        cfg = load_config(root)
    if args.get:
        node = cfg
        for p in args.get.split("."):
            node = node.get(p) if isinstance(node, dict) else None
        emit({"key": args.get, "value": node})
    emit(cfg)


def cmd_baseline(args):
    root = repo_root()
    cfg = load_config(root)
    timeout = cfg["pipeline"]["command_timeout_sec"]
    res, data = measure_coverage(root, cfg, timeout)
    if data is None:
        emit({"ok": False, "detail": res.get("detail"), "check": res}, 1)
    total = res["total"]["percent"]
    raw = json.loads((root / CONFIG_FILE).read_text())
    raw.setdefault("coverage", {})
    raw["coverage"]["baseline_total"] = total if total is not None else 0.0
    raw["coverage"]["baseline_recorded_at"] = now_iso()
    save_config(root, raw)
    emit({"ok": True, "baseline_total": raw["coverage"]["baseline_total"], "total": res.get("total")})


def cmd_new(args):
    root = repo_root()
    cfg = load_config(root)
    if git(root, "rev-parse", "--verify", "HEAD", check=False).returncode != 0:
        raise FactoryError("the repository has no commits yet. Make an initial commit first.")
    if cfg["pipeline"].get("require_clean_tree", True):
        dirty = "\n".join(
            line for line in git(root, "status", "--porcelain").stdout.splitlines()
            if not re.search(r"\.factory/runs/[^/]+/state\.json$", line)
        ).strip()
        if dirty:
            raise FactoryError(
                "working tree has uncommitted changes. Commit or stash them before starting a CR:\n" + dirty
            )
    active = root / ACTIVE_FILE
    if active.exists() and not args.force:
        cur = active.read_text().strip()
        st = load_state(root / cur)
        if st["stage"] not in ("done", "aborted"):
            raise FactoryError(
                f"{st['id']} is still in progress (stage {st['stage']}). Resume it, or abort it first."
            )
    num = next_cr_number(root, cfg["pipeline"]["branch_prefix"])
    cr_id = f"CR-{num:03d}"
    slug = slugify(args.slug or args.title)
    name = f"{cr_id}-{slug}"
    run_dir = root / RUNS_DIR / name
    run_dir.mkdir(parents=True)
    base_branch = git(root, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    base_sha = git(root, "rev-parse", "HEAD").stdout.strip()
    branch = f"{cfg['pipeline']['branch_prefix']}{num:03d}-{slug}"
    git(root, "checkout", "-b", branch)
    request = args.request or ""
    if args.request_file:
        request = Path(args.request_file).read_text()
    (run_dir / "request.md").write_text(
        f"---\nid: {cr_id}\nsource: {args.source}\nreceived_at: {now_iso()}\n---\n\n{request.strip()}\n"
    )
    state = {
        "id": cr_id,
        "number": num,
        "slug": slug,
        "title": args.title,
        "source": args.source,
        "mode": args.mode or cfg["pipeline"]["default_mode"],
        "branch": branch,
        "base_branch": base_branch,
        "base_sha": base_sha,
        "run_dir": str(run_dir.relative_to(root)),
        "stage": "intake",
        "fix_rounds": 0,
        "locked_tests": {},
        "created_at": now_iso(),
        "history": [{"stage": "intake", "at": now_iso(), "note": "created"}],
    }
    save_state(run_dir, state)
    active.write_text(state["run_dir"] + "\n")
    emit({"ok": True, **{k: state[k] for k in ("id", "title", "branch", "base_sha", "run_dir", "mode")}})


def cmd_status(args):
    root = repo_root()
    if args.all:
        runs = []
        rdir = root / RUNS_DIR
        if rdir.exists():
            for d in sorted(rdir.iterdir()):
                if (d / "state.json").exists():
                    s = load_state(d)
                    runs.append({k: s.get(k) for k in ("id", "title", "stage", "mode", "branch", "run_dir")})
        active = (root / ACTIVE_FILE).read_text().strip() if (root / ACTIVE_FILE).exists() else None
        emit({"active": active, "runs": runs})
    run_dir = run_dir_for(root, args.run)
    emit(load_state(run_dir))


def cmd_advance(args):
    root = repo_root()
    run_dir = run_dir_for(root, args.run)
    state = load_state(run_dir)
    cur, nxt = state["stage"], args.stage
    if nxt not in STAGES:
        raise FactoryError(f"unknown stage {nxt!r}; one of {STAGES}")
    if nxt != "aborted" and nxt not in TRANSITIONS.get(cur, set()):
        raise FactoryError(f"cannot move {state['id']} from {cur} to {nxt}")
    state["stage"] = nxt
    state["history"].append({"stage": nxt, "at": now_iso(), "note": args.note or ""})
    if nxt in ("done", "aborted"):
        active = root / ACTIVE_FILE
        if active.exists() and active.read_text().strip() == state["run_dir"]:
            active.unlink()
    save_state(run_dir, state)
    emit({"ok": True, "id": state["id"], "from": cur, "to": nxt})


def cmd_set(args):
    root = repo_root()
    run_dir = run_dir_for(root, args.run)
    state = load_state(run_dir)
    for item in args.pairs:
        key, _, val = item.partition("=")
        if key in ("stage", "history", "locked_tests", "id", "base_sha"):
            raise FactoryError(f"{key} cannot be set directly")
        try:
            state[key] = json.loads(val)
        except json.JSONDecodeError:
            state[key] = val
    save_state(run_dir, state)
    emit({"ok": True, "state": {k: state[k] for k in state if k != "history"}})


def cmd_activate(args):
    root = repo_root()
    run_dir = run_dir_for(root, args.run)
    state = load_state(run_dir)
    (root / ACTIVE_FILE).write_text(state["run_dir"] + "\n")
    emit({"ok": True, "active": state["run_dir"], "stage": state["stage"]})


def changed_files_since(root: Path, base: str) -> list[str]:
    files = set(git(root, "diff", "--name-only", base, "--", ".").stdout.splitlines())
    files |= set(git(root, "ls-files", "--others", "--exclude-standard").stdout.splitlines())
    return sorted(f for f in files if f and not f.startswith(FACTORY_DIR + "/"))


def cmd_diff_files(args):
    root = repo_root()
    run_dir = run_dir_for(root, args.run)
    state = load_state(run_dir)
    cfg = load_config(root)
    files = changed_files_since(root, state["base_sha"])
    pats = cfg["tests"]["patterns"]
    emit({
        "base_sha": state["base_sha"],
        "source": [f for f in files if not matches_any(f, pats)],
        "tests": [f for f in files if matches_any(f, pats)],
    })


def cmd_lock_tests(args):
    root = repo_root()
    run_dir = run_dir_for(root, args.run)
    state = load_state(run_dir)
    cfg = load_config(root)
    files = args.files or [
        f for f in changed_files_since(root, state["base_sha"]) if matches_any(f, cfg["tests"]["patterns"])
    ]
    locked = {}
    for f in files:
        p = root / f
        if p.is_file():
            locked[Path(f).as_posix()] = sha256_file(p)
    if not locked:
        raise FactoryError("no test files found to lock (check tests.patterns in .factory/config.json)")
    state["locked_tests"] = locked
    state["history"].append({"stage": state["stage"], "at": now_iso(), "note": f"locked {len(locked)} test files"})
    save_state(run_dir, state)
    emit({"ok": True, "locked": sorted(locked)})


def cmd_verify_locks(args):
    root = repo_root()
    state = load_state(run_dir_for(root, args.run))
    res = locks_check(root, state)
    emit(res, 0 if res["status"] != "fail" else 1)


def cmd_red(args):
    root = repo_root()
    run_dir = run_dir_for(root, args.run)
    cfg = load_config(root)
    timeout = cfg["pipeline"]["command_timeout_sec"]
    files = args.files or []
    tmpl = cfg["commands"].get("test_files")
    if files and tmpl:
        cmd = tmpl.replace("{files}", " ".join(files))
    else:
        cmd = cfg["commands"].get("test") or cfg["commands"].get("coverage")
    if not cmd:
        raise FactoryError("no test command configured (commands.test)")
    res = run_check(root, "red", cmd, timeout)
    record = {
        "at": now_iso(),
        "command": cmd,
        "files": files,
        "exit_code": res.get("exit_code"),
        "failed_as_expected": res.get("exit_code", 0) != 0,
        "output_tail": res.get("output_tail", res.get("detail")),
    }
    (run_dir / "tests-red.json").write_text(json.dumps(record, indent=2) + "\n")
    emit(record)


def cmd_gate(args):
    root = repo_root()
    run_dir = run_dir_for(root, args.run)
    state = load_state(run_dir)
    cfg = load_config(root)
    timeout = cfg["pipeline"]["command_timeout_sec"]
    c = cfg["commands"]
    checks = [
        run_check(root, "tests", c.get("test"), timeout),
        run_check(root, "lint", c.get("lint"), timeout),
        run_check(root, "typecheck", c.get("typecheck"), timeout),
    ]
    if not args.no_coverage:
        checks.append(coverage_check(root, cfg, state, timeout))
    checks.append(locks_check(root, state))
    if checks[0]["status"] == "skipped" and not c.get("coverage"):
        checks[0] = {"name": "tests", "status": "fail", "detail": "no test command configured"}
    passed = all(ch["status"] != "fail" for ch in checks)
    result = {
        "id": state["id"],
        "at": now_iso(),
        "pass": passed,
        "failed": [ch["name"] for ch in checks if ch["status"] == "fail"],
        "checks": checks,
    }
    (run_dir / "gate.json").write_text(json.dumps(result, indent=2) + "\n")
    emit(result, 0 if passed else 1)


def cmd_commit(args):
    root = repo_root()
    run_dir = run_dir_for(root, args.run)
    state = load_state(run_dir)
    cfg = load_config(root)
    if not cfg["pipeline"].get("commit_per_stage", True) and not args.force:
        emit({"ok": True, "committed": False, "detail": "commit_per_stage is off"})
    git(root, "add", "-A")
    if git(root, "diff", "--cached", "--quiet", check=False).returncode == 0:
        emit({"ok": True, "committed": False, "detail": "nothing to commit"})
    msg = f"{state['id']} [{args.stage}]: {args.message}"
    body = f"\n\nChange request: {state['title']}\nRun: {state['run_dir']}"
    git(root, "commit", "-m", msg + body)
    sha = git(root, "rev-parse", "--short", "HEAD").stdout.strip()
    emit({"ok": True, "committed": True, "sha": sha, "message": msg})


def cmd_ensure_docs(args):
    root = repo_root()
    emit({"ok": True, "created": ensure_docs(root, load_config(root))})


def cmd_next_ids(args):
    root = repo_root()
    cfg = load_config(root)
    d = cfg["docs"]
    rules = root / d["business_rules"]
    rules_text = rules.read_text() if rules.exists() else ""
    dec = root / d["decisions_dir"]
    adr_text = " ".join(p.name for p in dec.glob("ADR-*")) if dec.exists() else ""
    emit({"next_business_rule": next_id_in(rules_text, "BR"), "next_adr": next_id_in(adr_text, "ADR")})


def cmd_index_add(args):
    root = repo_root()
    cfg = load_config(root)
    state = load_state(run_dir_for(root, args.run))
    idx = root / cfg["docs"]["changes_dir"] / "README.md"
    if not idx.exists():
        ensure_docs(root, cfg)
    text = idx.read_text()
    doc = f"{state['id']}-{state['slug']}.md"
    row = f"| [{state['id']}]({doc}) | {state['title']} | {now_iso()[:10]} | {args.summary.strip()} |"
    if f"[{state['id']}]" in text:
        text = re.sub(rf"^\| \[{state['id']}\].*$", lambda _m: row, text, flags=re.M)
    else:
        text = text.rstrip("\n") + "\n" + row + "\n"
    idx.write_text(text)
    emit({"ok": True, "index": str(idx.relative_to(root)), "row": row})


# --------------------------------------------------------------------------- main


def build_parser():
    p = argparse.ArgumentParser(prog="factory.py", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init-repo", help="create .factory/, config and docs skeleton")
    s.add_argument("--kind", choices=["new", "existing"])
    s.set_defaults(fn=cmd_init_repo)

    s = sub.add_parser("config", help="print, read or update .factory/config.json")
    s.add_argument("--get")
    s.add_argument("--set", nargs="+", metavar="KEY=JSON")
    s.set_defaults(fn=cmd_config)

    s = sub.add_parser("baseline", help="run coverage and record the baseline total")
    s.set_defaults(fn=cmd_baseline)

    s = sub.add_parser("new", help="start a change request: id, run dir, branch, state")
    s.add_argument("--title", required=True)
    s.add_argument("--slug")
    s.add_argument("--request")
    s.add_argument("--request-file")
    s.add_argument("--source", default="chat")
    s.add_argument("--mode", choices=["full", "lite"])
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_new)

    s = sub.add_parser("status", help="show the active (or given) CR, or all with --all")
    s.add_argument("--run")
    s.add_argument("--all", action="store_true")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("advance", help="move a CR to the next stage")
    s.add_argument("stage")
    s.add_argument("--run")
    s.add_argument("--note")
    s.set_defaults(fn=cmd_advance)

    s = sub.add_parser("set", help="set state fields (mode, fix_rounds, ...)")
    s.add_argument("pairs", nargs="+", metavar="KEY=VALUE")
    s.add_argument("--run")
    s.set_defaults(fn=cmd_set)

    s = sub.add_parser("activate", help="make a CR the active one")
    s.add_argument("run")
    s.set_defaults(fn=cmd_activate)

    s = sub.add_parser("diff-files", help="files changed since the CR base, split source/tests")
    s.add_argument("--run")
    s.set_defaults(fn=cmd_diff_files)

    s = sub.add_parser("lock-tests", help="record hashes of the approved test files")
    s.add_argument("--run")
    s.add_argument("--files", nargs="*")
    s.set_defaults(fn=cmd_lock_tests)

    s = sub.add_parser("verify-locks", help="check locked tests are unchanged")
    s.add_argument("--run")
    s.set_defaults(fn=cmd_verify_locks)

    s = sub.add_parser("red", help="run new tests and record that they fail")
    s.add_argument("--run")
    s.add_argument("--files", nargs="*")
    s.set_defaults(fn=cmd_red)

    s = sub.add_parser("gate", help="run tests, lint, typecheck, coverage and lock checks")
    s.add_argument("--run")
    s.add_argument("--no-coverage", action="store_true")
    s.set_defaults(fn=cmd_gate)

    s = sub.add_parser("commit", help="commit everything for a stage")
    s.add_argument("--stage", required=True)
    s.add_argument("-m", "--message", required=True)
    s.add_argument("--run")
    s.add_argument("--force", action="store_true")
    s.set_defaults(fn=cmd_commit)

    s = sub.add_parser("ensure-docs", help="create docs skeleton and CLAUDE.md section")
    s.set_defaults(fn=cmd_ensure_docs)

    s = sub.add_parser("next-ids", help="next free BR-n and ADR-n ids")
    s.set_defaults(fn=cmd_next_ids)

    s = sub.add_parser("index-add", help="add or update the CR row in the changes index")
    s.add_argument("--summary", required=True)
    s.add_argument("--run")
    s.set_defaults(fn=cmd_index_add)
    return p


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        args.fn(args)
    except FactoryError as e:
        emit({"ok": False, "error": str(e)}, 2)


if __name__ == "__main__":
    main()
