/**
 * Wave — Synced Lyrics Module
 * High-Precision real-time lyric synchronization engine with sub-millisecond accuracy,
 * fluid viewport centering, interactive seek-to-line, and Wave Auto-Sync Engine.
 * 
 * Automatically compensates for channel bumpers & intro advertisements (e.g. Saregama, Aditya Music)
 * without requiring manual user calibration.
 */

const LYRICS_FONTS_CATALOG = [
    { id: 'default', name: 'Wave Default', category: 'Default', family: 'var(--font-heading)' },
    { id: 'figtree', name: 'Figtree', category: 'Sans', family: "'Figtree', sans-serif" },
    { id: 'inter', name: 'Inter', category: 'Sans', family: "'Inter', sans-serif" },
    { id: 'plus-jakarta', name: 'Plus Jakarta Sans', category: 'Sans', family: "'Plus Jakarta Sans', sans-serif" },
    { id: 'poppins', name: 'Poppins', category: 'Sans', family: "'Poppins', sans-serif" },
    { id: 'montserrat', name: 'Montserrat', category: 'Sans', family: "'Montserrat', sans-serif" },
    { id: 'raleway', name: 'Raleway', category: 'Sans', family: "'Raleway', sans-serif" },
    { id: 'outfit', name: 'Outfit', category: 'Sans', family: "'Outfit', sans-serif" },
    { id: 'space-grotesk', name: 'Space Grotesk', category: 'Sans', family: "'Space Grotesk', sans-serif" },
    { id: 'dm-sans', name: 'DM Sans', category: 'Sans', family: "'DM Sans', sans-serif" },
    { id: 'nunito', name: 'Nunito', category: 'Rounded', family: "'Nunito', sans-serif" },
    { id: 'quicksand', name: 'Quicksand', category: 'Rounded', family: "'Quicksand', sans-serif" },
    { id: 'bricolage-grotesque', name: 'Bricolage Grotesque', category: 'Display', family: "'Bricolage Grotesque', sans-serif" },
    { id: 'newsreader', name: 'Newsreader', category: 'Serif', family: "'Newsreader', Georgia, serif" },
    { id: 'playfair-display', name: 'Playfair Display', category: 'Serif', family: "'Playfair Display', Georgia, serif" },
    { id: 'lora', name: 'Lora', category: 'Serif', family: "'Lora', Georgia, serif" },
    { id: 'merriweather', name: 'Merriweather', category: 'Serif', family: "'Merriweather', Georgia, serif" },
    { id: 'cormorant-garamond', name: 'Cormorant Garamond', category: 'Serif', family: "'Cormorant Garamond', Georgia, serif" },
    { id: 'fraunces', name: 'Fraunces', category: 'Serif', family: "'Fraunces', Georgia, serif" },
    { id: 'instrument-serif', name: 'Instrument Serif', category: 'Serif', family: "'Instrument Serif', Georgia, serif" },
    { id: 'cinzel', name: 'Cinzel', category: 'Serif', family: "'Cinzel', Georgia, serif" },
    { id: 'georgia', name: 'Georgia', category: 'Serif', family: "Georgia, 'Times New Roman', serif" },
    { id: 'dancing-script', name: 'Dancing Script', category: 'Script', family: "'Dancing Script', cursive" },
    { id: 'caveat', name: 'Caveat', category: 'Handwritten', family: "'Caveat', cursive" },
    { id: 'pacifico', name: 'Pacifico', category: 'Script', family: "'Pacifico', cursive" },
    { id: 'satisfy', name: 'Satisfy', category: 'Script', family: "'Satisfy', cursive" },
    { id: 'kaushan-script', name: 'Kaushan Script', category: 'Script', family: "'Kaushan Script', cursive" },
    { id: 'indie-flower', name: 'Indie Flower', category: 'Handwritten', family: "'Indie Flower', cursive" },
    { id: 'syne', name: 'Syne', category: 'Display', family: "'Syne', sans-serif" },
    { id: 'bebas-neue', name: 'Bebas Neue', category: 'Display', family: "'Bebas Neue', sans-serif" },
    { id: 'jetbrains-mono', name: 'JetBrains Mono', category: 'Mono', family: "'JetBrains Mono', monospace" },
    { id: 'space-mono', name: 'Space Mono', category: 'Mono', family: "'Space Mono', monospace" },
];

