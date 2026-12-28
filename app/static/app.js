const dialog = document.getElementById("dialog");
const text = document.body.dataset;
const toast = document.getElementById("toast");
let toastTimer;

function notify(message) {
  toast.textContent = message;
  toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.hidden = true; }, 6000);
}

const dialogBody = document.getElementById("dialog-body");
document.body.addEventListener("htmx:beforeRequest", (e) => {
  if (e.detail.target !== dialogBody || e.detail.requestConfig.verb !== "get") return;
  dialogBody.innerHTML = '<h2 id="dialog-title"></h2><p role="status"></p>';
  dialogBody.firstChild.textContent = text.loadingTitle;
  dialogBody.lastChild.textContent = text.loading;
  if (!dialog.open) dialog.showModal();
});
document.body.addEventListener("htmx:afterSwap", (e) => {
  if (e.detail.target === dialogBody) dialogBody.querySelector("[autofocus]")?.focus();
  if (e.detail.target === readerBody && !reader.open) {
    reader.showModal();
    readerBody.scrollTop = 0;
  }
});
dialog.addEventListener("input", (e) => {
  if (!e.target.matches("[data-filter]")) return;
  const wanted = e.target.value.trim().toLowerCase();
  let shown = 0;
  for (const li of dialog.querySelectorAll(".playlists li")) {
    li.hidden = !li.querySelector("span").textContent.toLowerCase().includes(wanted);
    shown += !li.hidden;
  }
  dialog.querySelector(".empty-list").hidden = shown > 0;
});

const reader = document.getElementById("reader");
const readerBody = document.getElementById("reader-body");
for (const d of [dialog, reader])
  d.addEventListener("click", (e) => {
    if (e.target === d || e.target.closest("[data-close]")) d.close();
  });


// Il menu dell'account si chiude con un clic fuori o con Esc.
const closeMenu = (keep) => document.querySelectorAll("details.account[open]").forEach((d) => { if (d !== keep) d.open = false; });
document.addEventListener("click", (e) => closeMenu(e.target.closest("details.account")));
document.addEventListener("keydown", (e) => {
  const menu = e.key === "Escape" && document.querySelector("details.account[open]");
  if (!menu) return;
  closeMenu();
  menu.querySelector("summary").focus();
});

// La stella vale per il canale: aggiorna tutte le sue card.
document.body.addEventListener("favorite", (e) => {
  for (const b of document.querySelectorAll("[data-channel]"))
    if (b.dataset.channel === e.detail.channel) b.setAttribute("aria-pressed", e.detail.on);
});

// Un video aperto su YouTube esce da "Novità per te".
for (const type of ["click", "auxclick"])
  document.body.addEventListener(type, (e) => {
    const card = e.button < 2 && e.target.closest('a[href*="youtube.com/watch"]')?.closest("[data-video]");
    if (card) fetch(`/videos/${card.dataset.video}/open`, { method: "POST", keepalive: true });
  });

// Al termine di un aggiornamento ricarica il feed, ma solo se si è in cima alla pagina.
let syncing = !!document.querySelector("#status[data-syncing]");
document.body.addEventListener("htmx:afterSettle", () => {
  const now = !!document.querySelector("#status[data-syncing]");
  if (syncing && !now) {
    if (!document.querySelector(".filters")) location.reload();
    else if (scrollY < 200 && !dialog.open) htmx.ajax("GET", "/feed" + location.search, "#feed");
    else notify(text.updated);
  }
  syncing = now;
});

function failed(e, message) {
  if (e.detail.target === dialogBody) dialog.close();
  notify(message);
}
document.body.addEventListener("htmx:responseError", (e) => failed(e, text.failed));
document.body.addEventListener("htmx:sendError", (e) => failed(e, text.offline));

// Un secondo clic su una scheda accesa la spegne. L'attributo ricorda quella accesa prima del clic.
const tabs = (name) => [...document.querySelectorAll(`.chips input[name="${name}"]`)];
const remember = () => document.querySelectorAll(".chips input").forEach((i) => i.toggleAttribute("checked", i.checked));
document.addEventListener("click", (e) => {
  const tab = e.target.closest?.(".chips input");
  if (!tab) return;
  const wasOn = tab.hasAttribute("checked");
  if (wasOn && tab.value) {
    tab.checked = false;
    const all = tabs(tab.name).find((i) => !i.value);
    if (all) all.checked = true;
    tab.dispatchEvent(new Event("change", { bubbles: true }));
  }
  remember();
});

// Con la tastiera i browser ignorano Spazio su una scheda già accesa.
document.addEventListener("keydown", (e) => {
  if (e.key !== " " || !e.target.matches?.(".chips input:checked")) return;
  e.preventDefault();
  if (!e.repeat) e.target.click();
});

// Tornando indietro nella cronologia le schede e la ricerca seguono l'indirizzo.
document.body.addEventListener("htmx:historyRestore", () => {
  const params = new URLSearchParams(location.search);
  for (const name of ["group", "view"])
    for (const i of tabs(name)) i.checked = i.value === (params.get(name) || "");
  const q = document.getElementById("q");
  if (q) q.value = params.get("q") || "";
  remember();
});

// Le schede scorrono in orizzontale anche con la rotella del mouse.
document.addEventListener("wheel", (e) => {
  const row = e.target.closest?.(".chips fieldset");
  if (!row || e.deltaX || row.scrollWidth <= row.clientWidth) return;
  row.scrollLeft += e.deltaY;
  e.preventDefault();
}, { passive: false });
document.querySelectorAll(".chips :checked").forEach((i) => i.parentElement.scrollIntoView({ block: "nearest", inline: "center" }));
