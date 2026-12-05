(function () {
  "use strict";
  var root = document.getElementById("watch");
  if (!root) return;
  var token = root.getAttribute("data-token");
  var need = parseInt(root.getAttribute("data-seconds") || "15", 10);
  var bar = document.getElementById("pbar");
  var label = document.getElementById("plabel");
  var tplWait = root.getAttribute("data-wait");
  var tplDone = root.getAttribute("data-done");
  var tplPaused = root.getAttribute("data-paused");
  var watched = 0, sent = false, last = Date.now();

  // light client fingerprint (secondary signal; server uses the httpOnly cookie as primary)
  function cfp() {
    var s = [navigator.userAgent, navigator.language, screen.width + "x" + screen.height,
      screen.colorDepth, new Date().getTimezoneOffset(), navigator.hardwareConcurrency || 0,
      navigator.platform || ""].join("|");
    var h1 = 0xdeadbeef, h2 = 0x41c6ce57;
    for (var i = 0; i < s.length; i++) {
      var c = s.charCodeAt(i);
      h1 = Math.imul(h1 ^ c, 2654435761); h2 = Math.imul(h2 ^ c, 1597334677);
    }
    h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
    h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
    return "c" + (h2 >>> 0).toString(36) + (h1 >>> 0).toString(36);
  }

  function render() {
    var pct = Math.min(100, Math.round(watched / need * 100));
    if (bar) bar.style.width = pct + "%";
    if (!label) return;
    if (sent) label.textContent = tplDone;
    else if (document.hidden) label.textContent = tplPaused;
    else label.textContent = tplWait.replace("{s}", Math.max(0, Math.ceil(need - watched)));
  }

  function complete() {
    if (sent || !token) return;
    sent = true;
    fetch("/api/view/complete", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: token, cfp: cfp() })
    }).catch(function () {});
    render();
    var after = document.getElementById("after-cta");
    if (after) after.classList.remove("hidden");
  }

  // timer only advances while the tab is visible (server enforces the minimum independently)
  setInterval(function () {
    var now = Date.now();
    if (!document.hidden) watched += (now - last) / 1000;
    last = now;
    if (watched >= need + 0.5) complete();
    render();
  }, 500);
  document.addEventListener("visibilitychange", function () { last = Date.now(); render(); });

  // Popunder / Telegram ad slots stored in <template> elements: activate scripts on demand
  function activate(tplId) {
    var tpl = document.getElementById(tplId);
    if (!tpl) return;
    var holder = document.createElement("div");
    holder.className = "ad";
    holder.appendChild(tpl.content.cloneNode(true));
    holder.querySelectorAll("script").forEach(function (old) {
      var s = document.createElement("script");
      for (var i = 0; i < old.attributes.length; i++) s.setAttribute(old.attributes[i].name, old.attributes[i].value);
      s.text = old.text;
      old.parentNode.replaceChild(s, old);
    });
    (document.getElementById("ad-host") || document.body).appendChild(holder);
  }
  var tg = window.Telegram && window.Telegram.WebApp;
  if (tg && tg.initData) { try { tg.ready(); tg.expand(); } catch (e) {} activate("tpl-tma"); }
  activate("tpl-popunder");
  render();
})();
