from setuptools import setup

package_name = "mep_drill_mission"

setup(
    name=package_name,
    version="0.1.0",
    packages=[package_name],
    data_files=[
        ("share/ament_index/resource_index/packages", ["resource/" + package_name]),
        ("share/" + package_name, ["package.xml"]),
    ],
    install_requires=["setuptools"],
    zip_safe=True,
    maintainer="mep-drill-planner",
    maintainer_email="dev@example.com",
    description="Soffit-drill mission sequencer",
    license="MIT",
    entry_points={
        "console_scripts": [
            "mission_node = mep_drill_mission.mission_node:main",
        ],
    },
)
