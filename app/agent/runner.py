import dataclasses
import json
import logging
import time

import openai
from agents import Agent, OpenAIChatCompletionsModel, RunHooks, Runner

from app.agent.prompt import build_system_prompt, build_user_prompt
from app.config import get_settings
from app.db import extract_risk_level, get_recent_history, init_db, write_assessment
from app.github.models import PRContext
from app.skills import get_enabled_skills
from app.skills.acm_placement import PlacementCase, parse_placement
from app.skills.classifier import classify
from app.skills.schema_validator import validate_schemas

logger = logging.getLogger(__name__)


class _AgentLogger(RunHooks):
    """Logs the agent loop: turns, tool calls (name + args), and results."""

    def __init__(self):
        self._turn = 0

    async def on_agent_start(self, context, agent):
        self._turn += 1
        logger.info("[agent] turn %d", self._turn)

    async def on_tool_start(self, context, agent, tool):
        logger.info("[agent] → %s", tool.name)

    async def on_tool_end(self, context, agent, tool, result):
        snippet = str(result).replace("\n", " ")[:300]
        logger.info("[agent] ← %s: %s", tool.name, snippet)

    async def on_agent_end(self, context, agent, output):
        logger.info("[agent] done — %d turn(s), %d chars", self._turn, len(str(output or "")))


def _with_arg_logging(skills):
    """Return copies of skills with DEBUG-level arg logging on each invocation."""
    result = []
    for tool in skills:
        original_invoke = tool.on_invoke_tool

        async def logged_invoke(ctx, input_json, _name=tool.name, _orig=original_invoke):
            try:
                args = json.loads(input_json) if input_json else {}
                logger.debug("[tool:%s] args: %s", _name, json.dumps(args))
            except Exception:
                logger.debug("[tool:%s] args (raw): %s", _name, input_json[:300])
            return await _orig(ctx, input_json)

        result.append(dataclasses.replace(tool, on_invoke_tool=logged_invoke))
    return result


def _deterministic_fallback(
    blast_radius: str | None,
    schema_report: str,
    relationship_report: str,
) -> str:
    sections = ["## PR Analysis\n"]
    if not get_settings().llm_enabled:
        sections.append(
            "> [!NOTE]\n"
            "> **Deterministic analysis mode** — "
            "LLM execution is intentionally disabled.\n"
        )
    else:
        sections.append(
            "> [!WARNING]\n"
            "> **AI reasoning unavailable** — "
            "deterministic findings only. "
            "Re-analyze when LLM is restored.\n"
        )
    sections.append(f"**Blast radius:** {blast_radius or 'Not resolved — no Placement found or Tier 2 not enabled.'}\n")
    if schema_report:
        sections.append(f"### Schema Validation\n{schema_report}\n")
    if relationship_report:
        sections.append(f"### Relationship Checks\n{relationship_report}\n")
    if not schema_report and not relationship_report:
        sections.append("_No deterministic findings available._\n")
    return "\n".join(sections)



def _uses_structured_assessment(ctx: PRContext) -> bool:
    """Select the supported deterministic GitOps workflow."""

    from app.skills.resource_changes import extract_resource_changes

    if not ctx.manifests_loaded:
        return False

    try:
        changes = extract_resource_changes(ctx.manifest_changes)
    except Exception:
        return True

    if not changes:
        return False

    return any(
        change.identity.group == ""
        and change.identity.kind == "ConfigMap"
        for change in changes
    )


def _analyze_structured(ctx: PRContext, t_start: float) -> str:
    """Run and persist the supported deterministic assessment."""

    from app.skills.assessment_pipeline import assess_pr_resources

    from app.skills.assessment_report import (
        assessment_to_dict,
        render_assessment_markdown,
        _safe,
    )

    from app.skills.structured_schema import (
        assess_pr_schema,
        aggregate_risk,
    )

    assessment = assess_pr_resources(ctx)
    schema = assess_pr_schema(ctx, assessment)

    overall = aggregate_risk(
        assessment.risk_level,
        schema.risk_level,
    )

    complete = assessment.complete and schema.complete

    evidence = assessment_to_dict(assessment)

    evidence["schema_assessment"] = {
        "risk_level": schema.risk_level.value,
        "complete": schema.complete,
        "uncertainties": list(schema.uncertainties),
        "findings": [
            {
                "identity": dataclasses.asdict(item.identity),
                "cluster": item.cluster,
                "status": item.status.value,
                "error_count": item.error_count,
                "reason": item.reason,
            }
            for item in schema.findings
        ],
    }

    evidence["overall_risk"] = overall.value
    evidence["overall_complete"] = complete

    schema_lines = [
        "### Managed-cluster schema assessment",
        "",
        f"**Schema risk:** {schema.risk_level.value}",
        "",
    ]

    for item in schema.findings:
        schema_lines.append(
            f"- {_safe(item.identity.kind)} / "
            f"{_safe(item.identity.name)} on "
            f"{_safe(item.cluster)}: "
            f"{item.status.value} "
            f"(errors: {item.error_count})"
        )

    for uncertainty in schema.uncertainties:
        schema_lines.append("- " + _safe(uncertainty))

    schema_report = "\n".join(schema_lines)

    relationship_report = render_assessment_markdown(
        assessment
    )

    clusters = sorted({
        resource.cluster
        for resource in assessment.resources
        if resource.cluster
    })

    blast_radius = ", ".join(clusters) or None

    final_output = "\n".join([
        "## Change-First PR Assessment",
        "",
        "**Analysis mode:** Deterministic",
        f"**Overall supported risk:** {overall.value}",
        "**Assessment complete:** " + (
            "Yes" if complete else "No"
        ),
        "",
        relationship_report,
        schema_report,
        "",
        "No LLM execution was used.",
    ])

    write_assessment(
        repo=ctx.repo_full_name,
        pr_number=ctx.pr_number,
        author=ctx.author,
        base_branch=ctx.base_branch,
        head_branch=ctx.head_branch,
        risk_level=overall.value,
        turn_count=0,
        duration_ms=int(
            (time.monotonic() - t_start) * 1000
        ),
        blast_radius=blast_radius,
        schema_report=schema_report,
        relationship_report=relationship_report,
        llm_output=final_output,
        deterministic_json=json.dumps(
            evidence,
            sort_keys=True,
            ensure_ascii=True,
        ),
    )

    return final_output


