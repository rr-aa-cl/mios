import json
import sys
import types

from utils import ros_result_publisher as module


def test_topic_name_uses_the_arm_namespace():
    assert module.topic_name("miosl/nuc3") == "/miosl/nuc3/ml_result"
    assert module.topic_name("/miosr/nuc3/") == "/miosr/nuc3/ml_result"
    assert module.topic_name("") == "/ml_result"


def test_message_carries_the_stored_trial_data_with_numpy_values():
    import numpy as np
    data = {
        "theta": {"dx": np.float64(0.002)},
        "q_metric": {"success": np.bool_(True), "final_cost": np.float32(0.5),
                     "costs": np.array([1.0, 2.0]),
                     "heuristic": float("inf"), "cost": np.float64("nan")},
        "t_0": 1797487336.5,
        "t_1": 1797487345.0,
        "t_delta": 8.5,
        "agent": "miosl.nuc3",
        "external": False,
    }
    text = module.result_message(data)
    assert "Infinity" not in text and "NaN" not in text
    assert json.loads(text) == {
        "theta": {"dx": 0.002},
        "q_metric": {"success": True, "final_cost": 0.5, "costs": [1.0, 2.0],
                     "heuristic": None, "cost": None},
        "t_0": 1797487336.5,
        "t_1": 1797487345.0,
        "t_delta": 8.5,
        "agent": "miosl.nuc3",
        "external": False,
    }


def test_disabled_publisher_publishes_nothing(monkeypatch):
    monkeypatch.setenv("MIOS_PUBLISH_ML_RESULT", "false")
    publisher = module.RosResultPublisher(namespace="miosl/nuc3")
    assert not publisher.active
    assert publisher.publish({"agent": "a"}) is False


def test_missing_ros_does_not_stop_learning(monkeypatch):
    monkeypatch.delenv("MIOS_PUBLISH_ML_RESULT", raising=False)
    monkeypatch.setitem(sys.modules, "rclpy", None)
    publisher = module.RosResultPublisher(namespace="miosl/nuc3")
    assert not publisher.active
    assert publisher.publish({"agent": "a"}) is False


def test_publish_failure_is_reported_not_raised(monkeypatch):
    publisher = module.RosResultPublisher.__new__(module.RosResultPublisher)
    publisher.topic = "/miosl/nuc3/ml_result"
    publisher._lock = module.threading.Lock()

    class Failing:
        def publish(self, message):
            raise RuntimeError("context invalid")

    publisher._publisher = Failing()
    publisher._message_type = types.SimpleNamespace
    assert publisher.publish({"agent": "a"}) is False
