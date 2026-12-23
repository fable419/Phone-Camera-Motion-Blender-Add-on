import importlib.util
import json
import sys
import threading
import types
import unittest
import urllib.error
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def load_addon():
    bpy = types.ModuleType("bpy")
    bpy.types = types.SimpleNamespace(
        Operator=type("Operator", (), {}),
        Panel=type("Panel", (), {}),
        Scene=type("Scene", (), {}),
    )
    bpy.props = types.ModuleType("bpy.props")
    bpy.props.BoolProperty = lambda **kwargs: None
    bpy.props.IntProperty = lambda **kwargs: None
    sys.modules["bpy"] = bpy
    sys.modules["bpy.props"] = bpy.props

    mathutils = types.ModuleType("mathutils")
    for name in ("Euler", "Matrix", "Vector"):
        setattr(mathutils, name, type(name, (), {}))
    sys.modules["mathutils"] = mathutils

    spec = importlib.util.spec_from_file_location(
        "phone_camera_motion", ROOT / "phone_camera_motion.py"
    )
    addon = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(addon)
    return addon


class PhoneMotionReceiverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.addon = load_addon()
        cls.addon._PHONE_KEY = "test-phone-key"
        cls.server = cls.addon._MotionServer(
            ("127.0.0.1", 0), cls.addon._MotionRequestHandler
        )
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = "http://127.0.0.1:{}".format(cls.server.server_address[1])

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=2)

    def post(self, payload):
        request = urllib.request.Request(
            self.base_url + "/motion",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            return urllib.request.urlopen(request, timeout=2).status
        except urllib.error.HTTPError as error:
            return error.code

    def test_phone_page_is_served(self):
        page = urllib.request.urlopen(self.base_url + "/", timeout=2).read().decode()
        self.assertIn("Start sensor stream", page)

    def test_rejects_wrong_key_and_invalid_pose(self):
        self.assertEqual(
            self.post({"key": "wrong", "orientation": [0, 0, 0]}), 403
        )
        self.assertEqual(
            self.post({"key": "test-phone-key", "orientation": [0, float("nan"), 0]}),
            400,
        )
        self.assertEqual(
            self.post({
                "key": "test-phone-key",
                "orientation": [0, 0, 0],
                "position": [1, 2],
            }),
            400,
        )

    def test_accepts_orientation_and_optional_position(self):
        self.assertEqual(
            self.post({
                "key": "test-phone-key",
                "orientation": [12, -3.5, 4],
                "position": [0.1, 0.2, 0.3],
            }),
            204,
        )
        self.assertEqual(
            self.addon._LATEST_POSE["orientation"], (12.0, -3.5, 4.0)
        )
        self.assertEqual(
            self.addon._LATEST_POSE["position"], (0.1, 0.2, 0.3)
        )


if __name__ == "__main__":
    unittest.main()
