import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from tidy_chats import config, hooks, planner, state

T0 = 1_763_200_000.0  # a fixed "now"
ME = "local_me"
OTHER = "local_other"
WRAP = "mcp__ccd_turn__wrap_up"


def env(**kw):
    e = {"CLAUDE_CODE_ENTRYPOINT": "claude-desktop", "CLAUDE_CODE_SESSION_ATTENDED": "1",
         "CLAUDE_CODE_HOST_SESSION_ID": ME, "CLAUDE_CODE_TERMINAL_MCP_TOOLS": WRAP}
    e.update(kw)
    return {k: v for k, v in e.items() if v is not None}


def run(event, payload=None, now=T0, **envkw):
    p = {"session_id": "uuid-1", "cwd": "/Users/u/kb", "hook_event_name": event}
    p.update(payload or {})
    out = hooks.handle(event, p, env(**envkw), now)
    json.dumps(out)  # always serialisable
    return out


def ctx(out):
    return (out.get("hookSpecificOutput") or {}).get("additionalContext")


def tool(name, tool_input=None, tool_response="ok", now=T0, **envkw):
    return run("PostToolUse", {"tool_name": name, "tool_input": tool_input or {},
                               "tool_response": tool_response}, now=now, **envkw)


def stop(now=T0, last="Done, it works.", active=False, transcript=None, **envkw):
    p = {"stop_hook_active": active, "last_assistant_message": last}
    if transcript:
        p["transcript_path"] = str(transcript)
    return run("Stop", p, now=now, **envkw)


def iso(hours_ago):
    return (datetime.fromtimestamp(T0, timezone.utc) - timedelta(hours=hours_ago)).isoformat().replace("+00:00", "Z")


def sessions_json():
    return json.dumps([
        {"sessionId": "local_old", "title": "done: Old", "cwd": "/w", "isArchived": False,
         "isRunning": False, "lastActivityAt": iso(48), "group": {"id": "cg-1", "name": "System"}},
        {"sessionId": ME, "title": "Me", "cwd": "/w", "isArchived": False, "isRunning": True,
         "lastActivityAt": iso(0), "group": {"id": "cg-1", "name": "System"}, "pinned": True},
    ])


def settle_first_turn():
    """A chat past its first turn that is filed and pinned."""
    run("UserPromptSubmit", {"prompt": "hi"})
    tool("mcp__ccd_sidebar__move_sessions", {"session_ids": ["self"], "section_id": "cg-1"})
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": "self", "pinned": True})


# --- config -----------------------------------------------------------------

def test_config_defaults_and_overrides():
    assert config.options({}) == {"sweep_hours": 6.0, "finished_idle_hours": 24.0, "idle_days": 14.0,
                                  "archive": "auto", "routine_titles": ""}
    o = config.options({"CLAUDE_PLUGIN_OPTION_SWEEP_HOURS": "2", "CLAUDE_PLUGIN_OPTION_ARCHIVE": "ask",
                        "CLAUDE_PLUGIN_OPTION_IDLE_DAYS": "junk", "CLAUDE_PLUGIN_OPTION_ROUTINE_TITLES": "^Daily"})
    assert o["sweep_hours"] == 2.0 and o["archive"] == "ask" and o["idle_days"] == 14.0
    assert o["routine_titles"] == "^Daily"
    assert config.options({"CLAUDE_PLUGIN_OPTION_ARCHIVE": "never"})["archive"] == "auto"


def test_config_chat_id():
    assert config.chat_id({"session_id": "u"}, {"CLAUDE_CODE_HOST_SESSION_ID": "local_x"}) == "local_x"
    assert config.chat_id({"session_id": "u"}, {}) == "u"


# --- guards -----------------------------------------------------------------

def test_inactive_env_noop():
    assert run("UserPromptSubmit", CLAUDE_CODE_ENTRYPOINT="cli") == {}
    assert run("UserPromptSubmit", CLAUDE_CODE_SESSION_ATTENDED="0") == {}
    assert state.load_chat(ME) == {}
    forced = run("UserPromptSubmit", CLAUDE_CODE_ENTRYPOINT="cli", TIDY_CHATS_FORCE="1")
    assert "tidy-chats" in ctx(forced)


def test_subagent_noop():
    assert run("UserPromptSubmit", {"agent_id": "a1"}) == {}
    assert run("Stop", {"agent_id": "a1"}) == {}


def test_exception_returns_empty(monkeypatch, data_dir):
    def boom(*a, **k):
        raise RuntimeError("disk on fire")
    monkeypatch.setattr(state, "load_chat", boom)
    assert run("UserPromptSubmit") == {}
    assert "disk on fire" in (data_dir / "errors.log").read_text()


# --- first turn, finish, reopen ---------------------------------------------

