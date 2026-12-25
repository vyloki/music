/**
 * Wave — Main Application Logic
 * SPA routing, state management, API client, Home feed loader, search,
 * artist profiles, and persistent recently played rendering.
 */

// Safe Lucide icon initializer that never throws and automatically sanitizes unsupported icon names
var safeCreateIcons = window.safeCreateIcons = function safeCreateIcons(options) {
    if (typeof lucide !== 'undefined' && lucide && typeof lucide.createIcons === 'function') {
        try {
            // Defensive sanitization: replace missing/unsupported icons with 'music' to avoid console spam
            const scope = options?.nodes || [document.body];
            for (const root of scope) {
                if (!root || !root.querySelectorAll) continue;
                const els = root.querySelectorAll('[data-lucide]');
                for (const el of els) {
                    const name = el.getAttribute('data-lucide');
                    if (!name) continue;
                    const pascal = name.replace(/(^\w|-\w)/g, m => m.replace('-', '').toUpperCase());
                    if (lucide.icons && !lucide.icons[pascal]) {
                        el.setAttribute('data-lucide', 'music');
                    }
                }
            }
            lucide.createIcons(options);
        } catch (e) {
            console.warn('Lucide icon rendering skipped:', e);
        }
    }
};

// ============================================
// API Client with Multi-Backend Automatic Failover
// ============================================

const API = {
    // Registered backend server pool (Primary, Secondary, Standby)
    // You can customize these in localStorage ('wave_server_nodes') or via settings
    nodes: (function() {
        if (typeof window !== 'undefined') {
            const stored = localStorage.getItem('wave_server_nodes');
            if (stored) {
                try {
                    const parsed = JSON.parse(stored);
                    if (Array.isArray(parsed) && parsed.length > 0) return parsed;
                } catch (e) {}
            }
            if (window.WAVE_BACKEND_NODES && Array.isArray(window.WAVE_BACKEND_NODES)) {
                return window.WAVE_BACKEND_NODES;
            }
        }
        return [];
    })(),

    activeNodeIndex: 0,

    baseUrl: (function() {
        if (typeof window !== 'undefined') {
            const stored = localStorage.getItem('wave_server_url');
            if (stored) return stored.replace(/\/+$/, '');
            const isNative = window.Capacitor !== undefined || 
                             window.location.protocol === 'capacitor:' || 
                             window.location.protocol === 'ionic:';
            if (isNative && window.WAVE_SERVER_URL) {
                return window.WAVE_SERVER_URL.replace(/\/+$/, '');
            }
        }
        return '';
    })(),

    setBaseUrl(url) {
        this.baseUrl = (url || '').replace(/\/+$/, '');
        if (typeof localStorage !== 'undefined') {
            if (this.baseUrl) {
                localStorage.setItem('wave_server_url', this.baseUrl);
            } else {
                localStorage.removeItem('wave_server_url');
            }
        }
    },

    setServerNodes(nodes) {
        if (Array.isArray(nodes)) {
            this.nodes = nodes.map(n => n.replace(/\/+$/, ''));
            if (typeof localStorage !== 'undefined') {
                localStorage.setItem('wave_server_nodes', JSON.stringify(this.nodes));
            }
            if (this.nodes.length > 0 && !this.baseUrl) {
                this.setBaseUrl(this.nodes[0]);
            }
        }
    },

    // Rotate to next healthy backend server during outage or hours limit
    rotateServer() {
        if (!this.nodes || this.nodes.length <= 1) return false;
        this.activeNodeIndex = (this.activeNodeIndex + 1) % this.nodes.length;
        const nextUrl = this.nodes[this.activeNodeIndex];
        console.warn(`🔄 Backend failover triggered: switching to ${nextUrl}`);
        this.setBaseUrl(nextUrl);
        return true;
    },

    getHeaders(url = '') {
        const headers = { 'Content-Type': 'application/json' };
        const token = (typeof Auth !== 'undefined' && typeof Auth.getAccessToken === 'function')
            ? Auth.getAccessToken()
            : localStorage.getItem('wave_access_token');
        if (token) {
            headers['Authorization'] = `Bearer ${token}`;
        }
        if (
            url &&
            url.includes('/api/history') &&
            typeof Auth !== 'undefined' &&
            typeof Auth.hasSession === 'function' &&
            Auth.hasSession()
        ) {
            headers['X-Wave-Auth-Expected'] = '1';
        }
        return headers;
    },

    async request(method, url, body = null, attempt = 0, fetchOptions = {}) {
        const options = {
            method,
            credentials: this.baseUrl ? 'include' : 'same-origin',
            headers: this.getHeaders(url),
            ...fetchOptions,
        };
        if (body) {
            options.body = JSON.stringify(body);
        }

        try {
            let response = await fetch(`${this.baseUrl}${url}`, options);

            // Handle token expiry only when a session/token actually exists
            if (response.status === 401 && !url.includes('/api/auth/login') && !url.includes('/api/auth/register') && !url.includes('/api/auth/refresh')) {
                const hasSessionToken = Boolean(
                    (typeof Auth !== 'undefined' && typeof Auth.hasSession === 'function' && Auth.hasSession()) ||
                    localStorage.getItem('wave_access_token') ||
                    localStorage.getItem('wave_refresh_token') ||
                    localStorage.getItem('wave_session_active') === '1' ||
                    AppState.isAuthenticated
                );
                if (hasSessionToken) {
                    const refreshed = await Auth.refreshToken();
                    if (refreshed) {
                        options.headers = this.getHeaders(url);
                        response = await fetch(`${this.baseUrl}${url}`, options);
                    } else {
                        Auth.logout();
                        return null;
                    }
                }
            }

            // Server-side error (502, 503, 504: Host asleep, crashed, or monthly hours exceeded)
            if (response.status >= 502 && response.status <= 504) {
                if (attempt < (this.nodes.length || 1) && this.rotateServer()) {
                    showToast('Switching to backup server...', 'info', 2000);
                    return await this.request(method, url, body, attempt + 1, fetchOptions);
                }
            }

            if (!response.ok) {
                const error = await response.json().catch(() => ({}));
                let errorMsg = `HTTP ${response.status}`;
                if (Array.isArray(error.detail)) {
                    errorMsg = error.detail.map(d => d.msg || `${d.loc?.slice(-1)}: invalid`).join(', ');
                } else if (typeof error.detail === 'string') {
                    errorMsg = error.detail;
                } else if (error.message) {
                    errorMsg = error.message;
                }
                throw new Error(errorMsg);
            }

            return await response.json();
        } catch (error) {
            // Respect user-cancelled requests (AbortController)
            if (error.name === 'AbortError') {
                throw error;
            }

            // Network failure or connection refused (host offline/suspended)
            const isNetworkError = error.name === 'TypeError' || error.message.includes('fetch') || error.message.includes('NetworkError');
            if (isNetworkError && attempt < (this.nodes.length || 1) && this.rotateServer()) {
                showToast('Server unavailable. Retrying on standby node...', 'info', 2000);
                return await this.request(method, url, body, attempt + 1, fetchOptions);
            }

            console.debug(`API Error [${method} ${url}]:`, error);
            throw error;
        }
    },

    get(url, options = {}) { return this.request('GET', url, null, 0, options); },
    post(url, body, options = {}) { return this.request('POST', url, body, 0, options); },
    put(url, body, options = {}) { return this.request('PUT', url, body, 0, options); },
    delete(url, options = {}) { return this.request('DELETE', url, null, 0, options); },
    trackEvent(event, detail = '', meta = null) {
        try {
            if (typeof fetch !== 'function' || !event) return;
            const payload = { event: String(event).slice(0, 64), detail: String(detail || '').slice(0, 160) };
            if (meta && typeof meta === 'object') payload.meta = meta;
            fetch(`${this.baseUrl}/api/telemetry/event`, {
                method: 'POST',
                credentials: this.baseUrl ? 'include' : 'same-origin',
                headers: this.getHeaders(),
                body: JSON.stringify(payload),
                keepalive: true,
            }).catch(() => {});
        } catch (e) {}
    },
};


// ============================================
// App State
// ============================================

const AppState = {
    currentPage: 'home',
    user: null,
    isAuthenticated: false,
    recentlyPlayed: [],
    searchResults: [],
    searchTimeout: null,
    categories: [],
    currentArtist: null,
    homeFeedSlot: null,
};


// ============================================
// Toast Notifications
// ============================================

function showToast(message, type = 'info', duration = 3000) {
    const container = document.getElementById('toast-container');
    if (!container) return;
    const toast = document.createElement('div');
    toast.className = `toast ${type}`;
    toast.textContent = message;
    container.appendChild(toast);

    setTimeout(() => {
        toast.style.opacity = '0';
        toast.style.transform = 'translateX(100%)';
        toast.style.transition = 'all 0.3s ease';
        setTimeout(() => toast.remove(), 300);
    }, duration);
}


// ============================================
// Navigation / Routing
// ============================================

let isNavigatingProgrammatically = false;

function navigateTo(page, updateHash = true, extra = {}) {
    if (!page || page === 'profile') return;
    if (page === 'extract') {
        page = 'library';
        extra = { ...extra, tab: 'extract' };
    }

    const targetPage = document.getElementById(`page-${page}`);
    if (!targetPage) return;

    document.querySelectorAll('.page').forEach(p => p.classList.remove('active'));
    targetPage.classList.add('active');

    document.getElementById('profile-dropdown')?.classList.add('hidden');
    document.getElementById('top-user-avatar')?.setAttribute('aria-expanded', 'false');

    // Always close Connect / Pair floating drawers on any page navigation (including hashchange/back/forward)
    if (typeof PairManager !== 'undefined' && typeof PairManager.closeDrawer === 'function') {
        PairManager.closeDrawer();
    }
    if (typeof CastManager !== 'undefined' && typeof CastManager.closeDrawer === 'function') {
        CastManager.closeDrawer();
    }

    if (updateHash || extra.closeOverlays) {
        if (typeof Player !== 'undefined' && typeof Player.toggleLyricsMoreSheet === 'function') {
            Player.toggleLyricsMoreSheet(false);
        }
        const lyricsOverlay = document.getElementById('lyrics-overlay');
        if (lyricsOverlay && !lyricsOverlay.classList.contains('hidden')) {
            lyricsOverlay.classList.add('hidden');
            if (typeof Lyrics !== 'undefined' && typeof Lyrics.closeFontDropdown === 'function') {
                Lyrics.closeFontDropdown();
            }
        }
        if (typeof Library !== 'undefined' && typeof Library.closeImportPlaylistDrawer === 'function') {
            Library.closeImportPlaylistDrawer();
        }
        if (typeof Library !== 'undefined' && typeof Library.closePlaylistAddDrawer === 'function') {
            Library.closePlaylistAddDrawer();
        }
    }

    if (page !== 'playlist-detail' && typeof Library !== 'undefined') {
        if (typeof Library.closePlaylistAddDrawer === 'function') {
            Library.closePlaylistAddDrawer();
        }
        if (typeof Library.closePlaylistMoreMenu === 'function') {
            Library.closePlaylistMoreMenu();
        }
        Library.isReorderMode = false;
    }

    const mainContent = document.getElementById('main-content');
    if (mainContent) {
        mainContent.scrollTop = 0;
    }

    document.querySelectorAll('.nav-item').forEach(item => {
        item.classList.toggle(
            'active',
            item.dataset.page === page || (page === 'playlist-detail' && item.dataset.page === 'playlists')
        );
    });
    document.getElementById('sidebar-home-btn')?.classList.toggle('active', page === 'home');
    document.getElementById('sidebar-search-btn')?.classList.toggle('active', page === 'search');
    document.getElementById('sidebar-library-btn')?.classList.toggle('active', page === 'library');
    document.getElementById('sidebar-playlists-btn')?.classList.toggle('active', page === 'playlists' || page === 'playlist-detail');

    AppState.currentPage = page;
    try {
        sessionStorage.setItem('wave_active_page', page);
    } catch (e) {}

    if (updateHash) {
        isNavigatingProgrammatically = true;
        if (page === 'search') {
            const q = extra.query || AppState.lastSearchQuery || '';
            window.location.hash = q ? ('#search?q=' + encodeURIComponent(q)) : '#search';
        } else if (page === 'library') {
            window.location.hash = '#library';
        } else if (page === 'playlists') {
            window.location.hash = '#playlists';
        } else if (page === 'extract') {
            window.location.hash = '#extract';
        } else if (page === 'queue') {
            window.location.hash = '#queue';
        } else if (page === 'home') {
            window.location.hash = '#home';
        } else if (page === 'artist-detail') {
            const name = extra.artistName || AppState.currentArtistName || AppState.currentArtist?.artist || AppState.currentArtist?.name || '';
            window.location.hash = name ? ('#artist?name=' + encodeURIComponent(name)) : '#artist';
        } else if (page === 'playlist-detail') {
            const id = extra.playlistId || AppState.currentPlaylist?._id || '';
            window.location.hash = id ? ('#playlist?id=' + encodeURIComponent(id)) : '#playlist';
        }
        setTimeout(() => {
            isNavigatingProgrammatically = false;
        }, 120);
    }

    if (page === 'search') {
        const mainInput = document.getElementById('search-input');
        const q = (mainInput?.value || extra.query || '').trim();
        if (!q && (!AppState.searchResults || AppState.searchResults.length === 0)) {
            showDefaultSearchPlaceholder();
        }
        const isTouchDevice = window.matchMedia('(pointer: coarse)').matches || window.matchMedia('(hover: none)').matches;
        if (!isTouchDevice && !q && !AppState.isSearching) {
            setTimeout(() => {
                if (!AppState.isSearching) mainInput?.focus();
            }, 100);
        }
    } else if (page === 'library') {
        if (typeof Library !== 'undefined') {
            if (extra.tab === 'playlists') {
                navigateTo('playlists', updateHash, { ...extra, tab: undefined });
                return;
            }
            if (extra.tab) {
                Library.switchToTab(extra.tab);
            } else {
                Library.renderTabContent();
            }
        }
    } else if (page === 'playlists') {
        if (typeof Library !== 'undefined' && typeof Library.renderPlaylistsPage === 'function') {
            Library.renderPlaylistsPage();
        }
    } else if (page === 'queue') {
        if (typeof Player !== 'undefined') {
            Player.renderQueue();
        }
    } else if (page === 'home') {
        syncBrowserTimeContext();
        const hasSession = typeof Auth !== 'undefined' && typeof Auth.hasSession === 'function' && Auth.hasSession();
        const isStale = (Date.now() - homeRecentlyPlayedCacheTime) > 3000;
        loadHomeRecentlyPlayed(Boolean(hasSession && isStale));
        if (artistsNeedsRefresh) {
            loadFeaturedArtists();
        }
    }
}


// ============================================
// Home Page Feed & Categories
// ============================================

let isRefreshingHomeFeed = false;

async function initHomeFeed() {
    if (isRefreshingHomeFeed) return;
    isRefreshingHomeFeed = true;
    const browserCtx = updateGreeting();
    AppState.homeFeedSlot = browserCtx.slot;
    loadHomeRecentlyPlayed();

    try {
        // Wait briefly for initial cookie refresh so Home Feed fetches personalized data in one shot
        if (typeof Auth !== 'undefined' && Auth._initRefreshPromise) {
            await Auth._initRefreshPromise.catch(() => {});
        }
        const feedPromise = API.get(`/api/recommendations/feed?hour=${encodeURIComponent(browserCtx.hour)}`);
        loadFeaturedArtists();
        const feed = await feedPromise;
        if (feed) {
            AppState.homeFeed = feed;
            // Always keep hero greeting, CTA, and mood header synced to the user's browser clock
            const latestCtx = updateGreeting();
            AppState.homeFeedSlot = latestCtx.slot;

            if (feed.categories) {
                AppState.categories = feed.categories;
            }

            // Made For You Personalized Mix
            const forYou = feed.for_you || [];
            renderTrackCards(forYou, 'for-you-scroll');
            const btnForYou = document.getElementById('btn-foryou-play-all');
            if (btnForYou) {
                btnForYou.onclick = forYou.length > 0 ? () => {
                    if (typeof Player !== 'undefined') {
                        Player.setQueue(forYou, 0);
                        Player.play(forYou[0]);
                        showToast('Playing Made For You Mix', 'info');
                    }
                } : null;
            }

            // Trending Hits & Language/Mood Carousels
            renderTrackCards(feed.trending || [], 'trending-scroll');
            renderTrackCards(feed.telugu || [], 'telugu-scroll');
            renderTrackCards(feed.hindi || [], 'hindi-scroll');
            renderTrackCards(feed.english || [], 'english-scroll');
            renderTrackCards(feed.lofi || [], 'lofi-scroll');

            if (typeof Player !== 'undefined' && typeof Player.prewarmStreams === 'function') {
                const topVisible = [
                    ...(forYou.slice(0, 2)),
                    ...((feed.trending || []).slice(0, 3)),
                ];
                Player.prewarmStreams(topVisible);
            }
        }
    } catch (e) {
        console.debug('Home feed error:', e);
        updateGreeting();
        ['for-you-scroll', 'trending-scroll', 'telugu-scroll', 'hindi-scroll', 'english-scroll', 'lofi-scroll'].forEach(id => {
            const el = document.getElementById(id);
            if (el && el.querySelector('.skeleton-scroll')) {
                renderTrackCards([], id);
            }
        });
    } finally {
        isRefreshingHomeFeed = false;
    }
}

