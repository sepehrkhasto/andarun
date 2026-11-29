// In-page notifications. They work while the app is open (in the foreground or
// the background); a browser cannot be woken up by a server without a push
// service, and a push service would see who talks to whom and when, so
// this app deliberately does not use one.
//
// What a notification says is fixed: it never contains a message, a sender
// or a room name, because notifications show on lock screens.

const KEY = "andarun:notify";
let iconUrl = "";
let audio = null;

export const supported = typeof Notification !== "undefined";

export function setIcon(url) {
    iconUrl = url;
}

function stored() {
    try { return localStorage.getItem(KEY) === "1"; } catch { return false; }
}

export function enabled() {
    return supported && Notification.permission === "granted" && stored();
}

export async function enable() {
    if (!supported) return false;
    const answer = Notification.permission === "granted" ? "granted" : await Notification.requestPermission();
    if (answer !== "granted") return false;
    try { localStorage.setItem(KEY, "1"); } catch { /* private mode: it just will not be remembered */ }
    return true;
}

export function disable() {
    try { localStorage.setItem(KEY, "0"); } catch { /* ignore */ }
}

export function beep() {
    try {
        audio ??= new AudioContext();
        const osc = audio.createOscillator();
        const gain = audio.createGain();
        osc.type = "sine";
        osc.frequency.value = 880;
        gain.gain.setValueAtTime(0.0001, audio.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.15, audio.currentTime + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, audio.currentTime + 0.35);
        osc.connect(gain).connect(audio.destination);
        osc.start();
        osc.stop(audio.currentTime + 0.4);
    } catch { /* no audio: fine */ }
}

// `kind` is "message" or "mention"; `tag` makes a new one replace the old one
// instead of stacking up.
export async function show(kind) {
    if (!enabled()) return;
    const title = "اندرون";
    const body = kind === "mention" ? "یکی تو رو منشن کرد" : "پیام جدید";
    const options = { body, tag: "andarun-new", renotify: true, icon: iconUrl, lang: "fa", dir: "rtl" };
    beep();
    try {
        // Android only allows notifications that come from the service worker
        const registration = await navigator.serviceWorker?.getRegistration?.();
        if (registration) await registration.showNotification(title, options);
        else new Notification(title, options);
    } catch { /* the browser refused: nothing else to do */ }
}
