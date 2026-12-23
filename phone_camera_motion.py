bl_info = {
    "name": "Phone Camera Motion",
    "author": "OpenAI",
    "version": (1, 0, 0),
    "blender": (3, 6, 0),
    "location": "View3D > Sidebar > Phone Motion",
    "description": "Stream phone orientation or 6-DoF pose data to the scene camera",
    "category": "Animation",
}

import hmac
import json
import math
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import bpy
from mathutils import Euler, Matrix, Vector
from bpy.props import BoolProperty, IntProperty


_SERVER = None
_SERVER_THREAD = None
_PHONE_KEY = None
_LATEST_LOCK = threading.Lock()
_LATEST_POSE = None
_SEQUENCE = 0
_TIMER_RUNNING = False
_CALIBRATE_REQUESTED = False
_REFERENCE_ORIENTATION = None
_REFERENCE_POSITION = None
_BASE_WORLD_MATRIX = None
_LAST_SEQUENCE = 0
_RECORD_START_TIME = None
_RECORD_START_FRAME = None
_LAST_KEYFRAME = None
_SENSOR_SCRIPT = r"""
<!doctype html>
<html lang="en">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
<meta name="theme-color" content="#20242a">
<title>Phone Camera Motion</title>
<style>
body{font:16px system-ui,sans-serif;max-width:34rem;margin:2rem auto;padding:0 1rem;background:#20242a;color:#eee}
input,button{font:inherit;padding:.7rem;margin:.25rem 0;border-radius:.4rem;border:1px solid #68717d}
input{width:calc(100% - 1.6rem);background:#303640;color:#fff}
button{background:#356eae;color:white;border:0;width:100%}
#status{min-height:1.5em;color:#a8d7a8}
</style>
<h1>Phone Camera Motion</h1>
<p>Paste the phone key shown in Blender, then start the sensor stream.</p>
<input id="key" type="password" autocomplete="off" placeholder="Phone key">
<button id="start">Start sensor stream</button>
<p id="status">Waiting to connect.</p>
<script>
const status = document.getElementById("status");
let key = "";
let latest = null;
let sending = false;
let samples = 0;
document.getElementById("start").onclick = async () => {
  key = document.getElementById("key").value.trim();
  if (!key) { status.textContent = "Enter the phone key from Blender."; return; }
  if (typeof DeviceOrientationEvent === "undefined") {
    status.textContent = "This browser does not provide orientation sensors."; return;
  }
  if (typeof DeviceOrientationEvent.requestPermission === "function") {
    try {
      if (await DeviceOrientationEvent.requestPermission() !== "granted") {
        status.textContent = "Sensor permission was not granted."; return;
      }
    } catch (error) { status.textContent = "Could not request sensor permission."; return; }
  }
  window.addEventListener("deviceorientation", event => {
    if ([event.alpha, event.beta, event.gamma].some(value => value === null)) return;
    latest = [event.alpha, event.beta, event.gamma];
  });
  status.textContent = "Sensor enabled; waiting for orientation data...";
  setInterval(async () => {
    if (!latest || sending) return;
    sending = true;
    try {
      const response = await fetch("/motion", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({key, orientation: latest})
      });
      if (!response.ok) throw new Error("HTTP " + response.status);
      samples++;
      status.textContent = "Streaming phone orientation (" + samples + " updates).";
    } catch (error) {
      status.textContent = "Connection lost: " + error.message;
    } finally { sending = false; }
  }, 50);
};
</script>
"""


def _finite_vector(value, length):
    if not isinstance(value, list) or len(value) != length:
        return None
    if any(isinstance(item, bool) or not isinstance(item, (int, float))
           or not math.isfinite(item) for item in value):
        return None
    return tuple(float(item) for item in value)


class _MotionServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


class _MotionRequestHandler(BaseHTTPRequestHandler):
    server_version = "PhoneCameraMotion/1.0"

    def log_message(self, format_string, *args):
        pass

    def _respond(self, status, body, content_type="text/plain; charset=utf-8"):
        encoded = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self):
        if self.path not in ("/", "/index.html"):
            self._respond(404, "Not found")
            return
        self._respond(200, _SENSOR_SCRIPT, "text/html; charset=utf-8")

    def do_POST(self):
        global _LATEST_POSE, _SEQUENCE
        if self.path != "/motion":
            self._respond(404, "Not found")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._respond(400, "Invalid content length")
            return
        if length < 1 or length > 16384:
            self._respond(413, "Request body must be between 1 and 16384 bytes")
            return
        try:
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._respond(400, "Invalid JSON")
            return
        if not isinstance(payload, dict) or not isinstance(payload.get("key"), str):
            self._respond(400, "A phone key and pose are required")
            return
        if not _PHONE_KEY or not hmac.compare_digest(payload["key"], _PHONE_KEY):
            self._respond(403, "Invalid phone key")
            return
        orientation = _finite_vector(payload.get("orientation"), 3)
        position = payload.get("position")
        if orientation is None or any(abs(angle) > 360000 for angle in orientation):
            self._respond(400, "Orientation must contain three finite angles in degrees")
            return
        if position is not None:
            position = _finite_vector(position, 3)
            if position is None:
                self._respond(400, "Position must contain three finite values in meters")
                return
        with _LATEST_LOCK:
            _SEQUENCE += 1
            _LATEST_POSE = {
                "orientation": orientation,
                "position": position,
                "received": time.monotonic(),
                "sequence": _SEQUENCE,
            }
        self._respond(204, "")


