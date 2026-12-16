"""Safe serialization of structured deterministic assessments."""

import json
import html

from app.skills.assessment_pipeline import PRAssessment


def assessment_to_dict(
    assessment: PRAssessment,
) -> dict:

    resources = []

    for resource in assessment.resources:

        identity = resource.identity

        controllers = []

        for finding in resource.controller_findings:

            controllers.append({
                "controller_type": finding.controller_type,
                "name": finding.name,
                "namespace": finding.namespace,
                "cluster": finding.cluster,
                "classification": finding.classification.value,
                "reason": finding.reason,
                "conflicting_paths": [
                    list(path)
                    for path in finding.conflicting_paths
                ],
            })

        resources.append({
            "identity": {
                "group": identity.group,
                "kind": identity.kind,
                "name": identity.name,
                "namespace": identity.namespace,
            },
            "cluster": resource.cluster,
            "risk_level": resource.risk_level.value,
            "complete": resource.complete,
            "comparison_status": (
                resource.comparison_status.value
            ),
            "controllers": controllers,
            "reasons": list(resource.reasons),
            "uncertainties": list(resource.uncertainties),
            "conflicting_paths": [
                list(path)
                for path in resource.conflicting_paths
            ],
        })

    return {
        "schema_version": 1,
        "assessment_type": "deterministic_controller_conflict",
        "repo": assessment.repo,
        "pr_number": assessment.pr_number,
        "base_sha": assessment.base_sha,
        "head_sha": assessment.head_sha,
        "risk_level": assessment.risk_level.value,
        "complete": assessment.complete,
        "resources": resources,
        "uncertainties": list(assessment.uncertainties),
    }


def assessment_to_json(
    assessment: PRAssessment,
) -> str:

    return json.dumps(
        assessment_to_dict(assessment),
        indent=2,
        sort_keys=True,
        ensure_ascii=True,
    )


def _safe(value) -> str:
    """Escape dynamic text used in Markdown reports."""

    value = " ".join(str(value).split())

    value = html.escape(value, quote=False)

    for character in "\\`*_{}[]()#+!|~":
        value = value.replace(
            character,
            "\\" + character,
        )

    return value.replace("@", "&#64;")


def render_assessment_markdown(
    assessment: PRAssessment,
) -> str:

    data = assessment_to_dict(assessment)

    lines = [
        "## Change-First Deterministic Assessment",
        "",
        f"**Controller-conflict risk:** {data['risk_level']}",
        (
            "**Inspection complete:** "
            + ("Yes" if data["complete"] else "No")
        ),
        "",
        f"**Resources assessed:** {len(data['resources'])}",
        "",
        "### Assessment scope",
        "",
        "Static ConfigMap changes and supported controller "
        "relationships on resolved OCM managed clusters.",
        "",
        "This assessment does not establish overall "
        "deployment safety or operational impact.",
        "",
        "### Git revision evidence",
        "",
        f"- Base: `{_safe(data['base_sha'])}`",
        f"- Head: `{_safe(data['head_sha'])}`",
        "",
    ]

    for resource in data["resources"]:

        identity = resource["identity"]

        lines.extend([
            "### Resource assessment",
            "",
            f"- Kind: {_safe(identity['kind'])}",
            f"- Name: {_safe(identity['name'])}",
            f"- Namespace: {_safe(identity['namespace'])}",
            f"- Cluster: {_safe(resource['cluster'])}",
            f"- Risk: {resource['risk_level']}",
            (
                "- State comparison: "
                + resource["comparison_status"]
            ),
            (
                "- Inspection complete: "
                + ("Yes" if resource["complete"] else "No")
            ),
            "",
            "#### Controller findings",
            "",
        ])

        if not resource["controllers"]:
            lines.append(
                "No controller findings available."
            )

        for controller in resource["controllers"]:

            lines.append(
                "- "
                + _safe(controller["controller_type"])
                + " / "
                + _safe(controller["name"])
                + ": "
                + controller["classification"]
            )

        lines.extend([
            "",
            "#### Reasons",
            "",
        ])

        for reason in resource["reasons"]:
            lines.append("- " + _safe(reason))

        lines.extend([
            "",
            "#### Conflicting fields",
            "",
        ])

        if not resource["conflicting_paths"]:
            lines.append(
                "No explicit conflicting fields identified."
            )

        for path in resource["conflicting_paths"]:
            lines.append(
                "- " + _safe(" / ".join(path))
            )

        if resource["uncertainties"]:

            lines.extend([
                "",
                "#### Inspection uncertainties",
                "",
            ])

            for uncertainty in resource["uncertainties"]:
                lines.append(
                    "- " + _safe(uncertainty)
                )

        lines.append("")

    if data["uncertainties"]:

        lines.extend([
            "### PR-level uncertainties",
            "",
        ])

        for uncertainty in data["uncertainties"]:
            lines.append(
                "- " + _safe(uncertainty)
            )

    return "\n".join(lines).strip() + "\n"
