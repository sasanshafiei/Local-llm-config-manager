import argparse
import json
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
import uvicorn

app = FastAPI(title="Schema Service")

SCHEMA_DIR: Path | None = None

@app.get("/{app_name}")
def get_schema(app_name: str):
    assert SCHEMA_DIR is not None

    schema_path = SCHEMA_DIR / f"{app_name}.schema.json"
    if not schema_path.exists():
        raise HTTPException(status_code=404, detail="Schema not found")

    try:
        data = json.loads(schema_path.read_text(encoding="utf-8"))
        return JSONResponse(content=data)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to read schema: {e}")

def parse_listen(listen: str) -> tuple[str, int]:
    host, port_str = listen.split(":")
    return host, int(port_str)

def main():
    global SCHEMA_DIR

    parser = argparse.ArgumentParser()
    parser.add_argument("--schema-dir", default="/data/schemas")
    parser.add_argument("--listen", default="0.0.0.0:5001")
    args = parser.parse_args()

    SCHEMA_DIR = Path(args.schema_dir)

    host, port = parse_listen(args.listen)
    uvicorn.run(app, host=host, port=port)

if __name__ == "__main__":
    main()
