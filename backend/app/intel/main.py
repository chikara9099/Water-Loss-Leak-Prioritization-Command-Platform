from fastapi import FastAPI

app = FastAPI(title="NRW Intel Service")


@app.get("/health")
def health():
    return {"status": "ok", "service": "intel"}
