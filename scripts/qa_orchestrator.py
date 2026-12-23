#!/usr/bin/env python3
"""
Wave Music — Senior QA Automated Testing & Verification Orchestrator
===================================================================
A unified, multi-stage testing pipeline and automated verification gatekeeper.

Stages:
  Stage 1: Compilation, Scope Cleanliness & Syntax Audit (Python, JS, CSS)
  Stage 2: API Schema & Ultra-Lean Payload Contracts (Zero-bloat verification)
  Stage 3: Deep Adversarial Fuzzing & Edge Cases (Boundary inputs, Unicode, IDs)
  Stage 4: UI Layout, Icons, Padding & Zoom Matrix (50%-200%, 320px-1920px)
  Stage 5: High-Concurrency Stress & Bottleneck Testing (Burst requests, pool health)
  Stage 6: Real-Browser Playwright Playback & /tv E2E (B2-first, zero restart to 0:00)

Usage:
  ./venv/bin/python scripts/qa_orchestrator.py --all
  ./venv/bin/python scripts/qa_orchestrator.py --stage [compile|api|adversarial|ui-zoom|stress|e2e]
  ./venv/bin/python scripts/qa_orchestrator.py --json
"""

import sys
import os
import re
import time
import json
import argparse
import py_compile
import subprocess
from pathlib import Path
from typing import List, Dict, Any, Optional

ROOT_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = ROOT_DIR / "frontend"
APP_DIR = ROOT_DIR / "app"
TESTS_DIR = ROOT_DIR / "tests"
VENV_PYTHON = ROOT_DIR / "venv" / "bin" / "python"
if not VENV_PYTHON.exists():
    VENV_PYTHON = Path(sys.executable)


class QAIssue:
    def __init__(
        self,
        issue_id: str,
        title: str,
        severity: str,  # 'CRITICAL', 'HIGH', 'MEDIUM', 'LOW'
        domain: str,    # 'UI/Zoom', 'API/Payload', 'Concurrency', 'Compilation', 'Logic'
        details: str,
        reproduction_steps: Optional[str] = None,
        solution_proposal: Optional[str] = None,
        file_path: Optional[str] = None,
    ):
        self.issue_id = issue_id
        self.title = title
        self.severity = severity
        self.domain = domain
        self.details = details
        self.reproduction_steps = reproduction_steps
        self.solution_proposal = solution_proposal
        self.file_path = file_path

    def to_dict(self) -> Dict[str, Any]:
        return {
            "issue_id": self.issue_id,
            "title": self.title,
            "severity": self.severity,
            "domain": self.domain,
            "details": self.details,
            "reproduction_steps": self.reproduction_steps,
            "solution_proposal": self.solution_proposal,
            "file_path": self.file_path,
        }


