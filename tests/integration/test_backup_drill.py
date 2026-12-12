"""Backup drill hardening (Gate D2 remediation): a missing required table
must hard-fail the drill -- never degrade to a comparable "MISSING" count
that passes when both sides lack the table. Also pins the per-file
SHA-256 manifest the runbook's cross-cluster procedure verifies against.
"""

import os
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "backup_restore_drill.sh"


def _exec_autocommit(database_url: URL, sql: str) -> None:
    engine = create_engine(database_url, isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.execute(text(sql))
    finally:
        engine.dispose()


def test_drill_script_has_no_missing_count_fallback() -> None:
    source = SCRIPT.read_text(encoding="utf-8")
    assert '|| echo "$t MISSING"' not in source
    assert "cannot count required table" in source
    assert "storage.sha256" in source
    assert "sha256sum -c" in source


def _compose_postgres_available() -> bool:
    """The drill script execs into the compose `postgres` service. CI's
     integration job uses a GitHub service container on the same host port
     instead, so there the functional drill cannot run (the static
     hard-fail assertions above still run). Locally and in staging compose
    Postgres it executes for real."""
    docker_bin = shutil.which("docker")
    if docker_bin is None:
        return False
    try:
        result = subprocess.run(  # noqa: S603 - fixed argv, trusted local docker CLI
            [docker_bin, "compose", "exec", "-T", "postgres", "pg_isready"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


@pytest.mark.skipif(
    not _compose_postgres_available(),
    reason="drill requires the compose postgres service (local/staging); "
    "CI uses a service-container Postgres on the same port",
)
def test_drill_fails_hard_when_required_table_missing(
    test_database_url: URL, tmp_path: Path
) -> None:
    suffix = uuid.uuid4().hex[:8]
    empty_db = f"ledgerops_drill_empty_{suffix}"
    drill_db = f"ledgerops_drill_target_{suffix}"
    _exec_autocommit(test_database_url, f"CREATE DATABASE {empty_db}")
    try:
        env = {
            **os.environ,
            "BACKUP_SOURCE_DB": empty_db,
            "BACKUP_DRILL_DB": drill_db,
        }
        result = subprocess.run(  # noqa: S603 - trusted in-repo drill script, fixed argv
            ["/bin/bash", str(SCRIPT), str(tmp_path / f"drill-missing-{suffix}")],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        output = result.stdout + result.stderr
        assert result.returncode != 0, output
        assert "FAIL" in output
        assert "tenants" in output  # first required table that is missing
    finally:
        _exec_autocommit(test_database_url, f"DROP DATABASE IF EXISTS {empty_db} WITH (FORCE)")
        _exec_autocommit(test_database_url, f"DROP DATABASE IF EXISTS {drill_db} WITH (FORCE)")


@pytest.mark.parametrize("artifact", ["db", "files"])
@pytest.mark.skipif(
    not _compose_postgres_available(),
    reason="drill requires the compose postgres service (local/staging); "
    "CI uses a service-container Postgres on the same port",
)
def test_drill_rejects_corrupted_artifact_before_restore(
    artifact: str, test_database_url: URL, tmp_path: Path
) -> None:
    """Bit-rot in either archive after checksum recording must fail the
    drill at checksum verification -- before counts, restore, or any use
    of the corrupted artifact."""
    suffix = uuid.uuid4().hex[:8]
    drill_db = f"ledgerops_drill_corrupt_{suffix}"
    env = {
        **os.environ,
        "BACKUP_SOURCE_DB": str(test_database_url.database),
        "BACKUP_DRILL_DB": drill_db,
        "BACKUP_DRILL_CORRUPT_ARTIFACT": artifact,
    }
    try:
        result = subprocess.run(  # noqa: S603 - trusted in-repo drill script, fixed argv
            ["/bin/bash", str(SCRIPT), str(tmp_path / f"corrupt-{artifact}-{suffix}")],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        output = result.stdout + result.stderr
        assert result.returncode != 0, output
        assert "checksum mismatch" in output
        assert "== restore:" not in output
        expected = (
            "db.dump checksum mismatch" if artifact == "db" else "files.tar.gz checksum mismatch"
        )
        assert expected in output
    finally:
        _exec_autocommit(test_database_url, f"DROP DATABASE IF EXISTS {drill_db} WITH (FORCE)")
