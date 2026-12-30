const grid = document.querySelector("section");
const message = document.querySelector("[role=status]");
const file = document.querySelector("#file");
const save = document.querySelector("#save");
const upload = document.querySelector("#import");
const download = document.querySelector("#export");
const hiddenGrid = document.querySelector("#hidden");
const add = document.querySelector("#add");
const addHeading = document.querySelector("#heading");
const edit = document.querySelector("#edit");
let editing = false;
let loginActive = false;
let users = {};
let slots = [];
let revision;
let dirty = false;
let previewing = false;
let dragging;
let selected = null;
let statuses = {};
const hint = document.querySelector("#hint");
const defaultHint = hint.textContent;
const dashboard = new URL("/", location.href);
dashboard.port = "5000";
document.querySelector("#dashboard").href = dashboard.href;

function actionURL(event, mac = "$mac") {
  const url = new URL("/status/" + event, dashboard);
  // Snom expects literal $ placeholders in both the Web UI and provisioning XML.
  url.search = "?mac=" + mac;
  if (event === "heartbeat" || event === "ready") url.search += "&dnd=$dnd_mode1&calls=$nr_ongoing_calls";
  return url.href;
}

const actionsXML = document.querySelector("#actions-xml");
const actionLines = ["<!-- Aktions-URL -->"];
document.querySelectorAll("#actions input").forEach(input => {
  const event = input.dataset.event;
  input.value = actionURL(event);
  input.onclick = () => input.select();
  const tag = input.dataset.setting || "action_" + event.replace(/-/g, "_") + "_url";
  const xmlURL = input.value.replace(/&/g, "&amp;");
  actionLines.push(`<${tag} perm="R">${xmlURL}</${tag}>`);
});
actionLines.push(
  '<action_poll_mode perm="R">rel</action_poll_mode>',
  '<action_poll_period perm="R">60</action_poll_period>'
);
actionsXML.value = actionLines.join("\n");
actionsXML.onclick = () => actionsXML.select();

const loginForm = document.querySelector("#phone-login form");
const loginButton = loginForm.querySelector("button");
const logout = document.querySelector("#logout");
const forget = document.querySelector("#forget");
const loginResult = document.querySelector("#login-result");

async function phoneLogin(method = "GET") {
  loginButton.disabled = logout.disabled = forget.disabled = true;
  loginResult.textContent = "";
  const options = {method, cache:"no-store", headers:{"X-DND-Login":"manage"}};
  if (method === "PUT") {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(Object.fromEntries(new FormData(loginForm)));
  }
  try {
    const response = await fetch("/api/phone-login", options);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Anmeldung nicht verfügbar.");
    loginActive = data.active;
    logout.hidden = forget.hidden = !loginActive;
    document.querySelector("#login-state").textContent = loginActive ? "· Aktiv" :
      (data.configured ? "· Browser gesperrt" : "· Aus");
    document.querySelector("#login-hint").textContent = loginActive
      ? "Dieser Browser meldet sich an allen Telefonen an. Neue Zugangsdaten melden andere Browser ab."
      : (data.configured
        ? "Die hinterlegten Zugangsdaten einmal eingeben, um diesen Browser freizuschalten."
        : "Den gemeinsamen Webzugang aller Telefone einmal auf dem Monitor hinterlegen.");
    loginButton.textContent = loginActive ? "Zugangsdaten ändern" :
      (data.configured ? "Browser freischalten" : "Anmeldung speichern");
    if (method !== "GET") {
      loginForm.reset();
      loginResult.textContent = loginActive ? "Anmeldung aktiviert." :
        (data.configured ? "Browser abgemeldet." : "Anmeldung gelöscht.");
    }
    updateDots();
  } catch (error) {
    loginResult.textContent = error.message;
  } finally {
    loginButton.disabled = logout.disabled = forget.disabled = false;
  }
}

