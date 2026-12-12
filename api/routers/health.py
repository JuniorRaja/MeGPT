import httpx
from fastapi import APIRouter

from services.llm_service import providers
from services.pocketbase_service import pocketbase_service
from services.qdrant_service import qdrant_service
from services.tracing_service import tracing_service

router = APIRouter()


@router.get("/health")
async def health_check() -> dict:
    checks: dict[str, str] = {}

    try:
        info = await qdrant_service.client.get_collections()
        checks["qdrant"] = f"ok ({len(info.collections)} collections)"
    except Exception as exc:
        checks["qdrant"] = f"error: {exc}"

    # LLM: list models on the primary provider (free call, proves the key works).
    provs = providers()
    if not provs:
        checks["llm"] = "error: no provider key set"
    else:
        prov = provs[0]
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(f"{prov.base_url}/models", headers=prov.headers)
            checks["llm"] = f"ok ({prov.name})" if resp.status_code == 200 else f"{prov.name} http {resp.status_code}"
        except Exception as exc:
            checks["llm"] = f"error ({prov.name}): {exc}"

    checks["pocketbase"] = await pocketbase_service.status()

    all_ok = all(v.startswith("ok") for v in checks.values())
    # Tracing is optional, so it never makes the service "degraded".
    checks["langfuse"] = "on" if tracing_service.enabled else "off (no keys)"
    return {"status": "ok" if all_ok else "degraded", "services": checks}
