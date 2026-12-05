# Wave Music — Living Project Knowledge Specification & Feature Registry

> **LIVING BLUEPRINT DIRECTIVE**: This document is the single source of truth for the Wave Music application. 
> Whenever any code, route, service, UI element, or data model is modified, added, or removed, **this file MUST be updated in the same turn** before running the test orchestrator.

---

## 1. Executive Mission & System Architecture

Wave Music is an ultra-lean, high-performance web and mobile audio streaming application designed to deliver an instant, distraction-free music experience with real-time synchronized lyrics, offline persistence, and zero decorative clutter.

### 1.1 Tech Stack Architecture
- **Backend Framework**: Python 3.13 + FastAPI with asynchronous ASGI event loop.
- **Database**: MongoDB (Atlas or local) with Motor async driver and PyMongo.
- **Caching Architecture (Multi-Tier)**:
  - **L1 In-Memory TTL Cache** (`app/utils/cache.py`): In-memory `TTLCache` instances for instant (<10ms) responses:
    - `search_l1_cache` (maxsize=500, ttl=3600s)
    - `home_feed_cache` (maxsize=10, ttl=900s)
    - `artists_cache` (maxsize=200, ttl=7200s)
    - `lyrics_l1_cache` (maxsize=1000, ttl=86400s)
    - `health_cache` (maxsize=2, ttl=5s)
  - **L2 Database Cache**: MongoDB collections with native TTL indexes for offline caching and token management.
- **Audio Extraction & Proxy**:
  - Primary: `ytmusicapi` for rich music metadata, official releases, albums, and lyrics.
  - Secondary: `yt-dlp` for extracting direct Opus/AAC progressive audio streams.
  - Streaming Proxy (`app/routes/stream.py`): Chunked HTTP proxy supporting `Range` headers, 206 Partial Content, and zero-buffering downloads.
- **Frontend Architecture**:
  - Vanilla ES6+ Modular JavaScript (`app.js`, `player.js`, `auth.js`, `library.js`, `extract.js`, `lyrics.js`, `local_import.js`, `visualizer.js`, `cast.js`, `tv.js`).
  - **Astryx Design System Integration**: `@astryxdesign/core`, `@astryxdesign/theme-neutral`, `@stylexjs/stylex`, and `@astryxdesign/cli` synced to `frontend/css/astryx/` via `scripts/sync_astryx_assets.mjs` (`npm run build`), loaded in cascade layer order (`fonts.css`, `reset.css`, `astryx.css`, `theme-neutral.css`) with `data-theme="dark"` and `data-astryx-theme="neutral"`.
  - Native CSS Custom Properties paired with Astryx Neutral tokens (`#000000`, `#121212`, `#181818`, `#242424`, `#1ed760`, high-contrast `#ffffff`/`#000000` active states).
  - 3-Column Desktop Shell: Full-height layout (`grid-template-rows: 1fr var(--player-height)`) with Left Navigation Sidebar (`Home`, `Search`, `Your Library`, and bottom-left Profile menu), Center Content (expanding full remaining width and spanning behind the player bar), on-demand Right "Connect" Drawer (`#connect-drawer`), and Translucent Bottom Player Bar.
  - Lucide Icons (rendered dynamically via `safeCreateIcons`).
  - HTML5 Audio API with Web Audio API context for real-time waveform visualization.
  - Capacitor 7 for native iOS packaging.

---

## 2. Complete Feature Matrix