// ============================================
// Featured Artists & Artist Profiles
// ============================================

let artistsNeedsRefresh = false;
let featuredArtistsRefreshTimer = null;

function _collectRecentArtistContext() {
    const scope = typeof getRecentlyPlayedUserScope === 'function' ? getRecentlyPlayedUserScope() : 'guest';
    let list = [];
    if (Array.isArray(homeRecentlyPlayedCache) && homeRecentlyPlayedCacheScope === scope && homeRecentlyPlayedCache.length > 0) {
        list = homeRecentlyPlayedCache;
    } else if (typeof readStoredRecentlyPlayed === 'function') {
        list = readStoredRecentlyPlayed(scope);
    } else if (Array.isArray(AppState?.recentlyPlayed)) {
        list = AppState.recentlyPlayed;
    }
    return (list || []).slice(0, 20).map(t => ({
        video_id: t.video_id || t.id || '',
        title: t.track_name || t.title || '',
        artist: t.artist || '',
        subtitle: t.subtitle || '',
        language: t.language || '',
        movie: t.movie || '',
        thumbnail: t.thumbnail || t.album_art || '',
    })).filter(t => t.video_id || t.artist);
}

function scheduleFeaturedArtistsRefresh(immediate = false) {
    artistsNeedsRefresh = true;
    if (featuredArtistsRefreshTimer) {
        clearTimeout(featuredArtistsRefreshTimer);
        featuredArtistsRefreshTimer = null;
    }
    if (immediate) {
        loadFeaturedArtists();
        return;
    }
    if (AppState?.currentPage === 'home') {
        featuredArtistsRefreshTimer = setTimeout(() => {
            featuredArtistsRefreshTimer = null;
            loadFeaturedArtists();
        }, 1200);
    }
}

let _featuredArtistsInflight = null;
let _lastFeaturedArtistsAt = 0;

async function loadFeaturedArtists() {
    const container = document.getElementById('artists-scroll');
    if (!container) return;
    if (_featuredArtistsInflight) return _featuredArtistsInflight;
    if (!artistsNeedsRefresh && (Date.now() - _lastFeaturedArtistsAt < 2500) && container.children.length > 0) {
        return;
    }
    artistsNeedsRefresh = false;

    _featuredArtistsInflight = (async () => {
        try {
            const recentTracks = _collectRecentArtistContext();
            let artists = null;
            try {
                artists = await API.post('/api/artists/featured', { recent_tracks: recentTracks, limit: 12 });
            } catch (postErr) {
                artists = await API.get('/api/artists/featured');
            }
            if (artists && artists.length > 0) {
                _lastFeaturedArtistsAt = Date.now();
                container.innerHTML = artists.map(artist => `
                <div class="artist-card" onclick="openArtistPage('${escapeHtml(artist.name)}')">
                    <div class="artist-card-avatar">
                        <img src="${artist.image}" alt="${escapeHtml(artist.name)}" decoding="async" onerror="this.onerror=null;this.style.display='none';if(this.parentElement){this.parentElement.textContent=(this.alt||'A').slice(0,1).toUpperCase();}">
                    </div>
                    <div class="artist-card-name">${escapeHtml(artist.name)}</div>
                </div>
            `).join('');
            }
        } catch (e) {
            console.debug('Failed to load featured artists:', e);
        } finally {
            _featuredArtistsInflight = null;
        }
    })();
    return _featuredArtistsInflight;
}

async function openArtistPage(artistName, language = 'All', updateHash = true) {
    if (!artistName || artistName === 'Unknown Artist' || artistName === 'Wave Music') return;

    AppState.currentArtistName = artistName;
    navigateTo('artist-detail', updateHash, { artistName });
    document.getElementById('main-content')?.scrollTo({ top: 0, behavior: 'instant' });
    window.scrollTo({ top: 0, behavior: 'instant' });

    const nameEl = document.getElementById('artist-detail-name');
    const genreEl = document.getElementById('artist-detail-genre');
    const metaEl = document.getElementById('artist-detail-meta');
    const avatarEl = document.getElementById('artist-detail-avatar');
    const listEl = document.getElementById('artist-track-list');
    const sectionTitle = document.getElementById('artist-songs-section-title');

    if (nameEl) nameEl.textContent = artistName;
    if (genreEl) genreEl.textContent = '';
    if (metaEl) metaEl.textContent = 'Fetching songs...';
    if (listEl) {
        listEl.innerHTML = `
            <div class="loading-state">
                <div class="loader">
                    <div class="loader-bar"></div>
                    <div class="loader-bar"></div>
                    <div class="loader-bar"></div>
                </div>
                <p>Loading songs by ${escapeHtml(artistName)}...</p>
            </div>
        `;
    }

    try {
        const langParam = language && language !== 'All' ? `?language=${encodeURIComponent(language)}` : '';
        const data = await API.get(`/api/artists/${encodeURIComponent(artistName)}${langParam}`);
        if (data) {
            AppState.currentArtist = data;

            if (nameEl) nameEl.textContent = data.artist;
            if (genreEl) genreEl.textContent = '';
            if (metaEl) metaEl.textContent = `${data.total_tracks || data.tracks?.length || 0} songs available`;

            if (avatarEl && data.image) {
                avatarEl.innerHTML = `<img src="${data.image}" alt="${escapeHtml(data.artist)}" onerror="this.src='https://cdn-images.dzcdn.net/images/artist/fbe3e1d17fc6958e047f011f74233f82/500x500-000000-80-0-0.jpg'">`;
            }

            // Render Language Pills above Popular Songs
            renderArtistLanguageFilter(data.languages, data.selected_language || language, data.artist);

            if (sectionTitle) {
                sectionTitle.textContent = (data.selected_language && data.selected_language !== 'All') 
                    ? `Popular ${data.selected_language} Songs` 
                    : 'Popular Songs';
            }

            if (data.tracks && data.tracks.length > 0) {
                renderArtistTracks(data.tracks);

                // Bind Play All & Shuffle
                document.getElementById('btn-play-artist-all').onclick = () => {
                    Player.setQueue(data.tracks, 0, {
                    radioLanguageLock: (data.selected_language && data.selected_language !== 'All') ? data.selected_language : '',
                });
                    Player.play(data.tracks[0]);
                };

                document.getElementById('btn-shuffle-artist').onclick = () => {
                    const randIdx = Math.floor(Math.random() * data.tracks.length);
                    Player.setQueue(data.tracks, randIdx, {
                    radioLanguageLock: (data.selected_language && data.selected_language !== 'All') ? data.selected_language : '',
                });
                    Player.shuffleEnabled = true;
                    Player.play(data.tracks[randIdx]);
                };
            } else {
                if (listEl) {
                    listEl.innerHTML = `<div class="empty-state"><p>No ${language !== 'All' ? language + ' ' : ''}songs found for ${escapeHtml(artistName)}</p></div>`;
                }
            }
        }
    } catch (error) {
        if (listEl) {
            listEl.innerHTML = `<div class="empty-state"><p>Failed to load songs for ${escapeHtml(artistName)}</p></div>`;
        }
    }
}

function renderArtistLanguageFilter(languages, activeLang, artistName) {
    const bar = document.getElementById('artist-language-filter-bar');
    if (!bar) return;

    if (!languages || languages.length <= 1) {
        bar.innerHTML = '';
        return;
    }

    const current = (activeLang || 'All').toLowerCase();
    bar.innerHTML = languages.map(lang => {
        const isActive = lang.toLowerCase() === current;
        return `
            <button class="artist-lang-pill ${isActive ? 'active' : ''}"
                    onclick="filterArtistByLanguage('${escapeHtml(artistName)}', '${escapeHtml(lang)}')">
                ${escapeHtml(lang)}
            </button>
        `;
    }).join('');
}

async function filterArtistByLanguage(artistName, language) {
    const listEl = document.getElementById('artist-track-list');
    const sectionTitle = document.getElementById('artist-songs-section-title');

    // Update active pill UI immediately
    document.querySelectorAll('.artist-lang-pill').forEach(pill => {
        pill.classList.toggle('active', pill.textContent.trim().toLowerCase() === language.toLowerCase());
    });

    if (sectionTitle) {
        sectionTitle.textContent = (language && language !== 'All') ? `Popular ${language} Songs` : 'Popular Songs';
    }

    if (listEl) {
        listEl.innerHTML = `
            <div class="loading-state">
                <div class="loader">
                    <div class="loader-bar"></div>
                    <div class="loader-bar"></div>
                    <div class="loader-bar"></div>
                </div>
                <p>Loading ${escapeHtml(language)} songs by ${escapeHtml(artistName)}...</p>
            </div>
        `;
    }

    try {
        const langParam = language && language !== 'All' ? `?language=${encodeURIComponent(language)}` : '';
        const data = await API.get(`/api/artists/${encodeURIComponent(artistName)}${langParam}`);
        if (data && data.tracks) {
            AppState.currentArtist = data;
            const metaEl = document.getElementById('artist-detail-meta');
            if (metaEl) metaEl.textContent = `${data.total_tracks || data.tracks.length} songs available`;

            if (data.tracks.length > 0) {
                renderArtistTracks(data.tracks);
            } else {
                listEl.innerHTML = `<div class="empty-state"><p>No ${escapeHtml(language)} songs found for ${escapeHtml(artistName)}</p></div>`;
            }
        }
    } catch (e) {
        if (listEl) listEl.innerHTML = `<div class="empty-state"><p>Failed to load ${escapeHtml(language)} songs</p></div>`;
    }
}

function renderArtistTracks(tracks) {
    const listEl = document.getElementById('artist-track-list');
    if (!listEl) return;

    listEl.innerHTML = `
        <div class="track-list">
            ${tracks.map((track, index) => {
                const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : { title: track.track_name || track.title, movie: '', language: '', artist: track.artist, subtitle: track.artist };
                const sub = meta.movie ? (meta.language ? `${meta.movie} • ${meta.language}` : meta.movie) : (meta.language ? `${meta.artist} • ${meta.language}` : meta.artist);
                    const safeThumb = escapeHtml(getProfessionalTrackArtwork(track));
                    return `
                <div class="track-row"
                     role="button"
                     tabindex="0"
                     data-video-id="${track.video_id}"
                     onclick="playTrackFromArtist(${index})"
                     onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();playTrackFromArtist(${index});}">
                    <div class="track-row-art${safeThumb ? '' : ' no-art'}">
                        <img src="${safeThumb}"
                             alt="" loading="lazy" referrerpolicy="no-referrer"
                             onerror="this.style.display='none';this.parentElement?.classList.add('no-art');">
                    </div>
                    <div class="track-row-info">
                        <div class="track-row-title">${escapeHtml(meta.title)}</div>
                        <div class="track-row-artist">${escapeHtml(sub)}</div>
                    </div>
                    <div class="track-row-duration">${formatDuration(track.duration)}</div>
                    <div class="track-row-actions">
                        <button class="btn-icon" onclick="event.stopPropagation(); downloadSong('${track.video_id}', '${escapeHtml(meta.title)}', '${escapeHtml(meta.movie || meta.artist)}')" title="Download">
                            <i data-lucide="download"></i>
                        </button>
                        <button class="btn-icon" onclick="event.stopPropagation(); addToQueueFromArtist(${index})" title="Add to queue">
                            <i data-lucide="list-plus"></i>
                        </button>
                        <button class="btn-icon" onclick="event.stopPropagation(); Library.openAddToPlaylistModal('${track.video_id}', ${JSON.stringify(track).replace(/"/g, '&quot;')})" title="Add to playlist">
                            <i data-lucide="plus"></i>
                        </button>
                    </div>
                </div>
            `;}).join('')}
        </div>
    `;

    safeCreateIcons({ nodes: [listEl] });
}

function playTrackFromArtist(index) {
    if (AppState.currentArtist?.tracks) {
        const lang = AppState.currentArtist?.selected_language;
        Player.setQueue(AppState.currentArtist.tracks, index, {
            radioLanguageLock: (lang && lang !== 'All') ? lang : '',
        });
        Player.play(AppState.currentArtist.tracks[index]);
    }
}

function addToQueueFromArtist(index) {
    if (AppState.currentArtist?.tracks) {
        const track = AppState.currentArtist.tracks[index];
        Player.addToQueue(track);
        showToast(`Added "${track.track_name || track.title}" to queue`, 'success');
    }
}


const MAX_SEARCH_HISTORY = 15;
let searchHistoryCache = null;
let searchHistoryCacheScope = null;
let searchHistoryCloudLoadedScope = null;

function getSearchHistoryStorageKey(scope = getRecentlyPlayedUserScope()) {
    return scope === 'guest' ? 'wave_search_history_guest' : `wave_search_history_${scope}`;
}

function _normalizeSearchQueryText(raw) {
    return String(raw || '').trim().replace(/\s+/g, ' ');
}

function readStoredSearchHistory(scope = getRecentlyPlayedUserScope()) {
    try {
        const raw = localStorage.getItem(getSearchHistoryStorageKey(scope));
        if (!raw) return [];
        const parsed = JSON.parse(raw);
        if (!Array.isArray(parsed)) return [];
        return parsed
            .map(item => {
                if (typeof item === 'string') {
                    const q = _normalizeSearchQueryText(item);
                    return q ? { query: q, searched_at: '' } : null;
                }
                if (item && typeof item === 'object') {
                    const q = _normalizeSearchQueryText(item.query);
                    return q ? { query: q, searched_at: item.searched_at || '' } : null;
                }
                return null;
            })
            .filter(Boolean)
            .slice(0, MAX_SEARCH_HISTORY);
    } catch (e) {
        return [];
    }
}

function writeStoredSearchHistory(list, scope = getRecentlyPlayedUserScope()) {
    try {
        localStorage.setItem(
            getSearchHistoryStorageKey(scope),
            JSON.stringify((list || []).slice(0, MAX_SEARCH_HISTORY))
        );
    } catch (e) {}
}

function resetSearchHistoryCache() {
    searchHistoryCache = null;
    searchHistoryCacheScope = null;
    searchHistoryCloudLoadedScope = null;
}

function _getActiveSearchHistoryList() {
    const scope = getRecentlyPlayedUserScope();
    if (!searchHistoryCache || searchHistoryCacheScope !== scope) {
        searchHistoryCache = readStoredSearchHistory(scope);
        searchHistoryCacheScope = scope;
    }
    return searchHistoryCache;
}