def test_first_prompt_note_then_silent():
    out = run("UserPromptSubmit", {"prompt": "hi"})
    assert out["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    assert "first turn" in ctx(out)
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": "self", "pinned": True})
    assert run("UserPromptSubmit", {"prompt": "again"}) == {}


def test_first_prompt_carries_section_rule_hints():
    state.save_rules([{"kind": "section", "match": "cwd", "value": "/Users/u/kb", "section": "System"},
                      {"kind": "section", "match": "cwd", "value": "/Users/u/site", "section": "Website"}])
    note = ctx(run("UserPromptSubmit", {"cwd": "/Users/u/kb/sub"}))
    assert "System" in note and "Website" not in note


def test_wrap_up_without_ask_gives_finish_note():
    settle_first_turn()
    out = tool(WRAP, {"recap": "Built it."})
    assert out["hookSpecificOutput"]["hookEventName"] == "PostToolUse"
    assert "done: " in ctx(out)
    assert state.load_chat(ME)["finished"] is True


def test_keep_pinned_rule_respected_at_finish():
    state.save_rules([{"kind": "keep_pinned", "match": "title_word", "value": "atlas"}])
    settle_first_turn()
    resp = json.dumps({"sessionId": ME, "title": "Atlas v14 pace", "group": {"id": "cg-1", "name": "S"}})
    tool("mcp__ccd_session_mgmt__get_session", {"session_id": "self"}, resp)
    note = ctx(tool(WRAP, {"recap": "Built it."}))
    assert "done: " in note and "set_pinned" not in note


def test_keep_pinned_rule_by_session_and_folder_at_missed_finish():
    state_sweep_recent()
    state.save_rules([{"kind": "keep_pinned", "match": "cwd", "value": "/Users/u/kb"}])
    settle_first_turn()
    tool(WRAP, {"recap": "r"})
    note = ctx(stop())
    assert "mark_completed" in note and "set_pinned" not in note
    state.save_rules([{"kind": "keep_pinned", "match": "session", "value": ME}])
    run("UserPromptSubmit", {"prompt": "more", "cwd": "/elsewhere"})
    assert "set_pinned" not in ctx(tool(WRAP, {"recap": "r"}))


def test_title_kept_from_rename():
    settle_first_turn()
    tool("mcp__ccd_session_mgmt__set_session_title", {"session_id": "self", "title": "Atlas v15"})
    assert state.load_chat(ME)["title"] == "Atlas v15"


def test_wrap_up_with_ask_marks_waiting():
    settle_first_turn()
    assert tool(WRAP, {"recap": "r", "ask": "Ship it?"}) == {}
    st = state.load_chat(ME)
    assert st["waiting"] is True and st["finished"] is False


def test_rename_done_observed():
    settle_first_turn()
    tool("mcp__ccd_session_mgmt__set_session_title", {"session_id": "self", "title": "done: Build"})
    assert state.load_chat(ME)["done"] is True
    assert any(e["action"] == "rename_done" and e["target"] == ME for e in state.read_log())
    tool("mcp__ccd_session_mgmt__set_session_title", {"session_id": ME, "title": "Build v2"})
    assert state.load_chat(ME)["done"] is False


def test_reopen_note_after_done():
    settle_first_turn()
    tool("mcp__ccd_session_mgmt__set_session_title", {"session_id": "self", "title": "done: Build"})
    note = ctx(run("UserPromptSubmit", {"prompt": "one more thing"}))
    assert DROP_DONE in note
    assert state.load_chat(ME)["done"] is False
    tool("mcp__ccd_session_mgmt__set_session_title", {"session_id": "self", "title": "Build"})
    assert run("UserPromptSubmit", {"prompt": "and another"}) == {}


AUTOMATED = ['<side-sessions-event>\nSession "tests" ended its turn: done.\n</side-sessions-event>',
             'Another Claude session sent a message:\n<cross-session-message from="local_x">bug</cross-session-message>',
             '<ci-monitor-event pr="12">checks failed</ci-monitor-event>',
             '<task-notification>agent finished</task-notification>',
             'Another Claude session sent a message:\n<agent-message from="a1b2c3d4e5f6a7b8c">\n'
             '[Subagent hand-back] The report follows:\n  Done.\n</agent-message>']


def test_automated_turn_does_not_reopen_a_done_chat():
    settle_first_turn()
    tool("mcp__ccd_session_mgmt__set_session_title", {"session_id": "self", "title": "done: Build"})
    for prompt in AUTOMATED:
        assert run("UserPromptSubmit", {"prompt": prompt}) == {}, prompt
        assert state.load_chat(ME)["done"] is True
    assert DROP_DONE in ctx(run("UserPromptSubmit", {"prompt": "one more thing"}))


def test_automated_first_prompt_waits_for_the_user():
    assert run("UserPromptSubmit", {"prompt": AUTOMATED[1]}) == {}
    assert not state.load_chat(ME).get("seen")
    assert "first turn" in ctx(run("UserPromptSubmit", {"prompt": "hi"}))


# --- the user working in a chat keeps it pinned (his ask 2026-11-16) -------

DROP_DONE = 'without its "done: "'
PIN = 'set_pinned "self" true'


def test_later_prompt_in_an_unpinned_chat_asks_to_pin():
    run("UserPromptSubmit", {"prompt": "hi"})
    note = ctx(run("UserPromptSubmit", {"prompt": "next step"}))
    assert PIN in note and "working in this chat" in note
    assert DROP_DONE not in note


def test_pinned_chat_stays_quiet():
    settle_first_turn()
    assert run("UserPromptSubmit", {"prompt": "next step"}) == {}


def test_chat_another_chat_closed_is_reopened_when_the_user_returns():
    settle_first_turn()
    # A pick-up chat renames this one done and unpins it.
    tool("mcp__ccd_session_mgmt__set_session_title", {"session_id": ME, "title": "done: Build"},
         now=T0 + 10, CLAUDE_CODE_HOST_SESSION_ID=OTHER)
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": ME, "pinned": False},
         now=T0 + 11, CLAUDE_CODE_HOST_SESSION_ID=OTHER)
    note = ctx(run("UserPromptSubmit", {"prompt": "one more thing"}, now=T0 + 20))
    assert PIN in note and DROP_DONE in note
    tool("mcp__ccd_session_mgmt__set_session_title", {"session_id": "self", "title": "Build"}, now=T0 + 21)
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": "self", "pinned": True}, now=T0 + 22)
    assert run("UserPromptSubmit", {"prompt": "and another"}, now=T0 + 30) == {}


def test_a_newer_get_session_pin_beats_an_older_unpin():
    settle_first_turn()
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": ME, "pinned": False},
         now=T0 + 10, CLAUDE_CODE_HOST_SESSION_ID=OTHER)
    resp = json.dumps({"sessionId": ME, "title": "Build", "group": {"id": "cg-1"}, "pinned": True})
    tool("mcp__ccd_session_mgmt__get_session", {"session_id": "self"}, resp, now=T0 + 20)
    assert run("UserPromptSubmit", {"prompt": "next"}, now=T0 + 30) == {}


def test_app_started_turns_never_ask_to_pin():
    run("UserPromptSubmit", {"prompt": "hi"})
    for prompt in AUTOMATED:
        assert run("UserPromptSubmit", {"prompt": prompt}) == {}, prompt


REMINDED = ("<system-reminder>\nToday's date is 2026-12-09.\n</system-reminder>\n"
            "<system-reminder id=\"a1\">\nThe user's note: keep it short.\n</system-reminder>\n\n"
            "<side-sessions-event>\nSession \"tests\" ended its turn: done.\n</side-sessions-event>")


def test_side_session_note_after_reminders_is_automated():
    # Real side-session notes start with reminder blocks; they asked finished chats to pin again.
    run("UserPromptSubmit", {"prompt": "hi"})
    assert run("UserPromptSubmit", {"prompt": REMINDED}) == {}
    assert not state.load_chat(ME).get("pin_asked")


def test_self_finish_then_user_prompt_asks_to_pin():
    # "by": "user" only means the keeper sent no note that turn: every such unpin in the real log
    # is a chat finishing itself, and he wants it pinned again when he writes in it (2026-11-16).
    settle_first_turn()
    run("UserPromptSubmit", {"prompt": "finish it"}, now=T0 + 10)
    tool("mcp__ccd_session_mgmt__set_session_title", {"session_id": "self", "title": "done: Build"},
         now=T0 + 11)
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": "self", "pinned": False}, now=T0 + 12)
    assert [e["by"] for e in state.read_log() if e["action"] in ("rename_done", "unpin")] == ["user"] * 2
    note = ctx(run("UserPromptSubmit", {"prompt": "one more thing"}, now=T0 + 20))
    assert PIN in note and DROP_DONE in note


def test_stop_reminds_a_missed_pin_once():
    state_sweep_recent()
    run("UserPromptSubmit", {"prompt": "hi"})
    tool("mcp__ccd_sidebar__move_sessions", {"session_ids": ["self"], "section_id": "cg-1"})
    run("UserPromptSubmit", {"prompt": "next step"})
    note = ctx(stop(last="Here it is."))
    assert PIN in note
    assert stop(now=T0 + 5, last="Here it is.") == {}


def test_no_pin_reminder_once_the_chat_pinned():
    state_sweep_recent()
    run("UserPromptSubmit", {"prompt": "hi"})
    tool("mcp__ccd_sidebar__move_sessions", {"session_ids": ["self"], "section_id": "cg-1"})
    run("UserPromptSubmit", {"prompt": "next step"})
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": "self", "pinned": True})
    assert stop(last="Here it is.") == {}


def test_self_actions_logged_with_chat_id():
    settle_first_turn()
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": "self", "pinned": False})
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": OTHER, "pinned": False})
    actions = [(e["action"], e["target"]) for e in state.read_log()]
    assert ("file", ME) in actions and ("unpin", ME) in actions and ("unpin", OTHER) in actions
    assert state.load_chat(ME)["pinned"] is False