| Feature | Primary Route / UI Section | Responsible Backend Service | Key Responsibilities & Behaviors |
|---|---|---|---|
| **Home Feed** | `#page-home` | `app.services.recommendation_service` | Mood filters, Telugu/Tamil/Hindi/English/Lofi categories, Featured Artists carousel, For You recommendations. Pre-warmed on server startup via background task. |
| **Search & Discovery** | `#page-search` | `app.services.youtube_service` | Autocomplete suggestions, search filter tabs (All, Songs, Albums, BGMs, Playlists), debounce (300ms), official music filtering. |
| **Smart Radio & Recommendations** | Bottom bar / Song options | `app.services.recommendation_service` | Context-aware continuous autoplay based on seed track video ID, title, and artist. |
| **Lyrics & Auto-Sync Engine** | `#lyrics-overlay`, `#lyrics-more-sheet` | `app.services.lyrics_service` | Real-time synchronized lyrics highlighting, time offset calculation, romanization, language translation switcher, ambient artwork spotlight. |
| **Audio Player State Machine** | `#player-bar` | `frontend/js/player.js` | States: `IDLE`, `LOADING`, `PLAYING`, `PAUSED`, `ERROR`. Ground-truth checking via `audio.paused`, mobile gesture audio session priming, shuffle, repeat (off/all/one). |
| **Library & Playlists** | `#page-library`, `#page-playlist-detail` | `app.routes.playlist.py`, `library.js` | Custom user playlists, liked songs, recently played history, local file imports via Web File System API. |
| **Audio Extraction & Downloader** | `#page-library` (`Extract Song` tab / `#library-extract-panel`) | `app.services.extractor_service` | Custom YouTube/Instagram/TikTok/X URL parsing, Same Audio vs Original Song modes, direct download & playback, and extraction history. |
| **Authentication & Profile** | `#auth-overlay` | `app.routes.auth.py`, `auth.js` | JWT access & refresh tokens, password hashing with worker thread offload (`rounds=11`), guest mode fallback. |
| **Audio Visualizer** | `#visualizer-canvas` | `frontend/js/visualizer.js` | Fast Fourier Transform (FFT) frequency spectrum rendering behind player controls. |
| **Official Album Artwork Engine** | `/api/search/artwork`, `#player-bar` | `app.services.artwork_service` | Resolves authentic high-resolution (600x600) album covers from official release catalogs (iTunes/Apple Music) replacing noisy YouTube video thumbnails. |
| **Wave Connect & Cast (TV / Other Devices)** | `#connect-drawer`, `/tv`, `#btn-device`, `#lyrics-sheet-connect` | `app.services.cast_service`, `app.routes.cast` | Google Cast Web Sender SDK (`CC1AD845`) with pure-Python server-side Google Cast V2 (TLS/protobuf port 8009) fallback, pure-Python mDNS (`_googlecast._tcp.local`) & SSDP/DLNA Smart TV discovery/SOAP control, WebSocket Wave Connect (`/api/cast/ws`) with 4-digit TV pairing (`/api/cast/pair/{code}`), LAN stream origin resolution (`/api/cast/info`), and Remote Playback/AirPlay. |

---

## 3. Data Flow & Service Relationship Graph

```
[Client Web / iOS App]
       │
       ▼ (HTTP / JSON / Stream)
[FastAPI Router Layer] (app/routes/*)
       │
       ├── auth.py          ──► User Models (bcrypt async worker)
       ├── search.py        ──► youtube_service.py + artwork_service.py (iTunes/Apple Music Catalog)
       ├── recommendations  ──► recommendation_service.py (L1 Feed Cache)
       ├── lyrics.py        ──► lyrics_service.py (L1 Lyrics Cache + AutoSync)
       ├── stream.py        ──► stream_service.py (Shared HTTP Stream Client)
       ├── playlist.py      ──► MongoDB Database ('playlists' collection)
       ├── history.py       ──► MongoDB Database ('history' collection)
       ├── extract.py       ──► extractor_service.py (yt-dlp sub-process/thread)
       └── cast.py          ──► cast_service.py (mDNS/SSDP LAN discovery, CastV2 TLS/protobuf control, DLNA SOAP, Wave Connect WS Hub)
       │
       ▼ (Data Serialization)
[Ultra-Lean Serializers] (app/utils/serializers.py)
       │
       ▼ (Filtered JSON Payload: Strips dead fields like genre, languages, full arrays)
[Client State & DOM Rendering] (app.js, player.js, library.js)
```

---

## 4. UI Component & Layout Specification

