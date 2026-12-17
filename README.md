# MIOS on ROS 2

MIOS is a task and skill engine for the Franka FR3 arm. This repository runs it
on ROS 2 Jazzy and `ros2_control`, split into three container images:

| Image | What it is | Talks to |
|---|---|---|
| **Control** (`ros2-control`) | `franka_ros2` hardware driver, controller manager and the MIOS 1 kHz controllers. The only process that connects to the robot (FCI). | Robot, Core |
| **Core** (`ros2-core`) | The MIOS Core: Portal (WebSocket API), task engine, skills, memory. Has no libfranka and cannot reach the robot directly. | Control, MongoDB, clients |
| **MLS** (`mls`) | The Python learning service. Starts idle and runs learning experiments by sending tasks to Core. | Core, MongoDB |


## How it works

```mermaid
flowchart LR
    client["Client<br/>python/examples, GUI"]
    mongo[("MongoDB<br/>localhost:27017")]
    robot["Franka FR3<br/>arm + gripper"]

    subgraph host["Robot PC (one Pod / one Compose project)"]
        direction LR
        mls["<b>MLS</b><br/>ml_service<br/>ports 8000, 8001"]
        subgraph coreimg["Core image"]
            portal["Portal<br/>WebSocket 12000"]
            engine["Task engine<br/>skills, controller pipelines, safety"]
            backend["Ros2CoreRobotBackend<br/>(mios_ros2_runtime)"]
            portal --> engine --> backend
        end
        subgraph ctrlimg["Control image"]
            cm["controller_manager, 1 kHz<br/>mios_effort_controller<br/>mios_robot_model_broadcaster<br/>franka_robot_state_broadcaster"]
            hw["franka_hardware<br/>franka_gripper"]
            cm <--> hw
        end
    end

    client -- "WebSocket" --> portal
    mls -- "WebSocket" --> portal
    mls --- mongo
    engine --- mongo
    backend -- "commands (ROS 2 topics)" --> cm
    cm -- "robot state + model (ROS 2 topics)" --> backend
    backend -. "controller switch, gripper actions,<br/>parameters, error recovery" .-> cm
    hw == "FCI (libfranka), 1 kHz" ==> robot
```

1. **Control** launches `franka_bringup` with the MIOS controller configuration.
   `franka_hardware` opens the single FCI connection. The controller manager
   runs at 1 kHz on its own CPU. At start, Control loads the MIOS arm
   controllers *inactive* and activates only the read-only model broadcaster.
2. **Core** receives each robot state message, runs one MIOS control cycle
   (skill → controller pipeline → safety) on it, and publishes the resulting
   command. The command is a high-level target (for example a joint-impedance
   set point with stiffness and damping), not a raw torque.
3. `mios_effort_controller` in **Control** turns the latest command into joint
   torques inside the 1 kHz loop and applies the hard limits there: torque and
   torque-rate limits, joint walls, and zero torque when the command is stale,
   invalid, or the user stop is pressed. A late or lost message from Core
   therefore cannot produce an unsafe torque.
4. **MLS** and other clients never use ROS. They call Core's Portal
   (`start_task`, `wait_for_task`, `stop_task`, …) and read results from
   MongoDB.

### What happens when a task runs

The arm is controllable only while a task runs. Between tasks the effort
controller is inactive, the robot is in Franka IDLE mode and holds its
position, and command topics have no effect.

```mermaid
sequenceDiagram
    participant C as Client / MLS
    participant P as Core (Portal + task engine)
    participant B as Core (ROS backend)
    participant M as Control (controller_manager)
    participant R as FR3

    C->>P: start_task (WebSocket 12000)
    P->>B: first arm skill of the task
    B->>M: switch_controller: activate mios_effort_controller
    Note over B,M: only if the arm is at rest and in IDLE
    loop every robot state message (about 1 kHz)
        M-->>B: robot_state, robot_model
        B->>M: mios_actuator_command
        M->>R: joint torques (FCI)
    end
    P->>B: task finished (Termination)
    B->>M: switch_controller: deactivate mios_effort_controller
    P-->>C: task result
```

If the robot reports an error during a task, Core calls Franka's error
recovery through Control and re-enables the hardware component; the next task
activates the controller again.

