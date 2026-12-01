from slowapi import Limiter
from slowapi.util import get_remote_address

# Em memória: a API roda num processo só. Via túnel SSH todo cliente aparece como
# 127.0.0.1, então o limite vale para o painel inteiro, o que já é o desejado.
limiter = Limiter(key_func=get_remote_address, default_limits=["300/minute"])
