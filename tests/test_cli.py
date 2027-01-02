import json

import pytest
from typer.testing import CliRunner

from bigtesty import __version__
from bigtesty.cli.main import app


@pytest.mark.parametrize(
    "args",
    [
        # --- Case 1: the --version option ---
        ["--version"],
        # --- Case 2: the version command ---
        ["version"],
    ],
)
def test_given_version_args_when_run_cli_then_prints_the_version(args):
    # WHEN
    result = CliRunner().invoke(app, args)

    # THEN
    assert (result.exit_code, result.output) == (0, f"{__version__}\n")


def test_given_config_without_test_files_when_validate_then_valid(tmp_path, monkeypatch):
    # GIVEN
    (tmp_path / "bigtesty.yaml").write_text("location: EU\ndatasets:\n  - id: monitoring\n")
    monkeypatch.chdir(tmp_path)

    # WHEN
    result = CliRunner().invoke(app, ["validate"])

    # THEN
    assert (result.exit_code, result.output) == (0, "Valid: 1 dataset(s), 0 scenario(s)\n")


def test_given_config_without_test_files_when_test_then_invalid_config_error(tmp_path, monkeypatch):
    # GIVEN
    (tmp_path / "bigtesty.yaml").write_text("location: EU\ndatasets:\n  - id: monitoring\n")
    monkeypatch.chdir(tmp_path)

    # WHEN
    result = CliRunner().invoke(app, ["test", "--project", "p"])

    # THEN
    assert (result.exit_code, "doesn't exist" in result.output) == (2, True)


@pytest.fixture
def fake_bigquery(monkeypatch):
    from conftest import FakeBigQueryClient

    client = FakeBigQueryClient()
    monkeypatch.setattr("bigtesty.cli.main.bigquery.Client", lambda project: client)
    return client


def test_given_config_when_infra_create_json_then_infra_created_and_ids_on_stdout(tmp_path, monkeypatch, fake_bigquery):
    # GIVEN
    from helpers import write_project

    write_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    # WHEN
    result = CliRunner().invoke(app, ["infra", "create", "--output", "json"])

    # THEN
    output = json.loads(result.stdout)
    run_id = output["run_id"]
    assert (result.exit_code, output, fake_bigquery.deleted_datasets) == (
        0,
        {
            "run_id": run_id,
            "project": "test-project",
            "datasets": {"monitoring": f"test-project.monitoring_{run_id}_0"},
            "tables": {"monitoring.job_failure": f"test-project.monitoring_{run_id}_0.job_failure"},
            "table_expiration_hours": 6,
        },
        [],
    )


def test_given_created_infra_when_infra_destroy_then_its_datasets_deleted(tmp_path, monkeypatch, fake_bigquery):
    # GIVEN
    from helpers import write_project

    write_project(tmp_path)
    monkeypatch.chdir(tmp_path)
    run_id = json.loads(CliRunner().invoke(app, ["infra", "create", "-o", "json"]).stdout)["run_id"]

    # WHEN
    result = CliRunner().invoke(app, ["infra", "destroy", "--run-id", run_id, "-o", "json"])

    # THEN
    assert (result.exit_code, json.loads(result.stdout), fake_bigquery.deleted_datasets) == (
        0,
        {"run_id": run_id, "deleted_datasets": 1},
        [f"test-project.monitoring_{run_id}_0"],
    )


def test_given_report_json_option_when_test_then_json_report_written(tmp_path, monkeypatch, fake_bigquery):
    # GIVEN
    from helpers import write_project

    write_project(tmp_path)
    monkeypatch.chdir(tmp_path)

    # WHEN
    result = CliRunner().invoke(app, ["test", "--report-json", "reports/bigtesty.json"])

    # THEN
    report = json.loads((tmp_path / "reports/bigtesty.json").read_text())
    assert (result.exit_code, report["summary"]["scenarios"], [s["name"] for s in report["scenarios"]]) == (
        1,
        2,
        ["nominal", "other"],
    )


def _expired_datasets_client(fake_client, tmp_path, undeletable: set[str]):
    from datetime import UTC, datetime, timedelta

    from helpers import write_project

    from bigtesty.infra.ephemeral_infra import create_ephemeral_infra
    from bigtesty.spec.loader import build_run_plan, load_model, load_spec_files
    from bigtesty.spec.models import ProjectConfig

    config_path = write_project(tmp_path)
    plan = build_run_plan(config_path, load_model(config_path, ProjectConfig), load_spec_files(tmp_path / "tests"))
    create_ephemeral_infra(fake_client, plan, "abc")
    for dataset in fake_client.created_datasets:
        dataset._properties["creationTime"] = str(int((datetime.now(UTC) - timedelta(days=1)).timestamp() * 1000))
    fake_client.undeletable_datasets.update(undeletable)
    return fake_client


@pytest.mark.parametrize(
    ("undeletable", "expected_exit_code", "expected_message"),
    [
        # --- Case 1: every expired dataset is deleted ---
        (set(), 0, "2 dataset(s) deleted"),
        # --- Case 2: IAM refuses one of them, the other is still deleted ---
        ({"monitoring_abc_0"}, 1, "monitoring_abc_0: permission denied, not deleted"),
    ],
)
def test_given_expired_datasets_when_gc_then_deletes_what_it_may_and_lists_the_refused(
    tmp_path, monkeypatch, fake_client, undeletable, expected_exit_code, expected_message
):
    # GIVEN
    client = _expired_datasets_client(fake_client, tmp_path, undeletable)
    monkeypatch.setattr("bigtesty.cli.main.bigquery.Client", lambda project=None: client)

    # WHEN
    result = CliRunner().invoke(app, ["gc", "--older-than-hours", "0"])

    # THEN
    assert (result.exit_code, expected_message in result.output, "Traceback" in result.output) == (
        expected_exit_code,
        True,
        False,
    )


def test_given_permission_denied_when_gc_then_message_without_traceback(tmp_path, monkeypatch):
    # GIVEN
    from google.api_core.exceptions import Forbidden

    def forbidden_client(project=None):
        raise Forbidden("Permission bigquery.datasets.list denied")

    monkeypatch.setattr("bigtesty.cli.main.bigquery.Client", forbidden_client)

    # WHEN
    result = CliRunner().invoke(app, ["gc"])

    # THEN
    assert (result.exit_code, "GCP permission denied: Permission bigquery.datasets.list denied" in result.output) == (
        2,
        True,
    )
