// Loaded in <head>, before the page paints, so the chosen theme never flashes.
// Not a module on purpose: it has to run synchronously.
(function () {
    var root = document.documentElement;
    var COLORS = { light: "#E9EDF0", dark: "#090D11" };

    function systemTheme() {
        return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    }

    function saved() {
        try { return localStorage.getItem("andarun:theme"); } catch (e) { return null; }
    }

    function apply(theme) {
        root.dataset.theme = theme;
        root.style.colorScheme = theme;
        var meta = document.querySelector('meta[name="theme-color"]');
        if (meta) meta.setAttribute("content", COLORS[theme]);
    }

    apply(saved() === "dark" || saved() === "light" ? saved() : systemTheme());

    // the background pattern: lattice (the default), grid or plain; kept on this device only
    var BACKGROUNDS = ["lattice", "grid", "plain"];
    function savedBackground() {
        try {
            var value = localStorage.getItem("andarun:bg");
            return BACKGROUNDS.indexOf(value) >= 0 ? value : "lattice";
        } catch (e) { return "lattice"; }
    }
    function applyBackground(name) {
        root.dataset.bg = name;
        var buttons = document.querySelectorAll("[data-bg-set]");
        for (var i = 0; i < buttons.length; i++) {
            buttons[i].setAttribute("aria-pressed", String(buttons[i].dataset.bgSet === name));
        }
    }
    root.dataset.bg = savedBackground();

    // follow the system only while the person has not chosen a theme
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", function () {
        if (!saved()) apply(systemTheme());
    });

    document.addEventListener("DOMContentLoaded", function () {
        applyBackground(root.dataset.bg);
        var meta = document.querySelector('meta[name="theme-color"]');
        if (meta) meta.setAttribute("content", COLORS[root.dataset.theme]);
    });

    document.addEventListener("click", function (event) {
        var choice = event.target.closest("[data-bg-set]");
        if (choice) {
            applyBackground(choice.dataset.bgSet);
            try { localStorage.setItem("andarun:bg", choice.dataset.bgSet); } catch (e) { /* private mode */ }
            return;
        }
        var button = event.target.closest("[data-theme-toggle]");
        if (!button) return;
        var next = root.dataset.theme === "dark" ? "light" : "dark";
        apply(next);
        try { localStorage.setItem("andarun:theme", next); } catch (e) { /* private mode */ }
    });
})();
