"""Open-Meteo endpoints, free and customer (commercial) plan, for the sources that take an ``api_key`` secret.

Free: ``https://api.open-meteo.com`` (non-commercial use, under 10,000 calls a day). With a key of a paid plan the
same requests go to the ``customer-`` hosts with ``apikey`` added. https://open-meteo.com/en/terms
"""

from __future__ import annotations

HOSTS = {"forecast": "https://api.open-meteo.com", "air": "https://air-quality-api.open-meteo.com",
         "marine": "https://marine-api.open-meteo.com", "archive": "https://archive-api.open-meteo.com",
         "customer_forecast": "https://customer-api.open-meteo.com",
         "customer_air": "https://customer-air-quality-api.open-meteo.com",
         "customer_marine": "https://customer-marine-api.open-meteo.com",
         "customer_archive": "https://customer-archive-api.open-meteo.com"}


def endpoint(kind: str, key: str | None, hosts: dict[str, str] = HOSTS) -> tuple[str, dict[str, str]]:
    """``(base URL, extra query parameters)`` of the ``forecast``, ``air``, ``marine`` or ``archive`` service."""
    if key:
        return hosts[f"customer_{kind}"], {"apikey": key}
    return hosts[kind], {}
