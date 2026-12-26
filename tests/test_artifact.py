"""Offline fixtures follow the single-plate layout emitted by Bambu Studio 02.09.02.65."""

import hashlib
import json
import subprocess
import zipfile

import pytest

from cli import parser, run
from scripts import artifact

GCODE = "Metadata/plate_1.gcode"
SLICE = "Metadata/slice_info.config"
PROJECT = "Metadata/project_settings.config"
MODEL = "Metadata/model_settings.config"
PREVIEW = "Metadata/plate_1.json"
SEQUENCE = "Metadata/filament_sequence.json"


def _members(n=2, walls="2"):
    ids = list(range(1, n + 1))
    colors = [f"#00000{i}" for i in ids]
    maps = " ".join(["1"] * n)
    # Reverse the XML records. Their 1-based id, not document order, defines the mapping.
    materials = "".join(
        f'<filament id="{i}" tray_info_idx="GFA00" type="PLA" color="{colors[i - 1]}" '
        f'used_g="{i}.00" nozzle_diameter="0.40" volume_type="Standard"/>'
        for i in reversed(ids)
    )
    config = {
        "printer_model": "Bambu Lab P2S",
        "printer_settings_id": "Bambu Lab P2S 0.4 nozzle",
        "printer_variant": "0.4",
        "print_settings_id": "0.20mm Standard @BBL P2S",
        "curr_bed_type": "Textured PEI Plate",
        "layer_height": "0.2",
        "initial_layer_print_height": "0.2",
        "sparse_infill_density": "15%",
        "wall_loops": walls,
        "nozzle_diameter": ["0.4"],
        "filament_settings_id": ["Bambu PLA Basic @BBL P2S"] * n,
        "filament_type": ["PLA"] * n,
        "filament_ids": ["GFA00"] * n,
        "filament_colour": colors,
        "filament_map": ["1"],
        "nozzle_temperature": ["220"] * (3 * n),
        "nozzle_temperature_initial_layer": ["220"] * (3 * n),
        "textured_plate_temp": ["55"] * n,
        "textured_plate_temp_initial_layer": ["55"] * n,
    }
    gcode = {
        **{key: value for key, value in config.items() if isinstance(value, str)},
        "nozzle_diameter": "0.4",
        "filament_settings_id": ";".join(['"Bambu PLA Basic @BBL P2S"'] * n),
        "filament_type": ";".join(["PLA"] * n),
        "filament_ids": ";".join(["GFA00"] * n),
        "filament_colour": ";".join(colors),
        "filament_map": ",".join(["1"] * n),
        "nozzle_temperature": ",".join(["220"] * n),
        "nozzle_temperature_initial_layer": ",".join(["220"] * n),
        "textured_plate_temp": ",".join(["55"] * n),
        "textured_plate_temp_initial_layer": ",".join(["55"] * n),
    }
    return {
        "3D/3dmodel.model": "<model/>",
        "[Content_Types].xml": "<Types/>",
        "_rels/.rels": "<Relationships/>",
        MODEL: f'<config><plate><metadata key="plater_id" value="1"/>'
        f'<metadata key="filament_maps" value="{maps}"/>'
        f'<metadata key="gcode_file" value="{GCODE}"/></plate></config>',
        SLICE: '<config><plate><metadata key="index" value="1"/>'
        '<metadata key="outside" value="false"/><metadata key="nozzle_diameters" value="0.4"/>'
        '<metadata key="enable_filament_dynamic_map" value="false"/>'
        f'<metadata key="filament_maps" value="{maps}"/>'
        f'<metadata key="weight" value="{sum(ids)}.00"/><metadata key="prediction" value="764"/>'
        f'<object skipped="false"/>{materials}</plate></config>',
        SEQUENCE: json.dumps({"plate_1": {"sequence": ids[::-1] + ids}}),
        PREVIEW: json.dumps(
            {
                "bed_type": "textured_plate",
                "nozzle_diameter": 0.4000000059604645,
                "filament_ids": list(range(n)),
                "filament_colors": colors,
            }
        ),
        PROJECT: json.dumps(config),
        GCODE: "; HEADER_BLOCK_START\n; BambuStudio 02.09.02.65\n"
        "; model printing time: 5m 42s; total estimated time: 12m 44s\n"
        f"; total filament weight [g] : {','.join(f'{i}.00' for i in ids)}\n"
        f"; filament: {','.join(map(str, ids))}\n"
        "; HEADER_BLOCK_END\n\n; CONFIG_BLOCK_START\n"
        + "".join(f"; {key} = {value}\n" for key, value in gcode.items())
        + "; CONFIG_BLOCK_END\n\n; EXECUTABLE_BLOCK_START\nM73 P0\nG1 X1\n; EXECUTABLE_BLOCK_END\n",
    }


