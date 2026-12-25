import ftplib
import hashlib
from contextlib import nullcontext
from unittest.mock import MagicMock, Mock

import pytest

from cli import parser, run
from scripts import actions, camera, lan, storage
from scripts.status import status

JOB = {"sha256": "a" * 64, "filaments": [1], "grams_by_filament": [3.18], "colors": ["#00AE42"]}


def report():
    return {
        "gcode_state": "FINISH",
        "print_error": 0,
        "mc_print_error_code": "0",
        "hms": [],
        "ams_status": 0,
        "stg_cur": -1,
        "nozzle_diameter": "0.4",
        "sdcard": True,
        "ipcam": {"tl_external_total_kb": 2000000, "tl_external_free_kb": -1253268},
        "ams": {
            "ams": [
                {
                    "id": "0",
                    "tray": [
                        {
                            "id": str(i),
                            "tray_type": "PLA",
                            "tray_info_idx": "GFA00",
                            "tray_color": f"{i:08X}",
                        }
                        for i in range(4)
                    ],
                }
            ],
            "tray_now": "255",
            "tray_exist_bits": "f",
        },
    }


def test_mapping():
    view = status(report())
    job = {
        **JOB,
        "filaments": [1, 2],
        "grams_by_filament": [1, 2],
        "colors": ["#ffffff", "#000000"],
    }
    msg = actions.plan("start", view, slots=[4, 2], job=job)["request"]
    assert msg["ams_mapping"] == [3, 1]
    assert msg["ams_mapping2"] == [{"ams_id": 0, "slot_id": 3}, {"ams_id": 0, "slot_id": 1}]
    assert msg["auto_bed_leveling"] == msg["extrude_cali_flag"] == 1
    assert msg["url"] == "ftp://" + storage.name(job)
    for slots in ([], [1, 1], [1], [1, 5], [0, 2]):
        with pytest.raises(ValueError):
            actions.plan("start", view, slots=slots, job=job)


@pytest.mark.parametrize(
    "bad",
    [
        {"state": "RUNNING"},
        {"state": "PAUSE"},
        {"state": None},
        {"hms": [{}]},
        {"hms": None},
        {"print_error": 12},
        {"stage": 1},
        {"motion_error": None},
        {"ams_status": 256},
        {"ams": []},
        {"nozzle_mm": 0.6},
        {"active_tray_id": 254},
    ],
)
def test_preflight(bad):
    with pytest.raises(ValueError):
        actions.plan("start", status(report()) | bad, slots=[4], job=JOB)


@pytest.mark.parametrize(
    "bad",
    [{"present": False}, {"present": None}, {"material": "PETG"}, {"profile": None}, {"color": ""}],
)
def test_invalid_tray(bad):
    view = status(report())
    view["ams"][0]["slots"][3].update(bad)
    with pytest.raises(ValueError):
        actions.plan("start", view, slots=[4], job=JOB)


def test_controls():
    view = status(report())
    assert actions.plan("home", view)["request"]["param"] == "G28\n"
    assert actions.plan("cooldown", view)["request"]["param"] == "M104 S0\nM140 S0\n"
    assert actions.plan("load", view, slots=[4])["request"]["target"] == 3
    assert actions.plan("unload", view | {"active_tray_id": 3})["request"]["target"] == 255
    for action, state in [("pause", "RUNNING"), ("resume", "PAUSE"), ("stop", "PREPARE")]:
        assert actions.plan(action, view | {"state": state, "job": "test"})["request"] == {
            "command": action
        }
        with pytest.raises(ValueError):
            actions.plan(action, view)
    for part, limit in [("bed", 60), ("nozzle", 220)]:
        assert f"S{limit}" in actions.plan("heat", view, heat=(part, limit))["request"]["param"]
        for temp in (-1, 0, limit + 1, "10\nG28"):
            with pytest.raises(ValueError):
                actions.plan("heat", view, heat=(part, temp))
    for action in ("unload", "gcode", "move"):
        with pytest.raises(ValueError):
            actions.plan(action, view)