loginForm.onsubmit = event => {
  event.preventDefault();
  phoneLogin("PUT");
};
logout.onclick = () => phoneLogin("POST");
forget.onclick = () => {
  if (confirm("Die gespeicherte Telefon-Anmeldung für alle Browser löschen?")) phoneLogin("DELETE");
};
phoneLogin();

function select(mac) {
  selected = mac;
  document.querySelectorAll("article").forEach(card => {
    const active = card.dataset.mac === mac;
    card.classList.toggle("selected", active);
    card.querySelector(".position")?.setAttribute("aria-pressed", String(active));
  });
  hint.textContent = mac ? users[mac].name + " · Zielplatz wählen oder mit Esc abbrechen." : defaultHint;
}

document.addEventListener("keydown", event => {
  if (event.key === "Escape") select(null);
});

function changed(text = "Ungespeicherte Änderungen") {
  dirty = true;
  save.disabled = false;
  message.textContent = text;
}

function redraw() {
  render();
  if (previewing) {
    changed("Importvorschau · Mit Speichern übernehmen.");
  } else {
    changed("Speichere …");
    save.click();
  }
}

function move(mac, to) {
  const from = slots.indexOf(mac);
  if (from === to || to < 0 || to >= slots.length) return;
  if (from >= 0) slots[from] = slots[to];
  else if (slots[to]) {
    message.textContent = "Bitte einen freien Platz wählen oder hinzufügen.";
    return;
  }
  slots[to] = mac;
  redraw();
  grid.children[to].querySelector(".position").focus();
}

function phoneLink(link, text, base, path, title) {
  link.textContent = text;
  if (base) {
    link.href = base + path;
    link.title = title + " in neuem Tab öffnen";
  } else {
    link.removeAttribute("href");
    link.removeAttribute("title");
  }
}

function snapshotText(values) {
  const dnd = values?.dnd == null ? "nicht gemeldet" : (values.dnd ? "ein" : "aus");
  return `DND: ${dnd} · Gespräche: ${values?.calls ?? "nicht gemeldet"}`;
}

function updateDots() {
  const labels = {free:"Frei", dialing:"Wählt", ringing:"Klingelt", busy:"Im Gespräch",
    forwarding:"Umgeleitet", dnd:"DND", offline:"Offline", unknown:"Unbekannt"};
  document.querySelectorAll("article[data-mac]").forEach(card => {
    const info = statuses[card.dataset.mac];
    const base = info?.web_url && loginActive
      ? `/api/phone-login/${card.dataset.mac}/${info.ip}/`
      : info?.web_url;
    phoneLink(card.querySelector(".ip"), "IP: " + (info?.ip || "unbekannt"),
      base, "", "Telefonoberfläche");
    phoneLink(card.querySelector(".firmware"), "Firmware: " + (info?.firmware_version || "unbekannt"),
      base, "update.htm", "Firmware-Update");
    card.querySelector(".poll-state").textContent = info?.last_poll_at
      ? "Letzte Poll-Meldung: " + new Date(info.last_poll_at).toLocaleString("de-DE")
      : "Warte auf erste Poll-Meldung";
    card.querySelector(".poll-values").textContent = info?.last_poll_at
      ? snapshotText(info.last_poll_values) : "";
    card.querySelector(".ready-values").textContent = info?.last_ready_at
      ? `Startmeldung: ${new Date(info.last_ready_at).toLocaleString("de-DE")} · ${snapshotText(info.last_ready_values)}`
      : "";
    const state = info?.state || "unknown";
    const dot = card.querySelector("strong");
    dot.className = state;
    dot.textContent = labels[state];
    if (info?.call_forwarding && state !== "forwarding") {
      const note = document.createElement("em");
      note.textContent = labels.forwarding;
      dot.append(note);
    }
  });
}

