"""Publish the result of each learning trial on a ROS 2 topic.

Topic:   /<MIOS_ROS_NAMESPACE>/ml_result, for example /miosl/nuc3/ml_result
Type:    std_msgs/msg/String holding one JSON object per trial, the same data
         the engine stores for the trial in MongoDB (Engine.write_task_result):

    {"trial_count": 3, "theta": {...}, "q_metric": {...}, "t_0": 1797487336.71,
     "t_1": 1797487345.02, "t_delta": 8.31, "agent": "...", "external": false}

t_0 and t_1 are the start and end of the trial in Unix time (seconds, UTC);
t_delta is its duration. NumPy values are sent as plain JSON numbers and
lists; Infinity and NaN are sent as null. The topic is reliable and keeps
the last 100 results for subscribers that join late (transient local).

Publishing is optional: when ROS 2 is not installed or MIOS_PUBLISH_ML_RESULT
is false, nothing is published and learning runs as before. A failed publish
is logged and never stops a trial.
"""
import json
import logging
import math
import os
import threading

logger = logging.getLogger("ml_service")

TOPIC = "ml_result"
HISTORY_DEPTH = 100


def topic_name(namespace: str) -> str:
    namespace = namespace.strip().strip("/")
    return f"/{namespace}/{TOPIC}" if namespace else f"/{TOPIC}"


def _plain(value):
    """Turn NumPy values into Python ones and non-finite numbers into None.

    Strict JSON readers (for example JSON.parse in a browser) reject the
    Infinity and NaN that json.dumps writes by default, so they become null.
    """
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if hasattr(value, "tolist"):
        return _plain(value.tolist())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def result_message(data: dict) -> str:
    return json.dumps(_plain(data), allow_nan=False, default=str)


class RosResultPublisher:
    def __init__(self, namespace: str = None):
        self.topic = topic_name(
            os.getenv("MIOS_ROS_NAMESPACE", "") if namespace is None else namespace)
        self._lock = threading.Lock()
        self._node = None
        self._publisher = None
        self._message_type = None
        self._owns_context = False
        enabled = os.getenv("MIOS_PUBLISH_ML_RESULT", "true").strip().lower()
        if enabled in {"0", "false", "no", "off"}:
            logger.info("Publishing trial results on ROS 2 is disabled.")
            return
        try:
            import rclpy
            from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
            from std_msgs.msg import String
        except ImportError as error:
            logger.warning("ROS 2 is not available, trial results are not published: %s", error)
            return
        try:
            if not rclpy.ok():
                rclpy.init()
                self._owns_context = True
            self._node = rclpy.create_node("ml_service_result_publisher")
            qos = QoSProfile(
                depth=HISTORY_DEPTH,
                reliability=ReliabilityPolicy.RELIABLE,
                durability=DurabilityPolicy.TRANSIENT_LOCAL,
            )
            self._publisher = self._node.create_publisher(String, self.topic, qos)
            self._message_type = String
            logger.info("Publishing trial results on %s.", self.topic)
        except Exception as error:
            logger.error("Cannot create the ROS 2 publisher for trial results: %s", error)
            self.close()

    @property
    def active(self) -> bool:
        return self._publisher is not None

    def publish(self, data: dict) -> bool:
        if self._publisher is None:
            return False
        try:
            message = self._message_type()
            message.data = result_message(data)
            with self._lock:
                self._publisher.publish(message)
            return True
        except Exception as error:
            logger.error("Publishing the trial result on %s failed: %s", self.topic, error)
            return False

    def close(self):
        with self._lock:
            node, self._node, self._publisher = self._node, None, None
        try:
            if node is not None:
                node.destroy_node()
            if self._owns_context:
                import rclpy
                rclpy.try_shutdown()
        except Exception as error:
            logger.debug("Closing the trial result publisher: %s", error)
        self._owns_context = False


_shared_publisher = None
_shared_lock = threading.Lock()


def shared_publisher() -> RosResultPublisher:
    """One publisher per process: each learning run creates a new Engine."""
    global _shared_publisher
    with _shared_lock:
        if _shared_publisher is None:
            _shared_publisher = RosResultPublisher()
        return _shared_publisher
