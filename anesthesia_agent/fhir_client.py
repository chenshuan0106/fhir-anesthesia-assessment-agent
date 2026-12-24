"""精簡的非同步 FHIR R4 REST client（read / search 分頁 / transaction）。"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

import httpx

FHIR_JSON = "application/fhir+json"


class FhirError(Exception):
    def __init__(self, message: str, status_code: Optional[int] = None):
        super().__init__(message)
        self.status_code = status_code


@dataclass
class SearchResult:
    resources: list[dict[str, Any]] = field(default_factory=list)
    problem: Optional[str] = None  # 讀不到或不完整的原因；None 代表完整


# 伺服器不支援或未授權該資源：保留其他資料繼續評估，但必須告知使用者
UNSUPPORTED_STATUSES = frozenset({400, 403, 404, 405, 406, 410, 422, 501})


class FhirClient:
    def __init__(
        self,
        base_url: str,
        token: Optional[str] = None,
        timeout: float = 30.0,
        max_pages: int = 10,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        headers = {"Accept": FHIR_JSON}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self.base_url = base_url.rstrip("/")
        self.max_pages = max_pages
        self._client = httpx.AsyncClient(
            base_url=self.base_url + "/", headers=headers, timeout=timeout, transport=transport
        )

    async def __aenter__(self) -> "FhirClient":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    @staticmethod
    def _raise_for(response: httpx.Response, what: str) -> None:
        if response.status_code >= 400:
            detail = ""
            try:
                issues = response.json().get("issue", [])
                detail = "; ".join(i.get("diagnostics", "") for i in issues if i.get("diagnostics"))
            except ValueError:
                pass
            raise FhirError(f"{what} 失敗（HTTP {response.status_code}）{': ' + detail if detail else ''}", response.status_code)

    async def _send(self, method: str, url: str, what: str, **kw: Any) -> httpx.Response:
        """網路層錯誤統一轉成 FhirError：逾時 → 504，其他連線錯誤 → 502。"""
        try:
            return await self._client.request(method, url, **kw)
        except httpx.TimeoutException as e:
            raise FhirError(f"{what} 逾時：FHIR 伺服器未回應", 504) from e
        except httpx.HTTPError as e:
            raise FhirError(f"{what} 失敗：無法連線 FHIR 伺服器（{type(e).__name__}）", 502) from e

    async def read(self, resource_type: str, resource_id: str) -> dict[str, Any]:
        what = f"讀取 {resource_type}/{resource_id}"
        r = await self._send("GET", f"{resource_type}/{resource_id}", what)
        self._raise_for(r, what)
        return r.json()

    async def search(self, resource_type: str, params: dict[str, Any]) -> SearchResult:
        """搜尋並依 Bundle.link[next] 取回所有頁（上限 max_pages），包含 _include 的資源。

        伺服器不支援該資源或資料沒取完時不拋出例外，而是在 problem 說明；
        逾時、連線失敗、權杖失效與伺服器錯誤則視為整體失敗。
        """
        what = f"搜尋 {resource_type}"
        r = await self._send("GET", resource_type, what, params=params)
        if r.status_code == 400 and "_include" in params:
            r = await self._send("GET", resource_type, what, params={k: v for k, v in params.items() if k != "_include"})
        if r.status_code in UNSUPPORTED_STATUSES:
            return SearchResult(problem=f"伺服器不支援或未授權（HTTP {r.status_code}）")

        result = SearchResult()
        for page in range(1, self.max_pages + 1):
            self._raise_for(r, what)
            bundle = r.json()
            result.resources.extend(e["resource"] for e in bundle.get("entry", []) if "resource" in e)
            next_url = next((l["url"] for l in bundle.get("link", []) if l.get("relation") == "next"), None)
            if not next_url:
                return result
            if page == self.max_pages:
                break
            if not self._same_origin(next_url):
                # 不把存取權杖送到其他主機
                result.problem = "伺服器的下一頁網址指向其他主機，未繼續讀取"
                return result
            r = await self._send("GET", next_url, what)
        result.problem = f"資料超過 {self.max_pages} 頁，只讀到前 {len(result.resources)} 筆"
        return result

    def _same_origin(self, url: str) -> bool:
        base, target = httpx.URL(self.base_url), httpx.URL(self.base_url + "/").join(url)
        return (base.scheme, base.host, base.port) == (target.scheme, target.host, target.port)

    async def transaction(self, bundle: dict[str, Any]) -> dict[str, Any]:
        r = await self._send("POST", "", "寫入 transaction Bundle", json=bundle, headers={"Content-Type": FHIR_JSON})
        self._raise_for(r, "寫入 transaction Bundle")
        return r.json()
