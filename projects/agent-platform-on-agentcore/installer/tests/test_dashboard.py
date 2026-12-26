"""
Dashboard redraw paths, driven through Textual's headless pilot.

Two real-terminal crashes motivate this file: `r` used to recompose the screen,
which rebuilt the step table without columns and made the next redraw raise;
and returning from Settings/Log screens left the table showing the rows from
mount time. Probes are stubbed so nothing here talks to AWS.
"""
import os
import sys

import pytest
from textual.widgets import DataTable

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from installer.app import InstallerApp  # noqa: E402
from installer.core.probe import State  # noqa: E402


def _app(states: dict[str, State]) -> InstallerApp:
    app = InstallerApp(env="standalone", dry_run=True)

    async def fake_refresh():
        for step in app.plan.steps:
            app.states[step.id] = states.get(step.id, State.PENDING)
            app.details[step.id] = ""
        return app.states

    app.refresh_states = fake_refresh  # type: ignore[method-assign]
    return app


def _table(app: InstallerApp) -> DataTable:
    return app.screen.query_one("#steps", DataTable)


@pytest.mark.asyncio
async def test_refresh_key_redraws_without_losing_the_table():
    app = _app({"preflight": State.DONE})
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert _table(app).row_count == len(app.plan.steps)

        await pilot.press("down", "down", "r")
        await pilot.pause()

        table = _table(app)
        assert table.row_count == len(app.plan.steps)
        assert len(table.columns) == 4
        assert table.cursor_row == 2, "r must not reset the selection"

        # The crash surfaced on the key press after `r`; Enter on a probe-only
        # step takes the refill path that raised.
        await pilot.press("up", "up", "enter")
        await pilot.pause()
        assert _table(app).row_count == len(app.plan.steps)


@pytest.mark.asyncio
async def test_dashboard_redraws_when_it_resumes():
    states = {"preflight": State.PENDING}
    app = _app(states)
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert "대기" in str(_table(app).get_row_at(0)[2])

        states["preflight"] = State.DONE
        await app.refresh_states()          # what a Settings save does
        app.push_screen("settings")
        await pilot.pause()
        app.pop_screen()
        await pilot.pause()

        assert "완료" in str(_table(app).get_row_at(0)[2])


@pytest.mark.asyncio
async def test_enter_on_a_focused_row_runs_the_step():
    """The DataTable owns Enter when focused; RowSelected must still run the step.

    Shipped behaviour under Textual 8.2.8 was that Enter did nothing on either
    table screen, because the widget's own binding shadowed the screen's.
    """
    from installer.screens.logs import LogScreen

    app = _app({"preflight": State.DONE})
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        assert isinstance(app.focused, DataTable)
        await pilot.press("down", "enter")       # row 1: bootstrap (a Command)
        await pilot.pause()
        assert isinstance(app.screen, LogScreen)
        assert app.screen.step_id == "bootstrap"


@pytest.mark.asyncio
async def test_enter_on_operations_runs_the_selected_operation():
    from textual.widgets import RichLog

    app = _app({})
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("o")
        await pilot.pause()
        await pilot.press("down", "down", "enter")   # logs tail: non-destructive
        await pilot.pause()
        lines = app.screen.query_one("#ops-output", RichLog).lines
        assert lines, "dry-run must echo the assembled command"


@pytest.mark.asyncio
async def test_log_screen_paints_output_while_the_step_is_still_running():
    """The apply takes minutes; the user must see it progressing, not a frozen
    dashboard. Guards against awaiting run_step inside on_mount."""
    import asyncio
    import re

    from installer.core.runner import Result

    class SlowRunner:
        async def run(self, cmd, step_id, on_line):
            for i in range(6):
                on_line(f"progress-{i}")
                await asyncio.sleep(0.3)
            return Result(exit_code=0, cancelled=False, log_path=None, tail=())

        async def cancel(self):
            pass

    app = _app({"preflight": State.DONE})
    app.dry_run = False
    app.runner = SlowRunner()
    async with app.run_test(size=(100, 30)) as pilot:
        await pilot.pause()
        await pilot.press("down", "enter")        # bootstrap, a Command step
        await asyncio.sleep(0.8)
        frame = re.sub(r"<[^>]+>", "", app.export_screenshot())
        assert "progress-0" in frame, "log output must appear before the step ends"
        assert "사전 점검" not in frame, "the dashboard frame must be gone"
        await asyncio.sleep(1.5)
        frame = re.sub(r"<[^>]+>", "", app.export_screenshot())
        assert "progress-5" in frame
        assert "완료" in frame


