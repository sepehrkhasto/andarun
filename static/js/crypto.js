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

// ---------- account key: private chats and saved messages ----------
//
// Each account has one P-256 key pair. The private half is locked with a key from
// PBKDF2(passphrase) and stored on the server only in that locked form, so it
// works on every device and the server cannot open it. A private chat uses a key
// both people get on their own (my private key with their public key, run through
// HKDF); saved messages use my private key with my own public key.

const CURVE = { name: "ECDH", namedCurve: "P-256" };

export async function createAccountKey(passphrase) {
    const pair = await crypto.subtle.generateKey(CURVE, true, ["deriveBits"]);
    const publicKey = new Uint8Array(await crypto.subtle.exportKey("raw", pair.publicKey));
    const pkcs8 = new Uint8Array(await crypto.subtle.exportKey("pkcs8", pair.privateKey));
    const salt = toB64(randomBytes(16));
    const wrap = await deriveKey(passphrase, salt, PBKDF2_ITERATIONS);
    const sealed = await seal(wrap, pkcs8, aad("account-key"));
    return {
        public_key: toB64(publicKey), salt, iterations: PBKDF2_ITERATIONS,
        wrap_iv: sealed.iv, wrapped_private: sealed.ciphertext,
    };
}

// null when the passphrase is wrong
export async function openAccountKey(passphrase, params) {
    try {
        const wrap = await deriveKey(passphrase, params.salt, params.iterations);
        const pkcs8 = await open(wrap, params.wrap_iv, params.wrapped_private, aad("account-key"));
        const priv = await crypto.subtle.importKey("pkcs8", pkcs8, CURVE, false, ["deriveBits"]);
        return { priv, publicKey: params.public_key };
    } catch {
        return null;
    }
}


// ---------- remembering the unlocked account key on this device ----------
//
// The unlocked private key is a non-extractable CryptoKey: JavaScript can use it but never
// read its bytes. IndexedDB can store such an object, so the passphrase is asked once per
// device instead of every visit. Logging out deletes it.

const REMEMBER_DB = "andarun-device";

function rememberDb() {
    return new Promise((resolve, reject) => {
        const request = indexedDB.open(REMEMBER_DB, 1);
        request.onupgradeneeded = () => request.result.createObjectStore("account");
        request.onsuccess = () => resolve(request.result);
        request.onerror = () => reject(request.error);
    });
}

async function rememberRun(mode, work) {
    const db = await rememberDb();
    try {
        return await new Promise((resolve, reject) => {
            const tx = db.transaction("account", mode);
            const out = work(tx.objectStore("account"));
            tx.oncomplete = () => resolve(out && out.result);
            tx.onerror = () => reject(tx.error);
        });
    } finally {
        db.close();
    }
}

export async function rememberAccount(username, account) {
    try { await rememberRun("readwrite", (store) => store.put({ priv: account.priv, publicKey: account.publicKey }, username)); }
    catch { /* private mode or no IndexedDB: the passphrase is asked next time */ }
}

// The saved key, only if it still matches the public key the server holds.
export async function recallAccount(username, publicKey) {
    try {
        const saved = await rememberRun("readonly", (store) => store.get(username));
        return saved && saved.publicKey === publicKey && saved.priv ? { priv: saved.priv, publicKey } : null;
    } catch { return null; }
}

export async function forgetAccount() {
    try { await rememberRun("readwrite", (store) => store.clear()); } catch { /* nothing saved */ }
}

async function sharedKey(priv, theirPublic, salt, info) {
    const theirs = await crypto.subtle.importKey("raw", fromB64(theirPublic), CURVE, false, []);
    const bits = await crypto.subtle.deriveBits({ name: "ECDH", public: theirs }, priv, 256);
    const material = await crypto.subtle.importKey("raw", bits, "HKDF", false, ["deriveKey"]);
    return crypto.subtle.deriveKey(
        { name: "HKDF", hash: "SHA-256", salt: encoder.encode(salt), info: encoder.encode(info) },
        material, { name: "AES-GCM", length: 256 }, false, ["encrypt", "decrypt"],
    );
}

