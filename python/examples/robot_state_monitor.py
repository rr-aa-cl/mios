#!/usr/bin/env python3
"""Show the live robot state of one arm in the terminal.

Subscribes to /franka_robot_state_broadcaster/robot_state and redraws a short
summary a few times per second. It only listens; it never commands the robot.

The arm is chosen with ROS_DOMAIN_ID (two-arm setup: left 1, right 2):

    ROS_DOMAIN_ID=1 python3 robot_state_monitor.py --label nuc3.left

Needs ROS 2 Jazzy with franka_msgs, for example inside the Control image.
"""
import argparse
import math
import os
import time

import rclpy
from franka_msgs.msg import FrankaRobotState
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy

TOPIC = "franka_robot_state_broadcaster/robot_state"
ROBOT_MODES = {
    0: "other", 1: "idle", 2: "move", 3: "guiding", 4: "reflex",
    5: "user stopped", 6: "automatic error recovery",
}


def row(values, digits=3):
    return "  ".join(f"{value:8.{digits}f}" for value in values)


class RobotStateMonitor(Node):
    def __init__(self, rate_hz, namespace):
        super().__init__("robot_state_monitor", namespace=namespace)
        self.topic = self.resolve_topic(namespace)
        self.latest = None
        self.received = 0
        self.last_draw = time.monotonic()

        qos = QoSProfile(depth=1, reliability=ReliabilityPolicy.BEST_EFFORT)
        self.create_subscription(
            FrankaRobotState, self.topic, self.on_state, qos
        )
        self.create_timer(1.0 / rate_hz, self.draw)

    @staticmethod
    def resolve_topic(namespace):
        namespace = namespace.strip("/")
        return f"/{namespace}/{TOPIC}" if namespace else f"/{TOPIC}"

    def on_state(self, message):
        self.latest = message
        self.received += 1

    def draw(self):
        now = time.monotonic()
        rate = self.received / (now - self.last_draw)
        self.received, self.last_draw = 0, now
        lines = [
            f"ROS_DOMAIN_ID={os.environ.get('ROS_DOMAIN_ID', '0')}   {self.topic}"
        ]        
        state = self.latest
        if state is None or rate == 0:
            lines.append("No robot state received. Check ROS_DOMAIN_ID and the network.")
        else:
            position = state.o_t_ee.pose.position
            force = state.o_f_ext_hat_k.wrench.force
            joints = state.measured_joint_state
            lines += [
                f"mode          {ROBOT_MODES.get(state.robot_mode, state.robot_mode)}",
                f"message rate  {rate:7.0f} Hz",
                f"q   [rad]     {row(joints.position)}",
                f"q   [deg]     {row(map(math.degrees, joints.position), 1)}",
                f"dq  [rad/s]   {row(joints.velocity)}",
                f"tau [Nm]      {row(joints.effort, 2)}",
                f"tau_ext [Nm]  {row(state.tau_ext_hat_filtered.effort, 2)}",
                f"EE pos [m]    {row((position.x, position.y, position.z))}",
                f"EE force [N]  {row((force.x, force.y, force.z), 2)}",
            ]
        # Clear the screen and redraw from the top-left corner.
        print("\033[2J\033[H" + "\n".join(lines), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rate", type=float, default=5.0, help="screen updates per second")
    parser.add_argument("--namespace", default="", help="ROS namespace, e.g. /miosl/nuc3")
    arguments = parser.parse_args()
    rclpy.init()
    node = RobotStateMonitor(arguments.rate, arguments.namespace)
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()


if __name__ == "__main__":
    main()
