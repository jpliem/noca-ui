"use strict";
const $ = id => document.getElementById(id), log = $("log"), SVG = "http://www.w3.org/2000/svg";
const STATUS = {running: "Working", awaiting_input: "Needs you", succeeded: "Done", failed: "Failed", stopped: "Stopped", paused: "Paused", planning: "Making a plan", pausing: "Finishing a step", interrupted: "Cut off"};
const LOOKS = {computer: "Look at the screen", accessibility: "Read the window", wait: "Wait a moment", propose_plan: "Make a plan",
  terminate: "Finish this step", assess: "Check the work", transfer_artifact: "Move a file", transfer_status: "Check the file transfer",
  task_command: "Calculate", local_command: "Calculate", local_file: "Work on a note", step_details: "Look back at an earlier step"};
const BROWSE = {init: "Open the browser", back: "Go back", refresh: "Reload the page", content: "Read the page", state: "Look at the page",
  scroll: "Scroll the page", new_tab: "Open a new tab", switch_tab: "Switch tab", close_tab: "Close a tab", cleanup: "Close the browser",
  downloads: "Check downloads", clipboard_read: "Read the clipboard", paste: "Paste"};
// What NOCA's own words mean for a person.
const PROBLEMS = {service_http_404: "The item it wanted is no longer there.", browser_session_lost: "The browser was closed.", ServiceError: "This action did not work.",
  model_request_budget_exhausted: "It used all the model calls it may make for one task.", step_budget_exhausted: "It used all the steps it may take for one task."};
const REASONS = {target_changed: "The page or screen changed by itself while it waited for you.",
  unresolved_action: "Its last action did not finish cleanly, so it does not know whether that worked.",
  interrupted_execution: "Its work was cut off, so it does not know whether the last action happened.",
  browser_session_lost: "The browser was closed, so it must open it again."};
const CONTINUE = "First look at what is on the screen now. Do not repeat an action unless you can see that it did not happen. Then go on with the request.";
const PLACEHOLDER = "Describe a task, e.g. “Make a 5-slide PowerPoint about…”", SLOW_SECONDS = 20;
let threads = null, connected = false, online = true, starting = "", sending = false, drafts = new Map(), chosenMode = "careful", expected = "", liveSince = 0;
let thread = new URLSearchParams(location.search).get("thread") || "", stream, parts = new Map(), live = {active: false}, vm = {}, mouse, fileKey = "", screenSize = [1920, 1080];

const el = (tag, props = {}, ...kids) => { const n = Object.assign(document.createElement(tag), props); n.append(...kids); return n; };
const short = (text, n = 70) => text.length > n ? text.slice(0, n - 1) + "…" : text;
const named = (label, index) => label ? `“${short(label)}”` : `item ${index}`;

function describe(tool, a = {}, label = "") {
  if (tool === "browser") {
    if (a.command === "navigate") return `Go to ${short(a.url || "", 90)}`;
    if (a.command === "click") return `Click ${named(label, a.index)}`;
    if (a.command === "input") return `Type “${short(a.text || "")}” in ${named(label, a.index)}`;
    if (a.command === "copy_text") return `Copy the text of ${named(label, a.index)}`;
    if (a.command === "select_dropdown") return `Choose “${a.text || a.option_index || ""}” in ${named(label, a.index)}`;
    return BROWSE[a.command] || `Browser: ${a.command}`;
  }
  if (tool === "computer_action") return (a.actions || []).map(x => {
    const p = x.target?.point, r = x.target?.region, where = p ? ` at ${p.x}, ${p.y}` : r ? ` in the area at ${r.x}, ${r.y}` : "";
    const what = x.text ? `Type “${short(x.text)}”` : x.keys ? `Press ${[x.keys].flat().join(" + ")}` : x.key ? `Press ${x.key}` : (x.action || "Act").replaceAll("_", " ");
    return what[0].toUpperCase() + what.slice(1) + where;
  }).join(", then ");
  if (tool === "terminal") return a.shell_command ? `Run a command: ${short(a.shell_command)}` : a.command === "write_file" ? `Write ${a.path}` : a.command === "read_file" ? `Read ${a.path}` : `Terminal: ${a.command}`;
  return LOOKS[tool] || tool.replaceAll("_", " ");
}

