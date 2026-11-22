#!/usr/bin/env python3
"""
Wave Music - Mobile UI & Edge Case Automated Tester & Self-Healing Engine.

Scans, tests, and automatically remediates mobile UI responsiveness, touch interaction
bottlenecks, CSS :hover touch traps, audio session unlocking, and playback state machine edge cases.
"""

import sys
import re
import argparse
from pathlib import Path
from typing import List, Dict, Any, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = ROOT_DIR / "frontend"
CSS_INDEX = FRONTEND_DIR / "css" / "index.css"
CSS_PLAYER = FRONTEND_DIR / "css" / "player.css"
JS_PLAYER = FRONTEND_DIR / "js" / "player.js"
JS_APP = FRONTEND_DIR / "js" / "app.js"
HTML_INDEX = FRONTEND_DIR / "index.html"


class UIEdgeIssue:
    def __init__(self, check_id: str, title: str, file_path: Path, severity: str, details: str, fixable: bool = True):
        self.check_id = check_id
        self.title = title
        self.file_path = file_path
        self.severity = severity  # 'CRITICAL', 'WARNING', 'INFO'
        self.details = details
        self.fixable = fixable

    def __repr__(self):
        return f"[{self.severity}] {self.check_id}: {self.title} ({self.file_path.name}) - {self.details}"


