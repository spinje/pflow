"""``pflow resume`` — resume a failed, interrupted, or PAUSED run (Tasks 164 + 171).

The CLI half of resume is now a thin click shell: the click-free refusal gates
(target disambiguation → ``load_resume_source`` ladder → workflow-changed hash →
between-nodes entry resolution → side-effect verdict) live in
``execution/resume_preflight.py`` — shared with the UI server's ``POST
/api/resume`` (Task 176). This module keeps what only a terminal can do (the
interactive side-effect confirm) plus flag parsing, merges the original inputs
with any ``key=value`` overrides, and dispatches through ``run.py``'s
``execute_json_workflow`` so a resumed run reuses the exact same execution +
output + trace-finalization pipeline as a normal run. The engine seeds upstream from the source
trace and re-enters the walk at K — see ``runtime/engine/engine.py:_prepare_resume``.

Task 171 made ``resume`` a GROUP (``ResumeGroup``): the hidden ``run``
subcommand is the default form (``pflow resume <target> …`` routes to it
unchanged) and ``list`` shows pending paused runs. A paused source requires the
gate's answer — ``--approve yes|no`` for approvals (delivered as the resume run's
resolver's single-use ``approval_answer``) or
``--choose`` for escalations (folded into the restored marker by the loader;
the escalating step is never re-executed).
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import click

if TYPE_CHECKING:
    from pflow.core.exceptions import ResumeSideEffectConfirmationError
    from pflow.core.param_coercion import InputSource
    from pflow.execution.result import ResolvedWorkflow
    from pflow.execution.resume_preflight import ResumePreflight
    from pflow.runtime.resume_source import PausedRun, ResumeSource

logger = logging.getLogger(__name__)


def _split_target_and_params(args: tuple[str, ...]) -> tuple[str, dict[str, str]]:
    """Split the raw arg tuple into (TARGET, params). TARGET is required (§E)."""
    from pflow.cli.param_parsing import parse_workflow_params

    positional = [arg for arg in args if "=" not in arg]
    stray = [arg for arg in positional if arg.startswith("-")]
    if stray:
        raise click.UsageError(f"Unknown option '{stray[0]}'. Workflow inputs are passed as key=value, not --flags.")
    if not positional:
        raise click.UsageError(
            "Missing TARGET. Pass a workflow (name or path) — resumes its newest failed run — "
            "or an execution id — resumes that exact attempt."
        )
    if len(positional) > 1:
        raise click.UsageError(
            f"Unexpected extra argument '{positional[1]}'. Pass exactly one TARGET, then key=value inputs."
        )
    return positional[0], parse_workflow_params(args)


def _prompt_or_raise_side_effect(
    ctx: click.Context,
    refusal: ResumeSideEffectConfirmationError,
    print_flag: bool,
) -> None:
    """The interactive tail of the side-effecting-K policy (Decision 4 / §E step 5).

    The VERDICT (which entries need confirmation) is ``preflight_resume``'s — shared with the UI
    server. This is the one part only a TTY can do: with a real terminal, confirm ``[y/N]``
    (default No); non-interactive (agent/MCP/pipe), raise the pre-built refusal loudly.
    """
    from pflow.core.output_controller import OutputController
    from pflow.execution.gate_prompt import can_prompt

    controller = OutputController(print_flag=print_flag)
    if can_prompt(controller):
        controller.prepare_for_prompt()
        try:
            confirmed = click.confirm(
                f"Resuming re-runs the {refusal.node_type} step '{refusal.node_id}', "
                "and its side effects may fire again. Continue?",
                default=False,
                err=True,
            )
        except click.Abort:  # end of input (Ctrl-D) is a "no", not an error
            click.echo("", err=True)
            confirmed = False
        if not confirmed:
            click.echo("Resume cancelled.", err=True)
            ctx.exit(1)
        return
    raise refusal


def _build_gate_answer(approve: str | None, choose: str | None) -> dict[str, Any] | None:
    """The Phase-2 loader answer contract: ``{"approve": bool}`` | ``{"chosen": raw, "notes": None}``.

    The loader validates kind-match against the paused gate and maps numeric
    ``--choose`` values to option labels — the CLI passes the raw string.
    """
    if approve is not None and choose is not None:
        raise click.UsageError(
            "--approve and --choose are mutually exclusive: an approval gate takes "
            "--approve yes|no, an escalation takes --choose."
        )
    if approve is not None:
        return {"approve": approve == "yes"}
    if choose is not None:
        return {"chosen": choose, "notes": None}
    return None


def _approval_answer(
    approve: str | None, auto_approve: tuple[str, ...], source: ResumeSource
) -> tuple[str, bool] | None:
    """Turn a validated ``--approve`` answer into the resolver's single-use ``(node_id, approved)``.

    The source is paused-approval iff ``approve`` survived the loader. The gate
    re-fires in the resume run and the answer resolves THAT one occurrence
    (``build_gate_resolver``): "yes" writes an honest approved resolution line;
    "no" → ``GateDenied`` → the EXISTING denied machinery (denied attempt trace,
    exit 3) — which also CONSUMES the token. A looping step's next iteration is a
    new action the answer does not cover: it pauses again with its own token
    (Task 179), unless ``--auto-approve`` pre-approves every iteration.
    """
    if approve is None or source.paused_node_id is None:
        return None
    if approve == "no" and source.paused_node_id in auto_approve:
        raise click.UsageError(f"--approve no contradicts --auto-approve={source.paused_node_id} — drop one.")
    return source.paused_node_id, approve == "yes"


def _workflow_display_name(resolved: ResolvedWorkflow) -> str | None:
    """Derive a display/library name from the resolved workflow, mirroring run.py."""
    from pathlib import Path

    if not resolved.file_path:
        return None
    stem = Path(resolved.file_path).stem
    return stem[:-6] if stem.endswith(".pflow") else stem


def _dispatch_resume(
    ctx: click.Context,
    preflight: ResumePreflight,
    params: dict[str, Any],
    *,
    output_format: str,
    print_flag: bool,
    no_trace: bool,
    cache: bool,
    auto_approve: tuple[str, ...],
    approval_answer: tuple[str, bool] | None,
    dry_run: bool,
    input_sources: dict[str, InputSource],
) -> None:
    """Set up ctx.obj like a normal run and dispatch through the shared pipeline (§E step 7)."""
    from pflow.cli.commands.run import execute_json_workflow
    from pflow.cli.workflow_output import _create_workflow_metadata
    from pflow.core.output_controller import OutputController

    if ctx.obj is None:
        ctx.obj = {}

    resolved = preflight.resolved
    name = _workflow_display_name(resolved)
    is_library = resolved.source == "library"

    ctx.obj["output_key"] = None
    ctx.obj["output_format"] = output_format
    ctx.obj["print_flag"] = print_flag
    ctx.obj["trace"] = not no_trace
    ctx.obj["validate_only"] = False
    ctx.obj["dry_run"] = dry_run
    ctx.obj["report"] = None
    ctx.obj["cache"] = cache
    ctx.obj["only_node"] = None
    ctx.obj["auto_approve"] = auto_approve
    # `--approve yes|no`, resolved by the paused gate's re-fire (see _approval_answer).
    ctx.obj["approval_answer"] = approval_answer
    ctx.obj["output_controller"] = OutputController(print_flag=print_flag)
    ctx.obj["workflow_source"] = resolved.source
    ctx.obj["workflow_name"] = name
    ctx.obj["source_file_path"] = resolved.file_path
    ctx.obj["workflow_metadata"] = _create_workflow_metadata(name, "reused" if is_library else "unsaved")
    ctx.obj["resume_source"] = preflight.source
    if dry_run and preflight.side_effect_refusal is not None:
        from pflow.core.diagnostic import Diagnostic, Severity

        refusal = preflight.side_effect_refusal
        ctx.obj["resume_warning"] = Diagnostic(
            severity=Severity.WARNING,
            node_id=refusal.node_id,
            source="resume",
            message=(
                f"Re-running this {refusal.node_type} step requires confirmation because its side effects may repeat. "
                "Without a terminal, use --force only after confirming it is safe to repeat."
            ),
        )

    execute_json_workflow(ctx, resolved, None, None, params, output_format, input_sources)


class ResumeGroup(click.Group):
    """Group that routes anything but a known subcommand to the hidden ``run`` default.

    ``pflow resume <target> …`` (the overwhelmingly common form) must keep working
    unchanged, so an unknown first arg — a workflow name, path, or execution id —
    forwards the WHOLE arg vector to ``run``. Same pattern as the root ``PflowCLI``.
    """

    # LOAD-BEARING: lets option tokens that precede the TARGET (`resume --approve
    # yes <id>`) survive the group's own parser and reach the run subcommand.
    # Consequence (same GH#454 tradeoff as the root group): an unknown flag is
    # forwarded rather than erroring here — `_split_target_and_params` rejects it
    # one layer down. `allow_interspersed_args` lives on the SUBCOMMAND, not here
    # (verified: a group-level setting is inert for this routing shape).
    ignore_unknown_options = True

    def resolve_command(
        self, ctx: click.Context, args: list[str]
    ) -> tuple[str | None, click.Command | None, list[str]]:
        if args and args[0] in self.commands:
            return super().resolve_command(ctx, args)
        return "run", self.get_command(ctx, "run"), args


@click.group(cls=ResumeGroup, name="resume")
def resume() -> None:
    """Resume a paused or failed run.

    \b
    Forms:
      pflow resume <TARGET> [KEY=VALUE]... [FLAGS]   resume a run (default form)
      pflow resume list                              pending paused runs

    TARGET is a workflow (name or path) — resumes its newest resumable run — or
    an execution id — resumes that exact attempt. KEY=VALUE overrides the
    original run's inputs.

    \b
    Flags on the default form:
      --approve yes|no        answer a paused approval gate ("no" denies cleanly, exit 3)
      --choose "ANSWER"       answer a paused escalation (option number or free text)
      --force                 consent to re-running: bypass the side-effect confirm +
                              edited-workflow check
      --dry-run               preview the resumed tail without executing
      --auto-approve NODE_ID  pre-approve ONE downstream approval gate (repeatable)
      --output-format text|json / -p / --no-trace / --cache/--no-cache

    \b
    Answering a paused gate:
      pflow my-workflow                # exits 4: Paused at 'deploy'. Resume token: <id>
      pflow resume <id> --approve yes  # runs the gated step and continues

    A workflow literally named "run" or "list" collides with the subcommands —
    resume it by path or execution id instead.
    """


@resume.command(
    name="run",
    hidden=True,
    context_settings={"ignore_unknown_options": True, "allow_interspersed_args": True},
)
@click.pass_context
@click.option(
    "--force",
    is_flag=True,
    help="Consent to re-running steps: bypass the side-effect confirmation and the edited-workflow check.",
)
@click.option(
    "--output-format",
    type=click.Choice(["text", "json"], case_sensitive=False),
    default="text",
    help="Output format: text (default) or json.",
)
@click.option(
    "-p",
    "--print",
    "print_flag",
    is_flag=True,
    help="Minimal output: suppress header, summary, and warnings on stderr.",
)
@click.option(
    "--dry-run",
    "dry_run",
    is_flag=True,
    help="Preview the resumed tail (cost + cache plan from the failed step onward) without executing.",
)
@click.option("--no-trace", is_flag=True, help="Disable trace saving for the resumed attempt.")
@click.option(
    "--cache/--no-cache",
    default=True,
    help="Enable/disable pflow's local memoization layer for the resumed tail (default: enabled).",
)
@click.option(
    "--auto-approve",
    "auto_approve",
    multiple=True,
    metavar="NODE_ID",
    help=(
        "Pre-approve ONE approval gate by step name (repeatable) — every iteration of a looping step. "
        "Resume does not inherit prior approvals."
    ),
)
@click.option(
    "--approve",
    type=click.Choice(["yes", "no"], case_sensitive=False),
    default=None,
    help='Answer a paused APPROVAL gate once: "yes" runs the gated step, "no" denies it cleanly (exit 3).',
)
@click.option(
    "--choose",
    "choose",
    default=None,
    metavar="ANSWER",
    help="Answer a paused ESCALATION: an option number (as shown at pause time) or free text.",
)
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
def resume_run(
    ctx: click.Context,
    force: bool,
    output_format: str,
    print_flag: bool,
    dry_run: bool,
    no_trace: bool,
    cache: bool,
    auto_approve: tuple[str, ...],
    approve: str | None,
    choose: str | None,
    args: tuple[str, ...],
) -> None:
    """Resume a paused or failed run from where it stopped (the group's default form).

    Hidden — ``pflow resume <target>`` routes here; the user-facing help lives on
    the group. The entry's upstream outputs are restored from the saved run (not
    re-executed) and execution continues from the entry onward. A PAUSED source
    additionally requires the gate's answer (--approve / --choose).
    """
    from pflow.cli.error_output import output_error

    try:
        from pflow.core.llm_config import inject_settings_env_vars

        inject_settings_env_vars()

        from pflow.execution.resume_preflight import preflight_resume

        gate_answer = _build_gate_answer(approve, choose)
        target, cli_params = _split_target_and_params(args)
        # Every click-free refusal gate (load ladder → identity gate → between-nodes entry →
        # side-effect verdict) lives in preflight_resume — shared with the UI server's
        # POST /api/resume (Task 176), which must refuse exactly as this command does.
        pf = preflight_resume(target, gate_answer=gate_answer, force=force)
        approval_answer = _approval_answer(approve, auto_approve, pf.source)

        # A preview reports the same verdict without prompting or running the step.
        if not dry_run and pf.side_effect_refusal is not None:
            _prompt_or_raise_side_effect(ctx, pf.side_effect_refusal, print_flag)

        # CLI overrides win over the original run's recorded inputs (Decision 9). A replayed value
        # is labelled `recorded` so the input boundary names the run in a type error's fix line.
        recorded = pf.source.inputs or {}
        params = {**recorded, **cli_params}
        input_sources: dict[str, InputSource] = {name: "recorded" for name in recorded if name not in cli_params}
        _dispatch_resume(
            ctx,
            pf,
            params,
            output_format=output_format,
            print_flag=print_flag,
            no_trace=no_trace,
            # A memo hit returns the step's saved result before its approval gate fires, so a denial
            # would be skipped and the walk would continue past the step — a denial reads no cache.
            cache=cache and not (approval_answer is not None and not approval_answer[1]),
            auto_approve=auto_approve,
            approval_answer=approval_answer,
            dry_run=dry_run,
            input_sources=input_sources,
        )
    except click.exceptions.Exit:
        raise
    except click.exceptions.UsageError:
        raise
    except Exception as exc:
        # Raised before the resumed run existed (a preflight refusal, a bad answer, a --dry-run
        # plan error): a wrong call. The resumed run's own ending exits inside execute_json_workflow.
        from pflow.execution.formatters.run_outcome import EXIT_REJECTED

        of = ctx.obj.get("output_format", output_format) if ctx.obj else output_format
        vb = ctx.obj.get("verbose", False) if ctx.obj else False
        output_error(exception=exc, output_format=of, verbose=vb)
        ctx.exit(EXIT_REJECTED)


def _format_age(seconds: float) -> str:
    """Compact age buckets for the list's AGE column: ``42s`` / ``5m`` / ``3h`` / ``2d``.

    Local to this renderer — no shared relative-time helper exists (verified;
    ``core/duration_format.format_duration`` speaks milliseconds-of-duration,
    not age). Promote if a second consumer appears.
    """
    seconds = max(0.0, seconds)
    if seconds < 60:
        return f"{int(seconds)}s"
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 86400)}d"


def _age_of(paused_at: str | None) -> str:
    """Render a trailer ``end_time`` ISO stamp as an age, ``?`` when absent/unparseable."""
    from datetime import datetime

    if not paused_at:
        return "?"
    try:
        then = datetime.fromisoformat(paused_at)
    except ValueError:
        return "?"
    return _format_age((datetime.now() - then).total_seconds())


def _gate_kind_label(kind: str | None) -> str:
    """Human word for a gate kind constant; an unknown kind renders verbatim, never hides."""
    from pflow.core.gate import GATE_KIND_APPROVAL, GATE_KIND_ESCALATION

    if kind == GATE_KIND_APPROVAL:
        return "approval"
    if kind == GATE_KIND_ESCALATION:
        return "escalation"
    return kind or "?"


def _gate_cell(run: PausedRun) -> str:
    """The GATE column: the kind, then a loop step's position (``approval · iteration 2 of up to 3``)."""
    from pflow.core.gate import loop_position

    position = loop_position(run.iteration, run.max_iterations)
    label = _gate_kind_label(run.gate_kind)
    return f"{label} · {position}" if position else label


