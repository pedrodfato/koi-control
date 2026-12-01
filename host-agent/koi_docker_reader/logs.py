"""Logs do Docker: decodifica o stream, limpa e limita.

Sem TTY o Docker multiplexa stdout/stderr em quadros com cabeçalho de 8 bytes
(stream, 0, 0, 0, tamanho big-endian). Com TTY vem texto cru. Sequências ANSI e
caracteres de controle são removidos; UTF-8 inválido é substituído; cada linha
e o total têm teto.
"""

import re
import struct

MAX_LINE_CHARS = 4096
MAX_TOTAL_CHARS = 512 * 1024

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_TS = re.compile(r"^(\d{4}-\d\d-\d\dT[\d:.]+(?:Z|[+-]\d\d:\d\d)) ")
_STREAMS = {0: "stdin", 1: "stdout", 2: "stderr"}


def demux(data: bytes) -> list[tuple[str, bytes]]:
    """Quadros (stream, payload). Um quadro incompleto no fim (corte por limite) é descartado."""
    frames, pos = [], 0
    while pos + 8 <= len(data):
        stream, size = data[pos], struct.unpack(">I", data[pos + 4:pos + 8])[0]
        if stream not in _STREAMS or data[pos + 1:pos + 4] != b"\x00\x00\x00":
            break  # não é stream multiplexado válido
        end = pos + 8 + size
        if end > len(data):
            break
        frames.append((_STREAMS[stream], data[pos + 8:end]))
        pos = end
    return frames


def clean(text: str) -> str:
    text = _CONTROL.sub("", _ANSI.sub("", text.replace("\r\n", "\n")))
    return text if len(text) <= MAX_LINE_CHARS else text[:MAX_LINE_CHARS] + " …[linha cortada]"


def parse(data: bytes, multiplexed: bool, truncated_input: bool) -> dict:
    chunks = demux(data) if multiplexed else [("stdout", data)]
    lines, total, truncated = [], 0, truncated_input
    for stream, payload in chunks:
        for raw in payload.decode("utf-8", errors="replace").split("\n"):
            raw = raw.rstrip("\r")
            if not raw:
                continue
            ts = None
            m = _TS.match(raw)
            if m:
                ts, raw = m.group(1), raw[m.end():]
            text = clean(raw)
            total += len(text)
            if total > MAX_TOTAL_CHARS:
                truncated = True
                break
            lines.append({"stream": stream, "ts": ts, "text": text})
        if truncated and total > MAX_TOTAL_CHARS:
            break
    return {"lines": lines, "truncated": truncated}
