"use strict";

const TABS = { "to-review": "to review", passed: "passed", approved: "approved" };
const COLUMNS = { description: "Item", quantity: "Qty", unit_price: "Price", amount: "Amount" };

const main = document.getElementById("main");
const message = document.getElementById("message");
const done = document.getElementById("done");
let opened = 0; // goes up with every new view, so that late answers for an old one are ignored
let hasUnsaved = () => false;

// --- small helpers ---------------------------------------------------------------------------

/** An element. Text goes in as text, never as HTML, because it can come from a document. */
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

/** Show a problem, or good news, or neither. */
function say(problem, news = "") {
  message.textContent = problem;
  message.hidden = !problem;
  done.textContent = news;
  done.hidden = !news;
}

// Requests go out one after another, so that saves arrive in the order they were made
let queue = Promise.resolve();

function call(path, body) {
  const send = async () => {
    let response;
    try {
      response = await fetch(`/api/${path}`, body && {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
    } catch {
      throw new Error("The review server does not answer. Is it still running?");
    }
    const answer = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(typeof answer.detail === "string" ? answer.detail : "That did not work.");
    }
    return answer;
  };
  const result = queue.then(send);
  queue = result.catch(() => {});
  return result;
}

// --- the list --------------------------------------------------------------------------------

async function showTabs(current) {
  const { counts, documents } = await call(`documents?status=${encodeURIComponent(current)}`);
  document.getElementById("tabs").replaceChildren(
    ...Object.entries(TABS).map(([slug, status]) => {
      const name = status[0].toUpperCase() + status.slice(1);
      const link = el("a", { href: `#/${slug}`, textContent: `${name} ${counts[status]}` });
      if (status === current) link.setAttribute("aria-current", "page");
      return link;
    }),
  );
  return { counts, documents };
}

async function showList(slug) {
  const view = opened;
  const { counts, documents } = await showTabs(TABS[slug]);
  if (view !== opened) return;
  document.title = "OmniDocs review";
  if (!documents.length) {
    const none = Object.values(counts).every((count) => !count);
    const text = none ? "No documents yet. Read a file first, and it shows up here."
      : slug === "to-review" ? "Nothing is waiting for you." : "No documents here.";
    main.replaceChildren(el("p", { className: "empty", textContent: text }));
    return;
  }
  const rows = documents.map((d) =>
    el("li", {}, el("a", { href: `#/document/${d.id}` },
      el("strong", { textContent: d.vendor ?? "Vendor not known" }),
      el("span", { className: "total", textContent: d.total ? `${d.currency ?? ""} ${d.total}` : "" }),
      el("span", { className: "file", textContent: d.name }),
      d.reasons.length ? el("span", { className: "reasons", textContent: d.reasons.join("; ") }) : null)));
  main.replaceChildren(el("div", { className: "list" }, el("ul", {}, ...rows)));
}

// --- one document ----------------------------------------------------------------------------

async function showDocument(id) {
  const view = opened;
  let doc = await call(`documents/${id}`);
  await showTabs(doc.status);
  if (view !== opened) return;
  document.title = `${doc.name} - OmniDocs review`;

  const pages = pageImages(doc);
  const locked = () => doc.status === "approved";

  /** Send one change and show the result. Gives back the error text, or null if it worked. */
  async function send(path, body = {}) {
    try {
      const answer = await call(`documents/${id}/${path}`, body);
      if (view !== opened) return null;
      doc = answer;
      say("");
      update();
      return null;
    } catch (error) {
      return error.message;
    }
  }
  const decide = (field, action, value = null) => send("decisions", { field, action, value });

  const notes = el("ul", { className: "notes" });
  const rows = doc.fields.map((field) => fieldRow(field.name, { decide, locked, show: pages.show }));
  const items = itemTable({ decide, locked, show: pages.show });
  const finish = el("div", { className: "finish" });

  function update() {
    notes.replaceChildren(
      ...doc.warnings.map((text) => el("li", { className: "doubt", textContent: text })),
      doc.spot_check && !locked() ? el("li", { className: "quiet", textContent: "Picked for a spot check." }) : "",
    );
    rows.forEach((row) => row.update(doc.fields.find((field) => field.name === row.name)));
    items.update(doc.items);
    updateFinish();
  }

  function updateFinish() {
    const sums = doc.sums.map(({ status, detail }) =>
      el("p", {
        className: status === "failed" ? "error" : "good",
        textContent: `${status === "failed" ? "Does not add up" : "Adds up"}: ${detail}`,
      }));
    if (doc.verdict === "unchecked") {
      sums.push(el("p", { className: "doubt", textContent: "No sum confirms the total. Compare it with the page." }));
    }
    const button = locked()
      ? el("button", { textContent: "Reopen", onclick: reopen })
      : el("button", { textContent: "Approve", className: "main", onclick: approve });
    // Keep the button itself when it stays the same, so that a click during an update is not lost
    const old = finish.querySelector("button");
    finish.replaceChildren(...sums, old?.textContent === button.textContent ? old : button);
  }

  async function reopen() {
    const error = await send("reopen");
    if (error) return say(error);
    await showTabs(doc.status);
  }

  async function approve() {
    await queue; // a value typed just before this click is saved first
    const stuck = rows.find((row) => row.blocked()) ?? (items.blocked() ? items : null);
    if (stuck) {
      say(stuck === items ? "Save the items first." : "One field still needs a decision.");
      stuck.focus();
      return;
    }
    const error = await send("approve");
    if (error) return say(error);
    if (view !== opened) return;
    const { documents } = await call(`documents?status=${encodeURIComponent("to review")}`);
    if (view === opened) location.hash = documents.length ? `#/document/${documents[0].id}` : "#/to-review";
  }

  hasUnsaved = () => rows.some((row) => row.unsaved()) || items.unsaved();
  main.replaceChildren(
    el("div", { className: "document" },
      pages.node,
      el("div", { className: "side" },
        el("div", { className: "fields" },
          el("h1", { textContent: doc.name }), notes,
          el("h2", { textContent: "Fields" }), ...rows.map((row) => row.node),
          items.node),
        finish)));
  update();
  main.focus({ preventScroll: true });
}

/** The page images, with a frame around the place that a value came from. */
function pageImages(doc) {
  const svg = (tag) => document.createElementNS("http://www.w3.org/2000/svg", tag);
  const node = el("div", { className: "pages" });
  const pages = new Map();
  for (const number of doc.pages) {
    const image = el("img", { src: `/api/documents/${doc.id}/pages/${number}`, alt: `Page ${number}` });
    const layer = svg("svg");
    // The boxes are in pixels of the image, so the drawing uses the same size
    const fit = () => layer.setAttribute("viewBox", `0 0 ${image.naturalWidth} ${image.naturalHeight}`);
    image.addEventListener("load", fit);
    const page = el("div", { className: "page" }, image, layer);
    pages.set(number, { page, layer, image });
    node.append(page);
  }
  if (!doc.pages.length) {
    node.append(el("p", { className: "empty", textContent: "The page images are gone. Read the file again." }));
  }

  function show(place) {
    pages.forEach(({ layer }) => layer.replaceChildren());
    const target = place && pages.get(place.page);
    if (!target || !target.image.naturalWidth) return;
    const [left, top, right, bottom] = place.box;
    const gap = target.image.naturalWidth / 200;
    const frame = svg("rect");
    const size = { x: left - gap, y: top - gap, width: right - left + 2 * gap, height: bottom - top + 2 * gap };
    Object.entries(size).forEach(([name, value]) => frame.setAttribute(name, value));
    target.layer.append(frame);
    const box = frame.getBoundingClientRect();
    const area = node.getBoundingClientRect();
    if (box.top < area.top || box.bottom > area.bottom) {
      node.scrollBy({ top: box.top - area.top - area.height / 3 });
    }
  }
  return { node, show };
}

/** One field: what the machine read, and what the person says about it. */
function fieldRow(name, { decide, locked, show }) {
  let field;
  let error = null;
  const input = el("input", { id: `field-${name}`, autocomplete: "off", spellcheck: false });
  const label = el("label", { htmlFor: input.id });
  const under = el("div", { className: "under", id: `under-${name}` });
  input.setAttribute("aria-describedby", under.id);
  const node = el("div", { className: "field" }, el("div", { className: "line" }, label, input), under);

  const unsaved = () => input.value !== (field.value ?? "");

  async function act(action, value) {
    // Text typed meanwhile must stay, so remember what was in the box when this was sent
    const typed = input.value;
    error = await decide(name, action, value);
    if (!error && input.value === typed) input.value = field.value ?? "";
    draw();
  }

  function save() {
    if (!unsaved()) {
      error = null;
      draw();
    } else if (input.value.trim() || input.validity.badInput) {
      act("value", input.value);
    } else {
      error = "Empty. If the page does not show it, choose Not on page.";
      draw();
    }
  }

  input.addEventListener("change", save);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      input.value = field.value ?? "";
      error = null;
      draw();
    }
  });
  node.addEventListener("focusin", () => show(field.machine.place));
  node.addEventListener("click", () => show(field.machine.place));

  function draw() {
    const { machine, decision, doubt } = field;
    const parts = [];
    const buttons = [];
    const add = (text, action, value) =>
      buttons.push(el("button", { type: "button", textContent: text, onclick: () => act(action, value) }));

    if (error) parts.push(el("div", { className: "error", textContent: error }));
    if (doubt) parts.push(el("div", { className: "doubt", textContent: doubt[0].toUpperCase() + doubt.slice(1) }));
    if (decision === "absent") parts.push(el("div", { className: "quiet", textContent: "Not on the page" }));
    if (decision && machine.value && machine.value !== field.value) {
      parts.push(el("div", { className: "quiet", textContent: `The machine read: ${machine.value}` }));
    }
    if (doubt && machine.place) {
      parts.push(el("div", { className: "quiet", textContent: `On the page: ${machine.place.text}` }));
    }
    if (!locked()) {
      if (doubt) machine.options.forEach((option) => add(option, "value", option));
      if (decision) add("Undo", "undo");
      else if (doubt || error) add("Not on page", "absent");
    }
    if (buttons.length) parts.push(el("div", { className: "actions" }, ...buttons));
    under.replaceChildren(...parts);
    node.classList.toggle("open", Boolean(doubt || error));
    input.setAttribute("aria-invalid", String(Boolean(error)));
  }

  return {
    name,
    node,
    unsaved,
    blocked: () => Boolean(error || field.doubt || unsaved()),
    focus: () => input.focus(),
    update(next) {
      const untouched = !field || !unsaved();
      const first = !field;
      field = next;
      if (first) {
        label.textContent = field.label;
        input.type = field.kind === "date" ? "date" : "text";
        if (field.kind === "amount") input.inputMode = "decimal";
      }
      if (untouched) input.value = field.value ?? "";
      input.disabled = locked();
      draw();
    },
  };
}