function drawEntry(e) {
  if (e.kind === "you") return el("div", {className: "you", textContent: e.text});
  if (e.kind === "note") return el("div", {className: "step note", textContent: e.text});
  if (e.kind === "thinking" && e.text.length > 240) return el("details", {className: "step thinking"},
    el("summary", {}, el("span", {textContent: e.text.slice(0, 200).trimEnd() + "…"})), el("p", {textContent: e.text}));
  if (e.kind === "thinking" || e.kind === "says") return el("div", {className: "step " + e.kind}, el("p", {textContent: e.text}));
  if (e.kind === "error") return el("div", {className: "step note", title: `${e.name}: ${e.text}`, textContent: PROBLEMS[e.text] || "Problem: " + e.text.replaceAll("_", " ")});
  if (e.kind === "action") return el("div", {className: "step action"}, el("p", {textContent: describe(e.tool, e.args, e.label)}));
  const more = el("details", {className: "result"}, el("summary", {textContent: e.shots.length ? "What the agent saw" : "Result"}));
  more.addEventListener("toggle", () => {
    for (const path of e.shots) more.append(el("img", {alt: "Screenshot given to the agent", src: "/shot?path=" + encodeURIComponent(path)}));
    more.append(el("pre", {textContent: e.text}));
  }, {once: true});
  return more;
}

function onPart(data) {
  let part = parts.get(data.id);
  if (!part) {
    part = {steps: el("div"), end: el("div"), said: ""};
    $("parts").append(el("article", {}, el("div", {className: "you", textContent: data.query}), part.steps, part.end));
    parts.set(data.id, part);
  }
  const ended = part.data?.ended;
  part.data = data;
  for (const e of data.entries) {
    // The same answer can be sent again without a person, and one failure can be recorded twice.
    const words = ["you", "note", "error"].includes(e.kind) ? e.kind + e.text : "";
    if (!words || words !== part.said) part.steps.append(drawEntry(e));
    part.said = words;
  }
  if (data.ended && !ended) {
    const good = data.status === "succeeded";
    part.end.replaceChildren(el("div", {className: "final" + (good ? "" : " bad")}, el("h2", {textContent: good ? "Finished" : STATUS[data.status]}),
      el("p", {textContent: PROBLEMS[data.final] || data.final || (data.status === "stopped" ? "You stopped this task. Files it already made are kept." : "It ended without an answer.")})));
    if (!good) part.end.firstChild.append(el("button", {type: "button", className: "again", textContent: "Try again", onclick: () => send(data.query)}));
  }
  starting = ""; $("empty").hidden = true;
  if (data.entries.length && !live.active) $("now").replaceChildren();
  draw();
}

const last = () => [...parts.values()].at(-1)?.data;
// The one place that decides what can be done now. Every button follows from this.
function flow() {
  const task = last(), off = (line, more) => ({line, tone: "off", send: "Send", hint: "", ...more});
  if (!online) return off("Connection lost. Reconnecting…");
  if (threads && !connected) return off("NOCA is not connected. Trying again…");
  if (!threads) return off("Connecting…", {tone: ""});
  if (starting) return off("Starting…", {tone: "busy", now: "Starting…"});
  const other = threads.find(t => !t.ended && t.id !== thread);
  if (!task || task.ended) return {line: task ? STATUS[task.status] : "", tone: task?.status === "succeeded" ? "good" : "", send: "Send", canSend: !other, other, again: !other, clear: !!task,
    hint: "", placeholder: task ? "Ask for a change or a next step…" : PLACEHOLDER};
  if (task.working === "stopping") return off("Stopping after this step…", {tone: "busy", now: "Stopping…"});
  if (task.working) return off(task.working === "correcting" ? "Passing on your message…" : "Continuing…", {tone: "busy", stop: true, now: "Continuing…"});
  if (task.ask?.approvals?.length) return {line: "Waits for your approval", tone: "wait", stop: true, ask: true, canSend: true, send: "Do this instead", hint: "", placeholder: "Or write what it should do instead…"};
  if (task.ask) return {line: "Waits for your answer", tone: "wait", stop: true, ask: true, canSend: true, send: "Answer", hint: "", placeholder: task.reason ? "Or tell it what happened and what to do…" : "Write your answer…"};
  if (task.quiet) return {line: "Nothing has happened for 5 minutes", tone: "wait", stop: true, resume: true, canSend: true, send: "Correct it", hint: "", placeholder: "Tell the agent what to change…"};
  if (task.status === "running") return {line: "Working", tone: "busy", stop: true, canSend: true, send: "Correct it", hint: "", now: "Doing this step…", placeholder: "Tell the agent what to change…"};
  if (task.status === "planning" || task.status === "pausing") return off(STATUS[task.status] + "…", {tone: "busy", stop: true, now: STATUS[task.status] + "…", hint: "You can write to it in a moment."});
  return {line: task.status === "interrupted" ? "Its work was cut off" : "Paused", tone: "wait", stop: true, resume: true, canSend: true, send: "Correct and continue", hint: "", placeholder: "Continue, or tell the agent what to change…"};
}

