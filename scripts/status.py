"""Project only operational fields; never return raw reports, credentials or RFID IDs."""

# P2S HMS 0500-0100-0003-0004 concerns video storage only, not the print file.
VIDEO_SPACE = {"attr": 0x05000100, "code": 0x00030004}


def print_fault(view):
    return (
        view["print_error"] not in (0, "0")
        or view["motion_error"] not in (0, "0")
        or view["hms"] not in ([], [VIDEO_SPACE])
    )


def status(p):
    ams = p.get("ams", {})
    exist = ams.get("tray_exist_bits")
    if isinstance(exist, str):
        exist = int(exist, 16)
    units = []
    for unit in ams.get("ams", []):
        index = int(unit["id"])
        slots = []
        for tray in unit.get("tray", []):
            n = int(tray["id"])
            if not (0 <= n < 4 and 0 <= index < 4):
                continue
            slots.append(
                {
                    "slot": n + 1,
                    "present": None if exist is None else bool(exist & (1 << (4 * index + n))),
                    "material": tray.get("tray_type"),
                    "profile": tray.get("tray_info_idx"),
                    "color": tray.get("tray_color"),
                    "remaining_pct": tray.get("remain"),
                }
            )
        units.append(
            {
                "id": index,
                "humidity_pct": unit.get("humidity_raw"),
                "temp_c": unit.get("temp"),
                "slots": slots,
            }
        )
    actual, target = p.get("nozzle_temper"), p.get("nozzle_target_temper")
    device = p.get("device", {})
    extruders = device.get("extruder", {}).get("info", [])
    active = ams.get("tray_now")
    if len(extruders) == 1:
        ext = extruders[0]
        if "temp" in ext:
            packed = int(ext["temp"])
            actual, target = packed & 65535, packed >> 16
        if "snow" in ext:
            raw = int(ext["snow"])
            active = 254 if raw == 65280 or ext.get("hnow") == 254 else raw & 255
    nozzles = device.get("nozzle", {}).get("info", [])
    diameter = nozzles[0].get("diameter") if len(nozzles) == 1 else None
    camera = p.get("ipcam", {})
    # The timelapse allowance can be negative even with ample space on a small drive.
    allowance = camera.get("tl_external_free_kb")
    ctc = device.get("ctc", {}).get("info", {})
    return {
        "stage": p.get("stg_cur"),
        "usb_total_kb": camera.get("tl_external_total_kb"),
        "usb_mounted": p.get("sdcard") is True,
        "timelapse_free_kb": allowance if isinstance(allowance, int) and allowance >= 0 else None,
        "state": p.get("gcode_state"),
        "job": p.get("subtask_name"),
        "job_id": p.get("subtask_id"),
        "percent": p.get("mc_percent"),
        "layer": p.get("layer_num"),
        "layers": p.get("total_layer_num"),
        "minutes_left": p.get("mc_remaining_time"),
        "bed_c": p.get("bed_temper"),
        "bed_target_c": p.get("bed_target_temper"),
        "nozzle_c": actual,
        "nozzle_target_c": target,
        "nozzle_mm": diameter or p.get("nozzle_diameter"),
        "chamber_c": p.get("chamber_temper", ctc.get("temp")),
        "print_error": p.get("print_error"),
        "motion_error": p.get("mc_print_error_code"),
        "hms": [{k: item.get(k) for k in ("attr", "code")} for item in p.get("hms", [])]
        if "hms" in p
        else None,
        "ams_status": p.get("ams_status"),
        "active_tray_id": int(active) if active is not None else None,
        "ams": units,
    }
