"""Concrete bay: five soffit holes, mast drill, optional GUI."""

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription, SetEnvironmentVariable
from launch.conditions import IfCondition, UnlessCondition
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution, PythonExpression
from launch_ros.actions import Node
from launch_ros.substitutions import FindPackageShare


def generate_launch_description():
    gazebo_share = FindPackageShare("mep_drill_gazebo")
    description_share = FindPackageShare("mep_drill_description")
    world = PathJoinSubstitution([gazebo_share, "worlds", "concrete_bay.sdf"])
    model = PathJoinSubstitution([description_share, "models", "mast_drill", "model.sdf"])
    targets = PathJoinSubstitution([gazebo_share, "config", "concrete_bay_targets.json"])
    bridge = PathJoinSubstitution([gazebo_share, "config", "bridge.yaml"])
    gui = LaunchConfiguration("gui")
    report = LaunchConfiguration("report")
    max_targets = LaunchConfiguration("max_targets")

    gz_gui = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            PathJoinSubstitution([FindPackageShare("ros_gz_sim"), "launch", "gz_sim.launch.py"])
        ),
        launch_arguments={"gz_args": PythonExpression(["'", world, " -r'"])}.items(),
        condition=IfCondition(gui),
    )
    gz_headless = IncludeLaunchDescription(
        PythonLaunchDescriptionSource(
            PathJoinSubstitution([FindPackageShare("ros_gz_sim"), "launch", "gz_sim.launch.py"])
        ),
        launch_arguments={"gz_args": PythonExpression(["'", world, " -s -r'"])}.items(),
        condition=UnlessCondition(gui),
    )

    return LaunchDescription(
        [
            DeclareLaunchArgument("gui", default_value="true"),
            DeclareLaunchArgument("report", default_value="examples/out/concrete-bay-gazebo-report.json"),
            DeclareLaunchArgument("max_targets", default_value="0"),
            SetEnvironmentVariable(
                "GZ_SIM_RESOURCE_PATH",
                PathJoinSubstitution([description_share, "models"]),
            ),
            gz_gui,
            gz_headless,
            Node(
                package="ros_gz_sim",
                executable="create",
                arguments=[
                    "-world",
                    "concrete_bay",
                    "-file",
                    model,
                    "-name",
                    "mast_drill",
                    "-x",
                    "1.2",
                    "-y",
                    "1.2",
                    "-z",
                    "0.02",
                ],
                output="screen",
            ),
            Node(
                package="ros_gz_bridge",
                executable="parameter_bridge",
                parameters=[{"config_file": bridge, "use_sim_time": True}],
                output="screen",
            ),
            Node(
                package="mep_drill_mission",
                executable="mission_node",
                parameters=[
                    {
                        "use_sim_time": True,
                        "targets_file": targets,
                        "report_file": report,
                        "world_name": "concrete_bay",
                        "mode": "drill",
                        "max_targets": max_targets,
                        "spawn_x": 1.2,
                        "spawn_y": 1.2,
                    }
                ],
                output="screen",
            ),
        ]
    )