def test_reject_noninteractive(monkeypatch):
    monkeypatch.setattr(actions.sys.stdin, "isatty", lambda: False)
    with pytest.raises(ValueError, match="interactive"):
        actions.confirm({"action": "start"})


def test_preview_and_no_flag_abbreviations(monkeypatch):
    exchange = Mock(return_value=report())
    monkeypatch.setattr(lan, "load", lambda: None)
    monkeypatch.setattr(lan, "exchange", exchange)
    assert run(parser().parse_args(["heat", "bed", "55"]))["preview_only"]["action"] == "heat"
    exchange.assert_called_once_with(None)
    with pytest.raises(SystemExit):
        parser().parse_args(["home", "--exec"])


@pytest.mark.parametrize("case", ["abort", "expired", "changed", "digest", "ok"])
def test_start_requires_stable_approved_job(monkeypatch, tmp_path, case):
    monkeypatch.setattr(lan, "CONFIG", tmp_path / "lock")
    lan.CONFIG.touch()
    second = report()
    if case == "changed":
        second["ams"]["ams"][0]["tray"][3]["tray_color"] = "FFFFFFFF"
    exchange = Mock(side_effect=[report(), second, {"reply": "ok"}])
    monkeypatch.setattr(lan, "exchange", exchange)
    confirm = Mock(side_effect=ValueError("abort") if case == "abort" else None)
    monkeypatch.setattr(actions, "confirm", confirm)
    transfer = Mock(side_effect=ValueError("digest") if case == "digest" else None)
    monkeypatch.setattr(storage, "transfer", transfer)
    if case == "expired":
        monkeypatch.setattr(actions.time, "monotonic", Mock(side_effect=[1, 123]))
    with nullcontext() if case == "ok" else pytest.raises(ValueError):
        actions.run(None, "start", execute=True, slots=[4], path=tmp_path / "slice", job=JOB)
    assert confirm.call_count == 1 and transfer.call_count == (case != "abort")
    writes = [entry for entry in exchange.call_args_list if len(entry.args) > 1]
    assert len(writes) == (case == "ok")


def test_ftps_upload_and_verify(monkeypatch, tmp_path):
    path = tmp_path / "sample"
    data = b"payload"
    path.write_bytes(data)
    job = {"sha256": hashlib.sha256(data).hexdigest()}
    ftp = MagicMock()
    monkeypatch.setattr(storage, "storage", lambda p: nullcontext(ftp))
    ftp.size.side_effect = [ftplib.error_perm("550 Missing"), len(data)]
    ftp.nlst.return_value = []
    ftp.welcome = "Ready"
    sock = ftp.transfercmd.return_value.__enter__.return_value
    sock.recv.side_effect = [data, b""]
    assert storage.transfer(None, path, job, upload=True)["sha256"] == job["sha256"]
    sock.sendall.assert_called_once_with(data)
    ftp.size.side_effect = [len(data)]
    sock.recv.side_effect = [b"badfile", b""]
    with pytest.raises(ValueError, match="verification"):
        storage.transfer(None, path, job)
    assert sock.sendall.call_count == 1
    ftp.size.side_effect = [ftplib.error_perm("550 Missing")]
    with pytest.raises(ftplib.error_perm):
        storage.transfer(None, path, job)
    assert sock.sendall.call_count == 1


def test_camera_packets_and_private_file(tmp_path, monkeypatch):
    assert (
        camera.annex_b(b"\x7c\x85abc") + camera.annex_b(b"\x7c\x45def")
        == camera.START + b"\x65abcdef"
    )
    assert camera.annex_b(b"\x78\x00\x02ab") == camera.START + b"ab"
    with pytest.raises(ValueError):
        camera.annex_b(b"\x78\x00\x02a")
    monkeypatch.setattr(camera, "capture", lambda printer: b"test")
    output = tmp_path / "image.jpg"
    assert camera.snapshot(None, None)["saved"] is None
    camera.snapshot(None, output)
    assert output.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        camera.snapshot(None, output)


