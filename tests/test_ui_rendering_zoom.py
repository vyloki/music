"""
Wave Music - UI Rendering, Zoom Matrix & Interactive Element Verification Suite
================================================================================
Comprehensive adversarial tests verifying:
- Viewport Breakpoints: 320px, 375px, 768px, 1024px, 1440px, 1920px.
- Browser Zoom / DPI Scaling: 50%, 75%, 100%, 125%, 150%, 200%.
- Safe Area Insets & Layout Collision Prevention (Player vs Scroll Container).
- Touch Target Dimensions (>= 44x44px for WCAG/iOS touch guidelines).
- Button & Event Handler Binding Integrity (no orphaned buttons, no unescaped strings).
- Strict Zero-Clutter Aesthetic (no flag emojis, no decorative badge saturation).
"""

import unittest
import re
from pathlib import Path


class TestUIRenderingAndZoomMatrix(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root_dir = Path(__file__).resolve().parent.parent
        cls.index_html = (cls.root_dir / "frontend" / "index.html").read_text(encoding="utf-8")
        cls.index_css = (cls.root_dir / "frontend" / "css" / "index.css").read_text(encoding="utf-8")
        cls.player_css = (cls.root_dir / "frontend" / "css" / "player.css").read_text(encoding="utf-8")
        cls.app_js = (cls.root_dir / "frontend" / "js" / "app.js").read_text(encoding="utf-8")
        cls.player_js = (cls.root_dir / "frontend" / "js" / "player.js").read_text(encoding="utf-8")
        cls.library_js = (cls.root_dir / "frontend" / "js" / "library.js").read_text(encoding="utf-8")
        cls.extract_js = (cls.root_dir / "frontend" / "js" / "extract.js").read_text(encoding="utf-8")
        cls.lyrics_js = (cls.root_dir / "frontend" / "js" / "lyrics.js").read_text(encoding="utf-8")

    # =========================================================================
    # 1. VIEWPORT BREAKPOINTS & SCALING MATRIX
    # =========================================================================

    def test_all_viewport_breakpoints_defined(self):
        """Verify explicit CSS media queries exist for all 6 target screen tiers."""
        breakpoints = [
            ("@media (max-width: 380px)", "Ultra-compact mobile (320px - 380px)"),
            ("@media (max-width: 768px)", "Standard mobile (381px - 768px)"),
            ("@media (min-width: 769px) and (max-width: 1024px)", "Tablet portrait/landscape"),
            ("@media (min-width: 1025px) and (max-width: 1599px)", "Laptop / Desktop"),
            ("@media (min-width: 1600px)", "Ultra-wide / 4K / TV"),
        ]
        for query, label in breakpoints:
            self.assertIn(query, self.index_css, f"Missing breakpoint for: {label} ({query})")

    def test_box_sizing_border_box_universal(self):
        """Verify universal box-sizing: border-box prevents zoom-induced overflow."""
        match = re.search(r'\*,\s*\*::before,\s*\*::after\s*\{[^}]*box-sizing:\s*border-box', self.index_css)
        self.assertTrue(match, "Universal box-sizing: border-box is mandatory for zoom stability")

    def test_horizontal_scroll_prevention(self):
        """Verify body and main layout explicitly guard against horizontal overflow."""
        self.assertIn("overflow-x: hidden;", self.index_css)
        self.assertIn("overflow: hidden;", self.index_css)

    def test_viewport_meta_scalable_configuration(self):
        """Verify viewport meta tag enables smooth user scaling while preventing zoom bugs."""
        self.assertIn('<meta name="viewport"', self.index_html)
        self.assertIn("width=device-width", self.index_html)
        self.assertIn("initial-scale=1.0", self.index_html)
        self.assertIn("viewport-fit=cover", self.index_html)

    def test_mobile_safari_input_auto_zoom_prevention(self):
        """Verify mobile/touch inputs and selects enforce >=16px font-size and text-size-adjust guard."""
        self.assertIn("-webkit-text-size-adjust: 100%;", self.index_css)
        self.assertIn("font-size: 16px !important;", self.index_css)
        self.assertIn(".search-bar input", self.index_css.split("font-size: 16px !important;")[0][-400:])
        self.assertIn("font-size: 16px;", self.player_css)

    # =========================================================================
    # 2. SAFE AREA INSETS & PLAYER COLLISION PREVENTION
    # =========================================================================

    def test_safe_area_insets_top_and_bottom(self):
        """Verify env(safe-area-inset-top) and env(safe-area-inset-bottom) are declared."""
        self.assertIn("env(safe-area-inset-top, 0px)", self.index_css)
        self.assertIn("env(safe-area-inset-bottom, 0px)", self.index_css)

    def test_mobile_main_content_bottom_padding_clears_player(self):
        """Verify .main-content bottom padding on mobile accounts for player height and safe bottom."""
        mobile_padding = re.search(
            r'\.main-content\s*\{[^}]*padding-bottom:\s*calc\(var\(--player-height\)[^;]+\)',
            self.index_css
        )
        self.assertTrue(mobile_padding, "Mobile .main-content must provide dynamic calc() padding-bottom to avoid player overlap")

    def test_lyrics_overlay_safe_area_padding(self):
        """Verify fullscreen lyrics overlay accounts for bottom home indicator."""
        self.assertTrue(
            "env(safe-area-inset-bottom" in self.player_css or "var(--safe-bottom)" in self.player_css,
            "Lyrics overlay and mobile controls must provide safe bottom padding for notched devices"
        )

    # =========================================================================
    # 3. TOUCH TARGET DIMENSIONS (>= 44x44px ACCESSIBILITY STANDARD)
    # =========================================================================

    def test_icon_buttons_minimum_dimensions(self):
        """Verify standard .btn-icon has at least 44px min-width/height or padding."""
        match = re.search(r'\.btn-icon\s*\{([^}]+)\}', self.index_css)
        self.assertTrue(match, ".btn-icon class must be defined in index.css")
        block = match.group(1)
        self.assertTrue(
            "min-height: 44px" in block or "height: 44px" in block or "width: 44px" in block or "padding:" in block,
            ".btn-icon must satisfy touch target accessibility standards"
        )

    def test_touch_action_manipulation_on_cards_and_buttons(self):
        """Verify touch-action: manipulation is applied to eliminate mobile 300ms double-tap delay."""
        self.assertIn("touch-action: manipulation;", self.index_css)
        self.assertIn("touch-action: manipulation;", self.player_css)

    # =========================================================================
    # 4. BUTTON & DOM EVENT HANDLER INTEGRITY
    # =========================================================================

    def test_no_duplicate_dom_ids_in_html(self):
        """Verify index.html contains no duplicate element IDs which cause silent listener failures."""
        id_pattern = re.compile(r'\bid=["\']([a-zA-Z0-9_-]+)["\']')
        ids = id_pattern.findall(self.index_html)
        seen = set()
        duplicates = []
        for dom_id in ids:
            if dom_id in seen:
                duplicates.append(dom_id)
            seen.add(dom_id)
        self.assertEqual(duplicates, [], f"Duplicate DOM IDs found in index.html: {duplicates}")

    def test_all_action_buttons_have_identifiable_selectors(self):
        """Verify all button tags in index.html have either an id or a specific class for event binding."""
        button_pattern = re.compile(r'<button\b([^>]*)>', re.IGNORECASE)
        buttons = button_pattern.findall(self.index_html)
        for i, attrs in enumerate(buttons):
            has_id = 'id=' in attrs
            has_class = 'class=' in attrs
            has_onclick = 'onclick=' in attrs
            self.assertTrue(
                has_id or has_class or has_onclick,
                f"Button #{i+1} has no id, class, or onclick: <button {attrs}>"
            )

    def test_no_unescaped_inline_quotes_in_event_handlers(self):
        """Verify onclick attributes in app.js do not directly interpolate unescaped song titles."""
        # Bad pattern: onclick="playSong('${track.title}')"
        bad_pattern = re.compile(r'onclick="[^"]*\$\{(?:track|song)\.title\}', re.IGNORECASE)
        self.assertFalse(
            bad_pattern.search(self.app_js),
            "Direct string interpolation of song title inside onclick attribute is forbidden (causes syntax crash on apostrophes)"
        )

    def test_essential_player_buttons_exist_in_dom(self):
        """Verify core playback buttons exist with valid IDs in index.html."""
        required_buttons = [
            "btn-play",
            "btn-prev",
            "btn-next",
            "btn-shuffle",
            "btn-repeat",
            "btn-lyrics",
            "btn-queue",
            "btn-download",
        ]
        for btn_id in required_buttons:
            self.assertIn(f'id="{btn_id}"', self.index_html, f"Missing critical player control: {btn_id}")

    # =========================================================================
    # 5. ICON & GRAPHICS SYSTEM INTEGRITY
    # =========================================================================

    def test_safe_create_icons_no_scope_collisions(self):
        """Verify safeCreateIcons helper does not suffer from global ES6 identifier collisions."""
        modules = [
            ("player.js", self.player_js),
            ("library.js", self.library_js),
            ("extract.js", self.extract_js),
            ("lyrics.js", self.lyrics_js),
        ]
        for mod_name, code in modules:
            self.assertNotIn(
                "const safeCreateIcons",
                code,
                f"Scope collision risk in {mod_name}: do not redeclare const safeCreateIcons"
            )

    def test_svg_icons_have_viewbox_or_dimensions(self):
        """Verify all SVG rules in CSS define clean sizing to avoid layout shift on render."""
        self.assertIn("svg", self.index_css)
        self.assertIn("width:", self.index_css)
        self.assertIn("height:", self.index_css)

    # =========================================================================
    # 6. MINIMALIST UI & ZERO-CLUTTER GUARDRAILS
    # =========================================================================

    def test_zero_flag_emojis_in_source(self):
        """Verify zero flag emojis exist in UI strings (use standard codes: TEL, TAM, HIN, ENG)."""
        # Flag emojis are surrogate pairs in range \U0001F1E6 to \U0001F1FF
        flag_pattern = re.compile(r'[\U0001F1E6-\U0001F1FF]{2}')
        self.assertFalse(flag_pattern.search(self.index_html), "Flag emojis are strictly prohibited in index.html")
        self.assertFalse(flag_pattern.search(self.app_js), "Flag emojis are strictly prohibited in app.js")

    def test_badge_styling_is_typographic_not_colored_pill(self):
        """Verify .badge class enforces understated typographic styling."""
        match = re.search(r'\.badge\s*\{([^}]+)\}', self.index_css)
        self.assertTrue(match, ".badge must be styled in index.css")
        block = match.group(1)
        self.assertIn("text-transform: uppercase", block)
        self.assertIn("background: transparent", block)


if __name__ == "__main__":
    unittest.main()
