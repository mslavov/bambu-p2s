"""Finite command set. Plan from live state, ask locally, recheck, then send once."""

import fcntl
import json
import secrets
import sys
import time
from contextlib import contextmanager

from scripts import lan, storage
from scripts.status import status


def selected(view, slots):
    if not slots or len(set(slots)) != len(slots) or not set(slots) <= {1, 2, 3, 4}:
        raise ValueError("Choose distinct physical AMS slots 1–4 in slicer order.")
    units = view["ams"]
    if len(units) != 1 or units[0]["id"] != 0:
        raise ValueError("Expected one AMS 2 Pro (unit 0).")
    mapping = []
    for number in slots:
        matches = [s for s in units[0]["slots"] if s["slot"] == number]
        if len(matches) != 1 or not matches[0]["present"]:
            raise ValueError(f"Cannot confirm filament in AMS slot {number}.")
        slot = matches[0]
        if slot["material"] != "PLA" or slot["profile"] != "GFA00" or not slot["color"]:
            raise ValueError(f"Cannot verify Bambu PLA Basic in AMS slot {number}.")
        mapping.append({k: slot[k] for k in ("slot", "material", "color", "profile")})
    return mapping


def project(job, slots):
    if job["filaments"] != list(range(1, len(slots) + 1)):
        raise ValueError("Specify one slot per filament, in slicer order.")
    remote = storage.name(job)
    ids = [s - 1 for s in slots]
    return {
        "command": "project_file",
        "param": "Metadata/plate_1.gcode",
        "file": remote,
        "url": "ftp://" + remote,
        "subtask_name": remote.removesuffix(".gcode.3mf"),
        "md5": "from_sd_card",
        "use_ams": True,
        "ams_mapping": ids,
        "ams_mapping2": [{"ams_id": 0, "slot_id": s} for s in ids],
        "bed_type": "textured_plate",
        "bed_leveling": True,
        "auto_bed_leveling": 1,
        "flow_cali": True,
        "extrude_cali_flag": 1,
        "nozzle_offset_cali": 2,
        "layer_inspect": True,
        "vibration_cali": False,
        "timelapse": False,
        "project_id": "0",
        "profile_id": "0",
        "task_id": "0",
        "subtask_id": "0",
    }


def command(action, slots, heat, job):
    if action == "start":
        return project(job, slots)
    if action in ("pause", "resume", "stop"):
        return {"command": action}
    if action in ("load", "unload"):
        unload = action == "unload"
        target = 255 if unload else slots[0] - 1
        temp = 210 if unload else -1
        return {
            "command": "ams_change_filament",
            "ams_id": 0,
            "slot_id": target,
            "target": target,
            "curr_temp": temp,
            "tar_temp": temp,
            "soft_temp": 0,
        }
    if action == "home":
        line = "G28"
    elif action == "cooldown":
        line = "M104 S0\nM140 S0"
    elif action == "heat":
        part, target = heat
        if (
            part not in ("bed", "nozzle")
            or type(target) is not int
            or not 1 <= target <= {"bed": 60, "nozzle": 220}[part]
        ):
            raise ValueError("PLA limits: bed 1–60 °C, nozzle 1–220 °C. Use cooldown for off.")
        line = f"{'M104' if part == 'nozzle' else 'M140'} S{target}"
    else:
        raise ValueError("Unsupported action.")
    return {"command": "gcode_line", "param": line + "\n"}


def plan(action, view, *, slots=(), heat=None, job=None):
    states = {"pause": ("RUNNING",), "resume": ("PAUSE",), "stop": ("RUNNING", "PREPARE", "PAUSE")}
    if view["state"] not in states.get(action, ("IDLE", "FINISH")):
        raise ValueError(f"{action} blocked by printer state. Check status.")
    if action not in ("pause", "stop", "cooldown"):
        if (
            view["print_error"] not in (0, "0")
            or view["motion_error"] not in (0, "0")
            or view["hms"] != []
        ):
            raise ValueError("Unconfirmed health or printer warning. Inspect the touchscreen.")
        if action != "resume" and (
            view["ams_status"] not in (0, "0") or view["stage"] not in (-1, 255)
        ):
            raise ValueError("Printer or AMS busy, or stage unknown.")
    intent = {"action": action, "state": view["state"], "current_job": view["job"]}
    if action in states:
        if not view["job"]:
            raise ValueError("Missing active job identity. Use the touchscreen.")
        intent["job_id"] = view["job_id"]
    if action in ("load", "unload", "start"):
        active = view["active_tray_id"]
        intent["active_tray_id"] = active
        if action == "unload":
            if active not in range(4):
                raise ValueError("No confirmed AMS filament to unload.")
            slots = [active + 1]
        if action == "load" and active != 255:
            raise ValueError("Unload current filament first, or check tray state.")
        if action == "start" and active not in (0, 1, 2, 3, 255):
            raise ValueError("Unknown or external feed; check AMS.")
        intent["ams"] = selected(view, slots)
    if action == "start":
        if float(view["nozzle_mm"] or 0) != 0.4:
            raise ValueError("Need a confirmed 0.4 mm nozzle.")
        intent["job"] = job
        for spool, grams, color in zip(
            intent["ams"], job["grams_by_filament"], job["colors"], strict=True
        ):
            spool["estimated_g"] = grams
            spool["slicer_color"] = color
    intent["request"] = command(action, slots, heat, job)
    return intent


def confirm(intent):
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("Execution requires the adult operator at an interactive terminal.")
    print(json.dumps(intent, indent=2))
    print(
        "ADULT: Check printer, job and slots. Keep hands clear. Heating and motion may start.\nFor start: trusted slice, empty clean Textured PEI plate seated. Stay for layer 1.\nFor maintenance: supervise until cool; use cooldown when finished. Stop cancels the print."
    )
    token = f"{intent['action'].upper()} {secrets.token_hex(3)}"
    if input(f"Type {token} to confirm this action once: ") != token:
        raise ValueError("Cancelled.")


@contextmanager
def exclusive():
    with lan.CONFIG.open("rb") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Another printer action is pending.") from None
        yield


def run(printer, action, *, execute=False, path=None, **options):
    def current():
        view = status(lan.exchange(printer))
        intent = plan(action, view, **options)
        if path:
            intent["local_file"] = str(path.resolve())
            intent["usb_detected"] = view["usb_mounted"]
        return intent

    if not execute:
        return {"preview_only": current()}
    with exclusive():
        intent = current()
        if path and not intent["usb_detected"]:
            raise ValueError("No USB storage reported. Check the printer touchscreen.")
        then = time.monotonic()
        confirm(intent)
        if action == "start":
            storage.transfer(printer, path, options["job"])
        check = current()
        if check != intent or time.monotonic() - then > 120:
            raise ValueError("State changed or approval expired. Review again.")
        return lan.exchange(printer, intent["request"])
