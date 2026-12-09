/**
 * Wave — Audiophile Web Audio DSP Engine & Siug Vocal Suppressor
 * Signal chain:
 *   MediaElementAudioSource (Deck A / Deck B)
 *     -> inputBus
 *     -> Mid/Side Matrix (ChannelSplitter -> Mid = 0.5*(L+R), Side = 0.5*(L-R))
 *        -> Siug Off: Unity pass-through (L = Mid + Side, R = Mid - Side)
 *        -> Siug On : 3-Band Phase-Coherent Mid-Side Vocal Suppressor
 *                     (Preserves <175Hz bass/kick + >6.8kHz air + stereo Side,
 *                      auto-detects mono tracks for spectral formant notch fallback)
 *     -> Preamp / Loudness Normalization (GainNode)
 *     -> 10-Band Graphic Equalizer (BiquadFilterNode)
 *     -> Transparent Peak Limiter (DynamicsCompressorNode @ -1 dBTP)
 *     -> AnalyserNode (shared with Visualizer)
 *     -> AudioContext.destination
 *
 * Mobile/iOS and DRM engines (MusicKit / Cast) bypass AudioContext during normal
 * playback to preserve hardware lock-screen playback and battery life; mobile
 * attaches on-demand only when the user explicitly activates foreground Siug mode.
 */

