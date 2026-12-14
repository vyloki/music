# Wave Music — Living Project Knowledge Specification & Feature Registry

> **LIVING BLUEPRINT DIRECTIVE**: This document is the single source of truth for the Wave Music application. 
> Whenever any code, route, service, UI element, or data model is modified, added, or removed, **this file MUST be updated in the same turn** before running the test orchestrator.

---

## 1. Executive Mission & System Architecture

Wave Music is an ultra-lean, high-performance web and mobile audio streaming application designed to deliver an instant, distraction-free music experience with real-time synchronized lyrics, offline persistence, and zero decorative clutter.

### 1.1 Tech Stack Architecture
- **Backend Framework**: Python 3.11–3.13 + FastAPI with asynchronous ASGI event loop (aligned in `requirements.txt` for local macOS and Render Linux deployments).
- **Database**: MongoDB (Atlas or local) with Motor async driver and PyMongo.
- **Caching Architecture (Multi-Tier)**:
  - **L1 In-Memory TTL Cache** (`app/utils/cache.py`): In-memory `TTLCache` instances for instant (<10ms) responses:
    - `search_l1_cache` (maxsize=500, ttl=3600s)
    - `home_feed_cache` (maxsize=10, ttl=900s)
    - `artists_cache` (maxsize=200, ttl=7200s)
    - `lyrics_l1_cache` (maxsize=1000, ttl=86400s)
    - `health_cache` (maxsize=2, ttl=5s)
    - `provider_search_cache` (maxsize=300, ttl=120s)
    - `provider_stream_cache` (maxsize=500, ttl=600s)
    - `musickit_token_cache` (maxsize=4, ttl=43200s)
    - `stream_l1_cache` (maxsize=500, ttl=1800s)
  - **L2 Database Cache**: MongoDB collections with native TTL indexes for offline caching and token management.
- **Audio Extraction, Hybrid Lossless & Proxy**:
  - Primary Search & Radio: `ytmusicapi` (`filter="songs"` Art Tracks & `get_watch_playlist`) for studio album audio without movie dialogues or channel intro logo ads, with filtered `yt-dlp` `ytsearch` fallback for unreleased/BGM/video-only queries.
  - Stream Extraction: Parallel race between `yt-dlp` (`2026.12.6+` with `yt-dlp-ejs`, `curl-cffi`, and `nodejs-wheel-binaries` Node.js JS runtime `visionos` single-client fast path, `socket_timeout=5s`) and `pytubefix` (`ANDROID_VR`/`IOS`/`ANDROID`, `aiohttp`) with `yt-dlp` prioritized via a `2.5s` grace window (and `yt-dlp`-first `403` recovery) under `EXTRACTION_TIMEOUT_SECONDS = 12.0` so progressive range URLs win over chunk-limited clients, filtering out HLS/DASH manifests and enforcing high-bitrate tier priority ($\ge 96\text{kbps}$) over codec preference so 48k/64k streams never outscore 128k–256k streams, with device-aware codec profiles (`opus` for desktop/Android WebM, `aac` for iOS/Safari M4A) plus bounded background pre-warming (`prewarm_stream_candidates` via `POST /api/stream/prewarm`, concurrency 3) and proxy degradation tracking (`record_stream_proxy_failure`, `is_proxy_degraded`).
  - Siug AI Vocal Separation (`app/services/siug_separator_service.py`, `app/routes/siug.py`): Inbuilt pure-NumPy + ONNX Runtime (`CoreMLExecutionProvider` / `CPUExecutionProvider`) + FFmpeg vocal/instrumental stem separator powered by `UVR-MDX-NET-Inst_HQ_4.onnx` with two-stage progressive separation (36s preview window + full track), universal source resolution (YouTube with multi-codec + 256KB Range + `yt-dlp` direct download fallback, self-hosted lossless, extracted, Apple Music `filter_mode="song"` resolution, local uploads), and 1.5 GB LRU-bounded `.cache/siug/` stem cache.
  - Self-Hosted Lossless Providers (`app/services/lossless_provider_service.py`, `app/routes/providers.py`): Encrypted OpenSubsonic/Navidrome, Jellyfin, and Plex server integration for zero-transcode 16-bit/44.1kHz–24-bit/192kHz FLAC/ALAC streaming via `sub_*`, `jf_*`, and `plex_*` prefixed IDs, plus optional Apple MusicKit ES256 developer token minting.
  - Streaming Proxy (`app/routes/stream.py`, `app/routes/extract.py`): Chunked HTTP proxy with `get_stream_client()` (`read=12.0s` fail-fast timeout) supporting `Range` headers, 206 Partial Content, upstream `http_headers` forwarding, exact-window 512KB (with 256KB fallback) bounded `206` responses and mid-stream `403` URL refresh for `pytubefix`/CDN nodes that reject unbounded `Range: bytes=0-` requests (preventing `Response content shorter than Content-Length` errors), non-blocking `persist_stream_size` background cache updates, `POST /api/stream/prewarm` pre-warming endpoint, CORS headers on `/api/extract/stream/*` for Web Audio DSP, and stream quality metadata (`/api/stream/{id}/info`).