def test_get_session_marks_filed_and_nested():
    run("UserPromptSubmit")
    resp = [{"type": "text", "text": json.dumps({"sessionId": ME, "group": {"id": "cg-1", "name": "S"},
                                                  "parentSessionId": "local_p", "detached": False})}]
    tool("mcp__ccd_session_mgmt__get_session", {"session_id": "self"}, resp)
    st = state.load_chat(ME)
    assert st["filed"] is True and st["nested"] is True
    tool("mcp__ccd_session_mgmt__detach_session", {"session_id": "self"})
    assert state.load_chat(ME)["nested"] is False


def test_archive_logged_only_when_it_worked():
    tool("mcp__ccd_session_mgmt__archive_session", {"session_id": "local_a"},
         'Archived session local_a ("done: A").')
    tool("mcp__ccd_session_mgmt__archive_session", {"session_id": "local_b"},
         "Session local_b is still working and was not archived.")
    assert [e["target"] for e in state.read_log() if e["action"] == "archive"] == ["local_a"]


# --- pick-up chats and handing off ------------------------------------------

PICKUP_PROMPT = ('Background (from the session that started this one): finish the battle helper.\n'
                 'Task: Pick up "Puzzle app battle helper step 1, parts 7-8".\n'
                 'first: rename session local_0a1b2c3d to "handed off: Pick up: Puzzle app" '
                 '(skip if it already starts with "done: " or "handed off: "; do not archive it)')


def test_pickup_prompt_gets_pickup_note():
    note = ctx(run("UserPromptSubmit", {"prompt": PICKUP_PROMPT}))
    for word in ("detach_session", "set_pinned", "move_sessions", "done: ", "set_session_title"):
        assert word in note, word
    assert "handed-off" in note
    assert state.load_chat(ME)["pickup"] is True
    assert len(note) < 900


def test_pick_up_title_prompt_counts_as_pickup():
    run("UserPromptSubmit", {"prompt": "Pick up: tidy-chats review fixes. Read the notes first."})
    assert state.load_chat(ME)["pickup"] is True
    run("UserPromptSubmit", {"prompt": 'Context first.\nPick up "example.com upgrade". Read the notes.'},
        CLAUDE_CODE_HOST_SESSION_ID=OTHER)
    assert state.load_chat(OTHER)["pickup"] is True


def test_plain_first_prompt_is_not_a_pickup():
    note = ctx(run("UserPromptSubmit", {"prompt": "Fix the deck page"}))
    assert "first turn" in note and "handed-off" not in note
    assert not state.load_chat(ME).get("pickup")


def test_pickup_stop_reminds_once_when_still_nested():
    state_sweep_recent()
    run("UserPromptSubmit", {"prompt": PICKUP_PROMPT})
    resp = json.dumps({"sessionId": ME, "group": {"id": "cg-1", "name": "S"},
                       "parentSessionId": "local_p", "detached": False})
    tool("mcp__ccd_session_mgmt__get_session", {"session_id": "self"}, resp)
    note = ctx(stop())
    assert "detach_session" in note and "set_pinned" in note
    assert stop(now=T0 + 5) == {}


def test_get_session_in_pickup_logs_pickup_row():
    # The pick-up started, so the sweep may unpin the chat it continues if that unpin is denied.
    state.log_action({"action": "handoff", "target": "local_p", "chat": "local_p", "at": T0 - 50})
    run("UserPromptSubmit", {"prompt": PICKUP_PROMPT})
    nested = json.dumps({"sessionId": ME, "group": {"id": "cg-1", "name": "S"},
                         "parentSessionId": "local_p", "detached": False})
    tool("mcp__ccd_session_mgmt__get_session", {"session_id": "self"}, nested)
    tool("mcp__ccd_session_mgmt__detach_session", {"session_id": "self"})
    detached = json.dumps({"sessionId": ME, "group": {"id": "cg-1", "name": "S"},
                           "parentSessionId": "local_p", "detached": True})
    tool("mcp__ccd_session_mgmt__get_session", {"session_id": "self"}, detached, now=T0 + 5)
    assert [e for e in state.read_log() if e["action"] == "pickup"] == [
        {"action": "pickup", "target": "local_p", "chat": ME, "at": T0}]


def test_pickup_row_when_already_detached_and_only_for_pickups():
    state.log_action({"action": "handoff", "target": "local_p", "chat": "local_p", "at": T0 - 50})
    run("UserPromptSubmit", {"prompt": PICKUP_PROMPT})
    detached = json.dumps({"sessionId": ME, "parentSessionId": "local_p", "detached": True})
    tool("mcp__ccd_session_mgmt__get_session", {"session_id": "self"}, detached)
    run("UserPromptSubmit", {"prompt": "Fix the deck page"}, CLAUDE_CODE_HOST_SESSION_ID=OTHER)
    side = json.dumps({"sessionId": OTHER, "parentSessionId": "local_p", "detached": False})
    tool("mcp__ccd_session_mgmt__get_session", {"session_id": "self"}, side,
         CLAUDE_CODE_HOST_SESSION_ID=OTHER)
    pickups = [(e["target"], e["chat"]) for e in state.read_log() if e["action"] == "pickup"]
    assert pickups == [("local_p", ME)]


def test_pickup_quiet_when_detached_filed_and_pinned():
    state_sweep_recent()
    run("UserPromptSubmit", {"prompt": PICKUP_PROMPT})
    resp = json.dumps({"sessionId": ME, "group": {"id": "cg-1", "name": "S"},
                       "parentSessionId": "local_p", "detached": False})
    tool("mcp__ccd_session_mgmt__get_session", {"session_id": "self"}, resp)
    tool("mcp__ccd_session_mgmt__detach_session", {"session_id": "self"})
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": "self", "pinned": True})
    assert stop() == {}


def test_finished_pickup_is_not_told_it_missed_its_steps():
    # A pick-up that did its steps, then finished (done, unpinned, completed), got a false
    # "pick-up steps were not all seen" note at its last Stop, which took the sweep's turn.
    run("UserPromptSubmit", {"prompt": PICKUP_PROMPT})
    resp = json.dumps({"sessionId": ME, "group": {"id": "cg-1", "name": "S"},
                       "parentSessionId": "local_p", "detached": False})
    tool("mcp__ccd_session_mgmt__get_session", {"session_id": "self"}, resp)
    tool("mcp__ccd_session_mgmt__detach_session", {"session_id": "self"})
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": "self", "pinned": True})
    tool("mcp__ccd_session_mgmt__set_session_title", {"session_id": "self", "title": "done: Pick up: x"})
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": "self", "pinned": False})
    tool("mcp__ccd_sidebar__mark_completed", {"session_id": "self"})
    tool(WRAP, {"recap": "All done."})
    note = ctx(stop())
    assert "pick-up" not in note
    assert "sweep is due" in note


def test_handing_off_chat_keeps_its_pin():
    state_sweep_recent()
    settle_first_turn()
    tool("mcp__ccd_session__start_session", {"title": "Pick up: tidy-chats", "prompt": "p"})
    assert tool(WRAP, {"recap": "Handed off."}) == {}
    assert stop() == {}


def test_handing_off_is_logged_for_the_sweep():
    settle_first_turn()
    tool("mcp__ccd_session__start_session", {"title": "Pick up: tidy-chats", "prompt": "p"})
    tool("mcp__ccd_session__start_session", {"title": "Fix the flaky test", "prompt": "p"})
    assert [e["target"] for e in state.read_log() if e["action"] == "handoff"] == [ME]


