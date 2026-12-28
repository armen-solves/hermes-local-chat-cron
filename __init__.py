"""Deliver cron output into existing or brand-new local chats + deep-linked phone alert.

Registers four send-only platforms inside the gateway process (no core edits, survives updates):
- ``topic_note:<session_id>``: appends clean left-side ``assistant`` bubble (0 AI turns) + pop-up ``reply`` push.
- ``topic_user:<session_id>``: appends clean ``internal_notification`` (``role=user``, 0 AI turns) + pop-up ``reply`` push.
- ``topic_wake:<session_id>``: admits a ``kanban-wake`` turn marked as scheduled job so the AI replies there.
- ``topic_new:<title>``: creates a brand-new normal ``local-<hex>`` chat visible in Dashboard + Android sidebar,
  writes the clean ``assistant`` bubble (0 AI turns), and sends a pop-up ``reply`` push opening that new chat.
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import importlib.util
import json
import logging
import os
import re
import secrets
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from gateway.config import Platform, PlatformConfig
from gateway.platforms.base import BasePlatformAdapter, SendResult
from hermes_constants import get_hermes_home

logger = logging.getLogger(__name__)

_CRON_WRAP_RE = re.compile(
    r"Cronjob Response: (?P<name>[^\n]*)\n"
    r"\(job_id: [^\n)]+\)\n-{13}\n\n(?P<body>.*?)"
    r'(?:\n\nTo stop or manage this job, send me a new message '
    r'\(e\.g\. "stop reminder (?P=name)"\)\.)?$',
    re.DOTALL,
)
_USER_AGENT = "local-chat-cron/0.2.2"
_PRIVACY_LOCK = threading.Lock()
_PRIVACY_MODS: dict[Path, Any] = {}


def _strip_cron_wrapper(content: str, fallback_title: str = "Scheduled job") -> tuple[str, str]:
    """Return (title, clean_body) without Hermes's Telegram-style header/footer noise."""
    text = str(content or "").strip()
    m = _CRON_WRAP_RE.fullmatch(text)
    if not m:
        return fallback_title, text
    return (m.group("name").strip() or fallback_title), m.group("body").strip()


def _profile_name(home: Path) -> str:
    return home.name if home.parent.name == "profiles" else "default"


def _hermes_root(home: Path) -> Path:
    return home.parent.parent if home.parent.name == "profiles" else home


def _owner_subject() -> str:
    try:
        from gateway.owner_identity import host_owner_subject

        return host_owner_subject()
    except Exception:
        return f"uid:{os.getuid()}" if hasattr(os, "getuid") else "uid:1000"


def _load_privacy(root: Path):
    p = (root / "plugins" / "hermes-mobile-app-connector" / "push" / "privacy.py").resolve()
    with _PRIVACY_LOCK:
        mod = _PRIVACY_MODS.get(p)
        if mod is None:
            if not p.is_file():
                raise ImportError(f"push privacy helper not found: {p}")
            spec = importlib.util.spec_from_file_location(f"local_chat_cron_push_privacy_{len(_PRIVACY_MODS)}", p)
            if spec is None or spec.loader is None:
                raise ImportError(f"cannot load push privacy helper from {p}")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _PRIVACY_MODS[p] = mod
        return mod


