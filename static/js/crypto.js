// All cryptography of the room happens here, in the browser.
// The server only ever receives what these functions return.
//
//   room key   = PBKDF2-SHA256(room password, salt, 600,000 rounds) -> AES-256-GCM
//   message    = AES-GCM(key, random 96-bit IV, padded JSON, AAD)
//   AAD        = "andarun:v1" + "msg" + key id + sender
//
// The AAD (additional authenticated data) is not secret, but it is covered
// by the GCM tag: if the server shows a message under another sender's
// name or from an older key, decryption fails instead of lying.

const encoder = new TextEncoder();
const decoder = new TextDecoder("utf-8", { fatal: true });

export const PBKDF2_ITERATIONS = 600000;
export const PAD_BLOCK = 256;         // must match PAD_BLOCK in chat/api.py
export const MAX_PADDED = 4096;       // must match MESSAGE_MAX_BYTES in settings.py
export const MIN_ROOM_PASSWORD = 6;
export const SAFE_ROOM_PASSWORD = 16;   // below this, a stolen database could be guessed
const VERSION = "andarun:v1";
const CHECK_TEXT = "andarun room key check v1";
const PASSWORD_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789";   // no look-alikes

export function toB64(bytes) {
    let binary = "";
    for (const byte of bytes) binary += String.fromCharCode(byte);
    return btoa(binary);
}

export function fromB64(text) {
    const binary = atob(text);
    const bytes = new Uint8Array(binary.length);
    for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
    return bytes;
}

export function randomBytes(length) {
    return crypto.getRandomValues(new Uint8Array(length));
}

// 25 characters from a 31-letter alphabet: about 124 bits, far beyond
// what anyone can guess offline even with a stolen database.
export function generateRoomPassword() {
    const out = [];
    // rejection sampling: 248 = 8 * 31, so every letter is equally likely
    while (out.length < 25) {
        for (const byte of randomBytes(32)) {
            if (byte < 248 && out.length < 25) out.push(PASSWORD_ALPHABET[byte % 31]);
        }
    }
    return out.join("").match(/.{5}/g).join("-");
}

function aad(...parts) {
    // usernames cannot contain a newline, so the parts cannot be confused
    return encoder.encode([VERSION, ...parts].join("\n"));
}

export async function deriveKey(password, saltB64, iterations) {
    const material = await crypto.subtle.importKey(
        "raw", encoder.encode(password.normalize("NFC")), "PBKDF2", false, ["deriveKey"],
    );
    return crypto.subtle.deriveKey(
        { name: "PBKDF2", hash: "SHA-256", salt: fromB64(saltB64), iterations },
        material,
        { name: "AES-GCM", length: 256 },
        false,                      // not extractable: page code cannot read the key bytes
        ["encrypt", "decrypt"],
    );
}

async function seal(key, plaintext, additionalData) {
    const iv = randomBytes(12);
    const ciphertext = await crypto.subtle.encrypt(
        { name: "AES-GCM", iv, additionalData }, key, plaintext,
    );
    return { iv: toB64(iv), ciphertext: toB64(new Uint8Array(ciphertext)) };
}

async function open(key, ivB64, ciphertextB64, additionalData) {
    const plaintext = await crypto.subtle.decrypt(
        { name: "AES-GCM", iv: fromB64(ivB64), additionalData }, key, fromB64(ciphertextB64),
    );
    return new Uint8Array(plaintext);
}

// Room key check: a fixed text encrypted with the key, so a wrong
// password is detected before anything else is decrypted.
export function makeCheck(key) {
    return seal(key, encoder.encode(CHECK_TEXT), aad("check"));
}

export async function verifyCheck(key, ivB64, ciphertextB64) {
    try {
        const text = decoder.decode(await open(key, ivB64, ciphertextB64, aad("check")));
        return text === CHECK_TEXT;
    } catch {
        return false;
    }
}

// Padding: 4-byte length, the data, then zeros up to a multiple of 256.
export function pad(data) {
    const total = Math.ceil((data.length + 4) / PAD_BLOCK) * PAD_BLOCK;
    if (total > MAX_PADDED) throw new RangeError("message too long");
    const out = new Uint8Array(total);
    new DataView(out.buffer).setUint32(0, data.length);
    out.set(data, 4);
    return out;
}

export function unpad(padded) {
    if (padded.length < PAD_BLOCK || padded.length % PAD_BLOCK !== 0) throw new Error("bad padding");
    const length = new DataView(padded.buffer, padded.byteOffset).getUint32(0);
    if (length > padded.length - 4) throw new Error("bad padding");
    for (let i = 4 + length; i < padded.length; i++) {
        if (padded[i] !== 0) throw new Error("bad padding");
    }
    return padded.subarray(4, 4 + length);
}

// "u" is a random id inside the encrypted body. The server cannot see it,
// so if it replays an old message under a new id, the browser notices.
// `reply` is optional: { u, n, x } = id, sender and a short excerpt of the
// message being answered. It travels inside the encrypted body, so the
// server cannot tell which message a reply belongs to.
export function newUid() {
    return toB64(randomBytes(12));
}

// `uid` can be made up front, so the page can show the message at once and
// recognise it again when the server hands it back.
export function encryptMessage(key, keyId, sender, text, reply = null, uid = newUid()) {
    const payload = { t: text, u: uid };
    if (reply) payload.r = { u: reply.u, n: reply.n, x: reply.x };
    const body = encoder.encode(JSON.stringify(payload));
    return seal(key, pad(body), aad("msg", String(keyId), sender));
}

export async function decryptMessage(key, keyId, message) {
    const padded = await open(
        key, message.iv, message.ciphertext, aad("msg", String(keyId), message.sender),
    );
    const data = JSON.parse(decoder.decode(unpad(padded)));
    if (typeof data.t !== "string" || typeof data.u !== "string") throw new Error("bad message");
    let reply = null;
    if (data.r && typeof data.r === "object"
        && typeof data.r.u === "string" && typeof data.r.n === "string" && typeof data.r.x === "string") {
        reply = { u: data.r.u, n: data.r.n.slice(0, 40), x: data.r.x.slice(0, 200) };
    }
    return { text: data.t, uid: data.u, reply };
}

// Bytes a text takes after padding, so the page can warn before sending.
export function paddedSize(text, reply = null) {
    const payload = { t: text, u: "x".repeat(16) };
    if (reply) payload.r = { u: reply.u, n: reply.n, x: reply.x };
    const body = encoder.encode(JSON.stringify(payload));
    return Math.ceil((body.length + 4) / PAD_BLOCK) * PAD_BLOCK;
}
