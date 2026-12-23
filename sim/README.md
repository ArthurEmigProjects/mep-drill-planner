# Soffit-drill simulation

The planner decides where a hanger can go in the finished building. Drilling happens earlier, on the bare structure: ducts and false ceilings are not installed yet. This folder is the ROS 2 / Gazebo side of that stage. The geometric score lives in the planner virtualenv and does not need Gazebo.

The design is [strategy/simulate_overhead_drilling.md](../strategy/simulate_overhead_drilling.md). Machine setup is [strategy/gazebo_ros2_on_this_machine.md](../strategy/gazebo_ros2_on_this_machine.md).

Two shells. The planner shell has `.venv` active. The simulation shell has Jazzy sourced and does not activate `.venv`. They meet in `examples/out/`.

## What is here

| Path | Role |
| --- | --- |
| `src/sim_scene.py` | Structure from the architecture IFC, host ray, stance, head sweep, target file, geometric report, SDF world, floor map |
| `tests/test_sim_scene.py` | Synthetic room, ignored duct and covering, concrete bay, architecture load |
| `sim/ros2_ws/src/mep_drill_description` | Mast drill SDF and URDF |
| `sim/ros2_ws/src/mep_drill_gazebo` | Concrete bay world, ROS–Gazebo bridge, launch files |
| `sim/ros2_ws/src/mep_drill_mission` | Sequencer: park, raise the mast, feed or stop at the standoff, write a report |

Nav2, MoveIt, and `ros2_control` are the planned controllers. They are not installed on this machine yet. The first Gazebo cycle drives the Harmonic DiffDrive and joint-position plugins from the Python sequencer, which the design note allows.

## Geometric score, no ROS

From the repo root, planner virtualenv active:

```bash
python -m src.sim_scene --scene concrete_bay \
  --out examples/out/concrete-bay-drill-targets.json \
  --report examples/out/concrete-bay-drill-report.json \
  --world examples/out/concrete-bay.sdf \
  --map examples/out/concrete-bay-map
```

Synthetic room, including the check that a duct and a covering do not change the drill-stage result:

```bash
python -m unittest tests.test_sim_scene
```

One duplex storey. Place hangers first, then export the drill scene from the architecture only:

```bash
python -m src.mounting_points examples/zenodo-duplex-ventilation.ifc \
  --obstacles examples/Architecture.ifc \
  --out examples/out/zenodo-duplex-ventilation-mounting-points.json

python -m src.sim_scene examples/out/zenodo-duplex-ventilation-mounting-points.json \
  --architecture examples/Architecture.ifc --storey "Level 1" --mode visit \
  --out examples/out/zenodo-duplex-vent-level-1-drill-targets.json \
  --report examples/out/zenodo-duplex-vent-level-1-drill-report.json \
  --world examples/out/zenodo-duplex-level-1.sdf \
  --map examples/out/zenodo-duplex-level-1-map
```

`--mode visit` stops at the standoff. `--mode drill` is the concrete-bay default. Unresolved planner clashes and wall mounts stay off the target list. `--include-clashes` scores those ids as well.

On the Zenodo duplex, ventilation hangers on Level 1 sit high enough for the 2 m ray to meet the timber joist soffit. Piping hangers on that storey sit near the floor, so most of those rays return `no_substrate`. That is the sample building, not a missing slab in the exporter.

## Build the ROS workspace

Gazebo Harmonic, `ros_gz`, and xacro are already on this machine. From a shell that has not activated `.venv`:

```bash
source /opt/ros/jazzy/setup.bash
cd /home/arthur-emig/GitHub/mep-drill-planner/sim/ros2_ws
colcon build --symlink-install
source install/setup.bash
```

## Watch the concrete bay

GUI, five holes:

```bash
source /opt/ros/jazzy/setup.bash
source /home/arthur-emig/GitHub/mep-drill-planner/sim/ros2_ws/install/setup.bash
cd /home/arthur-emig/GitHub/mep-drill-planner
ros2 launch mep_drill_gazebo concrete_bay.launch.py
```

Headless, one hole, useful as a smoke check:

```bash
ros2 launch mep_drill_gazebo concrete_bay.launch.py gui:=false max_targets:=1 \
  report:=examples/out/concrete-bay-gazebo-report.json
```

The mission publishes `/drill_state` (`idle`, `navigate`, `align`, `approach`, `drill`, `retract`, `failed`) and writes the report when the list is done. Align stops at the 150 mm standoff, approach brings the tip to the soffit, and drill feeds the bit to `hole_depth_m`. The hole is `drilled` only when that feed reaches depth. The head stays below the slab; the bit may enter it.

## One duplex storey in Gazebo

Export the world and targets with the planner commands above, then:

```bash
source /opt/ros/jazzy/setup.bash
source /home/arthur-emig/GitHub/mep-drill-planner/sim/ros2_ws/install/setup.bash
cd /home/arthur-emig/GitHub/mep-drill-planner
ros2 launch mep_drill_gazebo storey.launch.py \
  gui:=false \
  world:=/home/arthur-emig/GitHub/mep-drill-planner/examples/out/zenodo-duplex-level-1.sdf \
  world_name:=level_1 \
  targets:=/home/arthur-emig/GitHub/mep-drill-planner/examples/out/zenodo-duplex-vent-level-1-drill-targets.json \
  report:=/home/arthur-emig/GitHub/mep-drill-planner/examples/out/zenodo-duplex-level-1-gazebo-report.json \
  mode:=visit
```

`gui:=true` opens the Gazebo window. `max_targets:=3` keeps a first look short. The world is shifted so the storey sits near the origin; spawn defaults match that shifted frame.

## Outcomes

The geometric report and the Gazebo report use the same words: `drilled`, `visited`, `unreachable_base`, `unreachable_mast`, `blocked_by_head`, `no_substrate`, `skipped_clash`, `skipped_wall_mount`.

The planner trusts the geometric report. Gazebo is the check that the motion between those poses can be watched.