def _local_ip():
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        probe.connect(("192.0.2.1", 1))
        return probe.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        probe.close()


def _reset_capture():
    global _REFERENCE_ORIENTATION, _REFERENCE_POSITION, _BASE_WORLD_MATRIX
    global _LAST_SEQUENCE, _RECORD_START_TIME, _RECORD_START_FRAME, _LAST_KEYFRAME
    global _LATEST_POSE, _SEQUENCE
    _REFERENCE_ORIENTATION = None
    _REFERENCE_POSITION = None
    _BASE_WORLD_MATRIX = None
    _LAST_SEQUENCE = 0
    _RECORD_START_TIME = None
    _RECORD_START_FRAME = None
    _LAST_KEYFRAME = None
    with _LATEST_LOCK:
        _LATEST_POSE = None
        _SEQUENCE = 0


def _start_server(port):
    global _SERVER, _SERVER_THREAD, _PHONE_KEY, _TIMER_RUNNING
    if _SERVER is not None:
        raise RuntimeError("The phone motion server is already running")
    _PHONE_KEY = secrets.token_urlsafe(12)
    _reset_capture()
    _SERVER = _MotionServer(("0.0.0.0", port), _MotionRequestHandler)
    _SERVER_THREAD = threading.Thread(target=_SERVER.serve_forever, daemon=True)
    _SERVER_THREAD.start()
    _TIMER_RUNNING = True
    bpy.app.timers.register(_update_camera, first_interval=0.05)


def _stop_server():
    global _SERVER, _SERVER_THREAD, _PHONE_KEY, _TIMER_RUNNING
    if _SERVER is not None:
        _SERVER.shutdown()
        _SERVER.server_close()
        _SERVER = None
    if _SERVER_THREAD is not None:
        _SERVER_THREAD.join(timeout=2.0)
        _SERVER_THREAD = None
    _PHONE_KEY = None
    _TIMER_RUNNING = False
    if bpy.app.timers.is_registered(_update_camera):
        bpy.app.timers.unregister(_update_camera)
    for scene in bpy.data.scenes:
        if hasattr(scene, "phone_motion_recording"):
            scene.phone_motion_recording = False


def _sensor_quaternion(orientation):
    alpha, beta, gamma = (math.radians(value) for value in orientation)
    return Euler((alpha, beta, gamma), "ZXY").to_quaternion()


def _set_camera_world_pose(camera, world_matrix):
    local_matrix = world_matrix
    if camera.parent:
        local_matrix = camera.parent.matrix_world.inverted_safe() @ world_matrix
    location, rotation, scale = local_matrix.decompose()
    camera.location = location
    camera.rotation_mode = "QUATERNION"
    camera.rotation_quaternion = rotation
    camera.scale = scale


def _update_camera():
    global _CALIBRATE_REQUESTED, _REFERENCE_ORIENTATION, _REFERENCE_POSITION
    global _BASE_WORLD_MATRIX, _LAST_SEQUENCE, _RECORD_START_TIME
    global _RECORD_START_FRAME, _LAST_KEYFRAME, _TIMER_RUNNING
    if not _TIMER_RUNNING:
        return None
    with _LATEST_LOCK:
        pose = dict(_LATEST_POSE) if _LATEST_POSE else None
    if pose is None or pose["sequence"] == _LAST_SEQUENCE:
        return 0.05
    camera = bpy.context.scene.camera
    if camera is None:
        return 0.05
    orientation = _sensor_quaternion(pose["orientation"])
    if _BASE_WORLD_MATRIX is None or _CALIBRATE_REQUESTED:
        _REFERENCE_ORIENTATION = orientation
        _REFERENCE_POSITION = pose["position"]
        _BASE_WORLD_MATRIX = camera.matrix_world.copy()
        _CALIBRATE_REQUESTED = False
    delta_rotation = orientation @ _REFERENCE_ORIENTATION.inverted()
    base_location, base_rotation, base_scale = _BASE_WORLD_MATRIX.decompose()
    world_rotation = delta_rotation @ base_rotation
    world_location = base_location.copy()
    if pose["position"] is not None and _REFERENCE_POSITION is None:
        _REFERENCE_POSITION = pose["position"]
    if pose["position"] is not None:
        offset = Vector(pose["position"]) - Vector(_REFERENCE_POSITION)
        world_location += offset * 1.0
    world_matrix = Matrix.LocRotScale(world_location, world_rotation, base_scale)
    scene = bpy.context.scene
    frame = None
    if scene.phone_motion_recording:
        if _RECORD_START_TIME is None:
            _RECORD_START_TIME = pose["received"]
            _RECORD_START_FRAME = scene.frame_current
        frame = _RECORD_START_FRAME + round(
            (pose["received"] - _RECORD_START_TIME) * scene.render.fps
            / scene.render.fps_base
        )
        if frame != scene.frame_current:
            scene.frame_set(frame)
    _set_camera_world_pose(camera, world_matrix)
    _LAST_SEQUENCE = pose["sequence"]
    if frame is not None and frame != _LAST_KEYFRAME:
        camera.keyframe_insert(data_path="location", frame=frame)
        camera.keyframe_insert(data_path="rotation_quaternion", frame=frame)
        _LAST_KEYFRAME = frame
    return 0.05


