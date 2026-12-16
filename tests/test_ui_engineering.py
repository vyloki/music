"""
Unit tests for UI Engineering, Design Tokens, Responsive Breakpoints,
and Safe Area Layout Integrity.
"""

import unittest
import re
from pathlib import Path

class TestUIEngineering(unittest.TestCase):
    def setUp(self):
        self.root_dir = Path(__file__).resolve().parent.parent
        self.index_css = (self.root_dir / "frontend" / "css" / "index.css").read_text(encoding="utf-8")
        self.player_css = (self.root_dir / "frontend" / "css" / "player.css").read_text(encoding="utf-8")
        self.index_html = (self.root_dir / "frontend" / "index.html").read_text(encoding="utf-8")
        self.manifest_json = (self.root_dir / "frontend" / "manifest.json").read_text(encoding="utf-8")

    def test_design_tokens_palette(self):
        """Verify the Slice Pink Frosted Glass palette is applied in CSS custom properties."""
        self.assertIn("--bg-primary: #fff9fc;", self.index_css)
        self.assertIn("--bg-secondary: #fff3f8;", self.index_css)
        self.assertIn("--bg-tertiary: #ffebf4;", self.index_css)
        self.assertIn("--text-primary: #1e0026;", self.index_css)
        self.assertIn("--text-secondary: #5c4368;", self.index_css)
        self.assertIn("--accent-primary: #ff2e93;", self.index_css)
        self.assertIn("--glass-blur: blur(18px);", self.index_css)

    def test_no_warm_sand_artifacts(self):
        """Verify old washed-out warm sand tokens are completely absent from index.css."""
        self.assertNotIn("#faf7f2", self.index_css)
        self.assertNotIn("#f5f0e8", self.index_css)
        self.assertNotIn("#ede6d8", self.index_css)
        self.assertNotIn("#2c2418", self.index_css)
        self.assertNotIn("#c4a882", self.index_css)

    def test_theme_color_in_meta_and_manifest(self):
        """Verify theme color matches Slice Pink Glass in index.html and manifest.json."""
        self.assertIn('<meta name="theme-color" content="#fff9fc">', self.index_html)
        self.assertIn('"background_color": "#fff9fc"', self.manifest_json)
        self.assertIn('"theme_color": "#ff2e93"', self.manifest_json)

    def test_safe_area_variables(self):
        """Verify iOS / Android safe-area-inset environment variables are declared."""
        self.assertIn("env(safe-area-inset-top", self.index_css)
        self.assertIn("env(safe-area-inset-bottom", self.index_css)
        self.assertIn("--safe-bottom", self.index_css)

    def test_responsive_breakpoints(self):
        """Verify responsive breakpoints exist for mobile, small mobile, tablet, laptop, and TV/4K."""
        self.assertIn("@media (max-width: 768px)", self.index_css)
        self.assertIn("@media (max-width: 380px)", self.index_css)
        self.assertIn("@media (min-width: 769px) and (max-width: 1024px)", self.index_css)
        self.assertIn("@media (min-width: 1025px) and (max-width: 1599px)", self.index_css)
        self.assertIn("@media (min-width: 1600px)", self.index_css)

    def test_tv_and_ultrawide_constraints(self):
        """Verify TV and ultra-wide screens constrain max width and define focus visibility."""
        self.assertIn("max-width: 1720px;", self.index_css)
        self.assertIn(":focus-visible", self.index_css)
        self.assertIn("max-width: 1720px;", self.player_css)

    def test_badges_de_cluttered(self):
        """Verify badges are clean, understated metadata and not saturated pills."""
        # Check .badge styling
        badge_match = re.search(r'\.badge\s*\{([^}]+)\}', self.index_css)
        self.assertTrue(badge_match)
        badge_block = badge_match.group(1)
        self.assertIn("text-transform: uppercase", badge_block)
        self.assertIn("color: var(--text-tertiary)", badge_block)
        self.assertIn("background: transparent", badge_block)

    def test_tablet_player_time_display_visible(self):
        """Verify time display is kept visible on tablet/laptop screens."""
        start = self.player_css.find("@media (max-width: 1150px) and (min-width: 769px)")
        self.assertNotEqual(start, -1)
        end = self.player_css.find("@media (max-width: 768px)", start)
        block_text = self.player_css[start:end]
        self.assertNotIn("display: none;", block_text)
        self.assertIn("display: inline-flex;", block_text)

    def test_astryx_design_system_assets_and_theme_attributes(self):
        """Verify Astryx design system CSS assets are synced and wired with light neutral theme."""
        astryx_dir = self.root_dir / "frontend" / "css" / "astryx"
        for fname in ("reset.css", "astryx.css", "theme-neutral.css", "fonts.css"):
            self.assertTrue((astryx_dir / fname).exists(), f"Missing synced Astryx asset: {fname}")
        self.assertIn('data-theme="light"', self.index_html)
        self.assertIn('data-astryx-theme="neutral"', self.index_html)
        self.assertIn("/static/css/astryx/theme-neutral.css", self.index_html)

    def test_pink_glass_mode_contrast_and_mobile_layout_fixes(self):
        """Verify Slice pink glass light & dark tokens, zero green artifacts, and no duplicate nav items."""
        self.assertNotIn("#1ed760", self.index_css)
        self.assertNotIn("#1ed760", self.player_css)
        self.assertIn('[data-theme="dark"]', self.index_css)
        self.assertIn('id="btn-dropdown-theme"', self.index_html)
        self.assertIn('id="settings-dark-mode-toggle"', self.index_html)
        self.assertNotIn('id="btn-theme-toggle"', self.index_html)
        self.assertNotIn('id="sidebar-link-btn"', self.index_html)
        self.assertIn(".hero-stage", self.index_css)
        self.assertIn(".glass-section", self.index_css)
        self.assertNotIn("user-scalable=no", self.index_html)
        self.assertIn(".sidebar-header-row", self.index_css.split("@media (max-width: 768px)")[1])

    def test_play_button_loading_spinner_wiring(self):
        """Verify Play/Pause buttons render a rotating loading spinner while tracks load/buffer."""
        player_js = (self.root_dir / "frontend" / "js" / "player.js").read_text(encoding="utf-8")
        self.assertIn("@keyframes wavePlaySpin", self.player_css)
        self.assertIn(".btn-play-spinner", self.player_css)
        self.assertIn("setLoadingState", player_js)
        self.assertIn("_renderPlayPauseButtons", player_js)
        self.assertIn("btn-play-spinner", player_js)

    def test_password_visibility_toggle_markup_and_touch_target(self):
        """Verify login, register, and provider secret inputs expose accessible 44px hide/unhide toggles."""
        for toggle_id, target_id in (
            ("toggle-login-password", "login-password"),
            ("toggle-register-password", "register-password"),
            ("toggle-provider-secret", "provider-secret-input"),
        ):
            self.assertIn(f'id="{toggle_id}"', self.index_html)
            self.assertIn(f'data-password-target="{target_id}"', self.index_html)
        self.assertIn(".password-input-wrap", self.index_css)
        toggle_match = re.search(r'\.btn-password-toggle\s*\{([^}]+)\}', self.index_css)
        self.assertTrue(toggle_match)
        toggle_block = toggle_match.group(1)
        self.assertIn("min-width: 44px;", toggle_block)
        self.assertIn("min-height: 44px;", toggle_block)
        self.assertIn("touch-action: manipulation;", toggle_block)

    def test_audio_settings_themed_controls_and_library_button_removed(self):
        """Verify Audio & Lossless modal controls match Slice Pink Frosted Glass theme and Library button is removed."""
        providers_js = (self.root_dir / "frontend" / "js" / "providers.js").read_text(encoding="utf-8")
        # 1. Library page no longer renders duplicate Audio & Lossless button (kept in Profile dropdown)
        self.assertNotIn('id="btn-library-lossless-settings"', self.index_html)
        self.assertNotIn("btn-library-lossless-settings", providers_js)
        self.assertIn('id="btn-open-audio-settings"', self.index_html)

        # 2. Checkboxes, select dropdowns, and 10-band EQ sliders use custom Slice theme styling
        checkbox_match = re.search(r'\.settings-toggle-row input\[type="checkbox"\]\s*\{([^}]+)\}', self.index_css)
        self.assertTrue(checkbox_match)
        self.assertIn("appearance: none;", checkbox_match.group(1))
        self.assertIn(".wave-select-menu", self.index_css)
        self.assertIn(".wave-select-trigger", self.index_css)
        self.assertIn(".eq-band-track-wrap", self.index_css)
        self.assertIn(".eq-band-fill", self.index_css)
        self.assertIn(".eq-band-thumb", self.index_css)
        self.assertIn("_enhanceSettingsSelects", providers_js)
        self.assertIn("_updateEqBandVisual", providers_js)

if __name__ == '__main__':
    unittest.main()
