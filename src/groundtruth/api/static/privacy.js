"use strict";

/* Issue #104: the public /privacy page shares the app's dual theme.
 * The inline head script (identical to index.html, so the CSP hash
 * covers it) sets data-theme before first paint; this file only
 * wires the toggle and persists the choice under the same key the
 * app uses, so the two pages always agree. No data is fetched and
 * nothing user-derived is rendered here. */
(function () {
  var toggle = document.getElementById("theme-toggle");
  if (!toggle) return;
  function sync() {
    var light =
      document.documentElement.getAttribute("data-theme") === "light";
    toggle.textContent = light ? "Dark theme" : "Light theme";
    toggle.setAttribute(
      "aria-label",
      light ? "Switch to dark theme" : "Switch to light theme"
    );
  }
  toggle.addEventListener("click", function () {
    var next =
      document.documentElement.getAttribute("data-theme") === "light"
        ? "dark"
        : "light";
    document.documentElement.setAttribute("data-theme", next);
    document.documentElement.style.backgroundColor =
      next === "light" ? "#fbf9f5" : "#081425";
    document.documentElement.style.colorScheme = next;
    try {
      window.localStorage.setItem("gt-theme", next);
    } catch (err) {
      /* Private mode / storage disabled: theme applies this visit. */
    }
    sync();
  });
  sync();
})();