## Connection between Control and Core

The two images are connected in two ways: at **build time** Core is compiled
against ROS packages taken from the Control image, and at **run time** they
exchange ROS 2 messages.

### Build time

```mermaid
flowchart TB
    subgraph src["Repository"]
        ws["ros2_ws/src<br/>mios_msgs, mios_ros2_control, mios_ros2_runtime"]
        hdr["Contract headers from src/<br/>mios/control/*, robot_backend.hpp, types.hpp"]
        core_src["src/, include/, cmake/<br/>CMakeLists.txt, conanfile.txt"]
        ml["ml_service/, python/"]
    end

    subgraph control["Control image"]
        up["libfranka 0.21.1, patched franka_ros2,<br/>patched ros2_control 4.47.0"]
        install["/ws/install<br/>(colcon overlay)"]
        up --> install
    end

    subgraph core["Core image"]
        install2["/ws/install (copied)"]
        mios["/opt/mios/install<br/>mios_ros2_core_runtime"]
        install2 --> mios
    end

    mlsimg["MLS image"]

    ws --> install
    hdr --> install
    install == "COPY --from Control" ==> install2
    core_src --> mios
    ml --> mlsimg
```

- Control builds the whole ROS workspace, including `mios_msgs` (message
  types) and `mios_ros2_runtime` (Core's ROS adapter). `mios_ros2_runtime`
  needs a few Core headers, so the Control build copies exactly those headers
  from `src/`.
- Core copies only `/ws/install` out of the Control image and links
  `mios_ros2_core_runtime` against it. It does not inherit the Control image's
  filesystem and contains no libfranka.
- Because of this, **Control must be built first**, and a Core image must be
  used with the Control image it was built from (or one with the same message
  definitions). `docker buildx bake` and `docker compose build` handle the
  order for you.
- MLS is independent of both.

### Run time

Core and Control are separate ROS 2 processes in the same `ROS_DOMAIN_ID`.
They must share the host's network and IPC namespaces (`network_mode: host` /
`ipc: host` in Compose, `hostNetwork` / `hostIPC` in Kubernetes) so Fast DDS
can discover the other side and use shared memory for the 1 kHz state stream.

| Direction | Name | Kind | Purpose |
|---|---|---|---|
| Control → Core | `/franka_robot_state_broadcaster/robot_state` | topic | Full robot state; each message triggers one Core control cycle |
| Control → Core | `/mios_robot_model_broadcaster/robot_model` | topic | Mass, Coriolis, gravity, Jacobians |
| Control → Core | `/franka_gripper/joint_states` | topic | Gripper width (best effort; never blocks arm control) |
| Core → Control | `/mios_effort_controller/mios_actuator_command` | topic | High-level arm command (`mios_msgs/msg/MiosActuatorCommand`) |
| Core → Control | `/controller_manager/list_controllers`, `switch_controller`, `set_hardware_component_state` | services | Enable the arm for a task, disable it afterwards, recover |
| Core → Control | `/franka_gripper/grasp`, `move`, `homing`, `stop` | actions / service | Gripper |
| Core → Control | `/service_server/set_load`, `set_tcp_frame`, `set_joint_stiffness`, … | services | Robot parameters from MIOS memory |
| Core → Control | `/action_server/error_recovery` | action | Clear a Franka error |

Topic names, message types and the Portal methods MLS may use are fixed in
[contracts/core-contract.json](contracts/core-contract.json).

## Which files belong to which image