def test_handed_off_flag_lasts_one_turn():
    state_sweep_recent()
    settle_first_turn()
    tool("mcp__ccd_session__start_session", {"title": "Pick up: tidy-chats", "prompt": "p"})
    run("UserPromptSubmit", {"prompt": "one more fix"})
    assert "done: " in ctx(tool(WRAP, {"recap": "Fixed."}))


def test_handed_off_survives_automated_turn():
    # A side session ending after a hand-off got "rename done:, unpin, mark completed".
    state_sweep_recent()
    settle_first_turn()
    tool("mcp__ccd_session__start_session", {"title": "Pick up: tidy-chats", "prompt": "p"})
    for prompt in (REMINDED, AUTOMATED[0]):
        assert run("UserPromptSubmit", {"prompt": prompt}) == {}
        assert tool(WRAP, {"recap": "Side session done."}) == {}
        assert stop() == {}


def test_no_pickup_row_when_the_parent_never_handed_off():
    # A side session whose brief only mentions a handoff file is no pick-up: its parent never
    # handed off, and a pickup row would count that open chat as finished.
    run("UserPromptSubmit", {"prompt": "Fix the deck page. Leave notes in logs/handoff.md."})
    side = json.dumps({"sessionId": ME, "parentSessionId": "local_p", "detached": False})
    tool("mcp__ccd_session_mgmt__get_session", {"session_id": "self"}, side)
    assert state.load_chat(ME).get("pickup") is True
    assert [e for e in state.read_log() if e["action"] == "pickup"] == []


# Review round 2, finding 2: P's card was picked up; he wrote in P again (reopen); P started a
# helper titled "Footer audit" whose brief names logs/handoff.md. The helper's get_session logged
# a pickup on P, and the next sweep renamed the open chat done: and unpinned it.
P, PICKER, HELPER = "local_p", "local_y", "local_z"
SITE_PICKUP = "Pick up: site\nRead logs/handoff.md first."


def as_p(name, tool_input, now):
    tool(name, tool_input, now=now, CLAUDE_CODE_HOST_SESSION_ID=P)


def p_hands_off(now):
    as_p("mcp__ccd_session__start_session", {"title": "Pick up: site", "prompt": "p"}, now)


def reads_own_session(cid, title, now, prompt=SITE_PICKUP):
    run("UserPromptSubmit", {"prompt": prompt}, now=now - 1, CLAUDE_CODE_HOST_SESSION_ID=cid)
    info = json.dumps({"sessionId": cid, "title": title, "parentSessionId": P, "detached": False})
    tool("mcp__ccd_session_mgmt__get_session", {"session_id": "self"}, info, now=now,
         CLAUDE_CODE_HOST_SESSION_ID=cid)


def pickup_rows():
    return [(e["target"], e["chat"]) for e in state.read_log() if e["action"] == "pickup"]


def p_picked_up_then_reopened():
    run("UserPromptSubmit", {"prompt": "Fix the site"}, now=T0, CLAUDE_CODE_HOST_SESSION_ID=P)
    p_hands_off(T0 + 10)
    reads_own_session(PICKER, "Pick up: site", T0 + 21)
    run("UserPromptSubmit", {"prompt": "Back here: also check the footer"}, now=T0 + 100,
        CLAUDE_CODE_HOST_SESSION_ID=P)
    as_p("mcp__ccd_session_mgmt__set_session_title", {"session_id": "self", "title": "Fix the site"}, T0 + 101)
    as_p("mcp__ccd_sidebar__set_pinned", {"session_id": "self", "pinned": True}, T0 + 102)


def test_helper_of_a_reopened_chat_logs_no_pickup():
    p_picked_up_then_reopened()
    as_p("mcp__ccd_session__start_session", {"title": "Footer audit", "prompt": "p"}, T0 + 110)
    reads_own_session(HELPER, "Footer audit", T0 + 121,
                      prompt="Audit the footer. Context is in logs/handoff.md, section 2026-12-14.")
    assert state.load_chat(HELPER)["pickup"] is True  # its brief names a handoff file
    assert pickup_rows() == [(P, PICKER)]
    assert P not in planner.picked_up(state.read_log())


def test_pickup_titled_pick_up_logs_after_the_parent_renamed_itself():
    run("UserPromptSubmit", {"prompt": "Fix the site"}, now=T0, CLAUDE_CODE_HOST_SESSION_ID=P)
    p_hands_off(T0 + 10)
    as_p("mcp__ccd_session_mgmt__set_session_title", {"session_id": "self", "title": "handed off: site"},
         T0 + 12)
    reads_own_session(PICKER, "Pick up: site", T0 + 21)
    reads_own_session(HELPER, "pick up: site, part 2", T0 + 31)
    assert pickup_rows() == [(P, PICKER), (P, HELPER)]


def test_renamed_pickup_logs_when_the_handoff_is_newest():
    p_picked_up_then_reopened()
    p_hands_off(T0 + 150)
    reads_own_session(HELPER, "Site footer", T0 + 200)
    assert pickup_rows() == [(P, PICKER), (P, HELPER)]


# The two isMeta prompt shapes another session's message arrives in (ids and text invented;
# tags, attributes and layout as the app sends them).
HANDBACK = ('Another Claude session sent a message:\n<agent-message from="a0b1c2d3e4f5a6b7c">\n'
            '[Subagent hand-back] The text below is the final report of a subagent this session '
            'delegated to. The report follows:\n  ## Review: lens two\n  \n  All six reviews are '
            'saved.\n</agent-message>\n\nThat "other Claude session" is an agent working inside '
            'this same session, so this was not typed by your user.')
PEER = ('Another Claude session sent a message:\n<cross-session-message '
        'from="local_0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d" from-name="Pick up: deck polish, build v1">\n'
        'His feedback on draft 1: fold it into your polish.\n</cross-session-message>\n\n'
        'This came from another Claude session, not typed by the user.')


def handed_off_chat():
    state_sweep_recent()
    settle_first_turn()
    tool("mcp__ccd_session__start_session", {"title": "Pick up: tidy-chats", "prompt": "p"})


def test_agent_message_handback_is_automated():
    handed_off_chat()
    assert run("UserPromptSubmit", {"prompt": HANDBACK}) == {}
    assert state.load_chat(ME)["handed_off"] is True


def test_cross_session_message_with_first_line_is_automated():
    handed_off_chat()
    assert run("UserPromptSubmit", {"prompt": PEER}) == {}
    assert state.load_chat(ME)["handed_off"] is True