/** The items are saved together, because rows can be added and removed. */
function itemTable({ decide, locked, show }) {
  let items;
  let changed = false;
  let version = 0; // goes up with every change, to notice typing while a save is on its way
  let error = null;
  const body = el("tbody");
  const head = el("tr", {}, ...Object.entries(COLUMNS).map(([name, text]) =>
    el("th", { textContent: text, scope: "col", className: name === "description" ? "" : "number" })), el("th"));
  const table = el("table", {}, el("thead", {}, head), body);
  const under = el("div");
  const node = el("section", { className: "items" }, el("h2", { textContent: "Items" }), table, under);

  function touch() {
    changed = true;
    version += 1;
    draw();
  }

  function addRow(cells = {}) {
    const row = el("tr");
    for (const [name, title] of Object.entries(COLUMNS)) {
      const cell = cells[name] ?? { value: null, options: [], status: "missing", place: null };
      const input = el("input", { value: cell.value ?? "", autocomplete: "off", spellcheck: false, disabled: locked() });
      input.name = name;
      input.setAttribute("aria-label", title);
      if (cell.status === "unclear" || cell.status === "unreadable") {
        input.classList.add("unsure");
        if (cell.options.length === 1) input.value = cell.options[0];
        else input.placeholder = cell.options.join(" or ") || cell.place?.text || "";
        input.title = cell.options.length === 1 ? "Not certain. Compare it with the page." : input.placeholder;
      } else {
        input.title = input.value;
      }
      if (name !== "description") input.inputMode = "decimal";
      input.addEventListener("input", touch);
      input.addEventListener("focus", () => show(cell.place));
      row.append(el("td", { className: name === "description" ? "" : "number" }, input));
    }
    const remove = el("button", { type: "button", textContent: "×", title: "Remove this item", hidden: locked() });
    remove.setAttribute("aria-label", "Remove this item");
    remove.addEventListener("click", () => {
      row.remove();
      touch();
    });
    row.append(el("td", {}, remove));
    body.append(row);
    return row;
  }

  async function save() {
    const open = [...body.querySelectorAll("input.unsure")].find((input) => !input.value.trim() && input.placeholder);
    if (open && !open.dataset.asked) {
      // Saving it empty is allowed, but only on purpose
      open.dataset.asked = "yes";
      error = "One marked cell is empty. Fill it in, or save again to leave it empty.";
      draw();
      open.focus();
      return;
    }
    const rows = [...body.rows]
      .map((row) => Object.fromEntries([...row.querySelectorAll("input")].map((i) => [i.name, i.value.trim()])))
      .filter((row) => Object.values(row).some(Boolean));
    await act("value", rows);
  }

  async function act(action, value) {
    const sent = version;
    const before = changed;
    changed = false; // so that the answer is drawn
    error = await decide("items", action, value);
    if (error || sent !== version) changed = before || sent !== version;
    draw();
  }

  function draw() {
    const parts = [];
    const buttons = [];
    if (error) parts.push(el("p", { className: "error", textContent: error }));
    if (items.doubt) parts.push(el("p", { className: "doubt", textContent: `${items.doubt[0].toUpperCase()}${items.doubt.slice(1)}. Check the marked cells, then save.` }));
    if (!body.rows.length) parts.push(el("p", { className: "quiet", textContent: "No items." }));
    if (!locked()) {
      buttons.push(el("button", { type: "button", textContent: "Add item", onclick: () => {
        const row = addRow();
        touch();
        row.querySelector("input").focus();
      } }));
      if (changed || items.doubt) {
        buttons.push(el("button", { type: "button", textContent: "Save items", className: "main", onclick: save }));
      }
      if (items.decision || changed) {
        buttons.push(el("button", { type: "button", textContent: "Undo", onclick: () => {
          if (!changed) return act("undo");
          changed = false;
          error = null;
          fill();
          draw();
        } }));
      }
      parts.push(el("div", { className: "actions" }, ...buttons));
    }
    table.hidden = !body.rows.length;
    under.replaceChildren(...parts);
  }

  function fill() {
    body.replaceChildren();
    items.rows.forEach(addRow);
  }

  return {
    node,
    unsaved: () => changed,
    blocked: () => Boolean(changed || error || items.doubt),
    focus: () => (body.querySelector("input.unsure") ?? under.querySelector("button")).focus(),
    update(next) {
      // Draw the rows again only if they are different, so that the cursor is not lost
      const same = items && JSON.stringify([items.rows, items.decision]) === JSON.stringify([next.rows, next.decision]);
      const lockChanged = Boolean(body.querySelector("input")?.disabled) !== locked();
      items = next;
      if ((!same && !changed) || lockChanged) fill();
      draw();
    },
  };
}

