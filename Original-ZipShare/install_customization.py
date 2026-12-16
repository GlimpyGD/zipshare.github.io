from pathlib import Path
from datetime import datetime
import shutil

ROOT = Path(__file__).resolve().parent
APP = ROOT / "app.py"
BASE = ROOT / "templates" / "base.html"
CSS = ROOT / "static" / "style.css"
JS = ROOT / "static" / "app.js"
SETTINGS = ROOT / "templates" / "settings.html"

files = [APP, BASE, CSS, JS]
for f in files:
    if not f.exists():
        raise SystemExit(f"Missing required file: {f}")

stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
backup = ROOT / "customization_backups" / stamp
backup.mkdir(parents=True, exist_ok=True)

for f in files:
    shutil.copy2(f, backup / f.name)

if SETTINGS.exists():
    shutil.copy2(SETTINGS, backup / SETTINGS.name)

app = APP.read_text()
base = BASE.read_text()
css = CSS.read_text()
js = JS.read_text()

marker = "# ZIPSHARE_CUSTOMIZATION_V1"
if marker in app:
    raise SystemExit("Customization already installed. No files changed.")

if "import json" not in app:
    app = app.replace("import os\n", "import os\nimport json\n", 1)

db_marker = 'guest = conn.execute("SELECT id FROM users WHERE username=\'Guest\'").fetchone()'
db_code = '''
        conn.execute("""
            CREATE TABLE IF NOT EXISTS user_preferences (
                user_id INTEGER PRIMARY KEY,
                preferences TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL DEFAULT '',
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            )
        """)
'''
if db_marker not in app:
    raise SystemExit("Could not locate guest database initialization. No app changes made.")
app = app.replace(db_marker, db_code + "\n        " + db_marker, 1)

route_marker = 'if __name__ == "__main__":'
if route_marker not in app:
    raise SystemExit("Could not locate application startup section.")

routes = r'''
# ZIPSHARE_CUSTOMIZATION_V1
CUSTOMIZATION_DEFAULTS = {
    "theme": "dark",
    "accent": "#39e7ff",
    "font": "normal",
    "density": "comfortable",
    "corners": "rounded",
    "contrast": "normal",
    "motion": "normal"
}

def clean_preferences(value):
    import re
    if not isinstance(value, dict):
        value = {}
    result = dict(CUSTOMIZATION_DEFAULTS)

    allowed = {
        "theme": {"dark", "light", "system"},
        "font": {"small", "normal", "large", "xlarge"},
        "density": {"compact", "comfortable"},
        "corners": {"rounded", "square"},
        "contrast": {"normal", "high"},
        "motion": {"normal", "reduced"}
    }

    for key, choices in allowed.items():
        candidate = value.get(key)
        if isinstance(candidate, str) and candidate in choices:
            result[key] = candidate

    accent = value.get("accent")
    if isinstance(accent, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", accent):
        result["accent"] = accent.lower()

    return result


def get_saved_preferences():
    if not session.get("user_id") or session.get("is_guest"):
        return dict(CUSTOMIZATION_DEFAULTS)

    row = get_db().execute(
        "SELECT preferences FROM user_preferences WHERE user_id=?",
        (session["user_id"],)
    ).fetchone()

    if not row:
        return dict(CUSTOMIZATION_DEFAULTS)

    try:
        return clean_preferences(json.loads(row["preferences"]))
    except (ValueError, TypeError):
        return dict(CUSTOMIZATION_DEFAULTS)


@app.context_processor
def inject_customization_preferences():
    prefs = dict(CUSTOMIZATION_DEFAULTS)
    if session.get("user_id") and not session.get("is_guest"):
        try:
            prefs = get_saved_preferences()
        except sqlite3.Error:
            pass
    return {"zipshare_server_preferences": prefs}


@app.route("/settings", methods=["GET"])
def settings():
    return render_template(
        "settings.html",
        preferences=get_saved_preferences()
    )


@app.route("/settings/save", methods=["POST"])
def save_settings():
    raw = request.form.get("preferences", "")
    try:
        submitted = json.loads(raw)
    except (ValueError, TypeError):
        return ("Invalid preferences", 400)

    prefs = clean_preferences(submitted)

    # Browser storage is the primary preference store, including for guests.
    # Registered users also receive a server-side copy for other devices.
    if session.get("user_id") and not session.get("is_guest"):
        get_db().execute("""
            INSERT INTO user_preferences(user_id, preferences, updated_at)
            VALUES(?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                preferences=excluded.preferences,
                updated_at=excluded.updated_at
        """, (
            session["user_id"],
            json.dumps(prefs),
            now_text()
        ))
        get_db().commit()

    return ("OK", 200)

'''

