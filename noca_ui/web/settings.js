"use strict";
const $ = id => document.getElementById(id);
const FIELDS = ["model_url", "model_name", "model_label", "reasoning_effort", "default_mode", "rules", "sandbox", "vm_ssh", "files_dir", "desktop_url"];
let saved = {}, dirty = false;

async function call(path, body) {
  const reply = await fetch(path, body && {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  const data = await reply.json();
  if (!reply.ok) throw new Error(data.error);
  return data;
}

function say(id, text, bad = false) { $(id).textContent = text; $(id).classList.toggle("bad", bad); }
const origin = url => { try { return new URL(url).origin; } catch { return url; } };

function drawKey() {
  const same = origin($("model_url").value) === origin(saved.model_url);
  $("forget-key").hidden = !(saved.has_key && same);
  say("key-note", $("model_key").value ? "This key is used once you save." : !saved.has_key ? "Leave empty if the server needs no key." : same ? "A key is saved. Type a new one to replace it."
    : "The saved key belongs to the other address and will be removed. Type the key for this one.", saved.has_key && !same && !$("model_key").value);
}

function show(data) {
  saved = data; dirty = false;
  for (const id of FIELDS) $(id).value = data[id];
  $("ideas").value = data.ideas.join("\n");
  $("model_key").value = $("vnc_password").value = "";
  say("vnc-note", data.has_vnc_password ? "A password is saved. Type a new one to replace it." : "VNC uses the first 8 characters.");
  $("cleared-row").hidden = !data.cleared; if (data.cleared) say("restore-note", `${data.cleared} cleared`);
  drawKey();
}

async function work(button, note, text, action) {
  button.disabled = true; say(note, text);
  try { await action(); }
  catch (error) { say(note, error.message, true); }
  finally { button.disabled = false; }
}

const typed = () => ({model_url: $("model_url").value, model_name: $("model_name").value, reasoning_effort: $("reasoning_effort").value, model_key: $("model_key").value});

$("find").onclick = () => work($("find"), "find-note", "Asking the model server…", async () => {
  const {models} = await call("/models", typed());
  $("models").replaceChildren(...models.map(value => Object.assign(document.createElement("option"), {value})));
  if (models.length === 1 && !$("model_name").value) $("model_name").value = models[0];
  say("find-note", models.length ? `Found ${models.length}: ${models.slice(0, 6).join(", ")}${models.length > 6 ? "…" : ""}` : "The server lists no models. Type the name yourself.");
});

$("test").onclick = () => work($("test"), "test-note", "Testing… this can take a minute.", async () => {
  const {seconds, tools, images} = await call("/test", typed());
  const missing = [!tools && "it did not call a tool, which NOCA needs for every action", !images && "it did not read a picture, which NOCA needs to see the desktop"].filter(Boolean);
  say("test-note", missing.length ? `It answered in ${seconds} s, but ${missing.join(", and ")}.` : `Works: answered in ${seconds} s, used a tool and read a picture.`, missing.length > 0);
});

async function save(extra = {}) {
  const settings = {...Object.fromEntries(FIELDS.map(id => [id, $(id).value])), ideas: $("ideas").value.split("\n")};
  show(await call("/settings", {settings, ...($("model_key").value && {model_key: $("model_key").value}), ...($("vnc_password").value && {vnc_password: $("vnc_password").value}), ...extra}));
  say("note", "Saved.");
}
$("settings").onsubmit = e => { e.preventDefault(); work($("save"), "note", "Saving…", () => save()); };
$("forget-key").onclick = () => work($("forget-key"), "note", "Removing the key…", async () => {
  show({...saved, ...await call("/settings", {settings: {}, model_key: ""})}); say("note", "Key removed.");
});
$("restore").onclick = () => work($("restore"), "restore-note", "Putting them back…", async () => { await call("/restore", {}); $("restore").hidden = true; say("restore-note", "They are in the list again."); });
$("settings").oninput = e => { dirty = true; say("note", "Not saved yet."); if (["model_url", "model_key"].includes(e.target.id)) drawKey(); if (e.target.closest("section") === $("test").closest("section")) say("test-note", ""); };
window.onbeforeunload = e => { if (dirty) e.preventDefault(); };
const from = new URLSearchParams(location.search).get("thread");
if (from) $("back").href = "/?thread=" + encodeURIComponent(from);
// Until the saved values are here, typing would be overwritten.
call("/settings.json").then(data => { show(data); $("all").disabled = $("save").disabled = false; say("note", ""); }).catch(error => say("note", error.message, true));
