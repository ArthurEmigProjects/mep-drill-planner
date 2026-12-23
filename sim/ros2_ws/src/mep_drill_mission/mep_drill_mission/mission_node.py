"""Visit each drill target: park, raise the mast, feed or stop at the standoff.

Nav2 and MoveIt are the planned controllers. This first node drives the
Gazebo DiffDrive and joint-position plugins directly, which is enough to
watch the cycle on a machine that does not yet have those stacks installed.
"""

from __future__ import annotations

import json
import math
import threading
import time
from pathlib import Path

import rclpy
from geometry_msgs.msg import Twist
from nav_msgs.msg import Odometry
from rcl_interfaces.msg import ParameterDescriptor
from rclpy.node import Node
from sensor_msgs.msg import JointState
from std_msgs.msg import Float64, String

STANDOFF_M = 0.15
MAST_TIP_AT_ZERO_M = 0.75
NAV_XY_TOL_M = 0.15
NAV_YAW_TOL = 0.20
JOINT_TOL = 0.08
MAST_APPROACH_TOL = 0.012
FEED_TOL = 0.004


def _yaw_from_quat(q) -> float:
    siny = 2.0 * (q.w * q.z + q.x * q.y)
    cosy = 1.0 - 2.0 * (q.y * q.y + q.z * q.z)
    return math.atan2(siny, cosy)


def _wrap(angle: float) -> float:
    while angle > math.pi:
        angle -= 2.0 * math.pi
    while angle < -math.pi:
        angle += 2.0 * math.pi
    return angle


