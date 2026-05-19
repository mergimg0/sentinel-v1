"""Tests for outcome detection scoring."""

from models import Interaction
from scoring import (
    correction_severity,
    detect_user_correction,
    detect_explicit_completion,
    detect_enthusiastic_completion,
    detect_topic_change,
    topic_continuity,
    compute_response_quality,
    score_previous_interaction,
    is_mode_terminal,
)


class TestCorrectionSeverity:
    def test_hard_correction(self):
        assert correction_severity("that's wrong, revert it") == 1.0

    def test_soft_correction(self):
        assert correction_severity("no, try the other file") == 0.5

    def test_no_correction(self):
        assert correction_severity("add error handling to the API") == 0.0

    def test_undo_is_hard(self):
        assert correction_severity("undo that change") == 1.0

    def test_instead_is_soft(self):
        assert correction_severity("use async instead") == 0.5

    def test_not_quite_is_soft(self):
        assert correction_severity("not quite, adjust the threshold") == 0.5


class TestDetectUserCorrection:
    def test_detects_no(self):
        assert detect_user_correction("no, fix the other file") is True

    def test_detects_wrong(self):
        assert detect_user_correction("that's wrong, try again") is True

    def test_no_false_positive_on_normal_prompt(self):
        assert detect_user_correction("add error handling to the API") is False

    def test_no_false_positive_on_know(self):
        assert detect_user_correction("I know how to fix this") is False

    def test_no_false_positive_on_node(self):
        assert detect_user_correction("install node dependencies") is False

    def test_no_false_positive_on_cannot(self):
        assert detect_user_correction("cannot connect to database") is False


class TestDetectExplicitCompletion:
    def test_done(self):
        assert detect_explicit_completion("done, what's next?") is True

    def test_next(self):
        assert detect_explicit_completion("next task please") is True

    def test_moving_on(self):
        assert detect_explicit_completion("moving on to the dashboard") is True

    def test_looks_good(self):
        assert detect_explicit_completion("looks good, commit it") is True

    def test_perfect(self):
        assert detect_explicit_completion("perfect, let's move to tests") is True

    def test_lgtm(self):
        assert detect_explicit_completion("lgtm ship it") is True

    def test_normal_prompt_no_completion(self):
        assert detect_explicit_completion("fix the auth bug") is False


class TestDetectEnthusiasticCompletion:
    def test_perfect(self):
        assert detect_enthusiastic_completion("perfect, exactly what I wanted") is True

    def test_excellent(self):
        assert detect_enthusiastic_completion("excellent work") is True

    def test_love_it(self):
        assert detect_enthusiastic_completion("I love it") is True

    def test_nailed_it(self):
        assert detect_enthusiastic_completion("nailed it") is True

    def test_normal_prompt(self):
        assert detect_enthusiastic_completion("fix the auth bug") is False


class TestTopicContinuity:
    def test_same_topic_high_continuity(self):
        val = topic_continuity(
            "fix the auth bug in login.py",
            "now add tests for the auth fix",
        )
        assert val > 0.2

    def test_different_topic_low_continuity(self):
        val = topic_continuity(
            "fix the auth bug in login.py",
            "deploy the dashboard to production",
        )
        assert val < 0.2


class TestDetectTopicChange:
    def test_same_topic(self):
        assert detect_topic_change(
            "fix the auth bug in login.py",
            "now add tests for the auth fix",
        ) is False

    def test_different_topic(self):
        assert detect_topic_change(
            "fix the auth bug in login.py",
            "deploy the dashboard to production",
        ) is True

    def test_empty_prompts(self):
        assert detect_topic_change("", "fix something") is False

    def test_explicit_completion_triggers_topic_change(self):
        assert detect_topic_change(
            "fix the auth bug in login.py",
            "done, now let's work on the dashboard",
        ) is True

    def test_same_project_different_task(self):
        assert detect_topic_change(
            "fix the sentinel daemon scoring",
            "write CLAUDE.md for orange team mode",
        ) is True


