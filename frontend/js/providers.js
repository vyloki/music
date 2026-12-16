/**
 * Wave — Lossless Media Servers, Apple MusicKit & Audio DSP Settings UI
 * Manages:
 *  1. Self-hosted Navidrome / OpenSubsonic / Jellyfin / Plex server connections
 *  2. Streaming codec preference (Auto Opus/AAC, Force Opus, Force AAC)
 *  3. Desktop Web Audio DSP (Normalization, 10-band EQ presets & bands, Bypass)
 *  4. Optional Apple MusicKit JS authentication
 */

const Providers = {
    servers: [],
    streamToken: '',
    codecPref: 'auto', // 'auto' | 'opus' | 'aac'
    gaplessEnabled: true,
    _initialized: false,

    init() {
        if (this._initialized) return;
        this._initialized = true;

        try {
            const savedCodec = localStorage.getItem('wave_codec_pref');
            if (savedCodec && ['auto', 'opus', 'aac'].includes(savedCodec)) {
                this.codecPref = savedCodec;
            }
            const savedGapless = localStorage.getItem('wave_gapless_enabled');
            if (savedGapless !== null) {
                this.gaplessEnabled = savedGapless === 'true';
            }
        } catch (e) {}

        this.bindEvents();
        if (this._hasAuthSession()) {
            this.loadProviders();
        }
    },

    _hasAuthSession() {
        if (typeof Auth !== 'undefined' && typeof Auth.hasSession === 'function') {
            return Auth.hasSession();
        }
        return Boolean(typeof AppState !== 'undefined' && AppState.isAuthenticated && localStorage.getItem('wave_access_token'));
    },

    bindEvents() {
        document.getElementById('btn-open-audio-settings')?.addEventListener('click', () => {
            document.getElementById('profile-dropdown')?.classList.add('hidden');
            this.openModal();
        });
        document.getElementById('btn-close-audio-settings')?.addEventListener('click', () => {
            this.closeModal();
        });
        document.getElementById('audio-settings-modal')?.addEventListener('click', (e) => {
            if (e.target?.id === 'audio-settings-modal') this.closeModal();
        });

        document.getElementById('audio-codec-select')?.addEventListener('change', (e) => {
            this.codecPref = e.target.value || 'auto';
            try { localStorage.setItem('wave_codec_pref', this.codecPref); } catch (err) {}
            this._syncSelectDisplay(e.target);
            if (typeof showToast === 'function') {
                showToast(`Streaming codec set to ${this.codecPref.toUpperCase()}`, 'info');
            }
        });

        document.getElementById('audio-gapless-toggle')?.addEventListener('change', (e) => {
            this.gaplessEnabled = Boolean(e.target.checked);
            try { localStorage.setItem('wave_gapless_enabled', String(this.gaplessEnabled)); } catch (err) {}
        });

        document.getElementById('audio-dsp-toggle')?.addEventListener('change', (e) => {
            if (typeof AudioDSP !== 'undefined') {
                AudioDSP.setEnabled(e.target.checked);
                this._syncDspControls();
            }
        });

        document.getElementById('audio-norm-toggle')?.addEventListener('change', (e) => {
            if (typeof AudioDSP !== 'undefined') {
                AudioDSP.setNormalization(e.target.checked);
            }
        });

        document.getElementById('audio-eq-preset')?.addEventListener('change', (e) => {
            this._syncSelectDisplay(e.target);
            if (typeof AudioDSP !== 'undefined') {
                AudioDSP.setPreset(e.target.value);
                this._renderEqSliders();
            }
        });

        document.getElementById('provider-type-select')?.addEventListener('change', (e) => {
            this._syncSelectDisplay(e.target);
        });

        this._enhanceSettingsSelects();

        document.getElementById('provider-add-form')?.addEventListener('submit', async (e) => {
            e.preventDefault();
            await this.addProviderFromForm();
        });

        document.getElementById('btn-musickit-connect')?.addEventListener('click', async () => {
            if (typeof MusicKitEngine === 'undefined') return;
            if (MusicKitEngine.authorized) {
                await MusicKitEngine.signOut();
            } else {
                await MusicKitEngine.authorize();
            }
            this._syncMusicKitCard();
        });
    },

    async openModal() {
        const modal = document.getElementById('audio-settings-modal');
        if (!modal) return;
        modal.classList.remove('hidden');

        const codecEl = document.getElementById('audio-codec-select');
        if (codecEl) {
            codecEl.value = this.codecPref;
            this._syncSelectDisplay(codecEl);
        }
        const gaplessEl = document.getElementById('audio-gapless-toggle');
        if (gaplessEl) gaplessEl.checked = this.gaplessEnabled;

        this._syncDspControls();
        this._renderEqSliders();
        this._syncAllSelectDisplays();

        if (this._hasAuthSession()) {
            await this.loadProviders();
        } else {
            this.renderProvidersList();
        }
        await this._syncMusicKitCard();

        if (window.safeCreateIcons) {
            window.safeCreateIcons({ nodes: [modal] });
        }
    },

    closeModal() {
        this._closeAllSelectMenus();
        document.getElementById('audio-settings-modal')?.classList.add('hidden');
        const form = document.getElementById('provider-add-form');
        if (form && typeof form.reset === 'function') form.reset();
        const secretEl = document.getElementById('provider-secret-input');
        if (secretEl) secretEl.value = '';
        if (typeof Auth !== 'undefined' && typeof Auth.resetPasswordVisibility === 'function') {
            Auth.resetPasswordVisibility(['provider-secret-input']);
        }
    },

    _syncDspControls() {
        const isMobile = typeof AudioDSP !== 'undefined' && AudioDSP.isMobile;
        const dspSection = document.getElementById('audio-dsp-section');
        if (dspSection) {
            dspSection.classList.toggle('hidden', isMobile);
        }
        if (typeof AudioDSP === 'undefined') return;

        const dspToggle = document.getElementById('audio-dsp-toggle');
        const normToggle = document.getElementById('audio-norm-toggle');
        const presetSel = document.getElementById('audio-eq-preset');
        if (dspToggle) dspToggle.checked = AudioDSP.settings.enabled;
        if (normToggle) normToggle.checked = AudioDSP.settings.normalize;
        if (presetSel) {
            presetSel.value = AudioDSP.settings.preset || 'flat';
            this._syncSelectDisplay(presetSel);
        }
    },

    _enhanceSettingsSelects() {
        if (typeof document === 'undefined') return;
        const modal = document.getElementById('audio-settings-modal');
        if (!modal) return;

        modal.querySelectorAll('select.settings-select').forEach((selectEl) => {
            if (selectEl.dataset.waveSelectBound === '1') return;
            selectEl.dataset.waveSelectBound = '1';

            const wrap = document.createElement('div');
            wrap.className = 'wave-select';
            selectEl.parentNode.insertBefore(wrap, selectEl);
            wrap.appendChild(selectEl);
            selectEl.classList.add('wave-select-native');
            selectEl.tabIndex = -1;

            const trigger = document.createElement('button');
            trigger.type = 'button';
            trigger.className = 'wave-select-trigger';
            trigger.setAttribute('aria-haspopup', 'listbox');
            trigger.setAttribute('aria-expanded', 'false');
            const labelId = selectEl.id ? `${selectEl.id}-label` : '';
            if (labelId) trigger.id = `${selectEl.id}-trigger`;
            if (selectEl.getAttribute('aria-label')) {
                trigger.setAttribute('aria-label', selectEl.getAttribute('aria-label'));
            }

            const labelSpan = document.createElement('span');
            labelSpan.className = 'wave-select-label';
            trigger.appendChild(labelSpan);

            const chevron = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
            chevron.setAttribute('class', 'wave-select-chevron');
            chevron.setAttribute('viewBox', '0 0 24 24');
            chevron.setAttribute('fill', 'none');
            chevron.setAttribute('stroke', 'currentColor');
            chevron.setAttribute('stroke-width', '2.25');
            chevron.setAttribute('stroke-linecap', 'round');
            chevron.setAttribute('stroke-linejoin', 'round');
            chevron.setAttribute('aria-hidden', 'true');
            const path = document.createElementNS('http://www.w3.org/2000/svg', 'path');
            path.setAttribute('d', 'm6 9 6 6 6-6');
            chevron.appendChild(path);
            trigger.appendChild(chevron);

            const menu = document.createElement('div');
            menu.className = 'wave-select-menu hidden';
            menu.setAttribute('role', 'listbox');

            Array.from(selectEl.options).forEach((opt) => {
                const optBtn = document.createElement('button');
                optBtn.type = 'button';
                optBtn.className = 'wave-select-option';
                optBtn.setAttribute('role', 'option');
                optBtn.dataset.value = opt.value;
                optBtn.textContent = opt.textContent;
                optBtn.addEventListener('click', (e) => {
                    e.stopPropagation();
                    if (selectEl.value !== opt.value) {
                        selectEl.value = opt.value;
                        selectEl.dispatchEvent(new Event('change', { bubbles: true }));
                    } else {
                        this._syncSelectDisplay(selectEl);
                    }
                    this._closeAllSelectMenus();
                    trigger.focus({ preventScroll: true });
                });
                menu.appendChild(optBtn);
            });

            trigger.addEventListener('click', (e) => {
                e.stopPropagation();
                const isOpen = wrap.classList.contains('is-open');
                this._closeAllSelectMenus(isOpen ? null : wrap);
                if (!isOpen) {
                    wrap.classList.add('is-open');
                    menu.classList.remove('hidden');
                    trigger.setAttribute('aria-expanded', 'true');
                    const rect = menu.getBoundingClientRect();
                    if (rect.bottom > window.innerHeight - 16) {
                        wrap.classList.add('is-open-up');
                    } else {
                        wrap.classList.remove('is-open-up');
                    }
                }
            });

            wrap.appendChild(trigger);
            wrap.appendChild(menu);
            this._syncSelectDisplay(selectEl);
        });

        if (!this._selectOutsideBound) {
            this._selectOutsideBound = true;
            document.addEventListener('click', (e) => {
                if (!e.target?.closest?.('.wave-select')) {
                    this._closeAllSelectMenus();
                }
            });
            document.addEventListener('keydown', (e) => {
                if (e.key === 'Escape') {
                    this._closeAllSelectMenus();
                }
            });
        }
    },

    _closeAllSelectMenus(keepOpenWrap = null) {
        if (typeof document === 'undefined') return;
        document.querySelectorAll('.wave-select').forEach((wrap) => {
            if (wrap === keepOpenWrap) return;
            wrap.classList.remove('is-open', 'is-open-up');
            wrap.querySelector('.wave-select-menu')?.classList.add('hidden');
            wrap.querySelector('.wave-select-trigger')?.setAttribute('aria-expanded', 'false');
        });
    },

    _syncSelectDisplay(selectEl) {
        if (!selectEl) return;
        const wrap = selectEl.closest?.('.wave-select');
        if (!wrap) return;
        const selectedOption = selectEl.options?.[selectEl.selectedIndex];
        const labelEl = wrap.querySelector('.wave-select-label');
        if (labelEl && selectedOption) {
            labelEl.textContent = selectedOption.textContent;
        }
        wrap.querySelectorAll('.wave-select-option').forEach((optBtn) => {
            const isSelected = optBtn.dataset.value === selectEl.value;
            optBtn.classList.toggle('is-selected', isSelected);
            optBtn.setAttribute('aria-selected', isSelected ? 'true' : 'false');
        });
    },

    _syncAllSelectDisplays() {
        if (typeof document === 'undefined') return;
        document.querySelectorAll('#audio-settings-modal select.settings-select').forEach((sel) => {
            this._syncSelectDisplay(sel);
        });
    },

    _getEqVisualMetrics(val) {
        const clamped = Math.max(-12, Math.min(12, Number(val) || 0));
        const pct = ((clamped + 12) / 24) * 100;
        const fillBottom = clamped >= 0 ? 50 : pct;
        const fillHeight = Math.abs(pct - 50);
        return { clamped, pct, fillBottom, fillHeight };
    },

    _updateEqBandVisual(colEl, val) {
        if (!colEl) return;
        const { clamped, pct, fillBottom, fillHeight } = this._getEqVisualMetrics(val);
        const fillEl = colEl.querySelector('.eq-band-fill');
        const thumbEl = colEl.querySelector('.eq-band-thumb');
        const dbEl = colEl.querySelector('.eq-band-db');
        if (fillEl) {
            fillEl.style.bottom = `${fillBottom}%`;
            fillEl.style.height = `${fillHeight}%`;
        }
        if (thumbEl) {
            thumbEl.style.bottom = `calc(${pct}% - 8px)`;
        }
        if (dbEl) {
            dbEl.textContent = clamped > 0 ? `+${clamped}` : String(clamped);
            dbEl.classList.toggle('is-active', clamped !== 0);
        }
    },

    _renderEqSliders() {
        const container = document.getElementById('audio-eq-sliders');
        if (!container || typeof AudioDSP === 'undefined') return;

        const labels = ['32', '64', '125', '250', '500', '1K', '2K', '4K', '8K', '16K'];
        container.innerHTML = AudioDSP.FREQUENCIES.map((freq, idx) => {
            const val = AudioDSP.settings.bands[idx] || 0;
            const { clamped, pct, fillBottom, fillHeight } = this._getEqVisualMetrics(val);
            return `
                <div class="eq-band-col">
                    <span class="eq-band-db${clamped !== 0 ? ' is-active' : ''}" id="eq-db-${idx}">${clamped > 0 ? `+${clamped}` : clamped}</span>
                    <div class="eq-band-track-wrap">
                        <div class="eq-band-visual" aria-hidden="true">
                            <div class="eq-band-rail"></div>
                            <div class="eq-band-zero-tick"></div>
                            <div class="eq-band-fill" style="bottom: ${fillBottom}%; height: ${fillHeight}%;"></div>
                            <div class="eq-band-thumb" style="bottom: calc(${pct}% - 8px);"></div>
                        </div>
                        <input type="range" class="eq-band-slider" data-band="${idx}" min="-12" max="12" step="0.5" value="${clamped}" aria-label="${labels[idx]} Hz">
                    </div>
                    <span class="eq-band-freq">${labels[idx]}</span>
                </div>
            `;
        }).join('');

        container.querySelectorAll('.eq-band-slider').forEach((slider) => {
            slider.addEventListener('input', (e) => {
                const idx = parseInt(e.target.dataset.band, 10);
                const val = parseFloat(e.target.value);
                this._updateEqBandVisual(e.target.closest('.eq-band-col'), val);
                AudioDSP.setBandGain(idx, val);
                const presetSel = document.getElementById('audio-eq-preset');
                if (presetSel) {
                    presetSel.value = 'custom';
                    this._syncSelectDisplay(presetSel);
                }
            });
        });
    },

    async loadProviders() {
        if (!this._hasAuthSession()) {
            this.servers = [];
            this.streamToken = '';
            this.renderProvidersList();
            return;
        }
        try {
            const res = await API.get('/api/providers');
            if (res && Array.isArray(res.providers)) {
                this.servers = res.providers;
                this.streamToken = res.stream_token || '';
                this.renderProvidersList();
            }
        } catch (e) {
            console.debug('Provider load skipped:', e);
        }
    },

    async ensureStreamToken() {
        if (this.streamToken) return this.streamToken;
        if (!this._hasAuthSession()) return '';
        try {
            const res = await API.get('/api/providers/stream-token');
            if (res && res.stream_token) {
                this.streamToken = res.stream_token;
                return this.streamToken;
            }
        } catch (e) {}
        return '';
    },

    async addProviderFromForm() {
        if (!this._hasAuthSession()) {
            if (typeof showToast === 'function') {
                showToast('Sign in to save personal Navidrome / Jellyfin / Plex servers', 'info');
            }
            return;
        }

        const name = document.getElementById('provider-name-input')?.value?.trim() || 'My Lossless Server';
        const providerType = document.getElementById('provider-type-select')?.value || 'navidrome';
        const baseUrl = document.getElementById('provider-url-input')?.value?.trim() || '';
        const username = document.getElementById('provider-username-input')?.value?.trim() || '';
        const secret = document.getElementById('provider-secret-input')?.value?.trim() || '';
        const submitBtn = document.getElementById('btn-provider-submit');

        if (!baseUrl || !secret) return;
        if (submitBtn) submitBtn.disabled = true;

        try {
            const res = await API.post('/api/providers', {
                name,
                provider_type: providerType,
                base_url: baseUrl,
                username,
                secret,
            });
            if (res && res.provider) {
                this.streamToken = res.stream_token || this.streamToken;
                document.getElementById('provider-add-form')?.reset();
                this._syncSelectDisplay(document.getElementById('provider-type-select'));
                if (typeof Auth !== 'undefined' && typeof Auth.resetPasswordVisibility === 'function') {
                    Auth.resetPasswordVisibility(['provider-secret-input']);
                }
                await this.loadProviders();
                if (typeof showToast === 'function') {
                    showToast(`Connected to ${res.provider.name}`, 'success');
                }
            }
        } catch (err) {
            if (typeof showToast === 'function') {
                showToast(err?.message || 'Failed to connect media server', 'error');
            }
        } finally {
            if (submitBtn) submitBtn.disabled = false;
        }
    },

    async removeProvider(providerId) {
        if (!providerId) return;
        try {
            await API.delete(`/api/providers/${encodeURIComponent(providerId)}`);
            await this.loadProviders();
            if (typeof showToast === 'function') {
                showToast('Media server disconnected', 'info');
            }
        } catch (e) {
            if (typeof showToast === 'function') {
                showToast('Failed to remove server', 'error');
            }
        }
    },

    async browseProvider(providerId) {
        try {
            const res = await API.get(`/api/providers/${encodeURIComponent(providerId)}/tracks?limit=40`);
            const tracks = res?.tracks || [];
            if (!tracks.length) {
                if (typeof showToast === 'function') showToast('No audio tracks returned from server', 'info');
                return;
            }
            this.closeModal();
            if (typeof navigateTo === 'function') navigateTo('library');
            const container = document.getElementById('library-content');
            if (container) {
                this._renderServerTracksInto(container, tracks);
            }
        } catch (e) {
            if (typeof showToast === 'function') showToast('Could not browse media server', 'error');
        }
    },

    _renderServerTracksInto(container, tracks) {
        this._lastBrowsedTracks = tracks;
        container.classList.remove('hidden');
        document.getElementById('library-extract-panel')?.classList.add('hidden');
        container.innerHTML = `
            <div class="section-header-row">
                <div>
                    <h2 class="section-title">Lossless Server Library (${tracks.length})</h2>
                    <p class="section-subtitle">Zero-transcode FLAC / ALAC playback</p>
                </div>
                <button type="button" class="btn btn-primary" onclick="Providers.playBrowsedIndex(0)">Play All</button>
            </div>
            <div class="track-list">
                ${tracks.map((t, i) => `
                    <div class="track-row" data-video-id="${escapeHtml(t.video_id)}" onclick="Providers.playBrowsedIndex(${i})">
                        <div class="track-row-art">
                            <img src="${escapeHtml(t.thumbnail || '')}" alt="" loading="lazy" onerror="this.style.display='none'">
                        </div>
                        <div class="track-row-info">
                            <div class="track-row-title">${escapeHtml(t.title)}</div>
                            <div class="track-row-artist">${escapeHtml(t.artist)}${t.quality_label ? ` • ${escapeHtml(t.quality_label)}` : ''}</div>
                        </div>
                        <div class="track-row-duration">${typeof formatDuration === 'function' ? formatDuration(t.duration) : ''}</div>
                    </div>
                `).join('')}
            </div>
        `;
    },

    playBrowsedIndex(index) {
        const tracks = this._lastBrowsedTracks || [];
        if (!tracks[index] || typeof Player === 'undefined') return;
        Player.setQueue(tracks, index);
        Player.play(tracks[index]);
    },

    renderProvidersList() {
        const listEl = document.getElementById('provider-servers-list');
        if (!listEl) return;

        if (!this._hasAuthSession()) {
            listEl.innerHTML = `<p class="provider-hint">Sign in to connect personal Navidrome, Subsonic, Jellyfin, or Plex servers.</p>`;
            return;
        }
        if (!this.servers.length) {
            listEl.innerHTML = `<p class="provider-hint">No lossless media servers connected yet.</p>`;
            return;
        }

        listEl.innerHTML = this.servers.map((srv) => `
            <div class="provider-server-row">
                <div class="provider-server-meta">
                    <div class="provider-server-name">${escapeHtml(srv.name)} <span class="badge">${escapeHtml(srv.provider_type)}</span></div>
                    <div class="provider-server-url">${escapeHtml(srv.base_url)} • ${escapeHtml(srv.status || 'connected')}</div>
                </div>
                <div class="provider-server-actions">
                    <button type="button" class="btn btn-secondary btn-sm" onclick="Providers.browseProvider('${escapeHtml(srv.id)}')">Browse</button>
                    <button type="button" class="btn btn-ghost btn-sm" onclick="Providers.removeProvider('${escapeHtml(srv.id)}')">Remove</button>
                </div>
            </div>
        `).join('');
    },

    async _syncMusicKitCard() {
        const statusEl = document.getElementById('musickit-status-text');
        const btnEl = document.getElementById('btn-musickit-connect');
        if (!statusEl || !btnEl || typeof MusicKitEngine === 'undefined') return;

        const token = await MusicKitEngine.checkAvailability();
        if (!token) {
            statusEl.textContent = 'Not configured on server (.env requires APPLE_TEAM_ID, APPLE_KEY_ID, APPLE_PRIVATE_KEY).';
            btnEl.textContent = 'Setup Info';
            return;
        }
        if (MusicKitEngine.authorized) {
            statusEl.textContent = 'Connected — Apple Music catalog search & playback enabled.';
            btnEl.textContent = 'Disconnect Apple Music';
        } else {
            statusEl.textContent = 'Ready — sign in with your Apple Music subscription.';
            btnEl.textContent = 'Sign In with Apple Music';
        }
    },

    async searchHybrid(query, limit = 10) {
        const tasks = [];
        if (this._hasAuthSession() && this.servers.length > 0) {
            tasks.push(
                API.get(`/api/providers/search?q=${encodeURIComponent(query)}&limit=${limit}`)
                    .then(r => r?.results || [])
                    .catch(() => [])
            );
        }
        if (typeof MusicKitEngine !== 'undefined' && MusicKitEngine.authorized) {
            tasks.push(MusicKitEngine.searchCatalog(query, limit).catch(() => []));
        }
        if (!tasks.length) return [];
        const batches = await Promise.all(tasks);
        return batches.flat();
    },
};

document.addEventListener('DOMContentLoaded', () => {
    Providers.init();
});
window.Providers = Providers;
