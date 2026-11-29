from fastapi import FastAPI

from podtok_core import get_settings

app = FastAPI(title="pod_tok API", version="0.1.0")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "env": get_settings().env}
