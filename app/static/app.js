const dialog = document.getElementById("dialog");
const text = document.body.dataset;
const toast = document.getElementById("toast");
let toastTimer;

const hold = (ms) => { clearTimeout(toastTimer); toastTimer = setTimeout(() => {
  if (toast.matches(":hover, :focus-within")) hold(ms); else { toast.hidden = true; nextNotice(); }
}, ms); };
function notify(message, action, run, ms = 7000) {
  toast.textContent = message;
  if (action) {
    const b = document.createElement("button");
    b.textContent = action;
    b.addEventListener("click", run);
    toast.append(b);
  }
  // Una finestra aperta blocca tutto ciò che sta fuori: l'avviso deve starci dentro.
  ([...document.querySelectorAll("dialog[open]")].pop() || document.body).append(toast);
  toast.hidden = false;
  hold(ms);
}

const dialogBody = document.getElementById("dialog-body");
document.body.addEventListener("htmx:beforeRequest", (e) => {
  if (e.detail.elt.matches("[data-opens]")) return;  // risponde subito: si apre già pronta
  if (e.detail.target !== dialogBody || e.detail.requestConfig.verb !== "get") return;
  dialogBody.innerHTML = '<h2 id="dialog-title"></h2><p role="status"></p>';
  dialogBody.firstChild.textContent = text.loadingTitle;
  dialogBody.lastChild.textContent = text.loading;
  if (!dialog.open) dialog.showModal();
});
document.body.addEventListener("htmx:afterSwap", (e) => {
  if (e.detail.requestConfig?.elt.matches("[data-opens]") && !dialog.open) dialog.showModal();
  if (e.detail.target === dialogBody) dialogBody.querySelector("[autofocus]")?.focus();
  if (e.detail.target === readerBody && !reader.open) {
    reader.showModal();
    history.pushState({ reader: true }, "");
  }
  if (e.detail.target === readerBody) nowReading();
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
for (const d of [dialog, reader])
  d.addEventListener("close", () => { if (d.contains(toast)) document.body.append(toast); });

// --- schede ---
const cardOf = (id) => document.getElementById("v-" + id);
const act = (root, name) => root?.querySelector(`[data-act="${name}"]`);
const cards = () => [...document.querySelectorAll("#feed .card:not([hidden])")];
function neighbour(card, step, wanted = () => true) {
  const all = [...document.querySelectorAll("#feed .card")];
  for (let i = all.indexOf(card) + step; all[i]; i += step)
    if (!all[i].hidden && wanted(all[i])) return all[i];
}

// Il pannello di lettura: segna il video come visto e prepara il riassunto successivo.
const reading = () => readerBody.querySelector("[data-reading]")?.dataset.reading;
const readable = (card) => act(card, "summary")?.hasAttribute("hx-get");
const nextToRead = () => cardOf(reading()) && neighbour(cardOf(reading()), 1, readable);
function nowReading() {
  cardOf(reading())?.classList.add("seen");
  const next = act(readerBody, "next");
  next.hidden = !nextToRead();
  if (!reader.contains(document.activeElement)) (next.hidden ? readerBody.querySelector("[data-close]") : next).focus();
}
function readNext() {
  const card = nextToRead();
  if (card) act(card, "summary").click(); else reader.close();
}
readerBody.addEventListener("click", (e) => {
  const name = e.target.closest("[data-act]")?.dataset.act;
  if (name === "next") readNext();
  if (name === "hide") {
    act(cardOf(reading()), "hide")?.click();
    readNext();
  }
});
// A pieno schermo il tasto Indietro del browser chiude la lettura invece di lasciare il feed.
let returning = false;
addEventListener("popstate", (e) => {
  if (!returning && !reader.open) return;
  e.stopImmediatePropagation();  // htmx ricaricherebbe la pagina
  returning = false;
  if (dialog.open) dialog.close();
  if (reader.open) reader.close();
}, true);
reader.addEventListener("close", () => {
  if (history.state?.reader) {
    returning = true;
    history.back();
  }
  const card = cardOf(reading());
  act(card?.hidden ? neighbour(card, 1) || neighbour(card, -1) : card, "title")?.focus();
});

// Chiedere un riassunto risponde subito: la scheda dice "in coda" prima ancora della risposta del server.
const asking = new WeakMap();
document.body.addEventListener("htmx:beforeRequest", (e) => {
  const { requestConfig: { verb, path }, target: card, xhr } = e.detail;
  if (verb !== "post" || !/^\/videos\/[^/]+\/summary$/.test(path) || !card?.matches(".card")) return;
  if (card.ariaBusy === "true") return e.preventDefault();
  const old = card.querySelector(".state"), state = document.createElement("p");
  state.className = "state";
  state.setAttribute("role", "status");
  state.textContent = text.queued;
  if (old) old.replaceWith(state); else card.querySelector(".text").append(state);
  card.ariaBusy = "true";
  asking.set(xhr, () => { card.ariaBusy = null; if (old) state.replaceWith(old); else state.remove(); });
});
document.body.addEventListener("htmx:afterRequest", (e) => {
  const undoAsk = asking.get(e.detail.xhr);
  if (undoAsk) e.detail.successful ? checkJobs() : undoAsk();
});

// L'esito dei riassunti chiesti arriva con un avviso, ovunque si sia nell'app. Si controlla solo se ce n'è in corso.
const notices = [];
let jobsTimer, since = 0;
try { since = +localStorage.getItem("jobs") || 0; } catch {}
function nextNotice() {
  if (!toast.hidden || !notices.length) return;
  const { id, ok, message } = notices.shift();
  notify(message, ok && text.read, () => {
    toast.hidden = true;
    if (dialog.open) dialog.close();
    htmx.ajax("GET", `/videos/${id}/summary`, "#reader-body").then(nextNotice);
  }, ok ? 7000 : 10000);
}
async function checkJobs() {
  clearTimeout(jobsTimer);
  let wait = 15000;
  try {
    const r = await fetch("/jobs?since=" + since);
    if (r.ok) {
      const { since: seen, pending, events } = await r.json();
      since = seen;
      try { localStorage.setItem("jobs", since); } catch {}
      notices.push(...events);
      nextNotice();
      wait = pending && 4000;
    }
  } catch {}  // server non raggiungibile: si riprova
  clearTimeout(jobsTimer);
  if (wait) jobsTimer = setTimeout(checkJobs, wait);
}
checkJobs();

// Nascondere toglie la scheda; l'avviso permette di rimetterla dov'era.
let undo;
function undoLast() {
  const run = undo;
  undo = null;
  if (!run) return;
  toast.hidden = true;
  run();
  nextNotice();
}
function undoable(message, run) {
  undo = run;
  notify(message, text.undo, undoLast);
}
function undoHide(id) {
  const card = cardOf(id);
  if (card) focusNext = { id, name: "hide" };
  htmx.ajax("POST", `/videos/${id}/hide`, { target: card || "#feed", swap: card ? "outerHTML" : "none", values: { undo: 1 } })
    .then(() => { if (!card) reloadFeed(); });
}
document.body.addEventListener("videohidden", (e) => {
  undoable(text.hidden, () => undoHide(e.detail.id));
});
const reloadFeed = () => htmx.ajax("GET", "/feed" + location.search, "#feed");

// Il segnalibro mette e toglie da "Da vedere"; dentro la lista, toglierlo fa sparire la scheda.
const post = (url, values) => htmx.ajax("POST", url, { target: "#feed", swap: "none", values });
const inSaved = () => new URLSearchParams(location.search).get("group") === "saved";
const mark = (b, on) => b.setAttribute("aria-pressed", on);
document.body.addEventListener("saved", (e) => {
  const { id, on } = e.detail;
  document.querySelectorAll("[data-save]").forEach((b) => { if (b.dataset.save === id) mark(b, on); });
  if (!inSaved()) return;
  const card = cardOf(id);
  if (on) {
    if (!card) reloadFeed();
    else if (card.hidden) {
      focusNext = { id, name: "save" };
      htmx.ajax("GET", "/videos/" + id, { target: card, swap: "outerHTML" });
    }
    return;
  }
  undoable(text.removed, () => post(`/videos/${id}/save`, { on: 1 }));
  if (!card) return;
  // Un segnaposto, come per Nascondi: la scheda può tornare dov'era.
  const gap = document.createElement("article"), focused = card.contains(document.activeElement);
  gap.className = "card";
  gap.id = card.id;
  gap.hidden = true;
  const to = neighbour(card, 1) || neighbour(card, -1);
  card.replaceWith(gap);
  if (focused) act(to, "save")?.focus();
  if (!cards().length && !document.querySelector("#feed .more")) reloadFeed();
});
document.body.addEventListener("savedcleared", () => {
  document.querySelectorAll("[data-save]").forEach((b) => mark(b, false));
  undoable(text.cleared, () => post("/saved/clear", { undo: 1 }));
  if (inSaved()) reloadFeed();
  tabs("group").find((i) => i.checked)?.focus({ preventScroll: true });
});
document.body.addEventListener("savedrestored", () => reloadFeed());
document.body.addEventListener("playlistended", (e) => {
  if (!dialog.open) notify(e.detail.ok ? text.ready : text.stopped);
  else if (e.detail.ok) fetch("/saved/playlist?new=1");  // esito già visto
});

// Quando una scheda viene sostituita, il fuoco resta sullo stesso comando o passa al video successivo.
let focusNext;
document.body.addEventListener("htmx:beforeSwap", (e) => {
  const card = e.detail.target;
  if (!card?.matches?.(".card") || !card.contains(document.activeElement)) return;
  focusNext = { id: card.id.slice(2), name: document.activeElement.dataset.act,
    still: e.detail.requestConfig?.elt === card };  // aggiornamento automatico: la pagina non si muove
});
document.body.addEventListener("htmx:afterSettle", () => {
  if (!focusNext) return;
  const { id, name, still } = focusNext;
  focusNext = null;
  let card = cardOf(id);
  if (card?.hidden) card = neighbour(card, 1) || neighbour(card, -1);
  if (!cards().length && !document.querySelector("#feed .more")) reloadFeed();
  if (reader.open) return;
  const to = act(card, name) || act(card, "title");
  to?.focus({ preventScroll: true });
  if (!still) to?.scrollIntoView({ block: "nearest" });
});

// --- scorciatoie ---
let hovering = false;
document.addEventListener("pointermove", (e) => { if (e.pointerType === "mouse") hovering = true; }, { passive: true });
const keysOn = () => { try { return localStorage.getItem("keys") !== "off"; } catch { return true; } };
const showKeys = () => document.querySelectorAll("[data-keys]").forEach((i) => { i.checked = keysOn(); });
showKeys();
document.body.addEventListener("htmx:afterSettle", showKeys);
document.addEventListener("change", (e) => {
  if (e.target.matches("[data-keys]")) try { localStorage.setItem("keys", e.target.checked ? "on" : "off"); } catch {}
});
function current() {
  const over = document.querySelector("#feed .card:hover"), focused = document.activeElement.closest?.("#feed .card");
  return hovering ? over || focused : focused || over;
}
function move(step) {
  const card = current();
  const head = document.querySelector(".top").getBoundingClientRect().bottom;
  const to = card ? neighbour(card, step) : cards().find((c) => c.getBoundingClientRect().top >= head - 1);
  hovering = false;
  if (!to) return;
  act(to, "title").focus({ preventScroll: true });
  to.scrollIntoView({ block: "nearest" });
}
document.addEventListener("keydown", (e) => {
  if (e.key === "Tab") hovering = false;
  if (e.ctrlKey || e.metaKey || e.altKey || e.repeat && !"jk".includes(e.key) || dialog.open || !keysOn()) return;
  if (e.target.matches?.("textarea, select, input:not([type=radio], [type=checkbox])")) return;
  const key = e.key.toLowerCase();
  if (key === "u") undoLast();
  else if (reader.open) {
    if (key === "j") readNext();
    else if ("hps".includes(key)) act(readerBody, { h: "hide", p: "playlist", s: "save" }[key]).click();
    else return;
  }
  else if (key === "j" || key === "k") move(key === "j" ? 1 : -1);
  else {
    const button = act(current(), { r: "summary", s: "save", p: "playlist", h: "hide" }[key]);
    if (!button) return;
    button.focus({ preventScroll: true });
    button.click();
  }
  e.preventDefault();
});

// --- testata ---
const head = document.querySelector(".top");
const chips = document.querySelector(".chips");
new ResizeObserver(() => {
  const root = document.documentElement.style;
  const tuck = chips && innerWidth <= 640 ? chips.offsetTop - 4 : 0;
  root.setProperty("--tuck", tuck + "px");
  root.setProperty("--head", head.offsetHeight - tuck + "px");
}).observe(head);

// Frecce e sfumature delle etichette, solo dal lato in cui c'è altro.
const rows = document.querySelectorAll(".chips, .chips fieldset");
function edges(row) {
  const left = row.scrollLeft > 2, right = row.scrollWidth - row.clientWidth - row.scrollLeft > 2;
  row.classList.toggle("edge-l", left);
  row.classList.toggle("edge-r", right);
  const box = row.parentElement;
  if (!box.matches(".scroller")) return;
  box.querySelector(".prev").hidden = !left;
  box.querySelector(".next").hidden = !right;
}
const watchRows = new ResizeObserver((list) => list.forEach((r) => edges(r.target)));
for (const row of rows) {
  watchRows.observe(row);
  row.addEventListener("scroll", () => edges(row), { passive: true });
}
document.querySelector(".scroller")?.addEventListener("click", (e) => {
  const arrow = e.target.closest(".prev, .next");
  if (!arrow) return;
  const row = arrow.parentElement.querySelector("fieldset");
  row.scrollBy({ left: (arrow.matches(".next") ? .7 : -.7) * row.clientWidth,
    behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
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
    const link = e.button < 2 && e.target.closest('a[href*="youtube.com/watch"]');
    if (!link) return;
    const id = link.closest("[data-video]")?.dataset.video || reading();
    cardOf(id)?.classList.add("seen");
    fetch(`/videos/${id}/open`, { method: "POST", keepalive: true });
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
  const row = [...rows].find((r) => r.contains(e.target) && r.scrollWidth > r.clientWidth && getComputedStyle(r).overflowX === "auto");
  if (!row || e.deltaX) return;
  row.scrollLeft += e.deltaY;
  e.preventDefault();
}, { passive: false });
document.querySelectorAll(".chips :checked").forEach((i) => i.parentElement.scrollIntoView({ block: "nearest", inline: "center" }));
