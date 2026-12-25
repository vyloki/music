/**
 * YouTube Audio Bridge
 * Client-side embedded playback engine to bypass cloud IP data center rate-limits.
 */
console.info('Wave Player v10.0: Next/Prev track active, 10s skip removed');
const YTBridge = {
    player: null,
    isReady: false,
    active: false,
    pollTimer: null,
    pendingId: null,
    _pendingStartSeconds: 0,
    _autoplayTimer: null,

    init() {
        if (window.YT && window.YT.Player) {
            this.createPlayer();
            return;
        }
        if (!document.getElementById('yt-iframe-api-script')) {
            const tag = document.createElement('script');
            tag.id = 'yt-iframe-api-script';
            tag.src = 'https://www.youtube.com/iframe_api';
            document.head.appendChild(tag);
        }
        const prevReady = window.onYouTubeIframeAPIReady;
        window.onYouTubeIframeAPIReady = () => {
            if (typeof prevReady === 'function') {
                try { prevReady(); } catch (e) {}
            }
            this.createPlayer();
        };
    },

    isActuallyPlaying() {
        if (!this.isReady || !this.player || typeof this.player.getPlayerState !== 'function') {
            return false;
        }
        try {
            const st = this.player.getPlayerState();
            return st === 1 || st === 3; // 1: PLAYING, 3: BUFFERING
        } catch (e) {
            return false;
        }
    },

    _clearAutoplayCheck() {
        if (this._autoplayTimer) {
            clearTimeout(this._autoplayTimer);
            this._autoplayTimer = null;
        }
    },

    _scheduleAutoplayCheck() {
        this._clearAutoplayCheck();
        const delayMs = Player._isMobile ? 700 : 1200;
        this._autoplayTimer = setTimeout(() => {
            this._autoplayTimer = null;
            if (!this.active || Player.activeEngine !== 'yt') return;
            if (this.isReady && !this.isActuallyPlaying()) {
                // Browser autoplay policy blocked unmuted async playback: truthfully show Play button so 1 click starts it
                Player.setLoadingState(false);
                Player.isPlaying = false;
                Player.onPlayState(false);
            }
        }, delayMs);
    },

    createPlayer() {
        if (this.player) return;
        let host = document.getElementById('yt-bridge-host');
        if (!host) {
            host = document.createElement('div');
            host.id = 'yt-bridge-host';
            host.style.cssText = 'position:fixed;bottom:-9999px;left:-9999px;width:1px;height:1px;opacity:0;pointer-events:none;z-index:-999;';
            document.body.appendChild(host);
        }
        const inner = document.createElement('div');
        inner.id = 'yt-bridge-iframe-target';
        host.appendChild(inner);

        try {
            this.player = new YT.Player('yt-bridge-iframe-target', {
                height: '1',
                width: '1',
                playerVars: {
                    autoplay: 1,
                    controls: 0,
                    disablekb: 1,
                    fs: 0,
                    playsinline: 1,
                    rel: 0,
                    modestbranding: 1,
                    origin: (typeof window !== 'undefined' && window.location && window.location.origin) ? window.location.origin : undefined,
                },
                events: {
                    onReady: () => {
                        this.isReady = true;
                        if (this.pendingId && this.active && Player.activeEngine === 'yt') {
                            const id = this.pendingId;
                            const startSec = this._pendingStartSeconds || 0;
                            this.pendingId = null;
                            this._pendingStartSeconds = 0;
                            this.play(id, startSec);
                        }
                    },
                    onStateChange: (e) => {
                        this.handleState(e.data);
                    },
                    onError: (e) => {
                        console.warn('YTBridge playback code:', e.data);
                        this._clearAutoplayCheck();
                        if (this.active && Player.activeEngine === 'yt') {
                            Player.setLoadingState(false);
                            Player.isPlaying = false;
                            Player.onPlayState(false);
                        }
                    }
                }
            });
        } catch (e) {
            console.warn('YTBridge creation error:', e);
        }
    },

    play(videoId, startSeconds = 0) {
        this.active = true;
        this._clearAutoplayCheck();
        const startSec = Math.max(0, Number(startSeconds) || 0);
        if (!this.isReady || !this.player || !this.player.loadVideoById) {
            this.pendingId = videoId;
            this._pendingStartSeconds = startSec;
            return;
        }
        try {
            this.pendingId = null;
            this._pendingStartSeconds = 0;
            if (startSec > 0.25) {
                this.player.loadVideoById(videoId, startSec);
            } else {
                this.player.loadVideoById(videoId);
            }
            this.player.playVideo();
            if (this.player.setVolume) {
                this.player.setVolume(Player.volume);
            }
            this.startPolling();
            this._scheduleAutoplayCheck();
        } catch (e) {
            console.warn('YTBridge play error:', e);
            Player.setLoadingState(false);
            Player.isPlaying = false;
            Player.onPlayState(false);
        }
    },

    pause() {
        this._clearAutoplayCheck();
        if (this.player && this.player.pauseVideo) {
            try { this.player.pauseVideo(); } catch (e) {}
        }
        this.stopPolling();
    },

    resume() {
        this._clearAutoplayCheck();
        if (!this.isReady || !this.player) {
            if (Player.currentTrack?.video_id) {
                this.play(Player.currentTrack.video_id);
            }
            return;
        }
        try {
            if (this.pendingId) {
                const id = this.pendingId;
                this.pendingId = null;
                this.play(id);
                return;
            }
            const st = typeof this.player.getPlayerState === 'function' ? this.player.getPlayerState() : -1;
            if (st === -1 && Player.currentTrack?.video_id) {
                this.player.loadVideoById(Player.currentTrack.video_id);
            }
            if (this.player.playVideo) {
                this.player.playVideo();
                this.startPolling();
                this._scheduleAutoplayCheck();
            }
        } catch (e) {}
    },

    seekTo(seconds) {
        if (this.player && this.player.seekTo) {
            try { this.player.seekTo(seconds, true); } catch (e) {}
        }
    },

    setVolume(vol) {
        if (this.player && this.player.setVolume) {
            try { this.player.setVolume(vol); } catch (e) {}
        }
    },

    stop() {
        this.active = false;
        this.pendingId = null;
        this._pendingStartSeconds = 0;
        this._clearAutoplayCheck();
        this.stopPolling();
        if (this.player && this.player.stopVideo) {
            try { this.player.stopVideo(); } catch (e) {}
        }
    },

    startPolling() {
        this.stopPolling();
        this.pollTimer = setInterval(() => {
            if (!this.active || !this.player) return;
            try {
                const cur = this.player.getCurrentTime ? this.player.getCurrentTime() : 0;
                const dur = this.player.getDuration ? this.player.getDuration() : (Player.currentTrack?.duration || 0);
                if (dur > 0) {
                    Player.onYTTimeUpdate(cur, dur);
                }
            } catch (e) {}
        }, 250);
    },

    stopPolling() {
        if (this.pollTimer) {
            clearInterval(this.pollTimer);
            this.pollTimer = null;
        }
    },

    handleState(state) {
        if (!this.active || Player.activeEngine !== 'yt') return;
        // -1: UNSTARTED, 1: PLAYING, 2: PAUSED, 0: ENDED, 3: BUFFERING, 5: CUED
        if (state === 1) {
            this._clearAutoplayCheck();
            Player.setLoadingState(false);
            Player.isPlaying = true;
            Player.onPlayState(true);
            this.startPolling();
            if (typeof PairManager !== 'undefined' && PairManager.isReceiver()) {
                PairManager.onReceiverAudioPlaybackEvent();
            }
        } else if (state === 3 || state === -1) {
            this._clearAutoplayCheck();
            Player.setLoadingState(true);
            Player.isPlaying = true;
            Player.onPlayState(true);
        } else if (state === 2) {
            this._clearAutoplayCheck();
            Player.setLoadingState(false);
            Player.isPlaying = false;
            Player.onPlayState(false);
        } else if (state === 5 && this.active && this.player && this.player.playVideo) {
            Player.setLoadingState(true);
            try { this.player.playVideo(); } catch (e) {}
            this._scheduleAutoplayCheck();
        } else if (state === 0) {
            this._clearAutoplayCheck();
            this.stopPolling();
            Player.setLoadingState(false);
            Player.onEnded();
        }
    }
};

