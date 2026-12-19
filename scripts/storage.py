"""Implicit FTPS, using a single content-derived filename at the storage root."""

import ftplib
import hashlib
import socket
from contextlib import contextmanager

from scripts import lan


class Storage(ftplib.FTP_TLS):
    def connect_printer(self, printer):
        self.host = printer.host
        raw = socket.create_connection((self.host, lan.FTPS), timeout=self.timeout)
        self.af = raw.family
        self.sock = self.context.wrap_socket(raw, server_hostname=self.host)
        self.file = self.sock.makefile("r", encoding=self.encoding)
        self.welcome = self.getresp()
        self.login("bblp", printer.code)
        self.prot_p()
        self.voidcmd("TYPE I")

    def ntransfercmd(self, cmd, rest=None):
        # Bambu requires data channels to reuse the control connection's TLS session.
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        return self.context.wrap_socket(
            conn, server_hostname=self.host, session=self.sock.session
        ), size


@contextmanager
def storage(printer):
    ftp = Storage(context=printer.tls(lan.FTPS), timeout=15)
    try:
        ftp.connect_printer(printer)
        yield ftp
    finally:
        ftp.close()


def name(job):
    return "p2s-" + job["sha256"][:24] + ".gcode.3mf"


def transfer(printer, path, job, *, upload=False):
    remote = name(job)
    size = path.stat().st_size
    with storage(printer) as ftp:
        try:
            existing = ftp.size(remote)
        except ftplib.error_perm as e:
            if not upload or not str(e).startswith("550"):
                raise
            # Never overwrite an existing job, even if SIZE is unavailable.
            if any(item.split("/")[-1].casefold() == remote for item in ftp.nlst()):
                raise ValueError("Remote file exists but size unavailable; inspect storage.")
            ftp.voidcmd("TYPE I")
            with path.open("rb") as src, ftp.transfercmd("STOR " + remote) as conn:
                while block := src.read(65536):
                    conn.sendall(block)
                if "vsFTPd" in ftp.welcome:
                    conn.unwrap()
                else:
                    conn.shutdown(socket.SHUT_RDWR)
            ftp.voidresp()
            existing = ftp.size(remote)
        if existing != size:
            raise ValueError("Remote size mismatch. Not overwriting; inspect printer storage.")
        digest = hashlib.sha256()
        with ftp.transfercmd("RETR " + remote) as conn:
            remaining = size
            while block := conn.recv(65536):
                remaining -= len(block)
                if remaining < 0:
                    raise ValueError("Unexpected data after remote job.")
                digest.update(block)
        ftp.voidresp()
        if digest.hexdigest() != job["sha256"]:
            raise ValueError("Remote verification failed. Do not start this file.")
    return {"verified_file": remote, "sha256": job["sha256"]}
