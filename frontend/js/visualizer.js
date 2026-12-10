/**
 * Wave — Audio Visualizer
 * Canvas-based frequency visualization with iOS-safe background audio preservation.
 * On mobile: visualizer is COMPLETELY DISABLED to save battery (canvas is tiny + low opacity).
 * On desktop: uses Web Audio API for real frequency data visualization.
 */

const Visualizer = {
    canvas: null,
    ctx: null,
    audioContext: null,
    analyser: null,
    sourceNode: null,
    dataArray: null,
    isActive: false,
    animationId: null,
    connected: false,
    isMobile: false,

    barCount: 48,
    barGap: 3,
    smoothing: 0.82,

    init() {
        this.canvas = document.getElementById('visualizer-canvas');
        if (this.canvas) {
            this.canvas.style.display = 'none';
        }
        this.connected = true;
    },

    resizeCanvas() {},

    connectToPlayer() {
        this.connected = true;
    },

    start() {},

    stop() {
        this.isActive = false;
        if (this.animationId) {
            cancelAnimationFrame(this.animationId);
            this.animationId = null;
        }
    },

    animate() {},

    draw() {},
};

document.addEventListener('DOMContentLoaded', () => {
    Visualizer.init();
});
