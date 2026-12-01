"""Identifica o processo do outro lado do Unix socket (SO_PEERCRED).

O kernel preenche pid/uid/gid no momento do connect(); o cliente não tem como
forjar esses valores. É a segunda barreira, depois das permissões do arquivo
do socket.
"""

import socket
import struct
from dataclasses import dataclass

_UCRED = struct.Struct("3i")


@dataclass(frozen=True)
class PeerCred:
    pid: int
    uid: int
    gid: int


def peer_cred(sock: socket.socket) -> PeerCred:
    raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, _UCRED.size)
    pid, uid, gid = _UCRED.unpack(raw)
    return PeerCred(pid=pid, uid=uid, gid=gid)


def is_allowed(cred: PeerCred, allowed_uids: frozenset[int], allowed_gids: frozenset[int]) -> bool:
    # root sempre pode (é o próprio dono do agent); o resto precisa estar na lista
    if cred.uid == 0:
        return True
    return cred.uid in allowed_uids or cred.gid in allowed_gids
