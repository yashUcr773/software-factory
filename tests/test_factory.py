"""End-to-end tests for scripts/factory.py and the locked-test guard hook.

Each test builds a throwaway git repo and drives the CLI the way the skills do.
Run: python3 -m unittest discover -s tests -v
"""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FACTORY = ROOT / "scripts" / "factory.py"
GUARD = ROOT / "scripts" / "guard_locked_tests.py"
GUARD_SH = ROOT / "scripts" / "guard-locked-tests.sh"

sys.path.insert(0, str(ROOT / "scripts"))
import factory  # noqa: E402


def sh(cmd, cwd, check=True):
    p = subprocess.run(cmd, cwd=cwd, shell=True, capture_output=True, text=True)
    if check and p.returncode != 0:
        raise AssertionError(f"{cmd} failed: {p.stdout}\n{p.stderr}")
    return p


class Repo:
    """A temp git repo with a tiny 'app' and a fake coverage tool driven by lcov.fixture."""

    def __init__(self, kind="existing", commit=True):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)
        sh("git init -q -b main && git config user.email t@example.com && git config user.name Test", self.path)
        (self.path / "src").mkdir()
        (self.path / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n")
        (self.path / "tools").mkdir()
        # Fake coverage command: copies lcov.fixture to coverage/lcov.info, fails if FAIL exists.
        (self.path / "tools" / "cov.py").write_text(textwrap.dedent("""
            import pathlib, shutil, sys
            if pathlib.Path('FAIL').exists():
                sys.exit(1)
            pathlib.Path('coverage').mkdir(exist_ok=True)
            shutil.copy('lcov.fixture', 'coverage/lcov.info')
        """))
        (self.path / ".gitignore").write_text("coverage/\n")
        self.lcov({"src/app.py": {1: 1, 2: 1}})
        if commit:
            sh("git add -A && git commit -qm init", self.path)
        self.kind = kind

    def lcov(self, files):
        out = []
        for path, lines in files.items():
            out.append(f"SF:{path}")
            out += [f"DA:{n},{h}" for n, h in lines.items()]
            out.append("end_of_record")
        (self.path / "lcov.fixture").write_text("\n".join(out) + "\n")

    def f(self, *args, check=True):
        p = subprocess.run([sys.executable, str(FACTORY), *args], cwd=self.path, capture_output=True, text=True)
        try:
            out = json.loads(p.stdout)
        except json.JSONDecodeError:
            raise AssertionError(f"non-JSON output ({p.returncode}): {p.stdout}\n{p.stderr}")
        if check and p.returncode != 0:
            raise AssertionError(f"factory {args} exited {p.returncode}: {out}")
        return p.returncode, out

    def setup_factory(self, baseline=True):
        self.f("init-repo", "--kind", self.kind)
        self.f(
            "config", "--set",
            "commands.test=python3 -c pass",
            "commands.coverage=python3 tools/cov.py",
            "coverage.format=lcov",
            "coverage.report=coverage/lcov.info",
            'tests.patterns=["tests/**"]',
        )
        if baseline and self.kind == "existing":
            self.f("baseline")
        sh("git add -A && git commit -qm 'set up factory'", self.path)

    def close(self):
        self.tmp.cleanup()


class GlobTests(unittest.TestCase):
    def test_double_star_prefix_matches_any_depth_including_root(self):
        r = factory.glob_to_regex("**/*.test.*")
        self.assertTrue(r.match("a.test.ts"))
        self.assertTrue(r.match("src/deep/a.test.ts"))
        self.assertFalse(r.match("src/a.ts"))

    def test_trailing_double_star_matches_everything_below(self):
        r = factory.glob_to_regex("**/tests/**")
        self.assertTrue(r.match("tests/x.py"))
        self.assertTrue(r.match("pkg/tests/a/b.py"))
        self.assertFalse(r.match("pkg/testsuite.py"))

    def test_single_star_does_not_cross_directories(self):
        self.assertFalse(factory.glob_to_regex("src/*.py").match("src/a/b.py"))


class ParserTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def test_lcov_relative_and_absolute_paths(self):
        text = f"SF:{self.root}/src/a.py\nDA:1,1\nDA:2,0\nend_of_record\nSF:./b.py\nDA:3,2\nend_of_record\n"
        data = factory.parse_lcov(self.root, text)
        self.assertEqual(data, {"src/a.py": {1: 1, 2: 0}, "b.py": {3: 2}})

    def test_lcov_keeps_dotfile_names(self):
        data = factory.parse_lcov(self.root, "SF:.config/x.js\nDA:1,1\nend_of_record\n")
        self.assertIn(".config/x.js", data)

    def test_cobertura(self):
        (self.root / "src").mkdir()
        (self.root / "src" / "m.py").write_text("x\n")
        xml = f"""<coverage><sources><source>{self.root}/src</source></sources><packages><package><classes>
        <class filename="m.py"><lines><line number="1" hits="3"/><line number="2" hits="0"/></lines></class>
        </classes></package></packages></coverage>"""
        self.assertEqual(factory.parse_cobertura(self.root, xml), {"src/m.py": {1: 3, 2: 0}})

    def test_coverage_py_json(self):
        text = json.dumps({"files": {"pkg/m.py": {"executed_lines": [1, 2], "missing_lines": [5]}}})
        self.assertEqual(factory.parse_coverage_py_json(self.root, text), {"pkg/m.py": {1: 1, 2: 1, 5: 0}})

    def test_go_strips_module_prefix(self):
        (self.root / "go.mod").write_text("module example.com/app\n")
        text = "mode: set\nexample.com/app/pkg/m.go:3.10,5.2 2 1\nexample.com/app/pkg/m.go:7.1,7.20 1 0\n"
        self.assertEqual(factory.parse_go_cover(self.root, text), {"pkg/m.go": {3: 1, 4: 1, 5: 1, 7: 0}})

    def test_total_percent_with_no_instrumented_lines_is_none(self):
        self.assertEqual(factory.total_percent({}), (None, 0, 0))


class InitTests(unittest.TestCase):
    def test_init_creates_skeleton_and_is_idempotent(self):
        repo = Repo()
        try:
            _, out = repo.f("init-repo", "--kind", "existing")
            for rel in [".factory/config.json", ".factory/.gitignore", "docs/changes/README.md",
                        "docs/decisions/README.md", "docs/business-rules.md", "CLAUDE.md"]:
                self.assertTrue((repo.path / rel).exists(), rel)
            repo.f("init-repo")
            text = (repo.path / "CLAUDE.md").read_text()
            self.assertEqual(text.count(factory.CLAUDE_MD_START), 1)
        finally:
            repo.close()

    def test_existing_claude_md_is_appended_not_replaced(self):
        repo = Repo()
        try:
            (repo.path / "CLAUDE.md").write_text("# Mine\n\nKeep this.\n")
            repo.f("init-repo")
            text = (repo.path / "CLAUDE.md").read_text()
            self.assertIn("Keep this.", text)
            self.assertIn(factory.CLAUDE_MD_START, text)
        finally:
            repo.close()

    def test_config_set_parses_json_or_keeps_string(self):
        repo = Repo()
        try:
            repo.f("init-repo")
            repo.f("config", "--set", "coverage.min_changed=85", "commands.lint=ruff check .")
            self.assertEqual(repo.f("config", "--get", "coverage.min_changed")[1]["value"], 85)
            self.assertEqual(repo.f("config", "--get", "commands.lint")[1]["value"], "ruff check .")
        finally:
            repo.close()


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()
        self.repo.setup_factory()

    def tearDown(self):
        self.repo.close()

    def new(self, title="Add CSV export"):
        return self.repo.f("new", "--title", title, "--request", "Please add CSV export")[1]

    def test_new_creates_branch_state_and_active(self):
        out = self.new()
        self.assertEqual(out["id"], "CR-001")
        self.assertEqual(out["branch"], "cr/001-add-csv-export")
        branch = sh("git rev-parse --abbrev-ref HEAD", self.repo.path).stdout.strip()
        self.assertEqual(branch, "cr/001-add-csv-export")
        self.assertTrue((self.repo.path / out["run_dir"] / "request.md").exists())
        self.assertEqual(self.repo.f("status")[1]["stage"], "intake")

    def test_new_refuses_dirty_tree(self):
        (self.repo.path / "scratch.txt").write_text("x")
        code, out = self.repo.f("new", "--title", "x", check=False)
        self.assertEqual(code, 2)
        self.assertIn("uncommitted", out["error"])

    def test_new_refuses_while_another_cr_is_in_progress(self):
        self.new()
        self.repo.f("commit", "--stage", "intake", "-m", "start")
        code, out = self.repo.f("new", "--title", "second", check=False)
        self.assertEqual(code, 2)
        self.assertIn("still in progress", out["error"])

    def test_advance_validates_transitions_and_done_clears_active(self):
        self.new()
        code, out = self.repo.f("advance", "built", check=False)
        self.assertEqual(code, 2)
        for stage in ["mapped", "spec_drafted", "spec_approved", "tests_written", "tests_approved",
                      "built", "review_approved", "recorded", "done"]:
            self.repo.f("advance", stage)
        self.assertFalse((self.repo.path / ".factory" / "active").exists())

    def test_cr_numbers_increment_after_done(self):
        out = self.new()
        self.repo.f("advance", "aborted", "--note", "test")
        self.repo.f("commit", "--run", out["run_dir"], "--stage", "abort", "-m", "abort", "--force")
        sh("git checkout -q main", self.repo.path)
        self.assertEqual(self.new("Second thing")["id"], "CR-002")

    def test_commit_uses_cr_prefix(self):
        self.new()
        _, out = self.repo.f("commit", "--stage", "spec", "-m", "approved spec")
        self.assertTrue(out["committed"])
        msg = sh("git log -1 --pretty=%s", self.repo.path).stdout.strip()
        self.assertEqual(msg, "CR-001 [spec]: approved spec")
        _, out = self.repo.f("commit", "--stage", "spec", "-m", "again")
        self.assertFalse(out["committed"])

    def _write_test_and_lock(self):
        (self.repo.path / "tests").mkdir()
        (self.repo.path / "tests" / "test_csv.py").write_text("def test_x():\n    assert False\n")
        self.repo.f("advance", "mapped")
        self.repo.f("advance", "spec_drafted")
        self.repo.f("advance", "spec_approved")
        self.repo.f("advance", "tests_written")
        _, out = self.repo.f("lock-tests")
        self.repo.f("advance", "tests_approved")
        return out

    def test_lock_tests_records_only_test_files(self):
        self.new()
        (self.repo.path / "src" / "csv.py").write_text("def export():\n    raise NotImplementedError\n")
        out = self._write_test_and_lock()
        self.assertEqual(out["locked"], ["tests/test_csv.py"])

    def test_verify_locks_detects_modification(self):
        self.new()
        self._write_test_and_lock()
        self.assertEqual(self.repo.f("verify-locks")[0], 0)
        (self.repo.path / "tests" / "test_csv.py").write_text("def test_x():\n    assert True\n")
        code, out = self.repo.f("verify-locks", check=False)
        self.assertEqual(code, 1)
        self.assertEqual(out["modified"], ["tests/test_csv.py"])

    def test_red_records_failing_run(self):
        self.new()
        self.repo.f("config", "--set", "commands.test_files=python3 -c 'import sys; sys.exit(1)' {files}")
        _, out = self.repo.f("red", "--files", "tests/test_csv.py")
        self.assertTrue(out["failed_as_expected"])
        self.assertTrue((self.repo.path / self.repo.f("status")[1]["run_dir"] / "tests-red.json").exists())

    def test_diff_files_splits_source_and_tests(self):
        self.new()
        (self.repo.path / "src" / "csv.py").write_text("x = 1\n")
        (self.repo.path / "tests").mkdir()
        (self.repo.path / "tests" / "test_csv.py").write_text("x = 1\n")
        _, out = self.repo.f("diff-files")
        self.assertEqual(out["source"], ["src/csv.py"])
        self.assertEqual(out["tests"], ["tests/test_csv.py"])

    def test_index_add_and_next_ids(self):
        self.new()
        rules = self.repo.path / "docs" / "business-rules.md"
        rules.write_text(rules.read_text() + "| BR-001 | x | CR-000 | a.py |\n| BR-002 | y | CR-000 | b.py |\n")
        _, ids = self.repo.f("next-ids")
        self.assertEqual(ids, {"next_business_rule": "BR-003", "next_adr": "ADR-001"})
        self.repo.f("index-add", "--summary", "first")
        self.repo.f("index-add", "--summary", "updated")
        idx = (self.repo.path / "docs" / "changes" / "README.md").read_text()
        self.assertEqual(idx.count("[CR-001]"), 1)
        self.assertIn("updated", idx)


class GateTests(unittest.TestCase):
    def make(self, kind="existing"):
        repo = Repo(kind=kind)
        repo.setup_factory()
        repo.f("new", "--title", "Feature")
        self.addCleanup(repo.close)
        return repo

    def check(self, out, name):
        return next(c for c in out["checks"] if c["name"] == name)

    def test_gate_passes_when_everything_is_green(self):
        repo = self.make()
        code, out = repo.f("gate", check=False)
        self.assertEqual(code, 0, out)
        self.assertTrue(out["pass"])
        self.assertTrue((repo.path / repo.f("status")[1]["run_dir"] / "gate.json").exists())

    def test_failing_tests_fail_the_gate(self):
        repo = self.make()
        repo.f("config", "--set", "commands.test=python3 -c 'import sys; sys.exit(3)'")
        code, out = repo.f("gate", check=False)
        self.assertEqual(code, 1)
        self.assertIn("tests", out["failed"])

    def test_total_below_baseline_fails(self):
        repo = self.make()  # baseline 100%
        repo.lcov({"src/app.py": {1: 1, 2: 0}})
        _, out = repo.f("gate", check=False)
        self.assertIn("dropped below the baseline", self.check(out, "coverage")["detail"])

    def test_changed_lines_below_minimum_fail_existing_repo(self):
        repo = self.make()
        (repo.path / "src" / "new.py").write_text("a = 1\nb = 2\nc = 3\nd = 4\ne = 5\n")
        # Baseline file stays at 100%, new file 2 of 5 covered: total 4/7 = 57% < baseline as well.
        repo.lcov({"src/app.py": {1: 1, 2: 1}, "src/new.py": {1: 1, 2: 1, 3: 0, 4: 0, 5: 0}})
        _, out = repo.f("gate", check=False)
        cov = self.check(out, "coverage")
        self.assertEqual(cov["status"], "fail")
        self.assertEqual(cov["changed"]["percent"], 40.0)
        self.assertIn("changed-line coverage 40.0%", cov["detail"])

    def test_changed_line_coverage_ignores_test_files(self):
        repo = self.make()
        (repo.path / "tests").mkdir()
        (repo.path / "tests" / "test_a.py").write_text("x = 1\n")
        repo.lcov({"src/app.py": {1: 1, 2: 1}, "tests/test_a.py": {1: 0}})
        repo.f("config", "--set", "coverage.exclude=[\"tests/**\"]")
        _, out = repo.f("gate", check=False)
        self.assertEqual(self.check(out, "coverage")["status"], "pass", out)

    def test_new_repo_uses_total_80_rule(self):
        repo = self.make(kind="new")
        repo.lcov({"src/app.py": {1: 1, 2: 0}})
        _, out = repo.f("gate", check=False)
        cov = self.check(out, "coverage")
        self.assertEqual(cov["status"], "fail")
        self.assertIn("below the 80% minimum", cov["detail"])

    def test_missing_baseline_fails_existing_repo(self):
        repo = self.make()
        repo.f("config", "--set", "coverage.baseline_total=null")
        _, out = repo.f("gate", check=False)
        self.assertIn("no coverage baseline", self.check(out, "coverage")["detail"])

    def test_stale_report_is_never_used(self):
        repo = self.make()
        (repo.path / "coverage").mkdir(exist_ok=True)
        (repo.path / "coverage" / "lcov.info").write_text("SF:src/app.py\nDA:1,1\nend_of_record\n")
        (repo.path / "tools" / "cov.py").write_text("pass\n")  # succeeds but writes nothing
        _, out = repo.f("gate", check=False)
        self.assertIn("coverage report not found", self.check(out, "coverage")["detail"])

    def test_coverage_not_configured_fails_when_enforced(self):
        repo = self.make()
        repo.f("config", "--set", "commands.coverage=null")
        _, out = repo.f("gate", check=False)
        self.assertEqual(self.check(out, "coverage")["status"], "fail")
        repo.f("config", "--set", "coverage.enforce=false")
        _, out = repo.f("gate", check=False)
        self.assertEqual(self.check(out, "coverage")["status"], "skipped")

    def test_modified_locked_test_fails_gate(self):
        repo = self.make()
        (repo.path / "tests").mkdir()
        (repo.path / "tests" / "test_a.py").write_text("assert False\n")
        repo.f("lock-tests")
        (repo.path / "tests" / "test_a.py").write_text("assert True\n")
        _, out = repo.f("gate", check=False)
        self.assertIn("locked_tests", out["failed"])


class ChangedLinesTests(unittest.TestCase):
    def test_diff_and_untracked_lines(self):
        repo = Repo()
        try:
            base = sh("git rev-parse HEAD", repo.path).stdout.strip()
            (repo.path / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n")
            (repo.path / "src" / "brand_new.py").write_text("x = 1\ny = 2\n")
            ch = factory.changed_lines(repo.path, base)
            self.assertEqual(ch["src/app.py"], {3, 4, 5})
            self.assertEqual(ch["src/brand_new.py"], {1, 2})
        finally:
            repo.close()

    def test_non_utf8_text_file_in_diff_does_not_crash(self):
        # A PDF without NUL bytes is diffed as text by git; its marker line is not UTF-8.
        repo = Repo()
        try:
            base = sh("git rev-parse HEAD", repo.path).stdout.strip()
            (repo.path / "fixture.pdf").write_bytes(b"%PDF-1.7\n%\xbf\xf7\xa2\xfe\n1 0 obj\n<<>>\nendobj\n")
            sh("git add -A && git commit -qm fixture", repo.path)
            (repo.path / "src" / "app.py").write_text("def add(a, b):\n    return a + b\n\ndef sub(a, b):\n    return a - b\n")
            ch = factory.changed_lines(repo.path, base)
            self.assertEqual(ch["src/app.py"], {3, 4, 5})
            self.assertIn("fixture.pdf", ch)
        finally:
            repo.close()

    def test_check_output_with_invalid_utf8_is_captured(self):
        repo = Repo()
        try:
            out = factory.run_check(repo.path, "tests", "printf 'ok \\277 done'", 30)
            self.assertEqual(out["status"], "pass")
            self.assertIn("ok", out["output_tail"])
        finally:
            repo.close()


class GuardHookTests(unittest.TestCase):
    def setUp(self):
        self.repo = Repo()
        self.repo.setup_factory()
        self.repo.f("new", "--title", "Feature")
        (self.repo.path / "tests").mkdir()
        (self.repo.path / "tests" / "test_a.py").write_text("assert False\n")
        for st in ["mapped", "spec_drafted", "spec_approved", "tests_written"]:
            self.repo.f("advance", st)
        self.repo.f("lock-tests")
        self.repo.f("advance", "tests_approved")

    def tearDown(self):
        self.repo.close()

    def hook(self, tool, tool_input, agent_type="software-factory:implementer", via_sh=False):
        payload = {"tool_name": tool, "tool_input": tool_input, "cwd": str(self.repo.path)}
        if agent_type:
            payload["agent_type"] = agent_type
        env = {**os.environ, "CLAUDE_PROJECT_DIR": str(self.repo.path)}
        cmd = [str(GUARD_SH)] if via_sh else [sys.executable, str(GUARD)]
        p = subprocess.run(cmd, input=json.dumps(payload), capture_output=True, text=True, env=env)
        return p.returncode, p.stderr

    def test_implementer_edit_of_locked_test_is_blocked(self):
        code, err = self.hook("Edit", {"file_path": str(self.repo.path / "tests" / "test_a.py")})
        self.assertEqual(code, 2)
        self.assertIn("locked test", err)

    def test_relative_path_is_resolved(self):
        self.assertEqual(self.hook("Write", {"file_path": "tests/test_a.py"})[0], 2)

    def test_shell_wrapper_blocks_too(self):
        self.assertEqual(self.hook("Edit", {"file_path": "tests/test_a.py"}, via_sh=True)[0], 2)

    def test_main_session_is_never_blocked(self):
        self.assertEqual(self.hook("Edit", {"file_path": "tests/test_a.py"}, agent_type=None)[0], 0)

    def test_test_writer_is_allowed(self):
        self.assertEqual(self.hook("Edit", {"file_path": "tests/test_a.py"}, "software-factory:test-writer")[0], 0)

    def test_source_files_are_allowed(self):
        self.assertEqual(self.hook("Edit", {"file_path": "src/app.py"})[0], 0)

    def test_bash_mutations_of_locked_test_are_blocked(self):
        for cmd in ["sed -i '' 's/False/True/' tests/test_a.py", "echo x > tests/test_a.py",
                    "cat a | tee tests/test_a.py", "rm tests/test_a.py", "git checkout -- tests/test_a.py"]:
            self.assertEqual(self.hook("Bash", {"command": cmd})[0], 2, cmd)

    def test_bash_reads_and_test_runs_are_allowed(self):
        for cmd in ["pytest -q tests/test_a.py", "cat tests/test_a.py", "pytest tests/test_a.py > out.txt"]:
            self.assertEqual(self.hook("Bash", {"command": cmd})[0], 0, cmd)

    def test_not_blocked_outside_locked_stages(self):
        self.repo.f("advance", "tests_written")
        self.assertEqual(self.hook("Edit", {"file_path": "tests/test_a.py"})[0], 0)

    def test_no_active_cr_is_a_fast_allow(self):
        (self.repo.path / ".factory" / "active").unlink()
        self.assertEqual(self.hook("Edit", {"file_path": "tests/test_a.py"}, via_sh=True)[0], 0)


if __name__ == "__main__":
    unittest.main()
