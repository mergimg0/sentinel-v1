"""Regression coverage for Red Team verification-path defaults."""

from datetime import datetime, timezone

from red_team_gate import GateConfig
from red_team_models import CalibrationFloors


def test_autoresearch_tier_b_default_disabled_until_query_api_exists():
    cfg = GateConfig(
        floors=CalibrationFloors(
            in_project_floor=0.5,
            standalone_floor=0.9,
            elevated_floor=0.95,
            provisional_min=0.7,
            measurement_run_at=datetime.now(timezone.utc),
        )
    )
    assert cfg.enable_autoresearch is False
