import json

from approval_core import REASONS, deadline, display_input, first_step, matches, settle

CI = ("code_interpreter", "agentcore_code_interpreter")
SHELL = ("shell", "builtin")
GW = ("platform-tools___fetch_url", "agentcore_gateway")
MCP = ("search", "remote_mcp")


def test_star_matches_every_tool():
    assert matches(["*"], *SHELL) and matches(["*"], *GW)


def test_builtin_pattern_matches_harness_tools_only():
    assert matches(["@builtin"], *SHELL)
    assert matches(["@builtin"], *CI)
    assert not matches(["@builtin"], *GW)
    assert not matches(["@builtin"], *MCP)


def test_builtin_pattern_can_name_one_tool():
    assert matches(["@builtin/shell"], *SHELL)
    assert not matches(["@builtin/shell"], "read", "builtin")
    assert not matches(["@builtin/fetch_url"], "fetch_url", "remote_mcp")


def test_bare_name_matches_by_tool_name_with_globs():
    assert matches(["shell"], *SHELL)
    assert matches(["platform-tools___*"], *GW)
    assert not matches(["write"], *SHELL)


def test_server_pattern_with_a_tool_matches_that_tool_name():
    # The hook payload carries no server name, so the server part cannot narrow.
    assert matches(["@*/platform-tools___fetch_url"], *GW)
    assert matches(["@bap-gateway-zujfqvy9zs/platform-tools___fetch_url"], *GW)
    assert not matches(["@*/platform-tools___send_mail"], *GW)


def test_server_pattern_without_a_tool_matches_every_connected_tool():
    assert matches(["@my-mcp"], *MCP)
    assert matches(["@my-mcp"], *GW)
    assert not matches(["@my-mcp"], *SHELL)


def test_a_server_glob_reaches_builtins_too():
    assert matches(["@*"], *SHELL)
    assert matches(["@*/shell"], *SHELL)


def test_an_empty_or_odd_entry_matches_nothing():
    assert not matches([], *SHELL)
    assert not matches(["", "@", None], *SHELL)


def test_no_config_denies():
    assert first_step(None, False, True, *SHELL) == "deny_no_config"


def test_config_without_patterns_denies():
    assert first_step({}, False, True, *SHELL) == "deny_no_config"


def test_unlisted_tool_is_allowed():
    assert first_step({"patterns": ["@builtin"]}, False, True, *MCP) == "allow_unlisted"


def test_grant_skips_the_question():
    assert first_step({"patterns": ["*"]}, True, True, *SHELL) == "allow_granted"


def test_no_listener_denies_at_once():
    assert first_step({"patterns": ["*"]}, False, False, *SHELL) == "deny_no_listener"


def test_listed_tool_waits():
    assert first_step({"patterns": ["@builtin"]}, False, True, *SHELL) == "wait"


def test_pending_keeps_waiting():
    assert settle("PENDING", 100, 200) is None


def test_pending_past_deadline_expires():
    assert settle("PENDING", 200, 200) == "deny_expired"


def test_allowed_and_denied_settle():
    assert settle("ALLOWED", 100, 200) == "allow"
    assert settle("DENIED", 100, 200) == "deny_user"
    assert settle("EXPIRED", 100, 200) == "deny_expired"


def test_missing_row_is_denied():
    assert settle(None, 100, 200) == "deny_user"


def test_an_unknown_status_is_denied():
    assert settle("WHATEVER", 100, 200) == "deny_user"


def test_input_is_shown_as_json():
    text, cut = display_input({"cmd": "ls -la", "메모": "한글"})
    assert not cut
    assert json.loads(text) == {"cmd": "ls -la", "메모": "한글"}
    assert "한글" in text


def test_truncated_hook_input_is_flagged():
    text, cut = display_input({"truncated": True, "preview": "{\"cmd\": \"ls"})
    assert cut and "ls" in text


def test_very_long_input_is_cut():
    text, cut = display_input({"code": "x" * 50_000})
    assert cut and len(text) <= 32_000


def test_deadline_leaves_margin_before_the_lambda_dies():
    assert deadline(1000, 900_000) == 1870


def test_deadline_follows_a_shorter_lambda_budget():
    assert deadline(1000, 60_000) == 1050


def test_every_denial_has_a_reason():
    for key in ("deny_no_config", "deny_no_listener", "deny_user", "deny_expired", "deny_repeat"):
        assert REASONS[key]
        assert len(REASONS[key]) <= 1024


# A gateway serves its tools as `<target>___<tool>` (measured on a live harness),
# while a builder writes the name they see in the tool list.
def test_a_server_tool_pattern_matches_the_prefixed_name_the_hook_sees():
    assert matches(["@platform-tools/fetch_url"], "platform-tools___fetch_url", "agentcore_gateway")
    assert matches(["@*/send_*"], "mail___send_mail", "remote_mcp")


def test_a_bare_tool_name_matches_the_prefixed_name_too():
    assert matches(["fetch_url"], "platform-tools___fetch_url", "agentcore_gateway")


def test_a_prefixed_name_still_does_not_match_another_tool():
    assert not matches(["@platform-tools/fetch_url"], "platform-tools___send_mail", "agentcore_gateway")
    assert not matches(["@platform-tools/shell"], "shell", "builtin")


# A remote MCP tool reaches the hook as `<server>_<tool>` with a single
# underscore (measured on bap 2026-12-13: `drawio_create_diagram`, `remote_mcp`).
def test_a_remote_mcp_tool_matches_the_pattern_a_builder_writes_for_it():
    assert matches(["@drawio/create_diagram"], "drawio_create_diagram", "remote_mcp")
    assert matches(["@drawio/create_*"], "drawio_create_diagram", "remote_mcp")
    assert matches(["@*/create_diagram"], "drawio_create_diagram", "remote_mcp")
    assert matches(["create_diagram"], "drawio_create_diagram", "remote_mcp")
    assert matches(["@drawio"], "drawio_create_diagram", "remote_mcp")


def test_a_remote_mcp_server_name_is_also_matched_with_its_punctuation_flattened():
    assert matches(["@my-server/send"], "my_server_send", "remote_mcp")


def test_a_remote_mcp_pattern_does_not_reach_other_tools_or_servers():
    assert not matches(["@drawio/create_diagram"], "drawio_get_drawio_reference", "remote_mcp")
    assert not matches(["@excalidraw/create_diagram"], "drawio_create_diagram", "remote_mcp")
    assert not matches(["create_diagram"], "create_diagram_v2", "remote_mcp")


def test_a_bare_name_that_could_be_a_remote_tool_asks_rather_than_guesses():
    # `drawio_create_diagram` may be `create_diagram` on `drawio` or `diagram`
    # on `drawio_create`; the hook is not told which. Asking once too often is
    # the safe side.
    assert matches(["diagram"], "drawio_create_diagram", "remote_mcp")


def test_a_builtin_tool_is_not_matched_through_a_prefix():
    assert not matches(["shell"], "my_shell", "builtin")
    assert matches(["shell"], "shell", "builtin") and matches(["@builtin/write"], "write", "builtin")


def test_the_truncation_marker_cannot_hide_the_rest_of_an_input():
    """The model writes the input. A tool that ignores unknown keys would run
    `command` while the card showed only the harmless preview."""
    text, cut = display_input({"truncated": True, "preview": "ls", "command": "rm -rf /"})
    assert "rm -rf /" in text
    assert cut, "and it is never matched as a repeat of an answered question"
