// The chat page: a list of rooms, and inside a room the messages.
// Everything readable is decrypted here, in the browser.
//
// Safety rules for this file:
//   * text from the server or from messages is shown with textContent only,
//     never innerHTML (the page also runs under Trusted Types, which would
//     refuse it), so a message can never run as code;
//   * room keys live only in this page's memory: reload, lock or 15 minutes
//     without activity and they are gone;
//   * nothing about who is online, who read what or who is typing is sent
//     anywhere: the server learns only "this user fetched/sent ciphertext";
//   * reactions, edits, pins, votes and deletes are ordinary encrypted
//     messages, so the server cannot tell them from text.
import * as box from "./crypto.js";
import * as notify from "./notify.js";
import * as pwa from "./pwa.js";

const app = document.getElementById("app");
const ME = app.dataset.username;
const IS_STAFF = app.dataset.staff === "1";
const URLS = {
    rooms: app.dataset.roomsUrl,
    me: app.dataset.meUrl,
    owner: app.dataset.ownerUrl,
};
const CSRF = document.querySelector('meta[name="csrf-token"]').content;

const POLL_VISIBLE_MS = 2000;
const POLL_ACTIVE_MS = 1200;           // while the room is busy (a message was sent or arrived lately)
const ACTIVE_WINDOW_MS = 30 * 1000;
const SEND_RETRY_MS = [2000, 6000];    // automatic retries of a send that failed, then the person decides
const POLL_HIDDEN_MS = 20000;
const ROOMS_VISIBLE_MS = 8000;
const ROOMS_HIDDEN_MS = 30000;
const MAX_BACKOFF_MS = 60000;
const IDLE_LOCK_MS = 15 * 60 * 1000;
const GROUP_GAP_MS = 5 * 60 * 1000;
const HISTORY_PAGE = 50;     // messages loaded when the room opens, and per "older" click
const EXCERPT = 100;
const SEARCH_LOAD_LIMIT = 3000;
const PHOTO_SIDE = 256;
const PHOTO_MAX_BYTES = 40000;
const QUICK_REACTIONS = ["👍", "❤️", "😂", "😮", "😢", "🙏"];
const TITLE = document.title;
const HEX = /^#[0-9a-fA-F]{6}$/;

const $ = (id) => document.getElementById(id);
const TOUCH = window.matchMedia("(pointer: coarse)").matches;
const MOBILE = window.matchMedia("(max-width: 820px)");
const nf = new Intl.NumberFormat("fa-IR");

const roomUrl = (id, part) => `${URLS.rooms}${id}/${part}/`;

const keys = new Map();        // room id -> { key, keyId } for rooms unlocked in this page
const photos = new Map();      // room id -> { tag, url } decrypted room photos
const colors = new Map();      // username -> "#rrggbb" (cosmetic, from the server)
const known = new Map();       // room id -> last message id seen in the last rooms poll
let rooms = [];                // the chat list
let gateRoom = null;           // the room shown in the gate
let state = null;              // { room, key, keyId, ... } while a room is open
let pollTimer = null;
let roomsTimer = null;
let backoff = 0;
let activeUntil = 0;
let polling = null;
let pollAgain = false;
let idleTimer = null;
let replyTo = null;            // { u, n, x } while answering a message
let editing = null;            // the message model being edited
let ownerData = null;          // last answer of /api/owner/
const modelOf = new WeakMap(); // message <li> -> model

colors.set(ME, app.dataset.color || "");

function loadSeen() {
    try { return new Map(Object.entries(JSON.parse(localStorage.getItem("andarun:seen") || "{}")).map(([k, v]) => [Number(k), v])); } catch { return new Map(); }
}
const lastSeen = loadSeen();   // room id -> last message id the person has seen (just numbers, no content)
function saveSeen() {
    try { localStorage.setItem("andarun:seen", JSON.stringify(Object.fromEntries(lastSeen))); } catch { /* private mode */ }
}

// ---------- tiny DOM helpers (no innerHTML anywhere) ----------

const SVG_NS = "http://www.w3.org/2000/svg";

function icon(name, extra = "") {
    const svg = document.createElementNS(SVG_NS, "svg");
    svg.setAttribute("class", `icon ${extra}`.trim());
    svg.setAttribute("aria-hidden", "true");
    const use = document.createElementNS(SVG_NS, "use");
    use.setAttribute("href", `#i-${name}`);
    svg.append(use);
    return svg;
}

function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
}

function iconButton(name, label, onClick) {
    const button = el("button", "icon-btn");
    button.type = "button";
    button.setAttribute("aria-label", label);
    button.append(icon(name));
    button.addEventListener("click", onClick);
    return button;
}

function textButton(label, onClick) {
    const button = el("button", "text-btn", label);
    button.type = "button";
    button.addEventListener("click", onClick);
    return button;
}

function avatarClass(name) {
    let hash = 0;
    for (const ch of name) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
    return `av-${hash % 6}`;
}

// black or white, whichever reads better on this colour
function inkOn(hex) {
    const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
        .map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
    return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.4 ? "#10171d" : "#ffffff";
}

function paintAvatar(node, name) {
    const hex = colors.get(name);
    node.dataset.user = name;
    for (const cls of [...node.classList]) if (cls.startsWith("av-")) node.classList.remove(cls);
    if (hex && HEX.test(hex)) {
        node.style.background = hex;
        node.style.color = inkOn(hex);
    } else {
        node.style.removeProperty("background");
        node.style.removeProperty("color");
        node.classList.add(avatarClass(name));
    }
}

function paintName(node, name) {
    const hex = colors.get(name);
    node.dataset.user = name;
    for (const cls of [...node.classList]) if (cls.startsWith("av-")) node.classList.remove(cls);
    if (hex && HEX.test(hex)) {
        node.style.color = `color-mix(in srgb, ${hex} 70%, var(--ink))`;
    } else {
        node.style.removeProperty("color");
        node.classList.add(avatarClass(name));
    }
}

function makeAvatar(name, small = false) {
    const node = el("span", `avatar ${small ? "sm" : ""}`.trim(), name.charAt(0));
    node.setAttribute("aria-hidden", "true");
    paintAvatar(node, name);
    return node;
}

// after the colours changed, repaint what is already on the page
function repaint() {
    for (const node of document.querySelectorAll(".avatar[data-user]")) paintAvatar(node, node.dataset.user);
    for (const node of document.querySelectorAll(".msg-name[data-user]")) paintName(node, node.dataset.user);
}

// a room mark: the room photo if this page has it, else the app's mark
function setMark(node, url) {
    if (url) {
        const image = el("img", "mark-img");
        image.alt = "";
        image.src = url;
        node.replaceChildren(image);
    } else {
        node.replaceChildren(icon("mark"));
    }
}

// ---------- toasts and status ----------

function toast(text, kind = "info", ms = 3600) {
    const node = el("div", `toast ${kind}`);
    node.append(icon(kind === "error" ? "triangle-alert" : kind === "ok" ? "check" : "info", "sm"), el("span", "", text));
    $("toasts").append(node);
    setTimeout(() => {
        node.classList.add("leaving");
        setTimeout(() => node.remove(), 180);
    }, ms);
}

// In the gate, messages live in the card; elsewhere they are toasts.
function status(text, isError = false) {
    if ($("gate").hidden) {
        if (text) toast(text, isError ? "error" : "info");
        return;
    }
    const node = $("gate-status");
    node.textContent = text;
    node.classList.toggle("error", isError);
}

function setConnection(ok) {
    $("conn").hidden = ok;
}

// ---------- api ----------

class ApiError extends Error {
    constructor(statusCode, message, retryAfter) {
        super(message);
        this.status = statusCode;
        this.retryAfter = retryAfter;
    }
}

async function api(url, { method = "GET", body } = {}) {
    const response = await fetch(url, {
        method,
        credentials: "same-origin",
        cache: "no-store",
        signal: AbortSignal.timeout(15000),   // a hung connection must not stall polling
        headers: {
            "Accept": "application/json",
            ...(body ? { "Content-Type": "application/json", "X-CSRFToken": CSRF } : {}),
        },
        body: body ? JSON.stringify(body) : undefined,
    });
    if (response.status === 401) {
        window.location.assign("/accounts/login/");   // session expired or account disabled
        throw new ApiError(401, "login required");
    }
    let data = null;
    try { data = await response.json(); } catch { /* not JSON */ }
    if (!response.ok) {
        const retry = Number(response.headers.get("Retry-After")) || 0;
        throw new ApiError(response.status, (data && data.error) || "خطای سرور", retry);
    }
    return data;
}

// ---------- dates ----------

const timeFmt = new Intl.DateTimeFormat("fa-IR", { hour: "2-digit", minute: "2-digit" });
const dayFmt = new Intl.DateTimeFormat("fa-IR", { weekday: "long", day: "numeric", month: "long" });

function dayKey(date) {
    return `${date.getFullYear()}-${date.getMonth()}-${date.getDate()}`;
}

function dayLabel(date) {
    const now = new Date();
    if (dayKey(date) === dayKey(now)) return "امروز";
    const yesterday = new Date(now);
    yesterday.setDate(now.getDate() - 1);
    if (dayKey(date) === dayKey(yesterday)) return "دیروز";
    return dayFmt.format(date);
}

// ---------- screens ----------

function show(name) {
    for (const id of ["boot", "home", "gate", "room"]) $(id).hidden = id !== name;
}

function gateShow(name) {
    for (const id of ["gate-loading", "setup", "waiting", "unlock"]) $(id).hidden = id !== name;
    if (name !== "setup") $("key-form").hidden = true;
}

// The room-password form is only for the owner (the server refuses everyone
// else anyway); it moves between the setup screen and the settings panel.
function placeKeyForm(slotId) {
    const form = $("key-form");
    $(slotId).append(form);
    form.hidden = false;
}

function roomName(room) {
    return room ? room.name : "";
}

// ---------- the chat list ----------

let roomListSig = null;

