#!/usr/bin/env python3
"""Unit tests for patch_event_maps.py: registering event maps that the game
ships but Funcom's world-template.yaml leaves out.

Pure text in, text out. PyYAML is only used to check the result still parses
(it is not needed at runtime).

Run: python3 scripts/test_patch_event_maps.py
Optional: DUNE_WORLD_TEMPLATE=/path/to/world-template.yaml also patches a real
depot template and checks it.
"""
import importlib.util
import os
import pathlib
import sys
import unittest

try:
    import yaml
except ImportError:  # pragma: no cover - CI images ship PyYAML
    yaml = None

_HERE = pathlib.Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("patch_event_maps", _HERE / "patch_event_maps.py")
assert _spec is not None and _spec.loader is not None
pem = importlib.util.module_from_spec(_spec)
sys.modules["patch_event_maps"] = pem  # dataclasses resolve their module
_spec.loader.exec_module(pem)

HALLOWEEN = "CB_Halloween_Event_Shipwreck_01"
EVENT_NAMES = [m.name for m in pem.EVENT_MAPS]

# A cut-down world-template.yaml with Funcom's real indentation: the
# worldPartitions list and the serverGroup sets are both at depth 12/10.
FIXTURE = """\
apiVersion: igw.funcom.com/v1
kind: BattleGroup
spec:
  database:
    template:
      spec:
        sets:
          - spec:
            version: 17.4-alpine
            worldPartitions:
            - map: Survival_1
              partitions:
              - dimension: 0
                disable: false
                id: 1
                maxX: 1
                maxY: 1
                minX: 0
                minY: 0
            - map: CB_Story_Hephaestus
              partitions:
              - dimension: 0
                disable: false
                id: 5
                maxX: 1
                maxY: 1
                minX: 0
                minY: 0
  restartScalers:
  - map: ^(.*_)Story_.*
    size: 1
  serverGroup:
    template:
      spec:
        sets:
        - arguments:
          - -FarmRegion={WORLD_REGION}
          connectDirector: false
          image: registry.funcom.com/funcom/self-hosting/seabass-server:{WORLD_IMAGE_TAG}
          map: Survival_1
          replicas: 1
          restartMode: Individual
        - arguments:
          - -FarmRegion={WORLD_REGION}
          connectDirector: false
          dedicatedScaling: true
          image: registry.funcom.com/funcom/self-hosting/seabass-server:{WORLD_IMAGE_TAG}
          map: CB_Story_Hephaestus
          messageQueues:
          - argumentNames:
              hostname: --RMQGameHostname
            mode: Internal
          replicas: 0
          restartMode: Individual
          terminationGracePeriodSeconds: 120
        - arguments:
          - -FarmRegion={WORLD_REGION}
          map: Overmap
          replicas: 1
"""


def world_partitions(doc):
    return doc["spec"]["database"]["template"]["spec"]["sets"][0]["worldPartitions"]


def server_sets(doc):
    return doc["spec"]["serverGroup"]["template"]["spec"]["sets"]


