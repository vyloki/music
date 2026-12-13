/**
 * Wave — Authentication Module
 * Handles login, registration, token management, session state,
 * and syncs guest history to MongoDB Atlas upon login.
 */

const Auth = {
    init() {
        const token = localStorage.getItem('wave_access_token');
        const userData = localStorage.getItem('wave_user');

        if (token && userData) {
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

    async refreshUserProfile() {
        if (!this.hasSession() || !AppState.user?.id) return;
        const targetUserId = String(AppState.user.id);
        try {
            const freshUser = await API.get('/api/auth/me');
            if (freshUser && freshUser.id && AppState.isAuthenticated && AppState.user?.id && String(AppState.user.id) === targetUserId) {
                AppState.user = freshUser;
                try {
                    localStorage.setItem('wave_user', JSON.stringify(freshUser));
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

        // Toggle between login/register
        document.getElementById('show-register')?.addEventListener('click', (e) => {
            e.preventDefault();
            document.getElementById('login-form')?.classList.add('hidden');
            document.getElementById('register-form')?.classList.remove('hidden');
            document.getElementById('login-error')?.classList.add('hidden');
            document.getElementById('register-error')?.classList.add('hidden');
        });

        document.getElementById('show-login')?.addEventListener('click', (e) => {
            e.preventDefault();
            document.getElementById('register-form')?.classList.add('hidden');
            document.getElementById('login-form')?.classList.remove('hidden');
            document.getElementById('login-error')?.classList.add('hidden');
            document.getElementById('register-error')?.classList.add('hidden');
        });

        // Logout
        document.getElementById('btn-logout')?.addEventListener('click', () => {
            this.logout();
        });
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
                if (typeof Library !== 'undefined') {
                    Library.loadPlaylistsNav(true);
                    if (AppState.currentPage === 'library') {
                        Library.renderTabContent();
                    }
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

                if (typeof Library !== 'undefined') {
                    Library.loadPlaylistsNav(true);
                    if (AppState.currentPage === 'library') {
                        Library.renderTabContent();
                    }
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
        localStorage.setItem('wave_access_token', data.access_token);
        localStorage.setItem('wave_refresh_token', data.refresh_token);
        localStorage.setItem('wave_user', JSON.stringify(data.user));

        AppState.user = data.user;
        AppState.isAuthenticated = true;

        if (typeof Lyrics !== 'undefined' && typeof Lyrics.syncWithCurrentUser === 'function') {
            Lyrics.syncWithCurrentUser();
        }
        if (typeof PairManager !== 'undefined' && typeof PairManager.onAuthChanged === 'function') {
            PairManager.onAuthChanged(true);
        }
    },

    _refreshPromise: null,

    hasSession() {
        return Boolean(AppState.isAuthenticated && localStorage.getItem('wave_access_token'));
    },

    async refreshToken() {
        const refreshToken = localStorage.getItem('wave_refresh_token');
        if (!refreshToken) {
            if (AppState.isAuthenticated || localStorage.getItem('wave_access_token')) {
                this.logout();
            }
            return false;
        }

        if (this._refreshPromise) {
            return this._refreshPromise;
        }

        this._refreshPromise = (async () => {
            try {
                const response = await fetch(`${API.baseUrl || ''}/api/auth/refresh`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ refresh_token: refreshToken }),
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
        const wasAuthenticated = Boolean(
            AppState.isAuthenticated || refreshToken || localStorage.getItem('wave_access_token')
        );
        if (refreshToken) {
            fetch(`${API.baseUrl || ''}/api/auth/logout`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ refresh_token: refreshToken }),
            }).catch(() => {});
        }

        localStorage.removeItem('wave_access_token');
        localStorage.removeItem('wave_refresh_token');
        localStorage.removeItem('wave_user');

        AppState.user = null;
        AppState.isAuthenticated = false;
        this._hasSyncedHistory = false;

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
        document.getElementById('auth-overlay')?.classList.remove('hidden');
    },

    showApp() {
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