- **Frontend Architecture**:
  - Vanilla ES6+ Modular JavaScript (`hero_scenes.js`, `app.js`, `auth.js`, `audio_dsp.js`, `musickit_engine.js`, `providers.js`, `player.js`, `library.js`, `extract.js`, `lyrics.js`, `local_import.js`, `visualizer.js`, `cast.js`, `pair.js`, `tv.js`).
  - **Astryx Design System Integration**: `@astryxdesign/core`, `@astryxdesign/theme-neutral`, `@stylexjs/stylex`, and `@astryxdesign/cli` synced to `frontend/css/astryx/` via `scripts/sync_astryx_assets.mjs` (`npm run build`), loaded in cascade layer order (`fonts.css`, `reset.css`, `astryx.css`, `theme-neutral.css`) with `data-theme="light"` and `data-astryx-theme="neutral"`.
  - **Slice Pink Frosted Glass & Watercolor Theme (Light + Dark Mode)**: Native CSS Custom Properties supporting both **Light Mode** (`data-theme="light"`, rose-ivory `#fff9fc` canvas, deep plum `#1e0026` ink, bright pastel watercolor hero) and **Dark Mode** (`data-theme="dark"`, smoked plum-obsidian `#09060c` canvas, crisp `#ffffff` ink, midnight aurora watercolor hero), toggled via `#btn-dropdown-theme` (profile menu) or `#settings-dark-mode-toggle` (Audio & Settings modal) (`localStorage.wave_theme`), with vibrant Slice pink accents (`#ff2e93`, `#e11d89`, `#ff69b4` — zero green) and frosted glass shells (`backdrop-filter: blur(18px)` / `blur(28px)`).
  - Full-Width Top Navigation Shell: Top bar (`.sidebar` on desktop `>= 769px`) with lowercase pink `wave` wordmark on the left and floating frosted-glass pills (`Home`, `Search`, `Library`, and circular `V` Profile menu) on the right, full-width centered `.main-content` below, on-demand floating Right "Connect" Drawer (`#connect-drawer`), and floating frosted-glass Bottom Player Bar (`#player-bar`).
  - Lucide Icons (rendered dynamically via `safeCreateIcons`).
  - HTML5 Audio API with Web Audio API context for real-time waveform visualization.
  - Capacitor 7 for native iOS packaging.

---

## 2. Complete Feature Matrix