### 4.1 Viewport Breakpoints & Responsive Scaling Matrix
Wave Music is strictly tested against these 6 viewports and 6 zoom levels:
- **Viewports**:
  1. `320px`: Ultra-compact mobile (iPhone SE / older Androids)
  2. `375px`: Standard modern mobile (iPhone 12/13/14/15, Pixel)
  3. `768px`: Tablet portrait / iPad
  4. `1024px`: Tablet landscape / small laptop
  5. `1440px`: Standard desktop / iMac
  6. `1920px`: 4K / Ultra-wide display
- **Browser Zoom Matrix**: `50%`, `75%`, `100%`, `125%`, `150%`, `200%`.

### 4.2 Spotify Desktop Exact Match Layout & Design Elements
As matched directly against the official reference application screenshots:
1. **Left Navigation & Sidebar (`.sidebar`)**:
   - Uniform icon + label navigation stack (`Home` `#sidebar-home-btn`, `Search` `#sidebar-search-btn`, `Your Library` `#sidebar-library-btn`).
   - Bottom-left Profile option (`#top-user-avatar` in `.sidebar-footer`) opening `#profile-dropdown` upward with the active user's display name (`#user-display-name`) and Logout button (`#btn-logout`).
   - Converts to dark glass bottom tab bar (`.nav-menu`) on `<= 768px` mobile (including `#mobile-nav-profile`), with `.sidebar-header-row` and `.sidebar-footer` hidden.
2. **Main Content Viewport (`.main-content`), Search (`#page-search`) & Library (`#page-library`)**:
   - Home starts directly with the "Good Evening" (`.page-header`) greeting, followed by genre/mood filter pills (`#home-categories`), Recently Played, Popular Artists, and curated music sections.
   - Search page displays `#search-input` directly on both desktop and mobile (with autocomplete suggestions, `#search-browse-tags` pills, and clean placeholder — no "Browse all" grid or file/folder browse trigger).
   - Your Library (`#page-library`) includes 5 tabs: `Liked Songs`, `Playlists`, `Local Files`, `History`, and `Extract Song` (`#library-extract-panel`), placing link audio extraction next to History.
   - Full-bleed Song Cards (`.track-card`): song artwork fills the entire card edge-to-edge (`padding: 0; aspect-ratio: 1;`) with bottom gradient title/artist overlay and circular Spotify green (`#1ed760`) play button.
   - Single-border focus states on text inputs (`input:focus-visible { outline: none; }` with single `:focus` border, avoiding double border/outline rings).
   - Toast notifications (`.toast-container`) appear at the bottom-right above the player bar (`bottom: calc(var(--player-height) + var(--space-md)); right: var(--space-lg);`).
3. **Right "Connect" Drawer (`#connect-drawer`)**:
   - Consistent side-panel header (`.drawer-title-group` with 20px icon + 15px bold title) and 44x44px circular icon buttons (`.btn-drawer-close`) matching the left panel icon sizing and hover treatment.
   - `#connect-drawer`: Spotify Connect-style device selector showing local playback (`#connect-local-device`), discovered Google Cast / Smart TV / Wave Connect devices (`#connect-devices-list`), Google Chrome Cast trigger (`#btn-google-cast-native`), TV/App Receiver launcher (`#btn-open-tv-receiver` -> `/tv`), 4-digit pairing code form (`#connect-pair-form`), and troubleshooting help (`#btn-connect-help`).
   - Floats as a right overlay panel on `769px–1024px` tablets (preventing main content squeeze) and opens as a mobile bottom sheet from `#lyrics-sheet-connect` on `<= 768px` mobile.
4. **Bottom Player Bar (`#player-bar`)**:
   - Placed directly on `grid-row: 2` (zero empty gap above the bar) with a translucent blurred background (`rgba(0, 0, 0, 0.45)` + `backdrop-filter: blur(24px)`).
   - Circular white play/pause button (`#ffffff`) with black icon.
   - Interactive progress bar with Spotify green scrubber hover (`#1ed760`).
   - Right controls: Device Picker button (`#btn-device`), Fullscreen button (`#btn-fullscreen`), and bottom device status indicator bar (`#device-indicator-bar`, shown in `#1ed760` green when casting, e.g. `"Playing on GoogleTV3904"`).
