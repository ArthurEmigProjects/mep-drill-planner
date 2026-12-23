"""Soffit-drill geometry: host ray, stances, and ignored later-stage solids."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from src.sim_scene import (
    concrete_bay_scene,
    drill_stage_primitives,
    find_host,
    load_architecture_structure,
    score_point,
    score_scene,
    synthetic_room,
    write_world_sdf,
)

ROOT = Path(__file__).resolve().parents[1]
ARCHITECTURE = ROOT / "examples" / "Architecture.ifc"


def _outcomes(report):
    return {row["id"]: row["outcome"] for row in report["results"]}


class SyntheticRoomTests(unittest.TestCase):
    def test_clear_point_under_the_slab_is_drilled(self):
        room = synthetic_room()
        point = next(item for item in room["points"] if item["id"] == "M-0001")
        result = score_point(point, room["primitives"], floor_z_m=0.0, mode="drill")
        self.assertEqual(result["outcome"], "drilled")
        self.assertEqual(result["substrate"], "concrete")
        self.assertAlmostEqual(result["hole_m"][2], 3.0, places=3)
        self.assertIsNotNone(result["stance_m"])
        self.assertEqual(result["head_collisions"], [])

    def test_point_under_the_beam_is_not_a_hole(self):
        room = synthetic_room()
        point = next(item for item in room["points"] if item["id"] == "M-0002")
        host = find_host(point, room["primitives"], floor_z_m=0.0)
        self.assertFalse(host["found"])
        self.assertEqual(host["reason"], "beam_hit")
        result = score_point(point, room["primitives"])
        self.assertEqual(result["outcome"], "no_substrate")
        self.assertEqual(result["beam_id"], "room-beam")

    def test_head_can_hit_a_beam_the_rod_misses(self):
        room = synthetic_room()
        point = next(item for item in room["points"] if item["id"] == "M-0003")
        host = find_host(point, room["primitives"], floor_z_m=0.0)
        self.assertTrue(host["found"])
        result = score_point(point, room["primitives"])
        self.assertEqual(result["outcome"], "blocked_by_head")
        self.assertIn("room-beam", result["head_collisions"])

    def test_unresolved_clash_and_wall_mount_stay_off_the_default_list(self):
        room = synthetic_room()
        clash = next(item for item in room["points"] if item["id"] == "M-0006")
        wall = next(item for item in room["points"] if item["id"] == "M-0007")
        self.assertEqual(score_point(clash, room["primitives"])["outcome"], "skipped_clash")
        self.assertEqual(score_point(wall, room["primitives"])["outcome"], "skipped_wall_mount")

    def test_duct_and_false_ceiling_do_not_change_drill_stage_outcomes(self):
        bare = synthetic_room(with_later_stage=False)
        later = synthetic_room(with_later_stage=True)
        self.assertGreater(len(later["primitives"]), len(bare["primitives"]))
        self.assertEqual(
            {item["category"] for item in drill_stage_primitives(later["primitives"])},
            {item["category"] for item in drill_stage_primitives(bare["primitives"])},
        )
        bare_report = score_scene(
            bare["points"],
            bare["primitives"],
            scene="synthetic_room",
            source="synthetic_room",
            mode="drill",
        )
        later_report = score_scene(
            later["points"],
            later["primitives"],
            scene="synthetic_room",
            source="synthetic_room",
            mode="drill",
        )
        self.assertEqual(_outcomes(bare_report), _outcomes(later_report))
        self.assertEqual(bare_report["construction_stage"], "soffit_drill")

    def test_visit_mode_stops_before_the_feed(self):
        room = synthetic_room()
        point = next(item for item in room["points"] if item["id"] == "M-0001")
        result = score_point(point, room["primitives"], mode="visit")
        self.assertEqual(result["outcome"], "visited")


class ConcreteBayTests(unittest.TestCase):
    def test_five_bay_holes_are_drilled_in_concrete(self):
        bay = concrete_bay_scene()
        report = score_scene(
            bay["points"],
            bay["primitives"],
            scene="concrete_bay",
            source="concrete_bay",
            mode="drill",
        )
        self.assertEqual(len(report["results"]), 5)
        self.assertTrue(all(row["outcome"] == "drilled" for row in report["results"]))
        self.assertTrue(all(row["substrate"] == "concrete" for row in report["results"]))
        self.assertTrue(all(abs(row["hole_m"][2] - 3.0) < 1e-6 for row in report["results"]))

    def test_world_sdf_contains_the_slab_and_omits_nothing_structural(self):
        bay = concrete_bay_scene()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bay.sdf"
            write_world_sdf(path, bay["primitives"], "concrete_bay")
            text = path.read_text(encoding="utf-8")
        self.assertIn('world name="concrete_bay"', text)
        self.assertIn("bay-slab", text)
        self.assertIn("bay-col-1", text)


class ArchitectureLoadTests(unittest.TestCase):
    def test_architecture_load_keeps_structure_and_drops_coverings(self):
        if not ARCHITECTURE.is_file():
            self.skipTest("Architecture.ifc is not in examples/")
        primitives = load_architecture_structure(ARCHITECTURE)
        categories = {item["category"] for item in primitives}
        self.assertIn("slab", categories)
        self.assertIn("wall", categories)
        self.assertIn("beam", categories)
        self.assertNotIn("covering", categories)
        self.assertNotIn("ceiling", categories)
        names = " ".join(item.get("name") or "" for item in primitives).lower()
        self.assertNotIn("gypsum", names)


class ReportFileTests(unittest.TestCase):
    def test_cli_writes_targets_and_report(self):
        from src.sim_scene import main

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "bay-drill-targets.json"
            report = Path(tmp) / "bay-drill-report.json"
            code = main(
                [
                    "--scene",
                    "concrete_bay",
                    "--out",
                    str(out),
                    "--report",
                    str(report),
                ]
            )
            self.assertEqual(code, 0)
            targets = json.loads(out.read_text(encoding="utf-8"))
            payload = json.loads(report.read_text(encoding="utf-8"))
        self.assertEqual(targets["construction_stage"], "soffit_drill")
        self.assertEqual(len(targets["targets"]), 5)
        self.assertEqual(payload["scene"], "concrete_bay")
        self.assertEqual(payload["results"][0]["id"], "M-0001")
