/**
 * Wave — Library & Playlists Module
 * Manages user playlists, liked songs, listening history, and playlist detail view.
 */

const Library = {
    currentTab: 'liked',
    playlists: [],
    likedTracks: [],
    historyTracks: [],
    selectedTrackForPlaylist: null,
    currentPlaylistId: null,
    currentPlaylistName: '',
    currentPlaylistCover: '',
    currentPlaylistTracks: [],
    isReorderMode: false,
    _reorderQueuePromise: null,
    _dragTrackIndex: null,
    _addSearchAbortController: null,
    _addSearchDebounceTimer: null,
    _addSearchResults: [],
    _mergeMode: 'into_current',
    _mergeSelectedId: null,
    _isMergingPlaylists: false,
    _mergeNameEdited: false,

    async init() {
        this.bindEvents();
        await this.loadPlaylistsNav();
    },

    bindEvents() {
        // Tab switching
        document.querySelectorAll('.library-tabs .tab').forEach(tab => {
            tab.addEventListener('click', () => {
                document.querySelectorAll('.library-tabs .tab').forEach(t => t.classList.remove('active'));
                tab.classList.add('active');
                this.currentTab = tab.dataset.tab;
                this.renderTabContent();
            });
        });

        // Open create playlist modal
        document.getElementById('btn-create-playlist')?.addEventListener('click', () => {
            this.openCreatePlaylistModal();
        });

        // Close playlist modal
        document.getElementById('btn-close-playlist-modal')?.addEventListener('click', () => {
            this.closeCreatePlaylistModal();
        });
        document.getElementById('btn-cancel-playlist')?.addEventListener('click', () => {
            this.closeCreatePlaylistModal();
        });
        document.getElementById('playlist-modal')?.addEventListener('click', (e) => {
            if (e.target.id === 'playlist-modal') {
                this.closeCreatePlaylistModal();
            }
        });

        // Toggle Import link input in create/import playlist modal
        document.getElementById('playlist-import-checkbox')?.addEventListener('change', (e) => {
            this.togglePlaylistImportMode(e.target.checked);
        });

        // Paste link inside create/import playlist modal
        document.getElementById('btn-playlist-modal-paste')?.addEventListener('click', () => {
            this._pasteUrlToInput(document.getElementById('playlist-modal-url-input'));
        });

        // Submit create or import playlist
        document.getElementById('create-playlist-form')?.addEventListener('submit', (e) => {
            e.preventDefault();
            this.createPlaylist();
        });

        // Close add to playlist modal
        document.getElementById('btn-close-add-modal')?.addEventListener('click', () => {
            document.getElementById('add-to-playlist-modal')?.classList.add('hidden');
        });

        // Play playlist button
        document.getElementById('btn-play-playlist')?.addEventListener('click', () => {
            this.playCurrentPlaylist();
        });

        // Add songs sidebar drawer controls
        document.getElementById('btn-playlist-add')?.addEventListener('click', () => {
            this.openPlaylistAddDrawer();
        });
        document.getElementById('btn-close-playlist-add')?.addEventListener('click', () => {
            this.closePlaylistAddDrawer();
        });
        document.getElementById('playlist-add-search-form')?.addEventListener('submit', (e) => {
            e.preventDefault();
            const q = document.getElementById('playlist-add-search-input')?.value || '';
            this.searchSongsForPlaylist(q);
        });
        document.getElementById('playlist-add-search-input')?.addEventListener('input', (e) => {
            const val = e.target.value || '';
            document.getElementById('btn-playlist-add-search-clear')?.classList.toggle('hidden', val.length === 0);
            clearTimeout(this._addSearchDebounceTimer);
            const trimmed = val.trim();
            if (!trimmed) {
                if (this._addSearchAbortController) {
                    this._addSearchAbortController.abort();
                    this._addSearchAbortController = null;
                }
                this._addSearchResults = [];
                this.renderPlaylistAddEmpty();
                return;
            }
            if (trimmed.length >= 2) {
                this._addSearchDebounceTimer = setTimeout(() => {
                    this.searchSongsForPlaylist(trimmed);
                }, 350);
            }
        });
        document.getElementById('btn-playlist-add-search-clear')?.addEventListener('click', () => {
            const input = document.getElementById('playlist-add-search-input');
            if (input) {
                input.value = '';
                const isTouchDevice = window.matchMedia('(pointer: coarse)').matches || window.matchMedia('(hover: none)').matches;
                if (!isTouchDevice) input.focus();
            }
            document.getElementById('btn-playlist-add-search-clear')?.classList.add('hidden');
            clearTimeout(this._addSearchDebounceTimer);
            if (this._addSearchAbortController) {
                this._addSearchAbortController.abort();
                this._addSearchAbortController = null;
            }
            this._addSearchResults = [];
            this.renderPlaylistAddEmpty();
        });

        // Shuffle playlist button
        document.getElementById('btn-shuffle-playlist')?.addEventListener('click', () => {
            this.shufflePlayCurrentPlaylist();
        });

        // Playlist three-dots menu
        document.getElementById('btn-playlist-more')?.addEventListener('click', (e) => {
            e.stopPropagation();
            this.togglePlaylistMoreMenu();
        });
        document.getElementById('btn-playlist-reorder')?.addEventListener('click', () => {
            this.closePlaylistMoreMenu();
            this.toggleReorderMode();
        });
        document.getElementById('btn-playlist-reorder-done')?.addEventListener('click', () => {
            this.setReorderMode(false);
        });
        document.getElementById('btn-playlist-shuffle-order')?.addEventListener('click', () => {
            this.closePlaylistMoreMenu();
            this.shuffleCurrentPlaylistOrder();
        });
        document.getElementById('btn-playlist-merge-with')?.addEventListener('click', () => {
            this.closePlaylistMoreMenu();
            this.openMergePlaylistModal('new');
        });
        document.getElementById('btn-playlist-merge-into')?.addEventListener('click', () => {
            this.closePlaylistMoreMenu();
            this.openMergePlaylistModal('into_current');
        });

        // Delete playlist button
        document.getElementById('btn-delete-playlist')?.addEventListener('click', () => {
            this.closePlaylistMoreMenu();
            this.deleteCurrentPlaylist();
        });

        // Merge playlists modal controls
        document.getElementById('btn-close-merge-modal')?.addEventListener('click', () => {
            this.closeMergePlaylistModal();
        });
        document.getElementById('btn-cancel-merge-modal')?.addEventListener('click', () => {
            this.closeMergePlaylistModal();
        });
        document.getElementById('playlist-merge-modal')?.addEventListener('click', (e) => {
            if (e.target.id === 'playlist-merge-modal') {
                this.closeMergePlaylistModal();
            }
        });
        document.getElementById('playlist-merge-name-input')?.addEventListener('input', () => {
            this._mergeNameEdited = true;
        });
        document.getElementById('playlist-merge-form')?.addEventListener('submit', (e) => {
            e.preventDefault();
            this.submitMergePlaylist();
        });

        // Import Playlist drawer controls
        document.getElementById('btn-dropdown-import-playlist')?.addEventListener('click', () => {
            this.openImportPlaylistDrawer();
        });
        document.getElementById('btn-close-import-playlist')?.addEventListener('click', () => {
            this.closeImportPlaylistDrawer();
        });
        document.getElementById('btn-import-playlist-paste')?.addEventListener('click', () => {
            this._pasteUrlToInput(document.getElementById('import-playlist-url-input'));
        });
        document.getElementById('import-playlist-form')?.addEventListener('submit', (e) => {
            e.preventDefault();
            this.submitImportPlaylist();
        });
        document.getElementById('btn-import-open-playlist')?.addEventListener('click', () => {
            const pid = this.lastImportedPlaylist?.playlist?.id;
            this.closeImportPlaylistDrawer();
            if (pid) {
                this.viewPlaylist(pid);
            }
        });
        document.getElementById('btn-import-play-playlist')?.addEventListener('click', () => {
            const tracks = this.lastImportedPlaylist?.tracks;
            if (Array.isArray(tracks) && tracks.length > 0 && typeof Player !== 'undefined') {
                Player.setQueue(tracks, 0);
                Player.play(tracks[0]);
            }
        });
        document.addEventListener('click', (e) => {
            const importDrawer = document.getElementById('import-playlist-drawer');
            if (
                importDrawer &&
                !importDrawer.classList.contains('hidden') &&
                !importDrawer.contains(e.target) &&
                !e.target.closest('#btn-dropdown-import-playlist') &&
                !e.target.closest('.modal-overlay')
            ) {
                this.closeImportPlaylistDrawer();
            }

            const addDrawer = document.getElementById('playlist-add-drawer');
            if (
                addDrawer &&
                !addDrawer.classList.contains('hidden') &&
                !addDrawer.contains(e.target) &&
                !e.target.closest('#btn-playlist-add') &&
                !e.target.closest('.modal-overlay')
            ) {
                this.closePlaylistAddDrawer();
            }

            const moreMenu = document.getElementById('playlist-more-menu');
            if (
                moreMenu &&
                !moreMenu.classList.contains('hidden') &&
                !e.target.closest('#playlist-more-wrapper')
            ) {
                this.closePlaylistMoreMenu();
            }
        });
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') {
                this.closeImportPlaylistDrawer();
                this.closePlaylistAddDrawer();
                this.closePlaylistMoreMenu();
                this.closeCreatePlaylistModal();
                this.closeMergePlaylistModal();
            }
        });
    },

    // ============================================
    // Playlists in Sidebar
    // ============================================

    _loadPlaylistsPromise: null,
    _playlistsCacheTime: 0,

    _hasAuthSession() {
        if (typeof Auth !== 'undefined' && typeof Auth.hasSession === 'function') {
            return Auth.hasSession();
        }
        return Boolean(AppState.isAuthenticated && localStorage.getItem('wave_access_token'));
    },

    async loadPlaylistsNav(force = false) {
        if (!this._hasAuthSession()) {
            this.playlists = [];
            this._playlistsCacheTime = 0;
            this.renderPlaylistsNav();
            return;
        }

        const now = Date.now();
        if (!force && this.playlists && this.playlists.length > 0 && (now - this._playlistsCacheTime < 15000)) {
            this.renderPlaylistsNav();
            return;
        }

        if (this._loadPlaylistsPromise) {
            if (!force) return this._loadPlaylistsPromise;
            try { await this._loadPlaylistsPromise; } catch (e) {}
        }

        this._loadPlaylistsPromise = (async () => {
            try {
                const data = await API.get('/api/playlists', { cache: 'no-store' });
                if (data && Array.isArray(data.playlists)) {
                    this.playlists = data.playlists;
                    this._playlistsCacheTime = Date.now();
                    this.renderPlaylistsNav();
                }
            } catch (e) {
                console.debug('Playlists load failed:', e);
            }
        })().finally(() => {
            this._loadPlaylistsPromise = null;
        });

        return this._loadPlaylistsPromise;
    },

    renderPlaylistsNav() {
        const container = document.getElementById('playlist-nav');
        if (!container) return;

        if (this.playlists.length === 0) {
            container.innerHTML = `<li style="opacity: 0.5; font-size: 12px; cursor: default;">No playlists yet</li>`;
            return;
        }

        container.innerHTML = this.playlists.map(p => `
            <li onclick="Library.viewPlaylist('${escapeHtml(p.id)}')">
                <i data-lucide="music-2"></i>
                <span>${escapeHtml(p.name)}</span>
            </li>
        `).join('');

        safeCreateIcons({ nodes: [container] });
    },

    // ============================================
    // Library Tabs Rendering
    // ============================================

    switchToTab(tabName) {
        const targetTab = document.querySelector(`.library-tabs .tab[data-tab="${tabName}"]`);
        if (targetTab) {
            document.querySelectorAll('.library-tabs .tab').forEach(t => t.classList.remove('active'));
            targetTab.classList.add('active');
        }
        this.currentTab = tabName;
        this.renderTabContent();
    },

    async renderTabContent() {
        const container = document.getElementById('library-content');
        const extractPanel = document.getElementById('library-extract-panel');
        if (!container) return;

        if (this.currentTab === 'extract') {
            container.classList.add('hidden');
            if (extractPanel) {
                extractPanel.classList.remove('hidden');
                if (typeof safeCreateIcons === 'function') {
                    safeCreateIcons({ nodes: [extractPanel] });
                }
            }
            if (typeof Extract !== 'undefined') {
                Extract.loadHistory();
            }
            return;
        }

        extractPanel?.classList.add('hidden');
        container.classList.remove('hidden');

        container.innerHTML = `
            <div class="loading-state">
                <div class="loader"><div class="loader-bar"></div><div class="loader-bar"></div><div class="loader-bar"></div></div>
                <p>Loading...</p>
            </div>
        `;

        if (this.currentTab === 'liked') {
            await this.renderLikedTab(container);
        } else if (this.currentTab === 'history') {
            await this.renderHistoryTab(container);
        } else if (this.currentTab === 'local') {
            if (typeof LocalLibrary !== 'undefined') {
                LocalLibrary.renderLocalTab();
            }
        }
    },

    async renderLikedTab(container) {
        let tracks = [];
        let fetchedFromServer = false;
        if (this._hasAuthSession()) {
            try {
                // 1. Fetch authoritative list from backend API when authenticated
                const res = await API.get('/api/auth/liked', { cache: 'no-store' });
                if (res && Array.isArray(res.tracks)) {
                    tracks = res.tracks;
                    fetchedFromServer = true;
                    try {
                        localStorage.setItem('wave_liked_tracks', JSON.stringify(tracks));
                    } catch (e) {}
                }
            } catch (err) {
                // 2. Fallback to localStorage on transient network error
                try {
                    tracks = JSON.parse(localStorage.getItem('wave_liked_tracks') || '[]');
                } catch (e) {}
            }
        }

        if (!fetchedFromServer && (!tracks || tracks.length === 0)) {
            try {
                tracks = JSON.parse(localStorage.getItem('wave_liked_tracks') || '[]');
            } catch (e) {}
        }

        this.likedTracks = tracks;

        if (!tracks || tracks.length === 0) {
            container.innerHTML = `<div class="empty-state"><i data-lucide="heart"></i><p>No liked songs yet. Click the heart icon on any song!</p></div>`;
        } else {
            container.innerHTML = `
                <div class="section-header-row">
                    <button class="btn btn-primary" onclick="Library.playAllLiked()"><i data-lucide="play"></i> Play All (${tracks.length})</button>
                </div>
                <div class="track-list">
                    ${tracks.map((track, i) => {
                        const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : {
                            title: track.track_name || track.title || '',
                            movie: track.movie || '',
                            language: track.language || '',
                            artist: /^unknown(\s+artist)?$/i.test(String(track.artist || '').trim()) ? '' : (track.artist || ''),
                            subtitle: /^unknown(\s+artist)?$/i.test(String(track.artist || '').trim()) ? '' : (track.artist || '')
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

                        const safeVideoId = escapeHtml(track.video_id || '');
                        const rawThumb = typeof getProfessionalTrackArtwork === 'function' ? getProfessionalTrackArtwork(track) : (track.thumbnail || track.album_art || '');
                        const safeThumb = escapeHtml(rawThumb);
                        const safeTrackJson = JSON.stringify(track).replace(/"/g, '&quot;');

                        return `
                        <div class="track-row" role="button" tabindex="0" onclick="Library.playLikedIndex(${i})" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();Library.playLikedIndex(${i});}">
                            <div class="track-row-art${safeThumb ? '' : ' no-art'}">
                                <img src="${safeThumb}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.style.display='none';this.parentElement?.classList.add('no-art');">
                            </div>
                            <div class="track-row-info">
                                <div class="track-row-title">${name}</div>
                                <div class="track-row-artist">${subtitleHtml}</div>
                            </div>
                            <div class="track-row-duration">${formatDuration(track.duration)}</div>
                            <div class="track-row-actions">
                                <button class="btn-icon" onclick="event.stopPropagation(); downloadSong('${safeVideoId}', '${name}', '${movie || artist}')" title="Download">
                                    <i data-lucide="download"></i>
                                </button>
                                <button class="btn-icon btn-like liked" onclick="event.stopPropagation(); Library.unlikeTrack('${safeVideoId}')" title="Unlike">
                                    <i data-lucide="heart" style="fill: var(--color-error); color: var(--color-error);"></i>
                                </button>
                                <button class="btn-icon" onclick="event.stopPropagation(); Library.openAddToPlaylistModal('${safeVideoId}', ${safeTrackJson})" title="Add to playlist">
                                    <i data-lucide="plus"></i>
                                </button>
                            </div>
                        </div>
                    `;}).join('')}
                </div>
            `;
        }
        safeCreateIcons({ nodes: [container] });
    },

    renderPlaylistsGrid(container) {
        if (!container) return;
        container.innerHTML = `
            <div class="playlist-grid">
                <div class="playlist-card playlist-card-create" role="button" tabindex="0" onclick="Library.openCreatePlaylistModal()" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();Library.openCreatePlaylistModal();}">
                    <div class="playlist-card-cover playlist-card-create-cover">
                        <span class="playlist-create-plus" aria-hidden="true">
                            <i data-lucide="plus"></i>
                        </span>
                    </div>
                    <div class="playlist-card-meta">
                        <div class="playlist-card-title">Create or Import</div>
                        <div class="playlist-card-count">New mix or link</div>
                    </div>
                </div>
                ${this.playlists.map(p => {
                    const safeId = escapeHtml(p.id);
                    const safeName = escapeHtml(p.name);
                    const safeCover = p.cover_url ? escapeHtml(p.cover_url) : '';
                    return `
                    <div class="playlist-card" role="button" tabindex="0" onclick="Library.viewPlaylist('${safeId}')" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();Library.viewPlaylist('${safeId}');}">
                        <div class="playlist-card-cover${safeCover ? '' : ' is-empty'}">
                            ${safeCover ? `<img src="${safeCover}" alt="" referrerpolicy="no-referrer" onerror="this.style.display='none';this.parentElement?.classList.add('is-empty');">` : ''}
                            <i data-lucide="list-music" class="playlist-cover-fallback"></i>
                        </div>
                        <div class="playlist-card-meta">
                            <div class="playlist-card-title" title="${safeName}">${safeName}</div>
                            <div class="playlist-card-count">${p.track_count} ${p.track_count === 1 ? 'song' : 'songs'}</div>
                        </div>
                    </div>
                `;
                }).join('')}
            </div>
        `;
        safeCreateIcons({ nodes: [container] });
    },

    async renderPlaylistsPage(force = false) {
        const container = document.getElementById('playlists-page-content');
        if (!container) return;

        if (!this.playlists || this.playlists.length === 0) {
            container.innerHTML = `
                <div class="loading-state">
                    <div class="loader"><div class="loader-bar"></div><div class="loader-bar"></div><div class="loader-bar"></div></div>
                    <p>Loading...</p>
                </div>
            `;
        }

        await this.loadPlaylistsNav(force);
        this.renderPlaylistsGrid(container);
    },

    async renderPlaylistsTab(container) {
        await this.loadPlaylistsNav();
        this.renderPlaylistsGrid(container);
    },

    playHistoryTrack(index) {
        if (this.historyTracks && this.historyTracks[index]) {
            const item = this.historyTracks[index];
            const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(item) : { title: item.title, artist: item.artist };
            if (typeof playSingleTrack === 'function') {
                playSingleTrack(item.video_id, {
                    video_id: item.video_id,
                    track_name: meta.title || item.track_name || item.title,
                    title: meta.title || item.title,
                    artist: meta.artist || item.artist,
                    movie: meta.movie || item.movie || '',
                    language: meta.language || item.language || '',
                    subtitle: meta.subtitle || item.subtitle || '',
                    duration: item.duration || 0,
                    thumbnail: item.thumbnail
                }, 'history');
            }
        }
    },

    async renderHistoryTab(container) {
        try {
            let historyItems = [];
            const storageKey = typeof getRecentlyPlayedStorageKey === 'function'
                ? getRecentlyPlayedStorageKey()
                : 'wave_recently_played_guest';

            if (this._hasAuthSession()) {
                try {
                    const data = await API.get('/api/history?limit=40', { cache: 'no-store' });
                    if (data && Array.isArray(data.history)) {
                        historyItems = data.history;
                        try {
                            localStorage.setItem(storageKey, JSON.stringify(historyItems.slice(0, 30)));
                        } catch (e) {}
                    }
                } catch (e) {
                    try {
                        const raw = localStorage.getItem(storageKey);
                        if (raw) historyItems = JSON.parse(raw);
                    } catch (err) {}
                }
            } else {
                try {
                    const raw = localStorage.getItem(storageKey);
                    if (raw) historyItems = JSON.parse(raw);
                } catch (e) {}
            }

            this.historyTracks = Array.isArray(historyItems) ? historyItems : [];

            if (this.historyTracks.length > 0) {
                container.innerHTML = `
                    <div class="section-header-row">
                        <span style="font-size: 13px; color: var(--text-tertiary);">${historyItems.length} recently played songs</span>
                        <button class="btn btn-ghost" onclick="Library.clearHistory()"><i data-lucide="trash-2"></i> Clear History</button>
                    </div>
                    <div class="track-list">
                        ${historyItems.map((item, i) => {
                            const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(item) : { title: item.title, movie: '', language: '', artist: item.artist, subtitle: item.artist };
                            const sub = meta.movie ? (meta.language ? `${meta.movie} • ${meta.language}` : meta.movie) : (meta.language ? `${meta.artist} • ${meta.language}` : meta.artist);
                            const histThumb = escapeHtml(typeof getProfessionalTrackArtwork === 'function' ? getProfessionalTrackArtwork(item) : (item.thumbnail || item.album_art || ''));
                            return `
                            <div class="track-row" role="button" tabindex="0" onclick="Library.playHistoryTrack(${i})" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();Library.playHistoryTrack(${i});}">
                                <div class="track-row-art${histThumb ? '' : ' no-art'}">
                                    <img src="${histThumb}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.style.display='none';this.parentElement?.classList.add('no-art');">
                                </div>
                                <div class="track-row-info">
                                    <div class="track-row-title">${escapeHtml(meta.title)}</div>
                                    <div class="track-row-artist">${escapeHtml(sub)}</div>
                                </div>
                                <div class="track-row-duration">
                                    <button class="btn-icon" onclick="event.stopPropagation(); Library.playHistoryTrack(${i})" title="Play">
                                        <i data-lucide="play"></i>
                                    </button>
                                </div>
                            </div>
                        `;}).join('')}
                    </div>
                `;
            } else {
                container.innerHTML = `<div class="empty-state"><i data-lucide="clock"></i><p>Your listening history is empty</p></div>`;
            }
        } catch {
            container.innerHTML = `<div class="empty-state"><i data-lucide="clock"></i><p>Could not load history</p></div>`;
        }
        safeCreateIcons({ nodes: [container] });
    },

    // ============================================
    // Playlist Creation & Modal Import
    // ============================================

    _isSavingPlaylist: false,

    async _pasteUrlToInput(urlInput) {
        if (!urlInput) return;
        try {
            const text = await navigator.clipboard.readText();
            if (text && text.trim()) {
                urlInput.value = text.trim();
                showToast('Playlist link pasted', 'info');
            }
        } catch {
            showToast('Please paste the playlist link manually', 'warning');
            urlInput.focus();
        }
    },

    _normalizePlaylistUrl(rawUrl, urlInput = null) {
        let url = (rawUrl || '').trim();
        if (!url) return '';
        if (!url.includes('://') && !/^[a-zA-Z][a-zA-Z0-9+.-]*:/.test(url)) {
            url = `https://${url}`;
            if (urlInput) urlInput.value = url;
        }
        return url;
    },

    async _importPlaylistFromApi(url, name = '') {
        const payload = { url };
        if (name) payload.name = name;
        const res = await API.post('/api/playlists/import', payload);
        if (!res || !res.playlist) {
            throw new Error('Could not import playlist');
        }
        this.lastImportedPlaylist = res;
        return res;
    },

    _refreshActivePlaylistsView() {
        if (AppState.currentPage === 'playlists') {
            this.renderPlaylistsGrid(document.getElementById('playlists-page-content'));
        } else if (AppState.currentPage === 'library' && this.currentTab === 'playlists') {
            this.renderTabContent();
        }
    },

    togglePlaylistImportMode(isImport) {
        const urlGroup = document.getElementById('playlist-import-url-group');
        const urlInput = document.getElementById('playlist-modal-url-input');
        const nameInput = document.getElementById('playlist-name-input');
        const saveBtn = document.getElementById('btn-save-playlist');
        const errorEl = document.getElementById('playlist-modal-error');

        errorEl?.classList.add('hidden');
        urlGroup?.classList.toggle('hidden', !isImport);

        if (nameInput) {
            nameInput.required = !isImport;
            nameInput.placeholder = isImport ? 'Optional (keeps original name if blank)' : 'My Awesome Mix';
        }
        if (urlInput) {
            urlInput.required = Boolean(isImport);
            if (!isImport) urlInput.value = '';
        }
        if (saveBtn) {
            saveBtn.textContent = isImport ? 'Import' : 'Create';
        }
    },

    openCreatePlaylistModal() {
        if (!this._hasAuthSession()) {
            showToast('Sign in to create or import playlists', 'info');
            if (typeof Auth !== 'undefined') Auth.showAuthModal();
            return;
        }
        const nameInput = document.getElementById('playlist-name-input');
        const importCheckbox = document.getElementById('playlist-import-checkbox');
        const urlInput = document.getElementById('playlist-modal-url-input');
        const saveBtn = document.getElementById('btn-save-playlist');

        if (nameInput) nameInput.value = '';
        if (importCheckbox) importCheckbox.checked = false;
        if (urlInput) urlInput.value = '';
        if (saveBtn) saveBtn.disabled = false;
        this._isSavingPlaylist = false;
        this.togglePlaylistImportMode(false);

        document.getElementById('playlist-modal')?.classList.remove('hidden');
        const isTouchDevice = window.matchMedia('(pointer: coarse)').matches || window.matchMedia('(hover: none)').matches;
        if (!isTouchDevice) {
            nameInput?.focus();
        }
    },

    closeCreatePlaylistModal() {
        document.getElementById('playlist-modal')?.classList.add('hidden');
        document.getElementById('playlist-modal-error')?.classList.add('hidden');
        this._isSavingPlaylist = false;
        const saveBtn = document.getElementById('btn-save-playlist');
        const isImport = Boolean(document.getElementById('playlist-import-checkbox')?.checked);
        if (saveBtn) {
            saveBtn.disabled = false;
            saveBtn.textContent = isImport ? 'Import' : 'Create';
        }
    },

    async createPlaylist() {
        if (this._isSavingPlaylist) return;
        const nameInput = document.getElementById('playlist-name-input');
        const importCheckbox = document.getElementById('playlist-import-checkbox');
        const urlInput = document.getElementById('playlist-modal-url-input');
        const saveBtn = document.getElementById('btn-save-playlist');
        const errorEl = document.getElementById('playlist-modal-error');
        const errorMsgEl = document.getElementById('playlist-modal-error-msg');

        const name = (nameInput?.value || '').trim();
        const isImport = Boolean(importCheckbox?.checked);

        if (!isImport) {
            if (!name) return;
            this._isSavingPlaylist = true;
            if (saveBtn) saveBtn.disabled = true;
            try {
                await API.post('/api/playlists', { name });
                this.closeCreatePlaylistModal();
                showToast(`Playlist "${name}" created!`, 'success');
                await this.loadPlaylistsNav(true);
                this._refreshActivePlaylistsView();
            } catch (e) {
                showToast('Failed to create playlist', 'error');
            } finally {
                this._isSavingPlaylist = false;
                if (saveBtn) saveBtn.disabled = false;
            }
            return;
        }

        const url = this._normalizePlaylistUrl(urlInput?.value, urlInput);
        if (!url) {
            showToast('Please paste a playlist link first', 'warning');
            urlInput?.focus();
            return;
        }

        this._isSavingPlaylist = true;
        errorEl?.classList.add('hidden');
        if (saveBtn) {
            saveBtn.disabled = true;
            saveBtn.textContent = 'Importing...';
        }

        try {
            const res = await this._importPlaylistFromApi(url, name);
            const pl = res.playlist;
            const tracks = Array.isArray(res.tracks) ? res.tracks : [];
            const count = res.imported_count ?? tracks.length;
            this.closeCreatePlaylistModal();
            await this.loadPlaylistsNav(true);
            this._refreshActivePlaylistsView();
            showToast(`Imported ${count} ${count === 1 ? 'song' : 'songs'} into "${pl.name}"`, 'success');
        } catch (err) {
            const msg = err?.message || 'Failed to import playlist from this link.';
            if (errorMsgEl) errorMsgEl.textContent = msg;
            errorEl?.classList.remove('hidden');
            showToast(msg, 'error');
        } finally {
            this._isSavingPlaylist = false;
            if (saveBtn) {
                saveBtn.disabled = false;
                saveBtn.textContent = importCheckbox?.checked ? 'Import' : 'Create';
            }
        }
    },

    // ============================================
    // Import Playlist (Right Drawer)
    // ============================================

    lastImportedPlaylist: null,
    _isImportingPlaylist: false,

    openImportPlaylistDrawer() {
        document.getElementById('profile-dropdown')?.classList.add('hidden');
        document.getElementById('top-user-avatar')?.setAttribute('aria-expanded', 'false');

        if (!this._hasAuthSession()) {
            showToast('Sign in to import playlists', 'info');
            if (typeof Auth !== 'undefined') Auth.showAuthModal();
            return;
        }

        if (typeof Player !== 'undefined' && typeof Player.toggleLyricsMoreSheet === 'function') {
            Player.toggleLyricsMoreSheet(false);
        }
        if (typeof CastManager !== 'undefined' && typeof CastManager.closeDrawer === 'function') {
            CastManager.closeDrawer();
        }
        if (typeof PairManager !== 'undefined' && typeof PairManager.closeDrawer === 'function') {
            PairManager.closeDrawer();
        }
        this.closePlaylistAddDrawer();

        const drawer = document.getElementById('import-playlist-drawer');
        if (!drawer) return;

        document.getElementById('import-playlist-error')?.classList.add('hidden');
        drawer.classList.remove('hidden');

        const isTouchDevice = window.matchMedia('(pointer: coarse)').matches || window.matchMedia('(hover: none)').matches;
        if (!isTouchDevice) {
            setTimeout(() => {
                document.getElementById('import-playlist-url-input')?.focus();
            }, 80);
        }

        if (typeof window.safeCreateIcons === 'function') {
            window.safeCreateIcons({ nodes: [drawer] });
        }
    },

    closeImportPlaylistDrawer() {
        document.getElementById('import-playlist-drawer')?.classList.add('hidden');
    },

    async submitImportPlaylist() {
        if (this._isImportingPlaylist) return;
        if (!this._hasAuthSession()) {
            showToast('Sign in to import playlists', 'info');
            if (typeof Auth !== 'undefined') Auth.showAuthModal();
            return;
        }

        const urlInput = document.getElementById('import-playlist-url-input');
        const nameInput = document.getElementById('import-playlist-name-input');
        const submitBtn = document.getElementById('btn-import-playlist-submit');
        const loadingEl = document.getElementById('import-playlist-loading');
        const errorEl = document.getElementById('import-playlist-error');
        const errorMsgEl = document.getElementById('import-playlist-error-msg');
        const resultEl = document.getElementById('import-playlist-result');

        let url = this._normalizePlaylistUrl(urlInput?.value, urlInput);
        const name = (nameInput?.value || '').trim();

        if (!url) {
            showToast('Please paste a playlist link first', 'warning');
            urlInput?.focus();
            return;
        }

        this._isImportingPlaylist = true;
        if (submitBtn) submitBtn.disabled = true;
        errorEl?.classList.add('hidden');
        resultEl?.classList.add('hidden');
        loadingEl?.classList.remove('hidden');

        try {
            const res = await this._importPlaylistFromApi(url, name);
            const pl = res.playlist;
            const tracks = Array.isArray(res.tracks) ? res.tracks : [];

            const coverEl = document.getElementById('import-result-cover');
            if (coverEl) {
                coverEl.innerHTML = '';
                if (pl.cover_url && /^https?:\/\//i.test(pl.cover_url)) {
                    const img = document.createElement('img');
                    img.src = pl.cover_url;
                    img.alt = '';
                    img.referrerPolicy = 'no-referrer';
                    coverEl.appendChild(img);
                } else {
                    const icon = document.createElement('i');
                    icon.setAttribute('data-lucide', 'list-music');
                    coverEl.appendChild(icon);
                }
            }

            const titleEl = document.getElementById('import-result-title');
            if (titleEl) titleEl.textContent = pl.name || 'Imported Playlist';

            const countEl = document.getElementById('import-result-count');
            if (countEl) {
                const count = res.imported_count ?? tracks.length;
                const skipped = Number(res.skipped_count || 0);
                countEl.textContent = skipped > 0
                    ? `${count} ${count === 1 ? 'song' : 'songs'} imported (${skipped} unavailable skipped)`
                    : `${count} ${count === 1 ? 'song' : 'songs'} imported`;
            }

            const tracksListEl = document.getElementById('import-result-tracks');
            if (tracksListEl) {
                tracksListEl.innerHTML = tracks.slice(0, 30).map((t) => {
                    const safeTitle = escapeHtml(t.title || 'Song');
                    const safeArtist = escapeHtml(t.artist || '');
                    const durText = typeof formatDuration === 'function' ? formatDuration(t.duration || 0) : '';
                    return `
                        <div class="import-result-track-row">
                            <div class="import-result-track-info">
                                <div class="import-result-track-title">${safeTitle}</div>
                                ${safeArtist ? `<div class="import-result-track-artist">${safeArtist}</div>` : ''}
                            </div>
                            <span class="import-result-track-dur">${escapeHtml(durText)}</span>
                        </div>
                    `;
                }).join('');
            }

            resultEl?.classList.remove('hidden');
            if (typeof window.safeCreateIcons === 'function') {
                window.safeCreateIcons({ nodes: [resultEl] });
            }

            if (urlInput) urlInput.value = '';
            if (nameInput) nameInput.value = '';

            await this.loadPlaylistsNav(true);
            this._refreshActivePlaylistsView();

            showToast(`Imported ${res.imported_count ?? tracks.length} songs into "${pl.name}"`, 'success');
        } catch (err) {
            const msg = err?.message || 'Failed to import playlist from this link.';
            if (errorMsgEl) errorMsgEl.textContent = msg;
            errorEl?.classList.remove('hidden');
            showToast(msg, 'error');
        } finally {
            this._isImportingPlaylist = false;
            if (submitBtn) submitBtn.disabled = false;
            loadingEl?.classList.add('hidden');
        }
    },

    // ============================================
    // View Playlist Details
    // ============================================

    async viewPlaylist(playlistId, updateHash = true) {
        if (!this._hasAuthSession()) {
            showToast('Sign in to view playlists', 'info');
            if (typeof Auth !== 'undefined') Auth.showAuthModal();
            return;
        }
        const isSwitchingPlaylist = String(this.currentPlaylistId || '') !== String(playlistId || '');
        if (isSwitchingPlaylist || updateHash) {
            this.isReorderMode = false;
        }
        this.closePlaylistMoreMenu();
        this.currentPlaylistId = playlistId;
        navigateTo('playlist-detail', updateHash, { playlistId });

        try {
            const data = await API.get(`/api/playlists/${encodeURIComponent(playlistId)}`, { cache: 'no-store' });
            if (data) {
                this.currentPlaylistName = data.name || '';
                this.currentPlaylistCover = data.cover_url || '';
                document.getElementById('playlist-detail-title').textContent = data.name;
                const detailDescEl = document.getElementById('playlist-detail-desc');
                if (detailDescEl) {
                    detailDescEl.textContent = data.description || '';
                    detailDescEl.classList.toggle('hidden', !data.description);
                }

                const coverEl = document.getElementById('playlist-detail-cover');
                if (data.cover_url) {
                    coverEl.innerHTML = `<img src="${escapeHtml(data.cover_url)}" alt="" referrerpolicy="no-referrer">`;
                } else {
                    coverEl.innerHTML = `<i data-lucide="list-music"></i>`;
                }

                this.currentPlaylistTracks = Array.isArray(data.tracks) ? data.tracks : [];
                this.renderPlaylistTracks();

                const addTargetEl = document.getElementById('playlist-add-target-name');
                if (addTargetEl) {
                    addTargetEl.textContent = `Adding to "${this.currentPlaylistName || 'playlist'}"`;
                }
                if (!document.getElementById('playlist-add-drawer')?.classList.contains('hidden')) {
                    this.renderPlaylistAddResults();
                }
            }
        } catch (e) {
            showToast('Failed to load playlist', 'error');
        }
    },

    renderPlaylistTracks() {
        const tracks = Array.isArray(this.currentPlaylistTracks) ? this.currentPlaylistTracks : [];
        const count = tracks.length;
        const metaEl = document.getElementById('playlist-detail-meta');
        if (metaEl) {
            metaEl.textContent = `${count} ${count === 1 ? 'song' : 'songs'}`;
        }

        if (count === 0 && this.isReorderMode) {
            this.isReorderMode = false;
        }

        const reorderBar = document.getElementById('playlist-reorder-bar');
        reorderBar?.classList.toggle('hidden', !this.isReorderMode);

        const reorderLabel = document.getElementById('playlist-reorder-menu-label');
        if (reorderLabel) {
            reorderLabel.textContent = this.isReorderMode ? 'Done Reordering' : 'Reorder Songs';
        }

        const listContainer = document.getElementById('playlist-track-list');
        if (!listContainer) return;

        if (count === 0) {
            listContainer.innerHTML = `<div class="empty-state"><i data-lucide="music"></i><p>This playlist is empty. Click Add to search and add songs!</p></div>`;
            safeCreateIcons({ nodes: [document.getElementById('page-playlist-detail')] });
            return;
        }

        const safePid = escapeHtml(this.currentPlaylistId || '');
        listContainer.innerHTML = `
            <div class="track-list${this.isReorderMode ? ' is-reordering' : ''}">
                ${tracks.map((track, i) => {
                    const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : { title: track.title, movie: '', language: '', artist: track.artist, subtitle: track.artist };
                    const sub = meta.movie ? (meta.language ? `${meta.movie} • ${meta.language}` : meta.movie) : (meta.language ? `${meta.artist} • ${meta.language}` : meta.artist);
                    const safeVid = escapeHtml(track.video_id || '');
                    const rowAttrs = this.isReorderMode
                        ? `class="track-row is-reordering" data-track-index="${i}" data-video-id="${safeVid}" draggable="true"`
                        : `class="track-row" data-track-index="${i}" data-video-id="${safeVid}" role="button" tabindex="0" onclick="Library.playPlaylistIndex(${i})" onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();Library.playPlaylistIndex(${i});}"`;
                    const actionsHtml = this.isReorderMode
                        ? `
                            <button type="button" class="btn-icon btn-reorder-move" data-move-dir="-1" onclick="event.stopPropagation(); Library.movePlaylistTrack(${i}, -1)" title="Move up" aria-label="Move up" ${i === 0 ? 'disabled' : ''}>
                                <i data-lucide="chevron-up"></i>
                            </button>
                            <button type="button" class="btn-icon btn-reorder-move" data-move-dir="1" onclick="event.stopPropagation(); Library.movePlaylistTrack(${i}, 1)" title="Move down" aria-label="Move down" ${i === count - 1 ? 'disabled' : ''}>
                                <i data-lucide="chevron-down"></i>
                            </button>
                        `
                        : `
                            <button type="button" class="btn-icon" onclick="event.stopPropagation(); Library.removeTrackFromPlaylist('${safePid}', '${safeVid}')" title="Remove from playlist" aria-label="Remove from playlist">
                                <i data-lucide="trash"></i>
                            </button>
                        `;
                    const plThumb = escapeHtml(typeof getProfessionalTrackArtwork === 'function' ? getProfessionalTrackArtwork(track) : (track.thumbnail || track.album_art || ''));
                    return `
                    <div ${rowAttrs}>
                        <div class="track-row-art${plThumb ? '' : ' no-art'}">
                            <img src="${plThumb}" alt="" loading="lazy" referrerpolicy="no-referrer" onerror="this.style.display='none';this.parentElement?.classList.add('no-art');">
                        </div>
                        <div class="track-row-info">
                            <div class="track-row-title">${escapeHtml(meta.title)}</div>
                            <div class="track-row-artist">${escapeHtml(sub)}</div>
                        </div>
                        <div class="track-row-duration">${formatDuration(track.duration)}</div>
                        <div class="track-row-actions">
                            ${actionsHtml}
                        </div>
                    </div>
                `;
                }).join('')}
            </div>
        `;

        if (this.isReorderMode) {
            this._bindPlaylistDragReorder(listContainer);
        }

        safeCreateIcons({ nodes: [document.getElementById('page-playlist-detail')] });
    },

    _bindPlaylistDragReorder(listContainer) {
        const rows = listContainer.querySelectorAll('.track-row.is-reordering');
        rows.forEach((row) => {
            row.addEventListener('dragstart', (e) => {
                this._dragTrackIndex = Number(row.dataset.trackIndex);
                row.classList.add('is-dragging');
                if (e.dataTransfer) {
                    e.dataTransfer.effectAllowed = 'move';
                    e.dataTransfer.setData('text/plain', String(this._dragTrackIndex));
                }
            });
            row.addEventListener('dragover', (e) => {
                e.preventDefault();
                if (e.dataTransfer) e.dataTransfer.dropEffect = 'move';
                row.classList.add('is-drag-over');
            });
            row.addEventListener('dragleave', () => {
                row.classList.remove('is-drag-over');
            });
            row.addEventListener('drop', (e) => {
                e.preventDefault();
                row.classList.remove('is-drag-over');
                const toIndex = Number(row.dataset.trackIndex);
                const fromIndex = this._dragTrackIndex;
                this._dragTrackIndex = null;
                if (Number.isInteger(fromIndex) && Number.isInteger(toIndex) && fromIndex !== toIndex) {
                    this.reorderPlaylistTrackTo(fromIndex, toIndex);
                }
            });
            row.addEventListener('dragend', () => {
                this._dragTrackIndex = null;
                listContainer.querySelectorAll('.track-row').forEach((r) => {
                    r.classList.remove('is-dragging', 'is-drag-over');
                });
            });
        });
    },

    togglePlaylistMoreMenu(forceState = null) {
        const menu = document.getElementById('playlist-more-menu');
        const btn = document.getElementById('btn-playlist-more');
        if (!menu || !btn) return;
        const willOpen = forceState !== null ? Boolean(forceState) : menu.classList.contains('hidden');
        menu.classList.toggle('hidden', !willOpen);
        btn.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
        if (willOpen) {
            safeCreateIcons({ nodes: [menu] });
        }
    },

    closePlaylistMoreMenu() {
        const menu = document.getElementById('playlist-more-menu');
        const btn = document.getElementById('btn-playlist-more');
        menu?.classList.add('hidden');
        btn?.setAttribute('aria-expanded', 'false');
    },

    toggleReorderMode() {
        if (!this.currentPlaylistTracks || this.currentPlaylistTracks.length < 2) {
            showToast('Add at least 2 songs to reorder', 'info');
            return;
        }
        this.setReorderMode(!this.isReorderMode);
    },

    setReorderMode(enabled) {
        this.isReorderMode = Boolean(enabled);
        this.renderPlaylistTracks();
    },

    movePlaylistTrack(index, delta) {
        const tracks = this.currentPlaylistTracks;
        if (!Array.isArray(tracks) || tracks.length < 2) return;
        const targetIndex = index + delta;
        if (targetIndex < 0 || targetIndex >= tracks.length) return;
        this.reorderPlaylistTrackTo(index, targetIndex, delta);
    },

    reorderPlaylistTrackTo(fromIndex, toIndex, focusDelta = null) {
        const tracks = this.currentPlaylistTracks;
        if (!Array.isArray(tracks) || fromIndex === toIndex) return;
        if (fromIndex < 0 || fromIndex >= tracks.length || toIndex < 0 || toIndex >= tracks.length) return;

        const [moved] = tracks.splice(fromIndex, 1);
        tracks.splice(toIndex, 0, moved);
        this.renderPlaylistTracks();

        if (focusDelta !== null) {
            const listEl = document.getElementById('playlist-track-list');
            const targetRow = listEl?.querySelector(`.track-row[data-track-index="${toIndex}"]`);
            let focusBtn = targetRow?.querySelector(`.btn-reorder-move[data-move-dir="${focusDelta}"]`);
            if (!focusBtn || focusBtn.disabled) {
                const altDir = focusDelta === -1 ? 1 : -1;
                focusBtn = targetRow?.querySelector(`.btn-reorder-move[data-move-dir="${altDir}"]`);
            }
            focusBtn?.focus();
        }

        this._persistPlaylistOrder();
    },

    _persistPlaylistOrder() {
        const playlistId = this.currentPlaylistId;
        const videoIds = (this.currentPlaylistTracks || []).map(t => t?.video_id).filter(Boolean);
        if (!playlistId || videoIds.length === 0) return;

        const prev = this._reorderQueuePromise || Promise.resolve();
        this._reorderQueuePromise = prev.catch(() => {}).then(async () => {
            try {
                await API.put(`/api/playlists/${encodeURIComponent(playlistId)}/reorder`, {
                    video_ids: videoIds,
                });
            } catch (e) {
                showToast('Failed to save playlist order', 'error');
            }
        });
    },

    playCurrentPlaylist() {
        if (this.currentPlaylistTracks && this.currentPlaylistTracks.length > 0) {
            Player.setQueue(this.currentPlaylistTracks, 0);
            Player.play(this.currentPlaylistTracks[0]);
        }
    },

    shufflePlayCurrentPlaylist() {
        const tracks = this.currentPlaylistTracks;
        if (!tracks || tracks.length === 0) {
            showToast('Playlist is empty', 'info');
            return;
        }
        const randIdx = Math.floor(Math.random() * tracks.length);
        if (typeof Player !== 'undefined') {
            Player.shuffleEnabled = true;
            Player.elements?.shuffleBtn?.classList.toggle('active', true);
            if (typeof Player.saveState === 'function') {
                Player.saveState();
            }
            Player.setQueue(tracks, randIdx);
            Player.play(tracks[randIdx]);
        }
        showToast(`Shuffling "${this.currentPlaylistName || 'playlist'}"`, 'info');
    },

    async shuffleCurrentPlaylistOrder() {
        if (!this.currentPlaylistId) return;
        if (!this.currentPlaylistTracks || this.currentPlaylistTracks.length < 2) {
            showToast('Add at least 2 songs to shuffle order', 'info');
            return;
        }
        try {
            const res = await API.post(`/api/playlists/${encodeURIComponent(this.currentPlaylistId)}/shuffle`, {});
            if (res && Array.isArray(res.tracks)) {
                this.currentPlaylistTracks = res.tracks;
                this.renderPlaylistTracks();
            }
            showToast('Playlist order shuffled', 'success');
        } catch (e) {
            showToast('Failed to shuffle playlist order', 'error');
        }
    },

    playPlaylistIndex(index) {
        if (this.isReorderMode) return;
        if (this.currentPlaylistTracks && this.currentPlaylistTracks[index]) {
            Player.setQueue(this.currentPlaylistTracks, index);
            Player.play(this.currentPlaylistTracks[index]);
        }
    },

    // ============================================
    // Add Songs Sidebar Search Drawer
    // ============================================

    openPlaylistAddDrawer() {
        if (!this._hasAuthSession()) {
            showToast('Sign in to add songs to playlists', 'info');
            if (typeof Auth !== 'undefined') Auth.showAuthModal();
            return;
        }
        if (!this.currentPlaylistId) return;

        this.closePlaylistMoreMenu();
        if (typeof Player !== 'undefined' && typeof Player.toggleLyricsMoreSheet === 'function') {
            Player.toggleLyricsMoreSheet(false);
        }
        if (typeof CastManager !== 'undefined' && typeof CastManager.closeDrawer === 'function') {
            CastManager.closeDrawer();
        }
        if (typeof PairManager !== 'undefined' && typeof PairManager.closeDrawer === 'function') {
            PairManager.closeDrawer();
        }
        this.closeImportPlaylistDrawer();

        const drawer = document.getElementById('playlist-add-drawer');
        if (!drawer) return;

        const targetEl = document.getElementById('playlist-add-target-name');
        if (targetEl) {
            targetEl.textContent = `Adding to "${this.currentPlaylistName || 'playlist'}"`;
        }

        drawer.classList.remove('hidden');
        this.renderPlaylistAddResults();

        const isTouchDevice = window.matchMedia('(pointer: coarse)').matches || window.matchMedia('(hover: none)').matches;
        if (!isTouchDevice) {
            setTimeout(() => {
                document.getElementById('playlist-add-search-input')?.focus();
            }, 80);
        }

        safeCreateIcons({ nodes: [drawer] });
    },

    closePlaylistAddDrawer() {
        clearTimeout(this._addSearchDebounceTimer);
        if (this._addSearchAbortController) {
            this._addSearchAbortController.abort();
            this._addSearchAbortController = null;
        }
        document.getElementById('playlist-add-drawer')?.classList.add('hidden');
    },

    renderPlaylistAddEmpty(message = 'Type a song, movie, or artist name to search and add tracks.') {
        const resultsEl = document.getElementById('playlist-add-results');
        if (!resultsEl) return;
        resultsEl.innerHTML = `<div class="playlist-add-empty"><p>${escapeHtml(message)}</p></div>`;
    },

    async searchSongsForPlaylist(rawQuery) {
        const query = (rawQuery || '').trim();
        if (!query) {
            this._addSearchResults = [];
            this.renderPlaylistAddEmpty();
            return;
        }

        if (this._addSearchAbortController) {
            this._addSearchAbortController.abort();
            this._addSearchAbortController = null;
        }
        this._addSearchAbortController = new AbortController();
        const signal = this._addSearchAbortController.signal;

        const loadingEl = document.getElementById('playlist-add-loading');
        const resultsEl = document.getElementById('playlist-add-results');
        loadingEl?.classList.remove('hidden');
        if (resultsEl) resultsEl.innerHTML = '';

        try {
            const data = await API.get(`/api/search?q=${encodeURIComponent(query)}&limit=25`, { signal });
            loadingEl?.classList.add('hidden');
            const rawResults = Array.isArray(data?.results) ? data.results : [];
            const songsOnly = typeof classifyTrack === 'function'
                ? rawResults.filter(t => classifyTrack(t) !== 'playlist')
                : rawResults;
            this._addSearchResults = songsOnly.length > 0 ? songsOnly : rawResults;

            if (this._addSearchResults.length === 0) {
                this.renderPlaylistAddEmpty(`No songs found for "${query}"`);
                return;
            }
            this.renderPlaylistAddResults();
        } catch (err) {
            if (err?.name === 'AbortError') return;
            loadingEl?.classList.add('hidden');
            this.renderPlaylistAddEmpty('Search failed. Please try again.');
        }
    },

    renderPlaylistAddResults() {
        const resultsEl = document.getElementById('playlist-add-results');
        if (!resultsEl) return;

        if (!this._addSearchResults || this._addSearchResults.length === 0) {
            this.renderPlaylistAddEmpty();
            return;
        }

        const existingIds = new Set(
            (this.currentPlaylistTracks || []).map(t => String(t?.video_id || '').trim()).filter(Boolean)
        );

        resultsEl.innerHTML = this._addSearchResults.map((track, idx) => {
            const meta = typeof getTrackMetadata === 'function'
                ? getTrackMetadata(track)
                : { title: track.track_name || track.title || 'Song', movie: '', language: '', artist: track.artist || '' };
            const sub = meta.movie
                ? (meta.language ? `${meta.movie} • ${meta.language}` : meta.movie)
                : (meta.language ? `${meta.artist} • ${meta.language}` : meta.artist);
            const durText = typeof formatDuration === 'function' && track.duration ? formatDuration(track.duration) : '';
            const metaLine = [sub, durText].filter(Boolean).join(' • ');
            const vid = String(track.video_id || '').trim();
            const isAdded = Boolean(vid && existingIds.has(vid));
            const thumb = escapeHtml(track.thumbnail || track.album_art || '');

            return `
                <div class="playlist-add-row">
                    <div class="playlist-add-row-art">
                        ${thumb ? `<img src="${thumb}" alt="" referrerpolicy="no-referrer" onerror="this.style.display='none';">` : '<i data-lucide="music"></i>'}
                    </div>
                    <div class="playlist-add-row-info">
                        <div class="playlist-add-row-title" title="${escapeHtml(meta.title)}">${escapeHtml(meta.title)}</div>
                        ${metaLine ? `<div class="playlist-add-row-meta" title="${escapeHtml(metaLine)}">${escapeHtml(metaLine)}</div>` : ''}
                    </div>
                    <button
                        type="button"
                        class="playlist-add-row-btn${isAdded ? ' is-added' : ''}"
                        data-add-index="${idx}"
                        onclick="Library.addTrackFromDrawer(${idx}, this)"
                        ${isAdded ? 'disabled' : ''}
                    >
                        ${isAdded ? 'Added' : 'Add'}
                    </button>
                </div>
            `;
        }).join('');

        safeCreateIcons({ nodes: [resultsEl] });
    },

    async addTrackFromDrawer(index, btnEl = null) {
        const track = this._addSearchResults?.[index];
        const playlistId = this.currentPlaylistId;
        if (!track || !playlistId) return;

        const cleanTitle = track.track_name || track.title || '';
        const cleanArtist = /^unknown(\s+artist)?$/i.test(String(track.artist || '').trim()) ? '' : (track.artist || '');
        const cleanThumb = track.thumbnail || track.album_art || '';
        const cleanDuration = parseInt(track.duration, 10) || 0;

        if (btnEl) {
            btnEl.disabled = true;
            btnEl.textContent = 'Adding...';
        }

        try {
            await API.post(`/api/playlists/${encodeURIComponent(playlistId)}/tracks`, {
                video_id: track.video_id,
                title: cleanTitle,
                artist: cleanArtist,
                duration: cleanDuration,
                thumbnail: cleanThumb,
            });

            const addedTrack = {
                video_id: track.video_id,
                title: cleanTitle,
                artist: cleanArtist,
                duration: cleanDuration,
                thumbnail: cleanThumb,
            };
            this.currentPlaylistTracks = [...(this.currentPlaylistTracks || []), addedTrack];

            if (!this.currentPlaylistCover && cleanThumb) {
                this.currentPlaylistCover = cleanThumb;
                const coverEl = document.getElementById('playlist-detail-cover');
                if (coverEl) {
                    coverEl.innerHTML = `<img src="${escapeHtml(cleanThumb)}" alt="" referrerpolicy="no-referrer">`;
                }
            }

            this.renderPlaylistTracks();
            if (btnEl) {
                btnEl.classList.add('is-added');
                btnEl.textContent = 'Added';
                btnEl.disabled = true;
            }
            showToast(`Added "${cleanTitle}" to "${this.currentPlaylistName || 'playlist'}"`, 'success');
            this.loadPlaylistsNav(true);
        } catch (e) {
            if (btnEl) {
                btnEl.disabled = false;
                btnEl.textContent = 'Add';
            }
            showToast('Failed to add song to playlist', 'error');
        }
    },

    // ============================================
    // Merge Playlists Modal
    // ============================================

    async openMergePlaylistModal(mode = 'into_current') {
        if (!this._hasAuthSession()) {
            showToast('Sign in to merge playlists', 'info');
            if (typeof Auth !== 'undefined') Auth.showAuthModal();
            return;
        }
        if (!this.currentPlaylistId) return;

        this._mergeMode = mode === 'new' ? 'new' : 'into_current';
        this._mergeSelectedId = null;
        this._mergeNameEdited = false;
        this._isMergingPlaylists = false;

        const modal = document.getElementById('playlist-merge-modal');
        const titleEl = document.getElementById('playlist-merge-modal-title');
        const subtitleEl = document.getElementById('playlist-merge-subtitle');
        const nameGroup = document.getElementById('playlist-merge-name-group');
        const nameInput = document.getElementById('playlist-merge-name-input');
        const listEl = document.getElementById('playlist-merge-list');
        const confirmBtn = document.getElementById('btn-confirm-merge-modal');
        if (!modal || !listEl) return;

        if (titleEl) {
            titleEl.textContent = this._mergeMode === 'new'
                ? 'Merge with Another Playlist'
                : 'Merge Another Playlist Here';
        }
        if (subtitleEl) {
            subtitleEl.textContent = this._mergeMode === 'new'
                ? `Combine "${this.currentPlaylistName || 'this playlist'}" with another playlist into a new playlist.`
                : `Add songs from another playlist into "${this.currentPlaylistName || 'this playlist'}" (duplicates skipped).`;
        }
        nameGroup?.classList.toggle('hidden', this._mergeMode !== 'new');
        if (nameInput) {
            nameInput.value = '';
            nameInput.required = this._mergeMode === 'new';
        }
        if (confirmBtn) {
            confirmBtn.disabled = true;
            confirmBtn.textContent = this._mergeMode === 'new' ? 'Create Merged Playlist' : 'Merge Into Playlist';
        }

        listEl.innerHTML = `<div class="loading-state"><p>Loading playlists...</p></div>`;
        modal.classList.remove('hidden');

        await this.loadPlaylistsNav(true);
        const others = (this.playlists || []).filter(p => String(p.id) !== String(this.currentPlaylistId));

        if (others.length === 0) {
            listEl.innerHTML = `<div class="empty-state"><p>You need at least one other playlist to merge.</p></div>`;
            return;
        }

        listEl.innerHTML = others.map((p, idx) => `
            <button
                type="button"
                class="add-playlist-item merge-playlist-option"
                role="radio"
                aria-checked="false"
                data-playlist-id="${escapeHtml(p.id)}"
                onclick="Library.selectMergePlaylist(${idx}, this)"
            >
                <span class="merge-playlist-name">${escapeHtml(p.name)}</span>
                <span class="merge-playlist-count">${p.track_count} ${p.track_count === 1 ? 'song' : 'songs'}</span>
            </button>
        `).join('');
        this._mergeCandidates = others;
    },

    selectMergePlaylist(index, optionEl = null) {
        const picked = this._mergeCandidates?.[index];
        if (!picked) return;
        this._mergeSelectedId = picked.id;

        document.querySelectorAll('#playlist-merge-list .merge-playlist-option').forEach((el) => {
            const isMatch = optionEl ? el === optionEl : el.dataset.playlistId === String(picked.id);
            el.classList.toggle('selected', isMatch);
            el.setAttribute('aria-checked', isMatch ? 'true' : 'false');
        });

        if (this._mergeMode === 'new' && !this._mergeNameEdited) {
            const nameInput = document.getElementById('playlist-merge-name-input');
            if (nameInput) {
                nameInput.value = `${this.currentPlaylistName || 'Playlist'} + ${picked.name || 'Mix'}`.slice(0, 100);
            }
        }

        const confirmBtn = document.getElementById('btn-confirm-merge-modal');
        if (confirmBtn) confirmBtn.disabled = false;
    },

    closeMergePlaylistModal() {
        document.getElementById('playlist-merge-modal')?.classList.add('hidden');
        this._mergeSelectedId = null;
        this._isMergingPlaylists = false;
        const confirmBtn = document.getElementById('btn-confirm-merge-modal');
        if (confirmBtn) confirmBtn.disabled = true;
    },

    async submitMergePlaylist() {
        if (this._isMergingPlaylists || !this.currentPlaylistId || !this._mergeSelectedId) return;

        const confirmBtn = document.getElementById('btn-confirm-merge-modal');
        const nameInput = document.getElementById('playlist-merge-name-input');
        const customName = this._mergeMode === 'new' ? (nameInput?.value || '').trim() : undefined;

        if (this._mergeMode === 'new' && !customName) {
            showToast('Please enter a name for the merged playlist', 'warning');
            nameInput?.focus();
            return;
        }

        this._isMergingPlaylists = true;
        if (confirmBtn) {
            confirmBtn.disabled = true;
            confirmBtn.textContent = 'Merging...';
        }

        try {
            const payload = {
                source_playlist_id: this._mergeSelectedId,
                mode: this._mergeMode,
            };
            if (customName) payload.name = customName;

            const res = await API.post(`/api/playlists/${encodeURIComponent(this.currentPlaylistId)}/merge`, payload);
            this.closeMergePlaylistModal();
            await this.loadPlaylistsNav(true);

            if (this._mergeMode === 'new' && res?.playlist?.id) {
                const count = res.playlist.track_count ?? res.added_count ?? 0;
                showToast(`Created "${res.playlist.name}" with ${count} ${count === 1 ? 'song' : 'songs'}`, 'success');
                await this.viewPlaylist(res.playlist.id);
            } else {
                const added = Number(res?.added_count || 0);
                const skipped = Number(res?.skipped_count || 0);
                const msg = added > 0
                    ? (skipped > 0 ? `Added ${added} ${added === 1 ? 'song' : 'songs'} (${skipped} duplicates skipped)` : `Added ${added} ${added === 1 ? 'song' : 'songs'} to playlist`)
                    : 'All songs from that playlist are already here';
                showToast(msg, added > 0 ? 'success' : 'info');
                await this.viewPlaylist(this.currentPlaylistId, false);
            }
        } catch (err) {
            showToast(err?.message || 'Failed to merge playlists', 'error');
            if (confirmBtn) {
                confirmBtn.disabled = false;
                confirmBtn.textContent = this._mergeMode === 'new' ? 'Create Merged Playlist' : 'Merge Into Playlist';
            }
        } finally {
            this._isMergingPlaylists = false;
        }
    },

    async deleteCurrentPlaylist() {
        if (!this.currentPlaylistId) return;
        if (!confirm('Are you sure you want to delete this playlist?')) return;

        const deletedId = this.currentPlaylistId;
        try {
            await API.delete(`/api/playlists/${encodeURIComponent(deletedId)}`);
            this.playlists = (this.playlists || []).filter(p => String(p.id) !== String(deletedId));
            this._playlistsCacheTime = 0;
            this.currentPlaylistId = null;
            this.currentPlaylistTracks = [];
            this.isReorderMode = false;
            this.closePlaylistAddDrawer();
            showToast('Playlist deleted', 'info');
            await this.loadPlaylistsNav(true);
            navigateTo('playlists');
            this.renderPlaylistsGrid(document.getElementById('playlists-page-content'));
        } catch {
            showToast('Failed to delete playlist', 'error');
        }
    },

    async removeTrackFromPlaylist(playlistId, videoId) {
        try {
            await API.delete(`/api/playlists/${encodeURIComponent(playlistId)}/tracks/${encodeURIComponent(videoId)}`);
            showToast('Song removed', 'info');
            await Promise.all([
                this.loadPlaylistsNav(true),
                this.viewPlaylist(playlistId, false),
            ]);
            if (AppState.currentPage === 'playlists') {
                this.renderPlaylistsGrid(document.getElementById('playlists-page-content'));
            }
        } catch {
            showToast('Failed to remove song', 'error');
        }
    },

    // ============================================
    // Add Track to Playlist Modal
    // ============================================

    async openAddToPlaylistModal(videoId, trackData) {
        if (!this._hasAuthSession()) {
            showToast('Sign in to save tracks to playlists', 'info');
            if (typeof Auth !== 'undefined') Auth.showAuthModal();
            return;
        }
        this.selectedTrackForPlaylist = trackData || { video_id: videoId };

        const modal = document.getElementById('add-to-playlist-modal');
        const listContainer = document.getElementById('add-playlist-list');

        modal.classList.remove('hidden');
        listContainer.innerHTML = `<div class="loading-state"><p>Loading playlists...</p></div>`;

        await this.loadPlaylistsNav(true);

        if (this.playlists.length === 0) {
            listContainer.innerHTML = `
                <div class="empty-state">
                    <p>No playlists found.</p>
                    <button class="btn btn-primary" onclick="Library.closeAddToModalAndCreate()">Create New Playlist</button>
                </div>
            `;
            return;
        }

        listContainer.innerHTML = this.playlists.map(p => `
            <div class="add-playlist-item" onclick="Library.addSelectedTrackTo('${escapeHtml(p.id)}', '${escapeHtml(p.name)}')">
                <div style="font-weight: 600; font-size: 14px;">${escapeHtml(p.name)}</div>
                <div style="font-size: 12px; color: var(--text-tertiary);">${p.track_count} songs</div>
            </div>
        `).join('');
    },

    closeAddToModalAndCreate() {
        document.getElementById('add-to-playlist-modal')?.classList.add('hidden');
        this.openCreatePlaylistModal();
    },

    async addSelectedTrackTo(playlistId, playlistName) {
        if (!this.selectedTrackForPlaylist) return;

        const track = this.selectedTrackForPlaylist;
        try {
            await API.post(`/api/playlists/${playlistId}/tracks`, {
                video_id: track.video_id,
                title: track.track_name || track.title || '',
                artist: /^unknown(\s+artist)?$/i.test(String(track.artist || '').trim()) ? '' : (track.artist || ''),
                duration: track.duration || 0,
                thumbnail: track.thumbnail || track.album_art || '',
            });

            document.getElementById('add-to-playlist-modal')?.classList.add('hidden');
            showToast(`Added to "${playlistName}"`, 'success');
            await this.loadPlaylistsNav(true);
            if (AppState.currentPage === 'playlists') {
                this.renderPlaylistsGrid(document.getElementById('playlists-page-content'));
            } else if (AppState.currentPage === 'playlist-detail' && String(this.currentPlaylistId) === String(playlistId)) {
                await this.viewPlaylist(playlistId, false);
            }
        } catch {
            showToast('Failed to add to playlist', 'error');
        }
    },

    // ============================================
    // Liked Songs Helpers
    // ============================================

    playAllLiked() {
        if (this.likedTracks && this.likedTracks.length > 0) {
            Player.setQueue(this.likedTracks, 0);
            Player.play(this.likedTracks[0]);
        }
    },

    playLikedIndex(index) {
        if (this.likedTracks && this.likedTracks[index]) {
            Player.setQueue(this.likedTracks, index);
            Player.play(this.likedTracks[index]);
        }
    },

    async toggleLike(videoId, track = null) {
        if (!videoId) return false;

        let isNowLiked = false;
        const currentTrack = track || (typeof Player !== 'undefined' && Player.currentTrack?.video_id === videoId ? Player.currentTrack : { video_id: videoId });

        if (this._hasAuthSession()) {
            try {
                // Send API request to persist in DB only when authenticated
                const res = await API.post(`/api/auth/like/${encodeURIComponent(videoId)}`, { track: currentTrack });
                if (res && typeof res.is_liked === 'boolean') {
                    isNowLiked = res.is_liked;
                } else if (res && res.message) {
                    isNowLiked = res.message.toLowerCase().includes('liked') && !res.message.toLowerCase().includes('unliked');
                }
            } catch (err) {
                // Guest / Offline fallback toggle
                let localLiked = [];
                try {
                    localLiked = JSON.parse(localStorage.getItem('wave_liked_tracks') || '[]');
                } catch (e) {}

                const existingIdx = localLiked.findIndex(t => t.video_id === videoId);
                if (existingIdx >= 0) {
                    localLiked.splice(existingIdx, 1);
                    isNowLiked = false;
                } else {
                    localLiked.unshift(currentTrack);
                    isNowLiked = true;
                }
                localStorage.setItem('wave_liked_tracks', JSON.stringify(localLiked));
            }
        } else {
            let localLiked = [];
            try {
                localLiked = JSON.parse(localStorage.getItem('wave_liked_tracks') || '[]');
            } catch (e) {}

            const existingIdx = localLiked.findIndex(t => t.video_id === videoId);
            if (existingIdx >= 0) {
                localLiked.splice(existingIdx, 1);
                isNowLiked = false;
            } else {
                localLiked.unshift(currentTrack);
                isNowLiked = true;
            }
            localStorage.setItem('wave_liked_tracks', JSON.stringify(localLiked));
        }

        // Sync local storage cache & in-memory AppState.user.liked_tracks
        try {
            let localLiked = JSON.parse(localStorage.getItem('wave_liked_tracks') || '[]');
            const existingIdx = localLiked.findIndex(t => t.video_id === videoId);
            if (isNowLiked) {
                if (existingIdx < 0) localLiked.unshift(currentTrack);
            } else {
                if (existingIdx >= 0) localLiked.splice(existingIdx, 1);
            }
            localStorage.setItem('wave_liked_tracks', JSON.stringify(localLiked));
        } catch (e) {}

        if (typeof AppState !== 'undefined' && AppState.user) {
            const list = Array.isArray(AppState.user.liked_tracks) ? [...AppState.user.liked_tracks] : [];
            const idx = list.indexOf(videoId);
            if (isNowLiked && idx < 0) {
                list.unshift(videoId);
            } else if (!isNowLiked && idx >= 0) {
                list.splice(idx, 1);
            }
            AppState.user.liked_tracks = list;
        }

        // Update UI everywhere
        this.updateLikeUI(videoId, isNowLiked);

        showToast(isNowLiked ? 'Added to Liked Songs' : 'Removed from Liked Songs', 'success');

        // If currently on Liked tab in Library, refresh tab immediately
        if (AppState.currentPage === 'library' && this.currentTab === 'liked') {
            const container = document.getElementById('library-content');
            if (container) this.renderLikedTab(container);
        }

        return isNowLiked;
    },

    isLiked(videoId) {
        if (!videoId) return false;
        try {
            const localLiked = JSON.parse(localStorage.getItem('wave_liked_tracks') || '[]');
            if (localLiked.some(t => t.video_id === videoId)) return true;
        } catch (e) {}
        if (AppState.user?.liked_tracks?.includes(videoId)) return true;
        return false;
    },

    updateLikeUI(videoId, isLiked) {
        // 1. Player bar heart
        if (typeof Player !== 'undefined' && Player.currentTrack && Player.currentTrack.video_id === videoId) {
            const playerLikeBtn = Player.elements?.likeBtn || document.getElementById('btn-like');
            if (playerLikeBtn) {
                playerLikeBtn.classList.toggle('liked', isLiked);
                const icon = playerLikeBtn.querySelector('i');
                if (icon) {
                    if (isLiked) {
                        icon.setAttribute('fill', 'var(--color-error)');
                        icon.style.fill = 'var(--color-error)';
                        icon.style.color = 'var(--color-error)';
                    } else {
                        icon.removeAttribute('fill');
                        icon.style.fill = 'none';
                        icon.style.color = '';
                    }
                }
            }
        }

        // 2. Extract page like button
        const extractLikeBtn = document.getElementById('btn-extract-like');
        if (extractLikeBtn && typeof Extract !== 'undefined' && Extract.currentExtractedTrack?.video_id === videoId) {
            extractLikeBtn.classList.toggle('liked', isLiked);
            extractLikeBtn.innerHTML = isLiked
                ? `<i data-lucide="heart" style="fill: var(--color-error); color: var(--color-error);"></i> Liked`
                : `<i data-lucide="heart"></i> Like`;
            safeCreateIcons({ nodes: [extractLikeBtn] });
        }

        // 3. Any visible track row like buttons carrying data-video-id
        document.querySelectorAll('.btn-like[data-video-id]').forEach((btn) => {
            if (btn.getAttribute('data-video-id') !== videoId) return;
            btn.classList.toggle('liked', isLiked);
            const icon = btn.querySelector('i, svg');
            if (icon) {
                if (isLiked) {
                    icon.setAttribute('fill', 'var(--color-error)');
                    icon.style.fill = 'var(--color-error)';
                    icon.style.color = 'var(--color-error)';
                } else {
                    icon.removeAttribute('fill');
                    icon.style.fill = 'none';
                    icon.style.color = '';
                }
            }
        });
    },

    async unlikeTrack(videoId) {
        await this.toggleLike(videoId);
    },

    async clearHistory() {
        if (!confirm('Clear your entire listening history?')) return;
        try {
            if (this._hasAuthSession()) {
                await API.delete('/api/history');
            }
            const storageKey = typeof getRecentlyPlayedStorageKey === 'function'
                ? getRecentlyPlayedStorageKey()
                : 'wave_recently_played_guest';
            localStorage.removeItem(storageKey);
            localStorage.removeItem('wave_recently_played_guest');
            localStorage.removeItem('wave_recently_played');
            this.historyTracks = [];
            if (typeof resetRecentlyPlayedCache === 'function') {
                resetRecentlyPlayedCache();
            }
            if (typeof loadHomeRecentlyPlayed === 'function') {
                loadHomeRecentlyPlayed(true);
            }
            showToast('History cleared', 'info');
            this.renderTabContent();
        } catch {
            showToast('Failed to clear history', 'error');
        }
    }
};

window.Library = Library;

document.addEventListener('DOMContentLoaded', () => {
    Library.init();
});
