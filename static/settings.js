const grid = document.querySelector("section");
const message = document.querySelector("[role=status]");
const file = document.querySelector("#file");
const save = document.querySelector("#save");
const upload = document.querySelector("#import");
const download = document.querySelector("#export");
let rows = [];
let revision;
let dirty = false;
let dragging;
let selectedIndex = null;
const hint = document.querySelector("#hint");
const defaultHint = hint.textContent;
const dashboard = new URL("/", location.href);
dashboard.port = "5000";
document.querySelector("#dashboard").href = dashboard.href;

function select(index) {
  selectedIndex = index;
  Array.from(grid.children).forEach((card, i) => {
    card.classList.toggle("selected", index === i);
    card.querySelector(".position").setAttribute("aria-pressed", String(index === i));
  });
  hint.textContent = index === null ? defaultHint :
    "Platz " + (index + 1) + " ausgewählt. Zielplatz anklicken oder erneut klicken zum Abbrechen.";
}

document.addEventListener("keydown", event => {
  if (event.key === "Escape") select(null);
});

function changed(text = "Ungespeicherte Änderungen") {
  dirty = true;
  save.disabled = false;
  message.textContent = text;
}

function move(from, to) {
  if (from === to || to < 0 || to >= rows.length) return;
  rows.splice(to, 0, rows.splice(from, 1)[0]);
  rows.forEach((row, i) => row.id = i + 1);
  render();
  grid.children[to].querySelector("input").focus();
  changed();
}

function render() {
  grid.replaceChildren();
  select(null);
  rows.forEach((row, i) => {
    const card = document.querySelector("template").content.firstElementChild.cloneNode(true);
    card.querySelector("small").textContent = row.mac;
    const input = card.querySelector("input");
    input.value = row.name;
    input.setAttribute("aria-label", "Name für " + row.mac);
    input.oninput = () => {
      row.name = input.value;
      changed();
    };
    const [position, prev, next] = card.querySelectorAll("button");
    position.textContent = "Platz " + (i + 1);
    card.onclick = event => {
      if (event.target.closest("input, button:not(.position)")) return;
      if (selectedIndex === null) select(i);
      else if (selectedIndex === i) select(null);
      else move(selectedIndex, i);
    };
    prev.disabled = i === 0;
    next.disabled = i === rows.length - 1;
    prev.onclick = () => move(i, i - 1);
    next.onclick = () => move(i, i + 1);
    const grip = card.querySelector("span");
    grip.ondragstart = event => {
      select(null);
      dragging = i;
      event.dataTransfer.setData("text/plain", row.mac);
      event.dataTransfer.setDragImage(card, 20, 20);
    };
    grip.ondragend = () => { dragging = undefined; };
    card.ondragover = event => {
      if (dragging === undefined) return;
      event.preventDefault();
      card.classList.add("target");
    };
    card.ondragleave = () => card.classList.remove("target");
    card.ondrop = event => {
      event.preventDefault();
      card.classList.remove("target");
      if (dragging !== undefined) move(dragging, i);
      dragging = undefined;
    };
    grid.append(card);
  });
}

function display(users) {
  rows = Object.entries(users).map(([mac, entry]) => ({ mac, ...entry }));
  rows.sort((a,b) => (a.id ?? 1000000) - (b.id ?? 1000000)
    || (a.name.toLowerCase() < b.name.toLowerCase() ? -1 :
        a.name.toLowerCase() > b.name.toLowerCase() ? 1 : a.mac.localeCompare(b.mac)));
  render();
}

function payload() {
  const users = Object.fromEntries(rows.map(({mac, name, id}) => [mac, {name, id}]));
  return JSON.stringify({ users }, null, 2);
}

async function requestConfig(method = "GET", body) {
  const headers = { "Content-Type": "application/json" };
  if (method === "PUT") headers["If-Match"] = revision;
  const response = await fetch("/api/config", {method, headers, body});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Konfiguration nicht verfügbar.");
  if (method === "GET") revision = response.headers.get("ETag");
  return data.users;
}

async function perform(action) {
  upload.disabled = download.disabled = save.disabled = grid.inert = true;
  try {
    await action();
  } catch (error) {
    message.textContent = error.message;
  } finally {
    grid.inert = false;
    upload.disabled = !revision;
    download.disabled = !rows.length;
    save.disabled = !dirty;
  }
}

upload.onclick = () => file.click();
file.onchange = () => perform(async () => {
  const selected = file.files[0];
  file.value = "";
  if (!selected) return;
  if (selected.size > 1048576) throw new Error("Die Datei darf maximal 1 MB groß sein.");
  const users = await requestConfig("POST", await selected.text());
  if (dirty && !confirm("Ungespeicherte Änderungen verwerfen?")) return;
  display(users);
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
  message.textContent = rows.length ? rows.length + " Telefone" : "Noch keine Telefone. JSON importieren oder ein Telefon melden lassen.";
});
