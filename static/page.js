// Loaded by every page. First, the light/dark choice saved on this device (Settings, Display).
// Then, for the pages the dashboard shows in its main panel (Banks, Reminders, Household, People, Settings, Help): inside
// that panel the page drops its own top bar, and links to the other panel pages or to the dashboard switch the
// dashboard's view instead of opening a second page inside the frame.
// Views of one page (pills under the title). Switching only swaps what is shown: it never navigates, so the
// browser does not jump to an element that happens to share the view's name, and the page does not scroll.
window.initViews = (list) => {
  const bar = document.getElementById("views");
  const secs = [...document.querySelectorAll("[data-view]")];
  const show = (id) => {
    if (!list.some(([v]) => v === id)) id = list[0][0];
    for (const s of secs) s.hidden = s.dataset.view !== id;
    for (const b of bar.children) b.setAttribute("aria-selected", String(b.dataset.view === id));
  };
  for (const [id, label] of list) {
    const b = document.createElement("button");
    b.type = "button"; b.textContent = label; b.dataset.view = id; b.setAttribute("role", "tab");
    b.addEventListener("click", () => { history.replaceState(null, "", "#" + id); show(id); });
    bar.append(b);
  }
  show(location.hash.slice(1));
  return show;
};

(() => {
  try {
    const theme = localStorage.getItem("rexbank-theme");
    if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
  } catch (e) { /* storage blocked: follow the device */ }
  if (window.top === window.self) return;
  document.documentElement.classList.add("embedded");
  const views = { "/": "today", "/banks": "banks", "/reminders": "reminders", "/household": "household", "/users": "people", "/settings": "settings", "/help": "help" };
  addEventListener("click", (e) => {
    const a = e.target.closest && e.target.closest("a[href]");
    if (!a || e.defaultPrevented || e.button || e.metaKey || e.ctrlKey || e.shiftKey) return;
    const u = new URL(a.href, location.href);
    if (u.origin !== location.origin) return;
    // A link within this page (#section, or "#" for the top). The panel is as tall as the page, so the dashboard
    // is what scrolls: move it to the section instead of letting the browser look for it inside the panel.
    if ((a.getAttribute("href") || "").startsWith("#")) {
      e.preventDefault();
      const target = u.hash.length > 1 ? document.getElementById(decodeURIComponent(u.hash.slice(1))) : null;
      if (u.hash.length > 1 && !target) return;
      const frame = window.frameElement;
      if (!frame) return;
      const y = target ? frame.getBoundingClientRect().top + target.getBoundingClientRect().top + parent.scrollY - 16 : 0;
      const smooth = !matchMedia("(prefers-reduced-motion: reduce)").matches;
      parent.scrollTo({ top: Math.max(0, y), behavior: smooth ? "smooth" : "auto" });
      if (target && target.tabIndex >= 0 || target && target.hasAttribute("tabindex")) target.focus({ preventScroll: true });  // skip links
      return;
    }
    const view = views[u.pathname];
    if (view === undefined) return;
    e.preventDefault();
    parent.location.hash = "#" + (u.pathname === "/" && u.hash ? u.hash.slice(1) : view);
  });
})();