const Player = {
    audio: null,
    _standbyAudio: null,
    _siugVocalAudio: null,
    _siugJobToken: 0,
    _siugPollTimer: null,
    _siugState: null,
    _siugAppliedPhase: null,
    _siugPrewarmedIds: new Set(),
    _prewarmedStreamIds: new Set(),
    _prebufferedTrackId: null,
    _nextShuffledIndex: -1,
    _proxyDegradedUntil: 0,
    _proxyFailureCount: 0,
    _supportsOpusWebm: false,
    _supportsAlac: false,
    currentTrack: null,
    queue: [],
    queueIndex: -1,
    _playHistory: [],
    _forwardHistory: [],
    _lastLangTrackId: null,
    _lastTrackedPlayId: null,
    _lastTrackedPlayTime: 0,
    isPlaying: false,
    isLoading: false,
    repeatMode: 'off', // off, all, one
    shuffleEnabled: false,
    volume: 80,
    elements: {},
    playedSessionIds: new Set(),
    playedSessionTitles: new Set(),
    isAutoFetchingRadio: false,
    _radioLanguageLock: '',
    _radioRequestSeq: 0,
    activeEngine: 'audio', // 'audio', 'yt', 'cast', or 'musickit'
    audioCtx: null,
    wakeLock: null,
    _bgAudioInitialized: false,
    _ytBridgeInitialized: false,
    _streamWatchdogTimer: null,
    _streamRetryTrackId: null,
    _isMobile: false,
    _isUnloading: false,
    _isRestoring: false,
    _persistenceLifecycleBound: false,
    _pausedPreloadTrackId: null,

    _configureAudioElement(el, id) {
        el.id = id;
        el.crossOrigin = 'anonymous'; // Required for Web Audio DSP & Analyser
        el.setAttribute('playsinline', 'true');
        el.setAttribute('webkit-playsinline', 'true');
        el.setAttribute('x-webkit-airplay', 'allow');
        el.preload = 'auto';
        el.style.cssText = 'position:fixed;bottom:-9999px;left:-9999px;width:1px;height:1px;opacity:0.01;pointer-events:none;';
        el.volume = this.volume / 100;
    },

    init() {
        // Detect mobile early for performance decisions
        this._isMobile = /Android|webOS|iPhone|iPad|iPod|BlackBerry|IEMobile|Opera Mini|Mobile|mobile/i.test(navigator.userAgent) ||
                         (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1) ||
                         window.matchMedia('(pointer: coarse)').matches;

        let existingAudio = document.getElementById('wave-native-audio');
        if (!existingAudio) {
            this.audio = document.createElement('audio');
            this._configureAudioElement(this.audio, 'wave-native-audio');
            document.body.appendChild(this.audio);
        } else {
            this.audio = existingAudio;
            this._configureAudioElement(this.audio, 'wave-native-audio');
        }

        // Secondary deck for zero-gap gapless playback transitions
        let existingStandby = document.getElementById('wave-standby-audio');
        if (!existingStandby) {
            this._standbyAudio = document.createElement('audio');
            this._configureAudioElement(this._standbyAudio, 'wave-standby-audio');
            document.body.appendChild(this._standbyAudio);
        } else {
            this._standbyAudio = existingStandby;
            this._configureAudioElement(this._standbyAudio, 'wave-standby-audio');
        }

        // Dedicated vocal-guide stem deck for Studio AI Siug Mode
        let existingSiugVocal = document.getElementById('wave-siug-vocal-audio');
        if (!existingSiugVocal) {
            this._siugVocalAudio = document.createElement('audio');
            this._configureAudioElement(this._siugVocalAudio, 'wave-siug-vocal-audio');
            this._siugVocalAudio.volume = 0;
            document.body.appendChild(this._siugVocalAudio);
        } else {
            this._siugVocalAudio = existingSiugVocal;
            this._configureAudioElement(this._siugVocalAudio, 'wave-siug-vocal-audio');
            this._siugVocalAudio.volume = 0;
        }

        // Detect device codec capabilities once (Opus/WebM vs iOS/Safari AAC/ALAC)
        const ua = navigator.userAgent || '';
        const isAppleWebKit = /iPad|iPhone|iPod/.test(ua) || (/Safari/i.test(ua) && !/Chrome|Chromium|Edg|Android/i.test(ua));
        const canOpus = Boolean(this.audio.canPlayType && this.audio.canPlayType('audio/webm; codecs="opus"'));
        this._supportsOpusWebm = canOpus && !isAppleWebKit;
        this._supportsAlac = isAppleWebKit;

        // Pre-warm YTBridge lazily after initial page render so fallback player is ready before needed
        setTimeout(() => this.ensureYTBridge(), 600);

        this.cacheElements();
        this.bindEvents();
        this.bindAudioEvents();
        this.setupMediaSession();

        // Unlock audio playback on first valid user activation (click / keydown in bubble phase)
        // Bubble phase ensures direct song clicks run Player.play() first without silentWav interference
        const unlockAudio = () => {
            if (this._unlocked) return;

            const activeEvent = typeof window !== 'undefined' ? window.event : null;
            const target = activeEvent?.target;
            const isDirectPlayTrigger = Boolean(
                target &&
                typeof target.closest === 'function' &&
                target.closest(
                    '.track-card, .track-row, .playlist-result-card, .extract-history-item, ' +
                    '.queue-item, .album-card, .playlist-track-row, ' +
                    '#btn-play, #btn-lyrics-play, #btn-siug-play, #btn-mood-play-all, ' +
                    '#btn-foryou-play-all, #btn-play-playlist, #btn-shuffle-playlist, #btn-play-artist-all, .btn-primary-sm'
                )
            );

            try {
                // Pre-warm YouTube IFrame API on first user gesture so fallback can start immediately
                this.ensureYTBridge();
                if (typeof AudioDSP !== 'undefined' && AudioDSP.ctx && AudioDSP.ctx.state === 'suspended') {
                    AudioDSP.ctx.resume().catch(() => {});
                }
                if (
                    !this._hasNativePlayer() &&
                    !isDirectPlayTrigger &&
                    this.audio &&
                    !this.audio.getAttribute('src') &&
                    !this._currentLoadingId &&
                    !this.currentTrack
                ) {
                    // Use a silent 1-sample WAV data URI to prime WebKit / iOS audio session synchronously
                    const silentWav = 'data:audio/wav;base64,UklGRigAAABXQVZFZm10IBIAAAABAAEARKwAAIhYAQACABAAAABkYXRhAgAAAAEA';
                    this.audio.src = silentWav;
                    const p = this.audio.play();
                    if (p !== undefined) {
                        p.then(() => {
                            this._unlocked = true;
                            if (this.audio && this.audio.src === silentWav) {
                                this.audio.pause();
                                this.audio.removeAttribute('src');
                            }
                            window.removeEventListener('click', unlockAudio, false);
                            window.removeEventListener('touchend', unlockAudio, false);
                            window.removeEventListener('keydown', unlockAudio, false);
                        }).catch((err) => {
                            if (this.audio && this.audio.src === silentWav) {
                                try { this.audio.pause(); } catch (e) {}
                                this.audio.removeAttribute('src');
                            }
                            if (err && err.name !== 'NotAllowedError') {
                                this._unlocked = true;
                                window.removeEventListener('click', unlockAudio, false);
                                window.removeEventListener('touchend', unlockAudio, false);
                                window.removeEventListener('keydown', unlockAudio, false);
                            }
                        });
                        return;
                    }
                }
            } catch (e) {
                console.debug('Audio unlock suppressed:', e);
            }

            if (isDirectPlayTrigger || this._currentLoadingId || this.currentTrack) {
                this._unlocked = true;
                window.removeEventListener('click', unlockAudio, false);
                window.removeEventListener('touchend', unlockAudio, false);
                window.removeEventListener('keydown', unlockAudio, false);
            }
        };
        window.addEventListener('click', unlockAudio, { capture: false, passive: true });
        window.addEventListener('touchend', unlockAudio, { capture: false, passive: true });
        window.addEventListener('keydown', unlockAudio, { capture: false, passive: true });

        // Background audio recovery + Wake Lock
        // When user switches back to the app, resume audio if it was playing
        document.addEventListener('visibilitychange', async () => {
            if (document.visibilityState === 'visible') {
                // Resume audio if it was supposed to be playing but iOS paused it
                if (this.isPlaying && this.activeEngine === 'audio' && this.audio.paused && this.audio.src) {
                    try {
                        await this.audio.play();
                    } catch (e) {
                        console.debug('Background audio resume failed:', e);
                    }
                }
                // Re-acquire wake lock
                if (this.isPlaying && 'wakeLock' in navigator) {
                    this.requestWakeLock();
                }
            }
        });

        const savedVolume = localStorage.getItem('wave_volume');
        if (savedVolume !== null) {
            this.volume = parseInt(savedVolume);
            this.audio.volume = this.volume / 100;
            if (this._standbyAudio) this._standbyAudio.volume = this.volume / 100;
            if (this.elements.volumeSlider) {
                this.elements.volumeSlider.value = this.volume;
            }
        }

        this._bindNativePlayerEvents();
        this._bindPersistenceLifecycle();
        this.restorePlaybackState();

        if (typeof lucide !== 'undefined') {
            lucide.createIcons();
        }
    },

    _getPlaybackStateScope() {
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
    },

    _getPlaybackStateStorageKey(scope = this._getPlaybackStateScope()) {
        return scope === 'guest' ? 'wave_playback_state_guest' : `wave_playback_state_${scope}`;
    },

    _sanitizeTrackForStorage(track) {
        if (!track || track.isLocal) return null;
        const tid = track.video_id || track.id;
        if (!tid) return null;
        return {
            video_id: String(tid),
            id: String(track.id || tid),
            title: track.title || track.track_name || '',
            track_name: track.track_name || track.title || '',
            artist: track.artist || '',
            thumbnail: track.thumbnail || track.album_art || '',
            album_art: track.album_art || track.thumbnail || '',
            duration: Number(track.duration) || 0,
            movie: track.movie || '',
            album: track.album || '',
            language: track.language || '',
            subtitle: track.subtitle || '',
            channel: track.channel || '',
            uploader: track.uploader || '',
            source: track.source || '',
            track_type: track.track_type || '',
            is_extracted: Boolean(track.is_extracted),
            is_art_track: Boolean(track.is_art_track),
            isAutoPlaySuggested: Boolean(track.isAutoPlaySuggested),
            vibe_reason: track.vibe_reason || '',
        };
    },

    _readPlaybackState() {
        try {
            if (typeof localStorage === 'undefined') return null;
            const raw = localStorage.getItem(this._getPlaybackStateStorageKey());
            if (!raw) return null;
            const parsed = JSON.parse(raw);
            if (!parsed || typeof parsed !== 'object') return null;
            return parsed;
        } catch (e) {
            return null;
        }
    },

    savePlaybackState(playingOverride = undefined, options = {}) {
        if ((this._isUnloading && !options.force) || (this._isRestoring && !options.force)) return;
        try {
            if (typeof localStorage === 'undefined') return;
            if (!this.currentTrack || this.currentTrack.isLocal) return;
            const cleanTrack = this._sanitizeTrackForStorage(this.currentTrack);
            if (!cleanTrack) return;

            const cleanQueue = (Array.isArray(this.queue) ? this.queue : [])
                .slice(0, 60)
                .map(t => this._sanitizeTrackForStorage(t))
                .filter(Boolean);
            let queueIndex = typeof this.queueIndex === 'number' ? this.queueIndex : -1;
            if (cleanQueue.length === 0) {
                cleanQueue.push(cleanTrack);
                queueIndex = 0;
            } else if (queueIndex < 0 || queueIndex >= cleanQueue.length || cleanQueue[queueIndex].video_id !== cleanTrack.video_id) {
                const idx = cleanQueue.findIndex(t => t.video_id === cleanTrack.video_id);
                queueIndex = idx !== -1 ? idx : 0;
            }

            const wasPlaying = playingOverride !== undefined
                ? Boolean(playingOverride)
                : Boolean(this.isPlaying || (this._currentLoadingId && this._currentLoadingId === cleanTrack.video_id));
            const lyricsOverlay = typeof document !== 'undefined' ? document.getElementById('lyrics-overlay') : null;
            const lyricsOpen = Boolean(lyricsOverlay && !lyricsOverlay.classList.contains('hidden'));

            const payload = {
                version: 1,
                currentTrack: cleanTrack,
                queue: cleanQueue,
                queueIndex,
                wasPlaying,
                lyricsOpen,
                shuffleEnabled: Boolean(this.shuffleEnabled),
                repeatMode: this.repeatMode || 'off',
                radioLanguageLock: this._radioLanguageLock || '',
                updatedAt: Date.now(),
            };
            localStorage.setItem(this._getPlaybackStateStorageKey(), JSON.stringify(payload));
        } catch (e) {}
    },

    _bindPersistenceLifecycle() {
        if (this._persistenceLifecycleBound) return;
        if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') return;
        this._persistenceLifecycleBound = true;

        const onUnloadStart = () => {
            if (this.currentTrack && !this.currentTrack.isLocal) {
                this.savePlaybackState(undefined, { force: true });
            }
            this._isUnloading = true;
        };
        window.addEventListener('beforeunload', onUnloadStart);
        window.addEventListener('pagehide', onUnloadStart);
        window.addEventListener('pageshow', () => {
            this._isUnloading = false;
        });
    },

    async loadTrackFromStart(track) {
        if (!track) return;
        const trackId = track.id || track.video_id;
        if (!trackId) return;
        track.video_id = track.video_id || trackId;
        track.id = trackId;
        const cleanArt = this._getProfessionalArtUrl(track);
        track.thumbnail = cleanArt;
        track.album_art = cleanArt;

        this._clearStreamWatchdog();
        this._currentLoadingId = null;
        this._pausedPreloadTrackId = trackId;
        this.currentTrack = track;

        if (typeof AudioDSP !== 'undefined' && typeof AudioDSP.resetTrackAnalysis === 'function') {
            AudioDSP.resetTrackAnalysis();
        }
        this.updateTrackUI(track);
        this.updateMediaSession(track);
        this.updateSiugStatusUI();
        this.setLoadingState(false);
        this.isPlaying = false;
        this.onPlayState(false);

        const lyricsOverlay = typeof document !== 'undefined' ? document.getElementById('lyrics-overlay') : null;
        if (lyricsOverlay && !lyricsOverlay.classList.contains('hidden') && typeof Lyrics !== 'undefined' && Lyrics.currentTrackId !== trackId) {
            Lyrics.loadLyrics(track);
        }

        if (!track.isLocal) {
            this.prewarmStreams([track]);
            this.fetchLanguageVersions(track);
            this.checkAndPrefetchRadio(track);
        }

        if (trackId.startsWith('am_')) {
            this.activeEngine = 'musickit';
            this.updateQualityBadge(track);
            return;
        }

        this.activeEngine = 'audio';
        const streamSrc = this.buildStreamUrlSync(track) || await this.buildStreamUrl(track);
        if (this.currentTrack?.video_id !== trackId || this.isPlaying || this._currentLoadingId) {
            return;
        }
        this.updateQualityBadge(track);
        if (!streamSrc || !this.audio) return;

        if (!track.isLocal && !trackId.startsWith('ext_') && !/^(sub_|jf_|plex_)/.test(trackId) && this._isProxyDegraded()) {
            return;
        }

        try { this.audio.pause(); } catch (e) {}
        this.audio.src = streamSrc;
        try { this.audio.currentTime = 0; } catch (e) {}
        if (!this._isMobile && typeof this.audio.load === 'function') {
            try { this.audio.load(); } catch (e) {}
        }
    },

    restorePlaybackState(options = {}) {
        if (this.currentTrack) return false;
        if (typeof PairManager !== 'undefined' && typeof PairManager.isReceiver === 'function' && PairManager.isReceiver()) {
            return false;
        }
        if (typeof CastManager !== 'undefined' && typeof CastManager.isCasting === 'function' && CastManager.isCasting()) {
            return false;
        }
        const authOverlay = typeof document !== 'undefined' ? document.getElementById('auth-overlay') : null;
        if (authOverlay && !authOverlay.classList.contains('hidden')) {
            return false;
        }

        const saved = this._readPlaybackState();
        if (!saved || !saved.currentTrack) return false;

        const track = { ...saved.currentTrack };
        const trackId = track.video_id || track.id;
        if (!trackId || track.isLocal) return false;
        track.video_id = String(trackId);
        track.id = String(track.id || trackId);

        this.shuffleEnabled = Boolean(saved.shuffleEnabled);
        this.elements.shuffleBtn?.classList.toggle('active', this.shuffleEnabled);
        if (['off', 'all', 'one'].includes(saved.repeatMode)) {
            this.repeatMode = saved.repeatMode;
            this.updateRepeatUI();
        }

        let restoredQueue = Array.isArray(saved.queue)
            ? saved.queue.filter(t => t && (t.video_id || t.id) && !t.isLocal).map(t => ({
                ...t,
                video_id: String(t.video_id || t.id),
                id: String(t.id || t.video_id),
            }))
            : [];
        let restoredIndex = typeof saved.queueIndex === 'number' ? saved.queueIndex : -1;
        if (restoredQueue.length === 0) {
            restoredQueue = [track];
            restoredIndex = 0;
        } else {
            const matchIdx = restoredQueue.findIndex(t => t.video_id === track.video_id);
            if (matchIdx === -1) {
                restoredQueue.unshift(track);
                restoredIndex = 0;
            } else if (restoredIndex < 0 || restoredIndex >= restoredQueue.length || restoredQueue[restoredIndex].video_id !== track.video_id) {
                restoredIndex = matchIdx;
            }
        }
        this.queue = restoredQueue;
        this.queueIndex = restoredIndex;
        this._nextShuffledIndex = -1;
        this._radioLanguageLock = typeof saved.radioLanguageLock === 'string' ? saved.radioLanguageLock : '';
        this.renderQueue();

        if (saved.lyricsOpen && typeof document !== 'undefined') {
            const overlay = document.getElementById('lyrics-overlay');
            if (overlay) {
                overlay.classList.remove('hidden');
                if (typeof Lyrics !== 'undefined') {
                    Lyrics.init();
                    Lyrics.applySelectedFont();
                }
                if (typeof safeCreateIcons === 'function') {
                    safeCreateIcons({ nodes: [overlay] });
                } else if (typeof lucide !== 'undefined') {
                    lucide.createIcons();
                }
            }
        }

        if (!track.isLocal) {
            const upcomingToWarm = [track];
            if (restoredIndex >= 0 && restoredQueue.length > restoredIndex + 1) {
                upcomingToWarm.push(...restoredQueue.slice(restoredIndex + 1, restoredIndex + 3));
            }
            this.prewarmStreams(upcomingToWarm);
        }

        const shouldAutoplay = options.autoPlayAllowed !== false && Boolean(saved.wasPlaying);
        this._isRestoring = true;
        try {
            if (shouldAutoplay) {
                this.play(track, { fromRestore: true });
            } else {
                this.loadTrackFromStart(track);
            }
        } finally {
            this._isRestoring = false;
        }
        return true;
    },

    resetSessionState() {
        this._clearStreamWatchdog();
        this._streamRetryTrackId = null;
        this._currentLoadingId = null;
        this._pausedPreloadTrackId = null;
        this._teardownSiugStems(false);

        if (this.activeEngine === 'native' && this._hasNativePlayer()) {
            window.WaveNativePlayer.stop();
        }
        if (this.activeEngine === 'yt') {
            YTBridge.stop();
        } else if (this.activeEngine === 'musickit' && typeof MusicKitEngine !== 'undefined') {
            MusicKitEngine.stop();
        }
        this.activeEngine = 'audio';

        if (this.audio) {
            try {
                this.audio.pause();
                this.audio.removeAttribute('src');
            } catch (e) {}
        }
        if (this._standbyAudio) {
            try {
                this._standbyAudio.pause();
                this._standbyAudio.removeAttribute('src');
            } catch (e) {}
        }

        this.currentTrack = null;
        this.queue = [];
        this.queueIndex = -1;
        this._playHistory = [];
        this._forwardHistory = [];
        this._prebufferedTrackId = null;
        this._radioLanguageLock = '';
        this._radioRequestSeq = (this._radioRequestSeq || 0) + 1;
        this.isAutoFetchingRadio = false;
        if (this.playedSessionIds) this.playedSessionIds.clear();
        if (this.playedSessionTitles) this.playedSessionTitles.clear();
        this.isPlaying = false;
        this.setLoadingState(false);
        this.onPlayState(false);

        if (this.elements.trackName) this.elements.trackName.textContent = 'Select a song to play';
        if (this.elements.artist) {
            this.elements.artist.textContent = 'Wave Music';
            this.elements.artist.classList.remove('hidden');
        }
        if (this.elements.artImg) this.elements.artImg.removeAttribute('src');
        if (this.elements.artContainer) this.elements.artContainer.classList.remove('has-art');
        if (this.elements.progressFill) this.elements.progressFill.style.width = '0%';
        if (this.elements.lyricsProgressFill) this.elements.lyricsProgressFill.style.width = '0%';
        if (this.elements.timeCurrent) this.elements.timeCurrent.textContent = '0:00';
        if (this.elements.timeDuration) this.elements.timeDuration.textContent = '0:00';
        if (this.elements.lyricsTimeCurrent) this.elements.lyricsTimeCurrent.textContent = '0:00';
        if (this.elements.lyricsTimeDuration) this.elements.lyricsTimeDuration.textContent = '0:00';
        this.renderLangSwitcher([], '', null);
        this.renderQueue();

        if (typeof document !== 'undefined') {
            document.getElementById('lyrics-overlay')?.classList.add('hidden');
            document.title = 'Wave — Music';
        }
    },

    // Lazy-init YTBridge only when actually needed (saves CPU + memory on mobile)
    ensureYTBridge() {
        if (!this._ytBridgeInitialized) {
            this._ytBridgeInitialized = true;
            YTBridge.init();
        }
    },

    async requestWakeLock() {
        if ('wakeLock' in navigator && this.isPlaying) {
            try {
                if (this.wakeLock) return;
                this.wakeLock = await navigator.wakeLock.request('screen');
                this.wakeLock.addEventListener('release', () => {
                    this.wakeLock = null;
                });
            } catch (err) {
                console.debug('WakeLock request:', err);
            }
        }
    },

    releaseWakeLock() {
        if (this.wakeLock) {
            this.wakeLock.release().catch(() => {});
            this.wakeLock = null;
        }
    },

    cacheElements() {
        this.elements = {
            playBtn: document.getElementById('btn-play'),
            prevBtn: document.getElementById('btn-prev'),
            nextBtn: document.getElementById('btn-next'),
            shuffleBtn: document.getElementById('btn-shuffle'),
            repeatBtn: document.getElementById('btn-repeat'),
            likeBtn: document.getElementById('btn-like'),
            lyricsBtn: document.getElementById('btn-lyrics'),
            siugBtn: document.getElementById('btn-siug'),
            siugModeBtn: document.getElementById('btn-siug-mode'),
            siugControlBar: document.getElementById('siug-control-bar'),
            siugPlayBtn: document.getElementById('btn-siug-play'),
            siugVocalGuide: document.getElementById('siug-vocal-guide'),
            siugVocalGuideVal: document.getElementById('siug-vocal-guide-val'),
            siugDeepBtn: document.getElementById('btn-siug-deep'),
            siugSyncMinus: document.getElementById('btn-siug-sync-minus'),
            siugSyncPlus: document.getElementById('btn-siug-sync-plus'),
            siugExitBtn: document.getElementById('btn-siug-exit'),
            siugStatusLabel: document.getElementById('siug-status-label'),
            siugSheetBtn: document.getElementById('lyrics-sheet-siug'),
            siugSheetText: document.getElementById('lyrics-sheet-siug-text'),
            volumeBtn: document.getElementById('btn-volume'),
            volumeSlider: document.getElementById('volume-slider'),
            progressContainer: document.getElementById('progress-container'),
            progressFill: document.getElementById('progress-fill'),
            progressThumb: document.getElementById('progress-thumb'),
            timeCurrent: document.getElementById('time-current'),
            timeDuration: document.getElementById('time-duration'),
            trackName: document.getElementById('player-track-name'),
            artist: document.getElementById('player-artist'),
            artImg: document.getElementById('player-art-img'),
            artContainer: document.getElementById('player-art'),
            trackInfo: document.getElementById('player-track-info'),
            barsIndicator: document.getElementById('player-bars-indicator'),
            qualityBadge: document.getElementById('player-quality-badge'),
            downloadBtn: document.getElementById('btn-download'),

            // Mobile-Exclusive Lyrics Controls
            lyricsPlayBtn: document.getElementById('btn-lyrics-play'),
            lyricsPrevBtn: document.getElementById('btn-lyrics-prev'),
            lyricsNextBtn: document.getElementById('btn-lyrics-next'),
            lyricsRepeatBtn: document.getElementById('btn-lyrics-repeat'),
            lyricsLikeBtn: document.getElementById('btn-lyrics-like'),
            lyricsMoreBtn: document.getElementById('btn-lyrics-more'),
            lyricsMoreSheet: document.getElementById('lyrics-more-sheet'),
            lyricsMoreBackdrop: document.getElementById('lyrics-more-backdrop'),
            lyricsMoreClose: document.getElementById('btn-lyrics-more-close'),
            lyricsProgressContainer: document.getElementById('lyrics-progress-container'),
            lyricsProgressFill: document.getElementById('lyrics-progress-fill'),
            lyricsTimeCurrent: document.getElementById('lyrics-time-current'),
            lyricsTimeDuration: document.getElementById('lyrics-time-duration'),
            lyricsArtImg: document.getElementById('lyrics-art-img'),
            lyricsArtFrame: document.getElementById('lyrics-art-frame'),
        };
    },

    bindEvents() {
        this.elements.playBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.togglePlay();
        });
        this.elements.prevBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.previous();
        });
        this.elements.nextBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.next();
        });
        this.elements.shuffleBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.toggleShuffle();
        });
        this.elements.repeatBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.toggleRepeat();
        });
        this.elements.likeBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.toggleLike();
        });
        this.elements.downloadBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            if (this.currentTrack) {
                downloadSong(
                    this.currentTrack.video_id,
                    this.currentTrack.track_name || this.currentTrack.title,
                    this.currentTrack.artist
                );
            }
        });

        // Artwork error fallbacks: recover via YouTube thumbnail & official 600x600 artwork before showing placeholder
        if (this.elements.artImg) {
            this.elements.artImg.referrerPolicy = 'no-referrer';
            this.elements.artImg.onerror = () => {
                this._handleArtworkError(this.elements.artImg, this.elements.artContainer);
            };
        }
        if (this.elements.lyricsArtImg) {
            this.elements.lyricsArtImg.referrerPolicy = 'no-referrer';
            this.elements.lyricsArtImg.onerror = () => {
                this._handleArtworkError(this.elements.lyricsArtImg, this.elements.lyricsArtFrame);
            };
        }
        const drawerArtEl = typeof document !== 'undefined' ? document.getElementById('drawer-art-img') : null;
        if (drawerArtEl) {
            drawerArtEl.referrerPolicy = 'no-referrer';
            drawerArtEl.onerror = () => {
                const dPlaceholder = document.getElementById('drawer-art-placeholder');
                this._handleArtworkError(drawerArtEl, null, this.currentTrack, () => {
                    drawerArtEl.classList.add('hidden');
                    dPlaceholder?.classList.remove('hidden');
                });
            };
        }

        // Mobile Lyrics Controls Event Bindings
        this.elements.lyricsPlayBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.togglePlay();
        });
        this.elements.lyricsPrevBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.previous();
        });
        this.elements.lyricsNextBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.next();
        });
        this.elements.lyricsRepeatBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.toggleRepeat();
        });
        this.elements.lyricsLikeBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.toggleLike();
        });
        this.elements.lyricsMoreBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.toggleLyricsMoreSheet(true);
        });
        this.elements.lyricsMoreBackdrop?.addEventListener('click', () => {
            this.toggleLyricsMoreSheet(false);
        });
        this.elements.lyricsMoreClose?.addEventListener('click', () => {
            this.toggleLyricsMoreSheet(false);
        });
        this.elements.lyricsProgressContainer?.addEventListener('click', (e) => {
            const rect = this.elements.lyricsProgressContainer.getBoundingClientRect();
            const percent = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
            this.seekTo(percent);
        });

        // More Sheet Items Actions
        document.getElementById('lyrics-sheet-download')?.addEventListener('click', () => {
            if (this.currentTrack) {
                downloadSong(
                    this.currentTrack.video_id,
                    this.currentTrack.track_name || this.currentTrack.title,
                    this.currentTrack.artist
                );
            }
            this.toggleLyricsMoreSheet(false);
        });
        document.getElementById('lyrics-sheet-queue')?.addEventListener('click', () => {
            this.toggleLyricsMoreSheet(false);
            document.getElementById('lyrics-overlay')?.classList.add('hidden');
            this.savePlaybackState();
            navigateTo('queue');
        });
        document.getElementById('lyrics-sheet-add-playlist')?.addEventListener('click', () => {
            if (this.currentTrack && typeof Library !== 'undefined') {
                this.toggleLyricsMoreSheet(false);
                Library.openAddToPlaylistModal(this.currentTrack.video_id, this.currentTrack);
            }
        });
        document.getElementById('lyrics-sheet-add-queue')?.addEventListener('click', () => {
            if (this.currentTrack) {
                this.addToQueue(this.currentTrack);
                showToast(`Added "${this.currentTrack.track_name || this.currentTrack.title}" to queue`);
                this.toggleLyricsMoreSheet(false);
            }
        });
        document.getElementById('lyrics-sheet-shuffle')?.addEventListener('click', () => {
            this.toggleShuffle();
            this.updateMoreSheetToggles();
        });
        document.getElementById('lyrics-sheet-repeat')?.addEventListener('click', () => {
            this.toggleRepeat();
            this.updateMoreSheetToggles();
        });
        document.getElementById('lyrics-sheet-artist')?.addEventListener('click', () => {
            if (this.currentTrack?.artist && typeof openArtistPage === 'function') {
                this.toggleLyricsMoreSheet(false);
                document.getElementById('lyrics-overlay')?.classList.add('hidden');
                this.savePlaybackState();
                openArtistPage(this.currentTrack.artist);
            }
        });

        // Clicking on the currently playing track info opens the lyrics & now-playing view (never navigates to artist)
        this.elements.trackInfo?.addEventListener('click', (e) => {
            if (!e.target.closest('#btn-like') && !e.target.closest('#btn-download')) {
                this.toggleLyrics();
            }
        });

        // Lyrics button
        this.elements.lyricsBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.toggleLyrics();
        });

        // Siug (Sing-Along / Karaoke) entry points & controls
        this.elements.siugBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            const overlay = document.getElementById('lyrics-overlay');
            const isOverlayOpen = overlay && !overlay.classList.contains('hidden');
            if (!isOverlayOpen) {
                this.toggleLyrics();
                this.setSiugMode(true);
            } else {
                this.toggleSiugMode();
            }
        });

        this.elements.siugModeBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.toggleSiugMode();
        });

        this.elements.siugSheetBtn?.addEventListener('click', () => {
            this.toggleSiugMode();
            this.toggleLyricsMoreSheet(false);
        });

        this.elements.siugExitBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.setSiugMode(false);
        });

        this.elements.siugPlayBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.togglePlay();
        });

        this.elements.siugVocalGuide?.addEventListener('input', (e) => {
            const pct = Math.max(0, Math.min(45, parseInt(e.target.value, 10) || 0));
            if (this.elements.siugVocalGuideVal) {
                this.elements.siugVocalGuideVal.textContent = `${pct}%`;
            }
            if (typeof AudioDSP !== 'undefined') {
                AudioDSP.setSiugVocalGuide(pct / 100);
            }
            this._syncSiugVocalVolume();
        });

        this.elements.siugDeepBtn?.addEventListener('click', (e) => {
            e.stopPropagation();
            if (typeof AudioDSP !== 'undefined') {
                AudioDSP.setSiugDeepIsolation(!AudioDSP.siug.deepIsolation);
            }
            this._syncSiugVocalVolume();
        });

        this.elements.siugSyncMinus?.addEventListener('click', (e) => {
            e.stopPropagation();
            if (typeof Lyrics !== 'undefined') Lyrics.adjustOffset(-0.2);
        });

        this.elements.siugSyncPlus?.addEventListener('click', (e) => {
            e.stopPropagation();
            if (typeof Lyrics !== 'undefined') Lyrics.adjustOffset(0.2);
        });

        if (typeof AudioDSP !== 'undefined' && typeof AudioDSP.onSiugStatusChange === 'function') {
            AudioDSP.onSiugStatusChange(() => this.updateSiugStatusUI());
        }

        document.getElementById('btn-lyrics-close')?.addEventListener('click', () => {
            if (this.siugEnabled) {
                this.setSiugMode(false);
            }
            if (typeof Lyrics !== 'undefined' && typeof Lyrics.closeFontDropdown === 'function') {
                Lyrics.closeFontDropdown();
            }
            document.getElementById('lyrics-overlay')?.classList.add('hidden');
            this.toggleLyricsMoreSheet(false);
            this.savePlaybackState();
        });

        // Volume
        this.elements.volumeSlider?.addEventListener('input', (e) => {
            this.setVolume(parseInt(e.target.value));
        });
        this.elements.volumeBtn?.addEventListener('click', () => this.toggleMute());

        // Progress bar seeking
        this.elements.progressContainer?.addEventListener('click', (e) => {
            const rect = this.elements.progressContainer.getBoundingClientRect();
            const percent = (e.clientX - rect.left) / rect.width;
            this.seekTo(percent);
        });

        // Clear queue
        document.getElementById('btn-clear-queue')?.addEventListener('click', () => {
            this.clearQueue();
        });

        // Queue button in player
        document.getElementById('btn-queue')?.addEventListener('click', () => {
            navigateTo('queue');
        });
    },

    toggleLyricsMoreSheet(show) {
        const sheet = document.getElementById('lyrics-more-sheet');
        if (!sheet) return;
        if (show) {
            sheet.classList.remove('hidden');
            this.updateMoreSheetToggles();
            if (typeof lucide !== 'undefined') {
                lucide.createIcons({ nodes: [sheet] });
            }
        } else {
            sheet.classList.add('hidden');
        }
    },

    updateMoreSheetToggles() {
        const shuffleText = document.getElementById('lyrics-sheet-shuffle-text');
        const repeatText = document.getElementById('lyrics-sheet-repeat-text');
        const queueText = document.getElementById('lyrics-sheet-queue-text');
        if (shuffleText) {
            shuffleText.textContent = `Shuffle: ${this.shuffleEnabled ? 'On' : 'Off'}`;
        }
        if (repeatText) {
            const repeatLabels = { off: 'Off', all: 'All', one: 'One' };
            repeatText.textContent = `Repeat: ${repeatLabels[this.repeatMode] || 'Off'}`;
        }
        if (queueText) {
            const count = this.queue.length;
            queueText.textContent = count > 0 ? `View Queue (${count} song${count > 1 ? 's' : ''})` : 'View Queue / Up Next';
        }
        if (this.elements.siugSheetText) {
            this.elements.siugSheetText.textContent = `Siug Mode: ${this.siugEnabled ? 'On' : 'Off'}`;
        }
    },

    toggleSiugMode() {
        this.setSiugMode(!this.siugEnabled);
    },

    setSiugMode(enabled) {
        const next = Boolean(enabled);
        this.siugEnabled = next;

        const overlay = document.getElementById('lyrics-overlay');
        if (overlay) {
            overlay.classList.toggle('siug-active', next);
        }
        this.elements.siugControlBar?.classList.toggle('hidden', !next);
        this.elements.siugBtn?.classList.toggle('active', next);
        if (this.elements.siugModeBtn) {
            this.elements.siugModeBtn.classList.toggle('active', next);
            this.elements.siugModeBtn.setAttribute('aria-pressed', String(next));
            this.elements.siugModeBtn.textContent = next ? 'Siug On' : 'Siug';
        }

        if (typeof Lyrics !== 'undefined') {
            Lyrics.siugMode = next;
            if (next) {
                setTimeout(() => Lyrics.scrollToActiveLine(), 120);
            } else {
                document.getElementById('siug-countdown')?.classList.add('hidden');
            }
        }
        if (next && typeof API !== 'undefined' && typeof API.trackEvent === 'function') {
            API.trackEvent('siug_toggle', this.currentTrack?.video_id || 'on');
        }

        if (typeof AudioDSP !== 'undefined' && typeof AudioDSP.setSiugMode === 'function') {
            AudioDSP.setSiugMode(next, this.audio, this._standbyAudio);
        }

        if (next) {
            this.requestWakeLock();
            // Prime & attach vocal guide deck synchronously inside user gesture so iOS/Safari allows async stem playback
            if (this._siugVocalAudio) {
                if (typeof AudioDSP !== 'undefined' && typeof AudioDSP.attachVocalGuideDeck === 'function') {
                    AudioDSP.attachVocalGuideDeck(this._siugVocalAudio);
                }
                if (!this._siugVocalAudio.getAttribute('src')) {
                    try {
                        const silentWav = 'data:audio/wav;base64,UklGRigAAABXQVZFZm10IBIAAAABAAEARKwAAIhYAQACABAAAABkYXRhAgAAAAEA';
                        this._siugVocalAudio.src = silentWav;
                        const vp = this._siugVocalAudio.play();
                        if (vp !== undefined) {
                            vp.then(() => {
                                if (this._siugVocalAudio && this._siugVocalAudio.src === silentWav) {
                                    this._siugVocalAudio.pause();
                                    this._siugVocalAudio.removeAttribute('src');
                                }
                            }).catch(() => {
                                if (this._siugVocalAudio && this._siugVocalAudio.src === silentWav) {
                                    this._siugVocalAudio.removeAttribute('src');
                                }
                            });
                        }
                    } catch (e) {}
                }
            }
            if (this.currentTrack) {
                this.startSiugPreparation(this.currentTrack);
            }
        } else {
            this._teardownSiugStems(true);
            if (!this.isPlaying) {
                this.releaseWakeLock();
            }
        }

        if (this.elements.siugPlayBtn) {
            this.elements.siugPlayBtn.innerHTML = `<i data-lucide="${this.isPlaying ? 'pause' : 'play'}"></i>`;
            safeCreateIcons({ nodes: [this.elements.siugPlayBtn] });
        }

        this.updateSiugStatusUI();
        this.updateMoreSheetToggles();
        if (typeof safeCreateIcons === 'function' && this.elements.siugControlBar) {
            safeCreateIcons({ nodes: [this.elements.siugControlBar] });
        }
    },

    _hasNativePlayer() {
        return typeof window !== 'undefined' && Boolean(window.WaveNativePlayer);
    },

    _shouldUseNativePlayer(track) {
        if (!this._hasNativePlayer() || !track) return false;
        if (track.isLocal) return false;
        const id = String(track.video_id || track.id || '');
        if (!id || id.startsWith('am_')) return false;
        if (this.siugEnabled) return false;
        if (typeof CastManager !== 'undefined' && CastManager.isCasting()) return false;
        return true;
    },

    _bindNativePlayerEvents() {
        if (typeof window === 'undefined' || window.__waveNativeEventsBound) return;
        window.__waveNativeEventsBound = true;
        this._nativeState = { currentTime: 0, duration: 0 };

        window.__waveNativeOnEvent = (ev) => {
            if (!ev || !ev.type) return;
            const track = this.currentTrack;
            const trackId = track?.video_id || track?.id || '';
            if (ev.videoId && trackId && ev.videoId !== trackId) return;

            switch (ev.type) {
                case 'loadstart':
                    if (this.activeEngine === 'native') {
                        this.setLoadingState(true);
                    }
                    break;
                case 'waiting':
                    if (this.activeEngine === 'native' && this.isPlaying) {
                        this.setLoadingState(true);
                    }
                    break;
                case 'durationchange':
                    if (this.activeEngine === 'native' && Number.isFinite(ev.duration) && ev.duration > 0) {
                        this._nativeState.duration = ev.duration;
                        this.onLoaded();
                    }
                    break;
                case 'canplay':
                    if (this.activeEngine === 'native') {
                        this._clearStreamWatchdog();
                        if (Number.isFinite(ev.duration) && ev.duration > 0) {
                            this._nativeState.duration = ev.duration;
                            this.onLoaded();
                        }
                    }
                    break;
                case 'playing':
                    if (this.activeEngine !== 'native') return;
                    this._clearStreamWatchdog();
                    if (Number.isFinite(ev.currentTime)) this._nativeState.currentTime = ev.currentTime;
                    if (Number.isFinite(ev.duration) && ev.duration > 0) this._nativeState.duration = ev.duration;
                    this.setLoadingState(false);
                    this.isPlaying = true;
                    this.onPlayState(true);
                    if (this._nativePendingPostTrackId && track && this._nativePendingPostTrackId === trackId) {
                        const prevId = this._nativePendingPrevId;
                        this._nativePendingPostTrackId = null;
                        this._nativePendingPrevId = null;
                        this.postPlayTracking(track, prevId);
                        this.checkAndPrefetchRadio(track);
                        this.prebufferNextTrack();
                    }
                    this._currentLoadingId = null;
                    break;
                case 'pause':
                    if (this.activeEngine === 'native' && !this._currentLoadingId) {
                        this.setLoadingState(false);
                        this.isPlaying = false;
                        this.onPlayState(false);
                    }
                    break;
                case 'timeupdate':
                    if (this.activeEngine !== 'native') return;
                    if (Number.isFinite(ev.currentTime)) this._nativeState.currentTime = ev.currentTime;
                    if (Number.isFinite(ev.duration) && ev.duration > 0) this._nativeState.duration = ev.duration;
                    this.onTimeUpdate();
                    break;
                case 'ended':
                    if (this.activeEngine === 'native') {
                        this.setLoadingState(false);
                        this.onEnded();
                    }
                    break;
                case 'error':
                    if (this.activeEngine === 'native' && track) {
                        this._clearStreamWatchdog();
                        this._currentLoadingId = null;
                        const prevId = this._nativePendingPrevId || null;
                        this._nativePendingPostTrackId = null;
                        this._nativePendingPrevId = null;
                        console.warn('Native iOS player error, falling back to YTBridge:', ev.message);
                        this.playViaYTBridge(track, prevId);
                    }
                    break;
            }
        };
    },

    getEffectiveTime() {
        if (this.activeEngine === 'native') {
            return this._nativeState?.currentTime || 0;
        }
        if (this.activeEngine === 'cast' && typeof CastManager !== 'undefined') {
            return CastManager.remoteState.position || 0;
        }
        if (this.activeEngine === 'musickit' && typeof MusicKitEngine !== 'undefined') {
            return MusicKitEngine.getCurrentTime();
        }
        if (this.activeEngine === 'yt' && YTBridge.player?.getCurrentTime) {
            return YTBridge.player.getCurrentTime();
        }
        return (this.audio?.currentTime || 0) + (this._siugState?.stemOffset || 0);
    },

    getEffectiveDuration() {
        if (this.activeEngine === 'native') {
            return this._nativeState?.duration || this.currentTrack?.duration || 0;
        }
        if (this.activeEngine === 'cast' && typeof CastManager !== 'undefined') {
            return CastManager.remoteState.duration || this.currentTrack?.duration || 0;
        }
        if (this.activeEngine === 'musickit' && typeof MusicKitEngine !== 'undefined') {
            return MusicKitEngine.getDuration() || this.currentTrack?.duration || 0;
        }
        if (this.activeEngine === 'yt' && YTBridge.player?.getDuration) {
            return YTBridge.player.getDuration() || this.currentTrack?.duration || 0;
        }
        if (this._siugState && (this._siugState.mode === 'ai_preview' || this._siugState.mode === 'ai_full')) {
            return this.currentTrack?.duration || this._siugState.trackDuration || this.audio?.duration || 0;
        }
        return this.audio?.duration || this.currentTrack?.duration || 0;
    },

    _syncSiugVocalVolume() {
        if (!this._siugVocalAudio) return;
        const guide = (typeof AudioDSP !== 'undefined') ? (AudioDSP.siug?.vocalGuide || 0) : 0;
        const isDeep = (typeof AudioDSP !== 'undefined') ? Boolean(AudioDSP.siug?.deepIsolation) : true;
        // Scale 0..0.45 vocal guide cleanly; in Balanced mode preserve subtle 5% backing presence unless guide > 0
        const guideGain = guide > 0 ? Math.min(1.0, (guide / 0.45) * 0.72) : (isDeep ? 0.0 : 0.05);
        const masterGain = Math.max(0, Math.min(1, (this.volume / 100) * guideGain));
        this._siugVocalAudio.muted = masterGain <= 0.001;
        this._siugVocalAudio.volume = masterGain;
        if (typeof AudioDSP !== 'undefined' && typeof AudioDSP.setVocalGuideDeckGain === 'function') {
            AudioDSP.setVocalGuideDeckGain(guideGain);
        }
    },

    _syncSiugVocalPlayback(forceSeek = false) {
        if (!this._siugVocalAudio || !this._siugState) return;
        if (this._siugState.mode !== 'ai_preview' && this._siugState.mode !== 'ai_full') return;
        if (!this._siugVocalAudio.getAttribute('src')) return;

        this._syncSiugVocalVolume();
        if (!this.audio || this.audio.paused) {
            if (!this._siugVocalAudio.paused) {
                try { this._siugVocalAudio.pause(); } catch (e) {}
            }
            return;
        }

        const targetT = this.audio.currentTime || 0;
        if (forceSeek || Math.abs((this._siugVocalAudio.currentTime || 0) - targetT) > 0.06) {
            try { this._siugVocalAudio.currentTime = targetT; } catch (e) {}
        }
        if (this._siugVocalAudio.paused) {
            this._siugVocalAudio.play().catch(() => {});
        }
    },

    _clearSiugPolling() {
        if (this._siugPollTimer) {
            clearInterval(this._siugPollTimer);
            this._siugPollTimer = null;
        }
    },

    _teardownSiugStems(restoreOriginal = true) {
        this._clearSiugPolling();
        this._siugJobToken += 1;
        this._siugAppliedPhase = null;
        const prevState = this._siugState;
        this._siugState = null;

        if (this._siugVocalAudio) {
            try {
                this._siugVocalAudio.pause();
                this._siugVocalAudio.removeAttribute('src');
            } catch (e) {}
        }
        if (typeof AudioDSP !== 'undefined' && typeof AudioDSP.setSiugStemBypass === 'function') {
            AudioDSP.setSiugStemBypass(false);
        }

        if (restoreOriginal && prevState && (prevState.mode === 'ai_preview' || prevState.mode === 'ai_full')) {
            const curGlobal = (this.audio?.currentTime || 0) + (prevState.stemOffset || 0);
            const wasPlaying = this.isPlaying || (this.audio && !this.audio.paused);
            if (prevState.originalEngine === 'musickit' && this.currentTrack && typeof MusicKitEngine !== 'undefined') {
                try { this.audio.pause(); this.audio.removeAttribute('src'); } catch (e) {}
                this.activeEngine = 'musickit';
                MusicKitEngine.play(this.currentTrack).then(() => {
                    if (curGlobal > 0) MusicKitEngine.seekTo(curGlobal);
                    if (!wasPlaying) MusicKitEngine.pause();
                }).catch(() => {});
            } else if (prevState.originalSrc && this.audio) {
                this.activeEngine = 'audio';
                this._swapDeckStream(prevState.originalSrc, curGlobal, wasPlaying);
            }
        }
    },

    _swapDeckStream(url, targetDeckTime, shouldPlay) {
        if (!this.audio || !url) return;
        const trackId = this.currentTrack?.video_id || this.currentTrack?.id;
        try { this.audio.pause(); } catch (e) {}
        this.audio.src = url;

        const onReady = () => {
            if (this.currentTrack && (this.currentTrack.video_id || this.currentTrack.id) !== trackId) return;
            if (targetDeckTime > 0 && isFinite(targetDeckTime)) {
                try {
                    const maxSeek = isFinite(this.audio.duration) ? Math.max(0, this.audio.duration - 0.2) : targetDeckTime;
                    this.audio.currentTime = Math.min(targetDeckTime, maxSeek);
                } catch (e) {}
            }
            if (shouldPlay) {
                if (typeof AudioDSP !== 'undefined' && AudioDSP.ctx && AudioDSP.ctx.state === 'suspended') {
                    AudioDSP.ctx.resume().catch(() => {});
                }
                this.audio.play().then(() => {
                    this.isPlaying = true;
                    this.onPlayState(true);
                    this._syncSiugVocalPlayback(true);
                }).catch(() => {
                    this.isPlaying = false;
                    this.onPlayState(false);
                });
            }
        };

        this.audio.addEventListener('loadedmetadata', onReady, { once: true });
        this.audio.load();
    },

    _activateSiugStems(instUrl, vocalsUrl, offsetSec, phaseName, trackDuration) {
        if (!this.siugEnabled || !this.currentTrack || !instUrl || !vocalsUrl) return;
        const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
        const fullInst = instUrl.startsWith('http') ? instUrl : `${apiBase}${instUrl}`;
        const fullVocals = vocalsUrl.startsWith('http') ? vocalsUrl : `${apiBase}${vocalsUrl}`;

        const curGlobal = this.getEffectiveTime();
        const wasPlaying = this.isPlaying || (this.audio && !this.audio.paused);
        const trackId = this.currentTrack.video_id || this.currentTrack.id;

        if (this.activeEngine === 'yt') {
            YTBridge.stop();
        } else if (this.activeEngine === 'musickit' && typeof MusicKitEngine !== 'undefined') {
            MusicKitEngine.stop();
        }
        this.activeEngine = 'audio';

        if (!this._siugState) {
            this._siugState = {
                trackId,
                mode: phaseName === 'preview' ? 'ai_preview' : 'ai_full',
                phase: phaseName,
                progress: phaseName === 'ready' ? 100 : 40,
                previewStart: offsetSec,
                previewEnd: offsetSec + 36,
                stemOffset: offsetSec,
                instUrl: fullInst,
                vocalsUrl: fullVocals,
                originalSrc: this.buildStreamUrlSync(this.currentTrack),
                originalEngine: this.activeEngine,
                trackDuration: trackDuration || this.currentTrack.duration || 0,
            };
        } else {
            this._siugState.mode = phaseName === 'preview' ? 'ai_preview' : 'ai_full';
            this._siugState.phase = phaseName;
            this._siugState.stemOffset = offsetSec;
            this._siugState.instUrl = fullInst;
            this._siugState.vocalsUrl = fullVocals;
            if (trackDuration) this._siugState.trackDuration = trackDuration;
        }

        if (typeof AudioDSP !== 'undefined' && typeof AudioDSP.setSiugStemBypass === 'function') {
            AudioDSP.setSiugStemBypass(true);
            AudioDSP.attachDeck(this.audio, true);
        }

        const deckTime = Math.max(0, curGlobal - offsetSec);
        if (this._siugVocalAudio) {
            if (typeof AudioDSP !== 'undefined' && typeof AudioDSP.attachVocalGuideDeck === 'function') {
                AudioDSP.attachVocalGuideDeck(this._siugVocalAudio);
            }
            try { this._siugVocalAudio.pause(); } catch (e) {}
            this._siugVocalAudio.src = fullVocals;
            this._syncSiugVocalVolume();
            this._siugVocalAudio.addEventListener('loadedmetadata', () => {
                if (!this._siugState) return;
                try { this._siugVocalAudio.currentTime = deckTime; } catch (e) {}
                this._syncSiugVocalPlayback(true);
            }, { once: true });
            this._siugVocalAudio.load();
        }

        this._swapDeckStream(fullInst, deckTime, wasPlaying);
        this._siugAppliedPhase = phaseName;
        this.updateSiugStatusUI();
    },

    async startSiugPreparation(track) {
        if (!this.siugEnabled || !track) return;
        const trackId = track.video_id || track.id;
        if (!trackId) return;
        if (this.activeEngine === 'cast') {
            this.updateSiugStatusUI();
            return;
        }

        this._clearSiugPolling();
        const myToken = ++this._siugJobToken;
        this._siugAppliedPhase = null;

        const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
        const origSrc = this.buildStreamUrlSync(track);
        const origEngine = this.activeEngine;
        const curSec = Math.max(0, this.getEffectiveTime() || 0);

        this._siugState = {
            trackId,
            resolvedTrackId: trackId,
            mode: 'dsp',
            phase: 'preparing',
            progress: 5,
            previewStart: 0,
            previewEnd: 0,
            stemOffset: 0,
            instUrl: null,
            vocalsUrl: null,
            originalSrc: origSrc,
            originalEngine: origEngine,
            trackDuration: track.duration || 0,
        };
        this.updateSiugStatusUI();

        let lastProgressVal = 0;
        let lastProgressAt = Date.now();
        let pollErrors = 0;

        const applyStatusPayload = (data) => {
            if (!data || this._siugJobToken !== myToken || !this.siugEnabled) return;
            if ((this.currentTrack?.video_id || this.currentTrack?.id) !== trackId) return;

            const nextPhase = data.phase || data.status || 'idle';
            const nextProg = Number(data.progress || 0);
            if (nextProg !== lastProgressVal || (nextPhase !== 'queued' && nextPhase !== 'preparing')) {
                lastProgressVal = nextProg;
                lastProgressAt = Date.now();
            }

            this._siugState.resolvedTrackId = data.track_id || this._siugState.resolvedTrackId;
            this._siugState.phase = nextPhase;
            this._siugState.progress = nextProg;
            this._siugState.error = data.error || null;
            this._siugState.previewStart = Number(data.preview_start || 0);
            this._siugState.previewEnd = Number(data.preview_end || 0);
            if (data.duration) this._siugState.trackDuration = Number(data.duration);

            if (data.phase === 'ready' && data.inst_url && data.vocals_url && this._siugAppliedPhase !== 'ready') {
                this._clearSiugPolling();
                this._activateSiugStems(data.inst_url, data.vocals_url, 0, 'ready', data.duration);
                this._prewarmNextSiugTrack();
                return;
            }

            if (data.phase === 'preview' && data.preview_inst_url && data.preview_vocals_url && this._siugAppliedPhase !== 'preview' && this._siugAppliedPhase !== 'ready') {
                const nowT = this.getEffectiveTime();
                if (nowT >= data.preview_start - 0.5 && nowT < data.preview_end - 3.0) {
                    this._activateSiugStems(data.preview_inst_url, data.preview_vocals_url, data.preview_start, 'preview', data.duration);
                }
            }

            const stalledMs = Date.now() - lastProgressAt;
            if (nextPhase === 'error' || (nextPhase === 'queued' && stalledMs > 20000) || (nextProg <= 5 && stalledMs > 45000)) {
                this._clearSiugPolling();
                if (nextPhase !== 'error') {
                    this._siugState.phase = 'error';
                    this._siugState.error = 'Server separation stalled';
                }
            }
            this.updateSiugStatusUI();
        };

        try {
            let initialData = null;
            if (track.isLocal) {
                let fileBlob = track._localRef?.file || null;
                if (!fileBlob && track.objectUrl) {
                    const r = await fetch(track.objectUrl);
                    fileBlob = await r.blob();
                }
                if (!fileBlob) return;
                const fd = new FormData();
                fd.append('file', fileBlob, track.title ? `${track.title}.audio` : 'local.audio');
                fd.append('start_sec', String(curSec));
                const headers = {};
                const tok = (typeof Auth !== 'undefined')
                    ? (typeof Auth.getAccessToken === 'function' ? Auth.getAccessToken() : Auth.token)
                    : null;
                if (tok) {
                    headers['Authorization'] = `Bearer ${tok}`;
                }
                const resp = await fetch(`${apiBase}/api/siug/separate-upload`, { method: 'POST', body: fd, headers });
                if (resp.ok) {
                    initialData = await resp.json();
                } else {
                    throw new Error(`HTTP ${resp.status}`);
                }
            } else {
                const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : null;
                const resp = await API.post(`/api/siug/prepare/${encodeURIComponent(trackId)}`, {
                    title: (meta?.title) || track.track_name || track.title || '',
                    artist: (meta?.artist) || track.artist || '',
                    start_sec: curSec,
                });
                initialData = resp;
            }

            if (this._siugJobToken !== myToken) return;
            if (initialData) {
                applyStatusPayload(initialData);
                if (this._siugState.phase === 'ready' || this._siugState.phase === 'error') return;
            }

            const pollId = this._siugState.resolvedTrackId || trackId;
            this._siugPollTimer = setInterval(async () => {
                if (this._siugJobToken !== myToken || !this.siugEnabled) {
                    this._clearSiugPolling();
                    return;
                }
                try {
                    const st = await API.get(`/api/siug/status/${encodeURIComponent(pollId)}`);
                    pollErrors = 0;
                    applyStatusPayload(st);
                } catch (e) {
                    pollErrors += 1;
                    if (pollErrors >= 6) {
                        this._clearSiugPolling();
                        if (this._siugState) {
                            this._siugState.phase = 'error';
                            this._siugState.error = 'Lost connection to separation service';
                            this.updateSiugStatusUI();
                        }
                    }
                }
            }, 900);
        } catch (err) {
            console.debug('Siug AI preparation fallback to instant DSP:', err);
            if (this._siugJobToken === myToken && this._siugState) {
                this._siugState.phase = 'error';
                this._siugState.error = err?.message || 'Preparation failed';
                this.updateSiugStatusUI();
            }
        }
    },

    _prewarmNextSiugTrack() {
        if (!this.siugEnabled || this.queue.length === 0) return;
        const nextIdx = this.queueIndex + 1 < this.queue.length
            ? this.queueIndex + 1
            : (this.repeatMode === 'all' ? 0 : -1);
        if (nextIdx < 0) return;
        const nextTrack = this.queue[nextIdx];
        const nextId = nextTrack?.video_id || nextTrack?.id;
        if (!nextId || nextTrack.isLocal || this._siugPrewarmedIds.has(nextId)) return;
        this._siugPrewarmedIds.add(nextId);
        const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(nextTrack) : null;
        API.post(`/api/siug/prepare/${encodeURIComponent(nextId)}`, {
            title: (meta?.title) || nextTrack.track_name || nextTrack.title || '',
            artist: (meta?.artist) || nextTrack.artist || '',
            start_sec: 0,
        }).catch(() => {});
    },

    updateSiugStatusUI() {
        const statusEl = this.elements.siugStatusLabel;
        const guideSlider = this.elements.siugVocalGuide;
        const guideVal = this.elements.siugVocalGuideVal;
        const deepBtn = this.elements.siugDeepBtn;

        if (typeof AudioDSP !== 'undefined') {
            const pct = Math.round((AudioDSP.siug?.vocalGuide || 0) * 100);
            if (guideSlider && Number(guideSlider.value) !== pct) {
                guideSlider.value = String(pct);
            }
            if (guideVal) {
                guideVal.textContent = `${pct}%`;
            }
            if (deepBtn) {
                const isDeep = Boolean(AudioDSP.siug?.deepIsolation);
                deepBtn.classList.toggle('active', isDeep);
                deepBtn.setAttribute('aria-pressed', String(isDeep));
                deepBtn.textContent = isDeep ? 'Deep Cut' : 'Balanced';
            }
        }

        if (!statusEl) return;
        if (!this.siugEnabled) {
            statusEl.textContent = 'Siug Off';
            return;
        }
        if (this.activeEngine === 'cast') {
            statusEl.textContent = 'Casting to TV — switch to local device for vocal removal';
            return;
        }
        if (this._siugState?.mode === 'ai_full') {
            statusEl.textContent = 'Siug Studio AI — Pure Instrumental + Vocal Stem';
            return;
        }
        if (this._siugState?.mode === 'ai_preview') {
            const pct = Math.min(99, Math.max(0, this._siugState.progress || 40));
            statusEl.textContent = `Siug Studio AI Preview — Finishing Full Track (${pct}%)`;
            return;
        }

        const isError = this._siugState?.phase === 'error';
        const aiProgress = this._siugState && !isError && this._siugState.phase !== 'idle'
            ? ` • Studio AI ${Math.min(99, Math.max(1, this._siugState.progress || 5))}%`
            : '';

        if (this.activeEngine === 'musickit') {
            statusEl.textContent = isError ? 'Siug Instant DSP Active' : `Resolving Studio AI Karaoke${aiProgress || '...'}`;
        } else if (this.activeEngine === 'yt') {
            statusEl.textContent = isError
                ? 'Studio AI unavailable (host stream blocked by YouTube — upload audio or use local/provider track)'
                : `Upgrading stream for Studio AI Karaoke${aiProgress || '...'}`;
        } else if (typeof AudioDSP !== 'undefined' && AudioDSP._monoFallback) {
            statusEl.textContent = `Siug Instant DSP (Formant Notch)${aiProgress}`;
        } else if (typeof AudioDSP !== 'undefined' && AudioDSP.siug?.deepIsolation) {
            statusEl.textContent = `Siug Instant DSP — Deep Isolation${aiProgress}`;
        } else {
            statusEl.textContent = `Siug Instant DSP — Balanced${aiProgress}`;
        }
    },

    toggleLyrics() {
        const overlay = document.getElementById('lyrics-overlay');
        if (!overlay) return;

        overlay.classList.toggle('hidden');
        if (!overlay.classList.contains('hidden')) {
            if (typeof CastManager !== 'undefined' && typeof CastManager.closeDrawer === 'function') {
                CastManager.closeDrawer();
            }
            if (typeof PairManager !== 'undefined' && typeof PairManager.closeDrawer === 'function') {
                PairManager.closeDrawer();
            }
            if (typeof Lyrics !== 'undefined') {
                Lyrics.init();
                Lyrics.applySelectedFont();
            }
            if (this.currentTrack) {
                if (typeof Lyrics !== 'undefined') {
                    Lyrics.loadLyrics(this.currentTrack);
                }
                this.updateTrackUI(this.currentTrack);
            }
            if (this.isPlaying) {
                this.startPrecisionSyncLoop();
            }
            if (typeof safeCreateIcons === 'function') {
                safeCreateIcons({ nodes: [overlay] });
            } else if (typeof lucide !== 'undefined') {
                lucide.createIcons();
            }
        } else if (typeof Lyrics !== 'undefined' && typeof Lyrics.closeFontDropdown === 'function') {
            Lyrics.closeFontDropdown();
        }
        this.savePlaybackState();
    },

    bindAudioEvents() {
        this._bindDeckEvents(this.audio);
        if (this._standbyAudio) {
            this._bindDeckEvents(this._standbyAudio);
        }
    },

    _bindDeckEvents(deck) {
        if (!deck || deck._waveBound) return;
        deck._waveBound = true;
        deck.addEventListener('timeupdate', () => {
            if (deck === this.audio) this.onTimeUpdate();
        });
        deck.addEventListener('loadedmetadata', () => {
            if (deck === this.audio) this.onLoaded();
        });
        deck.addEventListener('loadstart', () => {
            if (deck === this.audio && this.activeEngine === 'audio' && this.currentTrack && (this._currentLoadingId || !deck.paused)) {
                this.setLoadingState(true);
            }
        });
        deck.addEventListener('waiting', () => {
            if (deck === this.audio && this.activeEngine === 'audio') {
                if (!deck.paused) {
                    this.setLoadingState(true);
                }
                if (typeof PairManager !== 'undefined') {
                    if (PairManager.isSender()) {
                        PairManager.notifySenderStateChange(
                            this.currentTrack,
                            false,
                            PairManager._getLocalPlayerTime(),
                            { isBuffering: true }
                        );
                    } else if (PairManager.isReceiver()) {
                        PairManager._resetReceiverPlaybackRate();
                    }
                }
            }
        });
        deck.addEventListener('canplay', () => {
            if (deck === this.audio) {
                this._clearStreamWatchdog();
                if (!deck.paused && deck.readyState >= 3) {
                    this.setLoadingState(false);
                }
            }
        });
        deck.addEventListener('playing', () => {
            if (deck === this.audio) {
                this._clearStreamWatchdog();
                if (this.activeEngine === 'audio') {
                    this._streamRetryTrackId = null;
                    this._currentLoadingId = null;
                    if (this._isYouTubeStreamTrack(this.currentTrack)) {
                        this._recordProxySuccess();
                    }
                }
                this.setLoadingState(false);
                this.setupMediaSession();
                if (typeof PairManager !== 'undefined') {
                    if (PairManager.isSender()) {
                        PairManager.notifySenderStateChange(
                            this.currentTrack,
                            true,
                            PairManager._getLocalPlayerTime(),
                            { isBuffering: false }
                        );
                    } else if (PairManager.isReceiver()) {
                        PairManager.onReceiverAudioPlaybackEvent();
                    }
                }
            }
        });
        deck.addEventListener('seeked', () => {
            if (deck === this.audio && typeof PairManager !== 'undefined') {
                if (PairManager.isSender()) {
                    const isBuf = deck.readyState < 2 && !deck.paused;
                    PairManager.notifySenderStateChange(
                        this.currentTrack,
                        !deck.paused && !isBuf,
                        PairManager._getLocalPlayerTime(),
                        { isBuffering: isBuf }
                    );
                } else if (PairManager.isReceiver()) {
                    PairManager.onReceiverAudioPlaybackEvent();
                }
            }
        });
        deck.addEventListener('ended', () => {
            if (deck === this.audio) {
                this.setLoadingState(false);
                this.onEnded();
            }
        });
        deck.addEventListener('play', () => {
            if (deck === this.audio) this.onPlayState(true);
        });
        deck.addEventListener('pause', () => {
            if (deck === this.audio) {
                if (!this._currentLoadingId) {
                    this.setLoadingState(false);
                    this.onPlayState(false);
                }
            }
        });
        deck.addEventListener('error', (e) => {
            if (deck === this.audio) this.onError(e);
        });
    },

    getPreferredStreamCodec() {
        const pref = (typeof Providers !== 'undefined' && Providers.codecPref) ? Providers.codecPref : 'auto';
        if (pref === 'aac') return 'aac';
        if (pref === 'opus') return this._supportsOpusWebm ? 'opus' : 'aac';
        return this._supportsOpusWebm ? 'opus' : 'aac';
    },

    buildStreamUrlSync(track) {
        if (!track) return '';
        if (track.isLocal) {
            return track.objectUrl || '';
        }
        const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
        if (track.is_extracted || (track.video_id && track.video_id.startsWith('ext_'))) {
            return `${apiBase}/api/extract/stream/${track.video_id}`;
        }
        if (track.video_id && /^(sub_|jf_|plex_)/.test(track.video_id)) {
            const params = new URLSearchParams();
            if (this._supportsAlac) params.set('alac', '1');
            // Same-origin web playback relies on HttpOnly cookie; only attach ?st= for cross-origin/native playback
            if (apiBase) {
                const st = track.stream_token || (typeof Providers !== 'undefined' ? (Providers._streamToken || '') : '');
                if (!st) return '';
                params.set('st', st);
            }
            const qs = params.toString();
            return `${apiBase}/api/stream/${track.video_id}${qs ? `?${qs}` : ''}`;
        }
        const vid = track.video_id;
        if (vid && !/^(am_|ext_|sub_|jf_|plex_)/.test(vid)) {
            const cachedB2Url = this._getCachedB2UrlSync(vid);
            if (cachedB2Url) return cachedB2Url;
        }
        const codec = this.getPreferredStreamCodec();
        return `${apiBase}/api/stream/${track.video_id}?codec=${codec}`;
    },

    _b2CacheUrls: new Map(),
    _enqueuedB2Ids: new Map(),

    _getCachedB2UrlSync(videoId) {
        if (!videoId || !this._b2CacheUrls) return '';
        const entry = this._b2CacheUrls.get(videoId);
        if (!entry) return '';
        if (Date.now() >= entry.expiresAt) {
            this._b2CacheUrls.delete(videoId);
            return '';
        }
        return entry.url || '';
    },

    async resolveB2CachedUrl(videoId, { enqueue = false, title = '', artist = '' } = {}) {
        if (!videoId || /^(am_|ext_|sub_|jf_|plex_)/.test(videoId)) return '';
        const syncHit = this._getCachedB2UrlSync(videoId);
        if (syncHit) return syncHit;
        if (typeof API === 'undefined' || !API.baseUrl && typeof window === 'undefined') return '';
        const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
        try {
            const params = new URLSearchParams();
            if (enqueue) params.set('enqueue', 'true');
            if (title) params.set('title', String(title).slice(0, 200));
            if (artist) params.set('artist', String(artist).slice(0, 200));
            const qs = params.toString();
            const controller = new AbortController();
            const timer = setTimeout(() => controller.abort(), 2500);
            const res = await fetch(`${apiBase}/api/storage/cache/${encodeURIComponent(videoId)}${qs ? `?${qs}` : ''}`, {
                signal: controller.signal,
            });
            clearTimeout(timer);
            if (!res.ok) return '';
            const data = await res.json();
            if (data && data.hit && data.stream_url) {
                const ttlMs = Math.max(60, (Number(data.expires_in) || 3600) - 60) * 1000;
                this._b2CacheUrls.set(videoId, { url: data.stream_url, expiresAt: Date.now() + ttlMs });
                if (this._b2CacheUrls.size > 150) {
                    const first = this._b2CacheUrls.keys().next().value;
                    this._b2CacheUrls.delete(first);
                }
                return data.stream_url;
            }
        } catch (e) {}
        return '';
    },

    _b2WarmInflight: new Set(),
    _b2MissCache: new Map(),

    async warmB2Urls(videoIds) {
        if (!Array.isArray(videoIds) || videoIds.length === 0) return;
        const missing = [];
        const seen = new Set();
        const nowCheck = Date.now();
        for (const raw of videoIds) {
            const vid = typeof raw === 'string' ? raw.trim() : String(raw?.video_id || raw?.id || '').trim();
            if (!vid || seen.has(vid) || /^(am_|ext_|sub_|jf_|plex_)/.test(vid)) continue;
            if (this._getCachedB2UrlSync(vid)) continue;
            if (this._b2WarmInflight.has(vid)) continue;
            const missedAt = this._b2MissCache.get(vid);
            if (missedAt && (nowCheck - missedAt < 60000)) continue;
            seen.add(vid);
            this._b2WarmInflight.add(vid);
            missing.push(vid);
            if (missing.length >= 50) break;
        }
        if (missing.length === 0) return;
        const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
        try {
            const res = await fetch(`${apiBase}/api/storage/cache/resolve`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ video_ids: missing }),
            });
            if (!res.ok) return;
            const data = await res.json();
            const urls = (data && data.urls) || {};
            const now = Date.now();
            for (const vid of missing) {
                const entry = urls[vid];
                if (entry && entry.stream_url) {
                    const ttlMs = Math.max(60, (Number(entry.expires_in) || 3600) - 60) * 1000;
                    this._b2CacheUrls.set(vid, { url: entry.stream_url, expiresAt: now + ttlMs });
                    this._b2MissCache.delete(vid);
                } else {
                    this._b2MissCache.set(vid, now);
                }
            }
            while (this._b2CacheUrls.size > 250) {
                const first = this._b2CacheUrls.keys().next().value;
                this._b2CacheUrls.delete(first);
            }
            while (this._b2MissCache.size > 300) {
                const first = this._b2MissCache.keys().next().value;
                this._b2MissCache.delete(first);
            }
        } catch (e) {}
        finally {
            for (const vid of missing) {
                this._b2WarmInflight.delete(vid);
            }
        }
    },

    async uploadBlobToB2Cache(videoId, blob, { ext = 'm4a', title = '', artist = '' } = {}) {
        if (!videoId || !blob || /^(am_|ext_|sub_|jf_|plex_)/.test(videoId)) return '';
        if (typeof API === 'undefined' || typeof API.post !== 'function') return '';
        const sizeBytes = Number(blob.size || 0);
        if (sizeBytes <= 0 || sizeBytes > 25 * 1024 * 1024) return '';
        try {
            const presign = await API.post('/api/storage/cache/presign-upload', {
                video_id: String(videoId).trim(),
                ext: String(ext || 'm4a').replace(/^\./, '').toLowerCase(),
                content_type: blob.type || undefined,
                expected_size_bytes: sizeBytes,
                title: String(title || '').slice(0, 200),
                artist: String(artist || '').slice(0, 200),
            });
            if (!presign || !presign.upload_required || !presign.upload_url || !presign.object_key) {
                return '';
            }
            const putRes = await fetch(presign.upload_url, {
                method: presign.method || 'PUT',
                headers: presign.headers || { 'Content-Type': presign.content_type || 'audio/mp4' },
                body: blob,
            });
            if (!putRes.ok) return '';
            const done = await API.post('/api/storage/cache/complete', {
                video_id: String(videoId).trim(),
                object_key: presign.object_key,
                title: String(title || '').slice(0, 200),
                artist: String(artist || '').slice(0, 200),
            });
            if (done && done.cached && done.stream_url) {
                const ttlMs = Math.max(60, (Number(done.expires_in) || 3600) - 60) * 1000;
                this._b2CacheUrls.set(videoId, { url: done.stream_url, expiresAt: Date.now() + ttlMs });
                return done.stream_url;
            }
        } catch (e) {}
        return '';
    },

    async buildStreamUrl(track) {
        const syncUrl = this.buildStreamUrlSync(track);
        if (syncUrl) return syncUrl;
        if (!track) return '';
        if (track.isLocal) {
            if (!track.objectUrl && track._localRef && typeof LocalLibrary !== 'undefined') {
                await LocalLibrary._resolvePlayableUrl(track._localRef);
                track.objectUrl = track._localRef.objectUrl || '';
            }
            if (track.objectUrl) return track.objectUrl;
        }
        const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
        if (track.video_id && /^(sub_|jf_|plex_)/.test(track.video_id)) {
            const params = new URLSearchParams();
            if (this._supportsAlac) params.set('alac', '1');
            if (apiBase) {
                let st = track.stream_token || '';
                if (!st && typeof Providers !== 'undefined') {
                    st = await Providers.ensureStreamToken();
                }
                if (st) params.set('st', st);
            }
            const qs = params.toString();
            return `${apiBase}/api/stream/${track.video_id}${qs ? `?${qs}` : ''}`;
        }
        const codec = this.getPreferredStreamCodec();
        return `${apiBase}/api/stream/${track.video_id}?codec=${codec}`;
    },

    // ============================================
    // Playback
    // ============================================

    _syncRafId: null,

    /**
     * Precision sync loop for lyrics. On mobile, this ONLY runs when the lyrics
     * overlay is visible (to avoid burning battery with a 60fps rAF loop).
     * On desktop, it runs always for smoother progress bar updates.
     * On mobile without lyrics open, the native 'timeupdate' event handles progress.
     */
    startPrecisionSyncLoop() {
        this.stopPrecisionSyncLoop();

        // On mobile: only run rAF loop if lyrics overlay is actually open
        const lyricsOverlay = document.getElementById('lyrics-overlay');
        const lyricsOpen = lyricsOverlay && !lyricsOverlay.classList.contains('hidden');
        if (this._isMobile && !lyricsOpen) {
            // Mobile without lyrics → rely on timeupdate event (fires ~4x/sec, saves massive battery)
            return;
        }

        const syncLoop = () => {
            if (!this.isPlaying) return;

            // If lyrics closed on mobile, stop the loop
            if (this._isMobile) {
                const lo = document.getElementById('lyrics-overlay');
                if (!lo || lo.classList.contains('hidden')) {
                    this._syncRafId = null;
                    return;
                }
            }

            const curTime = this.getEffectiveTime();
            const dur = this.getEffectiveDuration();

            if (dur > 0) {
                const percent = (curTime / dur) * 100;
                if (this.elements.progressFill) {
                    this.elements.progressFill.style.width = `${percent}%`;
                }
                if (this.elements.lyricsProgressFill) {
                    this.elements.lyricsProgressFill.style.width = `${percent}%`;
                }
                const curFormatted = formatDuration(curTime);
                if (this.elements.timeCurrent && this.elements.timeCurrent.textContent !== curFormatted) {
                    this.elements.timeCurrent.textContent = curFormatted;
                }
                if (this.elements.lyricsTimeCurrent && this.elements.lyricsTimeCurrent.textContent !== curFormatted) {
                    this.elements.lyricsTimeCurrent.textContent = curFormatted;
                }
            }

            // Real-time sub-millisecond lyrics sync (Overlay + Right Drawer)
            if (typeof Lyrics !== 'undefined') {
                Lyrics.syncToTime(curTime);
            }

            this._syncRafId = requestAnimationFrame(syncLoop);
        };
        this._syncRafId = requestAnimationFrame(syncLoop);
    },

    stopPrecisionSyncLoop() {
        if (this._syncRafId) {
            cancelAnimationFrame(this._syncRafId);
            this._syncRafId = null;
        }
    },

    async play(track) {
        if (!track) return;
        const trackId = track.id || track.video_id;
        if (!trackId) return;
        track.video_id = track.video_id || trackId;
        track.id = trackId;
        const cleanArt = this._getProfessionalArtUrl(track);
        track.thumbnail = cleanArt;
        track.album_art = cleanArt;

        const {
            fromHistory = false,
            fromForward = false,
            fromPairSync = false,
            fromRestore = false,
            startTime = 0,
            autoPlay = true,
        } = arguments[1] || {};
        const initialSeekSec = Math.max(0, Number(startTime) || 0);
        this._pausedPreloadTrackId = null;
        const prevTrack = this.currentTrack;
        const prevTrackId = prevTrack?.video_id;

        if (prevTrack && prevTrackId && prevTrackId !== trackId) {
            if (!fromHistory) {
                const top = this._playHistory[this._playHistory.length - 1];
                if (!top || top.track?.video_id !== prevTrackId) {
                    this._playHistory.push({
                        track: { ...prevTrack },
                        queueIndex: this.queueIndex,
                    });
                    if (this._playHistory.length > 50) {
                        this._playHistory.shift();
                    }
                }
            }
            if (!fromHistory && !fromForward) {
                this._forwardHistory = [];
            }
        }

        // Cancel any pending language fetch from the previous track and clear stale pills immediately
        if (this._langFetchTimer) {
            clearTimeout(this._langFetchTimer);
            this._langFetchTimer = null;
        }
        if (this._langVersionCache && this._langVersionCache.has(trackId)) {
            const cachedVersions = this._langVersionCache.get(trackId);
            this.currentLanguageVersions = cachedVersions;
            const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : null;
            const activeLang = (track.language || meta?.language || 'Original').trim();
            this.renderLangSwitcher(cachedVersions, activeLang, track);
        } else if (this._lastLangTrackId !== trackId) {
            this.currentLanguageVersions = [];
            this.renderLangSwitcher([], '', track);
        }

        this.currentTrack = track;
        if (!fromRestore) {
            this.savePlaybackState(true);
        }
        if (typeof AudioDSP !== 'undefined' && typeof AudioDSP.resetTrackAnalysis === 'function') {
            AudioDSP.resetTrackAnalysis();
        }
        this.updateTrackUI(track);
        this.updateMediaSession(track);
        this.updateSiugStatusUI();
        this.setLoadingState(true);
        if (fromRestore) {
            if (!document.getElementById('lyrics-overlay')?.classList.contains('hidden') &&
                typeof Lyrics !== 'undefined' &&
                Lyrics.currentTrackId !== trackId) {
                Lyrics.loadLyrics(track);
            }
            if (!track.isLocal) {
                this.fetchLanguageVersions(track);
                this.checkAndPrefetchRadio(track);
            }
        }
        if (!fromPairSync && typeof PairManager !== 'undefined' && PairManager.isSender()) {
            const upIdx = typeof this._getUpcomingQueueIndex === 'function' ? this._getUpcomingQueueIndex(false) : -1;
            const upTrack = upIdx >= 0 ? this.queue[upIdx] : null;
            PairManager.notifySenderStateChange(track, false, 0, {
                isBuffering: true,
                nextTrack: upTrack,
            });
        }

        // If actively casting to a TV / Wave Connect device, delegate playback directly
        if (typeof CastManager !== 'undefined' && CastManager.isCasting() && !track.isLocal) {
            if (this.activeEngine === 'yt') {
                YTBridge.stop();
            }
            try { this.audio.pause(); } catch (e) {}
            this.activeEngine = 'cast';
            this._currentLoadingId = null;
            // Immediately reset cast remote state & progress bar to 0 BEFORE loading lyrics
            // so the previous song's position (e.g. 0:30) never flashes in timeline or lyrics
            CastManager._activeTrackId = trackId;
            CastManager.remoteState.position = 0;
            CastManager.remoteState.duration = Number(track.duration || 0);
            if (this.elements.progressFill) this.elements.progressFill.style.width = '0%';
            if (this.elements.lyricsProgressFill) this.elements.lyricsProgressFill.style.width = '0%';
            if (this.elements.timeCurrent) this.elements.timeCurrent.textContent = '0:00';
            if (this.elements.lyricsTimeCurrent) this.elements.lyricsTimeCurrent.textContent = '0:00';
            // Keep lyrics overlay strictly synced to the newly playing track while casting
            const lyricsOverlayEl = document.getElementById('lyrics-overlay');
            if (lyricsOverlayEl && !lyricsOverlayEl.classList.contains('hidden') &&
                typeof Lyrics !== 'undefined' && Lyrics.currentTrackId !== trackId) {
                Lyrics.loadLyrics(track);
            }
            this.saveToLocalHistory(track);
            this.postPlayTracking(track, prevTrackId);
            this.checkAndPrefetchRadio(track);
            try {
                await CastManager.playTrack(track, 0);
            } finally {
                if (this.currentTrack?.video_id === trackId) {
                    this.setLoadingState(false);
                }
            }
            return;
        }

        // Reset any previous Siug stem state before switching tracks
        this._teardownSiugStems(false);

        // Reset previous playing engine
        // Keep WaveNativePlayer alive across native->native track transitions so iOS Lock Screen
        // Now Playing info and AVAudioSession are never cleared mid-switch.
        const willUseNative = this._shouldUseNativePlayer(track) && autoPlay;
        if (this.activeEngine === 'native' && this._hasNativePlayer() && !willUseNative) {
            window.WaveNativePlayer.stop();
        }
        if (this.activeEngine === 'yt') {
            YTBridge.stop();
        } else if (this.activeEngine === 'musickit' && typeof MusicKitEngine !== 'undefined') {
            MusicKitEngine.stop();
        }
        this._prebufferedTrackId = null;

        // Native iOS Capacitor AVPlayer + on-device loopback extractor
        if (this._shouldUseNativePlayer(track)) {
            if (!autoPlay) {
                this._currentLoadingId = null;
                this.isPlaying = false;
                this.setLoadingState(Boolean(fromPairSync && typeof PairManager !== 'undefined' && PairManager.activeSession?.is_buffering));
                this.onPlayState(false);
                return;
            }
            this._bindNativePlayerEvents();
            try {
                if (this.audio) {
                    this.audio.pause();
                    this.audio.removeAttribute('src');
                }
            } catch (e) {}
            this.activeEngine = 'native';
            this._ytFallbackTrackId = null;
            this._unlocked = true;
            this._clearStreamWatchdog();
            this._currentLoadingId = trackId;
            this._lastPlayAttemptTime = Date.now();
            this._nativeState = { currentTime: 0, duration: Number(track.duration) || 0 };
            this._nativePendingPostTrackId = trackId;
            this._nativePendingPrevId = prevTrackId;
            if (!track.isLocal) {
                this.saveToLocalHistory(track);
            }
            const nativeSrc = this.buildStreamUrlSync(track) || await this.buildStreamUrl(track);
            if (this.currentTrack?.video_id !== trackId) return;
            this.updateQualityBadge(track);
            const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : null;
            const rawArt = this._getProfessionalArtUrl(track) || '/static/icons/icon-512.png';
            const winOrigin = (typeof window !== 'undefined' && window.location && window.location.origin) ? window.location.origin : '';
            const artUrl = rawArt.startsWith('http') ? rawArt : `${winOrigin}${rawArt.startsWith('/') ? '' : '/'}${rawArt}`;
            const token = (typeof Auth !== 'undefined' && typeof Auth.getAccessToken === 'function')
                ? Auth.getAccessToken()
                : (typeof localStorage !== 'undefined' ? (localStorage.getItem('wave_access_token') || '') : '');
            window.WaveNativePlayer.setVolume((this.volume ?? 80) / 100);
            window.WaveNativePlayer.play({
                videoId: trackId,
                url: nativeSrc,
                authToken: token,
                title: (meta?.title) || track.track_name || track.title || 'Unknown Track',
                artist: (meta?.movie) || (meta?.artist) || track.artist || 'Wave Music',
                album: (meta?.movie) || track.movie || 'Wave',
                artwork: artUrl,
                startTime: initialSeekSec,
            });
            return;
        }

        // Apple MusicKit JS track (`am_*`)
        if (track.video_id && track.video_id.startsWith('am_') && typeof MusicKitEngine !== 'undefined') {
            try { this.audio.pause(); } catch (e) {}
            this.activeEngine = 'musickit';
            this._currentLoadingId = track.video_id;
            this.updateQualityBadge(track);
            try {
                await MusicKitEngine.play(track);
                this.setLoadingState(false);
                this.isPlaying = true;
                this.onPlayState(true);
                this.startPrecisionSyncLoop();
                this.postPlayTracking(track, prevTrackId);
                this._currentLoadingId = null;
            } catch (err) {
                this._currentLoadingId = null;
                this.setLoadingState(false);
                this.isPlaying = false;
                this.onPlayState(false);
                if (typeof showToast === 'function') {
                    showToast(err?.message || 'Sign in to Apple Music in Audio Settings to play', 'info');
                }
            }
            return;
        }

        this.activeEngine = 'audio';
        this._ytFallbackTrackId = null;
        this._unlocked = true;
        this._streamRetryTrackId = null;
        this._clearStreamWatchdog();
        this.ensureYTBridge(); // Ensure YTBridge is ready in case this stream stalls/fails

        // Prime AudioDSP synchronously inside user gesture before any await
        if (
            typeof AudioDSP !== 'undefined' &&
            (!AudioDSP.isMobile || AudioDSP.siug?.enabled) &&
            (!fromRestore || (AudioDSP.ctx && AudioDSP.ctx.state === 'running'))
        ) {
            AudioDSP.attachDeck(this.audio, Boolean(AudioDSP.siug?.enabled));
            if (AudioDSP.ctx && AudioDSP.ctx.state === 'suspended') {
                AudioDSP.ctx.resume().catch(() => {});
            }
        }

        // Save track to local storage recently played
        if (!track.isLocal) {
            this.saveToLocalHistory(track);
        }

        // Prevent duplicate immediate rapid touches while allowing deliberate taps
        const now = Date.now();
        if (this._currentLoadingId === track.video_id && (now - (this._lastPlayAttemptTime || 0) < 500)) {
            return;
        }
        this._currentLoadingId = track.video_id;
        this._lastPlayAttemptTime = now;

        // Compute URL synchronously when possible so audio.play() runs inside the user's tap/click gesture
        let streamSrc = this.buildStreamUrlSync(track) || await this.buildStreamUrl(track);
        if (this.currentTrack?.video_id !== trackId) {
            return;
        }
        this.updateQualityBadge(track);

        if (
            typeof AudioDSP !== 'undefined' &&
            (!AudioDSP.isMobile || AudioDSP.siug?.enabled) &&
            (!fromRestore || (AudioDSP.ctx && AudioDSP.ctx.state === 'running'))
        ) {
            AudioDSP.attachDeck(this.audio, Boolean(AudioDSP.siug?.enabled));
            if (AudioDSP.ctx && AudioDSP.ctx.state === 'suspended') {
                AudioDSP.ctx.resume().catch(() => {});
            }
        }

        if (!streamSrc) {
            this._currentLoadingId = null;
            this.setLoadingState(false);
            this.isPlaying = false;
            this.onPlayState(false);
            return;
        }

        const isYouTubeTrack = this._isYouTubeStreamTrack(track);
        let isB2Stream = String(streamSrc).includes('backblazeb2.com');

        // CRITICAL FIX: On cloud hosts (e.g. Render), YouTube blocks backend extraction and marks
        // proxy degraded. ALWAYS check Backblaze B2 first (even before the proxy fails twice)
        // so tracks cached in B2 start immediately without hitting a 404 or resetting via YTBridge.
        if (isYouTubeTrack && !isB2Stream) {
            const b2Url = await this.resolveB2CachedUrl(trackId, {
                enqueue: true,
                title: track.title || '',
                artist: track.artist || '',
            });
            if (this.currentTrack?.video_id !== trackId) {
                return;
            }
            if (b2Url) {
                streamSrc = b2Url;
                isB2Stream = true;
            }
        }

        if (isYouTubeTrack && !isB2Stream && !this.siugEnabled && this._isProxyDegraded() && YTBridge.isReady) {
            if (!autoPlay) {
                this._currentLoadingId = null;
                this.isPlaying = false;
                this.setLoadingState(Boolean(fromPairSync && typeof PairManager !== 'undefined' && PairManager.activeSession?.is_buffering));
                this.onPlayState(false);
                return;
            }
            this._fastRouteToYT(track, prevTrackId, initialSeekSec);
            return;
        }

        // Fast-swap prebuffered standby deck when Receiver transitions via Pair Sync
        if (
            fromPairSync &&
            !this._isMobile &&
            !this.siugEnabled &&
            this._prebufferedTrackId === trackId &&
            this._standbyAudio &&
            this._standbyAudio.readyState >= 2 &&
            initialSeekSec <= 0.5
        ) {
            this._clearStreamWatchdog();
            const oldDeck = this.audio;
            this.audio = this._standbyAudio;
            this._standbyAudio = oldDeck;
            this._prebufferedTrackId = null;
            try {
                oldDeck.pause();
                oldDeck.playbackRate = 1.0;
                oldDeck.removeAttribute('src');
            } catch (e) {}
            this.activeEngine = 'audio';
            this._currentLoadingId = null;
            this.audio.volume = this.volume / 100;
            this.audio.playbackRate = 1.0;
            if ('preservesPitch' in this.audio) this.audio.preservesPitch = true;
            try { this.audio.currentTime = 0; } catch (e) {}
            this.updateQualityBadge(track);
            if (!autoPlay) {
                try { this.audio.pause(); } catch (e) {}
                this.isPlaying = false;
                this.setLoadingState(Boolean(typeof PairManager !== 'undefined' && PairManager.activeSession?.is_buffering));
                this.onPlayState(false);
                return;
            }
            const standbyPlay = this.audio.play();
            if (standbyPlay && typeof standbyPlay.then === 'function') {
                standbyPlay.then(() => {
                    this._finalizeAudioPlaybackStarted(track, prevTrackId, this._isYouTubeStreamTrack(track));
                }).catch(() => {
                    this.setLoadingState(false);
                    this.isPlaying = false;
                    this.onPlayState(false);
                });
            } else {
                this._finalizeAudioPlaybackStarted(track, prevTrackId, this._isYouTubeStreamTrack(track));
            }
            return;
        }

        // Non-blocking: on live YouTube play, trigger background B2 caching for replays/recovery
        if (isYouTubeTrack && trackId && !String(streamSrc).includes('backblazeb2.com')) {
            this.resolveB2CachedUrl(trackId, {
                enqueue: true,
                title: track.title || '',
                artist: track.artist || '',
            }).catch(() => {});
        }

        // Safely pause prior playback before assigning new src to eliminate WebKit AbortError
        try {
            this.audio.pause();
        } catch (e) {}
        this._clearInitialSeekCleanup();
        this.audio.playbackRate = 1.0;
        if ('preservesPitch' in this.audio) {
            this.audio.preservesPitch = true;
        }
        this.audio.preload = 'auto';
        this.audio.src = streamSrc;
        if (initialSeekSec > 0.25) {
            this._prepareInitialSeek(trackId, streamSrc, initialSeekSec, Boolean(autoPlay));
        } else {
            this.audio.muted = Boolean(this.isMuted);
        }

        if (!autoPlay) {
            if (typeof this.audio.load === 'function') {
                try { this.audio.load(); } catch (e) {}
            }
            this._currentLoadingId = null;
            this.isPlaying = false;
            this.setLoadingState(Boolean(fromPairSync && typeof PairManager !== 'undefined' && PairManager.activeSession?.is_buffering));
            this.onPlayState(false);
            return;
        }

        // Fail over automatically if upstream audio takes too long on cloud deployments
        this._startStreamWatchdog(track, prevTrackId, streamSrc, isYouTubeTrack);

        const onPlaybackStarted = () => {
            this._finalizeAudioPlaybackStarted(track, prevTrackId, isYouTubeTrack);
        };

        const onPlaybackFailed = (error) => {
            this._handleAudioPlaybackFailed(track, prevTrackId, isYouTubeTrack, error);
        };

        try {
            const playPromise = this.audio.play();
            if (playPromise !== undefined) {
                playPromise.then(onPlaybackStarted).catch((err) => {
                    if (this.currentTrack?.video_id !== trackId || this.activeEngine !== 'audio') {
                        return;
                    }
                    if (err && err.name === 'AbortError') {
                        if (this._streamRetryTrackId === trackId) {
                            return;
                        }
                        if (this.audio && this.audio.getAttribute('src') === streamSrc) {
                            const retryPromise = this.audio.play();
                            if (retryPromise !== undefined) {
                                retryPromise.then(onPlaybackStarted).catch((retryErr) => {
                                    if (this.currentTrack?.video_id !== trackId || this.activeEngine !== 'audio') return;
                                    if (retryErr && retryErr.name === 'NotAllowedError') {
                                        this._clearStreamWatchdog();
                                        this._pausedPreloadTrackId = trackId;
                                        this._currentLoadingId = null;
                                        this.setLoadingState(false);
                                        this.isPlaying = false;
                                        this.onPlayState(false);
                                        return;
                                    }
                                    onPlaybackFailed(retryErr);
                                });
                                return;
                            }
                        }
                        this._currentLoadingId = null;
                        this.setLoadingState(false);
                        return;
                    }
                    if (err && err.name === 'NotAllowedError') {
                        console.info('Playback pending user gesture:', err.message);
                        this._clearStreamWatchdog();
                        this._pausedPreloadTrackId = trackId;
                        this._currentLoadingId = null;
                        this.setLoadingState(false);
                        this.isPlaying = false;
                        this.onPlayState(false);
                        return;
                    }
                    onPlaybackFailed(err);
                });
            } else {
                onPlaybackStarted();
            }
        } catch (error) {
            onPlaybackFailed(error);
        }
    },

    _clearInitialSeekCleanup() {
        if (this._initialSeekCleanup) {
            try { this._initialSeekCleanup(); } catch (e) {}
            this._initialSeekCleanup = null;
        }
    },

    _prepareInitialSeek(trackId, streamSrc, targetSec, muteDuringSeek) {
        this._clearInitialSeekCleanup();
        const audio = this.audio;
        if (!audio || targetSec <= 0.25) return;

        let finished = false;
        let safetyTimer = null;
        const restoreMute = () => {
            if (finished) return;
            finished = true;
            if (safetyTimer) {
                clearTimeout(safetyTimer);
                safetyTimer = null;
            }
            audio.removeEventListener('loadedmetadata', onMeta);
            audio.removeEventListener('seeked', restoreMute);
            audio.removeEventListener('error', restoreMute);
            audio.muted = Boolean(this.isMuted);
        };

        const applySeek = () => {
            if (this.currentTrack?.video_id !== trackId || audio.getAttribute('src') !== streamSrc) {
                restoreMute();
                return;
            }
            try {
                const dur = Number.isFinite(audio.duration) && audio.duration > 0 ? audio.duration : 0;
                const clamped = dur > 0 ? Math.min(targetSec, Math.max(0, dur - 0.25)) : targetSec;
                audio.currentTime = clamped;
            } catch (e) {
                restoreMute();
            }
        };

        const onMeta = () => applySeek();

        if (muteDuringSeek && !this.isMuted) {
            audio.muted = true;
            safetyTimer = setTimeout(restoreMute, 1600);
        }

        audio.addEventListener('seeked', restoreMute, { once: true });
        audio.addEventListener('error', restoreMute, { once: true });
        if (audio.readyState >= 1) {
            applySeek();
        } else {
            audio.addEventListener('loadedmetadata', onMeta, { once: true });
        }

        this._initialSeekCleanup = restoreMute;
    },

    _isYouTubeStreamTrack(track) {
        return Boolean(
            track &&
            !track.isLocal &&
            track.video_id &&
            !track.video_id.startsWith('ext_') &&
            !/^(sub_|jf_|plex_)/.test(track.video_id)
        );
    },

    _finalizeAudioPlaybackStarted(track, prevTrackId = null, isYouTubeTrack = this._isYouTubeStreamTrack(track)) {
        const trackId = track?.video_id || track?.id;
        if (!trackId || this.currentTrack?.video_id !== trackId) return;
        this._clearStreamWatchdog();
        this._streamRetryTrackId = null;
        if (isYouTubeTrack) {
            this._recordProxySuccess();
        }
        if (typeof AudioDSP !== 'undefined' && AudioDSP.ctx && AudioDSP.ctx.state === 'suspended') {
            AudioDSP.ctx.resume().catch(() => {});
        }
        if (this.audio && this.audio.readyState >= 2) {
            this.setLoadingState(false);
        }
        this.isPlaying = true;
        this.onPlayState(true);
        this.startPrecisionSyncLoop();
        this.postPlayTracking(track, prevTrackId);
        this.checkAndPrefetchRadio(track);
        this.prebufferNextTrack();
        this._currentLoadingId = null;
        if (this.siugEnabled) {
            this.startSiugPreparation(track);
        }
    },

    _startStreamWatchdog(track, prevTrackId, streamSrc, isYouTubeTrack) {
        this._clearStreamWatchdog();
        const trackId = track?.video_id || track?.id;
        if (!trackId || track.isLocal || trackId.startsWith('ext_')) {
            return;
        }

        if (!this._isMobile) {
            const isB2OrRedirect = typeof streamSrc === 'string' && (
                streamSrc.includes('backblazeb2.com') || streamSrc.includes('/api/stream/')
            );
            const desktopMs = this._proxyFailureCount > 0 ? 2500 : (isB2OrRedirect ? 7000 : 4500);
            this._streamWatchdogTimer = setTimeout(() => {
                this._streamWatchdogTimer = null;
                if (
                    this.currentTrack?.video_id === trackId &&
                    this.activeEngine === 'audio' &&
                    this.audio &&
                    !this.audio.paused &&
                    this.audio.readyState < 2
                ) {
                    console.warn(`Audio stream start timed out (>${desktopMs}ms), switching to YouTube Audio Engine`);
                    if (isYouTubeTrack) {
                        this._recordProxyFailure(!this._isMobile);
                    }
                    const resumeAt = Math.max(0, Number(this.audio?.currentTime) || 0);
                    this.playViaYTBridge(track, prevTrackId, resumeAt);
                }
            }, desktopMs);
            return;
        }

        // Mobile Stage 1: Re-kick the same gesture-unlocked <audio> deck before jumping to YTBridge iframe
        if (this._streamRetryTrackId === trackId) {
            this._scheduleStage2Watchdog(track, prevTrackId, isYouTubeTrack);
            return;
        }

        const stage1Ms = this._proxyFailureCount > 0 ? 4500 : 6000;
        this._streamWatchdogTimer = setTimeout(() => {
            this._streamWatchdogTimer = null;
            if (
                this.currentTrack?.video_id !== trackId ||
                this.activeEngine !== 'audio' ||
                !this.audio ||
                this.audio.paused ||
                this.audio.readyState >= 2 ||
                (document.hidden && this.audio.readyState >= 1)
            ) {
                return;
            }

            const baseSrc = streamSrc || this.audio.getAttribute('src') || this.buildStreamUrlSync(track);
            if (!baseSrc) {
                this._scheduleStage2Watchdog(track, prevTrackId, isYouTubeTrack);
                return;
            }

            this._streamRetryTrackId = trackId;
            this._currentLoadingId = trackId;
            const cleanBase = baseSrc.replace(/([?&])_r=\d+/, '$1').replace(/[?&]$/, '');
            const sep = cleanBase.includes('?') ? '&' : '?';
            const retrySrc = `${cleanBase}${sep}_r=${Date.now()}`;
            console.info(`Mobile audio stream slow (>${stage1Ms}ms), auto-retrying native audio stream...`);

            try {
                this.audio.pause();
            } catch (e) {}
            this.audio.src = retrySrc;
            try {
                if (typeof this.audio.load === 'function') {
                    this.audio.load();
                }
            } catch (e) {}

            this._scheduleStage2Watchdog(track, prevTrackId, isYouTubeTrack);
            try {
                const retryPlay = this.audio.play();
                if (retryPlay !== undefined) {
                    retryPlay.then(() => {
                        this._finalizeAudioPlaybackStarted(track, prevTrackId, isYouTubeTrack);
                    }).catch((err) => {
                        if (this.currentTrack?.video_id !== trackId || this.activeEngine !== 'audio') return;
                        if (err && err.name === 'NotAllowedError') {
                            this._clearStreamWatchdog();
                            this._streamRetryTrackId = null;
                            this._pausedPreloadTrackId = trackId;
                            this._currentLoadingId = null;
                            this.setLoadingState(false);
                            this.isPlaying = false;
                            this.onPlayState(false);
                        }
                    });
                }
            } catch (e) {}
        }, stage1Ms);
    },

    _scheduleStage2Watchdog(track, prevTrackId, isYouTubeTrack) {
        const trackId = track?.video_id || track?.id;
        if (!trackId) return;
        const stage2Ms = this._proxyFailureCount > 0 ? 5500 : 7500;
        this._streamWatchdogTimer = setTimeout(() => {
            this._streamWatchdogTimer = null;
            if (
                this.currentTrack?.video_id === trackId &&
                this.activeEngine === 'audio' &&
                this.audio &&
                !this.audio.paused &&
                this.audio.readyState < 2 &&
                !(document.hidden && this.audio.readyState >= 1)
            ) {
                console.warn(`Audio stream retry timed out (>${stage2Ms}ms), switching to YouTube Audio Engine`);
                if (isYouTubeTrack) {
                    this._recordProxyFailure(!this._isMobile);
                }
                const resumeAt = Math.max(0, Number(this.audio?.currentTime) || 0);
                this.playViaYTBridge(track, prevTrackId, resumeAt);
            }
        }, stage2Ms);
    },

    async _handleAudioPlaybackFailed(track, prevTrackId, isYouTubeTrack, error) {
        const trackId = track?.video_id || track?.id;
        if (!trackId || this.currentTrack?.video_id !== trackId) return;
        this._clearStreamWatchdog();
        this._streamRetryTrackId = null;
        this._currentLoadingId = null;

        // Error/stall recovery: if live YouTube stream fails and B2 already cached it,
        // resume seamlessly from B2 at currentTime instead of dropping playback.
        const resumeAt = Math.max(0, Number.isFinite(this.audio?.currentTime) ? this.audio.currentTime : 0);
        const currentSrc = String(this.audio?.getAttribute('src') || '');
        if (!track.isLocal && isYouTubeTrack && !currentSrc.includes('backblazeb2.com') && !this._b2RecoveryAttemptedForTrackId) {
            const b2Url = await this.resolveB2CachedUrl(trackId, { enqueue: false });
            if (b2Url && this.currentTrack?.video_id === trackId && this.activeEngine === 'audio') {
                this._b2RecoveryAttemptedForTrackId = trackId;
                console.info(`Live stream failed for ${trackId}; recovering from B2 at ${resumeAt.toFixed(1)}s`);
                try { this.audio.pause(); } catch (e) {}
                this.audio.src = b2Url;
                if (resumeAt > 0.25) {
                    this._prepareInitialSeek(trackId, b2Url, resumeAt, true);
                }
                try {
                    const p = this.audio.play();
                    if (p !== undefined) {
                        await p;
                        this._finalizeAudioPlaybackStarted(track, prevTrackId, false);
                        this._b2RecoveryAttemptedForTrackId = null;
                        return;
                    }
                } catch (b2Err) {
                    console.warn('B2 recovery failed, falling back to YTBridge:', b2Err);
                }
                this._b2RecoveryAttemptedForTrackId = null;
            }
        }

        console.warn('Native audio stream error, falling back to YouTube Audio Engine:', error);
        if (!track.isLocal && track.video_id && !track.video_id.startsWith('ext_')) {
            if (isYouTubeTrack) {
                this._recordProxyFailure(false);
            }
            this.playViaYTBridge(track, prevTrackId, resumeAt);
        } else {
            this.setLoadingState(false);
            this.isPlaying = false;
            this.onPlayState(false);
            if (typeof showToast === 'function') {
                showToast('Unable to stream audio for this track', 'error');
            }
        }
    },

    _clearStreamWatchdog() {
        if (this._streamWatchdogTimer) {
            clearTimeout(this._streamWatchdogTimer);
            this._streamWatchdogTimer = null;
        }
    },

    _isProxyDegraded() {
        return Boolean(this._proxyDegradedUntil && Date.now() < this._proxyDegradedUntil);
    },

    _recordProxySuccess() {
        this._proxyFailureCount = 0;
        this._proxyDegradedUntil = 0;
    },

    _recordProxyFailure(immediateDegrade = false) {
        this._proxyFailureCount = (this._proxyFailureCount || 0) + 1;
        if (immediateDegrade || this._proxyFailureCount >= 2) {
            // Fast-path YTBridge for 5 minutes on cloud IPs where YouTube blocks backend extraction
            this._proxyDegradedUntil = Date.now() + 5 * 60 * 1000;
        }
    },

    prewarmStreams(tracksOrIds) {
        if (!Array.isArray(tracksOrIds) || tracksOrIds.length === 0) return;
        if (typeof API === 'undefined') return;
        const ids = [];
        const b2Items = [];
        const b2IdsToWarm = [];
        const now = Date.now();
        const B2_ENQUEUE_RETRY_MS = 5 * 60 * 1000;

        for (const item of tracksOrIds) {
            if (!item) continue;
            if (typeof item === 'object' && item.isLocal) continue;
            const rawId = typeof item === 'string' ? item : (item.video_id || item.id);
            if (!rawId || typeof rawId !== 'string') continue;
            if (/^(am_|ext_|sub_|jf_|plex_)/.test(rawId)) continue;

            // Always allow B2 URL warming for uncached tracks (independent of proxy degradation / native player)
            if (!this._getCachedB2UrlSync(rawId) && b2IdsToWarm.length < 15) {
                b2IdsToWarm.push(rawId);
            }
            const lastEnqueuedAt = this._enqueuedB2Ids ? (this._enqueuedB2Ids.get(rawId) || 0) : 0;
            if (!this._getCachedB2UrlSync(rawId) && (now - lastEnqueuedAt > B2_ENQUEUE_RETRY_MS) && b2Items.length < 10) {
                b2Items.push({
                    video_id: rawId,
                    title: typeof item === 'object' ? String(item.title || item.track_name || '').slice(0, 200) : '',
                    artist: typeof item === 'object' ? String(item.artist || '').slice(0, 200) : '',
                });
                if (this._enqueuedB2Ids) {
                    this._enqueuedB2Ids.set(rawId, now);
                    if (this._enqueuedB2Ids.size > 250) {
                        const first = this._enqueuedB2Ids.keys().next().value;
                        this._enqueuedB2Ids.delete(first);
                    }
                }
            }

            if (this._prewarmedStreamIds.has(rawId)) continue;
            this._prewarmedStreamIds.add(rawId);
            if (this._prewarmedStreamIds.size > 200) {
                const first = this._prewarmedStreamIds.values().next().value;
                this._prewarmedStreamIds.delete(first);
            }
            if (ids.length < 5) {
                ids.push(rawId);
            }
        }

        // Always warm & enqueue B2 cache regardless of proxy degradation or native iOS player
        if (b2IdsToWarm.length > 0) {
            this.warmB2Urls(b2IdsToWarm).catch(() => {});
        }
        if (b2Items.length > 0) {
            API.post('/api/storage/cache/enqueue', {
                items: b2Items,
            }).catch(() => {
                // Allow retry on next prewarm if enqueue failed over mobile network
                if (this._enqueuedB2Ids) {
                    for (const it of b2Items) {
                        this._enqueuedB2Ids.delete(it.video_id);
                    }
                }
            });
        }

        if (ids.length === 0) return;
        if (this._hasNativePlayer()) {
            window.WaveNativePlayer.prewarm(ids);
            return;
        }
        if (this._isProxyDegraded()) return;
        API.post('/api/stream/prewarm', {
            video_ids: ids,
            codec: this.getPreferredStreamCodec(),
        }).then((res) => {
            if (res && res.proxy_degraded) {
                this._recordProxyFailure(true);
            }
        }).catch(() => {});
    },

    unlockAudioFromUserGesture() {
        this._unlocked = true;
        this.ensureYTBridge();
        if (typeof AudioDSP !== 'undefined' && AudioDSP.ctx && AudioDSP.ctx.state === 'suspended') {
            AudioDSP.ctx.resume().catch(() => {});
        }
        if (this.audio && !this.audio.getAttribute('src') && !this._currentLoadingId && !this.currentTrack) {
            try {
                const silentWav = 'data:audio/wav;base64,UklGRigAAABXQVZFZm10IBIAAAABAAEARKwAAIhYAQACABAAAABkYXRhAgAAAAEA';
                this.audio.src = silentWav;
                const p = this.audio.play();
                if (p !== undefined) {
                    p.then(() => {
                        if (this.audio && this.audio.src === silentWav) {
                            this.audio.pause();
                            this.audio.removeAttribute('src');
                        }
                    }).catch(() => {});
                }
            } catch (e) {}
        }
    },

    playViaYTBridge(track, prevTrackId, startSeconds = 0) {
        const trackId = track?.video_id || track?.id;
        this._clearStreamWatchdog();
        if (this.activeEngine === 'yt' && YTBridge.active && this._ytFallbackTrackId === trackId) {
            return;
        }
        this._ytFallbackTrackId = trackId;
        this._currentLoadingId = null;
        this.ensureYTBridge(); // Make sure YTBridge is initialized before using it
        this.activeEngine = 'yt';
        this.updateSiugStatusUI();
        try {
            this.audio.pause();
            this.audio.removeAttribute('src');
        } catch (e) {}

        this.setLoadingState(true);
        this.isPlaying = true;
        this.onPlayState(true);
        YTBridge.play(track.video_id, startSeconds);
        this.postPlayTracking(track, prevTrackId);
        if (typeof API !== 'undefined' && typeof API.trackEvent === 'function') {
            API.trackEvent('ytbridge_fallback', track?.video_id || '');
        }
        if (this.siugEnabled) {
            this.startSiugPreparation(track);
        }
    },

    _fastRouteToYT(track, prevTrackId, startSeconds = 0) {
        this.playViaYTBridge(track, prevTrackId, startSeconds);
    },

    postPlayTracking(track, prevTrackId) {
        const now = Date.now();
        if (this._lastTrackedPlayId === track.video_id && (now - (this._lastTrackedPlayTime || 0) < 1000)) {
            return;
        }
        this._lastTrackedPlayId = track.video_id;
        this._lastTrackedPlayTime = now;

        // Record transition in graph (for online songs)
        if (!track.isLocal && prevTrackId && prevTrackId !== track.video_id) {
            API.post(`/api/recommendations/transition?from_id=${prevTrackId}&to_id=${track.video_id}`).catch(() => {});
        }

        // Record history in MongoDB (for online songs)
        if (!track.isLocal) {
            const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : null;
            API.post('/api/history', {
                video_id: track.video_id,
                title: (meta?.title) || track.track_name || track.title || '',
                artist: (meta?.artist) || (/^unknown(\s+artist)?$/i.test(String(track.artist || '').trim()) ? '' : (track.artist || '')),
                thumbnail: track.thumbnail || track.album_art || '',
                duration: parseInt(track.duration, 10) || 0,
                movie: (meta?.movie) || track.movie || '',
                language: (meta?.language) || track.language || '',
                subtitle: (meta?.subtitle) || track.subtitle || '',
            }).catch(() => {});
        }

        // Update Media Session
        this.updateMediaSession(track);

        // Refresh recently played on Home optimistically (instant 0ms UI, zero network refetch)
        if (typeof addRecentlyPlayedOptimistic === 'function') {
            addRecentlyPlayedOptimistic(track);
        } else if (typeof loadHomeRecentlyPlayed === 'function') {
            loadHomeRecentlyPlayed(false);
        }

        // Auto-refresh lyrics if overlay is open
        if (!document.getElementById('lyrics-overlay')?.classList.contains('hidden')) {
            if (typeof Lyrics !== 'undefined' && Lyrics.currentTrackId !== track.video_id) {
                Lyrics.loadLyrics(track);
            }
        }

        // Record session tracking
        this.playedSessionIds.add(track.video_id);
        if (this.playedSessionTitles) {
            const idKey = this._normalizeSongIdentity(track);
            if (idKey) this.playedSessionTitles.add(idKey);
        }

        // Fetch language versions in background (non-blocking, debounced & cached)
        if (!track.isLocal) {
            this.fetchLanguageVersions(track);
        }

        // Proactively pre-fetch similar radio tracks to ensure infinite continuous playback
        if (!track.isLocal) {
            this.checkAndPrefetchRadio(track);
        }
    },

    // ============================================
    // Language Switcher (Beside Like Button)
    // ============================================

    async fetchLanguageVersions(track) {
        const playerBar = document.getElementById('player-lang-switcher');
        if (!playerBar) return;

        this._langVersionCache = this._langVersionCache || new Map();
        this._lastLangTrackId = track.video_id;

        const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : null;
        const detectedLang = (track.language || meta?.language || '').trim();
        const currentLang = detectedLang || 'Original';

        // Skip regional Indian cover searches for explicit non-Indian tracks (e.g. English/Spanish/Korean)
        if (detectedLang && ['english', 'spanish', 'korean', 'japanese', 'french', 'german', 'italian', 'portuguese', 'arabic'].includes(detectedLang.toLowerCase())) {
            this._langVersionCache.set(track.video_id, []);
            this.currentLanguageVersions = [];
            this.renderLangSwitcher([], detectedLang, track);
            return;
        }

        // 1. Instant client-side cache check (< 0.1ms)
        if (this._langVersionCache.has(track.video_id)) {
            const cached = this._langVersionCache.get(track.video_id);
            this.currentLanguageVersions = cached;
            this.renderLangSwitcher(cached, currentLang, track);
            return;
        }

        // Cancel previous pending fetch if user skipped song rapidly
        if (this._langFetchTimer) {
            clearTimeout(this._langFetchTimer);
            this._langFetchTimer = null;
        }

        // Debounce network request by 1.2s to avoid firing searches on rapid track skips
        this._langFetchTimer = setTimeout(async () => {
            if (this.currentTrack?.video_id !== track.video_id) return;

            try {
                const rawTitle = (track.track_name || track.title || meta?.title || '').trim();
                const rawMovie = (track.movie || meta?.movie || '').trim();
                const effectiveMovie = (rawMovie && rawMovie.toLowerCase() !== rawTitle.toLowerCase()) ? rawMovie : '';
                const trackName = encodeURIComponent(rawTitle);
                const movie = encodeURIComponent(effectiveMovie);
                const artist = encodeURIComponent(track.artist || meta?.artist || '');
                const langParam = encodeURIComponent(detectedLang);
                const dur = parseInt(track.duration || 0, 10) || 0;
                const data = await API.get(
                    `/api/songs/${track.video_id}/languages?track_name=${trackName}&movie=${movie}&artist=${artist}&language=${langParam}&duration=${dur}`
                );

                // Abort updating UI if user has already changed track in the meantime
                if (this.currentTrack?.video_id !== track.video_id) return;

                const apiVersions = (data && Array.isArray(data.versions)) ? data.versions : [];
                if (apiVersions.length === 0) {
                    this._langVersionCache.set(track.video_id, []);
                    this.currentLanguageVersions = [];
                    this.renderLangSwitcher([], currentLang, track);
                    return;
                }

                const resolvedCurrentLang = (data.current_language || detectedLang || 'Original').trim();
                if (!track.language && data.current_language) {
                    track.language = data.current_language;
                    if (this.currentTrack?.video_id === track.video_id) {
                        this.currentTrack.language = data.current_language;
                        this.savePlaybackState();
                    }
                }

                // Construct complete list of versions including current playing track
                const versionsMap = new Map();

                // 1. Add current track first
                versionsMap.set(resolvedCurrentLang.toLowerCase(), {
                    language: resolvedCurrentLang,
                    video_id: track.video_id,
                    title: rawTitle,
                    artist: track.artist || meta?.artist || '',
                    thumbnail: track.thumbnail || track.album_art || '',
                    duration: track.duration || 0,
                    movie: effectiveMovie,
                    subtitle: track.subtitle || meta?.subtitle || '',
                });

                // 2. Add alternative versions returned by API
                for (const v of apiVersions) {
                    if (v && v.language && v.video_id) {
                        const langKey = v.language.toLowerCase();
                        if (!versionsMap.has(langKey)) {
                            versionsMap.set(langKey, {
                                language: v.language,
                                video_id: v.video_id,
                                title: v.title || rawTitle,
                                artist: v.artist || track.artist || '',
                                thumbnail: v.thumbnail || track.thumbnail || track.album_art || '',
                                duration: v.duration || track.duration || 0,
                                movie: v.movie || effectiveMovie,
                                subtitle: v.subtitle || '',
                            });
                        }
                    }
                }

                const allVersions = Array.from(versionsMap.values());
                // Cache the full group list against every video_id in the group so switching back/forth preserves all pills
                for (const v of allVersions) {
                    if (v.video_id) {
                        this._langVersionCache.set(v.video_id, allVersions);
                    }
                }
                this.currentLanguageVersions = allVersions;
                this.renderLangSwitcher(allVersions, resolvedCurrentLang, track);

            } catch (e) {
                console.debug('Language versions fetch failed:', e);
                this.renderLangSwitcher([], '', track);
            }
        }, 1200);
    },

    renderLangSwitcher(versions, currentLanguage, currentTrack) {
        const playerBar = document.getElementById('player-lang-switcher');
        const lyricsBar = document.getElementById('lyrics-lang-switcher');
        const sheetBar = document.getElementById('lyrics-sheet-lang-switcher');
        const sheetSection = document.getElementById('lyrics-sheet-lang-section');

        // Only show if at least 2 language options exist
        if (!versions || versions.length < 2) {
            if (playerBar) {
                playerBar.classList.add('hidden');
                playerBar.innerHTML = '';
            }
            if (lyricsBar) {
                lyricsBar.classList.add('hidden');
                lyricsBar.innerHTML = '';
            }
            if (sheetSection) {
                sheetSection.classList.add('hidden');
            }
            if (sheetBar) {
                sheetBar.innerHTML = '';
            }
            return;
        }

        const html = versions.map(v => {
            const isActive = v.language.toLowerCase() === (currentLanguage || '').toLowerCase();
            const trackTitle = v.title || currentTrack?.track_name || currentTrack?.title || '';
            const rawTrackMovie = currentTrack?.movie && currentTrack.movie.toLowerCase() !== (currentTrack?.track_name || currentTrack?.title || '').toLowerCase()
                ? currentTrack.movie
                : '';
            const trackMovie = v.movie || rawTrackMovie || '';
            const trackObj = {
                video_id: v.video_id,
                track_name: trackTitle,
                title: trackTitle,
                artist: v.artist || currentTrack?.artist || '',
                thumbnail: v.thumbnail || currentTrack?.thumbnail || currentTrack?.album_art || '',
                album_art: v.thumbnail || currentTrack?.thumbnail || currentTrack?.album_art || '',
                duration: v.duration || currentTrack?.duration || 0,
                movie: trackMovie,
                language: v.language,
                subtitle: v.subtitle || (trackMovie ? `${trackMovie} • ${v.language}` : `${v.artist || currentTrack?.artist || ''} • ${v.language}`),
            };
            const encoded = encodeURIComponent(JSON.stringify(trackObj));
            return `<button class="lang-pill${isActive ? ' active' : ''}"
                            onclick="event.stopPropagation(); Player.switchToLanguage('${escapeHtml(v.language)}', '${encoded}')"
                            title="Play in ${escapeHtml(v.language)}">${escapeHtml(v.language)}</button>`;
        }).join('');

        if (playerBar) {
            playerBar.innerHTML = html;
            playerBar.classList.remove('hidden');
        }
        if (lyricsBar) {
            lyricsBar.innerHTML = html;
            lyricsBar.classList.remove('hidden');
        }
        if (sheetBar) {
            sheetBar.innerHTML = html;
        }
        if (sheetSection) {
            sheetSection.classList.remove('hidden');
        }
    },

    async switchToLanguage(language, encodedTrack) {
        try {
            const track = JSON.parse(decodeURIComponent(encodedTrack));
            if (!track || !track.video_id) return;

            // If already playing this track ID, don't restart
            if (this.currentTrack?.video_id === track.video_id) {
                return;
            }

            // Immediately mark active pill across all switchers
            document.querySelectorAll('.lang-pill').forEach(btn => {
                if (btn.textContent.trim().toLowerCase() === language.toLowerCase()) {
                    btn.classList.add('active');
                } else {
                    btn.classList.remove('active');
                }
            });

            await this.play(track);
            showToast(`Playing ${language} version`, 'info');

            // Re-render switcher to update active state & payloads
            if (this.currentLanguageVersions && this.currentLanguageVersions.length > 1) {
                this.renderLangSwitcher(this.currentLanguageVersions, language, track);
            }
        } catch (e) {
            console.debug('switchToLanguage error:', e);
        }
    },


    togglePlay() {
        this._unlocked = true;
        if (typeof AudioDSP !== 'undefined' && AudioDSP.ctx && AudioDSP.ctx.state === 'suspended') {
            AudioDSP.ctx.resume().catch(() => {});
        }

        if (this.activeEngine === 'native' && this._hasNativePlayer()) {
            if (this.isPlaying) {
                window.WaveNativePlayer.pause();
                this.isPlaying = false;
                this.onPlayState(false);
            } else if (this.currentTrack) {
                if (this._pausedPreloadTrackId === (this.currentTrack.video_id || this.currentTrack.id)) {
                    this.play(this.currentTrack);
                } else {
                    window.WaveNativePlayer.resume();
                    this.isPlaying = true;
                    this.onPlayState(true);
                }
            }
            return;
        }

        if (this.activeEngine === 'cast' && typeof CastManager !== 'undefined' && CastManager.isCasting()) {
            CastManager.togglePlay();
            return;
        }

        if (this.activeEngine === 'musickit' && typeof MusicKitEngine !== 'undefined') {
            if (this.isPlaying) {
                MusicKitEngine.pause();
                this.isPlaying = false;
                this.onPlayState(false);
            } else {
                MusicKitEngine.resume();
                this.isPlaying = true;
                this.onPlayState(true);
            }
            return;
        }

        if (this.activeEngine === 'yt') {
            // Use actual YouTube IFrame ground-truth state so an autoplay-blocked player
            // starts immediately on the FIRST Play click instead of wasting a click on pause()
            const ytPlaying = YTBridge.isActuallyPlaying();
            if (ytPlaying) {
                YTBridge.pause();
                this.isPlaying = false;
                this.onPlayState(false);
            } else {
                YTBridge.resume();
                this.isPlaying = true;
                this.onPlayState(true);
            }
            return;
        }

        if (!this.audio.src || this.audio.error || this.audio.networkState === 3) {
            if (this.queue.length > 0) {
                this.play(this.queue[this.queueIndex || 0]);
            } else if (this.currentTrack) {
                this.play(this.currentTrack);
            } else if (typeof AppState !== 'undefined' && AppState.searchResults && AppState.searchResults.length > 0) {
                this.play(AppState.searchResults[0]);
            } else if (typeof AppState !== 'undefined' && AppState.recentlyPlayed && AppState.recentlyPlayed.length > 0) {
                this.play(AppState.recentlyPlayed[0]);
            } else if (typeof AppState !== 'undefined' && AppState.homeFeed) {
                const firstFeedTrack = AppState.homeFeed.mood_mix?.[0] || AppState.homeFeed.trending?.[0] || AppState.homeFeed.for_you?.[0];
                if (firstFeedTrack) this.play(firstFeedTrack);
            }
            return;
        }

        // Native audio paused state is the single source of truth
        const isPaused = this.audio.paused;
        if (isPaused) {
            const curTrackId = this.currentTrack?.video_id || this.currentTrack?.id;
            if (this._isMobile && this.currentTrack && this._pausedPreloadTrackId === curTrackId && this.audio.readyState < 2) {
                this._pausedPreloadTrackId = null;
                this.play(this.currentTrack);
                return;
            }
            this._pausedPreloadTrackId = null;
            this._streamRetryTrackId = null;
            if (typeof AudioDSP !== 'undefined' && (!AudioDSP.isMobile || AudioDSP.siug?.enabled)) {
                AudioDSP.attachDeck(this.audio, Boolean(AudioDSP.siug?.enabled));
                if (AudioDSP.ctx && AudioDSP.ctx.state === 'suspended') {
                    AudioDSP.ctx.resume().catch(() => {});
                }
            }
            if (this.audio.readyState < 3) {
                this.setLoadingState(true);
            }
            if (this.audio.readyState < 2 && this.currentTrack) {
                this._currentLoadingId = curTrackId;
                const activeSrc = this.audio.getAttribute('src') || this.audio.src;
                this._startStreamWatchdog(
                    this.currentTrack,
                    null,
                    activeSrc,
                    this._isYouTubeStreamTrack(this.currentTrack)
                );
            }
            const playPromise = this.audio.play();
            if (playPromise !== undefined) {
                playPromise.then(() => {
                    this._clearStreamWatchdog();
                    this._streamRetryTrackId = null;
                    this._currentLoadingId = null;
                    if (this.audio.readyState >= 2) {
                        this.setLoadingState(false);
                    }
                    this.isPlaying = true;
                    this.onPlayState(true);
                    this._syncSiugVocalPlayback(true);
                }).catch((err) => {
                    if (err && err.name === 'AbortError' && this._streamRetryTrackId === curTrackId) {
                        return;
                    }
                    this._clearStreamWatchdog();
                    this._currentLoadingId = null;
                    if (err && err.name === 'NotAllowedError') {
                        this.setLoadingState(false);
                        this.isPlaying = false;
                        this.onPlayState(false);
                        return;
                    }
                    console.warn('Audio play error, falling back to YTBridge:', err);
                    if (this.currentTrack) {
                        this.playViaYTBridge(this.currentTrack);
                    } else {
                        this.setLoadingState(false);
                    }
                });
            } else {
                this._clearStreamWatchdog();
                this._currentLoadingId = null;
                this.setLoadingState(false);
                this.isPlaying = true;
                this.onPlayState(true);
                this._syncSiugVocalPlayback(true);
            }
        } else {
            this._clearStreamWatchdog();
            this._streamRetryTrackId = null;
            this._currentLoadingId = null;
            this.setLoadingState(false);
            this.audio.pause();
            if (this._siugVocalAudio && !this._siugVocalAudio.paused) {
                try { this._siugVocalAudio.pause(); } catch (e) {}
            }
            this.isPlaying = false;
            this.onPlayState(false);
        }
    },

    async next() {
        if (this.queue.length === 0 && !this.currentTrack && this._forwardHistory.length === 0) return;

        // If user stepped back via previous(), step forward through exact forward history first
        while (this._forwardHistory.length > 0) {
            const fwdEntry = this._forwardHistory.pop();
            if (fwdEntry && fwdEntry.track && fwdEntry.track.video_id &&
                fwdEntry.track.video_id !== this.currentTrack?.video_id) {
                const idxInQueue = this.queue.findIndex(t => t && (t.video_id || t.id) === fwdEntry.track.video_id);
                if (idxInQueue !== -1) {
                    this.queueIndex = idxInQueue;
                }
                this.play(fwdEntry.track, { fromForward: true });
                this.renderQueue();
                return;
            }
        }

        if (this.shuffleEnabled && this.queue.length > 1) {
            const nextIdx = this._getUpcomingQueueIndex(true);
            const nextTrack = nextIdx >= 0 ? this.queue[nextIdx] : null;
            this._nextShuffledIndex = -1;
            if (nextTrack && this._activatePrebufferedDeck(nextIdx, nextTrack)) {
                return;
            }
            if (nextTrack) {
                this.queueIndex = nextIdx;
                this.play(nextTrack);
                this.checkAndPrefetchRadio(nextTrack);
            }
            return;
        }

        // Advance in current queue if tracks exist
        if (this.queueIndex + 1 < this.queue.length) {
            const nextIdx = this.queueIndex + 1;
            const nextTrack = this.queue[nextIdx];
            if (this._activatePrebufferedDeck(nextIdx, nextTrack)) {
                return;
            }
            this.queueIndex = nextIdx;
            this.play(nextTrack);
            this.checkAndPrefetchRadio(nextTrack);
            return;
        }

        if (this.repeatMode === 'all' && this.queue.length > 0) {
            const nextTrack = this.queue[0];
            if (this._activatePrebufferedDeck(0, nextTrack)) {
                return;
            }
            this.queueIndex = 0;
            this.play(nextTrack);
            return;
        }

        // Infinite Auto-Play: Fetch more similar radio tracks immediately if queue is at the end
        if (this.currentTrack && !this.currentTrack.isLocal) {
            try {
                showToast('Finding next similar song...', 'info');
                await this.checkAndPrefetchRadio(this.currentTrack, true);
                if (this.queueIndex + 1 < this.queue.length) {
                    this.queueIndex++;
                    this.play(this.queue[this.queueIndex]);
                    return;
                }
            } catch (e) {
                console.debug('Autoplay fallback error:', e);
            }
        }
    },

    previous() {
        if (this.activeEngine === 'native' && this._hasNativePlayer()) {
            if ((this._nativeState?.currentTime || 0) > 3) {
                window.WaveNativePlayer.seek(0);
                return;
            }
        } else if (this.activeEngine === 'cast' && typeof CastManager !== 'undefined' && CastManager.isCasting()) {
            if ((CastManager.remoteState.position || 0) > 3) {
                CastManager.seekToSeconds(0);
                return;
            }
        } else if (this.activeEngine === 'musickit' && typeof MusicKitEngine !== 'undefined') {
            if (MusicKitEngine.getCurrentTime() > 3) {
                MusicKitEngine.seekTo(0);
                return;
            }
        } else if (this.activeEngine === 'yt') {
            const cur = YTBridge.player?.getCurrentTime ? YTBridge.player.getCurrentTime() : 0;
            if (cur > 3) {
                YTBridge.seekTo(0);
                return;
            }
        } else if (this.audio && !isNaN(this.audio.currentTime) && this.audio.currentTime > 3) {
            this.audio.currentTime = 0;
            return;
        }

        // Play the exact track that was played before the current track
        while (this._playHistory.length > 0) {
            const prevEntry = this._playHistory.pop();
            if (prevEntry && prevEntry.track && prevEntry.track.video_id &&
                prevEntry.track.video_id !== this.currentTrack?.video_id) {
                if (this.currentTrack) {
                    this._forwardHistory.push({
                        track: { ...this.currentTrack },
                        queueIndex: this.queueIndex,
                    });
                    if (this._forwardHistory.length > 50) {
                        this._forwardHistory.shift();
                    }
                }
                const idxInQueue = this.queue.findIndex(t => t && (t.video_id || t.id) === prevEntry.track.video_id);
                if (idxInQueue !== -1) {
                    this.queueIndex = idxInQueue;
                }
                this.play(prevEntry.track, { fromHistory: true });
                this.renderQueue();
                return;
            }
        }

        // Fallback to stepping backward in the current queue if no prior playback history exists
        if (this.queueIndex > 0) {
            if (this.currentTrack) {
                this._forwardHistory.push({
                    track: { ...this.currentTrack },
                    queueIndex: this.queueIndex,
                });
                if (this._forwardHistory.length > 50) {
                    this._forwardHistory.shift();
                }
            }
            this.queueIndex--;
            this.play(this.queue[this.queueIndex], { fromHistory: true });
            this.renderQueue();
        }
    },

    seekTo(percent) {
        if (this.activeEngine === 'native' && this._hasNativePlayer()) {
            const dur = this.getEffectiveDuration();
            if (dur > 0) {
                window.WaveNativePlayer.seek(percent * dur);
            }
            return;
        }
        if (this.activeEngine === 'cast' && typeof CastManager !== 'undefined' && CastManager.isCasting()) {
            const dur = CastManager.remoteState.duration || this.currentTrack?.duration || 0;
            if (dur > 0) {
                CastManager.seekToSeconds(percent * dur);
            }
            return;
        }
        if (this.activeEngine === 'musickit' && typeof MusicKitEngine !== 'undefined') {
            const dur = MusicKitEngine.getDuration() || this.currentTrack?.duration || 0;
            if (dur > 0) {
                MusicKitEngine.seekTo(percent * dur);
            }
            return;
        }
        if (this.activeEngine === 'yt') {
            const dur = YTBridge.player?.getDuration ? YTBridge.player.getDuration() : (this.currentTrack?.duration || 0);
            if (dur > 0) {
                YTBridge.seekTo(percent * dur);
            }
            return;
        }
        const dur = this.getEffectiveDuration();
        if (dur > 0) {
            this.seekToSeconds(percent * dur);
        }
    },

    seekToSeconds(seconds) {
        if (this.activeEngine === 'native' && this._hasNativePlayer()) {
            window.WaveNativePlayer.seek(seconds);
            if (typeof PairManager !== 'undefined' && PairManager.isSender()) {
                PairManager.notifySenderStateChange(this.currentTrack, this.isPlaying, seconds);
            }
            return;
        }
        if (this.activeEngine === 'cast' && typeof CastManager !== 'undefined' && CastManager.isCasting()) {
            CastManager.seekToSeconds(seconds);
            return;
        }
        if (this.activeEngine === 'musickit' && typeof MusicKitEngine !== 'undefined') {
            MusicKitEngine.seekTo(seconds);
            return;
        }
        if (this.activeEngine === 'yt') {
            YTBridge.seekTo(seconds);
            if (typeof PairManager !== 'undefined' && PairManager.isSender()) {
                PairManager.notifySenderStateChange(this.currentTrack, this.isPlaying, seconds);
            }
            return;
        }
        if (this.audio) {
            if (this._siugState?.mode === 'ai_preview') {
                const ps = this._siugState.previewStart || 0;
                const pe = this._siugState.previewEnd || 0;
                if (seconds < ps || seconds >= pe - 0.5) {
                    // Outside preview window -> smoothly hand back to original stream (Instant DSP) until full AI ready
                    const orig = this._siugState.originalSrc;
                    const wasPlaying = this.isPlaying || !this.audio.paused;
                    this._siugState.mode = 'dsp';
                    this._siugState.stemOffset = 0;
                    if (this._siugVocalAudio) {
                        try { this._siugVocalAudio.pause(); this._siugVocalAudio.removeAttribute('src'); } catch (e) {}
                    }
                    if (typeof AudioDSP !== 'undefined' && typeof AudioDSP.setSiugStemBypass === 'function') {
                        AudioDSP.setSiugStemBypass(false);
                    }
                    if (orig) this._swapDeckStream(orig, seconds, wasPlaying);
                    this.updateSiugStatusUI();
                    return;
                }
                const deckT = Math.max(0, seconds - ps);
                this.audio.currentTime = deckT;
                this._syncSiugVocalPlayback(true);
                return;
            }
            this.audio.currentTime = seconds;
            this._syncSiugVocalPlayback(true);
        }
        if (typeof PairManager !== 'undefined' && PairManager.isSender()) {
            PairManager.notifySenderStateChange(this.currentTrack, this.isPlaying, seconds);
        }
    },

    seekRelative(seconds) {
        if (this.activeEngine === 'native' && this._hasNativePlayer()) {
            const cur = this.getEffectiveTime();
            const dur = this.getEffectiveDuration();
            window.WaveNativePlayer.seek(Math.max(0, Math.min(dur || (cur + seconds), cur + seconds)));
            return;
        }
        if (this.activeEngine === 'cast' && typeof CastManager !== 'undefined' && CastManager.isCasting()) {
            const cur = CastManager.remoteState.position || 0;
            const dur = CastManager.remoteState.duration || this.currentTrack?.duration || 0;
            CastManager.seekToSeconds(Math.max(0, Math.min(dur || (cur + seconds), cur + seconds)));
            return;
        }
        if (this.activeEngine === 'musickit' && typeof MusicKitEngine !== 'undefined') {
            const cur = MusicKitEngine.getCurrentTime();
            const dur = MusicKitEngine.getDuration() || this.currentTrack?.duration || 0;
            MusicKitEngine.seekTo(Math.max(0, Math.min(dur || (cur + seconds), cur + seconds)));
            return;
        }
        if (this.activeEngine === 'yt') {
            const cur = YTBridge.player?.getCurrentTime ? YTBridge.player.getCurrentTime() : 0;
            const dur = YTBridge.player?.getDuration ? YTBridge.player.getDuration() : (this.currentTrack?.duration || 0);
            YTBridge.seekTo(Math.max(0, Math.min(dur, cur + seconds)));
            return;
        }
        const dur = this.getEffectiveDuration();
        if (dur > 0) {
            const cur = this.getEffectiveTime();
            this.seekToSeconds(Math.max(0, Math.min(dur, cur + seconds)));
        }
    },

    // ============================================
    // Infinite Auto-Play Radio Pre-Fetcher
    // ============================================

    _normalizeSongIdentity(track) {
        if (!track) return '';
        let raw = String(track.track_name || track.title || '').trim();
        if (!raw) return '';
        const artist = String(track.artist || track.channel || track.uploader || '').trim().toLowerCase();
        if (raw.includes(' - ') && artist) {
            const parts = raw.split(' - ');
            const left = (parts[0] || '').trim().toLowerCase();
            if (left && (artist.includes(left) || left.includes(artist))) {
                raw = parts.slice(1).join(' - ').trim();
            }
        }
        let s = typeof cleanSpotifyTitle === 'function' ? cleanSpotifyTitle(raw) : raw;
        s = s
            .replace(/\((?:feat|ft|with)\.?[^)]*\)/gi, '')
            .replace(/\[(?:feat|ft|with)\.?[^\]]*\]/gi, '')
            .replace(/\b(?:telugu|tamil|hindi|malayalam|kannada|punjabi|english|bengali|marathi|gujarati|bhojpuri)\b/gi, '')
            .replace(/\b(?:remix|acoustic|live|unplugged|instrumental|karaoke|cover|slowed|reverb|lofi|lo-fi|radio\s*edit|extended(?:\s*mix)?|8d|3d|version|deluxe(?:\s*edition)?|remastered|remaster|edit|mix|mashup|reprise|session|demo|clean|explicit)\b/gi, '')
            .toLowerCase()
            .replace(/[^a-z0-9\s]/g, ' ')
            .replace(/\s+/g, ' ')
            .trim();
        return s;
    },

    _isSameSongIdentity(trackA, trackB) {
        const na = typeof trackA === 'string' ? trackA : this._normalizeSongIdentity(trackA);
        const nb = typeof trackB === 'string' ? trackB : this._normalizeSongIdentity(trackB);
        if (!na || !nb) return false;
        if (na === nb || na.replace(/\s+/g, '') === nb.replace(/\s+/g, '')) return true;
        const shorter = na.length <= nb.length ? na : nb;
        const longer = na.length <= nb.length ? nb : na;
        if (shorter.length >= 8 || (shorter.length >= 6 && shorter.includes(' '))) {
            const escaped = shorter.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
            if (new RegExp(`\\b${escaped}\\b`, 'i').test(longer)) return true;
        }
        return false;
    },

    _matchesRadioLanguage(track, targetLang) {
        const target = String(targetLang || '').trim().toLowerCase();
        if (!target) return true;
        const title = String(track.title || track.track_name || '');
        const artist = String(track.artist || track.channel || '');
        const subtitle = String(track.subtitle || '');
        const combined = `${title} ${artist} ${subtitle}`;

        const badScripts = {
            telugu: /[\u0900-\u0BFF\u0C80-\u0D7F\u4e00-\u9fff\u0400-\u04ff\u0600-\u06ff]/,
            hindi: /[\u0B80-\u0D7F\u0A00-\u0A7F\u4e00-\u9fff\u0400-\u04ff]/,
            tamil: /[\u0900-\u0B7F\u0C00-\u0D7F\u4e00-\u9fff\u0400-\u04ff\u0600-\u06ff]/,
            punjabi: /[\u0900-\u09FF\u0B80-\u0D7F\u4e00-\u9fff\u0400-\u04ff]/,
            english: /[\u0900-\u0D7F\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7a3\u0400-\u04ff\u0600-\u06ff\u0e00-\u0e7f]/,
        };
        if (badScripts[target] && badScripts[target].test(combined)) {
            return false;
        }
        const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : null;
        const tLang = String(track.language || meta?.language || '').trim().toLowerCase();
        if (tLang && tLang !== target) {
            return false;
        }
        return true;
    },

    async checkAndPrefetchRadio(currentTrack, force = false) {
        if (!currentTrack) currentTrack = this.currentTrack;
        if (!currentTrack || currentTrack.isLocal || !currentTrack.video_id) return;

        const remaining = this.queue.length - (this.queueIndex + 1);
        if (!force && remaining >= 4) return;
        if (this.isAutoFetchingRadio && this._radioTargetVideoId === currentTrack.video_id && !force) return;

        const reqSeq = ++this._radioRequestSeq;
        const targetVid = currentTrack.video_id;
        this._radioTargetVideoId = targetVid;
        this.isAutoFetchingRadio = true;

        try {
            const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(currentTrack) : null;
            const title = encodeURIComponent(meta?.title || currentTrack.track_name || currentTrack.title || '');
            const artist = encodeURIComponent(meta?.artist || currentTrack.artist || '');
            const movie = encodeURIComponent(meta?.movie || currentTrack.movie || '');
            const rawLang = String(this._radioLanguageLock || currentTrack.language || meta?.language || '').trim();
            const lang = encodeURIComponent(rawLang);

            const exclIdSet = new Set(this.queue.map(t => t && (t.video_id || t.id)).filter(Boolean));
            if (this.playedSessionIds) {
                this.playedSessionIds.forEach(id => exclIdSet.add(id));
            }
            const excludeIds = encodeURIComponent(Array.from(exclIdSet).slice(-40).join(','));

            const exclTitleSet = new Set();
            this.queue.forEach(t => {
                const k = this._normalizeSongIdentity(t);
                if (k) exclTitleSet.add(k);
            });
            if (this.playedSessionTitles) {
                this.playedSessionTitles.forEach(k => exclTitleSet.add(k));
            }
            const seedTitleKey = this._normalizeSongIdentity(currentTrack);
            if (seedTitleKey) exclTitleSet.add(seedTitleKey);
            const excludeTitles = encodeURIComponent(Array.from(exclTitleSet).slice(-30).join('||'));

            const data = await API.get(
                `/api/recommendations/radio?video_id=${encodeURIComponent(targetVid)}&title=${title}&artist=${artist}&movie=${movie}&language=${lang}&exclude_ids=${excludeIds}&exclude_titles=${excludeTitles}&limit=12`
            );

            // Abort if queue/track changed while radio request was in flight
            if (reqSeq !== this._radioRequestSeq) return;
            if (this.currentTrack && this.currentTrack.video_id && this.currentTrack.video_id !== targetVid) return;

            if (data && Array.isArray(data.tracks) && data.tracks.length > 0) {
                const existingIds = new Set(this.queue.map(t => t && (t.video_id || t.id)).filter(Boolean));
                if (this.playedSessionIds) {
                    this.playedSessionIds.forEach(id => existingIds.add(id));
                }

                const existingTitleKeys = [];
                this.queue.forEach(t => {
                    const k = this._normalizeSongIdentity(t);
                    if (k) existingTitleKeys.push(k);
                });
                if (this.playedSessionTitles) {
                    this.playedSessionTitles.forEach(k => existingTitleKeys.push(k));
                }
                if (seedTitleKey && !existingTitleKeys.includes(seedTitleKey)) {
                    existingTitleKeys.push(seedTitleKey);
                }

                const effectiveLang = rawLang || String(data.language || '').trim();
                const acceptedTitleKeys = [...existingTitleKeys];

                const newTracks = data.tracks
                    .filter(t => {
                        if (!t || !t.video_id) return false;
                        if (existingIds.has(t.video_id)) return false;
                        const dur = parseInt(t.duration, 10) || 0;
                        if (dur > 360 || (dur > 0 && dur < 45)) return false;
                        if (t.track_type === 'playlist') return false;
                        const lowTitle = (t.title || t.track_name || '').toLowerCase();
                        if (['jukebox', 'all songs', 'full album', 'full movie', 'movie scenes', 'compilation', 'non stop', 'nonstop'].some(k => lowTitle.includes(k))) {
                            return false;
                        }
                        if (effectiveLang && !this._matchesRadioLanguage(t, effectiveLang)) {
                            return false;
                        }
                        const candKey = this._normalizeSongIdentity(t);
                        if (candKey && acceptedTitleKeys.some(ex => this._isSameSongIdentity(candKey, ex))) {
                            return false;
                        }
                        existingIds.add(t.video_id);
                        if (candKey) acceptedTitleKeys.push(candKey);
                        return true;
                    })
                    .map(t => ({
                        ...t,
                        language: t.language || effectiveLang || '',
                        isAutoPlaySuggested: true,
                        vibe_reason: t.vibe_reason || 'Similar Vibe',
                    }));

                if (newTracks.length > 0) {
                    this.queue.push(...newTracks);
                    this.renderQueue();
                    if (typeof CastManager !== 'undefined' && CastManager.isCasting() && typeof CastManager.syncQueue === 'function') {
                        CastManager.syncQueue();
                    }
                    if (this.isPlaying) {
                        this.prebufferNextTrack();
                    }
                    console.info(`✨ Auto-queued ${newTracks.length} similar tracks for continuous play.`);
                }
            }
        } catch (e) {
            console.debug('Radio prefetch failed:', e);
        } finally {
            if (reqSeq === this._radioRequestSeq) {
                this.isAutoFetchingRadio = false;
            }
        }
    },

    // ============================================
    // Persistent History
    // ============================================

    saveToLocalHistory(track) {
        try {
            const storageKey = typeof getRecentlyPlayedStorageKey === 'function'
                ? getRecentlyPlayedStorageKey()
                : 'wave_recently_played_guest';
            const raw = localStorage.getItem(storageKey);
            let list = raw ? JSON.parse(raw) : [];

            list = list.filter(t => t.video_id !== track.video_id);

            // Snapshot fully-resolved display metadata NOW, while AppState.lastSearchQuery is correct
            const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : null;

            list.unshift({
                video_id: track.video_id,
                title: (meta?.title) || track.track_name || track.title || '',
                track_name: (meta?.title) || track.track_name || track.title || '',
                artist: (meta?.artist) || (/^unknown(\s+artist)?$/i.test(String(track.artist || '').trim()) ? '' : (track.artist || '')),
                thumbnail: track.thumbnail || track.album_art || '',
                album_art: track.thumbnail || track.album_art || '',
                duration: parseInt(track.duration, 10) || 0,
                // Snapshot resolved display metadata - these are frozen so re-render never re-parses
                movie: (meta?.movie) || track.movie || '',
                language: (meta?.language) || track.language || '',
                subtitle: (meta?.subtitle) || track.subtitle || '',
                played_at: new Date().toISOString(),
            });

            list = list.slice(0, 30);
            localStorage.setItem(storageKey, JSON.stringify(list));
        } catch (e) {
            console.debug('Failed to save local history:', e);
        }
    },

    // ============================================
    // Queue
    // ============================================

    setQueue(tracks, startIndex = 0, options = {}) {
        this._radioLanguageLock = (options && typeof options.radioLanguageLock === 'string')
            ? options.radioLanguageLock.trim()
            : '';
        this._radioRequestSeq = (this._radioRequestSeq || 0) + 1;
        this.isAutoFetchingRadio = false;

        this.queue = (tracks || []).map(t => {
            if (!t) return t;
            const tid = t.id || t.video_id;
            return {
                ...t,
                video_id: t.video_id || tid,
                id: t.id || tid,
                thumbnail: this._getProfessionalArtUrl(t),
            };
        });
        this.queueIndex = startIndex;
        this._nextShuffledIndex = -1;
        this.renderQueue();
        if (this.queue[startIndex]) {
            this.checkAndPrefetchRadio(this.queue[startIndex]);
        }
        const upcoming = this.queue.slice(startIndex + 1, startIndex + 4);
        if (upcoming.length > 0) {
            this.prewarmStreams(upcoming);
        }
        if (this.isPlaying) {
            this.prebufferNextTrack();
        }
        if (this.currentTrack) {
            this.savePlaybackState();
        }
    },

    addToQueue(track) {
        // Insert right after user-queued items, before auto-play items
        let insertIndex = this.queue.length;
        for (let i = this.queueIndex + 1; i < this.queue.length; i++) {
            if (this.queue[i].isAutoPlaySuggested) {
                insertIndex = i;
                break;
            }
        }
        track.isAutoPlaySuggested = false;
        this.queue.splice(insertIndex, 0, track);
        this.renderQueue();
        if (track && !track.isLocal) {
            this.prewarmStreams([track]);
        }
        if (this.currentTrack) {
            this.savePlaybackState();
        }
    },

    clearQueue() {
        const current = this.queue[this.queueIndex];
        this.queue = current ? [current] : [];
        this.queueIndex = 0;
        this.renderQueue();
        showToast('Queue refreshed with smart recommendations', 'info');
        if (this.currentTrack) {
            this.savePlaybackState();
        }
        if (current) {
            this.checkAndPrefetchRadio(current, true);
        }
    },

    playFromQueue(index) {
        if (index < 0 || index >= this.queue.length) return;
        this.queueIndex = index;
        this.play(this.queue[index]);
        this.renderQueue();
    },

    renderQueue() {
        const container = document.getElementById('queue-list');
        if (!container) return;

        if (this.queue.length === 0) {
            container.innerHTML = `
                <div class="empty-state">
                    <i data-lucide="list-music"></i>
                    <p>Your queue is empty. Click any song to start playing.</p>
                </div>
            `;
            safeCreateIcons({ nodes: [container] });
            return;
        }

        const nowPlayingTrack = this.currentTrack || this.queue[this.queueIndex];
        const upNextUser = [];
        const autoPlayTracks = [];

        for (let i = this.queueIndex + 1; i < this.queue.length; i++) {
            const t = this.queue[i];
            if (t.isAutoPlaySuggested) {
                autoPlayTracks.push({ track: t, index: i });
            } else {
                upNextUser.push({ track: t, index: i });
            }
        }

        const renderTrackRow = (track, i, isNowPlaying = false) => {
            const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : {
                title: track.track_name || track.title || '',
                movie: track.movie || '',
                language: track.language || '',
                artist: /^unknown(\s+artist)?$/i.test(String(track.artist || '').trim()) ? '' : (track.artist || ''),
                subtitle: /^unknown(\s+artist)?$/i.test(String(track.subtitle || track.artist || '').trim()) ? '' : (track.subtitle || track.artist || '')
            };
            const name = escapeHtml(meta.title);
            const movie = escapeHtml(meta.movie);
            const language = escapeHtml(meta.language);
            const artist = escapeHtml(meta.artist);

            const subtitleHtml = meta.movie ? `
                <span class="track-movie">${movie}</span>
                ${language ? `<span class="track-lang-dot">•</span><span class="track-lang-text">${language}</span>` : ''}
            ` : (meta.language ? `
                <span class="track-movie">${artist}</span>
                <span class="track-lang-dot">•</span><span class="track-lang-text">${language}</span>
            ` : `
                <span class="track-movie">${artist}</span>
            `);

            return `
            <div class="track-row ${isNowPlaying ? 'playing' : ''}"
                 onclick="Player.playFromQueue(${i});">
                <div class="track-row-art${this._getProfessionalArtUrl(track) ? '' : ' no-art'}">
                    <img src="${escapeHtml(this._getProfessionalArtUrl(track))}"
                         alt="" loading="lazy" referrerpolicy="no-referrer"
                         onerror="this.style.display='none';this.parentElement?.classList.add('no-art');">
                </div>
                <div class="track-row-info">
                    <div class="track-row-title">${name}</div>
                    <div class="track-row-artist">${subtitleHtml}</div>
                </div>
                <div class="track-row-duration">${formatDuration(track.duration)}</div>
            </div>
            `;
        };

        let html = '';

        // 1. Now Playing Section
        if (nowPlayingTrack) {
            html += `
                <div class="queue-section-header">
                    <span class="queue-section-title">Now Playing</span>
                </div>
                ${renderTrackRow(nowPlayingTrack, this.queueIndex, true)}
            `;
        }

        // 2. Up Next (User Added) Section
        if (upNextUser.length > 0) {
            html += `
                <div class="queue-section-header">
                    <span class="queue-section-title">Next in Queue</span>
                    <span class="badge">${upNextUser.length} track${upNextUser.length > 1 ? 's' : ''}</span>
                </div>
                ${upNextUser.map(item => renderTrackRow(item.track, item.index, false)).join('')}
            `;
        }

        // 3. Similar Vibes Section (Clean, simple, no badges or icons)
        if (autoPlayTracks.length > 0) {
            html += `
                <div class="queue-section-header">
                    <span class="queue-section-title">Similar Vibes</span>
                </div>
                ${autoPlayTracks.map(item => renderTrackRow(item.track, item.index, false)).join('')}
            `;
        }

        container.innerHTML = html;
        safeCreateIcons({ nodes: [container] });
    },

    // ============================================
    // Volume
    // ============================================

    setVolume(value) {
        this.volume = Math.max(0, Math.min(100, value));
        this.audio.volume = this.volume / 100;
        if (this._standbyAudio) this._standbyAudio.volume = this.volume / 100;
        this._syncSiugVocalVolume();
        if (this._hasNativePlayer()) {
            window.WaveNativePlayer.setVolume(this.volume / 100);
        }
        YTBridge.setVolume(this.volume);
        if (typeof MusicKitEngine !== 'undefined') {
            MusicKitEngine.setVolume(this.volume / 100);
        }
        if (this.activeEngine === 'cast' && typeof CastManager !== 'undefined' && CastManager.isCasting()) {
            CastManager.setVolume(this.volume);
        }
        localStorage.setItem('wave_volume', this.volume);
        this.updateVolumeIcon();
    },

    adjustVolume(delta) {
        this.setVolume(this.volume + delta);
        if (this.elements.volumeSlider) {
            this.elements.volumeSlider.value = this.volume;
        }
    },

    toggleMute() {
        if (this.audio.volume > 0 || (YTBridge.player?.getVolume && YTBridge.player.getVolume() > 0)) {
            this._prevVol = this.volume;
            this.setVolume(0);
        } else {
            this.setVolume(this._prevVol || 80);
        }
        if (this.elements.volumeSlider) {
            this.elements.volumeSlider.value = this.volume;
        }
    },

    updateVolumeIcon() {
        const btn = this.elements.volumeBtn;
        if (!btn) return;

        let iconName = 'volume-2';
        if (this.volume === 0) iconName = 'volume-x';
        else if (this.volume < 50) iconName = 'volume-1';

        btn.innerHTML = `<i data-lucide="${iconName}"></i>`;
        safeCreateIcons({ nodes: [btn] });
    },

    // ============================================
    // Shuffle & Repeat
    // ============================================

    toggleShuffle() {
        this.shuffleEnabled = !this.shuffleEnabled;
        this._nextShuffledIndex = -1;
        this.elements.shuffleBtn?.classList.toggle('active', this.shuffleEnabled);
        showToast(this.shuffleEnabled ? 'Shuffle on' : 'Shuffle off', 'info');
        if (this.isPlaying) {
            this.prebufferNextTrack();
        }
        this.savePlaybackState();
    },

    toggleRepeat() {
        const modes = ['off', 'all', 'one'];
        const idx = modes.indexOf(this.repeatMode);
        this.repeatMode = modes[(idx + 1) % modes.length];

        this.updateRepeatUI();

        if (typeof CastManager !== 'undefined' && CastManager.isCasting() && typeof CastManager.syncRepeatMode === 'function') {
            CastManager.syncRepeatMode(this.repeatMode);
        }

        const labels = { off: 'Repeat off', all: 'Repeat all', one: 'Repeat one' };
        showToast(labels[this.repeatMode], 'info');
        this.savePlaybackState();
    },

    updateRepeatUI() {
        const isOff = this.repeatMode === 'off';
        const isOne = this.repeatMode === 'one';

        const btn = this.elements.repeatBtn;
        if (btn) {
            btn.classList.toggle('active', !isOff);
            btn.classList.toggle('repeat-one', isOne);
        }

        const lyricsBtn = this.elements.lyricsRepeatBtn;
        if (lyricsBtn) {
            lyricsBtn.classList.toggle('active', !isOff);
            lyricsBtn.classList.toggle('repeat-one', isOne);
        }

        this.updateMoreSheetToggles();
    },

    // ============================================
    // Likes
    // ============================================

    async toggleLike() {
        if (!this.currentTrack) return;
        if (typeof Library !== 'undefined') {
            await Library.toggleLike(this.currentTrack.video_id, this.currentTrack);
        }
    },

    checkLikeStatus(videoId) {
        if (!videoId) return;
        const isLiked = typeof Library !== 'undefined' ? Library.isLiked(videoId) : false;
        if (typeof Library !== 'undefined') {
            Library.updateLikeUI(videoId, isLiked);
        }
        if (this.elements.lyricsLikeBtn) {
            this.elements.lyricsLikeBtn.classList.toggle('active', isLiked);
            this.elements.lyricsLikeBtn.innerHTML = `<i data-lucide="heart" ${isLiked ? 'style="fill: currentColor;"' : ''}></i>`;
            safeCreateIcons({ nodes: [this.elements.lyricsLikeBtn] });
        }
    },

    // ============================================
    // Audio Events & State Toggles
    // ============================================

    onTimeUpdate() {
        if (this.activeEngine === 'yt') return;

        if (this.activeEngine === 'musickit' && typeof MusicKitEngine !== 'undefined') {
            const cur = MusicKitEngine.getCurrentTime();
            const dur = MusicKitEngine.getDuration() || this.currentTrack?.duration || 0;
            if (dur > 0) {
                const percent = (cur / dur) * 100;
                if (this.elements.progressFill) this.elements.progressFill.style.width = `${percent}%`;
                if (this.elements.lyricsProgressFill) this.elements.lyricsProgressFill.style.width = `${percent}%`;
                if (this.elements.timeCurrent) this.elements.timeCurrent.textContent = formatDuration(cur);
                if (this.elements.lyricsTimeCurrent) this.elements.lyricsTimeCurrent.textContent = formatDuration(cur);
                if (this.elements.timeDuration) this.elements.timeDuration.textContent = formatDuration(dur);
                if (this.elements.lyricsTimeDuration) this.elements.lyricsTimeDuration.textContent = formatDuration(dur);
                if (typeof Lyrics !== 'undefined') Lyrics.syncToTime(cur);
            }
            return;
        }

        const dur = this.getEffectiveDuration();
        const cur = this.getEffectiveTime();
        if (this.isLoading && this.activeEngine === 'audio' && this.audio && !this.audio.paused && cur > 0) {
            this.setLoadingState(false);
        }
        if (!dur) return;

        // Keep Siug dual-stem vocal guide lockstep synced
        this._syncSiugVocalPlayback(false);

        const percent = (cur / dur) * 100;
        if (this.elements.progressFill) {
            this.elements.progressFill.style.width = `${percent}%`;
        }
        if (this.elements.lyricsProgressFill) {
            this.elements.lyricsProgressFill.style.width = `${percent}%`;
        }

        if (this.elements.timeCurrent) {
            this.elements.timeCurrent.textContent = formatDuration(cur);
        }
        if (this.elements.lyricsTimeCurrent) {
            this.elements.lyricsTimeCurrent.textContent = formatDuration(cur);
        }

        if (typeof Lyrics !== 'undefined') {
            Lyrics.syncToTime(cur);
        }
        if (typeof PairManager !== 'undefined' && PairManager.isReceiver()) {
            PairManager.updateReceiverProgress(cur, dur);
        }

        // Pre-fetch next radio tracks when song is halfway through to ensure continuous lock-screen play
        if (dur > 0 && (cur / dur) > 0.45) {
            this.checkAndPrefetchRadio(this.currentTrack);
        }

        // Gapless pre-buffer of the next queue track 12s before current track ends
        const remaining = dur - cur;
        if (remaining > 0 && remaining <= 12 && this.repeatMode !== 'one') {
            this.prebufferNextTrack();
        }

        // Keep lock screen scrubber in sync with real-time playback
        if ('mediaSession' in navigator && 'setPositionState' in navigator.mediaSession && !isNaN(dur)) {
            try {
                navigator.mediaSession.setPositionState({
                    duration: dur,
                    playbackRate: this.audio.playbackRate || 1.0,
                    position: Math.min(cur, dur),
                });
            } catch (e) {}
        }
    },

    onYTTimeUpdate(currentTime, duration) {
        if (!duration || duration <= 0) return;

        const percent = (currentTime / duration) * 100;
        if (this.elements.progressFill) {
            this.elements.progressFill.style.width = `${percent}%`;
        }
        if (this.elements.lyricsProgressFill) {
            this.elements.lyricsProgressFill.style.width = `${percent}%`;
        }

        if (this.elements.timeCurrent) {
            this.elements.timeCurrent.textContent = formatDuration(currentTime);
        }
        if (this.elements.lyricsTimeCurrent) {
            this.elements.lyricsTimeCurrent.textContent = formatDuration(currentTime);
        }

        if (this.elements.timeDuration) {
            this.elements.timeDuration.textContent = formatDuration(duration);
        }
        if (this.elements.lyricsTimeDuration) {
            this.elements.lyricsTimeDuration.textContent = formatDuration(duration);
        }

        if (typeof Lyrics !== 'undefined') {
            Lyrics.syncToTime(currentTime);
        }
        if (typeof PairManager !== 'undefined' && PairManager.isReceiver()) {
            PairManager.updateReceiverProgress(currentTime, duration);
        }
    },

    onLoaded() {
        const dur = this.getEffectiveDuration();
        if (this.elements.timeDuration) {
            this.elements.timeDuration.textContent = formatDuration(dur);
        }
        if (this.elements.lyricsTimeDuration) {
            this.elements.lyricsTimeDuration.textContent = formatDuration(dur);
        }
        this.setupMediaSession();
        this.updatePositionState();
    },

    _getUpcomingQueueIndex(ensureShufflePick = true) {
        if (this.repeatMode === 'one' || this.queue.length === 0) return -1;
        if (this.shuffleEnabled && this.queue.length > 1) {
            if (
                this._nextShuffledIndex >= 0 &&
                this._nextShuffledIndex < this.queue.length &&
                this._nextShuffledIndex !== this.queueIndex
            ) {
                return this._nextShuffledIndex;
            }
            if (!ensureShufflePick) return -1;
            let randomIndex;
            do {
                randomIndex = Math.floor(Math.random() * this.queue.length);
            } while (randomIndex === this.queueIndex && this.queue.length > 1);
            this._nextShuffledIndex = randomIndex;
            return randomIndex;
        }
        if (this.queueIndex + 1 < this.queue.length) {
            return this.queueIndex + 1;
        }
        if (this.repeatMode === 'all' && this.queue.length > 0) {
            return 0;
        }
        return -1;
    },

    async prebufferNextTrack() {
        if (typeof Providers !== 'undefined' && Providers.gaplessEnabled === false) return;
        const nextIdx = this._getUpcomingQueueIndex(true);
        if (nextIdx < 0) return;

        const nextTrack = this.queue[nextIdx];
        await this.prebufferTrack(nextTrack);
    },

    async prebufferTrack(track) {
        if (!track) return;
        const nextId = track.id || track.video_id;
        if (!nextId || track.isLocal || nextId.startsWith('am_')) return;

        // On mobile browsers, keep the single gesture-unlocked <audio> deck active instead of
        // loading a standby element (prevents background NotAllowedError on iOS/Android lock screen);
        // keep server-side stream prewarm active so next-track starts instantaneously.
        if (this._isMobile || this.activeEngine !== 'audio') {
            this.prewarmStreams([track]);
            return;
        }
        if (!this._standbyAudio || this._prebufferedTrackId === nextId) return;

        this._prebufferedTrackId = nextId;
        try {
            const url = await this.buildStreamUrl(track);
            if (!url || this._prebufferedTrackId !== nextId) return;
            if (typeof AudioDSP !== 'undefined' && (!AudioDSP.isMobile || AudioDSP.siug?.enabled)) {
                AudioDSP.attachDeck(this._standbyAudio, Boolean(AudioDSP.siug?.enabled));
            }
            this._standbyAudio.preload = 'auto';
            this._standbyAudio.src = url;
            this._standbyAudio.load();
        } catch (e) {
            this._prebufferedTrackId = null;
        }
    },

    _activatePrebufferedDeck(nextIdx, nextTrack) {
        if (this._isMobile) return false;
        if (!nextTrack || this._forwardHistory.length > 0 || this.activeEngine !== 'audio') return false;
        const nextId = nextTrack.id || nextTrack.video_id;
        if (!nextId || this._prebufferedTrackId !== nextId) return false;
        if (!this._standbyAudio || this._standbyAudio.readyState < 2) return false;

        this._clearStreamWatchdog();
        const oldDeck = this.audio;
        this.audio = this._standbyAudio;
        this._standbyAudio = oldDeck;
        this._prebufferedTrackId = null;
        this._nextShuffledIndex = -1;

        try {
            oldDeck.pause();
            oldDeck.removeAttribute('src');
        } catch (e) {}

        const prevTrack = this.currentTrack;
        const prevTrackId = prevTrack?.video_id;
        if (prevTrack && prevTrackId && prevTrackId !== nextId) {
            const top = this._playHistory[this._playHistory.length - 1];
            if (!top || top.track?.video_id !== prevTrackId) {
                this._playHistory.push({
                    track: { ...prevTrack },
                    queueIndex: this.queueIndex,
                });
                if (this._playHistory.length > 50) {
                    this._playHistory.shift();
                }
            }
        }
        if (this._langFetchTimer) {
            clearTimeout(this._langFetchTimer);
            this._langFetchTimer = null;
        }
        this.currentLanguageVersions = [];
        this.renderLangSwitcher([], '', nextTrack);

        this.queueIndex = nextIdx;
        nextTrack.video_id = nextId;
        nextTrack.id = nextId;
        this.currentTrack = nextTrack;
        this.savePlaybackState(true);
        this.audio.volume = this.volume / 100;
        this.updateTrackUI(nextTrack);
        this.updateMediaSession(nextTrack);
        this.updateQualityBadge(nextTrack);
        this.renderQueue();

        if (typeof AudioDSP !== 'undefined' && AudioDSP.ctx && AudioDSP.ctx.state === 'suspended') {
            AudioDSP.ctx.resume().catch(() => {});
        }

        this.audio.play().then(() => {
            this.setLoadingState(false);
            this.isPlaying = true;
            this.onPlayState(true);
            this.startPrecisionSyncLoop();
            if (typeof PairManager !== 'undefined' && PairManager.isSender()) {
                const upIdx = typeof this._getUpcomingQueueIndex === 'function' ? this._getUpcomingQueueIndex(false) : -1;
                const upTrack = upIdx >= 0 ? this.queue[upIdx] : null;
                PairManager.notifySenderStateChange(nextTrack, true, 0, {
                    isBuffering: false,
                    nextTrack: upTrack,
                });
            }
            this.postPlayTracking(nextTrack, prevTrackId);
            this.checkAndPrefetchRadio(nextTrack);
            this.prebufferNextTrack();
            if (this.siugEnabled) {
                this.startSiugPreparation(nextTrack);
            }
        }).catch(() => {
            this.play(nextTrack);
        });
        return true;
    },

    async updateQualityBadge(track) {
        const badge = this.elements.qualityBadge;
        if (badge) {
            badge.textContent = '';
            badge.classList.add('hidden');
        }
    },

    onEnded() {
        if (typeof PairManager !== 'undefined' && PairManager.isReceiver()) {
            this.isPlaying = false;
            this.onPlayState(false);
            return;
        }
        // If a Siug AI preview window finished before full AI stems arrived, continue seamlessly on Instant DSP
        if (this._siugState?.mode === 'ai_preview') {
            const pe = this._siugState.previewEnd || 0;
            const fullDur = this.getEffectiveDuration();
            if (pe > 0 && pe < fullDur - 2.0 && this._siugState.originalSrc) {
                const orig = this._siugState.originalSrc;
                this._siugState.mode = 'dsp';
                this._siugState.stemOffset = 0;
                if (this._siugVocalAudio) {
                    try { this._siugVocalAudio.pause(); this._siugVocalAudio.removeAttribute('src'); } catch (e) {}
                }
                if (typeof AudioDSP !== 'undefined' && typeof AudioDSP.setSiugStemBypass === 'function') {
                    AudioDSP.setSiugStemBypass(false);
                }
                this._swapDeckStream(orig, pe, true);
                this.updateSiugStatusUI();
                return;
            }
        }

        if (this.repeatMode === 'one') {
            if (this.activeEngine === 'cast' && typeof CastManager !== 'undefined' && CastManager.isCasting()) {
                CastManager.seekToSeconds(0);
                CastManager.resume();
            } else if (this.activeEngine === 'native' && this._hasNativePlayer()) {
                window.WaveNativePlayer.seek(0);
                window.WaveNativePlayer.resume();
            } else if (this.activeEngine === 'yt') {
                YTBridge.seekTo(0);
                YTBridge.resume();
            } else if (this.activeEngine === 'musickit' && typeof MusicKitEngine !== 'undefined') {
                MusicKitEngine.seekTo(0);
                MusicKitEngine.resume();
            } else {
                this.audio.currentTime = 0;
                this.audio.play();
                this._syncSiugVocalPlayback(true);
            }
            return;
        }

        const nextIdx = this._getUpcomingQueueIndex(true);
        const nextTrack = nextIdx >= 0 ? this.queue[nextIdx] : null;
        this._nextShuffledIndex = -1;

        if (nextTrack && this._activatePrebufferedDeck(nextIdx, nextTrack)) {
            return;
        }

        this.next();
    },

    _renderPlayPauseButtons(playing = this.isPlaying) {
        const buttons = [this.elements.playBtn, this.elements.lyricsPlayBtn, this.elements.siugPlayBtn];
        buttons.forEach(btn => {
            if (!btn) return;
            btn.classList.toggle('is-loading', Boolean(this.isLoading));
            btn.setAttribute('aria-busy', this.isLoading ? 'true' : 'false');
            if (this.isLoading) {
                if (!btn.querySelector('.btn-play-spinner')) {
                    btn.innerHTML = '<span class="btn-play-spinner" aria-hidden="true"></span>';
                }
                delete btn.dataset.waveIcon;
            } else {
                const targetIcon = playing ? 'pause' : 'play';
                if (!btn.querySelector('svg') || btn.dataset.waveIcon !== targetIcon) {
                    btn.innerHTML = `<i data-lucide="${targetIcon}"></i>`;
                    safeCreateIcons({ nodes: [btn] });
                }
                btn.dataset.waveIcon = targetIcon;
            }
        });
    },

    setLoadingState(loading) {
        const next = Boolean(loading);
        if (this.isLoading === next) return;
        this.isLoading = next;
        this._renderPlayPauseButtons(this.isPlaying);
    },

    onPlayState(playing) {
        this.isPlaying = playing;

        if (playing) {
            this.requestWakeLock();
            this.startPrecisionSyncLoop();
        } else {
            this.releaseWakeLock();
            this.stopPrecisionSyncLoop();
        }

        // Update OS Media Session Playback State (enables lock screen media controls)
        if ('mediaSession' in navigator) {
            navigator.mediaSession.playbackState = playing ? 'playing' : 'paused';
        }

        // Clean, reliable Play/Pause (or loading spinner) button update
        this._renderPlayPauseButtons(playing);

        // Show/hide animated waveform equalizer bars
        if (this.elements.barsIndicator) {
            this.elements.barsIndicator.classList.toggle('hidden', !playing);
        }

        // Highlight active track rows
        document.querySelectorAll('.track-row').forEach(row => {
            row.classList.toggle('playing', row.dataset.videoId === this.currentTrack?.video_id);
        });

        if (typeof PairManager !== 'undefined') {
            if (PairManager.isReceiver()) {
                PairManager.updateReceiverPlayButton(playing);
            } else if (PairManager.isSender()) {
                PairManager.notifySenderStateChange(
                    this.currentTrack,
                    playing,
                    PairManager._getLocalPlayerTime()
                );
            }
        }

        if (!this._isUnloading && !this._isRestoring) {
            if (playing) {
                this.savePlaybackState(true);
            } else if (!this._currentLoadingId) {
                this.savePlaybackState(false);
            }
        }
    },

    onError(e) {
        // Ignore cleared/empty src events or errors after YTBridge fallback has already taken over
        if (!this.audio?.getAttribute('src') || this.activeEngine === 'yt') {
            return;
        }
        this._clearStreamWatchdog();
        const curTrackId = this.currentTrack?.video_id || this.currentTrack?.id;
        if (!this.isPlaying && !this._currentLoadingId && curTrackId && this._pausedPreloadTrackId === curTrackId) {
            this._pausedPreloadTrackId = null;
            try { this.audio.removeAttribute('src'); } catch (err) {}
            this.setLoadingState(false);
            this.isPlaying = false;
            this.onPlayState(false);
            return;
        }
        console.warn('Native audio stream error on host:', e);
        if (typeof API !== 'undefined' && API.nodes && API.nodes.length > 1 && API.rotateServer()) {
            console.info('Retrying stream on backup server node...');
            if (this.currentTrack) {
                const curPos = this.audio ? this.audio.currentTime : 0;
                this.play(this.currentTrack).then(() => {
                    if (curPos > 0 && this.audio) this.audio.currentTime = curPos;
                }).catch(() => {});
                return;
            }
        }
        if (this.currentTrack && !this.currentTrack.isLocal && this.currentTrack.video_id && !this.currentTrack.video_id.startsWith('ext_')) {
            const resumeAt = Math.max(0, Number(this.audio?.currentTime) || 0);
            console.info(`Switching to YouTube Audio Engine at ${resumeAt.toFixed(1)}s for seamless playback...`);
            this.playViaYTBridge(this.currentTrack, null, resumeAt);
        } else {
            this._currentLoadingId = null;
            this.setLoadingState(false);
            this.isPlaying = false;
            this.onPlayState(false);
            if (typeof showToast === 'function') {
                showToast('Unable to stream this track', 'error');
            }
        }
    },

    // ============================================
    // UI Updates
    // ============================================

    _isYouTubeVideoId(id) {
        return typeof id === 'string' && /^[a-zA-Z0-9_-]{11}$/.test(id);
    },

    _isYouTubeThumbnailUrl(url) {
        if (!url || typeof url !== 'string') return false;
        return /(?:^https?:)?\/\/(?:[^/]*\.)?(?:ytimg\.com|img\.youtube\.com|youtube\.com\/vi\/|youtu\.be)\b/i.test(url.trim());
    },

    _getProfessionalArtUrl(track) {
        if (!track) return '';
        const trackId = String(track.video_id || track.id || '').trim();
        this._lockedArtworkByTrack = this._lockedArtworkByTrack || new Map();
        if (trackId && this._lockedArtworkByTrack.has(trackId)) {
            const locked = this._lockedArtworkByTrack.get(trackId);
            if (locked && !this._isYouTubeThumbnailUrl(locked)) return locked;
        }
        if (typeof getProfessionalTrackArtwork === 'function') {
            return getProfessionalTrackArtwork(track);
        }
        if (track.isLocal) {
            return track.artworkUrl || track.thumbnail || track.album_art || '';
        }
        const raw = String(track.thumbnail || track.album_art || '').trim();
        if (raw && !this._isYouTubeThumbnailUrl(raw)) {
            return raw;
        }
        if (this._artworkCache instanceof Map && trackId && this._artworkCache.has(trackId)) {
            const cached = this._artworkCache.get(trackId);
            if (cached && !this._isYouTubeThumbnailUrl(cached)) return cached;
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
            ['video_id', this._isYouTubeVideoId(trackId) ? trackId : ''],
        ]
            .filter(([, v]) => Boolean(v))
            .map(([k, v]) => `${k}=${encodeURIComponent(v)}`)
            .join('&');
        return `${apiBase}/api/search/artwork/image?${qs}`;
    },

    _syncArtElementSrc(imgEl, containerEl, trackId, artUrl) {
        if (!imgEl) return;
        if (artUrl) {
            const currentSrc = imgEl.getAttribute('src') || '';
            if (imgEl.dataset.trackId === trackId && currentSrc === artUrl) {
                containerEl?.classList.add('has-art');
                return;
            }
            imgEl.dataset.artFb = '';
            imgEl.dataset.trackId = trackId;
            imgEl.referrerPolicy = 'no-referrer';
            imgEl.src = artUrl;
            containerEl?.classList.add('has-art');
        } else {
            imgEl.dataset.trackId = trackId;
            imgEl.removeAttribute('src');
            containerEl?.classList.remove('has-art');
        }
    },

    _applyArtworkToDOM(url, trackId = null) {
        if (!url || this._isYouTubeThumbnailUrl(url)) return;
        const tid = trackId || this.currentTrack?.video_id || this.currentTrack?.id || '';
        this._syncArtElementSrc(this.elements.artImg, this.elements.artContainer, tid, url);
        const dArt = typeof document !== 'undefined' ? document.getElementById('drawer-art-img') : null;
        const dPlaceholder = typeof document !== 'undefined' ? document.getElementById('drawer-art-placeholder') : null;
        if (dArt) {
            const currentDrawerSrc = dArt.getAttribute('src') || '';
            if (dArt.dataset.trackId !== tid || currentDrawerSrc !== url) {
                dArt.dataset.artFb = '';
                dArt.dataset.trackId = tid;
                dArt.referrerPolicy = 'no-referrer';
                dArt.src = url;
            }
            dArt.classList.remove('hidden');
        }
        if (dPlaceholder) {
            dPlaceholder.classList.add('hidden');
        }
        this._syncArtElementSrc(this.elements.lyricsArtImg, this.elements.lyricsArtFrame, tid, url);
    },

    _resolveOfficialArtwork(track, force = false) {
        if (!track || track.isLocal) return Promise.resolve('');
        const trackId = track.video_id || track.id || '';
        if (!trackId || typeof API === 'undefined' || typeof API.get !== 'function') {
            return Promise.resolve('');
        }
        const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : null;
        const cleanTitle = (meta?.title || track.track_name || track.title || '').trim();
        if (!cleanTitle || /^(?:playing\.{0,3}|liked\s+(?:song|audio)|unknown(?:\s+(?:song|track))?|song)$/i.test(cleanTitle)) {
            return Promise.resolve('');
        }

        const artistQuery = (meta?.artist || track.artist || '').trim();
        const movieQuery = (meta?.movie || track.movie || '').trim();
        const subtitleQuery = (meta?.subtitle || track.subtitle || '').trim();

        this._artworkInFlight = this._artworkInFlight || new Map();
        this._artworkCache = this._artworkCache || new Map();
        this._lockedArtworkByTrack = this._lockedArtworkByTrack || new Map();
        if (!force && this._artworkCache.has(trackId)) {
            const cachedUrl = this._artworkCache.get(trackId);
            if (cachedUrl && this.currentTrack?.video_id === trackId && !this._lockedArtworkByTrack.get(trackId)) {
                this._lockedArtworkByTrack.set(trackId, cachedUrl);
                track.thumbnail = cachedUrl;
                track.album_art = cachedUrl;
                this._applyArtworkToDOM(cachedUrl, trackId);
                this.updateMediaSession(track);
            }
            return Promise.resolve(cachedUrl);
        }
        if (this._artworkInFlight.has(trackId)) {
            return this._artworkInFlight.get(trackId);
        }

        const p = API.get(
            `/api/search/artwork?title=${encodeURIComponent(cleanTitle)}&artist=${encodeURIComponent(artistQuery)}&movie=${encodeURIComponent(movieQuery)}&subtitle=${encodeURIComponent(subtitleQuery)}&video_id=${encodeURIComponent(trackId)}`
        ).then(res => {
            const rawArt = (res && res.artwork_url) ? String(res.artwork_url) : '';
            const officialArt = this._isYouTubeThumbnailUrl(rawArt) ? '' : rawArt;
            this._artworkCache.set(trackId, officialArt);
            if (officialArt) {
                const alreadyLocked = this._lockedArtworkByTrack.get(trackId);
                if (force || !alreadyLocked) {
                    this._lockedArtworkByTrack.set(trackId, officialArt);
                    track.thumbnail = officialArt;
                    track.album_art = officialArt;
                    if (typeof AppState !== 'undefined' && AppState.knownTracks?.[trackId]) {
                        AppState.knownTracks[trackId].thumbnail = officialArt;
                        AppState.knownTracks[trackId].album_art = officialArt;
                    }
                    if (this.currentTrack?.video_id === trackId) {
                        this.currentTrack.thumbnail = officialArt;
                        this.currentTrack.album_art = officialArt;
                        this._applyArtworkToDOM(officialArt, trackId);
                        this.updateMediaSession(track);
                        this.savePlaybackState();
                    }
                }
            }
            return officialArt;
        }).catch(() => '').finally(() => {
            this._artworkInFlight?.delete(trackId);
        });

        this._artworkInFlight.set(trackId, p);
        return p;
    },

    _handleArtworkError(imgEl, containerEl, track = this.currentTrack, onFinalFail = null) {
        if (!imgEl) return;
        const activeTrack = track || this.currentTrack;
        const trackId = imgEl.dataset.trackId || activeTrack?.video_id || activeTrack?.id || '';
        const failedSrc = imgEl.getAttribute('src') || '';

        // Never fall back to YouTube video thumbnails (i.ytimg.com).
        // If an external CDN URL failed (and wasn't already /api/search/artwork/image), resolve official catalog art once.
        if (
            activeTrack &&
            imgEl.dataset.artFb !== 'official' &&
            !failedSrc.includes('/api/search/artwork/image')
        ) {
            imgEl.dataset.artFb = 'official';
            this._resolveOfficialArtwork(activeTrack, true).then(officialArt => {
                if (
                    officialArt &&
                    officialArt !== failedSrc &&
                    !this._isYouTubeThumbnailUrl(officialArt) &&
                    (!this.currentTrack || this.currentTrack.video_id === trackId)
                ) {
                    imgEl.referrerPolicy = 'no-referrer';
                    imgEl.src = officialArt;
                    containerEl?.classList.add('has-art');
                } else if (!imgEl.getAttribute('src') || imgEl.getAttribute('src') === failedSrc) {
                    if (onFinalFail) {
                        onFinalFail();
                    } else {
                        containerEl?.classList.remove('has-art');
                        imgEl.removeAttribute('src');
                    }
                }
            });
            return;
        }

        // Exhausted official artwork options: cleanly show music note placeholder
        if (onFinalFail) {
            onFinalFail();
        } else {
            containerEl?.classList.remove('has-art');
            imgEl.removeAttribute('src');
        }
    },

    updateTrackUI(track) {
        const cleanUnknown = (v) => {
            const s = String(v || '').trim();
            return /^unknown(\s+artist)?$/i.test(s) ? '' : s;
        };
        const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : {
            title: track.track_name || track.title || '',
            movie: track.movie || '',
            language: track.language || '',
            artist: cleanUnknown(track.artist),
            subtitle: cleanUnknown(track.subtitle || track.artist)
        };

        const name = meta.title;
        const cleanMovie = cleanUnknown(meta.movie);
        const cleanArtist = cleanUnknown(meta.artist);
        const sub = cleanMovie
            ? (meta.language ? `${cleanMovie} • ${meta.language}` : cleanMovie)
            : (cleanArtist ? (meta.language ? `${cleanArtist} • ${meta.language}` : cleanArtist) : (meta.language || cleanUnknown(meta.subtitle)));
        const trackId = track.video_id || track.id || '';
        this._lockedArtworkByTrack = this._lockedArtworkByTrack || new Map();
        const art = this._getProfessionalArtUrl(track);
        if (art && trackId && !this._lockedArtworkByTrack.has(trackId)) {
            this._lockedArtworkByTrack.set(trackId, art);
        }
        if (art) {
            track.thumbnail = art;
            track.album_art = art;
        }

        if (this.elements.trackName) this.elements.trackName.textContent = name;
        if (this.elements.artist) {
            if (cleanMovie && cleanMovie !== 'Wave Music') {
                this.elements.artist.classList.remove('hidden');
                this.elements.artist.innerHTML = `
                    <span class="track-artist-plain">${escapeHtml(cleanMovie)}</span>
                    ${meta.language ? `<span class="track-lang-dot">•</span><span class="track-lang-text">${escapeHtml(meta.language)}</span>` : ''}
                `;
            } else if (sub) {
                this.elements.artist.classList.remove('hidden');
                this.elements.artist.innerHTML = `<span class="track-artist-plain">${escapeHtml(sub)}</span>`;
            } else {
                this.elements.artist.innerHTML = '';
                this.elements.artist.classList.add('hidden');
            }
        }
        const lyricsArtistEl = document.getElementById('lyrics-artist');
        if (lyricsArtistEl) {
            const lArtist = cleanArtist || sub;
            lyricsArtistEl.textContent = lArtist;
            lyricsArtistEl.classList.toggle('hidden', !lArtist);
        }

        this._syncArtElementSrc(this.elements.artImg, this.elements.artContainer, trackId, art);

        if (typeof HeroScenes !== 'undefined' && typeof HeroScenes.applySceneToUI === 'function') {
            HeroScenes.applySceneToUI();
        }

        // Only query /api/search/artwork if no deterministic artwork URL could be derived
        const cleanTitle = meta.title || track.track_name || track.title || '';
        if (cleanTitle && !art) {
            this._resolveOfficialArtwork(track, false);
        }

        // Update Spotify Now Playing Right Drawer (Screenshot 4)
        const drawerName = document.getElementById('drawer-track-name');
        const drawerArtist = document.getElementById('drawer-track-artist');
        const drawerArt = document.getElementById('drawer-art-img');
        const drawerArtPlaceholder = document.getElementById('drawer-art-placeholder');
        const drawerTitle = document.getElementById('drawer-title');

        if (drawerName) drawerName.textContent = name;
        if (drawerArtist) drawerArtist.textContent = meta.artist || sub;
        if (drawerTitle) drawerTitle.textContent = name;
        if (drawerArt) {
            if (art) {
                if (drawerArt.dataset.trackId !== trackId || drawerArt.getAttribute('src') !== art) {
                    drawerArt.dataset.artFb = '';
                    drawerArt.dataset.trackId = trackId;
                    drawerArt.referrerPolicy = 'no-referrer';
                    drawerArt.src = art;
                }
                drawerArt.classList.remove('hidden');
                if (drawerArtPlaceholder) drawerArtPlaceholder.classList.add('hidden');
            } else {
                drawerArt.dataset.trackId = trackId;
                drawerArt.removeAttribute('src');
                drawerArt.classList.add('hidden');
                if (drawerArtPlaceholder) drawerArtPlaceholder.classList.remove('hidden');
            }
        }

        this._syncArtElementSrc(this.elements.lyricsArtImg, this.elements.lyricsArtFrame, trackId, art);

        if (this.elements.progressFill) this.elements.progressFill.style.width = '0%';
        if (this.elements.lyricsProgressFill) this.elements.lyricsProgressFill.style.width = '0%';
        if (this.elements.timeCurrent) this.elements.timeCurrent.textContent = '0:00';
        if (this.elements.lyricsTimeCurrent) this.elements.lyricsTimeCurrent.textContent = '0:00';
        if (track.duration) {
            const formatted = formatDuration(track.duration);
            if (this.elements.timeDuration) this.elements.timeDuration.textContent = formatted;
            if (this.elements.lyricsTimeDuration) this.elements.lyricsTimeDuration.textContent = formatted;
        }

        document.title = sub ? `▶ ${name} — ${sub} | Wave` : `▶ ${name} | Wave`;

        document.querySelectorAll('.track-row').forEach(row => {
            row.classList.toggle('playing', row.dataset.videoId === track.video_id);
        });

        // Update like state for currently playing song
        this.checkLikeStatus(track.video_id);

        // Update OS Media Session (Lock screen metadata and controls)
        this.updateMediaSession(track);
    },

    // ============================================
    // Media Session API (Background / Lock Screen)
    // ============================================

    setupMediaSession() {
        if (!('mediaSession' in navigator)) return;

        // IMPORTANT: Use DIRECT play/pause calls, not togglePlay().
        // The OS sends 'play' when it wants playback to start and 'pause' when it wants it to stop.
        // Using togglePlay() can invert the state if the OS and our state get out of sync.
        try {
            navigator.mediaSession.setActionHandler('play', () => {
                if (typeof PairManager !== 'undefined' && PairManager.isReceiver()) {
                    PairManager.sendReceiverCommand('play');
                } else if (this.activeEngine === 'cast' && typeof CastManager !== 'undefined' && CastManager.isCasting()) {
                    CastManager.resume();
                } else if (this.activeEngine === 'native' && this._hasNativePlayer()) {
                    window.WaveNativePlayer.resume();
                } else if (this.activeEngine === 'yt') {
                    YTBridge.resume();
                    this.isPlaying = true;
                    this.onPlayState(true);
                } else {
                    this.audio.play().catch(() => {});
                }
            });
        } catch (e) { console.debug('MediaSession play not supported:', e); }

        try {
            navigator.mediaSession.setActionHandler('pause', () => {
                if (typeof PairManager !== 'undefined' && PairManager.isReceiver()) {
                    PairManager.sendReceiverCommand('pause');
                } else if (this.activeEngine === 'cast' && typeof CastManager !== 'undefined' && CastManager.isCasting()) {
                    CastManager.pause();
                } else if (this.activeEngine === 'native' && this._hasNativePlayer()) {
                    this._currentLoadingId = null;
                    window.WaveNativePlayer.pause();
                } else if (this.activeEngine === 'yt') {
                    YTBridge.pause();
                    this.isPlaying = false;
                    this.onPlayState(false);
                } else {
                    this._currentLoadingId = null;
                    this.audio.pause();
                }
            });
        } catch (e) { console.debug('MediaSession pause not supported:', e); }

        // Previous and Next track — these show the |<< and >>| buttons on mobile browser lock screen / Control Center
        try {
            navigator.mediaSession.setActionHandler('previoustrack', () => {
                if (typeof PairManager !== 'undefined' && PairManager.isReceiver()) {
                    PairManager.sendReceiverCommand('previous');
                } else {
                    this.previous();
                }
            });
        } catch (e) { console.debug('MediaSession previoustrack not supported:', e); }

        try {
            navigator.mediaSession.setActionHandler('nexttrack', () => {
                if (typeof PairManager !== 'undefined' && PairManager.isReceiver()) {
                    PairManager.sendReceiverCommand('next');
                } else {
                    this.next();
                }
            });
        } catch (e) { console.debug('MediaSession nexttrack not supported:', e); }

        // Explicitly UNREGISTER seekto, seekbackward, and seekforward so mobile browsers (iOS Safari / Chrome)
        // display Previous Song and Next Song buttons instead of 10-second forward/backward skip buttons.
        try { navigator.mediaSession.setActionHandler('seekto', null); } catch (e) {}
        try { navigator.mediaSession.setActionHandler('seekbackward', null); } catch (e) {}
        try { navigator.mediaSession.setActionHandler('seekforward', null); } catch (e) {}

        try {
            navigator.mediaSession.setActionHandler('stop', () => {
                if (this.activeEngine === 'native' && this._hasNativePlayer()) {
                    this._currentLoadingId = null;
                    window.WaveNativePlayer.stop();
                } else if (this.activeEngine === 'yt') {
                    YTBridge.pause();
                } else {
                    this._currentLoadingId = null;
                    this.audio.pause();
                }
                this.onPlayState(false);
            });
        } catch (e) { console.debug('MediaSession stop not supported:', e); }
    },

    updateMediaSession(track) {
        if (!track) return;
        const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : null;
        const title = (meta?.title) || track.track_name || track.title || 'Unknown Track';
        const artist = (meta?.movie) || (meta?.artist) || track.artist || 'Wave Music';
        const album = (meta?.movie) || track.movie || 'Wave';
        const rawArt = this._getProfessionalArtUrl(track) || '/static/icons/icon-512.png';
        const origin = (typeof window !== 'undefined' && window.location && window.location.origin) ? window.location.origin : '';
        const artUrl = rawArt.startsWith('http') ? rawArt : `${origin}${rawArt.startsWith('/') ? '' : '/'}${rawArt}`;

        if (this._hasNativePlayer() && (this.activeEngine === 'native' || this._shouldUseNativePlayer(track))) {
            try {
                window.WaveNativePlayer.updateMetadata({
                    videoId: track.video_id || track.id || '',
                    title: title,
                    artist: artist,
                    album: album,
                    artwork: artUrl,
                });
            } catch (e) {}
            return;
        }
        if (!('mediaSession' in navigator)) return;

        // Re-affirm Next & Previous track action handlers for this active song
        this.setupMediaSession();

        try {
            navigator.mediaSession.metadata = new MediaMetadata({
                title: title,
                artist: artist,
                album: album,
                artwork: [
                    { src: artUrl, sizes: '96x96', type: 'image/jpeg' },
                    { src: artUrl, sizes: '128x128', type: 'image/jpeg' },
                    { src: artUrl, sizes: '192x192', type: 'image/png' },
                    { src: artUrl, sizes: '256x256', type: 'image/jpeg' },
                    { src: artUrl, sizes: '384x384', type: 'image/jpeg' },
                    { src: artUrl, sizes: '512x512', type: 'image/png' },
                ],
            });
            navigator.mediaSession.playbackState = this.isPlaying ? 'playing' : 'paused';
            this.updatePositionState();
        } catch (e) {
            console.debug('MediaSession metadata error:', e);
        }
    },

    updatePositionState() {
        if ('mediaSession' in navigator && 'setPositionState' in navigator.mediaSession) {
            const dur = this.getEffectiveDuration();
            const pos = this.getEffectiveTime();

            if (dur > 0 && !isNaN(dur) && !isNaN(pos)) {
                try {
                    navigator.mediaSession.setPositionState({
                        duration: dur,
                        playbackRate: this.audio?.playbackRate || 1.0,
                        position: Math.min(Math.max(0, pos), dur),
                    });
                } catch (e) {}
            }
        }
    },
};

window.Player = Player;
window.YTBridge = YTBridge;

document.addEventListener('DOMContentLoaded', () => {
    Player.init();
});
