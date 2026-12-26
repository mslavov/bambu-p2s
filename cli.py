"""Local, one-shot P2S CLI. No listener or background queue."""

import argparse
import ftplib
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from scripts import actions, artifact, camera, lan, pair, storage
from scripts.status import print_fault, status


def parser():
    p = argparse.ArgumentParser(prog="p2s", description=__doc__, allow_abbrev=False)
    commands = p.add_subparsers(dest="action", required=True)

    def sub(name, help_text):
        return commands.add_parser(name, help=help_text, description=help_text, allow_abbrev=False)

    sub("pair", "Trust and save a P2S in a private terminal.")
    sub("status", "Live temperatures, progress, errors, USB and AMS slots.")
    sub("ams", "List physical slots 1–4, material, color and remaining percentage.")
    watch = sub("watch", "Poll until finish, fault, idle or Ctrl+C. One JSON object per line.")
    watch.add_argument("--seconds", type=int, default=15, help="Interval, 5–3600 s.")
    sub("snapshot", "Test camera in memory or save a new private JPEG.").add_argument(
        "output", type=Path, nargs="?"
    )
    slicer = sub("slice", "Slice trusted geometry to a new .gcode.3mf and verify.")
    slicer.add_argument("model", type=Path)
    slicer.add_argument("output", type=Path)
    slicer.add_argument(
        "--walls", type=int, choices=artifact.WALL_COUNTS, default=2, help="Wall loops (default: 2)"
    )
    sub("inspect", "Check a trusted job offline. Includes usage estimates.").add_argument(
        "file", type=Path
    )
    sub("verify", "Read back the uploaded job and compare SHA-256.").add_argument("file", type=Path)
    for name, description in [
        ("upload", "Stage on USB, without printing."),
        ("start", "Start a verified staged job."),
        ("pause", "Pause a running job."),
        ("resume", "Continue a paused job."),
        ("stop", "Cancel the current job."),
        ("home", "Home all axes."),
        ("heat", "Set a PLA temperature. Supervise continuously."),
        ("cooldown", "Set bed and nozzle targets to zero."),
        ("load", "Feed an AMS slot to the nozzle."),
        ("unload", "Retract loaded PLA into the AMS."),
    ]:
        cmd = sub(name, description + " Preview by default.")
        cmd.add_argument(
            "--execute",
            action="store_true",
            help="Execute instead of previewing. Requires approval for physical actions.",
        )
        if name in ("upload", "start"):
            cmd.add_argument("file", type=Path)
        if name == "start":
            cmd.add_argument(
                "--review",
                action="store_true",
                help="Verify the staged plan for adult review. Does not authorize a start.",
            )
            cmd.add_argument(
                "--prepare",
                action="store_true",
                help="Verify the staged file and prepare a one-use, 120-second start preview.",
            )
            cmd.add_argument(
                "--review-id",
                metavar="ID",
                help="With --prepare, require the exact verified plan shown to the adult.",
            )
            cmd.add_argument(
                "--approved-preview",
                metavar="ID",
                help="Only after an adult approves this exact preview in chat. Requires --execute --plate-clear.",
            )
            cmd.add_argument(
                "--plate-clear",
                action="store_true",
                help="The adult has just confirmed an empty, clean, seated plate and clear mechanism.",
            )
            cmd.add_argument(
                "--slots",
                nargs="+",
                type=int,
                choices=range(1, 5),
                required=True,
                help="Physical slots in slicer order.",
            )
        if name == "load":
            cmd.add_argument("slot", type=int, choices=range(1, 5))
        if name == "heat":
            cmd.add_argument("heater", choices=["bed", "nozzle"])
            cmd.add_argument("celsius", type=int)
    return p


def watch(printer, seconds):
    if not 5 <= seconds <= 3600:
        raise ValueError("Interval must be 5–3600 seconds.")
    while True:
        view = status(lan.exchange(printer))
        print(json.dumps(view), flush=True)
        if view["state"] in ("FINISH", "IDLE", "FAILED") or print_fault(view):
            return
        time.sleep(seconds)


def run(args):
    action = args.action
    if action == "pair":
        return pair.pair()
    if action == "slice":
        return artifact.slice_model(args.model, args.output, walls=args.walls)
    if action == "inspect":
        return artifact.inspect_job(args.file)
    printer = lan.load()
    if action == "watch":
        return watch(printer, args.seconds)
    if action == "snapshot":
        return camera.snapshot(printer, args.output)
    if action in ("status", "ams"):
        view = status(lan.exchange(printer))
        return view if action == "status" else view["ams"]
    options = {}
    if action in ("start", "upload", "verify"):
        job = artifact.inspect_job(args.file)
        if action == "verify":
            return storage.transfer(printer, args.file, job)
        if action == "upload":
            with actions.exclusive():
                view = status(lan.exchange(printer))
                size = args.file.stat().st_size
                if not args.execute:
                    return {
                        "preview_only": storage.name(job),
                        "bytes": size,
                        "usb_mounted": view["usb_mounted"],
                        "usb_total_kb": view["usb_total_kb"],
                        "job": job,
                    }
                if (
                    view["state"] not in ("IDLE", "FINISH")
                    or not view["usb_mounted"]
                    or int(view["usb_total_kb"] or 0) * 1024 < size
                ):
                    raise ValueError(
                        "Need idle printer and mounted USB drive large enough for job."
                    )
                return storage.transfer(printer, args.file, job, upload=True)
        options.update(
            job=job,
            slots=args.slots,
            path=args.file,
            review=args.review,
            review_id=args.review_id,
            prepare=args.prepare,
            approved_preview=args.approved_preview,
            plate_clear=args.plate_clear,
        )
    elif action == "load":
        options["slots"] = [args.slot]
    elif action == "heat":
        options["heat"] = (args.heater, args.celsius)
    return actions.run(printer, action, execute=args.execute, **options)


def main():
    args = parser().parse_args()
    try:
        result = run(args)
        if result is not None:
            print(json.dumps(result, indent=2))
    except (KeyboardInterrupt, EOFError):
        sys.exit("Interrupted. If executing, check the device before doing anything else.")
    except (ValueError, RuntimeError) as e:
        sys.exit("P2S: " + json.dumps(str(e)))
    except (OSError, ftplib.Error, TypeError, KeyError, AttributeError) as e:
        sys.exit(
            f"P2S: {type(e).__name__}. Check paths, pairing, USB and printer. Do not retry physical commands blindly."
        )


if __name__ == "__main__":
    main()