async def analyze_pr(ctx: PRContext) -> str:
    init_db()
    settings = get_settings()
    t_start = time.monotonic()

    if (
        not settings.llm_enabled
        and settings.tier2_enabled
        and _uses_structured_assessment(ctx)
    ):
        return _analyze_structured(ctx, t_start)

    pr_types = classify(ctx.diff, [])

    # Deterministic blast radius — resolved before the agent runs
    blast_radius: str | None = None
    cluster_names: list[str] = []
    if settings.tier2_enabled:
        placement_result = parse_placement(ctx.diff)
        if placement_result.case != PlacementCase.ABSENT:
            from app.skills.acm_cluster import resolve_clusters, get_cluster_names
            blast_radius = resolve_clusters(placement_result)
            cluster_names = get_cluster_names(placement_result)

    # Schema validation — always runs
    schema_report = validate_schemas(
        ctx.diff,
        cluster_names=cluster_names,
    )

    # Relationship checks — always run when tier2 enabled and clusters resolved.
    # Essential safety checks run deterministically; agent cannot skip them.
    relationship_report: str = ""
    if settings.tier2_enabled and cluster_names:
        from app.skills.acm_relationships import check_relationships_pre_agent
        relationship_report = check_relationships_pre_agent(ctx.diff, cluster_names)

    agent_logger = _AgentLogger()
    if not settings.llm_enabled:
        logger.info("[agent] LLM_ENABLED=false — skipping LLM, returning deterministic findings only")
        final_output = _deterministic_fallback(
            blast_radius=blast_radius,
            schema_report=schema_report,
            relationship_report=relationship_report,
        )
    else:
        try:
            client = openai.AsyncOpenAI(
                base_url=settings.openai_base_url,
                api_key=settings.openai_api_key,
            )

            skills = _with_arg_logging(
                get_enabled_skills(settings.enabled_skills, tier2=settings.tier2_enabled)
            )

            agent = Agent(
                name="pr-analyzer",
                instructions=build_system_prompt(pr_types, tier2_enabled=settings.tier2_enabled),
                tools=skills,
                model=OpenAIChatCompletionsModel(
                    model=settings.model_name,
                    openai_client=client,
                ),
            )

            history = get_recent_history(ctx.repo_full_name)

            user_prompt = build_user_prompt(
                ctx, pr_types,
                blast_radius=blast_radius,
                schema_report=schema_report,
                relationship_report=relationship_report,
                history=history,
            )
            logger.debug("[agent] system prompt:\n%s", build_system_prompt(pr_types, tier2_enabled=settings.tier2_enabled))
            logger.debug("[agent] user prompt:\n%s", user_prompt)

            result = await Runner.run(
                agent,
                input=user_prompt,
                max_turns=settings.agent_max_turns,
                hooks=agent_logger,
            )
            final_output = result.final_output or "No analysis produced."
        except Exception as e:
            logger.warning("[agent] LLM unavailable — falling back to deterministic findings: %s", e)
            final_output = _deterministic_fallback(
                blast_radius=blast_radius,
                schema_report=schema_report,
                relationship_report=relationship_report,
            )

    write_assessment(
        repo=ctx.repo_full_name,
        pr_number=ctx.pr_number,
        author=ctx.author,
        base_branch=ctx.base_branch,
        head_branch=ctx.head_branch,
        risk_level=extract_risk_level(final_output),
        turn_count=agent_logger._turn,
        duration_ms=int((time.monotonic() - t_start) * 1000),
        blast_radius=blast_radius,
        schema_report=schema_report,
        relationship_report=relationship_report,
        llm_output=final_output,
    )

    return final_output