| Feature | Primary Route / UI Section | Responsible Backend Service | Key Responsibilities & Behaviors |
|---|---|---|---|
| **Home Feed & Personalized Artists** | `#page-home` | `app.services.recommendation_service`, `app.services.artist_service` | Trending/Telugu/Hindi/English/Lofi categories, dynamic Popular Artists carousel (`GET`/`POST /api/artists/featured`) ranked per-user via a NumPy cosine-similarity & 7-day exponential recency-decay ML model combining `listening_history`, `liked_songs`, `playlists`, `recommendation_graph` co-listens, and client recent playback context (`POST /api/artists/featured`) with strict person-only portrait verification (`artist_person_v2:` L1 + MongoDB cache combining Wikipedia music-person summary/search checks and Deezer `nb_fan >= 60` + album-cover `md5_image` hash exclusion, never falling back to movie/song thumbnails, and clean initial fallback on `onerror` instead of cross-artist avatars) and real-time refresh on playback/auth changes, plus For You recommendations. Browser-clock greeting (`resolveBrowserHour`, `getBrowserTimeContext`, `updateGreeting` in `app.js` supporting both 12-hour `AM/PM` and 24-hour formats across Morning/Afternoon/Evening/Late Night slots without server-cache override, synced on Home navigation, `visibilitychange`/`focus`, and 60s timer), slot-partitioned `/api/recommendations/feed?hour=` caching, validates both raw and already-lean cached shelf tracks (`_is_valid_feed_track`), bypasses incomplete cached feed documents (`_is_complete_home_feed`), and resolves skeleton loaders cleanly on empty/failed shelves. Pre-warmed on server startup via background task. |
| **Search & Discovery** | `#page-search` | `app.services.youtube_service` | Autocomplete suggestions, search filter tabs (All, Songs, Albums, BGMs, Playlists), debounce (300ms), official music filtering, YTMusic `filter="albums"` official soundtrack expansion (`_search_ytmusic_matching_album_tracks_sync`), query-relevance scoring across title/movie/album/artist (`compute_track_quality_score`), semantic duplicate collapse preserving distinct language versions (`_deduplicate_tracks`), `search_v2:` versioned search cache, and normalized relevance-ranked album grouping with track-number ordering (`groupAlbums` in `app.js`). |
| **Smart Radio & Recommendations** | Bottom bar / Song options | `app.services.recommendation_service` | Context-aware continuous autoplay based on seed track video ID, title, and artist. |
| **Lyrics & Auto-Sync Engine** | `#lyrics-overlay`, `#lyrics-more-sheet` | `app.services.lyrics_service`, `app.routes.songs`, `app.routes.lyrics`, `app.routes.auth`, `app.utils.transliterator` | Real-time synchronized lyrics highlighting, studio `0.0s` exact sync for YouTube Music Art Tracks (`is_art_track=True`), bumper/intro offset compensation for fallback music videos, YouTube Music timed/plain lyrics fallback (`fetch_ytmusic_lyrics`) when LRCLIB lacks a track, strict BGM/instrumental skipping (`is_instrumental_or_bgm_track` without blocking vocal `"Theme"` songs + LRCLIB `instrumental` flag + `track_type=bgm` guard), cross-Indic script isolation (`is_unwanted_foreign_script`), single-release album & duration/artist mismatch verification (`is_candidate_metadata_mismatch`) with `LYRICS_CACHE_VERSION=2` auto-purging of stale/contaminated cache entries so instrumentals or single-word titles never display unrelated lyrics, complete Indic-to-English romanization (Telugu, Tamil including Grantha `ஜ`/`ஶ`/`ஷ`/`ஸ`/`ஹ`/`ஃப` and length marks, Devanagari + Nukta/Chandrabindu, Kannada, Gurmukhi/Punjabi, Malayalam, plus Indic digits and auto-healing of legacy cached Indic script), verified official multi-language version switcher (`/api/songs/{video_id}/languages` with `langver_v2_*` cache, strict song/movie/duration/officiality validation, and zero query-poisoned language guessing), ambient artwork spotlight, `Siug` sing-along teleprompter mode (`#siug-countdown` cues + `.is-past`/`.active` line focus), and per-user persistent **Lyrics Fonts** selector (`#btn-lyrics-fonts`, `#lyrics-fonts-dropdown`, `#lyrics-fonts-search`, per-user favourite heart toggles pinned on top, persisted via `PUT /api/auth/profile` `settings.lyrics_font` & `settings.lyrics_favorite_fonts` + user-scoped `localStorage`). |
| **Siug Mode (Sing-Along Vocal Suppressor)** | `#btn-siug`, `#btn-siug-mode`, `#siug-control-bar`, `#lyrics-sheet-siug` | `app.services.siug_separator_service`, `app.routes.siug`, `frontend/js/audio_dsp.js`, `frontend/js/player.js`, `frontend/js/lyrics.js` | Distraction-free fullscreen lyrics-only singing mode combining a 0ms Web Audio 3-band phase-coherent Mid-Side instant DSP layer (`<175Hz` bass keep, `>6.8kHz` air keep, mono formant notch) with an inbuilt ONNX Runtime `UVR-MDX-NET-Inst_HQ_4` Studio AI dual-stem separator (`/api/siug/prepare/{id}`, `/api/siug/separate-upload`, `/api/siug/status/{id}`, `/api/siug/stem/{id}/{type}`) supporting synchronized instrumental + vocal-guide `<audio>` decks (`#wave-siug-vocal-audio` + iOS `GainNode`), `Deep Cut`/`Balanced` toggle, `0–45%` Vocal Guide slider, next-track pre-warming, and automatic `YTBridge`/`am_*` resolution so Siug works across every song. |
| **Audio Player State Machine** | `#player-bar` | `frontend/js/player.js`, `frontend/js/audio_dsp.js` | States: `IDLE`, `LOADING`, `PLAYING`, `PAUSED`, `ERROR`. Dual-deck gapless pre-buffering on desktop (`#wave-native-audio` + `#wave-standby-audio`) triggered immediately on playback start and queue/radio updates (`prebufferNextTrack`) and swapped instantaneously via `_activatePrebufferedDeck` in both `next()` and `onEnded()` (including pre-selected shuffle targets via `_getUpcomingQueueIndex`), while mobile (`_isMobile`) reuses the single gesture-unlocked `#wave-native-audio` deck with server-side `prewarmStreams` so lock-screen and out-of-browser song transitions never hit `NotAllowedError` and mid-transition `pause` events while `_currentLoadingId` is active don't flicker `mediaSession.playbackState`, frontend `prewarmStreams` batching visible home/search/queue tracks to `POST /api/stream/prewarm`, synchronous stream URL construction (`buildStreamUrlSync`) so `audio.play()` executes inside the initial user gesture across Safari mobile and desktop Chrome, bubble-phase `unlockAudio` silent-WAV priming (excluding `touchstart`/`pointerdown` and direct song/play-button triggers so first-click playback never races with `silentWav` `AbortError` -> `NotAllowedError`) + deferred startup & first-gesture `YTBridge` warm-up, adaptive cloud failover watchdog (`_streamWatchdogTimer`, 4.5s/2.5s desktop, 8.5s/5s mobile without single-timeout mobile `YTBridge` lockout) with session-level `_isProxyDegraded()` `YTBridge` fast-path so cloud IP blocks don't stall every subsequent song, `YTBridge.isActuallyPlaying()` ground-truth state + autoplay verification (`_scheduleAutoplayCheck`) so single-click Play never stalls or inverts into Pause, immediate synchronous `AudioDSP.ctx.resume()` before `await` so Safari/Chrome never start muted (deferred until user gesture on `fromRestore` if `AudioContext` is not yet running), user-scoped `localStorage` playback state persistence (`savePlaybackState`, `restorePlaybackState`, `loadTrackFromStart`, `resetSessionState`) with `beforeunload`/`pagehide` unload guard so refreshing keeps the active song, queue, shuffle/repeat modes, and open `#lyrics-overlay` loaded from `0:00` (auto-playing from start when allowed or ready for 1-click Play if `NotAllowedError` occurs), race-safe `onError`/`playViaYTBridge` fallback, true session playback history & forward navigation stacks (`_playHistory` / `_forwardHistory`), device-aware Opus/AAC negotiation (`get_stream_url` parallel fast race), optional desktop 10-band Web Audio DSP + normalization + `-1dB` peak limiter, ground-truth checking via `audio.paused`, shuffle, and repeat. |
| **Library, Local Lossless & Playlists** | `#page-library`, `#page-playlist-detail` | `app.routes.playlist.py`, `app.routes.history.py`, `library.js`, `local_import.js` | Custom user playlists, liked songs, cross-device synchronized recently played & listening history (`GET /api/history` with `Cache-Control: no-store` as authoritative source of truth for authenticated users, user-scoped `localStorage` `wave_recently_played_<userId>` offline cache, one-time `wave_recently_played_guest` batch sync on login/registration with chronological ordering preservation, and `visibilitychange`/`focus` cross-tab/cross-device revalidation), File System Access API zero-copy lossless folder linking (`showDirectoryPicker`) + 256 KB slice-only FLAC/ALAC/ID3 metadata/artwork/synced-lyrics parsing. |
| **Lossless Servers & Apple MusicKit** | `#audio-settings-modal`, `#btn-open-audio-settings`, `#btn-library-lossless-settings` | `app.routes.providers`, `app.services.lossless_provider_service`, `providers.js`, `musickit_engine.js` | Encrypted per-user Navidrome/Subsonic, Jellyfin, and Plex server connections (`sub_*`/`jf_*`/`plex_*` zero-transcode streaming), hybrid non-blocking search, and lazy Apple MusicKit JS v3 (`am_*` DRM-isolated playback). |
| **Audio Extraction & Downloader** | `#page-library` (`Extract Song` tab / `#library-extract-panel`) | `app.services.extractor_service`, `app.routes.extract` | Resilient YouTube (`visionos` + `nodejs-wheel` + `android_vr`/`web` + `pytubefix` + oEmbed parallel race) and social/web link (`yt-dlp` + `curl_cffi` Chrome TLS impersonation, `noplaylist`, direct-progressive format filtering) extraction, Same Audio vs Original Song modes (preserving matched full-song `stream_cache`), L1 RAM + MongoDB `stream_cache` with `http_headers` & expiry tracking, `/api/extract/stream/*` & `/api/extract/download/*` bounded Range chunking and automatic 403/404/410 refresh via `resolve_extracted_stream()`, SSRF-validated public HTTP(S) URLs, and deduplicated authenticated extraction history (`/api/extract/history*` + `extract.js` `_dedupeHistory` normalizing tracking params/URLs and `(video_id, duration)` so identical audio/length entries never duplicate, with `localStorage` fallback for guests). |
| **Authentication & Profile** | `#auth-overlay` | `app.routes.auth.py`, `auth.js` | JWT access & refresh tokens with unique `jti` rotation, password hashing with worker thread offload (`rounds=11`), validated `avatar_url`/`settings`, session-aware 401 handling (`Auth.hasSession()`, suppressing spurious `"Logged out"` toasts in guest views), `Player.resetSessionState()` on logout & paused playback state restore on login, and `localStorage` guest fallback. |
| **Audio Visualizer** | `#visualizer-canvas` (disabled) | `frontend/js/visualizer.js` | Distraction-free mode: screen-level floating bar canvas above the player bar is disabled (`display: none`, no-op init/draw) so search rows and track titles stay unobstructed. |
| **Official Album Artwork Engine** | `/api/search/artwork`, `#player-bar` | `app.services.artwork_service`, `frontend/js/player.js`, `frontend/js/lyrics.js`, `frontend/js/app.js` | Resolves authentic high-resolution (600x600) album covers from official release catalogs (iTunes/Apple Music) replacing noisy YouTube video thumbnails, with `referrerpolicy="no-referrer"` on player/card artwork images and automatic `_handleArtworkError` recovery (`hqdefault.jpg` YouTube thumbnail fallback + `/api/search/artwork` official upgrade) whenever any cached/CDN thumbnail fails to load. |
| **Wave Connect & Cast (TV / Other Devices)** | `#connect-drawer`, `/tv`, `#btn-device`, `#lyrics-sheet-connect`, `#btn-disconnect-device` | `app.services.cast_service`, `app.routes.cast` | Single-click direct LAN Google Cast V2 (TLS/protobuf port 8009) with heartbeat/auto-reattach connection maintenance, media readiness handshake & `?codec=aac` (`audio/mp4`) streaming, Web Sender SDK (`CC1AD845`) option, pure-Python mDNS (`_googlecast._tcp.local`, LAN interface-bound dual-probe) & SSDP/DLNA Smart TV discovery/SOAP control, `localStorage`-persisted **Favorites** (`#connect-favorites-list`), **Previously connected** (`#connect-recent-list`), and active-session restore (`wave_cast_active_target`), explicit 1-click **Disconnect** buttons on active device cards and `#device-indicator-bar`, WebSocket Wave Connect (`/api/cast/ws`) with 4-digit TV pairing (`/api/cast/pair/{code}`), LAN stream origin resolution (`/api/cast/info`), and Remote Playback/AirPlay. |
| **Pair Listening (Shared Sync Mode)** | `#btn-pair-open`, `#pair-drawer`, `#notifications-modal`, `#pair-receiver-overlay`, `#pair-sender-banner` | `app.services.pair_service`, `app.routes.pair`, `app.utils.qr` | Connects two users with unique 6-digit account Pair IDs (`users.pair_code`) and scannable ISO QR SVG codes (`/#pair-scan?code=XXXXXX` for instant auto-pairing), manages bidirectional pair requests & Profile notifications (`#btn-dropdown-pair-invite` above `#btn-dropdown-notifications`), tracks live online/offline presence via authenticated WebSocket (`/api/pair/ws`), launches synchronized Pair Mode sessions where Receiver views only the Sender's current track with Play/Pause/Next/Previous remote controls + `Exit` + `Sender` role-swap requests (`#pair-swap-modal`). |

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
       ├── artists.py       ──► artist_service.py (Personalized Artist Affinity ML & Deezer Portrait Cache)
       ├── recommendations  ──► recommendation_service.py (L1 Feed Cache)
       ├── lyrics.py        ──► lyrics_service.py (L1 Lyrics Cache + AutoSync)
       ├── stream.py        ──► stream_service.py (Codec-Aware Cache) + lossless_provider_service.py
       ├── siug.py          ──► siug_separator_service.py (ONNX MDX-Net AI Stem Cache & Range Proxy)
       ├── providers.py     ──► lossless_provider_service.py (Navidrome/Jellyfin/Plex + MusicKit JWT)
       ├── playlist.py      ──► MongoDB Database ('playlists' collection)
       ├── history.py       ──► MongoDB Database ('history' collection)
       ├── extract.py       ──► extractor_service.py (yt-dlp + pytubefix + curl_cffi + stream recovery)
       ├── cast.py          ──► cast_service.py (mDNS/SSDP LAN discovery, CastV2 TLS/protobuf control, DLNA SOAP, Wave Connect WS Hub)
       └── pair.py          ──► pair_service.py (6-digit Pair IDs, QR SVG auto-connect, Notifications, Presence & Pair Sync WS Hub)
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