def test_real_handback_after_pickup_card_no_finish_note():
    # Chat local_4d8555c0, 2026-12-09 22:34-22:39 (ids and text invented): a pick-up chat made its
    # own pick-up card and ended the turn; a subagent's hand-back woke it, and its wrap_up got the
    # finish note ("rename done:, unpin") instead of keeping the hand-off.
    state_sweep_recent()
    run("UserPromptSubmit", {"prompt": PICKUP_PROMPT})
    nested = json.dumps({"sessionId": ME, "title": "Pick up: deck plan", "group": {"id": "cg-1"},
                         "parentSessionId": "local_p", "detached": False, "pinned": False})
    tool("mcp__ccd_session_mgmt__get_session", {"session_id": "self"}, nested)
    tool("mcp__ccd_session_mgmt__detach_session", {"session_id": "self"})
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": "self", "pinned": True})
    run("UserPromptSubmit", {"prompt": "Run the six reviews, then hand off."}, now=T0 + 60)
    card = {"initiation": "own_initiative", "context": "fresh", "title": "Pick up: deck plan v2 and build",
            "prompt": "Pick up: deck plan v2, then build. Read the handoff section first."}
    proposed = [{"type": "text", "text": 'Proposed "Pick up: deck plan v2 and build" (task_id: '
                 'task_0a1b2c3d). The user sees a card and nothing runs until they start it.'}]
    assert tool("mcp__ccd_session__start_session", card, proposed, now=T0 + 100) == {}
    boxless = [{"type": "text", "text": "Nothing is pending, so the app draws no box; the recap is "
                "the session's status."}]
    assert tool(WRAP, {"recap": "The plan is reviewed; a pick-up card is ready."}, boxless,
                now=T0 + 110) == {}
    assert stop(now=T0 + 120, last='Click the "Pick up: deck plan v2 and build" card to keep going.') == {}
    assert run("UserPromptSubmit", {"prompt": HANDBACK}, now=T0 + 400) == {}
    assert tool(WRAP, {"recap": "All six reviews are in and saved for the pick-up."}, boxless,
                now=T0 + 420) == {}
    assert stop(now=T0 + 421, last="The last review is saved where the pick-up will read it.") == {}


def test_user_text_after_reminders_is_not_automated():
    # His own words often follow the reminder blocks ("Why is this still pinned?").
    handed_off_chat()
    tool("mcp__ccd_session_mgmt__set_session_title", {"session_id": "self", "title": "handed off: Build"})
    prompt = REMINDED.split("<side-sessions-event>")[0] + "Why is this still pinned?"
    assert "working in this chat" in ctx(run("UserPromptSubmit", {"prompt": prompt}))
    assert state.load_chat(ME)["handed_off"] is False


# --- his message in a chat another chat picked up (review round 1) ---------

def reopens():
    return [e for e in state.read_log() if e["action"] == "reopen"]


def picked_up_chat(row="pickup"):
    handed_off_chat()
    state.log_action({"action": row, "target": ME, "chat": OTHER, "by": "keeper", "at": T0 + 50})


def test_his_prompt_in_a_picked_up_chat_logs_reopen():
    # The sweep plans "rename done: + unpin" for a picked-up chat; his own message there makes it
    # open work again, so the sweep and pin-outcome leave it alone (local_da9135cb).
    picked_up_chat()
    assert ME in planner.picked_up(state.read_log())
    run("UserPromptSubmit", {"prompt": "Start it"}, now=T0 + 60)
    assert reopens() == [{"action": "reopen", "target": ME, "chat": ME, "by": "user", "at": T0 + 60}]
    assert state.load_chat(ME)["reopened"] is True
    assert ME not in planner.picked_up(state.read_log())
    run("UserPromptSubmit", {"prompt": "and one more fix"}, now=T0 + 70)
    assert len(reopens()) == 1
    assert state.load_chat(ME)["reopened"] is False


def test_his_prompt_after_another_chat_renamed_it_done_logs_reopen():
    picked_up_chat("rename_done")
    run("UserPromptSubmit", {"prompt": "Clicked it"}, now=T0 + 60)
    assert [e["target"] for e in reopens()] == [ME]


def test_app_and_peer_prompts_never_reopen():
    picked_up_chat()
    for prompt in AUTOMATED + [REMINDED, HANDBACK, PEER]:
        run("UserPromptSubmit", {"prompt": prompt}, now=T0 + 60)
    assert reopens() == []
    assert not state.load_chat(ME).get("reopened")


def test_no_reopen_in_a_chat_nobody_picked_up():
    handed_off_chat()
    state.log_action({"action": "pickup", "target": ME, "chat": ME, "at": T0 + 50})
    run("UserPromptSubmit", {"prompt": "Start it"}, now=T0 + 60)
    assert reopens() == []


def test_no_reopen_in_a_chat_he_keeps_pinned():
    # local_a94c33f2 keeps its behaviour: his keep_pinned rule, no reopen row, no finish note.
    state.save_rules([{"kind": "keep_pinned", "match": "session", "value": ME}])
    picked_up_chat()
    run("UserPromptSubmit", {"prompt": "Start it"}, now=T0 + 60)
    assert reopens() == []
    assert not state.load_chat(ME).get("reopened")
    assert stop(now=T0 + 70, last="Started it.") == {}


def test_his_reply_about_the_card_finishes_the_reopened_chat():
    # local_c4596617, 2026-12-01 (ids and text invented): the pick-up renamed it done: and unpinned
    # it; his "start the pick up session" brought the working note, the chat dropped done: and
    # pinned itself, and the turn ended without wrap_up, so no finish note came: pinned 10 days.
    handed_off_chat()
    tool("mcp__ccd_session_mgmt__set_session_title", {"session_id": ME, "title": "done: Build"},
         now=T0 + 10, CLAUDE_CODE_HOST_SESSION_ID=OTHER)
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": ME, "pinned": False},
         now=T0 + 11, CLAUDE_CODE_HOST_SESSION_ID=OTHER)
    note = ctx(run("UserPromptSubmit", {"prompt": "start the pick up session"}, now=T0 + 20))
    assert PIN in note and DROP_DONE in note
    tool("mcp__ccd_session_mgmt__set_session_title", {"session_id": "self", "title": "Build"}, now=T0 + 21)
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": "self", "pinned": True}, now=T0 + 22)
    note = ctx(stop(now=T0 + 30, last="Click the pick-up card in the sidebar to start it.")) or ""
    assert "done: " in note and "set_pinned \"self\" false" in note and "mark_completed" in note


def test_reopened_chat_that_asks_a_question_waits():
    picked_up_chat()
    run("UserPromptSubmit", {"prompt": "Start it"}, now=T0 + 60)
    assert stop(now=T0 + 70, last="Want me to start it for you?") == {}
    assert state.load_chat(ME)["waiting"] is True


def test_other_side_session_does_not_count_as_handoff():
    settle_first_turn()
    tool("mcp__ccd_session__start_session", {"title": "Fix the flaky test", "prompt": "p"})
    assert "done: " in ctx(tool(WRAP, {"recap": "r"}))



# --- a withdrawn pick-up card (review round 2) -----------------------------

# Real answers (ids invented): start_session proposing a card, and what dismiss_task said in 101
# calls in the transcripts, 2026-10 to 2026-12. A card that stays says "Nothing was changed".
CARD = "task_0a1b2c3d"
PROPOSED = [{"type": "text", "text": 'Proposed "Pick up: tidy-chats" (task_id: task_0a1b2c3d). The '
             'user sees a card and nothing runs until they start it — with a click, or by telling '
             'you (then call start_session with proposal_id task_0a1b2c3d and nothing else). It '
             'expires in 7 days unless started; dismiss_task withdraws it.'}]
WITHDRAWN = [
    "Task task_0a1b2c3d withdrawn — the chip is no longer shown to the user. Continue your current work.",
    "Task task_0a1b2c3d had already left the queue (dismissed earlier, or displaced by newer "
    "suggestions); any copy kept for later is being withdrawn too. Do not re-flag it."]
