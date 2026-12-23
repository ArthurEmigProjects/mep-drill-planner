"""Build a soffit-drill scene and score overhead holes without Gazebo.

The planner places hangers in the finished building. Drilling happens earlier:
the floor is open, the structural soffit is exposed, and the ducts and false
ceilings are not installed yet. This module reads the accepted hanger XY,
loads only the structure, finds the hole an upward ray would cut, and scores
whether a mast robot can stand, reach, and feed the bit.

The service IFCs are not collision geometry here. Coverings, ducts, and pipes
are ignored even if they are handed in as extra primitives.

Run from the repo root, with the planner virtualenv active:

    python -m src.sim_scene --scene concrete_bay --out examples/out/concrete-bay-drill-targets.json

    python -m src.sim_scene examples/out/zenodo-duplex-piping-mounting-points.json \\
        --architecture examples/Architecture.ifc --storey "Level 1" --mode visit \\
        --out examples/out/zenodo-duplex-level-1-drill-targets.json
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

from src.mounting_points import MAX_ROD_LENGTH_M, ROD_START_CLEARANCE_M

ROOT = Path(__file__).resolve().parents[1]

CONSTRUCTION_STAGE = "soffit_drill"
ROBOT_NAME = "mast_drill_v1"
HOLE_DEPTH_M = 0.027
BIT_DIAMETER_M = 0.010
BIT_LENGTH_M = 0.050
HEAD_XY_M = 0.16
HEAD_HEIGHT_M = 0.10
STANDOFF_M = 0.15
MAST_STROKE_M = 3.0
MAST_TIP_AT_ZERO_M = 0.75
FEED_STROKE_M = 0.040
STAGE_TRAVEL_M = 0.20
BASE_LENGTH_M = 1.0
BASE_WIDTH_M = 0.70
BASE_INFLATE_M = 0.05
BASE_BAND_Z_MIN_M = 0.05
BASE_BAND_Z_MAX_M = 1.20
HOST_CLEARANCE_ABOVE_FLOOR_M = 1.0
MAP_RESOLUTION_M = 0.05
RING_RADII_M = (0.0, 0.10, 0.18)
RING_ANGLES = 8
YAWS = (0.0, math.pi / 2.0, math.pi, 3.0 * math.pi / 2.0)

HOST_CATEGORIES = {"slab", "roof"}
BEAM_CATEGORIES = {"beam", "member", "column"}
STRUCTURE_CATEGORIES = HOST_CATEGORIES | BEAM_CATEGORIES | {"wall", "floor"}
IGNORED_CATEGORIES = {
    "covering",
    "ceiling",
    "duct",
    "pipe",
    "service",
    "fitting",
}

OUTCOMES = (
    "drilled",
    "visited",
    "unreachable_base",
    "unreachable_mast",
    "blocked_by_head",
    "no_substrate",
    "skipped_clash",
    "skipped_wall_mount",
)


def box_primitive(
    element_id: str,
    low,
    high,
    category: str,
    *,
    substrate: str = "unknown",
    name: str = "",
    ifc_class: str = "",
) -> dict:
    """Axis-aligned box in metres, IFC frame, Z-up."""
    return {
        "element_id": element_id,
        "shape": "box",
        "category": category,
        "min": (float(low[0]), float(low[1]), float(low[2])),
        "max": (float(high[0]), float(high[1]), float(high[2])),
        "substrate": substrate,
        "name": name,
        "ifc_class": ifc_class,
    }


def drill_stage_primitives(primitives: list[dict]) -> list[dict]:
    """Keep the structure that is present when the soffit is drilled."""
    kept = []
    for item in primitives:
        category = item.get("category")
        if category in IGNORED_CATEGORIES:
            continue
        if category in STRUCTURE_CATEGORIES:
            kept.append(item)
    return kept


def substrate_from_name(name: str, ifc_class: str = "", predefined: str = "") -> str:
    """Name the host from the IFC class, type, and element name."""
    text = f"{name} {ifc_class} {predefined}".lower()
    if "concrete" in text or "slab on grade" in text:
        return "concrete"
    if "gypsum" in text:
        return "gypsum"
    if any(token in text for token in ("wood", "timber", "joist")):
        return "timber"
    if any(token in text for token in ("steel", "wide flange", "w310", "w410")):
        return "steel"
    if predefined == "ROOF" or ifc_class == "IfcRoof":
        return "timber" if "wood" in text or "joist" in text else "unknown"
    return "unknown"


def load_architecture_structure(path: Path) -> list[dict]:
    """Slabs, roofs, beams, members, columns, and walls. Coverings stay out."""
    try:
        import ifcopenshell
    except ImportError as exc:
        raise SystemExit(
            "ifcopenshell is not installed. Run: pip install -r requirements.txt"
        ) from exc

    from src.inventory_elements import _world_bbox
    from src.mounting_points import _by_type_if_present

    model = ifcopenshell.open(str(path))
    primitives: list[dict] = []
    specs = (
        ("IfcSlab", "slab"),
        ("IfcRoof", "roof"),
        ("IfcBeam", "beam"),
        ("IfcMember", "member"),
        ("IfcColumn", "column"),
        ("IfcWall", "wall"),
    )
    for class_name, category in specs:
        for element in _by_type_if_present(model, class_name):
            box = _world_bbox(element)
            if box is None:
                continue
            predefined = ""
            if getattr(element, "PredefinedType", None):
                predefined = str(element.PredefinedType)
            name = element.Name or ""
            substrate = substrate_from_name(name, class_name, predefined)
            if category == "slab" and predefined == "ROOF":
                category_name = "roof"
            else:
                category_name = category
            xmin, xmax, ymin, ymax, zmin, zmax = box
            primitives.append(
                box_primitive(
                    element.GlobalId,
                    (xmin, ymin, zmin),
                    (xmax, ymax, zmax),
                    category_name,
                    substrate=substrate,
                    name=name,
                    ifc_class=class_name,
                )
            )
    return primitives


def storeys_from_architecture(path: Path) -> list[dict]:
    import ifcopenshell

    model = ifcopenshell.open(str(path))
    rows = []
    for storey in model.by_type("IfcBuildingStorey"):
        if storey.Elevation is None:
            continue
        rows.append({"name": storey.Name or "Storey", "elevation_m": float(storey.Elevation)})
    rows.sort(key=lambda row: row["elevation_m"])
    return rows


def storey_band(storeys: list[dict], storey_name: str | None) -> tuple[float, float] | None:
    if not storey_name:
        return None
    wanted = storey_name.strip().lower()
    for index, storey in enumerate(storeys):
        if storey["name"].strip().lower() != wanted:
            continue
        z0 = float(storey["elevation_m"])
        if index + 1 < len(storeys):
            z1 = float(storeys[index + 1]["elevation_m"])
        else:
            z1 = z0 + 4.0
        return z0, z1
    raise ValueError(f"Unknown storey: {storey_name}")


def crop_storey(primitives: list[dict], band: tuple[float, float] | None) -> list[dict]:
    if band is None:
        return list(primitives)
    z0, z1 = band
    cropped = []
    for item in primitives:
        low, high = item["min"], item["max"]
        if high[2] < z0 - 0.2 or low[2] > z1 + 0.2:
            continue
        cropped.append(item)
    return cropped


def points_in_storey(points: list[dict], band: tuple[float, float] | None) -> list[dict]:
    if band is None:
        return list(points)
    z0, z1 = band
    kept = []
    for point in points:
        z = float(point["z"])
        if z0 - 0.35 <= z < z1:
            kept.append(point)
    return kept


def concrete_bay_scene() -> dict:
    """A small concrete soffit, four columns, and five holes."""
    primitives = [
        box_primitive("bay-floor", (-0.2, -0.2, -0.10), (8.2, 6.2, 0.0), "floor", substrate="concrete", name="floor"),
        box_primitive("bay-slab", (-0.2, -0.2, 3.00), (8.2, 6.2, 3.20), "slab", substrate="concrete", name="concrete soffit"),
        box_primitive("bay-col-1", (0.4, 0.4, 0.0), (0.7, 0.7, 3.0), "column", substrate="concrete", name="column"),
        box_primitive("bay-col-2", (7.3, 0.4, 0.0), (7.6, 0.7, 3.0), "column", substrate="concrete", name="column"),
        box_primitive("bay-col-3", (0.4, 5.3, 0.0), (0.7, 5.6, 3.0), "column", substrate="concrete", name="column"),
        box_primitive("bay-col-4", (7.3, 5.3, 0.0), (7.6, 5.6, 3.0), "column", substrate="concrete", name="column"),
        box_primitive("bay-wall-s", (-0.2, -0.2, 0.0), (8.2, 0.0, 3.2), "wall", name="wall"),
        box_primitive("bay-wall-n", (-0.2, 6.0, 0.0), (8.2, 6.2, 3.2), "wall", name="wall"),
        box_primitive("bay-wall-w", (-0.2, 0.0, 0.0), (0.0, 6.0, 3.2), "wall", name="wall"),
        box_primitive("bay-wall-e", (8.0, 0.0, 0.0), (8.2, 6.0, 3.2), "wall", name="wall"),
    ]
    holes = (
        ("M-0001", "R-0001", 2.0, 1.8, 2.40),
        ("M-0002", "R-0001", 3.4, 1.8, 2.40),
        ("M-0003", "R-0001", 4.8, 1.8, 2.40),
        ("M-0004", "R-0002", 2.0, 4.2, 2.40),
        ("M-0005", "R-0002", 4.8, 4.2, 2.40),
    )
    points = []
    for point_id, run_id, x, y, z in holes:
        points.append(
            {
                "id": point_id,
                "run_id": run_id,
                "x": x,
                "y": y,
                "z": z,
                "mount": "ceiling",
                "mount_direction": [0.0, 0.0, 1.0],
                "clear": True,
                "reason": "regular_70",
                "clashing_element_ids": [],
            }
        )
    return {
        "scene": "concrete_bay",
        "source": "concrete_bay",
        "floor_z_m": 0.0,
        "primitives": primitives,
        "points": points,
        "mode": "drill",
    }


def synthetic_room(*, with_later_stage: bool = False) -> dict:
    """One slab, four walls, one beam, five points. Optional duct and covering."""
    primitives = [
        box_primitive("room-floor", (0.0, 0.0, -0.10), (6.0, 4.0, 0.0), "floor", substrate="concrete"),
        box_primitive("room-slab", (0.0, 0.0, 3.00), (6.0, 4.0, 3.20), "slab", substrate="concrete", name="slab"),
        box_primitive("room-wall-s", (0.0, 0.0, 0.0), (6.0, 0.15, 3.2), "wall"),
        box_primitive("room-wall-n", (0.0, 3.85, 0.0), (6.0, 4.0, 3.2), "wall"),
        box_primitive("room-wall-w", (0.0, 0.15, 0.0), (0.15, 3.85, 3.2), "wall"),
        box_primitive("room-wall-e", (5.85, 0.15, 0.0), (6.0, 3.85, 3.2), "wall"),
        box_primitive("room-beam", (2.90, 0.15, 2.60), (3.10, 3.85, 3.00), "beam", substrate="steel", name="beam"),
    ]
    if with_later_stage:
        primitives.extend(
            [
                box_primitive("room-duct", (1.20, 1.70, 2.20), (1.80, 2.30, 2.50), "duct", name="duct"),
                box_primitive(
                    "room-ceiling",
                    (0.15, 0.15, 2.50),
                    (5.85, 3.85, 2.557),
                    "covering",
                    substrate="gypsum",
                    name="false ceiling",
                ),
            ]
        )
    points = [
        _room_point("M-0001", "R-0001", 1.50, 2.00, 2.40),
        _room_point("M-0002", "R-0001", 3.00, 2.00, 2.40),
        _room_point("M-0003", "R-0001", 3.16, 2.00, 2.40),
        _room_point("M-0004", "R-0002", 1.50, 0.28, 2.40),
        _room_point("M-0005", "R-0002", 4.50, 2.00, 2.40),
        {
            "id": "M-0006",
            "run_id": "R-0003",
            "x": 1.50,
            "y": 2.00,
            "z": 2.40,
            "mount": "ceiling",
            "mount_direction": [0.0, 0.0, 1.0],
            "clear": False,
            "reason": "unresolved_clash",
            "clashing_element_ids": ["duct-1"],
        },
        {
            "id": "M-0007",
            "run_id": "R-0004",
            "x": 0.40,
            "y": 2.00,
            "z": 1.20,
            "mount": "wall",
            "mount_direction": [1.0, 0.0, 0.0],
            "clear": True,
            "reason": "regular_70",
            "clashing_element_ids": [],
        },
    ]
    return {
        "scene": "synthetic_room",
        "source": "synthetic_room",
        "floor_z_m": 0.0,
        "primitives": primitives,
        "points": points,
        "mode": "drill",
    }


def _room_point(point_id, run_id, x, y, z) -> dict:
    return {
        "id": point_id,
        "run_id": run_id,
        "x": x,
        "y": y,
        "z": z,
        "mount": "ceiling",
        "mount_direction": [0.0, 0.0, 1.0],
        "clear": True,
        "reason": "regular_70",
        "clashing_element_ids": [],
    }


def ray_aabb_hit(origin, direction, low, high) -> float | None:
    """Distance along a unit ray to the first face of an axis-aligned box."""
    tmin = 0.0
    tmax = math.inf
    for axis in range(3):
        origin_i = origin[axis]
        direction_i = direction[axis]
        low_i = low[axis]
        high_i = high[axis]
        if abs(direction_i) < 1e-12:
            if origin_i < low_i or origin_i > high_i:
                return None
            continue
        t1 = (low_i - origin_i) / direction_i
        t2 = (high_i - origin_i) / direction_i
        near, far = (t1, t2) if t1 <= t2 else (t2, t1)
        tmin = max(tmin, near)
        tmax = min(tmax, far)
        if tmin > tmax:
            return None
    if tmax < 0.0:
        return None
    return tmin


def find_host(
    point: dict,
    primitives: list[dict],
    *,
    max_length_m: float = MAX_ROD_LENGTH_M,
    floor_z_m: float = 0.0,
) -> dict:
    """First structural soffit above the planned crown, within ``max_length_m``."""
    direction = tuple(point.get("mount_direction") or (0.0, 0.0, 1.0))
    length = math.sqrt(sum(component * component for component in direction))
    if length < 1e-12:
        direction = (0.0, 0.0, 1.0)
    else:
        direction = tuple(component / length for component in direction)
    origin = (
        float(point["x"]),
        float(point["y"]),
        float(point["z"]) + ROD_START_CLEARANCE_M,
    )
    hits = []
    for item in drill_stage_primitives(primitives):
        if item.get("category") == "wall" or item.get("category") == "floor":
            continue
        distance = ray_aabb_hit(origin, direction, item["min"], item["max"])
        if distance is None or distance > max_length_m + 1e-9:
            continue
        hits.append((distance, item))
    hits.sort(key=lambda row: row[0])
    if not hits:
        return {"found": False, "reason": "no_hit"}
    distance, host = hits[0]
    hole = (
        origin[0] + direction[0] * distance,
        origin[1] + direction[1] * distance,
        origin[2] + direction[2] * distance,
    )
    if host["category"] in BEAM_CATEGORIES:
        return {
            "found": False,
            "reason": "beam_hit",
            "beam_id": host["element_id"],
            "hole_m": hole,
        }
    if host["category"] not in HOST_CATEGORIES:
        return {"found": False, "reason": "no_hit"}
    if hole[2] < floor_z_m + HOST_CLEARANCE_ABOVE_FLOOR_M:
        return {"found": False, "reason": "host_too_low", "hole_m": hole}
    return {
        "found": True,
        "reason": "host",
        "host": host,
        "hole_m": hole,
        "distance_m": distance,
        "substrate": host.get("substrate") or "unknown",
    }


def _rotate_xy(x: float, y: float, yaw: float) -> tuple[float, float]:
    cosine, sine = math.cos(yaw), math.sin(yaw)
    return cosine * x - sine * y, sine * x + cosine * y


def footprint_corners(x: float, y: float, yaw: float, inflate_m: float = BASE_INFLATE_M):
    half_l = BASE_LENGTH_M / 2.0 + inflate_m
    half_w = BASE_WIDTH_M / 2.0 + inflate_m
    corners = []
    for dx, dy in ((half_l, half_w), (half_l, -half_w), (-half_l, -half_w), (-half_l, half_w)):
        rx, ry = _rotate_xy(dx, dy, yaw)
        corners.append((x + rx, y + ry))
    return corners


def _aabb_of_corners(corners) -> tuple[tuple[float, float], tuple[float, float]]:
    xs = [corner[0] for corner in corners]
    ys = [corner[1] for corner in corners]
    return (min(xs), min(ys)), (max(xs), max(ys))


def _boxes_overlap_xy(a_low, a_high, b_low, b_high) -> bool:
    return not (
        a_high[0] < b_low[0]
        or a_low[0] > b_high[0]
        or a_high[1] < b_low[1]
        or a_low[1] > b_high[1]
    )


def footprint_hits_structure(x: float, y: float, yaw: float, primitives: list[dict]) -> bool:
    corners = footprint_corners(x, y, yaw)
    low, high = _aabb_of_corners(corners)
    for item in drill_stage_primitives(primitives):
        if item["category"] not in {"wall", "column"}:
            continue
        if item["max"][2] < BASE_BAND_Z_MIN_M or item["min"][2] > BASE_BAND_Z_MAX_M:
            continue
        if _boxes_overlap_xy(low, high, item["min"], item["max"]):
            if _obb_hits_aabb(corners, item["min"], item["max"]):
                return True
    return False


def _obb_hits_aabb(corners, low, high) -> bool:
    """Separating-axis test between a footprint polygon and a box in XY."""
    axes = [(1.0, 0.0), (0.0, 1.0)]
    for index in range(len(corners)):
        x0, y0 = corners[index]
        x1, y1 = corners[(index + 1) % len(corners)]
        edge = (x1 - x0, y1 - y0)
        axes.append((-edge[1], edge[0]))
    box_corners = (
        (low[0], low[1]),
        (high[0], low[1]),
        (high[0], high[1]),
        (low[0], high[1]),
    )
    for axis in axes:
        length = math.hypot(axis[0], axis[1])
        if length < 1e-12:
            continue
        nx, ny = axis[0] / length, axis[1] / length
        a_vals = [nx * corner[0] + ny * corner[1] for corner in corners]
        b_vals = [nx * corner[0] + ny * corner[1] for corner in box_corners]
        if max(a_vals) < min(b_vals) or max(b_vals) < min(a_vals):
            return False
    return True


def stance_candidates(hole_xy) -> list[dict]:
    hx, hy = hole_xy
    candidates = []
    for radius in RING_RADII_M:
        angles = (0.0,) if radius == 0.0 else tuple(
            2.0 * math.pi * index / RING_ANGLES for index in range(RING_ANGLES)
        )
        for angle in angles:
            x = hx + radius * math.cos(angle)
            y = hy + radius * math.sin(angle)
            for yaw in YAWS:
                stage_x = math.cos(yaw) * (hx - x) + math.sin(yaw) * (hy - y)
                stage_y = -math.sin(yaw) * (hx - x) + math.cos(yaw) * (hy - y)
                if abs(stage_x) > STAGE_TRAVEL_M + 1e-9 or abs(stage_y) > STAGE_TRAVEL_M + 1e-9:
                    continue
                candidates.append(
                    {
                        "x": x,
                        "y": y,
                        "yaw": yaw,
                        "stage_x_m": stage_x,
                        "stage_y_m": stage_y,
                    }
                )
    return candidates


def choose_stance(hole_xy, primitives: list[dict]) -> dict | None:
    for candidate in stance_candidates(hole_xy):
        if not footprint_hits_structure(candidate["x"], candidate["y"], candidate["yaw"], primitives):
            return candidate
    return None


def mast_for_tip(tip_z_m: float, floor_z_m: float = 0.0) -> float | None:
    mast = tip_z_m - (floor_z_m + MAST_TIP_AT_ZERO_M)
    if mast < -1e-9 or mast > MAST_STROKE_M + 1e-9:
        return None
    return max(0.0, mast)


def _boxes_overlap_3d(a_low, a_high, b_low, b_high) -> bool:
    return not (
        a_high[0] < b_low[0]
        or a_low[0] > b_high[0]
        or a_high[1] < b_low[1]
        or a_low[1] > b_high[1]
        or a_high[2] < b_low[2]
        or a_low[2] > b_high[2]
    )


def head_box_at(hole_xy, tip_z_m: float) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
    half = HEAD_XY_M / 2.0
    top = tip_z_m - BIT_LENGTH_M
    bottom = top - HEAD_HEIGHT_M
    low = (hole_xy[0] - half, hole_xy[1] - half, bottom)
    high = (hole_xy[0] + half, hole_xy[1] + half, top)
    return low, high


def head_collisions(hole_m, primitives: list[dict], host_id: str | None) -> list[str]:
    """Head swept from the standoff to the face. The bit may meet the host."""
    hole_xy = (hole_m[0], hole_m[1])
    tip_low = hole_m[2] - STANDOFF_M
    tip_high = hole_m[2]
    hits = []
    samples = 8
    for index in range(samples + 1):
        tip_z = tip_low + (tip_high - tip_low) * index / samples
        low, high = head_box_at(hole_xy, tip_z)
        for item in drill_stage_primitives(primitives):
            if item["category"] == "floor":
                continue
            if _boxes_overlap_3d(low, high, item["min"], item["max"]):
                identifier = item["element_id"]
                if identifier not in hits:
                    hits.append(identifier)
    bit_radius = BIT_DIAMETER_M / 2.0
    bit_low = (
        hole_m[0] - bit_radius,
        hole_m[1] - bit_radius,
        hole_m[2] - STANDOFF_M - BIT_LENGTH_M,
    )
    bit_high = (hole_m[0] + bit_radius, hole_m[1] + bit_radius, hole_m[2])
    for item in drill_stage_primitives(primitives):
        if item["element_id"] == host_id or item["category"] == "floor":
            continue
        if item["category"] in HOST_CATEGORIES:
            continue
        if _boxes_overlap_3d(bit_low, bit_high, item["min"], item["max"]):
            identifier = item["element_id"]
            if identifier not in hits:
                hits.append(identifier)
    return hits


def score_point(
    point: dict,
    primitives: list[dict],
    *,
    floor_z_m: float = 0.0,
    mode: str = "drill",
    include_clashes: bool = False,
) -> dict:
    """Geometric outcome for one mounting point."""
    result = {
        "id": point["id"],
        "run_id": point.get("run_id"),
        "outcome": "no_substrate",
        "substrate": None,
        "stance_m": None,
        "hole_m": None,
        "service_point_m": [float(point["x"]), float(point["y"]), float(point["z"])],
        "tip_error_m": None,
        "axis_error_deg": None,
        "head_collisions": [],
        "sim_time_s": 0.0,
        "mast_m": None,
        "stage_x_m": None,
        "stage_y_m": None,
    }
    if point.get("mount") == "wall":
        result["outcome"] = "skipped_wall_mount"
        return result
    if not point.get("clear", True) and not include_clashes:
        result["outcome"] = "skipped_clash"
        return result

    host = find_host(point, primitives, floor_z_m=floor_z_m)
    if not host.get("found"):
        result["outcome"] = "no_substrate"
        if host.get("hole_m"):
            result["hole_m"] = [round(value, 4) for value in host["hole_m"]]
        if host.get("beam_id"):
            result["beam_id"] = host["beam_id"]
        return result

    hole = host["hole_m"]
    result["hole_m"] = [round(value, 4) for value in hole]
    result["substrate"] = host["substrate"]
    result["host_id"] = host["host"]["element_id"]

    stance = choose_stance((hole[0], hole[1]), primitives)
    if stance is None:
        result["outcome"] = "unreachable_base"
        return result
    result["stance_m"] = {
        "x": round(stance["x"], 4),
        "y": round(stance["y"], 4),
        "yaw": round(stance["yaw"], 4),
    }
    result["stage_x_m"] = round(stance["stage_x_m"], 4)
    result["stage_y_m"] = round(stance["stage_y_m"], 4)

    mast = mast_for_tip(hole[2] - STANDOFF_M, floor_z_m)
    if mast is None or mast_for_tip(hole[2], floor_z_m) is None:
        result["outcome"] = "unreachable_mast"
        return result
    result["mast_m"] = round(mast, 4)

    collisions = head_collisions(hole, primitives, host["host"]["element_id"])
    result["head_collisions"] = collisions
    if collisions:
        result["outcome"] = "blocked_by_head"
        return result

    result["tip_error_m"] = 0.0
    result["axis_error_deg"] = 0.0
    result["outcome"] = "visited" if mode == "visit" else "drilled"
    return result


def order_points(points: list[dict]) -> list[dict]:
    """Storey is already cropped. Walk each run nearest-neighbour in XY."""
    by_run: dict[str, list[dict]] = {}
    run_order = []
    for point in points:
        run_id = point.get("run_id") or ""
        if run_id not in by_run:
            by_run[run_id] = []
            run_order.append(run_id)
        by_run[run_id].append(point)
    ordered = []
    for run_id in run_order:
        remaining = list(by_run[run_id])
        remaining.sort(key=lambda item: (item["x"], item["y"], item["id"]))
        current = remaining.pop(0)
        walk = [current]
        while remaining:
            nearest = min(
                remaining,
                key=lambda item: (item["x"] - current["x"]) ** 2 + (item["y"] - current["y"]) ** 2,
            )
            remaining.remove(nearest)
            current = nearest
            walk.append(current)
        ordered.extend(walk)
    return ordered


def origin_shift_m(primitives: list[dict]) -> list[float]:
    solids = [item for item in primitives if item.get("category") != "floor"] or list(primitives)
    if not solids:
        return [0.0, 0.0, 0.0]
    xmin = min(item["min"][0] for item in solids)
    ymin = min(item["min"][1] for item in solids)
    shift = [0.0, 0.0, 0.0]
    if abs(xmin) > 20.0 or abs(ymin) > 20.0:
        # Keep Z. The floor stays at the storey elevation, and the robot
        # still spawns on that floor.
        shift = [xmin, ymin, 0.0]
    return shift


def apply_shift_point(point: dict, shift) -> dict:
    moved = dict(point)
    moved["x"] = float(point["x"]) - shift[0]
    moved["y"] = float(point["y"]) - shift[1]
    moved["z"] = float(point["z"]) - shift[2]
    return moved


def apply_shift_primitive(item: dict, shift) -> dict:
    moved = dict(item)
    moved["min"] = (
        item["min"][0] - shift[0],
        item["min"][1] - shift[1],
        item["min"][2] - shift[2],
    )
    moved["max"] = (
        item["max"][0] - shift[0],
        item["max"][1] - shift[1],
        item["max"][2] - shift[2],
    )
    return moved


def score_scene(
    points: list[dict],
    primitives: list[dict],
    *,
    scene: str,
    source: str,
    floor_z_m: float = 0.0,
    mode: str = "drill",
    include_clashes: bool = False,
    shift=None,
) -> dict:
    shift = list(shift) if shift is not None else origin_shift_m(primitives)
    shifted_primitives = [apply_shift_primitive(item, shift) for item in primitives]
    shifted_points = [apply_shift_point(point, shift) for point in order_points(points)]
    results = [
        score_point(
            point,
            shifted_primitives,
            floor_z_m=floor_z_m - shift[2],
            mode=mode,
            include_clashes=include_clashes,
        )
        for point in shifted_points
    ]
    for result, original in zip(results, order_points(points)):
        result["id"] = original["id"]
        if result.get("stance_m"):
            result["stance_m"] = {
                "x": round(result["stance_m"]["x"] + shift[0], 4),
                "y": round(result["stance_m"]["y"] + shift[1], 4),
                "yaw": result["stance_m"]["yaw"],
            }
        if result.get("hole_m"):
            result["hole_m"] = [
                round(result["hole_m"][0] + shift[0], 4),
                round(result["hole_m"][1] + shift[1], 4),
                round(result["hole_m"][2] + shift[2], 4),
            ]
        if result.get("service_point_m"):
            result["service_point_m"] = [
                round(original["x"], 4),
                round(original["y"], 4),
                round(original["z"], 4),
            ]
    return {
        "robot": ROBOT_NAME,
        "scene": scene,
        "construction_stage": CONSTRUCTION_STAGE,
        "source": source,
        "origin_shift_m": [round(value, 4) for value in shift],
        "mode": mode,
        "results": results,
    }


def targets_from_report(report: dict, points: list[dict], primitives: list[dict]) -> dict:
    by_id = {point["id"]: point for point in points}
    targets = []
    for result in report["results"]:
        point = by_id[result["id"]]
        if result["outcome"] not in {"drilled", "visited"}:
            continue
        hole = result["hole_m"]
        targets.append(
            {
                "id": result["id"],
                "run_id": point.get("run_id"),
                "mount": point.get("mount") or "ceiling",
                "service_point_m": result["service_point_m"],
                "hole_m": hole,
                "axis": [0.0, 0.0, 1.0],
                "substrate": result["substrate"],
                "hole_depth_m": HOLE_DEPTH_M,
                "bit_diameter_m": BIT_DIAMETER_M,
                "stance_m": result["stance_m"],
                "mast_m": result["mast_m"],
                "stage_x_m": result["stage_x_m"],
                "stage_y_m": result["stage_y_m"],
                "geometric_outcome": result["outcome"],
            }
        )
    return {
        "frame_id": "map",
        "origin_shift_m": report["origin_shift_m"],
        "construction_stage": CONSTRUCTION_STAGE,
        "scene": report["scene"],
        "source": report["source"],
        "mode": report["mode"],
        "targets": targets,
        "results": report["results"],
    }


def write_world_sdf(path: Path, primitives: list[dict], world_name: str, shift=None) -> None:
    shift = shift or [0.0, 0.0, 0.0]
    shifted = [apply_shift_primitive(item, shift) for item in drill_stage_primitives(primitives)]
    models = []
    for index, item in enumerate(shifted):
        low, high = item["min"], item["max"]
        size = (high[0] - low[0], high[1] - low[1], high[2] - low[2])
        if min(size) <= 1e-4:
            continue
        centre = (
            (low[0] + high[0]) / 2.0,
            (low[1] + high[1]) / 2.0,
            (low[2] + high[2]) / 2.0,
        )
        colour = _sdf_colour(item)
        name = _sdf_name(item["element_id"], index)
        models.append(
            f"""    <model name="{name}">
      <static>true</static>
      <pose>{centre[0]:.4f} {centre[1]:.4f} {centre[2]:.4f} 0 0 0</pose>
      <link name="link">
        <collision name="collision">
          <geometry><box><size>{size[0]:.4f} {size[1]:.4f} {size[2]:.4f}</size></box></geometry>
        </collision>
        <visual name="visual">
          <geometry><box><size>{size[0]:.4f} {size[1]:.4f} {size[2]:.4f}</size></box></geometry>
          <material>
            <ambient>{colour}</ambient>
            <diffuse>{colour}</diffuse>
          </material>
        </visual>
      </link>
    </model>"""
        )
    sdf = f"""<?xml version="1.0" ?>
