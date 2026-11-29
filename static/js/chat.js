// The room page: unlock with the room password, poll for messages,
// decrypt and show them, encrypt and send new ones.
//
// Safety rules for this file:
//   * text from the server or from messages is shown with textContent only,
//     never innerHTML (the page also runs under Trusted Types, which would
//     refuse it), so a message can never run as code;
//   * the room key lives only in this page's memory: reload, lock or
//     15 minutes without activity and it is gone;
//   * nothing about who is online, who read what or who is typing is sent
//     anywhere: the server learns only "this user fetched/sent ciphertext".
import * as box from "./crypto.js";

const app = document.getElementById("app");
const ME = app.dataset.username;
const IS_STAFF = app.dataset.staff === "1";
const URLS = {
    key: app.dataset.keyUrl,
    messages: app.dataset.messagesUrl,
    settings: app.dataset.settingsUrl,
    owner: app.dataset.ownerUrl,
};
const CSRF = document.querySelector('meta[name="csrf-token"]').content;

const POLL_VISIBLE_MS = 2000;
const POLL_ACTIVE_MS = 1200;           // while the room is busy (a message was sent or arrived lately)
const ACTIVE_WINDOW_MS = 30 * 1000;
const SEND_RETRY_MS = [2000, 6000];    // automatic retries of a send that failed, then the person decides
const POLL_HIDDEN_MS = 20000;
const MAX_BACKOFF_MS = 60000;
const IDLE_LOCK_MS = 15 * 60 * 1000;
const GROUP_GAP_MS = 5 * 60 * 1000;
const HISTORY_PAGE = 50;     // messages loaded when the room opens, and per "older" click
const EXCERPT = 100;
const TITLE = document.title;

const $ = (id) => document.getElementById(id);
const TOUCH = window.matchMedia("(pointer: coarse)").matches;
const MOBILE = window.matchMedia("(max-width: 820px)");
const nf = new Intl.NumberFormat("fa-IR");

let state = null;          // { key, keyId, lastId, seen: Map(uid -> node), loaded } while unlocked
let pollTimer = null;
let backoff = 0;
let activeUntil = 0;
let polling = null;
let pollAgain = false;
let idleTimer = null;
let replyTo = null;        // { u, n, x } while answering a message
const msgData = new WeakMap();   // message <li> -> { u, n, x, text }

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

function avatarClass(name) {
    let hash = 0;
    for (const ch of name) hash = (hash * 31 + ch.charCodeAt(0)) >>> 0;
    return `av-${hash % 6}`;
}