NOT_WITHDRAWN = [
    "Task task_0a1b2c3d was already started — it's no longer pending and can't be withdrawn. "
    "Nothing was changed.",
    "Task task_0a1b2c3d was already started by the user — it's no longer pending and can't be "
    "withdrawn. Nothing was changed.",
    "Task task_0a1b2c3d is no longer pending, so there is nothing to withdraw: it was started in its "
    "own session, or the user sent it to this one, which starts none. If their message asks you to "
    "do it here, no other session has it, so carry on. Nothing was changed.",
    "Not withdrawn: task_0a1b2c3d is not pending.",  # invented: the shape the tool's description names
]


def card_made(card=PROPOSED, now=T0):
    tool("mcp__ccd_session__start_session", {"title": "Pick up: tidy-chats", "prompt": "p",
                                             "initiation": "own_initiative"}, card, now=now)


def dismiss(text=WITHDRAWN[0], task_id=CARD, now=T0 + 20):
    return tool("mcp__ccd_session__dismiss_task", {"task_id": task_id, "reason": "doing it here"},
                [{"type": "text", "text": text}], now=now)


def dismiss_rows():
    return [e for e in state.read_log() if e["action"] == "dismiss"]


def my_plan():
    """The sweep's plan for this chat, finished and still pinned."""
    me = {"sessionId": ME, "title": "done: Build", "cwd": "/w", "isArchived": False, "isRunning": False,
          "lastActivityAt": iso(1), "group": {"id": "cg-1", "name": "System"}, "pinned": True}
    p = planner.make_plan([me], now=datetime.fromtimestamp(T0, timezone.utc), self_id="local_sweeper",
                          rules=[], log=state.read_log(), opts={})
    return [u["id"] for u in p["unpin"]], p["kept"]


@pytest.mark.parametrize("text", WITHDRAWN)
def test_withdrawn_pickup_card_ends_the_keep(text):
    # Finding 1: the chat withdrew its card, finished, renamed itself done: and skipped its own
    # unpin; its handoff row kept it pinned until the row left the 2000-row log (about 19 days).
    settle_first_turn()
    card_made()
    assert my_plan() == ([], [ME])
    dismiss(text)
    assert dismiss_rows() == [{"action": "dismiss", "target": ME, "chat": ME, "at": T0 + 20}]
    assert state.load_chat(ME)["handed_off"] is False
    tool("mcp__ccd_session_mgmt__set_session_title", {"session_id": "self", "title": "done: Build"},
         now=T0 + 30)
    assert my_plan() == ([ME], [])


def test_dismissing_another_card_changes_nothing():
    settle_first_turn()
    card_made()
    dismiss(task_id="task_9f8e7d6c")
    assert dismiss_rows() == []
    assert state.load_chat(ME)["handed_off"] is True
    assert my_plan() == ([], [ME])


@pytest.mark.parametrize("text", NOT_WITHDRAWN)
def test_a_card_that_was_not_withdrawn_changes_nothing(text):
    settle_first_turn()
    card_made()
    dismiss(text)
    assert dismiss_rows() == []
    assert state.load_chat(ME)["handed_off"] is True
    assert my_plan() == ([], [ME])


def test_new_handoff_after_a_dismiss_keeps_again():
    settle_first_turn()
    card_made()
    dismiss()
    card_made([{"type": "text", "text": PROPOSED[0]["text"].replace(CARD, "task_5e6f7a8b")}], now=T0 + 30)
    assert state.load_chat(ME)["handed_off"] is True
    assert my_plan() == ([], [ME])
    dismiss(now=T0 + 40)  # the first card again: the new one still waits
    assert len(dismiss_rows()) == 1
    assert my_plan() == ([], [ME])


def test_withdraw_then_finish_in_one_turn_gets_the_finish_note():
    state_sweep_recent()
    settle_first_turn()
    card_made()
    dismiss()
    assert "done: " in ctx(tool(WRAP, {"recap": "Did it here instead of in a pick-up."}))

# --- Stop -------------------------------------------------------------------

def test_stop_reminds_missed_finish_once():
    settle_first_turn()
    state_sweep_recent()
    tool(WRAP, {"recap": "r"})
    out = stop()
    assert out["hookSpecificOutput"]["hookEventName"] == "Stop"
    assert "mark_completed" in ctx(out)
    assert stop(now=T0 + 5) == {}


def test_stop_quiet_when_finish_steps_done():
    settle_first_turn()
    state_sweep_recent()
    tool(WRAP, {"recap": "r"})
    tool("mcp__ccd_session_mgmt__set_session_title", {"session_id": "self", "title": "done: x"})
    assert stop() == {}


def test_stop_reminds_unfiled_once():
    state_sweep_recent()
    run("UserPromptSubmit")
    out = stop()
    assert "move_sessions" in ctx(out)
    assert stop(now=T0 + 5) == {}


def test_stop_no_unfiled_reminder_for_nested_side_session():
    state_sweep_recent()
    run("UserPromptSubmit")
    resp = json.dumps({"sessionId": ME, "group": None, "parentSessionId": "local_p", "detached": False})
    tool("mcp__ccd_session_mgmt__get_session", {"session_id": "self"}, resp)
    assert stop() == {}


def state_sweep_recent():
    state.try_lock("local_somebody", T0 - 60)
    state.release_lock("local_somebody", T0 - 60)


def test_stop_takes_lock_when_due():
    settle_first_turn()
    out = stop()
    assert "list_sessions" in ctx(out)
    assert state.sweep_state()["lock"]["holder"] == ME


def test_stop_no_sweep_when_recent():
    settle_first_turn()
    state_sweep_recent()
    assert stop() == {}


def test_stop_skips_sweep_when_lock_held_elsewhere():
    settle_first_turn()
    state.try_lock(OTHER, T0 - 10)
    assert stop() == {}


def test_stop_skips_sweep_when_waiting():
    settle_first_turn()
    tool(WRAP, {"recap": "r", "ask": "Which one?"})
    assert stop() == {}
    assert state.sweep_state()["lock"] is None


def test_stop_skips_sweep_after_question_without_wrap_up():
    settle_first_turn()
    assert stop(last="Which one do you want?") == {}
    assert state.sweep_state()["lock"] is None
    assert state.load_chat(ME)["waiting"] is True


def test_wrap_up_flag_lasts_one_turn():
    settle_first_turn()
    tool(WRAP, {"recap": "r"})
    run("UserPromptSubmit", {"prompt": "quick question"})
    assert stop(last="Want the long version?") == {}
    assert state.sweep_state()["lock"] is None


def test_stop_skips_big_transcript_unless_overdue(tmp_path):
    settle_first_turn()
    big = tmp_path / "t.jsonl"
    big.write_bytes(b"x" * (4 * 1024 * 1024 + 1))
    state.try_lock("local_somebody", T0 - 7 * 3600)
    state.release_lock("local_somebody", T0 - 7 * 3600)  # 7 h ago: due, not a day overdue
    assert stop(transcript=big) == {}
    state.try_lock("local_somebody", T0 - 31 * 3600)
    state.release_lock("local_somebody", T0 - 31 * 3600)  # 31 h ago: 25 h overdue
    assert "list_sessions" in ctx(stop(transcript=big))


def test_stop_hook_active_never_adds_notes():
    run("UserPromptSubmit")
    assert stop(active=True) == {}