async function loadSearchHistory(forceRefresh = false) {
    const scope = getRecentlyPlayedUserScope();
    const localList = _getActiveSearchHistoryList();

    const hasAuth = (typeof Auth !== 'undefined' && typeof Auth.hasSession === 'function')
        ? Auth.hasSession()
        : Boolean(AppState.isAuthenticated);
    if (!hasAuth || scope === 'guest') {
        return localList;
    }
    if (!forceRefresh && searchHistoryCloudLoadedScope === scope) {
        return localList;
    }

    try {
        const data = await API.get(`/api/search/history?limit=${MAX_SEARCH_HISTORY}`);
        if (getRecentlyPlayedUserScope() !== scope) {
            return _getActiveSearchHistoryList();
        }
        const cloudItems = Array.isArray(data?.history) ? data.history : [];
        const merged = [];
        const seen = new Set();
        [...cloudItems, ...localList].forEach(item => {
            const q = _normalizeSearchQueryText(item?.query || item);
            if (!q) return;
            const low = q.toLowerCase();
            if (seen.has(low)) return;
            seen.add(low);
            merged.push({ query: q, searched_at: item?.searched_at || '' });
        });
        searchHistoryCache = merged.slice(0, MAX_SEARCH_HISTORY);
        searchHistoryCacheScope = scope;
        searchHistoryCloudLoadedScope = scope;
        writeStoredSearchHistory(searchHistoryCache, scope);

        // If user is currently focused on the search input, refresh the visible dropdown seamlessly
        const searchInput = document.getElementById('search-input');
        if (searchInput && document.activeElement === searchInput && AppState.currentPage === 'search') {
            showSearchHistoryOrSuggestions(searchInput.value);
        }
        return searchHistoryCache;
    } catch (e) {
        return localList;
    }
}

function saveSearchHistory(query) {
    const clean = _normalizeSearchQueryText(query);
    if (!clean) return;

    const scope = getRecentlyPlayedUserScope();
    const current = _getActiveSearchHistoryList();
    const low = clean.toLowerCase();
    const updated = [
        { query: clean, searched_at: new Date().toISOString() },
        ...current.filter(item => item.query.toLowerCase() !== low),
    ].slice(0, MAX_SEARCH_HISTORY);

    searchHistoryCache = updated;
    searchHistoryCacheScope = scope;
    writeStoredSearchHistory(updated, scope);

    const hasAuth = (typeof Auth !== 'undefined' && typeof Auth.hasSession === 'function')
        ? Auth.hasSession()
        : Boolean(AppState.isAuthenticated);
    if (hasAuth && scope !== 'guest') {
        API.post('/api/search/history', { query: clean }).catch(() => {});
    }
}

function removeSearchHistoryItem(query) {
    const clean = _normalizeSearchQueryText(query);
    if (!clean) return;

    const scope = getRecentlyPlayedUserScope();
    const low = clean.toLowerCase();
    const updated = _getActiveSearchHistoryList().filter(item => item.query.toLowerCase() !== low);
    searchHistoryCache = updated;
    searchHistoryCacheScope = scope;
    writeStoredSearchHistory(updated, scope);

    const hasAuth = (typeof Auth !== 'undefined' && typeof Auth.hasSession === 'function')
        ? Auth.hasSession()
        : Boolean(AppState.isAuthenticated);
    if (hasAuth && scope !== 'guest') {
        API.delete(`/api/search/history?q=${encodeURIComponent(clean)}`).catch(() => {});
    }

    const searchInput = document.getElementById('search-input');
    showSearchHistoryOrSuggestions(searchInput ? searchInput.value : '');
}

function clearSearchHistory() {
    const scope = getRecentlyPlayedUserScope();
    searchHistoryCache = [];
    searchHistoryCacheScope = scope;
    writeStoredSearchHistory([], scope);

    const hasAuth = (typeof Auth !== 'undefined' && typeof Auth.hasSession === 'function')
        ? Auth.hasSession()
        : Boolean(AppState.isAuthenticated);
    if (hasAuth && scope !== 'guest') {
        API.delete('/api/search/history').catch(() => {});
    }

    const searchInput = document.getElementById('search-input');
    showSearchHistoryOrSuggestions(searchInput ? searchInput.value : '');
}

function getMatchingSearchHistory(query) {
    const list = _getActiveSearchHistoryList();
    const qLow = _normalizeSearchQueryText(query).toLowerCase();
    if (!qLow) {
        return list.slice(0, 8);
    }
    const prefixMatches = [];
    const containsMatches = [];
    for (const item of list) {
        const itemLow = item.query.toLowerCase();
        if (itemLow.startsWith(qLow)) {
            prefixMatches.push(item);
        } else if (itemLow.includes(qLow)) {
            containsMatches.push(item);
        }
    }
    return [...prefixMatches, ...containsMatches].slice(0, 6);
}

function searchForCategory(categoryName) {
    const input = document.getElementById('search-input');
    if (input) {
        input.value = categoryName;
        document.getElementById('search-clear')?.classList.remove('hidden');
        performSearch(categoryName);
    }
}

async function loadCategoryTracks(categoryId) {
    const cat = AppState.categories.find(c => c.id === categoryId);
    if (cat) {
        navigateTo('search');
        searchForCategory(cat.name);
    }
}

// ============================================
// Dual-Layer Recently Played (User-Scoped Local + Authoritative Cloud)
// ============================================

let homeRecentlyPlayedInFlight = null;
let homeRecentlyPlayedInFlightScope = null;
let homeRecentlyPlayedCache = null;
let homeRecentlyPlayedCacheScope = null;
let homeRecentlyPlayedCacheTime = 0;
let homeRecentlyPlayedRequestSeq = 0;
let lastCrossDeviceHistorySyncTime = 0;

function getRecentlyPlayedUserScope() {
    if (typeof AppState !== 'undefined' && AppState.isAuthenticated && AppState.user && AppState.user.id) {
        return String(AppState.user.id);
    }
    try {
        if (typeof localStorage !== 'undefined' && (localStorage.getItem('wave_access_token') || localStorage.getItem('wave_session_active') === '1')) {
            const rawUser = localStorage.getItem('wave_user');
            if (rawUser) {
                const parsed = JSON.parse(rawUser);
                if (parsed && parsed.id) {
                    return String(parsed.id);
                }
            }
        }
    } catch (e) {}
    return 'guest';
}

function getRecentlyPlayedStorageKey(scope = getRecentlyPlayedUserScope()) {
    return scope === 'guest' ? 'wave_recently_played_guest' : `wave_recently_played_${scope}`;
}

function readStoredRecentlyPlayed(scope = getRecentlyPlayedUserScope()) {
    try {
        const raw = localStorage.getItem(getRecentlyPlayedStorageKey(scope));
        if (!raw) return [];
        const parsed = JSON.parse(raw);
        return Array.isArray(parsed) ? parsed : [];
    } catch (e) {
        return [];
    }
}

function writeStoredRecentlyPlayed(list, scope = getRecentlyPlayedUserScope()) {
    try {
        localStorage.setItem(getRecentlyPlayedStorageKey(scope), JSON.stringify((list || []).slice(0, 30)));
    } catch (e) {}
}

function resetRecentlyPlayedCache() {
    homeRecentlyPlayedCache = null;
    homeRecentlyPlayedCacheScope = null;
    homeRecentlyPlayedCacheTime = 0;
    homeRecentlyPlayedInFlight = null;
    homeRecentlyPlayedInFlightScope = null;
    homeRecentlyPlayedRequestSeq += 1;
    if (typeof AppState !== 'undefined') {
        AppState.recentlyPlayed = [];
    }
}

function renderHomeRecentlyPlayedList(tracks, container) {
    if (!container) return;
    const visible = (tracks || []).slice(0, 15);
    if (visible.length > 0) {
        renderTrackCards(visible, 'recent-scroll');
    } else {
        container.innerHTML = `
            <div class="empty-state-card">
                <i data-lucide="music"></i>
                <p>Play a song to see it here</p>
            </div>
        `;
        safeCreateIcons({ nodes: [container] });
    }
}

function addRecentlyPlayedOptimistic(track) {
    if (!track || !track.video_id) return;
    const scope = getRecentlyPlayedUserScope();
    const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : null;
    const cleanArt = getProfessionalTrackArtwork(track);
    const trackObj = {
        video_id: track.video_id,
        title: (meta?.title) || track.track_name || track.title || '',
        track_name: (meta?.title) || track.track_name || track.title || '',
        artist: (meta?.artist) || (/^unknown(\s+artist)?$/i.test(String(track.artist || '').trim()) ? '' : (track.artist || '')),
        thumbnail: cleanArt,
        album_art: cleanArt,
        duration: parseInt(track.duration, 10) || 0,
        movie: (meta?.movie) || track.movie || '',
        language: (meta?.language) || track.language || '',
        subtitle: (meta?.subtitle) || track.subtitle || '',
        played_at: new Date().toISOString(),
        _optimistic: true,
    };

    const existing = (homeRecentlyPlayedCache && homeRecentlyPlayedCacheScope === scope)
        ? homeRecentlyPlayedCache
        : readStoredRecentlyPlayed(scope);

    const updated = [trackObj, ...existing.filter(t => t && t.video_id !== track.video_id)].slice(0, 30);
    homeRecentlyPlayedCache = updated;
    homeRecentlyPlayedCacheScope = scope;
    homeRecentlyPlayedCacheTime = Date.now();
    if (typeof AppState !== 'undefined') {
        AppState.recentlyPlayed = updated.slice(0, 15);
    }

    writeStoredRecentlyPlayed(updated, scope);

    const container = document.getElementById('recent-scroll');
    if (container) {
        renderHomeRecentlyPlayedList(updated, container);
    }
    if (typeof HeroScenes !== 'undefined' && typeof HeroScenes.applySceneToUI === 'function') {
        HeroScenes.applySceneToUI(undefined, { allowSceneSwap: true });
    }
    if (typeof scheduleFeaturedArtistsRefresh === 'function') {
        scheduleFeaturedArtistsRefresh(false);
    }
}

async function loadHomeRecentlyPlayed(forceRefresh = false) {
    const container = document.getElementById('recent-scroll');
    const scope = getRecentlyPlayedUserScope();
    const isAuthed = scope !== 'guest' && (
        (typeof Auth !== 'undefined' && typeof Auth.hasSession === 'function')
            ? Auth.hasSession()
            : Boolean(AppState.isAuthenticated && localStorage.getItem('wave_access_token'))
    );

    const now = Date.now();
    // Use in-memory cache if fresh within 15 seconds for the exact same user scope
    if (
        !forceRefresh &&
        homeRecentlyPlayedCache &&
        homeRecentlyPlayedCacheScope === scope &&
        (now - homeRecentlyPlayedCacheTime < 15000)
    ) {
        if (container) renderHomeRecentlyPlayedList(homeRecentlyPlayedCache, container);
        return homeRecentlyPlayedCache;
    }

    // Deduplicate simultaneous in-flight calls for the same user scope
    if (!forceRefresh && homeRecentlyPlayedInFlight && homeRecentlyPlayedInFlightScope === scope) {
        return homeRecentlyPlayedInFlight;
    }

    const requestSeq = ++homeRecentlyPlayedRequestSeq;
    homeRecentlyPlayedInFlightScope = scope;

    const currentPromise = (async () => {
        let tracks = readStoredRecentlyPlayed(scope);

        // Render immediately from user-scoped local cache for zero-delay UI
        if (container && tracks.length > 0 && (homeRecentlyPlayedCacheScope === scope || homeRecentlyPlayedCache === null)) {
            renderHomeRecentlyPlayedList(tracks, container);
        }

        // If authenticated, fetch authoritative listening history from MongoDB Atlas
        if (isAuthed) {
            try {
                if (typeof Auth !== 'undefined' && Auth._initRefreshPromise) {
                    await Auth._initRefreshPromise.catch(() => {});
                }
                if (requestSeq !== homeRecentlyPlayedRequestSeq || getRecentlyPlayedUserScope() !== scope) {
                    return;
                }
                lastCrossDeviceHistorySyncTime = Date.now();
                const data = await API.get('/api/history?limit=15', { cache: 'no-store' });
                if (requestSeq !== homeRecentlyPlayedRequestSeq || getRecentlyPlayedUserScope() !== scope) {
                    return;
                }
                if (data && Array.isArray(data.history)) {
                    const serverTracks = data.history.map(h => {
                        const cleanArt = getProfessionalTrackArtwork(h);
                        return {
                            video_id: h.video_id,
                            title: h.title,
                            track_name: h.title,
                            artist: h.artist,
                            thumbnail: cleanArt,
                            album_art: cleanArt,
                            duration: h.duration || 0,
                            movie: h.movie || '',
                            language: h.language || '',
                            subtitle: h.subtitle || '',
                            played_at: h.played_at || '',
                        };
                    });
                    // Preserve any brand-new optimistic local plays (< 5 min old) not yet visible in the server response
                    const serverIds = new Set(serverTracks.map(t => t.video_id));
                    const cutoffMs = Date.now() - 5 * 60 * 1000;
                    const pendingOptimistic = (Array.isArray(tracks) ? tracks : []).filter(t => {
                        if (!t || !t.video_id || serverIds.has(t.video_id) || !t._optimistic) return false;
                        const ts = Date.parse(t.played_at || '');
                        return Number.isFinite(ts) && ts >= cutoffMs;
                    });
                    tracks = [...pendingOptimistic, ...serverTracks].slice(0, 30);
                    writeStoredRecentlyPlayed(tracks, scope);
                }
            } catch (e) {
                // Keep user-scoped local cache on transient network error
            }
        }

        if (requestSeq !== homeRecentlyPlayedRequestSeq || getRecentlyPlayedUserScope() !== scope) {
            return;
        }

        homeRecentlyPlayedCache = tracks;
        homeRecentlyPlayedCacheScope = scope;
        homeRecentlyPlayedCacheTime = Date.now();
        if (typeof AppState !== 'undefined') {
            AppState.recentlyPlayed = tracks.slice(0, 15);
        }

        if (container) {
            renderHomeRecentlyPlayedList(tracks, container);
        }
        if (typeof HeroScenes !== 'undefined' && typeof HeroScenes.applySceneToUI === 'function') {
            HeroScenes.applySceneToUI();
        }
        return tracks;
    })().finally(() => {
        if (homeRecentlyPlayedInFlight === currentPromise) {
            homeRecentlyPlayedInFlight = null;
            homeRecentlyPlayedInFlightScope = null;
        }
    });

    homeRecentlyPlayedInFlight = currentPromise;
    return currentPromise;
}

function syncRecentlyPlayedAcrossDevices() {
    const hasSession = typeof Auth !== 'undefined' && typeof Auth.hasSession === 'function'
        ? Auth.hasSession()
        : Boolean(AppState.isAuthenticated && localStorage.getItem('wave_access_token'));
    if (!hasSession) return;

    const now = Date.now();
    if (now - lastCrossDeviceHistorySyncTime < 3000) return;
    lastCrossDeviceHistorySyncTime = now;

    loadHomeRecentlyPlayed(true);
    if (
        AppState.currentPage === 'library' &&
        typeof Library !== 'undefined' &&
        Library.currentTab === 'history'
    ) {
        const libContainer = document.getElementById('library-content');
        if (libContainer) {
            Library.renderHistoryTab(libContainer);
        }
    }
}


// ============================================
// Search Functionality
// ============================================

let searchDebounceTimer = null;
let currentSearchAbortController = null;
let currentSearchPromise = null;
let activeSearchQuery = null;

