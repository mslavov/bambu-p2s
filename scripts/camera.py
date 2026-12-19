"""One pinned RTSPS feed. Only H.264 bytes, not a credentialed URL, reach ffmpeg."""

import asyncio
import base64
import logging
import os
import subprocess

from aiortsp.rtsp.connection import RTSPConnection
from aiortsp.rtsp.session import RTSPMediaSession
from aiortsp.transport.base import RTPTransportClient
from aiortsp.transport.tcp import TCPTransport

from scripts import lan

START = b"\x00\x00\x00\x01"


def annex_b(data):
    """H.264 RTP single NAL, STAP-A aggregation or FU-A fragmentation (RFC 6184)."""
    kind = data[0] & 31
    if 1 <= kind <= 23:
        return START + data
    if kind == 28 and len(data) > 2:
        header = bytes([(data[0] & 0xE0) | (data[1] & 31)])
        return (START + header if data[1] & 128 else b"") + data[2:]
    if kind == 24:
        offset = 1
        out = bytearray()
        while offset < len(data):
            size = int.from_bytes(data[offset : offset + 2])
            offset += 2
            if not size or offset + size > len(data):
                raise ValueError("Invalid H.264 payload.")
            out.extend(START + data[offset : offset + size])
            offset += size
        return bytes(out)
    raise ValueError("Unsupported camera packet.")


class Frame(RTPTransportClient):
    def __init__(self):
        self.data = bytearray()
        self.ready = asyncio.Event()
        self.error = False

    def handle_rtp(self, rtp):
        if self.ready.is_set():
            return
        try:
            self.data.extend(annex_b(rtp.data))
            if len(self.data) > 12 * 1024 * 1024:
                raise ValueError("Frame too large.")
            if rtp.m and any(START + bytes([x]) in self.data for x in (0x65, 0x45, 0x25, 0x05)):
                self.ready.set()
        except (ValueError, IndexError):
            self.error = True
            self.ready.set()


async def stream(printer):
    url = f"rtsps://{printer.host}:{lan.CAMERA}/streaming/live/1"
    # asyncio uses a memory BIO, not SSLSocket. Check the actual peer before RTSP auth.
    async with (
        asyncio.timeout(18),
        RTSPConnection(printer.host, lan.CAMERA, ssl=printer.tls(lan.CAMERA)) as conn,
    ):
        peer = conn._transport.get_extra_info("ssl_object").getpeercert(binary_form=True)
        pin = printer.pins.get(str(lan.CAMERA), printer.pins[str(lan.MQTT)])
        if lan.fingerprint(peer) != pin:
            raise RuntimeError("Camera certificate mismatch. Check pairing.")
        conn.username, conn.password = "bblp", printer.code
        async with (
            TCPTransport(conn) as transport,
            RTSPMediaSession(conn, url, transport) as session,
        ):
            frame = Frame()
            attrs = session.sdp.get_media()["attributes"]
            params = attrs.get("fmtp", {}).get("sprop-parameter-sets")
            if params:
                for param in params.split(","):
                    frame.data.extend(START + base64.b64decode(param, validate=True))
            transport.subscribe(frame)
            await session.play()
            await frame.ready.wait()
            if frame.error:
                raise RuntimeError("Unsupported camera stream.")
            return bytes(frame.data)


def capture(printer):
    level = logging.root.manager.disable
    try:
        logging.disable(logging.CRITICAL)
        video = asyncio.run(stream(printer))
        image = subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-loglevel",
                "error",
                "-protocol_whitelist",
                "pipe",
                "-f",
                "h264",
                "-i",
                "pipe:0",
                "-frames:v",
                "1",
                "-f",
                "mjpeg",
                "pipe:1",
            ],
            input=video,
            capture_output=True,
            timeout=10,
            check=True,
        ).stdout
        if not image.startswith(b"\xff\xd8") or not image.endswith(b"\xff\xd9"):
            raise RuntimeError("Missing JPEG frame.")
        return image
    except Exception as e:  # noqa: BLE001 - prevent camera library errors exposing auth details
        raise RuntimeError(
            f"Camera capture failed ({type(e).__name__}). Check LAN live view, certificate and ffmpeg."
        ) from None
    finally:
        logging.disable(level)


def snapshot(printer, output):
    image = capture(printer)
    if output:
        with os.fdopen(os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as f:
            f.write(image)
    return {"jpeg_bytes": len(image), "saved": str(output) if output else None}
