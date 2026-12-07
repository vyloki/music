/**
 * Wave — Synced Lyrics Module
 * High-Precision real-time lyric synchronization engine with sub-millisecond accuracy,
 * fluid viewport centering, interactive seek-to-line, and Wave Auto-Sync Engine.
 * 
 * Automatically compensates for channel bumpers & intro advertisements (e.g. Saregama, Aditya Music)
 * without requiring manual user calibration.
 */

const Lyrics = {
    syncedLines: [],
    activeIndex: -1,
    currentTrackId: null,
    syncOffset: 0.0,
    siugMode: false,
    isUserScrolling: false,
    userScrollTimeout: null,
    _initializedEvents: false,

    init() {
        if (this._initializedEvents) return;
        this._initializedEvents = true;

        const bodyEl = document.getElementById('lyrics-body');
        if (bodyEl) {
            const handleUserScroll = () => {
                this.isUserScrolling = true;
                if (this.userScrollTimeout) {
                    clearTimeout(this.userScrollTimeout);
                }
                this.userScrollTimeout = setTimeout(() => {
                    this.isUserScrolling = false;
                    this.scrollToActiveLine();
                }, 3000);
            };

            bodyEl.addEventListener('touchstart', handleUserScroll, { passive: true });
            bodyEl.addEventListener('touchmove', handleUserScroll, { passive: true });
            bodyEl.addEventListener('wheel', handleUserScroll, { passive: true });
        }
    },

    async loadLyrics(track) {
        if (!track || !track.video_id) return;
        this.init();

        const contentEl = document.getElementById('lyrics-content');
        const loadingEl = document.getElementById('lyrics-loading');
        const badgeEl = document.getElementById('lyrics-badge');

        // Update header & artwork
        const titleEl = document.getElementById('lyrics-track-name');
        const artistEl = document.getElementById('lyrics-artist');
        if (titleEl) titleEl.textContent = track.track_name || track.title || 'Unknown';
        if (artistEl) artistEl.textContent = track.artist || 'Unknown Artist';

        const artImg = document.getElementById('lyrics-art-img');
        const artFrame = document.getElementById('lyrics-art-frame');
        const art = track.thumbnail || track.album_art || '';
        if (artImg) {
            if (art) {
                artImg.src = art;
                artFrame?.classList.add('has-art');
            } else {
                artImg.src = '';
                artFrame?.classList.remove('has-art');
            }
        }

        this.currentTrackId = track.video_id;
        this.syncedLines = [];
        this.activeIndex = -1;
        this.isUserScrolling = false;
        this.syncOffset = 0.0; // Auto-calibrated by backend Auto-Sync Engine
        document.getElementById('siug-countdown')?.classList.add('hidden');

        loadingEl?.classList.remove('hidden');
        if (contentEl) contentEl.innerHTML = '';

        try {
            // Check embedded local FLAC/M4A/ID3 lyrics first (zero network latency)
            if (track.embeddedLyrics && typeof track.embeddedLyrics === 'string' && track.embeddedLyrics.trim()) {
                const rawLyr = track.embeddedLyrics.trim();
                const lrcLines = this._parseLrcClient(rawLyr);
                loadingEl?.classList.add('hidden');
                if (lrcLines.length > 0) {
                    this.syncedLines = lrcLines;
                    if (badgeEl) {
                        badgeEl.textContent = 'Embedded Synced';
                        badgeEl.style.display = 'inline-block';
                    }
                    this.renderSynced();
                    this.syncToTime(Player?.audio?.currentTime || 0);
                } else {
                    if (badgeEl) {
                        badgeEl.textContent = 'Embedded Lyrics';
                        badgeEl.style.display = 'inline-block';
                    }
                    if (contentEl) contentEl.innerHTML = `<div class="lyrics-plain">${escapeHtml(rawLyr)}</div>`;
                }
                return;
            }

            const title = encodeURIComponent(track.track_name || track.title || '');
            const artist = encodeURIComponent(track.artist || '');
            const movie = encodeURIComponent(track.movie || track.album || '');
            const duration = track.duration || 0;
            const language = encodeURIComponent(track.language || '');
            const channel = encodeURIComponent(track.channel || track.uploader || track.artist || '');
            const isArt = Boolean(
                track.is_art_track ||
                track.source === 'ytmusic' ||
                track.source === 'ytmusic_related' ||
                (track.video_id && /^(sub_|jf_|plex_|am_)/.test(track.video_id))
            );

            const res = await API.get(`/api/lyrics/${track.video_id}?title=${title}&artist=${artist}&movie=${movie}&duration=${duration}&language=${language}&channel=${channel}${isArt ? '&art_track=true' : ''}`);
            loadingEl?.classList.add('hidden');

            if (res && res.has_synced && res.synced && res.synced.length > 0) {
                this.syncedLines = res.synced;
                if (badgeEl) {
                    badgeEl.textContent = 'Synced Lyrics';
                    badgeEl.style.display = 'inline-block';
                }
                this.renderSynced();

                // Initial sync to current playback position
                const curTime = (Player?.activeEngine === 'yt' && Player.YTBridge?.player?.getCurrentTime)
                    ? Player.YTBridge.player.getCurrentTime()
                    : (Player?.audio?.currentTime || 0);
                this.syncToTime(curTime);
            } else if (res && res.plain) {
                if (badgeEl) {
                    badgeEl.textContent = 'Plain Lyrics';
                    badgeEl.style.display = 'inline-block';
                }
                if (contentEl) contentEl.innerHTML = `<div class="lyrics-plain">${escapeHtml(res.plain)}</div>`;
            } else {
                if (badgeEl) badgeEl.style.display = 'none';
                if (contentEl) contentEl.innerHTML = `<p class="lyrics-placeholder">No lyrics available for this song</p>`;
            }
        } catch (error) {
            loadingEl?.classList.add('hidden');
            if (contentEl) contentEl.innerHTML = `<p class="lyrics-placeholder">Could not load lyrics</p>`;
        }
    },

    renderSynced() {
        const contentEl = document.getElementById('lyrics-content');
        if (!contentEl) return;

        contentEl.innerHTML = this.syncedLines.map((line, index) => `
            <div class="lyrics-line" id="lyric-line-${index}" onclick="Lyrics.seekToLine(${index})">
                ${escapeHtml(line.text)}
            </div>
        `).join('');
    },

    seekToLine(index) {
        if (this.syncedLines[index] && typeof Player !== 'undefined') {
            const targetTime = Math.max(0, this.syncedLines[index].time);
            Player.seekToSeconds(targetTime);
            this.isUserScrolling = false;
            this.syncToTime(targetTime);
        }
    },

    adjustOffset(delta) {
        this.syncOffset = Math.round((this.syncOffset + delta) * 10) / 10;
        const curTime = (Player?.activeEngine === 'yt' && Player.YTBridge?.player?.getCurrentTime)
            ? Player.YTBridge.player.getCurrentTime()
            : (Player?.audio?.currentTime || 0);
        this.syncToTime(curTime);
        if (typeof showToast === 'function') {
            const sign = this.syncOffset > 0 ? '+' : '';
            showToast(`Lyrics offset: ${sign}${this.syncOffset}s`, 'info', 1500);
        }
    },
    resetOffset() {
        this.syncOffset = 0.0;
        const curTime = (Player?.activeEngine === 'yt' && Player.YTBridge?.player?.getCurrentTime)
            ? Player.YTBridge.player.getCurrentTime()
            : (Player?.audio?.currentTime || 0);
        this.syncToTime(curTime);
        if (typeof showToast === 'function') {
            showToast('Lyrics offset reset', 'info', 1500);
        }
    },
    updateOffsetUI() {},

    syncToTime(currentTime) {
        if (!this.syncedLines || this.syncedLines.length === 0) return;

        // Anticipatory lead (0.25s) aligns visual highlight seamlessly with vocal onset, eliminating lag
        const calibratedTime = currentTime + this.syncOffset + 0.25;

        // Binary search to find the highest line index where line.time <= calibratedTime
        let low = 0;
        let high = this.syncedLines.length - 1;
        let newIndex = -1;

        while (low <= high) {
            const mid = (low + high) >> 1;
            if (this.syncedLines[mid].time <= calibratedTime) {
                newIndex = mid;
                low = mid + 1;
            } else {
                high = mid - 1;
            }
        }

        if (newIndex !== this.activeIndex) {
            // Update past / active / upcoming classes for teleprompter readability
            for (let i = 0; i < this.syncedLines.length; i++) {
                const el = document.getElementById(`lyric-line-${i}`);
                if (!el) continue;
                el.classList.toggle('active', i === newIndex);
                el.classList.toggle('is-past', newIndex >= 0 && i < newIndex);
            }

            if (newIndex >= 0) {
                const currentEl = document.getElementById(`lyric-line-${newIndex}`);
                if (currentEl && !this.isUserScrolling) {
                    this.scrollToElement(currentEl);
                }

                // Update Spotify Right Drawer Lyrics Snippet (Screenshot 4)
                const drawerSnippet = document.getElementById('drawer-lyrics-snippet');
                if (drawerSnippet && this.syncedLines[newIndex]) {
                    const prev = this.syncedLines[newIndex - 1]?.text || '';
                    const curr = this.syncedLines[newIndex].text;
                    const next = this.syncedLines[newIndex + 1]?.text || '';
                    drawerSnippet.innerHTML = `
                        <div style="opacity: 0.5; font-size: 13px;">${escapeHtml(prev)}</div>
                        <div style="color: #ffffff; font-weight: 700; margin: 4px 0;">${escapeHtml(curr)}</div>
                        <div style="opacity: 0.5; font-size: 13px;">${escapeHtml(next)}</div>
                    `;
                }
            }

            this.activeIndex = newIndex;
        }

        // Siug instrumental / intro cue countdown
        const countdownEl = document.getElementById('siug-countdown');
        if (countdownEl) {
            if (!this.siugMode) {
                countdownEl.classList.add('hidden');
            } else {
                const nextLine = this.syncedLines[newIndex + 1];
                const curLine = newIndex >= 0 ? this.syncedLines[newIndex] : null;
                const gapFromCur = curLine && nextLine ? (nextLine.time - curLine.time) : 99;
                const remaining = nextLine ? (nextLine.time - calibratedTime) : -1;
                if (nextLine && remaining >= 1.5 && remaining <= 30 && (newIndex === -1 || gapFromCur >= 7)) {
                    countdownEl.textContent = `Next line in ${Math.ceil(remaining)}s`;
                    countdownEl.classList.remove('hidden');
                } else {
                    countdownEl.classList.add('hidden');
                }
            }
        }
    },

    scrollToElement(el) {
        const container = document.getElementById('lyrics-body');
        if (!container || !el) return;

        const containerHeight = container.clientHeight;
        const targetTop = el.offsetTop - (containerHeight / 2) + (el.clientHeight / 2);

        container.scrollTo({
            top: Math.max(0, targetTop),
            behavior: 'smooth'
        });
    },

    scrollToActiveLine() {
        if (this.activeIndex >= 0) {
            const currentEl = document.getElementById(`lyric-line-${this.activeIndex}`);
            if (currentEl) {
                this.scrollToElement(currentEl);
            }
        }
    },

    _parseLrcClient(rawLrc) {
        const lines = [];
        const re = /\[(\d{1,3}):(\d{2})(?:\.(\d{1,3}))?\]/g;
        for (const rawLine of String(rawLrc || '').split(/\r?\n/)) {
            const matches = [...rawLine.matchAll(re)];
            if (!matches.length) continue;
            const text = rawLine.replace(re, '').trim();
            if (!text) continue;
            for (const m of matches) {
                const mins = parseInt(m[1], 10);
                const secs = parseInt(m[2], 10);
                const msRaw = (m[3] || '0').padEnd(3, '0').slice(0, 3);
                const time = mins * 60 + secs + parseInt(msRaw, 10) / 1000;
                lines.push({ time, text });
            }
        }
        lines.sort((a, b) => a.time - b.time);
        return lines;
    }
};

window.Lyrics = Lyrics;