function draw() {
  const task = last(), now = flow(), active = task && !task.ended;
  const title = threads?.find(t => t.id === thread)?.title || starting || "New chat";
  $("title").textContent = title; $("title").title = title;
  $("state").textContent = now.line; $("state").className = now.tone || "";
  document.title = now.tone === "wait" ? "● Needs you · NOCA UI" : now.tone === "busy" ? "Working · NOCA UI" : "NOCA UI";
  $("stop").hidden = !now.stop; $("resume").hidden = !now.resume;
  $("clear").hidden = !now.clear; $("clear-all").hidden = !online || !connected || (threads || []).filter(t => t.ended).length < 2;
  $("stop").disabled = $("resume").disabled = $("clear").disabled = $("clear-all").disabled = sending;
  $("send").textContent = now.send; $("send").disabled = !now.canSend || sending || !$("text").value.trim();
  $("text").placeholder = now.placeholder || "";
  $("mode").value = active ? task.mode : chosenMode; $("mode").disabled = !!starting || !!(active && (task.fixed || now.tone === "off"));
  $("mode").title = active && task.fixed ? "This task started with “Never ask”. Stop it to choose another permission." : "";
  $("hint").textContent = now.hint;
  $("other").hidden = !now.other;
  if (now.other) $("other").querySelector("span").textContent = `“${short(now.other.title, 60)}” ${now.other.asks ? "waits for you" : "has not ended"}. NOCA does one task at a time.`;
  document.querySelectorAll(".again").forEach(b => { b.hidden = !now.again || b.closest("article") !== $("parts").lastElementChild; b.disabled = sending; });
  $("to-settings").href = "/settings" + (thread ? "?thread=" + encodeURIComponent(thread) : "");
  drawAsk(now.ask ? task : null); drawNow(now);
  $("ask").querySelectorAll("button").forEach(b => { b.disabled = sending; });
  const key = thread + (task ? task.id + task.ended + task.calls : "");
  if (key !== fileKey) { fileKey = key; loadFiles(thread); }
}

function drawAsk(task) {
  const box = $("ask"), id = task?.ask.request_id || "";
  if (box.dataset.id === id) return;
  box.dataset.id = id; box.hidden = !id; box.replaceChildren();
  if (!id) return;
  const answer = body => act("/answer", {task: task.id, request: id, ...body});
  const button = (textContent, onclick, className = "") => el("button", {type: "button", textContent, onclick, className});
  const calls = task.ask.approvals;
  if (calls?.length) {
    box.append(el("h2", {textContent: "Allow this?"}));
    for (const c of calls) {
      const known = [...parts.get(task.id).steps.querySelectorAll(".action p")].at(-1)?.textContent;
      box.append(el("p", {textContent: calls.length === 1 && known ? known : describe(c.tool, c.args)}));
      if (c.tool !== "browser") box.append(el("pre", {textContent: c.args.shell_command || c.args.content || JSON.stringify(c.args, null, 1)}));
    }
    if (task.again) box.append(el("small", {textContent: "You approved this, but the page changed before it could start, so NOCA asks again."}));
    box.append(el("div", {className: "row"}, button("Approve", () => answer({decision: "approve"}), "yes"), button("Deny", () => answer({decision: "deny"})),
      button("Approve everything from now on", () => act("/mode", {task: task.id, mode: "none"}), "plain")));
  } else if (task.reason) {
    box.append(el("h2", {textContent: "Check before it goes on"}), el("p", {textContent: REASONS[task.reason] || "Its work was interrupted."}),
      el("small", {textContent: "Look at the VM desktop. If nothing is wrong there, let it continue. It looks again before it acts."}),
      el("details", {}, el("summary", {textContent: "NOCA's own message"}), el("pre", {textContent: task.ask.question})),
      el("div", {className: "row"}, button("Look again and continue", () => answer({message: CONTINUE}), "yes")));
  } else box.append(el("h2", {textContent: "The agent asks"}), el("p", {textContent: task.ask.question || "It needs your input."}));
}