def _write(path, files):
    with zipfile.ZipFile(path, "x", zipfile.ZIP_DEFLATED) as archive:
        if GCODE in files and GCODE + ".md5" not in files:
            checksum = hashlib.md5(files[GCODE].encode(), usedforsecurity=False)
            archive.writestr(GCODE + ".md5", checksum.hexdigest().upper())
        for name, content in files.items():
            archive.writestr(name, content)
    return path


@pytest.mark.parametrize("count", [1, 2, 3, 4])
def test_summary_uses_plate_order_and_entire_archive(tmp_path, count):
    job = _write(tmp_path / "test.3mf", _members(count))
    result = artifact.inspect_job(job)
    assert result["sha256"] == hashlib.sha256(job.read_bytes()).hexdigest()
    assert result["duration"] == "12m 44s"
    assert result["filaments"] == list(range(1, count + 1))
    assert result["grams_by_filament"] == result["filaments"]
    assert result["grams"] == sum(result["grams_by_filament"])
    assert result["colors"] == [f"#00000{i}" for i in result["filaments"]]
    assert result["settings"]["curr_bed_type"] == "Textured PEI Plate"
    assert json.loads(json.dumps(result, allow_nan=False)) == result


def test_uses_independently_rounded_plate_weight(tmp_path):
    files = _members()
    files[SLICE] = files[SLICE].replace('value="3.00"', 'value="3.01"')
    assert artifact.inspect_job(_write(tmp_path / "test.3mf", files))["grams"] == 3.01


@pytest.mark.parametrize(
    ("member", "old", "new"),
    [
        (GCODE, "Bambu Lab P2S", "Bambu Lab P1S"),
        (GCODE, "0.20mm Standard", "0.16mm Optimal"),
        (GCODE, "nozzle_diameter = 0.4", "nozzle_diameter = 0.6"),
        (GCODE, "PLA;PLA", "PLA;PETG"),
        (GCODE, '";"Bambu PLA Basic', '";"Bambu PLA Matte'),
        (GCODE, "220,220", "220,250"),
        (GCODE, "55,55", "55,80"),
        (GCODE, "Textured PEI Plate", "Cool Plate"),
        (GCODE, "; wall_loops = 2\n", ""),
        (GCODE, "wall_loops = 2", "wall_loops = 4"),
        (PROJECT, '"wall_loops": "2"', '"wall_loops": "4"'),
        (GCODE, "; layer_height = 0.2", "; layer_height = 0.2\n; layer_height = 0.2"),
        (GCODE, "15%", "10%"),
        (GCODE, "1.00,2.00", "1.00,0.00"),
        (GCODE, "1.00,2.00", "nan,2.00"),
        (GCODE, "1.00,2.00", "1.00"),
        (GCODE, "filament: 1,2", "filament: 2,1"),
        (GCODE, "12m 44s", ""),
        (GCODE, "12m 44s", "1h"),
        (GCODE, "EXECUTABLE_BLOCK_END", ""),
        (PROJECT, '"220"', '"250"'),
        (PROJECT, '"layer_height":', '"layer_height": "0.2", "layer_height":'),
        (PREVIEW, "[0, 1]", "[0, 2]"),
        (PREVIEW, "0.4000000059604645", "0.6"),
        (SEQUENCE, "[2, 1, 1, 2]", "[1, 3]"),
        (SLICE, '<filament id="2"', '<filament id="3"'),
        (SLICE, '<filament id="2"', '<filament id="1"'),
        (SLICE, 'used_g="2.00"', 'used_g="0.00"'),
        (SLICE, 'value="3.00"', 'value="5.00"'),
        (SLICE, "GFA00", "GFA01"),
        (SLICE, 'skipped="false"', 'skipped="true"'),
        (SLICE, 'outside" value="false"', 'outside" value="true"'),
        (SLICE, "</plate>", "</plate><plate/>"),
        (SLICE, "<config>", "<!DOCTYPE config><config>"),
        (MODEL, "plate_1.gcode", "plate_2.gcode"),
        (MODEL, "</plate>", "</plate><plate/>"),
    ],
)
def test_reject_inconsistent_or_missing_metadata(tmp_path, member, old, new):
    files = _members()
    assert old in files[member]
    files[member] = files[member].replace(old, new, 1)
    with pytest.raises(ValueError):
        artifact.inspect_job(_write(tmp_path / "test.3mf", files))


