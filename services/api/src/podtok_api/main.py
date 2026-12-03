from fastapi import FastAPI

from podtok_api.routers import auth
from podtok_core import get_settings

app = FastAPI(title="pod_tok API", version="0.1.0")
app.include_router(auth.router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "env": get_settings().env}