async function call(path, body) {
  const reply = await fetch(path, body && {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  const data = await reply.json();
  if (!reply.ok) throw new Error(data.error);
  return data;
}
function complain(text) { $("problem").textContent = text || ""; $("problem").hidden = !text; }
async function act(path, body) {
  if (sending) return;
  sending = true; complain(); draw();
  const from = thread;
  try { return await call(path, body); }
  catch (error) { if (thread === from) complain(error instanceof TypeError ? "The NOCA UI does not answer. Try again in a moment." : error.message); }
  finally { sending = false; draw(); }
}

function onThreads(data) {
  ({threads, connected} = data);
  $("threads").replaceChildren(...threads.map(t => {
    const b = el("button", {type: "button", title: t.title, onclick: () => open(t.id)}, t.title, el("small", {textContent: t.asks ? "Needs you" : STATUS[t.status] || t.status}));
    if (t.id === thread) b.setAttribute("aria-current", "true");
    return el("li", {className: t.asks ? "wait" : t.ended ? "" : "busy"}, b);
  }));
  if (connected && thread && thread !== expected && !threads.some(t => t.id === thread)) return open("");  // A link to a chat that does not exist here.
  draw();
}
function drawLink() { $("link").textContent = vm.connected ? "Live" : "VM is not connected"; $("link").className = vm.connected ? "" : "off"; }

function onLive(data) {
  if (data.active && (!live.active || live.call !== data.call)) liveSince = Date.now();
  live = data; drawNow(flow());
}
// What happens at this moment: the model's words while it writes them, or the step that runs.
function drawNow(now) {
  const rows = [], row = (text, kind) => rows.push(el("div", {className: "step " + kind}, el("p", {textContent: text})));
  if (now.now && live.active && last() && !last().working && !last().ask) {
    const empty = !data_of(live), slow = Math.round((Date.now() - liveSince) / 1000);
    if (live.thinking) row(live.thinking, "thinking");
    else if (empty) row(slow > SLOW_SECONDS ? `Waiting for the model for ${slow} s. It may be busy with other work.` : "Thinking…", "thinking pulse");
    if (live.text) row(live.text, "says");
    for (const t of live.tools) {
      let args; try { args = JSON.parse(t.args); } catch { args = null; }
      row(args ? describe(t.name, args) : `Preparing: ${LOOKS[t.name] || t.name}…`, "action");
    }
  } else if (now.now) row(now.now, "thinking pulse");
  $("now").replaceChildren(...rows); $("now").hidden = !rows.length;
}
const data_of = l => l.thinking || l.text || l.tools?.length;
setInterval(() => { if (live.active && !data_of(live)) drawNow(flow()); }, 5000);

function onVm(state) {
  const box = state.box, target = $("target"), pointer = $("pointer");
  vm = state; drawLink();
  if (String(state.screen) !== String(screenSize)) {
    screenSize = state.screen;
    $("overlay").setAttribute("viewBox", `0 0 ${screenSize.join(" ")}`); $("stage").style.aspectRatio = screenSize.join(" / ");
  }
  const moved = state.mouse && (!mouse || mouse.x !== state.mouse.x || mouse.y !== state.mouse.y);
  mouse = state.mouse;
  target.hidden = !box?.inside;
  let caption = "";
  if (box?.inside) {
    const pad = box.width ? 4 : 26, x = box.x - pad, y = box.y - pad, w = box.width + 2 * pad, h = box.height + 2 * pad;
    for (const r of target.querySelectorAll(":scope > rect")) for (const [k, v] of Object.entries({x, y, width: w, height: h, rx: box.width ? 4 : 26})) r.setAttribute(k, v);
    const tag = $("tag"), text = tag.querySelector("text"), words = box.label ? short(box.label.replace(/\s+/g, " "), 44) : box.width ? "Selected area" : "Here";
    text.textContent = words; text.setAttribute("x", 10); text.setAttribute("y", 27);
    const width = text.getComputedTextLength() + 20, ty = y > 46 ? y - 42 : Math.min(y + h + 6, screenSize[1] - 40);
    tag.querySelector("rect").setAttribute("width", width); tag.querySelector("rect").setAttribute("height", 36);
    tag.setAttribute("transform", `translate(${Math.max(2, Math.min(x, screenSize[0] - 2 - width))} ${ty})`);
    point(box.x + box.width / 2, box.y + box.height / 2); caption = `Target: ${words}`;
  } else {
    if (box) caption = "The target is outside the visible part of the page.";
    if (moved || pointer.hidden && mouse) point(mouse.x, mouse.y);
  }
  $("caption").textContent = caption;
  $("all").replaceChildren(...($("marks").checked ? state.marks : []).map(m => {
    const r = document.createElementNS(SVG, "rect");
    for (const k of ["x", "y", "width", "height"]) r.setAttribute(k, m[k]);
    return r;
  }));
}
function point(x, y) { $("pointer").hidden = false; $("pointer").style.transform = `translate(${x}px, ${y}px)`; }
// SVG elements have no hidden property, so give these two one.
for (const id of ["target", "pointer"]) Object.defineProperty($(id), "hidden", {get() { return this.hasAttribute("hidden"); }, set(v) { this.toggleAttribute("hidden", v); }});

async function loadFiles(id) {
  if (!id) return showFiles([]);
  try { const files = await call("/files?thread=" + encodeURIComponent(id)); if (id === thread) showFiles(files); }
  catch { if (id === thread) $("cards").textContent = "Cannot read the files: the VM is not connected."; }
}
function showFiles(files) {
  $("cards").replaceChildren(...files.map(f => {
    const url = `/file?thread=${encodeURIComponent(thread)}&name=${encodeURIComponent(f.name)}`;
    const size = f.size < 1e6 ? Math.ceil(f.size / 1e3) + " KB" : (f.size / 1e6).toFixed(1) + " MB", row = el("div");
    if (/\.(docx?|pptx?|xlsx?|od[tps]|csv|rtf|pdf|png|jpe?g|gif|webp|txt|md)$/i.test(f.name)) row.append(el("button", {type: "button", textContent: "Preview", onclick: () => preview(f.name, url)}));
    row.append(el("a", {href: url, download: f.name.split("/").at(-1), textContent: "Download"}));
    return el("div", {className: "file"}, el("b", {textContent: f.name}), el("small", {textContent: `${size} · ${new Date(f.time * 1000).toLocaleString([], {dateStyle: "medium", timeStyle: "short"})}`}), row);
  }));
  if (!files.length) $("cards").textContent = "Files that the agent makes in this chat appear here.";
}
async function preview(name, url) {
  const box = $("preview"), note = box.querySelector("p"), frame = box.querySelector("iframe");
  box.querySelector("h2").textContent = name; box.querySelector("a").href = url; box.dataset.url = url;
  note.textContent = "Preparing the preview…"; note.hidden = false; frame.hidden = true; box.showModal();
  let problem = "";
  try { const reply = await fetch(url + "&preview=1"); if (!reply.ok) problem = (await reply.json()).error; }
  catch { problem = "The NOCA UI does not answer."; }
  if (!box.open || box.dataset.url !== url) return;
  if (problem) { note.textContent = `No preview: ${problem} You can still download the file.`; return; }
  frame.src = url + "&preview=1"; frame.hidden = false; note.hidden = true;
}
$("preview").querySelector("button").onclick = () => $("preview").close();
$("preview").onclose = () => { $("preview").querySelector("iframe").src = "about:blank"; };

function open(id) {
  if (thread !== id || !stream) { drafts.set(thread, $("text").value); $("text").value = drafts.get(id) || ""; }
  thread = id; parts = new Map(); fileKey = ""; starting = "";
  stream?.close();
  $("parts").replaceChildren(); $("empty").hidden = !!id; complain(); following = true; menu(false);
  history.replaceState(null, "", id ? "?thread=" + encodeURIComponent(id) : "/");
  for (const b of $("threads").querySelectorAll("[aria-current]")) b.removeAttribute("aria-current");
  draw();
  stream = new EventSource("/stream?thread=" + encodeURIComponent(id));
  // After a dropped connection the server sends the whole chat again.
  stream.onopen = () => { if (!online) { parts = new Map(); $("parts").replaceChildren(); } online = true; draw(); };
  stream.onerror = () => { online = false; draw(); };
  for (const [kind, use] of Object.entries({threads: onThreads, part: onPart, live: onLive, vm: onVm})) stream.addEventListener(kind, e => use(JSON.parse(e.data)));
}

// Follow new content until the reader scrolls up.
let following = true, lastTop = 0;
log.onscroll = () => {
  if (log.scrollHeight - log.scrollTop - log.clientHeight < 60) following = true; else if (log.scrollTop < lastTop) following = false;
  lastTop = log.scrollTop;
};
const growth = new ResizeObserver(() => { if (following && thread) log.scrollTop = log.scrollHeight; });
[$("parts"), $("now"), log].forEach(x => growth.observe(x));

async function send(text) {
  const from = thread, fresh = !last() || last().ended, mode = chosenMode;
  if (!text || !flow().canSend || sending) return;
  let bubble;
  if (fresh) {
    // Starting takes a few seconds, so show the message at once.
    starting = text; $("empty").hidden = true;
    bubble = el("article", {}, el("div", {className: "you", textContent: text})); $("parts").append(bubble);
  }
  $("text").value = ""; following = true;
  const request = act("/send", {text, thread: from || null, mode}), clear = () => bubble?.remove();
  if (bubble && from) { const seen = new MutationObserver(() => { if ($("parts").lastElementChild !== bubble) { clear(); seen.disconnect(); } }); seen.observe($("parts"), {childList: true}); }
  const done = await request;
  if (thread !== from) { if (!done) drafts.set(from, text); return; }
  if (!done) { clear(); starting = ""; $("empty").hidden = !!from || parts.size > 0; if (!$("text").value) $("text").value = text; return draw(); }
  expected = done.thread;
  if (done.thread !== from) { drafts.delete(from); open(done.thread); starting = parts.size ? "" : text; draw(); }
}
$("compose").onsubmit = e => { e.preventDefault(); send($("text").value.trim()); };
$("text").oninput = () => { complain(); draw(); };
$("text").onkeydown = e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send($("text").value.trim()); } };
$("stop").onclick = () => act("/stop", {task: last().id});
$("resume").onclick = () => act("/resume", {task: last().id});
$("mode").onchange = () => { const task = last(), mode = $("mode").value; if (task && !task.ended) act("/mode", {task: task.id, mode}); else chosenMode = mode; };
let undo = [];
async function clearChats(ids, words) {
  if (!await act("/clear", {threads: ids})) return;
  undo = ids; $("cleared").querySelector("span").textContent = words; $("cleared").hidden = false;
  ids.forEach(id => drafts.delete(id));
  if (ids.includes(thread)) { $("text").value = ""; open(""); }
}
$("clear").onclick = () => clearChats([thread], "Chat cleared.");
$("clear-all").onclick = () => { const ids = threads.filter(t => t.ended).map(t => t.id); clearChats(ids, `${ids.length} chats cleared.`); };
$("cleared").querySelector("button").onclick = async () => {
  if (!await act("/restore", {threads: undo})) return;
  $("cleared").hidden = true;
  if (undo.length === 1 && !thread) { expected = undo[0]; open(undo[0]); }
};
$("other").querySelector("button").onclick = () => open(flow().other.id);
$("new").onclick = () => { open(""); $("text").focus(); };
function menu(on) { document.body.classList.toggle("menu", on); $("menu").setAttribute("aria-expanded", on); }
$("menu").onclick = () => menu(!document.body.classList.contains("menu"));
document.addEventListener("keydown", e => { if (e.key === "Escape") menu(false); });
$("marks").onchange = () => { call("/marks", {on: $("marks").checked}).catch(error => { $("caption").textContent = error.message; }); if (!$("marks").checked) $("all").replaceChildren(); };
// A new frame, because setting the same address again does not reload it.
$("redraw").onclick = () => $("desktop").replaceWith($("desktop").cloneNode());
call("/config").then(c => {
  $("desktop").src = c.desktop; $("model").textContent = c.label; chosenMode = c.mode; draw();
  $("ideas").append(...c.ideas.map(i => el("button", {type: "button", textContent: i, onclick: () => { $("text").value = i; $("text").focus(); draw(); }})));
}).catch(error => { $("caption").textContent = error.message; });
open(thread);