function cardFor(mac, i) {
  const card = document.querySelector("template").content.firstElementChild.cloneNode(true);
  if (mac) {
    card.dataset.mac = mac;
    card.querySelector("small").textContent = mac;
    const address = card.querySelector(".poll input");
    address.value = actionURL("heartbeat", mac);
    address.onclick = () => address.select();
  } else {
    card.classList.add("empty");
  }
  if (!editing) {
    if (mac) {
      const name = document.createElement("b");
      name.textContent = users[mac].name;
      card.replaceChildren(card.querySelector("strong"), name, card.querySelector("small"),
        card.querySelector(".ip"), card.querySelector(".firmware"), card.querySelector(".poll"));
    } else {
      card.textContent = "Freier Platz";
    }
    return card;
  }
  const [position, prev, next, toggle] = card.querySelectorAll("button");
  const hidden = i < 0;
  position.textContent = hidden ? "Auswählen" : "Platz " + (i + 1);
  card.onclick = event => {
    if (event.target.closest("a[href], input, label, .poll, button:not(.position)")) return;
    if (selected && selected === mac) select(null);
    else if (selected && !hidden) move(selected, i);
    else if (mac) select(mac);
  };
  if (!hidden) {
    card.ondragover = event => {
      if (!dragging) return;
      event.preventDefault();
      card.classList.add("target");
    };
    card.ondragleave = () => card.classList.remove("target");
    card.ondrop = event => {
      event.preventDefault();
      card.classList.remove("target");
      if (dragging) move(dragging, i);
      dragging = null;
    };
  }
  if (!mac) {
    toggle.textContent = "Freien Platz entfernen";
    toggle.onclick = () => { slots.splice(i, 1); redraw(); };
    return card;
  }
  const allowDnd = card.querySelector('[name="allow_dnd"]');
  allowDnd.checked = users[mac].allow_dnd === true;
  allowDnd.onchange = () => {
    users[mac].allow_dnd = allowDnd.checked;
    changed();
  };
  const input = card.querySelector("input");
  input.value = users[mac].name;
  input.setAttribute("aria-label", "Name für " + mac);
  input.oninput = () => { users[mac].name = input.value; changed(); };
  prev.hidden = next.hidden = hidden;
  prev.disabled = i === 0;
  next.disabled = i === slots.length - 1;
  prev.onclick = () => move(mac, i - 1);
  next.onclick = () => move(mac, i + 1);
  toggle.textContent = hidden ? "Einblenden" : "Ausblenden";
  toggle.onclick = () => {
    if (hidden) {
      const free = slots.indexOf(null);
      if (free < 0) slots.push(mac);
      else slots[free] = mac;
    } else slots[i] = null;
    redraw();
  };
  const grip = card.querySelector("span");
  grip.ondragstart = event => {
    select(null);
    dragging = mac;
    event.dataTransfer.setData("text/plain", mac);
    event.dataTransfer.setDragImage(card, 20, 20);
  };
  grip.ondragend = () => { dragging = null; };
  return card;
}

function headingFor(slot, i) {
  const row = document.createElement("div");
  row.className = "heading";
  if (!editing) {
    row.textContent = slot.heading;
    return row;
  }
  row.innerHTML = `<input maxlength="60" aria-label="Zwischenüberschrift">
    <button class="position" aria-label="Überschrift nach oben">↑</button>
    <button aria-label="Überschrift nach unten">↓</button>
    <button>Entfernen</button>`;
  const input = row.querySelector("input");
  input.value = slot.heading;
  input.oninput = () => { slot.heading = input.value; changed(); };
  const [up, down, remove] = row.querySelectorAll("button");
  up.disabled = i === 0;
  down.disabled = i === slots.length - 1;
  up.onclick = () => move(slot, i - 1);
  down.onclick = () => move(slot, i + 1);
  remove.onclick = () => { slots.splice(i, 1); redraw(); };
  return row;
}

