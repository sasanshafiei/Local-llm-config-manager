# INTERN.md — AI-Assisted Application Configuration Tool

## 1) Purpose and Scope

This project implements a **local, AI-assisted configuration management system**.

Instead of manually editing deeply nested JSON configuration files, a user can submit a **natural-language instruction** (for example:  
“set tournament service memory to 1024mb”), and the system returns an **updated values JSON** that:

- applies only the requested change,
- preserves all unrelated configuration fields,
- and strictly conforms to the application’s **JSON Schema**.

The entire system runs **locally** using **Docker Compose** and a **local LLM via Ollama**, as required by the assignment.

---

## 2) High-Level Architecture and Design Rationale

The system is composed of **four containers**, each with a single, well-defined responsibility:

### 1) Schema Service (port 5001)
- Serves JSON Schemas per application (`chat`, `matchmaking`, `tournament`)
- Schemas define the **allowed structure, types, and constraints**

**Why separate it?**  
Schemas represent *rules*, not data. Keeping them independent avoids coupling validation logic with mutation logic.

---

### 2) Values Service (port 5002)
- Serves the **current configuration values** per application
- These values are mutable and represent the system’s current state

**Why separate it?**  
This mirrors real-world configuration systems where values and validation rules evolve independently.

---

### 3) Bot Service (port 5003)
- Accepts natural-language user input
- Interprets intent using an LLM
- Fetches schema and current values
- Applies a safe, minimal update
- Validates and persists the result

**Why separate it?**  
The bot acts as an orchestrator. Isolating it keeps business logic, AI interaction, and validation flows clear and testable.

---

### 4) Ollama (port 11434)
- Runs the local LLM model
- Exposes an HTTP API used by the bot

**Why Ollama?**  
The assignment explicitly requires a **local LLM runtime**. Ollama provides:
- local model hosting,
- predictable performance,
- a simple REST API,
- and easy Docker integration.

---

## 3) Data Model: Schema vs Values

For each application, two JSON artifacts exist:

### Schemas (`data/schemas/<app>.schema.json`)
Schemas define:
- allowed keys and nesting
- required vs optional fields
- data types (number, string, boolean, object)
- constraints (`enum`, `minimum`, `additionalProperties=false`)

**Schemas answer:**  
> “What configuration is valid?”

---

### Values (`data/values/<app>.value.json`)
Values represent:
- current CPU / memory limits
- probes (readiness, liveness, startup)
- environment variables
- replicas, ports, and service definitions

**Values answer:**  
> “What is currently configured?”

The bot must ensure that **every update keeps values valid under the schema**.

---

## 4) Why Ollama and Model Choice

### Why Ollama
- Required by the assignment
- Fully local (no cloud dependencies)
- Simple HTTP API
- Docker-friendly

### Why a small model (e.g. `qwen2.5:3b`)
Trade-off chosen deliberately:
- runs on typical laptops
- faster response times
- sufficient for **classification + structured reasoning**
- avoids excessive CPU usage

### Determinism
- `temperature = 0` is used to reduce randomness
- improves predictability for config changes

---

## 5) How Services Communicate

All services communicate via **HTTP** inside the Docker Compose network:

- Bot → Schema Service  
  `http://schema-server:5001/<app>`

- Bot → Values Service  
  `http://values-server:5002/<app>`

- Bot → Ollama  
  `http://ollama:11434/api/chat`

Docker Compose provides **internal DNS**, so services reference each other by container name.

A shared volume mounts `/data` so:
- schema-service reads schemas
- values-service reads values
- bot-service persists updated values atomically

---

## 6) End-to-End Request Flow

Example input:
  ```json
   { "input": "set tournament service memory to 1024mb" }
   ```

1) User sends a POST request to `/message` on the Bot Service  
2) Bot uses the LLM to **classify which application** is referenced  
3) Bot fetches:
   - schema from Schema Service
   - current values from Values Service  
4) Bot applies the requested change
5) Bot validates the updated JSON against the schema
6) Bot writes the updated values atomically to disk
7) Bot returns the updated configuration to the user

---

## 7) Update Strategy and Trade-offs

### Initial Idea: LLM Rewrites Entire JSON
**Pros**
- very flexible
- minimal custom code

**Cons**
- large prompts (schema + values)
- high CPU usage
- unreliable nested edits
- frequent schema violations

This approach proved **slow and unstable** on local hardware.

---

###  Approach: Hybrid + Patch-Based LLM Fallback

The design combines **three layers**, each used where it is strongest:

#### 1) LLM Classification
- Used only to determine the target application
- Small output, deterministic, fast

#### 2) Rule-Based Fast Paths (for known patterns)
Deterministic logic is used for:
- memory updates
- CPU percentage limits
- environment variable changes

**Why?**
- zero ambiguity
- fast execution
- guaranteed correct field mapping

#### 3) Generic Patch-Based LLM Fallback
For all other requests:
- the bot builds valid JSON Pointer paths
- the LLM returns a **minimal patch**
- the bot unwraps and coerces values to correct types
- schema validation enforces safety

**Why this matters**
- avoids full JSON regeneration
- limits LLM authority to small, controlled edits
- fixes real issues encountered during testing:
  - wrapped values (`{"#text":"10"}`)
  - wrong types
  - CPU spikes from large prompts

This approach balances **flexibility, safety, and performance**.

---

## 8) Validation Strategy

Every update is validated using JSON Schema:

- prevents invalid structures
- enforces correct types
- blocks forbidden keys
- ensures system safety

Invalid updates are rejected instead of being persisted.

---

## 9) Operational Notes

- Start the system with:
docker compose up --build
- Each service exposes `/docs` via FastAPI
- Testing can be done via curl, PowerShell, or Swagger UI

---

## 10) Limitations and Future Improvements

- Improve natural-language understanding beyond known patterns (more robust parsing, synonyms, unit conversion)
- Add audit logging (“who changed what”)
- Add automated tests (pytest) for all sample requests and schema failure cases
- Add optional UI/CLI for user convenience (not required by this assignment)
- Improve fallback strategy for complex edits (LLM full-edit mode with better guardrails)


---

## Summary

- The system is composed of four containers with clear responsibilities
- Ollama is used to meet the local-LLM requirement
- Schema validation guarantees safety
- A hybrid + patch-based design provides reliability without sacrificing flexibility
- Design choices emphasize **reasoning, trade-offs, and real-world constraints**
