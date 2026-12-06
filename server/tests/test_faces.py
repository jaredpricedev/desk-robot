"""Face packs: the built-in ones load, bad packs are refused, custom packs save and delete. No network."""

import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from brain import config, faces


class FacePackTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.patch = patch.object(faces, "CUSTOM_DIR", Path(self.dir.name) / "custom")
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.dir.cleanup()

    def test_builtin_packs_load_with_every_emotion(self):
        packs = {p["id"]: p for p in faces.list_packs()}
        self.assertIn("rocky", packs)
        for pid, p in packs.items():
            self.assertNotIn("error", p, pid)
            self.assertEqual(set(p["pack"]["emotions"]), set(faces.EMOTIONS), pid)

    def test_emotions_match_the_firmware(self):
        src = (Path(__file__).resolve().parents[2] / "firmware" / "src" / "face.cpp").read_text()
        names = re.search(r"kEmotionNames\[\] = \{(.*?)\};", src, re.S).group(1)
        self.assertEqual(re.findall(r'"(\w+)"', names), faces.EMOTIONS)
        self.assertEqual(config.EMOTIONS, faces.EMOTIONS)

    def test_bad_packs_are_refused(self):
        for bad in ({"emotions": {"grumpy": {}}}, {"emotions": {"happy": {"w": 500}}},
                    {"emotions": {"happy": {"fx": ["lasers"]}}}, {"mouth": "huge"}, {"glint": "yes"}, []):
            with self.assertRaises(ValueError, msg=bad):
                faces.clean(bad)

    def test_save_and_delete_custom(self):
        pid = faces.save_custom({"name": "My Face!", "emotions": {"happy": {"w": 40, "right": {"w": 30}}}})
        self.assertEqual(pid, "custom/my-face")
        self.assertEqual(faces.load(pid)["emotions"]["happy"]["right"], {"w": 30})
        self.assertEqual(faces.save_custom({"name": "My Face!"}), "custom/my-face-2")   # names don't collide
        with self.assertRaises(ValueError):
            faces.save_custom({"name": "x"}, "rocky")                                    # built-ins are read-only
        faces.delete_custom(pid)
        self.assertEqual(faces.load_or_default(pid)[0], "rocky")                        # gone: Rocky's own face

    def test_robot_message_drops_the_words(self):
        msg = faces.robot_message(faces.load("rocky"), save=False)
        self.assertEqual((msg["type"], msg["save"]), ("face", False))
        self.assertNotIn("description", msg["pack"])


class VariantTests(unittest.TestCase):
    """An emotion's other looks ("variants"), so the same emotion isn't the same face every time."""

    def test_variants_are_checked(self):
        ok = faces.clean({"emotions": {"happy": {"w": 36, "right": {"w": 30}, "fx": ["blush"],
                                                 "variants": [{"cheek": 20}, {"right": {}, "fx": []}]}}})
        self.assertEqual(ok["emotions"]["happy"]["variants"], [{"cheek": 20}, {"right": {}, "fx": []}])
        self.assertEqual(faces.look_count(ok, "happy"), 3)
        self.assertEqual(faces.look_count(ok, "sad"), 1)
        for bad in ({"happy": {"variants": [{"w": 500}]}}, {"happy": {"variants": [{"fx": ["lasers"]}]}},
                    {"happy": {"variants": [{}] * (faces.MAX_VARIANTS + 1)}}, {"happy": {"variants": {"w": 3}}},
                    {"happy": {"variants": ["big"]}}):
            with self.assertRaises(ValueError, msg=bad):
                faces.clean({"emotions": bad})

    def test_a_variant_lists_only_what_changes(self):
        pack = faces.clean({"emotions": {"happy": {"w": 36, "h": 30, "right": {"w": 30}, "fx": ["blush"],
                                                   "variants": [{"h": 20}, {"right": {}, "fx": []}]}}})
        self.assertEqual(faces.variant_look(pack, "happy", 0)["h"], 30)
        one = faces.variant_look(pack, "happy", 1)
        self.assertEqual((one["w"], one["h"], one["right"], one["fx"]), (36, 20, {"w": 30}, ["blush"]))
        two = faces.variant_look(pack, "happy", 2)
        self.assertEqual((two["h"], two["right"], two["fx"]), (30, {}, []))   # both eyes match, no flourishes
        self.assertNotIn("variants", two)

    def test_built_in_packs_have_three_looks_for_every_emotion_and_no_mouth(self):
        for name in ("rocky", "bean", "blocky", "visor"):
            pack = faces.load(name)
            self.assertEqual(pack["mouth"], "never", name)
            for e in faces.EMOTIONS:
                self.assertEqual(faces.look_count(pack, e), 3, (name, e))
                looks = [faces.variant_look(pack, e, v) for v in range(3)]
                self.assertEqual(len({repr(sorted(lk.items())) for lk in looks}), 3, (name, e))   # all different

    def test_the_robot_and_web_faces_carry_rockys_pack(self):
        """face.cpp (kRockyPack) and web/face.js (ROCKY_PACK) have Rocky's pack built in, for before the brain
        sends one: the same as faces/rocky.json."""
        import json
        root = Path(__file__).resolve().parents[2]
        want = faces.robot_message(faces.load("rocky"))["pack"]
        cpp = (root / "firmware" / "src" / "face.cpp").read_text()
        fw = json.loads(re.search(r'kRockyPack\[\] = R"json\((.*?)\)json"', cpp, re.S).group(1))
        self.assertEqual(fw, want)
        js = (root / "web" / "face.js").read_text()
        web = json.loads(re.search(r"const ROCKY_PACK = (\{.*?\}\});", js, re.S).group(1))
        self.assertEqual(web, want)

    def test_firmware_holds_as_many_looks(self):
        src = (Path(__file__).resolve().parents[2] / "firmware" / "src" / "face.h").read_text()
        self.assertEqual(int(re.search(r"kMaxLooks = (\d+)", src).group(1)), faces.MAX_VARIANTS + 1)


if __name__ == "__main__":
    unittest.main()