function render() {
  select(null);
  dragging = null;
  document.body.classList.toggle("editing", editing);
  edit.setAttribute("aria-pressed", String(editing));
  edit.textContent = editing ? "Bearbeitung beenden" : "Kacheln bearbeiten";
  hint.hidden = document.querySelector("nav").hidden = !editing;
  grid.replaceChildren(...slots.map((slot, i) =>
    slot?.heading !== undefined ? headingFor(slot, i) : cardFor(slot, i)));
  const visible = new Set(slots);
  hiddenGrid.replaceChildren(...Object.keys(users).filter(mac => !visible.has(mac)).map(mac => cardFor(mac, -1)));
  updateDots();
}

edit.onclick = () => perform(async () => {
  if (dirty) {
    if (!confirm("Ungespeicherte Änderungen verwerfen und Bearbeitung beenden?")) return;
    const current = await requestConfig();
    users = current.users;
    slots = current.slots;
    dirty = previewing = false;
    message.textContent = "Ungespeicherte Änderungen verworfen.";
  }
  editing = !editing;
  render();
});

addHeading.onclick = () => {
  slots.push({heading: slots.some(slot => slot?.heading === "Büro") ? "Homeoffice" : "Büro"});
  render();
  changed();
  grid.lastElementChild.querySelector("input").select();
};

add.onclick = () => { slots.push(null); redraw(); };

function display(config) {
  users = config.users;
  slots = config.slots;
  render();
}

function payload() {
  return JSON.stringify({ users, slots }, null, 2);
}

async function requestConfig(method = "GET", body) {
  const headers = { "Content-Type": "application/json" };
  if (method === "PUT") headers["If-Match"] = revision;
  const response = await fetch("/api/config", {method, headers, body});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Konfiguration nicht verfügbar.");
  if (method === "GET") revision = response.headers.get("ETag");
  return data;
}

async function perform(action) {
  edit.disabled = upload.disabled = download.disabled = save.disabled = addHeading.disabled = add.disabled = hiddenGrid.inert = grid.inert = true;
  try {
    await action();
  } catch (error) {
    message.textContent = error.message;
  } finally {
    hiddenGrid.inert = grid.inert = false;
    edit.disabled = addHeading.disabled = add.disabled = upload.disabled = !revision;
    download.disabled = !revision;
    save.disabled = !dirty;
  }
}

upload.onclick = () => file.click();
file.onchange = () => perform(async () => {
  const selected = file.files[0];
  file.value = "";
  if (!selected) return;
  if (selected.size > 1048576) throw new Error("Die Datei darf maximal 1 MB groß sein.");
  const preview = await requestConfig("POST", await selected.text());
  if (dirty && !confirm("Ungespeicherte Änderungen verwerfen?")) return;
  previewing = true;
  display(preview);
  changed("Vorschau · Speichern ersetzt die bisherige Konfiguration. Telefonstatus bleiben erhalten.");
});

download.onclick = () => perform(async () => {
  const json = payload();
  await requestConfig("POST", json);
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([json], {type:"application/json"}));
  link.download = "users.json";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
});

save.onclick = () => perform(async () => {
  await requestConfig("PUT", payload());
  dirty = false;
  previewing = false;
  revision = null;
  display(await requestConfig());
  message.textContent = "Gespeichert · Das Dashboard aktualisiert sich automatisch.";
});

window.onbeforeunload = event => {
  if (dirty) {
    event.preventDefault();
    event.returnValue = "";
  }
};

perform(async () => {
  display(await requestConfig());
  message.textContent = Object.keys(users).length ? Object.keys(users).length + " Telefone" : "Noch keine Telefone. JSON importieren oder ein Telefon melden lassen.";
});

async function pollStatus() {
  try {
    const response = await fetch("/api/status?details=1", {cache:"no-store"});
    if (!response.ok) throw new Error();
    statuses = await response.json();
    if (revision && !grid.inert && !dirty && !selected && !dragging &&
        !document.activeElement.closest("article, .heading") &&
        Object.keys(statuses).some(mac => !Object.hasOwn(users, mac))) {
      await perform(async () => {
        display(await requestConfig());
        message.textContent = "Neue Telefone unter „Ausgeblendet“.";
      });
    }
  } catch {
    statuses = {};
  }
  updateDots();
  setTimeout(pollStatus, 3000);
}
pollStatus();

