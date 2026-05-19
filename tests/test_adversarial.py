"""Tests for Orange Team wire-speed heuristic analyzer."""

import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from adversarial import analyze_code_change, AdversarialResult, Finding

# Default weights that enable all categories
ALL_WEIGHTS = {
    "security": 0.2,
    "edge_cases": 0.2,
    "scalability": 0.15,
    "error_handling": 0.1,
}


class TestNetworkBinding:
    def test_detects_0000_binding(self):
        code = 'app.run(host="0.0.0.0", port=8080)'
        result = analyze_code_change("server.py", code, ALL_WEIGHTS)
        assert len(result.injectable_findings) == 1
        assert result.findings[0].rule_name == "network_binding"
        assert result.has_critical

    def test_ignores_localhost(self):
        code = 'app.run(host="127.0.0.1", port=8080)'
        result = analyze_code_change("server.py", code, ALL_WEIGHTS)
        names = [f.rule_name for f in result.injectable_findings]
        assert "network_binding" not in names


class TestDebugMode:
    def test_detects_debug_true(self):
        code = "app = Flask(__name__)\napp.run(debug=True)"
        result = analyze_code_change("app.py", code, ALL_WEIGHTS)
        assert any(f.rule_name == "debug_mode" for f in result.injectable_findings)

    def test_suppressed_in_test_files(self):
        code = "# test fixture\ndef test_app():\n    app.run(debug=True)"
        result = analyze_code_change("test_app.py", code, ALL_WEIGHTS)
        assert not any(f.rule_name == "debug_mode" for f in result.injectable_findings)


class TestTrainEvalMismatch:
    def test_detects_train_without_eval(self):
        code = "model.train()\nfor batch in loader:\n    loss = model(batch)"
        result = analyze_code_change("train.py", code, ALL_WEIGHTS)
        assert any(f.rule_name == "train_eval_mismatch" for f in result.injectable_findings)

    def test_suppressed_when_eval_present(self):
        code = "model.train()\nfor batch in loader:\n    pass\nmodel.eval()\nresult = model(test)"
        result = analyze_code_change("train.py", code, ALL_WEIGHTS)
        assert not any(f.rule_name == "train_eval_mismatch" for f in result.injectable_findings)


class TestUnboundedAppend:
    def test_detects_plain_append(self):
        code = "results = []\nfor item in data:\n    results.append(process(item))"
        result = analyze_code_change("proc.py", code, ALL_WEIGHTS)
        assert any(f.rule_name == "unbounded_append" for f in result.injectable_findings)

    def test_suppressed_with_size_cap(self):
        code = "results = []\nmax_size = 100\nfor item in data:\n    if len(results) < max_size:\n        results.append(item)"
        result = analyze_code_change("proc.py", code, ALL_WEIGHTS)
        assert not any(f.rule_name == "unbounded_append" for f in result.injectable_findings)


class TestGating:
    def test_low_weight_suppresses(self):
        """Findings don't fire when category weight is below 0.15."""
        code = 'app.run(host="0.0.0.0")'
        low_weights = {"security": 0.1, "edge_cases": 0.1, "scalability": 0.1, "error_handling": 0.1}
        result = analyze_code_change("server.py", code, low_weights)
        assert len(result.injectable_findings) == 0

    def test_high_threshold_suppresses(self):
        """High confidence threshold suppresses lower-confidence rules."""
        code = 'app.run(host="0.0.0.0")'
        result = analyze_code_change("server.py", code, ALL_WEIGHTS, confidence_threshold=0.96)
        assert len(result.injectable_findings) == 0

    def test_empty_content(self):
        result = analyze_code_change("empty.py", "", ALL_WEIGHTS)
        assert len(result.findings) == 0

    def test_injectable_text_format(self):
        code = 'app.run(host="0.0.0.0")'
        result = analyze_code_change("server.py", code, ALL_WEIGHTS)
        finding = result.injectable_findings[0]
        assert finding.injectable_text.startswith("[SENTINEL:ORANGE_TEAM]")
        assert "server.py" in finding.injectable_text


class TestSchedulerExhaustion:
    def test_detects_fixed_steps(self):
        code = "scheduler = get_scheduler(num_training_steps=1000)"
        result = analyze_code_change("train.py", code, ALL_WEIGHTS)
        assert any(f.rule_name == "scheduler_exhaustion" for f in result.injectable_findings)

    def test_suppressed_with_dynamic(self):
        code = "total_steps = len(dataloader) * epochs\nscheduler = get_scheduler(num_training_steps=total_steps)"
        result = analyze_code_change("train.py", code, ALL_WEIGHTS)
        assert not any(f.rule_name == "scheduler_exhaustion" for f in result.injectable_findings)
