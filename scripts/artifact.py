"""Offline Bambu Studio slicing and compatibility checks for trusted P2S jobs.

Preset flattening and CLI invocation adapted from workshop's src/workshop/slicer.py.
Metadata and checksums cannot establish the safety or provenance of executable G-code.
"""

import hashlib
import io
import json
import os
import re
import stat
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
import zlib
from contextlib import contextmanager
from pathlib import Path

PROFILES = Path("/opt/bambustudio-bin/resources/profiles/BBL")
MACHINE = "Bambu Lab P2S 0.4 nozzle"
PROCESS = "0.20mm Standard @BBL P2S"
FILAMENT = "Bambu PLA Basic @BBL P2S"
BED = "Textured PEI Plate"
GCODE = "Metadata/plate_1.gcode"
MODEL_PARTS = {"3D/3dmodel.model", "[Content_Types].xml", "_rels/.rels"}

MAX_INPUT = 128 * 1024**2
MAX_EXPANDED = 512 * 1024**2
MAX_METADATA = 2 * 1024**2
MAX_MEMBERS = 1024

# Pin the checked values independently of installed presets: a changed preset
# must not silently change which jobs pass inspection.
WALL_COUNTS = (2, 4)
SETTINGS = {
    "printer_model": "Bambu Lab P2S",
    "printer_settings_id": MACHINE,
    "printer_variant": "0.4",
    "print_settings_id": PROCESS,
    "curr_bed_type": BED,
    "layer_height": "0.2",
    "initial_layer_print_height": "0.2",
    "sparse_infill_density": "15%",
}


def _read_input(path: Path) -> bytes:
    if not path.is_file() or path.stat().st_size > MAX_INPUT:
        raise ValueError("Missing, non-regular or oversized input")
    with path.open("rb") as stream:
        data = stream.read(MAX_INPUT + 1)
    if not data or len(data) > MAX_INPUT:
        raise ValueError("Empty or oversized input")
    return data


@contextmanager
def _archive(data: bytes):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members) > MAX_MEMBERS or sum(m.file_size for m in members) > MAX_EXPANDED:
                raise ValueError("3MF exceeds unpacked size or member count limit")
            if not MODEL_PARTS.issubset(m.filename for m in members if m.file_size):
                raise ValueError("Missing 3MF model parts")
            seen = set()
            for member in members:
                name = member.orig_filename
                if (
                    name != member.filename
                    or name.casefold() in seen
                    or any(p in ("", ".", "..") for p in name.split("/"))
                    or "\\" in name
                    or ":" in name
                    or stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFREG)
                    or member.flag_bits & 1
                    or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                ):
                    raise ValueError("Unexpected or duplicate 3MF member")
                seen.add(name.casefold())
            if archive.testzip() is not None:
                raise ValueError("Corrupt 3MF member")
            yield archive
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, KeyError) as exc:
        raise ValueError("Invalid or incomplete 3MF archive") from exc


def _metadata(archive: zipfile.ZipFile, name: str) -> str:
    if archive.getinfo(name).file_size > MAX_METADATA:
        raise ValueError(f"Oversized {name}")
    return archive.read(name).decode("utf-8")


def _unique(items: list) -> dict:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("Duplicate metadata key")
    return result


def _check(actual: dict, expected: dict) -> None:
    for key, value in expected.items():
        if actual.get(key) != value:
            raise ValueError(f"Missing or mismatched {key}")


def _json(archive: zipfile.ZipFile, name: str) -> dict:
    data = json.loads(_metadata(archive, name), object_pairs_hook=_unique)
    if not isinstance(data, dict) or not data:
        raise ValueError(f"Invalid {name}")
    return data


def _plate(archive: zipfile.ZipFile, name: str, expected: dict) -> tuple[ET.Element, dict]:
    xml = _metadata(archive, f"Metadata/{name}.config")
    if "<!" in xml:
        raise ValueError("Unsupported XML declaration")
    root = ET.fromstring(xml)
    plates = root.findall("plate")
    if root.tag != "config" or len(plates) != 1:
        raise ValueError("Expected a single plate")
    plate = plates[0]
    fields = _unique([(m.attrib["key"], m.attrib["value"]) for m in plate.findall("metadata")])
    _check(fields, expected)
    return plate, fields


def _gcode(archive: zipfile.ZipFile) -> tuple[str, dict]:
    with archive.open(GCODE) as stream:
        prefix = stream.read(MAX_METADATA)
        digest = hashlib.md5(prefix, usedforsecurity=False)  # Studio's bundled checksum
        tail = prefix[-100:]
        while chunk := stream.read(1024**2):
            digest.update(chunk)
            tail = tail[-100:] + chunk[-100:]
    if digest.hexdigest() != _metadata(archive, GCODE + ".md5").strip().lower():
        raise ValueError("G-code checksum mismatch")
    start, marker, body = prefix.partition(b"; EXECUTABLE_BLOCK_START\n")
    if (
        not marker
        or b"\nG1 " not in body
        or not tail.rstrip().endswith(b"\n; EXECUTABLE_BLOCK_END")
    ):
        raise ValueError("Missing or truncated G-code executable block")
    header, config = start.decode().strip().split("; HEADER_BLOCK_END\n\n; CONFIG_BLOCK_START\n")
    if any(not line.startswith("; ") for line in (header + config).splitlines()):
        raise ValueError("Unexpected instructions before executable block")
    if not header.startswith("; HEADER_BLOCK_START\n; BambuStudio ") or not config.endswith(
        "\n; CONFIG_BLOCK_END"
    ):
        raise ValueError("Missing Bambu Studio G-code settings")
    settings = _unique(
        [line.removeprefix("; ").split(" = ", 1) for line in config.splitlines()[:-1]]
    )
    return header, settings