const update = document.querySelector("#update");
const result = document.querySelector("#result");
const checkButton = document.querySelector("#check-update");
async function updateState(force = false) {
  const headers = force ? {"X-DND-Update":"check"} : {};
  const response = await fetch("/api/update", {headers, cache:"no-store", signal:window.AbortSignal?.timeout?.(5000)});
  if (!response.ok) throw new Error("Update-Status nicht erreichbar.");
  return response.json();
}

const labels = {
  current: "Die installierte Version ist aktuell.",
  checking: "Prüfe GitHub …",
  available: "Eine neue Version ist verfügbar.",
  branch: "Updates benötigen den Git-Branch main.",
  error: "Prüfung fehlgeschlagen. GitHub-Zugriff und lokale Änderungen prüfen.",
  running: "Update läuft …",
  starting: "Update wird gestartet …"
};
const badge = document.querySelector("#release-state");
function showRelease(state, version) {
  if (version) {
    document.querySelectorAll(".revision").forEach(node => node.textContent = version);
  }
  badge.dataset.state = state;
  badge.textContent = {
    current: "Aktuell", available: "Update verfügbar", checking: "Prüfe …",
    starting: "Update startet", running: "Update läuft", branch: "Anderer Branch",
    error: "Prüfung fehlgeschlagen", failed: "Update fehlgeschlagen"
  }[state] || "Unbekannt";
}

let timer;
let installing = false;

checkButton.onclick = () => {
  clearTimeout(timer);
  showRelease("checking");
  result.textContent = labels.checking;
  checkUpdate(true);
};

async function checkUpdate(force = false) {
  checkButton.disabled = update.disabled = true;
  let delay = 30000;
  try {
    const info = await updateState(force);
    if (installing) return;
    showRelease(info.check, info.version);
    update.disabled = info.check !== "available";
    result.textContent = labels[info.check] || "Status unbekannt.";
    checkButton.disabled = ["checking", "running", "starting"].includes(info.check);
    if (checkButton.disabled) delay = 2000;
  } catch (error) {
    checkButton.disabled = false;
    showRelease("error");
    update.disabled = true;
    result.textContent = error.message;
  } finally {
    if (!installing) timer = setTimeout(checkUpdate, delay);
  }
}
checkUpdate();

update.onclick = async () => {
  if (dirty || grid.inert) {
    result.textContent = "Bitte zuerst die Änderungen speichern.";
    return;
  }
  if (!confirm("Neue Version installieren? Die Anzeigen werden kurz unterbrochen.")) return;
  clearTimeout(timer);
  installing = checkButton.disabled = update.disabled = true;
  showRelease("starting");
  try {
    const previous = await updateState();
    const response = await fetch("/api/update", {
      method:"POST", headers:{"X-DND-Update":"start"}
    });
    if (!response.ok) throw new Error((await response.json()).error);
    showRelease("running");
    result.textContent = "Update läuft …";
    for (let i = 0; i < 150; i++) {
      await new Promise(resolve => setTimeout(resolve, 2000));
      let info;
      try { info = await updateState(); } catch { continue; }
      if (info.stamp === previous.stamp || info.state === "running") continue;
      if (info.state === "ok") {
        showRelease(info.check, info.version);
        result.textContent = "Update abgeschlossen. Bitte Seite neu laden.";
        return;
      }
      if (info.state === "failed") throw new Error("Update fehlgeschlagen. Dienstprotokoll prüfen.");
    }
    throw new Error("Kein Ergebnis erhalten. Bitte Dienstprotokoll prüfen.");
  } catch (error) {
    showRelease("failed");
    result.textContent = error.message;
  } finally {
    installing = checkButton.disabled = false;
    timer = setTimeout(checkUpdate, 30000);
  }
};