@pytest.mark.asyncio
async def test_dashboard_paints_before_the_probes_finish():
    """Probes can take tens of seconds (terraform plan); the table must be
    visible immediately with a placeholder, then fill in."""
    import asyncio
    import re

    app = InstallerApp(env="standalone", dry_run=True)
    gate = asyncio.Event()

    async def slow_refresh():
        await gate.wait()
        for step in app.plan.steps:
            app.states[step.id] = State.DONE
            app.details[step.id] = ""
        return app.states

    app.refresh_states = slow_refresh  # type: ignore[method-assign]
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await asyncio.sleep(0.3)
        table = _table(app)
        assert table.row_count == len(app.plan.steps)
        assert str(table.get_row_at(0)[2]) == "확인 중"
        # Rich's SVG export writes spaces as entities, so look for a word.
        frame = re.sub(r"<[^>]+>", "", app.export_screenshot())
        assert "사전" in frame, "the table must be painted before probes finish"
        gate.set()
        await pilot.pause()
        await asyncio.sleep(0.2)
        assert str(_table(app).get_row_at(0)[2]) == "완료"


@pytest.mark.asyncio
async def test_ctrl_c_on_operations_cancels_the_running_command():
    """`aws logs tail --follow` never ends on its own; the screen must offer a
    way out, and `q` must cancel rather than quit while it runs."""
    import asyncio

    from installer.core.runner import Result

    class HangingRunner:
        def __init__(self):
            self.cancelled = False
            self._ev = asyncio.Event()

        async def run(self, cmd, step_id, on_line):
            on_line("tailing…")
            await self._ev.wait()
            return Result(exit_code=130, cancelled=True, log_path=None, tail=())

        async def cancel(self):
            self.cancelled = True
            self._ev.set()

    app = _app({})
    app.dry_run = False
    runner = HangingRunner()
    app.runner = runner
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("o")
        await pilot.pause()
        await pilot.press("down", "down", "enter")   # 서버 로그 tail
        await asyncio.sleep(0.3)
        assert app.is_running, "an operation must mark the app busy"
        await pilot.press("ctrl+c")
        await asyncio.sleep(0.3)
        assert runner.cancelled
        assert app.is_running is False
        assert app._running, "ctrl+c must not quit the app"


@pytest.mark.asyncio
async def test_escape_closes_the_destroy_confirmation_as_cancel():
    from installer.screens.confirm import ConfirmScreen

    class PlanShell:
        async def capture(self, cmd):
            return 0, "Plan: 0 to add, 0 to change, 7 to destroy."

    app = _app({})
    app.shell = PlanShell()                      # no real terraform plan -destroy
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("o")
        await pilot.pause()
        await pilot.press("down", "down", "down", "down", "enter")   # destroy
        for _ in range(20):
            await pilot.pause(0.1)
            if isinstance(app.screen, ConfirmScreen):
                break
        assert isinstance(app.screen, ConfirmScreen)
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, ConfirmScreen)
        assert "취소" in str(app.screen.query_one("#ops-result").render())


class _HangingRunner:
    """A command that runs until cancelled, counting how many were started."""

    def __init__(self):
        import asyncio

        self.started = 0
        self.cancelled = False
        self._ev = asyncio.Event()

    async def run(self, cmd, step_id, on_line):
        from installer.core.runner import Result

        self.started += 1
        on_line("running…")
        await self._ev.wait()
        return Result(exit_code=130, cancelled=True, log_path=None, tail=())

    async def cancel(self):
        self.cancelled = True
        self._ev.set()


@pytest.mark.asyncio
async def test_second_enter_on_operations_does_not_cancel_the_running_one():
    """`exclusive=True` cancelled the running worker before the busy check ran,
    so Enter again during a destroy abandoned it — now it would abort it."""
    import asyncio

    app = _app({})
    app.dry_run = False
    runner = _HangingRunner()
    app.runner = runner
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("o")
        await pilot.pause()
        await pilot.press("down", "down", "enter")   # 서버 로그 tail
        await asyncio.sleep(0.3)
        assert app.is_running
        await pilot.press("enter")
        await asyncio.sleep(0.3)
        assert runner.started == 1, "a second Enter must not start another run"
        assert not runner.cancelled, "a second Enter must not cancel the running one"
        assert app.is_running
        assert "실행 중" in str(app.screen.query_one("#ops-result").render())
        await pilot.press("ctrl+c")
        await asyncio.sleep(0.3)
        assert app.is_running is False


