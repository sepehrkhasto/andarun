// Makes the page installable: registers the service worker and keeps the
// browser's "install" offer for a button of ours.

let offer = null;
const listeners = [];

export const standalone = window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
export const ios = /iphone|ipad|ipod/i.test(navigator.userAgent)
    || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

export function canInstall() {
    return offer !== null;
}

export function onChange(callback) {
    listeners.push(callback);
}

export async function install() {
    if (!offer) return;
    offer.prompt();
    await offer.userChoice;
    offer = null;
    listeners.forEach((callback) => callback());
}

window.addEventListener("beforeinstallprompt", (event) => {
    event.preventDefault();
    offer = event;
    listeners.forEach((callback) => callback());
});
window.addEventListener("appinstalled", () => {
    offer = null;
    listeners.forEach((callback) => callback());
});

export function register() {
    if (!("serviceWorker" in navigator) || !window.isSecureContext) return;
    try {
        let url = "/sw.js";
        // The room page only allows this one Trusted Types policy, and it can
        // produce nothing but the address of our own worker.
        if (window.trustedTypes) {
            const policy = window.trustedTypes.createPolicy("andarun-sw", {
                createScriptURL: (value) => {
                    if (value !== "/sw.js") throw new TypeError("unexpected worker address");
                    return value;
                },
            });
            url = policy.createScriptURL(url);
        }
        navigator.serviceWorker.register(url, { scope: "/" }).catch(() => {});
    } catch { /* an old browser: the site works without it */ }
}
