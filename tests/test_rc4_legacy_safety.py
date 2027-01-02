"""Regression evidence for legacy helpers; never run third-party strategy code."""
from datetime import datetime
from unittest.mock import patch
import pytest

from database.security_hardening import DatabaseSecurity
from reliability.recovery import RecoveryManager
from validation.continuous import (
    ContinuousValidationPipeline, ValidationConfig, ValidationResult, ValidationStage, ValidationStatus,
)
from enterprise.models.tenant import Organization
from enterprise.organization.org_manager import OrganizationManager


def test_recovery_conditions_are_data_only():
    manager = RecoveryManager()
    assert manager._evaluate_condition("failure_count > 5 and health_status == 'unhealthy'", {"failure_count": 6, "health_status": "unhealthy"})
    assert not manager._evaluate_condition("failure_count > 5", {"failure_count": 1})
    assert not manager._evaluate_condition("__import__('os').getcwd()", {})
    assert not manager._evaluate_condition("True or __import__('os').getcwd()", {})
    assert not manager._evaluate_condition("health_status.upper() == 'UNHEALTHY'", {"health_status": "unhealthy"})


@pytest.mark.parametrize("name", ["x; DROP TABLE audit_trail", "x y", "x--", "", '"x"'])
def test_encryption_operations_reject_unsafe_identifiers(tmp_path, name):
    db = DatabaseSecurity(str(tmp_path / "test.db"), encryption_key="test-only-value")
    for method, args in ((db.create_encrypted_column, (name, "x")),
                         (db.migrate_to_encrypted, ("audit_trail", name)),
                         (db.get_decrypted_value, (name, "x", 1))):
        with pytest.raises(ValueError):
            method(*args)


def test_validation_refuses_shell_command(tmp_path):
    pipeline = ContinuousValidationPipeline(config=ValidationConfig(unit_test_command="sh -c 'echo invalid'"), db_path=str(tmp_path / "test.db"))
    result = ValidationResult(ValidationStage.UNIT_TESTS, ValidationStatus.RUNNING, datetime.now())
    with patch("validation.continuous.subprocess.run") as run:
        assert pipeline._run_unit_tests(result).status == ValidationStatus.FAILED
        run.assert_not_called()


def test_slug_generation_uses_shared_implementation():
    with patch.object(Organization, "_generate_slug", return_value="test-abc") as generate:
        assert OrganizationManager._generate_slug("Test") == "test-abc"
        generate.assert_called_once_with("Test")


def test_audit_change_records_old_and_new_values(tmp_path):
    import json
    db = DatabaseSecurity(str(tmp_path / "audit.db"), encryption_key="test-only-value")
    db.log_audit_trail("orders", "one", "update", old_values={"state": "pending"}, new_values={"state": "closed"})
    assert json.loads(db.get_audit_trail("orders")[0]["changes"]) == {"state": {"old": "pending", "new": "closed"}}


def test_dataset_minimum_row_filter_handles_unknown_stats(tmp_path):
    from research_platform.datasets import DatasetManager, Dataset, DatasetMetadata, DataType, DataStatistics
    manager = DatasetManager(str(tmp_path))
    for dataset_id, rows in (("unknown", None), ("small", 2), ("large", 50)):
        manager._datasets[dataset_id] = Dataset(
            metadata=DatasetMetadata(id=dataset_id, name=dataset_id, description="", data_type=DataType.TICK,
                                     latest_statistics=None if rows is None else DataStatistics(row_count=rows)))
    assert [dataset.metadata.id for dataset in manager.search(min_rows=10)] == ["large"]


def test_encrypted_column_preserves_existing_schema_and_data(tmp_path):
    db = DatabaseSecurity(str(tmp_path / "encrypted.db"), encryption_key="test-only-value")
    with db.get_connection() as conn:
        conn.execute('CREATE TABLE "select" (id INTEGER PRIMARY KEY, "value" TEXT)')
        conn.executemany('INSERT INTO "select" (id, "value") VALUES (?, ?)', [(1, "hello"), (2, ""), (3, None)])
        conn.commit()
    db.create_encrypted_column("select", "value")
    db.create_encrypted_column("select", "value")
    db.migrate_to_encrypted("select", "value")
    assert db.get_decrypted_value("select", "value", 1) == "hello"
    assert db.get_decrypted_value("select", "value", 2) == ""
    assert db.get_decrypted_value("select", "value", 3) is None
    with db.get_connection() as conn:
        before = conn.execute('SELECT value_encrypted FROM "select" WHERE id=1').fetchone()[0]
    db.migrate_to_encrypted("select", "value")
    with db.get_connection() as conn:
        assert conn.execute('SELECT value_encrypted FROM "select" WHERE id=1').fetchone()[0] == before


def test_third_party_code_never_runs_or_generates_fake_signals(tmp_path):
    from enterprise.marketplace.sandbox import SandboxExecutor, ExecutionStatus
    from phase8.sandbox_cluster import StrategySandbox
    target = tmp_path / "unexpected"
    code = f"open({str(target)!r}, 'w').write('must not run')"
    executor = SandboxExecutor()
    raw = executor.execute("untrusted", "1", code)
    assert raw.status == ExecutionStatus.FAILED
    assert executor.execute_strategy("untrusted", "1", code, {}, {})["success"] is False
    legacy = StrategySandbox()
    sid = legacy.create_sandbox("untrusted")
    result = legacy.execute_strategy(sid, code, [])
    assert not result.success and result.signals_generated == []
    assert result.trades_executed == 0
    assert not target.exists()
    assert not legacy.validate_strategy(code)[0]


def test_journal_filters_bind_values(tmp_path):
    from trading.trade_journal import TradeJournal
    journal = TradeJournal(str(tmp_path / "journal.db"))
    first = journal.log_trade("R_100", "DIGITEVEN", 100, 1, 70, "trend", [])
    journal.log_trade("R_25", "DIGITODD", 200, 1, 70, "range", [])
    assert [row["id"] for row in journal.get_trades(symbol="R_100", regime="trend")] == [first]
    assert not journal.get_trades(symbol="R_100' OR 1=1 --")
    assert len(journal.get_trades()) == 2