const AudioDSP = {
    ctx: null,
    inputBus: null,
    midDryGain: null,
    midBassGain: null,
    midAirGain: null,
    midMonoNotchGain: null,
    midNotchFilters: [],
    sideGain: null,
    sideReverbCut: null,
    midAnalyser: null,
    sideAnalyser: null,
    _midBuf: null,
    _sideBuf: null,
    _monoPollTimer: null,
    _monoHits: 0,
    _stereoHits: 0,
    _monoFallback: false,
    _siugListeners: [],
    preampGain: null,
    eqNodes: [],
    limiter: null,
    analyser: null,
    vocalGuideGainNode: null,
    attachedDecks: new WeakMap(),
    attachedVocalDecks: new WeakMap(),
    isMobile: false,

    FREQUENCIES: [32, 64, 125, 250, 500, 1000, 2000, 4000, 8000, 16000],
    PRESETS: {
        flat: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
        studio: [1.5, 1, 0, -0.5, 0, 0.5, 1.5, 2, 2, 1.5],
        acoustic: [2, 1.5, 1, 0.5, 1, 1, 1.5, 2, 2.5, 1.5],
        bass: [4.5, 4, 2.5, 1, 0, 0, 0, 0.5, 1, 1],
        vocal: [-1.5, -1, 0, 1.5, 3, 3.5, 2.5, 1.5, 0.5, 0],
    },

    settings: {
        enabled: true,
        normalize: true,
        preset: 'flat',
        bands: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
    },

    siug: {
        enabled: false,
        vocalGuide: 0.0,      // 0.0 (max vocal removal) .. 0.45 (light guide vocal)
        deepIsolation: true,  // Also attenuates centered stereo vocal reverb around 1.15 kHz
        stemBypass: false,    // True when backend AI stems are playing (bypasses Mid-Side cut while keeping EQ/Limiter)
    },

    init() {
        this.isMobile = /Android|webOS|iPhone|iPad|iPod|BlackBerry|IEMobile|Opera Mini|Mobile|mobile/i.test(navigator.userAgent) ||
                        (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1) ||
                        window.matchMedia('(pointer: coarse)').matches ||
                        window.navigator.standalone === true ||
                        window.matchMedia('(display-mode: standalone)').matches;

        try {
            const raw = localStorage.getItem('wave_dsp_settings');
            if (raw) {
                const parsed = JSON.parse(raw);
                if (typeof parsed.enabled === 'boolean') this.settings.enabled = parsed.enabled;
                if (typeof parsed.normalize === 'boolean') this.settings.normalize = parsed.normalize;
                if (typeof parsed.preset === 'string') this.settings.preset = parsed.preset;
                if (Array.isArray(parsed.bands) && parsed.bands.length === 10) {
                    this.settings.bands = parsed.bands.map(v => Math.max(-12, Math.min(12, Number(v) || 0)));
                }
            }
            const rawSiug = localStorage.getItem('wave_siug_settings');
            if (rawSiug) {
                const parsedSiug = JSON.parse(rawSiug);
                if (typeof parsedSiug.vocalGuide === 'number') {
                    this.siug.vocalGuide = Math.max(0, Math.min(0.45, parsedSiug.vocalGuide));
                }
                if (typeof parsedSiug.deepIsolation === 'boolean') {
                    this.siug.deepIsolation = parsedSiug.deepIsolation;
                }
            }
        } catch (e) {}
    },

    saveSettings() {
        try {
            localStorage.setItem('wave_dsp_settings', JSON.stringify(this.settings));
        } catch (e) {}
    },

    saveSiugSettings() {
        try {
            localStorage.setItem('wave_siug_settings', JSON.stringify({
                vocalGuide: this.siug.vocalGuide,
                deepIsolation: this.siug.deepIsolation,
            }));
        } catch (e) {}
    },

    onSiugStatusChange(cb) {
        if (typeof cb === 'function') this._siugListeners.push(cb);
    },

    _notifySiugStatus() {
        const state = {
            enabled: this.siug.enabled,
            vocalGuide: this.siug.vocalGuide,
            deepIsolation: this.siug.deepIsolation,
            monoFallback: this._monoFallback,
        };
        for (const cb of this._siugListeners) {
            try { cb(state); } catch (e) {}
        }
    },

    ensureGraph(allowMobile = false) {
        if (this.isMobile && !allowMobile && !this.siug.enabled) return false;
        if (this.ctx) {
            if (this.ctx.state === 'suspended') {
                this.ctx.resume().catch(() => {});
            }
            return true;
        }

        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        if (!AudioCtx) return false;

        try {
            this.ctx = new AudioCtx({ latencyHint: 'playback' });
            if (this.ctx.state === 'suspended') {
                this.ctx.resume().catch(() => {});
            }
            this.inputBus = this.ctx.createGain();
            this.preampGain = this.ctx.createGain();
            this.limiter = this.ctx.createDynamicsCompressor();
            this.analyser = this.ctx.createAnalyser();
            this.analyser.fftSize = 256;
            this.analyser.smoothingTimeConstant = 0.82;

            // --- Phase-Coherent 3-Band Mid-Side Matrix for Siug Mode ---
            const splitter = this.ctx.createChannelSplitter(2);
            const merger = this.ctx.createChannelMerger(2);

            const midBus = this.ctx.createGain();
            const midL = this.ctx.createGain();
            const midR = this.ctx.createGain();
            midL.gain.value = 0.5;
            midR.gain.value = 0.5;

            const sideBus = this.ctx.createGain();
            const sideL = this.ctx.createGain();
            const sideR = this.ctx.createGain();
            sideL.gain.value = 0.5;
            sideR.gain.value = -0.5;

            this.inputBus.connect(splitter);
            splitter.connect(midL, 0);
            splitter.connect(midR, 1);
            midL.connect(midBus);
            midR.connect(midBus);

            splitter.connect(sideL, 0);
            splitter.connect(sideR, 1);
            sideL.connect(sideBus);
            sideR.connect(sideBus);

            // Analysers for automatic mono-track detection
            this.midAnalyser = this.ctx.createAnalyser();
            this.midAnalyser.fftSize = 256;
            this.sideAnalyser = this.ctx.createAnalyser();
            this.sideAnalyser.fftSize = 256;
            this._midBuf = new Float32Array(this.midAnalyser.fftSize);
            this._sideBuf = new Float32Array(this.sideAnalyser.fftSize);
            midBus.connect(this.midAnalyser);
            sideBus.connect(this.sideAnalyser);

            // Mid path 1: Full-bandwidth dry Mid (unity when Siug off; vocal guide when Siug on)
            this.midDryGain = this.ctx.createGain();
            midBus.connect(this.midDryGain);

            // Mid path 2: 24 dB/oct Linkwitz-Riley Lowpass (<175 Hz) preserves kick drum & bass
            const bassLp1 = this.ctx.createBiquadFilter();
            bassLp1.type = 'lowpass';
            bassLp1.frequency.value = 175;
            bassLp1.Q.value = 0.707;
            const bassLp2 = this.ctx.createBiquadFilter();
            bassLp2.type = 'lowpass';
            bassLp2.frequency.value = 175;
            bassLp2.Q.value = 0.707;
            this.midBassGain = this.ctx.createGain();
            midBus.connect(bassLp1);
            bassLp1.connect(bassLp2);
            bassLp2.connect(this.midBassGain);

            // Mid path 3: High-frequency Air (>6.8 kHz) keeps cymbals/sparkle without vocal body
            const airHp = this.ctx.createBiquadFilter();
            airHp.type = 'highpass';
            airHp.frequency.value = 6800;
            airHp.Q.value = 0.707;
            this.midAirGain = this.ctx.createGain();
            midBus.connect(airHp);
            airHp.connect(this.midAirGain);

            // Mid path 4: Mono-track fallback vocal formant notch bank
            const notchConfigs = [
                { freq: 340, q: 1.2, gain: -10 },
                { freq: 1150, q: 1.1, gain: -15 },
                { freq: 2900, q: 1.3, gain: -12 },
            ];
            this.midNotchFilters = notchConfigs.map((cfg) => {
                const f = this.ctx.createBiquadFilter();
                f.type = 'peaking';
                f.frequency.value = cfg.freq;
                f.Q.value = cfg.q;
                f.gain.value = cfg.gain;
                return f;
            });
            this.midMonoNotchGain = this.ctx.createGain();
            let notchPrev = midBus;
            for (const nf of this.midNotchFilters) {
                notchPrev.connect(nf);
                notchPrev = nf;
            }
            notchPrev.connect(this.midMonoNotchGain);

            // Sum all processed Mid bands
            const midOutBus = this.ctx.createGain();
            this.midDryGain.connect(midOutBus);
            this.midBassGain.connect(midOutBus);
            this.midAirGain.connect(midOutBus);
            this.midMonoNotchGain.connect(midOutBus);

            // Side path: Stereo instrument preservation + optional vocal-reverb presence dip
            this.sideReverbCut = this.ctx.createBiquadFilter();
            this.sideReverbCut.type = 'peaking';
            this.sideReverbCut.frequency.value = 1150;
            this.sideReverbCut.Q.value = 0.75;
            this.sideReverbCut.gain.value = 0;

            this.sideGain = this.ctx.createGain();
            sideBus.connect(this.sideReverbCut);
            this.sideReverbCut.connect(this.sideGain);

            // Reconstruct stereo: L = Mid_out + Side_out, R = Mid_out - Side_out
            const sideInvert = this.ctx.createGain();
            sideInvert.gain.value = -1.0;

            midOutBus.connect(merger, 0, 0);
            midOutBus.connect(merger, 0, 1);
            this.sideGain.connect(merger, 0, 0);
            this.sideGain.connect(sideInvert);
            sideInvert.connect(merger, 0, 1);

            merger.connect(this.preampGain);

            // Create 10-band EQ chain
            this.eqNodes = this.FREQUENCIES.map((freq, idx) => {
                const filter = this.ctx.createBiquadFilter();
                if (idx === 0) filter.type = 'lowshelf';
                else if (idx === this.FREQUENCIES.length - 1) filter.type = 'highshelf';
                else {
                    filter.type = 'peaking';
                    filter.Q.value = 1.4;
                }
                filter.frequency.value = freq;
                filter.gain.value = 0;
                return filter;
            });

            // Wire: preamp -> eq[0..9] -> limiter -> analyser -> destination
            let prev = this.preampGain;
            for (const node of this.eqNodes) {
                prev.connect(node);
                prev = node;
            }
            prev.connect(this.limiter);
            this.limiter.connect(this.analyser);
            this.analyser.connect(this.ctx.destination);

            this.applySettings();
            return true;
        } catch (e) {
            console.debug('AudioDSP init skipped:', e);
            return false;
        }
    },

    attachDeck(audioEl, allowMobile = false) {
        if (!audioEl) return false;
        if (this.isMobile && !allowMobile && !this.siug.enabled) return false;
        if (!this.ensureGraph(allowMobile)) return false;
        if (this.attachedDecks.has(audioEl)) return true;

        try {
            const source = this.ctx.createMediaElementSource(audioEl);
            source.connect(this.inputBus);
            this.attachedDecks.set(audioEl, source);
            return true;
        } catch (e) {
            console.debug('AudioDSP deck attach skipped:', e);
            return false;
        }
    },

    attachVocalGuideDeck(vocalAudioEl) {
        if (!vocalAudioEl) return false;
        if (!this.ensureGraph(true)) return false;
        if (this.attachedVocalDecks.has(vocalAudioEl)) return true;

        try {
            if (!this.vocalGuideGainNode) {
                this.vocalGuideGainNode = this.ctx.createGain();
                this.vocalGuideGainNode.gain.value = 0.0;
                this.vocalGuideGainNode.connect(this.ctx.destination);
            }
            const source = this.ctx.createMediaElementSource(vocalAudioEl);
            source.connect(this.vocalGuideGainNode);
            this.attachedVocalDecks.set(vocalAudioEl, source);
            return true;
        } catch (e) {
            console.debug('AudioDSP vocal guide deck attach skipped:', e);
            return false;
        }
    },

    setVocalGuideDeckGain(gainVal) {
        const clamped = Math.max(0, Math.min(1.0, Number(gainVal) || 0));
        if (this.vocalGuideGainNode && this.ctx) {
            this.vocalGuideGainNode.gain.setTargetAtTime(clamped, this.ctx.currentTime, 0.02);
        }
    },

    _startMonoDetector() {
        this._stopMonoDetector();
        this._monoHits = 0;
        this._stereoHits = 0;
        this._monoPollTimer = setInterval(() => {
            if (!this.siug.enabled || !this.midAnalyser || !this.sideAnalyser) return;
            this.midAnalyser.getFloatTimeDomainData(this._midBuf);
            this.sideAnalyser.getFloatTimeDomainData(this._sideBuf);

            let midSumSq = 0;
            let sideSumSq = 0;
            for (let i = 0; i < this._midBuf.length; i++) {
                midSumSq += this._midBuf[i] * this._midBuf[i];
                sideSumSq += this._sideBuf[i] * this._sideBuf[i];
            }
            const midRms = Math.sqrt(midSumSq / this._midBuf.length);
            const sideRms = Math.sqrt(sideSumSq / this._sideBuf.length);
            if (midRms < 0.005) return; // Silence / pause — hold current decision

            const ratio = sideRms / midRms;
            if (ratio < 0.06) {
                this._monoHits++;
                this._stereoHits = 0;
                if (!this._monoFallback && this._monoHits >= 3) {
                    this._monoFallback = true;
                    this.applySettings();
                    this._notifySiugStatus();
                }
            } else if (ratio > 0.11) {
                this._stereoHits++;
                this._monoHits = 0;
                if (this._monoFallback && this._stereoHits >= 2) {
                    this._monoFallback = false;
                    this.applySettings();
                    this._notifySiugStatus();
                }
            }
        }, 300);
    },

    _stopMonoDetector() {
        if (this._monoPollTimer) {
            clearInterval(this._monoPollTimer);
            this._monoPollTimer = null;
        }
        this._monoHits = 0;
        this._stereoHits = 0;
    },

    resetTrackAnalysis() {
        if (this._monoFallback) {
            this._monoFallback = false;
            this.applySettings();
            this._notifySiugStatus();
        }
        this._monoHits = 0;
        this._stereoHits = 0;
    },

    getAnalyser() {
        return this.analyser;
    },

    applySettings() {
        if (!this.ctx) return;
        const now = this.ctx.currentTime;

        // 1. Mid-Side Siug Matrix
        if (this.midDryGain && this.midBassGain && this.midAirGain && this.midMonoNotchGain && this.sideGain && this.sideReverbCut) {
            if (!this.siug.enabled || this.siug.stemBypass) {
                this.midDryGain.gain.setTargetAtTime(1.0, now, 0.025);
                this.midBassGain.gain.setTargetAtTime(0.0, now, 0.025);
                this.midAirGain.gain.setTargetAtTime(0.0, now, 0.025);
                this.midMonoNotchGain.gain.setTargetAtTime(0.0, now, 0.025);
                this.sideGain.gain.setTargetAtTime(1.0, now, 0.025);
                this.sideReverbCut.gain.setTargetAtTime(0.0, now, 0.025);
            } else {
                const guide = Math.max(0, Math.min(0.45, this.siug.vocalGuide));
                if (this._monoFallback) {
                    this.midDryGain.gain.setTargetAtTime(guide * 0.5, now, 0.04);
                    this.midMonoNotchGain.gain.setTargetAtTime(Math.max(0.55, 1.0 - guide * 0.4), now, 0.04);
                    this.midBassGain.gain.setTargetAtTime(0.65, now, 0.04);
                    this.midAirGain.gain.setTargetAtTime(0.32, now, 0.04);
                    this.sideGain.gain.setTargetAtTime(1.0, now, 0.04);
                    this.sideReverbCut.gain.setTargetAtTime(0.0, now, 0.04);
                } else {
                    this.midDryGain.gain.setTargetAtTime(guide, now, 0.03);
                    this.midMonoNotchGain.gain.setTargetAtTime(0.0, now, 0.03);
                    this.midBassGain.gain.setTargetAtTime(1.0 - guide * 0.85, now, 0.03);
                    this.midAirGain.gain.setTargetAtTime(0.36 * (1.0 - guide), now, 0.03);
                    this.sideGain.gain.setTargetAtTime(this.siug.deepIsolation ? 1.48 : 1.35, now, 0.03);
                    this.sideReverbCut.gain.setTargetAtTime(this.siug.deepIsolation ? -4.5 : -1.5, now, 0.03);
                }
            }
        }

        // 2. EQ + Peak Safety Limiter
        if (!this.settings.enabled && !this.siug.enabled) {
            // Bit-perfect transparent bypass
            this.preampGain.gain.setTargetAtTime(1.0, now, 0.02);
            this.eqNodes.forEach(node => node.gain.setTargetAtTime(0, now, 0.02));
            this.limiter.threshold.setTargetAtTime(0, now, 0.02);
            this.limiter.ratio.setTargetAtTime(1, now, 0.02);
            return;
        }

        const useEq = this.settings.enabled;
        const maxBoost = useEq ? Math.max(0, ...this.settings.bands) : 0;
        const normGain = this.settings.normalize
            ? Math.pow(10, (-1.0 - maxBoost * 0.45) / 20)
            : Math.pow(10, (-maxBoost * 0.5) / 20);

        this.preampGain.gain.setTargetAtTime(Math.max(0.25, Math.min(1.0, normGain)), now, 0.03);

        this.eqNodes.forEach((node, i) => {
            node.gain.setTargetAtTime(useEq ? (this.settings.bands[i] || 0) : 0, now, 0.03);
        });

        // Transparent peak safety limiter (-1.0 dBTP ceiling, zero squashing below threshold)
        this.limiter.threshold.setTargetAtTime(-1.0, now, 0.02);
        this.limiter.knee.setTargetAtTime(0.5, now, 0.02);
        this.limiter.ratio.setTargetAtTime(20, now, 0.02);
        this.limiter.attack.setTargetAtTime(0.002, now, 0.02);
        this.limiter.release.setTargetAtTime(0.06, now, 0.02);
    },

    setSiugMode(enabled, activeDeck = null, standbyDeck = null) {
        const next = Boolean(enabled);
        this.siug.enabled = next;
        if (next) {
            this.ensureGraph(true);
            if (activeDeck) this.attachDeck(activeDeck, true);
            if (standbyDeck) this.attachDeck(standbyDeck, true);
            if (this.ctx && this.ctx.state === 'suspended') {
                this.ctx.resume().catch(() => {});
            }
            this._monoFallback = false;
            if (!this.siug.stemBypass) {
                this._startMonoDetector();
            }
        } else {
            this._stopMonoDetector();
            this._monoFallback = false;
            this.siug.stemBypass = false;
        }
        this.applySettings();
        this._notifySiugStatus();
        return this.siug.enabled;
    },

    setSiugStemBypass(bypass) {
        const next = Boolean(bypass);
        if (this.siug.stemBypass === next) return;
        this.siug.stemBypass = next;
        if (next) {
            this._stopMonoDetector();
            this._monoFallback = false;
        } else if (this.siug.enabled) {
            this._startMonoDetector();
        }
        this.applySettings();
        this._notifySiugStatus();
    },

    setSiugVocalGuide(level) {
        this.siug.vocalGuide = Math.max(0, Math.min(0.45, Number(level) || 0));
        this.saveSiugSettings();
        this.applySettings();
        this._notifySiugStatus();
    },

    setSiugDeepIsolation(enabled) {
        this.siug.deepIsolation = Boolean(enabled);
        this.saveSiugSettings();
        this.applySettings();
        this._notifySiugStatus();
    },

    setEnabled(enabled) {
        this.settings.enabled = Boolean(enabled);
        this.saveSettings();
        this.applySettings();
    },

    setNormalization(enabled) {
        this.settings.normalize = Boolean(enabled);
        this.saveSettings();
        this.applySettings();
    },

    setPreset(presetName) {
        if (this.PRESETS[presetName]) {
            this.settings.preset = presetName;
            this.settings.bands = [...this.PRESETS[presetName]];
            this.saveSettings();
            this.applySettings();
        }
    },

    setBandGain(index, gainDb) {
        if (index < 0 || index >= 10) return;
        this.settings.preset = 'custom';
        this.settings.bands[index] = Math.max(-12, Math.min(12, Number(gainDb) || 0));
        this.saveSettings();
        this.applySettings();
    },
};

AudioDSP.init();
window.AudioDSP = AudioDSP;
