const grid = document.getElementById("grid");
const warning = document.getElementById("connection-warning");
let lastRefresh = null;
let latestPhones = [];
const CLICK_COOLDOWN_MS = 5000;
const DIAL_PHASE_MS = 700;
let dialTimer = null;
const cooldownUntil = new Map();
const READ_ONLY_MODE = window.DND_MONITOR_READONLY === true;
const timestamp = new Intl.DateTimeFormat("de-DE", {
  day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit"
});

function getColumnCount() {
  if (window.matchMedia("(max-width: 500px)").matches) {
    return 1;
  }
  if (window.matchMedia("(max-width: 900px)").matches) {
    return 2;
  }
  return 4;
}

// The grid survives each refresh, while the individual tiles are recreated.
function updateDialBlink(active) {
  if (active && dialTimer === null) {
    dialTimer = setInterval(() => grid.classList.toggle("dial-dim"), DIAL_PHASE_MS);
  } else if (!active && dialTimer !== null) {
    clearInterval(dialTimer);
    dialTimer = null;
    grid.classList.remove("dial-dim");
  }
}

function render(phones = latestPhones) {
  latestPhones = phones;
  if (!phones.length) {
    grid.style.removeProperty("grid-template-rows");
    grid.innerHTML = "<p>Noch keine Telefone gemeldet.</p>";
    return;
  }

  const columns = getColumnCount();
  const rows = [];
  let count = 0;
  for (const slot of phones) {
    if (slot?.heading) {
      rows.push("auto");
      count = 0;
    } else if (count++ % columns === 0) {
      rows.push("minmax(min-content, 1fr)");
    }
  }
  grid.style.gridTemplateRows = rows.join(" ");

  const focusedMac = document.activeElement?.dataset.mac;
  grid.innerHTML = "";
  for (const phone of phones) {
    if (!phone) {
      grid.append(document.createElement("div"));
      continue;
    }
    if (phone.heading) {
      const title = document.createElement("h2");
      title.textContent = phone.heading;
      grid.append(title);
      continue;
    }
    const canToggle = phone.allow_dnd && phone.status !== "offline" && !READ_ONLY_MODE;
    const tile = document.createElement(canToggle ? "button" : "article");
    tile.className = `tile ${phone.status}`;

    tile.innerHTML = '<span class="name"></span>';
    tile.firstChild.textContent = phone.display_name;
    const activity = phone.status === "dialing" ? "Wählt" : phone.status === "ringing" ? "Klingelt" : "";
    if (activity || phone.call_forwarding) {
      const label = document.createElement("small");
      label.textContent = activity;
      if (phone.call_forwarding) {
        const forwarding = document.createElement("span");
        forwarding.className = "forwarding-note";
        forwarding.textContent = "Umgeleitet";
        label.append(" ", forwarding);
      }
      tile.append(label);
    }
    if (phone.status === "offline" && phone.last_reachable_at) {
      const seen = document.createElement("time");
      seen.dateTime = phone.last_reachable_at;
      seen.textContent = "Zuletzt erreichbar: " + timestamp.format(new Date(phone.last_reachable_at)) + " Uhr";
      tile.append(seen);
    }

    if (canToggle) {
      tile.type = "button";
      tile.dataset.mac = phone.mac;
      tile.title = "DND am Telefon umschalten";

      const trigger = async () => {
        if (!warning.hidden) return;
        const confirmed = window.confirm(`DND für ${phone.display_name} wirklich umschalten?`);
        if (!confirmed) {
          return;
        }

        const now = Date.now();
        const blockedUntil = cooldownUntil.get(phone.mac) || 0;
        if (now < blockedUntil) {
          const remainingSeconds = Math.ceil((blockedUntil - now) / 1000);
          alert(`Bitte ${remainingSeconds}s warten (Cooldown).`);
          return;
        }

        cooldownUntil.set(phone.mac, now + CLICK_COOLDOWN_MS);

        try {
          const response = await fetch(`/api/phones/${encodeURIComponent(phone.mac)}/dnd`, {
            method: "POST",
          });
          if (!response.ok) {
            const payload = await response.json().catch(() => ({}));
            const errorMessage = payload.detail || payload.error || `HTTP ${response.status}`;
            alert(`Webhook fehlgeschlagen für ${phone.display_name}: ${errorMessage}`);
          }
        } catch (error) {
          alert(`Webhook fehlgeschlagen für ${phone.display_name}: ${String(error)}`);
        }
      };

      tile.addEventListener("click", trigger);
    }

    grid.appendChild(tile);
    if (canToggle && phone.mac === focusedMac) tile.focus({preventScroll: true});
  }
}

async function refresh() {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 6000);
  try {
    const response = await fetch("/api/phones", {
      cache: "no-store", signal: controller.signal
    });
    if (!response.ok) throw new Error("HTTP " + response.status);
    const payload = await response.json();
    const slots = Array(payload.size ?? payload.phones.length).fill(null);
    payload.phones.forEach((phone, i) => slots[phone.position ?? i] = phone);
    for (const item of payload.headings ?? []) slots[item.position] = item;
    render(slots);
    lastRefresh = new Date();
    warning.hidden = true;
    updateDialBlink(payload.phones.some(phone => phone.status === "dialing"));
  } catch (error) {
    updateDialBlink(false);
    if (warning.hidden) {
      const state = lastRefresh
        ? "Letzter Stand: " + timestamp.format(lastRefresh) + " Uhr."
        : "Noch keine Daten empfangen.";
      warning.textContent = "Keine Verbindung zum Monitor. " + state + " Neuer Versuch läuft automatisch.";
      warning.hidden = false;
      console.warn("Live-Ansicht konnte nicht aktualisiert werden", error);
    }
  } finally {
    clearTimeout(timeout);
    setTimeout(refresh, 1500);
  }
}

window.addEventListener("resize", () => { if (lastRefresh) render(); });
refresh();