class TestComputeResponseQuality:
    def test_hard_correction_low_score(self):
        prev = Interaction(turn=1, user_prompt="fix the auth bug")
        score = compute_response_quality(prev, "that's completely wrong, revert it")
        assert score < 0.2  # hard correction → very low

    def test_soft_correction_medium_low(self):
        prev = Interaction(turn=1, user_prompt="fix the auth bug")
        score = compute_response_quality(prev, "no, try the other approach instead")
        assert 0.2 <= score <= 0.4  # soft correction → medium-low

    def test_enthusiastic_completion_high(self):
        prev = Interaction(turn=1, user_prompt="fix the auth bug")
        score = compute_response_quality(prev, "perfect, exactly what I needed")
        assert score >= 0.8  # enthusiastic → high

    def test_topic_change_no_correction_good(self):
        prev = Interaction(turn=1, user_prompt="fix the auth bug in login.py")
        score = compute_response_quality(prev, "deploy the dashboard to production")
        assert score >= 0.6  # completed and moved on → good

    def test_continuation_neutral(self):
        prev = Interaction(turn=1, user_prompt="fix the auth bug")
        score = compute_response_quality(prev, "also fix the auth tests for login")
        assert 0.4 <= score <= 0.7  # continuing same topic, no correction → neutral-positive

    def test_injection_adopted_bonus(self):
        prev = Interaction(
            turn=1, user_prompt="fix the auth bug",
            injections_delivered=[{"mode": "orange_team", "text": "[SENTINEL:ORANGE_TEAM] check rate limits"}],
        )
        base_score = compute_response_quality(
            Interaction(turn=1, user_prompt="fix the auth bug"),
            "deploy the dashboard now",
        )
        with_injection = compute_response_quality(prev, "deploy the dashboard now")
        assert with_injection >= base_score  # injection + completion = bonus

    def test_injection_dismissed_penalty(self):
        prev = Interaction(
            turn=1, user_prompt="fix the auth bug",
            injections_delivered=[{"mode": "prompt_forge", "text": "[SENTINEL:PROMPT_FORGE] add file path"}],
        )
        score = compute_response_quality(prev, "no, that's wrong")
        assert score < 0.2  # correction after injection = penalty


class TestScorePreviousInteraction:
    def test_populates_response_quality(self):
        prev = Interaction(turn=1, user_prompt="fix the auth bug")
        scored = score_previous_interaction(prev, "looks good, next task")
        assert scored.response_quality is not None
        assert 0.0 <= scored.response_quality <= 1.0

    def test_correction_sets_both_flags(self):
        prev = Interaction(turn=1, user_prompt="fix the auth bug")
        scored = score_previous_interaction(prev, "no, not that file")
        assert scored.user_correction is True
        assert scored.response_quality is not None
        assert scored.response_quality < 0.5

    def test_completion_sets_both_flags(self):
        prev = Interaction(turn=1, user_prompt="fix the auth bug in login.py")
        scored = score_previous_interaction(prev, "deploy the dashboard")
        assert scored.user_correction is False
        assert scored.task_completed is True
        assert scored.response_quality is not None
        assert scored.response_quality > 0.5

    def test_injection_dismissed_on_correction(self):
        prev = Interaction(
            turn=1, user_prompt="fix bug",
            injections_delivered=[{"mode": "prompt_forge", "text": "[SENTINEL:PROMPT_FORGE] add file path"}],
        )
        scored = score_previous_interaction(prev, "no, wrong approach")
        assert scored.insights_dismissed == [{"mode": "prompt_forge", "text": "[SENTINEL:PROMPT_FORGE] add file path"}]

    def test_injection_adopted_on_completion(self):
        prev = Interaction(
            turn=1, user_prompt="fix the auth bug",
            injections_delivered=[{"mode": "orange_team", "text": "[SENTINEL:ORANGE_TEAM] check rate limits"}],
        )
        scored = score_previous_interaction(prev, "deploy the dashboard now")
        assert scored.insights_adopted == [{"mode": "orange_team", "text": "[SENTINEL:ORANGE_TEAM] check rate limits"}]

    def test_resend_not_scored_as_correction(self):
        """Re-sending the same prompt should not be a correction."""
        long_spec = "# Stub 2: Wire Real Backprop\n" * 50  # ~1500 chars
        prev = Interaction(turn=1, user_prompt=long_spec)
        scored = score_previous_interaction(prev, long_spec)
        assert scored.user_correction is False
        assert scored.response_quality == 0.5

    def test_long_prompt_correction_window(self):
        """Correction language deep in spec body should not trigger."""
        # Prefix is 205 chars with no correction words; "instead" appears at index 216
        prefix = (
            "Implement the new authentication module with JWT tokens and refresh logic. "
            "Wire it to the database layer and add rate limiting on login attempts. "
            "Connect the session store to Redis for distributed caching."
        )
        prompt = prefix + " Build the instead pattern " * 5
        prev = Interaction(turn=1, user_prompt="fix the auth bug")
        scored = score_previous_interaction(prev, prompt)
        # "instead" is beyond the 200-char correction window
        assert scored.user_correction is False


