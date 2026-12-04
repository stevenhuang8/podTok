from fastapi import FastAPI

from podtok_api.routers import admin, auth, events, feed, library, onboarding, sessions
from podtok_core import get_settings

app = FastAPI(title="pod_tok API", version="0.1.0")
app.include_router(auth.router)
app.include_router(onboarding.router)
app.include_router(sessions.router)
app.include_router(events.router)
app.include_router(feed.router)
app.include_router(library.router)
app.include_router(admin.router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "env": get_settings().env}
