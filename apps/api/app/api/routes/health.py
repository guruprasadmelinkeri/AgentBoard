from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/health", operation_id="getHealth")
async def get_health() -> dict[str, str]:
    """Report process liveness; this endpoint does not represent product logic."""
    return {"status": "ok"}
