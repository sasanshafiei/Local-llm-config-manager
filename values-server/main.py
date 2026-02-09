import argparse
import json
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
import uvicorn

app = FastAPI(title="Values Service")

VALUES_DIR: Path | None = None

@app.get("/{app_name}")
def get_values(app_name: str):
    assert VALUES_DIR is not None

    values_path = VALUES_DIR / f"{app_name}.value.json"
    if not values_path.exists():
        raise HTTPException(status_code=404, detail="Values not found")

    try:
        data = json.loads(values_path.read_text(encoding="utf-8"))
        return JSONResponse(content=data)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to read values: {e}")

def parse_listen(listen: str) -> tuple[str, int]:
    host, port_str = listen.split(":")
    return host, int(port_str)

def main():
    global VALUES_DIR

    parser = argparse.ArgumentParser()
    parser.add_argument("--values-dir", default="/data/values")
    parser.add_argument("--listen", default="0.0.0.0:5002")
    args = parser.parse_args()

    VALUES_DIR = Path(args.values_dir)

    host, port = parse_listen(args.listen)
    uvicorn.run(app, host=host, port=port)

if __name__ == "__main__":
    main()
