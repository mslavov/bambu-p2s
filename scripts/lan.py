"""One direct TLS connection per operation. Never reconnect or replay a command."""

import hashlib
import ipaddress
import json
import os
import re
import secrets
import ssl
import stat
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import paho.mqtt.client as mqtt

CONFIG = Path.home() / ".config/bambu-p2s/printer.json"
MQTT, FTPS, CAMERA = 8883, 990, 322


def local_ip(host):
    addr = ipaddress.IPv4Address(host)
    if not any(
        addr in ipaddress.ip_network(net)
        for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
    ):
        raise ValueError("Use the private IPv4 address shown on your printer.")
    return str(addr)


@dataclass(frozen=True, repr=False)
class Printer:
    host: str
    serial: str
    code: str
    pins: dict[str, str]

    def __post_init__(self):
        local_ip(self.host)
        if not re.fullmatch("22E[A-Z0-9]{7,21}", self.serial):
            raise ValueError("Only P2S serials starting with 22E are supported.")
        if not re.fullmatch("[A-Za-z0-9]{8,32}", self.code):
            raise ValueError("Invalid LAN access code format.")
        if str(MQTT) not in self.pins or not all(
            re.fullmatch("[0-9a-f]{64}", pin) for pin in self.pins.values()
        ):
            raise ValueError("Missing or invalid certificate fingerprint.")

    def tls(self, port):
        # Bambu certificates are device-specific and not issued for a LAN IP.
        # Enforce an exact certificate pin inside the handshake, before login.
        pin = self.pins.get(str(port), self.pins[str(MQTT)])

        class PinnedSocket(ssl.SSLSocket):
            def do_handshake(self, *args, **kwargs):
                super().do_handshake(*args, **kwargs)
                if fingerprint(self.getpeercert(binary_form=True)) != pin:
                    self.close()
                    raise ssl.SSLCertVerificationError(
                        "Printer certificate changed. Verify the device before pairing again."
                    )

        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # replaced by exact pin above
        ctx.sslsocket_class = PinnedSocket
        return ctx


def fingerprint(der):
    return hashlib.sha256(der).hexdigest()


def certificate(host, port):
    pem = ssl.get_server_certificate((local_ip(host), port), timeout=4)
    return ssl.PEM_cert_to_DER_cert(pem)


def save(printer):
    CONFIG.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=CONFIG.parent, delete=False) as tmp:
        tmp.write(json.dumps(asdict(printer)).encode())
        tmp.close()
        os.replace(tmp.name, CONFIG)


def load():
    try:
        fd = os.open(CONFIG, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        raise ValueError("Not paired. Run p2s pair in a private terminal.") from None
    with os.fdopen(fd) as f:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ValueError("Printer config must be owner-only (0600).")
        return Printer(**json.load(f))


def sequence():
    return str(100000 + secrets.randbelow(900000))


def exchange(printer, command=None):
    """None requests a fresh report. Writes wait for the corresponding device reply."""
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, reconnect_on_failure=False)
    client.connect_timeout = 6
    client.tls_set_context(printer.tls(MQTT))
    client.username_pw_set("bblp", printer.code)
    topic = f"device/{printer.serial}"
    seq = sequence()
    sent = False
    result = None

    def connected(c, data, flags, reason, props):
        if reason.is_failure:
            raise RuntimeError("Printer rejected login. Check LAN settings and access code.")
        c.subscribe(topic + "/report")

    def subscribed(c, data, mid, reasons, props):
        nonlocal sent
        if sent or not reasons or any(r.is_failure for r in reasons):
            raise RuntimeError("Unexpected MQTT subscription response.")
        if command is None:
            payload = {
                "pushing": {
                    "command": "pushall",
                    "version": 1,
                    "push_target": 1,
                    "sequence_id": seq,
                }
            }
        else:
            payload = {"print": {**command, "sequence_id": seq}}
        sent = True
        if c.publish(topic + "/request", json.dumps(payload), qos=0).rc != mqtt.MQTT_ERR_SUCCESS:
            raise RuntimeError(
                "MQTT publish failed. Check the printer before taking further action."
            )

    def received(c, data, message):
        nonlocal result
        if not sent or message.retain or message.topic != topic + "/report":
            return
        report = json.loads(message.payload).get("print")
        if not isinstance(report, dict):
            return
        if command is None:
            if (
                "gcode_state" in report
                and "bed_temper" in report
                and report.get("command") == "push_status"
                and report.get("msg") == 0
            ):
                result = report
        elif report.get("command") == command["command"] and str(report.get("sequence_id")) == seq:
            if str(report.get("result", "")).lower() in ("success", "ok"):
                result = {"reply": "accepted, not confirmed complete"}
            else:
                raise RuntimeError(
                    "No positive device acknowledgement. Inspect printer; do not retry automatically."
                )

    client.on_connect, client.on_subscribe, client.on_message = connected, subscribed, received
    try:
        client.connect(printer.host, MQTT, keepalive=30)
        deadline = time.monotonic() + 15
        while result is None:
            if time.monotonic() >= deadline or client.loop(timeout=0.5) != mqtt.MQTT_ERR_SUCCESS:
                if command is not None and sent:
                    raise RuntimeError(
                        "Command outcome unknown. Check the printer; do not retry automatically."
                    )
                raise RuntimeError(
                    "No live status. Check LAN Only, Developer Mode, IP, serial and access code."
                )
        return result
    finally:
        client.disconnect()