def test_usb_does_not_confuse_video_quota_with_mount(tmp_path, monkeypatch):
    from scripts import artifact

    job = tmp_path / "demo.gcode.3mf"
    job.write_bytes(b"fake")
    monkeypatch.setattr(artifact, "inspect_job", lambda path: JOB)
    monkeypatch.setattr(lan, "load", lambda: None)
    monkeypatch.setattr(lan, "CONFIG", job)
    data = report()
    monkeypatch.setattr(lan, "exchange", lambda p: data)
    transfer = Mock()
    monkeypatch.setattr(storage, "transfer", transfer)
    cmd = ["upload", str(job)]
    assert run(parser().parse_args(cmd))["usb_mounted"]
    transfer.assert_not_called()
    data["sdcard"] = False
    with pytest.raises(ValueError):
        run(parser().parse_args(cmd + ["--execute"]))
    transfer.assert_not_called()
    data["sdcard"] = True
    assert status(data)["timelapse_free_kb"] is None
    run(parser().parse_args(cmd + ["--execute"]))
    transfer.assert_called_once_with(None, job, JOB, upload=True)


@pytest.mark.parametrize(
    "case",
    [
        "ok",
        "expired",
        "expired_during_readback",
        "replaced",
        "different_file",
        "different_printer",
        "changed_slot",
        "failed_readback",
        "unknown_outcome",
    ],
)
@pytest.mark.parametrize("review_first", [False, True])
def test_chat_print_is_bound_and_single_use(monkeypatch, tmp_path, case, review_first):
    from scripts import artifact

    printer = Mock(serial="test", pins={"8883": "stub"})
    monkeypatch.setattr(lan, "CONFIG", tmp_path / "printer.json")
    lan.CONFIG.touch()
    monkeypatch.setattr(lan, "load", lambda: printer)
    job = JOB.copy()
    monkeypatch.setattr(artifact, "inspect_job", lambda path: job.copy())
    data = report()
    writes = []

    def exchange(p, command=None):
        if command is None:
            return data
        writes.append(command)
        if case == "unknown_outcome":
            raise RuntimeError("No acknowledgement")
        return {"reply": "ok"}

    monkeypatch.setattr(lan, "exchange", exchange)
    monkeypatch.setattr(
        actions, "confirm", lambda intent: pytest.fail("Unexpected terminal prompt")
    )
    transfer = Mock()
    monkeypatch.setattr(storage, "transfer", transfer)
    clock = Mock(return_value=1000)
    monkeypatch.setattr(actions.time, "time", clock)
    cmd = ["start", "example.gcode.3mf", "--slots", "4"]

    def call(*args):
        return run(parser().parse_args([*cmd, *args]))

    prepare = ["--prepare"]
    if review_first:
        review = call("--review")
        assert "preview_id" not in review and not writes
        clock.return_value += 42 * 60  # Waiting for the adult is not a pending start.
        prepare += ["--review-id", review["review_id"]]
    preview = call(*prepare)
    if review_first:
        assert preview["preview_only"] == review["review_only"]
        assert preview["preview_id"] != review["review_id"]
        with pytest.raises(ValueError, match="superseded"):
            call(*prepare)
    assert not writes and transfer.call_count == 1 + review_first
    assert (tmp_path / "start-preview.json").stat().st_mode & 0o777 == 0o600
    approved = ["--execute", "--approved-preview", preview["preview_id"], "--plate-clear"]
    for flags in [
        approved[:-1],
        approved[1:],
        ["--execute", "--plate-clear"],
        ["--prepare", "--execute"],
    ]:
        with pytest.raises(ValueError):
            call(*flags)
    if case == "expired":
        clock.return_value += 120
    elif case == "expired_during_readback":
        transfer.side_effect = lambda *args: setattr(
            clock, "return_value", clock.return_value + 120
        )
    elif case == "replaced":
        call("--prepare")
    elif case == "different_file":
        job["sha256"] = "b" * 64
    elif case == "different_printer":
        printer.serial = "other"
    elif case == "changed_slot":
        data["ams"]["ams"][0]["tray"][3]["tray_color"] = "FFFFFFFF"
    elif case == "failed_readback":
        transfer.side_effect = ValueError("bad digest")
    if case == "ok":
        assert call(*approved) == {"reply": "ok"}
        assert transfer.call_count == 2 + review_first
    else:
        with pytest.raises(RuntimeError if case == "unknown_outcome" else ValueError):
            call(*approved)
    with pytest.raises(ValueError, match="No pending|superseded"):
        call(*approved)
    assert len(writes) == (case in ("ok", "unknown_outcome"))
    assert all(w["command"] == "project_file" for w in writes)