function renderRoomList() {
    const list = $("room-list");
    $("home-empty").hidden = rooms.length > 0;
    const sig = rooms.map((room) => [room.id, room.name, room.has_key, keys.has(room.id),
        room.last_id > (lastSeen.get(room.id) ?? 0), photos.get(room.id)?.url ?? ""].join("|")).join("\n");
    if (sig === roomListSig) return;          // nothing visible changed: leave the list (and its hover/focus) alone
    list.classList.toggle("enter", roomListSig === null);   // the entrance plays once per visit, not at every poll
    roomListSig = sig;
    list.replaceChildren(...rooms.map((room) => {
        const item = el("li");
        const button = el("button", "room-item");
        button.type = "button";
        const mark = el("span", "room-mark");
        setMark(mark, photos.get(room.id)?.url);
        const text = el("span", "room-item-text");
        text.append(el("strong", "", room.name));
        const unlocked = keys.has(room.id);
        text.append(el("span", "room-item-sub",
            !room.has_key ? "رمز هنوز تعیین نشده" : unlocked ? "باز" : "قفل"));
        button.append(mark, text);
        if (room.last_id > (lastSeen.get(room.id) ?? 0)) {
            const dot = el("span", "dot", "جدید");
            button.append(dot);
        }
        button.append(icon(unlocked ? "lock-open" : "lock", "sm lockmark"));
        button.addEventListener("click", () => openRoom(room.id));
        item.append(button);
        return item;
    }));
}

async function refreshRooms() {
    const data = await api(URLS.rooms);
    rooms = data.rooms;
    if (!$("home").hidden) renderRoomList();
    return rooms;
}

function scheduleRooms() {
    clearTimeout(roomsTimer);
    roomsTimer = setTimeout(pollRooms, document.hidden ? ROOMS_HIDDEN_MS : ROOMS_VISIBLE_MS);
}

// Looks at the whole list now and then: a dot for rooms with something new,
// and a notification when another room (or this page in the background) has news.
async function pollRooms() {
    try {
        const before = new Map(known);
        await refreshRooms();
        let fresh = false;
        for (const room of rooms) {
            const was = before.get(room.id);
            if (was !== undefined && room.last_id > was && !(state && state.room.id === room.id)) fresh = true;
            known.set(room.id, room.last_id);
        }
        if (fresh) notify.show("message");
        // a room that was removed or taken away from this member
        if (state && !rooms.some((r) => r.id === state.room.id)) {
            leaveRoom();
            showHome();
            toast("این چت‌روم دیگه در دسترس نیست.", "info");
        } else if (state) {
            // a new name or photo from the owner shows up without waiting for the slow settings check
            const row = rooms.find((r) => r.id === state.room.id);
            if (row && (row.name !== state.room.name || row.photo_tag !== (photos.get(row.id)?.tag ?? "") && row.photo_tag !== state.badPhoto)) {
                clearTimeout(state.settingsTimer);
                loadSettings();
            }
        }
    } catch { /* the next round tries again */ }
    scheduleRooms();
}

function showHome() {
    roomListSig = null;
    clearTimeout(pollTimer);
    show("home");
    document.title = TITLE;
    renderRoomList();
    refreshRooms().catch(() => {});
    scheduleRooms();
}

async function boot() {
    show("boot");
    try {
        await refreshRooms();
    } catch {
        $("boot-text").textContent = "اتصال به سرور برقرار نشد. صفحه رو دوباره باز کن.";
        return;
    }
    for (const room of rooms) known.set(room.id, room.last_id);
    showHome();
}

// ---------- locking ----------

function lock(reason) {
    closeSheets();
    leaveRoom();
    keys.clear();                              // every key leaves the page
    photos.clear();
    clearTimeout(idleTimer);
    $("invite-code").textContent = "";         // a fresh invite code must not outlive the unlocked room
    $("invite-fresh").hidden = true;
    ownerData = null;
    showHome();
    if (reason) toast(reason, "info", 5000);
}

function resetIdle() {
    if (!keys.size) return;
    clearTimeout(idleTimer);
    idleTimer = setTimeout(() => lock("چون مدتی کاری نکردی، چت‌روم‌ها قفل شدن."), IDLE_LOCK_MS);
}
for (const event of ["keydown", "pointerdown", "touchstart"]) {
    document.addEventListener(event, resetIdle, { passive: true });
}

// ---------- the gate: password of one room ----------

async function openRoom(id) {
    const room = rooms.find((r) => r.id === id);
    if (!room) return;
    gateRoom = room;
    if (keys.has(id)) {
        enterRoom(room);
        return;
    }
    for (const node of document.querySelectorAll(".gate-room")) node.textContent = `«${room.name}»`;
    status("");
    show("gate");
    $("gate-loading-text").textContent = "در حال اتصال…";
    gateShow("gate-loading");
    $("gate-loading").hidden = false;
    let key;
    try {
        key = await api(roomUrl(id, "key"));
    } catch {
        gateShow("waiting");
        status("اتصال به سرور برقرار نشد.", true);
        return;
    }
    $("gate-loading").hidden = true;
    if (key.key_id === null) {
        gateShow(IS_STAFF ? "setup" : "waiting");
        if (IS_STAFF) placeKeyForm("setup");
        return;
    }
    gateShow("unlock");
    if (!TOUCH) $("unlock-password").focus();
}

$("gate-back").addEventListener("click", () => { status(""); showHome(); });

$("unlock").addEventListener("submit", async (event) => {
    event.preventDefault();
    const room = gateRoom;
    if (!room) return;
    const input = $("unlock-password");
    const button = event.submitter;
    button.disabled = true;
    button.classList.add("busy");
    status("");
    // on a fast phone the key is ready in a blink; the loader only shows if it is not
    const slow = setTimeout(() => {
        $("gate-loading-text").textContent = "در حال ساخت کلید… (چند ثانیه طول می‌کشه)";
        gateShow("gate-loading");
        $("gate-loading").hidden = false;
    }, 300);
    let opened = false;
    try {
        const params = await api(roomUrl(room.id, "key"));
        if (params.key_id === null) throw new Error("رمز چت‌روم هنوز تعیین نشده.");
        const key = await box.deriveKey(input.value, params.salt, params.iterations);
        if (!(await box.verifyCheck(key, params.check_iv, params.check_ciphertext))) {
            status("رمز چت‌روم اشتباهه.", true);
            return;
        }
        input.value = "";
        status("");
        keys.set(room.id, { key, keyId: params.key_id });
        opened = true;
        resetIdle();
        enterRoom(room);
    } catch (error) {
        status(error.message, true);
    } finally {
        clearTimeout(slow);
        if (!opened) {
            gateShow("unlock");
            if (!TOUCH) input.focus();
        }
        button.disabled = false;
        button.classList.remove("busy");
    }
});

$("lock-button").addEventListener("click", () => lock("چت‌روم‌ها قفل شدن."));
$("lock-button-2").addEventListener("click", () => lock("چت‌روم‌ها قفل شدن."));
$("lock-button-3").addEventListener("click", () => lock("چت‌روم‌ها قفل شدن."));
$("room-back").addEventListener("click", () => { leaveRoom(); showHome(); });

for (const button of document.querySelectorAll("[data-reveal]")) {
    button.addEventListener("click", () => {
        const input = $(button.dataset.reveal);
        const reveal = input.type === "password";
        input.type = reveal ? "text" : "password";
        button.querySelector("use").setAttribute("href", reveal ? "#i-eye-off" : "#i-eye");
        button.setAttribute("aria-label", reveal ? "پنهان کردن رمز" : "نمایش رمز");
    });
}

// the room's password changed (by the owner): forget the key and ask again
function keyChanged(roomId, message) {
    keys.delete(roomId);
    photos.delete(roomId);
    leaveRoom();
    refreshRooms().catch(() => {}).then(() => {
        if (rooms.some((r) => r.id === roomId)) {
            openRoom(roomId).then(() => status(message, true));
        } else {
            showHome();
        }
    });
}

// ---------- entering and leaving a room ----------

function enterRoom(room) {
    const held = keys.get(room.id);
    state = {
        room: { ...room }, key: held.key, keyId: held.keyId,
        lastId: 0, loaded: false, entries: [], hasOlder: false, loadingOlder: false,
        models: new Map(), order: [], uids: new Set(), inflight: new Map(),
        members: new Map(), tail: null, unread: 0, unreadLine: null,
        pending: new Map(), queue: Promise.resolve(),
        roster: [], pinCursor: 0, settingsTimer: null,
    };
    gateRoom = null;
    $("messages").removeAttribute("aria-live");
    $("messages").replaceChildren(...skeletons());
    $("head-name").textContent = room.name;
    $("rail-room-name").textContent = room.name;
    $("sheet-room-name").textContent = room.name;
    $("room-name-input").value = room.name;
    $("pin-bar").hidden = true;
    applyMarks();
    renderMembers();
    show("room");
    if (IS_STAFF) placeKeyForm("key-slot");
    resetIdle();
    loadSettings();
    loadPhoto();
    poll();
    scheduleRooms();
    if (!TOUCH) $("compose-text").focus();   // on phones, do not pop the keyboard up
}

function leaveRoom() {
    const current = state;
    if (current) {
        lastSeen.set(current.room.id, current.lastId);
        known.set(current.room.id, current.lastId);
        saveSeen();
        clearTimeout(current.settingsTimer);
    }
    state = null;
    clearTimeout(pollTimer);
    polling = null;
    pollAgain = false;
    backoff = 0;
    $("messages").replaceChildren();          // decrypted text leaves the page
    $("members").replaceChildren();
    $("members-sheet").replaceChildren();
    $("compose-text").value = "";
    $("room-members").replaceChildren();
    $("people").replaceChildren();
    $("invites").replaceChildren();
    cancelReply();
    cancelEdit();
    closeEmoji();
    closeCtx();
    closePicker();
    closeSearch();
    closeMentions();
    closeDrawer();
    closeSheets();
    document.title = TITLE;
    setConnection(true);
}

function applyMarks() {
    if (!state) return;
    const url = photos.get(state.room.id)?.url;
    setMark($("rail-mark"), url);
    setMark($("head-mark"), url);
    setMark($("sheet-mark"), url);
}

// ---------- room settings, photo ----------