def _centigrams(text: str) -> int:
    if not re.fullmatch(r"[0-9]{1,6}\.[0-9]{2}", text) or float(text) <= 0:
        raise ValueError("Invalid filament weight")
    return int(text.replace(".", ""))


def _materials(plate: ET.Element) -> tuple[list[int], list[int], list[str]]:
    # AMS mapping is by 1-based slicer ID, not XML order or tool-change sequence.
    spools = _unique([(f.attrib["id"], f.attrib) for f in plate.findall("filament")])
    count = len(spools)
    ids = list(range(1, count + 1))
    if not 1 <= count <= 4 or set(spools) != set(map(str, ids)):
        raise ValueError("Expected consecutive filament indices 1..n (up to 4)")
    weights, colors = [], []
    for index in ids:
        spool = spools[str(index)]
        _check(
            spool,
            {
                "type": "PLA",
                "tray_info_idx": "GFA00",
                "nozzle_diameter": "0.40",
                "volume_type": "Standard",
            },
        )
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", spool["color"]):
            raise ValueError("Invalid filament color")
        colors.append(spool["color"])
        weights.append(_centigrams(spool["used_g"]))
    return ids, weights, colors


def _duration(header: str, prediction: str) -> str:
    [duration] = re.findall(
        r"^; model printing time: [^;\n]+; total estimated time: (.+)$", header, re.MULTILINE
    )
    time = re.fullmatch(r"(?:([0-9]+)d ?)?(?:([0-9]+)h ?)?(?:([0-9]+)m ?)?(?:([0-9]+)s)?", duration)
    if not time:
        raise ValueError("Invalid duration")
    seconds = sum(int(v) * k for v, k in zip(time.groups("0"), (86400, 3600, 60, 1)))
    if not seconds or str(seconds) != prediction:
        raise ValueError("Inconsistent duration")
    return duration


def _settings(archive: zipfile.ZipFile, settings: dict, colors: list[str]) -> dict:
    count = len(colors)
    vectors = {
        "nozzle_diameter": ["0.4"],
        "filament_settings_id": [FILAMENT] * count,
        "filament_ids": ["GFA00"] * count,
        "filament_type": ["PLA"] * count,
        "filament_colour": colors,
        "filament_map": ["1"] * count,
        "nozzle_temperature": ["220"] * count,
        "nozzle_temperature_initial_layer": ["220"] * count,
        "textured_plate_temp": ["55"] * count,
        "textured_plate_temp_initial_layer": ["55"] * count,
    }
    walls = settings.get("wall_loops")
    if walls not in map(str, WALL_COUNTS):
        raise ValueError("Missing or unsupported wall_loops")
    _check(settings, SETTINGS)
    for key, values in vectors.items():
        if key == "filament_settings_id":
            values = [f'"{v}"' for v in values]
        separator = ";" if key.startswith("filament_") and key != "filament_map" else ","
        _check(settings, {key: separator.join(values)})
    project = _json(archive, "Metadata/project_settings.config")
    # The project stores temperatures for all three extruder variants, the G-code only one.
    for key in ("nozzle_temperature", "nozzle_temperature_initial_layer"):
        vectors[key] *= 3
    # Studio's project default is one nozzle; the plate expands that per material.
    vectors["filament_map"] = ["1"]
    expected = {**SETTINGS, "wall_loops": walls, **vectors}
    _check(project, expected)
    return {k: settings[k] for k in expected}


