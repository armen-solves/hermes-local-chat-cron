"""Self-check for local-chat-cron v0.2.2 without mutating live chats."""
from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import io
import json
import pathlib
import sys
import tempfile
import threading
import types
import urllib.request
from types import SimpleNamespace


def _install_stubs():
    gw = types.ModuleType("gateway")
    gw_cfg = types.ModuleType("gateway.config")
    class _FakePlatform(str):
        LOCAL = "local"

    gw_cfg.Platform = _FakePlatform
    gw_cfg.PlatformConfig = object
    gw_pb = types.ModuleType("gateway.platforms.base")
    gw_pb.BasePlatformAdapter = type("BasePlatformAdapter", (), {"__init__": lambda self, **kw: None})
    gw_pb.SendResult = lambda **kw: SimpleNamespace(**kw)
    hc = types.ModuleType("hermes_constants")
    hc.get_hermes_home = lambda: str(pathlib.Path.home() / ".hermes")
    sys.modules.update({
        "gateway": gw,
        "gateway.config": gw_cfg,
        "gateway.platforms": types.ModuleType("gateway.platforms"),
        "gateway.platforms.base": gw_pb,
        "hermes_constants": hc,
    })


_install_stubs()

path = pathlib.Path(__file__).with_name("__init__.py")
spec = importlib.util.spec_from_file_location("local_chat_cron_mod", path)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


# 1. Cron wrapper stripping & wake text formatting
wrapped = (
    "Cronjob Response: Time-log nudge\n"
    "(job_id: abc123)\n"
    "-------------\n\n"
    "Log your time now.\n\n"
    'To stop or manage this job, send me a new message (e.g. "stop reminder Time-log nudge").'
)
title, body = mod._strip_cron_wrapper(wrapped)
assert title == "Time-log nudge", title
assert body == "Log your time now.", body
assert "Cronjob Response" not in body and "stop reminder" not in body

wt = mod._format_wake_text("Inbox Scan", "Check mail")
assert "not the user" in wt and "Inbox Scan" in wt and "Check mail" in wt


# 2. _send_push: custom HERMES_HOME + profiles/<name> unwrapping + fail-safe errors
with tempfile.TemporaryDirectory() as td:
    root = pathlib.Path(td)
    profile_home = root / "profiles" / "work"
    profile_home.mkdir(parents=True)

    # Missing pairing.json -> clean error string, never raises
    err = mod._send_push(profile_home, "local-abc", "Daily", "Hello")
    assert err == "push pairing.json not found", err

    # Corrupt pairing.json -> clean error string, never raises
    pairing_dir = root / "plugin-data" / "hermes-mobile-push"
    pairing_dir.mkdir(parents=True)
    (pairing_dir / "pairing.json").write_text("{not-json", encoding="utf-8")
    err = mod._send_push(profile_home, "local-abc", "Daily", "Hello")
    assert err and err.startswith("push error:"), err

    # Valid pairing.json, missing privacy.py -> clean error string, never raises
    (pairing_dir / "pairing.json").write_text(
        json.dumps({"relay_url": "https://relay.example.test", "install_key": "secret-key"}),
        encoding="utf-8",
    )
    err = mod._send_push(profile_home, "local-abc", "Daily", "Hello")
    assert err and err.startswith("push error:"), err

    # Install stub privacy.py with protect() under custom HERMES_HOME
    priv_dir = root / "plugins" / "hermes-mobile-app-connector" / "push"
    priv_dir.mkdir(parents=True)
    (priv_dir / "privacy.py").write_text(
        "def protect(payload, install_key):\n"
        "    return {'sealed': True, 'key_seen': install_key, 'payload': payload}\n",
        encoding="utf-8",
    )

    captured = {}

    class _FakeResp:
        status = 200

        def read(self):
            return b'{"ok":true}'

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def _fake_urlopen(req, timeout=15):
        captured["url"] = req.full_url
        captured["auth"] = req.get_header("Authorization")
        captured["body"] = json.loads(req.data.decode("utf-8"))
        return _FakeResp()

    orig_urlopen = urllib.request.urlopen
    urllib.request.urlopen = _fake_urlopen
    try:
        err = mod._send_push(profile_home, "local-abc", "Daily", "Hello")
        assert err is None, err
        assert captured["url"] == "https://relay.example.test/notify", captured
        assert captured["auth"] == "Bearer secret-key", captured
        assert captured["body"]["sealed"] is True
        assert captured["body"]["payload"]["hermes"]["profile"] == "work"
        assert captured["body"]["payload"]["thread_id"] == "local-abc"
    finally:
        urllib.request.urlopen = orig_urlopen


