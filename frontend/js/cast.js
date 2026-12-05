/**
 * Wave Connect & Cast Manager
 * Unified multi-device playback engine supporting:
 *   1. Google Cast / Chromecast Web Sender SDK (Default Media Receiver)
 *   2. Wave Connect WebSocket Receivers (/tv & other Wave apps/browsers)
 *   3. Smart TV UPnP/DLNA MediaRenderers (via backend SOAP proxy)
 *   4. Browser Remote Playback API (AirPlay / Wireless Display)
 */
const CastManager = {
    deviceId: null,
    deviceName: '',
    room: 'default',
    ws: null,
    wsConnected: false,
    reconnectTimer: null,

    // Active remote target: null = local playback ('This computer' / 'This device')
    // { id, name, type, protocol, protocol_label }
    activeTarget: null,
    devices: [],
    streamOrigin: '',
    lanBaseUrl: '',

    // Google Cast Web Sender SDK state
    castSdkLoaded: false,
    castFrameworkReady: false,
    castContext: null,
    remotePlayer: null,
    remotePlayerController: null,
    _castPollTimer: null,
    _castMediaLoadedId: null,
    _castHasStartedPlaying: false,

    // Remote state mirror for Wave Connect / DLNA
    remoteState: {
        isPlaying: false,
        position: 0,
        duration: 0,
        volume: 80,
    },
    _dlnaTickTimer: null,

    init() {
        this.deviceId = this._getOrCreateDeviceId();
        this.deviceName = this._detectLocalDeviceName();
        this.bindUI();
        this.fetchCastInfo();
        this.initGoogleCastSDK();
        this.connectWebSocket();
        this.setupRemotePlaybackAPI();
        this.renderDevices();
        this.updateDeviceIndicator();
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

    async fetchCastInfo() {
        try {
            const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
            const res = await fetch(`${apiBase}/api/cast/info`);
            if (!res.ok) return;
            const data = await res.json();
            this.lanBaseUrl = data.lan_base_url || '';
            this.streamOrigin = data.stream_origin || window.location.origin;
        } catch (e) {
            this.streamOrigin = window.location.origin;
        }
    },

    getStreamUrl(track) {
        if (!track || !track.video_id) return '';
        const base = this.streamOrigin || this.lanBaseUrl || window.location.origin;
        if (track.is_extracted || String(track.video_id).startsWith('ext_')) {
            return `${base}/api/extract/stream/${encodeURIComponent(track.video_id)}`;
        }
        return `${base}/api/stream/${encodeURIComponent(track.video_id)}`;
    },

    // =========================================================================
    // UI Binding & Connect Drawer
    // =========================================================================

    bindUI() {
        const btnDevice = document.getElementById('btn-device');
        const btnLyricsConnect = document.getElementById('lyrics-sheet-connect');
        const indicatorBar = document.getElementById('device-indicator-bar');
        const closeBtn = document.getElementById('btn-close-connect');
        const refreshBtn = document.getElementById('btn-refresh-devices');
        const localCard = document.getElementById('connect-local-device');
        const devicesList = document.getElementById('connect-devices-list');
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

        indicatorBar?.addEventListener('click', () => {
            this.openDrawer();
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

        devicesList?.addEventListener('click', (e) => {
            const card = e.target.closest('[data-cast-device-id]');
            if (!card) return;
            const devId = card.getAttribute('data-cast-device-id');
            const device = this.devices.find(d => d.id === devId);
            if (device) {
                this.connectToDevice(device);
            }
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
        const npDrawer = document.getElementById('now-playing-drawer');
        if (!drawer) return;
        if (npDrawer && !npDrawer.classList.contains('hidden')) {
            npDrawer.classList.add('hidden');
            this._reopenNowPlayingOnClose = true;
        }
        drawer.classList.remove('hidden');
        document.getElementById('btn-device')?.classList.add('active');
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
        if (this._reopenNowPlayingOnClose && window.innerWidth > 1024) {
            document.getElementById('now-playing-drawer')?.classList.remove('hidden');
        }
        this._reopenNowPlayingOnClose = false;
    },

    async refreshDevices(forceScan = false) {
        const statusEl = document.getElementById('connect-scan-status');
        if (statusEl) {
            statusEl.textContent = forceScan ? 'Scanning network...' : '';
        }
        try {
            const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
            const q = new URLSearchParams({
                room: this.room,
                exclude_id: this.deviceId,
                refresh: forceScan ? 'true' : 'false',
            });
            const res = await fetch(`${apiBase}/api/cast/devices?${q.toString()}`);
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
    },

    renderDevices() {
        const localCard = document.getElementById('connect-local-device');
        const localNameEl = document.getElementById('connect-local-name');
        const localSubEl = document.getElementById('connect-local-sub');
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

        if (!listEl) return;

        if (!this.devices || this.devices.length === 0) {
            listEl.innerHTML = '';
            emptyEl?.classList.remove('hidden');
            return;
        }

        emptyEl?.classList.add('hidden');
        listEl.innerHTML = this.devices.map(dev => {
            const isSelected = this.activeTarget && this.activeTarget.id === dev.id;
            const iconName = dev.type === 'tv' ? 'tv' : (dev.type === 'mobile' ? 'smartphone' : (dev.type === 'speaker' ? 'speaker' : 'monitor'));
            const safeName = this._escapeHtml(dev.name || 'Device');
            const safeProto = this._escapeHtml(dev.protocol_label || dev.protocol || 'Cast');
            const safeId = this._escapeHtml(dev.id || '');
            return `
                <button type="button"
                        class="connect-device-card ${isSelected ? 'active' : ''}"
                        data-cast-device-id="${safeId}">
                    <span class="connect-device-icon">
                        <i data-lucide="${iconName}"></i>
                    </span>
                    <span class="connect-device-meta">
                        <span class="connect-device-name">${safeName}</span>
                        <span class="connect-device-sub">${isSelected ? 'Connected · ' : ''}${safeProto}</span>
                    </span>
                </button>
            `;
        }).join('');

        if (typeof window.safeCreateIcons === 'function') {
            window.safeCreateIcons({ nodes: [listEl] });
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
    // Connecting & Switching Devices
    // =========================================================================

    async connectToDevice(device) {
        if (!device) return;

        if (device.protocol === 'googlecast') {
            if (this.castFrameworkReady && this.castContext) {
                await this.promptGoogleCast(device);
            } else if (device.can_control_server) {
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
        const snapshot = this._captureLocalPlaybackSnapshot();
        this._stopLocalAudioEngines();

        this.activeTarget = device;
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
        } else {
            // Adopt remote device's currently playing state if any
            if (device.current_track && typeof Player !== 'undefined') {
                Player.currentTrack = device.current_track;
                Player.updateTrackUI(device.current_track);
                Player.onPlayState(Boolean(device.is_playing));
            }
        }

        if (device.protocol === 'dlna') {
            this._startDlnaTicker();
        }

        if (typeof showToast === 'function') {
            showToast(`Connected to ${device.name}`, 'success');
        }
    },

    async switchToLocalDevice() {
        if (!this.activeTarget) {
            this.closeDrawer();
            return;
        }

        const prevTarget = this.activeTarget;
        const resumeTrack = (typeof Player !== 'undefined') ? Player.currentTrack : null;
        const resumePos = this.remoteState.position || 0;
        const wasPlaying = this.remoteState.isPlaying;

        // Stop remote device cleanly
        if (prevTarget.protocol === 'googlecast') {
            if (prevTarget._useServerCast) {
                this._sendTargetCommand('disconnect', {}).catch(() => {});
            } else if (this.castContext) {
                try {
                    const session = this.castContext.getCurrentSession();
                    if (session) session.endSession(true);
                } catch (e) {}
            }
        } else if (prevTarget.protocol === 'dlna' || prevTarget.protocol === 'wave_connect') {
            this._sendTargetCommand('pause', {}).catch(() => {});
        }

        this._stopDlnaTicker();
        this._stopCastPoller();
        this._stopServerCastPoller();
        this.activeTarget = null;
        this.updateDeviceIndicator();
        this.renderDevices();

        if (typeof Player !== 'undefined') {
            Player.activeEngine = 'audio';
            if (resumeTrack) {
                await Player.play(resumeTrack);
                if (resumePos > 1) {
                    setTimeout(() => Player.seekToSeconds(resumePos), 400);
                }
                if (!wasPlaying) {
                    setTimeout(() => {
                        if (!Player.audio.paused) Player.togglePlay();
                    }, 450);
                }
            }
        }

        if (typeof showToast === 'function') {
            showToast(`Switched playback to ${this.deviceName}`, 'info');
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
        try {
            const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
            const res = await fetch(`${apiBase}/api/cast/pair/${encodeURIComponent(code)}`);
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

        const streamUrl = this.getStreamUrl(track);
        const queue = (typeof Player !== 'undefined' && Array.isArray(Player.queue)) ? Player.queue : [];
        const queueIndex = (typeof Player !== 'undefined') ? Player.queueIndex : 0;

        this.remoteState.isPlaying = true;
        this.remoteState.position = startPosition || 0;
        this.remoteState.duration = track.duration || 0;
        this._serverCastStarted = false;

        if (typeof Player !== 'undefined') {
            Player.isPlaying = true;
            Player.onPlayState(true);
            Player.postPlayTracking(track, null);
        }

        await this._sendTargetCommand('play_track', {
            track,
            stream_url: streamUrl,
            title: track.title || track.track_name || 'Song',
            artist: track.artist || 'Wave Music',
            album: track.movie || 'Wave',
            thumbnail: track.thumbnail || track.album_art || '',
            position: startPosition || 0,
            queue,
            queue_index: queueIndex,
        });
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
        const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
        const res = await fetch(`${apiBase}/api/cast/command`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                device_id: deviceId,
                protocol: protocol || 'wave_connect',
                command,
                payload,
                sender_device_id: this.deviceId,
            }),
        });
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

        const { ok, data } = await this._postCastCommand(
            this.activeTarget.id,
            this.activeTarget.protocol || 'wave_connect',
            command,
            payload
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
        const duration = dur || Player.currentTrack?.duration || 0;
        if (duration > 0) {
            const pct = Math.min(100, Math.max(0, (pos / duration) * 100));
            if (Player.elements.progressFill) Player.elements.progressFill.style.width = `${pct}%`;
            if (Player.elements.lyricsProgressFill) Player.elements.lyricsProgressFill.style.width = `${pct}%`;
            if (Player.elements.timeDuration) Player.elements.timeDuration.textContent = formatDuration(duration);
            if (Player.elements.lyricsTimeDuration) Player.elements.lyricsTimeDuration.textContent = formatDuration(duration);
        }
        if (Player.elements.timeCurrent) Player.elements.timeCurrent.textContent = formatDuration(pos);
        if (Player.elements.lyricsTimeCurrent) Player.elements.lyricsTimeCurrent.textContent = formatDuration(pos);
        if (typeof Lyrics !== 'undefined') {
            Lyrics.syncToTime(pos);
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
    // Google Cast Web Sender SDK Integration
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
        if (!device) return;
        if (typeof showToast === 'function') {
            showToast(`Connecting to ${device.name}...`, 'info');
        }
        const { ok, data } = await this._postCastCommand(device.id, 'googlecast', 'connect', {});
        if (!ok) {
            if (typeof showToast === 'function') {
                showToast(data?.detail || `Unable to connect to ${device.name}`, 'error');
            }
            return;
        }

        const snapshot = this._captureLocalPlaybackSnapshot();
        this._stopLocalAudioEngines();

        this.activeTarget = { ...device, _useServerCast: true };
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
    },

    _startServerCastPoller() {
        this._stopServerCastPoller();
        let tickCount = 0;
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
            if (tickCount % 3 !== 0) return;

            const st = await this._sendTargetCommand('status', {});
            if (!st || !st.ok) return;

            const state = st.player_state;
            if (state === 'PLAYING' || state === 'BUFFERING') {
                this._serverCastStarted = true;
            }
            this.remoteState.isPlaying = Boolean(st.is_playing);
            if (typeof st.position === 'number') this.remoteState.position = st.position;
            if (typeof st.duration === 'number' && st.duration > 0) this.remoteState.duration = st.duration;

            if (typeof Player !== 'undefined') {
                if (Player.isPlaying !== this.remoteState.isPlaying) {
                    Player.isPlaying = this.remoteState.isPlaying;
                    Player.onPlayState(this.remoteState.isPlaying);
                }
                this._syncRemoteProgressToPlayer(this.remoteState.position, this.remoteState.duration);
            }

            if (this._serverCastStarted && state === 'IDLE') {
                this._serverCastStarted = false;
                if (typeof Player !== 'undefined') Player.onEnded();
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
            const fallbackDevice = (hintDevice && hintDevice.can_control_server)
                ? hintDevice
                : this.devices.find(d => d.protocol === 'googlecast' && d.can_control_server);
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

            this._stopLocalAudioEngines();
            this.activeTarget = {
                id: `gcast:${session.getSessionId()}`,
                name: friendlyName,
                type: 'tv',
                protocol: 'googlecast',
                protocol_label: 'Google Cast',
            };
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

        const streamUrl = this.getStreamUrl(track);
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
        if (!this.remotePlayer) return;
        if (!this.remotePlayer.isConnected && this.activeTarget?.protocol === 'googlecast') {
            this.switchToLocalDevice();
        }
    },

    _onGoogleCastStateSync() {
        if (!this.remotePlayer || this.activeTarget?.protocol !== 'googlecast') return;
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

        if (this._castHasStartedPlaying && state === 'IDLE' && this.remotePlayer.mediaInfo == null) {
            this._castHasStartedPlaying = false;
            if (typeof Player !== 'undefined') Player.onEnded();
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
            };

            ws.onmessage = (evt) => {
                try {
                    const msg = JSON.parse(evt.data);
                    this._handleWSMessage(msg);
                } catch (e) {}
            };

            ws.onclose = () => {
                this.wsConnected = false;
                clearTimeout(this.reconnectTimer);
                this.reconnectTimer = setTimeout(() => this.connectWebSocket(), 5000);
            };
        } catch (e) {
            console.debug('Wave Connect WS skipped:', e);
        }
    },

    _handleWSMessage(msg) {
        if (msg.type === 'devices_updated' && Array.isArray(msg.devices)) {
            const filtered = msg.devices.filter(d => d.id !== this.deviceId);
            const nonConnect = this.devices.filter(d => d.protocol !== 'wave_connect' && d.protocol !== 'remote_playback');
            this._mergeDiscoveredDevices([...filtered, ...nonConnect]);
            this.renderDevices();
        } else if (msg.type === 'device_state' && msg.device) {
            const idx = this.devices.findIndex(d => d.id === msg.device.id);
            if (idx >= 0) this.devices[idx] = msg.device;
            if (this.activeTarget && this.activeTarget.id === msg.device.id) {
                this.remoteState.isPlaying = Boolean(msg.device.is_playing);
                this.remoteState.position = Number(msg.device.position || 0);
                this.remoteState.duration = Number(msg.device.duration || 0);
                this.remoteState.volume = Number(msg.device.volume ?? 80);

                if (typeof Player !== 'undefined') {
                    if (Player.isPlaying !== this.remoteState.isPlaying) {
                        Player.isPlaying = this.remoteState.isPlaying;
                        Player.onPlayState(this.remoteState.isPlaying);
                    }
                    this._syncRemoteProgressToPlayer(this.remoteState.position, this.remoteState.duration);
                }
            }
        } else if (msg.type === 'command') {
            // Another Wave controller handed off playback TO this browser!
            this._handleIncomingCommand(msg);
        }
    },

    _handleIncomingCommand(msg) {
        if (typeof Player === 'undefined') return;
        const cmd = msg.command;
        const p = msg.payload || {};
        if (cmd === 'play_track' && p.track) {
            if (this.activeTarget) {
                this.activeTarget = null;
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