### 4.2 Slice Pink Frosted Glass & Watercolor Layout Elements
As matched to the Slice-inspired Pink Glass design (with full Light & Dark Mode):
1. **Top Pill Navigation Bar (`.sidebar` on Desktop / Bottom Nav on Mobile)**:
   - On `>= 769px` desktop: full-width top bar displaying the lowercase pink `wave` wordmark on the left and floating frosted-glass pill buttons (`Home` `#sidebar-home-btn`, `Search` `#sidebar-search-btn`, `Library` `#sidebar-library-btn`, and circular `#top-user-avatar` opening `#profile-dropdown` downward with `#btn-dropdown-theme`, `#btn-open-audio-settings`, and `#btn-logout`).
   - On `<= 768px` mobile: converts into a fixed frosted rose-glass bottom tab bar (`.nav-menu`: `Home`, `Search`, `Library`, and `#mobile-nav-profile`), without duplicate Link/Dark icons in the main shell. Tapping `#mobile-nav-profile` toggles `#profile-dropdown` without clearing the active `.page` view (`navigateTo` skips non-page targets like `profile`, resets `#main-content` scroll position on page changes, closes open drawers/lyrics overlay on user navigation, and `restorePageState()` handles `#playlist?id=...` alongside `#search`, `#library`, `#queue`, and `#artist`). `#profile-dropdown` includes `#btn-dropdown-pair` for direct mobile/desktop access to `#pair-drawer` and `#btn-dropdown-theme` / `#settings-dark-mode-toggle` for Dark Mode.
