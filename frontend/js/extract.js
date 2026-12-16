/**
 * Wave — Link Audio Extractor
 * Handles audio extraction from YouTube, Instagram, Twitter/X, TikTok, Reddit, etc.
 * Supports 'Same Audio' (exact duration) and 'Original Song' (full-length matching).
 */

const Extract = {
    currentExtractedTrack: null,
    selectedMode: 'same', // 'same' or 'original'

    init() {
        this.bindEvents();
        // Note: loadHistory() is loaded lazily on navigation to #extract tab to eliminate unwanted startup API calls
    },

    bindEvents() {
        const urlInput = document.getElementById('extract-url-input');
        const clearBtn = document.getElementById('btn-extract-clear');
        const pasteBtn = document.getElementById('btn-extract-paste');
        const submitBtn = document.getElementById('btn-extract-submit');
        const clearHistoryBtn = document.getElementById('btn-clear-extract-history');

        // Mode cards toggle
        const modeCardSame = document.getElementById('mode-card-same');
        const modeCardOriginal = document.getElementById('mode-card-original');

        if (modeCardSame && modeCardOriginal) {
            modeCardSame.addEventListener('click', () => {
                this.selectedMode = 'same';
                modeCardSame.classList.add('active');
                modeCardOriginal.classList.remove('active');
                const radio = modeCardSame.querySelector('input[type="radio"]');
                if (radio) radio.checked = true;
            });

            modeCardOriginal.addEventListener('click', () => {
                this.selectedMode = 'original';
                modeCardOriginal.classList.add('active');
                modeCardSame.classList.remove('active');
                const radio = modeCardOriginal.querySelector('input[type="radio"]');
                if (radio) radio.checked = true;
            });
        }

        // URL Input changes
        if (urlInput) {
            urlInput.addEventListener('input', () => {
                if (urlInput.value.trim()) {
                    clearBtn?.classList.remove('hidden');
                } else {
                    clearBtn?.classList.add('hidden');
                }
            });

            urlInput.addEventListener('keydown', (e) => {
                if (e.key === 'Enter') {
                    e.preventDefault();
                    this.handleExtract();
                }
            });
        }

        // Clear button
        if (clearBtn && urlInput) {
            clearBtn.addEventListener('click', () => {
                urlInput.value = '';
                clearBtn.classList.add('hidden');
                urlInput.focus();
            });
        }

        // Paste button
        if (pasteBtn && urlInput) {
            pasteBtn.addEventListener('click', async () => {
                try {
                    const text = await navigator.clipboard.readText();
                    if (text) {
                        urlInput.value = text.trim();
                        clearBtn?.classList.remove('hidden');
                        showToast('Link pasted from clipboard', 'info');
                    }
                } catch (err) {
                    showToast('Please allow clipboard permissions or paste manually', 'warning');
                }
            });
        }

        // Submit Extract button
        if (submitBtn) {
            submitBtn.addEventListener('click', () => this.handleExtract());
        }

        // Clear history button
        if (clearHistoryBtn) {
            clearHistoryBtn.addEventListener('click', () => this.clearHistory());
        }
    },

    async handleExtract() {
        const urlInput = document.getElementById('extract-url-input');
        const loadingEl = document.getElementById('extract-loading');
        const loadingText = document.getElementById('extract-loading-text');
        const errorEl = document.getElementById('extract-error');
        const errorMsg = document.getElementById('extract-error-msg');
        const resultEl = document.getElementById('extract-result');
        const submitBtn = document.getElementById('btn-extract-submit');

        const url = urlInput ? urlInput.value.trim() : '';
        if (!url) {
            showToast('Please paste or enter a URL first', 'warning');
            urlInput?.focus();
            return;
        }

        // Reset display states
        errorEl?.classList.add('hidden');
        resultEl?.classList.add('hidden');
        loadingEl?.classList.remove('hidden');
        if (submitBtn) submitBtn.disabled = true;

        if (loadingText) {
            loadingText.textContent = this.selectedMode === 'original'
                ? 'Extracting and searching for the full original song...'
                : 'Extracting exact audio from link...';
        }

        try {
            const data = await API.post('/api/extract', {
                url: url,
                mode: this.selectedMode
            });

            loadingEl?.classList.add('hidden');
            if (submitBtn) submitBtn.disabled = false;

            if (data && data.success && data.track) {
                this.currentExtractedTrack = data.track;
                this.renderResult(data.track, data.mode, data.platform);
                showToast(
                    data.mode === 'original' && data.track.matched_original
                        ? 'Found original full-length song!'
                        : 'Audio extracted successfully!',
                    'success'
                );
                try {
                    const entry = {
                        id: data.track.video_id || `local_${Date.now()}`,
                        url,
                        title: data.track.title || data.track.track_name || 'Extracted Track',
                        artist: /^unknown(\s+artist)?$/i.test(String(data.track.artist || '').trim()) ? '' : (data.track.artist || ''),
                        movie: data.track.movie || '',
                        language: data.track.language || '',
                        thumbnail: data.track.thumbnail || data.track.album_art || '',
                        duration: data.track.duration || 0,
                        platform: data.platform || data.track.platform || 'Web Link',
                        mode: data.mode || this.selectedMode,
                        track: data.track,
                    };
                    let list = JSON.parse(localStorage.getItem('wave_extract_history') || '[]');
                    list = this._dedupeHistory([entry, ...list]).slice(0, 15);
                    localStorage.setItem('wave_extract_history', JSON.stringify(list));
                } catch (e) {}
                this.loadHistory();
            } else {
                throw new Error(data?.error || 'Could not extract audio from this link.');
            }
        } catch (err) {
            loadingEl?.classList.add('hidden');
            if (submitBtn) submitBtn.disabled = false;

            if (errorEl && errorMsg) {
                errorMsg.textContent = err.message || 'Could not extract audio from this link. Make sure the link is public and accessible.';
                errorEl.classList.remove('hidden');
                safeCreateIcons({ nodes: [errorEl] });
            }
            showToast('Extraction failed. Please check the link.', 'error');
        }
    },

    renderResult(track, mode, platform) {
        const resultContainer = document.getElementById('extract-result');
        if (!resultContainer) return;

        const title = escapeHtml(track.title || track.track_name || 'Extracted Song');
        const rawArtist = /^unknown(\s+artist)?$/i.test(String(track.artist || '').trim()) ? '' : (track.artist || '');
        const artist = escapeHtml(rawArtist);
        const movie = escapeHtml(track.movie || '');
        const language = escapeHtml(track.language || '');
        const durationStr = formatDuration(track.duration || 0);
        const platformName = escapeHtml(platform || track.platform || 'Web Link');

        const subtitle = movie
            ? `${movie}${language ? ` • ${language}` : ''}`
            : `${artist}${language ? ` • ${language}` : ''}`;

        const modeBadge = mode === 'original' && track.matched_original
            ? '<span class="extract-platform-tag"><i data-lucide="disc-3"></i> Full Original Song</span>'
            : '<span class="extract-platform-tag"><i data-lucide="scissors"></i> Extracted Clip</span>';

        const safeTrackJson = JSON.stringify(track).replace(/"/g, '&quot;');

        const isLiked = typeof Library !== 'undefined' ? Library.isLiked(track.video_id) : false;

        const cleanArt = typeof getProfessionalTrackArtwork === 'function' ? getProfessionalTrackArtwork(track) : (track.thumbnail || track.album_art || '');
        resultContainer.innerHTML = `
            <div class="extract-result-card">
                <div class="extract-result-art${cleanArt ? '' : ' no-art'}">
                    <img src="${escapeHtml(cleanArt)}"
                         alt="${title}"
                         loading="lazy"
                         referrerpolicy="no-referrer"
                         onerror="this.style.display='none';this.parentElement?.classList.add('no-art');">
                </div>
                <div class="extract-result-details">
                    <div class="extract-badge-row">
                        <span class="extract-platform-tag"><i data-lucide="link"></i> ${platformName}</span>
                        ${modeBadge}
                    </div>
                    <div class="extract-result-title">${title}</div>
                    <div class="extract-result-subtitle">${subtitle} • ${durationStr}</div>

                    <div class="extract-result-actions">
                        <button class="btn btn-primary" id="btn-extract-play">
                            <i data-lucide="play"></i> Play Now
                        </button>
                        <button class="btn btn-secondary" id="btn-extract-download">
                            <i data-lucide="download"></i> Download MP3
                        </button>
                        <button class="btn btn-secondary" id="btn-extract-playlist">
                            <i data-lucide="plus"></i> Add to Playlist
                        </button>
                        <button class="btn btn-secondary btn-like ${isLiked ? 'liked' : ''}" id="btn-extract-like" data-video-id="${escapeHtml(track.video_id || '')}">
                            <i data-lucide="heart" ${isLiked ? 'style="fill: var(--color-error); color: var(--color-error);"' : ''}></i>
                            <span id="extract-like-text">${isLiked ? 'Liked' : 'Like'}</span>
                        </button>
                        <button class="btn btn-secondary" id="btn-extract-queue">
                            <i data-lucide="list-plus"></i> Add to Queue
                        </button>
                    </div>
                </div>
            </div>
        `;

        resultContainer.classList.remove('hidden');
        safeCreateIcons({ nodes: [resultContainer] });

        // Bind Action Buttons
        document.getElementById('btn-extract-play')?.addEventListener('click', () => {
            this.playTrack(track);
        });

        document.getElementById('btn-extract-download')?.addEventListener('click', () => {
            this.downloadTrack(track);
        });

        document.getElementById('btn-extract-playlist')?.addEventListener('click', () => {
            if (typeof Library !== 'undefined') {
                Library.openAddToPlaylistModal(track.video_id, track);
            }
        });

        document.getElementById('btn-extract-like')?.addEventListener('click', async () => {
            if (typeof Library !== 'undefined') {
                const nowLiked = await Library.toggleLike(track.video_id, track);
                const btn = document.getElementById('btn-extract-like');
                const textEl = document.getElementById('extract-like-text');
                if (btn) {
                    btn.classList.toggle('liked', nowLiked);
                    if (textEl) textEl.textContent = nowLiked ? 'Liked' : 'Like';
                    const icon = btn.querySelector('i');
                    if (icon) {
                        if (nowLiked) {
                            icon.style.fill = 'var(--color-error)';
                            icon.style.color = 'var(--color-error)';
                        } else {
                            icon.style.fill = 'none';
                            icon.style.color = '';
                        }
                    }
                    safeCreateIcons({ nodes: [btn] });
                }
            }
        });

        document.getElementById('btn-extract-queue')?.addEventListener('click', () => {
            if (typeof Player !== 'undefined') {
                Player.addToQueue(track);
                showToast(`Added "${title}" to queue`);
            }
        });
    },

    playTrack(track) {
        if (!track) return;
        if (typeof Player !== 'undefined') {
            Player.setQueue([track], 0);
            Player.play(track);
            showToast(`Playing: ${track.track_name || track.title}`, 'info');
        }
    },

    downloadTrack(track) {
        if (!track) return;
        const title = track.title || track.track_name || 'extracted_song';
        const artist = track.movie || track.artist || 'artist';

        const apiBase = (typeof API !== 'undefined' && API.baseUrl) ? API.baseUrl : '';
        const downloadUrl = track.video_id && track.video_id.startsWith('ext_')
            ? `${apiBase}/api/extract/download/${track.video_id}?title=${encodeURIComponent(title)}&artist=${encodeURIComponent(artist)}`
            : `${apiBase}/api/stream/${track.video_id}/download?title=${encodeURIComponent(title)}&artist=${encodeURIComponent(artist)}`;

        showToast(`Starting download: ${title}...`, 'info');
        const link = document.createElement('a');
        link.href = downloadUrl;
        link.download = `${title}.mp3`;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
    },

    _canonicalUrl(rawUrl) {
        const raw = String(rawUrl || '').trim();
        if (!raw) return '';
        try {
            const u = new URL(raw.startsWith('http') ? raw : `https://${raw}`);
            const host = u.hostname.toLowerCase().replace(/^www\./, '');
            const parts = u.pathname.split('/').filter(Boolean);
            let ytId = '';
            if (host === 'youtu.be' && parts[0]) {
                ytId = parts[0];
            } else if (['youtube.com', 'm.youtube.com', 'music.youtube.com', 'youtube-nocookie.com'].includes(host)) {
                if (u.pathname === '/watch') ytId = u.searchParams.get('v') || '';
                else if (parts.length >= 2 && ['shorts', 'embed', 'live', 'v'].includes(parts[0])) ytId = parts[1];
            }
            if (/^[A-Za-z0-9_-]{11}$/.test(ytId)) return `yt:${ytId}`;

            const tracking = new Set(['si', 'igsh', 'igshid', 'fbclid', 'gclid', 's', 't', 'ref', 'ref_src', '_r', 'sender_device', 'is_from_webapp', 'feature', 'pp']);
            const kept = [];
            u.searchParams.forEach((val, key) => {
                const k = key.toLowerCase();
                if (!tracking.has(k) && !k.startsWith('utm_')) kept.push([key, val]);
            });
            kept.sort((a, b) => a[0].localeCompare(b[0]) || a[1].localeCompare(b[1]));
            const q = kept.map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(v)}`).join('&');
            const path = u.pathname.replace(/\/+$/, '') || '/';
            return `${u.protocol.toLowerCase()}//${host}${u.port ? ':' + u.port : ''}${path}${q ? '?' + q : ''}`;
        } catch (e) {
            return raw;
        }
    },

    _dedupeHistory(items) {
        if (!Array.isArray(items)) return [];
        const seenVidDur = new Set();
        const seenUrlDur = new Set();
        const out = [];
        for (const item of items) {
            if (!item || typeof item !== 'object') continue;
            const dur = Number(item.duration || item.track?.duration || 0);
            const rawVid = String(item.track?.video_id || '').trim();
            const vid = rawVid && !/^https?:\/\//i.test(rawVid) ? rawVid : '';
            const canon = this._canonicalUrl(item.url || item.track?.source_url || '');
            const vidKey = vid ? `${vid}::${dur}` : '';
            const urlKey = canon ? `${canon}::${dur}` : '';
            if ((vidKey && seenVidDur.has(vidKey)) || (urlKey && seenUrlDur.has(urlKey))) {
                continue;
            }
            if (vidKey) seenVidDur.add(vidKey);
            if (urlKey) seenUrlDur.add(urlKey);
            out.push(item);
        }
        return out;
    },

    _isLoadingHistory: false,
    _historyRequestSeq: 0,

    async loadHistory(force = false) {
        const container = document.getElementById('extract-history-list');
        if (!container) return;
        if (this._isLoadingHistory && !force) return;

        const reqSeq = ++this._historyRequestSeq;
        this._isLoadingHistory = true;

        let historyItems = [];

        // 1. Try local storage first
        try {
            const raw = localStorage.getItem('wave_extract_history');
            if (raw) historyItems = this._dedupeHistory(JSON.parse(raw));
        } catch (e) {}

        // 2. Fetch from backend API only when authenticated
        const hasAuthSession = (typeof Auth !== 'undefined' && typeof Auth.hasSession === 'function')
            ? Auth.hasSession()
            : Boolean(typeof AppState !== 'undefined' && AppState.isAuthenticated && localStorage.getItem('wave_access_token'));
        try {
            if (hasAuthSession) {
                const data = await API.get('/api/extract/history?limit=15', { cache: 'no-store' });
                if (reqSeq !== this._historyRequestSeq) return;
                if (data && Array.isArray(data.history)) {
                    historyItems = this._dedupeHistory(data.history);
                    localStorage.setItem('wave_extract_history', JSON.stringify(historyItems));
                }
            }
        } catch (e) {} finally {
            if (reqSeq === this._historyRequestSeq) {
                this._isLoadingHistory = false;
            }
        }

        if (reqSeq !== this._historyRequestSeq) return;
        this._renderHistoryList(historyItems, container);
    },

    _renderHistoryList(historyItems, container = document.getElementById('extract-history-list')) {
        if (!container) return;
        this._historyCache = Array.isArray(historyItems) ? historyItems : [];

        if (this._historyCache.length === 0) {
            container.innerHTML = `
                <div class="empty-state" style="padding: 24px 0;">
                    <i data-lucide="link"></i>
                    <p>No links extracted yet. Paste a link above to begin.</p>
                </div>
            `;
            safeCreateIcons({ nodes: [container] });
            return;
        }

        container.innerHTML = this._historyCache.map((item, index) => {
            const track = item.track || {
                video_id: item.url,
                title: item.title,
                track_name: item.title,
                artist: item.artist,
                movie: item.movie,
                language: item.language,
                thumbnail: item.thumbnail,
                duration: item.duration,
                platform: item.platform,
            };

            const title = escapeHtml(item.title || 'Extracted Track');
            const rawArtist = /^unknown(\s+artist)?$/i.test(String(item.artist || '').trim()) ? '' : (item.artist || '');
            const artist = escapeHtml(rawArtist);
            const movie = escapeHtml(item.movie || '');
            const language = escapeHtml(item.language || '');
            const durationStr = formatDuration(item.duration || 0);
            const platform = escapeHtml(item.platform || 'Web Link');

            const subtitleHtml = movie
                ? `<span class="track-movie">${movie}</span>${language ? `<span class="track-lang-dot">•</span><span class="track-lang-text">${language}</span>` : ''}`
                : `<span class="track-movie">${artist}</span>${language ? `<span class="track-lang-dot">•</span><span class="track-lang-text">${language}</span>` : ''}`;

            const safeTrackJson = JSON.stringify(track).replace(/"/g, '&quot;');

            const safeThumb = escapeHtml(typeof getProfessionalTrackArtwork === 'function' ? getProfessionalTrackArtwork(track) : (item.thumbnail || ''));
            const safeVid = escapeHtml(track.video_id || '');
            const safeItemId = escapeHtml(String(item.id || index));

            return `
                <div class="extract-history-item" role="button" tabindex="0" onclick="Extract.playTrack(Extract.getHistoryTrack(${index}))" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();Extract.playTrack(Extract.getHistoryTrack(${index}));}">
                    <div class="track-row-art${safeThumb ? '' : ' no-art'}">
                        <img src="${safeThumb}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.style.display='none';this.parentElement?.classList.add('no-art');">
                    </div>
                    <div class="track-row-info">
                        <div class="track-row-title">
                            <span>${title}</span>
                            <span class="extract-platform-tag">${platform}</span>
                        </div>
                        <div class="track-row-artist">${subtitleHtml}</div>
                    </div>
                    <div class="track-row-duration">${durationStr}</div>
                    <div class="track-row-actions">
                        <button class="btn-icon" onclick="event.stopPropagation(); Extract.downloadTrack(Extract.getHistoryTrack(${index}))" title="Download">
                            <i data-lucide="download"></i>
                        </button>
                        <button class="btn-icon btn-like ${typeof Library !== 'undefined' && Library.isLiked(track.video_id) ? 'liked' : ''}"
                                data-video-id="${safeVid}"
                                onclick="event.stopPropagation(); Library.toggleLike('${safeVid}', ${safeTrackJson})"
                                title="Like">
                            <i data-lucide="heart" ${typeof Library !== 'undefined' && Library.isLiked(track.video_id) ? 'style="fill: var(--color-error); color: var(--color-error);"' : ''}></i>
                        </button>
                        <button class="btn-icon" onclick="event.stopPropagation(); Library.openAddToPlaylistModal('${safeVid}', ${safeTrackJson})" title="Add to playlist">
                            <i data-lucide="plus"></i>
                        </button>
                        <button class="btn-icon" onclick="event.stopPropagation(); Extract.deleteHistoryItem('${safeItemId}')" title="Delete from history">
                            <i data-lucide="trash-2"></i>
                        </button>
                    </div>
                </div>
            `;
        }).join('');

        safeCreateIcons({ nodes: [container] });
    },

    getHistoryTrack(index) {
        if (this._historyCache && this._historyCache[index]) {
            return this._historyCache[index].track || this._historyCache[index];
        }
        return null;
    },

    async deleteHistoryItem(id) {
        this._historyRequestSeq += 1;
        this._isLoadingHistory = false;

        const filteredCache = (this._historyCache || []).filter(
            (item, idx) => String(item.id) !== String(id) && String(idx) !== String(id)
        );
        try {
            let list = JSON.parse(localStorage.getItem('wave_extract_history') || '[]');
            list = list.filter((item, idx) => String(item.id) !== String(id) && String(idx) !== String(id));
            localStorage.setItem('wave_extract_history', JSON.stringify(list));
            if (filteredCache.length === 0 && list.length > 0) {
                this._renderHistoryList(list);
            } else {
                this._renderHistoryList(filteredCache);
            }
        } catch (e) {
            this._renderHistoryList(filteredCache);
        }

        const hasAuthSession = (typeof Auth !== 'undefined' && typeof Auth.hasSession === 'function')
            ? Auth.hasSession()
            : Boolean(typeof AppState !== 'undefined' && AppState.isAuthenticated && localStorage.getItem('wave_access_token'));
        try {
            if (hasAuthSession) {
                await API.delete(`/api/extract/history/${encodeURIComponent(id)}`);
                await this.loadHistory(true);
            }
        } catch (e) {}

        showToast('Item removed from extraction history', 'info');
    },

    async clearHistory() {
        this._historyRequestSeq += 1;
        this._isLoadingHistory = false;

        try {
            localStorage.removeItem('wave_extract_history');
        } catch (e) {}
        this._renderHistoryList([]);

        const hasAuthSession = (typeof Auth !== 'undefined' && typeof Auth.hasSession === 'function')
            ? Auth.hasSession()
            : Boolean(typeof AppState !== 'undefined' && AppState.isAuthenticated && localStorage.getItem('wave_access_token'));
        try {
            if (hasAuthSession) {
                await API.delete('/api/extract/history');
                await this.loadHistory(true);
            }
        } catch (e) {}

        showToast('Extraction history cleared', 'info');
    }
};

window.Extract = Extract;
