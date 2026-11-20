/**
 * Beacons of Hope Network — Client-Side Image Optimizer & Upload Helpers
 * - Resizes longest side to ~2400px (never upscales) and re-encodes at crisp 0.88 WebP (JPEG fallback)
 * - Respects EXIF orientation via createImageBitmap when available
 * - Passes through videos, SVGs, GIFs, HEIC/HEIF (handled server-side by pillow-heif), or when skip=true
 * - Never inflates already-small files
 */
(function (global) {
    'use strict';

    let _webpSupported = null;
    function supportsWebpEncode() {
        if (_webpSupported !== null) return _webpSupported;
        try {
            const c = document.createElement('canvas');
            c.width = 2;
            c.height = 2;
            _webpSupported = c.toDataURL('image/webp').indexOf('data:image/webp') === 0;
        } catch (_) {
            _webpSupported = false;
        }
        return _webpSupported;
    }

    function formatBytes(bytes) {
        if (!bytes || bytes < 1024) return (bytes || 0) + ' B';
        const kb = bytes / 1024;
        if (kb < 1024) return kb.toFixed(0) + ' KB';
        return (kb / 1024).toFixed(2) + ' MB';
    }

    function shouldSkipFile(file, opts) {
        if (!file) return true;
        if (opts && opts.skip) return true;
        const name = (file.name || '').toLowerCase();
        const type = (file.type || '').toLowerCase();
        // Skip videos, SVGs, animated GIFs, HEIC/HEIF (server handles HEIC via pillow_heif)
        if (!type.startsWith('image/') && !/\.(jpe?g|png|webp)$/.test(name)) return true;
        if (type.includes('svg') || type.includes('gif') || type.includes('heic') || type.includes('heif')) return true;
        if (/\.(svg|gif|heic|heif)$/.test(name)) return true;
        return false;
    }

    async function decodeImage(file) {
        if (typeof global.createImageBitmap === 'function') {
            try {
                const bmp = await global.createImageBitmap(file, { imageOrientation: 'from-image' });
                return { source: bmp, width: bmp.width, height: bmp.height, close: () => bmp.close() };
            } catch (_) {
                // Fall back to HTMLImageElement below
            }
        }
        return new Promise((resolve, reject) => {
            const url = URL.createObjectURL(file);
            const img = new Image();
            img.onload = () => {
                resolve({
                    source: img,
                    width: img.naturalWidth || img.width,
                    height: img.naturalHeight || img.height,
                    close: () => URL.revokeObjectURL(url),
                });
            };
            img.onerror = (err) => {
                URL.revokeObjectURL(url);
                reject(err);
            };
            img.src = url;
        });
    }

    async function optimizeImageFile(file, options) {
        const opts = Object.assign({ maxSide: 2400, quality: 0.88, skip: false }, options || {});
        if (shouldSkipFile(file, opts)) {
            return { file: file, optimized: false, originalSize: file.size, finalSize: file.size };
        }

        let decoded;
        try {
            decoded = await decodeImage(file);
        } catch (_) {
            // Corrupt or unsupported by browser — let server return a friendly validation error
            return { file: file, optimized: false, originalSize: file.size, finalSize: file.size };
        }

        try {
            const origW = decoded.width;
            const origH = decoded.height;
            const longest = Math.max(origW, origH);
            const needsResize = longest > opts.maxSide;

            // Already reasonably small & within target dimensions: keep as-is
            if (!needsResize && file.size <= 450 * 1024) {
                return { file: file, optimized: false, originalSize: file.size, finalSize: file.size };
            }

            const scale = needsResize ? (opts.maxSide / longest) : 1;
            const targetW = Math.max(1, Math.round(origW * scale));
            const targetH = Math.max(1, Math.round(origH * scale));

            const canvas = document.createElement('canvas');
            canvas.width = targetW;
            canvas.height = targetH;
            const ctx = canvas.getContext('2d', { alpha: false });
            if (!ctx) {
                return { file: file, optimized: false, originalSize: file.size, finalSize: file.size };
            }
            ctx.imageSmoothingEnabled = true;
            ctx.imageSmoothingQuality = 'high';
            ctx.fillStyle = '#ffffff';
            ctx.fillRect(0, 0, targetW, targetH);
            ctx.drawImage(decoded.source, 0, 0, targetW, targetH);

            const useWebp = supportsWebpEncode();
            const mime = useWebp ? 'image/webp' : 'image/jpeg';
            const ext = useWebp ? '.webp' : '.jpg';

            const blob = await new Promise((resolve) => canvas.toBlob(resolve, mime, opts.quality));
            if (!blob) {
                return { file: file, optimized: false, originalSize: file.size, finalSize: file.size };
            }

            // If we didn't need to resize and the output isn't smaller, keep original file
            if (!needsResize && blob.size >= file.size * 0.96) {
                return { file: file, optimized: false, originalSize: file.size, finalSize: file.size };
            }

            const baseName = (file.name || 'photo').replace(/\.[^/.]+$/, '');
            const optimizedFile = new File([blob], baseName + ext, {
                type: mime,
                lastModified: file.lastModified || Date.now(),
            });

            return {
                file: optimizedFile,
                optimized: true,
                originalSize: file.size,
                finalSize: optimizedFile.size,
                format: useWebp ? 'WebP' : 'JPEG',
                width: targetW,
                height: targetH,
            };
        } finally {
            if (decoded && decoded.close) decoded.close();
        }
    }

    /**
     * Automatically optimizes <input type="file" accept="image/*"> inside standard multipart forms
     * when a user picks a large photo, updating DataTransfer before form submit.
     */
    function attachInputAutoOptimizer(inputEl, options) {
        if (!inputEl || inputEl.dataset.bohnOptimizerBound === '1') return;
        inputEl.dataset.bohnOptimizerBound = '1';
        inputEl.addEventListener('change', async function () {
            if (!inputEl.files || !inputEl.files.length) return;
            if (typeof DataTransfer === 'undefined') return;
            const opts = Object.assign({ maxSide: 2400, quality: 0.88 }, options || {});
            const dt = new DataTransfer();
            let anyOptimized = false;
            let origTotal = 0;
            let finalTotal = 0;
            for (const f of Array.from(inputEl.files)) {
                const res = await optimizeImageFile(f, opts);
                dt.items.add(res.file);
                origTotal += res.originalSize;
                finalTotal += res.finalSize;
                if (res.optimized) anyOptimized = true;
            }
            if (anyOptimized) {
                inputEl.files = dt.files;
                let badge = inputEl.parentElement && inputEl.parentElement.querySelector('.bohn-opt-hint');
                if (!badge && inputEl.parentElement) {
                    badge = document.createElement('p');
                    badge.className = 'bohn-opt-hint text-[11px] font-semibold text-emerald-600 dark:text-emerald-400 mt-1';
                    inputEl.parentElement.appendChild(badge);
                }
                if (badge) {
                    badge.textContent = 'Ready: optimized ' + formatBytes(origTotal) + ' → ' + formatBytes(finalTotal) + ' (crisp 2400px)';
                }
            }
        });
    }

    global.bohnOptimizeImageFile = optimizeImageFile;
    global.bohnFormatBytes = formatBytes;
    global.bohnAttachInputAutoOptimizer = attachInputAutoOptimizer;
})(window);