2. **Main Content Viewport (`.main-content`), Search (`#page-search`) & Library (`#page-library`)**:
   - Home opens with a rounded `.hero-stage` editorial banner (`min-height: 250px` desktop, `205px` mobile) backed by 6 adaptive hand-painted Slice-style watercolor music-listening scenes (`frontend/assets/hero/scenes/{male-solo,female-friends,couple-sharing,night-soul,energetic-groove,walk-melody}-{640,1080,1920}.webp`) rendered in `#hero-scene-img` over instant CSS Light/Dark gradient washes (`--hero-scene-wash-light/dark`) with scene-matched color palettes (`--hero-scene-accent`, `--hero-scene-glow`), directional readability scrim `.hero-stage::before`, and `prefers-reduced-motion` drift protection. `#hero-scene-img` resolves its single target scene client-side without hardcoded initial scene/backdrop `<img>` tags so only one hero image downloads and paints on initial load without mid-load swapping. Driven by `HeroScenes` (`frontend/js/hero_scenes.js`), the artwork, color palette, `#for-you-subtitle`, and `#pair-scene-vignette` (lazy when pair card is active) adapt to **mood/situation** (Morning/Afternoon/Evening/Late Night, active Pair Mode), **listener name** (`AppState.user.display_name || username`), and **song taste** (`Player.currentTrack` + `AppState.recentlyPlayed` + language preferences), while rendering a transparent `.hero-stage-inner` overlay with only the browser-clock `#greeting-time` heading and `"Discover and play your favorite songs worldwide"` subtitle directly over the artwork (with the redundant Time-of-Day Mood Mix `#section-mood` / `#mood-scene-vignette` shelf removed). `#auth-overlay` renders over the app's pastel watercolor `--body-bg` with a frosted-glass `.auth-modal` card (`--glass-bg-strong`, `--glass-blur-heavy`, `--glass-border`) and no auth banner image.
   - Search page displays frosted pill `#search-input` directly on both desktop and mobile (with `#search-suggestions` showing saved per-user search history + live autocomplete suggestions while searching, individual/clear history controls, clean placeholder, and no `#search-browse-tags` category pills below the search bar).
   - Your Library (`#page-library`) includes 5 tabs: `Liked Songs`, `Playlists`, `Local Files`, `History`, and `Extract Song` (`#library-extract-panel`), placing link audio extraction next to History inside a `max-width: 100%` scrollable `.library-tabs` container with non-wrapping `.platform-pill` chips.
   - Track rows (`.track-row-art`), album cards, and player artwork use graceful fallback handlers (`.no-art` / `.player-art-placeholder`) so failed thumbnails never leave broken image icons or blank boxes, and metadata parsing preserves authentic artist names instead of echoing search queries as movie titles.
   - Full-bleed Song Cards (`.track-card`): song artwork fills the entire card edge-to-edge (`padding: 0; aspect-ratio: 1;`), cropping 4:3 YouTube `hqdefault.jpg`/`sddefault.jpg` letterbox bars (`transform: scale(1.36)`) with deep plum bottom gradient title/artist overlay and circular pink gradient (`#e11d89` -> `#ff2e93`) play button.
   - Clean Artist/Subtitle Display & Hidden Scrollbars: `"Unknown Artist"` / `"Unknown"` placeholders are never displayed (hidden when unavailable, resolving lean Home `subtitle` metadata when `artist` is omitted), and scrollbars are hidden visually (`scrollbar-width: none` / `::-webkit-scrollbar { display: none }`) while preserving smooth scrolling across `.lyrics-content`, `.track-scroll`, and main views.
   - Single-border focus states on text inputs (`input:focus-visible { outline: none; }` with single `:focus` border, avoiding double border/outline rings).
   - Toast notifications (`.toast-container`) appear at the bottom-right above the player bar (`bottom: calc(var(--player-height) + var(--space-md)); right: var(--space-lg);`).