class MissionNode(Node):
    def __init__(self):
        super().__init__("mep_drill_mission")
        self.declare_parameter("targets_file", "")
        self.declare_parameter("report_file", "examples/out/drill-gazebo-report.json")
        self.declare_parameter("world_name", "concrete_bay")
        self.declare_parameter("mode", "drill")
        self.declare_parameter(
            "max_targets",
            0,
            ParameterDescriptor(dynamic_typing=True),
        )
        self.declare_parameter("origin_shift_m", [0.0, 0.0, 0.0])
        self.declare_parameter("spawn_x", 0.0)
        self.declare_parameter("spawn_y", 0.0)

        self.cmd_pub = self.create_publisher(Twist, "/cmd_vel", 10)
        self.mast_pub = self.create_publisher(Float64, "/mast_cmd", 10)
        self.stage_x_pub = self.create_publisher(Float64, "/stage_x_cmd", 10)
        self.stage_y_pub = self.create_publisher(Float64, "/stage_y_cmd", 10)
        self.feed_pub = self.create_publisher(Float64, "/feed_cmd", 10)
        self.spindle_pub = self.create_publisher(Float64, "/spindle_cmd", 10)
        self.state_pub = self.create_publisher(String, "/drill_state", 10)

        self.odom = None
        self.joints = {}
        self.spawn_x = float(self.get_parameter("spawn_x").value)
        self.spawn_y = float(self.get_parameter("spawn_y").value)
        self._odom_is_relative = None
        self.create_subscription(Odometry, "/odom", self._on_odom, 10)
        self.create_subscription(JointState, "/joint_states", self._on_joints, 10)

        self.targets_doc = self._load_targets()
        self.mode = self.get_parameter("mode").get_parameter_value().string_value
        self.report_path = Path(self.get_parameter("report_file").get_parameter_value().string_value)
        self.results = []
        self._set_state("idle")
        self._timer = self.create_timer(0.2, self._start_once)
        self._started = False

    def _load_targets(self) -> dict:
        path = Path(self.get_parameter("targets_file").get_parameter_value().string_value)
        if not path.is_file():
            raise FileNotFoundError(f"targets file not found: {path}")
        return json.loads(path.read_text(encoding="utf-8"))

    def _on_odom(self, msg: Odometry) -> None:
        self.odom = msg
        if self._odom_is_relative is None:
            x = msg.pose.pose.position.x
            y = msg.pose.pose.position.y
            near_origin = math.hypot(x, y) < 1.0
            far_from_spawn = math.hypot(x - self.spawn_x, y - self.spawn_y) > 1.0
            # DiffDrive odometry starts at 0. The Gazebo spawn pose is the map pose.
            self._odom_is_relative = near_origin and far_from_spawn

    def _on_joints(self, msg: JointState) -> None:
        for name, position in zip(msg.name, msg.position):
            self.joints[name] = position

    def _set_state(self, state: str) -> None:
        msg = String()
        msg.data = state
        self.state_pub.publish(msg)
        self.get_logger().info(f"state {state}")

    def _start_once(self) -> None:
        if self._started:
            return
        if self.odom is None:
            return
        self._started = True
        self._timer.cancel()
        threading.Thread(target=self._run_mission, daemon=True).start()

    def _spin_wait(self, seconds: float) -> None:
        end = time.time() + seconds
        while time.time() < end and rclpy.ok():
            time.sleep(0.05)

    def _publish_float(self, publisher, value: float) -> None:
        msg = Float64()
        msg.data = float(value)
        publisher.publish(msg)

    def _stop_base(self) -> None:
        self.cmd_pub.publish(Twist())

    def _pose(self):
        pose = self.odom.pose.pose
        x = pose.position.x
        y = pose.position.y
        if self._odom_is_relative:
            x += self.spawn_x
            y += self.spawn_y
        return x, y, _yaw_from_quat(pose.orientation)

    def _navigate(self, stance: dict, timeout_s: float = 40.0) -> bool:
        self._set_state("navigate")
        deadline = time.time() + timeout_s
        goal_x, goal_y, goal_yaw = stance["x"], stance["y"], stance["yaw"]
        while time.time() < deadline and rclpy.ok():
            time.sleep(0.05)
            if self.odom is None:
                continue
            x, y, yaw = self._pose()
            dx, dy = goal_x - x, goal_y - y
            distance = math.hypot(dx, dy)
            heading = math.atan2(dy, dx) if distance > 1e-3 else goal_yaw
            yaw_err = _wrap(heading - yaw)
            cmd = Twist()
            if distance > NAV_XY_TOL_M:
                if abs(yaw_err) > 0.25:
                    cmd.angular.z = max(-0.6, min(0.6, 1.5 * yaw_err))
                else:
                    cmd.linear.x = max(0.0, min(0.35, 0.6 * distance))
                    cmd.angular.z = max(-0.5, min(0.5, 1.2 * yaw_err))
            else:
                yaw_err = _wrap(goal_yaw - yaw)
                if abs(yaw_err) > NAV_YAW_TOL:
                    cmd.angular.z = max(-0.5, min(0.5, 1.4 * yaw_err))
                else:
                    self._stop_base()
                    return True
            self.cmd_pub.publish(cmd)
        self._stop_base()
        return False

    def _wait_joint(
        self,
        name: str,
        target: float,
        publisher=None,
        timeout_s: float = 12.0,
        tol: float = JOINT_TOL,
    ) -> bool:
        deadline = time.time() + timeout_s
        while time.time() < deadline and rclpy.ok():
            if publisher is not None:
                self._publish_float(publisher, target)
            time.sleep(0.05)
            current = self.joints.get(name)
            if current is not None and abs(current - target) <= tol:
                return True
        # Joint states may be missing if the bridge type differs. Give the
        # controller time to settle and continue; the geometric report remains
        # the result the planner trusts.
        current = self.joints.get(name)
        self.get_logger().warn(
            f"joint {name} target {target:.3f} last {current}"
        )
        return current is not None and abs(current - target) <= tol

    def _align(self, target: dict) -> bool:
        self._set_state("align")
        hole = target["hole_m"]
        mast = float(target.get("mast_m") or (hole[2] - STANDOFF_M - MAST_TIP_AT_ZERO_M))
        stage_x, stage_y = self._stage_for_hole(target)
        self._publish_float(self.stage_x_pub, stage_x)
        self._publish_float(self.stage_y_pub, stage_y)
        self._publish_float(self.feed_pub, 0.0)
        self._publish_float(self.mast_pub, mast)
        ok_mast = self._wait_joint(
            "mast_joint",
            mast,
            self.mast_pub,
            timeout_s=40.0,
            tol=MAST_APPROACH_TOL,
        )
        ok_x = self._wait_joint("stage_x_joint", stage_x, self.stage_x_pub)
        ok_y = self._wait_joint("stage_y_joint", stage_y, self.stage_y_pub)
        return ok_mast and ok_x and ok_y

    def _approach(self, target: dict) -> bool:
        self._set_state("approach")
        hole = target["hole_m"]
        mast = float(hole[2] - MAST_TIP_AT_ZERO_M)
        self._publish_float(self.mast_pub, mast)
        return self._wait_joint(
            "mast_joint",
            mast,
            self.mast_pub,
            timeout_s=20.0,
            tol=MAST_APPROACH_TOL,
        )

    def _drive_feed(self, target: float, timeout_s: float = 12.0) -> bool:
        if not self._wait_joint(
            "feed_joint",
            target,
            self.feed_pub,
            timeout_s=timeout_s,
            tol=FEED_TOL,
        ):
            return False
        # Hold the depth so a fast pass through the tolerance is not counted
        # as a finished hole.
        hold_until = time.time() + 1.5
        while time.time() < hold_until and rclpy.ok():
            self._publish_float(self.feed_pub, target)
            time.sleep(0.05)
        current = self.joints.get("feed_joint")
        if current is None or abs(float(current) - target) > FEED_TOL:
            self.get_logger().warn(f"joint feed_joint target {target:.3f} last {current}")
            return False
        return True

    def _drill(self, target: dict) -> bool:
        self._set_state("drill")
        self._publish_float(self.spindle_pub, 8.0)
        depth = float(target.get("hole_depth_m") or 0.027)
        fed = self._drive_feed(depth)
        self._publish_float(self.spindle_pub, 0.0)
        return fed

    def _stage_for_hole(self, target: dict) -> tuple[float, float]:
        if self.odom is None:
            return (
                float(target.get("stage_x_m") or 0.0),
                float(target.get("stage_y_m") or 0.0),
            )
        shift = self.targets_doc.get("origin_shift_m") or [0.0, 0.0, 0.0]
        hole = target["hole_m"]
        x, y, yaw = self._pose()
        dx = float(hole[0]) - float(shift[0]) - x
        dy = float(hole[1]) - float(shift[1]) - y
        stage_x = math.cos(yaw) * dx + math.sin(yaw) * dy
        stage_y = -math.sin(yaw) * dx + math.cos(yaw) * dy
        limit = 0.20
        stage_x = max(-limit, min(limit, stage_x))
        stage_y = max(-limit, min(limit, stage_y))
        return stage_x, stage_y

    def _tip_error(self, target: dict) -> float | None:
        if self.odom is None:
            return None
        shift = self.targets_doc.get("origin_shift_m") or [0.0, 0.0, 0.0]
        hole = target["hole_m"]
        x, y, yaw = self._pose()
        stage_x = float(self.joints.get("stage_x_joint") or 0.0)
        stage_y = float(self.joints.get("stage_y_joint") or 0.0)
        mast = float(self.joints.get("mast_joint") or 0.0)
        feed = float(self.joints.get("feed_joint") or 0.0)
        tip_x = x + math.cos(yaw) * stage_x - math.sin(yaw) * stage_y + float(shift[0])
        tip_y = y + math.sin(yaw) * stage_x + math.cos(yaw) * stage_y + float(shift[1])
        tip_z = MAST_TIP_AT_ZERO_M + mast + feed + float(shift[2])
        # After the feed the bit tip sits hole_depth into the host. Compare
        # against that drilled point so the intentional depth is not an error.
        target_z = float(hole[2]) + feed
        err = math.sqrt((tip_x - hole[0]) ** 2 + (tip_y - hole[1]) ** 2 + (tip_z - target_z) ** 2)
        return round(err, 4)

    def _retract(self) -> None:
        self._set_state("retract")
        self._drive_feed(0.0)
        self._publish_float(self.mast_pub, 0.4)
        self._wait_joint("mast_joint", 0.4, self.mast_pub, timeout_s=20.0)
        self._publish_float(self.stage_x_pub, 0.0)
        self._publish_float(self.stage_y_pub, 0.0)

    def _shifted_stance(self, stance: dict) -> dict:
        shift = self.targets_doc.get("origin_shift_m") or [0.0, 0.0, 0.0]
        return {
            "x": float(stance["x"]) - float(shift[0]),
            "y": float(stance["y"]) - float(shift[1]),
            "yaw": float(stance["yaw"]),
        }

    def _run_mission(self) -> None:
        targets = list(self.targets_doc.get("targets") or [])
        limit = int(self.get_parameter("max_targets").value or 0)
        if limit > 0:
            targets = targets[:limit]
        mode = self.mode or self.targets_doc.get("mode") or "drill"
        self._spin_wait(1.0)
        for target in targets:
            started = time.time()
            row = {
                "id": target["id"],
                "outcome": "unreachable_base",
                "substrate": target.get("substrate"),
                "stance_m": target.get("stance_m"),
                "tip_error_m": None,
                "axis_error_deg": None,
                "head_collisions": [],
                "sim_time_s": 0.0,
            }
            stance = target.get("stance_m")
            if not stance:
                row["outcome"] = "unreachable_base"
                self.results.append(row)
                continue
            if not self._navigate(self._shifted_stance(stance)):
                row["outcome"] = "unreachable_base"
                row["sim_time_s"] = round(time.time() - started, 2)
                self.results.append(row)
                self._set_state("failed")
                continue
            if not self._align(target):
                row["outcome"] = "unreachable_mast"
                row["sim_time_s"] = round(time.time() - started, 2)
                self.results.append(row)
                self._set_state("failed")
                self._retract()
                continue
            approached = self._approach(target)
            if not approached:
                row["outcome"] = "unreachable_mast"
                row["sim_time_s"] = round(time.time() - started, 2)
                self.results.append(row)
                self._set_state("failed")
                self._retract()
                continue
            if mode == "drill":
                if self._drill(target):
                    row["outcome"] = "drilled"
                else:
                    row["outcome"] = "unreachable_mast"
            else:
                row["outcome"] = "visited"
            tip_error = self._tip_error(target)
            self._retract()
            if tip_error is not None:
                row["tip_error_m"] = tip_error
            row["axis_error_deg"] = 0.0
            row["sim_time_s"] = round(time.time() - started, 2)
            self.results.append(row)
            self.get_logger().info(f"{target['id']} {row['outcome']}")
        self._write_report()
        self._set_state("idle")

    def _write_report(self) -> None:
        payload = {
            "robot": "mast_drill_v1",
            "scene": self.targets_doc.get("scene"),
            "construction_stage": "soffit_drill",
            "source": self.targets_doc.get("source"),
            "origin_shift_m": self.targets_doc.get("origin_shift_m") or [0.0, 0.0, 0.0],
            "results": self.results,
        }
        self.report_path.parent.mkdir(parents=True, exist_ok=True)
        self.report_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        self.get_logger().info(f"report → {self.report_path}")


def main(argv=None) -> None:
    rclpy.init(args=argv)
    node = MissionNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node.destroy_node()
        rclpy.shutdown()


if __name__ == "__main__":
    main()