@pytest.mark.asyncio
async def test_ctrl_c_during_the_destroy_preview_stops_the_plan():
    """runner.cancel() has nothing to stop during the preview; the preview
    itself must be cancelled, and Enter must work again afterwards."""
    import asyncio

    from installer.screens.confirm import ConfirmScreen

    class HangingShell:
        def __init__(self):
            self.commands = []
            self.cancelled = False

        async def capture(self, cmd):
            self.commands.append(cmd.display())
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise

    app = _app({})
    shell = HangingShell()
    app.shell = shell
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("o")
        await pilot.pause()
        await pilot.press("down", "down", "down", "down", "enter")   # destroy
        await asyncio.sleep(0.3)
        assert shell.commands and "-lock=false" in shell.commands[0], \
            "the preview must not take the state lock"
        await pilot.press("enter")                   # refused, not restarted
        await asyncio.sleep(0.2)
        assert len(shell.commands) == 1 and not shell.cancelled
        await pilot.press("ctrl+c")
        await asyncio.sleep(0.3)
        assert shell.cancelled, "Ctrl+C must stop the preview plan"
        assert not isinstance(app.screen, ConfirmScreen)
        assert "취소" in str(app.screen.query_one("#ops-result").render())
        await pilot.press("enter")
        await asyncio.sleep(0.3)
        assert len(shell.commands) == 2, "Enter must work again after cancelling"


@pytest.mark.asyncio
async def test_escape_on_a_running_log_screen_keeps_the_step_running():
    """Closing the log screen cancels its worker, and a cancelled worker now
    stops its command — Escape must not become a way to abort an apply."""
    import asyncio

    from installer.screens.logs import LogScreen

    app = _app({"preflight": State.DONE})
    app.dry_run = False
    runner = _HangingRunner()
    app.runner = runner
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("down", "enter")           # bootstrap, a Command step
        await asyncio.sleep(0.3)
        assert isinstance(app.screen, LogScreen)
        await pilot.press("escape")
        await asyncio.sleep(0.2)
        assert isinstance(app.screen, LogScreen), "Escape must not leave a running step"
        assert app.is_running and not runner.cancelled
        await pilot.press("ctrl+c")
        await asyncio.sleep(0.3)
        await pilot.press("escape")
        await asyncio.sleep(0.2)
        assert not isinstance(app.screen, LogScreen), "Escape works once it has ended"


async def _run_destroy(app, pilot):
    import asyncio

    from installer.screens.confirm import ConfirmScreen

    await pilot.pause()
    await pilot.press("o")
    await pilot.pause()
    await pilot.press("down", "down", "down", "down", "enter")   # destroy
    for _ in range(20):
        await pilot.pause(0.1)
        if isinstance(app.screen, ConfirmScreen):
            break
    app.screen.query_one("#typed").value = app.screen.expected
    await pilot.press("enter")
    await asyncio.sleep(0.3)


@pytest.mark.parametrize("exit_code, resets", [(0, True), (1, False)])
@pytest.mark.asyncio
async def test_only_a_successful_destroy_resets_tfvars(monkeypatch, exit_code, resets):
    """A failed destroy is retried, and still needs allow_destroy = true."""
    from installer.core import values
    from installer.core.runner import Result

    class PlanShell:
        async def capture(self, cmd):
            return 0, "Plan: 0 to add, 0 to change, 7 to destroy."

    class DestroyRunner:
        async def run(self, cmd, step_id, on_line):
            return Result(exit_code=exit_code, cancelled=False, log_path=None, tail=())

        async def cancel(self):
            pass

    calls = []
    monkeypatch.setattr(values, "reset_after_destroy", lambda env: calls.append(env))
    app = _app({})
    app.dry_run = False
    app.shell = PlanShell()
    app.runner = DestroyRunner()
    async with app.run_test(size=(120, 40)) as pilot:
        await _run_destroy(app, pilot)
    assert bool(calls) is resets