@unittest.skipIf(yaml is None, "PyYAML not installed")
class PatchFixture(unittest.TestCase):
    def setUp(self):
        assert yaml is not None
        self.out, self.added = pem.patch_template(FIXTURE)
        self.doc = yaml.safe_load(self.out)

    def test_reports_added_map(self):
        self.assertEqual(self.added, EVENT_NAMES)

    def test_adds_world_partition_with_reserved_id(self):
        for m in pem.EVENT_MAPS:
            entry = [e for e in world_partitions(self.doc) if e["map"] == m.name]
            self.assertEqual(len(entry), 1)
            self.assertEqual(
                entry[0]["partitions"],
                [{"dimension": 0, "disable": False, "id": m.partition_id,
                  "maxX": 1, "maxY": 1, "minX": 0, "minY": 0}],
            )

    def test_keeps_existing_world_partitions(self):
        names = [e["map"] for e in world_partitions(self.doc)]
        self.assertEqual(names, ["Survival_1", "CB_Story_Hephaestus"] + EVENT_NAMES)

    def test_clones_server_set_from_template_map(self):
        sets = server_sets(self.doc)
        names = [s["map"] for s in sets]
        self.assertEqual(names[:2] + names[-1:], ["Survival_1", "CB_Story_Hephaestus", "Overmap"])
        self.assertEqual(sorted(names[2:-1]), sorted(EVENT_NAMES))  # each clone goes right after its source
        heph = sets[1]
        for clone in sets[2:-1]:
            self.assertEqual({**heph, "map": clone["map"]}, clone)

    def test_leaves_restart_scaler_patterns_alone(self):
        self.assertEqual(self.doc["spec"]["restartScalers"], [{"map": "^(.*_)Story_.*", "size": 1}])

    def test_idempotent(self):
        again, added = pem.patch_template(self.out)
        self.assertEqual(again, self.out)
        self.assertEqual(added, [])


class Refusals(unittest.TestCase):
    def test_skips_map_funcom_already_lists(self):
        listed = FIXTURE.replace("- map: CB_Story_Hephaestus", f"- map: {HALLOWEEN}", 1)
        out, added = pem.patch_template(listed)
        self.assertEqual(added, [n for n in EVENT_NAMES if n != HALLOWEEN])  # Funcom's entry wins
        self.assertEqual(out.count(f"map: {HALLOWEEN}\n"), listed.count(f"map: {HALLOWEEN}\n"))

    def test_untouched_without_world_partitions(self):
        text = "kind: BattleGroup\nspec: {}\n"
        with self.assertRaises(pem.TemplateShapeError):
            pem.patch_template(text)

    def test_untouched_without_source_server_set(self):
        text = FIXTURE.replace("map: CB_Story_Hephaestus\n          messageQueues", "map: Other\n          messageQueues")
        with self.assertRaises(pem.TemplateShapeError):
            pem.patch_template(text)

    def test_reserved_ids_stay_clear_of_funcom_and_dimension_ranges(self):
        for m in pem.EVENT_MAPS:
            # Funcom's own ids are 1..35 today and grow by one per update;
            # 101+ belongs to multi-sietch-config.sh's dimension ranges.
            self.assertTrue(36 < m.partition_id < 101, m)

    def test_prestart_seeds_the_same_ids(self):
        # The template entry and the dune.world_partition row must agree, or
        # the instance claims a partition the Director never routes to.
        # (When the template lists the map itself, prestart uses Funcom's id
        # instead and repairs a row left under the reserved one.)
        seed = next(ln for ln in (_HERE / "prestart.sh").read_text().splitlines() if ln.startswith("EVENT_SEED="))
        for m in pem.EVENT_MAPS:
            self.assertIn(f"({m.partition_id},'{m.name}',", seed, m)


# FIXTURE plus a social hub (Arrakeen), whose server set Fallen Light copies.
HUB_FIXTURE = FIXTURE.replace("""  restartScalers:""", """            - map: SH_Arrakeen
              partitions:
              - dimension: 0
                disable: false
                id: 3
                maxX: 1
                maxY: 1
                minX: 0
                minY: 0
  restartScalers:""").replace("""        - arguments:
          - -FarmRegion={WORLD_REGION}
          map: Overmap""", """        - arguments:
          - -FarmRegion={WORLD_REGION}
          dedicatedScaling: true
          map: SH_Arrakeen
          replicas: 0
        - arguments:
          - -FarmRegion={WORLD_REGION}
          map: Overmap""")
FL = pem.FALLEN_LIGHT.name