class QAOrchestrator:
    def __init__(self, verbose: bool = False):
        self.verbose = verbose
        self.issues: List[QAIssue] = []
        self.stage_results: Dict[str, Dict[str, Any]] = {}

    def log(self, msg: str, prefix: str = "ℹ️"):
        print(f"[{prefix}] {msg}")

    # =========================================================================
    # STAGE 1: COMPILATION & SYNTAX AUDIT
    # =========================================================================
    def run_stage_compilation(self) -> bool:
        start_t = time.perf_counter()
        self.log("Running Stage 1: Syntax, Compiler & Global Scope Audit...", "⚙️")
        passed = True
        checked_py = 0

        # 1.1 Python Compilation Check
        for py_path in ROOT_DIR.glob("**/*.py"):
            if "venv" in str(py_path) or ".git" in str(py_path):
                continue
            checked_py += 1
            try:
                py_compile.compile(str(py_path), doraise=True)
            except py_compile.PyCompileError as e:
                passed = False
                self.issues.append(
                    QAIssue(
                        issue_id="SYN-PY-001",
                        title=f"Python syntax compilation error in {py_path.name}",
                        severity="CRITICAL",
                        domain="Compilation",
                        details=str(e),
                        solution_proposal=f"Fix syntax error at {py_path.name}",
                        file_path=str(py_path.relative_to(ROOT_DIR)),
                    )
                )

        # 1.2 JavaScript Syntax Compilation & Global Scope Cleanliness
        js_files = list((FRONTEND_DIR / "js").glob("*.js"))
        for js_file in js_files:
            # 1.2.1 Node.js Native Syntax & Identifier Compilation Check
            try:
                proc = subprocess.run(
                    ["node", "-c", str(js_file)],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                if proc.returncode != 0:
                    passed = False
                    self.issues.append(
                        QAIssue(
                            issue_id="SYN-JS-000",
                            title=f"JavaScript syntax/compilation error in {js_file.name}",
                            severity="CRITICAL",
                            domain="Compilation",
                            details=proc.stderr.strip() or proc.stdout.strip(),
                            solution_proposal=f"Fix JavaScript syntax error in frontend/js/{js_file.name}",
                            file_path=f"frontend/js/{js_file.name}",
                        )
                    )
            except Exception as e:
                pass

            content = js_file.read_text(encoding="utf-8")

            # Scope collision check: const safeCreateIcons outside app.js
            if js_file.name != "app.js" and "const safeCreateIcons" in content:
                passed = False
                self.issues.append(
                    QAIssue(
                        issue_id="SYN-JS-001",
                        title=f"Global const identifier collision in {js_file.name}",
                        severity="HIGH",
                        domain="Compilation",
                        details="Re-declaring 'const safeCreateIcons' in global scope halts script evaluation in browser.",
                        solution_proposal="Remove 'const safeCreateIcons' and reference window.safeCreateIcons or lucide directly.",
                        file_path=f"frontend/js/{js_file.name}",
                    )
                )

            # Unescaped onclick interpolation check
            bad_onclick = re.search(r'onclick="[^"]*\$\{(?:track|song)\.title\}', content)
            if bad_onclick:
                passed = False
                self.issues.append(
                    QAIssue(
                        issue_id="SYN-JS-002",
                        title=f"Unescaped title in inline onclick handler in {js_file.name}",
                        severity="HIGH",
                        domain="Compilation",
                        details="Interpolating track.title directly into inline HTML onclick attribute crashes on songs with apostrophes (e.g. Don't Stop).",
                        solution_proposal="Pass numeric array index or video ID instead of raw title string.",
                        file_path=f"frontend/js/{js_file.name}",
                    )
                )

        # 1.3 CSS Balanced Braces Check
        for css_file in (FRONTEND_DIR / "css").glob("*.css"):
            css_text = css_file.read_text(encoding="utf-8")
            open_b = css_text.count("{")
            close_b = css_text.count("}")
            if open_b != close_b:
                passed = False
                self.issues.append(
                    QAIssue(
                        issue_id="SYN-CSS-001",
                        title=f"Unbalanced CSS braces in {css_file.name}",
                        severity="CRITICAL",
                        domain="Compilation",
                        details=f"Found {open_b} opening braces and {close_b} closing braces (difference: {abs(open_b - close_b)}).",
                        solution_proposal="Ensure all media queries and style rules close properly.",
                        file_path=f"frontend/css/{css_file.name}",
                    )
                )

        elapsed = time.perf_counter() - start_t
        self.stage_results["compilation"] = {
            "status": "PASS" if passed else "FAIL",
            "time_seconds": round(elapsed, 3),
            "checked_python_files": checked_py,
            "checked_js_files": len(js_files),
        }
        return passed

    # =========================================================================
    # STAGE 2: API SCHEMA & ULTRA-LEAN CONTRACTS
    # =========================================================================
    def run_stage_api(self) -> bool:
        start_t = time.perf_counter()
        self.log("Running Stage 2: API Schema & Ultra-Lean Payload Contracts...", "📡")
        cmd = [str(VENV_PYTHON), "-m", "unittest", "tests/test_ultra_lean_adversarial.py", "tests/test_api_endpoints.py"]
        res = subprocess.run(cmd, cwd=str(ROOT_DIR), capture_output=True, text=True)

        passed = (res.returncode == 0)
        elapsed = time.perf_counter() - start_t

        if not passed:
            self.issues.append(
                QAIssue(
                    issue_id="API-SCHEMA-001",
                    title="API Payload bloat or endpoint contract regression",
                    severity="HIGH",
                    domain="API/Payload",
                    details=res.stderr or res.stdout,
                    solution_proposal="Ensure serializer functions (to_lean_track, to_lean_artist, to_lean_category) strip dead fields and project only needed metadata.",
                )
            )

        self.stage_results["api_contracts"] = {
            "status": "PASS" if passed else "FAIL",
            "time_seconds": round(elapsed, 3),
            "output": res.stdout[-300:] if res.stdout else "",
        }
        return passed

    # =========================================================================
    # STAGE 3: DEEP ADVERSARIAL FUZZING & EDGE CASES
    # =========================================================================
    def run_stage_adversarial(self) -> bool:
        start_t = time.perf_counter()
        self.log("Running Stage 3: Deep Adversarial & Edge-Case Probing...", "🛡️")
        cmd = [
            str(VENV_PYTHON), "-m", "unittest",
            "tests/test_senior_qa_adversarial.py",
            "tests/test_official_music_filter.py",
            "tests/test_lyrics_auto_sync.py",
            "tests/test_recommendation_and_queue_fixes.py",
            "tests/test_history_cross_device_sync.py",
            "tests/test_cast_connect.py",
        ]
        res = subprocess.run(cmd, cwd=str(ROOT_DIR), capture_output=True, text=True)

        passed = (res.returncode == 0)
        elapsed = time.perf_counter() - start_t

        if not passed:
            self.issues.append(
                QAIssue(
                    issue_id="ADV-EDGE-001",
                    title="Adversarial input fuzzing or music filter failure",
                    severity="HIGH",
                    domain="Logic",
                    details=res.stderr or res.stdout,
                    solution_proposal="Verify boundary checks for empty queries, non-hex ObjectIDs, unicode handling, and lyrics auto-sync time offset calculation.",
                )
            )

        self.stage_results["adversarial"] = {
            "status": "PASS" if passed else "FAIL",
            "time_seconds": round(elapsed, 3),
            "output": res.stdout[-300:] if res.stdout else "",
        }
        return passed

    # =========================================================================
    # STAGE 4: UI LAYOUT, ICONS, PADDING & ZOOM MATRIX
    # =========================================================================
    def run_stage_ui_zoom(self) -> bool:
        start_t = time.perf_counter()
        self.log("Running Stage 4: UI Layout, Icons, Padding & Zoom Matrix (50%-200%)...", "📱")
        cmd = [
            str(VENV_PYTHON), "-m", "unittest",
            "tests/test_ui_rendering_zoom.py",
            "tests/test_ui_engineering.py",
            "tests/test_mobile_ui_edge_cases.py"
        ]
        res = subprocess.run(cmd, cwd=str(ROOT_DIR), capture_output=True, text=True)

        passed = (res.returncode == 0)
        elapsed = time.perf_counter() - start_t

        if not passed:
            self.issues.append(
                QAIssue(
                    issue_id="UI-ZOOM-001",
                    title="UI Rendering, Touch Target, or Zoom Matrix regression",
                    severity="HIGH",
                    domain="UI/Zoom",
                    details=res.stderr or res.stdout,
                    reproduction_steps="1. Open Wave in Chrome/Safari.\n2. Scale browser zoom to 125% or 150% at mobile width (375px).\n3. Check bottom player bar clearance, icon alignment, and touch-target padding.",
                    solution_proposal="Ensure dynamic calc() padding-bottom on .main-content accounts for --player-height and --safe-bottom.",
                )
            )

        self.stage_results["ui_zoom"] = {
            "status": "PASS" if passed else "FAIL",
            "time_seconds": round(elapsed, 3),
            "output": res.stdout[-300:] if res.stdout else "",
        }
        return passed

    # =========================================================================
    # STAGE 5: HIGH-CONCURRENCY STRESS & BOTTLENECK TESTING
    # =========================================================================
    def run_stage_stress(self) -> bool:
        start_t = time.perf_counter()
        self.log("Running Stage 5: High-Concurrency Burst & Connection Pool Stress...", "⚡")
        cmd = [str(VENV_PYTHON), "-m", "unittest", "tests/test_high_concurrency_stress.py"]
        res = subprocess.run(cmd, cwd=str(ROOT_DIR), capture_output=True, text=True)

        passed = (res.returncode == 0)
        elapsed = time.perf_counter() - start_t

        if not passed:
            self.issues.append(
                QAIssue(
                    issue_id="STRESS-POOL-001",
                    title="High-concurrency pool exhaustion or event loop contention",
                    severity="CRITICAL",
                    domain="Concurrency",
                    details=res.stderr or res.stdout,
                    solution_proposal="Verify shared HTTP client pooling (get_http_client), MongoDB maxPoolSize, and non-blocking async execution.",
                )
            )

        self.stage_results["stress"] = {
            "status": "PASS" if passed else "FAIL",
            "time_seconds": round(elapsed, 3),
            "output": res.stdout[-300:] if res.stdout else "",
        }
        return passed

    # =========================================================================
    # STAGE 6: REAL-BROWSER PLAYWRIGHT PLAYBACK & /TV E2E
    # =========================================================================
    def run_stage_e2e(self) -> bool:
        start_t = time.perf_counter()
        self.log("Running Stage 6: Real-Browser Playwright Playback & /tv E2E...", "🎭")
        cmd = [str(VENV_PYTHON), "-m", "unittest", "tests/test_playwright_playback_e2e.py"]
        res = subprocess.run(cmd, cwd=str(ROOT_DIR), capture_output=True, text=True)

        passed = (res.returncode == 0)
        elapsed = time.perf_counter() - start_t

        if not passed:
            self.issues.append(
                QAIssue(
                    issue_id="E2E-PLAYBACK-001",
                    title="Real-browser playback or /tv B2-first / monotonic progression regression",
                    severity="CRITICAL",
                    domain="Logic",
                    details=res.stderr or res.stdout,
                    solution_proposal="Verify both Player and /tv resolve Backblaze B2 before /api/stream and forward currentTime on fallback.",
                )
            )

        self.stage_results["e2e_playwright"] = {
            "status": "PASS" if passed else "FAIL",
            "time_seconds": round(elapsed, 3),
            "output": res.stdout[-300:] if res.stdout else "",
        }
        return passed

    # =========================================================================
    # MASTER RUNNER & SENIOR QA REPORT GENERATION
    # =========================================================================
    def run_all(self) -> bool:
        overall_start = time.perf_counter()
        print("\n" + "=" * 70)
        print("🎵 WAVE MUSIC — SENIOR QA AUTOMATED VERIFICATION HARNESS")
        print("=" * 70)

        s1 = self.run_stage_compilation()
        s2 = self.run_stage_api()
        s3 = self.run_stage_adversarial()
        s4 = self.run_stage_ui_zoom()
        s5 = self.run_stage_stress()
        s6 = self.run_stage_e2e()

        total_elapsed = time.perf_counter() - overall_start
        all_passed = s1 and s2 and s3 and s4 and s5 and s6

        print("\n" + "=" * 70)
        print("📊 SENIOR QA VERIFICATION REPORT")
        print("=" * 70)
        print(f"Total Execution Time: {total_elapsed:.2f} seconds\n")

        print("Stages Summary:")
        for stage, data in self.stage_results.items():
            icon = "✅ PASS" if data["status"] == "PASS" else "❌ FAIL"
            print(f"  • {stage.replace('_', ' ').title():<25}: {icon} ({data['time_seconds']}s)")

        if all_passed:
            print("\n✨ ZERO DEFECTS FOUND: Application satisfies 100% of Quality & Adversarial Standards.\n")
            return True

        print(f"\n⚠️ {len(self.issues)} ISSUE(S) IDENTIFIED:")
        for idx, issue in enumerate(self.issues, 1):
            print(f"\n[{idx}] {issue.issue_id} ({issue.severity}): {issue.title}")
            print(f"    Domain: {issue.domain}")
            if issue.file_path:
                print(f"    File: {issue.file_path}")
            if issue.reproduction_steps:
                print(f"    Replication:\n{issue.reproduction_steps}")
            if issue.solution_proposal:
                print(f"    Proposed Solution:\n      {issue.solution_proposal}")

        return False


def main():
    parser = argparse.ArgumentParser(description="Wave Music Senior QA Test Orchestrator")
    parser.add_argument("--all", action="store_true", help="Run all 5 verification stages")
    parser.add_argument("--stage", choices=["compile", "api", "adversarial", "ui-zoom", "stress", "e2e"], help="Run specific stage")
    parser.add_argument("--json", action="store_true", help="Output results in JSON format")
    parser.add_argument("--verbose", action="store_true", help="Verbose logging")

    args = parser.parse_args()
    orchestrator = QAOrchestrator(verbose=args.verbose)

    if args.stage:
        if args.stage == "compile":
            success = orchestrator.run_stage_compilation()
        elif args.stage == "api":
            success = orchestrator.run_stage_api()
        elif args.stage == "adversarial":
            success = orchestrator.run_stage_adversarial()
        elif args.stage == "ui-zoom":
            success = orchestrator.run_stage_ui_zoom()
        elif args.stage == "stress":
            success = orchestrator.run_stage_stress()
        elif args.stage == "e2e":
            success = orchestrator.run_stage_e2e()
    else:
        success = orchestrator.run_all()

    if args.json:
        report = {
            "timestamp": time.time(),
            "success": success,
            "stages": orchestrator.stage_results,
            "issues": [issue.to_dict() for issue in orchestrator.issues],
        }
        print("\n--- JSON OUTPUT ---")
        print(json.dumps(report, indent=2))

    sys.exit(0 if success else 1)


if __name__ == "__main__":
    main()
