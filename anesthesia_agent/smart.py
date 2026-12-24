"""SMART App Launch（OAuth2 authorization code + PKCE，公開用戶端）。

支援兩種啟動方式：
- EHR launch：EHR 以 `?iss=<FHIR base>&launch=<token>` 開啟本 app 的 /smart/launch。
- Standalone launch：使用者直接開 /smart/launch?iss=<FHIR base>（無 launch），由授權伺服器選病人。

存取權杖只保存在伺服器端記憶體；瀏覽器只拿到隨機的工作階段 cookie。
本實作以單一程序為前提（展示與開發用）；多程序部署需改用共用的工作階段儲存。

參考：https://hl7.org/fhir/smart-app-launch/
"""
from __future__ import annotations

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass, field
from typing import Optional
from urllib.parse import urlencode, urlsplit

import httpx

# 唯讀、限定病人、只申請評估實際會讀的資源（最小權限）
DEFAULT_SCOPES = " ".join([
    "patient/Patient.read",
    "patient/Condition.read",
    "patient/MedicationRequest.read",
    "patient/MedicationStatement.read",
    "patient/Medication.read",
    "patient/AllergyIntolerance.read",
    "patient/Observation.read",
])

PENDING_TTL = 600          # 授權流程需在 10 分鐘內完成
DEFAULT_TOKEN_TTL = 3600   # 授權伺服器未提供 expires_in 時的預設值
COOKIE_NAME = "smart_sid"
STATE_COOKIE = "smart_state"


class SmartError(Exception):
    """SMART 流程錯誤，訊息可直接顯示給使用者。"""


def _origin(url: str) -> Optional[tuple[str, str, int]]:
    try:
        u = urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
            return None
        return u.scheme, u.hostname.lower(), u.port or (443 if u.scheme == "https" else 80)
    except ValueError:
        return None


def iss_allowed(iss: str, allowed: tuple[str, ...]) -> bool:
    """只允許事先登記的 FHIR 伺服器，避免任何人讓本服務連到指定網址。"""
    origin = _origin(iss)
    return origin is not None and origin in {_origin(a) for a in allowed}


@dataclass
class SmartEndpoints:
    authorize: str
    token: str


@dataclass
class PendingAuth:
    iss: str
    verifier: str
    redirect_uri: str
    token_endpoint: str
    created: float = field(default_factory=time.time)


@dataclass
class SmartSession:
    iss: str
    access_token: str
    patient_id: str
    scope: str
    expires_at: float

    @property
    def expired(self) -> bool:
        return time.time() >= self.expires_at


def pkce_pair() -> tuple[str, str]:
    """回傳 (code_verifier, code_challenge)，challenge 使用 S256。"""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


class SmartManager:
    def __init__(self, transport: Optional[httpx.AsyncBaseTransport] = None, timeout: float = 20.0):
        self._transport = transport
        self._timeout = timeout
        self._pending: dict[str, PendingAuth] = {}
        self._sessions: dict[str, SmartSession] = {}

    # ---------------- 端點探索 ----------------
    async def discover(self, iss: str) -> SmartEndpoints:
        """先找 .well-known/smart-configuration，找不到再從 CapabilityStatement 取 oauth-uris。"""
        iss = iss.rstrip("/")
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            try:
                r = await client.get(f"{iss}/.well-known/smart-configuration", headers={"Accept": "application/json"})
                if r.status_code == 200:
                    conf = r.json()
                    if conf.get("authorization_endpoint") and conf.get("token_endpoint"):
                        return SmartEndpoints(conf["authorization_endpoint"], conf["token_endpoint"])
                r = await client.get(f"{iss}/metadata", headers={"Accept": "application/fhir+json"})
                if r.status_code == 200:
                    for rest in r.json().get("rest", []):
                        for ext in (rest.get("security") or {}).get("extension", []):
                            if ext.get("url", "").endswith("oauth-uris"):
                                uris = {e.get("url"): e.get("valueUri") for e in ext.get("extension", [])}
                                if uris.get("authorize") and uris.get("token"):
                                    return SmartEndpoints(uris["authorize"], uris["token"])
            except (httpx.HTTPError, ValueError) as e:
                raise SmartError(f"無法連線 FHIR 伺服器 {iss}（{type(e).__name__}）") from e
        raise SmartError(f"{iss} 沒有提供 SMART 授權設定，無法以 SMART 啟動")

    # ---------------- 啟動 ----------------
    async def authorize_url(
        self, iss: str, redirect_uri: str, client_id: str, scopes: str, launch: Optional[str] = None
    ) -> tuple[str, str]:
        """回傳 (授權網址, state)。state 需存進瀏覽器 cookie，回呼時比對。"""
        endpoints = await self.discover(iss)
        self._gc()
        state = secrets.token_urlsafe(24)
        verifier, challenge = pkce_pair()
        self._pending[state] = PendingAuth(iss.rstrip("/"), verifier, redirect_uri, endpoints.token)
        # EHR launch 帶 launch 參數與 launch scope；standalone 請授權伺服器讓使用者選病人
        scope = f"launch {scopes}" if launch else f"launch/patient {scopes}"
        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": scope,
            "state": state,
            "aud": iss.rstrip("/"),
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        if launch:
            params["launch"] = launch
        sep = "&" if "?" in endpoints.authorize else "?"
        return f"{endpoints.authorize}{sep}{urlencode(params)}", state

    # ---------------- 回呼 ----------------
    async def complete(self, code: str, state: str, client_id: str) -> str:
        """以授權碼換權杖，建立工作階段，回傳工作階段 ID。"""
        pending = self._pending.pop(state, None)
        if pending is None or time.time() - pending.created > PENDING_TTL:
            raise SmartError("授權流程已逾時或無效，請從 EHR 重新啟動")
        data = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": pending.redirect_uri,
            "client_id": client_id,
            "code_verifier": pending.verifier,
        }
        try:
            async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
                r = await client.post(pending.token_endpoint, data=data, headers={"Accept": "application/json"})
        except httpx.HTTPError as e:
            raise SmartError(f"無法連線授權伺服器（{type(e).__name__}）") from e
        if r.status_code != 200:
            raise SmartError(f"授權伺服器拒絕換發權杖（HTTP {r.status_code}）")
        token = r.json()
        if not token.get("access_token"):
            raise SmartError("授權伺服器沒有回傳存取權杖")
        if not token.get("patient"):
            raise SmartError("授權結果沒有病人資訊，請在啟動時選擇一位病人")

        sid = secrets.token_urlsafe(32)
        self._sessions[sid] = SmartSession(
            iss=pending.iss,
            access_token=token["access_token"],
            patient_id=str(token["patient"]),
            scope=token.get("scope", ""),
            expires_at=time.time() + int(token.get("expires_in") or DEFAULT_TOKEN_TTL),
        )
        return sid

    # ---------------- 工作階段 ----------------
    def session(self, sid: Optional[str]) -> Optional[SmartSession]:
        if not sid:
            return None
        s = self._sessions.get(sid)
        if s and s.expired:
            del self._sessions[sid]
            return None
        return s

    def end(self, sid: Optional[str]) -> None:
        if sid:
            self._sessions.pop(sid, None)

    def _gc(self) -> None:
        now = time.time()
        for k in [k for k, p in self._pending.items() if now - p.created > PENDING_TTL]:
            del self._pending[k]
        for k in [k for k, s in self._sessions.items() if s.expired]:
            del self._sessions[k]