| Path | Image | Contents |
|---|---|---|
| `ros2_ws/src/mios_ros2_control/` | Control | The `ros2_control` controllers (`MiosEffortController`, model broadcaster, …) and `config/mios_controllers.yaml` |
| `docker/control/` | Control | Dockerfile, `start_control.sh`, `prepare_controllers.sh`, readiness check, patches for `franka_ros2` and `ros2_control` |
| `docker/host/`, `tools/pin_franka_nic_irq.sh` | Robot PC | NIC interrupt pinning installed on the host itself, not in an image |
| `ros2_ws/src/mios_msgs/` | Control and Core | Message types. Built in Control, copied into Core |
| `ros2_ws/src/mios_ros2_runtime/` | Control and Core | Core's ROS adapter (`Ros2CoreRobotBackend`, controller session, gripper, parameter and recovery clients). Built in Control, copied into and used by Core |
| `src/utils/include/mios/control/`, `src/core/include/mios/core/robot_backend.hpp`, `src/utils/include/mios/utils/types.hpp` | Control and Core | Contract headers: Core's sources, also copied into the Control build so `mios_ros2_runtime` compiles |
| `src/` (`core`, `task`, `skill`, `libraries`, `controller_pipeline`, `safety`, `memory`, `portal`, `interface`, `utils`, `plugins`, …) | Core | The MIOS Core itself |
| `src/ros2_core_runtime/` | Core | `mios_ros2_core_runtime`, the executable that starts Core with the ROS backend |
| `include/`, `cmake/`, `CMakeLists.txt`, `conanfile.txt` | Core | Core build system and third-party dependencies (Conan) |
| `docker/core/` | Core | Dockerfile, `start_core.sh`, readiness check |
| `docker/common/` | Control and Core | `entrypoint.sh` (ROS environment) and `runtime_lib.sh` (CPU pinning, waiting for ports) |
| `ml_service/` | MLS | The learning service |
| `python/mios_examples.py`, `python/taxonomy/default_contexts/` | MLS | Task helpers and default skill parameters used by the learning service |
| `docker/ml_service/` | MLS | Dockerfile and `mls_runtime.py` (start, probe, stop) |
| `python/` (rest) | none | Client-side examples, GUI and utilities that call the Portal |
| `docker/compose.yml`, `docker/docker-bake.hcl`, `docker/k8s/` | deployment | How the three images are built and run together |
| `tools/`, `contracts/`, `docs/` | none | Host interrupt pinning script and tests of the start scripts, the interface contract, notes on the planned repository split |

## Run the three images

### Before you start

- A PC with a real-time kernel, directly connected to the robot. FCI must be
  activated in Franka Desk and the brakes released.
- The robot must answer on the FCI port: `nc -vz -w 3 <robot-ip> 1337`.
- MongoDB reachable on `localhost:27017` of that PC. Core and MLS both use it.
  Compose does not start one; for Kubernetes see `docker/k8s/mongo.yml`.
- CPU numbers match the PC. The controller manager is pinned to CPU 6
  (`cpu_affinity` in `mios_controllers.yaml`); all other threads are kept off
  that CPU with `MIOS_CONTROL_WORKER_CPUS` and `MIOS_NONRT_CPUS`.
- The checkout directory must be named `mios`, because the Control and Core
  builds use the parent directory as build context.

### libfranka version and Ubuntu package

Control pins **libfranka 0.21.1** using
`libfranka_0.21.1_noble_amd64.deb`, with SHA-256 verification. This matches
the image's **Ubuntu 24.04 (Noble) / ROS 2 Jazzy** base. The
`libfranka_0.21.1_jammy_amd64.deb` package targets Ubuntu 22.04 and depends on
`libfmt.so.8`; the Noble build uses `libfmt.so.9`.

### Build Control directly with Docker

From the repository root (the checkout directory must be named `mios`):

```bash
docker build -f docker/control/Dockerfile -t xxx/ros2-control:latest ..
docker build -f docker/core/Dockerfile -t xxx/ros2-core:latest \
  --build-arg MIOS_CONTROL_IMAGE=xxx/ros2-control:latest ..
docker build -f docker/ml_service/Dockerfile -t xxx/mls:latest .
```

To build all three images together without naming the Control image at all,
use bake. Core then takes its ROS overlay from the Control build of the same
run:

```bash
TAG=latest docker buildx bake -f docker/docker-bake.hcl --allow=fs.read=..
```

`REPO` (default `janine86`) and `TAG` (default `latest`) set the image names
(`ros2-control`, `ros2-core`, `mls`);
add `--push` to push them. `docker compose ... build ros2_core` links the two
builds the same way.

Both Dockerfiles are multi-stage. The default target is a slim `runtime`
stage without compilers, sources or build trees; the `build` stage keeps them.
Core copies `/ws/install` out of the Control image, so build Control first and
pass its tag as `MIOS_CONTROL_IMAGE`.

Useful build arguments for Control:

- `--build-arg MIOS_BUILD_JOBS=4` limits make to four jobs when the Docker
  daemon has little memory (default: all CPUs).