@unittest.skipIf(yaml is None, "PyYAML not installed")
class FallenLight(unittest.TestCase):
    def maps_in(self, text):
        assert yaml is not None
        doc = yaml.safe_load(text)
        return [e["map"] for e in world_partitions(doc)], [s["map"] for s in server_sets(doc)], doc

    def test_added_only_when_enabled(self):
        off, added, removed = pem.apply(HUB_FIXTURE, False)
        self.assertNotIn(FL, off)
        self.assertEqual((added, removed), (EVENT_NAMES, []))
        on, added, _ = pem.apply(HUB_FIXTURE, True)
        self.assertEqual(added, EVENT_NAMES + [FL])
        parts, sets, doc = self.maps_in(on)
        self.assertIn(FL, parts)
        self.assertIn(FL, sets)
        entry = next(e for e in world_partitions(doc) if e["map"] == FL)
        self.assertEqual(entry["partitions"][0]["id"], 130)
        hub = next(x for x in server_sets(doc) if x["map"] == "SH_Arrakeen")
        clone = next(x for x in server_sets(doc) if x["map"] == FL)
        self.assertEqual({**hub, "map": FL}, clone)

    def test_idempotent_and_removed_when_disabled(self):
        on, _, _ = pem.apply(HUB_FIXTURE, True)
        self.assertEqual(pem.apply(on, True), (on, [], []))
        off, added, removed = pem.apply(on, False)
        self.assertEqual((added, removed), ([], [FL]))
        self.assertEqual(off, pem.apply(HUB_FIXTURE, False)[0])  # exactly as if never enabled
        parts, sets, _ = self.maps_in(off)
        self.assertNotIn(FL, parts + sets)

    def test_removal_keeps_copies_injected_later(self):
        # patch-world-template.sh adds dimension>0 entries inside the block afterwards;
        # switching Fallen Light off must take those out with the block.
        on, _, _ = pem.apply(HUB_FIXTURE, True)
        lines = on.splitlines(keepends=True)
        at = next(i for i, ln in enumerate(lines) if ln.strip() == "id: 130") + 5
        lines[at:at] = ["              - dimension: 1\n", "                disable: false\n", "                id: 131\n",
                        "                maxX: 1\n", "                maxY: 1\n", "                minX: 0\n", "                minY: 0\n"]
        off, _, removed = pem.apply("".join(lines), False)
        self.assertEqual(removed, [FL])
        self.assertNotIn("id: 131", off)
        self.assertEqual(off, pem.apply(HUB_FIXTURE, False)[0])

    def test_funcom_listing_is_never_removed(self):
        listed = HUB_FIXTURE.replace("- map: SH_Arrakeen", f"- map: {FL}", 1)
        off, _, removed = pem.apply(listed, False)
        self.assertEqual(removed, [])
        self.assertIn(f"- map: {FL}", off)

    def test_prestart_seeds_fallen_light_id(self):
        seed = next(ln for ln in (_HERE / "prestart.sh").read_text().splitlines() if ln.startswith("EVENT_SEED="))
        self.assertIn(f"(130,'{FL}',", seed)


@unittest.skipUnless(yaml is not None and os.environ.get("DUNE_WORLD_TEMPLATE"), "no real template given")
class RealTemplate(unittest.TestCase):
    def test_patches_real_depot_template(self):
        text = pathlib.Path(os.environ["DUNE_WORLD_TEMPLATE"]).read_text()
        out, added = pem.patch_template(text)
        self.assertEqual(added, EVENT_NAMES)
        assert yaml is not None
        doc = yaml.safe_load(out)
        maps = []

        def walk(v):
            if isinstance(v, dict):
                if v.get("map") in EVENT_NAMES:
                    maps.append(v["map"])
                for c in v.values():
                    walk(c)
            elif isinstance(v, list):
                for c in v:
                    walk(c)

        walk(doc)
        for name in EVENT_NAMES:
            self.assertEqual(maps.count(name), 2, name)  # one worldPartitions entry + one server set
        self.assertEqual(pem.patch_template(out), (out, []))


if __name__ == "__main__":
    unittest.main()
