import json
import logging
import sqlite3
from contextlib import contextmanager
from pathlib import Path

logger = logging.getLogger(__name__)

_DB_PATH = Path("/data/pr-analyzer.db")


@contextmanager
def _conn():
    con = sqlite3.connect(_DB_PATH)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    finally:
        con.close()


def init_db() -> None:
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with _conn() as con:
        con.executescript("""
            CREATE TABLE IF NOT EXISTS prs (
                id           INTEGER PRIMARY KEY AUTOINCREMENT,
                repo         TEXT    NOT NULL,
                pr_number    INTEGER NOT NULL,
                author       TEXT,
                base_branch  TEXT,
                head_branch  TEXT,
                risk_level   TEXT,
                turn_count   INTEGER,
                duration_ms  INTEGER,
                timestamp    TEXT    NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS assessments (
                id                    INTEGER PRIMARY KEY AUTOINCREMENT,
                pr_id                 INTEGER REFERENCES prs(id),
                blast_radius          TEXT,
                schema_report         TEXT,
                relationship_report   TEXT,
                llm_output            TEXT,
                tool_calls_json       TEXT,
                deterministic_json   TEXT,
                assessment_complete  INTEGER,
                assessment_risk      TEXT
            );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_prs_repo_pr
                ON prs(repo, pr_number);
        """)
        con.execute("BEGIN IMMEDIATE")

        columns = {
            row["name"]
            for row in con.execute(
                "PRAGMA table_info(assessments)"
            )
        }

        migrations = {
            "deterministic_json": "TEXT",
            "assessment_complete": "INTEGER",
            "assessment_risk": "TEXT",
        }

        for name, column_type in migrations.items():
            if name not in columns:
                con.execute(
                    f"ALTER TABLE assessments "
                    f"ADD COLUMN {name} {column_type}"
                )

    logger.info("[db] initialised at %s", _DB_PATH)


def write_assessment(
    *,
    repo: str,
    pr_number: int,
    author: str,
    base_branch: str,
    head_branch: str,
    risk_level: str,
    turn_count: int,
    duration_ms: int,
    blast_radius: str | None,
    schema_report: str,
    relationship_report: str,
    llm_output: str,
    deterministic_json: str | None = None,
) -> None:

    assessment_complete = None
    assessment_risk = None

    if deterministic_json is not None:
        evidence = json.loads(deterministic_json)

        if not isinstance(evidence, dict):
            raise ValueError(
                "Invalid deterministic assessment"
            )

        if evidence.get("schema_version") != 1:
            raise ValueError(
                "Unsupported assessment schema"
            )

        if evidence.get("assessment_type") != (
            "deterministic_controller_conflict"
        ):
            raise ValueError(
                "Unsupported assessment type"
            )

        if (
            evidence.get("repo") != repo
            or evidence.get("pr_number") != pr_number
        ):
            raise ValueError(
                "Assessment PR identity mismatch"
            )

        assessment_risk = evidence.get("risk_level")

        if assessment_risk not in {
            "LOW", "MEDIUM", "HIGH", "UNVERIFIED"
        }:
            raise ValueError(
                "Invalid deterministic risk level"
            )

        complete = evidence.get("complete")

        if type(complete) is not bool:
            raise ValueError(
                "Invalid assessment completeness"
            )

        if assessment_risk == "LOW" and not complete:
            raise ValueError(
                "Incomplete assessment cannot be LOW"
            )

        if assessment_risk == "HIGH" and risk_level != "HIGH":
            raise ValueError(
                "Known HIGH risk cannot be downgraded"
            )

        assessment_complete = int(complete)

    with _conn() as con:
        cur = con.execute(
            """
            INSERT INTO prs
                (repo, pr_number, author, base_branch, head_branch,
                 risk_level, turn_count, duration_ms)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(repo, pr_number) DO UPDATE SET
                risk_level   = excluded.risk_level,
                turn_count   = excluded.turn_count,
                duration_ms  = excluded.duration_ms,
                timestamp    = datetime('now')
            RETURNING id
            """,
            (repo, pr_number, author, base_branch, head_branch,
             risk_level, turn_count, duration_ms),
        )
        pr_id = cur.fetchone()[0]

        con.execute(
            """
            INSERT INTO assessments
                (
                    pr_id,
                    blast_radius,
                    schema_report,
                    relationship_report,
                    llm_output,
                    deterministic_json,
                    assessment_complete,
                    assessment_risk
                )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pr_id,
                blast_radius,
                schema_report,
                relationship_report,
                llm_output,
                deterministic_json,
                assessment_complete,
                assessment_risk,
            ),
        )
    logger.info("[db] wrote assessment for %s#%s risk=%s", repo, pr_number, risk_level)


def get_recent_history(repo: str, limit: int = 5) -> str:
    """Return a brief summary of recent PR assessments for context enrichment."""
    try:
        with _conn() as con:
            rows = con.execute(
                """
                SELECT p.pr_number, p.risk_level, p.timestamp,
                       a.blast_radius, a.llm_output
                FROM prs p
                JOIN assessments a ON a.pr_id = p.id
                WHERE p.repo = ?
                ORDER BY p.timestamp DESC
                LIMIT ?
                """,
                (repo, limit),
            ).fetchall()
    except Exception as e:
        logger.warning("[db] get_recent_history failed: %s", e)
        return ""

    if not rows:
        return ""

    lines = ["## Recent PR History (this repo)\n"]
    for r in rows:
        output_snippet = (r["llm_output"] or "")[:300].replace("\n", " ")
        lines.append(
            f"- PR #{r['pr_number']} ({r['timestamp'][:10]}): "
            f"{r['risk_level']} | blast_radius={r['blast_radius'] or 'unknown'} | "
            f"{output_snippet}..."
        )
    return "\n".join(lines)


def extract_risk_level(llm_output: str) -> str:
    """Infer risk level from the LLM output text."""
    output_lower = llm_output.lower()
    if "high risk" in output_lower or "[!caution]" in output_lower:
        return "HIGH"
    if "medium risk" in output_lower or "[!warning]" in output_lower:
        return "MEDIUM"
    return "LOW"
