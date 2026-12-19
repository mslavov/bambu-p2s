"""Interactive first-use trust ceremony, run directly by the owner."""

import getpass
import json
import re
import subprocess
import sys

from scripts import lan
from scripts.status import status


def pair():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise ValueError("Pair only in a private interactive terminal.")
    print(
        "P2S • local pairing (status only)\nOn the touchscreen enable Settings → LAN Only → Developer Mode.\nHandy cloud access will disconnect. Use a trusted network.\nHave the printer IP, serial and LAN access code ready."
    )
    if (
        lan.CONFIG.exists()
        and input("Replace existing pairing after successful login? [y/N] ") != "y"
    ):
        raise ValueError("Cancelled.")
    host = lan.local_ip(input("Printer IPv4 address: ").strip())
    pins = {}
    for port in (lan.MQTT, lan.FTPS, lan.CAMERA):
        try:
            der = lan.certificate(host, port)
        except OSError:
            if port == lan.MQTT:
                raise RuntimeError(
                    "Cannot reach printer on port 8883. Check LAN settings and IP."
                ) from None
            print(f"Optional service {port} unavailable. No additional certificate trusted.")
            continue
        pins[str(port)] = lan.fingerprint(der)
        print(f"{port} TLS SHA-256: {pins[str(port)]}")
        if port == lan.MQTT:
            subject = subprocess.check_output(
                ["openssl", "x509", "-inform", "DER", "-noout", "-subject", "-nameopt", "RFC2253"],
                input=der,
            ).decode()
            match = re.search(r"CN=([A-Za-z0-9]{10,24})(?:,|$)", subject.strip())
            serial = match[1].upper() if match else input("Printer serial: ").strip().upper()
    print(f"Check the touchscreen: is {host} your P2S, serial {serial}?")
    if input("Trust these certificates on first use? Type PAIR to continue: ") != "PAIR":
        raise ValueError("Cancelled.")
    printer = lan.Printer(host, serial, getpass.getpass("LAN access code (hidden): ").strip(), pins)
    report = status(lan.exchange(printer))
    lan.save(printer)
    print(json.dumps(report, indent=2))
    print("Paired. Private config saved. No print or hardware command sent.")


if __name__ == "__main__":
    while True:
        try:
            pair()
            break
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as e:
            print("Pairing failed:", str(e) if isinstance(e, RuntimeError) else type(e).__name__)
            if input("Try again? [y/N] ") != "y":
                break
    input("Press Enter to close.")
