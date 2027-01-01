"""Tiny client for Odoo's XML-RPC API (standard library only). Used by checks and graders;
loading runs inside Odoo instead (see loader.py)."""

from __future__ import annotations

import time
import xmlrpc.client
from dataclasses import dataclass


@dataclass
class OdooConfig:
    url: str = "http://localhost:8069"
    db: str = "ledger_base"
    user: str = "admin"
    password: str = "admin"


class Odoo:
    def __init__(self, cfg: OdooConfig, wait_seconds: float = 60):
        self.cfg = cfg
        common = xmlrpc.client.ServerProxy(f"{cfg.url}/xmlrpc/2/common", allow_none=True)
        deadline = time.time() + wait_seconds
        while True:  # Odoo can take a few seconds to come up
            try:
                self.uid = common.authenticate(cfg.db, cfg.user, cfg.password, {})
                break
            except (ConnectionError, OSError):
                if time.time() > deadline:
                    raise
                time.sleep(2)
        if not self.uid:
            raise RuntimeError(f"Login to Odoo database '{cfg.db}' failed")
        self._obj = xmlrpc.client.ServerProxy(f"{cfg.url}/xmlrpc/2/object", allow_none=True)

    def call(self, model: str, method: str, *args, context: dict | None = None, **kwargs):
        if context:
            kwargs["context"] = context
        try:
            return self._obj.execute_kw(self.cfg.db, self.uid, self.cfg.password,
                                        model, method, list(args), kwargs)
        except xmlrpc.client.Fault as e:
            # Many Odoo buttons return None, which XML-RPC can't send back. The
            # method has already run and been committed when this is raised.
            if "cannot marshal None" in e.faultString:
                return None
            raise

    # Convenience wrappers -------------------------------------------------
    def create(self, model: str, values: dict, context: dict | None = None) -> int:
        return self.call(model, "create", values, context=context)

    def write(self, model: str, ids: list[int], values: dict) -> bool:
        return self.call(model, "write", ids, values)

    def read(self, model: str, ids: list[int], fields: list[str]) -> list[dict]:
        return self.call(model, "read", ids, fields=fields)

    def search(self, model: str, domain: list, limit: int | None = None) -> list[int]:
        kw = {"limit": limit} if limit else {}
        return self.call(model, "search", domain, **kw)

    def search_read(self, model: str, domain: list, fields: list[str]) -> list[dict]:
        return self.call(model, "search_read", domain, fields=fields)

    def ref(self, xml_id: str) -> int:
        module, name = xml_id.split(".")
        rows = self.search_read("ir.model.data", [["module", "=", module], ["name", "=", name]],
                                ["res_id"])
        if not rows:
            raise KeyError(xml_id)
        return rows[0]["res_id"]
