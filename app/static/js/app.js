(function () {
  "use strict";
  var csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  window.SE = { csrf: csrf };

  // ---------------- Telegram Mini App: theme + auto-login via signed initData
  var tg = window.Telegram && window.Telegram.WebApp;
  if (tg && tg.initData) {
    document.body.classList.add("tg");
    try { tg.ready(); tg.expand(); } catch (e) {}
    var authed = (document.querySelector('meta[name="se-auth"]') || {}).content === "1";
    var path = location.pathname;
    var isWatch = /^\/v\//.test(path) || (/^\/admin/.test(path) && path !== "/admin/login");
    if (path === "/admin/login") sessionStorage.removeItem("se_tg_tried");
    var refParam = new URLSearchParams(location.search).get("ref") || "";
    if (!authed && !isWatch && !sessionStorage.getItem("se_tg_tried")) {
      sessionStorage.setItem("se_tg_tried", "1");
      var box = document.getElementById("tg-login");
      if (box) box.classList.remove("hidden");
      fetch("/auth/telegram", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
        body: JSON.stringify({ init_data: tg.initData, ref: refParam })
      }).then(function (r) { return r.json(); }).then(function (j) {
        if (j && j.ok) {
          var p = location.pathname;
          if (p.indexOf("/admin") === 0) { location.href = j.admin ? "/admin" : "/dashboard"; return; }
          location.href = (p === "/" || p === "/login" || p === "/signup") ? "/dashboard" : p;
        } else if (box) { box.classList.add("hidden"); }
      }).catch(function () { if (box) box.classList.add("hidden"); });
    }
  }

  // ---------------- copy buttons: <button data-copy="#inputId">
  document.addEventListener("click", function (ev) {
    var b = ev.target.closest("[data-copy]");
    if (!b) return;
    ev.preventDefault();
    var el = document.querySelector(b.getAttribute("data-copy"));
    var text = el ? (el.value || el.textContent) : b.getAttribute("data-copy");
    var done = function () {
      var old = b.textContent; b.textContent = b.getAttribute("data-done") || "✓";
      setTimeout(function () { b.textContent = old; }, 1400);
    };
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(done, function () { fallback(); });
    } else { fallback(); }
    function fallback() {
      if (el && el.select) { el.select(); try { document.execCommand("copy"); } catch (e) {} }
      done();
    }
  });

  // Open share links inside Telegram properly
  document.addEventListener("click", function (ev) {
    var a = ev.target.closest("a[data-ext]");
    if (!a || !tg || !tg.initData) return;
    ev.preventDefault();
    try {
      if (a.href.indexOf("https://t.me/") === 0) tg.openTelegramLink(a.href);
      else tg.openLink(a.href);
    } catch (e) { location.href = a.href; }
  });

  // confirm() for dangerous admin buttons
  document.addEventListener("submit", function (ev) {
    var f = ev.target;
    if (f.hasAttribute("data-confirm") && !window.confirm(f.getAttribute("data-confirm"))) ev.preventDefault();
  });
})();