// --- export ----------------------------------------------------------------------------------

async function exportFiles() {
  try {
    const { counts } = await call("documents");
    const ready = counts.passed + counts.approved;
    if (!ready) return say("There is nothing to export yet. Approve a document first.");
    el("a", { href: "/api/export", download: "" }).click();
    const waiting = counts["to review"];
    say("", `Exporting ${ready} ${ready === 1 ? "document" : "documents"}.` +
      (waiting ? ` ${waiting} still waiting for review ${waiting === 1 ? "is" : "are"} left out.` : ""));
  } catch (error) {
    say(error.message);
  }
}

document.getElementById("export").addEventListener("click", exportFiles);

// --- moving between views --------------------------------------------------------------------

let here = null;

async function route() {
  if (location.hash === here) return;
  if (hasUnsaved() && !confirm("Some changes are not saved. Leave anyway?")) {
    location.hash = here;
    return;
  }
  here = location.hash;
  hasUnsaved = () => false;
  opened += 1;
  say("");
  const [, slug, id] = here.split("/");
  try {
    if (slug === "document" && /^\w+$/.test(id ?? "")) await showDocument(id);
    else await showList(slug in TABS ? slug : "to-review");
  } catch (error) {
    main.replaceChildren();
    say(error.message);
  }
}

window.addEventListener("hashchange", route);
window.addEventListener("beforeunload", (event) => {
  if (hasUnsaved()) event.preventDefault();
});
route();