export function privateChatKey(account, theirPublic) {
    // both sides sort the two public keys, so both get the same salt and the same key
    const [first, second] = [account.publicKey, theirPublic].sort();
    return sharedKey(account.priv, theirPublic, `${first}\n${second}`, `${VERSION} private chat`);
}

export function savedKey(account) {
    return sharedKey(account.priv, account.publicKey, account.publicKey, `${VERSION} saved messages`);
}

// ---------- group keys ----------
//
// A group has no password. Its maker draws 32 random bytes as the group key and locks a
// copy for every member with a key both of them can compute (my private key with their
// public key). The server keeps only the locked copies, each opened with the member's
// own private key. `sender` is who locked it; the opener uses the sender's public key.

export function newGroupKeyBytes() {
    return randomBytes(32);
}

// extractable: the owner needs the bytes to lock the same key for a person who is added later
export function useGroupKey(bytes) {
    return crypto.subtle.importKey("raw", bytes, "AES-GCM", true, ["encrypt", "decrypt"]);
}

function groupWrapKey(account, theirPublic) {
    const [first, second] = [account.publicKey, theirPublic].sort();
    return sharedKey(account.priv, theirPublic, `${first}\n${second}`, `${VERSION} group key`);
}

// the key bytes locked for `username`, whose public key is `theirPublic`
export async function lockGroupKey(account, theirPublic, bytes, username) {
    const wrap = await groupWrapKey(account, theirPublic);
    return seal(wrap, bytes, aad("group-key", username));
}

