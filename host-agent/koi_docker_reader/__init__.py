"""koi-docker-reader: único processo do koi-control com acesso ao socket do Docker.

Roda como koi-dockerro (grupo docker), sem capabilities. Só executa operações
docker.* do contrato, só faz GET em URLs de uma allowlist fixa e só devolve
campos de uma allowlist (nunca Env, Cmd, labels arbitrários ou caminhos do host).
"""
