import argparse
import copy
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Tuple

import requests
import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from jsonschema import validate
from jsonschema.exceptions import ValidationError

app = FastAPI(title="Bot Service")

SCHEMA_SERVICE = ""
VALUES_SERVICE = ""
OLLAMA_URL = ""
MODEL = ""
VALUES_DIR = Path("/data/values")


# --- REQUIRED by assignment: _jk suffix in a function name ---
def ollama_chat_jk(messages, format_schema=None) -> Dict[str, Any]:
    """
    Calls Ollama /api/chat with stream=false and temperature=0.
    If format_schema is provided, asks Ollama for structured output.
    """
    payload: Dict[str, Any] = {
        "model": MODEL,
        "messages": messages,
        "stream": False,
        "options": {"temperature": 0},
    }
    if format_schema is not None:
        payload["format"] = format_schema

    try:
        r = requests.post(f"{OLLAMA_URL}/api/chat", json=payload, timeout=600)
    except requests.RequestException as e:
        raise HTTPException(status_code=500, detail=f"Failed to reach Ollama: {e}")

    if r.status_code != 200:
        raise HTTPException(status_code=500, detail=f"Ollama error: {r.status_code} {r.text}")

    return r.json()


def identify_app_name(user_input: str) -> str:
    # Force a tiny JSON output: {"app_name":"chat|matchmaking|tournament"}
    format_schema = {
        "type": "object",
        "properties": {
            "app_name": {"type": "string", "enum": ["chat", "matchmaking", "tournament"]}
        },
        "required": ["app_name"],
        "additionalProperties": False,
    }

    messages = [
        {"role": "system", "content": "You are a classifier. Pick which app the user refers to."},
        {"role": "user", "content": user_input},
    ]

    data = ollama_chat_jk(messages, format_schema=format_schema)
    content = data.get("message", {}).get("content", "{}")

    try:
        obj = json.loads(content)
        return obj["app_name"]
    except Exception:
        raise HTTPException(status_code=500, detail=f"Failed to parse app_name from LLM output: {content}")


def fetch_json(url: str) -> Dict[str, Any]:
    try:
        r = requests.get(url, timeout=10)
    except requests.RequestException as e:
        raise HTTPException(status_code=500, detail=f"Service request failed: {e}")

    if r.status_code == 404:
        raise HTTPException(status_code=404, detail="App not found")
    if r.status_code != 200:
        raise HTTPException(status_code=500, detail=f"Bad response from service: {r.status_code} {r.text}")

    return r.json()


