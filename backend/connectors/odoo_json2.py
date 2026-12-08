"""Odoo connector for Odoo 19+ (JSON-2 API). Read-only use in the Atlas; one instance per customer database."""
import json
import urllib.error
import urllib.request


class OdooError(RuntimeError):
    pass


class OdooJson2:
    def __init__(self, url: str, api_key: str, timeout: int = 120):
        self.url = url.rstrip("/")
        self.key = api_key
        self.timeout = timeout
        self.calls = 0

    @classmethod
    def from_file(cls, path: str) -> "OdooJson2":
        url, key = open(path).read().split()[:2]
        return cls(url, key)

    def call(self, model: str, method: str, **body):
        req = urllib.request.Request(
            f"{self.url}/json/2/{model}/{method}", data=json.dumps(body).encode(),
            headers={"Authorization": "bearer " + self.key, "Content-Type": "application/json"})
        self.calls += 1
        try:
            return json.load(urllib.request.urlopen(req, timeout=self.timeout))
        except urllib.error.HTTPError as e:
            raw = e.read().decode() or "{}"
            try:
                msg = json.loads(raw).get("message", raw)
            except ValueError:
                msg = raw
            raise OdooError(f"{model}.{method}: {msg}") from None

    def search_read(self, model, domain, fields, order=None, limit=None, context=None):
        body = {"domain": domain, "fields": fields}
        if order:
            body["order"] = order
        if limit:
            body["limit"] = limit
        if context:
            body["context"] = context
        return self.call(model, "search_read", **body)

    def count(self, model, domain=None):
        return self.call(model, "search_count", domain=domain or [])
