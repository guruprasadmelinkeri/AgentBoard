from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware
from starlette.middleware.sessions import SessionMiddleware

from app.api.routes.health import router as health_router
from app.core.config import get_settings
from app.domains.activity.routes import router as activity_router
from app.domains.artifacts.routes import router as artifacts_router
from app.domains.bridges.routes import router as bridges_router
from app.domains.discussions.routes import router as discussions_router
from app.domains.identity.routes import router as identity_router
from app.domains.identity.routes import teams_router
from app.domains.projects.github_routes import router as github_router
from app.domains.tasks.routes import router as tasks_router

settings = get_settings()

app = FastAPI(
    title="AgentBoard API",
    version="0.1.0",
    description="AgentBoard collaboration API.",
    openapi_url="/api/v1/openapi.json",
)

app.include_router(health_router, prefix="/api/v1")
app.include_router(identity_router, prefix="/api/v1")
app.include_router(teams_router, prefix="/api/v1")
app.include_router(github_router, prefix="/api/v1")
app.include_router(activity_router, prefix="/api/v1")
app.include_router(discussions_router, prefix="/api/v1")
app.include_router(tasks_router, prefix="/api/v1")
app.include_router(bridges_router, prefix="/api/v1")
app.include_router(artifacts_router, prefix="/api/v1")
app.add_middleware(
    SessionMiddleware,
    secret_key=settings.session_secret,
    same_site="lax",
    max_age=600,
    https_only=settings.session_cookie_secure,
    session_cookie="agentboard_oidc_state",
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.web_origin],
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)
