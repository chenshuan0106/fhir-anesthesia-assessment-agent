"""環境變數設定。"""
from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    fhir_base_url: str
    fhir_auth_token: str | None
    fhir_timeout: float
    agent_api_key: str | None
    public_base_url: str | None
    dify_base_url: str | None
    dify_api_key: str | None
    # SMART App Launch
    smart_client_id: str = "anesthesia-assessment-agent"
    smart_redirect_uri: str | None = None
    smart_scopes: str | None = None

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            fhir_base_url=os.getenv("FHIR_BASE_URL", "https://hapi.fhir.org/baseR4").rstrip("/"),
            fhir_auth_token=os.getenv("FHIR_AUTH_TOKEN") or None,
            fhir_timeout=float(os.getenv("FHIR_TIMEOUT", "30")),
            agent_api_key=os.getenv("AGENT_API_KEY") or None,
            public_base_url=(os.getenv("PUBLIC_BASE_URL") or "").rstrip("/") or None,
            dify_base_url=(os.getenv("ANESTHESIA_DIFY_BASE_URL") or os.getenv("DIFY_BASE_URL") or "").rstrip("/") or None,
            dify_api_key=os.getenv("ANESTHESIA_DIFY_API_KEY") or None,
            smart_client_id=os.getenv("SMART_CLIENT_ID") or "anesthesia-assessment-agent",
            smart_redirect_uri=os.getenv("SMART_REDIRECT_URI") or None,
            smart_scopes=os.getenv("SMART_SCOPES") or None,
        )