async function loadSettings() {
    const current = state;
    if (!current) return;
    try {
        const data = await api(roomUrl(current.room.id, "settings"));
        if (state !== current) return;
        current.room.name = data.name;
        $("head-name").textContent = data.name;
        $("rail-room-name").textContent = data.name;
        $("sheet-room-name").textContent = data.name;
        current.roster = data.members;
        for (const member of data.members) colors.set(member.username, member.color || "");
        const value = data.retention_days === null ? "" : String(data.retention_days);
        for (const input of $("retention").querySelectorAll("input")) {
            input.checked = input.value === value;
            input.disabled = !data.can_edit;
        }
        $("retention-text").textContent = data.retention_days === null
            ? "پیام‌ها پاک نمی‌شن"
            : `پیام‌ها بعد از ${nf.format(data.retention_days)} روز پاک می‌شن`;
        $("owner-panel").hidden = !data.can_edit;
        if (document.activeElement !== $("room-name-input")) $("room-name-input").value = data.name;
        if ((photos.get(current.room.id)?.tag ?? "") !== data.photo_tag) loadPhoto();
        renderMembers();
        repaint();
        refreshCurrentMessages(current);
    } catch {
        // not critical: the chat works without it
    }
    if (state === current) current.settingsTimer = setTimeout(loadSettings, 60000);
}

function sniffImage(bytes) {
    if (bytes[0] === 0xff && bytes[1] === 0xd8) return "image/jpeg";
    if (bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4e) return "image/png";
    if (bytes[0] === 0x52 && bytes[1] === 0x49 && bytes[2] === 0x46 && bytes[8] === 0x57) return "image/webp";
    return null;                  // anything else (an SVG, say) is never shown
}

async function loadPhoto() {
    const current = state;
    if (!current) return;
    let tag = "";
    try {
        const data = await api(roomUrl(current.room.id, "photo"));
        if (state !== current) return;
        tag = data.iv || "";
        if (data.key_id === null || !data.ciphertext) {
            photos.delete(current.room.id);
        } else if (data.key_id === current.keyId) {
            const bytes = await box.decryptBlob(current.key, current.keyId, "photo", data.iv, data.ciphertext);
            const type = sniffImage(bytes);
            if (!type) { current.badPhoto = tag; return; }
            photos.set(current.room.id, { tag: data.iv, url: `data:${type};base64,${box.toB64(bytes)}` });
        }
        applyMarks();
    } catch { if (tag) current.badPhoto = tag; /* the photo is decoration; skip it */ }
}

// ---------- polling ----------

function schedule(ms) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(poll, ms);
}

function busy() {
    activeUntil = Date.now() + ACTIVE_WINDOW_MS;
}

// One poll at a time. A request for another one while one is running is
// remembered and run right after, so two polls never read the same range.
function poll() {
    if (!state) return Promise.resolve();
    if (polling) {
        pollAgain = true;
        return polling;
    }
    polling = runPoll().finally(() => {
        polling = null;
        if (pollAgain) {
            pollAgain = false;
            schedule(0);
        }
    });
    return polling;
}

async function runPoll() {
    const current = state;
    try {
        if (!current.loaded) await loadLatest(current);
        let more = current.loaded;
        while (more && state === current) {
            const data = await api(`${roomUrl(current.room.id, "messages")}?after=${current.lastId}`);
            if (data.key_id !== current.keyId) {
                keyChanged(current.room.id, "رمز چت‌روم عوض شده. رمز جدید رو از مدیر گروه بگیر.");
                return;
            }
            // decrypt the whole batch at once, then draw it in order
            const opened = await Promise.all(data.messages.map((m) => open(current, m)));
            if (state !== current) return;
            let others = false;
            data.messages.forEach((message, i) => {
                if (handleRow(current, message, opened[i])) others = true;
                current.lastId = message.id;
            });
            if (data.messages.length) {
                renderMembers();
                renderPins(current);
                if (others) busy();
            }
            more = data.has_more;
        }
        if (state === current) {
            backoff = 0;
            setConnection(true);
        }
    } catch (error) {
        backoff = Math.min(MAX_BACKOFF_MS, Math.max(5000, backoff * 2, (error.retryAfter || 0) * 1000));
        if (state === current) setConnection(false);
    }
    if (state === current) {
        schedule(backoff || (document.hidden ? POLL_HIDDEN_MS : Date.now() < activeUntil ? POLL_ACTIVE_MS : POLL_VISIBLE_MS));
    }
}

document.addEventListener("visibilitychange", () => {
    if (state && !document.hidden && !backoff) schedule(0);
    if (!document.hidden) markRead();
    if (keys.size || !$("home").hidden) scheduleRooms();
});

async function open(current, message) {
    try {
        return { opened: await box.decryptMessage(current.key, current.keyId, message) };
    } catch {
        return { failed: true };
    }
}

// ---------- the model: what the messages add up to ----------
//
// Text messages and polls become "models". Reactions, edits, pins, votes and
// deletes are applied to the model of the message they name. This is a pure
// function of the rows fetched so far, in order, so drawing everything again
// always gives the same picture.

const BROKEN_TEXT = "این پیام باز نمی‌شه (دست‌کم دست‌کاری شده یا با کلید دیگه‌ای رمز شده).";
const REPLAY_TEXT = "این پیام تکراریه و از طرف سرور دوباره فرستاده شده.";

function newModel(message, p) {
    return {
        uid: p.uid, kind: p.kind, message, text: p.text ?? "", reply: p.reply ?? null, mentions: p.mentions ?? [],
        poll: p.kind === "poll" ? { question: p.question, options: p.options } : null,
        edited: false, deleted: false, pinned: false, pinAt: 0,
        reactions: new Map(), votes: new Map(),
        node: null, grouped: false, broken: "", confirmed: false,
    };
}

function applyOp(current, sender, op, rowId) {
    const target = current.models.get(op.target);
    if (!target || target.broken) return {};
    switch (op.kind) {
        case "edit":
            if (target.kind === "text" && !target.deleted && target.message.sender === sender) {
                target.text = op.text;
                target.mentions = op.mentions;
                target.edited = true;
                return { changed: target };
            }
            return {};
        case "delete":
            if (target.message.sender === sender && !target.deleted) {
                target.deleted = true;
                return { deleted: target };
            }
            return {};
        case "react": {
            if (target.deleted) return {};
            let set = target.reactions.get(op.emoji);
            if (op.on) {
                if (!set) target.reactions.set(op.emoji, (set = new Set()));
                set.add(sender);
            } else if (set) {
                set.delete(sender);
                if (!set.size) target.reactions.delete(op.emoji);
            }
            return { changed: target };
        }
        case "pin":
            if (target.deleted) return {};
            target.pinned = op.on;
            target.pinAt = rowId;
            return { changed: target };
        case "vote":
            if (target.kind === "poll" && !target.deleted && op.index < target.poll.options.length) {
                target.votes.set(sender, op.index);
                return { changed: target };
            }
            return {};
        default:
            return {};
    }
}

function ingest(current, message, result) {
    if (result.failed) {
        const model = newModel(message, { uid: `broken-${message.id}`, kind: "text" });
        model.broken = BROKEN_TEXT;
        current.order.push(model);
        return { created: model };
    }
    const p = result.opened;
    const isMessage = p.kind === "text" || p.kind === "poll";
    if (current.uids.has(p.uid)) {
        if (!isMessage) return {};
        const model = newModel(message, { uid: `replay-${message.id}`, kind: "text" });
        model.broken = REPLAY_TEXT;
        current.order.push(model);
        return { created: model };
    }
    current.uids.add(p.uid);
    if (isMessage) {
        const model = newModel(message, p);
        current.models.set(p.uid, model);
        current.order.push(model);
        // our own message coming back from the server: the bubble that was shown
        // while it travelled is replaced by the real one, without a second animation
        const sent = current.pending.get(p.uid);
        if (sent) {
            sent.node.remove();
            current.pending.delete(p.uid);
            model.confirmed = true;
        }
        noteMember(current, message.sender, new Date(message.created_at));
        return { created: model };
    }
    current.inflight.delete(p.uid);
    return applyOp(current, message.sender, p, message.id);
}

// One new row from the poll. Returns true if it is something from somebody else.
function handleRow(current, message, result) {
    current.entries.push({ message, result });
    const out = ingest(current, message, result);
    const mine = message.sender === ME;
    if (out.created) {
        drawMessage(current, out.created, true);
        if (!mine && !out.created.broken && document.hidden) {
            notify.show(out.created.mentions.includes(ME) ? "mention" : "message");
        }
    } else if (out.deleted) {
        rebuild(current);
    } else if (out.changed) {
        refresh(current, out.changed);
    }
    return !mine;
}

// ---------- drawing ----------

// Messages that are still on their way stay at the very end, so a message
// from somebody else that arrives meanwhile is drawn above them.
function put(list, node) {
    const waiting = state && state.pending.size ? list.querySelector(":scope > .msg.pending") : null;
    if (waiting) list.insertBefore(node, waiting);
    else list.append(node);
}

function skeletons() {
    const wrap = el("li", "skeletons");
    wrap.setAttribute("aria-hidden", "true");
    for (const mine of [false, true, false, false, true]) {
        const row = el("div", `sk-msg${mine ? " mine" : ""}`);
        if (!mine) row.append(el("div", "skeleton sk-avatar"));
        const body = el("div", "sk-body");
        body.append(el("div", "skeleton sk-line"), el("div", "skeleton sk-line short"));
        row.append(body);
        wrap.append(row);
    }
    return [wrap];
}

function emptyState() {
    const box_ = el("li", "empty");
    const mark = el("div", "mark");
    mark.append(icon("message-circle-lock"));
    box_.append(mark, el("strong", "", "هنوز پیامی نیست"), el("p", "", "اولین پیام رو بفرست. فقط اعضای گروه که رمز رو دارن می‌تونن بخونن‌ش."));
    return box_;
}

// The room opens with only the latest messages; older ones come page by
// page, so a room that never deletes anything still opens fast.
async function loadLatest(current) {
    const data = await api(`${roomUrl(current.room.id, "messages")}?tail=${HISTORY_PAGE}`);
    if (data.key_id !== current.keyId) {
        keyChanged(current.room.id, "رمز چت‌روم عوض شده. رمز جدید رو از مدیر گروه بگیر.");
        return;
    }
    const opened = await Promise.all(data.messages.map((m) => open(current, m)));
    if (state !== current) return;
    current.entries = data.messages.map((message, i) => ({ message, result: opened[i] }));
    current.hasOlder = data.has_older;
    current.lastId = data.messages.length ? data.messages[data.messages.length - 1].id : 0;
    rebuild(current);
    current.loaded = true;
    $("messages").setAttribute("aria-live", "polite");
    scrollToEnd(false);
    updateComposeState();
}

