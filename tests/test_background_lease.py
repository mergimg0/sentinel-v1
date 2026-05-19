from background_lease import LeaseGuard, LeaseResult, _parse_lease_row, make_backend
from background_lease import PostgresCoordinatorBackend
from background_policy import BackgroundPolicy, CoordinatorConfig


class FakeBackend:
    def __init__(self, acquired=True):
        self.acquired = acquired
        self.records = []
        self.heartbeats = []
        self.releases = []

    def acquire(self, unit_id, reason, metadata=None):
        if not self.acquired:
            return LeaseResult(False, unit_id, message="standby")
        return LeaseResult(True, unit_id, "intel", "claude", 42, "active", "2099-01-01T00:00:00Z", "ok")

    def heartbeat(self, lease):
        self.heartbeats.append(lease)
        return True

    def release(self, lease, reason=""):
        self.releases.append((lease, reason))
        return True

    def record_job_run(self, unit_id, fencing_token, status, payload=None, error=None):
        self.records.append((unit_id, fencing_token, status, payload, error))
        return status


def test_parse_lease_row():
    row = "t\tautoresearch.scheduler\tintel\tclaude\t7\tactive\t2099-01-01\tlease acquired"
    lease = _parse_lease_row(row, "fallback")
    assert lease.acquired is True
    assert lease.unit_id == "autoresearch.scheduler"
    assert lease.owner_node == "intel"
    assert lease.owner_harness == "claude"
    assert lease.fencing_token == 7


def test_lease_guard_records_started_succeeded_and_heartbeat():
    backend = FakeBackend(acquired=True)
    with LeaseGuard("autoresearch.scheduler", "test", backend=backend) as lease:
        assert lease.acquired is True
    assert [record[2] for record in backend.records] == ["started", "succeeded"]
    assert len(backend.heartbeats) == 1
    assert backend.releases == []


def test_lease_guard_standby_does_not_record_job_run():
    backend = FakeBackend(acquired=False)
    with LeaseGuard("autoresearch.scheduler", "test", backend=backend) as lease:
        assert lease.acquired is False
        assert lease.standby is True
    assert backend.records == []


def test_lease_guard_records_failure():
    backend = FakeBackend(acquired=True)
    try:
        with LeaseGuard("autoresearch.scheduler", "test", backend=backend):
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert [record[2] for record in backend.records] == ["started", "failed"]
    assert backend.records[-1][-1] == "boom"


def test_unsupported_backend_fails_closed_without_scheduler_changes():
    policy = BackgroundPolicy(
        node_id="intel",
        harness="claude",
        coordinator=CoordinatorConfig(type="cloud_postgres"),
    )
    backend = make_backend(policy)
    lease = backend.acquire("autoresearch.scheduler", "test")
    assert lease.acquired is False
    assert "unsupported coordinator backend" in lease.message


def test_postgres_backend_uses_control_sql_client(monkeypatch, tmp_path):
    password = tmp_path / "pgpass"
    password.write_text("secret-pass\n")
    policy = BackgroundPolicy(
        node_id="intel",
        harness="claude",
        coordinator=CoordinatorConfig(password_file=str(password)),
    )
    calls = []

    class FakeClient:
        def __init__(self, policy):
            self.policy = policy
            self.timeout = 8

        def psql(self, sql, *, field_separator=None):
            calls.append((sql, field_separator, self.timeout))
            return "t\tautoresearch.scheduler\tintel\tclaude\t7\tactive\t2099-01-01\tlease acquired\n"

    monkeypatch.setattr("background_lease.ControlSqlClient", FakeClient)

    backend = PostgresCoordinatorBackend(policy)
    lease = backend.acquire("autoresearch.scheduler", "unit-test")

    assert lease.acquired is True
    assert lease.fencing_token == 7
    assert calls
    assert calls[0][1] == "\t"
    assert "control.acquire_lease" in calls[0][0]
