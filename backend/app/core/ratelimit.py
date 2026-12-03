from slowapi import Limiter

from app.core.deps import client_ip

# Em memória: a API roda num processo só. A chave é o IP real (X-Forwarded-For do
# Tailscale Serve, validado); pelo túnel SSH todo cliente aparece com o mesmo IP do
# gateway, e o limite vale para o painel inteiro.
limiter = Limiter(key_func=client_ip, default_limits=["300/minute"])
