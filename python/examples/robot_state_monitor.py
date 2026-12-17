#!/usr/bin/env python3
"""Show the live robot state of one arm in the terminal.

Subscribes to /<namespace>/franka_robot_state_broadcaster/robot_state and
redraws a short summary a few times per second. It only listens; it never
commands the robot.

The arm is chosen with its ROS namespace. From a PC in another subnet than the
robot PC, also give the robot PC's address:

    ROS_DOMAIN_ID=0 python3 robot_state_monitor.py \
        --namespace /miosr/nuc3 --robot-pc 10.180.68.124

Needs ROS 2 Jazzy with franka_msgs, for example inside the Control image.
"""
import argparse
import math
import os
import tempfile
import time

import rclpy
from franka_msgs.msg import FrankaRobotState
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy

TOPIC = "franka_robot_state_broadcaster/robot_state"
ROBOT_MODES = {
    0: "other", 1: "idle", 2: "move", 3: "guiding", 4: "reflex",
    5: "user stopped", 6: "automatic error recovery",
}


def use_robot_pc(address, domain_id, participants=120):
    """Make Fast DDS announce this node to every ROS process on the robot PC.

    ROS_STATIC_PEERS only reaches the first few processes of a host. With two
    arms on one PC the later ones (the second arm) would stay invisible, so
    list the discovery port of each possible process instead.
    """
    first_port = 7400 + 250 * domain_id + 10
    locators = "".join(
        f"<locator><udpv4><address>{address}</address>"
        f"<port>{first_port + 2 * index}</port></udpv4></locator>"
        for index in range(participants)
    )
    profile = tempfile.NamedTemporaryFile(
        "w", prefix="robot_state_monitor_", suffix=".xml", delete=False
    )
    profile.write(
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<profiles xmlns="http://www.eprosima.com/XMLSchemas/fastRTPS_Profiles">'
        '<participant profile_name="robot_pc" is_default_profile="true">'
        f"<rtps><builtin><initialPeersList>{locators}</initialPeersList>"
        "</builtin></rtps></participant></profiles>"
    )
    profile.close()
    os.environ["FASTRTPS_DEFAULT_PROFILES_FILE"] = profile.name
    os.environ.pop("ROS_STATIC_PEERS", None)
    return profile.name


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
            lines.append(
                "No robot state received. Check --namespace, ROS_DOMAIN_ID and --robot-pc."
            )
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
    parser.add_argument(
        "--robot-pc", default="",
        help="address of the robot PC; needed when it is in another subnet",
    )
    arguments = parser.parse_args()
    profile = None
    if arguments.robot_pc:
        profile = use_robot_pc(
            arguments.robot_pc, int(os.environ.get("ROS_DOMAIN_ID", "0"))
        )
    rclpy.init()
    node = RobotStateMonitor(arguments.rate, arguments.namespace)
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        node.destroy_node()
        rclpy.try_shutdown()
        if profile:
            os.unlink(profile)


if __name__ == "__main__":
    main()