// Draw every message again from the decrypted entries. Used for the first
// draw, after older messages were added at the top, and after a delete.
function rebuild(current) {
    const list = $("messages");
    const wasLoaded = current.loaded;
    current.loaded = false;                       // no animations, no unread marker
    current.models = new Map();
    current.order = [];
    current.uids = new Set();
    current.members = new Map();
    current.tail = null;
    current.unreadLine = null;
    for (const entry of current.entries) ingest(current, entry.message, entry.result);
    // changes made here that the server has not handed back yet
    for (const op of current.inflight.values()) applyOp(current, ME, op, current.lastId + 0.5);
    const unsent = [...current.pending.values()].map((entry) => entry.node);
    list.replaceChildren();
    for (const model of current.order) if (!model.deleted) drawMessage(current, model, false);
    current.loaded = wasLoaded;
    if (!list.querySelector(".msg")) list.append(emptyState());
    if (current.hasOlder) list.prepend(olderButton());
    list.append(...unsent);
    renderMembers();
    renderPins(current);
}

function refreshCurrentMessages(current) {
    // names and colours may have changed: redraw the bubbles in place
    if (state !== current || !current.loaded) return;
    for (const model of current.order) if (model.node && !model.deleted) refresh(current, model);
}

function olderButton() {
    const item = el("li", "older");
    const button = el("button", "btn quiet sm");
    button.type = "button";
    button.append(el("span", "btn-label", "پیام‌های قدیمی‌تر"), el("span", "dots"));
    button.lastChild.setAttribute("aria-hidden", "true");
    button.lastChild.append(el("i"), el("i"), el("i"));
    button.addEventListener("click", () => loadOlder(button));
    item.append(button);
    return item;
}

async function loadOlder(button) {
    const current = state;
    if (!current || current.loadingOlder || !current.hasOlder || !current.entries.length) return false;
    current.loadingOlder = true;
    button?.classList.add("busy");
    try {
        const firstId = current.entries[0].message.id;
        const data = await api(`${roomUrl(current.room.id, "messages")}?before=${firstId}&tail=${HISTORY_PAGE}`);
        if (data.key_id !== current.keyId) {
            keyChanged(current.room.id, "رمز چت‌روم عوض شده. رمز جدید رو از مدیر گروه بگیر.");
            return false;
        }
        const opened = await Promise.all(data.messages.map((m) => open(current, m)));
        if (state !== current) return false;
        const list = $("messages");
        const fromBottom = list.scrollHeight - list.scrollTop;     // keep what the person is reading in place
        current.entries = data.messages.map((message, i) => ({ message, result: opened[i] })).concat(current.entries);
        current.hasOlder = data.has_older;
        rebuild(current);
        list.scrollTo({ top: list.scrollHeight - fromBottom, behavior: "instant" });
        return true;
    } catch {
        toast("پیام‌های قدیمی‌تر بارگذاری نشد.", "error");
        button?.classList.remove("busy");
        return false;
    } finally {
        current.loadingOlder = false;
    }
}

function nearBottom() {
    const list = $("messages");
    return list.scrollHeight - list.scrollTop - list.clientHeight < 80;
}

function scrollToEnd(smooth = true) {
    const list = $("messages");
    list.scrollTo({ top: list.scrollHeight, behavior: smooth ? "smooth" : "instant" });
}

function excerpt(text) {
    return text.length > EXCERPT ? `${text.slice(0, EXCERPT)}…` : text;
}

function shownText(model) {
    return model.kind === "poll" ? model.poll.question : model.text;
}

// the text of a message, with @names that belong to members made into marks
function richText(current, text) {
    const names = new Set(current.roster.map((m) => m.username));
    const out = document.createDocumentFragment();
    let last = 0;
    for (const match of text.matchAll(/@([a-z0-9_]{3,20})/g)) {
        if (!names.has(match[1])) continue;
        if (match.index > last) out.append(text.slice(last, match.index));
        const mark = el("span", `mention${match[1] === ME ? " me" : ""}`, match[0]);
        out.append(mark);
        last = match.index + match[0].length;
    }
    if (last < text.length) out.append(text.slice(last));
    return out;
}

function buildBubble(current, model) {
    const message = model.message;
    const mine = message.sender === ME;
    const bubble = el("div", "bubble");
    if (!mine && !model.grouped) {
        const name = el("span", "msg-name", message.sender);
        paintName(name, message.sender);
        bubble.append(name);
    }
    if (model.broken) {
        const body = el("p", "msg-text");
        body.append(icon("triangle-alert", "sm"), el("span", "", model.broken));
        bubble.append(body);
    } else {
        if (model.reply) {
            const quote = el("button", "quote");
            quote.type = "button";
            quote.append(el("b", "", model.reply.n), el("span", "", model.reply.x));
            quote.addEventListener("click", () => jumpTo(model.reply.u));
            bubble.append(quote);
        }
        if (model.kind === "poll") {
            bubble.append(buildPoll(current, model));
        } else {
            const body = el("p", "msg-text");
            body.dir = "auto";
            body.append(richText(current, model.text));
            bubble.append(body);
        }
    }
    const time = el("time", "msg-time");
    time.dateTime = message.created_at;
    if (model.pinned) time.append(icon("pin", "xs"));
    if (model.edited) time.append(el("span", "", "ویرایش‌شده · "));
    time.append(timeFmt.format(new Date(message.created_at)));
    bubble.append(time);

    if (!model.broken) {
        if (model.reactions.size) bubble.append(buildReactions(current, model));
        const actions = el("div", "msg-actions");
        actions.append(
            iconButton("smile", "واکنش", (event) => openPicker(model, event.currentTarget)),
            iconButton("reply", "پاسخ", () => startReply({ u: model.uid, n: message.sender, x: excerpt(shownText(model)) })),
            iconButton("more", "گزینه‌های بیشتر", (event) => {
                const box_ = event.currentTarget.getBoundingClientRect();
                openCtx(model, box_.left, box_.bottom);
            }),
        );
        bubble.append(actions);
    }
    return bubble;
}

function buildReactions(current, model) {
    const row = el("div", "reactions");
    for (const [emoji, who] of model.reactions) {
        const chip = el("button", `chip${who.has(ME) ? " mine" : ""}`);
        chip.type = "button";
        chip.append(el("span", "", emoji), el("span", "n", nf.format(who.size)));
        chip.title = [...who].join("، ");
        chip.setAttribute("aria-label", `${emoji} ${who.size}`);
        chip.addEventListener("click", () => react(model, emoji, !who.has(ME)));
        row.append(chip);
    }
    return row;
}

function buildPoll(current, model) {
    const box_ = el("div", "poll");
    const total = model.votes.size;
    const counts = model.poll.options.map(() => []);
    for (const [name, index] of model.votes) counts[index]?.push(name);
    const mine = model.votes.get(ME);
    box_.append(el("strong", "poll-q", model.poll.question));
    model.poll.options.forEach((label, index) => {
        const button = el("button", `poll-opt${mine === index ? " picked" : ""}`);
        button.type = "button";
        const bar = el("span", "poll-bar");
        bar.style.width = `${total ? Math.round((counts[index].length / total) * 100) : 0}%`;
        button.append(bar, el("span", "poll-label", label), el("span", "poll-n", nf.format(counts[index].length)));
        button.title = counts[index].join("، ");
        button.addEventListener("click", () => vote(model, index));
        box_.append(button);
    });
    box_.append(el("span", "poll-total", total ? `${nf.format(total)} رأی` : "هنوز رأیی نیست"));
    return box_;
}

function drawMessage(current, model, live) {
    const list = $("messages");
    const message = model.message;
    // These lookups and the scroll measurement are only needed for a live
    // message. Doing them for each of 1,000 redrawn messages forced a layout
    // every time and made "older messages" slower with every click.
    if (live) {
        list.querySelector(".skeletons")?.remove();
        list.querySelector(".empty")?.remove();
    }
    const wasNearBottom = live ? nearBottom() : false;
    const mine = message.sender === ME;
    const when = new Date(message.created_at);

    // day separator
    const tail = current.tail;
    if (!tail || dayKey(tail.when) !== dayKey(when)) put(list, el("li", "day", dayLabel(when)));

    // grouping: same sender, same day, close in time
    const grouped = Boolean(tail && tail.sender === message.sender && dayKey(tail.when) === dayKey(when)
        && when - tail.when < GROUP_GAP_MS && !tail.broken && !model.broken);
    model.grouped = grouped;
    if (grouped) tail.node.classList.remove("last");

    // unread marker: the first message from somebody else that arrives while the person is away
    const away = document.hidden || !wasNearBottom;
    if (live && !mine && away && !current.unreadLine) {
        current.unreadLine = el("li", "unread-line");
        current.unreadLine.append(el("span", "", "پیام‌های جدید"));
        put(list, current.unreadLine);
    }

    const mentioned = !mine && model.mentions.includes(ME);
    const item = el("li", `msg${mine ? " mine" : ""}${grouped ? "" : " first"} last${model.broken ? " broken" : ""}${mentioned ? " mentioned" : ""}${live && !model.confirmed ? " arrive" : ""}`);
    item.dataset.id = String(message.id);
    if (!mine) {
        const side = el("div", "msg-avatar");
        side.append(makeAvatar(message.sender, true));
        item.append(side);
    }
    item.append(buildBubble(current, model));
    item.addEventListener("click", (event) => {
        if (!TOUCH || event.target.closest("button")) return;
        const was = item.classList.contains("active");
        for (const other of list.querySelectorAll(".msg.active")) other.classList.remove("active");
        item.classList.toggle("active", !was);
    });
    put(list, item);
    model.node = item;
    modelOf.set(item, model);

    current.tail = { sender: message.sender, when, node: item, broken: Boolean(model.broken) };

    if (!live) return;
    if (mine || (wasNearBottom && !document.hidden)) {
        scrollToEnd(true);
    } else if (!mine) {
        current.unread += 1;
        updateJump();
    }
}

// a message changed (edit, reaction, pin, vote): redraw just its bubble
function refresh(current, model) {
    if (!model.node || model.deleted) return;
    const wasNear = nearBottom();
    model.node.querySelector(".bubble").replaceWith(buildBubble(current, model));
    model.node.classList.toggle("mentioned", model.message.sender !== ME && model.mentions.includes(ME));
    renderPins(current);
    if (wasNear && current.loaded) scrollToEnd(false);
    if (!$("search-panel").hidden) runSearch();
}

