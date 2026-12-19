"""
Regression & integration tests for the Watercolor Hero Scene, Mood,
Listener Name, and Song Taste Personalization Engine (`frontend/js/hero_scenes.js`).
"""

import json
import subprocess
import unittest
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parent.parent
SCENES_DIR = ROOT_DIR / "frontend" / "assets" / "hero" / "scenes"
HERO_SCENES_JS = ROOT_DIR / "frontend" / "js" / "hero_scenes.js"
INDEX_HTML = ROOT_DIR / "frontend" / "index.html"


class TestHeroScenesEngine(unittest.TestCase):
    def test_all_watercolor_scene_webp_assets_exist(self):
        """Verify all 14 watercolor music scenes exist in 640w, 1080w, and 1920w WebP formats."""
        expected_scenes = [
            "male-solo",
            "female-friends",
            "couple-sharing",
            "night-soul",
            "energetic-groove",
            "walk-melody",
            "metro-commute",
            "cafe-chill",
            "rooftop-breeze",
            "park-picnic",
            "beach-sunset",
            "bedroom-jam",
            "bookshop-corner",
            "balcony-tea",
        ]
        for scene_id in expected_scenes:
            for width in (640, 1080, 1920):
                asset = SCENES_DIR / f"{scene_id}-{width}.webp"
                self.assertTrue(asset.exists(), f"Missing scene asset: {asset}")
                self.assertGreater(asset.stat().st_size, 1024, f"Empty/corrupt asset: {asset}")

    def test_index_html_wires_scene_elements_and_script(self):
        """Verify index.html includes hero_scenes.js, compact hero markup, and keeps clutter options removed."""
        html = INDEX_HTML.read_text(encoding="utf-8")
        for token in (
            "/static/js/hero_scenes.js",
            'id="hero-scene-img"',
            '<span id="greeting-time">Good day</span>',
            "Discover and play your favorite songs worldwide",
            'id="for-you-subtitle"',
            'id="pair-scene-vignette"',
        ):
            self.assertIn(token, html)
        for removed in (
            'id="section-mood"',
            'id="mood-scene-vignette"',
            'id="mood-title"',
            'id="mood-subtitle"',
            'id="hero-listener-eyebrow"',
            'id="hero-scene-caption"',
            'id="hero-mood-cta-text"',
            'id="btn-hero-play-mix"',
            'id="hero-scene-switcher"',
            'id="auth-scene-banner-img"',
            "hero-stage-bg--light",
            "hero-stage-bg--dark",
            'src="/static/assets/hero/scenes/female-friends-1080.webp"',
        ):
            self.assertNotIn(removed, html)

    def test_hero_scenes_mood_taste_and_listener_name_in_node(self):
        """Verify HeroScenes resolves distinct scenes and colors by mood, taste, Pair Mode, and listener name."""
        node_script = f"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync({json.dumps(str(HERO_SCENES_JS))}, 'utf8');

const storage = {{}};
const attrs = {{}};
const props = {{}};
const domEls = {{
  'hero-scene-img': {{
    src: '',
    srcset: '',
    complete: true,
    naturalWidth: 1080,
    dataset: {{}},
    style: {{}},
    classList: {{ add: () => {{}}, remove: () => {{}} }},
    getAttribute: function(name) {{ return name === 'src' ? this.src : ''; }},
  }},
  'for-you-subtitle': {{ textContent: '' }},
  'pair-scene-vignette': {{ src: '', getAttribute: function(n) {{ return n === 'src' ? this.src : ''; }} }},
}};

const heroStageEl = {{
  dataset: {{}},
  style: {{ setProperty: (k, v) => {{ props[k] = v; }} }},
}};

const sandbox = {{
  console,
  Math,
  String,
  Boolean,
  Array,
  Object,
  RegExp,
  localStorage: {{
    getItem: (k) => storage[k] ?? null,
    setItem: (k, v) => {{ storage[k] = String(v); }},
    removeItem: (k) => {{ delete storage[k]; }},
  }},
  AppState: {{ user: {{ display_name: 'Lokesh' }}, recentlyPlayed: [] }},
  Player: {{ currentTrack: null }},
  PairManager: {{ activeSession: null }},
  getBrowserTimeContext: () => ({{ slot: 'morning', greeting: 'Good Morning', title: 'Morning Melodies' }}),
  document: {{
    getElementById: (id) => domEls[id] || null,
    querySelector: (sel) => sel === '.hero-stage' ? heroStageEl : null,
    querySelectorAll: () => [],
  }},
  setTimeout: () => 0,
}};
sandbox.window = sandbox;
vm.runInNewContext(code, sandbox);

// 1. First load sets #hero-scene-img once; passive boot update must NOT swap to a second image
let ctx = sandbox.HeroScenes.applySceneToUI({{ slot: 'morning', greeting: 'Good Morning', title: 'Morning Melodies' }});
const initialHeroSrc = domEls['hero-scene-img'].src;
if (!initialHeroSrc || !ctx.eyebrow.includes('For Lokesh')) {{
  throw new Error('Expected initial hero src and listener name in eyebrow: ' + initialHeroSrc + ' / ' + ctx.eyebrow);
}}
if (!domEls['for-you-subtitle'].textContent.includes('Curated for Lokesh')) {{
  throw new Error('Expected listener name in for-you-subtitle: ' + domEls['for-you-subtitle'].textContent);
}}
sandbox.AppState.recentlyPlayed = [{{ title: 'Midnight Rain Lo-Fi Chill', artist: 'Wave', language: 'Lo-Fi' }}];
sandbox.HeroScenes.applySceneToUI({{ slot: 'night', greeting: 'Late Night', title: 'Late Night Soul' }});
if (domEls['hero-scene-img'].src !== initialHeroSrc) {{
  throw new Error('Passive boot update should not trigger a second hero image load: ' + domEls['hero-scene-img'].src);
}}
sandbox.AppState.recentlyPlayed = [];

