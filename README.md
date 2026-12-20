# NOCA UI

NVIDIA [NOCA](https://github.com/NVIDIA/NOCA) is an AI agent that uses a computer by itself. But you run it from the terminal, and I wanted to see what it's doing. So this is a web UI for it, like ChatGPT, with the live desktop on the side.

![The agent gets a request, thinks, asks before a click, opens the page, and gives back a Word file](docs/demo.gif)

You see the agent's cursor, a box around what it wants to click, and the thinking while the model writes it.

Not made by NVIDIA. It's early, so expect some rough parts. All the pictures here use made-up demo data.

## What it can do

### It asks before it clicks

![The agent asks to click Open walk, with a box around that button on the desktop](docs/approve.png)

Approve, deny, or type what it should do instead. If you don't want to be asked, pick "Never ask". You can stop it any time.

### You get the files

![A finished chat in dark mode with a Word file to preview or download](docs/finished-dark.png)

Word, Excel, PowerPoint and PDF. Preview them in the page or download them. Want a change? Reply in the same chat.

### Use your own model

<img src="docs/settings.png" width="560" alt="The settings page, with model address, API key, model and thinking level">

Any server with an OpenAI-compatible chat API. The model has to support tool calls and images. Press "Test this model" and it checks both for you. You can switch models without restarting.

I tested it with Qwen. I haven't tried other models yet.

## What you need

- NOCA 0.0.1, already working, with a sandbox and a linked VM
- Linux or macOS for the computer that runs NOCA, with Python 3.11 or newer
- a Linux VM with an X11 desktop and noVNC (NOCA's own Ubuntu VMs have both). Windows and macOS VMs won't work
- ssh from that computer to the VM with a key, no password

It has no Python packages to install besides itself.

## Install

On the computer that runs NOCA:

```bash
git clone https://github.com/jpliem/noca-ui && cd noca-ui
pip install --user .             # or: pipx install .
scripts/setup.sh <sandbox name>  # sends NOCA's model calls through the UI
ssh <VM> 'bash -s' < scripts/vm-packages.sh
noca-ui
```

Then run `noca-ui --link` and open the link it prints. Go to Settings, fill in the model, the sandbox and the VM, and you're done. To keep it running, use `systemd/noca-ui.service`.

I haven't tested `setup.sh` on a fresh NOCA install yet. It keeps a copy of your `~/.noca/router.yaml`, so to undo it, put that copy back and restart NOCA's router.

Two things to know:

- NOCA needs `noca-ui` running from now on, because the model calls go through it.
- Restarting NOCA's router yourself? Do it like this:

  ```bash
  NOCA_UI_TAP_KEY="$(noca-ui --tap-key)" noca router start
  ```

NOCA is on a server and you're on your laptop? Run this on the laptop:

```bash
scripts/connect.sh user@server
```

## How it works

```mermaid
flowchart LR
  you[Your browser] --> ui[noca-ui]
  ui -->|your messages and approvals| noca[NOCA agent]
  noca -->|clicks and types| vm[VM desktop]
  vm -->|live view and files| you
  noca -->|model calls| tap[noca-ui model tap]
  tap --> model[Your model server]
  tap -.->|live thinking| ui
```

NOCA only saves a reply when it's complete. The tap sits between NOCA and your model, so you see the thinking while it's written.

## Be careful with it

- The agent gets a browser and a shell in the VM. Don't give that VM access to your network or your real accounts.
- A web page can contain text that tries to trick the agent. With "Never ask", nobody checks before it acts.
- The private link works like a password. Whoever has it controls the agent.
- Don't put the page on the public internet. It has no user accounts and no HTTPS. It only listens on `127.0.0.1`.
- Your keys stay in `~/.config/noca-ui/`, readable only by you. The page never shows them back.

## What's still annoying

- One task at a time. That's a NOCA limit.
- Approvals take several seconds each.
- If the page changes while the agent waits for you (ads do this a lot), NOCA stops to check. The UI resends your answer up to 3 times, but it never approves a click again by itself.
- "Clear chat" only takes the chat off the list. NOCA can't delete one task yet, so its records and files stay.
- It reads NOCA's task database directly, so a new NOCA version can break it.

## Upcoming

Not built yet, and no dates:

- [ ] More than one VM. NOCA runs one task per agent and VM, so a few pairs can work at the same time. You pick a desktop for each chat, or the UI picks a free one.
- [ ] One page with all the desktops live, so you see which one needs you.
- [ ] Test `setup.sh` on a fresh NOCA install.
- [ ] Try more models than Qwen.
- [ ] Delete a chat for real, once NOCA can delete a task.

Want something else? Open an issue.

## Want to change something?

```bash
pip install -e .[test] && pytest
```

`tests/test_flow.py` clicks through the page in Chrome with a pretend NOCA, so you don't need a VM or a GPU. `flow()` in `app.js` decides which buttons work when. `python docs/make_pictures.py` makes the pictures again.

Ports and the settings folder can be changed with `NOCA_UI_PORT` (8765), `NOCA_UI_TAP_PORT` (8766, run `setup.sh` again after) and `NOCA_UI_CONFIG`.

Found a bug? Open an issue. Check your screenshots for private stuff first.

## License

Apache 2.0, see [LICENSE](LICENSE). NVIDIA and NOCA are names of their owners.