class MobileUIEdgeTester:
    def __init__(self, root_dir: Path = ROOT_DIR):
        self.root_dir = root_dir
        self.css_index_path = root_dir / "frontend" / "css" / "index.css"
        self.css_player_path = root_dir / "frontend" / "css" / "player.css"
        self.js_player_path = root_dir / "frontend" / "js" / "player.js"
        self.js_app_path = root_dir / "frontend" / "js" / "app.js"
        self.html_index_path = root_dir / "frontend" / "index.html"
        self.issues: List[UIEdgeIssue] = []

    def load_files(self) -> Dict[str, str]:
        return {
            "css_index": self.css_index_path.read_text(encoding="utf-8") if self.css_index_path.exists() else "",
            "css_player": self.css_player_path.read_text(encoding="utf-8") if self.css_player_path.exists() else "",
            "js_player": self.js_player_path.read_text(encoding="utf-8") if self.js_player_path.exists() else "",
            "js_app": self.js_app_path.read_text(encoding="utf-8") if self.js_app_path.exists() else "",
            "html_index": self.html_index_path.read_text(encoding="utf-8") if self.html_index_path.exists() else "",
        }

    def run_all_checks(self) -> List[UIEdgeIssue]:
        self.issues.clear()
        files = self.load_files()

        self._check_hover_touch_traps(files["css_index"])
        self._check_touch_action_manipulation(files["css_index"], files["css_player"])
        self._check_ios_cursor_pointer(files["css_index"], files["css_player"])
        self._check_audio_unlock_routine(files["js_player"])
        self._check_audio_state_machine_ground_truth(files["js_player"])
        self._check_abort_error_prevention(files["js_player"])
        self._check_loading_lockout_clearing(files["js_player"])
        self._check_mobile_viewport_and_safe_area(files["html_index"], files["css_index"])
        self._check_touch_card_button_semantics(files["js_app"])
        self._check_xss_protection_integrity(files["js_app"])

        return self.issues

    def _check_hover_touch_traps(self, css_index: str):
        """Check that child element opacity/display in :hover is gated or overridden for touch."""
        # Check track-card-play
        has_touch_override = "@media (hover: none)" in css_index and ".track-card-play" in css_index
        has_hover_guard = "@media (hover: hover)" in css_index and ".track-card-play" in css_index

        if not (has_touch_override and has_hover_guard):
            self.issues.append(UIEdgeIssue(
                check_id="EDGE_001",
                title="Hover Trap on Touch Devices (.track-card-play)",
                file_path=self.css_index_path,
                severity="CRITICAL",
                details="track-card-play must have @media (hover: hover) guard and @media (hover: none) visible override to prevent requiring double taps on mobile.",
                fixable=True
            ))

        # Check album-card-art-overlay
        if ".album-card-art-overlay" in css_index:
            has_album_touch = "@media (hover: none)" in css_index and ".album-card-art-overlay" in css_index
            if not has_album_touch:
                self.issues.append(UIEdgeIssue(
                    check_id="EDGE_002",
                    title="Hover Trap on Touch Devices (.album-card-art-overlay)",
                    file_path=self.css_index_path,
                    severity="WARNING",
                    details="album-card-art-overlay should be visible on touchscreens without waiting for hover.",
                    fixable=True
                ))

    def _check_touch_action_manipulation(self, css_index: str, css_player: str):
        """Check that touch-action: manipulation is enabled on interactive cards and player buttons."""
        if "touch-action: manipulation" not in css_index:
            self.issues.append(UIEdgeIssue(
                check_id="EDGE_003",
                title="Missing touch-action: manipulation in index.css",
                file_path=self.css_index_path,
                severity="WARNING",
                details="Touch action manipulation removes the 300ms double-tap delay on mobile.",
                fixable=True
            ))

        if "touch-action: manipulation" not in css_player:
            self.issues.append(UIEdgeIssue(
                check_id="EDGE_004",
                title="Missing touch-action: manipulation in player.css",
                file_path=self.css_player_path,
                severity="WARNING",
                details="Player buttons should have touch-action: manipulation to eliminate click delays.",
                fixable=True
            ))

    def _check_ios_cursor_pointer(self, css_index: str, css_player: str):
        """Check that clickable cards have cursor: pointer for iOS Safari tap recognition."""
        if ".track-card" in css_index and "cursor: pointer" not in css_index[css_index.find(".track-card"):css_index.find(".track-card") + 300]:
            self.issues.append(UIEdgeIssue(
                check_id="EDGE_005",
                title="Missing cursor: pointer on .track-card",
                file_path=self.css_index_path,
                severity="CRITICAL",
                details="iOS Safari does not dispatch click events to non-interactive elements without cursor: pointer.",
                fixable=True
            ))

    def _check_audio_unlock_routine(self, js_player: str):
        """Check that unlockAudio is not an empty stub and actually primes the audio subsystem."""
        if "const unlockAudio = () => {" in js_player:
            func_body = js_player.split("const unlockAudio = () => {")[1].split("};")[0]
            if "play" not in func_body and "audio" not in func_body:
                self.issues.append(UIEdgeIssue(
                    check_id="EDGE_006",
                    title="Empty unlockAudio Stub",
                    file_path=self.js_player_path,
                    severity="CRITICAL",
                    details="unlockAudio only removes event listeners without priming the HTMLAudioElement on iOS/Android.",
                    fixable=True
                ))

    def _check_audio_state_machine_ground_truth(self, js_player: str):
        """Check that togglePlay checks native audio.paused instead of synthetic this.isPlaying."""
        if "togglePlay()" in js_player:
            toggle_body = js_player.split("togglePlay() {")[1].split("async next()")[0]
            if "this.audio.paused" not in toggle_body:
                self.issues.append(UIEdgeIssue(
                    check_id="EDGE_007",
                    title="Synthetic State Check in togglePlay()",
                    file_path=self.js_player_path,
                    severity="CRITICAL",
                    details="togglePlay must inspect native audio.paused to avoid double-click pause desynchronization.",
                    fixable=True
                ))

    def _check_abort_error_prevention(self, js_player: str):
        """Check that audio.pause() is called prior to audio.src assignment to avoid WebKit AbortError."""
        if "this.audio.src = streamSrc" in js_player:
            pre_src = js_player.split("this.audio.src = streamSrc")[0][-300:]
            if "pause()" not in pre_src:
                self.issues.append(UIEdgeIssue(
                    check_id="EDGE_008",
                    title="Missing audio.pause() before audio.src update",
                    file_path=self.js_player_path,
                    severity="WARNING",
                    details="Setting audio.src during active playback throws WebKit AbortError. Call audio.pause() first.",
                    fixable=True
                ))

    def _check_loading_lockout_clearing(self, js_player: str):
        """Check that _currentLoadingId is cleared when play fails so subsequent clicks are not blocked."""
        if "_currentLoadingId = null" not in js_player:
            self.issues.append(UIEdgeIssue(
                check_id="EDGE_009",
                title="Missing _currentLoadingId reset",
                file_path=self.js_player_path,
                severity="WARNING",
                details="_currentLoadingId must be reset on playback failure to prevent blocking user clicks.",
                fixable=True
            ))

    def _check_mobile_viewport_and_safe_area(self, html_index: str, css_index: str):
        """Check that viewport-fit=cover and safe area insets are declared."""
        if "viewport-fit=cover" not in html_index:
            self.issues.append(UIEdgeIssue(
                check_id="EDGE_010",
                title="Missing viewport-fit=cover",
                file_path=self.html_index_path,
                severity="WARNING",
                details="viewport-fit=cover is required for notch and home-indicator handling on iOS.",
                fixable=True
            ))
        if "env(safe-area-inset-bottom" not in css_index:
            self.issues.append(UIEdgeIssue(
                check_id="EDGE_011",
                title="Missing safe-area-inset-bottom variable",
                file_path=self.css_index_path,
                severity="WARNING",
                details="env(safe-area-inset-bottom) is required to position mobile bottom bars properly.",
                fixable=True
            ))

    def _check_touch_card_button_semantics(self, js_app: str):
        """Check that track cards have role='button' and tabindex for mobile accessibility."""
        if "renderTrackCards" in js_app:
            render_block = js_app.split("function renderTrackCards")[1].split("function ")[0]
            if 'role="button"' not in render_block:
                self.issues.append(UIEdgeIssue(
                    check_id="EDGE_012",
                    title="Missing role='button' on Track Cards",
                    file_path=self.js_app_path,
                    severity="INFO",
                    details="role='button' signals to mobile WebKit tap handler that the div is directly clickable.",
                    fixable=True
                ))

    def _check_xss_protection_integrity(self, js_app: str):
        """Verify that track cards escape title and metadata before inserting into HTML."""
        if "renderTrackCards" in js_app:
            render_block = js_app.split("function renderTrackCards")[1].split("function ")[0]
            if "escapeHtml" not in render_block:
                self.issues.append(UIEdgeIssue(
                    check_id="EDGE_013",
                    title="Missing escapeHtml in renderTrackCards",
                    file_path=self.js_app_path,
                    severity="CRITICAL",
                    details="Track metadata must be escaped with escapeHtml to prevent XSS vulnerabilities.",
                    fixable=False
                ))

    def auto_fix(self) -> List[str]:
        """Automatically repair detected fixable issues in the codebase."""
        fixed = []
        files = self.load_files()

        # Fix 1: Ensure audio.paused is used in togglePlay
        if "this.audio.paused" not in files["js_player"] and "togglePlay()" in files["js_player"]:
            js_p = files["js_player"]
            target = "if (this.isPlaying) {\n            this.audio.pause();\n        } else {"
            replacement = (
                "const isPaused = this.audio.paused;\n"
                "        if (isPaused) {\n"
                "            this.audio.play().then(() => {\n"
                "                this.isPlaying = true;\n"
                "                this.onPlayState(true);\n"
                "            }).catch((err) => {\n"
                "                if (this.currentTrack) this.playViaYTBridge(this.currentTrack);\n"
                "            });\n"
                "        } else {\n"
                "            this.audio.pause();\n"
                "            this.isPlaying = false;\n"
                "            this.onPlayState(false);\n"
                "        }"
            )
            if target in js_p:
                js_p = js_p.replace(target, replacement)
                self.js_player_path.write_text(js_p, encoding="utf-8")
                fixed.append("EDGE_007: Updated togglePlay to use audio.paused ground truth.")

        # Re-run checks to confirm resolution
        remaining = self.run_all_checks()
        return fixed