// 2. Playing a romantic duet switches to couple-sharing
sandbox.Player.currentTrack = {{ title: 'Inkem Inkem Romantic Love Duet', artist: 'Sid Sriram', language: 'Telugu' }};
ctx = sandbox.HeroScenes.applySceneToUI();
if (ctx.scene.id !== 'couple-sharing') {{
  throw new Error('Expected couple-sharing for romantic song, got ' + ctx.scene.id);
}}

// 3. Playing an energetic mass beat switches to energetic-groove + updates accent color
sandbox.Player.currentTrack = {{ title: 'Hukum Mass Beat Remix', artist: 'Anirudh Ravichander', language: 'Tamil' }};
ctx = sandbox.HeroScenes.applySceneToUI();
if (ctx.scene.id !== 'energetic-groove' || props['--hero-scene-accent'] !== '#ff2e93') {{
  throw new Error('Expected energetic-groove and #ff2e93 accent, got ' + ctx.scene.id + ' / ' + props['--hero-scene-accent']);
}}

// 4. Playing late night lofi switches to night-soul
sandbox.Player.currentTrack = {{ title: 'Midnight Rain Lo-Fi Chill', artist: 'Wave', language: 'Instrumental' }};
ctx = sandbox.HeroScenes.applySceneToUI();
if (ctx.scene.id !== 'night-soul') {{
  throw new Error('Expected night-soul for lofi track, got ' + ctx.scene.id);
}}

// 5. History taste influences idle scene when no track is actively playing
sandbox.Player.currentTrack = null;
sandbox.AppState.recentlyPlayed = [
  {{ title: 'Breezy Road Travel Indie', artist: 'A.R. Rahman', language: 'Tamil' }},
  {{ title: 'Coke Studio Walk Melody', artist: 'Indus', language: 'Hindi' }},
];
ctx = sandbox.HeroScenes.applySceneToUI({{ slot: 'afternoon', greeting: 'Good Afternoon', title: 'Afternoon Energy' }});
if (ctx.scene.id !== 'walk-melody') {{
  throw new Error('Expected walk-melody from listening history, got ' + ctx.scene.id);
}}

// 6. Active Pair Mode prioritizes couple-sharing with partner name
sandbox.PairManager.activeSession = {{ role: 'sender', partner: {{ display_name: 'Ananya' }} }};
ctx = sandbox.HeroScenes.applySceneToUI();
if (ctx.scene.id !== 'couple-sharing' || !ctx.modeReason.includes('Ananya')) {{
  throw new Error('Expected couple-sharing with partner Ananya in Pair Mode, got ' + JSON.stringify(ctx));
}}

// 7. Manual override sticks and resets cleanly via auto
sandbox.HeroScenes.setOverride('male-solo');
ctx = sandbox.HeroScenes.resolveContext();
if (ctx.scene.id !== 'male-solo' || ctx.override !== 'male-solo') {{
  throw new Error('Expected manual male-solo override');
}}
sandbox.HeroScenes.setOverride('auto');
if (sandbox.HeroScenes.getOverride() !== 'auto') {{
  throw new Error('Expected override reset to auto');
}}

// 8. Different listener names deterministically vary neutral morning scene pool
sandbox.PairManager.activeSession = null;
sandbox.AppState.recentlyPlayed = [];
const seenMorning = new Set();
for (const name of ['Aarav', 'Diya', 'Karthik', 'Meera', 'Rohan', 'Sneha']) {{
  sandbox.AppState.user = {{ display_name: name }};
  const r = sandbox.HeroScenes.resolveContext({{ slot: 'morning', greeting: 'Good Morning', title: 'Morning Melodies' }});
  seenMorning.add(r.scene.id);
}}
if (seenMorning.size < 2) {{
  throw new Error('Expected listener names to produce variation across morning scenes');
}}

// 9. New scenario-specific tracks resolve to the new watercolor scenes
const scenarioExpectations = [
  [{{ title: 'Morning Metro Commute Ride', artist: 'City' }}, 'metro-commute'],
  [{{ title: 'Cozy Cafe Latte Jazz', artist: 'Brew' }}, 'cafe-chill'],
  [{{ title: 'Golden Rooftop Squad Mix', artist: 'Sunset' }}, 'rooftop-breeze'],
  [{{ title: 'Sunny Park Picnic Vibes', artist: 'Bloom' }}, 'park-picnic'],
  [{{ title: 'Coastal Beach Ocean Waves', artist: 'Shore' }}, 'beach-sunset'],
  [{{ title: 'Bedroom Karaoke Singalong', artist: 'Pop' }}, 'bedroom-jam'],
  [{{ title: 'Vinyl Retro Classics', artist: '80s' }}, 'bookshop-corner'],
  [{{ title: 'Balcony Morning Chai', artist: 'Dawn' }}, 'balcony-tea'],
];
for (const [track, expectedId] of scenarioExpectations) {{
  sandbox.Player.currentTrack = track;
  const r = sandbox.HeroScenes.applySceneToUI();
  if (r.scene.id !== expectedId) {{
    throw new Error('Expected ' + expectedId + ' for ' + track.title + ', got ' + r.scene.id);
  }}
}}
"""
        proc = subprocess.run(
            ["node", "-e", node_script],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, f"Node test failed:\n{proc.stderr}\n{proc.stdout}")


if __name__ == "__main__":
    unittest.main()
