#!/usr/bin/env python3
"""Print the learning result of every trial of one arm as JSON.

Subscribes to /<namespace>/ml_result, published by the learning service after
each trial, and prints each result as one JSON object per line, without the
ROS message wrapper, so the output can be piped to jq or saved as a .jsonl
file. Results the service published before the monitor started (up to the
last 100) are printed first. It only listens.

    ROS_DOMAIN_ID=0 python3 ml_result_monitor.py \\
        --namespace /miosl/nuc3 --robot-pc 10.180.68.124

Needs only ROS 2 Jazzy (std_msgs); run it outside a Python virtualenv. Use
--pretty for indented JSON. Status lines go to stderr.
"""
import argparse
import json
import os
import sys
import tempfile

import rclpy
from rclpy.executors import ExternalShutdownException
from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, ReliabilityPolicy
from std_msgs.msg import String

TOPIC = "ml_result"


def use_robot_pc(address, domain_id, participants=120):
    """Make Fast DDS announce this node to every ROS process on the robot PC.

    ROS_STATIC_PEERS only reaches the first few processes of a host; with two
    arms on one PC the learning service of the second arm may be beyond them.
    """
    first_port = 7400 + 250 * domain_id + 10
    locators = "".join(
        f"<locator><udpv4><address>{address}</address>"
        f"<port>{first_port + 2 * index}</port></udpv4></locator>"
        for index in range(participants)
    )
    profile = tempfile.NamedTemporaryFile(
        "w", prefix="ml_result_monitor_", suffix=".xml", delete=False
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


class MlResultMonitor(Node):
    def __init__(self, namespace, pretty):
        super().__init__("ml_result_monitor")
        namespace = namespace.strip().strip("/")
        self.topic = f"/{namespace}/{TOPIC}" if namespace else f"/{TOPIC}"
        self.indent = 2 if pretty else None
        # Must match the publisher: reliable, and transient local so that
        # results published before this monitor started are delivered too.
        qos = QoSProfile(
            depth=100,
            reliability=ReliabilityPolicy.RELIABLE,
            durability=DurabilityPolicy.TRANSIENT_LOCAL,
        )
        self.create_subscription(String, self.topic, self.on_result, qos)
        print(f"ROS_DOMAIN_ID={os.environ.get('ROS_DOMAIN_ID', '0')}   {self.topic}   "
              "waiting for trial results ...", file=sys.stderr, flush=True)

    def on_result(self, message):
        try:
            result = json.loads(message.data)
        except json.JSONDecodeError:
            print(f"Not JSON: {message.data}", file=sys.stderr, flush=True)
            return
        print(json.dumps(result, indent=self.indent), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--namespace", default="", help="ROS namespace, e.g. /miosl/nuc3")
    parser.add_argument(
        "--robot-pc", default="",
        help="address of the robot PC; needed when it is in another subnet",
    )
    parser.add_argument("--pretty", action="store_true", help="indent the JSON")
    arguments = parser.parse_args()
    profile = None
    if arguments.robot_pc:
        profile = use_robot_pc(
            arguments.robot_pc, int(os.environ.get("ROS_DOMAIN_ID", "0"))
        )
    rclpy.init()
    node = MlResultMonitor(arguments.namespace, arguments.pretty)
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
