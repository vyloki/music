/**
 * Wave — Authentication Module
 * Handles login, registration, token management, session state,
 * and syncs guest history to MongoDB Atlas upon login.
 */

const Auth = {
    _eventsBound: false,
    _accessToken: null,

    _isNativePlatform() {
        return typeof window !== 'undefined' && (
            window.Capacitor !== undefined ||
            window.location?.protocol === 'capacitor:' ||
            window.location?.protocol === 'ionic:'
        );
    },

    _sanitizeUserForStorage(user) {
        if (!user || typeof user !== 'object') return user;
        const { email, ...safeUser } = user;
        return safeUser;
    },

    getAccessToken() {
        return this._accessToken || localStorage.getItem('wave_access_token') || '';
    },

    _hasStoredSessionMarker() {
        return Boolean(
            this._accessToken ||
            localStorage.getItem('wave_access_token') ||
            localStorage.getItem('wave_session_active') === '1'
        );
    },

    init() {
        this.resetAuthModalView();
        const hasSessionMarker = this._hasStoredSessionMarker();
        const userData = localStorage.getItem('wave_user');

        if (hasSessionMarker && userData) {
            try {
                AppState.user = JSON.parse(userData);
                AppState.isAuthenticated = true;
                this.showApp();
                this.updateUI();
                this.syncAndRefreshRecentlyPlayed();
                if (typeof Lyrics !== 'undefined' && typeof Lyrics.syncWithCurrentUser === 'function') {
                    Lyrics.syncWithCurrentUser();
                }
                this.refreshUserProfile();
            } catch {
                this.showAuthModal();
            }
        } else {
            this.showAuthModal();
            if (typeof Lyrics !== 'undefined' && typeof Lyrics.syncWithCurrentUser === 'function') {
                Lyrics.syncWithCurrentUser();
            }
        }

        this.bindEvents();
    },

    clearSensitiveInputs() {
        if (typeof document === 'undefined') return;
        for (const formId of ['login-form', 'register-form', 'provider-add-form']) {
            const form = document.getElementById(formId);
            if (form && typeof form.reset === 'function') {
                form.reset();
            }
        }
        for (const inputId of [
            'login-email',
            'login-password',
            'register-username',
            'register-email',
            'register-password',
            'provider-username-input',
            'provider-secret-input',
        ]) {
            const el = document.getElementById(inputId);
            if (el) {
                el.value = '';
                if (typeof el.defaultValue === 'string') {
                    el.defaultValue = '';
                }
            }
        }
        for (const errId of ['login-error', 'register-error']) {
            const errEl = document.getElementById(errId);
            if (errEl) {
                errEl.textContent = '';
                errEl.classList?.add('hidden');
            }
        }
    },

    resetAuthModalView() {
        this.clearSensitiveInputs();
        if (typeof document === 'undefined') return;
        document.getElementById('register-form')?.classList?.add('hidden');
        document.getElementById('login-form')?.classList?.remove('hidden');
    },

    syncSessionView() {
        this.clearSensitiveInputs();
        let hasSessionMarker = false;
        let userData = null;
        try {
            hasSessionMarker = this._hasStoredSessionMarker();
            userData = localStorage.getItem('wave_user');
        } catch (e) {}

        if (hasSessionMarker && userData) {
            try {
                AppState.user = JSON.parse(userData);
                AppState.isAuthenticated = true;
                this.showApp();
                this.updateUI();
                return;
            } catch (e) {}
        }

        AppState.user = null;
        AppState.isAuthenticated = false;
        this.showAuthModal();
    },

    async refreshUserProfile() {
        if (!this.hasSession() || !AppState.user?.id) return;
        const targetUserId = String(AppState.user.id);
        try {
            const freshUser = await API.get('/api/auth/me');
            if (freshUser && freshUser.id && AppState.isAuthenticated && AppState.user?.id && String(AppState.user.id) === targetUserId) {
                AppState.user = freshUser;
                try {
                    localStorage.setItem('wave_user', JSON.stringify(this._sanitizeUserForStorage(freshUser)));
                } catch (e) {}
                this.updateUI();
                if (typeof Lyrics !== 'undefined' && typeof Lyrics.syncWithCurrentUser === 'function') {
                    Lyrics.syncWithCurrentUser();
                }
                if (typeof PairManager !== 'undefined' && typeof PairManager.onAuthChanged === 'function') {
                    PairManager.onAuthChanged(true);
                }
            }
        } catch (e) {
            // Keep locally cached profile if offline or temporarily unreachable
        }
    },

    bindEvents() {
        if (this._eventsBound) return;
        this._eventsBound = true;

        // Login form
        document.getElementById('login-form')?.addEventListener('submit', (e) => {
            e.preventDefault();
            this.login();
        });

        // Register form
        document.getElementById('register-form')?.addEventListener('submit', (e) => {
            e.preventDefault();
            this.register();
        });

        // Toggle between login/register (scrub sensitive inputs on every switch)
        document.getElementById('show-register')?.addEventListener('click', (e) => {
            e.preventDefault();
            this.clearSensitiveInputs();
            document.getElementById('login-form')?.classList.add('hidden');
            document.getElementById('register-form')?.classList.remove('hidden');
        });

        document.getElementById('show-login')?.addEventListener('click', (e) => {
            e.preventDefault();
            this.clearSensitiveInputs();
            document.getElementById('register-form')?.classList.add('hidden');
            document.getElementById('login-form')?.classList.remove('hidden');
        });

        // Logout
        document.getElementById('btn-logout')?.addEventListener('click', () => {
            this.logout();
        });

        // Prevent credentials or stale auth screens from leaking across browser/trackpad back-forward navigation (bfcache)
        if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
            window.addEventListener('pagehide', () => {
                this.resetAuthModalView();
                if (this.hasSession()) {
                    document.getElementById('auth-overlay')?.classList?.add('hidden');
                }
            });
            window.addEventListener('pageshow', () => {
                this.syncSessionView();
                if (typeof setTimeout === 'function') {
                    setTimeout(() => this.clearSensitiveInputs(), 0);
                }
            });
            window.addEventListener('storage', (e) => {
                if (!e || e.key === 'wave_access_token' || e.key === 'wave_session_active' || e.key === 'wave_user' || e.key === null) {
                    this.syncSessionView();
                }
            });
        }
    },

    async login() {
        const email = document.getElementById('login-email').value.trim();
        const password = document.getElementById('login-password').value;
        const errorEl = document.getElementById('login-error');
        const btn = document.getElementById('login-btn');

        errorEl.classList.add('hidden');
        btn.textContent = 'Signing in...';
        btn.disabled = true;

        try {
            const data = await API.post('/api/auth/login', { email, password });

            if (data && data.access_token) {
                this.saveSession(data);
                this.showApp();
                this.updateUI();
                if (typeof window !== 'undefined' && (window.location?.hash === '' || window.location?.hash === '#') && typeof history !== 'undefined' && typeof history.replaceState === 'function') {
                    try {
                        history.replaceState(null, '', '#home');
                    } catch (e) {}
                }
                if (typeof resetRecentlyPlayedCache === 'function') {
                    resetRecentlyPlayedCache();
                }
                if (typeof resetSearchHistoryCache === 'function') {
                    resetSearchHistoryCache();
                }
                await this.syncLocalHistoryToCloud(true);
                if (typeof loadSearchHistory === 'function') {
                    loadSearchHistory(true);
                }
                showToast(`Welcome back, ${data.user.display_name || data.user.username}!`, 'success');

                // Refresh library & home
                try {
                    localStorage.removeItem('wave_liked_tracks');
                    localStorage.removeItem('wave_extract_history');
                } catch (e) {}
                if (typeof Library !== 'undefined') {
                    Library.loadPlaylistsNav(true);
                    if (AppState.currentPage === 'playlists') {
                        Library.renderPlaylistsPage(true);
                    } else if (AppState.currentPage === 'library') {
                        Library.renderTabContent();
                    }
                }
                if (typeof Extract !== 'undefined' && typeof Extract.loadHistory === 'function') {
                    Extract.loadHistory(true);
                }
                if (typeof loadHomeRecentlyPlayed === 'function') {
                    await loadHomeRecentlyPlayed(true);
                }
                if (typeof loadFeaturedArtists === 'function') {
                    loadFeaturedArtists();
                }
                if (typeof HeroScenes !== 'undefined' && typeof HeroScenes.applySceneToUI === 'function') {
                    HeroScenes.applySceneToUI(undefined, { allowSceneSwap: true });
                }
                if (typeof Player !== 'undefined' && typeof Player.restorePlaybackState === 'function' && !Player.currentTrack) {
                    Player.restorePlaybackState({ autoPlayAllowed: false });
                }
            }
        } catch (error) {
            let msg = error.message || 'Login failed';
            if (msg.includes('Failed to fetch') || msg.includes('NetworkError')) {
                msg = 'Cannot connect to server. Please verify the Python backend is running.';
            }
            errorEl.textContent = msg;
            errorEl.classList.remove('hidden');
        } finally {
            btn.textContent = 'Sign In';
            btn.disabled = false;
        }
    },

    async register() {
        const username = document.getElementById('register-username').value.trim();
        const email = document.getElementById('register-email').value.trim();
        const password = document.getElementById('register-password').value;
        const errorEl = document.getElementById('register-error');
        const btn = document.getElementById('register-btn');

        errorEl.classList.add('hidden');
        btn.textContent = 'Creating account...';
        btn.disabled = true;

        try {
            const data = await API.post('/api/auth/register', {
                username,
                email,
                password,
            });

            if (data && data.access_token) {
                this.saveSession(data);
                this.showApp();
                this.updateUI();
                if (typeof window !== 'undefined' && (window.location?.hash === '' || window.location?.hash === '#') && typeof history !== 'undefined' && typeof history.replaceState === 'function') {
                    try {
                        history.replaceState(null, '', '#home');
                    } catch (e) {}
                }
                if (typeof resetRecentlyPlayedCache === 'function') {
                    resetRecentlyPlayedCache();
                }
                if (typeof resetSearchHistoryCache === 'function') {
                    resetSearchHistoryCache();
                }
                await this.syncLocalHistoryToCloud(true);
                if (typeof loadSearchHistory === 'function') {
                    loadSearchHistory(true);
                }
                showToast(`Welcome to Wave, ${data.user.display_name || data.user.username}!`, 'success');

                try {
                    localStorage.removeItem('wave_liked_tracks');
                    localStorage.removeItem('wave_extract_history');
                } catch (e) {}
                if (typeof Library !== 'undefined') {
                    Library.loadPlaylistsNav(true);
                    if (AppState.currentPage === 'playlists') {
                        Library.renderPlaylistsPage(true);
                    } else if (AppState.currentPage === 'library') {
                        Library.renderTabContent();
                    }
                }
                if (typeof Extract !== 'undefined' && typeof Extract.loadHistory === 'function') {
                    Extract.loadHistory(true);
                }
                if (typeof loadHomeRecentlyPlayed === 'function') {
                    await loadHomeRecentlyPlayed(true);
                }
                if (typeof loadFeaturedArtists === 'function') {
                    loadFeaturedArtists();
                }
                if (typeof HeroScenes !== 'undefined' && typeof HeroScenes.applySceneToUI === 'function') {
                    HeroScenes.applySceneToUI(undefined, { allowSceneSwap: true });
                }
                if (typeof Player !== 'undefined' && typeof Player.restorePlaybackState === 'function' && !Player.currentTrack) {
                    Player.restorePlaybackState({ autoPlayAllowed: false });
                }
            }
        } catch (error) {
            let msg = error.message || 'Registration failed';
            if (msg.includes('Failed to fetch') || msg.includes('NetworkError')) {
                msg = 'Cannot connect to server. Please verify the Python backend is running.';
            }
            errorEl.textContent = msg;
            errorEl.classList.remove('hidden');
        } finally {
            btn.textContent = 'Create Account';
            btn.disabled = false;
        }
    },

    saveSession(data) {
        const useCookieAuth = Boolean(data.cookie_auth === true && !this._isNativePlatform());
        if (useCookieAuth) {
            // Keep token only in memory; HttpOnly cookies handle persistent browser auth
            this._accessToken = data.access_token || null;
            localStorage.removeItem('wave_access_token');
            localStorage.removeItem('wave_refresh_token');
            localStorage.setItem('wave_session_active', '1');
        } else {
            this._accessToken = data.access_token || null;
            localStorage.setItem('wave_access_token', data.access_token);
            localStorage.setItem('wave_refresh_token', data.refresh_token);
            localStorage.removeItem('wave_session_active');
        }
        localStorage.setItem('wave_user', JSON.stringify(this._sanitizeUserForStorage(data.user)));

        AppState.user = data.user;
        AppState.isAuthenticated = true;

        if (typeof Lyrics !== 'undefined' && typeof Lyrics.syncWithCurrentUser === 'function') {
            Lyrics.syncWithCurrentUser();
        }
        if (typeof PairManager !== 'undefined' && typeof PairManager.onAuthChanged === 'function') {
            PairManager.onAuthChanged(true);
        }
        if (typeof CastManager !== 'undefined' && typeof CastManager.onAuthChanged === 'function') {
            CastManager.onAuthChanged(true);
        }
    },

    _refreshPromise: null,

    hasSession() {
        return Boolean(AppState.isAuthenticated && this._hasStoredSessionMarker());
    },

    async refreshToken() {
        const refreshToken = localStorage.getItem('wave_refresh_token');
        const hasCookieSession = localStorage.getItem('wave_session_active') === '1';
        if (!refreshToken && !hasCookieSession) {
            if (AppState.isAuthenticated || this._hasStoredSessionMarker()) {
                this.logout();
            }
            return false;
        }

        if (this._refreshPromise) {
            return this._refreshPromise;
        }

        this._refreshPromise = (async () => {
            try {
                const creds = API.baseUrl ? 'include' : 'same-origin';
                const response = await fetch(`${API.baseUrl || ''}/api/auth/refresh`, {
                    method: 'POST',
                    credentials: creds,
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(refreshToken ? { refresh_token: refreshToken } : {}),
                });

                if (response.ok) {
                    const data = await response.json();
                    this.saveSession(data);
                    return true;
                } else {
                    this.logout();
                    return false;
                }
            } catch (error) {
                console.error('Token refresh network error:', error);
                return false;
            } finally {
                this._refreshPromise = null;
            }
        })();

        return this._refreshPromise;
    },

    logout() {
        const refreshToken = localStorage.getItem('wave_refresh_token');
        const hasCookieSession = localStorage.getItem('wave_session_active') === '1';
        const wasAuthenticated = Boolean(
            AppState.isAuthenticated || refreshToken || this._hasStoredSessionMarker()
        );
        if (refreshToken || hasCookieSession || this._accessToken) {
            const headers = (typeof API !== 'undefined' && typeof API.getHeaders === 'function')
                ? API.getHeaders()
                : { 'Content-Type': 'application/json' };
            const creds = (typeof API !== 'undefined' && API.baseUrl) ? 'include' : 'same-origin';
            fetch(`${API.baseUrl || ''}/api/auth/logout`, {
                method: 'POST',
                credentials: creds,
                headers,
                body: JSON.stringify(refreshToken ? { refresh_token: refreshToken } : {}),
            }).catch(() => {});
        }

        this._accessToken = null;
        localStorage.removeItem('wave_access_token');
        localStorage.removeItem('wave_refresh_token');
        localStorage.removeItem('wave_session_active');
        localStorage.removeItem('wave_user');
        localStorage.removeItem('wave_liked_tracks');
        localStorage.removeItem('wave_extract_history');
        if (typeof sessionStorage !== 'undefined') {
            try {
                sessionStorage.removeItem('wave_last_search_query');
                sessionStorage.removeItem('wave_last_search_results');
                sessionStorage.removeItem('wave_active_page');
                sessionStorage.removeItem('wave_pending_pair_scan');
            } catch (e) {}
        }

        AppState.user = null;
        AppState.isAuthenticated = false;
        this._hasSyncedHistory = false;

        const nameEl = document.getElementById('user-display-name');
        if (nameEl) nameEl.textContent = 'Guest';
        const topAvatarCircleEl = document.querySelector('#top-user-avatar .user-avatar-circle');
        if (topAvatarCircleEl && typeof document !== 'undefined' && typeof document.createElement === 'function') {
            const initialSpan = document.createElement('span');
            initialSpan.id = 'top-user-initial';
            initialSpan.textContent = 'W';
            topAvatarCircleEl.replaceChildren(initialSpan);
        }

        if (typeof Providers !== 'undefined') {
            Providers.servers = [];
            Providers.streamToken = '';
            if (typeof Providers.closeModal === 'function') Providers.closeModal();
            if (typeof Providers.renderProvidersList === 'function') Providers.renderProvidersList();
        }

        if (typeof resetRecentlyPlayedCache === 'function') {
            resetRecentlyPlayedCache();
        }
        if (typeof resetSearchHistoryCache === 'function') {
            resetSearchHistoryCache();
        }
        if (typeof loadSearchHistory === 'function') {
            loadSearchHistory(true);
        }
        if (typeof loadHomeRecentlyPlayed === 'function') {
            loadHomeRecentlyPlayed(true);
        }
        if (typeof loadFeaturedArtists === 'function') {
            loadFeaturedArtists();
        }
        if (typeof Library !== 'undefined') {
            Library.playlists = [];
            Library.likedTracks = [];
            Library.historyTracks = [];
            Library._playlistsCacheTime = 0;
            Library.lastImportedPlaylist = null;
            if (typeof Library.closeImportPlaylistDrawer === 'function') {
                Library.closeImportPlaylistDrawer();
            }
            if (typeof Library.closePlaylistAddDrawer === 'function') {
                Library.closePlaylistAddDrawer();
            }
            if (typeof Library.closePlaylistMoreMenu === 'function') {
                Library.closePlaylistMoreMenu();
            }
            if (typeof Library.renderPlaylistsGrid === 'function') {
                Library.renderPlaylistsGrid(document.getElementById('playlists-page-content'));
            }
        }
        if (typeof Extract !== 'undefined') {
            Extract._historyRequestSeq += 1;
            Extract._isLoadingHistory = false;
            Extract._historyCache = [];
            Extract.currentExtractedTrack = null;
            const extractResult = document.getElementById('extract-result');
            if (extractResult) {
                extractResult.innerHTML = '';
                extractResult.classList.add('hidden');
            }
            if (typeof Extract._renderHistoryList === 'function') {
                Extract._renderHistoryList([]);
            }
        }

        document.getElementById('profile-dropdown')?.classList.add('hidden');
        document.getElementById('top-user-avatar')?.setAttribute('aria-expanded', 'false');

        if (typeof Lyrics !== 'undefined') {
            if (typeof Lyrics.closeFontDropdown === 'function') Lyrics.closeFontDropdown();
            if (typeof Lyrics.syncWithCurrentUser === 'function') Lyrics.syncWithCurrentUser();
        }
        if (typeof PairManager !== 'undefined' && typeof PairManager.onAuthChanged === 'function') {
            PairManager.onAuthChanged(false);
        }
        if (typeof CastManager !== 'undefined' && typeof CastManager.onAuthChanged === 'function') {
            CastManager.onAuthChanged(false);
        }
        if (typeof Player !== 'undefined' && typeof Player.resetSessionState === 'function') {
            Player.resetSessionState();
        }

        this.showAuthModal();
        if (typeof HeroScenes !== 'undefined' && typeof HeroScenes.applySceneToUI === 'function') {
            HeroScenes.applySceneToUI(undefined, { allowSceneSwap: true });
        }
        if (wasAuthenticated) {
            showToast('Logged out', 'info');
        }
    },

    showAuthModal() {
        this.resetAuthModalView();
        document.getElementById('auth-overlay')?.classList.remove('hidden');
    },

    showApp() {
        this.resetAuthModalView();
        document.getElementById('auth-overlay')?.classList.add('hidden');
    },

    updateUI() {
        const user = AppState.user;
        if (!user) return;

        const displayName = user.display_name || user.username || 'User';
        const nameEl = document.getElementById('user-display-name');
        if (nameEl) {
            nameEl.textContent = displayName;
        }

        const topAvatarCircleEl = document.querySelector('#top-user-avatar .user-avatar-circle');
        const topInitialEl = document.getElementById('top-user-initial');
        if (topAvatarCircleEl && typeof user.avatar_url === 'string' && /^https?:\/\//i.test(user.avatar_url.trim())) {
            const avatarImg = document.createElement('img');
            avatarImg.src = user.avatar_url.trim();
            avatarImg.alt = 'Avatar';
            avatarImg.style.cssText = 'width:100%;height:100%;object-fit:cover;border-radius:50%;';
            topAvatarCircleEl.replaceChildren(avatarImg);
        } else if (topInitialEl) {
            topInitialEl.textContent = displayName.trim().charAt(0).toUpperCase() || 'W';
        }
        if (typeof HeroScenes !== 'undefined' && typeof HeroScenes.applySceneToUI === 'function') {
            HeroScenes.applySceneToUI();
        }
    },

    _hasSyncedHistory: false,

    async syncAndRefreshRecentlyPlayed() {
        const uploadedGuestHistory = await this.syncLocalHistoryToCloud();
        if (typeof loadHomeRecentlyPlayed === 'function') {
            await loadHomeRecentlyPlayed(Boolean(uploadedGuestHistory));
        }
        if (typeof loadFeaturedArtists === 'function') {
            loadFeaturedArtists();
        }
    },

    // Sync guest-only played tracks to MongoDB Atlas once upon login/session restore
    async syncLocalHistoryToCloud(force = false) {
        if (this._hasSyncedHistory && !force) return false;
        this._hasSyncedHistory = true;

        try {
            const raw = localStorage.getItem('wave_recently_played_guest');
            if (!raw) return false;
            const list = JSON.parse(raw);
            if (!Array.isArray(list) || list.length === 0) return false;

            const entries = list.slice(0, 10).map(t => ({
                video_id: t.video_id,
                title: t.title || t.track_name || '',
                artist: /^unknown(\s+artist)?$/i.test(String(t.artist || '').trim()) ? '' : (t.artist || ''),
                thumbnail: t.thumbnail || t.album_art || '',
                duration: parseInt(t.duration, 10) || 0,
                movie: t.movie || '',
                language: t.language || '',
                subtitle: t.subtitle || ''
            })).filter(e => e.video_id);

            if (entries.length === 0) return false;

            const res = await API.post('/api/history/batch', { entries });
            if (res) {
                localStorage.removeItem('wave_recently_played_guest');
                return true;
            }
            return false;
        } catch {
            this._hasSyncedHistory = false;
            return false;
        }
    }
};

window.Auth = Auth;