5. **Fullscreen Synchronized Lyrics Overlay (`.lyrics-overlay`)**:
   - Deep Spotify teal gradient (`linear-gradient(180deg, #093c4a 0%, #051d24 100%)`).
   - Bold white active line (34px, weight 700), muted cyan inactive lines (`rgba(255, 255, 255, 0.45)`).

### 4.2 UI Design & Usability Rules (Strict Zero-Clutter)
- **Minimum Tap Target**: All clickable elements (buttons, pill filters, player controls) must have an active target size $\ge 44 \times 44\text{px}$.
- **Safe Area Insets**: Fixed headers, player bar, and mobile bottom controls must use `env(safe-area-inset-top)` and `env(safe-area-inset-bottom)`.
- **Content Padding**: The `.content-area` / `.main-content` must provide bottom padding equal to `calc(var(--player-height) + var(--safe-bottom) + 24px)` so the bottom-most list items are never obscured.
- **Zero Decorative Badges**: Badges must only convey essential metadata (e.g. `TEL`, `TAM`, `HIN`, `ENG`), never decorative pill clutter or flag emojis.
- **Hover Trap Protection**: Interactive overlays (`.track-card-play`, `.album-card-art-overlay`) must be visible (`opacity: 0.95`) on touch devices (`@media (hover: none)`) and only hidden on desktop until hovered (`@media (hover: hover)`).

---

## 5. API Schema & Lean Serialization Contracts

To ensure sub-100ms loading over 3G/4G networks, API endpoints must return strictly lean schemas:

### 5.1 Track Entity (`to_lean_track`)
- **Allowed Keys**: `video_id`, `title`, `artist`, `duration`, `thumbnail`, `movie`, `language`, `channel`
- **Prohibited Keys**: `description`, `view_count`, `publish_date`, `thumbnails` (array), `channel_id`, `rich_metadata`

### 5.2 Featured Artist Entity (`to_lean_artist`)
- **Allowed Keys**: `name`, `image`
- **Prohibited Keys**: `id`, `genre`, `languages`, `default_language`, `subscribers`

### 5.3 Category Entity (`to_lean_category`)
- **Allowed Keys**: `id`, `name`
- **Prohibited Keys**: `icon`, `tracks` (in listing responses), `color`

---

## 6. Performance, Concurrency & High-Load Standards

- **Target SLAs**:
  - Cached Endpoints (`/api/health`, `/api/search/moods`, `/api/recommendations/categories`): $\le 15\text{ms}$
  - Home Feed (`/api/recommendations/feed`): $\le 45\text{ms}$ (cached), $\le 350\text{ms}$ (uncached)
  - Search Query (`/api/search?q=...`): $\le 250\text{ms}$
- **Concurrency & Stress Resistance**:
  - The application must sustain $\ge 500$ concurrent requests/second without throwing `httpx.PoolTimeout` or unhandled exceptions.
  - MongoDB connection pooling must maintain $\ge 100$ max pool size without worker starvation.
  - Event loop latency under stress must remain $< 50\text{ms}$ (no blocking CPU execution).

---

## 7. Living Maintenance Protocol

Every time a developer or agent makes changes:
1. **Update this document**:
   - If a new button is added &rarr; Add it to Section 4.
   - If a route is updated or payload changes &rarr; Update Section 5.
   - If a new service or cache tier is introduced &rarr; Update Section 1 & 2.
2. **Execute the QA Orchestrator**:
   ```bash
   ./venv/bin/python scripts/qa_orchestrator.py --all
   ```
   - Stage 1 compiles Python and validates all frontend JS files via Node.js compiler (`node -c`) to prevent runtime syntax crashes.
3. **Resolve Any Detected Edge Cases**:
   - Follow the Senior QA Bug Report template.
   - Present UI replication steps and backend root causes to the user.
   - Obtain user approval before applying fixes.
   - Re-test until 100% clean.