class TestDismissalAttribution:
    """Bug 3: dismissal attribution should filter by topic relevance."""

    def test_dismissal_attribution_filters_by_topic(self):
        """Only injections related to correction text should be dismissed."""
        prev = Interaction(
            turn=1,
            user_prompt="check the grpo weights",
            injections_delivered=[
                {"mode": "orange_team", "text": "grpo.py:305 should validate weight bounds"},
                {"mode": "prompt_forge", "text": "use clearer variable names in daemon.py"},
                {"mode": "arch_sentinel", "text": "scoring.py has coupling to meta_grpo"},
            ],
        )
        result = score_previous_interaction(prev, "no, the weight validation is wrong, fix grpo.py")
        # Only OT injection mentions "weight" and "grpo"
        dismissed_modes = {d["mode"] for d in result.insights_dismissed}
        assert "orange_team" in dismissed_modes
        assert "prompt_forge" not in dismissed_modes  # daemon.py ≠ grpo.py

    def test_dismissal_fallback_to_last_delivered(self):
        """When no injection matches correction text, attribute to last-delivered."""
        prev = Interaction(
            turn=1,
            user_prompt="work on auth",
            injections_delivered=[
                {"mode": "orange_team", "text": "check rate limits on API"},
                {"mode": "prompt_forge", "text": "add error context to logs"},
            ],
        )
        result = score_previous_interaction(prev, "no, that's completely wrong, revert")
        # Neither injection overlaps with correction — fallback to last
        assert len(result.insights_dismissed) == 1
        assert result.insights_dismissed[0]["mode"] == "prompt_forge"

    def test_adoption_on_completion_unaffected(self):
        """Topic filtering only applies to dismissals, not adoptions."""
        prev = Interaction(
            turn=1,
            user_prompt="fix the auth module",
            injections_delivered=[
                {"mode": "orange_team", "text": "check bounds in grpo.py"},
                {"mode": "prompt_forge", "text": "add docs to daemon.py"},
            ],
        )
        result = score_previous_interaction(prev, "done, moving to deploy the dashboard")
        # Both injections should be adopted (no topic filtering on adoption)
        assert len(result.insights_adopted) == 2


class TestIsModeTerminal:
    def test_mode_terminal(self):
        assert is_mode_terminal("/Users/mghome/.claude/sentinel/modes/coach") is True

    def test_working_terminal(self):
        assert is_mode_terminal("/Users/mghome/projects/forgestream") is False

    def test_sentinel_root(self):
        assert is_mode_terminal("/Users/mghome/.claude/sentinel") is False