def _inspect(archive: zipfile.ZipFile) -> dict:
    names = archive.namelist()
    if [n for n in names if n.lower().endswith(".gcode")] != [GCODE] or any(
        re.match(r"Metadata/plate_(?!1[._])", n, re.IGNORECASE) for n in names
    ):
        raise ValueError("Expected only Metadata/plate_1.gcode")
    _, model = _plate(archive, "model_settings", {"plater_id": "1", "gcode_file": GCODE})
    plate, fields = _plate(
        archive,
        "slice_info",
        {
            "index": "1",
            "nozzle_diameters": "0.4",
            "outside": "false",
            "enable_filament_dynamic_map": "false",
        },
    )
    objects = plate.findall("object")
    if not objects or any(obj.get("skipped") != "false" for obj in objects):
        raise ValueError("Empty plate or skipped object")
    ids, weights, colors = _materials(plate)
    for metadata in (model, fields):
        _check(metadata, {"filament_maps": " ".join(["1"] * len(ids))})
    total = _centigrams(fields["weight"])
    # Studio rounds each material and the overall plate independently.
    if abs(total - sum(weights)) > len(ids) // 2:
        raise ValueError("Inconsistent plate weight")
    preview = _json(archive, "Metadata/plate_1.json")
    _check(
        preview,
        {
            "bed_type": "textured_plate",
            "filament_ids": list(range(len(ids))),
            "filament_colors": colors,
        },
    )
    nozzle = preview.get("nozzle_diameter")
    if not isinstance(nozzle, float) or not 0.399999 <= nozzle <= 0.400001:
        raise ValueError("Invalid preview nozzle diameter")
    sequence = _json(archive, "Metadata/filament_sequence.json")
    if set(sequence) != {"plate_1"} or not isinstance(sequence["plate_1"], dict):
        raise ValueError("Expected a single plate sequence")
    tools = sequence["plate_1"]["sequence"]
    if (
        not isinstance(tools, list)
        or not all(type(i) is int for i in tools)
        or set(tools) != set(ids)
    ):
        raise ValueError("Inconsistent filament sequence")
    header, settings = _gcode(archive)
    if re.findall(r"^; filament: (.*)$", header, re.MULTILINE) != [",".join(map(str, ids))]:
        raise ValueError("Inconsistent G-code filament indices")
    [line] = re.findall(r"^; total filament weight \[g\] : (.*)$", header, re.MULTILINE)
    if [_centigrams(w) for w in line.split(",")] != weights:
        raise ValueError("Inconsistent G-code filament weight")
    return {
        "grams": total / 100,
        "duration": _duration(header, fields["prediction"]),
        "filaments": ids,
        "colors": colors,
        "grams_by_filament": [w / 100 for w in weights],
        "settings": _settings(archive, settings, colors),
    }


def inspect_job(path: Path) -> dict:
    """Check one trusted Studio plate; bind its summary to the exact archive bytes."""
    try:
        data = _read_input(path)
        with _archive(data) as archive:
            return {"sha256": hashlib.sha256(data).hexdigest(), **_inspect(archive)}
    except (OSError, ET.ParseError) as exc:
        raise ValueError("Unreadable job or malformed plate metadata") from exc


def _flatten(kind: str, name: str) -> dict:
    if not isinstance(name, str) or not name or Path(name).name != name:
        raise ValueError("Invalid preset name")
    preset = json.loads((PROFILES / kind / f"{name}.json").read_text())
    if (
        not isinstance(preset, dict)
        or not preset
        or not isinstance(preset.get("include", []), list)
    ):
        raise ValueError("Invalid preset")
    parent = preset.pop("inherits", None)
    merged = _flatten(kind, parent) if parent else {}
    for included in preset.pop("include", []):
        merged.update(_flatten(kind, included))
    return {**merged, **preset}


def slice_model(model: Path, output: Path, *, walls: int = 2) -> dict:
    """Slice a plain 3MF or STL as one material; publish only a verified new archive."""
    if type(walls) is not int or walls not in WALL_COUNTS:
        raise ValueError("Choose 2 or 4 walls")
    try:
        if output.exists() or output.is_symlink():
            raise ValueError("Output already exists")
        extension = model.suffix.lower()
        if extension not in {".3mf", ".stl"}:
            raise ValueError("Expected a plain 3MF or STL model")
        data = _read_input(model)
        if extension == ".3mf":
            with _archive(data) as archive:
                if set(archive.namelist()) != MODEL_PARTS:
                    raise ValueError("Expected a plain geometry-only 3MF, not a Studio project")
        with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
            folder = Path(tmp)
            source = folder / ("model" + extension)
            source.write_bytes(data)
            for kind, name in (("machine", MACHINE), ("process", PROCESS), ("filament", FILAMENT)):
                preset = _flatten(kind, name)
                if kind == "process":
                    preset["wall_loops"] = str(walls)
                (folder / f"{kind}.json").write_text(json.dumps(preset))
            job = folder / "job.gcode.3mf"
            command = [
                "bambu-studio",
                "--datadir",
                "data",
                "--slice",
                "0",
                "--arrange",
                "1",
                "--orient",
                "0",
                "--curr-bed-type",
                BED,
                "--load-settings",
                "machine.json;process.json",
                "--load-filaments",
                "filament.json",
                "--export-3mf",
                job.name,
                "--outputdir",
                ".",
                source.name,
            ]
            subprocess.run(
                command,
                cwd=folder,
                check=True,
                timeout=600,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            summary = inspect_job(job)
            if summary["settings"]["wall_loops"] != str(walls):
                raise ValueError("Studio did not apply the requested wall_loops")
            if summary["filaments"] != [1]:
                raise ValueError("Automatic slicing only supports one material")
            os.link(job, output)  # Atomic, same filesystem, never replaces an existing path.
            return summary
    except (OSError, subprocess.SubprocessError, RecursionError) as exc:
        raise ValueError("Could not slice or publish the model") from exc
