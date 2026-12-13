"""Linux kernel process events (netlink proc connector).

The kernel pushes an event the instant any process forks, execs or exits, so commands
that live only milliseconds are still seen, unlike 2 s polling. Needs root (or
CAP_NET_ADMIN). Pure Python: no eBPF/bcc or extra packages.
"""
from __future__ import annotations

import logging
import os
import select
import socket
import struct
import sys
import threading
from typing import Callable

log = logging.getLogger(__name__)

NETLINK_CONNECTOR = 11
CN_IDX_PROC = 1
CN_VAL_PROC = 1
PROC_CN_MCAST_LISTEN = 1
PROC_CN_MCAST_IGNORE = 2
NLMSG_DONE = 3

PROC_EVENT_FORK = 0x00000001
PROC_EVENT_EXEC = 0x00000002
PROC_EVENT_EXIT = 0x80000000

_NLHDR = struct.Struct("=IHHII")        # len, type, flags, seq, pid
_CNMSG = struct.Struct("=IIIIHH")       # idx, val, seq, ack, len, flags
_EVHDR = struct.Struct("=IIQ")          # what, cpu, timestamp_ns


def supported() -> bool:
    return sys.platform.startswith("linux") and hasattr(socket, "AF_NETLINK")


class ProcEventListener:
    """Calls on_fork(parent_tgid, child_tgid), on_exec(tgid), on_exit(tgid) from its thread."""

    def __init__(self, on_exec: Callable[[int], None], on_fork: Callable[[int, int], None],
                 on_exit: Callable[[int], None], stop: threading.Event):
        self.on_exec, self.on_fork, self.on_exit, self.stop = on_exec, on_fork, on_exit, stop
        self.sock: socket.socket | None = None
        self.events = 0

    def open(self) -> None:
        """Subscribe; raises PermissionError/OSError when not allowed (not root)."""
        s = socket.socket(socket.AF_NETLINK, socket.SOCK_DGRAM, NETLINK_CONNECTOR)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 * 1024 * 1024)
        s.bind((0, CN_IDX_PROC))
        self._send(s, PROC_CN_MCAST_LISTEN)
        self.sock = s

    @staticmethod
    def _send(s: socket.socket, op: int) -> None:
        payload = struct.pack("=I", op)
        cn = _CNMSG.pack(CN_IDX_PROC, CN_VAL_PROC, 0, 0, len(payload), 0) + payload
        s.send(_NLHDR.pack(_NLHDR.size + len(cn), NLMSG_DONE, 0, 0, os.getpid()) + cn)

    def parse(self, data: bytes) -> None:
        off = 0
        while off + _NLHDR.size <= len(data):
            nl_len = _NLHDR.unpack_from(data, off)[0]
            if nl_len < _NLHDR.size:
                break
            body = off + _NLHDR.size + _CNMSG.size
            if body + _EVHDR.size <= len(data):
                what = _EVHDR.unpack_from(data, body)[0]
                ev = body + _EVHDR.size
                if what == PROC_EVENT_EXEC:
                    pid, tgid = struct.unpack_from("=II", data, ev)
                    if pid == tgid:
                        self.on_exec(tgid)
                elif what == PROC_EVENT_FORK:
                    _ppid, ptgid, cpid, ctgid = struct.unpack_from("=IIII", data, ev)
                    if cpid == ctgid:          # a new process, not a new thread
                        self.on_fork(ptgid, ctgid)
                elif what == PROC_EVENT_EXIT:
                    pid, tgid = struct.unpack_from("=II", data, ev)
                    if pid == tgid:
                        self.on_exit(tgid)
                self.events += 1
            off += (nl_len + 3) & ~3

    def run(self) -> None:
        assert self.sock is not None
        try:
            while not self.stop.is_set():
                r, _, _ = select.select([self.sock], [], [], 0.5)
                if not r:
                    continue
                try:
                    data = self.sock.recv(65536)
                except OSError as e:     # ENOBUFS: burst overflowed the buffer; keep going
                    log.debug("proc events recv: %s", e)
                    continue
                try:
                    self.parse(data)
                except Exception:
                    log.exception("proc event handling failed")
        finally:
            try:
                self._send(self.sock, PROC_CN_MCAST_IGNORE)
            except OSError:
                pass
            self.sock.close()
