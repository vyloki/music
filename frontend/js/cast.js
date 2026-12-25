/**
 * Wave Connect & Cast Manager
 * Unified multi-device playback engine supporting:
 *   1. Google Cast / Chromecast (Server CastV2 LAN control + Web Sender SDK)
 *   2. Wave Connect WebSocket Receivers (/tv & other Wave apps/browsers)
 *   3. Smart TV UPnP/DLNA MediaRenderers (via backend SOAP proxy)
 *   4. Browser Remote Playback API (AirPlay / Wireless Display)
 */
const CastManager = {
    FAVORITES_STORAGE_KEY: 'wave_cast_favorites',
    RECENT_STORAGE_KEY: 'wave_cast_recent',
    ACTIVE_TARGET_STORAGE_KEY: 'wave_cast_active_target',
    MAX_RECENT_DEVICES: 5,

    deviceId: null,
    deviceName: '',
    room: 'default',
    ws: null,
    wsConnected: false,
    reconnectTimer: null,

    // Active remote target: null = local playback ('This computer' / 'This device')
    // { id, name, type, protocol, protocol_label, host, port, model, _useServerCast }
    activeTarget: null,
    devices: [],
    favorites: [],
    recentDevices: [],
    streamOrigin: '',
    lanBaseUrl: '',
    _connectingDeviceId: null,

    // Google Cast Web Sender SDK state
    castSdkLoaded: false,
    castFrameworkReady: false,
    castContext: null,
    remotePlayer: null,
    remotePlayerController: null,
    _castPollTimer: null,
    _castMediaLoadedId: null,
    _castHasStartedPlaying: false,

    // Remote state mirror for Wave Connect / DLNA / Server Cast
    remoteState: {
        isPlaying: false,
        position: 0,
        duration: 0,
        volume: 80,
    },
    _dlnaTickTimer: null,
    _serverCastTimer: null,
    _serverCastStarted: false,
    _serverCastLoading: false,
    _serverCastPollErrors: 0,
    _serverCastExitMisses: 0,
    _activeTrackId: null,
    _stateSeq: 0,
    _pollGeneration: 0,
    _wsPingTimer: null,
    _lastWsRxAt: 0,
    _lastEndedTrackId: null,
    _playFailCount: 0,

    init() {
        this.deviceId = this._getOrCreateDeviceId();
        this.deviceName = this._detectLocalDeviceName();
        this._loadSavedDevices();
        this.bindUI();
        if (this._hasAuthSession()) {
            this.fetchCastInfo();
            this.connectWebSocket();
        }
        this.setupRemotePlaybackAPI();
        this.renderDevices();
        this.updateDeviceIndicator();

        const savedActive = this._loadActiveTarget();
        if (savedActive) {
            this._restorePersistedConnection(savedActive);
        }

        // Immediately stop connected /tv receiver when user closes this tab, browser, or app
        const stopOnLeave = () => {
            if (!this.activeTarget || this.activeTarget.protocol !== 'wave_connect') return;
            const targetId = this.activeTarget.id;
            try {
                if (this.ws && this.ws.readyState === WebSocket.OPEN) {
                    this.ws.send(JSON.stringify({
                        type: 'command',
                        target_device_id: targetId,
                        command: 'stop',
                        payload: { clear_queue: true, reason: 'controller_closed' },
                    }));
                }
            } catch (e) {}
            try {
                const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
                const headers = (typeof API !== 'undefined' && typeof API.getHeaders === 'function')
                    ? API.getHeaders()
                    : { 'Content-Type': 'application/json' };
                fetch(`${apiBase}/api/cast/command`, {
                    method: 'POST',
                    keepalive: true,
                    credentials: (typeof API !== 'undefined' && API.baseUrl) ? 'include' : 'same-origin',
                    headers,
                    body: JSON.stringify({
                        device_id: targetId,
                        protocol: 'wave_connect',
                        command: 'stop',
                        payload: { clear_queue: true, reason: 'controller_closed' },
                        sender_device_id: this.deviceId,
                    }),
                }).catch(() => {});
            } catch (e) {}
        };
        window.addEventListener('pagehide', stopOnLeave);
        window.addEventListener('beforeunload', stopOnLeave);
    },

    _hasAuthSession() {
        if (typeof Auth !== 'undefined' && typeof Auth.hasSession === 'function') {
            return Auth.hasSession();
        }
        return Boolean(
            typeof AppState !== 'undefined' &&
            AppState.isAuthenticated &&
            (localStorage.getItem('wave_access_token') || localStorage.getItem('wave_session_active') === '1')
        );
    },

    _fetchOptions(extra = {}) {
        const headers = (typeof API !== 'undefined' && typeof API.getHeaders === 'function')
            ? API.getHeaders()
            : { 'Content-Type': 'application/json' };
        const creds = (typeof API !== 'undefined' && API.baseUrl) ? 'include' : 'same-origin';
        return {
            credentials: creds,
            ...extra,
            headers: { ...headers, ...(extra.headers || {}) },
        };
    },

    onAuthChanged(isAuthenticated) {
        if (isAuthenticated && this._hasAuthSession()) {
            this.fetchCastInfo();
            this.connectWebSocket();
        } else {
            this.disconnectWebSocket();
            this.devices = [];
            this.activeTarget = null;
            this.renderDevices();
            this.updateDeviceIndicator();
        }
    },

    disconnectWebSocket() {
        clearTimeout(this.reconnectTimer);
        this.reconnectTimer = null;
        clearInterval(this._wsPingTimer);
        this._wsPingTimer = null;
        if (this.ws) {
            try { this.ws.close(); } catch (e) {}
            this.ws = null;
        }
        this.wsConnected = false;
    },

    _getOrCreateDeviceId() {
        const key = 'wave_connect_device_id';
        let id = localStorage.getItem(key);
        if (!id) {
            id = `wave-${Math.random().toString(36).slice(2, 10)}`;
            localStorage.setItem(key, id);
        }
        return id;
    },

    _detectLocalDeviceName() {
        const ua = navigator.userAgent || '';
        if (/iPhone/i.test(ua)) return 'This iPhone';
        if (/iPad/i.test(ua)) return 'This iPad';
        if (/Android/i.test(ua)) return 'This Android device';
        return 'This computer';
    },

    _detectLocalDeviceType() {
        const ua = navigator.userAgent || '';
        if (/iPhone|iPad|Android|Mobile/i.test(ua)) return 'mobile';
        return 'computer';
    },

    isCasting() {
        return Boolean(this.activeTarget);
    },

    // =========================================================================
    // Saved Favorites, Previously Connected & Active Target Persistence
    // =========================================================================

    _serializeDevice(device) {
        if (!device || !device.id) return null;
        return {
            id: String(device.id),
            name: String(device.name || 'Device'),
            type: String(device.type || 'tv'),
            protocol: String(device.protocol || 'wave_connect'),
            protocol_label: String(device.protocol_label || device.protocol || 'Cast'),
            host: device.host ? String(device.host) : '',
            port: device.port ? Number(device.port) : (device.protocol === 'googlecast' ? 8009 : 0),
            model: device.model ? String(device.model) : '',
            can_control_server: Boolean(device.can_control_server || (device.protocol === 'googlecast' && device.host)),
        };
    },

    _deviceHintPayload(device) {
        if (!device || !device.host) return undefined;
        return {
            host: device.host,
            port: device.port || 8009,
            name: device.name || 'Google Cast',
            model: device.model || 'Google Cast',
        };
    },

    _loadSavedDevices() {
        try {
            const rawFavs = JSON.parse(localStorage.getItem(this.FAVORITES_STORAGE_KEY) || '[]');
            this.favorites = Array.isArray(rawFavs)
                ? rawFavs.map(d => this._serializeDevice(d)).filter(Boolean)
                : [];
        } catch (e) {
            this.favorites = [];
        }

        try {
            const rawRecent = JSON.parse(localStorage.getItem(this.RECENT_STORAGE_KEY) || '[]');
            this.recentDevices = Array.isArray(rawRecent)
                ? rawRecent
                    .map(d => {
                        const clean = this._serializeDevice(d);
                        if (!clean) return null;
                        return { ...clean, lastConnectedAt: Number(d.lastConnectedAt || Date.now()) };
                    })
                    .filter(Boolean)
                    .slice(0, this.MAX_RECENT_DEVICES)
                : [];
        } catch (e) {
            this.recentDevices = [];
        }
    },

    _saveFavorites() {
        try {
            localStorage.setItem(this.FAVORITES_STORAGE_KEY, JSON.stringify(this.favorites));
        } catch (e) {}
    },

    _saveRecentDevices() {
        try {
            localStorage.setItem(this.RECENT_STORAGE_KEY, JSON.stringify(this.recentDevices));
        } catch (e) {}
    },

    _saveActiveTarget(target, track = null) {
        try {
            if (!target) {
                localStorage.removeItem(this.ACTIVE_TARGET_STORAGE_KEY);
                return;
            }
            const serialized = this._serializeDevice(target);
            if (!serialized) return;
            const currentTrack = track || ((typeof Player !== 'undefined') ? Player.currentTrack : null);
            const leanTrack = currentTrack ? {
                video_id: currentTrack.video_id || currentTrack.id || '',
                title: currentTrack.title || currentTrack.track_name || '',
                track_name: currentTrack.track_name || currentTrack.title || '',
                artist: currentTrack.artist || '',
                movie: currentTrack.movie || '',
                album: currentTrack.album || '',
                thumbnail: currentTrack.thumbnail || currentTrack.album_art || '',
                duration: currentTrack.duration || 0,
                is_extracted: Boolean(currentTrack.is_extracted),
            } : null;
            localStorage.setItem(
                this.ACTIVE_TARGET_STORAGE_KEY,
                JSON.stringify({
                    ...serialized,
                    _useServerCast: Boolean(target._useServerCast),
                    lastTrack: leanTrack,
                    connectedAt: Date.now(),
                })
            );
        } catch (e) {}
    },

    _loadActiveTarget() {
        try {
            const raw = localStorage.getItem(this.ACTIVE_TARGET_STORAGE_KEY);
            if (!raw) return null;
            const parsed = JSON.parse(raw);
            if (!parsed || !parsed.id) return null;
            return {
                ...this._serializeDevice(parsed),
                _useServerCast: Boolean(parsed._useServerCast),
                lastTrack: parsed.lastTrack || null,
            };
        } catch (e) {
            return null;
        }
    },

    isFavorite(deviceId) {
        return this.favorites.some(d => d.id === deviceId);
    },

    toggleFavorite(device) {
        if (!device || !device.id || device.protocol === 'remote_playback') return;
        const idx = this.favorites.findIndex(d => d.id === device.id);
        if (idx >= 0) {
            this.favorites.splice(idx, 1);
            this._saveFavorites();
            this.renderDevices();
            if (typeof showToast === 'function') {
                showToast(`Removed ${device.name} from favorites`, 'info');
            }
        } else {
            const clean = this._serializeDevice(device);
            if (!clean) return;
            this.favorites.unshift(clean);
            this._saveFavorites();
            this.renderDevices();
            if (typeof showToast === 'function') {
                showToast(`Added ${device.name} to favorites`, 'success');
            }
        }
    },

    recordRecentDevice(device) {
        if (!device || !device.id || device.protocol === 'remote_playback') return;
        const clean = this._serializeDevice(device);
        if (!clean) return;

        // Deduplicate by id or by same Google Cast LAN host
        this.recentDevices = this.recentDevices.filter(d => {
            if (d.id === clean.id) return false;
            if (clean.protocol === 'googlecast' && clean.host && d.protocol === 'googlecast' && d.host === clean.host) {
                return false;
            }
            return true;
        });

        this.recentDevices.unshift({
            ...clean,
            lastConnectedAt: Date.now(),
        });
        this.recentDevices = this.recentDevices.slice(0, this.MAX_RECENT_DEVICES);
        this._saveRecentDevices();

        // Keep favorite metadata fresh if IP/name updated
        const favIdx = this.favorites.findIndex(d => d.id === clean.id);
        if (favIdx >= 0) {
            this.favorites[favIdx] = clean;
            this._saveFavorites();
        }
    },

    clearRecentDevices() {
        this.recentDevices = [];
        this._saveRecentDevices();
        this.renderDevices();
        if (typeof showToast === 'function') {
            showToast('Cleared previously connected devices', 'info');
        }
    },

    _findDeviceById(devId) {
        if (!devId) return null;
        const live = this.devices.find(d => d.id === devId);
        const fav = this.favorites.find(d => d.id === devId);
        const recent = this.recentDevices.find(d => d.id === devId);
        const active = (this.activeTarget && this.activeTarget.id === devId) ? this.activeTarget : null;
        const base = fav || recent || active || live;
        if (!base) return null;
        return {
            ...base,
            ...(live || {}),
            _isDiscovered: Boolean(live),
        };
    },

    async _restorePersistedConnection(savedTarget) {
        if (!savedTarget || !savedTarget.id) return;
        if (savedTarget.protocol === 'googlecast' && (savedTarget._useServerCast || savedTarget.host)) {
            try {
                const { ok, data } = await this._postCastCommand(savedTarget.id, 'googlecast', 'status', {
                    device: this._deviceHintPayload(savedTarget),
                });
                if (ok && data && data.ok && (data.connected || data.receiver_active)) {
                    this.activeTarget = { ...savedTarget, _useServerCast: true };
                    this.remoteState.isPlaying = Boolean(data.is_playing);
                    if (typeof data.position === 'number') this.remoteState.position = data.position;
                    if (typeof data.duration === 'number' && data.duration > 0) this.remoteState.duration = data.duration;
                    if (typeof data.volume === 'number') this.remoteState.volume = data.volume;

                    if (typeof Player !== 'undefined') {
                        Player.activeEngine = 'cast';
                        if (Player.audio) {
                            try {
                                Player.audio.pause();
                                Player.audio.removeAttribute('src');
                            } catch (e) {}
                        }
                        if (!Player.currentTrack && savedTarget.lastTrack && savedTarget.lastTrack.video_id) {
                            Player.currentTrack = savedTarget.lastTrack;
                            Player.updateTrackUI(savedTarget.lastTrack);
                        }
                        if (Player.isPlaying !== this.remoteState.isPlaying) {
                            Player.isPlaying = this.remoteState.isPlaying;
                            Player.onPlayState(this.remoteState.isPlaying);
                        }
                        this._syncRemoteProgressToPlayer(this.remoteState.position, this.remoteState.duration);
                    }
                    this.updateDeviceIndicator();
                    this.renderDevices();
                    this._startServerCastPoller();
                    return;
                }
            } catch (e) {}
        }
        this._saveActiveTarget(null);
    },

    _castInfoInflight: null,
    _lastCastInfoAt: 0,

    async fetchCastInfo(force = false) {
        if (!this._hasAuthSession()) {
            this.streamOrigin = window.location.origin;
            return;
        }
        if (this._castInfoInflight) return this._castInfoInflight;
        if (!force && this._lastCastInfoAt && (Date.now() - this._lastCastInfoAt < 5000)) {
            return;
        }
        this._castInfoInflight = (async () => {
            try {
                const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
                const res = await fetch(`${apiBase}/api/cast/info`, this._fetchOptions());
                if (!res.ok) return;
                const data = await res.json();
                this.lanBaseUrl = data.lan_base_url || '';
                this.streamOrigin = data.stream_origin || window.location.origin;
                this._lastCastInfoAt = Date.now();
            } catch (e) {
                this.streamOrigin = window.location.origin;
            } finally {
                this._castInfoInflight = null;
            }
        })();
        return this._castInfoInflight;
    },

    getStreamUrl(track, protocolOverride = null) {
        if (!track || !track.video_id) return '';
        const base = this.streamOrigin || this.lanBaseUrl || window.location.origin;
        const vid = String(track.video_id);
        if (track.is_extracted || vid.startsWith('ext_')) {
            return `${base}/api/extract/stream/${encodeURIComponent(vid)}`;
        }
        const proto = protocolOverride || this.activeTarget?.protocol || '';
        const isProvider = /^(sub_|jf_|plex_|am_)/.test(vid);
        if (!isProvider && (proto === 'googlecast' || proto === 'dlna')) {
            // Chromecast & DLNA TVs reliably decode AAC/MP4 rather than WebM/Opus
            return `${base}/api/stream/${encodeURIComponent(vid)}?codec=aac`;
        }
        return `${base}/api/stream/${encodeURIComponent(vid)}`;
    },

    // =========================================================================
    // UI Binding & Connect Drawer
    // =========================================================================

    bindUI() {
        const btnDevice = document.getElementById('btn-device');
        const btnLyricsConnect = document.getElementById('lyrics-sheet-connect');
        const indicatorBar = document.getElementById('device-indicator-bar');
        const btnDisconnectBar = document.getElementById('btn-disconnect-device');
        const closeBtn = document.getElementById('btn-close-connect');
        const refreshBtn = document.getElementById('btn-refresh-devices');
        const localCard = document.getElementById('connect-local-device');
        const favoritesList = document.getElementById('connect-favorites-list');
        const recentList = document.getElementById('connect-recent-list');
        const devicesList = document.getElementById('connect-devices-list');
        const clearRecentBtn = document.getElementById('btn-clear-recent-devices');
        const openTvBtn = document.getElementById('btn-open-tv-receiver');
        const pairForm = document.getElementById('connect-pair-form');
        const helpToggle = document.getElementById('btn-connect-help');
        const helpBox = document.getElementById('connect-help-box');
        const gcastTrigger = document.getElementById('btn-google-cast-native');

        btnDevice?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.toggleDrawer();
        });

        btnLyricsConnect?.addEventListener('click', () => {
            if (typeof Player !== 'undefined' && Player.toggleLyricsMoreSheet) {
                Player.toggleLyricsMoreSheet(false);
            }
            document.getElementById('lyrics-overlay')?.classList.add('hidden');
            this.openDrawer();
        });

        indicatorBar?.addEventListener('click', (e) => {
            if (e.target.closest('#btn-disconnect-device')) return;
            this.openDrawer();
        });

        btnDisconnectBar?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.disconnect();
        });

        closeBtn?.addEventListener('click', () => {
            this.closeDrawer();
        });

        refreshBtn?.addEventListener('click', () => {
            this.refreshDevices(true);
        });

        localCard?.addEventListener('click', () => {
            this.switchToLocalDevice();
        });

        clearRecentBtn?.addEventListener('click', () => {
            this.clearRecentDevices();
        });

        [favoritesList, recentList, devicesList].forEach(container => {
            container?.addEventListener('click', (e) => this._handleDeviceListClick(e));
        });

        openTvBtn?.addEventListener('click', () => {
            const url = `${this.streamOrigin || window.location.origin}/tv`;
            window.open('/tv', '_blank', 'noopener');
            if (typeof showToast === 'function') {
                showToast(`Opened Wave TV Receiver (${url})`, 'info');
            }
        });

        pairForm?.addEventListener('submit', async (e) => {
            e.preventDefault();
            const input = document.getElementById('connect-pair-code-input');
            const code = (input?.value || '').trim();
            if (!code) return;
            await this.pairByCode(code);
            if (input) input.value = '';
        });

        helpToggle?.addEventListener('click', () => {
            helpBox?.classList.toggle('hidden');
        });

        gcastTrigger?.addEventListener('click', () => {
            this.promptGoogleCast();
        });

        document.addEventListener('click', (e) => {
            const drawer = document.getElementById('connect-drawer');
            if (!drawer || drawer.classList.contains('hidden')) return;
            if (drawer.contains(e.target)) return;
            if (e.target.closest('#btn-device, #lyrics-sheet-connect, #device-indicator-bar')) return;
            this.closeDrawer();
        });

        document.addEventListener('keydown', (e) => {
            if (e.key !== 'Escape') return;
            const drawer = document.getElementById('connect-drawer');
            if (drawer && !drawer.classList.contains('hidden')) {
                this.closeDrawer();
            }
        });
    },

    _handleDeviceListClick(e) {
        const actionBtn = e.target.closest('[data-cast-action]');
        const card = e.target.closest('[data-cast-device-id]');
        if (!card) return;
        const devId = card.getAttribute('data-cast-device-id');
        if (!devId) return;

        const action = actionBtn ? actionBtn.getAttribute('data-cast-action') : 'connect';
        if (action === 'favorite') {
            e.stopPropagation();
            const device = this._findDeviceById(devId);
            if (device) this.toggleFavorite(device);
            return;
        }
        if (action === 'disconnect') {
            e.stopPropagation();
            this.disconnect();
            return;
        }

        if (this.activeTarget && this.activeTarget.id === devId) {
            return;
        }
        const device = this._findDeviceById(devId);
        if (device) {
            this.connectToDevice(device);
        }
    },

    toggleDrawer() {
        const drawer = document.getElementById('connect-drawer');
        if (!drawer) return;
        if (drawer.classList.contains('hidden')) {
            this.openDrawer();
        } else {
            this.closeDrawer();
        }
    },

    openDrawer() {
        const drawer = document.getElementById('connect-drawer');
        if (!drawer) return;
        if (typeof PairManager !== 'undefined' && typeof PairManager.closeDrawer === 'function') {
            PairManager.closeDrawer();
        }
        if (typeof Library !== 'undefined' && typeof Library.closeImportPlaylistDrawer === 'function') {
            Library.closeImportPlaylistDrawer();
        }
        if (typeof Library !== 'undefined' && typeof Library.closePlaylistAddDrawer === 'function') {
            Library.closePlaylistAddDrawer();
        }
        drawer.classList.remove('hidden');
        document.getElementById('btn-device')?.classList.add('active');
        this.initGoogleCastSDK();
        this.renderDevices();
        this.refreshDevices(true);
        if (typeof window.safeCreateIcons === 'function') {
            window.safeCreateIcons({ nodes: [drawer] });
        }
    },

    closeDrawer() {
        const drawer = document.getElementById('connect-drawer');
        if (!drawer) return;
        drawer.classList.add('hidden');
        if (!this.isCasting()) {
            document.getElementById('btn-device')?.classList.remove('active');
        }
    },

    async refreshDevices(forceScan = false) {
        const statusEl = document.getElementById('connect-scan-status');
        if (statusEl) {
            statusEl.textContent = forceScan ? 'Scanning network...' : '';
        }
        if (!this._hasAuthSession()) {
            if (statusEl) statusEl.textContent = '';
            this.renderDevices();
            return;
        }
        try {
            const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
            const q = new URLSearchParams({
                room: this.room,
                exclude_id: this.deviceId,
                refresh: forceScan ? 'true' : 'false',
            });
            const res = await fetch(`${apiBase}/api/cast/devices?${q.toString()}`, this._fetchOptions());
            if (res.ok) {
                const data = await res.json();
                if (data.stream_origin) this.streamOrigin = data.stream_origin;
                if (data.lan_base_url) this.lanBaseUrl = data.lan_base_url;
                this._mergeDiscoveredDevices(data.devices || []);
            }
        } catch (e) {
            console.debug('Cast device refresh failed:', e);
        } finally {
            if (statusEl) {
                statusEl.textContent = '';
            }
            this.renderDevices();
        }
    },

    _mergeDiscoveredDevices(serverDevices) {
        const list = Array.isArray(serverDevices) ? [...serverDevices] : [];
        // Keep activeTarget visible even if a transient mDNS UDP scan misses a packet
        if (this.activeTarget && this.activeTarget.id && !list.some(d => d.id === this.activeTarget.id)) {
            list.unshift({
                ...this.activeTarget,
                status: 'connected',
            });
        }
        // Add browser native AirPlay / Remote Playback entry if supported
        if (this._remotePlaybackSupported) {
            list.push({
                id: 'browser:remote_playback',
                name: 'AirPlay / Wireless Display',
                type: 'speaker',
                protocol: 'remote_playback',
                protocol_label: 'Browser Cast / AirPlay',
                status: 'available',
            });
        }
        this.devices = list;

        // Refresh saved favorite/recent host details if mDNS gave updated IP/name
        let favChanged = false;
        let recentChanged = false;
        list.forEach(dev => {
            if (!dev || !dev.id) return;
            const favIdx = this.favorites.findIndex(f => f.id === dev.id);
            if (favIdx >= 0) {
                this.favorites[favIdx] = this._serializeDevice(dev);
                favChanged = true;
            }
            const recIdx = this.recentDevices.findIndex(r => r.id === dev.id);
            if (recIdx >= 0) {
                this.recentDevices[recIdx] = {
                    ...this._serializeDevice(dev),
                    lastConnectedAt: this.recentDevices[recIdx].lastConnectedAt,
                };
                recentChanged = true;
            }
        });
        if (favChanged) this._saveFavorites();
        if (recentChanged) this._saveRecentDevices();
    },

    _renderDeviceCardHtml(dev, options = {}) {
        const isSelected = Boolean(this.activeTarget && this.activeTarget.id === dev.id);
        const isConnecting = Boolean(this._connectingDeviceId && this._connectingDeviceId === dev.id);
        const isFav = this.isFavorite(dev.id);
        const canFavorite = dev.protocol !== 'remote_playback';
        const iconName = dev.type === 'tv' ? 'tv' : (dev.type === 'mobile' ? 'smartphone' : (dev.type === 'speaker' ? 'speaker' : 'monitor'));
        const safeName = this._escapeHtml(dev.name || 'Device');
        const safeProto = this._escapeHtml(dev.protocol_label || dev.protocol || 'Cast');
        const safeId = this._escapeHtml(dev.id || '');

        let statusPrefix = '';
        if (isConnecting) {
            statusPrefix = 'Connecting... · ';
        } else if (isSelected) {
            statusPrefix = 'Connected · ';
        } else if (options.isSaved && !options.isOnline) {
            statusPrefix = 'Saved · ';
        }

        const favButton = canFavorite ? `
            <button type="button"
                    class="connect-fav-btn ${isFav ? 'is-favorite' : ''}"
                    data-cast-action="favorite"
                    title="${isFav ? 'Remove from favorites' : 'Save to favorites'}"
                    aria-label="${isFav ? 'Remove from favorites' : 'Save to favorites'}">
                <i data-lucide="star"></i>
            </button>
        ` : '';

        const disconnectButton = isSelected ? `
            <button type="button"
                    class="connect-disconnect-btn"
                    data-cast-action="disconnect"
                    title="Disconnect from ${safeName}"
                    aria-label="Disconnect from ${safeName}">Disconnect</button>
        ` : '';

        return `
            <div class="connect-device-card ${isSelected ? 'active' : ''} ${isConnecting ? 'connecting' : ''}"
                 data-cast-device-id="${safeId}">
                <button type="button"
                        class="connect-device-main"
                        data-cast-action="connect">
                    <span class="connect-device-icon">
                        <i data-lucide="${iconName}"></i>
                    </span>
                    <span class="connect-device-meta">
                        <span class="connect-device-name">${safeName}</span>
                        <span class="connect-device-sub">${statusPrefix}${safeProto}</span>
                    </span>
                </button>
                <span class="connect-card-actions">
                    ${disconnectButton}
                    ${favButton}
                </span>
            </div>
        `;
    },

    renderDevices() {
        const localCard = document.getElementById('connect-local-device');
        const localNameEl = document.getElementById('connect-local-name');
        const localSubEl = document.getElementById('connect-local-sub');
        const favSection = document.getElementById('connect-favorites-section');
        const favListEl = document.getElementById('connect-favorites-list');
        const recentSection = document.getElementById('connect-recent-section');
        const recentListEl = document.getElementById('connect-recent-list');
        const availableHeader = document.getElementById('connect-available-header');
        const listEl = document.getElementById('connect-devices-list');
        const emptyEl = document.getElementById('connect-empty-state');

        const isLocalActive = !this.isCasting();
        if (localCard) {
            localCard.classList.toggle('active', isLocalActive);
        }
        if (localNameEl) {
            localNameEl.textContent = this.deviceName;
        }
        if (localSubEl) {
            localSubEl.textContent = isLocalActive
                ? (typeof Player !== 'undefined' && Player.isPlaying ? 'Playing on this device' : 'This device')
                : 'Switch playback back here';
        }

        const liveById = new Map();
        (this.devices || []).forEach(d => {
            if (d && d.id) liveById.set(d.id, d);
        });

        const shownIds = new Set();

        // 1. Favorites Section
        if (favSection && favListEl) {
            if (this.favorites.length > 0) {
                favSection.classList.remove('hidden');
                favListEl.innerHTML = this.favorites.map(fav => {
                    shownIds.add(fav.id);
                    const live = liveById.get(fav.id);
                    const merged = live ? { ...fav, ...live } : fav;
                    return this._renderDeviceCardHtml(merged, { isSaved: true, isOnline: Boolean(live) });
                }).join('');
            } else {
                favSection.classList.add('hidden');
                favListEl.innerHTML = '';
            }
        }

        // 2. Previously Connected Section (excluding items already in Favorites)
        const visibleRecent = this.recentDevices.filter(r => !shownIds.has(r.id));
        if (recentSection && recentListEl) {
            if (visibleRecent.length > 0) {
                recentSection.classList.remove('hidden');
                recentListEl.innerHTML = visibleRecent.map(rec => {
                    shownIds.add(rec.id);
                    const live = liveById.get(rec.id);
                    const merged = live ? { ...rec, ...live } : rec;
                    return this._renderDeviceCardHtml(merged, { isSaved: true, isOnline: Boolean(live) });
                }).join('');
            } else {
                recentSection.classList.add('hidden');
                recentListEl.innerHTML = '';
            }
        }

        // 3. Other Discovered Devices
        if (!listEl) return;
        const remainingDevices = (this.devices || []).filter(d => d && !shownIds.has(d.id));
        const hasAnyDevice = shownIds.size > 0 || remainingDevices.length > 0;

        if (availableHeader) {
            availableHeader.classList.toggle('hidden', hasAnyDevice && remainingDevices.length === 0);
        }

        if (!hasAnyDevice) {
            listEl.innerHTML = '';
            emptyEl?.classList.remove('hidden');
        } else {
            emptyEl?.classList.add('hidden');
            listEl.innerHTML = remainingDevices.map(dev => this._renderDeviceCardHtml(dev, { isSaved: false, isOnline: true })).join('');
        }

        if (typeof window.safeCreateIcons === 'function') {
            const drawer = document.getElementById('connect-drawer');
            if (drawer) window.safeCreateIcons({ nodes: [drawer] });
        }
    },

    updateDeviceIndicator() {
        const bar = document.getElementById('device-indicator-bar');
        const textEl = document.getElementById('device-indicator-text');
        const btnDevice = document.getElementById('btn-device');

        if (this.activeTarget) {
            if (textEl) textEl.textContent = `Playing on ${this.activeTarget.name}`;
            bar?.classList.remove('hidden');
            btnDevice?.classList.add('connected');
            btnDevice?.classList.add('active');
        } else {
            if (textEl) textEl.textContent = `Playing on ${this.deviceName}`;
            bar?.classList.add('hidden');
            btnDevice?.classList.remove('connected');
            const drawerOpen = !document.getElementById('connect-drawer')?.classList.contains('hidden');
            btnDevice?.classList.toggle('active', drawerOpen);
        }
    },

    _escapeHtml(text) {
        if (typeof escapeHtml === 'function') return escapeHtml(text);
        const div = document.createElement('div');
        div.textContent = String(text ?? '');
        return div.innerHTML;
    },

    // =========================================================================
    // Connecting, Disconnecting & Switching Devices
    // =========================================================================

    async disconnect() {
        return this.switchToLocalDevice();
    },

    async connectToDevice(device) {
        if (!device || this._connectingDeviceId) return;

        if (device.protocol === 'googlecast') {
            // Prefer direct 1-click LAN CastV2 control when host/server control is available
            if (device.can_control_server || (device.host && device.port)) {
                await this._connectServerGoogleCast(device);
            } else {
                await this.promptGoogleCast(device);
            }
            return;
        }

        if (device.protocol === 'remote_playback') {
            if (typeof Player !== 'undefined' && Player.audio && Player.audio.remote) {
                try {
                    await Player.audio.remote.prompt();
                } catch (e) {
                    if (typeof showToast === 'function') {
                        showToast('No AirPlay / Wireless devices available in this browser', 'info');
                    }
                }
            }
            return;
        }

        // Wave Connect (WebSocket receiver) or DLNA Smart TV
        this._connectingDeviceId = device.id;
        this.renderDevices();
        try {
            const snapshot = this._captureLocalPlaybackSnapshot();
            this._stopLocalAudioEngines();

            this.activeTarget = device;
            this.recordRecentDevice(device);
            this._saveActiveTarget(device);

            if (typeof Player !== 'undefined') {
                Player.activeEngine = 'cast';
            }
            this.updateDeviceIndicator();

            if (snapshot.track) {
                await this.playTrack(snapshot.track, snapshot.position);
                if (!snapshot.wasPlaying) {
                    await this.pause();
                }
            } else if (device.current_track && typeof Player !== 'undefined') {
                Player.currentTrack = device.current_track;
                Player.updateTrackUI(device.current_track);
                Player.onPlayState(Boolean(device.is_playing));
            }

            if (device.protocol === 'dlna') {
                this._startDlnaTicker();
            }

            if (typeof showToast === 'function') {
                showToast(`Connected to ${device.name}`, 'success');
            }
        } finally {
            this._connectingDeviceId = null;
            this.renderDevices();
        }
    },

    async switchToLocalDevice(options = {}) {
        const { silentRemoteStop = false, reasonMessage = '' } = options;
        this._saveActiveTarget(null);

        if (!this.activeTarget) {
            this.closeDrawer();
            return;
        }

        const prevTarget = this.activeTarget;
        const resumeTrack = (typeof Player !== 'undefined') ? Player.currentTrack : null;
        const resumePos = this.remoteState.position || 0;
        const wasPlaying = this.remoteState.isPlaying;

        this._stopDlnaTicker();
        this._stopCastPoller();
        this._stopServerCastPoller();
        this._serverCastStarted = false;
        this._serverCastLoading = false;
        this._serverCastPollErrors = 0;
        this._serverCastExitMisses = 0;
        this._lastEndedTrackId = null;
        this._playFailCount = 0;
        this._activeTrackId = null;
        this._pollGeneration += 1;
        this.activeTarget = null;
        this.updateDeviceIndicator();
        this.renderDevices();

        // Stop remote device cleanly when user initiated disconnect
        if (!silentRemoteStop) {
            if (prevTarget.protocol === 'googlecast') {
                if (prevTarget._useServerCast) {
                    this._postCastCommand(prevTarget.id, 'googlecast', 'disconnect', {
                        device: this._deviceHintPayload(prevTarget),
                    }).catch(() => {});
                } else if (this.castContext) {
                    try {
                        const session = this.castContext.getCurrentSession();
                        if (session) session.endSession(true);
                    } catch (e) {}
                }
            } else if (prevTarget.protocol === 'wave_connect') {
                this._postCastCommand(prevTarget.id, 'wave_connect', 'stop', { clear_queue: true, reason: 'user_disconnected' }).catch(() => {});
            } else if (prevTarget.protocol === 'dlna') {
                this._postCastCommand(prevTarget.id, prevTarget.protocol, 'pause', {}).catch(() => {});
            }
        }

        if (typeof Player !== 'undefined') {
            Player.activeEngine = 'audio';
            if (silentRemoteStop) {
                Player.isPlaying = false;
                Player.onPlayState(false);
            } else if (resumeTrack) {
                await Player.play(resumeTrack);
                if (resumePos > 1) {
                    setTimeout(() => Player.seekToSeconds(resumePos), 400);
                }
                if (!wasPlaying) {
                    setTimeout(() => {
                        if (!Player.audio.paused) Player.togglePlay();
                    }, 450);
                }
            } else {
                Player.isPlaying = false;
                Player.onPlayState(false);
            }
        }

        if (typeof showToast === 'function') {
            showToast(reasonMessage || `Disconnected from ${prevTarget.name}`, 'info');
        }
    },

    _captureLocalPlaybackSnapshot() {
        if (typeof Player === 'undefined') {
            return { track: null, position: 0, wasPlaying: false };
        }
        let pos = 0;
        if (Player.activeEngine === 'cast') {
            pos = this.remoteState.position || 0;
        } else if (Player.activeEngine === 'yt' && typeof YTBridge !== 'undefined' && YTBridge.player?.getCurrentTime) {
            pos = YTBridge.player.getCurrentTime() || 0;
        } else if (Player.audio) {
            pos = Player.audio.currentTime || 0;
        }
        return {
            track: Player.currentTrack,
            position: pos,
            wasPlaying: Boolean(Player.isPlaying),
        };
    },

    _stopLocalAudioEngines() {
        if (typeof YTBridge !== 'undefined') {
            try { YTBridge.stop(); } catch (e) {}
        }
        if (typeof Player !== 'undefined' && Player.audio) {
            try { Player.audio.pause(); } catch (e) {}
        }
    },

    async pairByCode(code) {
        if (!this._hasAuthSession()) {
            if (typeof Auth !== 'undefined') Auth.showAuthModal();
            return;
        }
        try {
            const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
            const res = await fetch(`${apiBase}/api/cast/pair/${encodeURIComponent(code)}`, this._fetchOptions());
            if (!res.ok) {
                if (typeof showToast === 'function') {
                    showToast('No TV or device found with that code', 'error');
                }
                return;
            }
            const data = await res.json();
            if (data.device) {
                if (!this.devices.some(d => d.id === data.device.id)) {
                    this.devices.unshift(data.device);
                }
                await this.connectToDevice(data.device);
            }
        } catch (e) {
            if (typeof showToast === 'function') {
                showToast('Unable to verify pairing code', 'error');
            }
        }
    },

    // =========================================================================
    // Playback Controls Delegated from Player
    // =========================================================================

    _isBrowserSdkCast() {
        return Boolean(
            this.activeTarget &&
            this.activeTarget.protocol === 'googlecast' &&
            !this.activeTarget._useServerCast
        );
    },

    async playTrack(track, startPosition = 0) {
        if (!this.activeTarget || !track) return;

        if (this._isBrowserSdkCast()) {
            await this._loadMediaOnGoogleCast(track, startPosition);
            return;
        }

        const streamUrl = this.getStreamUrl(track, this.activeTarget.protocol);
        const queue = (typeof Player !== 'undefined' && Array.isArray(Player.queue)) ? Player.queue : [];
        const queueIndex = (typeof Player !== 'undefined') ? Player.queueIndex : 0;
        const trackId = String(track.video_id || track.id || '');
        const startPos = Math.max(0, Number(startPosition) || 0);

        this._activeTrackId = trackId || null;
        this._pollGeneration += 1;
        this._stateSeq += 1;

        this.remoteState.isPlaying = true;
        this.remoteState.position = startPos;
        this.remoteState.duration = Number(track.duration || 0);
        this._serverCastStarted = false;
        this._serverCastLoading = true;
        this._lastEndedTrackId = null;
        this._saveActiveTarget(this.activeTarget, track);
        // Snap timeline bar immediately to the new track's start position
        this._syncRemoteProgressToPlayer(startPos, this.remoteState.duration);

        if (typeof Player !== 'undefined') {
            Player.isPlaying = true;
            Player.onPlayState(true);
            Player.postPlayTracking(track, null);
        }

        const lyricsFont = this._getLyricsFontPayload();
        const payload = {
            track,
            track_id: trackId,
            state_seq: this._stateSeq,
            stream_url: streamUrl,
            title: track.title || track.track_name || 'Song',
            artist: track.artist || 'Wave Music',
            album: track.movie || 'Wave',
            thumbnail: track.thumbnail || track.album_art || '',
            position: startPos,
            queue,
            queue_index: queueIndex,
            repeat_mode: (typeof Player !== 'undefined' && ['off', 'all', 'one'].includes(Player.repeatMode)) ? Player.repeatMode : 'off',
            ...lyricsFont,
        };
        const hint = this._deviceHintPayload(this.activeTarget);
        if (hint) payload.device = hint;

        try {
            let res = await this._sendTargetCommand('play_track', payload);
            if (!res && this.activeTarget && this.activeTarget._useServerCast) {
                // Retry once after brief pause in case the TV media bus was still resetting between songs
                await new Promise(r => setTimeout(r, 600));
                if (this.activeTarget && this.activeTarget._useServerCast) {
                    res = await this._sendTargetCommand('play_track', payload);
                }
            }
            if (res) {
                this._playFailCount = 0;
            } else if (this.activeTarget && this.activeTarget._useServerCast) {
                this._playFailCount = (this._playFailCount || 0) + 1;
                if (this._playFailCount <= 3 && typeof Player !== 'undefined') {
                    setTimeout(() => {
                        if (this.activeTarget && this.activeTarget._useServerCast) {
                            Player.onEnded();
                        }
                    }, 800);
                } else {
                    this.remoteState.isPlaying = false;
                    if (typeof Player !== 'undefined') {
                        Player.isPlaying = false;
                        Player.onPlayState(false);
                    }
                }
            }
        } finally {
            this._serverCastLoading = false;
        }
    },

    _getLyricsFontPayload() {
        if (typeof Lyrics === 'undefined' || !Lyrics.selectedFontId) return {};
        const font = (typeof Lyrics._findFontById === 'function')
            ? Lyrics._findFontById(Lyrics.selectedFontId)
            : null;
        return {
            lyrics_font_id: String(Lyrics.selectedFontId),
            lyrics_font_family: font ? String(font.family || '') : '',
        };
    },

    syncLyricsFont(fontId, fontFamily = '') {
        if (!this.activeTarget || this.activeTarget.protocol !== 'wave_connect') return;
        const id = String(fontId || '').trim();
        if (!id) return;
        this._sendTargetCommand('set_lyrics_font', {
            lyrics_font_id: id,
            lyrics_font_family: String(fontFamily || ''),
        }).catch(() => {});
    },

    syncQueue() {
        if (!this.activeTarget || this.activeTarget.protocol !== 'wave_connect') return;
        const queue = (typeof Player !== 'undefined' && Array.isArray(Player.queue)) ? Player.queue : [];
        const queueIndex = (typeof Player !== 'undefined') ? Player.queueIndex : 0;
        if (!queue.length) return;
        this._sendTargetCommand('sync_queue', { queue, queue_index: queueIndex }).catch(() => {});
    },

    syncRepeatMode(mode) {
        if (!this.activeTarget || this.activeTarget.protocol !== 'wave_connect') return;
        const repeatMode = (mode === 'one' || mode === 'all') ? mode : 'off';
        this._sendTargetCommand('set_repeat', { repeat_mode: repeatMode }).catch(() => {});
    },

    async togglePlay() {
        if (!this.activeTarget) return;
        if (this._isBrowserSdkCast() && this.remotePlayerController) {
            this.remotePlayerController.playOrPause();
            return;
        }
        if (this.remoteState.isPlaying) {
            await this.pause();
        } else {
            await this.resume();
        }
    },

    async pause() {
        if (!this.activeTarget) return;
        if (this._isBrowserSdkCast() && this.remotePlayerController) {
            if (!this.remotePlayer?.isPaused) this.remotePlayerController.playOrPause();
            return;
        }
        this.remoteState.isPlaying = false;
        if (typeof Player !== 'undefined') {
            Player.isPlaying = false;
            Player.onPlayState(false);
        }
        await this._sendTargetCommand('pause', {});
    },

    async resume() {
        if (!this.activeTarget) return;
        if (this._isBrowserSdkCast() && this.remotePlayerController) {
            if (this.remotePlayer?.isPaused) this.remotePlayerController.playOrPause();
            return;
        }
        this.remoteState.isPlaying = true;
        if (typeof Player !== 'undefined') {
            Player.isPlaying = true;
            Player.onPlayState(true);
        }
        await this._sendTargetCommand('resume', {});
    },

    async seekToSeconds(seconds) {
        if (!this.activeTarget) return;
        const target = Math.max(0, Number(seconds) || 0);
        if (this._isBrowserSdkCast() && this.remotePlayer && this.remotePlayerController) {
            this.remotePlayer.currentTime = target;
            this.remotePlayerController.seek();
            return;
        }
        this.remoteState.position = target;
        this._syncRemoteProgressToPlayer(target, this.remoteState.duration);
        await this._sendTargetCommand('seek', { position: target });
    },

    async setVolume(volume) {
        if (!this.activeTarget) return;
        const vol = Math.max(0, Math.min(100, Number(volume) || 0));
        this.remoteState.volume = vol;
        if (this._isBrowserSdkCast() && this.remotePlayer && this.remotePlayerController) {
            this.remotePlayer.volumeLevel = vol / 100;
            this.remotePlayerController.setVolumeLevel();
            return;
        }
        await this._sendTargetCommand('set_volume', { volume: vol });
    },

    async _postCastCommand(deviceId, protocol, command, payload) {
        if (!this._hasAuthSession()) {
            return { ok: false, data: { detail: 'Authentication required' } };
        }
        const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
        const res = await fetch(`${apiBase}/api/cast/command`, this._fetchOptions({
            method: 'POST',
            body: JSON.stringify({
                device_id: deviceId,
                protocol: protocol || 'wave_connect',
                command,
                payload,
                sender_device_id: this.deviceId,
            }),
        }));
        const data = await res.json().catch(() => ({}));
        return { ok: res.ok, data };
    },

    async _sendTargetCommand(command, payload) {
        if (!this.activeTarget) return null;
        if (this.activeTarget.protocol === 'wave_connect' && this.ws && this.ws.readyState === WebSocket.OPEN) {
            this.ws.send(JSON.stringify({
                type: 'command',
                target_device_id: this.activeTarget.id,
                command,
                payload,
            }));
            return { ok: true };
        }

        const cmdPayload = { ...(payload || {}) };
        if (!cmdPayload.device && this.activeTarget.protocol === 'googlecast') {
            const hint = this._deviceHintPayload(this.activeTarget);
            if (hint) cmdPayload.device = hint;
        }

        const { ok, data } = await this._postCastCommand(
            this.activeTarget.id,
            this.activeTarget.protocol || 'wave_connect',
            command,
            cmdPayload
        );
        if (!ok && command !== 'status' && command !== 'disconnect') {
            if (typeof showToast === 'function') {
                showToast(data.detail || 'Cast command failed', 'error');
            }
        }
        return ok ? data : null;
    },

    _syncRemoteProgressToPlayer(pos, dur) {
        if (typeof Player === 'undefined') return;
        const duration = Number(dur || Player.currentTrack?.duration || 0);
        const safePos = Math.max(0, duration > 0 ? Math.min(Number(pos) || 0, duration) : (Number(pos) || 0));
        if (duration > 0) {
            const pct = Math.min(100, Math.max(0, (safePos / duration) * 100));
            if (Player.elements.progressFill) Player.elements.progressFill.style.width = `${pct}%`;
            if (Player.elements.lyricsProgressFill) Player.elements.lyricsProgressFill.style.width = `${pct}%`;
            if (Player.elements.timeDuration) Player.elements.timeDuration.textContent = formatDuration(duration);
            if (Player.elements.lyricsTimeDuration) Player.elements.lyricsTimeDuration.textContent = formatDuration(duration);
        } else {
            if (Player.elements.progressFill) Player.elements.progressFill.style.width = '0%';
            if (Player.elements.lyricsProgressFill) Player.elements.lyricsProgressFill.style.width = '0%';
        }
        const curTimeText = safePos > 0 ? formatDuration(safePos) : '0:00';
        if (Player.elements.timeCurrent) Player.elements.timeCurrent.textContent = curTimeText;
        if (Player.elements.lyricsTimeCurrent) Player.elements.lyricsTimeCurrent.textContent = curTimeText;
        const curTid = Player.currentTrack?.video_id || Player.currentTrack?.id || '';
        if (typeof Lyrics !== 'undefined' && (!Lyrics.currentTrackId || Lyrics.currentTrackId === curTid)) {
            Lyrics.syncToTime(safePos);
        }
    },

    _startDlnaTicker() {
        this._stopDlnaTicker();
        this._dlnaTickTimer = setInterval(() => {
            if (!this.activeTarget || this.activeTarget.protocol !== 'dlna') {
                this._stopDlnaTicker();
                return;
            }
            if (this.remoteState.isPlaying) {
                this.remoteState.position += 1;
                this._syncRemoteProgressToPlayer(this.remoteState.position, this.remoteState.duration);
                if (this.remoteState.duration > 0 && this.remoteState.position >= this.remoteState.duration) {
                    if (typeof Player !== 'undefined') Player.onEnded();
                }
            }
        }, 1000);
    },

    _stopDlnaTicker() {
        if (this._dlnaTickTimer) {
            clearInterval(this._dlnaTickTimer);
            this._dlnaTickTimer = null;
        }
    },

    // =========================================================================
    // Google Cast (Server CastV2 + Web Sender SDK)
    // =========================================================================

    initGoogleCastSDK() {
        if (this.castSdkLoaded) return;
        this.castSdkLoaded = true;

        window.__onGCastApiAvailable = (isAvailable) => {
            if (!isAvailable || !window.cast || !window.chrome?.cast) {
                this.castSdkError = 'unavailable';
                return;
            }
            try {
                this.castFrameworkReady = true;
                const ctx = cast.framework.CastContext.getInstance();
                ctx.setOptions({
                    receiverApplicationId: chrome.cast.media.DEFAULT_MEDIA_RECEIVER_APP_ID,
                    autoJoinPolicy: chrome.cast.AutoJoinPolicy.ORIGIN_SCOPED,
                });
                this.castContext = ctx;
                this.remotePlayer = new cast.framework.RemotePlayer();
                this.remotePlayerController = new cast.framework.RemotePlayerController(this.remotePlayer);

                this.remotePlayerController.addEventListener(
                    cast.framework.RemotePlayerEventType.IS_CONNECTED_CHANGED,
                    () => this._onGoogleCastConnectionChanged()
                );
                this.remotePlayerController.addEventListener(
                    cast.framework.RemotePlayerEventType.IS_PAUSED_CHANGED,
                    () => this._onGoogleCastStateSync()
                );
                this.remotePlayerController.addEventListener(
                    cast.framework.RemotePlayerEventType.CURRENT_TIME_CHANGED,
                    () => this._onGoogleCastStateSync()
                );
                this.remotePlayerController.addEventListener(
                    cast.framework.RemotePlayerEventType.PLAYER_STATE_CHANGED,
                    () => this._onGoogleCastStateSync()
                );

                const btn = document.getElementById('btn-google-cast-native');
                btn?.classList.remove('hidden');
            } catch (e) {
                console.debug('Google Cast SDK setup skipped:', e);
            }
        };

        if (!document.getElementById('google-cast-sender-sdk')) {
            const script = document.createElement('script');
            script.id = 'google-cast-sender-sdk';
            script.async = true;
            script.src = 'https://www.gstatic.com/cv/js/cast/v1/cast_sender.js?loadCastFramework=1';
            script.onerror = () => {
                this.castSdkError = 'blocked';
            };
            document.head.appendChild(script);
        }
    },

    async _connectServerGoogleCast(device) {
        if (!device || this._connectingDeviceId) return;
        this._connectingDeviceId = device.id;
        this.renderDevices();

        if (typeof showToast === 'function') {
            showToast(`Connecting to ${device.name}...`, 'info');
        }

        try {
            const { ok, data } = await this._postCastCommand(device.id, 'googlecast', 'connect', {
                device: this._deviceHintPayload(device),
            });
            if (!ok) {
                if (typeof showToast === 'function') {
                    showToast(data?.detail || `Unable to connect to ${device.name}`, 'error');
                }
                return;
            }

            const snapshot = this._captureLocalPlaybackSnapshot();
            this._stopLocalAudioEngines();

            this.activeTarget = { ...device, _useServerCast: true };
            this._serverCastPollErrors = 0;
            this._serverCastExitMisses = 0;
            this.recordRecentDevice(this.activeTarget);
            this._saveActiveTarget(this.activeTarget);

            if (data?.volume != null) {
                this.remoteState.volume = Number(data.volume);
            }
            if (typeof Player !== 'undefined') {
                Player.activeEngine = 'cast';
            }
            this.updateDeviceIndicator();
            this.renderDevices();

            if (snapshot.track) {
                await this.playTrack(snapshot.track, snapshot.position);
                if (!snapshot.wasPlaying) {
                    await this.pause();
                }
            }

            this._startServerCastPoller();
            if (typeof showToast === 'function') {
                showToast(`Connected to ${device.name}`, 'success');
            }
        } catch (err) {
            if (typeof showToast === 'function') {
                showToast(`Unable to connect to ${device.name}`, 'error');
            }
        } finally {
            this._connectingDeviceId = null;
            this.renderDevices();
        }
    },

    _startServerCastPoller() {
        this._stopServerCastPoller();
        let tickCount = 0;
        let pollInFlight = false;
        this._serverCastTimer = setInterval(async () => {
            if (!this.activeTarget || !this.activeTarget._useServerCast) {
                this._stopServerCastPoller();
                return;
            }
            tickCount += 1;
            if (this.remoteState.isPlaying) {
                this.remoteState.position += 1;
                this._syncRemoteProgressToPlayer(this.remoteState.position, this.remoteState.duration);
            }
            if (tickCount % 3 !== 0 || pollInFlight || this._serverCastLoading) return;

            pollInFlight = true;
            const pollGen = this._pollGeneration;
            const expectedTrackId = this._activeTrackId;
            try {
                const st = await this._sendTargetCommand('status', {});
                if (!this.activeTarget || !this.activeTarget._useServerCast || this._serverCastLoading) return;
                // Drop stale status responses that belong to a previous track
                if (pollGen !== this._pollGeneration) return;
                if (st && st.track_id && expectedTrackId && String(st.track_id) !== String(expectedTrackId)) return;

                if (!st || !st.ok) {
                    this._serverCastPollErrors += 1;
                    if (this._serverCastPollErrors === 3) {
                        // Attempt one silent reconnect before declaring lost connection
                        const rec = await this._postCastCommand(
                            this.activeTarget.id,
                            'googlecast',
                            'connect',
                            { device: this._deviceHintPayload(this.activeTarget) }
                        ).catch(() => ({ ok: false }));
                        if (rec && rec.ok) {
                            this._serverCastPollErrors = 0;
                        }
                    } else if (this._serverCastPollErrors >= 5) {
                        const lostName = this.activeTarget.name;
                        await this.switchToLocalDevice({
                            silentRemoteStop: true,
                            reasonMessage: `Lost connection to ${lostName}`,
                        });
                    }
                    return;
                }

                this._serverCastPollErrors = 0;

                // Detect when the TV itself exited the Default Media Receiver (e.g. user pressed Home on TV remote)
                if (st.connected === false || st.receiver_active === false) {
                    this._serverCastExitMisses += 1;
                    if (this._serverCastExitMisses === 2) {
                        // Try silently re-attaching once before assuming the user exited on the TV
                        await this._postCastCommand(
                            this.activeTarget.id,
                            'googlecast',
                            'connect',
                            { device: this._deviceHintPayload(this.activeTarget) }
                        ).catch(() => {});
                        return;
                    }
                    if (this._serverCastExitMisses >= 4) {
                        const exitedName = this.activeTarget.name;
                        await this.switchToLocalDevice({
                            silentRemoteStop: true,
                            reasonMessage: `${exitedName} ended Cast session`,
                        });
                        return;
                    }
                } else {
                    this._serverCastExitMisses = 0;
                }

                const state = st.player_state;
                if (state === 'PLAYING' || state === 'BUFFERING') {
                    this._serverCastStarted = true;
                }
                this.remoteState.isPlaying = Boolean(st.is_playing);
                if (typeof st.position === 'number' && (state !== 'BUFFERING' || st.position > 0)) {
                    this.remoteState.position = st.position;
                }
                if (typeof st.duration === 'number' && st.duration > 0) {
                    this.remoteState.duration = st.duration;
                }
                if (typeof st.volume === 'number') {
                    this.remoteState.volume = st.volume;
                }

                if (typeof Player !== 'undefined') {
                    if (Player.isPlaying !== this.remoteState.isPlaying) {
                        Player.isPlaying = this.remoteState.isPlaying;
                        Player.onPlayState(this.remoteState.isPlaying);
                    }
                    this._syncRemoteProgressToPlayer(this.remoteState.position, this.remoteState.duration);
                }

                if (this._serverCastStarted && state === 'IDLE') {
                    const reason = String(st.idle_reason || '').toUpperCase();
                    if (reason !== 'CANCELLED' && reason !== 'INTERRUPTED') {
                        this._serverCastStarted = false;
                        if (typeof Player !== 'undefined') Player.onEnded();
                    }
                }
            } finally {
                pollInFlight = false;
            }
        }, 1000);
    },

    _stopServerCastPoller() {
        if (this._serverCastTimer) {
            clearInterval(this._serverCastTimer);
            this._serverCastTimer = null;
        }
    },

    async promptGoogleCast(hintDevice = null) {
        if (!this.castFrameworkReady || !this.castContext) {
            const fallbackDevice = (hintDevice && (hintDevice.can_control_server || hintDevice.host))
                ? hintDevice
                : this.devices.find(d => d.protocol === 'googlecast' && (d.can_control_server || d.host));
            if (fallbackDevice) {
                await this._connectServerGoogleCast(fallbackDevice);
                return;
            }
            if (typeof showToast === 'function') {
                let msg = 'Google Cast is not available in this browser. Open /tv on your TV to connect.';
                if (!window.isSecureContext) {
                    msg = 'Open Wave via http://localhost:8000 (not 0.0.0.0) to enable Google Cast.';
                } else if (this.castSdkError === 'blocked') {
                    msg = 'Google Cast SDK was blocked (check adblocker/extensions) or is offline. Use /tv on your TV.';
                } else if (this.castSdkError === 'unavailable') {
                    msg = 'Chrome Cast Media Router is disabled or unavailable. Try Chrome Cast menu or open /tv on your TV.';
                }
                showToast(msg, 'info');
            }
            return;
        }
        try {
            const snapshot = this._captureLocalPlaybackSnapshot();
            await this.castContext.requestSession();
            const session = this.castContext.getCurrentSession();
            if (!session) return;
            const friendlyName = session.getCastDevice()?.friendlyName || hintDevice?.name || 'Google Cast TV';
            const matched = hintDevice
                || this.devices.find(d => d.protocol === 'googlecast' && d.name === friendlyName);

            this._stopLocalAudioEngines();
            this.activeTarget = {
                id: matched?.id || `gcast:${session.getSessionId()}`,
                name: friendlyName,
                type: matched?.type || 'tv',
                protocol: 'googlecast',
                protocol_label: 'Google Cast',
                host: matched?.host || '',
                port: matched?.port || 8009,
                model: matched?.model || 'Google Cast',
                can_control_server: Boolean(matched?.can_control_server),
                _useServerCast: false,
            };
            this.recordRecentDevice(this.activeTarget);
            this._saveActiveTarget(this.activeTarget);

            if (typeof Player !== 'undefined') {
                Player.activeEngine = 'cast';
            }
            this.updateDeviceIndicator();
            this.renderDevices();

            if (snapshot.track) {
                await this._loadMediaOnGoogleCast(snapshot.track, snapshot.position);
            }
            if (typeof showToast === 'function') {
                showToast(`Casting to ${friendlyName}`, 'success');
            }
        } catch (err) {
            if (err && err !== 'cancel') {
                console.debug('Google Cast requestSession:', err);
            }
        }
    },

    async _loadMediaOnGoogleCast(track, startPosition = 0) {
        if (!this.castContext) return;
        const session = this.castContext.getCurrentSession();
        if (!session) return;

        const streamUrl = this.getStreamUrl(track, 'googlecast');
        const mediaInfo = new chrome.cast.media.MediaInfo(streamUrl, 'audio/mp4');
        mediaInfo.streamType = chrome.cast.media.StreamType.BUFFERED;
        mediaInfo.metadata = new chrome.cast.media.MusicTrackMediaMetadata();
        mediaInfo.metadata.title = track.title || track.track_name || 'Wave Track';
        mediaInfo.metadata.artist = track.artist || 'Wave Music';
        mediaInfo.metadata.albumName = track.movie || 'Wave';
        const artUrl = track.thumbnail || track.album_art;
        if (artUrl) {
            const absArt = artUrl.startsWith('http') ? artUrl : `${this.streamOrigin || window.location.origin}${artUrl}`;
            mediaInfo.metadata.images = [new chrome.cast.Image(absArt)];
        }

        const request = new chrome.cast.media.LoadRequest(mediaInfo);
        request.autoplay = true;
        request.currentTime = startPosition || 0;

        this._castMediaLoadedId = track.video_id;
        this._castHasStartedPlaying = false;

        try {
            await session.loadMedia(request);
            this._startCastPoller();
            if (typeof Player !== 'undefined') {
                Player.isPlaying = true;
                Player.onPlayState(true);
                Player.postPlayTracking(track, null);
            }
        } catch (e) {
            console.warn('Google Cast loadMedia failed:', e);
            if (typeof showToast === 'function') {
                showToast('TV could not load this stream. Check Wi-Fi or use Wave TV (/tv).', 'error');
            }
        }
    },

    _onGoogleCastConnectionChanged() {
        if (!this.remotePlayer || !this._isBrowserSdkCast()) return;
        if (!this.remotePlayer.isConnected) {
            this.switchToLocalDevice({ silentRemoteStop: true });
        }
    },

    _onGoogleCastStateSync() {
        if (!this.remotePlayer || !this._isBrowserSdkCast()) return;
        const isPaused = Boolean(this.remotePlayer.isPaused);
        const cur = Number(this.remotePlayer.currentTime || 0);
        const dur = Number(this.remotePlayer.duration || 0);
        const state = this.remotePlayer.playerState;

        if (state === 'PLAYING' || state === 'BUFFERING') {
            this._castHasStartedPlaying = true;
        }

        this.remoteState.isPlaying = !isPaused;
        this.remoteState.position = cur;
        if (dur > 0) this.remoteState.duration = dur;

        if (typeof Player !== 'undefined') {
            if (Player.isPlaying !== !isPaused) {
                Player.isPlaying = !isPaused;
                Player.onPlayState(!isPaused);
            }
            this._syncRemoteProgressToPlayer(cur, dur);
        }

        if (this._castHasStartedPlaying && state === 'IDLE') {
            let idleReason = '';
            try {
                const session = this.castContext?.getCurrentSession?.();
                const mediaSess = session?.getMediaSession?.();
                idleReason = String(mediaSess?.idleReason || '').toUpperCase();
            } catch (e) {}
            if (idleReason !== 'INTERRUPTED' && idleReason !== 'CANCELLED') {
                this._castHasStartedPlaying = false;
                if (typeof Player !== 'undefined') Player.onEnded();
            }
        }
    },

    _startCastPoller() {
        this._stopCastPoller();
        this._castPollTimer = setInterval(() => {
            this._onGoogleCastStateSync();
        }, 500);
    },

    _stopCastPoller() {
        if (this._castPollTimer) {
            clearInterval(this._castPollTimer);
            this._castPollTimer = null;
        }
    },

    // =========================================================================
    // Browser Remote Playback API (AirPlay / Wireless Display)
    // =========================================================================

    setupRemotePlaybackAPI() {
        this._remotePlaybackSupported = false;
        const audio = (typeof Player !== 'undefined' && Player.audio) ? Player.audio : null;
        if (audio && audio.remote && typeof audio.remote.prompt === 'function') {
            this._remotePlaybackSupported = true;
        }
    },

    // =========================================================================
    // Wave Connect WebSocket (Bi-directional Discovery & Control)
    // =========================================================================

    connectWebSocket() {
        if (!this._hasAuthSession()) return;
        if (this.ws && (this.ws.readyState === WebSocket.OPEN || this.ws.readyState === WebSocket.CONNECTING)) {
            return;
        }
        try {
            const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
            let wsHost = window.location.host;
            if (typeof API !== 'undefined' && API.baseUrl && API.baseUrl.startsWith('http')) {
                const u = new URL(API.baseUrl);
                wsHost = u.host;
            }
            const q = new URLSearchParams({
                device_id: this.deviceId,
                name: this.deviceName,
                device_type: this._detectLocalDeviceType(),
                role: 'both',
                room: this.room,
            });
            const ws = new WebSocket(`${proto}//${wsHost}/api/cast/ws?${q.toString()}`);
            this.ws = ws;

            ws.onopen = () => {
                this.wsConnected = true;
                this._lastWsRxAt = Date.now();
                const token = (typeof Auth !== 'undefined' && typeof Auth.getAccessToken === 'function')
                    ? Auth.getAccessToken()
                    : '';
                if (token) {
                    try { ws.send(JSON.stringify({ type: 'auth', token })); } catch (e) {}
                }
                clearInterval(this._wsPingTimer);
                this._wsPingTimer = setInterval(() => {
                    if (!this.ws || this.ws.readyState !== WebSocket.OPEN) return;
                    if (Date.now() - this._lastWsRxAt > 55000) {
                        try { this.ws.close(); } catch (e) {}
                        return;
                    }
                    try { this.ws.send(JSON.stringify({ type: 'ping' })); } catch (e) {}
                }, 20000);
            };

            ws.onmessage = (evt) => {
                this._lastWsRxAt = Date.now();
                try {
                    const msg = JSON.parse(evt.data);
                    if (msg.type === 'pong') return;
                    this._handleWSMessage(msg);
                } catch (e) {}
            };

            ws.onclose = () => {
                this.wsConnected = false;
                clearInterval(this._wsPingTimer);
                this._wsPingTimer = null;
                this.ws = null;
                clearTimeout(this.reconnectTimer);
                if (this._hasAuthSession()) {
                    this.reconnectTimer = setTimeout(() => this.connectWebSocket(), 5000);
                }
            };
        } catch (e) {
            console.debug('Wave Connect WS skipped:', e);
        }
    },

    _handleWSMessage(msg) {
        if ((msg.type === 'devices_updated' || msg.type === 'registered') && Array.isArray(msg.devices)) {
            const filtered = msg.devices.filter(d => d.id !== this.deviceId);
            const nonConnect = this.devices.filter(d => d.protocol !== 'wave_connect' && d.protocol !== 'remote_playback');
            this._mergeDiscoveredDevices([...filtered, ...nonConnect]);
            this.renderDevices();
            // Self-heal controller track/timeline immediately on reconnect if /tv moved ahead
            if (this.activeTarget && this.activeTarget.protocol === 'wave_connect') {
                const liveTarget = filtered.find(d => d.id === this.activeTarget.id);
                if (liveTarget) {
                    this._reconcileRemoteDeviceState(liveTarget, { force: true });
                }
            }
        } else if (msg.type === 'device_state' && msg.device) {
            const idx = this.devices.findIndex(d => d.id === msg.device.id);
            if (idx >= 0) this.devices[idx] = msg.device;
            if (this.activeTarget && this.activeTarget.id === msg.device.id) {
                this._reconcileRemoteDeviceState(msg.device, {
                    event: msg.event,
                    queueIndex: msg.queue_index,
                    finishedTrackId: msg.finished_track_id,
                });
            }
        } else if (msg.type === 'command') {
            // Another Wave controller handed off playback TO this browser!
            this._handleIncomingCommand(msg);
        }
    },

    _reconcileRemoteDeviceState(device, opts = {}) {
        if (!device) return;
        const event = opts.event || '';
        const isTrackChangedEvent = event === 'track_changed';
        const isTrackEndedEvent = event === 'track_ended';
        const force = Boolean(opts.force);

        const remoteTrack = device.current_track;
        const incomingTrackId = String(device.track_id || remoteTrack?.video_id || '');
        const incomingSeq = (device.state_seq !== undefined && device.state_seq !== null && Number.isFinite(Number(device.state_seq)))
            ? Number(device.state_seq)
            : null;
        const localTrackId = String(this._activeTrackId || (typeof Player !== 'undefined' ? (Player.currentTrack?.video_id || '') : ''));

        // Drop strictly older out-of-order frames (monotonic state_seq guard)
        if (!force && !isTrackChangedEvent && !isTrackEndedEvent && incomingSeq !== null && incomingSeq < this._stateSeq) {
            return;
        }
        if (incomingSeq !== null && incomingSeq > this._stateSeq) {
            this._stateSeq = incomingSeq;
        }

        // Self-healing: whenever /tv is on a different track at an equal-or-newer sequence (even if a track_changed event was missed!),
        // immediately reconcile the controller's track, queue index, UI, and lyrics so they NEVER drift 3 songs apart.
        const shouldReconcileTrack = Boolean(
            remoteTrack &&
            remoteTrack.video_id &&
            incomingTrackId &&
            incomingTrackId !== localTrackId &&
            (force || isTrackChangedEvent || incomingSeq === null || incomingSeq >= this._stateSeq)
        );

        this.remoteState.isPlaying = Boolean(device.is_playing);
        this.remoteState.position = Number(device.position || 0);
        this.remoteState.duration = Number(device.duration || remoteTrack?.duration || 0);
        this.remoteState.volume = Number(device.volume ?? 80);

        if (typeof Player !== 'undefined') {
            if (shouldReconcileTrack) {
                this._activeTrackId = incomingTrackId;
                this._pollGeneration += 1;
                Player.currentTrack = remoteTrack;
                if (typeof opts.queueIndex === 'number' && opts.queueIndex >= 0) {
                    Player.queueIndex = opts.queueIndex;
                } else if (Array.isArray(Player.queue)) {
                    const qMatch = Player.queue.findIndex(t => String(t?.video_id || t?.id || '') === incomingTrackId);
                    if (qMatch >= 0) Player.queueIndex = qMatch;
                }
                Player.updateTrackUI(remoteTrack);
                Player.updateMediaSession(remoteTrack);
                Player.renderQueue();
                this._saveActiveTarget(this.activeTarget, remoteTrack);
                const lyricsOverlayEl = document.getElementById('lyrics-overlay');
                if (
                    lyricsOverlayEl &&
                    !lyricsOverlayEl.classList.contains('hidden') &&
                    typeof Lyrics !== 'undefined' &&
                    Lyrics.currentTrackId !== remoteTrack.video_id
                ) {
                    Lyrics.loadLyrics(remoteTrack);
                }
                if (typeof Player.checkAndPrefetchRadio === 'function') {
                    Player.checkAndPrefetchRadio(remoteTrack);
                }
            }

            if (Player.isPlaying !== this.remoteState.isPlaying) {
                Player.isPlaying = this.remoteState.isPlaying;
                Player.onPlayState(this.remoteState.isPlaying);
            }
            this._syncRemoteProgressToPlayer(this.remoteState.position, this.remoteState.duration);

            if (isTrackEndedEvent) {
                const endedId = opts.finishedTrackId || Player.currentTrack?.video_id || '__ended__';
                if (this._lastEndedTrackId !== endedId) {
                    this._lastEndedTrackId = endedId;
                    Player.onEnded();
                }
            }
        }
    },

    _handleIncomingCommand(msg) {
        if (typeof Player === 'undefined') return;
        const cmd = msg.command;
        const p = msg.payload || {};
        if (cmd === 'play_track' && p.track) {
            if (this.activeTarget) {
                this.activeTarget = null;
                this._saveActiveTarget(null);
                this.updateDeviceIndicator();
            }
            if (Array.isArray(p.queue)) {
                Player.setQueue(p.queue, Number.isInteger(p.queue_index) ? p.queue_index : 0);
            }
            Player.play(p.track).then(() => {
                if (p.position > 1) {
                    setTimeout(() => Player.seekToSeconds(p.position), 400);
                }
            });
        } else if (cmd === 'pause') {
            if (Player.isPlaying) Player.togglePlay();
        } else if (cmd === 'resume') {
            if (!Player.isPlaying) Player.togglePlay();
        } else if (cmd === 'seek') {
            Player.seekToSeconds(p.position || 0);
        } else if (cmd === 'set_volume') {
            Player.setVolume(p.volume);
        }
    },
};

window.CastManager = CastManager;

document.addEventListener('DOMContentLoaded', () => {
    CastManager.init();
});
