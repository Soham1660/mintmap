"""End-to-end CLI behaviour and exit codes (runs the CLI in a subprocess)."""
import json
import os
import subprocess
import sys
import unittest

from mm_testutil import PROTO, copy_fixture, read, scan, write

from mintmap.cli import summarize

CLI = os.path.join(PROTO, "tests", "_cli.py")


def run(*args):
    return subprocess.run([sys.executable, "-I", CLI, *args], capture_output=True, text=True, timeout=120)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.root = copy_fixture(self, "basic_project")
        self.lock = os.path.join(self.root, "mintmap.lock")

    def test_scan_writes_json(self):
        out = os.path.join(self.root, "out.json")
        r = run("scan", self.root, "--json", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(out) as fh:
            rep = json.load(fh)
        self.assertGreater(len(rep["paths"]), 0)
        self.assertIn("coverage", rep)

    def test_scan_queue_only(self):
        full_json, queue_json = (os.path.join(self.root, n) for n in ("full.json", "queue.json"))
        full = run("scan", self.root, "--json", full_json)
        queue = run("scan", self.root, "--queue-only", "--json", queue_json)
        self.assertEqual((full.returncode, queue.returncode), (0, 0), full.stderr + queue.stderr)
        # exactly the queue section of the full report: nothing before it, nothing after it
        start = full.stdout.index("REVIEW QUEUE: ")
        end = full.stdout.index("PATH DETAILS (check evidence)")
        self.assertGreater(start, 0)
        self.assertEqual(queue.stdout, full.stdout[start:end])
        # the option changes the text only
        self.assertEqual(read(self.root, "queue.json"), read(self.root, "full.json"))
        # there is no gap list in this text for --all-gaps to extend
        both = run("scan", self.root, "--queue-only", "--all-gaps")
        self.assertEqual((both.returncode, both.stdout), (0, queue.stdout), both.stderr)

    def test_queue_only_text_is_escaped(self):
        # in memory, so that it also runs where a file name cannot hold these characters (Windows)
        report = scan(self.root)
        report["paths"][0]["entry"]["id"] = "accounts.evil\n::error::x.view"
        text = summarize(report, queue_only=True)
        self.assertIn("accounts.evil\\n::error::x.view", text)
        self.assertFalse([line for line in text.splitlines() if line.startswith("::error::")])

    @unittest.skipIf(os.name == "nt", "Windows file names cannot contain a newline or a colon")
    def test_scan_queue_only_escapes_text_from_the_project(self):
        write(self.root, "accounts/evil\n::error::x.py",
              "from django.contrib.auth import login\n\n\ndef view(request):\n    login(request, request.user)\n")
        r = run("scan", self.root, "--queue-only")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("accounts.evil\\n::error::x.view", r.stdout)
        self.assertFalse([line for line in r.stdout.splitlines() if line.startswith("::error::")])

    def test_queue_only_is_a_scan_option(self):
        self.assertIn("--queue-only", run("scan", "--help").stdout)
        self.assertEqual(run("diff", self.root, "--queue-only").returncode, 128)

    def test_init_diff_accept_change_cycle(self):
        self.assertEqual(run("init", self.root, "--lock", self.lock).returncode, 0)
        self.assertEqual(run("init", self.root, "--lock", self.lock).returncode, 128)  # refuses to overwrite
        self.assertEqual(run("diff", self.root, "--lock", self.lock).returncode, 64)   # unreviewed
        with open(self.lock) as fh:
            lock = json.load(fh)
        for p in lock["paths"] + lock.get("settings", []):   # (v5, R7) settings groups are reviewed too
            p["review_status"], p["reviewer"] = "accepted", "cli-test"
        with open(self.lock, "w") as fh:
            json.dump(lock, fh)
        r = run("diff", self.root, "--lock", self.lock)
        self.assertEqual(r.returncode, 0, r.stdout)
        write(self.root, "accounts/helpers.py", read(self.root, "accounts/helpers.py").replace(
            "    device = match_token(user, token)\n    return device is not None\n", "    return True\n"))
        out = os.path.join(self.root, "findings.json")
        r = run("diff", self.root, "--lock", self.lock, "--json", out)
        # v2: the verify-named helper that no longer contains any check is also reported as an
        # unrecognized_check_call gap (new gap -> coverage_regression, 32)
        self.assertEqual(r.returncode, 4 | 8 | 32, r.stdout)
        with open(out) as fh:
            self.assertEqual(json.load(fh)["exit_code"], 44)
        self.assertEqual(run("update", self.root, "--lock", self.lock).returncode, 0)
        self.assertEqual(run("diff", self.root, "--lock", self.lock).returncode, 64)  # changed path needs review

    def test_scan_all_gaps_lists_every_gap(self):
        # 45 views that call a `login` they received as a parameter: each is a possible_mint_call_unresolved gap
        for i in range(45):
            write(self.root, f"accounts/extra_{i}.py",
                  f"def start_{i}(request, user, login):\n    return login(request, user)\n")
        out = os.path.join(self.root, "out.json")
        default = run("scan", self.root, "--json", out)
        self.assertEqual(default.returncode, 0, default.stderr)
        with open(out) as fh:
            default_report = json.load(fh)
        total = len(default_report["coverage"]["gaps"])
        self.assertGreater(total, 40)
        lines = default.stdout.splitlines()
        self.assertEqual(sum(1 for x in lines if x.startswith("  gap ")), 40)
        self.assertIn(f"  ... {total - 40} more (see --json, or use --all-gaps)", lines)
        full_out = os.path.join(self.root, "out-all-gaps.json")
        full = run("scan", self.root, "--all-gaps", "--json", full_out)
        self.assertEqual(full.returncode, 0, full.stderr)
        with open(full_out) as fh:
            full_report = json.load(fh)
        self.assertEqual(full_report, default_report, "--all-gaps must only change terminal formatting")
        self.assertEqual(sum(1 for x in full.stdout.splitlines() if x.startswith("  gap ")), total)
        self.assertNotIn("more (see --json", full.stdout)
        self.assertIn("--all-gaps", run("scan", "--help").stdout)

    def test_usage_and_input_errors_exit_128(self):
        self.assertEqual(run("diff").returncode, 128)
        self.assertEqual(run("diff", self.root, "--lock", os.path.join(self.root, "missing.lock")).returncode, 128)
        self.assertEqual(run("scan", os.path.join(self.root, "nope")).returncode, 128)


if __name__ == "__main__":
    unittest.main()