- `--target build --build-arg MIOS_BUILD_TESTING=ON` produces an image with the
  controller-manager and MIOS test binaries in `/ws/build`.

Compiler output is kept in a BuildKit ccache mount, so a rebuild after a
source change recompiles only what changed.

The final `..` selects the repository's parent as the build context. Control's
Dockerfile uses `COPY mios/...` paths relative to that context. Using `.` here
causes `COPY` checksum or "not found" errors even when the files exist in the
checkout.
Core also requires the parent context (`..`). 

### Build and start with Compose

```bash
docker compose -f docker/compose.yml build ros2_control
docker compose -f docker/compose.yml build ros2_core mls
docker compose -f docker/compose.yml up -d
docker compose -f docker/compose.yml logs -f ros2_control
```

### Deploy on Kubernetes
`docker/k8s-arms/mios-ros2-l.yml` and `mios-ros2-r.yml` each hold one arm
completely: its settings (ConfigMap), the runtime Pod and the Service. They do
not use kustomize; the image names and tags are written in the file.

if this is the first time you start the pod or you fond an "[ERROR] [FrankaHardwareInterface]: 
libfranka: UDP receive: Timeout" error in control. please login the PC server or run a debug pod 
with host amounted like [debug.yml](docker/k8s/debug.yml) and then run the following cmd on the PC or the pod.
set the "ROBOT_IP" and "MIOS_CONTROL_RT_CPU" the same as your yml file.
```bash
sudo ROBOT_IP=192.168.4.100 MIOS_CONTROL_RT_CPU=7 tools/pin_franka_nic_irq.sh

```

```bash
kubectl apply -f docker/k8s-arms/mios-ros2-l.yml
kubectl apply -f docker/k8s-arms/mios-ros2-r.yml
```

Both arms run in the namespace `nuc3` on the host network, so they reach the
shared MongoDB at `localhost` and their robots directly. Everything that is
bound on the PC must therefore differ between the two files:

| Setting | Left | Right |
|---|---|---|
| `ROBOT_IP` | this arm's robot | this arm's robot |
| `ROS_DOMAIN_ID` | 0 |
| `MIOS_CONTROL_RT_CPU` | 6 | 7 |
| Portal / RPC / UDP ports | 12000 / 12001 / 12002 | 12010 / 12011 / 12012 |
| Learning service ports | 8000, 8001 | 8010, 8011 |
| `MONGO_DB_NAME` | `mios_l` | `mios_r` |
| `MIOS_ROS_NAMESPACE` | miosl/nuc3 | miosl/nuc3 |

The table lists the ports each arm binds on the PC. Inside the cluster both
arms are reached on the same ports through their Services:
`mios-ros2-l.nuc3:12000` and `mios-ros2-r.nuc3:12000` (learning service:
`:8000`). The right arm's Service forwards 12000-12002 and 8000-8001 to
12010-12012 and 8010-8011. It also carries 12010-12012 and 8010-8011
themselves: the learning service reaches Core at `<agent name>:MIOS_WS_PORT`,
with the agent name the client passed (`mios-ros2-r.nuc3`), so that name must
answer on the arm's real Portal port too. A client that connects to the PC's
own address must use the ports from the table.

The ports appear twice in each file: as `MIOS_*_PORT` settings and as
container ports (and Service `targetPort`s). Keep them equal.
`MIOS_CONTROL_WORKER_CPUS` and
`MIOS_NONRT_CPUS` are the same in both files and leave out both controller
CPUs and their sibling threads (`lscpu -e`).

The ConfigMap has a fixed name, so after changing a setting restart the arm:
`kubectl rollout restart -n nuc3 deploy/mios-ros2-l`.

On the PC itself, pin the interrupts of each robot's network card to that
arm's controller CPU (`docker/host`, one service instance per robot with its
own `ROBOT_IP` and `MIOS_CONTROL_CPU`).

The `ROS_DOMAIN_ID` specifies a domain for the robots, the robots in the same
domain can talk to each other. and the `MIOS_ROS_NAMESPACE` prefixes added to 
node names, topics, services, and actions to isolate components and prevent 
naming collisions. so we asign different namespaces to different robots. 
**Tips** 
namespace must not contain characters other than alphanumerics, '_', or '/'