function makeAvatar(name, small = false) {
    const node = el("span", `avatar ${small ? "sm " : ""}${avatarClass(name)}`, name.charAt(0));
    node.setAttribute("aria-hidden", "true");
    return node;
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

// Before the room opens, messages live in the card; inside the room they are toasts.
function status(text, isError = false) {
    if (state) {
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

function showGate(name) {
    $("gate").hidden = false;
    $("room").hidden = true;
    for (const id of ["gate-loading", "setup", "waiting", "unlock"]) $(id).hidden = id !== name;
    if (name !== "setup") $("key-form").hidden = true;
}

function showRoom() {
    $("gate").hidden = true;
    $("room").hidden = false;
}

// The room-password form is only for the owner (the server refuses everyone
// else anyway); it moves between the setup screen and the settings panel.
function placeKeyForm(slotId) {
    const form = $("key-form");
    $(slotId).append(form);
    form.hidden = false;
}

// ---------- locking ----------

function lock(reason) {
    state = null;
    clearTimeout(pollTimer);
    clearTimeout(idleTimer);
    $("messages").replaceChildren();          // decrypted text leaves the page
    $("members").replaceChildren();
    $("invite-code").textContent = "";        // a fresh invite code must not outlive the unlocked room
    $("invite-fresh").hidden = true;
    $("compose-text").value = "";
    cancelReply();
    closeEmoji();
    closeCtx();
    closeDrawer();
    document.title = TITLE;
    setConnection(true);
    start(reason);
}

function resetIdle() {
    if (!state) return;
    clearTimeout(idleTimer);
    idleTimer = setTimeout(() => lock("چون مدتی کاری نکردی، چت‌روم قفل شد."), IDLE_LOCK_MS);
}
for (const event of ["keydown", "pointerdown", "touchstart"]) {
    document.addEventListener(event, resetIdle, { passive: true });
}

// ---------- start: which screen to show ----------

async function start(message = "") {
    $("gate-loading-text").textContent = "در حال اتصال…";
    showGate("gate-loading");
    status(message);
    let key;
    try {
        key = await api(URLS.key);
    } catch {
        showGate("waiting");
        status("اتصال به سرور برقرار نشد. صفحه رو دوباره باز کن.", true);
        return;
    }
    if (key.key_id === null) {
        showGate(IS_STAFF ? "setup" : "waiting");
        if (IS_STAFF) placeKeyForm("setup");
        return;
    }
    showGate("unlock");
    if (!TOUCH) $("unlock-password").focus();
}

$("unlock").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("unlock-password");
    const button = event.submitter;
    button.disabled = true;
    button.classList.add("busy");
    status("");
    // on a fast phone the key is ready in a blink; the loader only shows if it is not
    const slow = setTimeout(() => {
        $("gate-loading-text").textContent = "در حال ساخت کلید… (چند ثانیه طول می‌کشه)";
        showGate("gate-loading");
    }, 300);
    try {
        const params = await api(URLS.key);
        if (params.key_id === null) throw new Error("رمز چت‌روم هنوز تعیین نشده.");
        const key = await box.deriveKey(input.value, params.salt, params.iterations);
        if (!(await box.verifyCheck(key, params.check_iv, params.check_ciphertext))) {
            status("رمز چت‌روم اشتباهه.", true);
            return;
        }
        input.value = "";
        status("");
        state = { key, keyId: params.key_id, lastId: 0, seen: new Map(), loaded: false, entries: [], hasOlder: false, loadingOlder: false,
                  members: new Map(), tail: null, unread: 0, unreadLine: null,
                  pending: new Map(), queue: Promise.resolve() };
        $("messages").removeAttribute("aria-live");
        $("messages").replaceChildren(...skeletons());
        renderMembers();
        showRoom();
        if (IS_STAFF) placeKeyForm("key-slot");
        resetIdle();
        loadSettings();
        poll();
        if (!TOUCH) $("compose-text").focus();   // on phones, do not pop the keyboard up
    } catch (error) {
        status(error.message, true);
    } finally {
        clearTimeout(slow);
        if (!state) {
            showGate("unlock");
            if (!TOUCH) input.focus();
        }
        button.disabled = false;
        button.classList.remove("busy");
    }
});

$("lock-button").addEventListener("click", () => lock("چت‌روم قفل شد."));
$("lock-button-2").addEventListener("click", () => lock("چت‌روم قفل شد."));

for (const button of document.querySelectorAll("[data-reveal]")) {
    button.addEventListener("click", () => {
        const input = $(button.dataset.reveal);
        const show = input.type === "password";
        input.type = show ? "text" : "password";
        button.querySelector("use").setAttribute("href", show ? "#i-eye-off" : "#i-eye");
        button.setAttribute("aria-label", show ? "پنهان کردن رمز" : "نمایش رمز");
    });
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
            const data = await api(`${URLS.messages}?after=${current.lastId}`);
            if (data.key_id !== current.keyId) {
                lock("رمز چت‌روم عوض شده. رمز جدید رو از مدیر گروه بگیر.");
                return;
            }
            // decrypt the whole batch at once, then draw it in order
            const opened = await Promise.all(data.messages.map((m) => open(current, m)));
            if (state !== current) return;
            data.messages.forEach((message, i) => {
                render(current, message, opened[i]);
                current.lastId = message.id;
            });
            if (data.messages.length) {
                renderMembers();
                if (data.messages.some((m) => m.sender !== ME)) busy();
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
});

// ---------- rendering messages ----------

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
    const data = await api(`${URLS.messages}?tail=${HISTORY_PAGE}`);
    if (data.key_id !== current.keyId) {
        lock("رمز چت‌روم عوض شده. رمز جدید رو از مدیر گروه بگیر.");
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
// draw and after older messages were added at the top.
function rebuild(current) {
    const list = $("messages");
    const wasLoaded = current.loaded;
    current.loaded = false;                       // no animations, no unread marker
    const unsent = [...current.pending.values()].map((entry) => entry.node);
    list.replaceChildren();
    current.seen = new Map();
    current.members = new Map();
    current.tail = null;
    current.unreadLine = null;
    for (const entry of current.entries) render(current, entry.message, entry.result, false);
    current.loaded = wasLoaded;
    if (!current.entries.length) list.append(emptyState());
    if (current.hasOlder) list.prepend(olderButton());
    list.append(...unsent);
    renderMembers();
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
    if (!current || current.loadingOlder || !current.hasOlder || !current.entries.length) return;
    current.loadingOlder = true;
    button.classList.add("busy");
    try {
        const firstId = current.entries[0].message.id;
        const data = await api(`${URLS.messages}?before=${firstId}&tail=${HISTORY_PAGE}`);
        if (data.key_id !== current.keyId) {
            lock("رمز چت‌روم عوض شده. رمز جدید رو از مدیر گروه بگیر.");
            return;
        }
        const opened = await Promise.all(data.messages.map((m) => open(current, m)));
        if (state !== current) return;
        const list = $("messages");
        const fromBottom = list.scrollHeight - list.scrollTop;     // keep what the person is reading in place
        current.entries = data.messages.map((message, i) => ({ message, result: opened[i] })).concat(current.entries);
        current.hasOlder = data.has_older;
        rebuild(current);
        list.scrollTo({ top: list.scrollHeight - fromBottom, behavior: "instant" });
    } catch {
        toast("پیام‌های قدیمی‌تر بارگذاری نشد.", "error");
        button.classList.remove("busy");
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

async function open(current, message) {
    try {
        return { opened: await box.decryptMessage(current.key, current.keyId, message) };
    } catch {
        return { failed: true };
    }
}

function render(current, message, result, remember = true) {
    const list = $("messages");
    if (remember) current.entries.push({ message, result });
    // These two lookups and the scroll measurement are only needed for a live
    // message. Doing them for each of 1,000 redrawn messages forced a layout
    // every time and made "older messages" slower with every click.
    if (current.loaded) {
        list.querySelector(".skeletons")?.remove();
        list.querySelector(".empty")?.remove();
    }
    const wasNearBottom = current.loaded ? nearBottom() : false;
    // our own message coming back from the server: the bubble that was shown
    // while it travelled is replaced by the real one, without a second animation
    let confirmed = false;
    const sent = result.opened && current.pending.get(result.opened.uid);
    if (sent) {
        sent.node.remove();
        current.pending.delete(result.opened.uid);
        confirmed = true;
    }
    const mine = message.sender === ME;
    const when = new Date(message.created_at);

    let text = "";
    let uid = null;
    let reply = null;
    let broken = "";
    if (result.failed) {
        broken = "این پیام باز نمی‌شه (دست‌کم دست‌کاری شده یا با کلید دیگه‌ای رمز شده).";
    } else if (current.seen.has(result.opened.uid)) {
        broken = "این پیام تکراریه و از طرف سرور دوباره فرستاده شده.";   // replayed by the server
    } else {
        ({ text, uid, reply } = result.opened);
    }

    // day separator
    const tail = current.tail;
    if (!tail || dayKey(tail.when) !== dayKey(when)) {
        const day = el("li", "day", dayLabel(when));
        put(list, day);
    }

    // grouping: same sender, same day, close in time
    const grouped = tail && tail.sender === message.sender && dayKey(tail.when) === dayKey(when)
        && when - tail.when < GROUP_GAP_MS && !tail.broken && !broken;
    if (grouped) tail.node.classList.remove("last");

    // unread marker: the first message from somebody else that arrives while the person is away
    const away = document.hidden || !wasNearBottom;
    if (current.loaded && !mine && away && !current.unreadLine) {
        current.unreadLine = el("li", "unread-line");
        current.unreadLine.append(el("span", "", "پیام‌های جدید"));
        put(list, current.unreadLine);
    }

    const item = el("li", `msg${mine ? " mine" : ""}${grouped ? "" : " first"} last${broken ? " broken" : ""}${current.loaded && !confirmed ? " arrive" : ""}`);
    item.dataset.id = String(message.id);
    if (!mine) {
        const side = el("div", "msg-avatar");
        side.append(makeAvatar(message.sender, true));
        item.append(side);
    }

    const bubble = el("div", "bubble");
    if (!mine && !grouped) {
        const name = el("span", `msg-name ${avatarClass(message.sender)}`, message.sender);
        bubble.append(name);
    }
    if (broken) {
        const body = el("p", "msg-text");
        body.append(icon("triangle-alert", "sm"), el("span", "", broken));
        bubble.append(body);
    } else {
        if (reply) {
            const quote = el("button", "quote");
            quote.type = "button";
            quote.append(el("b", "", reply.n), el("span", "", reply.x));
            quote.addEventListener("click", () => jumpTo(reply.u));
            bubble.append(quote);
        }
        const body = el("p", "msg-text", text);
        body.dir = "auto";
        bubble.append(body);
    }
    const time = el("time", "msg-time", timeFmt.format(when));
    time.dateTime = message.created_at;
    bubble.append(time);

    if (!broken) {
        const actions = el("div", "msg-actions");
        actions.append(
            iconButton("reply", "پاسخ", () => startReply({ u: uid, n: message.sender, x: excerpt(text) })),
            iconButton("copy", "کپی متن", () => copyText(text)),
        );
        bubble.append(actions);
        current.seen.set(uid, item);
        msgData.set(item, { u: uid, n: message.sender, x: excerpt(text), text });
    }
    item.append(bubble);
    item.addEventListener("click", (event) => {
        if (!TOUCH || event.target.closest("button")) return;
        const was = item.classList.contains("active");
        for (const other of list.querySelectorAll(".msg.active")) other.classList.remove("active");
        item.classList.toggle("active", !was);
    });
    put(list, item);

    current.tail = { sender: message.sender, when, node: item, broken: Boolean(broken) };
    if (!broken) noteMember(current, message.sender, when);   // the list is redrawn once per batch

    if (!current.loaded) return;
    if (mine || (wasNearBottom && !document.hidden)) {
        scrollToEnd(true);
    } else if (!mine) {
        current.unread += 1;
        updateJump();
    }
}

function jumpTo(uid) {
    const target = state && state.seen.get(uid);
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

// ---------- context menu (right click on a message) ----------

const ctx = $("ctx");
let ctxTarget = null;

function closeCtx() {
    ctx.hidden = true;
    ctxTarget = null;
}

$("messages").addEventListener("contextmenu", (event) => {
    const item = event.target.closest(".msg");
    const data = item && msgData.get(item);
    if (!data) return;                       // broken messages have no actions
    event.preventDefault();
    ctxTarget = data;
    ctx.hidden = false;
    // keep the menu fully inside the window
    const { width, height } = ctx.getBoundingClientRect();
    ctx.style.left = `${Math.max(8, Math.min(event.clientX, window.innerWidth - width - 8))}px`;
    ctx.style.top = `${Math.max(8, Math.min(event.clientY, window.innerHeight - height - 8))}px`;
    ctx.querySelector("button").focus();
});

ctx.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button || !ctxTarget) return;
    const data = ctxTarget;
    closeCtx();
    if (button.dataset.act === "reply") startReply({ u: data.u, n: data.n, x: data.x });
    else copyText(data.text);
});
ctx.addEventListener("keydown", (event) => {
    const buttons = [...ctx.querySelectorAll("button")];
    const at = buttons.indexOf(document.activeElement);
    if (event.key === "ArrowDown") { event.preventDefault(); buttons[(at + 1) % buttons.length].focus(); }
    if (event.key === "ArrowUp") { event.preventDefault(); buttons[(at - 1 + buttons.length) % buttons.length].focus(); }
});
document.addEventListener("pointerdown", (event) => { if (!ctx.hidden && !event.target.closest("#ctx")) closeCtx(); });
document.addEventListener("keydown", (event) => { if (event.key === "Escape") closeCtx(); });
window.addEventListener("resize", closeCtx);
$("messages").addEventListener("scroll", closeCtx, { passive: true });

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

// ---------- members (derived from the messages this browser has opened) ----------

function noteMember(current, name, when) {
    const entry = current.members.get(name) || { count: 0, last: when };
    entry.count += 1;
    entry.last = when;
    current.members.set(name, entry);
}

function renderMembers() {
    const list = $("members");
    const members = state ? [...state.members.entries()] : [];
    if (state && !members.some(([name]) => name === ME)) members.unshift([ME, { count: 0, last: null }]);
    members.sort((a, b) => (a[0] === ME ? -1 : b[0] === ME ? 1 : b[1].last - a[1].last));
    list.replaceChildren(...members.map(([name, info]) => {
        const li = el("li");
        const text = el("div", "member-text");
        text.append(el("span", "member-name", name),
            el("span", "member-meta", info.count ? `${nf.format(info.count)} پیام` : "هنوز پیامی نداده"));
        li.append(makeAvatar(name), text);
        if (name === ME) li.append(el("span", "badge", "تو"));
        return li;
    }));
    $("members-count").textContent = members.length ? nf.format(members.length) : "";
}

$("me-name").textContent = ME;
$("me-avatar").textContent = ME.charAt(0);
$("me-avatar").classList.add(avatarClass(ME));

// ---------- reply ----------

function startReply(target) {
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

// ---------- composer ----------

const composeText = $("compose-text");

function growComposer() {
    composeText.style.height = "auto";
    composeText.style.height = `${Math.min(composeText.scrollHeight, 144)}px`;
}

function updateComposeState() {
    const text = composeText.value.trim();
    const tooLong = box.paddedSize(composeText.value, replyTo) > box.MAX_PADDED;
    $("compose-hint").textContent = tooLong ? "پیام خیلی طولانیه." : "";
    $("compose-send").disabled = !state || !text || tooLong;
}

composeText.addEventListener("input", () => { growComposer(); updateComposeState(); });

// On phones Enter makes a new line and the button sends, like most messengers;
// with a real keyboard Enter sends and Shift+Enter is a new line.
composeText.addEventListener("keydown", (event) => {
    if (event.key === "Escape") { cancelReply(); closeEmoji(); return; }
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
    if (box.paddedSize(composeText.value, replyTo) > box.MAX_PADDED) return;
    const entry = { uid: box.newUid(), text, reply: replyTo, sealed: null, tries: 0, node: null, foot: null, fail: null };
    composeText.value = "";
    growComposer();
    cancelReply();
    closeEmoji();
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
    const body = el("p", "msg-text", entry.text);
    body.dir = "auto";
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

function sleep(ms) {
    return new Promise((resolve) => setTimeout(resolve, ms));
}

async function deliver(current, entry) {
    while (state === current && current.pending.get(entry.uid) === entry) {
        entry.node.classList.remove("failed");
        entry.fail?.remove();
        entry.foot.textContent = "در حال ارسال…";
        try {
            entry.sealed ??= await box.encryptMessage(current.key, current.keyId, ME, entry.text, entry.reply, entry.uid);
            // Same sealed bytes on every try: if an earlier try did arrive, the
            // server recognises them and does not store the message twice.
            await api(URLS.messages, { method: "POST", body: { key_id: current.keyId, ...entry.sealed } });
            busy();
            schedule(0);        // the poll swaps this bubble for the stored message
            return;
        } catch (error) {
            if (error.status === 409) {
                lock("رمز چت‌روم عوض شده. رمز جدید رو از مدیر گروه بگیر.");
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
    const open = $("emoji-panel").hidden;
    if (open) buildEmoji();
    $("emoji-panel").hidden = !open;
    $("emoji-toggle").setAttribute("aria-expanded", String(open));
});
document.addEventListener("pointerdown", (event) => {
    if (!$("emoji-panel").hidden && !event.target.closest("#emoji-panel, #emoji-toggle")) closeEmoji();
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

// ---------- owner: settings and room password ----------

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
        input.addEventListener("change", () => saveRetention(value));
    });
}
buildRetention();

async function loadSettings() {
    try {
        const data = await api(URLS.settings);
        const value = data.retention_days === null ? "" : String(data.retention_days);
        for (const input of $("retention").querySelectorAll("input")) input.checked = input.value === value;
        $("retention-text").textContent = data.retention_days === null
            ? "پیام‌ها پاک نمی‌شن"
            : `پیام‌ها بعد از ${nf.format(data.retention_days)} روز پاک می‌شن`;
        $("owner-panel").hidden = !data.can_edit;
        for (const input of $("retention").querySelectorAll("input")) input.disabled = !data.can_edit;
    } catch {
        // not critical: the chat works without it
    }
}

async function saveRetention(value) {
    try {
        await api(URLS.settings, {
            method: "POST",
            body: { retention_days: value === "" ? null : Number(value) },
        });
        toast("مدت نگهداری ذخیره شد.", "ok");
    } catch (error) {
        toast(error.message, "error");
    }
    loadSettings();
}


// ---------- owner: members and invites ----------

const dateFmt = new Intl.DateTimeFormat("fa-IR", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });

function personRow(label, meta, buttons) {
    const row = el("li", "person");
    const text = el("div", "member-text");
    text.append(el("span", "member-name", label));
    if (meta) text.append(el("span", "member-meta", meta));
    row.append(text, ...buttons);
    return row;
}

function actionButton(label, onClick) {
    const button = el("button", "text-btn", label);
    button.type = "button";
    button.addEventListener("click", onClick);
    return button;
}

function renderPeople(data) {
    $("people-count").textContent = `${nf.format(data.active)} از ${nf.format(data.capacity)} نفر فعال هستن.`;
    $("people").replaceChildren(...data.members.map((m) => {
        const meta = !m.is_active ? "غیرفعال" : m.is_staff ? "مدیر" : "";
        const buttons = m.is_staff ? [] : [actionButton(
            m.is_active ? "غیرفعال" : "فعال",
            () => ownerAction({ action: m.is_active ? "deactivate" : "activate", id: m.id }),
        )];
        return personRow(m.username, meta, buttons);
    }));
    $("invites").replaceChildren(...data.invites.map((i) => personRow(
        "کد دعوت باز",
        `تا ${dateFmt.format(new Date(i.expires_at))}`,
        [actionButton("لغو", () => ownerAction({ action: "revoke_invite", id: i.id }))],
    )));
}

async function ownerAction(body) {
    try {
        const data = await api(URLS.owner, { method: "POST", body });
        renderPeople(data);
        return data;
    } catch (error) {
        toast(error.message, "error");
        return null;
    }
}

async function loadPeople() {
    try {
        renderPeople(await api(URLS.owner));
    } catch { /* not critical */ }
}

$("people-details").addEventListener("toggle", (event) => { if (event.target.open) loadPeople(); });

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
        await api(URLS.key, {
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
        lock("رمز چت‌روم ثبت شد. حالا با رمز جدید باز کن و رمز رو حضوری به بقیه بده.");
    } catch (error) {
        status(error.message, true);
    } finally {
        button.disabled = false;
        button.classList.remove("busy");
    }
});

if (!window.isSecureContext || !crypto.subtle) {
    showGate("waiting");
    status("این صفحه فقط با HTTPS (یا روی localhost) کار می‌کنه، چون رمزنگاری مرورگر بدون اون خاموشه.", true);
} else {
    start();
}