async function performSearch(query, updateHash = true) {
    if (!query || query.trim().length === 0) return;

    const trimmed = query.trim();

    // 1. In-flight deduplication: return existing promise if identical query is already pending
    if (AppState.isSearching && activeSearchQuery === trimmed && currentSearchPromise) {
        return currentSearchPromise;
    }

    // 2. Abort any previous conflicting in-flight search request
    if (currentSearchAbortController) {
        currentSearchAbortController.abort();
        currentSearchAbortController = null;
    }

    // 3. Cancel pending suggestion timers and abort any in-flight suggestion requests
    clearTimeout(searchDebounceTimer);
    if (typeof currentSuggestionAbortController !== 'undefined' && currentSuggestionAbortController) {
        currentSuggestionAbortController.abort();
        currentSuggestionAbortController = null;
    }

    currentSearchAbortController = new AbortController();
    const signal = currentSearchAbortController.signal;

    AppState.isSearching = true;
    activeSearchQuery = trimmed;
    AppState.lastSearchQuery = trimmed;
    AppState.activeSearchFilter = 'all';

    const resultsContainer = document.getElementById('search-results');
    const loadingEl = document.getElementById('search-loading');
    const suggestionsEl = document.getElementById('search-suggestions');
    const filterTabsEl = document.getElementById('search-filter-tabs');

    suggestionsEl?.classList.add('hidden');
    filterTabsEl?.classList.add('hidden');
    loadingEl?.classList.remove('hidden');
    resultsContainer.innerHTML = '';

    if (updateHash) {
        saveSearchHistory(trimmed);
    }

    // Reset filter to 'all'
    document.querySelectorAll('.search-filter-btn').forEach(b => b.classList.remove('active'));
    document.querySelector('.search-filter-btn[data-filter="all"]')?.classList.add('active');

    try {
        sessionStorage.setItem('wave_last_search_query', trimmed);
        sessionStorage.setItem('wave_active_page', 'search');
    } catch (e) {}

    // 4. Update URL without triggering a redundant 'hashchange' -> 'restorePageState' cycle
    if (updateHash) {
        isNavigatingProgrammatically = true;
        const targetHash = '#search?q=' + encodeURIComponent(trimmed);
        if (window.location.hash !== targetHash) {
            try {
                history.replaceState(null, '', targetHash);
            } catch (e) {
                window.location.hash = targetHash;
            }
        }
        setTimeout(() => {
            isNavigatingProgrammatically = false;
        }, 200);
    }

    currentSearchPromise = (async () => {
        try {
            const data = await API.get(`/api/search?q=${encodeURIComponent(trimmed)}&limit=30`, { signal });

            loadingEl?.classList.add('hidden');

            if (data && data.results && data.results.length > 0) {
                AppState.searchResults = data.results;
                try {
                    sessionStorage.setItem('wave_last_search_results', JSON.stringify(data.results));
                } catch (e) {}
                filterTabsEl?.classList.remove('hidden');
                renderSearchResults(data.results, 'all');
            } else {
                AppState.searchResults = [];
                resultsContainer.innerHTML = `
                    <div class="empty-state">
                        <i data-lucide="search-x"></i>
                        <p>No direct match for "${escapeHtml(trimmed)}"</p>
                    </div>
                `;
                safeCreateIcons({ nodes: [resultsContainer] });
            }

            // Non-blocking hybrid search across connected Lossless Servers (Navidrome/Jellyfin/Plex) & Apple MusicKit
            if (typeof Providers !== 'undefined' && typeof Providers.searchHybrid === 'function') {
                Providers.searchHybrid(trimmed, 10).then((hybridTracks) => {
                    if (!hybridTracks || !hybridTracks.length) return;
                    if (activeSearchQuery !== trimmed) return;
                    const merged = [...hybridTracks, ...(AppState.searchResults || [])];
                    AppState.searchResults = merged;
                    filterTabsEl?.classList.remove('hidden');
                    renderSearchResults(merged, AppState.activeSearchFilter || 'all');
                }).catch(() => {});
            }
        } catch (error) {
            if (error.name === 'AbortError') {
                return; // User cancelled or superseded this search
            }
            loadingEl?.classList.add('hidden');
            resultsContainer.innerHTML = `
                <div class="empty-state">
                    <i data-lucide="wifi-off"></i>
                    <p>Search failed. Please verify the Python server is running.</p>
                </div>
            `;
            safeCreateIcons({ nodes: [resultsContainer] });
        } finally {
            AppState.isSearching = false;
            currentSearchPromise = null;
            if (activeSearchQuery === trimmed) {
                activeSearchQuery = null;
            }
        }
    })();

    return currentSearchPromise;
}
// Classify a track on frontend (fallback if backend didn't classify)
function classifyTrack(track) {
    if (!track) return 'song';
    const dur = parseInt(track.duration, 10) || 0;
    if (track.track_type && ['song', 'bgm', 'playlist'].includes(track.track_type)) {
        if (track.track_type === 'playlist') return 'playlist';
        // Enforce max single song duration (360 seconds / 6 minutes)
        if (dur > 360) return 'playlist';
        return track.track_type;
    }
    // Fallback classification
    const title = (track.title || track.track_name || '').toLowerCase();
    const playlistKw = [
        'jukebox', 'playlist', 'top 10', 'top 20', 'top 30', 'best of', 'collection',
        'hits', 'mashup', 'medley', 'nonstop', 'non stop', 'superhits', 'super hits',
        'full album', 'back to back', 'vol ', 'vol.', 'evergreen', 'all songs',
        'part 1', 'part 2', 'part-1', 'part-2', 'compilation', 'full movie', 'movie scenes'
    ];
    const bgmKw = ['bgm', 'background music', 'instrumental', 'theme music', 'ost', 'ringtone'];
    if (dur > 360 || playlistKw.some(k => title.includes(k))) return 'playlist';
    if (bgmKw.some(k => title.includes(k))) return 'bgm';
    return 'song';
}

// ============================================
// Movie Name & Language Metadata Parser (Frontend Dual-Layer)
// ============================================

