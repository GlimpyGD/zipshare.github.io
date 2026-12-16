document.addEventListener("DOMContentLoaded", () => {
  const toggle = document.getElementById("navToggle");
  const nav = document.getElementById("mainNav");
  if (toggle && nav) toggle.addEventListener("click", () => nav.classList.toggle("open"));

  document.querySelectorAll(".tab").forEach(tab => {
    tab.addEventListener("click", () => {
      document.querySelectorAll(".tab").forEach(t => t.classList.remove("active"));
      document.querySelectorAll(".auth-panel").forEach(p => p.classList.add("hidden"));
      tab.classList.add("active");
      const panel = document.getElementById(tab.dataset.tab);
      if (panel) panel.classList.remove("hidden");
    });
  });

  // Small ambient particle field; purely decorative and disabled for reduced motion.
  if (!window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    const canvas = document.createElement("canvas");
    canvas.setAttribute("aria-hidden", "true");
    Object.assign(canvas.style, {
      position: "fixed", inset: "0", width: "100%", height: "100%",
      pointerEvents: "none", zIndex: "-1", opacity: ".34"
    });
    document.body.appendChild(canvas);
    const ctx = canvas.getContext("2d");
    let dots = [];
    function resize() {
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = innerWidth * dpr; canvas.height = innerHeight * dpr;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      dots = Array.from({length: Math.min(45, Math.floor(innerWidth / 22))}, () => ({
        x: Math.random() * innerWidth, y: Math.random() * innerHeight,
        r: Math.random() * 1.6 + .4, v: Math.random() * .22 + .06,
        hue: Math.random() > .5 ? 190 : 275
      }));
    }
    function draw() {
      ctx.clearRect(0, 0, innerWidth, innerHeight);
      dots.forEach(p => {
        p.y -= p.v; if (p.y < -4) { p.y = innerHeight + 4; p.x = Math.random() * innerWidth; }
        ctx.beginPath(); ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
        ctx.fillStyle = `hsla(${p.hue},95%,72%,.7)`; ctx.fill();
      });
      requestAnimationFrame(draw);
    }
    resize(); addEventListener("resize", resize); draw();
  }
});



/* ZIPSHARE CUSTOMIZATION V1 */
(() => {
  const KEY = "zipshare_preferences_v1";
  const defaults = {
    theme: "dark",
    accent: "#39e7ff",
    font: "normal",
    density: "comfortable",
    corners: "rounded",
    contrast: "normal",
    motion: "normal"
  };

  function validPrefs(value) {
    const p = {...defaults, ...(value || {})};
    const choices = {
      theme: ["dark", "light", "system"],
      font: ["small", "normal", "large", "xlarge"],
      density: ["compact", "comfortable"],
      corners: ["rounded", "square"],
      contrast: ["normal", "high"],
      motion: ["normal", "reduced"]
    };
    for (const [key, values] of Object.entries(choices)) {
      if (!values.includes(p[key])) p[key] = defaults[key];
    }
    if (!/^#[0-9a-fA-F]{6}$/.test(p.accent)) p.accent = defaults.accent;
    return p;
  }

  function readPrefs() {
    try {
      const local = localStorage.getItem(KEY);
      if (local) return validPrefs(JSON.parse(local));
    } catch (_) {}
    return validPrefs(window.ZIPSHARE_SERVER_PREFS || defaults);
  }

  function applyPrefs(p) {
    const theme = p.theme === "system"
      ? (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark")
      : p.theme;
    const body = document.body;
    body.dataset.theme = theme;
    body.dataset.font = p.font;
    body.dataset.density = p.density;
    body.dataset.corners = p.corners;
    body.dataset.contrast = p.contrast;
    body.dataset.motion = p.motion;
    body.style.setProperty("--user-accent", p.accent);
    body.style.setProperty("--user-radius", p.corners === "square" ? "3px" : "18px");
  }

  let prefs = readPrefs();
  applyPrefs(prefs);

  function savePrefs() {
    try {
      localStorage.setItem(KEY, JSON.stringify(prefs));
    } catch (_) {}
    applyPrefs(prefs);
    const form = document.getElementById("customizationForm");
    const status = document.getElementById("settingsStatus");
    if (form && form.dataset.saveUrl) {
      const data = new URLSearchParams();
      data.set("_csrf", form.dataset.csrf || "");
      data.set("preferences", JSON.stringify(prefs));
      fetch(form.dataset.saveUrl, {
        method: "POST",
        headers: {"Content-Type": "application/x-www-form-urlencoded"},
        body: data.toString(),
        credentials: "same-origin"
      }).then(response => {
        if (!response.ok) throw new Error("Save failed");
        if (status) status.textContent = "✓ Preferences saved";
      }).catch(() => {
        if (status) status.textContent = "Saved on this browser; account sync unavailable.";
      });
    } else if (status) {
      status.textContent = "✓ Preferences saved on this browser";
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    const form = document.getElementById("customizationForm");
    if (!form) return;

    for (const [key, value] of Object.entries(prefs)) {
      const control = form.elements.namedItem(key);
      if (control) control.value = value;
    }

    form.querySelectorAll("[name]").forEach(control => {
      control.addEventListener("input", () => {
        prefs[control.name] = control.value;
        savePrefs();
      });
      control.addEventListener("change", () => {
        prefs[control.name] = control.value;
        savePrefs();
      });
    });

    const reset = document.getElementById("resetCustomization");
    if (reset) reset.addEventListener("click", () => {
      prefs = {...defaults};
      for (const [key, value] of Object.entries(prefs)) {
        const control = form.elements.namedItem(key);
        if (control) control.value = value;
      }
      savePrefs();
    });
  });
})();