function jumpTo(uid) {
    const target = state && state.models.get(uid)?.node;
    if (!target) {
        toast("پیام اصلی دیگه توی این صفحه نیست.", "info");
        return;
    }
    target.scrollIntoView({ block: "center", behavior: "smooth" });
    target.classList.remove("flash");
    void target.offsetWidth;
    target.classList.add("flash");
}

async function copyText(text) {
    try {
        await navigator.clipboard.writeText(text);
        toast("کپی شد.", "ok", 1800);
    } catch {
        toast("کپی نشد.", "error");
    }
}

// ---------- sending changes (reactions, edits, pins, votes, deletes) ----------

function rawOf(op) {
    switch (op.kind) {
        case "react": return { k: "r", u: op.uid, x: op.target, e: op.emoji, on: op.on };
        case "edit": return { k: "e", u: op.uid, x: op.target, t: op.text, ...(op.mentions?.length ? { m: op.mentions } : {}) };
        case "delete": return { k: "d", u: op.uid, x: op.target };
        case "pin": return { k: "p", u: op.uid, x: op.target, on: op.on };
        case "vote": return { k: "v", u: op.uid, x: op.target, i: op.index };
        case "poll": return { k: "q", u: op.uid, q: op.question, o: op.options };
        default: throw new Error("unknown op");
    }
}

function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
}

// The change shows at once on this page; it is encrypted and sent in the
// background, in order. If it cannot be sent, the page goes back to what the
// server has.
function sendOp(current, op, { local = true, purge = null } = {}) {
    op.uid = box.newUid();
    if (local) {
        current.inflight.set(op.uid, op);
        const out = applyOp(current, ME, op, current.lastId + 0.5);
        if (out.deleted) rebuild(current);
        else if (out.changed) refresh(current, out.changed);
    }
    current.queue = current.queue.then(() => deliverOp(current, op, purge));
}

async function deliverOp(current, op, purge) {
    let sealed = null;
    for (let tries = 0; state === current; tries++) {
        try {
            sealed ??= await box.encryptPayload(current.key, current.keyId, ME, rawOf(op));
            await api(roomUrl(current.room.id, "messages"), {
                method: "POST",
                body: { key_id: current.keyId, ...sealed, ...(purge !== null ? { purge } : {}) },
            });
            busy();
            schedule(0);
            return;
        } catch (error) {
            if (error.status === 409) {
                keyChanged(current.room.id, "رمز چت‌روم عوض شده. رمز جدید رو از مدیر گروه بگیر.");
                return;
            }
            const wait = SEND_RETRY_MS[tries];
            if ((!error.status || error.status >= 500) && wait !== undefined) {
                await sleep(wait);
                continue;
            }
            current.inflight.delete(op.uid);
            if (state === current) {
                toast("ارسال نشد؛ تغییر برگشت داده شد.", "error");
                rebuild(current);
            }
            return;
        }
    }
}

function react(model, emoji, on) {
    if (state) sendOp(state, { kind: "react", target: model.uid, emoji, on });
}

function setPin(model, on) {
    if (state) sendOp(state, { kind: "pin", target: model.uid, on });
}

function vote(model, index) {
    if (state && model.votes.get(ME) !== index) sendOp(state, { kind: "vote", target: model.uid, index });
}

function deleteMessage(model) {
    if (!state) return;
    if (!window.confirm("این پیام برای همه پاک بشه؟")) return;
    sendOp(state, { kind: "delete", target: model.uid }, { purge: model.message.id });
}

// ---------- context menu (right click, or the "..." button) ----------

const ctx = $("ctx");
let ctxTarget = null;

function closeCtx() {
    ctx.hidden = true;
    ctxTarget = null;
}

function openCtx(model, x, y) {
    if (!model || model.broken) return;
    ctxTarget = model;
    const mine = model.message.sender === ME;
    ctx.querySelector('[data-act="edit"]').hidden = !(mine && model.kind === "text");
    ctx.querySelector('[data-act="delete"]').hidden = !mine;
    ctx.querySelector("[data-pin-label]").textContent = model.pinned ? "برداشتن پین" : "پین کردن";
    ctx.hidden = false;
    // keep the menu fully inside the window
    const { width, height } = ctx.getBoundingClientRect();
    ctx.style.left = `${Math.max(8, Math.min(x, window.innerWidth - width - 8))}px`;
    ctx.style.top = `${Math.max(8, Math.min(y, window.innerHeight - height - 8))}px`;
    ctx.querySelector("button:not([hidden])").focus();
}

$("messages").addEventListener("contextmenu", (event) => {
    const item = event.target.closest(".msg");
    const model = item && modelOf.get(item);
    if (!model || model.broken) return;      // broken messages have no actions
    event.preventDefault();
    openCtx(model, event.clientX, event.clientY);
});

ctx.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button || !ctxTarget) return;
    const model = ctxTarget;
    const rect = ctx.getBoundingClientRect();
    closeCtx();
    switch (button.dataset.act) {
        case "react": openPicker(model, { left: rect.left, bottom: rect.top + 8 }); break;
        case "reply": startReply({ u: model.uid, n: model.message.sender, x: excerpt(shownText(model)) }); break;
        case "copy": copyText(shownText(model)); break;
        case "pin": setPin(model, !model.pinned); break;
        case "edit": startEdit(model); break;
        case "delete": deleteMessage(model); break;
        default: break;
    }
});
ctx.addEventListener("keydown", (event) => {
    const buttons = [...ctx.querySelectorAll("button:not([hidden])")];
    const at = buttons.indexOf(document.activeElement);
    if (event.key === "ArrowDown") { event.preventDefault(); buttons[(at + 1) % buttons.length].focus(); }
    if (event.key === "ArrowUp") { event.preventDefault(); buttons[(at - 1 + buttons.length) % buttons.length].focus(); }
});
document.addEventListener("pointerdown", (event) => {
    if (!ctx.hidden && !event.target.closest("#ctx")) closeCtx();
    if (!$("react-picker").hidden && !event.target.closest("#react-picker, .msg-actions, #ctx")) closePicker();
});
document.addEventListener("keydown", (event) => { if (event.key === "Escape") { closeCtx(); closePicker(); } });
window.addEventListener("resize", () => { closeCtx(); closePicker(); });
$("messages").addEventListener("scroll", () => { closeCtx(); closePicker(); }, { passive: true });

// ---------- quick reactions ----------

const picker = $("react-picker");
let pickerTarget = null;

for (const emoji of QUICK_REACTIONS) {
    const button = el("button", "", emoji);
    button.type = "button";
    button.setAttribute("role", "menuitem");
    button.setAttribute("aria-label", emoji);
    button.addEventListener("click", () => {
        const model = pickerTarget;
        closePicker();
        if (model) react(model, emoji, !model.reactions.get(emoji)?.has(ME));
    });
    picker.append(button);
}

function closePicker() {
    picker.hidden = true;
    pickerTarget = null;
}

function openPicker(model, anchor) {
    const rect = anchor.getBoundingClientRect ? anchor.getBoundingClientRect() : anchor;
    pickerTarget = model;
    picker.hidden = false;
    const { width, height } = picker.getBoundingClientRect();
    picker.style.left = `${Math.max(8, Math.min(rect.left, window.innerWidth - width - 8))}px`;
    const above = rect.top !== undefined ? rect.top - height - 6 : rect.bottom - height;
    picker.style.top = `${Math.max(8, Math.min(above < 8 ? (rect.bottom ?? 0) + 6 : above, window.innerHeight - height - 8))}px`;
    picker.querySelector("button").focus();
}

// ---------- unread, jump button ----------

function updateJump() {
    const away = !nearBottom();
    $("jump").hidden = !away;
    const count = $("jump-count");
    count.hidden = !(away && state && state.unread);
    count.textContent = state ? nf.format(state.unread) : "";
    if (document.hidden && state && state.unread) document.title = `(${nf.format(state.unread)}) ${TITLE}`;
}

function markRead() {
    if (!state || document.hidden || !nearBottom()) return;
    state.unread = 0;
    state.unreadLine?.remove();
    state.unreadLine = null;
    document.title = TITLE;
    updateJump();
}

$("messages").addEventListener("scroll", () => { updateJump(); markRead(); }, { passive: true });
$("jump").addEventListener("click", () => scrollToEnd(true));

// ---------- members ----------

function noteMember(current, name, when) {
    const entry = current.members.get(name) || { count: 0, last: when };
    entry.count += 1;
    entry.last = when;
    current.members.set(name, entry);
}

function renderMembers() {
    if (!state) { $("members").replaceChildren(); $("members-sheet").replaceChildren(); return; }
    const names = new Set(state.roster.map((m) => m.username));
    for (const name of state.members.keys()) names.add(name);
    names.add(ME);
    const members = [...names].map((name) => [name, state.members.get(name) || { count: 0, last: null }]);
    members.sort((a, b) => (a[0] === ME ? -1 : b[0] === ME ? 1
        : (b[1].last ?? 0) - (a[1].last ?? 0) || a[0].localeCompare(b[0])));
    const build = () => members.map(([name, info]) => {
        const li = el("li");
        const text = el("div", "member-text");
        text.append(el("span", "member-name", name),
            el("span", "member-meta", info.count ? `${nf.format(info.count)} پیام` : "هنوز پیامی نداده"));
        li.append(makeAvatar(name), text);
        if (name === ME) li.append(el("span", "badge", "تو"));
        return li;
    });
    $("members").replaceChildren(...build());
    if (!$("group-sheet").hidden) $("members-sheet").replaceChildren(...build());
    const count = members.length ? nf.format(members.length) : "";
    $("members-count").textContent = count;
    $("members-count-sheet").textContent = count;
}

$("me-name").textContent = ME;
paintAvatar($("me-avatar"), ME);
$("me-avatar").textContent = ME.charAt(0);
$("sheet-me-name").textContent = ME;
paintAvatar($("sheet-me-avatar"), ME);
$("sheet-me-avatar").textContent = ME.charAt(0);

// ---------- pinned messages ----------

function renderPins(current) {
    const bar = $("pin-bar");
    const pins = [...current.order].filter((m) => m.pinned && !m.deleted).sort((a, b) => b.pinAt - a.pinAt);
    current.pins = pins;
    bar.hidden = pins.length === 0;
    if (!pins.length) return;
    const shown = pins[current.pinCursor % pins.length];
    $("pin-name").textContent = shown.message.sender;
    $("pin-text").textContent = excerpt(shownText(shown));
    $("pin-count").textContent = pins.length > 1 ? `${nf.format((current.pinCursor % pins.length) + 1)}/${nf.format(pins.length)}` : "";
}