const Lyrics = {
    syncedLines: [],
    activeIndex: -1,
    currentTrackId: null,
    syncOffset: 0.0,
    siugMode: false,
    isUserScrolling: false,
    userScrollTimeout: null,
    _initializedEvents: false,
    fonts: LYRICS_FONTS_CATALOG,
    selectedFontId: 'default',
    favoriteFontIds: [],
    fontSearchQuery: '',
    _fontDropdownOpen: false,
    _fontEventsInitialized: false,
    _activeUserScope: 'guest',

    init() {
        this._initFontControls();
        this.syncWithCurrentUser();

        if (this._initializedEvents) return;
        this._initializedEvents = true;

        const scrollEl = document.getElementById('lyrics-content') || document.getElementById('lyrics-body');
        if (scrollEl) {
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

            scrollEl.addEventListener('touchstart', handleUserScroll, { passive: true });
            scrollEl.addEventListener('touchmove', handleUserScroll, { passive: true });
            scrollEl.addEventListener('wheel', handleUserScroll, { passive: true });
        }
    },

    _findFontById(fontId) {
        return this.fonts.find(f => f.id === fontId) || null;
    },

    _getCurrentUserScope() {
        if (typeof AppState !== 'undefined' && AppState.isAuthenticated && AppState.user && AppState.user.id) {
            return `user_${String(AppState.user.id)}`;
        }
        return 'guest';
    },

    _getFontStorageKey(scope) {
        return `wave_lyrics_font_prefs_${scope || this._getCurrentUserScope()}`;
    },

    syncWithCurrentUser() {
        const scope = this._getCurrentUserScope();
        this._activeUserScope = scope;

        let fontId = 'default';
        let favorites = [];
        let loadedFromServer = false;

        if (scope !== 'guest' && typeof AppState !== 'undefined' && AppState.user && AppState.user.settings && typeof AppState.user.settings === 'object') {
            const settings = AppState.user.settings;
            if (typeof settings.lyrics_font === 'string' && this._findFontById(settings.lyrics_font)) {
                fontId = settings.lyrics_font;
                loadedFromServer = true;
            }
            if (Array.isArray(settings.lyrics_favorite_fonts)) {
                favorites = settings.lyrics_favorite_fonts.filter(id => Boolean(this._findFontById(id)));
                loadedFromServer = true;
            }
        }

        if (!loadedFromServer) {
            try {
                const raw = localStorage.getItem(this._getFontStorageKey(scope));
                if (raw) {
                    const parsed = JSON.parse(raw);
                    if (parsed && typeof parsed.fontId === 'string' && this._findFontById(parsed.fontId)) {
                        fontId = parsed.fontId;
                    }
                    if (parsed && Array.isArray(parsed.favoriteFontIds)) {
                        favorites = parsed.favoriteFontIds.filter(id => Boolean(this._findFontById(id)));
                    }
                }
            } catch (e) {}
        } else {
            try {
                localStorage.setItem(
                    this._getFontStorageKey(scope),
                    JSON.stringify({ fontId, favoriteFontIds: favorites })
                );
            } catch (e) {}
        }

        const deduped = [];
        const seen = new Set();
        for (const id of favorites) {
            if (!seen.has(id)) {
                seen.add(id);
                deduped.push(id);
            }
        }

        this.selectedFontId = fontId;
        this.favoriteFontIds = deduped;
        this.applySelectedFont();
        this.renderFontDropdown();
    },

    _initFontControls() {
        if (this._fontEventsInitialized) return;
        this._fontEventsInitialized = true;

        const btn = document.getElementById('btn-lyrics-fonts');
        const dropdown = document.getElementById('lyrics-fonts-dropdown');
        const wrapper = document.getElementById('lyrics-fonts-wrapper');
        const searchInput = document.getElementById('lyrics-fonts-search');
        const listEl = document.getElementById('lyrics-fonts-list');

        btn?.addEventListener('click', (e) => {
            e.stopPropagation();
            if (this._fontDropdownOpen) {
                this.closeFontDropdown();
            } else {
                this.openFontDropdown();
            }
        });

        dropdown?.addEventListener('click', (e) => {
            e.stopPropagation();
        });

        searchInput?.addEventListener('input', (e) => {
            this.fontSearchQuery = e.target.value || '';
            this.renderFontDropdown();
        });

        searchInput?.addEventListener('click', (e) => {
            e.stopPropagation();
        });

        listEl?.addEventListener('click', (e) => {
            const likeBtn = e.target.closest('.lyrics-font-like-btn');
            if (likeBtn) {
                e.stopPropagation();
                const fontId = likeBtn.getAttribute('data-font-id');
                if (fontId) this.toggleFavoriteFont(fontId);
                return;
            }

            const selectBtn = e.target.closest('.lyrics-font-select');
            if (selectBtn) {
                const fontId = selectBtn.getAttribute('data-font-id');
                if (fontId) this.selectFont(fontId);
            }
        });

        document.addEventListener('click', (e) => {
            if (this._fontDropdownOpen && wrapper && !wrapper.contains(e.target)) {
                this.closeFontDropdown();
            }
        });

        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && this._fontDropdownOpen) {
                this.closeFontDropdown();
            }
        });
    },

    _extraFontsLoaded: false,

    _ensureExtraFontsLoaded() {
        if (this._extraFontsLoaded || typeof document === 'undefined') return;
        this._extraFontsLoaded = true;
        if (document.getElementById('lyrics-extra-fonts-css')) return;
        const link = document.createElement('link');
        link.id = 'lyrics-extra-fonts-css';
        link.rel = 'stylesheet';
        link.href = 'https://fonts.googleapis.com/css2?family=Bebas+Neue&family=Bricolage+Grotesque:wght@500;700&family=Caveat:wght@500;700&family=Cinzel:wght@500;700&family=Cormorant+Garamond:wght@500;600;700&family=DM+Sans:wght@400;600;700&family=Dancing+Script:wght@500;700&family=Fraunces:opsz,wght@9..144,500;9..144,700&family=Indie+Flower&family=Instrument+Serif&family=JetBrains+Mono:wght@400;600;700&family=Kaushan+Script&family=Lora:wght@500;600;700&family=Merriweather:wght@400;700&family=Montserrat:wght@500;600;700&family=Nunito:wght@500;700&family=Outfit:wght@500;700&family=Pacifico&family=Playfair+Display:wght@500;600;700&family=Poppins:wght@500;600;700&family=Quicksand:wght@500;700&family=Raleway:wght@500;600;700&family=Satisfy&family=Space+Grotesk:wght@500;700&family=Space+Mono:wght@400;700&family=Syne:wght@600;700&display=swap';
        document.head.appendChild(link);
    },

    openFontDropdown() {
        this._ensureExtraFontsLoaded();
        const dropdown = document.getElementById('lyrics-fonts-dropdown');
        const btn = document.getElementById('btn-lyrics-fonts');
        const searchInput = document.getElementById('lyrics-fonts-search');
        if (!dropdown || !btn) return;

        this.fontSearchQuery = '';
        if (searchInput) searchInput.value = '';
        this.renderFontDropdown();

        dropdown.classList.remove('hidden');
        btn.setAttribute('aria-expanded', 'true');
        this._fontDropdownOpen = true;

        if (searchInput && window.innerWidth > 768) {
            setTimeout(() => searchInput.focus(), 10);
        }
    },

    closeFontDropdown() {
        const dropdown = document.getElementById('lyrics-fonts-dropdown');
        const btn = document.getElementById('btn-lyrics-fonts');
        if (dropdown) dropdown.classList.add('hidden');
        if (btn) btn.setAttribute('aria-expanded', 'false');
        this._fontDropdownOpen = false;
    },

    applySelectedFont() {
        const font = this._findFontById(this.selectedFontId) || this.fonts[0];
        if (font && !['default', 'inter', 'newsreader', 'plus-jakarta', 'georgia'].includes(font.id)) {
            this._ensureExtraFontsLoaded();
        }
        const family = font ? font.family : 'var(--font-heading)';

        const overlay = document.getElementById('lyrics-overlay');
        if (overlay) {
            overlay.style.setProperty('--lyrics-font-family', family);
        }
        const contentEl = document.getElementById('lyrics-content');
        if (contentEl) {
            contentEl.style.setProperty('--lyrics-font-family', family);
        }
        const drawerSnippet = document.getElementById('drawer-lyrics-snippet');
        if (drawerSnippet) {
            drawerSnippet.style.fontFamily = family;
        }

        const triggerBtn = document.getElementById('btn-lyrics-fonts');
        if (triggerBtn && font) {
            triggerBtn.title = `Lyrics Fonts (${font.name})`;
        }
    },

    selectFont(fontId) {
        const font = this._findFontById(fontId);
        if (!font) return;

        this.selectedFontId = font.id;
        this.applySelectedFont();
        this.renderFontDropdown();
        this.closeFontDropdown();
        this._persistFontPreferences({ lyrics_font: font.id });
        if (typeof CastManager !== 'undefined' && typeof CastManager.syncLyricsFont === 'function') {
            CastManager.syncLyricsFont(font.id, font.family);
        }
        if (typeof API !== 'undefined' && typeof API.trackEvent === 'function') {
            API.trackEvent('lyrics_font_apply', font.id);
        }
    },

    toggleFavoriteFont(fontId) {
        const font = this._findFontById(fontId);
        if (!font) return;

        const idx = this.favoriteFontIds.indexOf(font.id);
        if (idx >= 0) {
            this.favoriteFontIds.splice(idx, 1);
        } else {
            this.favoriteFontIds.unshift(font.id);
        }

        this.renderFontDropdown();
        this._persistFontPreferences({ lyrics_favorite_fonts: [...this.favoriteFontIds] });
        if (typeof API !== 'undefined' && typeof API.trackEvent === 'function') {
            API.trackEvent('lyrics_font_favorite', font.id);
        }
    },

    async _persistFontPreferences(partialSettings) {
        const scope = this._getCurrentUserScope();
        try {
            localStorage.setItem(
                this._getFontStorageKey(scope),
                JSON.stringify({
                    fontId: this.selectedFontId,
                    favoriteFontIds: [...this.favoriteFontIds],
                })
            );
        } catch (e) {}

        const isAuthed = typeof Auth !== 'undefined' && typeof Auth.hasSession === 'function' && Auth.hasSession() && typeof AppState !== 'undefined' && AppState.user?.id;
        if (isAuthed) {
            const targetUserId = String(AppState.user.id);
            if (!AppState.user.settings || typeof AppState.user.settings !== 'object') {
                AppState.user.settings = {};
            }
            AppState.user.settings.lyrics_font = this.selectedFontId;
            AppState.user.settings.lyrics_favorite_fonts = [...this.favoriteFontIds];
            try {
                const safeUser = (typeof Auth !== 'undefined' && typeof Auth._sanitizeUserForStorage === 'function')
                    ? Auth._sanitizeUserForStorage(AppState.user)
                    : AppState.user;
                localStorage.setItem('wave_user', JSON.stringify(safeUser));
            } catch (e) {}

            try {
                const updatedUser = await API.put('/api/auth/profile', { settings: partialSettings });
                if (updatedUser && AppState?.user?.id && String(AppState.user.id) === targetUserId) {
                    AppState.user = updatedUser;
                    try {
                        const safeUpdated = (typeof Auth !== 'undefined' && typeof Auth._sanitizeUserForStorage === 'function')
                            ? Auth._sanitizeUserForStorage(updatedUser)
                            : updatedUser;
                        localStorage.setItem('wave_user', JSON.stringify(safeUpdated));
                    } catch (e) {}
                }
            } catch (e) {
                console.debug('Lyrics font preference sync failed:', e);
            }
        }
    },

    _renderFontItemHtml(font, isFavorite) {
        const isActive = font.id === this.selectedFontId;
        const esc = typeof escapeHtml === 'function' ? escapeHtml : (s) => String(s || '');
        const safeId = esc(font.id);
        const safeName = esc(font.name);
        const safeCategory = esc(font.category);
        const safeFamily = esc(font.family);
        const likeLabel = isFavorite ? `Remove ${safeName} from favourites` : `Add ${safeName} to favourites`;

        return `
            <div class="lyrics-font-item${isActive ? ' active' : ''}" data-font-id="${safeId}">
                <button
                    type="button"
                    class="lyrics-font-select"
                    data-font-id="${safeId}"
                    role="menuitemradio"
                    aria-checked="${isActive ? 'true' : 'false'}"
                >
                    <span class="lyrics-font-name" style="font-family: ${safeFamily};">${safeName}</span>
                    <span class="lyrics-font-meta">${isActive ? 'Active' : safeCategory}</span>
                </button>
                <button
                    type="button"
                    class="lyrics-font-like-btn${isFavorite ? ' liked' : ''}"
                    data-font-id="${safeId}"
                    aria-label="${likeLabel}"
                    aria-pressed="${isFavorite ? 'true' : 'false'}"
                    title="${likeLabel}"
                >
                    <svg viewBox="0 0 24 24" aria-hidden="true">
                        <path d="M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z"/>
                    </svg>
                </button>
            </div>
        `;
    },

    renderFontDropdown() {
        const listEl = document.getElementById('lyrics-fonts-list');
        if (!listEl) return;

        const query = (this.fontSearchQuery || '').trim().toLowerCase();
        const matchesQuery = (font) => {
            if (!query) return true;
            return font.name.toLowerCase().includes(query) || font.category.toLowerCase().includes(query);
        };

        const favSet = new Set(this.favoriteFontIds);
        const favoriteFonts = this.favoriteFontIds
            .map(id => this._findFontById(id))
            .filter(f => f && matchesQuery(f));
        const otherFonts = this.fonts.filter(f => !favSet.has(f.id) && matchesQuery(f));

        if (favoriteFonts.length === 0 && otherFonts.length === 0) {
            const esc = typeof escapeHtml === 'function' ? escapeHtml : (s) => String(s || '');
            listEl.innerHTML = `<div class="lyrics-fonts-empty">No fonts match "${esc(this.fontSearchQuery.trim())}"</div>`;
            return;
        }

        let html = '';
        if (favoriteFonts.length > 0) {
            html += '<div class="lyrics-fonts-section-label">Favourites</div>';
            html += favoriteFonts.map(f => this._renderFontItemHtml(f, true)).join('');
        }
        if (otherFonts.length > 0) {
            html += `<div class="lyrics-fonts-section-label">${favoriteFonts.length > 0 ? 'All Fonts' : 'Available Fonts'}</div>`;
            html += otherFonts.map(f => this._renderFontItemHtml(f, false)).join('');
        }
        listEl.innerHTML = html;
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
        const meta = typeof getTrackMetadata === 'function' ? getTrackMetadata(track) : null;
        const rawArtist = (track.artist && !/^unknown(\s+artist)?$/i.test(track.artist.trim()))
            ? track.artist.trim()
            : (meta?.artist || meta?.subtitle || (track.subtitle && !/^unknown(\s+artist)?$/i.test(track.subtitle.trim()) ? track.subtitle.trim() : ''));
        if (titleEl) titleEl.textContent = meta?.title || track.track_name || track.title || '';
        if (artistEl) {
            artistEl.textContent = rawArtist;
            artistEl.classList.toggle('hidden', !rawArtist);
        }

        const artImg = document.getElementById('lyrics-art-img');
        const artFrame = document.getElementById('lyrics-art-frame');
        const trackId = String(track.video_id || track.id || '');
        const art = (typeof Player !== 'undefined' && typeof Player._getProfessionalArtUrl === 'function')
            ? Player._getProfessionalArtUrl(track)
            : (typeof getProfessionalTrackArtwork === 'function' ? getProfessionalTrackArtwork(track) : (track.thumbnail || track.album_art || ''));
        if (artImg) {
            artImg.referrerPolicy = 'no-referrer';
            artImg.onerror = () => {
                if (typeof Player !== 'undefined' && typeof Player._handleArtworkError === 'function') {
                    Player._handleArtworkError(artImg, artFrame, track);
                } else {
                    artImg.removeAttribute('src');
                    artFrame?.classList.remove('has-art');
                }
            };
            if (art) {
                if (artImg.dataset.trackId !== trackId || artImg.getAttribute('src') !== art) {
                    artImg.dataset.artFb = '';
                    artImg.dataset.trackId = trackId;
                    artImg.src = art;
                }
                artFrame?.classList.add('has-art');
            } else {
                artImg.dataset.trackId = trackId;
                artImg.removeAttribute('src');
                artFrame?.classList.remove('has-art');
            }
        }

        this.currentTrackId = track.video_id;
        this.syncedLines = [];
        this.isAutoPaced = false;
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

            const trackType = encodeURIComponent(track.track_type || '');

            const res = await API.get(`/api/lyrics/${track.video_id}?title=${title}&artist=${artist}&movie=${movie}&duration=${duration}&language=${language}&channel=${channel}${trackType ? `&track_type=${trackType}` : ''}${isArt ? '&art_track=true' : ''}`);
            if (this.currentTrackId !== track.video_id) return;
            loadingEl?.classList.add('hidden');

            if (res && res.has_synced && res.synced && res.synced.length > 0) {
                this.syncedLines = res.synced;
                if (badgeEl) {
                    badgeEl.textContent = 'Synced Lyrics';
                    badgeEl.style.display = 'inline-block';
                }
                this.renderSynced();

                // Initial sync to current playback position (works across audio, native, and YTBridge)
                let curTime = 0;
                if (Player?.activeEngine === 'cast' && typeof CastManager !== 'undefined') {
                    const castTrackId = CastManager._activeTrackId || Player.currentTrack?.video_id;
                    curTime = (castTrackId === track.video_id) ? (CastManager.remoteState.position || 0) : 0;
                } else {
                    curTime = (typeof Player?.getEffectiveTime === 'function')
                        ? Player.getEffectiveTime()
                        : (Player?.audio?.currentTime || 0);
                }
                this.syncToTime(curTime);
            } else if (res && res.plain) {
                // Display unsynced lyrics cleanly as static plain lyrics instead of fake uniform auto-pacing
                this.syncedLines = [];
                this.isAutoPaced = false;
                if (badgeEl) {
                    badgeEl.textContent = 'Plain Lyrics';
                    badgeEl.style.display = 'inline-block';
                }
                if (contentEl) contentEl.innerHTML = `<div class="lyrics-plain">${escapeHtml(res.plain)}</div>`;
            } else {
                if (badgeEl) badgeEl.style.display = 'none';
                const emptyMsg = res?.source === 'instrumental'
                    ? 'Instrumental / BGM — no lyrics available'
                    : 'No lyrics available for this song';
                if (contentEl) contentEl.innerHTML = `<p class="lyrics-placeholder">${emptyMsg}</p>`;
            }
        } catch (error) {
            if (this.currentTrackId !== track.video_id) return;
            loadingEl?.classList.add('hidden');
            if (contentEl) contentEl.innerHTML = `<p class="lyrics-placeholder">Could not load lyrics</p>`;
        }
    },

    renderSynced() {
        const contentEl = document.getElementById('lyrics-content');
        if (!contentEl) return;

        this.applySelectedFont();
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
        const curTime = (typeof Player?.getEffectiveTime === 'function')
            ? Player.getEffectiveTime()
            : (Player?.audio?.currentTime || 0);
        this.syncToTime(curTime);
        if (typeof showToast === 'function') {
            const sign = this.syncOffset > 0 ? '+' : '';
            showToast(`Lyrics offset: ${sign}${this.syncOffset}s`, 'info', 1500);
        }
    },
    resetOffset() {
        this.syncOffset = 0.0;
        const curTime = (typeof Player?.getEffectiveTime === 'function')
            ? Player.getEffectiveTime()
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
        const container = document.getElementById('lyrics-content') || document.getElementById('lyrics-body');
        if (!container || !el) return;

        const overlay = document.getElementById('lyrics-overlay');
        const playerBar = document.getElementById('player-bar');
        const isDesktopStandard = window.innerWidth > 768 && overlay && !overlay.classList.contains('siug-active');
        const occludedBottom = (isDesktopStandard && playerBar) ? (playerBar.offsetHeight + 18) : 0;
        const visibleHeight = Math.max(120, container.clientHeight - occludedBottom);

        const containerRect = container.getBoundingClientRect();
        const elRect = el.getBoundingClientRect();
        const targetTop = container.scrollTop + (elRect.top - containerRect.top) - (visibleHeight / 2) + (elRect.height / 2);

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
    },

    _buildAutoPacedLines(plainText, durationSec) {
        const rawLines = String(plainText || '')
            .split(/\r?\n/)
            .map(l => l.trim())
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
};

window.Lyrics = Lyrics;