@pytest.mark.parametrize(
    "name",
    [
        GCODE + ".md5",
        GCODE.lower(),
        "Metadata/plate_2.gcode",
        "Metadata/plate_2.json",
        "other.gcode",
        "../test",
        "/test",
    ],
)
def test_reject_bad_checksum_duplicate_or_unexpected_member(tmp_path, name):
    with pytest.raises(ValueError):
        artifact.inspect_job(_write(tmp_path / "test.3mf", {**_members(), name: "bad"}))


@pytest.mark.parametrize("limit", ["MAX_INPUT", "MAX_MEMBERS", "MAX_EXPANDED", "MAX_METADATA"])
def test_archive_limits(tmp_path, monkeypatch, limit):
    monkeypatch.setattr(artifact, limit, 1)
    with pytest.raises(ValueError):
        artifact.inspect_job(_write(tmp_path / "test.3mf", _members()))


def test_reject_invalid_or_incomplete_jobs(tmp_path):
    job = tmp_path / "job.3mf"
    job.write_bytes(b"not a 3mf")
    with pytest.raises(ValueError):
        artifact.inspect_job(job)
    for count in (0, 5):
        with pytest.raises(ValueError):
            artifact.inspect_job(_write(tmp_path / f"{count}.3mf", _members(count)))
    for index, key in enumerate(_members()):
        files = _members()
        del files[key]
        with pytest.raises(ValueError):
            artifact.inspect_job(_write(tmp_path / f"missing-{index}.3mf", files))


@pytest.mark.parametrize("walls", ["1", "3", "04", "4.0", "5"])
def test_reject_unsupported_wall_counts_even_if_consistent(tmp_path, walls):
    with pytest.raises(ValueError, match="wall_loops"):
        artifact.inspect_job(_write(tmp_path / "test.3mf", _members(walls=walls)))


@pytest.mark.parametrize("requested,actual", [(2, 2), (4, 4), (2, 4), (4, 2)])
def test_slice_cli_requires_requested_walls(tmp_path, monkeypatch, requested, actual):
    source = tmp_path / "part.stl"
    source.write_bytes(b"model")
    output = tmp_path / "job.gcode.3mf"
    monkeypatch.setattr(artifact, "_flatten", lambda kind, name: {})

    def studio(command, *, cwd, **options):
        assert json.loads((cwd / "process.json").read_text())["wall_loops"] == str(requested)
        _write(cwd / "job.gcode.3mf", _members(1, str(actual)))

    monkeypatch.setattr(artifact.subprocess, "run", studio)
    flags = [] if requested == 2 else ["--walls", str(requested)]
    args = parser().parse_args(["slice", str(source), str(output), *flags])
    if requested == actual:
        assert run(args)["settings"]["wall_loops"] == str(requested)
        assert artifact.inspect_job(output)["settings"]["wall_loops"] == str(requested)
    else:
        with pytest.raises(ValueError, match="wall_loops"):
            run(args)
        assert not output.exists()


@pytest.mark.parametrize("result", ["success", "error", "wrong_job", "race"])
def test_slicing_only_publishes_new_verified_single_material_jobs(tmp_path, monkeypatch, result):
    source = tmp_path / "--arbitrary.stl"
    source.write_bytes(b"model")
    output = tmp_path / "test.gcode.3mf"
    monkeypatch.setattr(artifact, "_flatten", lambda kind, name: {"name": name})

    def run(command, *, cwd, **options):
        assert command[0] == "bambu-studio" and command[-1] == "model.stl"
        assert (cwd / command[-1]).read_bytes() == b"model"
        assert options["check"] and options["timeout"] > 0
        if result == "error":
            raise subprocess.CalledProcessError(1, command)
        if result == "race":
            output.write_bytes(b"unrelated")
        _write(
            cwd / command[command.index("--export-3mf") + 1],
            _members(2 if result == "wrong_job" else 1),
        )

    monkeypatch.setattr(artifact.subprocess, "run", run)
    if result == "success":
        summary = artifact.slice_model(source, output)
        assert summary == artifact.inspect_job(output)
        with pytest.raises(ValueError, match="already exists"):
            artifact.slice_model(source, output)
        assert summary == artifact.inspect_job(output)
    else:
        with pytest.raises(ValueError):
            artifact.slice_model(source, output)
        if result == "race":
            assert output.read_bytes() == b"unrelated"
        else:
            assert not output.exists()
    assert set(tmp_path.iterdir()) <= {source, output}


def test_reject_reslicing_existing_job(tmp_path):
    source = _write(tmp_path / "plate.3mf", _members(1))
    with pytest.raises(ValueError, match="geometry-only"):
        artifact.slice_model(source, tmp_path / "out.gcode.3mf")
