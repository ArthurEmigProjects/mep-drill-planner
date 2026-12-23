"""One exported storey: world SDF, target file, and the mast drill."""

from launch import LaunchDescription
from launch.actions import DeclareLaunchArgument, IncludeLaunchDescription, SetEnvironmentVariable
from launch.conditions import IfCondition, UnlessCondition
from launch.launch_description_sources import PythonLaunchDescriptionSource
from launch.substitutions import LaunchConfiguration, PathJoinSubstitution, PythonExpression
from launch_ros.actions import Node
from launch_ros.substitutions import FindPackageShare


def generate_launch_description():
    description_share = FindPackageShare("mep_drill_description")
    gazebo_share = FindPackageShare("mep_drill_gazebo")
    model = PathJoinSubstitution([description_share, "models", "mast_drill", "model.sdf"])
    bridge = PathJoinSubstitution([gazebo_share, "config", "bridge.yaml"])
    gui = LaunchConfiguration("gui")
    world = LaunchConfiguration("world")
    world_name = LaunchConfiguration("world_name")
    targets = LaunchConfiguration("targets")
    report = LaunchConfiguration("report")
    spawn_x = LaunchConfiguration("spawn_x")
    spawn_y = LaunchConfiguration("spawn_y")
    max_targets = LaunchConfiguration("max_targets")
    mode = LaunchConfiguration("mode")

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
            DeclareLaunchArgument("gui", default_value="false"),
            DeclareLaunchArgument("world"),
            DeclareLaunchArgument("world_name", default_value="level_1"),
            DeclareLaunchArgument("targets"),
            DeclareLaunchArgument("report", default_value="examples/out/storey-gazebo-report.json"),
            DeclareLaunchArgument("spawn_x", default_value="1.36"),
            DeclareLaunchArgument("spawn_y", default_value="16.96"),
            DeclareLaunchArgument("max_targets", default_value="0"),
            DeclareLaunchArgument("mode", default_value="visit"),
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
                    world_name,
                    "-file",
                    model,
                    "-name",
                    "mast_drill",
                    "-x",
                    spawn_x,
                    "-y",
                    spawn_y,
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
                        "world_name": world_name,
                        "mode": mode,
                        "max_targets": max_targets,
                        "spawn_x": spawn_x,
                        "spawn_y": spawn_y,
                    }
                ],
                output="screen",
            ),
        ]
    )
