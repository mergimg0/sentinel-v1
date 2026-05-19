"""Tests for Sentinel configuration."""

import config


def test_state_dir_under_claude():
    assert ".claude" in str(config.STATE_DIR)


def test_mode_defaults_sum_to_one():
    for mode, weights in config.MODE_DEFAULTS.items():
        total = sum(weights.values())
        assert abs(total - 1.0) < 1e-9, f"{mode} weights sum to {total}, expected 1.0"


def test_all_modes_have_defaults():
    for mode in config.MODES:
        assert mode in config.MODE_DEFAULTS, f"Missing defaults for {mode}"


def test_noise_constraints_are_valid_ranges():
    for name, (lo, hi) in config.NOISE_CONSTRAINTS.items():
        assert lo < hi, f"Constraint {name}: lo={lo} >= hi={hi}"


def test_grpo_blend_ratio_bounds_step():
    assert 0 < config.GRPO_BLEND_RATIO < 1