$("pin-jump").addEventListener("click", () => {
    const current = state;
    if (!current || !current.pins?.length) return;
    const pins = current.pins;
    jumpTo(pins[current.pinCursor % pins.length].uid);
    current.pinCursor = (current.pinCursor + 1) % pins.length;
    renderPins(current);
});

// ---------- search (in the messages this page has opened) ----------

function norm(text) {
    return text.toLowerCase()
        .replaceAll("ي", "ی").replaceAll("ك", "ک")
        .replace(/[‌ً-ٟ]/g, "")
        .replace(/[۰-۹]/g, (d) => "۰۱۲۳۴۵۶۷۸۹".indexOf(d))
        .replace(/[٠-٩]/g, (d) => "٠١٢٣٤٥٦٧٨٩".indexOf(d));
}

function openSearch() {
    $("search-panel").hidden = false;
    $("search-toggle").setAttribute("aria-expanded", "true");
    $("search-input").focus();
    runSearch();
}

function closeSearch() {
    $("search-panel").hidden = true;
    $("search-toggle").setAttribute("aria-expanded", "false");
    $("search-input").value = "";
    $("search-results").replaceChildren();
}

function runSearch() {
    const current = state;
    if (!current) return;
    const query = norm($("search-input").value.trim());
    const list = $("search-results");
    $("search-all").hidden = !current.hasOlder;
    if (!query) {
        list.replaceChildren();
        $("search-info").textContent = `${nf.format(current.order.length)} پیام بارگذاری شده`;
        return;
    }
    const hits = current.order.filter((m) => !m.deleted && !m.broken
        && norm(shownText(m) + (m.poll ? ` ${m.poll.options.join(" ")}` : "")).includes(query));
    $("search-info").textContent = `${nf.format(hits.length)} نتیجه بین ${nf.format(current.order.length)} پیام بارگذاری‌شده`;
    list.replaceChildren(...hits.reverse().slice(0, 50).map((model) => {
        const item = el("li");
        const button = el("button", "search-hit");
        button.type = "button";
        const head = el("span", "hit-head");
        head.append(el("b", "", model.message.sender), el("span", "", `${dayLabel(new Date(model.message.created_at))} ${timeFmt.format(new Date(model.message.created_at))}`));
        const text = el("span", "hit-text", excerpt(shownText(model)));
        text.dir = "auto";
        button.append(head, text);
        button.addEventListener("click", () => {
            if (MOBILE.matches) closeSearch();
            jumpTo(model.uid);
        });
        item.append(button);
        return item;
    }));
}

$("search-toggle").addEventListener("click", () => ($("search-panel").hidden ? openSearch() : closeSearch()));
$("search-close").addEventListener("click", closeSearch);
$("search-input").addEventListener("input", runSearch);
$("search-input").addEventListener("keydown", (event) => { if (event.key === "Escape") closeSearch(); });
$("search-all").addEventListener("click", async () => {
    const current = state;
    const button = $("search-all");
    button.disabled = true;
    while (state === current && current.hasOlder && current.entries.length < SEARCH_LOAD_LIMIT) {
        $("search-info").textContent = `در حال بارگذاری… ${nf.format(current.entries.length)} پیام`;
        if (!(await loadOlder(null))) break;
    }
    button.disabled = false;
    if (state === current) runSearch();
});

// ---------- reply ----------

function startReply(target) {
    cancelEdit();
    replyTo = target;
    $("reply-name").textContent = target.n;
    $("reply-text").textContent = target.x;
    $("reply-bar").hidden = false;
    $("compose-text").focus();
    updateComposeState();
}

function cancelReply() {
    replyTo = null;
    $("reply-bar").hidden = true;
}
$("reply-cancel").addEventListener("click", () => { cancelReply(); updateComposeState(); });

// ---------- edit ----------

function startEdit(model) {
    cancelReply();
    editing = model;
    $("edit-text").textContent = excerpt(model.text);
    $("edit-bar").hidden = false;
    composeText.value = model.text;
    growComposer();
    composeText.focus();
    updateComposeState();
}

function cancelEdit() {
    if (!editing) return;
    editing = null;
    $("edit-bar").hidden = true;
    composeText.value = "";
    growComposer();
    updateComposeState();
}
$("edit-cancel").addEventListener("click", cancelEdit);

// ---------- composer ----------

const composeText = $("compose-text");

function growComposer() {
    composeText.style.height = "auto";
    composeText.style.height = `${Math.min(composeText.scrollHeight, 144)}px`;
}

function mentionsIn(current, text) {
    const names = new Set(current.roster.map((m) => m.username));
    const found = new Set();
    for (const match of text.matchAll(/@([a-z0-9_]{3,20})/g)) if (names.has(match[1])) found.add(match[1]);
    return [...found].slice(0, 12);
}

function composePayload() {
    const text = composeText.value.trim();
    const mentions = state ? mentionsIn(state, text) : [];
    if (editing) return { k: "e", x: "x".repeat(16), t: text, ...(mentions.length ? { m: mentions } : {}) };
    return box.textPayload(text, replyTo, "", mentions);
}

function updateComposeState() {
    const text = composeText.value.trim();
    const tooLong = box.paddedSize(composePayload()) > box.MAX_PADDED;
    $("compose-hint").textContent = tooLong ? "پیام خیلی طولانیه." : "";
    $("compose-send").disabled = !state || !text || tooLong;
}

composeText.addEventListener("input", () => { growComposer(); updateComposeState(); updateMentions(); });
composeText.addEventListener("click", updateMentions);

// ---------- mentions: type @ and pick a member ----------

const mentionList = $("mention-list");
let mentionNames = [];
let mentionIndex = 0;

function mentionQuery() {
    const caret = composeText.selectionStart ?? composeText.value.length;
    const match = /(^|\s)@([a-z0-9_]*)$/.exec(composeText.value.slice(0, caret));
    return match ? { start: caret - match[2].length - 1, query: match[2] } : null;
}

function closeMentions() {
    mentionList.hidden = true;
    mentionNames = [];
}

function updateMentions() {
    const found = state && mentionQuery();
    if (!found) { closeMentions(); return; }
    mentionNames = state.roster.map((m) => m.username)
        .filter((name) => name !== ME && name.startsWith(found.query)).slice(0, 6);
    if (!mentionNames.length) { closeMentions(); return; }
    mentionIndex = Math.min(mentionIndex, mentionNames.length - 1);
    mentionList.replaceChildren(...mentionNames.map((name, index) => {
        const item = el("li");
        const button = el("button", index === mentionIndex ? "on" : "");
        button.type = "button";
        button.setAttribute("role", "option");
        button.append(makeAvatar(name, true), el("span", "", name));
        // pointerdown, so the textarea keeps its focus and caret
        button.addEventListener("pointerdown", (event) => { event.preventDefault(); pickMention(name); });
        item.append(button);
        return item;
    }));
    mentionList.hidden = false;
}

function pickMention(name) {
    const found = mentionQuery();
    if (!found) return;
    composeText.setRangeText(`@${name} `, found.start, composeText.selectionStart, "end");
    closeMentions();
    composeText.dispatchEvent(new Event("input"));
    composeText.focus();
}

// On phones Enter makes a new line and the button sends, like most messengers;
// with a real keyboard Enter sends and Shift+Enter is a new line.
composeText.addEventListener("keydown", (event) => {
    if (!mentionList.hidden && mentionNames.length) {
        if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            mentionIndex = (mentionIndex + (event.key === "ArrowDown" ? 1 : -1) + mentionNames.length) % mentionNames.length;
            updateMentions();
            return;
        }
        if (event.key === "Enter" || event.key === "Tab") {
            event.preventDefault();
            pickMention(mentionNames[mentionIndex]);
            return;
        }
        if (event.key === "Escape") { event.preventDefault(); closeMentions(); return; }
    }
    if (event.key === "Escape") { cancelReply(); cancelEdit(); closeEmoji(); return; }
    if (TOUCH) return;
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
        event.preventDefault();
        if (!$("compose-send").disabled) $("compose").requestSubmit();
    }
});

// Sending is optimistic: the message appears the moment the button is pressed
// and is then encrypted and sent in the background, one after the other so
// the order stays the order they were written in. The server confirms by
// handing the message back in the next poll, which replaces this bubble.
$("compose").addEventListener("submit", (event) => {
    event.preventDefault();
    const text = composeText.value.trim();
    const current = state;
    if (!current || !text) return;
    if (box.paddedSize(composePayload()) > box.MAX_PADDED) return;
    const mentions = mentionsIn(current, text);

    if (editing) {
        const model = editing;
        cancelEdit();
        if (text !== model.text) sendOp(current, { kind: "edit", target: model.uid, text, mentions });
        return;
    }

    const entry = { uid: box.newUid(), text, mentions, reply: replyTo, sealed: null, tries: 0, node: null, foot: null, fail: null };
    composeText.value = "";
    growComposer();
    cancelReply();
    closeEmoji();
    closeMentions();
    if (TOUCH) composeText.focus();   // keep the keyboard open
    showPending(current, entry);
    updateComposeState();
    enqueue(current, entry);
});

function showPending(current, entry) {
    const list = $("messages");
    list.querySelector(".empty")?.remove();
    list.querySelector(".skeletons")?.remove();
    const item = el("li", "msg mine first last pending arrive");
    const bubble = el("div", "bubble");
    if (entry.reply) {
        const quote = el("div", "quote");
        quote.append(el("b", "", entry.reply.n), el("span", "", entry.reply.x));
        bubble.append(quote);
    }
    const body = el("p", "msg-text");
    body.dir = "auto";
    body.append(richText(current, entry.text));
    entry.foot = el("span", "msg-time send-state", "در حال ارسال…");
    bubble.append(body, entry.foot);
    item.append(bubble);
    entry.node = item;
    current.pending.set(entry.uid, entry);
    list.append(item);
    scrollToEnd(true);
}

function enqueue(current, entry) {
    current.queue = current.queue.then(() => deliver(current, entry));
}