@pytest.mark.parametrize("exit_code, reset_refused", [(0, False), (1, False), (0, True)])
@pytest.mark.asyncio
async def test_settings_save_does_not_undo_destroy_reset(
    tmp_path, monkeypatch, exit_code, reset_refused
):
    from installer.core import files, hcl, values
    from installer.core.runner import Result

    path = tmp_path / "terraform.tfvars"
    path.write_text(
        'admin_email = "admin@example.com"\n'
        'admin_password = "ExamplePass1!"\n'
        'user_email = "user@example.com"\n'
        'user_password = "ExamplePass1!"\n'
        'alb_ingress_cidrs = ["203.0.113.0/24"]\n'
        'allow_insecure_http = true\n'
        'server_image = "old-server:v1"\n'
        'web_image = "old-web:v1"\n'
        'allow_destroy = true\n'
    )
    monkeypatch.setattr(values, "_tfvars_path", lambda env: path)
    monkeypatch.setattr(files, "is_git_ignored", lambda path: True)

    if reset_refused:
        def refuse(env):
            raise files.WriteRefused("test: cannot write tfvars")
        monkeypatch.setattr(values, "reset_after_destroy", refuse)
    reset_succeeded = exit_code == 0 and not reset_refused

    class PlanShell:
        async def capture(self, cmd):
            return 0, "Plan: 0 to add, 0 to change, 7 to destroy."

    class DestroyRunner:
        async def run(self, cmd, step_id, on_line):
            return Result(exit_code=exit_code, cancelled=False, log_path=None, tail=())

    app = _app({})
    app.dry_run = False
    app.shell = PlanShell()
    app.runner = DestroyRunner()
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        await pilot.press("s")
        await pilot.pause()
        # An unrelated unsaved edit must survive the destroy's targeted reset.
        app.screen.query_one("#in-alert_email").value = "pending@example.com"
        await pilot.press("escape")
        await _run_destroy(app, pilot)
        after_destroy = hcl.read_values(path.read_text())
        assert ("server_image" not in after_destroy) == reset_succeeded
        await pilot.press("escape", "s")
        await pilot.pause()
        expected = {
            "server_image": "old-server:v1",
            "web_image": "old-web:v1",
            "allow_destroy": "true",
        }
        if reset_succeeded:
            expected = {
                field.variable.name: field.value
                for field in values.load_fields(app.env)
                if field.variable.name in expected
            }
        for name, value in expected.items():
            assert app.screen.query_one(f"#in-{name}").value == value
        await pilot.press("ctrl+s")
        await pilot.pause()
        saved = hcl.read_values(path.read_text())
        assert saved["allow_destroy"] == ("false" if reset_succeeded else "true")
        assert saved["alert_email"] == '"pending@example.com"'
        for name in ("server_image", "web_image"):
            assert saved[name] == hcl.render_value(expected[name], "string")


@pytest.mark.parametrize("user_email, saved", [
    ("ADMIN@example.com ", False),   # Cognito usernames: the same address twice
    ("admin+user@example.com", True),
])
@pytest.mark.asyncio
async def test_settings_refuses_the_admin_email_as_the_user_email(
    tmp_path, monkeypatch, user_email, saved
):
    from installer.core import files, hcl, values

    path = tmp_path / "terraform.tfvars"
    path.write_text(
        'admin_email = "admin@example.com"\n'
        'admin_password = "ExamplePass1!"\n'
        'user_email = "user@example.com"\n'
        'user_password = "ExamplePass1!"\n'
        'alb_ingress_cidrs = ["203.0.113.0/24"]\n'
        'allow_insecure_http = true\n'
    )
    monkeypatch.setattr(values, "_tfvars_path", lambda env: path)
    monkeypatch.setattr(files, "is_git_ignored", lambda path: True)

    app = _app({})
    app.dry_run = False
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.press("s")
        await pilot.pause()
        app.screen.query_one("#in-user_email").value = user_email
        await app.screen.action_save()
        await pilot.pause()
        status = str(app.screen.query_one("#save-status").render())
    stored = hcl.read_values(path.read_text())["user_email"].strip('"')
    if saved:
        assert stored == user_email
    else:
        assert "admin_email 과 다른 주소" in status
        assert stored == "user@example.com"


@pytest.mark.asyncio
async def test_bucket_suffix_changes_only_when_selected_and_saved(tmp_path, monkeypatch):
    from installer.core import files, hcl, values

    path = tmp_path / "terraform.tfvars"
    path.write_text(
        'bucket_suffix = "-existing"  # keep the deployed bucket names\n'
        'admin_email = "admin@example.com"\nadmin_password = "ExamplePass1!"\n'
        'user_email = "user@example.com"\nuser_password = "ExamplePass1!"\n'
        'alb_ingress_cidrs = ["203.0.113.0/24"]\nallow_insecure_http = true\n'
    )
    monkeypatch.setattr(values, "_tfvars_path", lambda env: path)
    monkeypatch.setattr(files, "is_git_ignored", lambda path: True)

    async def no_outputs(env, sh):
        return {}

    monkeypatch.setattr(values, "derived", no_outputs)
    app = _app({})
    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.press("s")
        await pilot.pause()
        field = app.screen.query_one("#in-bucket_suffix")
        assert field.value == "-existing"
        app.screen.query_one("#use-account-suffix").press()
        await pilot.pause()
        assert field.value == "-<account-id>"
        assert hcl.read_values(path.read_text())["bucket_suffix"] == '"-existing"'
        await app.screen.action_save()
        assert hcl.read_values(path.read_text())["bucket_suffix"] == '"-<account-id>"'
