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
        isPlaying: false,
        volume: 80,
        lyrics: [],
        audioUnlocked: false,
    };

    state.audio.crossOrigin = 'anonymous';
    state.audio.preload = 'auto';
    state.audio.volume = state.volume / 100;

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
        if (state.useYT && state.ytPlayer && typeof state.ytPlayer.getCurrentTime === 'function') {
            return state.ytPlayer.getCurrentTime() || 0;
        }
        return state.audio.currentTime || 0;
    }

    function getCurrentDuration() {
        if (state.useYT && state.ytPlayer && typeof state.ytPlayer.getDuration === 'function') {
            return state.ytPlayer.getDuration() || state.currentTrack?.duration || 0;
        }
        return state.audio.duration || state.currentTrack?.duration || 0;
    }

    function sendStateUpdate(extra = {}) {
        if (!state.ws || state.ws.readyState !== WebSocket.OPEN) return;
        state.ws.send(JSON.stringify({
            type: 'state_update',
            state: {
                name: state.deviceName,
                is_playing: state.isPlaying,
                current_track: state.currentTrack,
                position: getCurrentPosition(),
                duration: getCurrentDuration(),
                volume: state.volume,
                queue_index: state.queueIndex,
                ...extra,
            },
        }));
    }

    function updateProgressUI() {
        const pos = getCurrentPosition();
        const dur = getCurrentDuration();
        if (els.timeCurrent) els.timeCurrent.textContent = formatTime(pos);
        if (els.timeDuration) els.timeDuration.textContent = formatTime(dur);
        if (els.progressFill && dur > 0) {
            const pct = Math.min(100, Math.max(0, (pos / dur) * 100));
            els.progressFill.style.width = `${pct}%`;
        }
        syncLyricsToTime(pos);
    }

    function updatePlayButtonUI() {
        if (els.playBtn) {
            els.playBtn.textContent = state.isPlaying ? 'Pause' : 'Play';
        }
    }

    function renderTrackUI(track) {
        if (!track) return;
        els.idleSection?.classList.add('hidden');
        els.stageSection?.classList.remove('hidden');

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

    async function loadLyrics(track) {
        state.lyrics = [];
        if (!els.lyricsBox) return;
        els.lyricsBox.innerHTML = '';
        if (!track || !track.video_id) return;
        try {
            const q = new URLSearchParams({
                title: track.title || track.track_name || '',
                artist: track.artist || '',
                duration: String(track.duration || 0),
            });
            const res = await fetch(`/api/lyrics/${encodeURIComponent(track.video_id)}?${q.toString()}`);
            if (!res.ok) return;
            const data = await res.json();
            if (Array.isArray(data.synced_lyrics) && data.synced_lyrics.length > 0) {
                state.lyrics = data.synced_lyrics;
                els.lyricsBox.innerHTML = state.lyrics
                    .map((l, idx) => `<div class="tv-lyric-line" data-idx="${idx}">${escapeHtml(l.text || '')}</div>`)
                    .join('');
            } else if (data.plain_lyrics) {
                els.lyricsBox.innerHTML = data.plain_lyrics
                    .split('\n')
                    .slice(0, 20)
                    .map(line => `<div class="tv-lyric-line">${escapeHtml(line)}</div>`)
                    .join('');
            }
        } catch (e) {}
    }

    function syncLyricsToTime(sec) {
        if (!state.lyrics.length || !els.lyricsBox) return;
        let activeIdx = -1;
        for (let i = 0; i < state.lyrics.length; i++) {
            const lineTime = Number(state.lyrics[i].time ?? state.lyrics[i].start ?? 0);
            if (sec + 0.25 >= lineTime) activeIdx = i;
            else break;
        }
        const nodes = els.lyricsBox.querySelectorAll('.tv-lyric-line');
        nodes.forEach((n, idx) => {
            const isAct = idx === activeIdx;
            if (n.classList.contains('active') !== isAct) {
                n.classList.toggle('active', isAct);
                if (isAct) {
                    n.scrollIntoView({ behavior: 'smooth', block: 'center' });
                }
            }
        });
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
        state.currentTrack = track;
        state.useYT = false;
        clearInterval(state.ytPollTimer);
        if (state.ytPlayer && typeof state.ytPlayer.stopVideo === 'function') {
            try { state.ytPlayer.stopVideo(); } catch (e) {}
        }

        renderTrackUI(track);
        loadLyrics(track);

        const src = track.is_extracted || String(track.video_id).startsWith('ext_')
            ? `/api/extract/stream/${encodeURIComponent(track.video_id)}`
            : `/api/stream/${encodeURIComponent(track.video_id)}`;

        try { state.audio.pause(); } catch (e) {}
        state.audio.src = src;

        const seekAndPlay = async () => {
            if (startPosition > 0) {
                try { state.audio.currentTime = startPosition; } catch (e) {}
            }
            try {
                await state.audio.play();
                state.isPlaying = true;
                updatePlayButtonUI();
                sendStateUpdate();
            } catch (err) {
                if (err && err.name === 'AbortError') {
                    return;
                }
                if (err && err.name === 'NotAllowedError') {
                    els.enableBtn?.classList.remove('hidden');
                    state.isPlaying = false;
                    updatePlayButtonUI();
                    sendStateUpdate();
                } else {
                    state.useYT = true;
                    ensureYT(track.video_id, startPosition);
                }
            }
        };
        seekAndPlay();
    }

    function pausePlayback() {
        if (state.useYT && state.ytPlayer) {
            try { state.ytPlayer.pauseVideo(); } catch (e) {}
        } else {
            state.audio.pause();
        }
        state.isPlaying = false;
        updatePlayButtonUI();
        sendStateUpdate();
    }

    function resumePlayback() {
        if (state.useYT && state.ytPlayer) {
            try { state.ytPlayer.playVideo(); } catch (e) {}
            state.isPlaying = true;
            updatePlayButtonUI();
            sendStateUpdate();
        } else if (state.audio.src) {
            state.audio.play().then(() => {
                state.isPlaying = true;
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
        if (state.queueIndex + 1 < state.queue.length) {
            playQueueOffset(1);
            sendStateUpdate({ event: 'track_changed', queue_index: state.queueIndex });
        } else {
            state.isPlaying = false;
            updatePlayButtonUI();
            sendStateUpdate({ event: 'track_ended', finished_track_id: finishedId });
        }
    }

    state.audio.addEventListener('timeupdate', updateProgressUI);
    state.audio.addEventListener('play', () => {
        state.isPlaying = true;
        updatePlayButtonUI();
        sendStateUpdate();
    });
    state.audio.addEventListener('pause', () => {
        state.isPlaying = false;
        updatePlayButtonUI();
        sendStateUpdate();
    });
    state.audio.addEventListener('ended', handleEnded);
    state.audio.addEventListener('error', () => {
        if (!state.audio.getAttribute('src')) return;
        if (state.currentTrack && !state.useYT && !String(state.currentTrack.video_id).startsWith('ext_')) {
            state.useYT = true;
            ensureYT(state.currentTrack.video_id, 0);
        } else if (state.currentTrack) {
            handleEnded();
        }
    });

    function handleCommand(msg) {
        const cmd = msg.command;
        const p = msg.payload || {};
        if (cmd === 'play_track') {
            if (Array.isArray(p.queue)) {
                state.queue = p.queue;
                state.queueIndex = Number.isInteger(p.queue_index) ? p.queue_index : 0;
            }
            if (p.track) {
                playTrack(p.track, p.position || 0);
            }
        } else if (cmd === 'sync_queue') {
            if (Array.isArray(p.queue)) {
                state.queue = p.queue;
                if (Number.isInteger(p.queue_index)) state.queueIndex = p.queue_index;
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
            pausePlayback();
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

    document.addEventListener('keydown', (e) => {
        if (e.key === ' ' || e.key === 'Enter') {
            if (document.activeElement?.tagName !== 'BUTTON') {
                e.preventDefault();
                if (state.isPlaying) pausePlayback();
                else resumePlayback();
            }
        } else if (e.key === 'ArrowRight') {
            seekPlayback(getCurrentPosition() + 10);
        } else if (e.key === 'ArrowLeft') {
            seekPlayback(getCurrentPosition() - 10);
        }
    });

    connectWS();
})();