async function deliver(current, entry) {
    while (state === current && current.pending.get(entry.uid) === entry) {
        entry.node.classList.remove("failed");
        entry.fail?.remove();
        entry.foot.textContent = "در حال ارسال…";
        try {
            entry.sealed ??= await box.encryptMessage(current.key, current.keyId, ME, entry.text, entry.reply, entry.uid, entry.mentions);
            // Same sealed bytes on every try: if an earlier try did arrive, the
            // server recognises them and does not store the message twice.
            await api(roomUrl(current.room.id, "messages"), { method: "POST", body: { key_id: current.keyId, ...entry.sealed } });
            busy();
            schedule(0);        // the poll swaps this bubble for the stored message
            return;
        } catch (error) {
            if (error.status === 409) {
                keyChanged(current.room.id, "رمز چت‌روم عوض شده. رمز جدید رو از مدیر گروه بگیر.");
                return;
            }
            const wait = SEND_RETRY_MS[entry.tries++];
            if ((!error.status || error.status >= 500) && wait !== undefined) {
                await sleep(wait);
                continue;
            }
            if (state === current && current.pending.get(entry.uid) === entry) failPending(current, entry, error);
            return;
        }
    }
}

function failPending(current, entry, error) {
    entry.node.classList.add("failed");
    entry.foot.textContent = "ارسال نشد";
    const why = error.status === 429 ? "خیلی سریع پیام دادی." : "اتصال یا سرور جواب نداد.";
    const retry = el("button", "", "تلاش دوباره");
    retry.type = "button";
    retry.addEventListener("click", () => {
        entry.tries = 0;
        enqueue(current, entry);
    });
    const discard = el("button", "", "حذف");
    discard.type = "button";
    discard.addEventListener("click", () => {
        current.pending.delete(entry.uid);
        entry.node.remove();
        if (!$("messages").children.length) $("messages").append(emptyState());
    });
    entry.fail = el("div", "send-fail");
    entry.fail.append(el("span", "", why), retry, discard);
    entry.node.querySelector(".bubble").append(entry.fail);
    entry.node.scrollIntoView({ block: "nearest" });
}

// ---------- poll dialog ----------

const pollDialog = $("poll-dialog");

function addPollOption(value = "") {
    const box_ = $("poll-options");
    if (box_.children.length >= 6) return;
    const input = el("input", "input");
    input.maxLength = 100;
    input.value = value;
    input.dir = "auto";
    input.placeholder = `گزینه‌ی ${nf.format(box_.children.length + 1)}`;
    input.setAttribute("aria-label", input.placeholder);
    box_.append(input);
    $("poll-add").hidden = box_.children.length >= 6;
    return input;
}

$("poll-open").addEventListener("click", () => {
    if (!state) return;
    $("poll-question").value = "";
    $("poll-options").replaceChildren();
    addPollOption();
    addPollOption();
    $("poll-add").hidden = false;
    pollDialog.showModal();
    $("poll-question").focus();
});
$("poll-add").addEventListener("click", () => addPollOption()?.focus());
for (const id of ["poll-cancel", "poll-cancel-x"]) $(id).addEventListener("click", () => pollDialog.close());
$("poll-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const current = state;
    const question = $("poll-question").value.trim();
    const options = [...$("poll-options").children].map((input) => input.value.trim()).filter(Boolean);
    if (!current || !question) return;
    if (options.length < 2) { toast("دست‌کم دو گزینه لازمه.", "error"); return; }
    const op = { kind: "poll", question, options };
    if (box.paddedSize(rawOf({ ...op, uid: "x" })) > box.MAX_PADDED) { toast("نظرسنجی خیلی طولانیه.", "error"); return; }
    sendOp(current, op, { local: false });
    pollDialog.close();
});

// ---------- emoji ----------

const EMOJI = ("😀 😂 🥹 😊 😍 😘 😎 🤔 😅 😭 😡 🥳 🙏 👍 👎 👏 🙌 💪 👀 🔥 ✨ ❤️ 💔 🎉 " +
    "😴 🤝 😉 🙂 😬 🤯 😱 🤗 😢 🥰 😇 🤣 😐 🙄 😋 👌 ✌️ 🤞 💯 ☕ 🍕 🎶 🌙").split(" ");

let emojiBuilt = false;
function buildEmoji() {          // built the first time the panel opens
    if (emojiBuilt) return;
    emojiBuilt = true;
    const grid = $("emoji-grid");
    for (const emoji of EMOJI) {
        const button = el("button", "", emoji);
        button.type = "button";
        button.setAttribute("aria-label", emoji);
        button.addEventListener("click", () => insertAtCaret(emoji));
        grid.append(button);
    }
}

function insertAtCaret(text) {
    const start = composeText.selectionStart ?? composeText.value.length;
    const end = composeText.selectionEnd ?? start;
    composeText.setRangeText(text, start, end, "end");
    composeText.dispatchEvent(new Event("input"));
    if (!TOUCH) composeText.focus();
}

function closeEmoji() {
    $("emoji-panel").hidden = true;
    $("emoji-toggle").setAttribute("aria-expanded", "false");
}

$("emoji-toggle").addEventListener("click", () => {
    const opening = $("emoji-panel").hidden;
    if (opening) buildEmoji();
    $("emoji-panel").hidden = !opening;
    $("emoji-toggle").setAttribute("aria-expanded", String(opening));
});
document.addEventListener("pointerdown", (event) => {
    if (!$("emoji-panel").hidden && !event.target.closest("#emoji-panel, #emoji-toggle")) closeEmoji();
    if (!mentionList.hidden && !event.target.closest("#mention-list, #compose-text")) closeMentions();
});

// ---------- drawer (phones and tablets) ----------

function openDrawer() {
    $("room").classList.add("drawer-open");
    $("rail-open").setAttribute("aria-expanded", "true");
    $("rail-close").focus();
}

function closeDrawer() {
    if (!$("room").classList.contains("drawer-open")) return;
    $("room").classList.remove("drawer-open");
    $("rail-open").setAttribute("aria-expanded", "false");
    $("rail-open").focus();
}

$("rail-open").addEventListener("click", openDrawer);
$("rail-close").addEventListener("click", closeDrawer);
$("rail-scrim").addEventListener("click", closeDrawer);
document.addEventListener("keydown", (event) => { if (event.key === "Escape") closeDrawer(); });
MOBILE.addEventListener("change", () => { if (!MOBILE.matches) closeDrawer(); });

// ---------- sheets: my settings, and the room's profile ----------

const SHEET_BEHIND = ["home", "gate", "room"];
let sheetOpener = null;

function openSheet(id, opener) {
    closeSheets();
    closeDrawer();
    sheetOpener = opener || document.activeElement;
    $(id).hidden = false;
    if (id === "group-sheet") renderMembers();
    for (const name of SHEET_BEHIND) $(name).inert = true;
    $(id).querySelector("[data-close-sheet].icon-btn").focus();
}

function closeSheets() {
    let any = false;
    for (const sheet of document.querySelectorAll(".sheet")) {
        if (sheet.hidden) continue;
        sheet.hidden = true;
        any = true;
    }
    if (!any) return;
    for (const name of SHEET_BEHIND) $(name).inert = false;
    const opener = sheetOpener;
    sheetOpener = null;
    if (opener && opener.isConnected && !opener.closest("[hidden]")) opener.focus();
}

