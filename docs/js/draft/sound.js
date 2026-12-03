// Optional sound effects, off by default: small synthesized sounds (no audio files to load).
const KEY = 'edh_sound';
let ctx = null;
let out = null;
let noiseBuf = null;

export const soundOn = () => localStorage.getItem(KEY) === 'on';

export function setSound(on) {
    localStorage.setItem(KEY, on ? 'on' : 'off');
    if (on) audio();          // browsers only allow audio after a click, and this runs inside one
}

function audio() {
    if (!ctx) {
        const Ctx = window.AudioContext || window.webkitAudioContext;
        if (!Ctx) return null;
        ctx = new Ctx();
        out = ctx.createGain();
        out.gain.value = 0.5;
        out.connect(ctx.destination);
        noiseBuf = ctx.createBuffer(1, ctx.sampleRate * 0.5, ctx.sampleRate);
        const d = noiseBuf.getChannelData(0);
        for (let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
    }
    if (ctx.state === 'suspended') ctx.resume();
    return ctx;
}

function env(a, at, dur, vol, attack = 0.004) {
    const g = a.createGain();
    g.gain.setValueAtTime(0.0001, at);
    g.gain.exponentialRampToValueAtTime(vol, at + attack);
    g.gain.exponentialRampToValueAtTime(0.0001, at + dur);
    g.connect(out);
    return g;
}

function tone({ f, f2 = f, type = 'sine', t = 0, dur = 0.12, vol = 0.2, attack }) {
    const a = ctx;
    const at = a.currentTime + t;
    const o = a.createOscillator();
    o.type = type;
    o.frequency.setValueAtTime(f, at);
    if (f2 !== f) o.frequency.exponentialRampToValueAtTime(f2, at + dur);
    o.connect(env(a, at, dur, vol, attack));
    o.start(at);
    o.stop(at + dur + 0.02);
}

function noise({ t = 0, dur = 0.05, vol = 0.1, freq = 3000, q = 1 }) {
    const a = ctx;
    const at = a.currentTime + t;
    const src = a.createBufferSource();
    src.buffer = noiseBuf;
    const bp = a.createBiquadFilter();
    bp.type = 'bandpass';
    bp.frequency.value = freq;
    bp.Q.value = q;
    src.connect(bp).connect(env(a, at, dur, vol, 0.002));
    src.start(at, Math.random() * 0.4);
    src.stop(at + dur + 0.02);
}

function play(fn) {
    if (!soundOn() || !audio()) return;
    try { fn(); } catch { /* sound is a nicety */ }
}

export const sfx = {
    /** A card is picked: a soft, bright click. */
    pick: () => play(() => {
        tone({ f: 1320, f2: 760, type: 'triangle', dur: 0.08, vol: 0.09 });
        noise({ dur: 0.025, vol: 0.06, freq: 5000, q: 0.8 });
    }),
    /** A rare or mythic special round stamps down (delay in seconds, to land with the stamp). */
    thunk: (heavy = false, delay = 0) => play(() => {
        tone({ f: heavy ? 120 : 150, f2: 42, dur: heavy ? 0.42 : 0.28, vol: heavy ? 0.55 : 0.4, t: delay });
        noise({ t: delay, dur: heavy ? 0.12 : 0.08, vol: heavy ? 0.22 : 0.15, freq: 500, q: 0.7 });
        if (heavy) [1568, 2093].forEach((f, i) => tone({ f, t: delay + 0.22 + i * 0.09, dur: 0.6, vol: 0.035 }));
    }),
    /** A target is reached: a short rising chime. */
    chime: () => play(() => {
        [987.8, 1318.5, 1975.5].forEach((f, i) => tone({ f, t: i * 0.075, dur: 0.55, vol: 0.07 }));
    }),
    /** New cards are dealt: a quick riffle, one flick per card. */
    riffle: (n = 3) => play(() => {
        for (let i = 0; i < Math.min(n, 6) * 2; i++) noise({ t: i * 0.04, dur: 0.03, vol: 0.05, freq: 2200 + Math.random() * 1800, q: 1.6 });
    }),
    /** The finished deck's summary lands. */
    stamp: () => play(() => {
        tone({ f: 180, f2: 60, dur: 0.22, vol: 0.35 });
        [1046.5, 1568].forEach((f, i) => tone({ f, t: 0.1 + i * 0.08, dur: 0.6, vol: 0.06 }));
    }),
};