# 3. _owner_subject delegates to gateway.owner_identity.host_owner_subject (Windows SID support)
gw_owner = types.ModuleType("gateway.owner_identity")
gw_owner.host_owner_subject = lambda: "sid:S-1-5-21-test"
sys.modules["gateway.owner_identity"] = gw_owner
assert mod._owner_subject() == "sid:S-1-5-21-test"


# 4. _create_new_local_chat runs stage/restore on owner loop thread & commit off-loop + passes home=home
loop_calls = {}
scope_homes = []
appended = []
titles_set = []


async def _test_owner_loop_and_adapter():
    owner_loop = asyncio.get_running_loop()
    owner_tid = threading.get_ident()
    authority = SimpleNamespace(profile_id="default", epoch=1, persistence="stub-store", sessions={}, runner=SimpleNamespace(_adapter_for_source=lambda s: object()))

    gw_auth = types.ModuleType("gateway.session_authorities")
    gw_auth.owner_scope = lambda auth: contextlib.nullcontext()

    gw_contract = types.ModuleType("gateway.session_contract")
    gw_contract.SessionActor = lambda subj, pid, caps, src: SimpleNamespace(subject=subj, profile_id=pid, caps=caps, source=src)

    gw_cron = types.ModuleType("gateway.session_cron")
    gw_cron.owner_for_home = lambda home: (authority, owner_loop)

    gw_local = types.ModuleType("gateway.session_local")

    def _stage(auth, actor, params):
        loop_calls["stage_tid"] = threading.get_ident()
        loop_calls["actor_subject"] = actor.subject
        return {"session_id": "local-new123"}

    def _commit(store, *, epoch, receipt):
        loop_calls["commit_tid"] = threading.get_ident()
        loop_calls["commit_store"] = store

    gw_local.stage_local_session = _stage
    gw_local.commit_local_session = _commit

    gw_rec = types.ModuleType("gateway.session_local_recovery")

    def _restore(auth, sid):
        loop_calls["restore_tid"] = threading.get_ident()
        return SimpleNamespace(session_id=sid)

    gw_rec.restore_local_session = _restore
    gw_rec.local_adapter_map = lambda auth: {"local": object()}

    gw_auto = types.ModuleType("gateway.session_automation")

    async def _admit_route_wake(runner, adapter, source, text, kind, meta):
        return True

    gw_auto.admit_route_wake = _admit_route_wake

    gw_pers = types.ModuleType("gateway.session_persistence")
    gw_pers.authority_persistence = lambda auth: auth.persistence

    pers_msg = types.ModuleType("persistence.conversation.messages")
    pers_msg.NewMessage = lambda **kw: SimpleNamespace(**kw)

    class _FakeStore:
        def __init__(self):
            self.sessions = SimpleNamespace(
                get=lambda sid: SimpleNamespace(id=sid),
                set_title=lambda sid, t: titles_set.append((sid, t)),
            )
            self.messages = SimpleNamespace(
                append=lambda sid, msg: appended.append((sid, msg.role, msg.content)),
            )

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    pers_asm = types.ModuleType("persistence_assembly")
    pers_asm.profile_scope = lambda profile=None, *, home=None: (scope_homes.append(home) or home)
    pers_asm.open_persistence = lambda scope: _FakeStore()

    sys.modules.update({
        "gateway.session_authorities": gw_auth,
        "gateway.session_automation": gw_auto,
        "gateway.session_contract": gw_contract,
        "gateway.session_cron": gw_cron,
        "gateway.session_local": gw_local,
        "gateway.session_local_recovery": gw_rec,
        "gateway.session_persistence": gw_pers,
        "persistence": types.ModuleType("persistence"),
        "persistence.conversation": types.ModuleType("persistence.conversation"),
        "persistence.conversation.messages": pers_msg,
        "persistence_assembly": pers_asm,
    })

    custom_home = pathlib.Path("/tmp/fake-hermes-home")
    sid, err = await mod._create_new_local_chat("Morning Brief", "Body text", home=custom_home)
    assert err is None and sid == "local-new123", (sid, err)
    assert loop_calls["stage_tid"] == owner_tid, "stage_local_session must run on owner loop thread"
    assert loop_calls["restore_tid"] == owner_tid, "restore_local_session must run on owner loop thread"
    assert loop_calls["commit_tid"] != owner_tid, "commit_local_session should run off owner loop thread"
    assert loop_calls["actor_subject"] == "sid:S-1-5-21-test"
    assert scope_homes[-1] == custom_home
    assert appended[-1] == ("local-new123", "assistant", "Body text")
    assert titles_set[-1] == ("local-new123", "Morning Brief")

    # Verify adapter.send() succeeds even when pairing.json is corrupt (push fails softly)
    with tempfile.TemporaryDirectory() as td2:
        bad_home = pathlib.Path(td2)
        pdir = bad_home / "plugin-data" / "hermes-mobile-push"
        pdir.mkdir(parents=True)
        (pdir / "pairing.json").write_text("{corrupt", encoding="utf-8")
        mod.get_hermes_home = lambda: str(bad_home)
        adapter = mod._TopicChatAdapter(object(), mode="note")
        res = await adapter.send("local-existing", "Hi from cron")
        assert res.success is True, res
        assert res.message_id == "topic_note:local-existing"
        assert scope_homes[-1] == bad_home

        # H2a: topic_wake returns clean SendResult(success=False) on _ReceiptRefused
        class _ReceiptRefused(ValueError):
            pass

        orig_restore = gw_rec.restore_local_session

        def _refuse_deleted(auth, sid):
            if sid == "local-deleted":
                raise _ReceiptRefused("storage_unavailable")
            return orig_restore(auth, sid)

        gw_rec.restore_local_session = _refuse_deleted
        try:
            wake_res = await mod._TopicChatAdapter(object(), mode="wake").send("local-deleted", "Check mail")
            assert wake_res.success is False, wake_res
            assert "local-deleted" in wake_res.error and "storage_unavailable" in wake_res.error, wake_res
        finally:
            gw_rec.restore_local_session = orig_restore

        # H2b: topic_new returns clean SendResult(success=False) on authority refusal with zero push
        push_calls = []
        orig_send_push = mod._send_push
        orig_stage = gw_local.stage_local_session

        def _spy_push(*a, **kw):
            push_calls.append((a, kw))
            return None

        def _refuse_stage(auth, actor, params):
            raise _ReceiptRefused("storage_unavailable")

        mod._send_push = _spy_push
        gw_local.stage_local_session = _refuse_stage
        try:
            new_res = await mod._TopicChatAdapter(object(), mode="new").send("Brief", "Body")
            assert new_res.success is False, new_res
            assert "storage_unavailable" in new_res.error, new_res
            assert push_calls == [], push_calls
        finally:
            gw_local.stage_local_session = orig_stage

            # H2c: topic_note returns clean SendResult(success=False) on persistence error with zero push
            orig_open_pers = pers_asm.open_persistence

            def _fail_open(scope):
                raise RuntimeError("db locked")

            pers_asm.open_persistence = _fail_open
            try:
                note_res = await mod._TopicChatAdapter(object(), mode="note").send("local-existing", "Hi")
                assert note_res.success is False, note_res
                assert "db locked" in note_res.error, note_res
                assert push_calls == [], push_calls
            finally:
                pers_asm.open_persistence = orig_open_pers
                mod._send_push = orig_send_push


asyncio.run(_test_owner_loop_and_adapter())


# 5. register(ctx) registers all 4 platforms
registered = []
fake_ctx = SimpleNamespace(register_platform=lambda **kw: registered.append(kw["name"]))
mod.register(fake_ctx)
assert registered == ["topic_note", "topic_user", "topic_wake", "topic_new"], registered

print("SELF_CHECK_V022_OK")