def test_list_sessions_swapped_only_for_holder():
    settle_first_turn()
    stop()  # takes the lock
    resp = [{"type": "text", "text": sessions_json()}]
    out = tool("mcp__ccd_session_mgmt__list_sessions", {"limit": 200}, resp)
    swapped = out["hookSpecificOutput"]["updatedMCPToolOutput"]
    assert isinstance(swapped, list) and swapped[0]["type"] == "text"
    assert "local_old" in swapped[0]["text"] and "archive_session" in swapped[0]["text"]
    other = tool("mcp__ccd_session_mgmt__list_sessions", {"limit": 200}, resp,
                 CLAUDE_CODE_HOST_SESSION_ID=OTHER)
    assert other == {}


def test_list_sessions_swap_mirrors_string_shape():
    settle_first_turn()
    stop()
    out = tool("mcp__ccd_session_mgmt__list_sessions", {"limit": 200}, sessions_json())
    assert isinstance(out["hookSpecificOutput"]["updatedMCPToolOutput"], str)
    out = tool("mcp__ccd_session_mgmt__list_sessions", {"limit": 200},
               {"content": [{"type": "text", "text": sessions_json()}]})
    assert out["hookSpecificOutput"]["updatedMCPToolOutput"]["content"][0]["type"] == "text"


def test_nested_sweeper_keeps_its_parent_open():
    settle_first_turn()
    resp = json.dumps({"sessionId": ME, "group": {"id": "cg-1", "name": "S"},
                       "parentSessionId": "local_old", "detached": False})
    tool("mcp__ccd_session_mgmt__get_session", {"session_id": "self"}, resp)
    stop()  # takes the lock
    without_me = [c for c in json.loads(sessions_json()) if c["sessionId"] != ME]
    out = tool("mcp__ccd_session_mgmt__list_sessions", {"limit": 200}, json.dumps(without_me))
    text = out["hookSpecificOutput"]["updatedMCPToolOutput"]
    assert "local_old" not in text


def test_list_sessions_swap_only_for_a_full_list():
    settle_first_turn()
    stop()  # takes the lock
    for args in ({}, {"limit": 50}, {"limit": "lots"}, {"limit": 200, "linked": True},
                 {"limit": 200, "group": "System"}):
        assert tool("mcp__ccd_session_mgmt__list_sessions", args, sessions_json()) == {}, args


def test_list_at_its_limit_holds_archives():
    settle_first_turn()
    stop()
    rows = json.loads(sessions_json())
    rows += [{"sessionId": "local_f%d" % i, "title": "Filler %d" % i, "cwd": "/w", "isArchived": False,
              "isRunning": False, "lastActivityAt": iso(1), "group": {"id": "cg-1", "name": "System"}}
             for i in range(200 - len(rows))]
    out = tool("mcp__ccd_session_mgmt__list_sessions", {"limit": 200}, json.dumps(rows))
    text = out["hookSpecificOutput"]["updatedMCPToolOutput"]
    assert "archive_session" not in text and "local_old" not in text
    assert "limit" in text


def oversize_error(path):
    return ("Error: result (57,464 characters across 1,591 lines) exceeds maximum allowed tokens. "
            "Output has been saved to %s.\nFormat: Plain text\n- For targeted searches: use grep." % path)


def test_oversized_list_planned_from_the_saved_file(tmp_path):
    settle_first_turn()
    stop()  # takes the lock
    home = tmp_path / "cfg"
    saved = home / "projects" / "-w" / "abc" / "tool-results" / "mcp-ccd_session_mgmt-list_sessions-1.txt"
    saved.parent.mkdir(parents=True)
    saved.write_text(sessions_json())
    out = tool("mcp__ccd_session_mgmt__list_sessions", {"limit": 200}, oversize_error(saved),
               CLAUDE_CONFIG_DIR=str(home))
    text = out["hookSpecificOutput"]["updatedMCPToolOutput"]
    assert "local_old" in text and "archive_session" in text and "Error" not in text


def test_oversized_list_outside_config_dir_ignored(tmp_path):
    settle_first_turn()
    stop()
    stray = tmp_path / "elsewhere" / "tool-results" / "mcp-ccd_session_mgmt-list_sessions-1.txt"
    stray.parent.mkdir(parents=True)
    stray.write_text(sessions_json())
    assert tool("mcp__ccd_session_mgmt__list_sessions", {"limit": 200}, oversize_error(stray),
                CLAUDE_CONFIG_DIR=str(tmp_path / "cfg")) == {}


def test_list_sessions_unparseable_passes_through():
    settle_first_turn()
    stop()
    assert tool("mcp__ccd_session_mgmt__list_sessions", {}, "Error: no app window") == {}


def test_continuation_releases_lock_even_without_plan():
    settle_first_turn()
    stop()  # takes the lock, chat ignores the note
    assert stop(now=T0 + 30, active=True) == {}
    ss = state.sweep_state()
    assert ss["lock"] is None and ss["last_sweep_at"] == T0 + 30


def test_holder_releases_on_next_stop_even_if_not_flagged_active():
    settle_first_turn()
    stop()
    assert stop(now=T0 + 30) == {}
    assert state.sweep_state()["lock"] is None


def test_overrides_become_ideas_deduped():
    settle_first_turn()
    state.log_action({"action": "unpin", "target": "local_old", "at": 1.0})
    sessions = json.loads(sessions_json())
    sessions[0]["pinned"] = True  # the user pinned it back
    for i in range(2):
        state.try_lock(ME, T0 + i)
        tool("mcp__ccd_session_mgmt__list_sessions", {"limit": 200}, json.dumps(sessions), now=T0 + i)
        state.release_lock(ME, T0 + i)
    ideas = state.load_ideas()
    assert len(ideas) == 1
    assert ideas[0]["kind"] == "keep_pinned" and ideas[0]["target"] == "local_old"
    assert ideas[0]["count"] == 1 and ideas[0]["status"] == "pending"
    state.log_action({"action": "unpin", "target": "local_old", "at": 2.0})
    state.try_lock(ME, T0 + 9)
    out = tool("mcp__ccd_session_mgmt__list_sessions", {"limit": 200}, json.dumps(sessions), now=T0 + 9)
    assert state.load_ideas()[0]["count"] == 2
    assert "1 rule idea" in out["hookSpecificOutput"]["updatedMCPToolOutput"]


def test_rejected_idea_not_raised_again():
    settle_first_turn()
    state.save_ideas([{"id": "1", "kind": "keep_pinned", "target": "local_old", "status": "rejected",
                       "events": [1.0], "count": 1}])
    state.log_action({"action": "unpin", "target": "local_old", "at": 5.0})
    sessions = json.loads(sessions_json())
    sessions[0]["pinned"] = True
    state.try_lock(ME, T0)
    out = tool("mcp__ccd_session_mgmt__list_sessions", {"limit": 200}, json.dumps(sessions))
    assert len(state.load_ideas()) == 1
    assert "rule idea" not in out["hookSpecificOutput"]["updatedMCPToolOutput"]


def test_fallback_finish_without_wrap_up():
    state_sweep_recent()
    run("UserPromptSubmit", CLAUDE_CODE_TERMINAL_MCP_TOOLS=None)
    tool("mcp__ccd_sidebar__move_sessions", {"session_ids": ["self"], "section_id": "cg-1"},
         CLAUDE_CODE_TERMINAL_MCP_TOOLS=None)
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": "self", "pinned": True},
         CLAUDE_CODE_TERMINAL_MCP_TOOLS=None)
    out = stop(last="All set, the page is live.", CLAUDE_CODE_TERMINAL_MCP_TOOLS=None)
    assert "mark_completed" in ctx(out)
    run("UserPromptSubmit", CLAUDE_CODE_TERMINAL_MCP_TOOLS=None)
    assert stop(last="Which colour do you want?", CLAUDE_CODE_TERMINAL_MCP_TOOLS=None) == {}


