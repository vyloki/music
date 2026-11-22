---
name: wave-mobile-edge-tester
description: >-
  Automated testing, diagnosis, and self-healing engine for mobile touch interactions,
  hover-trap prevention, audio gesture priming, and UI edge cases in the Wave Music application.
  Use when testing, verifying, or automatically remediating mobile responsiveness, double-tap
  play issues, audio player state machine desynchronization, or touch-action click delays.
---

# Wave Music App — Mobile UI & Edge-Case Quality Assurance

This skill defines standards, verification workflows, and automated repair procedures for mobile touch interactions, HTML5 audio gesture restrictions, CSS hover traps, and responsive edge cases across the Wave Music web application.

---

## 1. Core Principles: Mobile Touch & Audio Player State Machine

### 1.1 The Double-Tap / Hover Trap Problem on Mobile
Mobile browsers (iOS WebKit and Android Chromium) simulate mouse hover on touch screens:
- If an interactive element (e.g., `.track-card-play`, `.album-card-art-overlay`) has `opacity: 0` by default and is revealed only via `:hover`, a user's first touch applies the `:hover` pseudo-class (revealing the button) rather than dispatching a `click` event.
- The user is then forced to tap a second time to trigger playback.
- **Rule**: All hover-revealed action buttons must be guarded with `@media (hover: hover) and (pointer: fine)`.
- On touchscreens (`@media (hover: none), (pointer: coarse)` and `@media (max-width: 768px)`), interactive controls must remain visible (`opacity: 0.95`, `pointer-events: auto`), allowing immediate single-tap execution.

### 1.2 WebKit iOS Click Delivery & Pointer Events
- iOS Safari does not reliably deliver `click` events to generic `<div>` containers unless:
  1. The container explicitly declares `cursor: pointer;`.
  2. The container declares `touch-action: manipulation;` (eliminates the 300ms double-tap zoom delay).
  3. Interactive elements declare ARIA roles: `role="button"` and `tabindex="0"`.

### 1.3 Audio Session Priming & Native Ground Truth
- **Audio Unlocking**: Mobile browsers block unprompted audio playback. The application must prime the `<audio>` element on the very first user interaction (`touchstart`, `touchend`, `click`, `pointerdown`) with a micro-play/pause cycle.
- **Ground Truth State**: Never rely solely on synthetic JavaScript flags (e.g. `this.isPlaying`) for toggling playback. Always inspect `this.audio.paused`. If `this.audio.paused` is `true`, tapping Play must ALWAYS execute `this.audio.play()`, never `pause()`.
- **Pre-Pause on Source Switch**: Before updating `this.audio.src = streamSrc`, always invoke `this.audio.pause()` to safely abort preceding playback streams and eliminate WebKit `AbortError`.

---

## 2. Automated Edge-Case Testing & Self-Healing Suite

Wave includes a dedicated automated scanner and auto-fix script at `scripts/mobile_ui_edge_tester.py`.

### 2.1 Running the Audit
Execute the automated auditor using the project virtual environment:
```bash
./venv/bin/python scripts/mobile_ui_edge_tester.py
```

### 2.2 Automatically Remediating Issues
To automatically fix detected issues in CSS and JS:
```bash
./venv/bin/python scripts/mobile_ui_edge_tester.py --fix
```

### 2.3 Running Full Regression Verification
Run both the edge tester and the complete pytest suite:
```bash
./venv/bin/python scripts/mobile_ui_edge_tester.py --test-all
```
Or directly via pytest:
```bash
./venv/bin/python -m pytest tests/test_mobile_ui_edge_cases.py
```

---

## 3. Edge-Case Diagnostic Checklist

When creating or modifying frontend views, verify against these 10 edge criteria:

| ID | Category | Checkpoint | Requirement |
|---|---|---|---|
| **EDGE_001** | CSS Hover | Play button hover trap | `.track-card-play` visible on `@media (hover: none)` / mobile |
| **EDGE_002** | CSS Hover | Album art overlay trap | `.album-card-art-overlay` visible on touchscreens |
| **EDGE_003** | Responsiveness | Mobile click delay | `touch-action: manipulation` on cards and buttons |
| **EDGE_004** | iOS Tap | Clickable target cursor | `cursor: pointer` on all `.track-card` and interactive elements |
| **EDGE_005** | Audio Session | Unlock routine | `unlockAudio()` primes native audio on first touch gesture |
| **EDGE_006** | State Machine | Ground truth | `togglePlay()` checks `this.audio.paused` |
| **EDGE_007** | WebKit Audio | AbortError prevention | `audio.pause()` called before `audio.src = streamSrc` |
| **EDGE_008** | UX Recovery | Deadlock prevention | `_currentLoadingId = null` reset on playback rejection |
| **EDGE_009** | Safe Area | Mobile notch layout | `viewport-fit=cover` and `env(safe-area-inset-bottom)` |
| **EDGE_010** | Accessibility | Keyboard & Tap roles | `role="button"` and `tabindex="0"` on interactive divs |

---

## 4. Verification Workflow

Before closing any mobile UI or playback interaction ticket:
1. Run `./venv/bin/python scripts/mobile_ui_edge_tester.py` — ensure 0 issues reported.
2. Run `./venv/bin/python -m pytest tests/test_mobile_ui_edge_cases.py` — ensure 100% test pass rate.
3. Run `python -m py_compile app/main.py` — ensure clean backend compilation.
4. Verify HTTP pre-flight checks (`/api/health`, `/api/search/moods`).