app = app.replace(route_marker, routes + "\n" + route_marker, 1)

# Add a customization link for guests, logged-in users and visitors.
nav_marker = '<a href="{{ url_for(\'index\') }}">Explore</a>'
if nav_marker not in base:
    raise SystemExit("Could not find Explore navigation link. No template changes made.")

base = base.replace(
    nav_marker,
    nav_marker + '\n      <a href="{{ url_for(\'settings\') }}">Customize</a>',
    1
)

prefs_script = '''
  <script>
    window.ZIPSHARE_SERVER_PREFS = {{ zipshare_server_preferences|tojson }};
  </script>
'''
if "ZIPSHARE_SERVER_PREFS" not in base:
    base = base.replace(
        '  <script src="{{ url_for(\'static\', filename=\'app.js\') }}"></script>',
        prefs_script + '\n  <script src="{{ url_for(\'static\', filename=\'app.js\') }}"></script>',
        1
    )

css_addition = r'''

/* ZIPSHARE CUSTOMIZATION V1 */
:root {
  --user-accent: #39e7ff;
  --user-radius: 18px;
  --user-font-scale: 1;
}
body { font-size: calc(16px * var(--user-font-scale)); }
.button, .upload-card, .auth-card, .form-card, .searchbar,
.library-item, .creator-banner, .flash {
  border-radius: var(--user-radius);
}
.user-accent { color: var(--user-accent) !important; }
.button.primary {
  background: linear-gradient(105deg, var(--user-accent), #7952e9);
}
body[data-theme="light"] {
  --bg: #f2f5fc;
  --panel: #ffffff;
  --panel2: #e8edf8;
  --text: #17213a;
  --muted: #596781;
  --line: rgba(30, 50, 90, .17);
  color: var(--text);
  background: #f2f5fc;
}
body[data-theme="light"] .topbar {
  background: rgba(248,250,255,.94);
}
body[data-theme="light"] .topbar nav { color: #34425e; }
body[data-theme="light"] .topbar nav a:hover { color: #111a30; }
body[data-theme="light"] .upload-card,
body[data-theme="light"] .auth-card,
body[data-theme="light"] .form-card,
body[data-theme="light"] .library-item {
  background: #fff;
  color: #17213a;
}
body[data-theme="light"] .hero-copy,
body[data-theme="light"] .section-head,
body[data-theme="light"] .upload-content h3,
body[data-theme="light"] .empty-state h3 {
  color: #17213a;
}
body[data-theme="light"] .searchbar,
body[data-theme="light"] .auth-panel input,
body[data-theme="light"] .form-card input:not([type=file]),
body[data-theme="light"] .form-card textarea,
body[data-theme="light"] .form-card select {
  background: #fff;
  color: #17213a;
}
body[data-theme="light"] .button.ghost {
  color: #24314d;
}
body[data-theme="light"] .nav-toggle { color: #17213a; }
body[data-theme="light"] .topbar nav.open { background: #f8faff; }
body[data-theme="light"] .ambient { opacity: .07; }
body[data-theme="light"]:before { opacity: .05; }

body[data-contrast="high"] {
  --line: rgba(255,255,255,.55);
  --muted: #d3ddf2;
}
body[data-theme="light"][data-contrast="high"] {
  --line: rgba(0,0,0,.55);
  --muted: #303b50;
}
body[data-density="compact"] .shell { padding-top: 20px; }
body[data-density="compact"] .upload-grid { gap: 10px; }
body[data-density="compact"] .upload-content { padding: 10px; }
body[data-corners="square"] {
  --user-radius: 3px;
}
body[data-font="small"] { --user-font-scale: .88; }
body[data-font="normal"] { --user-font-scale: 1; }
body[data-font="large"] { --user-font-scale: 1.12; }
body[data-font="xlarge"] { --user-font-scale: 1.25; }
body[data-motion="reduced"] *,
body[data-motion="reduced"] *:before,
body[data-motion="reduced"] *:after {
  animation-duration: .001ms !important;
  animation-iteration-count: 1 !important;
  scroll-behavior: auto !important;
  transition-duration: .001ms !important;
}
.settings-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit,minmax(220px,1fr));
  gap: 15px;
}
.setting-card {
  padding: 17px;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: var(--user-radius);
}
.setting-card label {
  display: block;
  margin-bottom: 8px;
  color: var(--muted);
  font-size: 13px;
}
.setting-card select, .setting-card input[type=color] {
  width: 100%;
  min-height: 42px;
  border: 1px solid var(--line);
  border-radius: 9px;
  padding: 8px;
  background: var(--panel2);
  color: var(--text);
}
.settings-status {
  min-height: 24px;
  color: var(--user-accent);
  font-size: 13px;
  margin-top: 15px;
}
'''