@pytest.mark.parametrize(
    ("case", "error"),
    [
        ("file", "plan changed"),
        ("printer", "plan changed"),
        ("slots", "plan changed"),
        ("busy", "printer state"),
        ("usb", "bad digest"),
        ("slow", "expired"),
        ("superseded", "superseded"),
    ],
)
def test_review_never_authorizes_start_and_rejects_drift(monkeypatch, tmp_path, case, error):
    from scripts import artifact

    printer = Mock(serial="test", pins={"8883": "stub"})
    monkeypatch.setattr(lan, "CONFIG", tmp_path / "printer.json")
    lan.CONFIG.touch()
    monkeypatch.setattr(lan, "load", lambda: printer)
    job = JOB.copy()
    monkeypatch.setattr(artifact, "inspect_job", lambda path: job.copy())
    data = report()
    exchange = Mock(return_value=data)
    monkeypatch.setattr(lan, "exchange", exchange)
    transfer = Mock()
    monkeypatch.setattr(storage, "transfer", transfer)
    clock = Mock(return_value=1000)
    monkeypatch.setattr(actions.time, "time", clock)
    cmd = ["start", "example.gcode.3mf", "--slots", "4"]

    def call(*args):
        return run(parser().parse_args([*cmd, *args]))

    review_id = call("--review")["review_id"]
    assert transfer.call_count == 1
    for flags in [
        ["--review", "--execute"],
        ["--review", "--prepare"],
        ["--review-id", review_id],
        ["--execute", "--approved-preview", review_id, "--plate-clear"],
    ]:
        with pytest.raises(ValueError):
            call(*flags)
    if case == "file":
        job["sha256"] = "b" * 64
    elif case == "printer":
        printer.serial = "another"
    elif case == "slots":
        cmd[-1] = "2"
    elif case == "busy":
        data["gcode_state"] = "RUNNING"
    elif case == "usb":
        transfer.side_effect = ValueError("bad digest")
    elif case == "slow":
        transfer.side_effect = lambda *args: setattr(clock, "return_value", 1120)
    elif case == "superseded":
        call("--review")
    with pytest.raises(ValueError, match=error):
        call("--prepare", "--review-id", review_id)
    with pytest.raises(ValueError, match="No pending|superseded"):
        call("--prepare", "--review-id", review_id)
    assert all(len(entry.args) == 1 for entry in exchange.call_args_list)


def test_only_recording_notice_allows_print_and_watch(monkeypatch, capsys):
    import cli

    notice = {"attr": 83886336, "code": 196612}
    data = report() | {"hms": [notice]}
    preview = actions.plan("start", status(data), job=JOB, slots=[4])
    assert "warning" in preview and not preview["request"]["timelapse"]
    with pytest.raises(ValueError):
        actions.plan("home", status(data))
    fault = data | {"hms": [notice, {"attr": 0, "code": 123}]}
    with pytest.raises(ValueError):
        actions.plan("start", status(fault), job=JOB, slots=[4])
    exchange = Mock(side_effect=[x | {"gcode_state": "RUNNING"} for x in (data, fault)])
    monkeypatch.setattr(lan, "exchange", exchange)
    monkeypatch.setattr(cli.time, "sleep", lambda delay: None)
    cli.watch(None, 5)
    assert len(capsys.readouterr().out.splitlines()) == 2


@pytest.mark.parametrize("answer", ["", "no", "yes"])
def test_manual_print_confirmation(monkeypatch, answer):
    monkeypatch.setattr(actions.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(actions.sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda question: answer)
    with nullcontext() if answer == "yes" else pytest.raises(ValueError, match="Cancelled"):
        actions.confirm({"action": "start"})
