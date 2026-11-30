import os
import secrets
from pathlib import Path

config = Path(__file__).with_name(".env")
password = secrets.token_urlsafe(18)
values = (
    f"APP_SECRET={secrets.token_urlsafe(48)}\n"
    f"BOOTSTRAP_ADMIN=admin\nBOOTSTRAP_PASSWORD={password}\n"
    f"BRIDGE_KEY={secrets.token_urlsafe(48)}\n"
    "COOKIE_SECURE=0\nBIND_ADDRESS=127.0.0.1\nWEB_PORT=18080\n"
)
try:
    fd = os.open(config, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
except FileExistsError:
    print(".env ya existe. Se conservó la configuración guardada.")
else:
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        file.write(values)
    print("Usuario inicial: admin")
    print(f"Contraseña inicial: {password}")
