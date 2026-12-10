#!/usr/bin/env bash
# Starts Control and owns every child process, including after a restart.
# The image entrypoint supplies the ROS environment. Docker Compose and
# Kubernetes both run this script.
#
# Configuration (environment):
#   ROBOT_IP                  robot address (default 192.168.4.100)
#   MIOS_LOAD_GRIPPER         true|false (default true)
#   MIOS_CONTROL_WORKER_CPUS  CPUs for everything except the 1 kHz loop
#   MIOS_CONTROL_RT_CPU       optional: the CPU of the 1 kHz controller-manager
#                             loop. It must be available to this container.
#                             When it differs from cpu_affinity in the
#                             image's mios_controllers.yaml, Control runs
#                             with a copy of that file that names this CPU,
#                             so two arms on one PC can use different CPUs.
#   MIOS_REQUIRE_RT_LIMITS    true: raise and require rtprio 99 and unlimited
#                             memlock (Compose sets them with `ulimits`)
#   MIOS_FCI_LOCK_FILE        optional: hold this node-local lock so that only
#                             one Control can own the robot connection
set -euo pipefail
source "${MIOS_RUNTIME_LIB:-/usr/local/lib/mios/runtime_lib.sh}"

if (( $# != 0 )); then
  echo "start_control.sh takes configuration through ROBOT_IP and MIOS_* environment variables." >&2
  exit 2
fi

state_dir="${MIOS_CONTROL_STATE_DIR:-/run/mios-control}"
worker_cpus="${MIOS_CONTROL_WORKER_CPUS:-0-5,8-19}"
load_gripper="${MIOS_LOAD_GRIPPER:-true}"
if [[ "${load_gripper}" != true && "${load_gripper}" != false ]]; then
  echo "MIOS_LOAD_GRIPPER must be true or false." >&2
  exit 2
fi

if [[ "${MIOS_REQUIRE_RT_LIMITS:-false}" == true ]]; then
  ulimit -r 99 && ulimit -l unlimited \
    || { echo "Cannot raise the real-time priority and locked-memory limits." >&2; exit 1; }
fi
mkdir -p "${state_dir}"
rm -f "${state_dir}/ready"

controllers_yaml="${MIOS_CONTROLLERS_YAML:-/ws/install/mios_ros2_control/share/mios_ros2_control/config/mios_controllers.yaml}"
if [[ -n "${MIOS_CONTROL_RT_CPU:-}" ]]; then
  [[ "${MIOS_CONTROL_RT_CPU}" =~ ^[0-9]+$ ]] \
    || { echo "MIOS_CONTROL_RT_CPU must be one CPU number." >&2; exit 2; }
  pin_to_cpus "${worker_cpus},${MIOS_CONTROL_RT_CPU}"
  if ! grep -Eq "^ +cpu_affinity: ${MIOS_CONTROL_RT_CPU} *\$" "${controllers_yaml}"; then
    # The image's file names another CPU: run with a copy that names this one.
    if [[ "$(grep -Ec '^ +cpu_affinity: [0-9]+ *$' "${controllers_yaml}")" != 1 ]]; then
      echo "Cannot set the controller CPU: ${controllers_yaml} needs exactly one cpu_affinity line." >&2
      exit 1
    fi
    sed -E "s/^( +cpu_affinity:) [0-9]+ *\$/\\1 ${MIOS_CONTROL_RT_CPU}/" "${controllers_yaml}" \
      > "${state_dir}/mios_controllers.yaml"
    controllers_yaml="${state_dir}/mios_controllers.yaml"
    echo "Controller-manager loop set to CPU ${MIOS_CONTROL_RT_CPU}."
  fi
fi
launch_pid=""
prepare_pid=""

children_alive() {
  local pid
  for pid in "${prepare_pid}" "${launch_pid}"; do
    if [[ -n "${pid}" ]] && kill -0 -- "-${pid}" 2>/dev/null; then
      return 0
    fi
  done
  return 1
}

cleanup() {
  trap - EXIT INT TERM
  rm -f "${state_dir}/ready"
  [[ -z "${prepare_pid}" ]] || kill -TERM -- "-${prepare_pid}" 2>/dev/null || true
  [[ -z "${launch_pid}" ]] || kill -INT -- "-${launch_pid}" 2>/dev/null || true
  local deadline=$((SECONDS + 10)) pid
  while children_alive && (( SECONDS < deadline )); do sleep 0.1; done
  for pid in "${prepare_pid}" "${launch_pid}"; do
    [[ -z "${pid}" ]] || kill -TERM -- "-${pid}" 2>/dev/null || true
  done
  deadline=$((SECONDS + 2))
  while children_alive && (( SECONDS < deadline )); do sleep 0.1; done
  for pid in "${prepare_pid}" "${launch_pid}"; do
    if [[ -n "${pid}" ]]; then
      kill -KILL -- "-${pid}" 2>/dev/null || true
      wait "${pid}" 2>/dev/null || true
    fi
  done
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

ros_namespace="${MIOS_ROS_NAMESPACE:-miosl/nuc3}"

# Normalize namespace and construct controller manager name.
ros_namespace="/${ros_namespace#/}"
ros_namespace="${ros_namespace%/}"

controller_manager="${ros_namespace}/controller_manager"
# Controller manager's fully qualified name
export MIOS_CONTROLLER_MANAGER="${ros_namespace}/controller_manager"

# Each process group includes its children so cancellation cannot leave a
# pending controller-preparation command behind the launch process.
setsid taskset --cpu-list "${worker_cpus}" \
  ros2 launch franka_bringup franka.launch.py \
    robot_type:=fr3 "robot_ip:=${ROBOT_IP:-192.168.4.100}" \
    "load_gripper:=${load_gripper}" \
    "namespace:=${ros_namespace}" \
    "controllers_yaml:=${controllers_yaml}" &
launch_pid=$!
setsid taskset --cpu-list "${worker_cpus}" prepare_controllers.sh &
prepare_pid=$!

completed=""
status=0
wait -n -p completed "${launch_pid}" "${prepare_pid}" || status=$?
if [[ "${completed:-}" != "${prepare_pid}" || "${status}" != 0 ]]; then
  echo "Control startup failed: ROS launch exited or controller preparation failed (status ${status})." >&2
  exit 1
fi
prepare_pid=""

# Include the process start time so a stale marker cannot match a reused PID.
if [[ ! -r "/proc/${launch_pid}/stat" ]]; then
  echo "Control launch exited before preparation completed." >&2
  exit 1
fi
process_stat="$(< "/proc/${launch_pid}/stat")"
read -r -a process_fields <<< "${process_stat##*) }"
if [[ "${process_fields[0]}" == Z ]]; then
  echo "Control launch exited before preparation completed." >&2
  exit 1
fi
printf '%s %s\n' "${launch_pid}" "${process_fields[19]}" > "${state_dir}/ready"
echo "Control is ready: model broadcaster active; arm controllers prepared inactive."

status=0
wait "${launch_pid}" || status=$?
echo "Control launch exited (status ${status})." >&2
exit 1