def test_debug_samples_saved_only_when_on(data_dir):
    tool("mcp__ccd_session_mgmt__get_session", {"session_id": "self"}, "x")
    assert not (data_dir / "samples").exists()
    (data_dir / "debug").write_text("on")
    tool("mcp__ccd_session_mgmt__get_session", {"session_id": "self"}, "x" * 10000)
    sample = json.loads((data_dir / "samples" / "get_session.json").read_text())
    assert sample["tool_input"] == {"session_id": "self"}
    assert len(json.dumps(sample)) < 6000


# --- review minors (0.1.5) ---------------------------------------------------

def test_parallel_tool_calls_keep_each_others_flags(monkeypatch):
    """Two sidebar calls in one turn run their hooks at once; neither loses the other's flag."""
    run("UserPromptSubmit", {"prompt": "hi"})
    stale = state.load_chat(ME)
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": "self", "pinned": True})
    real, calls = state.load_chat, []

    def first_read_is_stale(cid):
        if not calls:
            calls.append(cid)
            return dict(stale)
        return real(cid)

    monkeypatch.setattr(state, "load_chat", first_read_is_stale)
    tool("mcp__ccd_sidebar__move_sessions", {"session_ids": ["self"], "section_id": "cg-1"})
    monkeypatch.setattr(state, "load_chat", real)
    st = state.load_chat(ME)
    assert st["pinned"] is True and st["filed"] is True


def test_declined_rename_changes_nothing():
    settle_first_turn()
    tool("mcp__ccd_session_mgmt__set_session_title", {"session_id": "self", "title": "done: X"},
         "The user declined the new title; the session keeps its current title.")
    assert not state.load_chat(ME).get("done")
    assert not [e for e in state.read_log() if e["action"].startswith("rename")]
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": OTHER, "pinned": False},
         "The user declined this change.")
    assert not [e for e in state.read_log() if e["target"] == OTHER]


def test_a_title_that_mentions_failure_still_counts_as_renamed():
    settle_first_turn()
    tool("mcp__ccd_session_mgmt__set_session_title", {"session_id": "self", "title": "done: Fix login failure"},
         [{"type": "text", "text": 'Renamed this session to "done: Fix login failure" (was "Fix login failure").'}])
    assert state.load_chat(ME)["done"] is True


def test_actions_in_a_turn_without_a_note_are_the_users():
    settle_first_turn()  # first turn: the keeper's note asked for these
    run("UserPromptSubmit", {"prompt": "unpin the other chat"})  # pinned, so no note this turn
    tool("mcp__ccd_sidebar__set_pinned", {"session_id": OTHER, "pinned": False})
    by = {(e["action"], e["target"]): e.get("by") for e in state.read_log()}
    assert by[("pin", ME)] == "keeper" and by[("file", ME)] == "keeper"
    assert by[("unpin", OTHER)] == "user"


def test_section_hints_put_folder_matches_first():
    state.save_rules([{"kind": "section", "match": "title_word", "value": "deck", "section": "Games"},
                      {"kind": "section", "match": "cwd", "value": "/Users/u/kb", "section": "System"}])
    note = ctx(run("UserPromptSubmit", {"cwd": "/Users/u/kb/sub"}))
    assert note.index("System") < note.index("Games")


def test_pickup_note_spares_a_chat_the_user_keeps_pinned():
    state.save_rules([{"kind": "keep_pinned", "match": "session", "value": "local_old"},
                      {"kind": "keep_pinned", "match": "title_word", "value": "deck"}])
    note = ctx(run("UserPromptSubmit", {"prompt": PICKUP_PROMPT}))
    assert "local_old" in note and '"deck"' in note and len(note) < 900


def test_sweep_log_records_the_options_it_planned_with():
    settle_first_turn()
    stop()
    tool("mcp__ccd_session_mgmt__list_sessions", {"limit": 200}, sessions_json(),
         CLAUDE_PLUGIN_OPTION_FINISHED_IDLE_HOURS="1", CLAUDE_PLUGIN_OPTION_SWEEP_HOURS="2")
    sweep = [e for e in state.read_log() if e["action"] == "sweep"][-1]
    assert sweep["finished_idle_hours"] == 1.0 and sweep["sweep_hours"] == 2.0


def test_sweep_log_counts_finished_chats_held_by_an_open_one():
    settle_first_turn()
    stop()
    rows = json.loads(sessions_json()) + [
        {"sessionId": "local_top", "title": "handed off: v10", "cwd": "/w", "isArchived": False,
         "isRunning": False, "lastActivityAt": iso(99), "group": {"id": "cg-v", "name": "Video & web"}},
        {"sessionId": "local_tail", "title": "Pick up: v11", "cwd": "/w", "isArchived": False,
         "isRunning": False, "lastActivityAt": iso(30), "startedBy": "local_top", "pinned": True,
         "group": {"id": "cg-v", "name": "Video & web"}}]
    tool("mcp__ccd_session_mgmt__list_sessions", {"limit": 200}, json.dumps(rows))
    sweep = [e for e in state.read_log() if e["action"] == "sweep"][-1]
    assert sweep["held"] == 1 and sweep["held_by"] == 1
    assert sweep["held_sections"] == {"Video & web": 1}


def test_sweep_row_lists_unpin_and_kept_ids():
    # What the sidebar showed: the unpins the plan asked for (at most 25) and the finished
    # chats it left pinned, so a judge can check them without its own chat list.
    state.save_rules([{"kind": "keep_pinned", "match": "title_word", "value": "atlas"}])
    state.log_action({"action": "handoff", "target": "local_card", "chat": "local_card", "at": T0 - 50})
    settle_first_turn()
    stop()  # takes the lock
    pinned_done = {"cwd": "/w", "isArchived": False, "isRunning": False, "lastActivityAt": iso(2),
                   "pinned": True, "group": {"id": "cg-1", "name": "System"}}
    rows = json.loads(sessions_json())
    rows += [dict(pinned_done, sessionId="local_d%02d" % i, title="done: Task %d" % i) for i in range(30)]
    rows += [dict(pinned_done, sessionId="local_atlas", title="done: Atlas v14"),
             dict(pinned_done, sessionId="local_card", title="handed off: Deck"),
             dict(pinned_done, sessionId="local_busy", title="done: Busy", isRunning=True)]
    tool("mcp__ccd_session_mgmt__list_sessions", {"limit": 200}, json.dumps(rows))
    sweep = [e for e in state.read_log() if e["action"] == "sweep"][-1]
    assert sweep["unpin"] == 30
    assert sweep.get("unpin_ids") == ["local_d%02d" % i for i in range(25)]
    assert sorted(sweep.get("kept_ids") or []) == ["local_atlas", "local_card"]


def test_sweep_row_has_version():
    settle_first_turn()
    stop()
    tool("mcp__ccd_session_mgmt__list_sessions", {"limit": 200}, sessions_json())
    sweep = [e for e in state.read_log() if e["action"] == "sweep"][-1]
    plugin = json.loads((Path(__file__).resolve().parent.parent / ".claude-plugin" / "plugin.json").read_text())
    assert sweep["version"] == plugin["version"]
