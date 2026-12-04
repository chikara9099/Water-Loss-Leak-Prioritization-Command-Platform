from fastapi import FastAPI

app = FastAPI(title="NRW Command API")


@app.get("/health")
def health():
    return {"status": "ok", "service": "api"}
