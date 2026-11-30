// Login / signup card. The flip itself is pure CSS (two radio buttons); this
// only sizes the card to the visible side, keeps the address bar in step and
// moves the focus. Without JavaScript the card still flips.
(() => {
    const root = document.querySelector(".flip");
    if (!root) return;
    const stage = root.querySelector(".flip-stage");
    const faces = { login: root.querySelector(".face.front"), signup: root.querySelector(".face.back") };
    const urls = { login: root.dataset.loginUrl, signup: root.dataset.signupUrl };
    const titles = { login: root.dataset.loginTitle, signup: root.dataset.signupTitle };
    const PAD = 40;        // room for the card shadow, which the clip would cut off
    const fineKeyboard = !window.matchMedia("(pointer: coarse)").matches;

    const side = () => root.querySelector(".flip-radio:checked").value;
    const fit = () => { stage.style.height = `${faces[side()].offsetHeight + PAD}px`; };
    const focusFirst = () => faces[side()].querySelector("input:not([type=hidden]):not([type=checkbox])")?.focus({ preventScroll: true });

    fit();
    requestAnimationFrame(() => root.classList.add("ready"));         // no height animation on the first draw
    const observer = new ResizeObserver(fit);                          // errors, font loading, rotation of the phone
    observer.observe(faces.login);
    observer.observe(faces.signup);

    for (const radio of root.querySelectorAll(".flip-radio")) {
        radio.addEventListener("change", () => {
            fit();
            history.replaceState(null, "", urls[side()]);
            document.title = titles[side()];
            if (fineKeyboard) setTimeout(focusFirst, 450);
        });
    }
    if (fineKeyboard) focusFirst();
})();

// a show/hide button on every password field (one small eye, no extra libraries)
for (const input of document.querySelectorAll('.auth-card input[type="password"]')) {
    const wrap = document.createElement("span");
    wrap.className = "pw-wrap";
    input.replaceWith(wrap);
    const button = document.createElement("button");
    button.type = "button";
    button.className = "pw-toggle";
    button.setAttribute("aria-label", "نمایش رمز");
    button.setAttribute("aria-pressed", "false");
    const icon = (name) => {
        const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
        svg.setAttribute("class", "icon sm");
        const use = document.createElementNS("http://www.w3.org/2000/svg", "use");
        use.setAttribute("href", `#i-${name}`);
        svg.append(use);
        return svg;
    };
    button.append(icon("eye"));
    button.addEventListener("click", () => {
        const show = input.type === "password";
        input.type = show ? "text" : "password";
        button.setAttribute("aria-pressed", String(show));
        button.setAttribute("aria-label", show ? "پنهان کردن رمز" : "نمایش رمز");
        button.replaceChildren(icon(show ? "eye-off" : "eye"));
    });
    wrap.append(input, button);
}