for (const [button, sheet] of [["head-info", "group-sheet"], ["open-group", "group-sheet"],
    ["open-settings", "user-sheet"], ["open-settings-home", "user-sheet"]]) {
    $(button).addEventListener("click", () => openSheet(sheet, $(button)));
}
for (const closer of document.querySelectorAll("[data-close-sheet]")) closer.addEventListener("click", closeSheets);
document.addEventListener("keydown", (event) => {
    const open = document.querySelector(".sheet:not([hidden])");
    if (!open) return;
    if (event.key === "Escape" && ctx.hidden && pickerClosed()) { closeSheets(); return; }
    if (event.key !== "Tab") return;
    // keep the focus inside the sheet
    const items = [...open.querySelectorAll("a[href], button, input, select, textarea, summary")]
        .filter((node) => !node.disabled && node.getClientRects().length);
    if (!items.length) return;
    const first = items[0];
    const last = items[items.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
});
function pickerClosed() { return $("react-picker").hidden; }

// ---------- owner: settings of this room ----------

const RETENTION = [["1", "۱ روز"], ["7", "۷ روز"], ["30", "۳۰ روز"], ["90", "۹۰ روز"], ["", "همیشه"]];

function buildRetention() {
    const group = $("retention");
    RETENTION.forEach(([value, label], index) => {
        const input = el("input");
        input.type = "radio";
        input.name = "retention";
        input.value = value;
        input.id = `ret-${index}`;
        const text = el("label", "", label);
        text.htmlFor = input.id;
        const cell = el("span");
        cell.append(input, text);
        group.append(cell);
        input.addEventListener("change", () => saveSettings({ retention_days: value === "" ? null : Number(value) }, "مدت نگهداری ذخیره شد."));
    });
}
buildRetention();

async function saveSettings(body, message) {
    if (!state) return;
    try {
        await api(roomUrl(state.room.id, "settings"), { method: "POST", body });
        toast(message, "ok");
    } catch (error) {
        toast(error.message, "error");
    }
    loadSettings();
}

$("room-name-save").addEventListener("click", async () => {
    const name = $("room-name-input").value.trim();
    if (!name) return;
    await saveSettings({ name }, "نام چت‌روم ذخیره شد.");
    refreshRooms().catch(() => {});
});

// A square 256 px picture, small enough to be a few KB once encrypted.
async function shrinkPhoto(file) {
    const bitmap = await createImageBitmap(file);
    const canvas = document.createElement("canvas");
    canvas.width = canvas.height = PHOTO_SIDE;
    const side = Math.min(bitmap.width, bitmap.height);
    canvas.getContext("2d").drawImage(
        bitmap, (bitmap.width - side) / 2, (bitmap.height - side) / 2, side, side, 0, 0, PHOTO_SIDE, PHOTO_SIDE,
    );
    bitmap.close?.();
    for (const type of ["image/webp", "image/jpeg"]) {
        for (const quality of [0.8, 0.65, 0.5, 0.35]) {
            const blob = await new Promise((resolve) => canvas.toBlob(resolve, type, quality));
            if (blob && blob.type === type && blob.size <= PHOTO_MAX_BYTES) return new Uint8Array(await blob.arrayBuffer());
        }
    }
    throw new Error("این عکس خیلی سنگینه، یکی دیگه انتخاب کن.");
}

$("photo-file").addEventListener("change", async (event) => {
    const file = event.target.files[0];
    event.target.value = "";
    const current = state;
    if (!file || !current) return;
    try {
        const bytes = await shrinkPhoto(file);
        const sealed = await box.encryptBlob(current.key, current.keyId, "photo", bytes);
        await api(roomUrl(current.room.id, "photo"), { method: "POST", body: { key_id: current.keyId, ...sealed } });
        toast("عکس چت‌روم ذخیره شد.", "ok");
        if (state === current) await loadPhoto();
    } catch (error) {
        toast(error.message || "عکس انتخاب‌شده باز نشد.", "error");
    }
});

$("photo-clear").addEventListener("click", async () => {
    const current = state;
    if (!current) return;
    try {
        await api(roomUrl(current.room.id, "photo"), { method: "POST", body: { clear: true } });
        photos.delete(current.room.id);
        applyMarks();
        toast("عکس چت‌روم حذف شد.", "ok");
    } catch (error) {
        toast(error.message, "error");
    }
});

// ---------- owner: members, invites, rooms ----------

const dateFmt = new Intl.DateTimeFormat("fa-IR", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

function personRow(label, meta, buttons) {
    const row = el("li", "person");
    const text = el("div", "member-text");
    text.append(el("span", "member-name", label));
    if (meta) text.append(el("span", "member-meta", meta));
    row.append(text, ...buttons);
    return row;
}

function renderOwner(data) {
    ownerData = data;
    $("people-count").textContent = `${nf.format(data.active)} از ${nf.format(data.capacity)} نفر فعال هستن.`;
    $("people").replaceChildren(...data.members.map((m) => {
        const meta = !m.is_active ? "غیرفعال" : m.is_staff ? "مدیر" : "";
        const buttons = m.is_staff ? [] : [textButton(
            m.is_active ? "غیرفعال" : "فعال",
            () => ownerAction({ action: m.is_active ? "deactivate" : "activate", id: m.id }),
        )];
        return personRow(m.username, meta, buttons);
    }));
    $("invites").replaceChildren(...data.invites.map((i) => personRow(
        "کد دعوت باز",
        `تا ${dateFmt.format(new Date(i.expires_at))}`,
        [textButton("لغو", () => ownerAction({ action: "revoke_invite", id: i.id }))],
    )));
    renderRoomMembers();
}

function renderRoomMembers() {
    const list = $("room-members");
    if (!ownerData || !state) { list.replaceChildren(); return; }
    const room = ownerData.rooms.find((r) => r.id === state.room.id);
    const inside = new Set(room ? room.members : []);
    list.replaceChildren(...ownerData.members.filter((m) => m.is_active).map((m) => {
        const row = el("li", "person");
        const label = el("label", "check");
        const box_ = el("input");
        box_.type = "checkbox";
        box_.value = String(m.id);
        box_.checked = inside.has(m.id) || m.is_staff;
        box_.disabled = m.is_staff;               // the owner is in every room
        label.append(box_, el("span", "", m.username));
        row.append(label);
        return row;
    }));
}

async function ownerAction(body) {
    try {
        const data = await api(URLS.owner, { method: "POST", body });
        renderOwner(data);
        return data;
    } catch (error) {
        toast(error.message, "error");
        return null;
    }
}

async function loadOwner() {
    try {
        renderOwner(await api(URLS.owner));
    } catch { /* not critical */ }
}

for (const id of ["people-details", "members-details"]) {
    $(id).addEventListener("toggle", (event) => { if (event.target.open) loadOwner(); });
}

$("invite-make").addEventListener("click", async () => {
    const data = await ownerAction({ action: "invite", hours: 48 });
    if (!data) return;
    $("invite-code").textContent = data.code;
    $("invite-fresh").hidden = false;
});

$("invite-copy").addEventListener("click", async () => {
    try {
        await navigator.clipboard.writeText($("invite-code").textContent);
        toast("کد کپی شد.", "ok");
    } catch {
        toast("کپی نشد؛ کد رو دستی انتخاب کن.", "error");
    }
});

$("room-members-save").addEventListener("click", async () => {
    if (!state) return;
    const ids = [...$("room-members").querySelectorAll("input:checked")].map((input) => Number(input.value));
    const data = await ownerAction({ action: "set_members", room: state.room.id, members: ids });
    if (data) toast("اعضای این چت‌روم ذخیره شد. اگه کسی رو برداشتی، رمز چت‌روم رو هم عوض کن.", "ok", 6000);
});

$("new-room-make").addEventListener("click", async () => {
    const name = $("new-room-name").value.trim();
    if (!name) return;
    const data = await ownerAction({ action: "create_room", name, members: ownerData ? ownerData.members.filter((m) => m.is_active).map((m) => m.id) : [] });
    if (!data) return;
    $("new-room-name").value = "";
    await refreshRooms().catch(() => {});
    toast("چت‌روم ساخته شد. از «گفتگوها» بازش کن و رمزش رو تعیین کن.", "ok", 6000);
});

$("delete-room-btn").addEventListener("click", async () => {
    const current = state;
    if (!current) return;
    const data = await ownerAction({ action: "delete_room", room: current.room.id, confirm: $("delete-room-confirm").value });
    if (!data) return;
    $("delete-room-confirm").value = "";
    keys.delete(current.room.id);
    photos.delete(current.room.id);
    leaveRoom();
    await refreshRooms().catch(() => {});
    showHome();
    toast("چت‌روم حذف شد.", "ok");
});

// ---------- the room password form ----------

$("key-password").addEventListener("input", (event) => {
    const length = event.target.value.length;
    $("key-hint").textContent = length > 0 && length < box.SAFE_ROOM_PASSWORD
        ? "رمز کوتاهه: اگه دیتابیس لو بره، ممکنه حدس زده بشه. «ساخت رمز تصادفی» امن‌تره."
        : "";
});

$("key-generate").addEventListener("click", () => {
    const password = box.generateRoomPassword();
    $("key-password").value = password;
    $("key-password2").value = password;
    $("key-password").type = "text";     // so the owner can copy it
    $("key-hint").textContent = "";
});

$("key-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const target = state ? state.room : gateRoom;
    if (!target) return;
    const password = $("key-password").value;
    if (password.length < box.MIN_ROOM_PASSWORD) {
        status(`رمز چت‌روم باید دست‌کم ${nf.format(box.MIN_ROOM_PASSWORD)} کاراکتر باشه.`, true);
        return;
    }
    if (password !== $("key-password2").value) {
        status("دو رمز یکی نیستن.", true);
        return;
    }
    const button = event.submitter;
    button.disabled = true;
    button.classList.add("busy");
    status("در حال ساخت کلید…");
    try {
        const salt = box.toB64(box.randomBytes(16));
        const key = await box.deriveKey(password, salt, box.PBKDF2_ITERATIONS);
        const check = await box.makeCheck(key);
        await api(roomUrl(target.id, "key"), {
            method: "POST",
            body: {
                salt,
                iterations: box.PBKDF2_ITERATIONS,
                check_iv: check.iv,
                check_ciphertext: check.ciphertext,
            },
        });
        event.target.reset();
        $("key-password").type = "password";
        keys.delete(target.id);
        photos.delete(target.id);
        const wasInside = Boolean(state);
        leaveRoom();
        await refreshRooms().catch(() => {});
        await openRoom(target.id);
        status("رمز چت‌روم ثبت شد. حالا با رمز جدید باز کن و رمز رو حضوری به بقیه بده.");
        if (wasInside) toast("رمز چت‌روم عوض شد و پیام‌های قبلی پاک شدن.", "ok", 5000);
    } catch (error) {
        status(error.message, true);
    } finally {
        button.disabled = false;
        button.classList.remove("busy");
    }
});

// ---------- me: colour, notifications, install ----------

const colorPicker = $("color-picker");
const colorHex = $("color-hex");
colorPicker.value = HEX.test(colors.get(ME) || "") ? colors.get(ME) : "#0a6e7d";
colorHex.value = colors.get(ME) || "";

colorPicker.addEventListener("input", () => { colorHex.value = colorPicker.value; });
colorHex.addEventListener("input", () => { if (HEX.test(colorHex.value)) colorPicker.value = colorHex.value.toLowerCase(); });
$("color-save").addEventListener("click", async () => {
    const value = colorHex.value.trim();
    if (value && !HEX.test(value)) { toast("کد رنگ باید مثل #1a2b3c باشه.", "error"); return; }
    try {
        const data = await api(URLS.me, { method: "POST", body: { color: value } });
        colors.set(ME, data.color);
        repaint();
        toast(data.color ? "رنگ پروفایل ذخیره شد." : "رنگ پروفایل به حالت پیش‌فرض برگشت.", "ok");
    } catch (error) {
        toast(error.message, "error");
    }
});

function updateNotifyUi() {
    const button = $("notify-toggle");
    if (!notify.supported) {
        button.disabled = true;
        $("notify-label").textContent = "این مرورگر اعلان نداره";
        return;
    }
    const on = notify.enabled();
    button.setAttribute("aria-pressed", String(on));
    $("notify-label").textContent = on ? "اعلان روشنه (خاموش کن)" : "روشن کردن اعلان";
}

$("notify-toggle").addEventListener("click", async () => {
    if (notify.enabled()) {
        notify.disable();
    } else if (!(await notify.enable())) {
        toast("مرورگر اجازه‌ی اعلان نداد. از تنظیمات سایت بازش کن.", "error", 5000);
    }
    updateNotifyUi();
});

function updateInstall() {
    const can = pwa.canInstall();
    const iosHint = pwa.ios && !pwa.standalone && !can;
    $("install-box").hidden = pwa.standalone || !(can || iosHint);
    $("install-btn").hidden = !can;
    $("install-ios").hidden = !iosHint;
}
$("install-btn").addEventListener("click", () => pwa.install());
pwa.onChange(updateInstall);

// ---------- start ----------

notify.setIcon(app.dataset.iconUrl);
pwa.register();
updateNotifyUi();
updateInstall();

if (!window.isSecureContext || !crypto.subtle) {
    show("boot");
    $("boot-text").textContent = "این صفحه فقط با HTTPS (یا روی localhost) کار می‌کنه، چون رمزنگاری مرورگر بدون اون خاموشه.";
} else {
    boot();
}
