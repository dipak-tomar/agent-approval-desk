"""HTTP API: login, then stream a run as server-sent events.

Configuration (all required except GEMINI_API_KEY):
    DATABASE_URL, JWT_SECRET (32+ characters), AGENT_PASSWORD, REVIEWER_PASSWORD
"""
import hmac
import json
import os
import time
import uuid
from contextlib import asynccontextmanager

import jwt
from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from langgraph.types import Command
from pydantic import BaseModel, Field

from app import planner as planners
from app.graph import build_graph

USERS = {"agent": "agent", "reviewer": "reviewer"}  # username -> role; demo accounts only


def secret(name: str, minimum: int) -> str:
    value = os.getenv(name, "")
    if len(value) < minimum:
        raise RuntimeError(f"set {name} (at least {minimum} characters)")
    return value


class Login(BaseModel):
    username: str
    password: str


class Ticket(BaseModel):
    ticket: str = Field(min_length=3, max_length=2000)


class Decision(BaseModel):
    approve: bool
    message: str | None = Field(default=None, min_length=1, max_length=800)
    amount: float | None = Field(default=None, ge=0)


def create_app(graph=None) -> FastAPI:
    jwt_secret = secret("JWT_SECRET", 32)
    # One password per account, so knowing the agent's does not let anyone approve.
    passwords = {name: secret(f"{name.upper()}_PASSWORD", 8) for name in USERS}
    if len(set(passwords.values())) != len(passwords):
        raise RuntimeError("AGENT_PASSWORD and REVIEWER_PASSWORD must differ")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if graph is not None:
            app.state.graph = graph
            yield
            return
        from langgraph.checkpoint.postgres import PostgresSaver
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool

        from app.store import PostgresLedger

        with ConnectionPool(secret("DATABASE_URL", 10),
                            kwargs={"autocommit": True, "row_factory": dict_row}) as pool:
            checkpointer = PostgresSaver(pool)
            checkpointer.setup()
            app.state.graph = build_graph(planners.from_env(), PostgresLedger(pool), checkpointer)
            yield

    app = FastAPI(title="Approval desk", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=[os.getenv("WEB_ORIGIN", "http://localhost:3100")],
                       allow_methods=["*"], allow_headers=["*"])
    bearer = HTTPBearer()

    def user(credentials: HTTPAuthorizationCredentials = Depends(bearer)) -> dict:
        try:
            return jwt.decode(credentials.credentials, jwt_secret, algorithms=["HS256"])
        except jwt.PyJWTError as error:
            raise HTTPException(401, "invalid or expired token") from error

    def reviewer(claims: dict = Depends(user)) -> dict:
        if claims["role"] != "reviewer":
            raise HTTPException(403, "only a reviewer can decide")
        return claims

    def config(run_id: str) -> dict:
        return {"configurable": {"thread_id": run_id}}

    def describe(run_id: str) -> dict:
        snapshot = app.state.graph.get_state(config(run_id))
        if not snapshot.values:
            raise HTTPException(404, "unknown run")
        values = snapshot.values
        if values.get("outcome"):
            status = values["outcome"]
        elif snapshot.interrupts:
            status = "awaiting_approval"
        else:
            status = "failed"  # stopped mid-graph; POST /runs/{id}/resume continues it
        return {"run_id": run_id, "status": status, "next": list(snapshot.next), **values}

    def stream(run_id: str, payload) -> StreamingResponse:
        def event(name: str, data: dict) -> str:
            return f"event: {name}\ndata: {json.dumps(data)}\n\n"

        def generate():
            yield event("run", {"run_id": run_id})
            try:
                for chunk in app.state.graph.stream(payload, config(run_id), stream_mode="updates"):
                    for node, update in chunk.items():
                        if node != "__interrupt__":
                            yield event("step", {"node": node, "update": update or {}})
            except Exception as error:
                yield event("error", {"message": f"{type(error).__name__}: the run can be resumed"})
            yield event("state", describe(run_id))

        return StreamingResponse(generate(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/login")
    def login(body: Login):
        expected = passwords.get(body.username)
        if expected is None or not hmac.compare_digest(body.password.encode(), expected.encode()):
            raise HTTPException(401, "wrong username or password")
        claims = {"sub": body.username, "role": USERS[body.username], "exp": int(time.time()) + 3600}
        return {"token": jwt.encode(claims, jwt_secret, algorithm="HS256"), "role": claims["role"]}

    @app.post("/runs")
    def start(body: Ticket, _: dict = Depends(user)):
        run_id = uuid.uuid4().hex
        return stream(run_id, {"run_id": run_id, "ticket": body.ticket})

    @app.get("/runs/{run_id}")
    def read(run_id: str, _: dict = Depends(user)):
        return describe(run_id)

    @app.post("/runs/{run_id}/decision")
    def decide(run_id: str, body: Decision, claims: dict = Depends(reviewer)):
        if describe(run_id)["status"] != "awaiting_approval":
            raise HTTPException(409, "this run is not waiting for approval")
        return stream(run_id, Command(resume={**body.model_dump(), "by": claims["sub"]}))

    @app.post("/runs/{run_id}/resume")
    def resume(run_id: str, _: dict = Depends(reviewer)):
        if describe(run_id)["status"] != "failed":
            raise HTTPException(409, "only a failed run can be resumed")
        return stream(run_id, None)

    return app