### Show the live robot state of one arm in the terminal.

Subscribes to /franka_robot_state_broadcaster/robot_state and redraws a short
summary a few times per second. It only listens; it never commands the robot.

The arm is chosen with ROS_DOMAIN_ID (both are 0, so they can communicate with 
each other) and MIOS_ROS_NAMESPACE (two-arm setup: miosl/nuc3, miosr/nuc3):
1. install needed packeges:
```bash
sudo apt update && sudo apt install -y ros-jazzy-ros-base python3-colcon-common-extensions git
sudo apt install -y python3-empy python3-catkin-pkg python3-lark python3-numpy 
 ```
 2. download franka_ros2 and build the version
 ```bash
 mkdir -p ~/franka_ws/src/franka_ros2 && cd ~/franka_ws/src/franka_ros2 && git init -q && git fetch --depth 1 https://github.com/frankarobotics/franka_ros2.git ee1b79b77e473751852b4f884d1f7ce86041dfff && git checkout -q FETCH_HEAD
 cd ~/franka_ws && source /opt/ros/jazzy/setup.bash && colcon build --packages-select franka_msgs
 ```
3. download and run the python/examples/robot_state_monitor.py for both arms.
```bash
  source ~/franka_ws/install/setup.bash && ROS_DOMAIN_ID=0 ROS_STATIC_PEERS=10.180.68.124 python3 robot_state_monitor.py --namespace miosl/nuc3
  source ~/franka_ws/install/setup.bash && ROS_DOMAIN_ID=0 ROS_STATIC_PEERS=10.180.68.124 python3 robot_state_monitor.py --namespace miosr/nuc3
```
the relationshop of the ROS_STATIC_PEERS(the server IP)and namespace are:
ROS_STATIC_PEERS  | namesapce
10.180.68.124     | miosl/nuc3
10.180.68.124     | miosr/nuc3
10.180.68.123     | miosl/nuc2   
10.180.68.123     | miosr/nuc2
10.180.68.122     | miosl/nuc1
10.180.68.122     | miosr/nuc1

Needs ROS 2 Jazzy with franka_msgs, for example inside the Control image.

### Learning results of each trial

The learning service publishes the result of every trial on
`/<MIOS_ROS_NAMESPACE>/ml_result`, for example `/miosl/nuc3/ml_result`. The
type is `std_msgs/msg/String`; the data is one JSON object per trial, the same
data the learning service stores for the trial in MongoDB:

```json
{"trial_count": 3, "theta": {...}, "q_metric": {...}, "t_0": 1797487336.71, "t_1": 1797487345.02, "t_delta": 8.31, "agent": "miosl.nuc3", "external": false}
```

`t_0` and `t_1` are the start and end of the trial in Unix time (seconds),
`t_delta` its duration. Infinity and NaN values are sent as `null`.

The topic is reliable and keeps the last 100 results for subscribers that join
late. Read it from another PC (only ROS 2 Jazzy is needed):

```bash
source /opt/ros/jazzy/setup.bash && ROS_DOMAIN_ID=0 ROS_STATIC_PEERS=10.180.68.124 ros2 topic echo --qos-durability transient_local --qos-reliability reliable /miosl/nuc3/ml_result
```

Set `MIOS_PUBLISH_ML_RESULT=false` in the arm's ConfigMap to turn it off.

`python/examples/ml_result_monitor.py` prints each result as one JSON object
per line, without the ROS message wrapper (`ros2 topic echo` always shows it
as `data: '...'`), so the output can go to jq or a `.jsonl` file. `--pretty`
indents it. It needs only ROS 2 Jazzy, no franka_msgs:

```bash
source /opt/ros/jazzy/setup.bash && ROS_DOMAIN_ID=0 python3 python/examples/ml_result_monitor.py --namespace miosr/nuc3 --robot-pc 10.180.68.124
```

## Further reading

- [ros2_ws/src/mios_ros2_control/README.md](ros2_ws/src/mios_ros2_control/README.md): the controllers, their modes and safety gates
- [ros2_ws/src/mios_ros2_runtime/README.md](ros2_ws/src/mios_ros2_runtime/README.md): Core's ROS adapter