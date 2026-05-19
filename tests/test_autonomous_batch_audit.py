from autonomous_batch_audit import AutonomousBatchAudit, execution_key


def test_execution_key_is_stable_and_text_sensitive():
    inj = {
        "insight_id": "abc",
        "mode": "arch_sentinel",
        "queued_at": "2026-05-07T10:00:00+00:00",
        "injectable_text": "do the thing",
    }
    assert execution_key("project", inj) == execution_key("project", dict(inj))
    changed = dict(inj)
    changed["injectable_text"] = "do a different thing"
    assert execution_key("project", inj) != execution_key("project", changed)


class FakeAudit(AutonomousBatchAudit):
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.sql = []
        self.node_id = "intel"
        self.harness = "claude"
        self.docker = "docker"
        self.control_sql = None

    def _psql(self, sql):
        self.sql.append(sql)
        if isinstance(self.outputs[0], Exception):
            raise self.outputs.pop(0)
        return self.outputs.pop(0)


def test_reserve_allows_first_execution_and_rejects_duplicate():
    audit = FakeAudit(["11111111-1111-1111-1111-111111111111\n", ""])
    inj = {"insight_id": "abc", "mode": "red_team", "queued_at": "t", "injectable_text": "x"}

    first = audit.reserve(
        project="p",
        injection=inj,
        fencing_token=7,
        confidence=0.96,
        age_minutes=31,
        dry_run=False,
    )
    second = audit.reserve(
        project="p",
        injection=inj,
        fencing_token=7,
        confidence=0.96,
        age_minutes=31,
        dry_run=False,
    )

    assert first.allowed is True
    assert first.reason == "reserved"
    assert second.allowed is False
    assert second.reason == "duplicate_execution_key"


def test_dry_run_records_but_never_allows_execution():
    audit = FakeAudit(["22222222-2222-2222-2222-222222222222\n"])
    result = audit.reserve(
        project="p",
        injection={"insight_id": "abc"},
        fencing_token=7,
        confidence=0.99,
        age_minutes=45,
        dry_run=True,
    )
    assert result.allowed is False
    assert result.dry_run is True
    assert result.reason == "dry_run"


def test_audit_reserve_uses_control_sql_client(monkeypatch, tmp_path):
    calls = []

    class FakeClient:
        def __init__(self, docker="docker"):
            self.docker = docker

        def psql(self, sql: str) -> str:
            calls.append(sql)
            return "11111111-1111-1111-1111-111111111111\n"

    monkeypatch.setattr("autonomous_batch_audit.ControlSqlClient", FakeClient)

    audit = AutonomousBatchAudit(tmp_path)
    reservation = audit.reserve(
        project="m5-codex-batch-drill-0333ab",
        injection={
            "insight_id": "codex-dup-test",
            "mode": "red_team",
            "queued_at": "2026-05-07T13:00:00+00:00",
            "injectable_text": "synthetic",
        },
        fencing_token=44,
        confidence=0.99,
        age_minutes=35,
        dry_run=False,
    )

    assert reservation.allowed is True
    assert reservation.audit_id == "11111111-1111-1111-1111-111111111111"
    assert "control.autonomous_batch_execution_audit" in calls[0]
    assert "ON CONFLICT (execution_key)" in calls[0]


def test_audit_mark_executed_uses_same_control_sql_client(monkeypatch, tmp_path):
    calls = []

    class FakeClient:
        def __init__(self, docker="docker"):
            self.docker = docker

        def psql(self, sql: str) -> str:
            calls.append(sql)
            return ""

    monkeypatch.setattr("autonomous_batch_audit.ControlSqlClient", FakeClient)

    audit = AutonomousBatchAudit(tmp_path)
    audit.mark_executed(
        "11111111-1111-1111-1111-111111111111",
        {"execution_key": "abc"},
    )

    assert len(calls) == 1
    assert "SET status = 'executed'" in calls[0]
    assert "11111111-1111-1111-1111-111111111111" in calls[0]
