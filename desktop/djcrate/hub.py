"""Central de progresso: substitui o gateway Node + Redis (tudo no mesmo processo)."""
import json
import logging
from typing import Optional

from fastapi import WebSocket

log = logging.getLogger("djcrate.hub")
MAX_JOBS_KEPT = 300


class ProgressHub:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()
        self.jobs: dict[str, dict] = {}

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.clients.add(ws)
        # Quem recarrega a página volta a ver os downloads que ainda estão rodando
        for payload in list(self.jobs.values()):
            if payload.get("status") not in ("completed", "error"):
                try:
                    await ws.send_text(json.dumps(payload))
                except Exception:
                    break

    def disconnect(self, ws: WebSocket) -> None:
        self.clients.discard(ws)

    def get(self, job_id: str) -> Optional[dict]:
        return self.jobs.get(job_id)

    def register(self, payload: dict) -> None:
        """Guarda o estado de um job sem avisar os clientes (ex.: job recém-criado na fila)."""
        self.jobs[payload["job_id"]] = payload
        self._trim()

    async def update(self, payload: dict) -> None:
        self.jobs[payload["job_id"]] = payload
        self._trim()
        text = json.dumps(payload)
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    async def broadcast_json(self, payload: dict) -> None:
        text = json.dumps(payload, ensure_ascii=False)
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    def _trim(self) -> None:
        if len(self.jobs) <= MAX_JOBS_KEPT:
            return
        finished = [k for k, v in self.jobs.items() if v.get("status") in ("completed", "error")]
        for key in finished[: len(self.jobs) - MAX_JOBS_KEPT]:
            self.jobs.pop(key, None)


hub = ProgressHub()
