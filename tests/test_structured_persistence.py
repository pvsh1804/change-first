import json
import sqlite3

import pytest

from app import db


@pytest.fixture
def database(tmp_path, monkeypatch):
    path = tmp_path / "assessment.db"

    monkeypatch.setattr(
        db, "_DB_PATH", path
    )

    return path


def evidence(risk="LOW", complete=True):
    return json.dumps({
        "schema_version": 1,
        "assessment_type": (
            "deterministic_controller_conflict"
        ),
        "repo": "example/gitops",
        "pr_number": 2,
        "base_sha": "a" * 40,
        "head_sha": "b" * 40,
        "risk_level": risk,
        "complete": complete,
        "resources": [],
        "uncertainties": [],
    })


def write(
    risk="LOW",
    deterministic_json=None,
):
    db.write_assessment(
        repo="example/gitops",
        pr_number=2,
        author="test",
        base_branch="main",
        head_branch="feature",
        risk_level=risk,
        turn_count=0,
        duration_ms=100,
        blast_radius="ocm-managed",
        schema_report="Schema report",
        relationship_report="Relationship report",
        llm_output="Deterministic report",
        deterministic_json=deterministic_json,
    )


def rows(path, query):
    with sqlite3.connect(path) as con:
        con.row_factory = sqlite3.Row
        return con.execute(query).fetchall()


def test_new_database(database):
    db.init_db()

    columns = {
        row["name"]
        for row in rows(
            database,
            "PRAGMA table_info(assessments)",
        )
    }

    assert {
        "deterministic_json",
        "assessment_complete",
        "assessment_risk",
    }.issubset(columns)


def test_repeated_initialization(database):
    db.init_db()
    db.init_db()
    db.init_db()

    write()

    assert len(rows(
        database,
        "SELECT * FROM assessments",
    )) == 1


def test_legacy_database_migration(database):
    with sqlite3.connect(database) as con:
        con.executescript("""
            CREATE TABLE assessments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                pr_id INTEGER,
                blast_radius TEXT,
                schema_report TEXT,
                relationship_report TEXT,
                llm_output TEXT,
                tool_calls_json TEXT
            );

            INSERT INTO assessments (llm_output)
            VALUES ('Historical assessment');
        """)

    db.init_db()

    record = rows(
        database,
        "SELECT * FROM assessments",
    )[0]

    assert record["llm_output"] == (
        "Historical assessment"
    )

    assert record["deterministic_json"] is None
    assert record["assessment_risk"] is None


def test_legacy_caller(database):
    db.init_db()

    write()

    record = rows(
        database,
        "SELECT * FROM assessments",
    )[0]

    assert record["deterministic_json"] is None
    assert record["assessment_complete"] is None


def test_structured_persistence(database):
    db.init_db()

    payload = evidence()

    write(deterministic_json=payload)

    record = rows(
        database,
        "SELECT * FROM assessments",
    )[0]

    assert record["deterministic_json"] == payload
    assert record["assessment_complete"] == 1
    assert record["assessment_risk"] == "LOW"


def test_unverified_persistence(database):
    db.init_db()

    write(
        risk="UNVERIFIED",
        deterministic_json=evidence(
            "UNVERIFIED", False
        ),
    )

    record = rows(
        database,
        "SELECT * FROM assessments",
    )[0]

    assert record["assessment_risk"] == "UNVERIFIED"
    assert record["assessment_complete"] == 0


def test_high_incomplete_persistence(database):
    db.init_db()

    write(
        risk="HIGH",
        deterministic_json=evidence(
            "HIGH", False
        ),
    )

    record = rows(
        database,
        "SELECT * FROM assessments",
    )[0]

    assert record["assessment_risk"] == "HIGH"
    assert record["assessment_complete"] == 0


def test_separate_overall_risk(database):
    db.init_db()

    write(
        risk="HIGH",
        deterministic_json=evidence("LOW"),
    )

    pr = rows(
        database,
        "SELECT * FROM prs",
    )[0]

    assessment = rows(
        database,
        "SELECT * FROM assessments",
    )[0]

    assert pr["risk_level"] == "HIGH"
    assert assessment["assessment_risk"] == "LOW"


def test_historical_risk_preserved(database):
    db.init_db()

    write(
        risk="LOW",
        deterministic_json=evidence("LOW"),
    )

    write(
        risk="HIGH",
        deterministic_json=evidence("HIGH"),
    )

    prs = rows(
        database,
        "SELECT * FROM prs",
    )

    assessments = rows(
        database,
        "SELECT * FROM assessments ORDER BY id",
    )

    assert len(prs) == 1
    assert prs[0]["risk_level"] == "HIGH"

    assert len(assessments) == 2
    assert assessments[0]["assessment_risk"] == "LOW"
    assert assessments[1]["assessment_risk"] == "HIGH"


@pytest.mark.parametrize(
    "payload",
    [
        "invalid-json",
        "[]",
        "{}",
        evidence("INVALID"),
        evidence("LOW", False),
    ],
)
def test_invalid_evidence(database, payload):
    db.init_db()

    with pytest.raises(ValueError):
        write(deterministic_json=payload)

    assert not rows(
        database,
        "SELECT * FROM prs",
    )


def test_wrong_pr_identity(database):
    db.init_db()

    payload = json.loads(evidence())
    payload["pr_number"] = 999

    with pytest.raises(ValueError):
        write(
            deterministic_json=json.dumps(payload)
        )


def test_high_cannot_be_downgraded(database):
    db.init_db()

    with pytest.raises(ValueError):
        write(
            risk="LOW",
            deterministic_json=evidence("HIGH"),
        )

    assert not rows(
        database,
        "SELECT * FROM assessments",
    )
