// The report: keeps itself up to date without losing what you ticked, opened or typed.
const report = () => document.querySelector("#report");
const box = document.querySelector(".box");
const signal = name => htmx.trigger(document.body, name);

// --- Toasts ---------------------------------------------------------------------------------
const toasts = document.querySelector(".toasts");
function toast(text, bad = false) {
  const item = document.createElement("div"), words = document.createElement("p"), close = document.createElement("button");
  item.className = bad ? "toast bad" : "toast";
  words.textContent = text;
  close.type = "button";
  close.setAttribute("aria-label", "Close");
  close.textContent = "×";
  close.onclick = () => item.remove();
  item.append(words, close);
  toasts.append(item);
  while (toasts.children.length > 4) toasts.firstElementChild.remove();
  if (bad) return;  // stays until it is closed
  let left;
  const go = () => { left = setTimeout(() => item.remove(), 7000); };
  item.onpointerenter = item.onfocusin = () => clearTimeout(left);
  item.onpointerleave = item.onfocusout = go;
  go();
}
document.body.addEventListener("toast", e => toast(e.detail.text, e.detail.bad));

// --- Refreshing -----------------------------------------------------------------------------
// The server doesn't know what the reader ticked, opened or typed, so that part stays as it is.
Idiomorph.defaults.callbacks.beforeAttributeUpdated = (name, node) => !(
  (name === "open" && node.matches("details")) ||
  ((name === "checked" || name === "value") && node.matches("input")) ||
  (name === "hidden" && node.matches(".ask")) ||
  (name === "aria-current" && node.matches(".sections a"))
);
let ticks = 0;
function due() {  // asked every 5 seconds: often while something is going on, else once a minute
  ticks += 1;
  return !document.hidden && !box.open && ("working" in report().dataset || ticks % 12 === 0);
}
document.addEventListener("visibilitychange", () => { if (!document.hidden && !box.open) signal("refresh"); });
const logged = () => [...document.querySelectorAll(".log li")];
let seen = logged().length;
document.body.addEventListener("htmx:afterSwap", () => {
  const news = logged().slice(seen).filter(li => !("asked" in li.dataset));
  seen = logged().length;
  for (const li of news.slice(-3)) toast(li.querySelector("span").textContent);
  settle();
});
let refused = false;
document.body.addEventListener("htmx:responseError", e => {
  const { xhr, elt } = e.detail;
  if (elt.matches("form")) {
    let why = "";
    try { why = JSON.parse(xhr.responseText).detail; } catch { /* a page, not a reason */ }
    toast(typeof why === "string" && why ? why : "That didn't work. Try again.", true);
  } else if ([401, 403].includes(xhr.status) && !refused) {
    refused = true;
    toast("You are signed out, so this page no longer updates. Reload it to sign in.", true);
  }
});
document.body.addEventListener("htmx:sendError", e => {
  if (e.detail.elt.matches("form")) toast("Couldn't reach the reviewer. Try again in a moment.", true);
});
document.body.addEventListener("htmx:afterRequest", e => {
  if (!e.detail.successful || !e.detail.elt.matches("form")) return;
  e.detail.elt.elements.note.value = "";
  if (e.detail.elt.matches(".ask")) clear();
});

function settle() {  // after loading and after each refresh
  for (const t of document.querySelectorAll("time")) t.textContent = new Date(t.dateTime).toLocaleString([], { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  choose();
  mark();
}
let picked = null;  // the section last clicked on, which may be too near the end to scroll to
function mark() {  // the section that is being read
  const links = [...document.querySelectorAll(".sections a")];
  const at = links.findLast(a => document.querySelector(a.hash).getBoundingClientRect().top < 80);
  const end = scrollY + innerHeight >= document.documentElement.scrollHeight - 4;
  const current = links.find(a => a.hash === picked) || (end && scrollY ? links.at(-1) : at || links[0]);
  for (const a of links) a.toggleAttribute("aria-current", a === current);
}
addEventListener("scroll", mark, { passive: true });
document.addEventListener("click", e => {
  const link = e.target.closest(".sections a");
  if (!link) return;
  picked = link.hash;
  requestAnimationFrame(mark);
});
for (const name of ["wheel", "touchmove", "keydown"]) addEventListener(name, () => { picked = null; }, { passive: true });

// --- What was ticked, for the reviewer or for a coding agent ---------------------------------
const boxes = () => [...document.querySelectorAll(".pick input")];
const chosen = () => boxes().filter(b => b.checked).map(b => b.value);
function choose() {
  const names = chosen(), ask = document.querySelector(".ask");
  ask.hidden = !names.length;
  ask.elements.items.value = names.join(" ");
  ask.querySelector("strong").textContent = names.length > 4 ? `${names.length} chosen` : names.join(", ");
}
function clear() {
  for (const b of boxes()) b.checked = false;
  choose();
}
async function copy(button) {
  const ask = button.closest(".ask"), names = ask ? chosen() : [], note = ask?.elements.note.value.trim();
  const { agent, pull } = report().dataset;
  const text = `Work on the pull request ${pull}. This says what to do, and how:\n\ncurl -sS "${agent}${names.length ? "?items=" + names.join(",") : ""}"\n` + (note ? `\nAlso: ${note}\n` : "");
  try { await navigator.clipboard.writeText(text); } catch { prompt("Copy this:", text); return; }
  toast("Copied. Paste it into Claude Code, Codex or another agent.");
}
document.addEventListener("change", e => { if (e.target.matches(".pick input")) choose(); });
addEventListener("pageshow", choose);

// --- Pictures, one at a time ------------------------------------------------------------------
const shots = () => [...document.querySelectorAll(".zoom")];
let at = 0;
function show(n) {
  const all = shots();
  at = (n + all.length) % all.length;
  const link = all[at], image = box.querySelector("img"), place = document.createElement("span");
  image.src = box.querySelector("a").href = link.href;
  image.alt = link.dataset.caption;
  place.textContent = `${at + 1} of ${all.length}`;
  box.querySelector("p").replaceChildren(place, link.dataset.caption);
  box.classList.remove("whole");
  for (const b of box.querySelectorAll("[data-step]")) b.hidden = all.length < 2;
  if (!box.open) box.showModal();
}
document.addEventListener("click", e => {
  const link = e.target.closest(".zoom"), button = e.target.closest("button");
  if (link && !(e.metaKey || e.ctrlKey || e.shiftKey)) {
    e.preventDefault();
    show(shots().indexOf(link));
  } else if (button?.matches("[data-copy]")) copy(button);
  else if (button?.matches("[data-clear]")) clear();
});
for (const b of box.querySelectorAll("[data-step]")) b.onclick = () => show(at + +b.dataset.step);
box.querySelector("[data-close]").onclick = () => box.close();
box.querySelector("img").onclick = () => box.classList.toggle("whole");
box.lastElementChild.onclick = e => { if (e.target === e.currentTarget) box.close(); };
box.addEventListener("keydown", e => {
  const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
  if (step && !box.classList.contains("whole")) { e.preventDefault(); show(at + step); }
});
box.addEventListener("close", () => {
  const link = shots()[at];
  link?.closest("details")?.setAttribute("open", "");
  link?.focus();
});
function fromAddress() {  // the pictures on the pull request link to #picture-…
  const n = shots().findIndex(link => "#picture-" + link.dataset.name === location.hash);
  if (n >= 0) show(n);
}
addEventListener("hashchange", fromAddress);

settle();
fromAddress();