// the group key for me (`username`), from a copy `senderPublic`'s owner locked; null when it does not open
export async function unlockGroupKey(account, senderPublic, ivB64, ciphertextB64, username) {
    try {
        const wrap = await groupWrapKey(account, senderPublic);
        return await open(wrap, ivB64, ciphertextB64, aad("group-key", username));
    } catch {
        return null;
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
//
// Everything that happens in a room is one of these bodies, so the server
// cannot tell a message from a reaction, an edit or a vote:
//   {t, u, r?, m?}          a text message (r = reply {u,n,x}, m = mentioned names)
//   {k:"q", u, q, o:[...]}  a poll (question and options)
//   {k:"e", u, x, t, m?}    edit of message x
//   {k:"d", u, x}           delete of message x (the server also erases the row)
//   {k:"r", u, x, e, on}    reaction e on message x, on or off
//   {k:"p", u, x, on}       pin or unpin message x
//   {k:"v", u, x, i}        vote for option i of poll x
//   {k:"b", u, a, s:[[name, amount]...], n?, c?}  a bill: total a, shares s, title n, card c
//   {k:"y", u, x, w, on}    person w paid their share of bill x, or not
// "x" is the "u" of the message it is about. Who may do what is decided by
// the browsers from the sender name the server attaches, which GCM covers.
export function newUid() {
    return toB64(randomBytes(12));
}

export function encryptPayload(key, keyId, sender, payload) {
    const body = encoder.encode(JSON.stringify(payload));
    return seal(key, pad(body), aad("msg", String(keyId), sender));
}

// `uid` can be made up front, so the page can show the message at once and
// recognise it again when the server hands it back.
export function encryptMessage(key, keyId, sender, text, reply = null, uid = newUid(), mentions = []) {
    return encryptPayload(key, keyId, sender, textPayload(text, reply, uid, mentions));
}

export function textPayload(text, reply, uid, mentions = []) {
    const payload = { t: text, u: uid };
    if (reply) payload.r = { u: reply.u, n: reply.n, x: reply.x };
    if (mentions.length) payload.m = mentions;
    return payload;
}

const str = (value, max) => typeof value === "string" && value.length <= max;

function cleanMentions(list) {
    if (!Array.isArray(list)) return [];
    return list.filter((name) => str(name, 20)).slice(0, 12);
}

// Opens one message and says what it is. Anything that does not fit the
// shapes above is refused, so a bad body can only ever show up as "broken".
export async function decryptMessage(key, keyId, message) {
    const padded = await open(
        key, message.iv, message.ciphertext, aad("msg", String(keyId), message.sender),
    );
    const data = JSON.parse(decoder.decode(unpad(padded)));
    if (!data || typeof data !== "object" || !str(data.u, 40)) throw new Error("bad message");

    switch (data.k) {
        case undefined: {
            if (typeof data.t !== "string") throw new Error("bad message");
            let reply = null;
            if (data.r && typeof data.r === "object"
                && typeof data.r.u === "string" && typeof data.r.n === "string" && typeof data.r.x === "string") {
                reply = { u: data.r.u, n: data.r.n.slice(0, 40), x: data.r.x.slice(0, 200) };
            }
            return { kind: "text", uid: data.u, text: data.t, reply, mentions: cleanMentions(data.m) };
        }
        case "q":
            if (!str(data.q, 200) || !Array.isArray(data.o) || data.o.length < 2 || data.o.length > 6
                || !data.o.every((o) => typeof o === "string" && o.length >= 1 && o.length <= 100)) throw new Error("bad poll");
            return { kind: "poll", uid: data.u, question: data.q, options: data.o };
        case "e":
            if (!str(data.x, 40) || typeof data.t !== "string") throw new Error("bad edit");
            return { kind: "edit", uid: data.u, target: data.x, text: data.t, mentions: cleanMentions(data.m) };
        case "d":
            if (!str(data.x, 40)) throw new Error("bad delete");
            return { kind: "delete", uid: data.u, target: data.x };
        case "r":
            if (!str(data.x, 40) || !str(data.e, 16) || !data.e || typeof data.on !== "boolean") throw new Error("bad reaction");
            return { kind: "react", uid: data.u, target: data.x, emoji: data.e, on: data.on };
        case "p":
            if (!str(data.x, 40) || typeof data.on !== "boolean") throw new Error("bad pin");
            return { kind: "pin", uid: data.u, target: data.x, on: data.on };
        case "v":
            if (!str(data.x, 40) || !Number.isInteger(data.i) || data.i < 0 || data.i > 5) throw new Error("bad vote");
            return { kind: "vote", uid: data.u, target: data.x, index: data.i };
        case "b": {
            const shares = data.s;
            const ok = Number.isSafeInteger(data.a) && data.a > 0 && data.a <= 100_000_000_000
                && Array.isArray(shares) && shares.length >= 1 && shares.length <= 40
                && shares.every((x) => Array.isArray(x) && x.length === 2 && str(x[0], 20) && x[0]
                    && Number.isSafeInteger(x[1]) && x[1] >= 0)
                && new Set(shares.map((x) => x[0])).size === shares.length
                && shares.reduce((sum, x) => sum + x[1], 0) === data.a
                && (data.n === undefined || str(data.n, 60))
                && (data.c === undefined || (typeof data.c === "string" && /^\d{16}$/.test(data.c)));
            if (!ok) throw new Error("bad bill");
            return { kind: "bill", uid: data.u, total: data.a, shares, title: data.n || "", card: data.c || "" };
        }
        case "y":
            if (!str(data.x, 40) || !str(data.w, 20) || !data.w || typeof data.on !== "boolean") throw new Error("bad paid mark");
            return { kind: "paid", uid: data.u, target: data.x, who: data.w, on: data.on };
        default:
            throw new Error("unknown kind");
    }
}

// Bytes a payload takes after padding, so the page can warn before sending.
export function paddedSize(payload) {
    const body = encoder.encode(JSON.stringify({ ...payload, u: "x".repeat(16) }));
    return Math.ceil((body.length + 4) / PAD_BLOCK) * PAD_BLOCK;
}

// The room photo: raw bytes under the room key. Its length shows roughly how
// detailed the picture is, which is all the server learns.
export function encryptBlob(key, keyId, kind, bytes) {
    return seal(key, bytes, aad(kind, String(keyId)));
}

export function decryptBlob(key, keyId, kind, ivB64, ciphertextB64) {
    return open(key, ivB64, ciphertextB64, aad(kind, String(keyId)));
}
