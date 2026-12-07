/**
 * Wave — Local Lossless Songs Importer & Folder Linker
 * - IndexedDB v2 storage for imported files AND lightweight FileSystemDirectoryHandle links
 * - Zero-dependency 256 KB slice-only metadata parser for FLAC / ALAC / M4A / MP3
 *   extracting sample rate, bit depth, embedded cover art, and embedded synced lyrics
 * - 1-click song downloader
 */

const LocalLibrary = {
    db: null,
    dbName: 'wave_local_db',
    dbVersion: 2,
    tracks: [],
    linkedFolders: [],
    _activeObjectUrls: [],

    async init() {
        await this.initDB();
        await this.loadLinkedFolders();
        await this.loadLocalTracks();
    },

    initDB() {
        return new Promise((resolve, reject) => {
            const request = indexedDB.open(this.dbName, this.dbVersion);

            request.onupgradeneeded = (e) => {
                const db = e.target.result;
                if (!db.objectStoreNames.contains('tracks')) {
                    db.createObjectStore('tracks', { keyPath: 'id', autoIncrement: true });
                }
                if (!db.objectStoreNames.contains('folders')) {
                    db.createObjectStore('folders', { keyPath: 'id', autoIncrement: true });
                }
            };

            request.onsuccess = (e) => {
                this.db = e.target.result;
                resolve(this.db);
            };

            request.onerror = (e) => {
                console.error('IndexedDB error:', e);
                reject(e);
            };
        });
    },

    loadLinkedFolders() {
        if (!this.db || !this.db.objectStoreNames.contains('folders')) {
            this.linkedFolders = [];
            return Promise.resolve([]);
        }
        return new Promise((resolve) => {
            const tx = this.db.transaction('folders', 'readonly');
            const store = tx.objectStore('folders');
            const req = store.getAll();
            req.onsuccess = () => {
                this.linkedFolders = req.result || [];
                resolve(this.linkedFolders);
            };
            req.onerror = () => resolve([]);
        });
    },

    async loadLocalTracks() {
        if (!this.db) return [];

        return new Promise((resolve) => {
            const tx = this.db.transaction('tracks', 'readonly');
            const store = tx.objectStore('tracks');
            const req = store.getAll();

            req.onsuccess = () => {
                this.tracks = req.result || [];
                this.tracks.forEach(track => {
                    if (track.fileBlob && !track.objectUrl) {
                        track.objectUrl = URL.createObjectURL(track.fileBlob);
                    }
                    if (track.artworkBlob && !track.artworkUrl) {
                        track.artworkUrl = URL.createObjectURL(track.artworkBlob);
                    }
                });
                resolve(this.tracks);
            };

            req.onerror = () => resolve([]);
        });
    },

    // =========================================================================
    // Slice-Only Pure-JS Binary Metadata Parser (reads only first 256 KB)
    // =========================================================================

    async parseAudioMetadata(file) {
        const meta = {
            title: '',
            artist: '',
            album: '',
            codec: '',
            sampleRate: 0,
            bitDepth: 0,
            channels: 0,
            duration: 0,
            isLossless: false,
            qualityLabel: '',
            embeddedLyrics: '',
            artworkBlob: null,
        };

        const extMatch = (file.name || '').match(/\.([a-z0-9]+)$/i);
        const ext = extMatch ? extMatch[1].toLowerCase() : '';
        meta.codec = ext.toUpperCase();

        try {
            const headerSize = Math.min(file.size, 262144);
            const buf = await file.slice(0, headerSize).arrayBuffer();
            const bytes = new Uint8Array(buf);
            const view = new DataView(buf);

            // 1. FLAC ("fLaC")
            if (bytes.length >= 42 && bytes[0] === 0x66 && bytes[1] === 0x4C && bytes[2] === 0x61 && bytes[3] === 0x43) {
                meta.codec = 'FLAC';
                meta.isLossless = true;
                this._parseFlacBlocks(bytes, view, meta);
            }
            // 2. MP4 / M4A / ALAC ("ftyp" at offset 4)
            else if (bytes.length >= 16 && bytes[4] === 0x66 && bytes[5] === 0x74 && bytes[6] === 0x79 && bytes[7] === 0x70) {
                this._parseMp4Atoms(bytes, view, meta);
            }
            // 3. MP3 ID3v2 ("ID3")
            else if (bytes.length >= 16 && bytes[0] === 0x49 && bytes[1] === 0x44 && bytes[2] === 0x33) {
                meta.codec = 'MP3';
                this._parseId3v2(bytes, view, meta);
            }
            // 4. WAV ("RIFF....WAVE")
            else if (bytes.length >= 44 && bytes[0] === 0x52 && bytes[1] === 0x49 && bytes[2] === 0x46 && bytes[3] === 0x46) {
                meta.codec = 'WAV';
                meta.isLossless = true;
                meta.channels = view.getUint16(22, true);
                meta.sampleRate = view.getUint32(24, true);
                meta.bitDepth = view.getUint16(34, true);
                const byteRate = view.getUint32(28, true);
                if (byteRate > 0) meta.duration = Math.round((file.size - 44) / byteRate);
            }
        } catch (err) {
            console.debug('Binary metadata parse skipped for', file.name, err);
        }

        // Build clean quality tag (e.g. FLAC 24/96, ALAC 16/44.1, WAV 16/44.1)
        meta.qualityLabel = this._formatQualityLabel(meta);
        return meta;
    },

    _formatQualityLabel(meta) {
        const codec = meta.codec || 'AUDIO';
        if (meta.isLossless && meta.bitDepth && meta.sampleRate) {
            const khz = meta.sampleRate % 1000 === 0
                ? String(meta.sampleRate / 1000)
                : (meta.sampleRate / 1000).toFixed(1);
            return `${codec} ${meta.bitDepth}/${khz}`;
        }
        if (meta.sampleRate) {
            const khz = (meta.sampleRate / 1000).toFixed(1).replace(/\.0$/, '');
            return `${codec} ${khz}KHZ`;
        }
        return codec;
    },

    _parseFlacBlocks(bytes, view, meta) {
        let offset = 4;
        const dec = new TextDecoder('utf-8', { fatal: false });
        while (offset + 4 <= bytes.length) {
            const header = bytes[offset];
            const isLast = (header & 0x80) !== 0;
            const blockType = header & 0x7F;
            const len = (bytes[offset + 1] << 16) | (bytes[offset + 2] << 8) | bytes[offset + 3];
            offset += 4;
            if (offset + len > bytes.length) break;

            if (blockType === 0 && len >= 34) {
                // STREAMINFO
                const b10 = bytes[offset + 10];
                const b11 = bytes[offset + 11];
                const b12 = bytes[offset + 12];
                const b13 = bytes[offset + 13];
                meta.sampleRate = (b10 << 12) | (b11 << 4) | (b12 >> 4);
                meta.channels = ((b12 >> 1) & 0x07) + 1;
                meta.bitDepth = (((b12 & 0x01) << 4) | (b13 >> 4)) + 1;
                const totalSamplesHi = b13 & 0x0F;
                const totalSamplesLo = view.getUint32(offset + 14, false);
                const totalSamples = totalSamplesHi * 0x100000000 + totalSamplesLo;
                if (meta.sampleRate > 0 && totalSamples > 0) {
                    meta.duration = Math.round(totalSamples / meta.sampleRate);
                }
            } else if (blockType === 4 && len >= 8) {
                // VORBIS_COMMENT
                let p = offset;
                const vendorLen = view.getUint32(p, true);
                p += 4 + vendorLen;
                if (p + 4 <= offset + len) {
                    const count = view.getUint32(p, true);
                    p += 4;
                    for (let i = 0; i < count && p + 4 <= offset + len; i++) {
                        const clen = view.getUint32(p, true);
                        p += 4;
                        if (p + clen > offset + len) break;
                        const comment = dec.decode(bytes.subarray(p, p + clen));
                        p += clen;
                        const eqIdx = comment.indexOf('=');
                        if (eqIdx > 0) {
                            const k = comment.slice(0, eqIdx).toUpperCase();
                            const v = comment.slice(eqIdx + 1).trim();
                            if (k === 'TITLE' && !meta.title) meta.title = v;
                            else if ((k === 'ARTIST' || k === 'ALBUMARTIST') && !meta.artist) meta.artist = v;
                            else if (k === 'ALBUM' && !meta.album) meta.album = v;
                            else if ((k === 'LYRICS' || k === 'UNSYNCEDLYRICS' || k === 'SYNCEDLYRICS') && !meta.embeddedLyrics) {
                                meta.embeddedLyrics = v;
                            }
                        }
                    }
                }
            } else if (blockType === 6 && len >= 32 && !meta.artworkBlob) {
                // PICTURE
                let p = offset + 4; // skip picture type
                if (p + 4 <= offset + len) {
                    const mimeLen = view.getUint32(p, false);
                    p += 4;
                    const mime = dec.decode(bytes.subarray(p, Math.min(p + mimeLen, offset + len))) || 'image/jpeg';
                    p += mimeLen;
                    if (p + 4 <= offset + len) {
                        const descLen = view.getUint32(p, false);
                        p += 4 + descLen + 16; // skip width, height, depth, colors
                        if (p + 4 <= offset + len) {
                            const dataLen = view.getUint32(p, false);
                            p += 4;
                            if (dataLen > 0 && p + dataLen <= offset + len) {
                                meta.artworkBlob = new Blob([bytes.subarray(p, p + dataLen)], { type: mime });
                            }
                        }
                    }
                }
            }

            offset += len;
            if (isLast) break;
        }
    },

    _parseMp4Atoms(bytes, view, meta) {
        const dec = new TextDecoder('utf-8', { fatal: false });
        const ascii = (start, end) => String.fromCharCode(...bytes.subarray(start, end));

        const scan = (start, end) => {
            let p = start;
            while (p + 8 <= end) {
                const size = view.getUint32(p, false);
                if (size < 8 || p + size > end) break;
                const type = ascii(p + 4, p + 8);
                const body = p + 8;
                const atomEnd = p + size;

                if (['moov', 'trak', 'mdia', 'minf', 'stbl', 'udta', 'ilst'].includes(type)) {
                    scan(body, atomEnd);
                } else if (type === 'meta' && size > 12) {
                    scan(body + 4, atomEnd); // fullbox header (4 bytes)
                } else if (type === 'stsd' && size > 16) {
                    scan(body + 8, atomEnd);
                } else if (type === 'alac' && size >= 36) {
                    meta.codec = 'ALAC';
                    meta.isLossless = true;
                    // Look for inner alac magic cookie or read AudioSampleEntry fields
                    meta.channels = view.getUint16(body + 16, false) || 2;
                    meta.bitDepth = view.getUint16(body + 18, false) || 16;
                    meta.sampleRate = view.getUint16(body + 24, false) || 44100;
                } else if (type === 'mp4a' && size >= 32) {
                    if (!meta.codec) meta.codec = 'AAC';
                    meta.channels = view.getUint16(body + 16, false) || 2;
                    meta.sampleRate = view.getUint16(body + 24, false) || 44100;
                } else if (['\xa9nam', '\xa9ART', '\xa9alb', '\xa9lyr', 'covr'].includes(type)) {
                    // Locate 'data' child atom inside ilst item
                    let dp = body;
                    while (dp + 16 <= atomEnd) {
                        const dSize = view.getUint32(dp, false);
                        if (dSize < 16 || dp + dSize > atomEnd) break;
                        const dType = ascii(dp + 4, dp + 8);
                        if (dType === 'data') {
                            const valStart = dp + 16;
                            const valEnd = dp + dSize;
                            if (type === 'covr' && !meta.artworkBlob) {
                                const flags = view.getUint32(dp + 8, false);
                                const imgMime = flags === 14 ? 'image/png' : 'image/jpeg';
                                meta.artworkBlob = new Blob([bytes.subarray(valStart, valEnd)], { type: imgMime });
                            } else {
                                const text = dec.decode(bytes.subarray(valStart, valEnd)).trim();
                                if (type === '\xa9nam' && !meta.title) meta.title = text;
                                else if (type === '\xa9ART' && !meta.artist) meta.artist = text;
                                else if (type === '\xa9alb' && !meta.album) meta.album = text;
                                else if (type === '\xa9lyr' && !meta.embeddedLyrics) meta.embeddedLyrics = text;
                            }
                        }
                        dp += dSize;
                    }
                }
                p = atomEnd;
            }
        };

        scan(0, bytes.length);
    },

    _parseId3v2(bytes, view, meta) {
        if (bytes.length < 10) return;
        const version = bytes[3];
        const tagSize = ((bytes[6] & 0x7F) << 21) | ((bytes[7] & 0x7F) << 14) | ((bytes[8] & 0x7F) << 7) | (bytes[9] & 0x7F);
        const end = Math.min(bytes.length, 10 + tagSize);
        let p = 10;

        const decodeText = (slice) => {
            if (!slice.length) return '';
            const enc = slice[0];
            const payload = slice.subarray(1);
            if (enc === 1 || enc === 2) {
                const utf16 = new TextDecoder(enc === 1 ? 'utf-16' : 'utf-16be', { fatal: false });
                return utf16.decode(payload).replace(/\0+$/, '').trim();
            }
            return new TextDecoder('utf-8', { fatal: false }).decode(payload).replace(/\0+$/, '').trim();
        };

        while (p + 10 <= end) {
            const frameId = String.fromCharCode(bytes[p], bytes[p + 1], bytes[p + 2], bytes[p + 3]);
            if (!/^[A-Z0-9]{4}$/.test(frameId)) break;
            const frameSize = version === 4
                ? ((bytes[p + 4] & 0x7F) << 21) | ((bytes[p + 5] & 0x7F) << 14) | ((bytes[p + 6] & 0x7F) << 7) | (bytes[p + 7] & 0x7F)
                : view.getUint32(p + 4, false);
            p += 10;
            if (frameSize <= 0 || p + frameSize > end) break;

            const payload = bytes.subarray(p, p + frameSize);
            if (frameId === 'TIT2' && !meta.title) meta.title = decodeText(payload);
            else if (frameId === 'TPE1' && !meta.artist) meta.artist = decodeText(payload);
            else if (frameId === 'TALB' && !meta.album) meta.album = decodeText(payload);
            else if (frameId === 'USLT' && payload.length > 4 && !meta.embeddedLyrics) {
                // encoding (1) + lang (3) + descriptor\0 + lyrics
                meta.embeddedLyrics = decodeText(payload.subarray(4));
            } else if (frameId === 'APIC' && payload.length > 4 && !meta.artworkBlob) {
                let idx = 1;
                while (idx < payload.length && payload[idx] !== 0) idx++;
                const mime = new TextDecoder().decode(payload.subarray(1, idx)) || 'image/jpeg';
                idx += 2; // skip null + picType
                // skip description null terminator
                const enc = payload[0];
                if (enc === 1 || enc === 2) {
                    while (idx + 1 < payload.length && !(payload[idx] === 0 && payload[idx + 1] === 0)) idx += 2;
                    idx += 2;
                } else {
                    while (idx < payload.length && payload[idx] !== 0) idx++;
                    idx += 1;
                }
                if (idx < payload.length) {
                    meta.artworkBlob = new Blob([payload.subarray(idx)], { type: mime });
                }
            }

            p += frameSize;
        }
    },

    // =========================================================================
    // File System Access API Folder Linking (Zero-Copy Hi-Res Libraries)
    // =========================================================================

    supportsDirectoryPicker() {
        return typeof window.showDirectoryPicker === 'function';
    },

    async linkFolder() {
        if (!this.supportsDirectoryPicker()) {
            // Fallback to webkitdirectory file input on Safari/Firefox/iOS
            document.getElementById('local-folder-input')?.click();
            return;
        }

        try {
            const dirHandle = await window.showDirectoryPicker({ mode: 'read' });
            showToast(`Scanning "${dirHandle.name}" for lossless audio...`, 'info', 4000);

            const folderId = await this._saveLinkedFolder({
                name: dirHandle.name,
                handle: dirHandle,
                linkedAt: new Date().toISOString(),
            });

            const count = await this._scanDirectoryHandle(dirHandle, folderId);
            await this.loadLinkedFolders();
            await this.loadLocalTracks();
            showToast(`Linked ${count} lossless/audio track(s) without copying files!`, 'success');

            if (typeof Library !== 'undefined' && Library.currentTab === 'local') {
                this.renderLocalTab();
            }
        } catch (err) {
            if (err && err.name !== 'AbortError') {
                console.warn('Directory picker error:', err);
                showToast('Could not access selected folder', 'error');
            }
        }
    },

    async unlockFolder(folderId) {
        const folder = this.linkedFolders.find(f => f.id === folderId);
        if (!folder || !folder.handle) return;

        try {
            const perm = await folder.handle.requestPermission({ mode: 'read' });
            if (perm === 'granted') {
                showToast(`Unlocked "${folder.name}"`, 'success');
                this.renderLocalTab();
            } else {
                showToast('Folder permission denied', 'error');
            }
        } catch (e) {
            showToast('Could not re-authorize folder', 'error');
        }
    },

    async _scanDirectoryHandle(dirHandle, folderId, maxFiles = 500) {
        let imported = 0;
        const stack = [dirHandle];

        while (stack.length > 0 && imported < maxFiles) {
            const current = stack.pop();
            for await (const entry of current.values()) {
                if (imported >= maxFiles) break;
                if (entry.kind === 'directory') {
                    stack.push(entry);
                } else if (entry.kind === 'file' && /\.(flac|wav|m4a|alac|ogg|aac|mp3)$/i.test(entry.name)) {
                    try {
                        const file = await entry.getFile();
                        const meta = await this.parseAudioMetadata(file);
                        const duration = meta.duration || await this.getAudioDuration(file);
                        const fallback = this._fallbackNameParts(file.name);

                        const trackObj = {
                            title: meta.title || fallback.title,
                            track_name: meta.title || fallback.title,
                            artist: meta.artist || fallback.artist,
                            album: meta.album || '',
                            duration: Math.round(duration),
                            fileSize: file.size,
                            fileName: file.name,
                            fileType: file.type || 'audio/flac',
                            fileHandle: entry,
                            folderId: folderId,
                            isLinked: true,
                            isLocal: true,
                            codec: meta.codec,
                            sampleRate: meta.sampleRate,
                            bitDepth: meta.bitDepth,
                            isLossless: meta.isLossless,
                            qualityLabel: meta.qualityLabel,
                            embeddedLyrics: meta.embeddedLyrics,
                            artworkBlob: meta.artworkBlob,
                            importedAt: new Date().toISOString(),
                        };

                        await this.saveTrackToDB(trackObj);
                        imported++;
                    } catch (e) {
                        console.debug('Skipping linked file:', entry.name, e);
                    }
                }
            }
        }
        return imported;
    },

    _fallbackNameParts(fileName) {
        const cleanName = (fileName || 'Track').replace(/\.[^/.]+$/, '');
        const parts = cleanName.split(' - ');
        if (parts.length > 1) {
            return { artist: parts[0].trim(), title: parts.slice(1).join(' - ').trim() };
        }
        const dashParts = cleanName.split('-');
        if (dashParts.length > 1 && dashParts[0].trim().length > 1) {
            return { artist: dashParts[0].trim(), title: dashParts.slice(1).join('-').trim() };
        }
        return { artist: 'Local Artist', title: cleanName };
    },

    async importFiles(files) {
        if (!files || files.length === 0) return;

        let importedCount = 0;
        showToast(`Importing ${files.length} audio file(s)...`, 'info');

        for (const file of files) {
            if (!file.type.startsWith('audio/') && !file.name.match(/\.(mp3|wav|m4a|ogg|flac|aac|alac)$/i)) {
                continue;
            }

            try {
                const meta = await this.parseAudioMetadata(file);
                const duration = meta.duration || await this.getAudioDuration(file);
                const fallback = this._fallbackNameParts(file.name);

                const trackObj = {
                    title: meta.title || fallback.title,
                    track_name: meta.title || fallback.title,
                    artist: meta.artist || fallback.artist,
                    album: meta.album || '',
                    duration: Math.round(duration),
                    fileSize: file.size,
                    fileName: file.name,
                    fileType: file.type || 'audio/mpeg',
                    fileBlob: file,
                    isLocal: true,
                    codec: meta.codec,
                    sampleRate: meta.sampleRate,
                    bitDepth: meta.bitDepth,
                    isLossless: meta.isLossless,
                    qualityLabel: meta.qualityLabel,
                    embeddedLyrics: meta.embeddedLyrics,
                    artworkBlob: meta.artworkBlob,
                    importedAt: new Date().toISOString(),
                };

                await this.saveTrackToDB(trackObj);
                importedCount++;
            } catch (err) {
                console.error('Error importing file:', file.name, err);
            }
        }

        await this.loadLocalTracks();
        showToast(`Imported ${importedCount} local song(s)!`, 'success');

        if (typeof Library !== 'undefined' && Library.currentTab === 'local') {
            this.renderLocalTab();
        }
    },

    getAudioDuration(file) {
        return new Promise((resolve) => {
            const tempUrl = URL.createObjectURL(file);
            const audio = new Audio();
            audio.preload = 'metadata';
            audio.onloadedmetadata = () => {
                URL.revokeObjectURL(tempUrl);
                resolve(audio.duration || 0);
            };
            audio.onerror = () => {
                URL.revokeObjectURL(tempUrl);
                resolve(0);
            };
            audio.src = tempUrl;
        });
    },

    _saveLinkedFolder(folder) {
        return new Promise((resolve, reject) => {
            if (!this.db) return reject('DB not open');
            const tx = this.db.transaction('folders', 'readwrite');
            const store = tx.objectStore('folders');
            const req = store.add(folder);
            req.onsuccess = () => resolve(req.result);
            req.onerror = (e) => reject(e);
        });
    },

    saveTrackToDB(track) {
        return new Promise((resolve, reject) => {
            if (!this.db) return reject('DB not open');
            const tx = this.db.transaction('tracks', 'readwrite');
            const store = tx.objectStore('tracks');
            const req = store.add(track);

            req.onsuccess = () => resolve(req.result);
            req.onerror = (e) => reject(e);
        });
    },

    async deleteTrack(id) {
        if (!this.db) return;
        return new Promise((resolve) => {
            const tx = this.db.transaction('tracks', 'readwrite');
            const store = tx.objectStore('tracks');
            store.delete(id);
            tx.oncomplete = async () => {
                await this.loadLocalTracks();
                this.renderLocalTab();
                showToast('Local track removed', 'info');
                resolve();
            };
        });
    },

    renderLocalTab() {
        const container = document.getElementById('library-content');
        if (!container) return;

        const hasDirPicker = this.supportsDirectoryPicker();

        container.innerHTML = `
            <div class="local-import-zone" id="local-drop-zone">
                <input type="file" id="local-file-input" multiple accept="audio/*,.mp3,.wav,.m4a,.ogg,.flac,.aac,.alac" style="display:none;">
                <input type="file" id="local-folder-input" webkitdirectory directory multiple style="display:none;">
                <div class="drop-zone-content">
                    <i data-lucide="upload-cloud"></i>
                    <h3>Import or Link Hi-Res Lossless Music</h3>
                    <p>Supports FLAC (up to 24-bit/192kHz), ALAC, WAV, M4A, MP3 with embedded artwork &amp; lyrics</p>
                    <div class="local-import-actions">
                        <button type="button" class="btn btn-primary" onclick="document.getElementById('local-file-input').click()">
                            <i data-lucide="file-plus"></i> Browse Files
                        </button>
                        <button type="button" class="btn btn-secondary" id="btn-link-lossless-folder" onclick="LocalLibrary.linkFolder()">
                            <i data-lucide="folder-plus"></i> ${hasDirPicker ? 'Link Lossless Folder (Zero-Copy)' : 'Import Folder'}
                        </button>
                    </div>
                </div>
            </div>

            ${this.linkedFolders.length > 0 ? `
                <div class="local-linked-folders">
                    ${this.linkedFolders.map(f => `
                        <div class="linked-folder-pill">
                            <span>${escapeHtml(f.name)}</span>
                            <button type="button" class="btn btn-ghost btn-sm" onclick="LocalLibrary.unlockFolder(${f.id})">Unlock</button>
                        </div>
                    `).join('')}
                </div>
            ` : ''}

            <div class="section-header-row" style="margin-top: 24px;">
                <h2 class="section-title">Local Library (${this.tracks.length})</h2>
                ${this.tracks.length > 0 ? `
                    <button type="button" class="btn btn-ghost" onclick="LocalLibrary.playAllLocal()">
                        <i data-lucide="play"></i> Play All
                    </button>
                ` : ''}
            </div>

            <div class="local-track-list" id="local-track-list">
                ${this.tracks.length === 0 ? `
                    <div class="empty-state">
                        <i data-lucide="disc"></i>
                        <p>No local songs yet. Link a Hi-Res FLAC folder or browse files above.</p>
                    </div>
                ` : `
                    <div class="track-list">
                        ${this.tracks.map((track, i) => `
                            <div class="track-row" onclick="LocalLibrary.playLocalTrack(${i})">
                                <div class="track-row-art" style="display:flex;align-items:center;justify-content:center;background:var(--bg-secondary);color:var(--accent-dark);overflow:hidden;">
                                    ${track.artworkUrl
                                        ? `<img src="${escapeHtml(track.artworkUrl)}" alt="" style="width:100%;height:100%;object-fit:cover;">`
                                        : `<i data-lucide="music"></i>`
                                    }
                                </div>
                                <div class="track-row-info">
                                    <div class="track-row-title">${escapeHtml(track.title)}</div>
                                    <div class="track-row-artist">${escapeHtml(track.artist)}${track.qualityLabel ? ` • ${escapeHtml(track.qualityLabel)}` : ''} • ${(track.fileSize / (1024 * 1024)).toFixed(1)} MB</div>
                                </div>
                                <div class="track-row-duration">${formatDuration(track.duration)}</div>
                                <div class="track-row-actions">
                                    <button type="button" class="btn-icon" onclick="event.stopPropagation(); LocalLibrary.deleteTrack(${track.id})" title="Delete">
                                        <i data-lucide="trash-2"></i>
                                    </button>
                                </div>
                            </div>
                        `).join('')}
                    </div>
                `}
            </div>
        `;

        if (window.safeCreateIcons) {
            window.safeCreateIcons({ nodes: [container] });
        } else if (typeof lucide !== 'undefined' && lucide?.createIcons) {
            lucide.createIcons({ nodes: [container] });
        }

        document.getElementById('local-file-input')?.addEventListener('change', (e) => {
            this.importFiles(e.target.files);
        });
        document.getElementById('local-folder-input')?.addEventListener('change', (e) => {
            this.importFiles(e.target.files);
        });

        const dropZone = document.getElementById('local-drop-zone');
        if (dropZone) {
            dropZone.addEventListener('dragover', (e) => {
                e.preventDefault();
                dropZone.classList.add('drag-active');
            });
            dropZone.addEventListener('dragleave', () => {
                dropZone.classList.remove('drag-active');
            });
            dropZone.addEventListener('drop', (e) => {
                e.preventDefault();
                dropZone.classList.remove('drag-active');
                if (e.dataTransfer.files) {
                    this.importFiles(e.dataTransfer.files);
                }
            });
        }
    },

    async _resolvePlayableUrl(track) {
        if (track.objectUrl) return track.objectUrl;
        if (track.fileBlob) {
            track.objectUrl = URL.createObjectURL(track.fileBlob);
            return track.objectUrl;
        }
        if (track.fileHandle) {
            let perm = await track.fileHandle.queryPermission({ mode: 'read' });
            if (perm !== 'granted') {
                perm = await track.fileHandle.requestPermission({ mode: 'read' });
            }
            if (perm !== 'granted') {
                throw new Error('Folder read permission required');
            }
            const file = await track.fileHandle.getFile();
            const url = URL.createObjectURL(file);
            this._activeObjectUrls.push(url);
            if (this._activeObjectUrls.length > 6) {
                const old = this._activeObjectUrls.shift();
                try { URL.revokeObjectURL(old); } catch (e) {}
            }
            track.objectUrl = url;
            return url;
        }
        return '';
    },

    async playLocalTrack(index) {
        const track = this.tracks[index];
        if (!track) return;

        try {
            await this._resolvePlayableUrl(track);
        } catch (err) {
            showToast('Click "Unlock" on the linked folder to restore access', 'info');
            return;
        }

        const toPlayable = (t) => ({
            video_id: `local_${t.id}`,
            title: t.title,
            track_name: t.title,
            artist: t.artist,
            album: t.album || '',
            movie: t.album || '',
            thumbnail: t.artworkUrl || '',
            duration: t.duration,
            isLocal: true,
            objectUrl: t.objectUrl || '',
            qualityLabel: t.qualityLabel || t.codec || 'LOCAL',
            embeddedLyrics: t.embeddedLyrics || '',
            _localRef: t,
        });

        const playableTrack = toPlayable(track);
        Player.setQueue(this.tracks.map(toPlayable), index);
        Player.play(playableTrack);
    },

    playAllLocal() {
        if (this.tracks.length > 0) {
            this.playLocalTrack(0);
        }
    }
};

// ============================================
// 1-Click Song Downloader
// ============================================

function downloadSong(videoId, title, artist) {
    if (!videoId) return;

    if (videoId.startsWith('local_')) {
        showToast('This is already a local file on your device', 'info');
        return;
    }

    if (videoId.startsWith('am_')) {
        showToast('Apple Music DRM tracks cannot be downloaded directly', 'info');
        return;
    }

    const safeTitle = encodeURIComponent(title || 'song');
    const safeArtist = encodeURIComponent(artist || 'artist');
    const streamToken = (typeof Providers !== 'undefined' && Providers.streamToken)
        ? `&st=${encodeURIComponent(Providers.streamToken)}`
        : '';
    const downloadUrl = `/api/stream/${videoId}/download?title=${safeTitle}&artist=${safeArtist}${streamToken}`;

    showToast(`Downloading "${title || 'song'}"...`, 'info', 4000);

    const a = document.createElement('a');
    a.href = downloadUrl;
    a.download = `${artist || 'Artist'} - ${title || 'Song'}.mp3`;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => a.remove(), 1000);
}

document.addEventListener('DOMContentLoaded', () => {
    LocalLibrary.init();
});