@resume.command(name="list")
@click.option(
    "--output-format",
    type=click.Choice(["text", "json"], case_sensitive=False),
    default="text",
    help="Output format: text (default) or json.",
)
def resume_list(output_format: str) -> None:
    """Show pending paused runs — gates awaiting a human answer.

    Each row is a live obligation: a run that stopped at an approval or
    escalation gate and has not been answered (or superseded by a newer
    attempt). Answer with the footer's kind-correct command.
    """
    import json

    from pflow.execution.gate_prompt import format_resume_answer_command
    from pflow.runtime.resume_source import list_paused_runs

    listing = list_paused_runs()
    runs = listing.runs
    unlisted = _unlisted_lines(listing.hidden_missing_file, listing.unreadable, listing.legacy_count if not runs else 0)

    if output_format.lower() == "json":
        document = [
            {
                "execution_id": run.execution_id,
                "workflow_name": run.workflow_name,
                "workflow_path": run.workflow_path,
                "paused_node_id": run.paused_node_id,
                "gate_kind": run.gate_kind,
                "iteration": run.iteration,
                "max_iterations": run.max_iterations,
                "paused_at": run.paused_at,
                "path": str(run.path),
                "resume_command": format_resume_answer_command(run.execution_id, {"kind": run.gate_kind}),
            }
            for run in runs
        ]
        click.echo(json.dumps(document, indent=2))
        for line in unlisted:
            click.echo(line, err=True)  # stdout stays the bare JSON array
        return

    if not runs:
        # "No paused runs." only when the answer is complete: an unreadable marked trace may be pending.
        click.echo("No readable paused runs; the list is incomplete." if listing.unreadable else "No paused runs.")
        for line in unlisted:
            click.echo(line)
        return

    headers = ("TOKEN", "WORKFLOW", "PAUSED AT", "GATE", "AGE")
    rows = [
        (
            run.execution_id,
            _workflow_cell(run),
            run.paused_node_id,
            _gate_cell(run),
            _age_of(run.paused_at),
        )
        for run in runs
    ]
    widths = [max(len(headers[i]), *(len(row[i]) for row in rows)) for i in range(len(headers))]
    click.echo("  ".join(header.ljust(widths[i]) for i, header in enumerate(headers)).rstrip())
    for row in rows:
        click.echo("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
    click.echo("")
    # A single footer template would be WRONG for a mixed list (approvals take
    # --approve, escalations take --choose) — one line per kind present, verb
    # pairing from the ONE home (format_resume_answer_command).
    for kind in dict.fromkeys(run.gate_kind for run in runs):
        click.echo(f"To answer: {format_resume_answer_command('<TOKEN>', {'kind': kind})}")
    for line in unlisted:
        click.echo(line)


def _workflow_cell(run: PausedRun) -> str:
    """The WORKFLOW column; flags a row whose workflow file's existence could not be determined (a
    permission fault) — listed, because it may still be answerable, but a resume may refuse."""
    from pflow.core.path_state import path_state

    name = run.workflow_name or "?"
    if run.workflow_path is not None and path_state(run.workflow_path) == "unknown":
        return f"{name} (workflow file unreadable)"
    return name


def _unlisted_lines(hidden: list[PausedRun], unreadable: list[str], legacy_count: int) -> list[str]:
    """What ``resume list`` could not show, said out loud: a hidden or unreadable pending pause is never
    silent, and each names enough (token and workflow path, or the file and the read error) to act on."""
    from pflow.core.trace_dir import legacy_note

    lines: list[str] = []
    if hidden:
        one = len(hidden) == 1
        subject = "1 paused run is" if one else f"{len(hidden)} paused runs are"
        named = _first_three([f"{run.execution_id} ({run.workflow_path})" for run in hidden])
        lines.append(
            f"{subject} not listed because {'its' if one else 'their'} workflow file no longer exists: {named}. "
            f"Restore the workflow file at {'that path' if one else 'its path'} to answer "
            f"{'it' if one else 'one'}."
        )
    if unreadable:
        subject = "1 paused run" if len(unreadable) == 1 else f"{len(unreadable)} paused runs"
        lines.append(
            f"{subject} could not be read and may still be pending: {_first_three(unreadable)}. "
            "Retry; if it keeps failing, check the trace file's permissions."
        )
    note = legacy_note(legacy_count)
    if note is not None:
        lines.append(f"{note} (read one with `pflow report <path>`).")
    return lines


def _first_three(items: list[str]) -> str:
    more = f"; and {len(items) - 3} more" if len(items) > 3 else ""
    return "; ".join(items[:3]) + more