<sdf version="1.9">
  <world name="{world_name}">
    <physics name="1ms" type="ignored">
      <max_step_size>0.001</max_step_size>
      <real_time_factor>1.0</real_time_factor>
    </physics>
    <plugin filename="gz-sim-physics-system" name="gz::sim::systems::Physics"/>
    <plugin filename="gz-sim-user-commands-system" name="gz::sim::systems::UserCommands"/>
    <plugin filename="gz-sim-scene-broadcaster-system" name="gz::sim::systems::SceneBroadcaster"/>
    <plugin filename="gz-sim-contact-system" name="gz::sim::systems::Contact"/>
    <light type="directional" name="sun">
      <cast_shadows>true</cast_shadows>
      <pose>0 0 10 0 0 0</pose>
      <diffuse>0.9 0.9 0.9 1</diffuse>
      <specular>0.2 0.2 0.2 1</specular>
      <direction>-0.4 0.2 -0.9</direction>
    </light>
    <model name="ground_plane">
      <static>true</static>
      <link name="link">
        <collision name="collision">
          <geometry><plane><normal>0 0 1</normal><size>80 80</size></plane></geometry>
        </collision>
        <visual name="visual">
          <geometry><plane><normal>0 0 1</normal><size>80 80</size></plane></geometry>
          <material>
            <ambient>0.75 0.75 0.72 1</ambient>
            <diffuse>0.75 0.75 0.72 1</diffuse>
          </material>
        </visual>
      </link>
    </model>
{chr(10).join(models)}
  </world>
