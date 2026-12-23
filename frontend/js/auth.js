/**
 * Wave — Authentication Module
 * Handles login, registration, token management, session state,
 * and syncs guest history to MongoDB Atlas upon login.
 */

const Auth = {
    _eventsBound: false,
    _accessToken: null,
    _initRefreshPromise: null,
    _authChannel: null,
    _lastCrossTabRefreshAt: 0,
    _pendingRegisterPayload: null,
    _pendingResetEmail: '',
    _otpCooldownTimers: {},
    _passwordToggleConfig: {
        'toggle-login-password': 'login-password',
        'toggle-register-password': 'register-password',
        'toggle-reset-password': 'reset-new-password',
        'toggle-provider-secret': 'provider-secret-input',
    },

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
                const needsCookieRefresh = (
                    !this._accessToken &&
                    !localStorage.getItem('wave_access_token') &&
                    localStorage.getItem('wave_session_active') === '1'
                );
                if (needsCookieRefresh) {
                    const refreshTask = this.refreshToken().then((ok) => {
                        if (this._initRefreshPromise === refreshTask) {
                            this._initRefreshPromise = null;
                        }
                        if (!ok) return false;
                        // saveSession() already triggered Lyrics, PairManager, and CastManager sync.
                        this.syncAndRefreshRecentlyPlayed();
                        this.refreshUserProfile();
                        return true;
                    }).catch(() => false).finally(() => {
                        if (this._initRefreshPromise === refreshTask) {
                            this._initRefreshPromise = null;
                        }
                    });
                    this._initRefreshPromise = refreshTask;
                } else {
                    this.syncAndRefreshRecentlyPlayed();
                    if (typeof Lyrics !== 'undefined' && typeof Lyrics.syncWithCurrentUser === 'function') {
                        Lyrics.syncWithCurrentUser();
                    }
                    this.refreshUserProfile();
                }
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
        this._initCrossTabSync();
    },

    _initCrossTabSync() {
        if (this._authChannel || typeof BroadcastChannel === 'undefined') return;
        try {
            const channel = new BroadcastChannel('wave_auth');
            channel.onmessage = (event) => {
                const msg = event?.data;
                if (!msg || !msg.type) return;
                if (msg.type === 'logout') {
                    this.logout({ fromBroadcast: true });
                } else if (msg.type === 'refresh' || msg.type === 'login') {
                    if (msg.type === 'refresh') {
                        this._lastCrossTabRefreshAt = Date.now();
                    }
                    if (msg.user && typeof msg.user === 'object') {
                        AppState.user = msg.user;
                        AppState.isAuthenticated = true;
                        this.showApp();
                        this.updateUI();
                    }
                }
            };
            this._authChannel = channel;
        } catch (e) {}
    },

    _broadcastAuthEvent(type, extra = {}) {
        if (!this._authChannel) return;
        try {
            this._authChannel.postMessage({ type, ts: Date.now(), ...extra });
        } catch (e) {}
    },

    clearSensitiveInputs() {
        if (typeof document === 'undefined') return;
        for (const formId of [
            'login-form',
            'register-form',
            'register-otp-form',
            'forgot-password-form',
            'reset-password-form',
            'provider-add-form',
        ]) {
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
            'register-otp-code',
            'forgot-email',
            'reset-otp-code',
            'reset-new-password',
            'provider-username-input',
            'provider-secret-input',
        ]) {
            const el = document.getElementById(inputId);
            if (el) {
                el.value = '';
                if (typeof el.defaultValue === 'string') {
                    el.defaultValue = '';
                }
                el.classList?.remove('input-invalid');
                el.removeAttribute?.('aria-invalid');
            }
        }
        for (const errId of [
            'login-error',
            'register-error',
            'register-otp-error',
            'forgot-error',
            'reset-error',
        ]) {
            const errEl = document.getElementById(errId);
            if (errEl) {
                errEl.textContent = '';
                errEl.classList?.add('hidden');
            }
        }
        this.resetPasswordVisibility();
    },

    _setPasswordVisibility(btn, visible) {
        if (typeof document === 'undefined' || !btn) return;
        const targetId = btn.dataset?.passwordTarget || btn.getAttribute?.('data-password-target') || this._passwordToggleConfig[btn.id];
        const input = targetId ? document.getElementById(targetId) : null;
        if (input) {
            input.type = visible ? 'text' : 'password';
        }
        const isProviderSecret = targetId === 'provider-secret-input';
        const label = isProviderSecret
            ? (visible ? 'Hide password or token' : 'Show password or token')
            : (visible ? 'Hide password' : 'Show password');
        btn.setAttribute?.('aria-pressed', visible ? 'true' : 'false');
        btn.setAttribute?.('aria-label', label);
        btn.setAttribute?.('title', label);

        const eyeEl = btn.querySelector?.('.icon-eye');
        const eyeOffEl = btn.querySelector?.('.icon-eye-off');
        if (visible) {
            eyeEl?.classList?.add('hidden');
            eyeOffEl?.classList?.remove('hidden');
        } else {
            eyeEl?.classList?.remove('hidden');
            eyeOffEl?.classList?.add('hidden');
        }
    },

    resetPasswordVisibility(targetIds = null) {
        if (typeof document === 'undefined') return;
        const filterSet = Array.isArray(targetIds) ? new Set(targetIds) : null;
        for (const [toggleId, inputId] of Object.entries(this._passwordToggleConfig)) {
            if (filterSet && !filterSet.has(inputId)) continue;
            const btn = document.getElementById(toggleId);
            if (btn) {
                this._setPasswordVisibility(btn, false);
            } else {
                const input = document.getElementById(inputId);
                if (input) input.type = 'password';
            }
        }
    },

    _isValidEmail(email) {
        return /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(String(email || '').trim());
    },

    _clearFieldErrors(formEl) {
        const inputs = formEl?.querySelectorAll?.('input');
        if (!inputs) return;
        for (const input of inputs) {
            input.classList?.remove('input-invalid');
            input.removeAttribute?.('aria-invalid');
        }
    },

    _showFormError(errorEl, message, invalidInput = null) {
        if (errorEl) {
            errorEl.textContent = message;
            errorEl.classList?.remove('hidden');
        }
        if (invalidInput) {
            invalidInput.classList?.add('input-invalid');
            invalidInput.setAttribute?.('aria-invalid', 'true');
            if (typeof invalidInput.focus === 'function') {
                try {
                    invalidInput.focus({ preventScroll: true });
                } catch {
                    invalidInput.focus();
                }
            }
        }
    },

    _showAuthForm(activeFormId) {
        if (typeof document === 'undefined') return;
        for (const formId of [
            'login-form',
            'register-form',
            'register-otp-form',
            'forgot-password-form',
            'reset-password-form',
        ]) {
            const formEl = document.getElementById(formId);
            if (!formEl || !formEl.classList) continue;
            if (formId === activeFormId) {
                formEl.classList.remove('hidden');
            } else {
                formEl.classList.add('hidden');
            }
        }
    },

    _clearPendingAuthState() {
        this._pendingRegisterPayload = null;
        this._pendingResetEmail = '';
        for (const key of Object.keys(this._otpCooldownTimers || {})) {
            if (typeof clearInterval === 'function') {
                clearInterval(this._otpCooldownTimers[key]);
            }
            delete this._otpCooldownTimers[key];
        }
    },

    _startResendCooldown(btnId, seconds = 30) {
        if (typeof document === 'undefined') return;
        const btn = document.getElementById(btnId);
        if (!btn) return;
        if (this._otpCooldownTimers[btnId] && typeof clearInterval === 'function') {
            clearInterval(this._otpCooldownTimers[btnId]);
        }
        let remaining = seconds;
        btn.disabled = true;
        btn.textContent = `Resend code (${remaining}s)`;
        if (typeof setInterval !== 'function') return;
        this._otpCooldownTimers[btnId] = setInterval(() => {
            remaining -= 1;
            if (remaining <= 0) {
                clearInterval(this._otpCooldownTimers[btnId]);
                delete this._otpCooldownTimers[btnId];
                btn.disabled = false;
                btn.textContent = 'Resend code';
            } else {
                btn.textContent = `Resend code (${remaining}s)`;
            }
        }, 1000);
    },

    resetAuthModalView() {
        this.clearSensitiveInputs();
        this._clearPendingAuthState();
        this._showAuthForm('login-form');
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
            const prevPairCode = AppState.user?.pair_code || '';
            const freshUser = await API.get('/api/auth/me');
            if (freshUser && freshUser.id && AppState.isAuthenticated && AppState.user?.id && String(AppState.user.id) === targetUserId) {
                const pairCodeChanged = Boolean(freshUser.pair_code && freshUser.pair_code !== prevPairCode);
                AppState.user = freshUser;
                try {
                    localStorage.setItem('wave_user', JSON.stringify(this._sanitizeUserForStorage(freshUser)));
                } catch (e) {}
                this.updateUI();
                if (typeof Lyrics !== 'undefined' && typeof Lyrics.syncWithCurrentUser === 'function') {
                    Lyrics.syncWithCurrentUser();
                }
                if (pairCodeChanged && typeof PairManager !== 'undefined' && typeof PairManager.onAuthChanged === 'function') {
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

        // Register OTP verification form
        document.getElementById('register-otp-form')?.addEventListener('submit', (e) => {
            e.preventDefault();
            this.verifyRegisterOtp();
        });

        // Forgot password form
        document.getElementById('forgot-password-form')?.addEventListener('submit', (e) => {
            e.preventDefault();
            this.requestPasswordReset();
        });

        // Reset password form
        document.getElementById('reset-password-form')?.addEventListener('submit', (e) => {
            e.preventDefault();
            this.confirmPasswordReset();
        });

        // Clear app-themed validation state as user edits any auth input
        for (const [formId, errorId] of [
            ['login-form', 'login-error'],
            ['register-form', 'register-error'],
            ['register-otp-form', 'register-otp-error'],
            ['forgot-password-form', 'forgot-error'],
            ['reset-password-form', 'reset-error'],
        ]) {
            document.getElementById(formId)?.addEventListener('input', (e) => {
                const target = e?.target;
                target?.classList?.remove('input-invalid');
                target?.removeAttribute?.('aria-invalid');
                const errEl = document.getElementById(errorId);
                errEl?.classList?.add('hidden');
            });
        }

        // Toggle between login/register/forgot/reset (scrub sensitive inputs on every switch)
        document.getElementById('show-register')?.addEventListener('click', (e) => {
            e.preventDefault();
            this.clearSensitiveInputs();
            this._clearPendingAuthState();
            this._showAuthForm('register-form');
        });

        document.getElementById('show-login')?.addEventListener('click', (e) => {
            e.preventDefault();
            this.clearSensitiveInputs();
            this._clearPendingAuthState();
            this._showAuthForm('login-form');
        });

        document.getElementById('show-forgot-password')?.addEventListener('click', (e) => {
            e.preventDefault();
            const loginEmail = document.getElementById('login-email')?.value?.trim() || '';
            this.clearSensitiveInputs();
            this._clearPendingAuthState();
            const forgotEmailInput = document.getElementById('forgot-email');
            if (forgotEmailInput && loginEmail) {
                forgotEmailInput.value = loginEmail;
            }
            this._showAuthForm('forgot-password-form');
            forgotEmailInput?.focus?.();
        });

        document.getElementById('back-to-register')?.addEventListener('click', (e) => {
            e.preventDefault();
            const pending = this._pendingRegisterPayload;
            this.clearSensitiveInputs();
            this._clearPendingAuthState();
            if (pending) {
                const userEl = document.getElementById('register-username');
                const emailEl = document.getElementById('register-email');
                if (userEl) userEl.value = pending.username || '';
                if (emailEl) emailEl.value = pending.email || '';
            }
            this._showAuthForm('register-form');
        });

        document.getElementById('back-to-login-from-forgot')?.addEventListener('click', (e) => {
            e.preventDefault();
            this.resetAuthModalView();
        });

        document.getElementById('back-to-login-from-reset')?.addEventListener('click', (e) => {
            e.preventDefault();
            this.resetAuthModalView();
        });

        document.getElementById('resend-register-otp-btn')?.addEventListener('click', () => {
            this.resendRegisterOtp();
        });

        document.getElementById('resend-reset-otp-btn')?.addEventListener('click', () => {
            this.resendResetOtp();
        });

        // Password visibility toggles (show/hide)
        for (const [toggleId, inputId] of Object.entries(this._passwordToggleConfig)) {
            const toggleBtn = document.getElementById(toggleId);
            toggleBtn?.addEventListener('click', (e) => {
                e?.preventDefault?.();
                const input = document.getElementById(inputId);
                if (!input) return;
                const nextVisible = input.type === 'password';
                this._setPasswordVisibility(toggleBtn, nextVisible);
                if (typeof input.focus === 'function') {
                    try {
                        input.focus({ preventScroll: true });
                    } catch {
                        input.focus();
                    }
                    if (typeof input.setSelectionRange === 'function' && typeof input.value === 'string') {
                        const len = input.value.length;
                        try {
                            input.setSelectionRange(len, len);
                        } catch {}
                    }
                }
            });
        }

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
        const emailInput = document.getElementById('login-email');
        const passwordInput = document.getElementById('login-password');
        const email = emailInput.value.trim();
        const password = passwordInput.value;
        const errorEl = document.getElementById('login-error');
        const btn = document.getElementById('login-btn');

        this._clearFieldErrors(document.getElementById('login-form'));
        errorEl.classList.add('hidden');

        if (!email) {
            this._showFormError(errorEl, 'Please enter your email address.', emailInput);
            return;
        }
        if (!this._isValidEmail(email)) {
            this._showFormError(errorEl, 'Please enter a valid email address.', emailInput);
            return;
        }
        if (!password) {
            this._showFormError(errorEl, 'Please enter your password.', passwordInput);
            return;
        }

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
                const hasGuestHistory = Boolean(localStorage.getItem('wave_recently_played_guest'));
                if (hasGuestHistory) {
                    await this.syncLocalHistoryToCloud(true);
                } else {
                    this._hasSyncedHistory = true;
                }
                if (typeof loadSearchHistory === 'function') {
                    loadSearchHistory(true);
                }
                showToast(`Welcome back, ${data.user.display_name || data.user.username}!`, 'success');

                // Refresh library & home without blocking Recently Played / song cards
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
                if (typeof initHomeFeed === 'function') {
                    initHomeFeed();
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

    async _completeAuthSuccess(data, welcomeMessage) {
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
        const hasGuestHistory = Boolean(localStorage.getItem('wave_recently_played_guest'));
        if (hasGuestHistory) {
            await this.syncLocalHistoryToCloud(true);
        } else {
            this._hasSyncedHistory = true;
        }
        if (typeof loadSearchHistory === 'function') {
            loadSearchHistory(true);
        }
        showToast(welcomeMessage, 'success');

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
        if (typeof initHomeFeed === 'function') {
            initHomeFeed();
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
    },

    async register() {
        const usernameInput = document.getElementById('register-username');
        const emailInput = document.getElementById('register-email');
        const passwordInput = document.getElementById('register-password');
        const username = usernameInput.value.trim();
        const email = emailInput.value.trim();
        const password = passwordInput.value;
        const errorEl = document.getElementById('register-error');
        const btn = document.getElementById('register-btn');

        this._clearFieldErrors(document.getElementById('register-form'));
        errorEl.classList.add('hidden');

        if (!username) {
            this._showFormError(errorEl, 'Please enter a username.', usernameInput);
            return;
        }
        if (username.length < 3 || username.length > 30) {
            this._showFormError(errorEl, 'Username must be between 3 and 30 characters.', usernameInput);
            return;
        }
        if (!/^[a-zA-Z0-9_]+$/.test(username)) {
            this._showFormError(errorEl, 'Username can only contain letters, numbers, and underscores.', usernameInput);
            return;
        }
        if (!email) {
            this._showFormError(errorEl, 'Please enter your email address.', emailInput);
            return;
        }
        if (!this._isValidEmail(email)) {
            this._showFormError(errorEl, 'Please enter a valid email address.', emailInput);
            return;
        }
        if (!password) {
            this._showFormError(errorEl, 'Please enter a password.', passwordInput);
            return;
        }
        if (password.length < 6) {
            this._showFormError(errorEl, `Password must be at least 6 characters (currently ${password.length}).`, passwordInput);
            return;
        }
        if (password.length > 128) {
            this._showFormError(errorEl, 'Password must be 128 characters or fewer.', passwordInput);
            return;
        }

        btn.textContent = 'Sending verification code...';
        btn.disabled = true;

        try {
            const data = await API.post('/api/auth/register/send-otp', {
                username,
                email,
                password,
            });

            if (data && data.access_token) {
                await this._completeAuthSuccess(
                    data,
                    `Welcome to Wave, ${data.user.display_name || data.user.username}!`
                );
            } else if (data && data.otp_required) {
                this._pendingRegisterPayload = { username, email, password };
                const pwdInput = document.getElementById('register-password');
                if (pwdInput) pwdInput.value = '';
                this.resetPasswordVisibility(['register-password']);
                const emailDisp = document.getElementById('register-otp-email-display');
                if (emailDisp) emailDisp.textContent = data.email || email;
                const otpInput = document.getElementById('register-otp-code');
                if (otpInput) otpInput.value = '';
                const otpErr = document.getElementById('register-otp-error');
                if (otpErr) {
                    otpErr.textContent = '';
                    otpErr.classList.add('hidden');
                }
                this._showAuthForm('register-otp-form');
                this._startResendCooldown('resend-register-otp-btn', 30);
                otpInput?.focus?.();
                showToast('Verification email sent. Please check your inbox and spam folder.', 'success', 5000);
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

    async verifyRegisterOtp() {
        const otpInput = document.getElementById('register-otp-code');
        const otpCode = (otpInput?.value || '').trim();
        const email = this._pendingRegisterPayload?.email || document.getElementById('register-otp-email-display')?.textContent?.trim() || '';
        const errorEl = document.getElementById('register-otp-error');
        const btn = document.getElementById('register-otp-btn');

        this._clearFieldErrors(document.getElementById('register-otp-form'));
        errorEl?.classList?.add('hidden');
        if (!/^\d{6}$/.test(otpCode)) {
            this._showFormError(errorEl, 'Please enter the 6-digit verification code.', otpInput);
            return;
        }

        if (btn) {
            btn.textContent = 'Verifying...';
            btn.disabled = true;
        }

        try {
            const data = await API.post('/api/auth/register/verify-otp', {
                email,
                otp_code: otpCode,
            });
            if (data && data.access_token) {
                await this._completeAuthSuccess(
                    data,
                    `Welcome to Wave, ${data.user.display_name || data.user.username}!`
                );
            }
        } catch (error) {
            let msg = error.message || 'Verification failed';
            if (msg.includes('Failed to fetch') || msg.includes('NetworkError')) {
                msg = 'Cannot connect to server. Please verify the Python backend is running.';
            }
            if (errorEl) {
                errorEl.textContent = msg;
                errorEl.classList.remove('hidden');
            }
        } finally {
            if (btn) {
                btn.textContent = 'Verify & Create Account';
                btn.disabled = false;
            }
        }
    },

    async resendRegisterOtp() {
        const pending = this._pendingRegisterPayload;
        const errorEl = document.getElementById('register-otp-error');
        if (!pending) {
            this._showAuthForm('register-form');
            return;
        }
        errorEl?.classList?.add('hidden');
        try {
            await API.post('/api/auth/register/send-otp', pending);
            this._startResendCooldown('resend-register-otp-btn', 30);
            showToast('A new verification email was sent. Please check your inbox and spam folder.', 'success', 5000);
        } catch (error) {
            if (errorEl) {
                errorEl.textContent = error.message || 'Unable to resend verification code';
                errorEl.classList.remove('hidden');
            }
        }
    },

    async requestPasswordReset() {
        const emailInput = document.getElementById('forgot-email');
        const email = (emailInput?.value || '').trim();
        const errorEl = document.getElementById('forgot-error');
        const btn = document.getElementById('forgot-submit-btn');

        this._clearFieldErrors(document.getElementById('forgot-password-form'));
        errorEl?.classList?.add('hidden');
        if (!email) {
            this._showFormError(errorEl, 'Please enter your email address.', emailInput);
            return;
        }
        if (!this._isValidEmail(email)) {
            this._showFormError(errorEl, 'Please enter a valid email address.', emailInput);
            return;
        }

        if (btn) {
            btn.textContent = 'Sending code...';
            btn.disabled = true;
        }

        try {
            await API.post('/api/auth/forgot-password', { email });
            this._pendingResetEmail = email;
            const disp = document.getElementById('reset-email-display');
            if (disp) disp.textContent = email;
            const otpInput = document.getElementById('reset-otp-code');
            const newPwdInput = document.getElementById('reset-new-password');
            if (otpInput) otpInput.value = '';
            if (newPwdInput) newPwdInput.value = '';
            this.resetPasswordVisibility(['reset-new-password']);
            const resetErr = document.getElementById('reset-error');
            if (resetErr) {
                resetErr.textContent = '';
                resetErr.classList.add('hidden');
            }
            this._showAuthForm('reset-password-form');
            this._startResendCooldown('resend-reset-otp-btn', 30);
            otpInput?.focus?.();
            showToast('If an account exists, a reset code has been sent', 'info');
        } catch (error) {
            let msg = error.message || 'Unable to send reset code';
            if (msg.includes('Failed to fetch') || msg.includes('NetworkError')) {
                msg = 'Cannot connect to server. Please verify the Python backend is running.';
            }
            if (errorEl) {
                errorEl.textContent = msg;
                errorEl.classList.remove('hidden');
            }
        } finally {
            if (btn) {
                btn.textContent = 'Send Reset Code';
                btn.disabled = false;
            }
        }
    },

    async resendResetOtp() {
        const email = this._pendingResetEmail || document.getElementById('reset-email-display')?.textContent?.trim() || '';
        const errorEl = document.getElementById('reset-error');
        if (!email) {
            this._showAuthForm('forgot-password-form');
            return;
        }
        errorEl?.classList?.add('hidden');
        try {
            await API.post('/api/auth/forgot-password', { email });
            this._startResendCooldown('resend-reset-otp-btn', 30);
            showToast('Reset code sent if the account exists', 'info');
        } catch (error) {
            if (errorEl) {
                errorEl.textContent = error.message || 'Unable to resend reset code';
                errorEl.classList.remove('hidden');
            }
        }
    },

    async confirmPasswordReset() {
        const email = this._pendingResetEmail || document.getElementById('reset-email-display')?.textContent?.trim() || '';
        const otpInput = document.getElementById('reset-otp-code');
        const newPasswordInput = document.getElementById('reset-new-password');
        const otpCode = (otpInput?.value || '').trim();
        const newPassword = newPasswordInput?.value || '';
        const errorEl = document.getElementById('reset-error');
        const btn = document.getElementById('reset-submit-btn');

        this._clearFieldErrors(document.getElementById('reset-password-form'));
        errorEl?.classList?.add('hidden');
        if (!/^\d{6}$/.test(otpCode)) {
            this._showFormError(errorEl, 'Please enter the 6-digit reset code.', otpInput);
            return;
        }
        if (newPassword.length < 6) {
            this._showFormError(errorEl, `Password must be at least 6 characters (currently ${newPassword.length}).`, newPasswordInput);
            return;
        }
        if (newPassword.length > 128) {
            this._showFormError(errorEl, 'Password must be 128 characters or fewer.', newPasswordInput);
            return;
        }

        if (btn) {
            btn.textContent = 'Resetting password...';
            btn.disabled = true;
        }

        try {
            await API.post('/api/auth/reset-password', {
                email,
                otp_code: otpCode,
                new_password: newPassword,
            });
            this.resetAuthModalView();
            const loginEmail = document.getElementById('login-email');
            if (loginEmail && email) loginEmail.value = email;
            document.getElementById('login-password')?.focus?.();
            showToast('Password reset successfully. Please sign in.', 'success');
        } catch (error) {
            let msg = error.message || 'Password reset failed';
            if (msg.includes('Failed to fetch') || msg.includes('NetworkError')) {
                msg = 'Cannot connect to server. Please verify the Python backend is running.';
            }
            if (errorEl) {
                errorEl.textContent = msg;
                errorEl.classList.remove('hidden');
            }
        } finally {
            if (btn) {
                btn.textContent = 'Reset Password';
                btn.disabled = false;
            }
        }
    },

    saveSession(data, options = {}) {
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
        const safeUser = this._sanitizeUserForStorage(data.user);
        localStorage.setItem('wave_user', JSON.stringify(safeUser));

        AppState.user = data.user;
        AppState.isAuthenticated = true;

        if (!options.silentBroadcast) {
            this._broadcastAuthEvent(options.broadcastType || 'login', { user: safeUser });
        }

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

        const performRefresh = async () => {
            try {
                // Re-read latest refresh token in case another tab rotated it while waiting for the lock
                const latestRefreshToken = localStorage.getItem('wave_refresh_token');
                const latestCookieSession = localStorage.getItem('wave_session_active') === '1';
                if (!latestRefreshToken && !latestCookieSession) {
                    return false;
                }
                const creds = API.baseUrl ? 'include' : 'same-origin';
                const response = await fetch(`${API.baseUrl || ''}/api/auth/refresh`, {
                    method: 'POST',
                    credentials: creds,
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(latestRefreshToken ? { refresh_token: latestRefreshToken } : {}),
                });

                if (response.ok) {
                    const data = await response.json();
                    this._lastCrossTabRefreshAt = Date.now();
                    this.saveSession(data, { broadcastType: 'refresh' });
                    return true;
                } else {
                    this.logout();
                    return false;
                }
            } catch (error) {
                console.error('Token refresh network error:', error);
                return false;
            }
        };

        this._refreshPromise = (async () => {
            try {
                if (typeof navigator !== 'undefined' && navigator.locks && typeof navigator.locks.request === 'function') {
                    return await navigator.locks.request('wave_auth_refresh', async () => {
                        return await performRefresh();
                    });
                }
                return await performRefresh();
            } finally {
                this._refreshPromise = null;
            }
        })();

        return this._refreshPromise;
    },

    logout(options = {}) {
        const fromBroadcast = Boolean(options && options.fromBroadcast);
        const refreshToken = localStorage.getItem('wave_refresh_token');
        const hasCookieSession = localStorage.getItem('wave_session_active') === '1';
        const wasAuthenticated = Boolean(
            AppState.isAuthenticated || refreshToken || this._hasStoredSessionMarker()
        );
        if (!fromBroadcast && (refreshToken || hasCookieSession || this._accessToken)) {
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
        if (!fromBroadcast) {
            this._broadcastAuthEvent('logout');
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
