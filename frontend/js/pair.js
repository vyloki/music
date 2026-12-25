/**
 * Wave — Pair Listening Module
 * Connects two users with unique 6-digit IDs / scannable QR codes,
 * manages online/offline pairs, Profile notifications, Pair Mode invites,
 * synchronized playback, and Sender/Receiver role swapping.
 */

const PairManager = {
    ws: null,
    wsConnected: false,
    _reconnectTimer: null,
    _pingTimer: null,
    _calibrationTimers: [],
    _senderSyncTimer: null,
    _receiverSyncTimer: null,
    _qrScanTimer: null,
    _qrStream: null,

    myPairCode: '',
    qrUrl: '',
    qrSvg: '',
    pairs: [],
    pairModeInvites: [],
    pairRequests: [],
    activeSession: null,

    _pendingScanCode: null,
    _applyingSync: false,
    _applyingSyncDepth: 0,
    _syncApplyToken: 0,
    _lastSyncedTrackId: null,
    _prewarmedNextPairTrackId: null,
    _syncTarget: null,
    _lastUnbufferedSeekAt: 0,
    _lastAutoResumeAt: 0,
    _lastWsRxAt: 0,
    _serverPerfOffsetMs: null,
    _rttMs: null,
    _clockSamples: [],
    _swapRequestPending: false,
    _initialized: false,
    _authSyncedUserId: null,
    _lastAuthSyncAt: 0,

    init() {
        if (this._initialized) return;
        this._initialized = true;

        this._capturePendingScanFromUrl();
        this.bindUI();

        if (typeof Auth !== 'undefined' && Auth.hasSession()) {
            this.onAuthChanged(true);
        }
    },

    _capturePendingScanFromUrl() {
        try {
            const hash = window.location.hash || '';
            const search = window.location.search || '';
            let code = null;

            const hashMatch = hash.match(/pair-scan[^?]*\?(.*)/i);
            if (hashMatch) {
                const params = new URLSearchParams(hashMatch[1]);
                code = params.get('code');
            }
            if (!code && search) {
                const params = new URLSearchParams(search);
                code = params.get('pair_scan') || params.get('code');
            }
            if (code && /^\d{6}$/.test(code.trim())) {
                this._pendingScanCode = code.trim();
                try {
                    sessionStorage.setItem('wave_pending_pair_scan', this._pendingScanCode);
                } catch (e) {}
                if (hashMatch) {
                    window.history.replaceState(null, '', '#home');
                }
            } else {
                const stored = sessionStorage.getItem('wave_pending_pair_scan');
                if (stored && /^\d{6}$/.test(stored)) {
                    this._pendingScanCode = stored;
                }
            }
        } catch (e) {}
    },

    onAuthChanged(isAuthenticated) {
        if (isAuthenticated && typeof Auth !== 'undefined' && Auth.hasSession()) {
            const currentUid = AppState.user?.id ? String(AppState.user.id) : '';
            if (AppState.user?.pair_code) {
                this.myPairCode = AppState.user.pair_code;
                this._updateProfilePairCodeBadge();
            }
            const now = Date.now();
            if (
                currentUid &&
                this._authSyncedUserId === currentUid &&
                (now - this._lastAuthSyncAt < 3000) &&
                this.ws
            ) {
                this._processPendingScan();
                return;
            }
            this._authSyncedUserId = currentUid || null;
            this._lastAuthSyncAt = now;
            this.connectWebSocket();
            this.refreshOverview();
            this.refreshNotifications();
            this._processPendingScan();
        } else {
            this._authSyncedUserId = null;
            this._lastAuthSyncAt = 0;
            this.disconnectWebSocket();
            this.myPairCode = '';
            this.pairs = [];
            this.pairModeInvites = [];
            this.pairRequests = [];
            this.activeSession = null;
            this._swapRequestPending = false;
            this.closeDrawer();
            this.closeNotificationsModal();
            this.closeQrScanner();
            this.closeSwapModal();
            this._renderSessionUI();
            this._updateNotificationBadges();
            this._updateProfilePairCodeBadge();
        }
    },

    isInSession() {
        return Boolean(this.activeSession && this.activeSession.session_id);
    },

    isSender() {
        return Boolean(this.activeSession && this.activeSession.role === 'sender');
    },

    isReceiver() {
        return Boolean(this.activeSession && this.activeSession.role === 'receiver');
    },

    // =========================================================================
    // UI Bindings
    // =========================================================================

    bindUI() {
        document.getElementById('btn-pair-open')?.addEventListener('click', (e) => {
            e.stopPropagation();
            if (typeof Lyrics !== 'undefined' && Lyrics.closeFontDropdown) {
                Lyrics.closeFontDropdown();
            }
            this.toggleDrawer();
        });

        document.getElementById('btn-close-pair')?.addEventListener('click', () => {
            this.closeDrawer();
        });

        document.getElementById('btn-pair-add-toggle')?.addEventListener('click', () => {
            this.toggleOrFocusAddSection();
        });

        document.getElementById('btn-copy-pair-code')?.addEventListener('click', () => {
            if (!this.myPairCode) return;
            if (navigator.clipboard && navigator.clipboard.writeText) {
                navigator.clipboard.writeText(this.myPairCode).then(() => {
                    if (typeof showToast === 'function') showToast(`Pair ID ${this.myPairCode} copied`, 'success');
                }).catch(() => {});
            } else if (typeof showToast === 'function') {
                showToast(`Your Pair ID: ${this.myPairCode}`, 'info');
            }
        });

        document.getElementById('pair-add-form')?.addEventListener('submit', async (e) => {
            e.preventDefault();
            const input = document.getElementById('pair-code-input');
            const code = (input?.value || '').replace(/\D/g, '').slice(0, 6);
            if (input) input.value = code;
            await this.sendPairRequest(code);
        });

        document.getElementById('pair-friends-list')?.addEventListener('click', (e) => {
            const btn = e.target.closest('.pair-friend-item.online[data-pair-user-id]');
            if (!btn) return;
            const targetId = btn.getAttribute('data-pair-user-id');
            const targetName = btn.getAttribute('data-pair-user-name') || 'friend';
            if (targetId) {
                this.inviteFriendToPairMode(targetId, targetName);
            }
        });

        // QR Scanner triggers
        document.getElementById('btn-pair-scan-qr')?.addEventListener('click', () => {
            this.openQrScanner();
        });
        document.getElementById('btn-close-qr-scan')?.addEventListener('click', () => {
            this.closeQrScanner();
        });
        document.getElementById('pair-qr-scan-modal')?.addEventListener('click', (e) => {
            if (e.target?.id === 'pair-qr-scan-modal') {
                this.closeQrScanner();
            }
        });
        document.addEventListener('click', (e) => {
            const drawer = document.getElementById('pair-drawer');
            if (!drawer || drawer.classList.contains('hidden')) return;
            if (
                drawer.contains(e.target) ||
                e.target.closest('#btn-pair-open') ||
                e.target.closest('#btn-dropdown-pair') ||
                e.target.closest('.modal-overlay')
            ) {
                return;
            }
            this.closeDrawer();
        });
        document.getElementById('pair-qr-file-input')?.addEventListener('change', (e) => {
            const file = e.target.files?.[0];
            if (file) this.decodeQrImageFile(file);
            e.target.value = '';
        });
        document.getElementById('pair-qr-manual-form')?.addEventListener('submit', async (e) => {
            e.preventDefault();
            const input = document.getElementById('pair-qr-manual-input');
            const code = this._extractPairCodeFromText(input?.value || '');
            if (!code) {
                if (typeof showToast === 'function') showToast('Enter a valid 6-digit Pair ID or QR link', 'error');
                return;
            }
            const ok = await this.connectViaQrCode(code);
            if (ok && input) {
                input.value = '';
                this.closeQrScanner();
            }
        });

        // Profile Dropdown Notifications & Pair Mode Invite triggers
        document.getElementById('btn-dropdown-pair-invite')?.addEventListener('click', () => {
            this._closeProfileDropdown();
            this.openNotificationsModal(true);
        });

        document.getElementById('btn-dropdown-notifications')?.addEventListener('click', () => {
            this._closeProfileDropdown();
            this.openNotificationsModal(false);
        });

        document.getElementById('btn-close-notifications')?.addEventListener('click', () => {
            this.closeNotificationsModal();
        });

        document.getElementById('notifications-modal')?.addEventListener('click', (e) => {
            if (e.target?.id === 'notifications-modal') {
                this.closeNotificationsModal();
            }
        });

        // Notifications actions delegation
        document.getElementById('notifications-modal-body')?.addEventListener('click', async (e) => {
            const modeBtn = e.target.closest('[data-pair-invite-id]');
            if (modeBtn) {
                const inviteId = modeBtn.getAttribute('data-pair-invite-id');
                const action = modeBtn.getAttribute('data-action');
                if (inviteId && (action === 'join' || action === 'decline')) {
                    if (action === 'join' && typeof Player !== 'undefined' && typeof Player.unlockAudioFromUserGesture === 'function') {
                        Player.unlockAudioFromUserGesture();
                    }
                    await this.respondModeInvite(inviteId, action === 'join');
                }
                return;
            }

            const reqBtn = e.target.closest('[data-pair-request-id]');
            if (reqBtn) {
                const reqId = reqBtn.getAttribute('data-pair-request-id');
                const action = reqBtn.getAttribute('data-action');
                if (reqId && (action === 'accept' || action === 'decline')) {
                    await this.respondPairRequest(reqId, action === 'accept');
                }
            }
        });

        // Session Exit & Receiver Controls
        document.getElementById('btn-pair-drawer-exit')?.addEventListener('click', () => this.leaveSession());
        document.getElementById('btn-pair-exit-sender')?.addEventListener('click', () => this.leaveSession());
        document.getElementById('btn-pair-exit-receiver')?.addEventListener('click', () => this.leaveSession());

        document.getElementById('btn-pair-request-sender')?.addEventListener('click', () => {
            this.requestSenderRole();
        });

        document.getElementById('btn-pair-rx-play')?.addEventListener('click', () => {
            if (typeof Player !== 'undefined' && typeof Player.unlockAudioFromUserGesture === 'function') {
                Player.unlockAudioFromUserGesture();
            }
            if (
                typeof Player !== 'undefined' &&
                this._syncTarget &&
                this._syncTarget.isPlaying &&
                !this._syncTarget.isBuffering &&
                Player.activeEngine === 'audio' &&
                Player.audio &&
                Player.audio.paused &&
                !Player.isPlaying
            ) {
                this._setLocalPlayingState(true);
                this._reconcileReceiverDrift(true);
                this._startReceiverSyncLoop();
                return;
            }
            this.sendReceiverCommand('toggle_play');
        });
        document.getElementById('btn-pair-rx-prev')?.addEventListener('click', () => {
            if (typeof Player !== 'undefined' && typeof Player.unlockAudioFromUserGesture === 'function') {
                Player.unlockAudioFromUserGesture();
            }
            this.sendReceiverCommand('previous');
        });
        document.getElementById('btn-pair-rx-next')?.addEventListener('click', () => {
            if (typeof Player !== 'undefined' && typeof Player.unlockAudioFromUserGesture === 'function') {
                Player.unlockAudioFromUserGesture();
            }
            this.sendReceiverCommand('next');
        });

        // Sender Role Swap Modal
        document.getElementById('btn-pair-swap-accept')?.addEventListener('click', () => {
            this.respondSenderSwap(true);
        });
        document.getElementById('btn-pair-swap-decline')?.addEventListener('click', () => {
            this.respondSenderSwap(false);
        });
    },

    _closeProfileDropdown() {
        document.getElementById('profile-dropdown')?.classList.add('hidden');
        document.getElementById('top-user-avatar')?.setAttribute('aria-expanded', 'false');
    },

    // =========================================================================
    // Drawer Controls
    // =========================================================================

    toggleDrawer() {
        const drawer = document.getElementById('pair-drawer');
        if (!drawer) return;
        if (drawer.classList.contains('hidden')) {
            this.openDrawer();
        } else {
            this.closeDrawer();
        }
    },

    openDrawer() {
        if (typeof Auth === 'undefined' || !Auth.hasSession()) {
            Auth?.showAuthModal();
            if (typeof showToast === 'function') showToast('Sign in to use Pair', 'info');
            return;
        }
        this._closeProfileDropdown();
        if (typeof Player !== 'undefined' && typeof Player.toggleLyricsMoreSheet === 'function') {
            Player.toggleLyricsMoreSheet(false);
        }
        // Close Connect and Import Playlist drawers if open so right side drawers don't stack
        if (typeof CastManager !== 'undefined' && typeof CastManager.closeDrawer === 'function') {
            CastManager.closeDrawer();
        }
        if (typeof Library !== 'undefined' && typeof Library.closeImportPlaylistDrawer === 'function') {
            Library.closeImportPlaylistDrawer();
        }
        if (typeof Library !== 'undefined' && typeof Library.closePlaylistAddDrawer === 'function') {
            Library.closePlaylistAddDrawer();
        }
        const drawer = document.getElementById('pair-drawer');
        if (!drawer) return;
        drawer.classList.remove('hidden');
        const trigger = document.getElementById('btn-pair-open');
        if (trigger) {
            trigger.classList.add('active');
            trigger.setAttribute('aria-expanded', 'true');
        }
        this.refreshOverview();
        if (typeof window.safeCreateIcons === 'function') {
            window.safeCreateIcons({ nodes: [drawer] });
        }
    },

    closeDrawer() {
        const drawer = document.getElementById('pair-drawer');
        if (drawer) drawer.classList.add('hidden');
        const trigger = document.getElementById('btn-pair-open');
        if (trigger) {
            trigger.classList.remove('active');
            trigger.setAttribute('aria-expanded', 'false');
        }
    },

    toggleOrFocusAddSection() {
        const addSection = document.getElementById('pair-add-section');
        const card = document.getElementById('pair-identity-card');
        const input = document.getElementById('pair-code-input');
        if (!addSection) return;

        addSection.classList.remove('hidden');
        if (card) {
            card.classList.add('highlight');
            card.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
            setTimeout(() => card.classList.remove('highlight'), 1400);
        }
        if (input) {
            input.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
            if (window.innerWidth > 768) {
                setTimeout(() => input.focus(), 60);
            }
        }
    },

    // =========================================================================
    // API Actions
    // =========================================================================

    _overviewInflight: null,
    _lastOverviewAt: 0,
    _notificationsInflight: null,
    _lastNotificationsAt: 0,

    async refreshOverview(force = false) {
        if (typeof Auth === 'undefined' || !Auth.hasSession()) return;
        if (this._overviewInflight) return this._overviewInflight;
        if (!force && (Date.now() - this._lastOverviewAt < 2500)) return;
        this._overviewInflight = (async () => {
            try {
                const data = await API.get('/api/pair/overview');
                if (!data) return;
                this._lastOverviewAt = Date.now();
                this.myPairCode = data.pair_code || '';
                this.qrUrl = data.qr_url || '';
                this.qrSvg = data.qr_svg || '';
                this.pairs = Array.isArray(data.pairs) ? data.pairs : [];
                if (AppState.user && this.myPairCode) {
                    AppState.user.pair_code = this.myPairCode;
                }
                if (data.active_session) {
                    this._applySessionObject(data.active_session);
                } else if (this.activeSession) {
                    this.activeSession = null;
                    this._renderSessionUI();
                }
                this._renderDrawerIdentity();
                this._renderPairsList();
                this._updateProfilePairCodeBadge();
            } catch (e) {
                console.debug('Pair overview error:', e);
            } finally {
                this._overviewInflight = null;
            }
        })();
        return this._overviewInflight;
    },

    async refreshNotifications(force = false) {
        if (typeof Auth === 'undefined' || !Auth.hasSession()) return;
        if (this._notificationsInflight) return this._notificationsInflight;
        if (!force && (Date.now() - this._lastNotificationsAt < 2500)) return;
        this._notificationsInflight = (async () => {
            try {
                const data = await API.get('/api/pair/notifications');
                if (!data) return;
                this._lastNotificationsAt = Date.now();
                this.pairModeInvites = Array.isArray(data.pair_mode_invites) ? data.pair_mode_invites : [];
                this.pairRequests = Array.isArray(data.pair_requests) ? data.pair_requests : [];
                if (data.swap_request && this.isSender()) {
                    this._showSwapPrompt(data.swap_request.from_user);
                }
                this._updateNotificationBadges();
                this._renderNotificationsModal();
            } catch (e) {
                console.debug('Pair notifications error:', e);
            } finally {
                this._notificationsInflight = null;
            }
        })();
        return this._notificationsInflight;
    },

    async sendPairRequest(code) {
        const feedbackEl = document.getElementById('pair-add-feedback');
        const setFeedback = (msg, kind) => {
            if (!feedbackEl) return;
            feedbackEl.textContent = msg;
            feedbackEl.classList.remove('hidden', 'error', 'success');
            if (kind) feedbackEl.classList.add(kind);
        };

        if (!/^\d{6}$/.test(code || '')) {
            setFeedback('Please enter a valid 6-digit user ID.', 'error');
            return;
        }

        try {
            const res = await API.post('/api/pair/request', { pair_code: code });
            const input = document.getElementById('pair-code-input');
            if (input) input.value = '';
            setFeedback(res?.message || 'Pair request sent!', 'success');
            if (typeof showToast === 'function') {
                showToast(res?.message || 'Pair request sent!', 'success');
            }
            if (res?.auto_connected) {
                this.refreshOverview();
            }
        } catch (err) {
            const msg = err?.message || 'User ID not found';
            setFeedback(msg, 'error');
        }
    },

    async connectViaQrCode(code) {
        try {
            const res = await API.post('/api/pair/qr-connect', { pair_code: code });
            if (res?.ok) {
                if (typeof showToast === 'function') {
                    showToast(res.message || 'Pair added automatically!', 'success');
                }
                await this.refreshOverview();
                return true;
            }
        } catch (err) {
            if (typeof showToast === 'function') {
                showToast(err?.message || 'Could not add pair from QR code', 'error');
            }
        }
        return false;
    },

    async _processPendingScan() {
        if (!this._pendingScanCode || typeof Auth === 'undefined' || !Auth.hasSession()) return;
        const code = this._pendingScanCode;
        this._pendingScanCode = null;
        try {
            sessionStorage.removeItem('wave_pending_pair_scan');
        } catch (e) {}

        if (AppState.user?.pair_code && AppState.user.pair_code === code) {
            return;
        }
        const ok = await this.connectViaQrCode(code);
        if (ok) {
            this.openDrawer();
        }
    },

    async respondPairRequest(requestId, accept) {
        try {
            const res = await API.post(`/api/pair/notifications/${encodeURIComponent(requestId)}/respond`, { accept });
            this.pairRequests = this.pairRequests.filter(r => String(r.id) !== String(requestId));
            this._updateNotificationBadges();
            this._renderNotificationsModal();
            if (accept) {
                if (typeof showToast === 'function') showToast(res?.message || 'Added to pairs list', 'success');
                await this.refreshOverview();
            } else if (typeof showToast === 'function') {
                showToast('Pair request declined', 'info');
            }
        } catch (err) {
            if (typeof showToast === 'function') showToast(err?.message || 'Unable to update request', 'error');
            this.refreshNotifications();
        }
    },

    async inviteFriendToPairMode(targetUserId, targetName) {
        try {
            await API.post('/api/pair/mode/invite', { target_user_id: targetUserId });
            if (typeof showToast === 'function') {
                showToast(`Pair Mode request sent to ${targetName}`, 'success');
            }
        } catch (err) {
            if (typeof showToast === 'function') {
                showToast(err?.message || 'Could not send Pair Mode request', 'error');
            }
            this.refreshOverview();
        }
    },

    async respondModeInvite(inviteId, join) {
        try {
            const res = await API.post(`/api/pair/mode/invites/${encodeURIComponent(inviteId)}/respond`, { accept: Boolean(join) });
            this.pairModeInvites = this.pairModeInvites.filter(i => String(i.invite_id || i.id) !== String(inviteId));
            this._updateNotificationBadges();
            this._renderNotificationsModal();

            if (join && res?.session) {
                this.closeNotificationsModal();
                this._applySessionObject(res.session);
            } else if (!join && typeof showToast === 'function') {
                showToast('Pair Mode invite declined', 'info');
            }
        } catch (err) {
            if (typeof showToast === 'function') {
                showToast(err?.message || 'Invite is no longer available', 'error');
            }
            this.refreshNotifications();
        }
    },

    async leaveSession() {
        try {
            await API.post('/api/pair/session/leave', {});
        } catch (e) {}
        this._teardownSessionLocal(false);
    },

    async requestSenderRole() {
        if (!this.isReceiver() || this._swapRequestPending) return;
        this._swapRequestPending = true;
        this._updateReceiverSenderButton();
        try {
            await API.post('/api/pair/session/swap-request', {});
            if (typeof showToast === 'function') {
                showToast('Requested Sender position...', 'info');
            }
        } catch (err) {
            this._swapRequestPending = false;
            this._updateReceiverSenderButton();
            if (typeof showToast === 'function') {
                showToast(err?.message || 'Could not request Sender position', 'error');
            }
        }
    },

    async respondSenderSwap(accept) {
        this.closeSwapModal();
        try {
            await API.post('/api/pair/session/swap-respond', { accept: Boolean(accept) });
        } catch (err) {
            if (typeof showToast === 'function') {
                showToast(err?.message || 'Could not respond to swap request', 'error');
            }
        }
    },

    // =========================================================================
    // Real-Time Playback Sync (Sender <-> Receiver)
    // =========================================================================

    _seedServerClockFallback(serverTimeSec) {
        if (this._serverPerfOffsetMs === null && typeof serverTimeSec === 'number' && Number.isFinite(serverTimeSec)) {
            this._serverPerfOffsetMs = (serverTimeSec * 1000) - performance.now();
        }
    },

    _sendClockPing() {
        if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return;
        try {
            this.ws.send(JSON.stringify({
                type: 'ping',
                client_ts: Date.now() / 1000,
                client_perf: performance.now(),
            }));
        } catch (e) {}
    },

    _handleClockPong(msg) {
        if (!msg || typeof msg.server_time !== 'number' || typeof msg.client_perf !== 'number') return;
        const nowPerf = performance.now();
        const rtt = Math.max(0, nowPerf - msg.client_perf);
        // Ignore outlier spikes > 2500ms if we already have tighter samples
        if (rtt > 2500 && this._clockSamples.length > 0) return;

        const serverAtRecvMs = (msg.server_time * 1000) + (rtt / 2);
        const offsetMs = serverAtRecvMs - nowPerf;
        this._clockSamples.push({ rtt, offsetMs, ts: nowPerf });
        if (this._clockSamples.length > 6) {
            this._clockSamples.shift();
        }
        // Choose the minimum-RTT sample (least asymmetric queueing jitter)
        let best = this._clockSamples[0];
        for (const s of this._clockSamples) {
            if (s.rtt < best.rtt) best = s;
        }
        this._serverPerfOffsetMs = best.offsetMs;
        this._rttMs = best.rtt;
    },

    _getServerNowSeconds() {
        if (this._serverPerfOffsetMs !== null) {
            return (performance.now() + this._serverPerfOffsetMs) / 1000;
        }
        return Date.now() / 1000;
    },

    _isLocalPlayerBuffering() {
        if (typeof Player === 'undefined') return false;
        if (Player.activeEngine === 'yt') {
            if (typeof YTBridge === 'undefined' || !YTBridge.isReady || !YTBridge.player?.getPlayerState) {
                return true;
            }
            try {
                const st = YTBridge.player.getPlayerState();
                return st === -1 || st === 3 || st === 5;
            } catch (e) {
                return true;
            }
        }
        if (Player.activeEngine === 'audio') {
            return Boolean(
                Player.isLoading ||
                Player._currentLoadingId ||
                (Player.audio && Player.audio.seeking && Player.audio.readyState < 3) ||
                (Player.audio && Player.audio.readyState < 2 && !Player.audio.paused)
            );
        }
        return Boolean(Player.isLoading);
    },

    _getSenderNextTrack() {
        if (typeof Player === 'undefined' || typeof Player._getUpcomingQueueIndex !== 'function') return null;
        const nextIdx = Player._getUpcomingQueueIndex(false);
        return nextIdx >= 0 ? Player.queue[nextIdx] : null;
    },

    notifySenderStateChange(track, isPlaying, positionSeconds, options = {}) {
        if (!this.isSender() || this._applyingSync) return;
        const cleanTrack = this._leanSyncTrack(track);
        const isBuffering = options.isBuffering !== undefined
            ? Boolean(options.isBuffering)
            : (Boolean(isPlaying) && this._isLocalPlayerBuffering());
        const effectivePlaying = isBuffering ? false : Boolean(isPlaying);
        const nextTrack = options.nextTrack !== undefined ? options.nextTrack : this._getSenderNextTrack();
        const cleanNext = this._leanSyncTrack(nextTrack);

        const payload = {
            track: cleanTrack,
            is_playing: effectivePlaying,
            is_buffering: isBuffering,
            position: Math.max(0, Number(positionSeconds) || 0),
            sent_at: this._getServerNowSeconds(),
        };
        if (cleanNext) {
            payload.next_track = cleanNext;
        }

        if (this.ws && this.wsConnected && this.ws.readyState === WebSocket.OPEN) {
            try {
                this.ws.send(JSON.stringify({ type: 'sync_state', payload }));
                return;
            } catch (e) {}
        }
        API.post('/api/pair/session/sync', payload).catch(() => {});
    },

    sendReceiverCommand(command) {
        if (!this.isReceiver()) return;
        if (this.ws && this.wsConnected && this.ws.readyState === WebSocket.OPEN) {
            try {
                this.ws.send(JSON.stringify({ type: 'remote_command', command }));
                return;
            } catch (e) {}
        }
        API.post('/api/pair/session/command', { command }).catch(() => {});
    },

    _leanSyncTrack(track) {
        if (!track || track.isLocal) return null;
        const id = track.video_id || track.id;
        if (!id) return null;
        return {
            id,
            video_id: id,
            title: track.title || track.track_name || 'Song',
            track_name: track.track_name || track.title || 'Song',
            artist: track.artist || '',
            movie: track.movie || '',
            language: track.language || '',
            thumbnail: track.thumbnail || track.album_art || '',
            album_art: track.album_art || track.thumbnail || '',
            duration: parseInt(track.duration, 10) || 0,
            is_extracted: Boolean(track.is_extracted || String(id).startsWith('ext_')),
        };
    },

    _applySessionObject(session) {
        if (!session) return;
        this._seedServerClockFallback(session.server_time);
        const prevRole = this.activeSession?.role || null;
        const prevSessionId = this.activeSession?.session_id || null;
        if (prevSessionId !== session.session_id || prevRole !== session.role) {
            this._syncTarget = null;
            this._lastUnbufferedSeekAt = 0;
            this._prewarmedNextPairTrackId = null;
        }
        this.activeSession = session;
        this._swapRequestPending = Boolean(session.pending_swap_from && session.pending_swap_from === session.receiver_id);

        if (session.role === 'sender') {
            this._stopReceiverSyncLoop();
            this._resetReceiverPlaybackRate();
            this._startSenderHeartbeat();
            if (prevRole !== 'sender' && typeof Player !== 'undefined' && Player.currentTrack) {
                this.notifySenderStateChange(
                    Player.currentTrack,
                    Player.isPlaying,
                    this._getLocalPlayerTime(),
                    { isBuffering: Player.isPlaying && this._isLocalPlayerBuffering() }
                );
            }
            if (session.pending_swap_from) {
                this._showSwapPrompt(session.partner);
            }
        } else {
            this._stopSenderHeartbeat();
            this._applyReceiverSyncState(session);
        }

        this._renderSessionUI();
    },

    _getLocalPlayerTime() {
        if (typeof Player === 'undefined') return 0;
        if (Player.activeEngine === 'yt' && typeof YTBridge !== 'undefined' && YTBridge.player?.getCurrentTime) {
            try { return Number(YTBridge.player.getCurrentTime()) || 0; } catch (e) { return 0; }
        }
        if (Player.activeEngine === 'native' && Player._nativeState) {
            return Number(Player._nativeState.currentTime) || 0;
        }
        if (Player.audio && !isNaN(Player.audio.currentTime)) {
            return Number(Player.audio.currentTime) || 0;
        }
        return 0;
    },

    _startSenderHeartbeat() {
        this._stopSenderHeartbeat();
        this._senderSyncTimer = setInterval(() => {
            if (!this.isSender() || typeof Player === 'undefined' || !Player.currentTrack) return;
            const buffering = this._isLocalPlayerBuffering();
            if (Player.isPlaying || buffering) {
                this.notifySenderStateChange(
                    Player.currentTrack,
                    Player.isPlaying && !buffering,
                    this._getLocalPlayerTime(),
                    { isBuffering: buffering }
                );
            }
        }, 1500);
    },

    _stopSenderHeartbeat() {
        if (this._senderSyncTimer) {
            clearInterval(this._senderSyncTimer);
            this._senderSyncTimer = null;
        }
    },

    _getExpectedTargetPosition() {
        const target = this._syncTarget;
        if (!target) return 0;
        let pos = Math.max(0, Number(target.basePosition) || 0);
        if (target.isPlaying && !target.isBuffering) {
            const elapsed = Math.max(0, this._getServerNowSeconds() - target.anchorServerTime);
            pos += elapsed;
        }
        const dur = Number(target.track?.duration) || 0;
        if (dur > 0) {
            pos = Math.min(pos, dur);
        }
        return Math.max(0, pos);
    },

    _isTimeBuffered(audio, seconds) {
        if (!audio || !audio.buffered || audio.buffered.length === 0) return false;
        try {
            for (let i = 0; i < audio.buffered.length; i++) {
                const start = audio.buffered.start(i);
                const end = audio.buffered.end(i);
                if (seconds >= start && (seconds + 0.2) <= end) {
                    return true;
                }
            }
        } catch (e) {}
        return false;
    },

    _setReceiverPlaybackRate(rate) {
        if (typeof Player === 'undefined' || !Player.audio) return;
        const clamped = Math.max(0.85, Math.min(1.2, Number(rate) || 1.0));
        try {
            if ('preservesPitch' in Player.audio) {
                Player.audio.preservesPitch = true;
            }
            if (Math.abs((Player.audio.playbackRate || 1.0) - clamped) > 0.005) {
                Player.audio.playbackRate = clamped;
            }
        } catch (e) {}
    },

    _resetReceiverPlaybackRate() {
        if (typeof Player === 'undefined') return;
        try {
            if (Player.audio && Player.audio.playbackRate !== 1.0) {
                Player.audio.playbackRate = 1.0;
            }
            if (Player._standbyAudio && Player._standbyAudio.playbackRate !== 1.0) {
                Player._standbyAudio.playbackRate = 1.0;
            }
        } catch (e) {}
    },

    _startReceiverSyncLoop() {
        if (this._receiverSyncTimer) return;
        this._receiverSyncTimer = setInterval(() => {
            if (!this.isReceiver() || !this._syncTarget) {
                this._stopReceiverSyncLoop();
                this._resetReceiverPlaybackRate();
                return;
            }
            if (!this._syncTarget.isPlaying || this._syncTarget.isBuffering) {
                this._resetReceiverPlaybackRate();
                return;
            }
            this._reconcileReceiverDrift(false);
        }, 150);
    },

    _stopReceiverSyncLoop() {
        if (this._receiverSyncTimer) {
            clearInterval(this._receiverSyncTimer);
            this._receiverSyncTimer = null;
        }
    },

    onReceiverAudioPlaybackEvent() {
        if (!this.isReceiver() || !this._syncTarget) return;
        if (this._syncTarget.isPlaying && !this._syncTarget.isBuffering) {
            this._reconcileReceiverDrift(true);
            this._startReceiverSyncLoop();
        } else {
            this._resetReceiverPlaybackRate();
        }
    },

    _reconcileReceiverDrift(allowBufferedSnap = false) {
        if (!this.isReceiver() || !this._syncTarget || typeof Player === 'undefined') return;
        const target = this._syncTarget;
        if (!target.trackId || !target.isPlaying || target.isBuffering) {
            this._resetReceiverPlaybackRate();
            return;
        }
        const currentId = Player.currentTrack?.video_id || Player.currentTrack?.id;
        if (currentId !== target.trackId) return;

        const expected = this._getExpectedTargetPosition();

        if (Player.activeEngine === 'audio') {
            const audio = Player.audio;
            if (audio && audio.paused && !audio.seeking && !Player.isLoading && !Player._currentLoadingId) {
                const nowMs = performance.now();
                if (nowMs - this._lastAutoResumeAt > 1800) {
                    this._lastAutoResumeAt = nowMs;
                    this._setLocalPlayingState(true);
                }
                return;
            }
            if (!audio || audio.paused || audio.seeking || audio.readyState < 2) {
                return;
            }
            const local = Number(audio.currentTime) || 0;
            const drift = expected - local; // > 0 means Receiver is behind Sender
            const absDrift = Math.abs(drift);

            // Within 50ms -> locked in exact sync
            if (absDrift <= 0.05) {
                this._setReceiverPlaybackRate(1.0);
                return;
            }

            // If target position is already buffered in memory, snap instantaneously (0ms fetch delay)
            const snapThreshold = allowBufferedSnap ? 0.15 : 0.35;
            if (absDrift > snapThreshold && this._isTimeBuffered(audio, expected)) {
                try {
                    audio.currentTime = expected;
                } catch (e) {}
                this._setReceiverPlaybackRate(1.0);
                return;
            }

            // If far off (> 1.5s) and unbuffered, execute one compensated hard seek with cooldown
            if (absDrift > 1.5) {
                const nowMs = performance.now();
                if (nowMs - this._lastUnbufferedSeekAt > 2000) {
                    this._lastUnbufferedSeekAt = nowMs;
                    const dur = Number(target.track?.duration) || (Number.isFinite(audio.duration) ? audio.duration : 0);
                    const lead = Math.min(0.45, Math.max(0.15, (this._rttMs || 120) / 1000 + 0.15));
                    const nextPos = drift > 0 ? expected + lead : expected;
                    try {
                        audio.currentTime = dur > 0 ? Math.min(dur - 0.1, Math.max(0, nextPos)) : Math.max(0, nextPos);
                    } catch (e) {}
                    this._setReceiverPlaybackRate(1.0);
                    return;
                }
            }

            // Smooth pitch-preserved playbackRate PLL catch-up (zero audio glitches / zero re-buffering)
            const rate = drift > 0
                ? Math.min(1.18, 1.0 + Math.max(0.03, drift * 0.28))
                : Math.max(0.85, 1.0 + Math.min(-0.03, drift * 0.28));
            this._setReceiverPlaybackRate(rate);
            return;
        }

        // YTBridge / Native fallback engines
        const local = this._getLocalPlayerTime();
        const absDrift = Math.abs(expected - local);
        if (absDrift > 0.45) {
            const nowMs = performance.now();
            if (nowMs - this._lastUnbufferedSeekAt > 2200 && typeof Player.seekToSeconds === 'function') {
                this._lastUnbufferedSeekAt = nowMs;
                Player.seekToSeconds(expected + 0.15);
            }
        }
    },

    async _applyReceiverSyncState(session) {
        if (!session || session.role !== 'receiver') return;
        this._seedServerClockFallback(session.server_time);

        const incomingSeq = Number(session.sync_seq || 0);
        if (
            this._syncTarget &&
            this._syncTarget.sessionId === session.session_id &&
            this._syncTarget.syncSeq > 0 &&
            incomingSeq > 0 &&
            incomingSeq < this._syncTarget.syncSeq
        ) {
            return;
        }

        this.activeSession = session;
        this._updateReceiverOverlayTrack(session);

        const track = session.current_track;
        const nextTrack = session.next_track;
        if (nextTrack && nextTrack.video_id && nextTrack.video_id !== this._prewarmedNextPairTrackId && typeof Player !== 'undefined') {
            this._prewarmedNextPairTrackId = nextTrack.video_id;
            if (typeof Player.prebufferTrack === 'function') {
                Player.prebufferTrack(nextTrack);
            } else if (typeof Player.prewarmStreams === 'function') {
                Player.prewarmStreams([nextTrack]);
            }
        }

        if (!track || !track.video_id || typeof Player === 'undefined') {
            this._syncTarget = null;
            this._stopReceiverSyncLoop();
            this._resetReceiverPlaybackRate();
            return;
        }

        const shouldPlay = Boolean(session.is_playing) && !Boolean(session.is_buffering);
        this._syncTarget = {
            sessionId: session.session_id,
            syncSeq: incomingSeq,
            trackId: track.video_id,
            track,
            isPlaying: Boolean(session.is_playing),
            isBuffering: Boolean(session.is_buffering),
            basePosition: Math.max(0, Number(session.position) || 0),
            anchorServerTime: Number(session.server_time) || this._getServerNowSeconds(),
        };

        const targetPos = this._getExpectedTargetPosition();
        const currentId = Player.currentTrack?.video_id || Player.currentTrack?.id;
        const needsTrackLoad = currentId !== track.video_id || (
            Player.activeEngine === 'audio' && Player.audio && !Player.audio.getAttribute('src')
        );

        this._applyingSyncDepth += 1;
        this._applyingSync = true;
        try {
            if (needsTrackLoad) {
                const applyToken = ++this._syncApplyToken;
                this._lastSyncedTrackId = track.video_id;
                this._stopReceiverSyncLoop();
                this._resetReceiverPlaybackRate();

                await Player.play(
                    { ...track },
                    { fromPairSync: true, startTime: targetPos, autoPlay: shouldPlay }
                );

                if (!this.isReceiver() || this._syncApplyToken !== applyToken) return;
                const latest = this._syncTarget;
                if (!latest || latest.trackId !== track.video_id) return;

                const latestShouldPlay = Boolean(latest.isPlaying) && !Boolean(latest.isBuffering);
                if (latestShouldPlay) {
                    const localPaused = Player.activeEngine === 'audio'
                        ? Boolean(Player.audio?.paused)
                        : !Player.isPlaying;
                    if (localPaused) {
                        this._setLocalPlayingState(true);
                    }
                    this._reconcileReceiverDrift(true);
                    this._startReceiverSyncLoop();
                } else {
                    if (Player.isPlaying || (Player.activeEngine === 'audio' && Player.audio && !Player.audio.paused)) {
                        this._setLocalPlayingState(false);
                    }
                }
            } else {
                const localPaused = Player.activeEngine === 'audio'
                    ? Boolean(Player.audio?.paused)
                    : !Player.isPlaying;

                if (shouldPlay && localPaused) {
                    const livePos = this._getExpectedTargetPosition();
                    if (Math.abs(this._getLocalPlayerTime() - livePos) > 0.15 && typeof Player.seekToSeconds === 'function') {
                        Player.seekToSeconds(livePos);
                    }
                    this._setLocalPlayingState(true);
                    this._startReceiverSyncLoop();
                } else if (!shouldPlay) {
                    this._stopReceiverSyncLoop();
                    this._resetReceiverPlaybackRate();
                    if (!localPaused) {
                        this._setLocalPlayingState(false);
                    }
                    if (Math.abs(this._getLocalPlayerTime() - targetPos) > 0.12 && typeof Player.seekToSeconds === 'function') {
                        Player.seekToSeconds(targetPos);
                    }
                    Player.setLoadingState?.(Boolean(session.is_buffering));
                } else {
                    this._reconcileReceiverDrift(false);
                    this._startReceiverSyncLoop();
                }
            }
        } finally {
            this._applyingSyncDepth = Math.max(0, this._applyingSyncDepth - 1);
            this._applyingSync = this._applyingSyncDepth > 0;
        }
    },

    _setLocalPlayingState(shouldPlay) {
        if (typeof Player === 'undefined') return;
        if (Player.activeEngine === 'yt' && typeof YTBridge !== 'undefined') {
            if (shouldPlay) {
                YTBridge.resume();
                Player.isPlaying = true;
                Player.onPlayState(true);
            } else {
                YTBridge.pause();
                Player.isPlaying = false;
                Player.onPlayState(false);
            }
            return;
        }
        if (Player.activeEngine === 'native' && typeof Player._hasNativePlayer === 'function' && Player._hasNativePlayer()) {
            if (shouldPlay) {
                window.WaveNativePlayer.resume();
                Player.isPlaying = true;
                Player.onPlayState(true);
            } else {
                window.WaveNativePlayer.pause();
                Player.isPlaying = false;
                Player.onPlayState(false);
            }
            return;
        }
        if (Player.audio) {
            if (shouldPlay) {
                if (Player.audio.paused) {
                    Player.audio.play().then(() => {
                        Player.isPlaying = true;
                        Player.onPlayState(true);
                        this.onReceiverAudioPlaybackEvent();
                    }).catch((err) => {
                        if (err && err.name === 'NotAllowedError') {
                            Player.isPlaying = false;
                            Player.onPlayState(false);
                            return;
                        }
                        // Recover from transient AbortError / load race by re-triggering Player.play once
                        if (this._syncTarget?.track && typeof Player.play === 'function') {
                            const retryPos = this._getExpectedTargetPosition();
                            Player.play(
                                { ...this._syncTarget.track },
                                { fromPairSync: true, startTime: retryPos, autoPlay: true }
                            ).catch(() => {});
                        }
                    });
                }
            } else if (!Player.audio.paused) {
                this._resetReceiverPlaybackRate();
                Player.audio.pause();
                Player.isPlaying = false;
                Player.onPlayState(false);
            }
        }
    },

    _executeRemoteCommandOnSender(command) {
        if (!this.isSender() || typeof Player === 'undefined') return;
        if (command === 'toggle_play') {
            Player.togglePlay();
        } else if (command === 'play') {
            if (!Player.isPlaying) Player.togglePlay();
        } else if (command === 'pause') {
            if (Player.isPlaying) Player.togglePlay();
        } else if (command === 'next') {
            Player.next();
        } else if (command === 'previous') {
            Player.previous();
        }
    },

    _teardownSessionLocal(notifyByPartner = false) {
        const hadSession = Boolean(this.activeSession);
        this.activeSession = null;
        this._syncTarget = null;
        this._syncApplyToken += 1;
        this._lastUnbufferedSeekAt = 0;
        this._prewarmedNextPairTrackId = null;
        this._swapRequestPending = false;
        this._lastSyncedTrackId = null;
        this._stopSenderHeartbeat();
        this._stopReceiverSyncLoop();
        this._resetReceiverPlaybackRate();
        this.closeSwapModal();
        this._renderSessionUI();

        if (hadSession && typeof showToast === 'function') {
            showToast(notifyByPartner ? 'Your partner exited Pair Mode' : 'Exited Pair Mode', 'info');
        }
    },

    // =========================================================================
    // Rendering Helpers
    // =========================================================================

    _esc(str) {
        if (typeof escapeHtml === 'function') return escapeHtml(str);
        return String(str || '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    },

    _renderDrawerIdentity() {
        const codeEl = document.getElementById('pair-my-code');
        const qrContainer = document.getElementById('pair-my-qr-container');
        const qrNameEl = document.getElementById('pair-qr-user-name');

        if (codeEl) codeEl.textContent = this.myPairCode || '------';
        if (qrNameEl && AppState.user) {
            const name = AppState.user.display_name || AppState.user.username || 'User';
            qrNameEl.textContent = `${name} (${this.myPairCode || '------'})`;
        }
        if (qrContainer) {
            if (this.qrSvg && this.qrSvg.trim().startsWith('<svg')) {
                const parser = new DOMParser();
                const doc = parser.parseFromString(this.qrSvg, 'image/svg+xml');
                const svgEl = doc.documentElement;
                if (svgEl && svgEl.nodeName.toLowerCase() === 'svg') {
                    qrContainer.replaceChildren(document.importNode(svgEl, true));
                }
            } else {
                qrContainer.replaceChildren();
            }
        }
    },

    _renderPairsList() {
        const listEl = document.getElementById('pair-friends-list');
        const countEl = document.getElementById('pair-online-count');
        if (!listEl) return;

        const sorted = [...this.pairs].sort((a, b) => {
            if (Boolean(a.online) !== Boolean(b.online)) {
                return a.online ? -1 : 1;
            }
            const nameA = (a.display_name || a.username || '').toLowerCase();
            const nameB = (b.display_name || b.username || '').toLowerCase();
            return nameA.localeCompare(nameB);
        });

        const onlineCount = sorted.filter(p => p.online).length;
        if (countEl) {
            countEl.textContent = sorted.length ? `${onlineCount} online` : '';
        }

        if (sorted.length === 0) {
            listEl.innerHTML = `<div class="pair-empty-state" id="pair-friends-empty">No pairs added yet. Use the + icon or share your 6-digit ID / QR code below.</div>`;
            return;
        }

        listEl.innerHTML = sorted.map(friend => {
            const name = this._esc(friend.display_name || friend.username || 'Listener');
            const initial = this._esc((friend.display_name || friend.username || 'W').charAt(0).toUpperCase());
            const code = this._esc(friend.pair_code || '');
            const id = this._esc(friend.id || '');
            if (friend.online) {
                return `
                    <button type="button" class="pair-friend-item online" data-pair-user-id="${id}" data-pair-user-name="${name}">
                        <span class="pair-friend-left">
                            <span class="pair-friend-avatar">${initial}</span>
                            <span class="pair-friend-meta">
                                <span class="pair-friend-name">${name}</span>
                                <span class="pair-friend-sub">ID ${code}</span>
                            </span>
                        </span>
                        <span class="pair-friend-status">Online</span>
                    </button>
                `;
            }
            return `
                <div class="pair-friend-item offline" aria-disabled="true">
                    <span class="pair-friend-left">
                        <span class="pair-friend-avatar">${initial}</span>
                        <span class="pair-friend-meta">
                            <span class="pair-friend-name">${name}</span>
                            <span class="pair-friend-sub">ID ${code}</span>
                        </span>
                    </span>
                    <span class="pair-friend-status">Offline</span>
                </div>
            `;
        }).join('');
    },

    _updateProfilePairCodeBadge() {
        const el = document.getElementById('user-pair-id-badge');
        if (!el) return;
        const code = this.myPairCode || AppState.user?.pair_code || '';
        if (code) {
            el.textContent = `Pair ID: ${code}`;
            el.classList.remove('hidden');
        } else {
            el.textContent = '';
            el.classList.add('hidden');
        }
    },

    _updateNotificationBadges() {
        const modeCount = this.pairModeInvites.length;
        const reqCount = this.pairRequests.length;
        const total = modeCount + reqCount;

        document.getElementById('profile-notif-dot')?.classList.toggle('hidden', total === 0);
        document.getElementById('mobile-notif-dot')?.classList.toggle('hidden', total === 0);

        const inviteBtn = document.getElementById('btn-dropdown-pair-invite');
        const inviteLabel = document.getElementById('dropdown-pair-invite-label');
        if (inviteBtn && inviteLabel) {
            if (modeCount > 0) {
                const firstFrom = this.pairModeInvites[0]?.from_user?.display_name || this.pairModeInvites[0]?.from_user?.username || 'Pair';
                inviteLabel.textContent = modeCount === 1
                    ? `Pair Mode: ${firstFrom}`
                    : `Pair Mode Invites (${modeCount})`;
                inviteBtn.classList.remove('hidden');
            } else {
                inviteBtn.classList.add('hidden');
            }
        }

        const notifLabel = document.getElementById('dropdown-notifications-label');
        if (notifLabel) {
            notifLabel.textContent = total > 0 ? `Notifications (${total})` : 'Notifications';
        }
    },

    openNotificationsModal(scrollToMode = false) {
        if (typeof Auth === 'undefined' || !Auth.hasSession()) {
            Auth?.showAuthModal();
            return;
        }
        const modal = document.getElementById('notifications-modal');
        if (!modal) return;
        this.refreshNotifications();
        this._renderNotificationsModal();
        modal.classList.remove('hidden');
        if (scrollToMode) {
            document.getElementById('notif-pair-mode-section')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
        if (typeof window.safeCreateIcons === 'function') {
            window.safeCreateIcons({ nodes: [modal] });
        }
    },

    closeNotificationsModal() {
        document.getElementById('notifications-modal')?.classList.add('hidden');
    },

    _renderNotificationsModal() {
        const modeSection = document.getElementById('notif-pair-mode-section');
        const modeList = document.getElementById('notif-pair-mode-list');
        const reqSection = document.getElementById('notif-pair-requests-section');
        const reqList = document.getElementById('notif-pair-requests-list');
        const emptyEl = document.getElementById('notif-empty-state');

        if (modeSection && modeList) {
            if (this.pairModeInvites.length > 0) {
                modeSection.classList.remove('hidden');
                modeList.innerHTML = this.pairModeInvites.map(inv => {
                    const invId = this._esc(inv.invite_id || inv.id);
                    const name = this._esc(inv.from_user?.display_name || inv.from_user?.username || 'Friend');
                    const code = this._esc(inv.from_user?.pair_code || '');
                    return `
                        <div class="notif-card pair-mode">
                            <div class="notif-card-text">
                                <span class="notif-card-title">${name} invited you to Pair Mode</span>
                                <span class="notif-card-sub">Listen together to the same song${code ? ` • ID ${code}` : ''}</span>
                            </div>
                            <div class="notif-card-actions">
                                <button type="button" class="btn btn-ghost btn-sm" data-pair-invite-id="${invId}" data-action="decline">Decline</button>
                                <button type="button" class="btn btn-primary btn-sm" data-pair-invite-id="${invId}" data-action="join">Join</button>
                            </div>
                        </div>
                    `;
                }).join('');
            } else {
                modeSection.classList.add('hidden');
                modeList.innerHTML = '';
            }
        }

        if (reqSection && reqList) {
            if (this.pairRequests.length > 0) {
                reqSection.classList.remove('hidden');
                reqList.innerHTML = this.pairRequests.map(req => {
                    const reqId = this._esc(req.id);
                    const name = this._esc(req.from_user?.display_name || req.from_user?.username || 'Listener');
                    const code = this._esc(req.from_user?.pair_code || '');
                    return `
                        <div class="notif-card">
                            <div class="notif-card-text">
                                <span class="notif-card-title">${name} wants to pair with you</span>
                                <span class="notif-card-sub">Pair ID ${code}</span>
                            </div>
                            <div class="notif-card-actions">
                                <button type="button" class="btn btn-ghost btn-sm" data-pair-request-id="${reqId}" data-action="decline">Decline</button>
                                <button type="button" class="btn btn-primary btn-sm" data-pair-request-id="${reqId}" data-action="accept">Accept</button>
                            </div>
                        </div>
                    `;
                }).join('');
            } else {
                reqSection.classList.add('hidden');
                reqList.innerHTML = '';
            }
        }

        if (emptyEl) {
            emptyEl.classList.toggle('hidden', this.pairModeInvites.length > 0 || this.pairRequests.length > 0);
        }
    },

    _renderSessionUI() {
        const pairBtn = document.getElementById('btn-pair-open');
        const senderBanner = document.getElementById('pair-sender-banner');
        const senderBannerText = document.getElementById('pair-sender-banner-text');
        const drawerCard = document.getElementById('pair-drawer-session-card');
        const drawerRole = document.getElementById('pair-drawer-session-role');
        const drawerPartner = document.getElementById('pair-drawer-session-partner');
        const receiverOverlay = document.getElementById('pair-receiver-overlay');

        const active = this.isInSession();
        if (pairBtn) pairBtn.classList.toggle('in-pair', active);

        const partnerName = this.activeSession?.partner?.display_name || this.activeSession?.partner?.username || 'Pair';

        if (drawerCard && drawerRole && drawerPartner) {
            if (active) {
                drawerCard.classList.remove('hidden');
                drawerRole.textContent = this.isSender() ? 'Pair Mode • Sender' : 'Pair Mode • Receiver';
                drawerPartner.textContent = `Listening with ${partnerName}`;
            } else {
                drawerCard.classList.add('hidden');
            }
        }

        if (senderBanner && senderBannerText) {
            if (this.isSender()) {
                senderBannerText.textContent = `Paired with ${partnerName} • Sender`;
                senderBanner.classList.remove('hidden');
            } else {
                senderBanner.classList.add('hidden');
            }
        }
        if (typeof HeroScenes !== 'undefined' && typeof HeroScenes.applySceneToUI === 'function') {
            HeroScenes.applySceneToUI();
        }

        if (receiverOverlay) {
            if (this.isReceiver()) {
                this.closeDrawer();
                this.closeNotificationsModal();
                this._closeProfileDropdown();
                if (typeof CastManager !== 'undefined' && typeof CastManager.closeDrawer === 'function') {
                    CastManager.closeDrawer();
                }
                if (typeof Player !== 'undefined' && typeof Player.toggleLyricsMoreSheet === 'function') {
                    Player.toggleLyricsMoreSheet(false);
                }
                document.getElementById('lyrics-overlay')?.classList.add('hidden');
                receiverOverlay.classList.remove('hidden');
                this._updateReceiverOverlayTrack(this.activeSession);
                this._updateReceiverSenderButton();
                if (typeof window.safeCreateIcons === 'function') {
                    window.safeCreateIcons({ nodes: [receiverOverlay] });
                }
            } else {
                receiverOverlay.classList.add('hidden');
            }
        }
    },

    _updateReceiverSenderButton() {
        const btn = document.getElementById('btn-pair-request-sender');
        if (!btn) return;
        btn.disabled = Boolean(this._swapRequestPending);
        btn.textContent = this._swapRequestPending ? 'Requested...' : 'Sender';
    },

    _updateReceiverOverlayTrack(session) {
        const partnerEl = document.getElementById('pair-receiver-partner-label');
        const titleEl = document.getElementById('pair-receiver-title');
        const artistEl = document.getElementById('pair-receiver-artist');
        const artImg = document.getElementById('pair-receiver-art-img');
        const artPh = document.getElementById('pair-receiver-art-placeholder');

        const partnerName = session?.partner?.display_name || session?.partner?.username || 'Sender';
        if (partnerEl) {
            partnerEl.textContent = `Listening with ${partnerName}`;
        }

        const track = session?.current_track;
        if (!track) {
            if (titleEl) titleEl.textContent = 'Waiting for song...';
            if (artistEl) artistEl.textContent = `${partnerName} will pick a song`;
            if (artImg) {
                artImg.removeAttribute('src');
                artImg.classList.add('hidden');
            }
            if (artPh) artPh.classList.remove('hidden');
            this.updateReceiverProgress(0, 0);
            this.updateReceiverPlayButton(false);
            return;
        }

        if (titleEl) titleEl.textContent = track.title || track.track_name || 'Song';
        if (artistEl) {
            const sub = track.movie
                ? (track.language ? `${track.movie} • ${track.language}` : track.movie)
                : (track.artist || partnerName);
            artistEl.textContent = sub;
        }
        const artUrl = typeof getProfessionalTrackArtwork === 'function'
            ? getProfessionalTrackArtwork(track)
            : ((typeof Player !== 'undefined' && typeof Player._getProfessionalArtUrl === 'function')
                ? Player._getProfessionalArtUrl(track)
                : (track.thumbnail || track.album_art || ''));
        if (artImg && artPh) {
            if (artUrl) {
                if (artImg.getAttribute('src') !== artUrl) {
                    artImg.src = artUrl;
                }
                artImg.classList.remove('hidden');
                artPh.classList.add('hidden');
                artImg.onerror = () => {
                    artImg.classList.add('hidden');
                    artPh.classList.remove('hidden');
                };
            } else {
                artImg.classList.add('hidden');
                artPh.classList.remove('hidden');
            }
        }
        this.updateReceiverPlayButton(Boolean(session.is_playing) && !Boolean(session.is_buffering));
    },

    updateReceiverProgress(current, duration) {
        if (!this.isReceiver()) return;
        const fill = document.getElementById('pair-receiver-progress-fill');
        const curEl = document.getElementById('pair-receiver-time-current');
        const durEl = document.getElementById('pair-receiver-time-duration');
        const safeCur = Math.max(0, Number(current) || 0);
        const safeDur = Math.max(0, Number(duration) || 0);
        const pct = safeDur > 0 ? Math.min(100, (safeCur / safeDur) * 100) : 0;

        if (fill) fill.style.width = `${pct}%`;
        if (curEl) curEl.textContent = this._formatTime(safeCur);
        if (durEl) durEl.textContent = this._formatTime(safeDur);
    },

    updateReceiverPlayButton(playing) {
        const btn = document.getElementById('btn-pair-rx-play');
        if (!btn) return;
        btn.innerHTML = `<i data-lucide="${playing ? 'pause' : 'play'}" id="icon-pair-rx-play"></i>`;
        if (typeof window.safeCreateIcons === 'function') {
            window.safeCreateIcons({ nodes: [btn] });
        }
    },

    _formatTime(sec) {
        const s = Math.max(0, Math.floor(Number(sec) || 0));
        const m = Math.floor(s / 60);
        const rem = s % 60;
        return `${m}:${rem < 10 ? '0' : ''}${rem}`;
    },

    _showSwapPrompt(fromUser) {
        const modal = document.getElementById('pair-swap-modal');
        const msg = document.getElementById('pair-swap-message');
        if (!modal || !msg) return;
        const name = fromUser?.display_name || fromUser?.username || 'Your pair';
        msg.textContent = `${name} is requesting to become the Sender. Accept to swap positions.`;
        modal.classList.remove('hidden');
    },

    closeSwapModal() {
        document.getElementById('pair-swap-modal')?.classList.add('hidden');
    },

    // =========================================================================
    // QR Scanner (Camera + Image Upload + Manual Link/Code)
    // =========================================================================

    async openQrScanner() {
        const modal = document.getElementById('pair-qr-scan-modal');
        const videoWrap = document.getElementById('pair-qr-video-wrap');
        const videoEl = document.getElementById('pair-qr-video');
        const statusEl = document.getElementById('pair-qr-scan-status');
        if (!modal) return;

        modal.classList.remove('hidden');
        if (videoWrap) videoWrap.classList.add('hidden');

        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            if (statusEl) statusEl.textContent = 'Camera unavailable here. Upload a QR image or paste the scanned link/code below.';
            return;
        }

        try {
            const stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: 'environment' } });
            this._qrStream = stream;
            if (videoEl) {
                videoEl.srcObject = stream;
                await videoEl.play().catch(() => {});
            }
            if (videoWrap) videoWrap.classList.remove('hidden');

            if (typeof window.BarcodeDetector === 'function') {
                if (statusEl) statusEl.textContent = 'Point camera at a Wave Pair QR code...';
                const detector = new window.BarcodeDetector({ formats: ['qr_code'] });
                this._qrScanTimer = setInterval(async () => {
                    if (!this._qrStream || !videoEl || videoEl.readyState < 2) return;
                    try {
                        const codes = await detector.detect(videoEl);
                        if (codes && codes.length > 0) {
                            const raw = codes[0].rawValue || '';
                            const extracted = this._extractPairCodeFromText(raw);
                            if (extracted) {
                                this.closeQrScanner();
                                await this.connectViaQrCode(extracted);
                            }
                        }
                    } catch (e) {}
                }, 250);
            } else if (statusEl) {
                statusEl.textContent = 'Auto-detection unsupported on this browser. Upload a QR screenshot or enter the 6-digit ID below.';
            }
        } catch (err) {
            if (statusEl) statusEl.textContent = 'Camera permission denied or unavailable. Upload a QR image or enter the link/ID below.';
        }
    },

    closeQrScanner() {
        if (this._qrScanTimer) {
            clearInterval(this._qrScanTimer);
            this._qrScanTimer = null;
        }
        if (this._qrStream) {
            try {
                this._qrStream.getTracks().forEach(t => t.stop());
            } catch (e) {}
            this._qrStream = null;
        }
        const videoEl = document.getElementById('pair-qr-video');
        if (videoEl) videoEl.srcObject = null;
        document.getElementById('pair-qr-scan-modal')?.classList.add('hidden');
    },

    async decodeQrImageFile(file) {
        const statusEl = document.getElementById('pair-qr-scan-status');
        if (typeof window.BarcodeDetector !== 'function') {
            if (statusEl) statusEl.textContent = 'QR image decoding requires a browser with BarcodeDetector, or paste the scanned link below.';
            return;
        }
        try {
            const bitmap = await createImageBitmap(file);
            const detector = new window.BarcodeDetector({ formats: ['qr_code'] });
            const codes = await detector.detect(bitmap);
            if (bitmap.close) bitmap.close();
            const raw = codes?.[0]?.rawValue || '';
            const extracted = this._extractPairCodeFromText(raw);
            if (extracted) {
                this.closeQrScanner();
                await this.connectViaQrCode(extracted);
            } else if (statusEl) {
                statusEl.textContent = 'No Wave Pair QR code detected in that image.';
            }
        } catch (err) {
            if (statusEl) statusEl.textContent = 'Could not read QR image. Try pasting the scanned link or 6-digit ID.';
        }
    },

    _extractPairCodeFromText(raw) {
        const text = String(raw || '').trim();
        if (!text) return null;
        const paramMatch = text.match(/(?:code|pair_scan)=(\d{6})/i);
        if (paramMatch) return paramMatch[1];
        const digitMatch = text.match(/\b(\d{6})\b/);
        return digitMatch ? digitMatch[1] : null;
    },

    // =========================================================================
    // WebSocket Lifecycle & Event Dispatch
    // =========================================================================

    connectWebSocket() {
        if (typeof Auth === 'undefined' || !Auth.hasSession()) return;
        const token = (typeof Auth.getAccessToken === 'function')
            ? Auth.getAccessToken()
            : localStorage.getItem('wave_access_token');

        if (this.ws && (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)) {
            return;
        }

        try {
            const base = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : window.location.origin;
            const wsUrl = `${base.replace(/^http/i, 'ws')}/api/pair/ws`;
            this.ws = new WebSocket(wsUrl);

            this.ws.onopen = () => {
                if (token) {
                    try { this.ws.send(JSON.stringify({ type: 'auth', token })); } catch (e) {}
                }
                this.wsConnected = true;
                this._lastWsRxAt = Date.now();
                if (this._reconnectTimer) {
                    clearTimeout(this._reconnectTimer);
                    this._reconnectTimer = null;
                }
                this._startPing();
            };

            this.ws.onmessage = (event) => {
                this._lastWsRxAt = Date.now();
                try {
                    const msg = JSON.parse(event.data);
                    this._handleWsMessage(msg);
                } catch (e) {}
            };

            this.ws.onclose = () => {
                this.wsConnected = false;
                this._stopPing();
                this.ws = null;
                if (typeof Auth !== 'undefined' && Auth.hasSession()) {
                    if (!this._reconnectTimer) {
                        this._reconnectTimer = setTimeout(() => {
                            this._reconnectTimer = null;
                            this.connectWebSocket();
                        }, 3000);
                    }
                }
            };

            this.ws.onerror = () => {};
        } catch (e) {}
    },

    disconnectWebSocket() {
        this._stopPing();
        this._stopSenderHeartbeat();
        this._stopReceiverSyncLoop();
        this._resetReceiverPlaybackRate();
        if (this._reconnectTimer) {
            clearTimeout(this._reconnectTimer);
            this._reconnectTimer = null;
        }
        if (this.ws) {
            try { this.ws.close(); } catch (e) {}
            this.ws = null;
        }
        this.wsConnected = false;
        this._clockSamples = [];
        this._serverPerfOffsetMs = null;
        this._rttMs = null;
    },

    _startPing() {
        this._stopPing();
        this._sendClockPing();
        this._calibrationTimers.push(setTimeout(() => this._sendClockPing(), 250));
        this._calibrationTimers.push(setTimeout(() => this._sendClockPing(), 650));
        this._pingTimer = setInterval(() => {
            if (this.ws && this.ws.readyState === WebSocket.OPEN && this._lastWsRxAt > 0 && (Date.now() - this._lastWsRxAt) > 55000) {
                try { this.ws.close(); } catch (e) {}
                return;
            }
            this._sendClockPing();
        }, 20000);
    },

    _stopPing() {
        if (this._pingTimer) {
            clearInterval(this._pingTimer);
            this._pingTimer = null;
        }
        if (this._calibrationTimers.length > 0) {
            for (const tid of this._calibrationTimers) {
                clearTimeout(tid);
            }
            this._calibrationTimers = [];
        }
    },

    _handleWsMessage(msg) {
        if (!msg || !msg.type) return;

        switch (msg.type) {
            case 'pong':
                this._handleClockPong(msg);
                break;

            case 'pair_ws_ready':
                if (Array.isArray(msg.invites)) {
                    this.pairModeInvites = msg.invites;
                    this._updateNotificationBadges();
                    this._renderNotificationsModal();
                }
                if (msg.active_session) {
                    this._applySessionObject(msg.active_session);
                }
                break;

            case 'pair_presence': {
                const uid = String(msg.user_id || '');
                let changed = false;
                for (const p of this.pairs) {
                    if (String(p.id) === uid) {
                        p.online = Boolean(msg.online);
                        changed = true;
                    }
                }
                if (changed) {
                    this._renderPairsList();
                }
                break;
            }

            case 'pairs_updated':
                this.refreshOverview();
                if (msg.added_user && typeof showToast === 'function') {
                    const name = msg.added_user.display_name || msg.added_user.username || 'Friend';
                    showToast(`${name} added to your pairs list`, 'success');
                }
                break;

            case 'pair_request_received':
                this.refreshNotifications();
                if (msg.request?.from_user && typeof showToast === 'function') {
                    const name = msg.request.from_user.display_name || msg.request.from_user.username || 'Someone';
                    showToast(`${name} sent you a pair request`, 'info');
                }
                break;

            case 'pair_notifications_updated':
                this.refreshNotifications();
                break;

            case 'pair_mode_invite':
                if (msg.invite) {
                    const invId = String(msg.invite.invite_id || msg.invite.id);
                    this.pairModeInvites = [
                        msg.invite,
                        ...this.pairModeInvites.filter(i => String(i.invite_id || i.id) !== invId),
                    ];
                    this._updateNotificationBadges();
                    this._renderNotificationsModal();
                    const name = msg.invite.from_user?.display_name || msg.invite.from_user?.username || 'A friend';
                    if (typeof showToast === 'function') {
                        showToast(`${name} invited you to Pair Mode (check Profile)`, 'info', 4500);
                    }
                }
                break;

            case 'pair_mode_declined':
                if (typeof showToast === 'function') {
                    const name = msg.by_user?.display_name || msg.by_user?.username || 'Friend';
                    showToast(`${name} declined Pair Mode`, 'info');
                }
                break;

            case 'pair_session_started':
                if (msg.session) {
                    this.pairModeInvites = [];
                    this._updateNotificationBadges();
                    this._applySessionObject(msg.session);
                    if (typeof showToast === 'function') {
                        const partner = msg.session.partner?.display_name || msg.session.partner?.username || 'Friend';
                        showToast(`Pair Mode started with ${partner}`, 'success');
                    }
                }
                break;

            case 'pair_sync_state':
                if (msg.session) {
                    this._applyReceiverSyncState(msg.session);
                }
                break;

            case 'pair_remote_command':
                if (msg.command) {
                    this._executeRemoteCommandOnSender(msg.command);
                }
                break;

            case 'pair_swap_request':
                if (msg.session) {
                    this.activeSession = msg.session;
                }
                this._showSwapPrompt(msg.from_user || msg.session?.partner);
                break;

            case 'pair_swap_declined':
                this._swapRequestPending = false;
                this._updateReceiverSenderButton();
                if (typeof showToast === 'function') {
                    const name = msg.by_user?.display_name || msg.by_user?.username || 'Sender';
                    showToast(`${name} kept the Sender position`, 'info');
                }
                break;

            case 'pair_role_swapped':
                if (msg.session) {
                    this.closeSwapModal();
                    this._swapRequestPending = false;
                    this._applySessionObject(msg.session);
                    if (typeof showToast === 'function') {
                        showToast(
                            msg.session.role === 'sender' ? 'You are now the Sender!' : 'You are now the Receiver',
                            'success'
                        );
                    }
                }
                break;

            case 'pair_session_ended':
                this._teardownSessionLocal(true);
                break;
        }
    },
};

window.PairManager = PairManager;