3. **Right "Connect" Drawer (`#connect-drawer`)**:
   - Floating frosted glass side panel (`position: fixed`) with consistent header (`.drawer-title-group` with 20px icon + 15px bold title) and 44x44px circular icon buttons (`.btn-drawer-close`).
   - `#connect-drawer`: device selector showing local playback (`#connect-local-device`), **Favorites** (`#connect-favorites-section` / `#connect-favorites-list` with star toggle `.connect-fav-btn`), **Previously connected** (`#connect-recent-section` / `#connect-recent-list` with `#btn-clear-recent-devices`), discovered Google Cast / Smart TV / Wave Connect devices (`#connect-devices-list`), explicit `Disconnect` buttons (`.connect-disconnect-btn` on active card and `#btn-disconnect-device` on `#device-indicator-bar`), Google Chrome Cast trigger (`#btn-google-cast-native`), TV/App Receiver launcher (`#btn-open-tv-receiver` -> `/tv`), 4-digit pairing code form (`#connect-pair-form`), and troubleshooting help (`#btn-connect-help`).
   - Opens as a mobile bottom sheet from `#lyrics-sheet-connect` on `<= 768px` mobile.
4. **Bottom Player Bar (`#player-bar`)**:
   - Floating frosted-glass capsule pinned at bottom (`left: 24px; right: 24px; bottom: 14px; border-radius: 26px; backdrop-filter: blur(28px); z-index: 100`), using `grid-template-columns: minmax(160px, 1fr) auto minmax(max-content, 1fr)` with compact desktop `.player-bar .btn-icon` sizing (`36px`/`32px`), full-width `#player-track-info` (`flex: 1` `.player-track-text` extending to `#btn-like` beside the shuffle control), enlarged track title (`1.0625rem` desktop, `1rem` tablet, `15px` mobile), enlarged like toggle (`.player-bar .btn-icon.btn-like` `42px` / `28px` heart icon on desktop, `38px` / `25px` on tablet, `44px` / `22px` on mobile), and generous inter-button spacing across `.player-controls` (`22px` desktop, `18px` tablet, `14px` mobile with `8px` play margin) and `.player-extra` (`10px` desktop) so `.player-extra` (time display without bitrate clutter) never overlaps `.player-controls` across 769px–1920px; `#player-track-info` displays the track title and plain artist/movie label (hidden when unavailable) and opens lyrics without navigating to an artist page.
   - Circular pink gradient play/pause button (`#e11d89` -> `#ff2e93`) with crisp white icon, displaying a rotating loading spinner (`.btn-play-spinner` / `.is-loading` across `#btn-play`, `#btn-lyrics-play`, `#btn-siug-play`) while tracks are resolving or buffering before playback starts.
   - **OS MediaSession Lock-Screen Controls**: `setupMediaSession()` registers `play`, `pause`, `previoustrack`, `nexttrack`, and `stop` (routing Receiver commands via `PairManager.sendReceiverCommand` when in Pair Receiver Mode), explicitly unregisters `seekto`, `seekbackward`, and `seekforward` (`null`), and re-affirms handlers on `loadedmetadata`/`playing` so mobile browsers (iOS Safari / Chrome) display **Previous Song** and **Next Song** buttons instead of 10-second forward/backward skip controls, matching `#btn-prev`, `#btn-next`, `#btn-lyrics-prev`, and `#btn-lyrics-next`.
   - Right controls: larger high-contrast `.time-display` (`14px`, weight `600`, left-aligned via `margin-right: auto` inside `.player-extra`), Siug Sing-Along button (`#btn-siug`), Device Picker button (`#btn-device`), Fullscreen button (`#btn-fullscreen`), visible volume slider, and bottom device status indicator bar (`#device-indicator-bar`, shown in pink gradient when casting).
