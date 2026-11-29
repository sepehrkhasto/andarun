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
