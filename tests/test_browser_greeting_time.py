"""
Regression tests for browser-accurate time-of-day greeting, 12h/24h clock handling,
and slot-partitioned home feed caching.
"""

import json
import subprocess
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from app.main import app
from app.services import recommendation_service as rec
from app.utils.cache import home_feed_cache


ROOT_DIR = Path(__file__).resolve().parent.parent
APP_JS_PATH = ROOT_DIR / "frontend" / "js" / "app.js"
INDEX_HTML_PATH = ROOT_DIR / "frontend" / "index.html"


class TestBrowserGreetingAndTimeContext(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        home_feed_cache.clear()

    def tearDown(self):
        home_feed_cache.clear()

    def test_backend_time_slots_all_24_hours(self):
        """Verify get_time_of_day_context maps all 24 hours to the exact expected greeting and mood slot."""
        expected = {
            **{h: ("night", "Late Night", "Late Night Soul") for h in range(0, 5)},
            **{h: ("morning", "Good Morning", "Morning Melodies") for h in range(5, 12)},
            **{h: ("afternoon", "Good Afternoon", "Afternoon Energy") for h in range(12, 17)},
            **{h: ("evening", "Good Evening", "Evening Vibes") for h in range(17, 22)},
            **{h: ("night", "Late Night", "Late Night Soul") for h in range(22, 24)},
        }
        for hour, (slot, greeting, title) in expected.items():
            ctx = rec.get_time_of_day_context(hour=hour)
            self.assertEqual(ctx["slot"], slot, f"Hour {hour} slot mismatch")
            self.assertEqual(ctx["greeting"], greeting, f"Hour {hour} greeting mismatch")
            self.assertEqual(ctx["title"], title, f"Hour {hour} title mismatch")

    async def test_slot_partitioned_cache_prevents_stale_morning_leak(self):
        """Cached morning feed must never overwrite afternoon/evening/night client requests."""
        lean_sample = [{"id": "abc12345678", "title": "Track One", "subtitle": "Artist • Telugu"}]
        raw_sample = [{"video_id": "xyz98765432", "title": "Official Song", "artist": "Aditya Music", "duration": 200, "is_official": True}]

        with patch.object(rec.database, "db", None), \
             patch.object(rec, "search_youtube", new=AsyncMock(return_value=raw_sample)), \
             patch.object(rec, "get_trending_tracks", new=AsyncMock(return_value=lean_sample)):
            morning_feed = await rec.get_home_feed(None, hour=8)
            self.assertEqual(morning_feed["time_context"]["greeting"], "Good Morning")
            self.assertEqual(morning_feed["time_context"]["title"], "Morning Melodies")

            # User in another timezone or later at 23:47 (11:47 PM) must get Late Night, not cached Morning
            night_feed = await rec.get_home_feed(None, hour=23)
            self.assertEqual(night_feed["time_context"]["greeting"], "Late Night")
            self.assertEqual(night_feed["time_context"]["title"], "Late Night Soul")

            afternoon_feed = await rec.get_home_feed(None, hour=14)
            self.assertEqual(afternoon_feed["time_context"]["greeting"], "Good Afternoon")
            self.assertEqual(afternoon_feed["time_context"]["title"], "Afternoon Energy")

    def test_recommendations_feed_hour_query_validation(self):
        """Verify /api/recommendations/feed accepts hour 0..23 and rejects out-of-range hours."""
        with TestClient(app) as client:
            bad_high = client.get("/api/recommendations/feed?hour=24")
            self.assertEqual(bad_high.status_code, 422)
            bad_neg = client.get("/api/recommendations/feed?hour=-1")
            self.assertEqual(bad_neg.status_code, 422)

    def test_frontend_html_uses_dynamic_greeting_and_cta_ids(self):
        """Verify index.html avoids 'Good Late night' prefix trap and hardcoded Evening Vibes CTA mismatch."""
        html = INDEX_HTML_PATH.read_text(encoding="utf-8")
        self.assertIn('<h1 class="page-title"><span id="greeting-time">Good day</span></h1>', html)
        self.assertIn('id="hero-mood-cta-text"', html)
        self.assertNotIn('<h1 class="page-title">Good <span id="greeting-time">', html)

    def test_frontend_js_does_not_overwrite_browser_greeting_with_server_context(self):
        """Verify initHomeFeed passes client hour and does not overwrite greeting with feed.time_context."""
        app_js = APP_JS_PATH.read_text(encoding="utf-8")
        self.assertIn("/api/recommendations/feed?hour=${encodeURIComponent(browserCtx.hour)}", app_js)
        self.assertNotIn("tc.greeting", app_js)

    def test_frontend_browser_12h_and_24h_formats_in_node(self):
        """Execute actual frontend/js/app.js time helpers in Node across 12h, 24h, and Date inputs."""
        node_script = f"""
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync({json.dumps(str(APP_JS_PATH))}, 'utf8');

const domEls = {{
  'greeting-time': {{ textContent: '' }},
  'hero-mood-cta-text': {{ textContent: '' }},
  'mood-title': {{ textContent: '' }},
  'mood-subtitle': {{ textContent: '' }},
}};

const sandbox = {{
  console,
  Date,
  Math,
  Number,
  String,
  Boolean,
  Array,
  Object,
  JSON,
  RegExp,
  parseInt,
  encodeURIComponent,
  setTimeout,
  clearTimeout,
  setInterval,
  clearInterval,
  localStorage: {{ getItem: () => null, setItem: () => {{}}, removeItem: () => {{}} }},
  sessionStorage: {{ getItem: () => null, setItem: () => {{}}, removeItem: () => {{}} }},
  window: {{ addEventListener: () => {{}}, location: {{ protocol: 'http:', hash: '' }} }},
  location: {{ protocol: 'http:', hash: '' }},
  document: {{
    readyState: 'complete',
    getElementById: (id) => domEls[id] || null,
    querySelector: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {{}},
  }},
}};
sandbox.window = sandbox;
vm.runInNewContext(code, sandbox);

const cases = [
  // 12-hour format (including narrow no-break spaces from Intl.DateTimeFormat)
  ['12:00 AM', 0, 'Late Night', 'Late Night Soul'],
  ['12:47\\u202fAM', 0, 'Late Night', 'Late Night Soul'],
  ['4:59 AM', 4, 'Late Night', 'Late Night Soul'],
  ['5:00 AM', 5, 'Good Morning', 'Morning Melodies'],
  ['11:59 am', 11, 'Good Morning', 'Morning Melodies'],
  ['12:00 PM', 12, 'Good Afternoon', 'Afternoon Energy'],
  ['12:30\\u00a0p.m.', 12, 'Good Afternoon', 'Afternoon Energy'],
  ['4:59 PM', 16, 'Good Afternoon', 'Afternoon Energy'],
  ['5:00 PM', 17, 'Good Evening', 'Evening Vibes'],
  ['9:59 pm', 21, 'Good Evening', 'Evening Vibes'],
  ['10:00 PM', 22, 'Late Night', 'Late Night Soul'],
  ['11:47\\u202fPM', 23, 'Late Night', 'Late Night Soul'],
  // 24-hour format
  ['00:00', 0, 'Late Night', 'Late Night Soul'],
  ['04:59', 4, 'Late Night', 'Late Night Soul'],
  ['05:00', 5, 'Good Morning', 'Morning Melodies'],
  ['11:59', 11, 'Good Morning', 'Morning Melodies'],
  ['12:00', 12, 'Good Afternoon', 'Afternoon Energy'],
  ['16:59', 16, 'Good Afternoon', 'Afternoon Energy'],
  ['17:00', 17, 'Good Evening', 'Evening Vibes'],
  ['21:59', 21, 'Good Evening', 'Evening Vibes'],
  ['22:00', 22, 'Late Night', 'Late Night Soul'],
  ['23:47:57', 23, 'Late Night', 'Late Night Soul'],
  ['24:00', 0, 'Late Night', 'Late Night Soul'],
];

for (const [input, expHour, expGreeting, expTitle] of cases) {{
  const ctx = sandbox.updateGreeting(input);
  if (ctx.hour !== expHour || ctx.greeting !== expGreeting || ctx.title !== expTitle) {{
    throw new Error(`Mismatch for ${{input}}: got ${{JSON.stringify(ctx)}}`);
  }}
  if (domEls['greeting-time'].textContent !== expGreeting) {{
    throw new Error(`DOM greeting mismatch for ${{input}}: got ${{domEls['greeting-time'].textContent}}`);
  }}
  if (domEls['hero-mood-cta-text'].textContent !== `${{expTitle}} • Curated for right now`) {{
    throw new Error(`DOM hero CTA mismatch for ${{input}}: got ${{domEls['hero-mood-cta-text'].textContent}}`);
  }}
  if (domEls['mood-title'].textContent !== expTitle) {{
    throw new Error(`DOM mood-title mismatch for ${{input}}: got ${{domEls['mood-title'].textContent}}`);
  }}
}}

// Date instances across all 24 hours + Intl 12h & 24h formatting roundtrip
for (let h = 0; h < 24; h++) {{
  const d = new Date(2026, 11, 10, h, 47, 0);
  const ctxDate = sandbox.getBrowserTimeContext(d);
  const str12 = new Intl.DateTimeFormat('en-US', {{ hour: 'numeric', minute: '2-digit', hour12: true }}).format(d);
  const str24 = new Intl.DateTimeFormat('en-GB', {{ hour: '2-digit', minute: '2-digit', hour12: false }}).format(d);
  const ctx12 = sandbox.getBrowserTimeContext(str12);
  const ctx24 = sandbox.getBrowserTimeContext(str24);
  if (ctxDate.hour !== h || ctx12.hour !== h || ctx24.hour !== h) {{
    throw new Error(`Roundtrip hour mismatch at ${{h}}: date=${{ctxDate.hour}}, 12h=${{str12}}->${{ctx12.hour}}, 24h=${{str24}}->${{ctx24.hour}}`);
  }}
  if (ctx12.greeting !== ctx24.greeting || ctx12.slot !== ctx24.slot) {{
    throw new Error(`12h vs 24h greeting mismatch at ${{h}}: ${{ctx12.greeting}} vs ${{ctx24.greeting}}`);
  }}
}}
console.log('OK');
"""
        proc = subprocess.run(["node", "-e", node_script], capture_output=True, text=True, timeout=10)
        self.assertEqual(proc.returncode, 0, f"Node greeting test failed:\n{proc.stderr}\n{proc.stdout}")
        self.assertIn("OK", proc.stdout)