5. **Fullscreen Synchronized Lyrics Overlay (`.lyrics-overlay`) & Siug Mode (`.lyrics-overlay.siug-active`)**:
   - Pastel pink/lavender/sky watercolor gradient in Light Mode and deep plum/violet aurora gradient in Dark Mode, anchored `inset: 0` (`z-index: 95`, above `.sidebar` at `z-index: 90`, below `#player-bar` at `z-index: 100` and `#connect-drawer` at `z-index: 120`) so underlying pages never bleed through and `.lyrics-header` controls are never obscured by the top navbar.
   - Header displays centered track name & artist without decorative `SYNCED LYRICS` badge clutter, and places the **Pair** button (`#btn-pair-open`) right next to the **Lyrics Fonts** dropdown (`#lyrics-fonts-wrapper`, `#btn-lyrics-fonts`, `#lyrics-fonts-dropdown`, `#lyrics-fonts-search`, `#lyrics-fonts-list`) in `.lyrics-header-actions` on the top right; `.lyrics-toolbar` places `#btn-siug-mode` right beside the floating pill `.lyrics-lang-bar` (`#lyrics-lang-switcher`).
   - **Right "Pair" Drawer (`#pair-drawer`), Profile Notifications & Receiver Mode (`#pair-receiver-overlay`)**: `#btn-pair-open` (and `#btn-dropdown-pair` in Profile) opens `#pair-drawer` from the right side on desktop or as a mobile bottom sheet (`z-index: 185` above `.lyrics-overlay` `150`/`160`, `top: auto`, `bottom: calc(10px + var(--safe-bottom))`, outside-tap dismissible) showing online friends (clickable at top) and offline friends (non-clickable below), a `+` header trigger (`#btn-pair-add-toggle`), and `#pair-identity-card` containing the user's unique 6-digit Pair ID (`#pair-my-code`), scannable QR SVG (`#pair-my-qr-container`), 6-digit ID request form (`#pair-add-form`), and QR scanner trigger (`#btn-pair-scan-qr` / `#pair-qr-scan-modal`). `#profile-dropdown` surfaces `#btn-dropdown-pair-invite` above `#btn-dropdown-notifications`, opening `#notifications-modal` with Pair Mode invites (`Join`/`Decline`) above Pair Requests (`Accept`/`Decline`), with full-width `.pair-modal-card` bottom sheets on mobile. Joining activates `#pair-receiver-overlay` (`z-index: 240`, `100dvh`, closing open sheets/drawers, displaying only the Sender's current song, Play/Pause/Prev/Next controls, `Sender` role-swap button, and `Exit` button) while Sender sees `#pair-sender-banner` and `#pair-swap-modal` for role swap approvals.
   - **Per-User Lyrics Fonts Dropdown**: Shows all available fonts (with each font rendered in its typeface), real-time search input (`#lyrics-fonts-search`), per-user favourite heart toggles (`.lyrics-font-like-btn`) that pin Favourites to the top of the menu, and immediate `--lyrics-font-family` application to current and future song lyrics (`.lyrics-line`, `.lyrics-plain`, `.lyrics-placeholder`), strictly isolated per user via `PUT /api/auth/profile` (`settings.lyrics_font`, `settings.lyrics_favorite_fonts`) and user-scoped `localStorage` (`wave_lyrics_font_prefs_<scope>`).
   - Standard fixed-frame frosted glass lyrics card (`.lyrics-content` with `height: 100%; overflow-y: auto; border-radius: var(--radius-xl) var(--radius-xl) 0 0;` inside `overflow: hidden` `.lyrics-body`) anchored beneath the toolbar and extending seamlessly underneath `#player-bar` while lyrics scroll internally with bottom padding clearing the player bar.
   - Theme-adaptive active line (32px, weight 800, `var(--text-primary)`), muted inactive lines (`var(--text-tertiary)`).
   - **Siug Mode**: Toggled via `#btn-siug` (player bar), `#btn-siug-mode` (lyrics toolbar), or `#lyrics-sheet-siug` (mobile sheet). Expands lyrics fullscreen, collapses mobile artwork hero, centers teleprompter lines with past/upcoming contrast and `#siug-countdown` intro/break cues, and surfaces `#siug-control-bar` (`#btn-siug-play`, `#siug-vocal-guide` 0–45%, `#btn-siug-deep`, `#btn-siug-sync-minus` / `#btn-siug-sync-plus`, `#btn-siug-exit`).

