# hermes-local-chat-cron

**Replace Telegram forum topics with native local topic chats for scheduled jobs and push alerts in Nous Research's Hermes Agent.**

`hermes-local-chat-cron` is a lean plugin for **[Nous Research's Hermes Agent](https://github.com/NousResearch/hermes-agent)** (`NousResearch/hermes-agent` `v1.1.1+`, not Meta's Hermes JavaScript engine). It delivers scheduled output straight into any chosen sidebar chat (or a new visible chat) and sends a deep-linked phone alert that opens that exact chat. Zero edits to Hermes core, so `hermes update` keeps working cleanly.

[![Hermes Agent](https://img.shields.io/badge/Hermes_Agent-v1.1.1%2B-blue?style=flat-square)](https://github.com/NousResearch/hermes-agent)
[![Zero Core Edits](https://img.shields.io/badge/Core_Edits-0-brightgreen?style=flat-square)](#how-it-works)
[![Mobile Push](https://img.shields.io/badge/Tested_On-Android_(iOS_untested)-orange?style=flat-square)](#compatibility--testing)
[![License: MIT](https://img.shields.io/badge/License-MIT-green?style=flat-square)](LICENSE)

## Why I built this

Previously, I used Telegram supergroup topics (separate subgroup topics per subject: time log, health, server reports, calendar) just to keep Hermes cron alerts organised. Doing that natively inside Hermes local chats was not possible out of the box:

- Explicit `deliver: local:<chat_id>` is rejected by Hermes cron preflight.
- Built-in `deliver: push` and `deliver: inbox` create background cron chats (`source=cron`) hidden from the main sidebar.
- `deliver: bot-chat` dumps every reminder into one long chat and can fire duplicate push alerts.
- By default (`cron.wrap_response: true`), cron output wraps every message in a noisy Telegram-style header and footer (this plugin strips it automatically even when wrapping is left enabled).

This plugin fixes all four inside `~/.hermes/plugins/`, so you can pin one Hermes chat per topic and keep Telegram only for talking with other humans.

## Screenshots (Desktop & Mobile)

*Note: Images below are redacted real captures for illustration (private names and workspace paths are blurred). Tested live on Android (`ai.nousresearch.hermes.mobile` v1.0.0); not yet tested on iPhone/iOS, though Hermes's push relay uses the same sealed payload format so iOS should behave similarly.*

### Desktop: Scheduled AI wake inside a pinned topic chat (`topic_wake`)

![Desktop topic_wake in Tasks & Calendar](screenshots/cron-desktop-topic-wake.png)

### Mobile (Android): Pinned topic sidebar and deep-linked chat

| Pinned Topic Chats Replacing Telegram Topics | Inside `Tasks & Calendar` After Tapping Alert |
| :---: | :---: |
| <img src="screenshots/cron-mobile-topic-chats.png" width="270" alt="Mobile pinned topic chats list" /> | <img src="screenshots/cron-mobile-topic-wake.png" width="270" alt="Mobile topic_wake scheduled trigger and AI reply" /> |

## Four delivery modes

| Target | AI turn | What lands in the chat | Sidebar & mobile alert |
| --- | --- | --- | --- |
| `topic_note:<session_id>` | No (0 tokens) | Clean left-side `assistant` bubble | Writes into that chat + pop-up `reply` push opening it |
| `topic_user:<session_id>` | No (0 tokens) | Plain internal notice (stored with `role=user`) | Writes into that chat + pop-up `reply` push opening it |
| `topic_wake:<session_id>` | Yes (LLM + tools) | Trigger marked `[Scheduled job "<name>" -- system trigger, not the user.]` | Wakes the AI inside that chat + native pop-up alert |
| `topic_new:<title>` (or `:auto`) | No (0 tokens) | Clean left-side `assistant` bubble | Creates a normal visible sidebar chat (with a valid session receipt) + pop-up alert |

Every mode strips the `Cronjob Response:` header and `To stop or manage this job...` footer automatically.

**Title tip for `topic_new:<title>`:** Avoid commas (`,`) inside `<title>`, because Hermes cron splits multiple `deliver` targets on commas (for example, `topic_new:News, Weather` would be split into two targets).

## Real use cases

1. **Zero-token habit and time-log nudges:** Run a Python script every 10 minutes (`no_agent`) to `topic_note:<time-log-chat-id>`. You get a clean agent bubble and phone pop-up at zero LLM cost, and if you reply later, the agent reads the note in context.
2. **Morning tasks and calendar brief with tools:** Schedule a daily wake to `topic_wake:<tasks-chat-id>`. The agent knows a scheduled job woke it (not you), checks your calendar/tasks, and leaves a brief waiting inside that pinned chat.
3. **Daily server report without clutter:** Deliver overnight server disk/update checks to `topic_note:<server-updates-chat-id>` so system logs stay out of your main chat.
4. **Fresh chat per event:** Use `topic_new:Weekly Review` (or `topic_new:auto`) when each run deserves its own clean sidebar thread.

### Case study: email and webhook triage

A common setup pairs a local email forwarder or webhook receiver (for example, support mail, order alerts, or contact-form posts sent to `alerts@example.com`) with one pinned `Inbox Triage` chat in Hermes.

- **Zero-token alert log (`topic_note`):** A small local script formats each incoming email or webhook payload and delivers it to `topic_note:<inbox-chat-id>`. You get a clean assistant bubble and a phone alert opening that exact chat at zero LLM cost.
- **Actionable triage (`topic_wake`):** For high-priority messages, deliver the summary to `topic_wake:<inbox-chat-id>`. The agent sees that an automated trigger woke it (not you), checks your project notes or calendar, and leaves a draft reply waiting in the thread for your approval.

Everything stays inside one pinned local chat on your own host, with no external chat bot token to manage.

These are only the setups I tested so far, and the possibilities are endless. Have fun, try your own workflows, and share what you build in an issue or by email so we can learn from and help each other.

## Quickstart (60 seconds)

Or hand this to your agent:

```text
Install https://github.com/armen-solves/hermes-local-chat-cron, enable it per the README, and restart hermes-gateway.service.
```

### Prerequisites

- **Hermes Agent `v1.1.1+`** running with `plugins.isolation: in_process` (Hermes's default).
- **Optional mobile push:** Phone push alerts require `hermes-mobile-app-connector` installed and paired. Without it, chat writes still succeed and push logs a soft warning.

### 1. Install

```bash
hermes plugins install armen-solves/hermes-local-chat-cron --enable
```

Or clone manually into `~/.hermes/plugins/local-chat-cron/`.

### 2. Enable the four delivery platforms in `~/.hermes/config.yaml`

Using `--enable` in Step 1 already adds `local-chat-cron` to `plugins.enabled`. Add the `platforms:` block below (only add `plugins.enabled` yourself if you cloned manually):

```yaml
platforms:
  topic_note:
    enabled: true
  topic_user:
    enabled: true
  topic_wake:
    enabled: true
  topic_new:
    enabled: true
```

### 3. Restart the gateway

```bash
hermes gateway restart
```

(Or `systemctl --user restart hermes-gateway.service` on Linux systemd.)

### 4. Point any cron job at a topic chat

Open your chosen topic chat in Hermes Dashboard and copy its `local-...` session ID from the URL, then set the job target:

- `deliver: topic_note:local-<session_id>` (no AI)
- `deliver: topic_wake:local-<session_id>` (AI + tools)
- `deliver: topic_new:Morning Brief` (brand-new visible sidebar chat; avoid commas in the title)

To test safely, schedule a one-shot job (`--repeat 1`) 2 minutes ahead so it runs inside the live gateway. Do not test with `hermes cron run` (CLI direct runs have no live gateway adapter).

## How it works

```text
Cron job fires (inside the Hermes gateway)
  |
  +--> topic_note / topic_user --> strips cron header --> writes to local-<id> --> sends sealed reply push
  +--> topic_new:<title>       --> stage/commit/restore on owner loop (gui receipt) --> writes bubble --> sends sealed reply push
  +--> topic_wake:<id>         --> admits kanban-wake turn (marked not user) --> AI replies + native push
```

- `topic_new` uses Hermes's own `stage_local_session` / `commit_local_session` / `restore_local_session` sequence on the gateway owner loop so every new chat has a valid local creation receipt (avoiding `storage_unavailable` errors when opening it).
- Push alerts reuse your existing `~/.hermes/plugin-data/hermes-mobile-push/pairing.json` and `~/.hermes/plugins/hermes-mobile-app-connector/push/privacy.py` (AES-256-GCM sealed payload, respecting `HERMES_HOME` and profiles). No keys or secrets live in this plugin.

## Compatibility & testing

- **Hermes Agent:** Tested on `v1.1.1` (Linux systemd user gateway). Requires `plugins.isolation: in_process` (Hermes's default) and is not compatible with `plugins.isolation: host`, because it registers gateway platforms and bridges the live session authority in-process.
- **Mobile:** Tested live on **Android** (`ai.nousresearch.hermes.mobile` v1.0.0). **Not tested on iPhone/iOS yet** -- iOS testers are welcome to open an issue with results.
- **Updates & catalog note:** Zero edits to `hermes-agent/` core, so `hermes update` stays clean. Internal `gateway.*` and `persistence.*` imports are used because Hermes `v1.1.1` does not yet expose public `ctx.*` seams for local-session creation; this plugin installs cleanly via GitHub URL, though official Hermes catalog admission requires future upstream seams.

## FAQ

**Why does `deliver: local:<chat_id>` fail without this plugin?**
Hermes's cron preflight rejects `local` as a delivery platform, even though the backend already has helpers to write into local chats. This plugin registers four valid send-only gateway platforms that bridge directly in-process.

**Will this survive `hermes update` and server restarts?**
Yes. Everything lives inside `~/.hermes/plugins/local-chat-cron/` and `~/.hermes/config.yaml`, which `hermes update` preserves.

**Does `topic_note` spend AI tokens?**
No. When paired with a `no_agent` script job, `topic_note`, `topic_user`, and `topic_new` run zero LLM turns.

**What happens when a long topic chat grows?**
Hermes's normal auto-compaction handles it automatically once the chat crosses your configured token threshold.

## Roadmap

- Silent / sound-only option (`kind="delivery"` vs `kind="reply"`)
- `topic_new_wake:<title>` (brand-new visible sidebar chat + immediate AI turn)
- `MEDIA:` image/file attachment forwarding into local chats

## Self-check

```bash
python3 test_plugin.py
```

## Security

- **Hermes built-in install scan (`scan_plugin()`):** Passes with verdict `safe` (zero high or medium findings; installs cleanly without `--force`).
- **NVIDIA SkillSpector (`v2.12.0`, `--no-llm` static scan):** Scores `8/100` (`LOW` / `SAFE`) on a clean checkout, with zero code findings and one prose-only documentation note triggered by mentioning Linux `systemd` in the compatibility section.
- **Verify before installing forks:** These scan results apply only to this upstream repository. Third-party forks are unverified, so inspect diffs or re-run `skillspector scan --no-llm` before installing a fork. Under the [MIT Licence](LICENSE), this software is provided AS-IS without warranty.

## Contributing & ideas

Bug reports, iOS test results, new delivery ideas, and pull requests are welcome. Feel free to fork this repo, open an issue with your workflow idea, or check `llms.txt` if you are feeding this repo to an AI coding agent.

Also see: [hermes-topic-slash-tools](https://github.com/armen-solves/hermes-topic-slash-tools) (topic chat delegation + safe slash commands) and [visual-board-skill](https://github.com/armen-solves/visual-board-skill) (offline interactive HTML visual boards for AI agents).

## Maintenance & custom builds

This is a lean plugin built for Nous Research's Hermes Agent (`v1.1.1+`). For custom Hermes plugins or team automations, email `armen.solves@gmail.com`.

## Licence & Credit

MIT Licence. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
Created by **Armen B** (`@armen-solves`, `armen.solves@gmail.com`). Please keep attribution and link back when sharing, forking, or showcasing this plugin.