def _send_push(home: Path, session_id: str, subtitle: str, body: str, *, kind: str = "reply") -> Optional[str]:
    """Send one AES-256-GCM sealed push targeting *session_id*. Never raises."""
    try:
        root = _hermes_root(home)
        pairing_path = root / "plugin-data" / "hermes-mobile-push" / "pairing.json"
        if not pairing_path.is_file():
            return "push pairing.json not found"
        pairing = json.loads(pairing_path.read_text(encoding="utf-8"))
        relay_url = str(pairing.get("relay_url") or "").rstrip("/")
        install_key = str(pairing.get("install_key") or "")
        if not relay_url.startswith("https://") or not install_key:
            return "push relay_url/install_key missing or not https"
        privacy = _load_privacy(root)
        payload = {
            "title": "Hermes",
            "subtitle": (subtitle or "Scheduled job").strip()[:100],
            "body": (body or "").strip()[:600] or "New scheduled update.",
            "kind": kind,
            "thread_id": session_id,
            "hermes": {
                "kind": "agent_end" if kind == "reply" else kind,
                "profile": _profile_name(home),
                "platform": "local",
                "source": "gui",
                "session_id": session_id,
            },
        }
        safe = privacy.protect(payload, install_key)
        req = urllib.request.Request(
            f"{relay_url}/notify",
            data=json.dumps(safe).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {install_key}",
                "Content-Type": "application/json",
                "User-Agent": _USER_AGENT,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            status = resp.status
            raw = resp.read().decode("utf-8", "replace")[:300]
        if status >= 300:
            return f"push HTTP {status}: {raw}"
        return None
    except urllib.error.HTTPError as exc:
        return f"push HTTP {exc.code}"
    except Exception as exc:
        return f"push error: {type(exc).__name__}"


def _append_assistant_note(home: Path, session_id: str, content: str) -> Optional[str]:
    """Append a clean ``role='assistant'`` message to an existing local session (0 AI turns)."""
    try:
        from persistence.conversation.messages import NewMessage
        from persistence_assembly import open_persistence, profile_scope

        with open_persistence(profile_scope(home=home)) as store:
            if store.sessions.get(session_id) is None:
                return f"local chat {session_id}: session not found"
            store.messages.append(session_id, NewMessage(role="assistant", content=content))
        return None
    except Exception as exc:
        return f"local chat {session_id}: {exc}"


async def _create_session_on_loop(authority, actor, params):
    """Stage and publish on the owner event loop, matching Hermes core's session_controls split."""
    from gateway.session_authorities import owner_scope
    from gateway.session_local import commit_local_session, stage_local_session
    from gateway.session_local_recovery import restore_local_session
    from gateway.session_persistence import authority_persistence

    with owner_scope(authority):
        staged = stage_local_session(authority, actor, params)
    if isinstance(staged, dict):
        await asyncio.to_thread(
            commit_local_session,
            authority_persistence(authority),
            epoch=authority.epoch,
            receipt=staged,
        )
        with owner_scope(authority):
            return restore_local_session(authority, staged["session_id"])
    return staged


def _finish_new_chat_write(home: Path, sid: str, clean_title: str, content: str) -> None:
    from persistence.conversation.messages import NewMessage
    from persistence_assembly import open_persistence, profile_scope

    stamp = _dt.datetime.now().strftime("%b %d %H:%M")
    with open_persistence(profile_scope(home=home)) as store:
        store.messages.append(sid, NewMessage(role="assistant", content=content))
        for candidate in (clean_title, f"{clean_title} · {stamp}"):
            try:
                store.sessions.set_title(sid, candidate)
                break
            except Exception:
                continue


async def _create_new_local_chat(title: str, content: str, *, home: Path) -> tuple[Optional[str], Optional[str]]:
    """Create a receipt-backed ``source='local'`` chat on the owner loop and append an assistant bubble."""
    from gateway.session_contract import SessionActor
    from gateway.session_cron import owner_for_home

    owner = owner_for_home(home)
    if owner is None:
        return None, "no gateway in this process owns local sessions (requires plugins.isolation: in_process)"
    authority, loop = owner
    cwd = str(Path.home())
    clean_title = (title or "Scheduled update").strip()[:100]
    actor = SessionActor(
        _owner_subject(),
        authority.profile_id,
        frozenset({"session:create", "session:submit", "session:read", "session:control"}),
        "local-chat-cron",
    )
    params = {
        "source": "gui",
        "request_id": f"topic-new-{secrets.token_hex(12)}",
        "cwd": cwd,
    }
    try:
        if asyncio.get_running_loop() is loop:
            ref = await _create_session_on_loop(authority, actor, params)
        else:
            ref = await asyncio.wait_for(
                asyncio.wrap_future(
                    asyncio.run_coroutine_threadsafe(_create_session_on_loop(authority, actor, params), loop)
                ),
                timeout=30,
            )
        sid = ref.session_id
        await asyncio.to_thread(_finish_new_chat_write, home, sid, clean_title, content)
        return sid, None
    except Exception as exc:
        return None, f"could not create new local chat: {exc}"


async def _wake_local_chat(home: Path, chat_id: str, text: str) -> Optional[str]:
    """Admit a ``kanban-wake`` turn into local chat *chat_id* so the AI reads and replies inside it."""
    from gateway.session_authorities import owner_scope
    from gateway.session_automation import admit_route_wake
    from gateway.session_cron import owner_for_home
    from gateway.session_local_recovery import local_adapter_map, restore_local_session

    owner = owner_for_home(home)
    if owner is None:
        return f"local chat {chat_id}: no gateway in this process owns its session (requires plugins.isolation: in_process)"
    authority, loop = owner

    async def _do_wake() -> Optional[str]:
        try:
            with owner_scope(authority):
                live = authority.sessions.get(chat_id)
                if live is None or live.source is None or live.source.platform == Platform.LOCAL:
                    restore_local_session(authority, chat_id)
                live = authority.sessions.get(chat_id)
                if live is None or live.source is None:
                    return f"local chat {chat_id}: session not found"
                source = live.source
                adapter = (
                    local_adapter_map(authority)[Platform.LOCAL]
                    if source.platform == Platform.LOCAL
                    else authority.runner._adapter_for_source(source)
                )
                admitted = await admit_route_wake(
                    authority.runner, adapter, source, text, "kanban-wake", {}
                )
            return None if admitted else f"local chat {chat_id}: wake refused"
        except Exception as exc:
            return f"local chat {chat_id}: {exc}"

    try:
        if asyncio.get_running_loop() is loop:
            return await _do_wake()
        return await asyncio.wait_for(
            asyncio.wrap_future(asyncio.run_coroutine_threadsafe(_do_wake(), loop)),
            timeout=30,
        )
    except Exception as exc:
        return f"local chat {chat_id}: {exc}"


def _format_wake_text(subtitle: str, body: str) -> str:
    return (
        f'[Scheduled job "{subtitle}" -- system trigger, not the user. '
        f"Read it and reply briefly for this chat.]\n\n{body}"
    )


class _TopicChatAdapter(BasePlatformAdapter):
    splits_long_messages = True

    def __init__(self, config: PlatformConfig, *, mode: str):
        self._mode = mode
        super().__init__(config=config, platform=Platform(f"topic_{mode}"))

    async def connect(self, *, is_reconnect: bool = False) -> bool:
        self._mark_connected()
        return True

    async def disconnect(self) -> None:
        self._mark_disconnected()

    async def get_chat_info(self, chat_id: str) -> dict[str, Any]:
        return {"name": f"Local chat {chat_id}", "type": "local"}

    async def send(self, chat_id: str, content: str, reply_to=None, metadata=None) -> SendResult:
        target = str(chat_id or "").strip()
        if not target:
            return SendResult(success=False, error="missing target")
        meta = metadata or {}
        fallback = str(meta.get("subtitle") or meta.get("job_name") or (target if self._mode == "new" else "Scheduled job"))
        title, body = _strip_cron_wrapper(content, fallback_title=fallback)
        home = Path(get_hermes_home())

        try:
            if self._mode == "note":
                err = await asyncio.to_thread(_append_assistant_note, home, target, body)
                if err:
                    return SendResult(success=False, error=err)
                push_err = await asyncio.to_thread(_send_push, home, target, title, body, kind="reply")
                if push_err:
                    logger.warning("topic_note wrote chat %s but push failed: %s", target, push_err)
                return SendResult(success=True, message_id=f"topic_note:{target}")

            if self._mode == "user":
                from gateway.session_cron import deliver_to_local_chat

                err = await asyncio.to_thread(deliver_to_local_chat, home, target, body)
                if err:
                    return SendResult(success=False, error=err)
                push_err = await asyncio.to_thread(_send_push, home, target, title, body, kind="reply")
                if push_err:
                    logger.warning("topic_user wrote chat %s but push failed: %s", target, push_err)
                return SendResult(success=True, message_id=f"topic_user:{target}")

            if self._mode == "new":
                # Target text names the new chat title (e.g. topic_new:Morning Brief); "new" uses the job title.
                chat_title = title if target.lower() in ("new", "auto", "untitled") else target
                new_sid, err = await _create_new_local_chat(chat_title, body, home=home)
                if err or not new_sid:
                    return SendResult(success=False, error=err or "could not create new local chat")
                push_err = await asyncio.to_thread(_send_push, home, new_sid, chat_title, body, kind="reply")
                if push_err:
                    logger.warning("topic_new created chat %s but push failed: %s", new_sid, push_err)
                return SendResult(success=True, message_id=f"topic_new:{new_sid}")

            wake_text = _format_wake_text(title, body)
            err = await _wake_local_chat(home, target, wake_text)
            if err:
                return SendResult(success=False, error=err)
            return SendResult(success=True, message_id=f"topic_wake:{target}")
        except Exception as exc:
            return SendResult(success=False, error=str(exc))


def register(ctx) -> None:
    specs = (
        ("note", "topic_note", "Local Chat Note (Agent Bubble + Push)", "Appends a clean left-side assistant message (0 AI turns) + pop-up reply alert."),
        ("user", "topic_user", "Local Chat Note (User Notice + Push)", "Appends a clean user-role internal_notification (0 AI turns) + pop-up reply alert."),
        ("wake", "topic_wake", "Local Chat Wake (AI Reply)", "Wakes the AI inside the chosen local chat, marked as a scheduled job."),
        ("new", "topic_new", "New Local Chat (Agent Bubble + Push)", "Creates a visible new local chat with a title, clean agent message (0 AI turns), and pop-up alert."),
    )
    for mode, name, label, hint in specs:
        ctx.register_platform(
            name=name,
            label=label,
            adapter_factory=lambda cfg, m=mode: _TopicChatAdapter(cfg, mode=m),
            check_fn=lambda: True,
            validate_config=lambda _cfg: True,
            is_connected=lambda _cfg: True,
            max_message_length=0,
            platform_hint=hint,
        )