def atomic_write_json(path: Path, obj: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_path = tempfile.mkstemp(prefix=path.name, dir=str(path.parent))
    os.close(tmp_fd)
    try:
        Path(tmp_path).write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        Path(tmp_path).replace(path)
    finally:
        try:
            Path(tmp_path).unlink(missing_ok=True)
        except Exception:
            pass


# ----------------------------
# Rule-based fast paths (kept)
# ----------------------------
def _extract_containers(values: Dict[str, Any], app_name: str) -> List[Dict[str, Any]]:
    """
    Returns a list of container dicts for the app (handles deployments/statefulsets).
    For this case study: chat + matchmaking are deployments; tournament is a statefulset.
    """
    containers: List[Dict[str, Any]] = []

    workloads = values.get("workloads", {})
    deployments = workloads.get("deployments", {})
    statefulsets = workloads.get("statefulsets", {})

    if app_name in deployments:
        app_obj = deployments[app_name]
        cont_map = (app_obj.get("containers") or {})
        for _, c in cont_map.items():
            if isinstance(c, dict):
                containers.append(c)

    if app_name in statefulsets:
        app_obj = statefulsets[app_name]
        cont_map = (app_obj.get("containers") or {})
        for _, c in cont_map.items():
            if isinstance(c, dict):
                containers.append(c)

    return containers


def apply_rule_based_change(app_name: str, user_input: str, values: Dict[str, Any]) -> Dict[str, Any] | None:
    """
    Returns updated values if a known rule matches; otherwise None.
    """
    text = user_input.strip()
    containers = _extract_containers(values, app_name)

    # 1) memory to Xmb  -> set resources.memory.limitMiB & requestMiB
    m_mem = re.search(r"\bmemory\b.*\bto\b\s*(\d+)\s*mb\b", text, re.IGNORECASE)
    if m_mem:
        mb = int(m_mem.group(1))
        for c in containers:
            mem = c.get("resources", {}).get("memory", {})
            if isinstance(mem, dict):
                mem["limitMiB"] = mb
                mem["requestMiB"] = mb
        return values

    # 2) set GAME_NAME env to toyblast (or any KEY)
    m_env = re.search(r"\bset\b\s+([A-Z0-9_]+)\s+env\s+to\s+([^\s]+)", text)
    if m_env:
        key = m_env.group(1)
        val = m_env.group(2)
        for c in containers:
            envs = c.get("envs")
            if not isinstance(envs, dict):
                c["envs"] = {}
                envs = c["envs"]
            envs[key] = val
        return values

    # 3) lower cpu limit to %80  -> multiply existing limitMilliCPU by 0.80
    m_cpu_pct = re.search(r"\bcpu\b.*\blimit\b.*\bto\b\s*%?\s*(\d+)", text, re.IGNORECASE)
    if m_cpu_pct and ("%" in text or "percent" in text.lower()):
        pct = int(m_cpu_pct.group(1))
        factor = max(0, min(100, pct)) / 100.0
        for c in containers:
            cpu = c.get("resources", {}).get("cpu", {})
            if isinstance(cpu, dict) and isinstance(cpu.get("limitMilliCPU"), (int, float)):
                cpu["limitMilliCPU"] = int(round(cpu["limitMilliCPU"] * factor))
        return values

    return None


# -----------------------------------
# Generic patch-based LLM fallback
# -----------------------------------
PATCH_FORMAT_SCHEMA = {
    "type": "object",
    "properties": {
        "ops": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["replace", "add"]},
                    "path": {"type": "string"},
                    "value": {},  # any JSON type
                },
                "required": ["op", "path", "value"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["ops"],
    "additionalProperties": False,
}


def _json_pointer_unescape(token: str) -> str:
    return token.replace("~1", "/").replace("~0", "~")


def _get_parent_and_key(doc: Any, pointer: str) -> Tuple[Any, str]:
    """
    Supports dict + list traversal.
    Returns (parent_container, last_token).
    last_token is a dict key or list index string.
    """
    if not pointer.startswith("/"):
        raise ValueError("JSON pointer must start with '/'")
    parts = pointer.split("/")[1:]
    parts = [_json_pointer_unescape(p) for p in parts]

    cur = doc
    for p in parts[:-1]:
        if isinstance(cur, dict):
            if p not in cur:
                raise KeyError(f"Path not found at '{p}'")
            cur = cur[p]
        elif isinstance(cur, list):
            if not p.isdigit():
                raise KeyError(f"Expected list index, got '{p}'")
            idx = int(p)
            if idx < 0 or idx >= len(cur):
                raise KeyError(f"List index out of range at '{p}'")
            cur = cur[idx]
        else:
            raise KeyError(f"Cannot traverse into non-container at '{p}'")

    return cur, parts[-1]


def normalize_patch_value(v: Any) -> Any:
    """
    Handles common LLM mistakes where it puts patch objects inside 'value'.
    """
    # Case 1: {"op":"replace","value":10}
    if isinstance(v, dict) and "value" in v and set(v.keys()) <= {"op", "value"}:
        return v["value"]

    # Case 2: {"op":"replace","path":"...","value":10}
    if isinstance(v, dict) and "value" in v and "path" in v and "op" in v:
        return v["value"]

    return v


def unwrap_value(value: Any) -> Any:
    """
    Some models wrap primitives as objects: {"#text":"10"}, {"text":"10"}, {"value":"10"},
    or even single-key wrappers. Unwrap them to the primitive.
    """
    if isinstance(value, dict):
        if "#text" in value and len(value) == 1:
            return value["#text"]
        if "text" in value and len(value) == 1:
            return value["text"]
        if "value" in value and len(value) == 1:
            return value["value"]
        if len(value) == 1:
            return next(iter(value.values()))
    return value


def coerce_to_existing_type(new_value: Any, old_value: Any) -> Any:
    """
    Convert strings/wrapped values into the same type as the existing field.
    This makes patching robust when schema expects number/bool but LLM returns string/object wrapper.
    """
    new_value = unwrap_value(new_value)

    # numeric
    if isinstance(old_value, (int, float)):
        if isinstance(new_value, (int, float)):
            return new_value
        if isinstance(new_value, str):
            s = new_value.strip()
            # extract first number from string: "10", "10s", "%80", "1024mb"
            m = re.search(r"-?\d+(\.\d+)?", s)
            if m:
                num = float(m.group(0))
                return int(num) if num.is_integer() else num

    # bool
    if isinstance(old_value, bool):
        if isinstance(new_value, bool):
            return new_value
        if isinstance(new_value, str):
            if new_value.lower() in ("true", "false"):
                return new_value.lower() == "true"

    # string
    if isinstance(old_value, str) and not isinstance(new_value, str):
        return str(new_value)

    return new_value


def apply_patch_ops(values: Dict[str, Any], ops: List[Dict[str, Any]]) -> Dict[str, Any]:
    """
    Apply a minimal JSON-patch-like ops list (replace/add).
    Supports dict and list parents.
    """
    updated = copy.deepcopy(values)

    for op in ops:
        operation = op.get("op", "replace")
        path = op["path"]

        value = op.get("value")
        value = normalize_patch_value(value)
        value = unwrap_value(value)

        parent, key = _get_parent_and_key(updated, path)

        # Coerce to existing type for replace when possible
        if operation == "replace":
            if isinstance(parent, dict):
                if key not in parent:
                    raise KeyError(f"Cannot replace missing key '{key}' at {path}")
                value = coerce_to_existing_type(value, parent[key])
                parent[key] = value

            elif isinstance(parent, list):
                if not key.isdigit():
                    raise KeyError(f"Expected list index for replace, got '{key}' at {path}")
                idx = int(key)
                if idx < 0 or idx >= len(parent):
                    raise KeyError(f"List index out of range for replace at {path}")
                value = coerce_to_existing_type(value, parent[idx])
                parent[idx] = value

            else:
                raise TypeError(f"Parent is not a container at {path}")

        elif operation == "add":
            if isinstance(parent, dict):
                parent[key] = value

            elif isinstance(parent, list):
                # minimal add support: numeric index inserts; index==len appends
                if key == "-":
                    parent.append(value)
                elif key.isdigit():
                    idx = int(key)
                    if idx < 0 or idx > len(parent):
                        raise KeyError(f"List index out of range for add at {path}")
                    parent.insert(idx, value)
                else:
                    raise KeyError(f"Expected list index or '-' for add, got '{key}' at {path}")

            else:
                raise TypeError(f"Parent is not a container at {path}")
        else:
            raise ValueError(f"Unsupported op: {operation}")

    return updated


def build_candidate_paths(values: Any, base: str = "") -> List[str]:
    """
    Build JSON pointer paths for existing leaf nodes.
    This keeps the LLM from inventing structure.
    """
    paths: List[str] = []

    if isinstance(values, dict):
        for k, v in values.items():
            token = str(k).replace("~", "~0").replace("/", "~1")
            p = f"{base}/{token}"
            if isinstance(v, (str, int, float, bool)) or v is None:
                paths.append(p)
            else:
                paths.extend(build_candidate_paths(v, p))

    elif isinstance(values, list):
        for i, v in enumerate(values):
            p = f"{base}/{i}"
            if isinstance(v, (str, int, float, bool)) or v is None:
                paths.append(p)
            else:
                paths.extend(build_candidate_paths(v, p))

    return paths


def select_relevant_paths(user_input: str, all_paths: List[str], limit: int = 80) -> List[str]:
    """
    Reduce prompt size: pick paths that contain keywords from input.
    Falls back to first N if nothing matches.
    """
    tokens = [t for t in re.split(r"[^a-zA-Z0-9_]+", user_input.lower()) if t]
    scored: List[Tuple[int, str]] = []

    for p in all_paths:
        pl = p.lower()
        score = 0
        for t in tokens:
            if t and t in pl:
                score += 1
        if score > 0:
            scored.append((score, p))

    scored.sort(reverse=True, key=lambda x: x[0])
    if scored:
        return [p for _, p in scored[:limit]]
    return all_paths[:limit]


def propose_patch_with_llm(user_input: str, values: Dict[str, Any], candidate_paths: List[str]) -> Dict[str, Any]:
    """
    Ask the LLM to output a small patch (ops list).
    We DO NOT ask it to rewrite the whole values JSON.
    """
    preview: Dict[str, Any] = {}
    for p in candidate_paths[:50]:
        try:
            parent, key = _get_parent_and_key(values, p)
            if isinstance(parent, dict) and key in parent:
                preview[p] = parent[key]
            elif isinstance(parent, list) and key.isdigit():
                idx = int(key)
                if 0 <= idx < len(parent):
                    preview[p] = parent[idx]
        except Exception:
            pass

    messages = [
        {
            "role": "system",
            "content": (
                "You create a minimal JSON patch plan.\n"
                "Rules:\n"
                "- Output ONLY JSON.\n"
                "- Choose paths ONLY from the provided candidate list.\n"
                "- Use op=replace for existing fields.\n"
                "- IMPORTANT: 'value' must be a JSON primitive (number/string/bool/null) when updating leaf fields.\n"
                "- NEVER wrap values like {'#text':'10'} or {'op':'replace','value':10}.\n"
            ),
        },
        {
            "role": "user",
            "content": (
                f"User request:\n{user_input}\n\n"
                f"Candidate JSON Pointer paths (choose from these):\n{json.dumps(candidate_paths)}\n\n"
                f"Current values preview (path -> value):\n{json.dumps(preview)}\n\n"
                "Return patch JSON like:\n"
                '{"ops":[{"op":"replace","path":"...","value":...}]}\n'
            ),
        },
    ]

    data = ollama_chat_jk(messages, format_schema=PATCH_FORMAT_SCHEMA)
    content = data.get("message", {}).get("content", "{}")

    try:
        return json.loads(content)
    except Exception:
        raise HTTPException(status_code=500, detail=f"LLM did not return valid patch JSON: {content}")


def validate_or_raise(schema: Dict[str, Any], candidate: Dict[str, Any]) -> None:
    try:
        validate(instance=candidate, schema=schema)
    except ValidationError as e:
        raise HTTPException(status_code=500, detail=f"Schema validation failed: {str(e)}")


def apply_change_general(user_input: str, schema: Dict[str, Any], values: Dict[str, Any]) -> Dict[str, Any]:
    """
    Patch-based generic update:
    - build candidate paths from current values
    - LLM proposes patch ops
    - apply patch (with unwrap + coercion)
    - ensure something changed
    - validate against schema
    - retry once if needed
    """
    all_paths = build_candidate_paths(values)
    candidate_paths = select_relevant_paths(user_input, all_paths, limit=120)

    before = values
    patch1 = propose_patch_with_llm(user_input, before, candidate_paths)
    ops1 = patch1.get("ops", [])
    after1 = apply_patch_ops(before, ops1)

    if after1 == before:
        # Retry once with stronger instruction if no changes happened
        messages = [
            {"role": "system", "content": "Output ONLY a JSON patch. Choose correct path from candidates."},
            {"role": "user", "content": f"Your patch made no changes.\nUser request: {user_input}\nCandidates: {json.dumps(candidate_paths)}"},
        ]
        data = ollama_chat_jk(messages, format_schema=PATCH_FORMAT_SCHEMA)
        content = data.get("message", {}).get("content", "{}")
        try:
            patch2 = json.loads(content)
            after1 = apply_patch_ops(before, patch2.get("ops", []))
        except Exception:
            raise HTTPException(status_code=500, detail=f"Retry patch invalid: {content}")

    validate_or_raise(schema, after1)
    return after1


@app.post("/message")
def message(payload: Dict[str, Any]):
    user_input = payload.get("input")
    if not isinstance(user_input, str) or not user_input.strip():
        raise HTTPException(status_code=400, detail="Missing or invalid 'input'")

    app_name = identify_app_name(user_input)

    schema = fetch_json(f"{SCHEMA_SERVICE}/{app_name}")
    values = fetch_json(f"{VALUES_SERVICE}/{app_name}")

    # 1) fast rule-based path
    updated = apply_rule_based_change(app_name, user_input, values)
    if updated is None:
        # 2) generic patch-based fallback
        updated = apply_change_general(user_input, schema, values)
    else:
        validate_or_raise(schema, updated)

    # persist updated values
    values_path = VALUES_DIR / f"{app_name}.value.json"
    atomic_write_json(values_path, updated)

    return JSONResponse(content=updated)


def parse_listen(listen: str) -> Tuple[str, int]:
    host, port_str = listen.split(":")
    return host, int(port_str)


def main():
    global SCHEMA_SERVICE, VALUES_SERVICE, OLLAMA_URL, MODEL, VALUES_DIR

    parser = argparse.ArgumentParser()
    parser.add_argument("--listen", default="0.0.0.0:5003")
    parser.add_argument("--schema-service", default="http://schema-server:5001")
    parser.add_argument("--values-service", default="http://values-server:5002")
    parser.add_argument("--ollama", default="http://ollama:11434")
    parser.add_argument("--model", default="qwen2.5:3b")
    parser.add_argument("--values-dir", default="/data/values")
    args = parser.parse_args()

    SCHEMA_SERVICE = args.schema_service.rstrip("/")
    VALUES_SERVICE = args.values_service.rstrip("/")
    OLLAMA_URL = args.ollama.rstrip("/")
    MODEL = args.model
    VALUES_DIR = Path(args.values_dir)

    host, port = parse_listen(args.listen)
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()