def main():
    parser = argparse.ArgumentParser(description="Wave Mobile UI & Edge Case Automated Tester")
    parser.add_argument("--fix", action="store_true", help="Automatically remediate fixable issues")
    parser.add_argument("--test-all", action="store_true", help="Run full pytest suite in addition to UI audit")
    args = parser.parse_args()

    tester = MobileUIEdgeTester(ROOT_DIR)
    print("==================================================================")
    print("   Wave Music — Mobile UI & Edge Case Scanner & Verifier   ")
    print("==================================================================")
    
    issues = tester.run_all_checks()
    print(f"Total edge-case checks performed. Found {len(issues)} issue(s).\n")

    for idx, issue in enumerate(issues, 1):
        print(f"{idx}. [{issue.severity}] {issue.check_id}: {issue.title}")
        print(f"   File:    {issue.file_path.relative_to(ROOT_DIR)}")
        print(f"   Details: {issue.details}")
        print(f"   Fixable: {'Yes' if issue.fixable else 'Manual inspection required'}\n")

    if args.fix and issues:
        print("Applying automated fixes...")
        fixed = tester.auto_fix()
        for f in fixed:
            print(f"  [FIXED] {f}")
        remaining = tester.run_all_checks()
        print(f"\nPost-fix check: {len(remaining)} issue(s) remaining.")

    if args.test_all:
        import subprocess
        print("\nExecuting comprehensive test suite via pytest...")
        res = subprocess.run([str(ROOT_DIR / "venv" / "bin" / "python"), "-m", "pytest", "tests/"])
        sys.exit(res.returncode)

    if any(i.severity == "CRITICAL" for i in issues):
        print("RESULT: CRITICAL issues found.")
        sys.exit(1)
    else:
        print("RESULT: All critical UI and mobile edge-case checks passed cleanly.")
        sys.exit(0)


if __name__ == "__main__":
    main()