</sdf>
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(sdf, encoding="utf-8")


def _sdf_name(element_id: str, index: int) -> str:
    cleaned = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in element_id)
    return f"{cleaned or 'solid'}_{index}"


def _sdf_colour(item: dict) -> str:
    category = item.get("category")
    if category in HOST_CATEGORIES:
        return "0.62 0.62 0.64 1"
    if category in BEAM_CATEGORIES:
        return "0.45 0.38 0.30 1"
    if category == "wall":
        return "0.82 0.80 0.74 1"
    if category == "floor":
        return "0.70 0.70 0.68 1"
    return "0.6 0.6 0.6 1"


def write_floor_map(path_stem: Path, primitives: list[dict], shift=None) -> None:
    """Occupancy grid of walls and columns in the base height band."""
    shift = shift or [0.0, 0.0, 0.0]
    shifted = [apply_shift_primitive(item, shift) for item in drill_stage_primitives(primitives)]
    solids = [
        item
        for item in shifted
        if item["category"] in {"wall", "column"}
        and item["max"][2] >= BASE_BAND_Z_MIN_M
        and item["min"][2] <= BASE_BAND_Z_MAX_M
    ]
    if not solids:
        return
    xmin = min(item["min"][0] for item in solids) - 1.0
    ymin = min(item["min"][1] for item in solids) - 1.0
    xmax = max(item["max"][0] for item in solids) + 1.0
    ymax = max(item["max"][1] for item in solids) + 1.0
    width = max(1, int(math.ceil((xmax - xmin) / MAP_RESOLUTION_M)))
    height = max(1, int(math.ceil((ymax - ymin) / MAP_RESOLUTION_M)))
    pixels = bytearray(width * height)
    for row in range(height):
        y = ymax - (row + 0.5) * MAP_RESOLUTION_M
        for col in range(width):
            x = xmin + (col + 0.5) * MAP_RESOLUTION_M
            occupied = False
            for item in solids:
                if item["min"][0] <= x <= item["max"][0] and item["min"][1] <= y <= item["max"][1]:
                    occupied = True
                    break
            pixels[row * width + col] = 0 if occupied else 254
    pgm = path_stem.with_suffix(".pgm")
    yaml_path = path_stem.with_suffix(".yaml")
    pgm.write_bytes(
        f"P5\n{width} {height}\n255\n".encode("ascii") + bytes(pixels)
    )
    yaml_path.write_text(
        "\n".join(
            [
                f"image: {pgm.name}",
                f"resolution: {MAP_RESOLUTION_M}",
                f"origin: [{xmin:.4f}, {ymin:.4f}, 0.0]",
                "negate: 0",
                "occupied_thresh: 0.65",
                "free_thresh: 0.196",
                "",
            ]
        ),
        encoding="utf-8",
    )


