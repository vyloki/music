/**
 * Wave TV / External App Receiver
 * Connects via Wave Connect WebSocket (/api/cast/ws) and plays tracks on TV or external screens.
 */
(function () {
    const params = new URLSearchParams(window.location.search);
    const STORAGE_ID_KEY = 'wave_tv_device_id';
    const STORAGE_NAME_KEY = 'wave_tv_device_name';

    function escapeHtml(text) {
        if (!text) return '';
        const div = document.createElement('div');
        div.textContent = String(text);
        return div.innerHTML;
    }

    function formatTime(sec) {
        const s = Math.max(0, Math.floor(Number(sec) || 0));
        const m = Math.floor(s / 60);
        const r = s % 60;
        return `${m}:${r < 10 ? '0' : ''}${r}`;
    }

    function getDeviceId() {
        let id = localStorage.getItem(STORAGE_ID_KEY);
        if (!id) {
            id = `tv-${Math.random().toString(36).slice(2, 10)}`;
            localStorage.setItem(STORAGE_ID_KEY, id);
        }
        return id;
    }

    function getDeviceName() {
        return params.get('name') || localStorage.getItem(STORAGE_NAME_KEY) || 'Living Room TV';
    }

    const state = {
        deviceId: getDeviceId(),
        deviceName: getDeviceName(),
        room: params.get('room') || 'default',
        ws: null,
        reconnectTimer: null,
        pingTimer: null,
        lastWsRxAt: 0,
        pairCode: '',
        audio: new Audio(),
        ytPlayer: null,
        ytReady: false,
        useYT: false,
        ytPollTimer: null,
        currentTrack: null,
        queue: [],
        queueIndex: -1,
        repeatMode: 'off', // off, all, one
        isPlaying: false,
        volume: 80,
        lyrics: [],
        lyricsIsAutoPaced: false,
        activeLyricIndex: -1,
        lyricsRequestToken: 0,
        playbackToken: 0,
        isLoadingTrack: false,
        currentStartPos: 0,
        stateSeq: 0,
        syncRafId: null,
        preloadAudio: new Audio(),
        preloadedTrackId: null,
        b2CacheUrls: new Map(),
        audioUnlocked: false,
    };

    state.audio.crossOrigin = 'anonymous';
    state.audio.preload = 'auto';
    state.audio.volume = state.volume / 100;
    state.preloadAudio.crossOrigin = 'anonymous';
    state.preloadAudio.preload = 'auto';
    state.preloadAudio.volume = 0;

    const els = {
        backdrop: document.getElementById('tv-backdrop'),
        connDot: document.getElementById('tv-conn-dot'),
        connStatus: document.getElementById('tv-conn-status'),
        pairCode: document.getElementById('tv-pair-code'),
        idleCode: document.getElementById('tv-idle-code'),
        renameBtn: document.getElementById('tv-rename-btn'),
        enableBtn: document.getElementById('tv-enable-audio-btn'),
        idleSection: document.getElementById('tv-idle'),
        stageSection: document.getElementById('tv-stage'),
        art: document.getElementById('tv-art'),
        title: document.getElementById('tv-title'),
        artist: document.getElementById('tv-artist'),
        lyricsBox: document.getElementById('tv-lyrics-box'),
        lyricsBadge: document.getElementById('tv-lyrics-badge'),
        progressTrack: document.getElementById('tv-progress-track'),
        progressFill: document.getElementById('tv-progress-fill'),
        timeCurrent: document.getElementById('tv-time-current'),
        timeDuration: document.getElementById('tv-time-duration'),
        playBtn: document.getElementById('tv-play-btn'),
        prevBtn: document.getElementById('tv-prev-btn'),
        nextBtn: document.getElementById('tv-next-btn'),
    };

    if (els.renameBtn) {
        els.renameBtn.textContent = state.deviceName;
    }

    function unlockAudio() {
        if (state.audioUnlocked) return;
        state.audioUnlocked = true;
        try {
            if (!state.audio.src) {
                state.audio.src = 'data:audio/wav;base64,UklGRigAAABXQVZFZm10IBIAAAABAAEARKwAAIhYAQACABAAAABkYXRhAgAAAAEA';
                const p = state.audio.play();
                if (p && typeof p.then === 'function') {
                    p.then(() => {
                        state.audio.pause();
                        state.audio.removeAttribute('src');
                    }).catch(() => {});
                }
            }
        } catch (e) {}
        els.enableBtn?.classList.add('hidden');
    }

    function getCurrentPosition() {
        if (state.isLoadingTrack) {
            return Math.max(0, Number(state.currentStartPos) || 0);
        }
        if (state.useYT && state.ytPlayer && typeof state.ytPlayer.getCurrentTime === 'function') {
            return state.ytPlayer.getCurrentTime() || 0;
        }
        return state.audio.currentTime || 0;
    }

    function getCurrentDuration() {
        if (state.isLoadingTrack) {
            return Number(state.currentTrack?.duration || 0);
        }
        if (state.useYT && state.ytPlayer && typeof state.ytPlayer.getDuration === 'function') {
            return state.ytPlayer.getDuration() || state.currentTrack?.duration || 0;
        }
        return state.audio.duration || state.currentTrack?.duration || 0;
    }

    function sendStateUpdate(extra = {}) {
        if (!state.ws || state.ws.readyState !== WebSocket.OPEN) return;
        state.stateSeq += 1;
        const pos = Number(extra.position !== undefined ? extra.position : getCurrentPosition()) || 0;
        const dur = Number(extra.duration !== undefined ? extra.duration : getCurrentDuration()) || 0;
        const trackId = state.currentTrack?.video_id ? String(state.currentTrack.video_id) : '';
        state.ws.send(JSON.stringify({
            type: 'state_update',
            state: {
                name: state.deviceName,
                is_playing: state.isPlaying,
                current_track: state.currentTrack,
                track_id: trackId,
                state_seq: state.stateSeq,
                position: Math.max(0, pos),
                duration: Math.max(0, dur),
                volume: state.volume,
                queue_index: state.queueIndex,
                ...extra,
            },
        }));
    }

    function resetProgressUI(track = null, startPos = 0) {
        const dur = Number(track?.duration || 0);
        const pos = Math.max(0, Number(startPos) || 0);
        if (els.timeCurrent) els.timeCurrent.textContent = formatTime(pos);
        if (els.timeDuration) els.timeDuration.textContent = formatTime(dur);
        if (els.progressFill) {
            const pct = dur > 0 ? Math.min(100, Math.max(0, (pos / dur) * 100)) : 0;
            els.progressFill.style.width = `${pct}%`;
        }
    }

    function updateProgressUI() {
        const pos = getCurrentPosition();
        const dur = getCurrentDuration();
        if (els.timeCurrent) {
            const formatted = formatTime(pos);
            if (els.timeCurrent.textContent !== formatted) els.timeCurrent.textContent = formatted;
        }
        if (els.timeDuration) {
            const formattedDur = formatTime(dur);
            if (els.timeDuration.textContent !== formattedDur) els.timeDuration.textContent = formattedDur;
        }
        if (els.progressFill && dur > 0) {
            const pct = Math.min(100, Math.max(0, (pos / dur) * 100));
            els.progressFill.style.width = `${pct}%`;
        }
        syncLyricsToTime(pos);
    }

    function startSyncLoop() {
        if (state.syncRafId !== null) return;
        const tick = () => {
            if (!state.isPlaying) {
                state.syncRafId = null;
                return;
            }
            updateProgressUI();
            state.syncRafId = window.requestAnimationFrame(tick);
        };
        state.syncRafId = window.requestAnimationFrame(tick);
    }

    function stopSyncLoop() {
        if (state.syncRafId !== null) {
            window.cancelAnimationFrame(state.syncRafId);
            state.syncRafId = null;
        }
    }

    function updatePlayButtonUI() {
        if (els.playBtn) {
            els.playBtn.textContent = state.isPlaying ? 'Pause' : 'Play';
        }
    }

    function renderTrackUI(track) {
        if (!track) return;
        const wasIdle = Boolean(els.idleSection && !els.idleSection.classList.contains('hidden'));
        els.idleSection?.classList.add('hidden');
        els.stageSection?.classList.remove('hidden');
        if (wasIdle && els.playBtn) {
            focusRemoteEl(els.playBtn);
        }

        const title = track.title || track.track_name || 'Unknown Track';
        const artist = track.artist || track.subtitle || 'Wave Music';
        const art = track.thumbnail || track.album_art || `/static/icons/icon-512.png`;

        if (els.title) els.title.textContent = title;
        if (els.artist) els.artist.textContent = artist;
        if (els.art) els.art.src = art;
        if (els.backdrop && art) {
            els.backdrop.style.backgroundImage = `url("${art.replace(/"/g, '')}")`;
        }
        document.title = `${title} — Wave TV`;
    }

    function scrollLyricIntoCenter(node) {
        if (!els.lyricsBox || !node) return;
        const container = els.lyricsBox;
        const targetTop = node.offsetTop - (container.clientHeight / 2) + (node.offsetHeight / 2);
        container.scrollTo({
            top: Math.max(0, targetTop),
            behavior: 'smooth',
        });
    }

    function buildAutoPacedLyrics(plainText, durationSec) {
        const rawLines = String(plainText || '')
            .split(/\r?\n/)
            .map((l) => l.trim())
            .filter(Boolean);
        if (!rawLines.length) return [];
        const dur = Number(durationSec) > 15 ? Number(durationSec) : Math.max(60, rawLines.length * 4);
        const startPad = Math.min(8, dur * 0.04);
        const endPad = Math.min(10, dur * 0.06);
        const usable = Math.max(10, dur - startPad - endPad);
        const step = usable / rawLines.length;
        return rawLines.map((text, idx) => ({
            time: Math.round((startPad + idx * step) * 100) / 100,
            text,
        }));
    }

    function renderLyricLines(lines, badgeText, isAutoPaced = false) {
        state.lyrics = lines;
        state.lyricsIsAutoPaced = isAutoPaced;
        state.activeLyricIndex = -1;
        if (els.lyricsBadge) els.lyricsBadge.textContent = badgeText;
        els.lyricsBox.innerHTML = state.lyrics
            .map((l, idx) => `<div class="tv-lyric-line" data-idx="${idx}" tabindex="0" role="button">${escapeHtml(l.text)}</div>`)
            .join('');
        els.lyricsBox.querySelectorAll('.tv-lyric-line').forEach((node) => {
            node.addEventListener('click', () => {
                const idx = Number(node.dataset.idx);
                if (Number.isInteger(idx) && state.lyrics[idx]) {
                    seekPlayback(state.lyrics[idx].time);
                }
            });
        });
        syncLyricsToTime(getCurrentPosition());
    }

    async function loadLyrics(track) {
        const reqToken = ++state.lyricsRequestToken;
        state.lyrics = [];
        state.lyricsIsAutoPaced = false;
        state.activeLyricIndex = -1;
        if (!els.lyricsBox) return;
        if (els.lyricsBadge) els.lyricsBadge.textContent = 'Loading';
        els.lyricsBox.innerHTML = '<div class="tv-lyric-empty">Loading lyrics...</div>';
        if (!track || !track.video_id) {
            if (els.lyricsBadge) els.lyricsBadge.textContent = '';
            els.lyricsBox.innerHTML = '<div class="tv-lyric-empty">No lyrics available</div>';
            return;
        }
        const trackId = String(track.video_id);
        try {
            const q = new URLSearchParams({
                title: track.track_name || track.title || '',
                artist: track.artist || '',
                movie: track.movie || track.album || '',
                duration: String(Math.round(Number(track.duration || 0))),
                language: track.language || '',
                channel: track.channel || track.uploader || track.artist || '',
            });
            if (track.track_type) q.set('track_type', track.track_type);
            if (
                track.is_art_track ||
                track.source === 'ytmusic' ||
                track.source === 'ytmusic_related' ||
                /^(sub_|jf_|plex_|am_)/.test(trackId)
            ) {
                q.set('art_track', 'true');
            }
            const res = await fetch(`/api/lyrics/${encodeURIComponent(trackId)}?${q.toString()}`);
            // Guard against rapid skips: ignore stale responses from previous songs
            if (reqToken !== state.lyricsRequestToken || String(state.currentTrack?.video_id || '') !== trackId) return;
            if (!res.ok) {
                if (els.lyricsBadge) els.lyricsBadge.textContent = '';
                els.lyricsBox.innerHTML = '<div class="tv-lyric-empty">Could not load lyrics</div>';
                return;
            }
            const data = await res.json();
            if (reqToken !== state.lyricsRequestToken || String(state.currentTrack?.video_id || '') !== trackId) return;

            // Match /api/lyrics/{video_id} contract: primary keys are `synced` & `plain` (fallback legacy names)
            const syncedList = Array.isArray(data.synced)
                ? data.synced
                : (Array.isArray(data.synced_lyrics) ? data.synced_lyrics : []);
            const plainText = typeof data.plain === 'string'
                ? data.plain
                : (typeof data.plain_lyrics === 'string' ? data.plain_lyrics : '');

            if (syncedList.length > 0) {
                const normalized = syncedList
                    .map((l) => ({
                        time: Number(l.time ?? l.start ?? 0),
                        text: String(l.text || ''),
                    }))
                    .filter((l) => Number.isFinite(l.time) && l.text.trim().length > 0)
                    .sort((a, b) => a.time - b.time);
                renderLyricLines(normalized, 'Synced', false);
            } else if (plainText.trim()) {
                const paced = buildAutoPacedLyrics(plainText, getCurrentDuration() || track.duration || 0);
                renderLyricLines(paced, 'Auto', true);
            } else {
                if (els.lyricsBadge) els.lyricsBadge.textContent = '';
                const emptyMsg = data.source === 'instrumental'
                    ? 'Instrumental — no lyrics'
                    : 'No lyrics available for this song';
                els.lyricsBox.innerHTML = `<div class="tv-lyric-empty">${emptyMsg}</div>`;
            }
        } catch (e) {
            if (reqToken !== state.lyricsRequestToken || String(state.currentTrack?.video_id || '') !== trackId) return;
            if (els.lyricsBadge) els.lyricsBadge.textContent = '';
            els.lyricsBox.innerHTML = '<div class="tv-lyric-empty">Could not load lyrics</div>';
        }
    }

    function syncLyricsToTime(sec) {
        if (!state.lyrics.length || !els.lyricsBox) return;
        // Anticipatory 0.22s lead aligns visual highlight tightly with vocal onset
        const target = (Number(sec) || 0) + 0.22;
        let low = 0;
        let high = state.lyrics.length - 1;
        let activeIdx = -1;
        while (low <= high) {
            const mid = (low + high) >> 1;
            if (state.lyrics[mid].time <= target) {
                activeIdx = mid;
                low = mid + 1;
            } else {
                high = mid - 1;
            }
        }
        if (activeIdx === state.activeLyricIndex) return;
        state.activeLyricIndex = activeIdx;
        const nodes = els.lyricsBox.querySelectorAll('.tv-lyric-line');
        for (let i = 0; i < nodes.length; i++) {
            const n = nodes[i];
            n.classList.toggle('active', i === activeIdx);
            n.classList.toggle('is-past', activeIdx >= 0 && i < activeIdx);
        }
        if (activeIdx >= 0 && nodes[activeIdx]) {
            scrollLyricIntoCenter(nodes[activeIdx]);
        }
    }

    function isYouTubeTrackId(videoId) {
        const id = String(videoId || '').trim();
        return Boolean(id) && !/^(am_|ext_|sub_|jf_|plex_)/.test(id);
    }

    function getCachedB2UrlSync(videoId) {
        if (!videoId) return '';
        const entry = state.b2CacheUrls.get(String(videoId));
        if (!entry) return '';
        if (Date.now() >= entry.expiresAt) {
            state.b2CacheUrls.delete(String(videoId));
            return '';
        }
        return entry.url || '';
    }

    async function resolveB2CachedUrl(videoId) {
        const vid = String(videoId || '').trim();
        if (!isYouTubeTrackId(vid)) return '';
        const hit = getCachedB2UrlSync(vid);
        if (hit) return hit;
        const controller = new AbortController();
        const timer = setTimeout(() => controller.abort(), 1800);
        try {
            const res = await fetch(`/api/storage/cache/resolve`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ video_ids: [vid] }),
                signal: controller.signal,
            });
            clearTimeout(timer);
            if (!res.ok) return '';
            const data = await res.json();
            const entry = data && data.urls && data.urls[vid];
            if (entry && entry.stream_url) {
                const ttlMs = Math.max(60, (Number(entry.expires_in) || 3600) - 60) * 1000;
                state.b2CacheUrls.set(vid, { url: entry.stream_url, expiresAt: Date.now() + ttlMs });
                while (state.b2CacheUrls.size > 200) {
                    const first = state.b2CacheUrls.keys().next().value;
                    state.b2CacheUrls.delete(first);
                }
                return entry.stream_url;
            }
        } catch (e) {
            clearTimeout(timer);
        }
        return '';
    }

    async function prebufferNextTrack() {
        const nextIdx = state.queueIndex + 1;
        if (!Array.isArray(state.queue) || nextIdx < 0 || nextIdx >= state.queue.length) return;
        const nextTrack = state.queue[nextIdx];
        if (!nextTrack || !nextTrack.video_id) return;
        const nextId = String(nextTrack.video_id);
        if (state.preloadedTrackId === nextId) return;
        state.preloadedTrackId = nextId;
        let nextSrc = nextTrack.is_extracted || nextId.startsWith('ext_')
            ? `/api/extract/stream/${encodeURIComponent(nextId)}`
            : `/api/stream/${encodeURIComponent(nextId)}`;
        if (!nextTrack.is_extracted && isYouTubeTrackId(nextId)) {
            const b2Url = await resolveB2CachedUrl(nextId);
            if (b2Url) nextSrc = b2Url;
        }
        try {
            state.preloadAudio.src = nextSrc;
            state.preloadAudio.load();
        } catch (e) {}
    }

    function ensureYT(videoId, startPos) {
        if (window.YT && window.YT.Player) {
            if (!state.ytPlayer) {
                const div = document.createElement('div');
                div.id = 'tv-yt-target';
                div.style.cssText = 'position:fixed;bottom:-9999px;left:-9999px;width:1px;height:1px;opacity:0;';
                document.body.appendChild(div);
                state.ytPlayer = new YT.Player('tv-yt-target', {
                    height: '1',
                    width: '1',
                    videoId,
                    playerVars: { autoplay: 1, controls: 0, start: Math.floor(startPos || 0) },
                    events: {
                        onReady: () => {
                            state.ytReady = true;
                            state.ytPlayer.setVolume(state.volume);
                            state.ytPlayer.playVideo();
                        },
                        onStateChange: (e) => {
                            if (e.data === 1) {
                                state.isPlaying = true;
                                updatePlayButtonUI();
                                sendStateUpdate();
                            } else if (e.data === 2) {
                                state.isPlaying = false;
                                updatePlayButtonUI();
                                sendStateUpdate();
                            } else if (e.data === 0) {
                                handleEnded();
                            }
                        },
                    },
                });
            } else if (state.ytReady) {
                state.ytPlayer.loadVideoById({ videoId, startSeconds: startPos || 0 });
                state.ytPlayer.setVolume(state.volume);
            }
            clearInterval(state.ytPollTimer);
            state.ytPollTimer = setInterval(() => {
                if (state.useYT && state.isPlaying) {
                    updateProgressUI();
                }
            }, 300);
            return;
        }
        if (!document.getElementById('tv-yt-script')) {
            const s = document.createElement('script');
            s.id = 'tv-yt-script';
            s.src = 'https://www.youtube.com/iframe_api';
            document.head.appendChild(s);
            window.onYouTubeIframeAPIReady = () => ensureYT(videoId, startPos);
        }
    }

    async function playTrack(track, startPosition = 0) {
        if (!track || !track.video_id) return;
        const token = ++state.playbackToken;
        const startPos = Math.max(0, Number(startPosition) || 0);
        state.isLoadingTrack = true;
        state.isPlaying = false;
        state.currentStartPos = startPos;
        state.currentTrack = track;
        state.useYT = false;
        stopSyncLoop();
        clearInterval(state.ytPollTimer);
        if (state.ytPlayer && typeof state.ytPlayer.stopVideo === 'function') {
            try { state.ytPlayer.stopVideo(); } catch (e) {}
        }
        // Immediately stop & detach the previous song's audio before any async B2 lookup
        // so its stale currentTime (e.g. 0:30) can never leak into the new track's timeline, lyrics, or WS state
        try {
            state.audio.pause();
            state.audio.removeAttribute('src');
            state.audio.load();
        } catch (e) {}

        // Reset progress bar immediately before starting audio so it never flashes in the middle
        resetProgressUI(track, startPos);
        renderTrackUI(track);
        loadLyrics(track);
        // Announce new track immediately with clean starting position
        sendStateUpdate({ position: startPos, duration: Number(track.duration || 0) });

        let src = track.is_extracted || String(track.video_id).startsWith('ext_')
            ? `/api/extract/stream/${encodeURIComponent(track.video_id)}`
            : `/api/stream/${encodeURIComponent(track.video_id)}`;

        // Always prefer Backblaze B2 cached audio before hitting /api/stream (which may be blocked on cloud IPs)
        if (!track.is_extracted && isYouTubeTrackId(track.video_id)) {
            const b2Url = getCachedB2UrlSync(track.video_id) || await resolveB2CachedUrl(track.video_id);
            if (token !== state.playbackToken) return;
            if (b2Url) {
                src = b2Url;
            }
        }

        state.audio.src = src;
        state.audio.load();
        state.isLoadingTrack = false;

        const seekAndPlay = async () => {
            if (token !== state.playbackToken) return;
            if (startPos > 0) {
                try { state.audio.currentTime = startPos; } catch (e) {}
            }
            try {
                await state.audio.play();
                if (token !== state.playbackToken) return;
                state.isPlaying = true;
                updatePlayButtonUI();
                startSyncLoop();
                sendStateUpdate();
                prebufferNextTrack();
            } catch (err) {
                if (token !== state.playbackToken) return;
                if (err && err.name === 'AbortError') {
                    return;
                }
                if (err && err.name === 'NotAllowedError') {
                    els.enableBtn?.classList.remove('hidden');
                    state.isPlaying = false;
                    updatePlayButtonUI();
                    stopSyncLoop();
                    sendStateUpdate();
                } else {
                    const resumeAt = Math.max(startPos, getCurrentPosition());
                    state.useYT = true;
                    ensureYT(track.video_id, resumeAt);
                }
            }
        };
        seekAndPlay();
    }

    function stopPlayback(opts = {}) {
        const clearQueue = Boolean(opts.clearQueue);
        const returnToIdle = Boolean(opts.returnToIdle);
        state.playbackToken += 1;
        state.isLoadingTrack = false;
        state.isPlaying = false;
        stopSyncLoop();
        clearInterval(state.ytPollTimer);
        if (state.ytPlayer && typeof state.ytPlayer.stopVideo === 'function') {
            try { state.ytPlayer.stopVideo(); } catch (e) {}
        }
        try {
            state.audio.pause();
            if (returnToIdle) {
                state.audio.removeAttribute('src');
                state.audio.load();
            }
        } catch (e) {}
        if (clearQueue) {
            state.queue = [];
            state.queueIndex = -1;
            state.preloadedTrackId = null;
            try {
                state.preloadAudio.removeAttribute('src');
                state.preloadAudio.load();
            } catch (e) {}
        }
        if (returnToIdle) {
            state.currentTrack = null;
            state.lyrics = [];
            state.lyricsIsAutoPaced = false;
            state.activeLyricIndex = -1;
            resetProgressUI(null, 0);
            els.stageSection?.classList.add('hidden');
            els.idleSection?.classList.remove('hidden');
            if (els.connStatus && opts.reason) {
                els.connStatus.textContent = opts.reason;
            }
            document.title = 'Wave TV — Connect Receiver';
        }
        updatePlayButtonUI();
        sendStateUpdate({ position: returnToIdle ? 0 : getCurrentPosition() });
    }

    function pausePlayback() {
        if (state.useYT && state.ytPlayer) {
            try { state.ytPlayer.pauseVideo(); } catch (e) {}
        } else {
            state.audio.pause();
        }
        state.isPlaying = false;
        stopSyncLoop();
        updatePlayButtonUI();
        sendStateUpdate();
    }

    function resumePlayback() {
        if (state.useYT && state.ytPlayer) {
            try { state.ytPlayer.playVideo(); } catch (e) {}
            state.isPlaying = true;
            startSyncLoop();
            updatePlayButtonUI();
            sendStateUpdate();
        } else if (state.audio.src) {
            state.audio.play().then(() => {
                state.isPlaying = true;
                startSyncLoop();
                updatePlayButtonUI();
                sendStateUpdate();
            }).catch(() => {});
        }
    }

    function seekPlayback(seconds) {
        const target = Math.max(0, Number(seconds) || 0);
        if (state.useYT && state.ytPlayer) {
            try { state.ytPlayer.seekTo(target, true); } catch (e) {}
        } else if (state.audio.src) {
            try { state.audio.currentTime = target; } catch (e) {}
        }
        updateProgressUI();
        sendStateUpdate();
    }

    function setVolume(vol) {
        state.volume = Math.max(0, Math.min(100, Number(vol) || 0));
        state.audio.volume = state.volume / 100;
        if (state.ytPlayer && typeof state.ytPlayer.setVolume === 'function') {
            try { state.ytPlayer.setVolume(state.volume); } catch (e) {}
        }
        sendStateUpdate();
    }

    function playQueueOffset(delta) {
        if (!state.queue.length) return;
        const nextIdx = state.queueIndex + delta;
        if (nextIdx >= 0 && nextIdx < state.queue.length) {
            state.queueIndex = nextIdx;
            playTrack(state.queue[nextIdx], 0);
        }
    }

    function handleEnded() {
        const finishedId = state.currentTrack?.video_id || '';
        stopSyncLoop();
        if (state.repeatMode === 'one' && state.currentTrack) {
            state.currentStartPos = 0;
            if (state.useYT && state.ytPlayer && typeof state.ytPlayer.seekTo === 'function') {
                state.ytPlayer.seekTo(0, true);
                state.ytPlayer.playVideo();
            } else if (state.audio && state.audio.getAttribute('src')) {
                state.audio.currentTime = 0;
                state.audio.play().catch(() => {
                    playTrack(state.currentTrack, 0);
                });
            } else {
                playTrack(state.currentTrack, 0);
            }
            state.isPlaying = true;
            startSyncLoop();
            updatePlayButtonUI();
            sendStateUpdate({ event: 'track_repeated', position: 0 });
            return;
        }
        if (state.queueIndex + 1 < state.queue.length) {
            playQueueOffset(1);
            sendStateUpdate({ event: 'track_changed', queue_index: state.queueIndex, position: 0 });
        } else if (state.repeatMode === 'all' && state.queue.length > 0) {
            state.queueIndex = 0;
            playTrack(state.queue[0], 0);
            sendStateUpdate({ event: 'track_changed', queue_index: 0, position: 0 });
        } else {
            state.isPlaying = false;
            updatePlayButtonUI();
            sendStateUpdate({ event: 'track_ended', finished_track_id: finishedId });
        }
    }

    state.audio.addEventListener('timeupdate', () => {
        if (state.isLoadingTrack) return;
        updateProgressUI();
    });
    state.audio.addEventListener('loadedmetadata', () => {
        if (state.isLoadingTrack) return;
        // Re-pace plain auto-scrolled lyrics once exact audio duration is known
        if (state.lyricsIsAutoPaced && state.lyrics.length > 0 && state.audio.duration > 15) {
            const plainText = state.lyrics.map((l) => l.text).join('\n');
            const repaced = buildAutoPacedLyrics(plainText, state.audio.duration);
            renderLyricLines(repaced, 'Auto', true);
        }
    });
    state.audio.addEventListener('play', () => {
        if (state.isLoadingTrack) return;
        state.isPlaying = true;
        startSyncLoop();
        updatePlayButtonUI();
        sendStateUpdate();
    });
    state.audio.addEventListener('pause', () => {
        if (state.isLoadingTrack) return;
        state.isPlaying = false;
        stopSyncLoop();
        updatePlayButtonUI();
        sendStateUpdate();
    });
    state.audio.addEventListener('ended', handleEnded);
    state.audio.addEventListener('error', () => {
        if (!state.audio.getAttribute('src')) return;
        const resumeAt = Math.max(state.currentStartPos || 0, getCurrentPosition());
        if (state.currentTrack && !state.useYT && !String(state.currentTrack.video_id).startsWith('ext_')) {
            state.useYT = true;
            ensureYT(state.currentTrack.video_id, resumeAt);
        } else if (state.currentTrack) {
            handleEnded();
        }
    });

    function sanitizeLyricsFontFamily(fontId, fontFamily) {
        if (!fontId || fontId === 'default' || fontFamily === 'var(--font-heading)') {
            return "'Inter', -apple-system, BlinkMacSystemFont, sans-serif";
        }
        const cleaned = String(fontFamily || '').trim();
        if (cleaned && /^[a-zA-Z0-9\s,'"-]{1,120}$/.test(cleaned)) {
            return cleaned;
        }
        return "'Inter', -apple-system, BlinkMacSystemFont, sans-serif";
    }

    function applyLyricsFont(fontId, fontFamily, persist = true) {
        const resolved = sanitizeLyricsFontFamily(fontId, fontFamily);
        document.documentElement.style.setProperty('--tv-lyrics-font-family', resolved);
        if (persist) {
            try {
                localStorage.setItem('wave_tv_lyrics_font', JSON.stringify({
                    id: String(fontId || 'default'),
                    family: resolved,
                }));
            } catch (e) {}
        }
    }

    try {
        const savedFont = JSON.parse(localStorage.getItem('wave_tv_lyrics_font') || 'null');
        if (savedFont && savedFont.family) {
            applyLyricsFont(savedFont.id, savedFont.family, false);
        }
    } catch (e) {}

    function handleCommand(msg) {
        const cmd = msg.command;
        const p = msg.payload || {};
        if (cmd === 'play_track') {
            if (p.lyrics_font_id || p.lyrics_font_family) {
                applyLyricsFont(p.lyrics_font_id, p.lyrics_font_family);
            }
            if (Number.isFinite(Number(p.state_seq)) && Number(p.state_seq) > state.stateSeq) {
                state.stateSeq = Number(p.state_seq);
            }
            if (p.repeat_mode === 'off' || p.repeat_mode === 'all' || p.repeat_mode === 'one') {
                state.repeatMode = p.repeat_mode;
            }
            if (Array.isArray(p.queue)) {
                state.queue = p.queue;
                state.queueIndex = Number.isInteger(p.queue_index) ? p.queue_index : 0;
            }
            if (p.track) {
                playTrack(p.track, p.position || 0);
            }
        } else if (cmd === 'set_repeat') {
            if (p.repeat_mode === 'off' || p.repeat_mode === 'all' || p.repeat_mode === 'one') {
                state.repeatMode = p.repeat_mode;
            }
        } else if (cmd === 'set_lyrics_font') {
            applyLyricsFont(p.lyrics_font_id, p.lyrics_font_family);
        } else if (cmd === 'sync_queue') {
            if (Array.isArray(p.queue)) {
                state.queue = p.queue;
                if (Number.isInteger(p.queue_index)) state.queueIndex = p.queue_index;
                prebufferNextTrack();
            }
        } else if (cmd === 'pause') {
            pausePlayback();
        } else if (cmd === 'resume') {
            resumePlayback();
        } else if (cmd === 'toggle_play') {
            if (state.isPlaying) pausePlayback();
            else resumePlayback();
        } else if (cmd === 'seek') {
            seekPlayback(p.position || 0);
        } else if (cmd === 'set_volume') {
            setVolume(p.volume);
        } else if (cmd === 'next') {
            playQueueOffset(1);
        } else if (cmd === 'prev') {
            if (getCurrentPosition() > 3) seekPlayback(0);
            else playQueueOffset(-1);
        } else if (cmd === 'stop') {
            stopPlayback({
                clearQueue: Boolean(p.clear_queue),
                returnToIdle: Boolean(p.clear_queue),
                reason: p.clear_queue ? 'Ready to cast' : undefined,
            });
        } else if (cmd === 'controller_disconnected') {
            stopPlayback({
                clearQueue: true,
                returnToIdle: true,
                reason: 'Controller disconnected',
            });
        }
    }

    function startPingLoop() {
        clearInterval(state.pingTimer);
        state.lastWsRxAt = Date.now();
        state.pingTimer = setInterval(() => {
            if (!state.ws || state.ws.readyState !== WebSocket.OPEN) return;
            if (Date.now() - state.lastWsRxAt > 55000) {
                try { state.ws.close(); } catch (e) {}
                return;
            }
            try {
                state.ws.send(JSON.stringify({ type: 'ping' }));
            } catch (e) {}
        }, 20000);
    }

    function connectWS() {
        const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
        const q = new URLSearchParams({
            device_id: state.deviceId,
            name: state.deviceName,
            device_type: 'tv',
            role: 'receiver',
            room: state.room,
        });
        if (state.pairCode) {
            q.set('code', state.pairCode);
        }
        const ws = new WebSocket(`${proto}//${window.location.host}/api/cast/ws?${q.toString()}`);
        state.ws = ws;

        ws.onopen = () => {
            if (els.connStatus) els.connStatus.textContent = 'Ready to cast';
            if (els.connDot) els.connDot.style.background = '#ff2e93';
            startPingLoop();
        };

        ws.onmessage = (evt) => {
            state.lastWsRxAt = Date.now();
            try {
                const msg = JSON.parse(evt.data);
                if (msg.type === 'pong') {
                    return;
                }
                if (msg.type === 'registered' && msg.device) {
                    const code = msg.device.pair_code || '----';
                    if (msg.device.pair_code) state.pairCode = msg.device.pair_code;
                    if (els.pairCode) els.pairCode.textContent = code;
                    if (els.idleCode) els.idleCode.textContent = code;
                    sendStateUpdate();
                } else if (msg.type === 'command') {
                    handleCommand(msg);
                }
            } catch (e) {}
        };

        ws.onclose = () => {
            clearInterval(state.pingTimer);
            state.pingTimer = null;
            if (els.connStatus) els.connStatus.textContent = 'Reconnecting...';
            if (els.connDot) els.connDot.style.background = '#f59e0b';
            clearTimeout(state.reconnectTimer);
            state.reconnectTimer = setTimeout(connectWS, 2500);
        };
    }

    setInterval(() => {
        if (state.isPlaying) sendStateUpdate();
    }, 1000);

    els.enableBtn?.addEventListener('click', () => {
        unlockAudio();
        if (state.currentTrack && !state.isPlaying) {
            resumePlayback();
        }
    });

    els.playBtn?.addEventListener('click', () => {
        unlockAudio();
        if (state.isPlaying) pausePlayback();
        else resumePlayback();
    });
    els.prevBtn?.addEventListener('click', () => playQueueOffset(-1));
    els.nextBtn?.addEventListener('click', () => playQueueOffset(1));
    els.progressTrack?.addEventListener('click', (e) => {
        const rect = els.progressTrack.getBoundingClientRect();
        const pct = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
        seekPlayback(pct * getCurrentDuration());
    });

    els.renameBtn?.addEventListener('click', () => {
        const nextName = window.prompt('Rename this TV / Receiver device:', state.deviceName);
        if (nextName && nextName.trim()) {
            state.deviceName = nextName.trim().slice(0, 48);
            localStorage.setItem(STORAGE_NAME_KEY, state.deviceName);
            els.renameBtn.textContent = state.deviceName;
            sendStateUpdate();
        }
    });

    function focusRemoteEl(el) {
        if (!el || typeof el.focus !== 'function') return;
        if (el.classList && el.classList.contains('hidden')) return;
        try {
            el.focus({ preventScroll: false });
        } catch (e) {
            try { el.focus(); } catch (_) {}
        }
    }

    function togglePlayPause() {
        unlockAudio();
        if (state.isPlaying) pausePlayback();
        else resumePlayback();
    }

    function getLyricNodes() {
        if (!els.lyricsBox) return [];
        return Array.from(els.lyricsBox.querySelectorAll('.tv-lyric-line'));
    }

    function focusPreferredLyric() {
        const nodes = getLyricNodes();
        if (!nodes.length) return false;
        const target = (state.activeLyricIndex >= 0 && nodes[state.activeLyricIndex])
            ? nodes[state.activeLyricIndex]
            : nodes[0];
        focusRemoteEl(target);
        scrollLyricIntoCenter(target);
        return true;
    }

    function isStageVisible() {
        return Boolean(els.stageSection && !els.stageSection.classList.contains('hidden'));
    }

    function handleTvRemoteKeydown(e) {
        const key = e.key || '';
        const kc = e.keyCode || e.which || 0;
        const active = document.activeElement;

        // 1. Hardware TV remote media keys (always work regardless of focused control)
        if (key === 'MediaPlayPause' || kc === 179 || kc === 10252) {
            e.preventDefault();
            togglePlayPause();
            return;
        }
        if (key === 'MediaPlay' || kc === 415) {
            e.preventDefault();
            unlockAudio();
            resumePlayback();
            return;
        }
        if (key === 'MediaPause' || kc === 19) {
            e.preventDefault();
            pausePlayback();
            return;
        }
        if (key === 'MediaTrackNext' || kc === 176) {
            e.preventDefault();
            playQueueOffset(1);
            return;
        }
        if (key === 'MediaTrackPrevious' || kc === 177) {
            e.preventDefault();
            if (getCurrentPosition() > 3) seekPlayback(0);
            else playQueueOffset(-1);
            return;
        }
        if (key === 'MediaStop' || kc === 413) {
            e.preventDefault();
            pausePlayback();
            seekPlayback(0);
            return;
        }
        if (key === 'MediaFastForward' || kc === 417) {
            e.preventDefault();
            seekPlayback(getCurrentPosition() + 10);
            return;
        }
        if (key === 'MediaRewind' || kc === 412) {
            e.preventDefault();
            seekPlayback(getCurrentPosition() - 10);
            return;
        }

        const transport = [els.prevBtn, els.playBtn, els.nextBtn].filter(Boolean);
        const transportIdx = transport.indexOf(active);
        const lyricNodes = getLyricNodes();
        const lyricIdx = active && active.classList?.contains('tv-lyric-line')
            ? lyricNodes.indexOf(active)
            : -1;

        // 2. OK / Enter / Space
        if (key === ' ' || key === 'Enter') {
            if (lyricIdx >= 0 && state.lyrics[lyricIdx]) {
                e.preventDefault();
                unlockAudio();
                seekPlayback(state.lyrics[lyricIdx].time);
                return;
            }
            if (active === els.progressTrack || !active || active === document.body || active === document.documentElement) {
                e.preventDefault();
                togglePlayPause();
                return;
            }
            // Let focused <button> handle native activation
            return;
        }

        // 3. Back / Escape returns focus to Play/Pause when inside secondary zones
        if (key === 'Escape' || key === 'Backspace' || key === 'GoBack' || key === 'BrowserBack') {
            if (isStageVisible() && transportIdx < 0) {
                e.preventDefault();
                focusRemoteEl(els.playBtn);
            }
            return;
        }

        // 4. D-Pad / Arrow navigation
        if (key === 'ArrowLeft' || key === 'ArrowRight') {
            if (!isStageVisible()) {
                return;
            }
            if (active === els.progressTrack) {
                e.preventDefault();
                const delta = key === 'ArrowRight' ? 10 : -10;
                seekPlayback(getCurrentPosition() + delta);
                return;
            }
            if (transportIdx >= 0) {
                e.preventDefault();
                const nextIdx = key === 'ArrowRight'
                    ? Math.min(transport.length - 1, transportIdx + 1)
                    : Math.max(0, transportIdx - 1);
                focusRemoteEl(transport[nextIdx]);
                return;
            }
            e.preventDefault();
            focusRemoteEl(key === 'ArrowRight' ? els.nextBtn : els.prevBtn);
            return;
        }

        if (key === 'ArrowUp' || key === 'ArrowDown') {
            e.preventDefault();
            if (!isStageVisible()) {
                const enableVisible = els.enableBtn && !els.enableBtn.classList.contains('hidden');
                if (active === els.enableBtn && key === 'ArrowUp') {
                    focusRemoteEl(els.renameBtn);
                } else if (active === els.renameBtn && key === 'ArrowDown' && enableVisible) {
                    focusRemoteEl(els.enableBtn);
                } else {
                    focusRemoteEl(enableVisible ? els.enableBtn : els.renameBtn);
                }
                return;
            }

            if (transportIdx >= 0) {
                if (key === 'ArrowUp') focusRemoteEl(els.progressTrack);
                return;
            }
            if (active === els.progressTrack) {
                if (key === 'ArrowDown') {
                    focusRemoteEl(els.playBtn);
                } else if (!focusPreferredLyric()) {
                    focusRemoteEl(els.renameBtn);
                }
                return;
            }
            if (lyricIdx >= 0) {
                if (key === 'ArrowDown') {
                    if (lyricIdx + 1 < lyricNodes.length) {
                        const target = lyricNodes[lyricIdx + 1];
                        focusRemoteEl(target);
                        scrollLyricIntoCenter(target);
                    } else {
                        focusRemoteEl(els.progressTrack);
                    }
                } else if (lyricIdx - 1 >= 0) {
                    const target = lyricNodes[lyricIdx - 1];
                    focusRemoteEl(target);
                    scrollLyricIntoCenter(target);
                } else {
                    focusRemoteEl(els.renameBtn);
                }
                return;
            }
            if (active === els.renameBtn) {
                if (key === 'ArrowDown') {
                    if (!focusPreferredLyric()) {
                        focusRemoteEl(els.progressTrack || els.playBtn);
                    }
                }
                return;
            }
            focusRemoteEl(els.playBtn);
        }
    }

    document.addEventListener('keydown', handleTvRemoteKeydown);

    if (els.enableBtn && !els.enableBtn.classList.contains('hidden')) {
        focusRemoteEl(els.enableBtn);
    }

    connectWS();
})();