css += "\n" + css_addition

js_addition = r'''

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
'''

js += "\n" + js_addition

settings_html = r'''{% extends "base.html" %}
{% block title %}Customization{% endblock %}
{% block content %}
<section class="page-heading">
  <div class="eyebrow">YOUR ZIPSHARE EXPERIENCE</div>
  <h1>Customize <span class="gradient-text">ZipShare.</span></h1>
  <p>Make the community feel like yours. Your preferences save automatically.</p>
</section>

<form id="customizationForm"
      data-save-url="{{ url_for('save_settings') }}"
      data-csrf="{{ csrf_token() }}">
  <div class="settings-grid">
    <div class="setting-card">
      <label for="theme">Appearance</label>
      <select id="theme" name="theme">
        <option value="dark">Dark</option>
        <option value="light">Light</option>
        <option value="system">Follow device</option>
      </select>
    </div>
    <div class="setting-card">
      <label for="accent">Accent color</label>
      <select id="accent" name="accent">
        <option value="#39e7ff">Neon cyan</option>
        <option value="#ff4fc8">Pink</option>
        <option value="#9b70ff">Purple</option>
        <option value="#398bff">Blue</option>
        <option value="#4ee6a8">Green</option>
        <option value="#ff647c">Red</option>
        <option value="#ffd166">Gold</option>
      </select>
      <label for="customAccent">Custom color</label>
      <input id="customAccent" type="color" value="#39e7ff">
    </div>
    <div class="setting-card">
      <label for="font">Font size</label>
      <select id="font" name="font">
        <option value="small">Small</option>
        <option value="normal">Normal</option>
        <option value="large">Large</option>
        <option value="xlarge">Extra large</option>
      </select>
    </div>
    <div class="setting-card">
      <label for="density">Layout spacing</label>
      <select id="density" name="density">
        <option value="comfortable">Comfortable</option>
        <option value="compact">Compact</option>
      </select>
    </div>
    <div class="setting-card">
      <label for="corners">Corner style</label>
      <select id="corners" name="corners">
        <option value="rounded">Rounded</option>
        <option value="square">Square</option>
      </select>
    </div>
    <div class="setting-card">
      <label for="contrast">Contrast</label>
      <select id="contrast" name="contrast">
        <option value="normal">Normal</option>
        <option value="high">High contrast</option>
      </select>
    </div>
    <div class="setting-card">
      <label for="motion">Animations</label>
      <select id="motion" name="motion">
        <option value="normal">Normal</option>
        <option value="reduced">Reduced motion</option>
      </select>
    </div>
  </div>
  <p id="settingsStatus" class="settings-status" role="status" aria-live="polite">
    Changes save automatically.
  </p>
  <button type="button" class="button ghost" id="resetCustomization">
    Reset to defaults
  </button>
</form>
<script>
(() => {
  const select = document.getElementById("accent");
  const picker = document.getElementById("customAccent");
  if (!select || !picker) return;
  picker.value = select.value;
  select.addEventListener("change", () => {
    picker.value = select.value;
  });
  picker.addEventListener("input", () => {
    let option = [...select.options].find(o => o.value === picker.value);
    if (!option) {
      option = new Option("Custom color", picker.value);
      select.add(option);
    }
    select.value = picker.value;
    select.dispatchEvent(new Event("change", {bubbles:true}));
  });
})();
</script>
{% endblock %}
'''

APP.write_text(app)
BASE.write_text(base)
CSS.write_text(css)
JS.write_text(js)
SETTINGS.write_text(settings_html)

print("\nZIPSHARE CUSTOMIZATION V1 INSTALLED!")
print("Backup:", backup)
print("Settings page: /settings")
print("Guest preferences: browser storage")
print("Registered preferences: browser storage + SQLite")
print("Existing database and uploads were not reset.")