function cleanSpotifyTitle(rawTitle) {
    if (!rawTitle) return 'Song';
    let t = String(rawTitle).trim();
    t = t.replace(/\(from\s+["'“‘](.*?)["'”’]\)/gi, '');
    t = t.replace(/\[from\s+["'“‘](.*?)["'”’]\]/gi, '');
    t = t.replace(/\((?:official|video|lyric|lyrical|audio|full|4k|hd|remastered|remix|acoustic|live|version|visualizer|teaser|trailer|telugu|tamil|hindi|english|punjabi|kannada|malayalam).*?\)/gi, '');
    t = t.replace(/\[(?:official|video|lyric|lyrical|audio|full|4k|hd|remastered|remix|acoustic|live|version|visualizer|teaser|trailer|telugu|tamil|hindi|english|punjabi|kannada|malayalam).*?\]/gi, '');
    for (const sep of ['||', '|', '•', '~', '//']) {
        if (t.includes(sep)) {
            const parts = t.split(sep).map(p => p.trim()).filter(Boolean);
            if (parts.length > 0) t = parts[0];
            break;
        }
    }
    if (t.includes(' - ')) {
        const subparts = t.split(' - ').map(p => p.trim()).filter(Boolean);
        if (subparts.length >= 2) t = subparts[0];
    }
    const noise = [
        /\bfull\s*video\s*song\b/gi, /\bvideo\s*song\b/gi, /\blyrical\s*video\b/gi,
        /\blyric\s*video\b/gi, /\bofficial\s*video\b/gi, /\bofficial\s*song\b/gi,
        /\bofficial\s*audio\b/gi, /\bfull\s*song\b/gi, /\bfull\s*video\b/gi,
        /\bmusic\s*video\b/gi, /4k\s*ultra\s*hd/gi, /\b4k\b/gi, /\b8k\b/gi, /\bhd\b/gi,
        /\bwith\s*lyrics\b/gi, /\blyrics\b/gi
    ];
    noise.forEach(p => t = t.replace(p, ''));
    t = t.replace(/^[\s|\-:]+|[\s|\-:]+$/g, '');
    t = t.replace(/\s{2,}/g, ' ');
    return t.trim() || rawTitle;
}

function getTrackMetadata(track) {
    const cleanUnknown = (v) => {
        const s = String(v || '').trim();
        return /^unknown(\s+artist)?$/i.test(s) ? '' : s;
    };
    const rawTitle = track.track_name || track.title || '';
    const cleanName = cleanSpotifyTitle(rawTitle);

    const rawTrackArtist = cleanUnknown(track.artist || track.channel || track.uploader);
    let fallbackMovie = '';
    let fallbackLang = '';
    let fallbackArtist = rawTrackArtist;
    if (!fallbackArtist && track.subtitle) {
        const cleanSub = cleanUnknown(track.subtitle);
        if (cleanSub.includes(' • ')) {
            const subParts = cleanSub.split(' • ').map(s => cleanUnknown(s)).filter(Boolean);
            fallbackMovie = subParts[0] || '';
            fallbackLang = subParts[1] || '';
        } else {
            fallbackArtist = cleanSub;
        }
    }

    if (track.movie && track.language) {
        const cleanMovie = cleanUnknown(track.movie);
        const sameAsTitle = cleanMovie.toLowerCase() === cleanName.toLowerCase();
        const effectiveMovie = (sameAsTitle && fallbackArtist) ? '' : cleanMovie;
        const subParts = [effectiveMovie || fallbackArtist, track.language].filter(Boolean);
        return {
            title: cleanName,
            movie: effectiveMovie,
            language: track.language,
            artist: fallbackArtist,
            subtitle: subParts.join(' • '),
        };
    }

    const uploader = fallbackArtist;
    const trackId = track.video_id || track.id || '';
    const isFromActiveSearch = Boolean(
        track &&
        !track.isAutoPlaySuggested &&
        !track.played_at &&
        trackId &&
        Array.isArray(AppState.searchResults) &&
        AppState.searchResults.some(r => r && (r.video_id === trackId || r.id === trackId))
    );
    const query = isFromActiveSearch ? (AppState.lastSearchQuery || '') : '';

    // Detect language
    const combined = `${rawTitle} ${uploader} ${query}`.toLowerCase();
    const ownCombined = `${rawTitle} ${uploader}`.toLowerCase();
    const langMap = {
        telugu: 'Telugu', tamil: 'Tamil', hindi: 'Hindi',
        malayalam: 'Malayalam', kannada: 'Kannada', punjabi: 'Punjabi',
        english: 'English', bengali: 'Bengali', bangla: 'Bengali',
        marathi: 'Marathi', gujarati: 'Gujarati', bhojpuri: 'Bhojpuri',
        korean: 'Korean', spanish: 'Spanish', japanese: 'Japanese'
    };
    let language = track.language || fallbackLang || '';
    if (!language) {
        for (const [k, v] of Object.entries(langMap)) {
            if (new RegExp(`\\b${k}\\b`, 'i').test(combined)) {
                language = v;
                break;
            }
        }
        if (!language) {
            const uplLower = uploader.toLowerCase();
            if (/think music telugu|aditya music|mango music|lahari|saregama telugu|zee music telugu|madhura|t-series telugu|devi sri prasad|thaman s|bheems ceciroleo|ram miriyala|rahul sipligunj|anurag kulkarni|kasarla shyam|ramajogayya sastry|anantha sriram/i.test(ownCombined)) {
                language = 'Telugu';
            } else if (/think music india|think music tamil|sun pictures|divo|u1 records|sony music south|saregama tamil|behindwoods|sony music tamil|zee music tamil|tips tamil|yugabharathi|madhan karky|sai abhyankkar/i.test(ownCombined)) {
                language = 'Tamil';
            } else if (/t-series|zee music|yrf|sony music india|tips official|eros now|saregama music|pritam|mithoon|sachin-jigar|vishal-shekhar|tanishk bagchi|jubin nautiyal|darshan raval|atif aslam|aditya rikhari|vishal mishra|anuv jain/i.test(ownCombined)) {
                language = 'Hindi';
            } else if (/muzik247|123musix|goodwill|saregama malayalam|sushin shyam|dabzee/i.test(ownCombined)) {
                language = 'Malayalam';
            } else if (/anand audio|jhankar|a2 music/i.test(uplLower)) {
                language = 'Kannada';
            } else if (/speed records|apna punjab|geet mp3|diljit dosanjh|ap dhillon|karan aujla|guru randhawa/i.test(ownCombined)) {
                language = 'Punjabi';
            } else if (/\b(?:ed sheeran|taylor swift|charlie puth|dua lipa|the weeknd|bruno mars|justin bieber|billie eilish|shawn mendes|maroon 5|coldplay|imagine dragons|post malone|adele|drake|eminem|rihanna|katy perry|selena gomez|one direction|camila cabello|alan walker|avicii|david guetta|marshmello|ariana grande|harry styles|olivia rodrigo|sabrina carpenter|sam smith|lewis capaldi|onerepublic|the chainsmokers|miley cyrus|khalid|doja cat|vevo|atlantic records|republic records|columbia records|warner records)\b/i.test(ownCombined)) {
                language = 'English';
            }
        }
    }

    // Clean noise tags
    const cleanPart = (text) => {
        let s = text || '';
        const noise = [
            /\(Official\s*(Music\s*)?Video\)/gi, /\[Official\s*(Music\s*)?Video\]/gi,
            /\(Official\s*Audio\)/gi, /\[Official\s*Audio\]/gi,
            /\(Official\s*Song\)/gi, /\[Official\s*Song\]/gi,
            /\(Official\s*Lyric\s*Video\)/gi, /\[Official\s*Lyric\s*Video\]/gi,
            /\(Official\)/gi, /\[Official\]/gi,
            /\(Lyric\s*Video\)/gi, /\[Lyric\s*Video\]/gi,
            /\(Lyrical\s*Video\)/gi, /\[Lyrical\s*Video\]/gi,
            /\bLyrical\s*Video\b/gi, /\bLyric\s*Video\b/gi,
            /\(Audio\)/gi, /\[Audio\]/gi, /\(Visualizer\)/gi, /\[Visualizer\]/gi,
            /\(Video\)/gi, /\[Video\]/gi,
            /4K\s*Ultra\s*HD\s*Video\s*Song/gi, /4K\s*Video\s*Song/gi,
            /4K\s*Full\s*Video/gi, /4K\s*Video/gi, /4K\s*Song/gi, /\b4K\b/gi, /\b8K\b/gi,
            /Full\s*HD\s*Video\s*Song/gi, /Full\s*HD\s*Video/gi,
            /\bFull\s*Video\s*Song\b/gi, /\bVideo\s*Song\b/gi,
            /\bFull\s*Song\b/gi, /\bFull\s*Video\b/gi,
            /\bHD\s*Video\b/gi, /\bHD\s*Song\b/gi, /\bHD\b/gi,
            /Official\s*Video/gi, /Official\s*Song/gi, /Music\s*Video/gi,
            /Promotional\s*Video/gi, /Promo\s*Video/gi, /Promo\s*Song/gi,
            /\(Unplugged\)/gi, /\[Unplugged\]/gi, /\bUnplugged\s*Version\b/gi, /\bUnplugged\b/gi,
            /\(Remastered\)/gi, /\[Remastered\]/gi, /\bRemastered\b/gi,
            /\(Movie\s*Version\)/gi, /\[Movie\s*Version\]/gi, /\bMovie\s*Version\b/gi,
            /\(Film\s*Version\)/gi, /\[Film\s*Version\]/gi, /\bFilm\s*Version\b/gi,
            /\(8D\s*Audio\)/gi, /\[8D\s*Audio\]/gi, /\b8D\s*Audio\b/gi,
            /\(Bass\s*Boosted\)/gi, /\[Bass\s*Boosted\]/gi, /\bBass\s*Boosted\b/gi,
            /\(Slowed\s*\+?\s*Reverb\)/gi, /\[Slowed\s*\+?\s*Reverb\]/gi, /\bSlowed\s*\+?\s*Reverb\b/gi,
            /\(Slowed\)/gi, /\[Slowed\]/gi, /\(Reverb\)/gi, /\[Reverb\]/gi,
            /\(Live\)/gi, /\[Live\]/gi, /\bLive\s*Version\b/gi,
            /\(Acoustic\)/gi, /\[Acoustic\]/gi, /\bAcoustic\s*Version\b/gi,
            /\(Cover\)/gi, /\[Cover\]/gi, /\bCover\s*Version\b/gi,
            /\(Lyrics\)/gi, /\[Lyrics\]/gi, /\(With\s*Lyrics\)/gi, /\[With\s*Lyrics\]/gi,
            /\(Full\)/gi, /\[Full\]/gi, /\(Audio\s*Jukebox\)/gi, /\[Audio\s*Jukebox\]/gi,
        ];
        noise.forEach(p => s = s.replace(p, ''));
        s = s.replace(/\(.*?Official.*?\)/gi, '');
        s = s.replace(/\[.*?Official.*?\]/gi, '');
        s = s.replace(/^[\s|\-:]+|[\s|\-:]+$/g, '');
        s = s.replace(/\s{2,}/g, ' ');
        return s.trim();
    };

    // Check for From "Movie"
    const fromMatch = rawTitle.match(/(?:\(|\[)?(?:From|from)\s*["']([^"']+)["'](?:\)|\])?/i);
    let movie = cleanUnknown(track.movie) || fallbackMovie || (fromMatch ? fromMatch[1].trim() : '');

    let cleanedFull = rawTitle;
    if (fromMatch) {
        cleanedFull = rawTitle.replace(fromMatch[0], '');
    }

    let parts = [];
    const delims = ['||', '|', ' - ', ' – ', ' — '];
    for (const d of delims) {
        if (cleanedFull.includes(d)) {
            parts = cleanedFull.split(d).map(p => cleanPart(p)).filter(Boolean);
            break;
        }
    }
    if (parts.length === 0) {
        parts = [cleanPart(cleanedFull)].filter(Boolean);
    }

    let title = parts[0] || track.track_name || rawTitle;
    title = title.replace(/\((?:Telugu|Tamil|Hindi|Malayalam|Kannada|Punjabi|English)\)/gi, '').trim();
    title = title.replace(/\[(?:Telugu|Tamil|Hindi|Malayalam|Kannada|Punjabi|English)\]/gi, '').trim();

    let artist = uploader;
    let isArtistTrack = false;

    if (cleanedFull.includes(' - ') && !fromMatch && parts.length >= 2) {
        if (uploader.toLowerCase().includes(parts[0].toLowerCase()) || parts[0].toLowerCase().includes(uploader.toLowerCase())) {
            artist = parts[0];
            title = parts[1];
            isArtistTrack = true;
        }
    }

    if (!movie && !isArtistTrack && parts.length > 1) {
        let candidate = parts[1].replace(/\b(?:Telugu|Tamil|Hindi|Malayalam|Kannada|Punjabi|English)\b/gi, '').trim();
        candidate = candidate.replace(/^[\s|\-:]+|[\s|\-:]+$/g, '').trim();
        if (candidate && !/t-series|music|channel|records|video|subscribe|audio/i.test(candidate)) {
            movie = candidate;
            if (parts.length > 2 && !/t-series|channel|video|subscribe/i.test(parts[2])) {
                artist = parts[2];
            }
        }
    }

    // Only infer movie from query if artist is unknown/generic and query isn't just repeating the track title
    const cleanCandidateTitle = cleanSpotifyTitle(title || rawTitle);
    if (!movie && !isArtistTrack && query) {
        const hasRealArtist = artist && !/^(unknown|unknown artist|wave music)$/i.test(artist.trim());
        const qWords = query.split(/\s+/).filter(w => !/songs|song|video|audio|telugu|tamil|hindi|malayalam|kannada|punjabi|english|mp3|all|best|hits/i.test(w));
        const qClean = qWords.map(w => w.charAt(0).toUpperCase() + w.slice(1)).join(' ');
        if (!hasRealArtist && qClean && qClean.toLowerCase() !== cleanCandidateTitle.toLowerCase()) {
            movie = qClean;
        }
    }
    if (movie && movie.toLowerCase() === cleanCandidateTitle.toLowerCase() && artist && !/^(unknown|unknown artist|wave music)$/i.test(artist.trim())) {
        movie = '';
    }

    artist = cleanUnknown(artist.replace(/ - Topic$/i, '').replace(/VEVO/gi, '').trim());

    let subtitle = '';
    if (movie) {
        subtitle = language ? `${movie} • ${language}` : movie;
    } else if (artist) {
        subtitle = language ? `${artist} • ${language}` : artist;
    } else if (language) {
        subtitle = language;
    }

    return {
        title: cleanSpotifyTitle(title || rawTitle),
        movie: movie,
        language: language,
        artist: artist,
        subtitle: subtitle,
    };
}

function isYouTubeThumbnailUrl(url) {
    if (!url || typeof url !== 'string') return false;
    return /(?:^https?:)?\/\/(?:[^/]*\.)?(?:ytimg\.com|img\.youtube\.com|youtube\.com\/vi\/|youtu\.be)\b/i.test(url.trim());
}

function getProfessionalTrackArtwork(track) {
    if (!track) return '';
    if (track.isLocal) {
        return track.artworkUrl || track.thumbnail || track.album_art || '';
    }
    const raw = String(track.thumbnail || track.album_art || '').trim();
    if (raw && !isYouTubeThumbnailUrl(raw)) {
        return raw;
    }
    const trackId = String(track.video_id || track.id || '').trim();
    if (typeof Player !== 'undefined' && Player._lockedArtworkByTrack instanceof Map && trackId && Player._lockedArtworkByTrack.has(trackId)) {
        const locked = Player._lockedArtworkByTrack.get(trackId);
        if (locked && !isYouTubeThumbnailUrl(locked)) return locked;
    }
    if (typeof Player !== 'undefined' && Player._artworkCache instanceof Map && trackId && Player._artworkCache.has(trackId)) {
        const cached = Player._artworkCache.get(trackId);
        if (cached && !isYouTubeThumbnailUrl(cached)) return cached;
    }
    const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : null;
    const cleanTitle = (meta?.title || track.track_name || track.title || '').trim();
    if (!cleanTitle || /^(?:playing\.{0,3}|liked\s+(?:song|audio)|unknown(?:\s+(?:song|track))?|song)$/i.test(cleanTitle)) {
        return '';
    }
    const rawArtist = /^unknown(\s+artist)?$/i.test(String(track.artist || '').trim()) ? '' : (track.artist || '');
    const artist = (meta?.artist || rawArtist).trim();
    const movie = (meta?.movie || track.movie || '').trim();
    const subtitle = (meta?.subtitle || track.subtitle || '').trim();
    const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
    const qs = [
        ['title', cleanTitle],
        ['artist', artist],
        ['movie', movie],
        ['subtitle', subtitle],
        ['video_id', /^[a-zA-Z0-9_-]{11}$/.test(trackId) ? trackId : ''],
    ]
        .filter(([, v]) => Boolean(v))
        .map(([k, v]) => `${k}=${encodeURIComponent(v)}`)
        .join('&');
    return `${apiBase}/api/search/artwork/image?${qs}`;
}
window.isYouTubeThumbnailUrl = isYouTubeThumbnailUrl;
window.getProfessionalTrackArtwork = getProfessionalTrackArtwork;

// Render a single song row
function renderSongRow(track, globalIndex) {
    const meta = getTrackMetadata(track);
    const name = escapeHtml(meta.title);
    const movie = escapeHtml(meta.movie);
    const language = escapeHtml(meta.language);
    const artist = escapeHtml(meta.artist);
    const qualityTag = track.quality_label ? escapeHtml(track.quality_label) : '';

    const subtitleHtml = meta.movie ? `
        <span class="track-movie">${movie}</span>
        ${language ? `<span class="track-lang-dot">•</span><span class="track-lang-text">${language}</span>` : ''}
        ${qualityTag ? `<span class="track-lang-dot">•</span><span class="track-lang-text">${qualityTag}</span>` : ''}
    ` : (meta.language ? `
        <span class="track-movie">${artist}</span>
        <span class="track-lang-dot">•</span><span class="track-lang-text">${language}</span>
        ${qualityTag ? `<span class="track-lang-dot">•</span><span class="track-lang-text">${qualityTag}</span>` : ''}
    ` : `
        <span class="track-movie">${artist}</span>
        ${qualityTag ? `<span class="track-lang-dot">•</span><span class="track-lang-text">${qualityTag}</span>` : ''}
    `);

    const safeVid = escapeHtml(track.video_id || '');
    const safeThumb = escapeHtml(getProfessionalTrackArtwork(track));
    return `
        <div class="track-row" role="button" tabindex="0" data-video-id="${safeVid}" data-search-index="${globalIndex}" onclick="playTrackFromResults(${globalIndex})" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();playTrackFromResults(${globalIndex});}">
            <div class="track-row-art${safeThumb ? '' : ' no-art'}">
                <img src="${safeThumb}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.style.display='none';this.parentElement?.classList.add('no-art');">
            </div>
            <div class="track-row-info">
                <div class="track-row-title">${name}</div>
                <div class="track-row-artist">${subtitleHtml}</div>
            </div>
            <div class="track-row-duration">${formatDuration(track.duration)}</div>
            <div class="track-row-actions">
                <button class="btn-icon" onclick="event.stopPropagation(); downloadSongByIndex(${globalIndex})" title="Download">
                    <i data-lucide="download"></i>
                </button>
                <button class="btn-icon" onclick="event.stopPropagation(); addToQueue(${globalIndex})" title="Add to queue">
                    <i data-lucide="list-plus"></i>
                </button>
                <button class="btn-icon" onclick="event.stopPropagation(); openAddToPlaylistByIndex(${globalIndex})" title="Add to playlist">
                    <i data-lucide="plus"></i>
                </button>
            </div>
        </div>
    `;
}

// Render a playlist card
function renderPlaylistCard(track, globalIndex) {
    const meta = getTrackMetadata(track);
    const name = escapeHtml(meta.title);
    const movie = escapeHtml(meta.movie);
    const language = escapeHtml(meta.language);
    const artist = escapeHtml(meta.artist);
    const dur = formatDuration(track.duration);

    const subtitleHtml = meta.movie ? `
        <span class="track-movie">${movie}</span>
        ${language ? `<span class="track-lang-dot">•</span><span class="track-lang-text">${language}</span>` : ''}
    ` : `<span>${artist}</span>`;

    return `
        <div class="playlist-result-card">
            <div class="playlist-result-thumb">
                <img src="${escapeHtml(getProfessionalTrackArtwork(track))}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.style.display='none';this.parentElement?.classList.add('no-art');">
                <div class="playlist-result-overlay">
                    <span class="playlist-badge"><i data-lucide="list-music"></i> ${dur}</span>
                </div>
            </div>
            <div class="playlist-result-info">
                <div class="playlist-result-title">${name}</div>
                <div class="playlist-result-artist">${subtitleHtml}</div>
            </div>
            <div class="playlist-result-actions">
                <button class="btn-primary-sm" onclick="playTrackFromResults(${globalIndex})" title="Play">
                    <i data-lucide="play"></i> Play
                </button>
            </div>
        </div>
    `;
}

// Render a section label
function renderSectionLabel(icon, label, count) {
    return `<div class="search-section-label"><i data-lucide="${icon}"></i><span>${label}</span><span class="section-count">${count}</span></div>`;
}

// ============================================
// Album Grouping Logic (Separate by Movie + Language)
// ============================================

function _stripAlbumNoise(name) {
    if (!name) return '';
    let s = String(name).trim();
    s = s.replace(/\((?:original\s+(?:motion\s+picture\s+)?(?:soundtrack|score)|background\s+score|ost|deluxe(?:\s+edition)?|telugu|tamil|hindi|malayalam|kannada|punjabi|english)\)/gi, '');
    s = s.replace(/\[(?:original\s+(?:motion\s+picture\s+)?(?:soundtrack|score)|background\s+score|ost|deluxe(?:\s+edition)?|telugu|tamil|hindi|malayalam|kannada|punjabi|english)\]/gi, '');
    s = s.replace(/\boriginal\s+(?:motion\s+picture\s+)?(?:soundtrack|score)\b/gi, '');
    s = s.replace(/\s*-\s*(?:telugu|tamil|hindi|malayalam|kannada|punjabi|english)\b/gi, '');
    s = s.replace(/\b(?:ost|soundtrack)\b/gi, '');
    s = s.replace(/^[\s|\-:]+|[\s|\-:]+$/g, '').replace(/\s{2,}/g, ' ').trim();
    return s;
}

function _normalizeAlbumText(name) {
    return _stripAlbumNoise(name)
        .toLowerCase()
        .replace(/[^a-z0-9\s]/g, ' ')
        .replace(/\s+/g, ' ')
        .trim();
}

function _extractAlbumSearchContext(query) {
    const stopWords = new Set([
        'song', 'songs', 'audio', 'video', 'music', 'album', 'albums', 'full', 'all',
        'hits', 'hit', 'ost', 'soundtrack', 'mp3', 'lyrics', 'lyrical', '4k', '8k',
        'hd', 'official', 'jukebox', 'track', 'tracks', 'movie',
    ]);
    const langWords = new Set([
        'telugu', 'tamil', 'hindi', 'malayalam', 'kannada', 'punjabi',
        'english', 'bengali', 'bangla', 'marathi', 'gujarati', 'bhojpuri',
    ]);
    const tokens = String(query || '').toLowerCase().match(/[a-z0-9]+/g) || [];
    const coreWords = tokens.filter(w => !stopWords.has(w) && !langWords.has(w));
    const langs = tokens.filter(w => langWords.has(w)).map(w => (w === 'bangla' ? 'bengali' : w));
    return {
        coreQuery: coreWords.join(' ').trim(),
        coreWords,
        langs: new Set(langs),
    };
}

/**
 * Extract a "movie name" from a track title/album.
 * Returns { name, isFallback } so genuine albums always outrank artist-fallback buckets.
 */
function extractMovieName(track, query) {
    const cleanUnknown = (v) => {
        const s = String(v || '').trim();
        return /^unknown(\s+artist|\s+album)?$/i.test(s) ? '' : s;
    };
    const explicit = cleanUnknown(track.movie) || cleanUnknown(track.album);
    if (explicit) {
        return { name: _stripAlbumNoise(explicit) || explicit, isFallback: false };
    }

    const title = (track.track_name || track.title || '').toLowerCase();
    const { coreQuery } = _extractAlbumSearchContext(query);
    if (coreQuery && coreQuery.length >= 3 && title.includes(coreQuery)) {
        const titled = coreQuery.split(' ').map(w => w.charAt(0).toUpperCase() + w.slice(1)).join(' ');
        return { name: titled, isFallback: false };
    }

    const a = cleanUnknown(track.artist);
    return { name: a || 'Singles', isFallback: true };
}

/**
 * Group songs into distinct albums separated by Movie AND Language,
 * deduplicate tracks inside each album, sort tracks by track_number, and
 * rank albums by query relevance, language match, real-album status, and song count.
 */
function groupAlbums(songs, query) {
    const map = new Map();
    const ctx = _extractAlbumSearchContext(query);

    songs.forEach((t, idx) => {
        const meta = getTrackMetadata(t);
        const extracted = meta.movie
            ? { name: _stripAlbumNoise(meta.movie) || meta.movie, isFallback: false }
            : extractMovieName(t, query);

        const movie = extracted.name || 'Singles';
        const normMovie = _normalizeAlbumText(movie) || movie.toLowerCase();
        const lang = (meta.language || '').trim();

        // Separate by normalized Movie + Language
        const key = `${normMovie}__${lang.toLowerCase()}__${extracted.isFallback ? 'fb' : 'alb'}`;
        const albumDisplayName = lang ? `${movie} (${lang})` : movie;

        if (!map.has(key)) {
            map.set(key, {
                albumName: albumDisplayName,
                movie: movie,
                normMovie: normMovie,
                language: lang,
                isFallback: extracted.isFallback,
                thumbnail: getProfessionalTrackArtwork(t),
                songs: [],
                totalDuration: 0,
                bestSearchIndex: typeof t._searchIndex === 'number' ? t._searchIndex : idx,
            });
        }
        const album = map.get(key);
        const searchIdx = typeof t._searchIndex === 'number' ? t._searchIndex : idx;
        if (searchIdx < album.bestSearchIndex) {
            album.bestSearchIndex = searchIdx;
        }
        // Prefer official catalog or square album artwork (never YouTube thumbnails)
        const thumb = getProfessionalTrackArtwork(t);
        const isSquare = (u) => /mzstatic\.com|dzcdn\.net|yt3\.googleusercontent\.com|lh3\.googleusercontent\.com/i.test(u || '');
        if ((!album.thumbnail && thumb) || (!isSquare(album.thumbnail) && isSquare(thumb))) {
            album.thumbnail = thumb;
        }

        // Guard against duplicate tracks within the same album
        const tNorm = _normalizeAlbumText(meta.title || t.track_name || t.title || '');
        const tDur = parseInt(t.duration, 10) || 0;
        const alreadyHas = album.songs.some(existing => {
            const eMeta = getTrackMetadata(existing);
            const eNorm = _normalizeAlbumText(eMeta.title || existing.track_name || existing.title || '');
            const eDur = parseInt(existing.duration, 10) || 0;
            if (!tNorm || eNorm !== tNorm) return false;
            return tDur === 0 || eDur === 0 || Math.abs(tDur - eDur) <= 4;
        });

        if (!alreadyHas) {
            album.songs.push(t);
            album.totalDuration += tDur;
        }
    });

    const albums = [...map.values()];

    // Sort tracks inside each album by album track_number when available, otherwise search relevance
    albums.forEach(album => {
        album.songs.sort((a, b) => {
            const an = parseInt(a.track_number, 10) || 0;
            const bn = parseInt(b.track_number, 10) || 0;
            if (an > 0 && bn > 0 && an !== bn) return an - bn;
            if (an > 0 && bn === 0) return -1;
            if (bn > 0 && an === 0) return 1;
            return (a._searchIndex ?? 0) - (b._searchIndex ?? 0);
        });
    });

    const scoreAlbum = (album) => {
        let score = 0;
        const normAlb = album.normMovie || _normalizeAlbumText(album.movie);

        if (ctx.coreQuery) {
            if (normAlb === ctx.coreQuery) {
                score += 1200;
            } else if (
                normAlb.startsWith(ctx.coreQuery + ' ') ||
                new RegExp(`\\b${ctx.coreQuery.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\b`).test(normAlb)
            ) {
                score += 700;
            } else if (
                (normAlb.length >= 3 && ctx.coreQuery.includes(normAlb)) ||
                (ctx.coreQuery.length >= 3 && normAlb.includes(ctx.coreQuery))
            ) {
                score += 400;
            } else if (ctx.coreWords.length > 0) {
                const albWords = new Set(normAlb.split(' ').filter(Boolean));
                let hits = 0;
                for (const w of ctx.coreWords) {
                    if (albWords.has(w) || (w.length >= 4 && normAlb.includes(w))) hits++;
                }
                if (hits > 0) {
                    score += 300 * (hits / ctx.coreWords.length);
                }
            }
        }

        if (ctx.langs.size > 0 && album.language) {
            if (ctx.langs.has(album.language.toLowerCase())) {
                score += 350;
            } else {
                score -= 400;
            }
        }

        if (!album.isFallback) score += 200;
        if (album.songs.length >= 2) score += 150;
        score += Math.min(album.songs.length, 20) * 30;
        score -= album.bestSearchIndex * 2;
        return score;
    };

    albums.sort((a, b) => {
        const diff = scoreAlbum(b) - scoreAlbum(a);
        if (Math.abs(diff) > 0.001) return diff;
        if (b.songs.length !== a.songs.length) return b.songs.length - a.songs.length;
        if (a.bestSearchIndex !== b.bestSearchIndex) return a.bestSearchIndex - b.bestSearchIndex;
        return a.albumName.localeCompare(b.albumName);
    });

    return albums;
}

/** Render album cards */
function renderAlbumCards(albums) {
    return albums.map((album, ai) => {
        const safeName = escapeHtml(album.albumName);
        const songCount = album.songs.length;
        const dur = formatDuration(album.totalDuration);
        const tracklist = album.songs.map((t, si) => {
            return renderSongRow(t, t._searchIndex)
                .replace(
                    `onclick="playTrackFromResults(${t._searchIndex})"`,
                    `onclick="event.stopPropagation(); playAlbum(${ai}, ${si})"`
                )
                .replace(
                    `playTrackFromResults(${t._searchIndex});`,
                    `playAlbum(${ai}, ${si});`
                )
                .replace(
                    `data-search-index="${t._searchIndex}"`,
                    `data-search-index="${t._searchIndex}" data-album-index="${ai}" data-album-song-index="${si}"`
                );
        }).join('');
        return `
            <div class="album-card" id="album-card-${ai}">
                <div class="album-card-header" onclick="toggleAlbum(${ai})">
                    <div class="album-card-art">
                        <img src="${escapeHtml(album.thumbnail)}" alt="" loading="lazy" onerror="this.style.display='none';this.parentElement?.classList.add('no-art');">
                        <div class="album-card-art-overlay">
                            <i data-lucide="disc-3"></i>
                        </div>
                    </div>
                    <div class="album-card-meta">
                        <div class="album-card-name">${safeName}</div>
                        <div class="album-card-info">${songCount} song${songCount !== 1 ? 's' : ''} &nbsp;&bull;&nbsp; ${dur}</div>
                    </div>
                    <div class="album-card-actions">
                        <button class="btn-primary-sm" onclick="event.stopPropagation(); playAlbum(${ai})">
                            <i data-lucide="play"></i> Play All
                        </button>
                        <button class="btn-icon album-expand-btn" title="Expand">
                            <i data-lucide="chevron-down"></i>
                        </button>
                    </div>
                </div>
                <div class="album-tracklist hidden" id="album-tracklist-${ai}">
                    <div class="track-list">${tracklist}</div>
                </div>
            </div>
        `;
    }).join('');
}

// Store albums globally for playback
let _currentAlbums = [];

function toggleAlbum(ai) {
    const tracklist = document.getElementById(`album-tracklist-${ai}`);
    const card = document.getElementById(`album-card-${ai}`);
    if (!tracklist) return;
    const isOpen = !tracklist.classList.contains('hidden');
    tracklist.classList.toggle('hidden', isOpen);
    card?.classList.toggle('album-card-open', !isOpen);
}

function playAlbum(ai, startIndex = 0) {
    const album = _currentAlbums[ai];
    if (!album || !album.songs.length) return;
    const idx = Math.max(0, Math.min(startIndex, album.songs.length - 1));
    if (typeof Player !== 'undefined') {
        Player.setQueue(album.songs, idx, {
            radioLanguageLock: album.language || '',
        });
        Player.play(album.songs[idx]);
        if (startIndex === 0) {
            showToast(`Playing ${album.albumName}`, 'success');
        }
    }
}
window.playTrackFromAlbum = playAlbum;


function renderSearchResults(results, filter) {
    const container = document.getElementById('search-results');
    const activeFilter = filter || AppState.activeSearchFilter || 'all';

    // Classify and bucket results, preserving original index for playback
    const songs = [], bgms = [], playlists = [];
    results.forEach((t, i) => {
        const type = classifyTrack(t);
        t._searchIndex = i; // store global index for playback
        if (type === 'bgm') bgms.push(t);
        else if (type === 'playlist') playlists.push(t);
        else songs.push(t);
    });

    let html = '';

    if (activeFilter === 'album') {
        // Group all songs into albums by movie name
        const albums = groupAlbums(songs, AppState.lastSearchQuery || '');
        _currentAlbums = albums;
        if (albums.length > 0) {
            html += `<div class="album-grid">${renderAlbumCards(albums)}</div>`;
        } else {
            html = `<div class="empty-state"><i data-lucide="disc-3"></i><p>No albums found — try searching a movie name</p></div>`;
        }
    } else {
        if (activeFilter === 'song' || activeFilter === 'all') {
            if (songs.length > 0) {
                if (activeFilter === 'all') html += renderSectionLabel('music', 'Songs', songs.length);
                html += `<div class="track-list">${songs.map(t => renderSongRow(t, t._searchIndex)).join('')}</div>`;
            }
        }

        if (activeFilter === 'playlist' || activeFilter === 'all') {
            if (playlists.length > 0) {
                if (activeFilter === 'all') html += renderSectionLabel('list-music', 'Playlists', playlists.length);
                html += `<div class="playlist-results-grid">${playlists.map(t => renderPlaylistCard(t, t._searchIndex)).join('')}</div>`;
            }
        }

        if (activeFilter === 'bgm' || activeFilter === 'all') {
            if (bgms.length > 0) {
                if (activeFilter === 'all') html += renderSectionLabel('audio-lines', 'BGMs & Instrumentals', bgms.length);
                html += `<div class="track-list">${bgms.map(t => renderSongRow(t, t._searchIndex)).join('')}</div>`;
            }
        }
    }

    if (!html) {
        const labels = { song: 'songs', bgm: 'BGMs', playlist: 'playlists', album: 'albums' };
        html = `<div class="empty-state"><i data-lucide="search-x"></i><p>No ${labels[activeFilter] || 'results'} found</p></div>`;
    }

    container.innerHTML = html;
    safeCreateIcons({ nodes: [container] });

    if (songs.length > 0 && typeof Player !== 'undefined' && typeof Player.prewarmStreams === 'function') {
        Player.prewarmStreams(songs.slice(0, 3));
    }
}


// Filter tab click handler
document.addEventListener('DOMContentLoaded', () => {
    document.getElementById('search-filter-tabs')?.addEventListener('click', (e) => {
        const btn = e.target.closest('.search-filter-btn');
        if (!btn) return;
        document.querySelectorAll('.search-filter-btn').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        AppState.activeSearchFilter = btn.dataset.filter;
        if (AppState.searchResults?.length > 0) {
            renderSearchResults(AppState.searchResults, btn.dataset.filter);
        }
    });
});

let currentSuggestionAbortController = null;
const suggestionMemoryCache = new Map();

function showSearchHistoryOrSuggestions(query) {
    const raw = String(query || '');
    const trimmedLower = raw.trim().toLowerCase();
    const historyItems = getMatchingSearchHistory(raw);
    const cachedSuggestions = (trimmedLower.length >= 2 && suggestionMemoryCache.has(trimmedLower))
        ? (suggestionMemoryCache.get(trimmedLower) || [])
        : [];
    renderSearchDropdown({
        historyItems,
        suggestions: cachedSuggestions,
        query: raw,
    });
}

async function fetchSuggestions(query) {
    const rawQuery = String(query || '');
    const trimmed = rawQuery.trim().toLowerCase();
    if (trimmed.length < 2) {
        showSearchHistoryOrSuggestions(rawQuery);
        return;
    }

    // 1. Instant client-side memory cache
    if (suggestionMemoryCache.has(trimmed)) {
        const cached = suggestionMemoryCache.get(trimmed) || [];
        renderSearchDropdown({
            historyItems: getMatchingSearchHistory(rawQuery),
            suggestions: cached,
            query: rawQuery,
        });
        return;
    }

    // 2. Abort previous in-flight suggestion request to eliminate race conditions & network waste
    if (currentSuggestionAbortController) {
        currentSuggestionAbortController.abort();
    }
    currentSuggestionAbortController = new AbortController();
    const signal = currentSuggestionAbortController.signal;

    try {
        const data = await API.get(`/api/search/suggestions?q=${encodeURIComponent(trimmed)}`, { signal });
        const currentInputVal = (document.getElementById('search-input')?.value || '').trim().toLowerCase();
        if (currentInputVal !== trimmed) return;

        let cleaned = [];
        if (data && data.suggestions && data.suggestions.length > 0) {
            const blocked = [
                'trailer', 'teaser', 'review', 'reaction', 'full movie', 'movie review',
                'scenes', 'scene', 'comedy', 'status', 'whatsapp', 'interview', 'press meet',
                'box office', 'public talk', 'making', 'news', 'vlog', 'shorts', 'short'
            ];
            cleaned = data.suggestions.filter(s => {
                const sLow = s.toLowerCase();
                return !blocked.some(b => sLow.includes(b));
            });

            // Cache in memory (max 50 entries)
            if (suggestionMemoryCache.size >= 50) {
                const firstKey = suggestionMemoryCache.keys().next().value;
                suggestionMemoryCache.delete(firstKey);
            }
            suggestionMemoryCache.set(trimmed, cleaned);
        } else {
            suggestionMemoryCache.set(trimmed, []);
        }

        renderSearchDropdown({
            historyItems: getMatchingSearchHistory(document.getElementById('search-input')?.value || rawQuery),
            suggestions: cleaned,
            query: document.getElementById('search-input')?.value || rawQuery,
        });
    } catch (err) {
        if (err.name === 'AbortError') return;
        showSearchHistoryOrSuggestions(document.getElementById('search-input')?.value || rawQuery);
    }
}

function renderSearchDropdown({ historyItems = [], suggestions = [], query = '' } = {}) {
    const container = document.getElementById('search-suggestions');
    if (!container) return;

    const historySet = new Set(historyItems.map(h => h.query.toLowerCase()));
    const filteredSuggestions = (suggestions || []).filter(s => s && !historySet.has(String(s).toLowerCase()));

    if (historyItems.length === 0 && filteredSuggestions.length === 0) {
        container.innerHTML = '';
        container.classList.add('hidden');
        return;
    }

    const parts = [];
    if (historyItems.length > 0) {
        if (!String(query || '').trim()) {
            parts.push(`
                <div class="search-suggestions-header">
                    <span>Recent searches</span>
                    <button type="button" class="search-history-clear-btn" data-search-action="clear-all">Clear</button>
                </div>
            `);
        }
        historyItems.forEach(item => {
            const safeQuery = escapeHtml(item.query);
            parts.push(`
                <div class="suggestion-item suggestion-history-item">
                    <button type="button" class="suggestion-select-btn" data-search-action="select" data-query="${safeQuery}">
                        <i data-lucide="clock"></i>
                        <span>${safeQuery}</span>
                    </button>
                    <button type="button" class="suggestion-remove-btn" data-search-action="remove" data-query="${safeQuery}" aria-label="Remove ${safeQuery}">
                        <i data-lucide="x"></i>
                    </button>
                </div>
            `);
        });
    }

    filteredSuggestions.forEach(s => {
        const safeSuggestion = escapeHtml(s);
        parts.push(`
            <div class="suggestion-item">
                <button type="button" class="suggestion-select-btn" data-search-action="select" data-query="${safeSuggestion}">
                    <i data-lucide="search"></i>
                    <span>${safeSuggestion}</span>
                </button>
            </div>
        `);
    });

    container.innerHTML = parts.join('');
    container.classList.remove('hidden');
    safeCreateIcons({ nodes: [container] });
}

function renderSuggestions(suggestions) {
    const rawQuery = document.getElementById('search-input')?.value || '';
    renderSearchDropdown({
        historyItems: getMatchingSearchHistory(rawQuery),
        suggestions: suggestions || [],
        query: rawQuery,
    });
}

function selectSuggestion(query) {
    clearTimeout(searchDebounceTimer);
    if (currentSuggestionAbortController) {
        currentSuggestionAbortController.abort();
        currentSuggestionAbortController = null;
    }
    const input = document.getElementById('search-input');
    if (input) input.value = query;
    document.getElementById('search-clear')?.classList.remove('hidden');
    document.getElementById('search-suggestions')?.classList.add('hidden');
    performSearch(query);
}


// ============================================
// Page & State Restoration on Refresh / History Navigation
// ============================================

function restorePageState() {
    const hash = window.location.hash || '';
    let savedPage = 'home';
    try {
        savedPage = sessionStorage.getItem('wave_active_page') || 'home';
    } catch (e) {}

    if (hash.startsWith('#search') || (!hash && savedPage === 'search')) {
        let query = '';
        if (hash.includes('?q=')) {
            query = decodeURIComponent(hash.split('?q=')[1].split('&')[0] || '');
        }
        if (!query) {
            try {
                query = sessionStorage.getItem('wave_last_search_query') || '';
            } catch (e) {}
        }

        navigateTo('search', false);

        if (query) {
            const input = document.getElementById('search-input');
            if (input) input.value = query;
            document.getElementById('search-clear')?.classList.remove('hidden');
            document.getElementById('search-suggestions')?.classList.add('hidden');

            // If an identical search is already active or searchResults match this query, DO NOT trigger duplicate search
            if (AppState.isSearching && activeSearchQuery === query) {
                return;
            }
            if (AppState.lastSearchQuery === query && AppState.searchResults && AppState.searchResults.length > 0) {
                document.getElementById('search-filter-tabs')?.classList.remove('hidden');
                renderSearchResults(AppState.searchResults, AppState.activeSearchFilter || 'all');
                return;
            }

            let renderedFromCache = false;
            try {
                const cached = sessionStorage.getItem('wave_last_search_results');
                if (cached) {
                    const parsed = JSON.parse(cached);
                    if (Array.isArray(parsed) && parsed.length > 0) {
                        AppState.searchResults = parsed;
                        AppState.lastSearchQuery = query;
                        document.getElementById('search-filter-tabs')?.classList.remove('hidden');
                        renderSearchResults(parsed, AppState.activeSearchFilter || 'all');
                        renderedFromCache = true;
                    }
                }
            } catch (e) {}

            if (!renderedFromCache) {
                performSearch(query, false);
            }
        }
    } else if (hash.startsWith('#library') || (!hash && savedPage === 'library')) {
        navigateTo('library', false);
    } else if (hash.startsWith('#playlists') || (!hash && savedPage === 'playlists')) {
        navigateTo('playlists', false);
    } else if (hash.startsWith('#extract') || (!hash && savedPage === 'extract')) {
        navigateTo('extract', false);
        if (typeof Extract !== 'undefined') {
            Extract.loadHistory();
        }
    } else if (hash.startsWith('#queue') || (!hash && savedPage === 'queue')) {
        navigateTo('queue', false);
    } else if (hash.startsWith('#playlist')) {
        let playlistId = '';
        if (hash.includes('?id=')) {
            playlistId = decodeURIComponent(hash.split('?id=')[1].split('&')[0] || '');
        }
        if (playlistId && typeof Library !== 'undefined' && typeof Library.viewPlaylist === 'function' && Library._hasAuthSession()) {
            Library.viewPlaylist(playlistId, false);
        } else {
            navigateTo('library', false);
        }
    } else if (hash.startsWith('#artist')) {
        let artistName = '';
        if (hash.includes('?name=')) {
            artistName = decodeURIComponent(hash.split('?name=')[1].split('&')[0] || '');
        }
        if (!artistName && AppState.currentArtistName) {
            artistName = AppState.currentArtistName;
        }
        if (artistName) {
            openArtistPage(artistName, 'All', false);
        } else {
            navigateTo('home', false);
        }
    } else {
        navigateTo('home', false);
    }
}


// ============================================
// Track Card Rendering
// ============================================

function renderTrackCards(tracks, containerId) {
    const container = document.getElementById(containerId);
    if (!container) return;

    // Defense-in-depth: Filter out compilations, multi-hour mixes, and unofficial junk
    const validTracks = (tracks || []).filter(t => {
        if (!t) return false;
        const dur = parseInt(t.duration) || 0;
        if (dur > 360) return false;
        const title = (t.title || t.track_name || '').toLowerCase();
        if (/jukebox|all songs|full album|top\s*\d+|non[\s-]*stop|nonstop|compilation|lofi\s*hip\s*hop|beats\s*to\s*relax|audio\s*playlist|superhit\s*songs|best\s*of|100\s*hits|spotify\s*202|pop\s*music\s*202/i.test(title)) {
            return false;
        }
        const ch = (t.channel || t.artist || t.uploader || '').toLowerCase();
        if (/romantic\s*songs|top\s*trending|top\s*playlist|non\s*stop|billboard\s*top|chill\s*lofi|lofi\s*girl|the\s*paradise|part-\d+|hit\s*official/i.test(ch)) {
            return false;
        }
        return true;
    });

    if (!validTracks || validTracks.length === 0) {
        container.innerHTML = `<div class="empty-state-card"><p>No songs available</p></div>`;
        return;
    }

    AppState.knownTracks = AppState.knownTracks || {};
    AppState.sectionTracks = AppState.sectionTracks || {};
    const SHELF_LANGUAGE_MAP = {
        'telugu-scroll': 'Telugu',
        'hindi-scroll': 'Hindi',
        'english-scroll': 'English',
    };
    const shelfLanguage = SHELF_LANGUAGE_MAP[containerId] || '';
    const safeContainerId = escapeHtml(containerId);

    const normalizedShelfTracks = [];
    container.innerHTML = validTracks.map((track, i) => {
        const trackId = track.id || track.video_id;
        const name = escapeHtml(track.title || track.track_name || 'Song');
        const rawSub = [track.subtitle, track.artist, track.movie].find(v => v && !/^unknown(\s+artist)?$/i.test(String(v).trim())) || '';
        const sub = escapeHtml(rawSub);
        const art = getProfessionalTrackArtwork(track);

        // Normalize in-memory track object so Player always has video_id and official artwork
        track.video_id = track.video_id || trackId;
        track.id = trackId;
        track.title = track.title || name;
        track.subtitle = track.subtitle || sub;
        track.thumbnail = art;
        track.album_art = art;
        if (shelfLanguage && !track.language) {
            track.language = shelfLanguage;
        }

        AppState.knownTracks[trackId] = track;
        normalizedShelfTracks.push(track);

        return `
            <div class="track-card" role="button" tabindex="0" onclick="playSingleTrack('${trackId}', null, '${safeContainerId}')" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();playSingleTrack('${trackId}', null, '${safeContainerId}');}" title="${name}">
                <div class="track-card-art${art ? '' : ' no-art'}">
                    <img src="${escapeHtml(art)}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.style.display='none';this.parentElement?.classList.add('no-art');">
                    <div class="track-card-play" role="button" tabindex="0" aria-label="Play ${name}" onclick="event.stopPropagation(); playSingleTrack('${trackId}', null, '${safeContainerId}')" title="Play ${name}">
                        <i data-lucide="play"></i>
                    </div>
                </div>
                <div class="track-card-info">
                    <div class="track-card-title">${name}</div>
                    <div class="track-card-artist" style="cursor: default; pointer-events: none;">${sub}</div>
                </div>
            </div>
        `;
    }).join('');

    AppState.sectionTracks[containerId] = normalizedShelfTracks;
    safeCreateIcons({ nodes: [container] });
}


// ============================================
// Playback Helpers from UI
// ============================================

function playSingleTrack(videoId, trackData = null, sourceContext = null) {
    const HOME_SHELF_KEYS = {
        'for-you-scroll': 'for_you',
        'trending-scroll': 'trending',
        'telugu-scroll': 'telugu',
        'hindi-scroll': 'hindi',
        'english-scroll': 'english',
        'lofi-scroll': 'lofi',
    };
    const SHELF_LANG_LOCK = {
        'telugu-scroll': 'Telugu',
        'hindi-scroll': 'Hindi',
        'english-scroll': 'English',
    };

    const resolveShelfTracks = (ctx) => {
        if (!ctx) return null;
        if (Array.isArray(AppState.sectionTracks?.[ctx]) && AppState.sectionTracks[ctx].length > 0) {
            return AppState.sectionTracks[ctx];
        }
        const feedKey = HOME_SHELF_KEYS[ctx];
        if (feedKey && Array.isArray(AppState.homeFeed?.[feedKey]) && AppState.homeFeed[feedKey].length > 0) {
            return AppState.homeFeed[feedKey];
        }
        return null;
    };

    // Determine exact shelf context without ever concatenating different language shelves together
    let effectiveCtx = sourceContext;
    if (!effectiveCtx && !trackData && AppState.homeFeed) {
        for (const [ctxId, feedKey] of Object.entries(HOME_SHELF_KEYS)) {
            const arr = AppState.homeFeed[feedKey] || [];
            if (arr.some(t => t && (t.video_id === videoId || t.id === videoId))) {
                effectiveCtx = ctxId;
                break;
            }
        }
    }

    const shelfPool = (effectiveCtx && effectiveCtx !== 'recent-scroll' && effectiveCtx !== 'history')
        ? resolveShelfTracks(effectiveCtx)
        : null;

    let track = trackData ||
        (shelfPool || []).find(t => t && (t.video_id === videoId || t.id === videoId)) ||
        AppState.knownTracks?.[videoId] ||
        (AppState.recentlyPlayed || []).find(t => t && (t.video_id === videoId || t.id === videoId)) ||
        (AppState.searchResults || []).find(t => t && (t.video_id === videoId || t.id === videoId));

    if (!track) {
        track = {
            video_id: videoId,
            id: videoId,
            title: 'Playing...',
            artist: '',
            duration: 0,
            thumbnail: '',
            album_art: '',
        };
    } else {
        track = { ...track };
        track.video_id = track.video_id || track.id || videoId;
        track.id = track.id || track.video_id;
        const cleanArt = getProfessionalTrackArtwork(track);
        track.thumbnail = cleanArt;
        track.album_art = cleanArt;
    }

    const radioLanguageLock = SHELF_LANG_LOCK[effectiveCtx] || '';
    if (radioLanguageLock && !track.language) {
        track.language = radioLanguageLock;
    }

    const player = window.Player || (typeof Player !== 'undefined' ? Player : null);
    if (!player) {
        console.warn('Player engine initializing...');
        setTimeout(() => playSingleTrack(videoId, trackData, sourceContext), 150);
        return;
    }

    let queueList = [track];
    let queueIdx = 0;

    // For Home carousels (e.g. Telugu Hits), queue ONLY songs from that exact carousel;
    // for Recently Played / History, start fresh [track] so Smart Radio queues similar-vibe songs.
    if (Array.isArray(shelfPool) && shelfPool.length > 0 && effectiveCtx !== 'recent-scroll' && effectiveCtx !== 'history') {
        const seenIds = new Set();
        const seenTitleKeys = new Set();
        const unique = [];
        for (const t of shelfPool) {
            const vid = t && (t.video_id || t.id);
            if (!vid || seenIds.has(vid)) continue;
            if (radioLanguageLock) {
                const tMeta = typeof getTrackMetadata === 'function' ? getTrackMetadata(t) : null;
                const tLang = (t.language || tMeta?.language || '').trim().toLowerCase();
                if (tLang && tLang !== radioLanguageLock.toLowerCase()) continue;
            }
            const titleKey = (typeof player._normalizeSongIdentity === 'function')
                ? player._normalizeSongIdentity(t)
                : String(t.title || t.track_name || '').toLowerCase().trim();
            if (titleKey && seenTitleKeys.has(titleKey) && vid !== videoId) continue;

            seenIds.add(vid);
            if (titleKey) seenTitleKeys.add(titleKey);
            unique.push(radioLanguageLock && !t.language ? { ...t, language: radioLanguageLock } : { ...t });
        }
        const foundIdx = unique.findIndex(t => (t.video_id || t.id) === videoId);
        if (foundIdx !== -1) {
            queueList = unique;
            queueIdx = foundIdx;
        }
    }

    player.setQueue(queueList, queueIdx, { radioLanguageLock });
    player.play(track);
}

// Global aliases for compatibility & inline HTML event handlers
window.playSingleTrack = playSingleTrack;
window.playTrack = playSingleTrack;

let _lastPlayResultTime = 0;
let _lastPlayResultVideoId = null;

function playTrackFromResults(index) {
    if (index === undefined || index === null) return;
    const idx = parseInt(index, 10);
    const track = AppState.searchResults?.[idx];
    if (!track) return;

    // Prevent duplicate rapid calls (e.g. inline onclick + delegated container click)
    const now = Date.now();
    if (_lastPlayResultVideoId === track.video_id && (now - _lastPlayResultTime < 400)) {
        return;
    }
    _lastPlayResultVideoId = track.video_id;
    _lastPlayResultTime = now;

    const player = window.Player || (typeof Player !== 'undefined' ? Player : null);
    if (!player) {
        console.warn('Player engine initializing...');
        setTimeout(() => playTrackFromResults(index), 150);
        return;
    }

    // Playing a searched song starts with ONLY that track in queue so Smart Radio
    // fills Up Next with similar-vibe songs instead of duplicate versions below it in search results.
    const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : null;
    const preparedTrack = {
        ...track,
        video_id: track.video_id || track.id,
        id: track.id || track.video_id,
        language: track.language || meta?.language || '',
        movie: track.movie || meta?.movie || '',
        artist: track.artist || meta?.artist || '',
    };
    player.setQueue([preparedTrack], 0, { radioLanguageLock: '' });
    player.play(preparedTrack);
}
window.playTrackFromResults = playTrackFromResults;

function downloadSongByIndex(index) {
    const track = AppState.searchResults?.[index];
    if (!track) return;
    const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : {};
    downloadSong(track.video_id, meta.title || track.track_name || track.title, meta.movie || meta.artist || track.artist);
}
window.downloadSongByIndex = downloadSongByIndex;

function openAddToPlaylistByIndex(index) {
    const track = AppState.searchResults?.[index];
    if (!track) return;
    const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : {};
    const safeObj = {
        ...track,
        track_name: meta.title || track.track_name || track.title,
        movie: meta.movie || track.movie || '',
        language: meta.language || track.language || '',
        subtitle: meta.subtitle || track.subtitle || ''
    };
    if (typeof Library !== 'undefined' && Library.openAddToPlaylistModal) {
        Library.openAddToPlaylistModal(track.video_id, safeObj);
    }
}
window.openAddToPlaylistByIndex = openAddToPlaylistByIndex;

function addToQueue(index) {
    const track = AppState.searchResults?.[index];
    if (!track) return;

    if (typeof Player !== 'undefined') {
        Player.addToQueue(track);
        showToast(`Added "${track.track_name || track.title}" to queue`);
    }
}
window.addToQueue = addToQueue;

async function downloadSong(videoId, title, artist) {
    showToast(`Starting download: ${title}...`);
    try {
        const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
        const isExtracted = videoId && videoId.startsWith('ext_');
        const endpoint = isExtracted
            ? `${apiBase}/api/extract/download/${videoId}`
            : `${apiBase}/api/stream/${videoId}/download`;

        const link = document.createElement('a');
        link.href = `${endpoint}?title=${encodeURIComponent(title || 'song')}&artist=${encodeURIComponent(artist || 'artist')}`;
        link.download = `${title || 'song'}.mp3`;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
    } catch (e) {
        showToast('Download failed', 'error');
    }
}


// ============================================
// Utilities
// ============================================

function resolveBrowserHour(timeInput) {
    if (timeInput === undefined || timeInput === null || timeInput === '') {
        return new Date().getHours();
    }
    if (timeInput instanceof Date) {
        return Number.isNaN(timeInput.getTime()) ? new Date().getHours() : timeInput.getHours();
    }
    if (typeof timeInput === 'number') {
        if (!Number.isFinite(timeInput)) return new Date().getHours();
        return ((Math.floor(timeInput) % 24) + 24) % 24;
    }
    if (typeof timeInput === 'string') {
        const normalized = timeInput
            .replace(/[\u00A0\u202F\u2009]/g, ' ')
            .trim();
        if (!normalized) return new Date().getHours();

        // 12-hour format (e.g. "11:47 PM", "12:00 AM", "5:30 pm", "12:15 p.m.")
        const match12 = normalized.match(/^(\d{1,2})(?::([0-5]\d)(?::([0-5]\d))?)?\s*(am|pm|a\.m\.|p\.m\.)$/i);
        if (match12) {
            const rawHour = parseInt(match12[1], 10);
            if (rawHour >= 1 && rawHour <= 12) {
                const meridiem = match12[4].toLowerCase().replace(/\./g, '');
                if (meridiem === 'am') return rawHour === 12 ? 0 : rawHour;
                return rawHour === 12 ? 12 : rawHour + 12;
            }
        }

        // 24-hour format (e.g. "00:15", "13:45", "23:47:57", "24:00")
        const match24 = normalized.match(/^([01]?\d|2[0-4]):([0-5]\d)(?::([0-5]\d))?$/);
        if (match24) {
            const rawHour = parseInt(match24[1], 10);
            if (rawHour === 24) {
                const mins = parseInt(match24[2], 10);
                const secs = match24[3] ? parseInt(match24[3], 10) : 0;
                if (mins === 0 && secs === 0) return 0;
            } else {
                return rawHour;
            }
        }

        if (/^\d{1,2}$/.test(normalized)) {
            const num = parseInt(normalized, 10);
            if (num >= 0 && num <= 24) return num % 24;
        }

        const parsedDate = new Date(normalized);
        if (!Number.isNaN(parsedDate.getTime())) {
            return parsedDate.getHours();
        }
    }
    return new Date().getHours();
}

function getBrowserTimeContext(timeInput) {
    const hour = resolveBrowserHour(timeInput);
    if (hour >= 5 && hour < 12) {
        return {
            slot: 'morning',
            hour,
            greeting: 'Good Morning',
            title: 'Morning Melodies',
            subtitle: 'Start your day with fresh acoustic & melodic vibes',
        };
    }
    if (hour >= 12 && hour < 17) {
        return {
            slot: 'afternoon',
            hour,
            greeting: 'Good Afternoon',
            title: 'Afternoon Energy',
            subtitle: 'Keep your rhythm going with feel-good hits',
        };
    }
    if (hour >= 17 && hour < 22) {
        return {
            slot: 'evening',
            hour,
            greeting: 'Good Evening',
            title: 'Evening Vibes',
            subtitle: 'Top trending chartbusters & sunset melodies',
        };
    }
    return {
        slot: 'night',
        hour,
        greeting: 'Late Night',
        title: 'Late Night Soul',
        subtitle: 'Unwind with soulful melodies & chill acoustic vibes',
    };
}

function updateGreeting(timeInput) {
    const ctx = getBrowserTimeContext(timeInput);

    const el = document.getElementById('greeting-time');
    if (el) el.textContent = ctx.greeting;

    if (typeof HeroScenes !== 'undefined' && typeof HeroScenes.applySceneToUI === 'function') {
        HeroScenes.applySceneToUI(ctx);
    }

    return ctx;
}

function syncBrowserTimeContext() {
    const ctx = updateGreeting();
    if (AppState.homeFeedSlot && AppState.homeFeedSlot !== ctx.slot && !isRefreshingHomeFeed) {
        initHomeFeed();
    }
    return ctx;
}

function escapeHtml(text) {
    if (!text) return '';
    return String(text)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

function formatDuration(seconds) {
    if (!seconds || isNaN(seconds) || seconds <= 0) return '--:--';
    const mins = Math.floor(seconds / 60);
    const secs = Math.floor(seconds % 60);
    return `${mins}:${secs.toString().padStart(2, '0')}`;
}


// ============================================
// Initialization
// ============================================

document.addEventListener('DOMContentLoaded', () => {
    document.querySelectorAll('.nav-item').forEach(item => {
        if (item.dataset.page === 'profile') return;
        item.addEventListener('click', () => {
            navigateTo(item.dataset.page);
        });
    });

    loadSearchHistory();

    const searchInput = document.getElementById('search-input');
    const searchSuggestionsEl = document.getElementById('search-suggestions');
    if (searchInput) {
        searchInput.addEventListener('focus', () => {
            loadSearchHistory();
            showSearchHistoryOrSuggestions(searchInput.value);
        });

        searchInput.addEventListener('input', (e) => {
            const query = e.target.value;
            document.getElementById('search-clear')?.classList.toggle('hidden', !query);
            showSearchHistoryOrSuggestions(query);

            clearTimeout(searchDebounceTimer);
            if (!query || query.trim().length < 2) {
                if (currentSuggestionAbortController) {
                    currentSuggestionAbortController.abort();
                    currentSuggestionAbortController = null;
                }
                return;
            }

            searchDebounceTimer = setTimeout(() => {
                fetchSuggestions(query);
            }, 280);
        });

        searchInput.addEventListener('keydown', (e) => {
            if (e.key === 'Enter') {
                e.preventDefault();
                clearTimeout(searchDebounceTimer);
                if (currentSuggestionAbortController) {
                    currentSuggestionAbortController.abort();
                    currentSuggestionAbortController = null;
                }
                document.getElementById('search-suggestions')?.classList.add('hidden');
                performSearch(searchInput.value);
            } else if (e.key === 'Escape') {
                document.getElementById('search-suggestions')?.classList.add('hidden');
            }
        });

        searchSuggestionsEl?.addEventListener('click', (e) => {
            const actionEl = e.target.closest('[data-search-action]');
            if (!actionEl) return;
            const action = actionEl.getAttribute('data-search-action');
            const q = actionEl.getAttribute('data-query') || '';
            if (action === 'select' && q) {
                selectSuggestion(q);
            } else if (action === 'remove' && q) {
                e.stopPropagation();
                removeSearchHistoryItem(q);
                searchInput.focus();
            } else if (action === 'clear-all') {
                e.stopPropagation();
                clearSearchHistory();
                searchInput.focus();
            }
        });

        document.addEventListener('click', (e) => {
            if (!e.target.closest('.search-header')) {
                document.getElementById('search-suggestions')?.classList.add('hidden');
            }
        });
    }

    document.getElementById('search-clear')?.addEventListener('click', () => {
        clearTimeout(searchDebounceTimer);
        if (currentSuggestionAbortController) {
            currentSuggestionAbortController.abort();
            currentSuggestionAbortController = null;
        }
        if (currentSearchAbortController) {
            currentSearchAbortController.abort();
            currentSearchAbortController = null;
        }
        AppState.isSearching = false;
        activeSearchQuery = null;

        const input = document.getElementById('search-input');
        if (input) {
            input.value = '';
            input.focus();
        }
        document.getElementById('search-clear')?.classList.add('hidden');
        showSearchHistoryOrSuggestions('');
        document.getElementById('search-filter-tabs')?.classList.add('hidden');
        AppState.searchResults = [];
        AppState.lastSearchQuery = '';
        try {
            sessionStorage.removeItem('wave_last_search_query');
            sessionStorage.removeItem('wave_last_search_results');
        } catch (e) {}
        window.location.hash = '#search';
        document.getElementById('search-results').innerHTML = `
            <div class="search-placeholder">
                <i data-lucide="disc-3"></i>
                <h2>Explore songs worldwide</h2>
                <p>Type any song name, movie, singer, or genre in any language</p>
            </div>
        `;
        safeCreateIcons({ nodes: [document.getElementById('search-results')] });
    });

    // Delegated click listener on search results for infallible playback
    const searchResultsContainer = document.getElementById('search-results');
    if (searchResultsContainer) {
        searchResultsContainer.addEventListener('click', (e) => {
            if (e.target.closest('.track-row-actions') || e.target.closest('button')) return;
            const row = e.target.closest('.track-row');
            if (!row) return;
            const albumIdxStr = row.dataset.albumIndex;
            const albumSongIdxStr = row.dataset.albumSongIndex;
            if (albumIdxStr !== undefined && albumSongIdxStr !== undefined) {
                playAlbum(parseInt(albumIdxStr, 10), parseInt(albumSongIdxStr, 10));
                return;
            }
            const idxStr = row.dataset.searchIndex;
            const vid = row.dataset.videoId;
            if (idxStr !== undefined) {
                playTrackFromResults(parseInt(idxStr, 10));
            } else if (vid && AppState.searchResults) {
                const foundIdx = AppState.searchResults.findIndex(t => t.video_id === vid);
                if (foundIdx !== -1) {
                    playTrackFromResults(foundIdx);
                }
            }
        });
    }

    // Keyboard shortcuts
    document.addEventListener('keydown', (e) => {
        if (e.target.tagName === 'INPUT' || e.target.tagName === 'TEXTAREA') return;

        switch (e.key) {
            case ' ':
                e.preventDefault();
                if (typeof PairManager !== 'undefined' && PairManager.isReceiver()) {
                    PairManager.sendReceiverCommand('toggle_play');
                } else if (typeof Player !== 'undefined') {
                    Player.togglePlay();
                }
                break;
            case 'ArrowRight':
                if (typeof PairManager !== 'undefined' && PairManager.isReceiver()) break;
                if (typeof Player !== 'undefined') Player.seekRelative(10);
                break;
            case 'ArrowLeft':
                if (typeof PairManager !== 'undefined' && PairManager.isReceiver()) break;
                if (typeof Player !== 'undefined') Player.seekRelative(-10);
                break;
            case 'ArrowUp':
                e.preventDefault();
                if (typeof Player !== 'undefined') Player.adjustVolume(5);
                break;
            case 'ArrowDown':
                e.preventDefault();
                if (typeof Player !== 'undefined') Player.adjustVolume(-5);
                break;
            case '/':
                e.preventDefault();
                navigateTo('search');
                break;
        }
    });

    if (typeof Auth !== 'undefined') {
        Auth.init();
    }

    initHomeFeed();

    if (!window._waveGreetingTimer) {
        window._waveGreetingTimer = setInterval(() => {
            syncBrowserTimeContext();
        }, 60000);
    }

    document.addEventListener('visibilitychange', () => {
        if (document.visibilityState === 'visible') {
            syncBrowserTimeContext();
            syncRecentlyPlayedAcrossDevices();
        }
    });
    window.addEventListener('focus', () => {
        syncBrowserTimeContext();
        syncRecentlyPlayedAcrossDevices();
    });

    if (typeof Lyrics !== 'undefined') {
        Lyrics.init();
    }

    if (typeof Extract !== 'undefined') {
        Extract.init();
    }

    if (typeof PairManager !== 'undefined') {
        PairManager.init();
    }

    // Restore page state on load and on history hash navigation
    window.addEventListener('hashchange', () => {
        if (typeof PairManager !== 'undefined') {
            PairManager._capturePendingScanFromUrl();
            PairManager._processPendingScan();
        }
        if (isNavigatingProgrammatically) return;
        restorePageState();
    });
    restorePageState();

    // ============================================
    // Sidebar Resize
    // ============================================
    initSidebarResize();

    // ============================================
    // Spotify Desktop/Web UI & Navigation Handlers
    // ============================================
    initSpotifyUI();
    if (typeof HeroScenes !== 'undefined' && typeof HeroScenes.init === 'function') {
        HeroScenes.init();
    }
});


// ============================================
// Sidebar Drag-to-Resize
// ============================================

function initSidebarResize() {
    const handle = document.getElementById('sidebar-resize-handle');
    const root = document.documentElement;
    if (!handle) return;

    const syncSidebarResponsiveWidth = () => {
        if (window.innerWidth < 1025) {
            root.style.removeProperty('--sidebar-width');
            return;
        }
        const sidebar = document.getElementById('sidebar');
        if (sidebar?.classList.contains('collapsed')) {
            root.style.setProperty('--sidebar-width', '76px');
            return;
        }
        const saved = localStorage.getItem('wave_sidebar_width');
        if (saved) {
            const w = parseInt(saved, 10);
            if (w >= 160 && w <= 360) {
                root.style.setProperty('--sidebar-width', w + 'px');
            }
        }
    };

    syncSidebarResponsiveWidth();
    window.addEventListener('resize', syncSidebarResponsiveWidth);

    let isDragging = false;

    handle.addEventListener('mousedown', (e) => {
        e.preventDefault();
        isDragging = true;
        handle.classList.add('active');
        document.body.style.cursor = 'col-resize';
        document.body.style.userSelect = 'none';
    });

    document.addEventListener('mousemove', (e) => {
        if (!isDragging) return;
        let newWidth = e.clientX;
        newWidth = Math.max(160, Math.min(360, newWidth));
        root.style.setProperty('--sidebar-width', newWidth + 'px');
    });

    document.addEventListener('mouseup', () => {
        if (!isDragging) return;
        isDragging = false;
        handle.classList.remove('active');
        document.body.style.cursor = '';
        document.body.style.userSelect = '';

        const currentWidth = getComputedStyle(root).getPropertyValue('--sidebar-width').trim();
        localStorage.setItem('wave_sidebar_width', parseInt(currentWidth, 10));
    });

    // Touch support for mobile/tablet
    handle.addEventListener('touchstart', (e) => {
        isDragging = true;
        handle.classList.add('active');
    }, { passive: true });

    document.addEventListener('touchmove', (e) => {
        if (!isDragging) return;
        const touch = e.touches[0];
        let newWidth = touch.clientX;
        newWidth = Math.max(160, Math.min(360, newWidth));
        root.style.setProperty('--sidebar-width', newWidth + 'px');
    }, { passive: true });

    document.addEventListener('touchend', () => {
        if (!isDragging) return;
        isDragging = false;
        handle.classList.remove('active');

        const currentWidth = getComputedStyle(root).getPropertyValue('--sidebar-width').trim();
        localStorage.setItem('wave_sidebar_width', parseInt(currentWidth, 10));
    });
}

function searchFromCategory(query) {
    const mainInput = document.getElementById('search-input');
    if (mainInput) mainInput.value = query;
    document.getElementById('search-clear')?.classList.toggle('hidden', !query);
    navigateTo('search', true, { query });
    performSearch(query);
}

function showDefaultSearchPlaceholder() {
    const resultsContainer = document.getElementById('search-results');
    const filterTabsEl = document.getElementById('search-filter-tabs');
    const loadingEl = document.getElementById('search-loading');
    if (!resultsContainer) return;

    filterTabsEl?.classList.add('hidden');
    loadingEl?.classList.add('hidden');

    resultsContainer.innerHTML = `
        <div class="search-placeholder">
            <i data-lucide="disc-3"></i>
            <h2>Explore songs worldwide</h2>
            <p>Type any song name, movie, singer, or genre in any language</p>
        </div>
    `;
    safeCreateIcons({ nodes: [resultsContainer] });
}

function applyWaveTheme(theme) {
    const resolved = theme === 'dark' ? 'dark' : 'light';
    document.documentElement.setAttribute('data-theme', resolved);
    try {
        localStorage.setItem('wave_theme', resolved);
    } catch (e) {}

    const metaTheme = document.querySelector('meta[name="theme-color"]');
    if (metaTheme) {
        metaTheme.setAttribute('content', resolved === 'dark' ? '#09060c' : '#fff9fc');
    }

    const dropdownLabelEl = document.getElementById('dropdown-theme-label');
    if (dropdownLabelEl) dropdownLabelEl.textContent = resolved === 'dark' ? 'Light Mode' : 'Dark Mode';

    const settingsCheckbox = document.getElementById('settings-dark-mode-toggle');
    if (settingsCheckbox) settingsCheckbox.checked = (resolved === 'dark');
}

function toggleWaveTheme() {
    const current = document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
    const next = current === 'dark' ? 'light' : 'dark';
    applyWaveTheme(next);
    if (typeof API !== 'undefined' && typeof API.trackEvent === 'function') {
        API.trackEvent('theme_change', next);
    }
}

function initSpotifyUI() {
    // 0. Initialize persisted Light / Dark theme
    let savedTheme = 'light';
    try {
        savedTheme = localStorage.getItem('wave_theme') || 'light';
    } catch (e) {}
    applyWaveTheme(savedTheme);

    document.getElementById('settings-dark-mode-toggle')?.addEventListener('change', (e) => {
        applyWaveTheme(e.target.checked ? 'dark' : 'light');
    });
    document.getElementById('btn-dropdown-theme')?.addEventListener('click', () => {
        toggleWaveTheme();
        document.getElementById('profile-dropdown')?.classList.add('hidden');
        document.getElementById('top-user-avatar')?.setAttribute('aria-expanded', 'false');
    });
    document.getElementById('btn-dropdown-pair')?.addEventListener('click', () => {
        closeProfileDropdown();
        if (typeof PairManager !== 'undefined' && typeof PairManager.openDrawer === 'function') {
            PairManager.openDrawer();
        }
    });

    // 1. Top Pill Navigation Buttons (Home, Search, Library)
    document.getElementById('sidebar-home-btn')?.addEventListener('click', () => {
        navigateTo('home');
    });
    document.getElementById('sidebar-search-btn')?.addEventListener('click', () => {
        navigateTo('search');
    });
    document.getElementById('sidebar-library-btn')?.addEventListener('click', () => {
        navigateTo('library');
    });
    document.getElementById('sidebar-playlists-btn')?.addEventListener('click', () => {
        navigateTo('playlists');
    });

    // 4. Bottom-Left Profile Dropdown Toggle (Desktop) & Mobile Profile Nav
    const profileWrapper = document.getElementById('top-profile-wrapper');
    const profileBtn = document.getElementById('top-user-avatar');
    const profileDropdown = document.getElementById('profile-dropdown');

    const closeProfileDropdown = () => {
        profileDropdown?.classList.add('hidden');
        profileBtn?.setAttribute('aria-expanded', 'false');
    };

    profileBtn?.addEventListener('click', (e) => {
        e.stopPropagation();
        if (AppState.isAuthenticated && AppState.user) {
            const isHidden = profileDropdown?.classList.toggle('hidden');
            profileBtn.setAttribute('aria-expanded', isHidden ? 'false' : 'true');
            if (!isHidden && typeof PairManager !== 'undefined') {
                PairManager.refreshNotifications();
            }
        } else {
            closeProfileDropdown();
            if (typeof Auth !== 'undefined') {
                Auth.showAuthModal();
            }
        }
    });

    const mobileProfileNav = document.getElementById('mobile-nav-profile');
    mobileProfileNav?.addEventListener('click', (e) => {
        e.preventDefault();
        e.stopPropagation();
        if (AppState.isAuthenticated && AppState.user) {
            const isHidden = profileDropdown?.classList.toggle('hidden');
            profileBtn?.setAttribute('aria-expanded', isHidden ? 'false' : 'true');
            if (!isHidden && typeof PairManager !== 'undefined') {
                PairManager.refreshNotifications();
            }
        } else if (typeof Auth !== 'undefined') {
            Auth.showAuthModal();
        }
    });

    document.addEventListener('click', (e) => {
        if (
            profileWrapper &&
            !profileWrapper.contains(e.target) &&
            !(mobileProfileNav && mobileProfileNav.contains(e.target))
        ) {
            closeProfileDropdown();
        }
    });

    document.addEventListener('keydown', (e) => {
        if (e.key === 'Escape') {
            closeProfileDropdown();
        }
    });

    // 7. Device Selector (handled by CastManager in cast.js) & Fullscreen

    document.getElementById('btn-fullscreen')?.addEventListener('click', () => {
        if (!document.fullscreenElement) {
            document.documentElement.requestFullscreen().catch(() => {});
        } else {
            document.exitFullscreen().catch(() => {});
        }
    });
}

if (typeof document !== 'undefined') {
    updateGreeting();
}
