// The shared shell: the section rail, the same on every page. A page includes
// <nav class="rail" data-page="<id>"></nav> and this script. Icons are the game's OFFICIAL
// white-silhouette sprites (dumps/ui_official, served by GET /ui/<category>/<sprite>.png),
// tinted with CSS masks (`.ico`), never hand-drawn.
(function () {
  const SECTIONS = [
    { id: "optimizer", label: "Optimizer", href: "/optimizer", icon: "nav/ui_999_ico_unit.png" },
    { id: "upgrades", label: "Upgrades", href: "/upgrades", icon: "nav/ui_999_ico_arrow.png" },
    { id: "event", label: "Event", href: "/event", icon: "nav/ui_999_ico_event.png" },
    { id: "challenge", label: "Challenge Live", href: "/challenge", icon: "nav/ui_999_ico_player_rank.png" },
    { id: "collection", label: "Collection", href: "/cards", icon: "nav/ui_999_ico_book_open_l.png" },
    { id: "board", label: "Holomem Board", href: "/holoboard", icon: "board/ui_710_ico_star_all_member.png" },
    { id: "gacha", label: "Gacha", href: "/pulls", icon: "nav/ui_999_ico_gift.png" },
    { id: "park", label: "Park", href: "/parkview", icon: "nav/ui_999_ico_map_marker.png" },
    // the game's own Holowork icon; an install whose refresh has not extracted it yet keeps the
    // one it had
    { id: "holowork", label: "Holowork", href: "/holowork", icon: "nav/ui_999_ico_work.png", fallback: "nav/ui_999_ico_sync.png" },
    { id: "resources", label: "Inventory", href: "/inventory", icon: "nav/ui_999_ico_resource_coin.png" },
    // one word wider than the 70 px entry: `fit` tightens its letters so it stays on one line
    { id: "achievements", label: "Achievements", href: "/achievements", icon: "nav/ui_999_ico_medal.png", fit: true },
  ];
  const ico = path => `<i class="ico" style="--ico:url(/ui/${path})" aria-hidden="true"></i>`;
  // The account or the game's data can be read again while a page is open: by a Refresh on another
  // page, or outside the app. Every page asks for the data's stamp when it is shown or focused, and
  // once it moved and no refresh is writing any more, `hb:data` is dispatched on `document`. A page
  // that holds work (a search, a draft, a choice) takes it with preventDefault() and reads again in
  // place; the others load again. Neither happens under the player's hands: it waits until nothing
  // was typed for TYPING_MS. A page whose reading failed says so (`HBShell.again`) and is told again
  // the next time it is shown.
  const ask = () => fetch("/api/app").then(r => r.ok ? r.json() : {}).catch(() => ({}));
  const TYPING_MS = 5000;
  let data, watching = false, typed = -Infinity;
  for (const t of ["keydown", "input"]) document.addEventListener(t, () => { typed = performance.now(); }, true);
  async function moved() {
    if (watching || document.hidden) return;
    watching = true;
    try {
      let app = await ask();
      while (app.data && data && app.data !== data) {
        // written file by file: two equal stamps in a row and no refresh running
        await new Promise(ok => setTimeout(ok, 2000));
        const next = await ask();
        if (next.data === data) return;   // this page's own Refresh read everything meanwhile
        if (next.data === app.data && !next.refreshing && performance.now() - typed >= TYPING_MS) {
          data = next.data;
          if (document.dispatchEvent(new Event("hb:data", { cancelable: true }))) location.reload();
          return;
        }
        app = next;
      }
    } finally { watching = false; }
  }
  document.addEventListener("visibilitychange", moved);
  window.addEventListener("focus", moved);
  function render(nav) {
    const current = nav.dataset.page;
    nav.setAttribute("aria-label", "Sections");
    nav.innerHTML = SECTIONS.map(s =>
      `<a href="${s.href}"${s.fit ? ' class="fit"' : ""}${s.id === current ? ' aria-current="page"' : ""}>
        ${ico(s.fallback || s.icon)}${s.label}</a>`).join("");
    // an icon with a fallback is drawn once the picture is there
    SECTIONS.filter(s => s.fallback).forEach(s => {
      const probe = new Image();
      probe.onload = () => {
        const i = nav.querySelector(`a[href="${s.href}"] .ico`);
        if (i) i.style.setProperty("--ico", `url(/ui/${s.icon})`);
      };
      probe.src = `/ui/${s.icon}`;
    });
    // when the compiled kernels are missing no search can start: every page says it here
    ask().then(app => {
      data = app.data;
      if (app.problem) {
        const el = document.createElement("div");
        el.className = "hb-update hb-stop"; el.setAttribute("role", "alert");
        el.innerHTML = `<div class="hb-update-t"><b>Searches are off</b><span></span></div>`;
        el.querySelector("span").textContent = app.problem;
        (document.querySelector("main") || document.body).prepend(el);
      }
    }).catch(() => {});
    // Inside the desktop app (tools/app/launcher.py) the window exposes its Settings; in a
    // browser there is no such API and no button. pywebview injects the API after load.
    const settings = () => {
      if (!window.pywebview || nav.querySelector(".app-settings")) return;
      const a = document.createElement("a");
      a.href = "#"; a.className = "app-settings";
      a.innerHTML = `${ico("nav/ui_999_ico_menu.png")}Settings`;
      a.onclick = e => { e.preventDefault(); window.pywebview.api.open_settings(); };
      nav.appendChild(a);
    };
    settings();
    window.addEventListener("pywebviewready", settings);
    // a new version published while the app is open: the launcher asks the server every
    // 10 min and calls hbUpdate on the open page; a page opened later asks it itself
    const pending = () => window.pywebview && window.pywebview.api.pending_update &&
      window.pywebview.api.pending_update().then(u => u && window.hbUpdate(u)).catch(() => {});
    pending();
    window.addEventListener("pywebviewready", pending);
    // the admin console: only for this PC's admin key, with the number of people waiting
    fetch("/api/admin/me").then(r => r.ok ? r.json() : {}).then(me => {
      if (!me.admin) return;
      const a = document.createElement("a");
      a.href = "/users";
      if (current === "users") a.setAttribute("aria-current", "page");
      a.innerHTML = `${ico("nav/ui_999_ico_player_rank.png")}Users`;
      a.style.position = "relative";
      nav.insertBefore(a, nav.querySelector(".app-settings"));
      fetch("/api/admin/users").then(r => r.ok ? r.json() : {}).then(d => {
        const n = (d.users || []).filter(u => u.status === "pending").length;
        if (n) a.insertAdjacentHTML("beforeend", `<b style="position:absolute;top:4px;right:10px;min-width:18px;height:18px;border-radius:9px;background:var(--warn);color:#2A2950;font-size:11px;display:grid;place-items:center;padding:0 5px">${n}</b>`);
      });
    }).catch(() => {});
  }
  // the update notice (desktop app only): a band across the top of every page, from the start
  // check or a poll while open, until "Update now" or the close button (the launcher remembers
  // the dismissed version for every page; a newer one shows again)
  window.hbUpdate = u => {
    if (!u || document.getElementById("hb-update")) return;
    const host = document.querySelector("main") || document.body;
    const el = document.createElement("div");
    el.id = "hb-update"; el.className = "hb-update"; el.setAttribute("role", "status");
    const Q = String.fromCharCode(34);   // spelled out: a quote inside a regex trips test_js_syntax
    const esc = s => String(s ?? "").replace(new RegExp("[&<>" + Q + "]", "g"), c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", [Q]: "&quot;" }[c]));
    el.innerHTML = `<div class="hb-update-t">
        <b>holobuilder ${esc(u.latest)} is out${u.state === "required" ? " (required)" : ""}</b>
        ${u.notes ? `<span class="hb-update-n" title="${esc(u.notes)}">${esc(u.notes)}</span>` : ""}
        <small>The app closes, updates in a few seconds and opens again. Your data stays.</small></div>
      <button class="btn small" type="button" data-now>Update now</button>
      <button class="hb-update-x" type="button" data-later aria-label="Dismiss this update notice" title="Dismiss">×</button>`;
    el.querySelector("[data-later]").onclick = () => {
      el.remove();
      if (window.pywebview && window.pywebview.api.dismiss_update) window.pywebview.api.dismiss_update().catch(() => {});
    };
    // the app closes when it goes well; when it does not, it stays and says where the installer is
    el.querySelector("[data-now]").onclick = async e => {
      const b = e.target;
      b.disabled = true; b.textContent = "Updating…";
      const r = await window.pywebview.api.update_now().catch(err => ({ ok: false, error: String(err) }));
      if (!r || r.ok) return;
      b.disabled = false; b.textContent = "Try again";
      el.querySelector("small").innerHTML = esc(r.error) + (r.url ? ` <a href="${esc(r.url)}" target="_blank" rel="noopener">Download the installer</a>` : "");
    };
    host.prepend(el);
  };
  document.querySelectorAll("nav.rail[data-page]").forEach(render);
  // `current()`: the page has just read everything again, its own Refresh included
  // `again()`: it could not read them, so what it shows is still the old data
  window.HBShell = { SECTIONS, idle: () => idle, current: () => ask().then(app => { data = app.data || data; }), again: () => { data = "unread"; } };

  // Idle: no pointer, key, wheel or touch input for IDLE_MS, or the window in the
  // background, or the page hidden. The pages' decorative motion stops while idle (the Live2D
  // leader in hb-live2d.js, the cards' glint in hb-card.css): drawn at the display's refresh
  // rate, it kept the GPU and renderer processes at about two cores on a page nobody touched.
  // Work in progress (the search bar, the chibi runner) keeps moving. `<html data-idle>` and
  // the `hb:idle` / `hb:active` events on `document` carry the state.
  const IDLE_MS = 30000;
  let idle = false, timer = 0, last = -Infinity;
  const set = v => {
    if (v === idle) return;
    idle = v;
    document.documentElement.toggleAttribute("data-idle", v);
    document.dispatchEvent(new Event(v ? "hb:idle" : "hb:active"));
  };
  const rest = () => { clearTimeout(timer); set(true); };
  const poke = () => {
    const now = performance.now();
    if (!idle && now - last < 1000) return;      // a pointer moving fires dozens a second
    last = now;
    clearTimeout(timer);
    set(false);
    timer = setTimeout(rest, IDLE_MS);
  };
  // not `scroll`: the pages scroll themselves (a search's results), and a person scrolling
  // also sends a wheel, key, pointer or touch event
  for (const ev of ["pointermove", "pointerdown", "keydown", "wheel", "touchstart"])
    window.addEventListener(ev, poke, { capture: true, passive: true });
  window.addEventListener("focus", poke);
  window.addEventListener("blur", rest);
  document.addEventListener("visibilitychange", () => (document.hidden ? rest() : poke()));
  poke();
})();