def load_mounting_points(path: Path) -> list[dict]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    return list(payload.get("points") or [])


def _round_numbers(value):
    if isinstance(value, float):
        return round(value, 4)
    if isinstance(value, dict):
        return {key: _round_numbers(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_round_numbers(item) for item in value]
    return value


def _print_summary(report: dict, out: Path) -> None:
    counts: dict[str, int] = {}
    for row in report["results"]:
        counts[row["outcome"]] = counts.get(row["outcome"], 0) + 1
    print(f"scene {report['scene']} · {counts} → {out}")


def build_scene_from_args(args) -> dict:
    if args.scene == "concrete_bay":
        scene = concrete_bay_scene()
        scene["mode"] = args.mode or "drill"
        return scene
    if args.scene == "synthetic_room":
        scene = synthetic_room(with_later_stage=args.later_stage)
        scene["mode"] = args.mode or "drill"
        return scene
    if args.points is None or args.architecture is None:
        raise SystemExit("A duplex scene needs a mounting-points file and --architecture.")
    points = load_mounting_points(args.points)
    primitives = load_architecture_structure(args.architecture)
    storeys = storeys_from_architecture(args.architecture)
    band = storey_band(storeys, args.storey)
    primitives = crop_storey(primitives, band)
    points = points_in_storey(points, band)
    floor_z = band[0] if band else 0.0
    return {
        "scene": args.storey.replace(" ", "_").lower() if args.storey else "duplex",
        "source": str(args.points),
        "floor_z_m": floor_z,
        "primitives": primitives,
        "points": points,
        "mode": args.mode or "visit",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("points", nargs="?", type=Path, help="Mounting-points JSON")
    parser.add_argument("--architecture", type=Path, help="Architecture IFC for the drill-stage structure")
    parser.add_argument("--storey", help="Storey name, for example 'Level 1'")
    parser.add_argument(
        "--scene",
        choices=("duplex", "concrete_bay", "synthetic_room"),
        default="duplex",
        help="Built-in scene, or duplex from a mounting-points file",
    )
    parser.add_argument("--mode", choices=("drill", "visit"), help="Feed the bit, or stop at the standoff")
    parser.add_argument("--include-clashes", action="store_true", help="Also score unresolved planner clashes")
    parser.add_argument("--later-stage", action="store_true", help="Synthetic room only: add a duct and a covering")
    parser.add_argument("--out", type=Path, help="Target JSON")
    parser.add_argument("--report", type=Path, help="Geometric report JSON")
    parser.add_argument("--world", type=Path, help="Gazebo SDF of the drill-stage structure")
    parser.add_argument("--map", type=Path, help="Floor-map stem, writes .pgm and .yaml")
    args = parser.parse_args(argv)

    try:
        scene = build_scene_from_args(args)
    except (FileNotFoundError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 1

    report = score_scene(
        scene["points"],
        scene["primitives"],
        scene=scene["scene"],
        source=scene["source"],
        floor_z_m=scene["floor_z_m"],
        mode=scene["mode"],
        include_clashes=args.include_clashes,
    )
    targets = targets_from_report(report, scene["points"], scene["primitives"])
    out = args.out or Path("examples/out") / f"{scene['scene']}-drill-targets.json"
    report_path = args.report or out.with_name(out.name.replace("-drill-targets.json", "-drill-report.json"))
    if report_path == out:
        report_path = out.with_name(out.stem + "-report.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(_round_numbers(targets), indent=2), encoding="utf-8")
    report_path.write_text(json.dumps(_round_numbers(report), indent=2), encoding="utf-8")
    if args.world:
        write_world_sdf(args.world, scene["primitives"], scene["scene"], report["origin_shift_m"])
        print(f"world → {args.world}")
    if args.map:
        args.map.parent.mkdir(parents=True, exist_ok=True)
        write_floor_map(args.map, scene["primitives"], report["origin_shift_m"])
        print(f"map → {args.map.with_suffix('.pgm')}")
    _print_summary(report, report_path)
    print(f"targets → {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