class PHONE_MOTION_OT_start(bpy.types.Operator):
    bl_idname = "phone_motion.start"
    bl_label = "Start Phone Receiver"
    bl_description = "Start the local receiver and show the phone connection details"

    def execute(self, context):
        try:
            _start_server(context.scene.phone_motion_port)
        except OSError as error:
            self.report({"ERROR"}, "Could not start receiver: " + str(error))
            return {"CANCELLED"}
        self.report({"INFO"}, "Phone page: http://{}:{}".format(
            _local_ip(), context.scene.phone_motion_port
        ))
        return {"FINISHED"}


class PHONE_MOTION_OT_stop(bpy.types.Operator):
    bl_idname = "phone_motion.stop"
    bl_label = "Stop Receiver"
    bl_description = "Stop the phone receiver"

    def execute(self, context):
        _stop_server()
        return {"FINISHED"}


class PHONE_MOTION_OT_calibrate(bpy.types.Operator):
    bl_idname = "phone_motion.calibrate"
    bl_label = "Calibrate to Current Camera"
    bl_description = "Use the next phone pose as the rotation and position reference"

    def execute(self, context):
        global _CALIBRATE_REQUESTED
        if _SERVER is None:
            self.report({"ERROR"}, "Start the receiver before calibrating")
            return {"CANCELLED"}
        _CALIBRATE_REQUESTED = True
        return {"FINISHED"}


class PHONE_MOTION_OT_toggle_recording(bpy.types.Operator):
    bl_idname = "phone_motion.toggle_recording"
    bl_label = "Start Recording"
    bl_description = "Record phone motion as camera keyframes"

    def execute(self, context):
        scene = context.scene
        if _SERVER is None:
            self.report({"ERROR"}, "Start the receiver before recording")
            return {"CANCELLED"}
        if not scene.phone_motion_recording:
            global _RECORD_START_TIME, _RECORD_START_FRAME, _LAST_KEYFRAME
            _RECORD_START_TIME = None
            _RECORD_START_FRAME = None
            _LAST_KEYFRAME = None
            scene.phone_motion_recording = True
            self.report({"INFO"}, "Recording phone motion")
        else:
            scene.phone_motion_recording = False
            self.report({"INFO"}, "Phone motion recording stopped")
        return {"FINISHED"}


class PHONE_MOTION_PT_panel(bpy.types.Panel):
    bl_label = "Phone Camera Motion"
    bl_idname = "PHONE_MOTION_PT_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Phone Motion"

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        if _SERVER is None:
            layout.prop(scene, "phone_motion_port")
            layout.operator("phone_motion.start", icon="PLAY")
        else:
            layout.label(text="Phone page: http://{}:{}".format(
                _local_ip(), scene.phone_motion_port
            ), icon="URL")
            layout.label(text="Phone key: " + _PHONE_KEY, icon="KEY_HLT")
            layout.operator("phone_motion.stop", icon="CANCEL")
            layout.operator("phone_motion.calibrate", icon="ORIENTATION_GIMBAL")
            layout.operator(
                "phone_motion.toggle_recording",
                text="Stop Recording" if scene.phone_motion_recording else "Record Keyframes",
                icon="REC" if scene.phone_motion_recording else "KEYFRAME",
            )
        layout.separator()
        layout.label(text="Target: active scene camera")
        layout.label(text="Browser sensor streams rotation; 6-DoF clients may send position.")
        layout.label(text="Keep Blender and phone on the same trusted network.")


_CLASSES = (
    PHONE_MOTION_OT_start,
    PHONE_MOTION_OT_stop,
    PHONE_MOTION_OT_calibrate,
    PHONE_MOTION_OT_toggle_recording,
    PHONE_MOTION_PT_panel,
)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    bpy.types.Scene.phone_motion_port = IntProperty(
        name="Port", description="Local HTTP port for the phone connection",
        default=8765, min=1024, max=65535,
    )
    bpy.types.Scene.phone_motion_recording = BoolProperty(
        name="Recording", default=False, options={"HIDDEN"},
    )


def unregister():
    _stop_server()
    for property_name in ("phone_motion_port", "phone_motion_recording"):
        if hasattr(bpy.types.Scene, property_name):
            delattr(bpy.types.Scene, property_name)
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
