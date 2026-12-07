/**
 * Wave — Apple MusicKit JS Engine (Optional Hybrid Mode)
 * Lazy-loads Apple MusicKit v3 only when configured & requested by the user.
 * Plays official Apple Music catalog tracks (`am_*` IDs) directly via Apple CDN
 * (FairPlay DRM isolated — bypasses Web Audio DSP/proxy).
 */

const MusicKitEngine = {
    configured: false,
    authorized: false,
    instance: null,
    _sdkPromise: null,
    _initPromise: null,

    async checkAvailability() {
        try {
            const res = await API.get('/api/providers/musickit/token');
            if (res && res.configured && res.developer_token) {
                this.configured = true;
                return res.developer_token;
            }
        } catch (e) {
            console.debug('MusicKit availability check skipped:', e);
        }
        this.configured = false;
        return null;
    },

    loadSdk() {
        if (window.MusicKit) return Promise.resolve(window.MusicKit);
        if (this._sdkPromise) return this._sdkPromise;

        this._sdkPromise = new Promise((resolve, reject) => {
            const existing = document.querySelector('script[data-wave-musickit]');
            if (existing) {
                existing.addEventListener('load', () => resolve(window.MusicKit));
                existing.addEventListener('error', reject);
                return;
            }
            const script = document.createElement('script');
            script.src = 'https://js-cdn.music.apple.com/musickit/v3/musickit.js';
            script.async = true;
            script.dataset.waveMusickit = '1';
            script.onload = () => resolve(window.MusicKit);
            script.onerror = () => reject(new Error('Failed to load Apple MusicKit JS SDK'));
            document.head.appendChild(script);
        });
        return this._sdkPromise;
    },

    async ensureConfigured() {
        if (this.instance) return this.instance;
        if (this._initPromise) return this._initPromise;

        this._initPromise = (async () => {
            const devToken = await this.checkAvailability();
            if (!devToken) return null;

            await this.loadSdk();
            if (!window.MusicKit) return null;

            await window.MusicKit.configure({
                developerToken: devToken,
                app: {
                    name: 'Wave Music',
                    build: '1.0.0',
                },
            });

            this.instance = window.MusicKit.getInstance();
            this.authorized = Boolean(this.instance.isAuthorized);
            this._bindPlaybackEvents();
            return this.instance;
        })().finally(() => {
            this._initPromise = null;
        });

        return this._initPromise;
    },

    _bindPlaybackEvents() {
        if (!this.instance || this._eventsBound) return;
        this._eventsBound = true;

        this.instance.addEventListener('playbackStateDidChange', (event) => {
            if (typeof Player === 'undefined' || Player.activeEngine !== 'musickit') return;
            const state = event?.state;
            // MusicKit PlaybackStates: playing=2, paused=3, stopped=4, ended=5, completed=10
            const States = window.MusicKit?.PlaybackStates || {};
            if (state === States.playing || state === 2) {
                Player.onPlayState(true);
            } else if (state === States.paused || state === 3) {
                Player.onPlayState(false);
            } else if (state === States.completed || state === States.ended || state === 5 || state === 10) {
                Player.onEnded();
            }
        });

        this.instance.addEventListener('playbackTimeDidChange', () => {
            if (typeof Player === 'undefined' || Player.activeEngine !== 'musickit') return;
            Player.onTimeUpdate();
        });
    },

    async authorize() {
        const mk = await this.ensureConfigured();
        if (!mk) {
            if (typeof showToast === 'function') {
                showToast('Apple MusicKit developer keys are not configured in .env', 'info', 4000);
            }
            return false;
        }
        try {
            await mk.authorize();
            this.authorized = Boolean(mk.isAuthorized);
            if (this.authorized && typeof showToast === 'function') {
                showToast('Connected to Apple Music', 'success');
            }
            return this.authorized;
        } catch (e) {
            if (typeof showToast === 'function') {
                showToast('Apple Music sign-in cancelled', 'info');
            }
            return false;
        }
    },

    async signOut() {
        if (!this.instance) return;
        try {
            await this.instance.unauthorize();
            this.authorized = false;
            if (typeof showToast === 'function') {
                showToast('Disconnected from Apple Music', 'info');
            }
        } catch (e) {}
    },

    async searchCatalog(query, limit = 12) {
        if (!query || !this.authorized || !this.instance) return [];
        try {
            const storefront = this.instance.storefrontId || 'us';
            const resp = await this.instance.api.music(`/v1/catalog/${storefront}/search`, {
                term: query,
                types: 'songs',
                limit: limit,
            });
            const songs = resp?.data?.results?.songs?.data || [];
            return songs.map((s) => {
                const attr = s.attributes || {};
                const artUrl = attr.artwork?.url
                    ? attr.artwork.url.replace('{w}', '600').replace('{h}', '600')
                    : '';
                const variants = Array.isArray(attr.audioTraits) ? attr.audioTraits : [];
                const isAtmos = variants.includes('atmos') || variants.includes('spatial');
                const isLossless = variants.includes('lossless') || variants.includes('hi-res-lossless');
                const qualityLabel = isAtmos
                    ? 'DOLBY ATMOS'
                    : (isLossless ? 'APPLE DIGITAL MASTER' : 'AAC 256K');
                return {
                    id: `am_${s.id}`,
                    video_id: `am_${s.id}`,
                    am_id: s.id,
                    title: attr.name || 'Song',
                    track_name: attr.name || 'Song',
                    artist: attr.artistName || 'Apple Music',
                    album: attr.albumName || '',
                    movie: attr.albumName || '',
                    duration: Math.round((attr.durationInMillis || 0) / 1000),
                    thumbnail: artUrl,
                    source: 'apple_music',
                    quality_label: qualityLabel,
                    qualityLabel: qualityLabel,
                };
            });
        } catch (e) {
            console.debug('Apple Music catalog search error:', e);
            return [];
        }
    },

    async play(track) {
        const mk = await this.ensureConfigured();
        if (!mk || !mk.isAuthorized) {
            throw new Error('Apple Music account not connected');
        }
        const songId = track.am_id || String(track.video_id || '').replace(/^am_/, '');
        await mk.setQueue({ song: songId, startPlaying: true });
        return true;
    },

    async pause() {
        if (this.instance) {
            try { await this.instance.pause(); } catch (e) {}
        }
    },

    async resume() {
        if (this.instance) {
            try { await this.instance.play(); } catch (e) {}
        }
    },

    async stop() {
        if (this.instance) {
            try { await this.instance.stop(); } catch (e) {}
        }
    },

    async seekTo(seconds) {
        if (this.instance && typeof this.instance.seekToTime === 'function') {
            try { await this.instance.seekToTime(Math.max(0, seconds)); } catch (e) {}
        }
    },

    setVolume(vol01) {
        if (this.instance) {
            try { this.instance.volume = Math.max(0, Math.min(1, vol01)); } catch (e) {}
        }
    },

    getCurrentTime() {
        return Number(this.instance?.currentPlaybackTime || 0);
    },

    getDuration() {
        return Number(this.instance?.currentPlaybackDuration || 0);
    },
};

window.MusicKitEngine = MusicKitEngine;