### 4.2 UI Design & Usability Rules (Strict Zero-Clutter)
- **Minimum Tap Target**: All clickable elements (buttons, pill filters, player controls) must have an active target size $\ge 44 \times 44\text{px}$.
- **Safe Area Insets**: Fixed headers, player bar, and mobile bottom controls must use `env(safe-area-inset-top)` and `env(safe-area-inset-bottom)`.
- **Content Padding**: The `.content-area` / `.main-content` must provide bottom padding equal to `calc(var(--player-height) + var(--safe-bottom) + 24px)` so the bottom-most list items are never obscured.
- **Zero Decorative Badges**: Badges must only convey essential metadata (e.g. `TEL`, `TAM`, `HIN`, `ENG`), never decorative pill clutter or flag emojis.
- **Hover Trap Protection**: Interactive overlays (`.track-card-play`, `.album-card-art-overlay`) and hover transforms/opacity/underline rules (`.track-card`, `.track-row`, `.track-movie`, `.track-row-actions`, `.artist-card`, `.playlist-result-card`, `.playlist-card`, `.extract-history-item`) must be gated under `@media (hover: hover) and (pointer: fine)` while keeping controls visible (`opacity: 0.95`) on touch devices (`@media (hover: none)`), and `.track-row` / `.extract-history-item` carry `role="button"` + `tabindex="0"` + `touch-action: manipulation` so iOS Safari always dispatches playback on the first tap.
- **Mobile Safari Anti-Auto-Zoom**: `html` / `body` and interactive controls enforce `-webkit-text-size-adjust: 100%` and `touch-action: manipulation`, and all form `<input>` / `<select>` / `<textarea>` controls (including `#search-input`, `#extract-url-input`, `#lyrics-fonts-search`, `#connect-pair-input`, auth/playlist modals, and audio settings) enforce `font-size: 16px` under `@media (max-width: 1024px), (hover: none), (pointer: coarse)` while skipping touch-device `#search-input` auto-focus in `navigateTo('search')`.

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

## 6. Performance, Concurrency & Security Standards

- **Target SLAs**:
  - Cached Endpoints (`/api/health`, `/api/search/moods`, `/api/recommendations/categories`): $\le 15\text{ms}$
  - Home Feed (`/api/recommendations/feed`): $\le 45\text{ms}$ (cached), $\le 350\text{ms}$ (uncached)
  - Search Query (`/api/search?q=...`): $\le 250\text{ms}$
- **Concurrency & Stress Resistance**:
  - The application must sustain $\ge 500$ concurrent requests/second without throwing `httpx.PoolTimeout` or unhandled exceptions.
  - MongoDB connection pooling must maintain $\ge 100$ max pool size without worker starvation.
  - Event loop latency under stress must remain $< 50\text{ms}$ (no blocking CPU execution).
- **API & Frontend Security Contracts**:
  - **Auth & IDOR Isolation**: User-owned endpoints (`/api/auth/liked`, `/api/auth/like/{video_id}`, `/api/playlists*`, `/api/extract/history*`) require `get_current_user` and filter mutations strictly by `user_id`. History endpoints (`/api/history*`) use `get_optional_user_or_401` so guest calls without `Authorization` succeed while expired/invalid Bearer tokens return `401` to trigger silent JWT refresh (`Auth.refreshToken()`). Frontend modules (`library.js`, `extract.js`, `app.js`, `auth.js`) check `Auth.hasSession()` before issuing auth-only requests so unauthenticated/guest views never trigger `401` errors or `"Logged out"` toasts.
  - **SSRF & Input Validation**: `validate_public_http_url()` in `app/utils/security.py` blocks non-HTTP(S) schemes, `localhost`, `.local`/`.internal`, link-local metadata (`169.254.169.254`), and private/loopback IP ranges on `/api/extract` and stream proxies; `validate_safe_id()` guards path IDs on `/api/stream/*`, `/api/extract/*`, `/api/auth/like/*`, and `/api/playlists/*`.
  - **Token & Header Hygiene**: JWT access/refresh tokens carry unique `jti` claims; `UserProfileUpdate` enforces `http(s)://` `avatar_url` and allowlisted `settings` keys; responses include `X-Content-Type-Options: nosniff`, `Referrer-Policy: strict-origin-when-cross-origin`, and `X-Frame-Options: SAMEORIGIN`.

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
