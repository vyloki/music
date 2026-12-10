/**
 * Wave — Watercolor Mood, Listener & Song Taste Scene Engine
 * Dynamically selects hand-painted watercolor scenes and color palettes
 * based on active listening situation (Pair Mode, playback mood),
 * listener name, song taste profile, and time of day.
 */

const HeroScenes = (function () {
    const STORAGE_KEY = 'wave_hero_scene_override';

    const SCENES = {
        'male-solo': {
            id: 'male-solo',
            label: 'Morning Solo',
            situation: 'Fresh Acoustic & Morning Focus',
            objectPosition: '74% 24%',
            accent: '#0ea5e9',
            accentSoft: 'rgba(14, 165, 233, 0.22)',
            glow: 'rgba(16, 185, 129, 0.20)',
            lightWash: 'linear-gradient(125deg, #bae6fd 0%, #d1fae5 55%, #fef3c7 100%)',
            darkWash: 'linear-gradient(125deg, #0c233a 0%, #0f2f2c 55%, #1e1b3a 100%)',
        },
        'female-friends': {
            id: 'female-friends',
            label: 'Friends Vibe',
            situation: 'Feel-Good Pop & Shared Laughs',
            objectPosition: '56% 20%',
            accent: '#f59e0b',
            accentSoft: 'rgba(245, 158, 11, 0.22)',
            glow: 'rgba(251, 113, 133, 0.22)',
            lightWash: 'linear-gradient(125deg, #bae6fd 0%, #fef08a 52%, #fecdd3 100%)',
            darkWash: 'linear-gradient(125deg, #16263d 0%, #3b2612 52%, #3d1527 100%)',
        },
        'couple-sharing': {
            id: 'couple-sharing',
            label: 'Duet & Love',
            situation: 'Sharing Earphones & Romantic Melodies',
            objectPosition: '66% 24%',
            accent: '#ec4899',
            accentSoft: 'rgba(236, 72, 153, 0.24)',
            glow: 'rgba(168, 85, 247, 0.22)',
            lightWash: 'linear-gradient(125deg, #fbcfe8 0%, #fed7aa 52%, #ddd6fe 100%)',
            darkWash: 'linear-gradient(125deg, #3b1230 0%, #3a1f16 52%, #241440 100%)',
        },
        'night-soul': {
            id: 'night-soul',
            label: 'Late Night',
            situation: 'Rainy Window & Soulful Lo-Fi',
            objectPosition: '76% 24%',
            accent: '#818cf8',
            accentSoft: 'rgba(129, 140, 248, 0.26)',
            glow: 'rgba(168, 85, 247, 0.24)',
            lightWash: 'linear-gradient(125deg, #cbd5e1 0%, #c4b5fd 52%, #fde68a 100%)',
            darkWash: 'linear-gradient(125deg, #0b162b 0%, #24133a 55%, #122434 100%)',
        },
        'energetic-groove': {
            id: 'energetic-groove',
            label: 'High Energy',
            situation: 'Dance Beats & Mass Chartbusters',
            objectPosition: '68% 22%',
            accent: '#ff2e93',
            accentSoft: 'rgba(255, 46, 147, 0.24)',
            glow: 'rgba(59, 130, 246, 0.22)',
            lightWash: 'linear-gradient(125deg, #fbcfe8 0%, #bfdbfe 52%, #fde68a 100%)',
            darkWash: 'linear-gradient(125deg, #3f0e2c 0%, #10254a 52%, #33200f 100%)',
        },
        'walk-melody': {
            id: 'walk-melody',
            label: 'Melody Walk',
            situation: 'Breezy Stroll & Timeless Melodies',
            objectPosition: '74% 20%',
            accent: '#14b8a6',
            accentSoft: 'rgba(20, 184, 166, 0.22)',
            glow: 'rgba(249, 115, 22, 0.18)',
            lightWash: 'linear-gradient(125deg, #99f6e4 0%, #fed7aa 55%, #bae6fd 100%)',
            darkWash: 'linear-gradient(125deg, #0d2c2b 0%, #382114 55%, #13253a 100%)',
        },
    };

    const SCENE_ORDER = [
        'male-solo',
        'female-friends',
        'couple-sharing',
        'energetic-groove',
        'walk-melody',
        'night-soul',
    ];

    function hashName(name) {
        const clean = String(name || '').trim().toLowerCase();
        if (!clean) return 0;
        let hash = 0;
        for (let i = 0; i < clean.length; i++) {
            hash = ((hash << 5) - hash + clean.charCodeAt(i)) | 0;
        }
        return Math.abs(hash);
    }

    function getCachedUser() {
        if (typeof AppState !== 'undefined' && AppState.user) {
            return AppState.user;
        }
        try {
            if (typeof localStorage !== 'undefined' && localStorage.getItem('wave_access_token')) {
                const rawUser = localStorage.getItem('wave_user');
                if (rawUser) {
                    const parsed = JSON.parse(rawUser);
                    if (parsed && typeof parsed === 'object') return parsed;
                }
            }
        } catch (e) {}
        return null;
    }

    function getCachedRecentlyPlayed() {
        if (typeof AppState !== 'undefined' && Array.isArray(AppState.recentlyPlayed) && AppState.recentlyPlayed.length > 0) {
            return AppState.recentlyPlayed;
        }
        try {
            if (typeof localStorage !== 'undefined') {
                const user = getCachedUser();
                const scope = (user && user.id) ? String(user.id) : 'guest';
                const key = scope === 'guest' ? 'wave_recently_played_guest' : `wave_recently_played_${scope}`;
                const raw = localStorage.getItem(key);
                if (raw) {
                    const parsed = JSON.parse(raw);
                    if (Array.isArray(parsed)) return parsed;
                }
            }
        } catch (e) {}
        return [];
    }

    function getTimeContextFallback() {
        const hour = new Date().getHours();
        if (hour >= 5 && hour < 12) return { slot: 'morning', greeting: 'Good Morning', title: 'Morning Melodies' };
        if (hour >= 12 && hour < 17) return { slot: 'afternoon', greeting: 'Good Afternoon', title: 'Afternoon Energy' };
        if (hour >= 17 && hour < 22) return { slot: 'evening', greeting: 'Good Evening', title: 'Evening Vibes' };
        return { slot: 'night', greeting: 'Late Night', title: 'Late Night Soul' };
    }

    function getListenerName() {
        const user = getCachedUser();
        if (user) {
            const raw = user.display_name || user.username || '';
            const trimmed = String(raw).trim();
            if (trimmed) return trimmed;
        }
        return '';
    }

    function getOverride() {
        try {
            const val = localStorage.getItem(STORAGE_KEY);
            if (val && (val === 'auto' || SCENES[val])) return val;
        } catch (e) {}
        return 'auto';
    }

    function setOverride(sceneKey) {
        const next = (sceneKey && (sceneKey === 'auto' || SCENES[sceneKey])) ? sceneKey : 'auto';
        try {
            if (next === 'auto') {
                localStorage.removeItem(STORAGE_KEY);
            } else {
                localStorage.setItem(STORAGE_KEY, next);
            }
        } catch (e) {}
        applySceneToUI(undefined, { allowSceneSwap: true });
        return next;
    }

    function classifyTrackTaste(track) {
        if (!track || typeof track !== 'object') return null;
        const haystack = [
            track.title,
            track.track_name,
            track.artist,
            track.subtitle,
            track.movie,
            track.language,
            track.genre,
        ].filter(Boolean).join(' ').toLowerCase();

        if (!haystack) return null;

        if (/\b(lofi|lo-fi|slowed|reverb|chill|sleep|ambient|midnight|rain|acoustic|unplugged|ghazal|instrumental|study)\b/.test(haystack)) {
            return { sceneId: 'night-soul', tasteLabel: 'Chill & Lo-Fi' };
        }
        if (/\b(love|romantic|duet|prema|kadhal|ishq|pyaar|pyar|dil|heart|arijit|shreya|sid sriram|armaan|monica|melody|soulful)\b/.test(haystack)) {
            return { sceneId: 'couple-sharing', tasteLabel: 'Romantic & Duets' };
        }
        if (/\b(party|dance|mass|beat|dj|remix|gym|workout|club|rap|hip\s?hop|hiphop|edm|bass|anirudh|thaman|dsp|devi sri|badshah|punjabi|energetic)\b/.test(haystack)) {
            return { sceneId: 'energetic-groove', tasteLabel: 'High-Energy Beats' };
        }
        if (/\b(friends|friendship|college|pop|happy|feel\s?good|vibe|upbeat|trending|hit|chartbuster)\b/.test(haystack)) {
            return { sceneId: 'female-friends', tasteLabel: 'Feel-Good Hits' };
        }
        if (/\b(travel|drive|walk|road|breeze|indie|rahman|ilaiyaraaja|tamil|malayalam|coke studio|classic)\b/.test(haystack)) {
            return { sceneId: 'walk-melody', tasteLabel: 'Melodic & Indie' };
        }
        if (/\b(morning|fresh|sunrise|devotional|bhakti|peace|calm)\b/.test(haystack)) {
            return { sceneId: 'male-solo', tasteLabel: 'Fresh Morning' };
        }
        return null;
    }

    function inferTasteSummary() {
        const currentTrack = typeof Player !== 'undefined' ? Player.currentTrack : null;
        if (currentTrack) {
            const matched = classifyTrackTaste(currentTrack);
            if (matched) {
                return {
                    ...matched,
                    source: 'now-playing',
                    language: currentTrack.language || '',
                };
            }
        }

        const history = getCachedRecentlyPlayed();

        const scoreMap = {};
        const langMap = {};
        const sampleLimit = Math.min(history.length, 12);

        for (let i = 0; i < sampleLimit; i++) {
            const item = history[i];
            const weight = Math.max(1, sampleLimit - i);
            const classified = classifyTrackTaste(item);
            if (classified) {
                scoreMap[classified.sceneId] = (scoreMap[classified.sceneId] || 0) + weight;
            }
            const sub = String(item?.language || item?.subtitle || '');
            const langMatch = sub.match(/\b(Telugu|Tamil|Hindi|English|Malayalam|Kannada|Punjabi|Lo-?Fi)\b/i);
            if (langMatch) {
                const lang = langMatch[1].replace(/lo-?fi/i, 'Lo-Fi');
                langMap[lang] = (langMap[lang] || 0) + weight;
            }
        }

        let topLang = '';
        let topLangScore = 0;
        for (const [lang, score] of Object.entries(langMap)) {
            if (score > topLangScore) {
                topLang = lang;
                topLangScore = score;
            }
        }

        let topSceneId = '';
        let topSceneScore = 0;
        for (const [sid, score] of Object.entries(scoreMap)) {
            if (score > topSceneScore) {
                topSceneId = sid;
                topSceneScore = score;
            }
        }

        if (topSceneId) {
            const labelMap = {
                'night-soul': 'Chill & Lo-Fi',
                'couple-sharing': 'Romantic Melodies',
                'energetic-groove': 'Dance & Mass Beats',
                'female-friends': 'Upbeat & Friends Mix',
                'walk-melody': 'Breezy Melodies',
                'male-solo': 'Fresh Acoustic',
            };
            return {
                sceneId: topSceneId,
                tasteLabel: topLang ? `${topLang} • ${labelMap[topSceneId]}` : labelMap[topSceneId],
                language: topLang,
                source: 'taste-history',
            };
        }

        if (topLang) {
            const langSceneMap = {
                Telugu: 'energetic-groove',
                Hindi: 'couple-sharing',
                Tamil: 'walk-melody',
                English: 'female-friends',
                'Lo-Fi': 'night-soul',
            };
            return {
                sceneId: langSceneMap[topLang] || '',
                tasteLabel: `${topLang} Favorites`,
                language: topLang,
                source: 'language-history',
            };
        }

        const cachedUser = getCachedUser();
        const prefLangs = cachedUser?.settings?.language_preference;
        if (Array.isArray(prefLangs) && prefLangs.length > 0) {
            return {
                sceneId: '',
                tasteLabel: `${prefLangs[0]} Vibes`,
                language: prefLangs[0],
                source: 'user-settings',
            };
        }

        return {
            sceneId: '',
            tasteLabel: 'Personalized Mix',
            language: '',
            source: 'time-slot',
        };
    }

    function resolveContext(timeCtxInput) {
        const timeCtx = timeCtxInput || (typeof getBrowserTimeContext === 'function'
            ? getBrowserTimeContext()
            : getTimeContextFallback());

        const listenerName = getListenerName();
        const override = getOverride();
        const taste = inferTasteSummary();
        const isPairActive = typeof PairManager !== 'undefined' && Boolean(PairManager.activeSession);
        const nameSeed = hashName(listenerName);

        let selectedId = '';
        let modeReason = '';

        if (override !== 'auto' && SCENES[override]) {
            selectedId = override;
            modeReason = SCENES[override].situation;
        } else if (isPairActive) {
            selectedId = 'couple-sharing';
            const partnerName = PairManager.activeSession?.partner?.display_name
                || PairManager.activeSession?.partner?.username
                || 'your pair';
            modeReason = `Pair Mode with ${partnerName}`;
        } else if (taste.source === 'now-playing' && taste.sceneId) {
            selectedId = taste.sceneId;
            modeReason = `Matched to ${taste.tasteLabel}`;
        } else if (taste.sceneId && (taste.source === 'taste-history' || taste.source === 'language-history')) {
            // Blend time-of-day with strong song taste so night still respects late-night mood when appropriate
            if (timeCtx.slot === 'night' && taste.sceneId !== 'energetic-groove') {
                selectedId = nameSeed % 2 === 0 ? 'night-soul' : taste.sceneId;
            } else {
                selectedId = taste.sceneId;
            }
            modeReason = `Tuned to ${taste.tasteLabel}`;
        } else {
            // Time-of-day + deterministic listener-name variation
            const slotPool = {
                morning: ['male-solo', 'walk-melody'],
                afternoon: ['female-friends', 'energetic-groove'],
                evening: ['couple-sharing', 'walk-melody', 'female-friends'],
                night: ['night-soul', 'couple-sharing'],
            };
            const pool = slotPool[timeCtx.slot] || ['female-friends', 'male-solo'];
            selectedId = pool[nameSeed % pool.length];
            modeReason = SCENES[selectedId].situation;
        }

        const scene = SCENES[selectedId] || SCENES['female-friends'];
        const eyebrow = listenerName
            ? `For ${listenerName} • ${taste.tasteLabel}`
            : `${scene.label} • ${taste.tasteLabel}`;

        return {
            scene,
            override,
            listenerName,
            taste,
            isPairActive,
            eyebrow,
            modeReason,
            slot: timeCtx.slot || 'evening',
        };
    }

    function buildAssetPaths(sceneId) {
        const base = `/static/assets/hero/scenes/${sceneId}`;
        return {
            src: `${base}-1080.webp`,
            srcset: `${base}-640.webp 640w, ${base}-1080.webp 1080w, ${base}-1920.webp 1920w`,
        };
    }

    function markSceneImgReady(sceneImg) {
        if (!sceneImg || !sceneImg.classList) return;
        if (sceneImg.complete && sceneImg.naturalWidth > 0) {
            sceneImg.classList.add('is-ready');
            return;
        }
        if (typeof sceneImg.addEventListener === 'function' && sceneImg.dataset && sceneImg.dataset.loadBound !== '1') {
            sceneImg.dataset.loadBound = '1';
            sceneImg.addEventListener('load', () => {
                sceneImg.classList.add('is-ready');
            });
            sceneImg.addEventListener('error', () => {
                sceneImg.classList.add('is-ready');
            });
        }
    }

    function applySceneToUI(timeCtxInput, options = {}) {
        if (typeof document === 'undefined') return null;

        const ctx = resolveContext(timeCtxInput);
        const { scene } = ctx;
        const assets = buildAssetPaths(scene.id);
        const hasActiveTrack = typeof Player !== 'undefined' && Boolean(Player.currentTrack);
        const allowSwap = Boolean(options && options.allowSceneSwap) || ctx.override !== 'auto' || hasActiveTrack || ctx.isPairActive;

        const heroStage = document.querySelector('.hero-stage');
        const sceneImg = document.getElementById('hero-scene-img');
        if (heroStage) {
            heroStage.dataset.scene = scene.id;
            heroStage.style.setProperty('--hero-scene-accent', scene.accent);
            heroStage.style.setProperty('--hero-scene-accent-soft', scene.accentSoft);
            heroStage.style.setProperty('--hero-scene-glow', scene.glow);
            heroStage.style.setProperty('--hero-scene-wash-light', scene.lightWash);
            heroStage.style.setProperty('--hero-scene-wash-dark', scene.darkWash);
        }

        if (sceneImg) {
            const currentSrc = sceneImg.getAttribute('src') || '';
            if (!currentSrc || (currentSrc !== assets.src && allowSwap)) {
                sceneImg.srcset = assets.srcset;
                sceneImg.src = assets.src;
                sceneImg.style.objectPosition = scene.objectPosition;
            }
            markSceneImgReady(sceneImg);
        }

        const forYouSub = document.getElementById('for-you-subtitle');
        if (forYouSub) {
            forYouSub.textContent = ctx.listenerName
                ? `Curated for ${ctx.listenerName} • ${ctx.taste.tasteLabel}`
                : 'Based on your favorite artists & vibes';
        }

        const vignetteImg = document.getElementById('mood-scene-vignette');
        if (vignetteImg) {
            const vignetteUrl = `/static/assets/hero/scenes/${scene.id}-640.webp`;
            const curVignette = vignetteImg.getAttribute('src') || '';
            if (!curVignette || (curVignette !== vignetteUrl && allowSwap)) {
                vignetteImg.src = vignetteUrl;
                vignetteImg.style.objectPosition = scene.objectPosition;
                vignetteImg.alt = scene.label;
            }
        }

        const pairArtImg = document.getElementById('pair-scene-vignette');
        const pairCard = document.getElementById('pair-drawer-session-card');
        if (pairArtImg && (!pairCard || !pairCard.classList?.contains('hidden'))) {
            const pairUrl = '/static/assets/hero/scenes/couple-sharing-640.webp';
            if ((pairArtImg.getAttribute('src') || '') !== pairUrl) {
                pairArtImg.src = pairUrl;
            }
        }

        return ctx;
    }

    function init() {
        applySceneToUI();
    }

    return {
        SCENES,
        SCENE_ORDER,
        hashName,
        classifyTrackTaste,
        inferTasteSummary,
        resolveContext,
        applySceneToUI,
        setOverride,
        getOverride,
        init,
    };
})();

if (typeof window !== 'undefined') {
    window.HeroScenes = HeroScenes;
}

if (typeof document !== 'undefined' && typeof document.getElementById === 'function' && document.getElementById('hero-scene-img')) {
    HeroScenes.init();
}
