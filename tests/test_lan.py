import json
import socket
import ssl
import subprocess
import threading
from types import SimpleNamespace

import pytest

from scripts import lan
from scripts.status import status


def printer(pin="a" * 64):
    return lan.Printer("192.168.10.11", "22E000000000000", "abcdefgh", {"8883": pin})


def test_private_config(tmp_path, monkeypatch):
    monkeypatch.setattr(lan, "CONFIG", tmp_path / "printer.json")
    lan.save(printer())
    assert lan.load() == printer()
    assert "abcdefgh" not in repr(printer())
    lan.CONFIG.chmod(0o644)
    with pytest.raises(ValueError):
        lan.load()
    with pytest.raises(ValueError):
        lan.local_ip("8.8.8.8")


@pytest.mark.parametrize("correct", [True, False])
def test_tls_pin(tmp_path, correct):
    cert, key = tmp_path / "leaf.pem", tmp_path / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-subj",
            "/CN=test",
            "-keyout",
            key,
            "-out",
            cert,
        ],
        check=True,
        capture_output=True,
    )
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)
    pin = lan.fingerprint(ssl.PEM_cert_to_DER_cert(cert.read_text()))
    client, server = socket.socketpair()
    client.settimeout(3)
    server.settimeout(3)

    def handshake():
        with ctx.wrap_socket(server, server_side=True):
            pass

    t = threading.Thread(target=handshake)
    t.start()
    with (
        printer(pin if correct else "0" * 64)
        .tls(8883)
        .wrap_socket(client, do_handshake_on_connect=False) as tls
    ):
        if correct:
            tls.do_handshake()
        else:
            with pytest.raises(ssl.SSLCertVerificationError):
                tls.do_handshake()
    t.join()


def test_snapshot():
    p = {
        "device": {"extruder": {"info": [{"temp": (220 << 16) + 201, "snow": 0xFFFF}]}},
        "ams": {
            "ams": [
                {
                    "id": "0",
                    "tray": [{"id": "0", "tag_uid": "private", "tray_type": "PLA"}, {"id": "1"}],
                }
            ],
            "tray_exist_bits": "1",
        },
    }
    view = status(p)
    assert view["nozzle_c"] == 201 and view["nozzle_target_c"] == 220
    assert view["active_tray_id"] == 255
    assert "private" not in str(view)
    assert [s["present"] for s in view["ams"][0]["slots"]] == [True, False]


def test_exchange(monkeypatch):
    sent = []
    reply = {}

    class Fake:
        def tls_set_context(self, context):
            pass

        def username_pw_set(self, *args):
            pass

        def connect(self, host, port, **kw):
            self.on_connect(self, None, None, SimpleNamespace(is_failure=False), None)

        def subscribe(self, topic):
            self.topic = topic
            self.on_subscribe(self, None, 0, [SimpleNamespace(is_failure=False)], None)

        def publish(self, topic, payload, qos):
            assert qos == 0 and topic.endswith("/request")
            sent.append(json.loads(payload))
            return SimpleNamespace(rc=0)

        def disconnect(self):
            pass

        def loop(self, timeout):
            for retain in [True, False]:
                self.on_message(
                    self,
                    None,
                    SimpleNamespace(
                        retain=retain, topic=self.topic, payload=json.dumps({"print": reply})
                    ),
                )
            return 0

    monkeypatch.setattr(lan.mqtt, "Client", lambda *a, **kw: Fake())
    monkeypatch.setattr(lan, "sequence", lambda: "123456")
    reply.update(command="push_status", msg=0, gcode_state="IDLE", bed_temper=21)
    assert lan.exchange(printer()) == reply
    assert len(sent) == 1 and sent[0]["pushing"]["command"] == "pushall"
    reply.update(command="pause", sequence_id="123456", result="fail")
    with pytest.raises(RuntimeError):
        lan.exchange(printer(), {"command": "pause"})
    assert len(sent) == 2
    reply.update(result="success")
    assert "accepted" in lan.exchange(printer(), {"command": "pause"})["reply"]
