"""Guardas estáticas do front: conteúdo vindo do host (logs, nomes) é sempre texto."""

import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "frontend" / "src"


def test_frontend_never_injects_html():
    pattern = re.compile(r"dangerouslySetInnerHTML|\.innerHTML\s*=|insertAdjacentHTML|document\.write")
    offenders = [str(p.relative_to(SRC)) for p in SRC.rglob("*.ts*") if pattern.search(p.read_text())]
    assert offenders == []


def test_docker_logs_ui_is_admin_only():
    text = (SRC / "pages" / "Docker.tsx").read_text()
    assert "{isAdmin && <LogsPanel" in text
