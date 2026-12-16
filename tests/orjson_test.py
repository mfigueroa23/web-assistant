"""orjson 3.13.0 has unfixed CVEs accepted in .github/vex and osv-scanner.toml because the API never calls it.

Only LangSmith tracing calls orjson at runtime, and the image disables it. Remove these tests with the VEX
statements once orjson ships a fix.
"""
from types import SimpleNamespace
from uuid import uuid4
import orjson
import pytest
import requests
from fastapi.testclient import TestClient
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage
from langchain_core.tracers.langchain import wait_for_all_tracers
from langgraph.checkpoint.memory import InMemorySaver
from langsmith import utils as langsmith_utils
from langsmith._internal import _orjson as langsmith_orjson
from main import app
from src.agents.coordinator import coordinator_builder
from src.database.session import get_session
from src.services import assistant
from src.services.agents import SubAgentConfig

TRACING_VARIABLES = ("LANGSMITH_TRACING", "LANGSMITH_TRACING_V2", "LANGCHAIN_TRACING", "LANGCHAIN_TRACING_V2")


class ToolCallingFakeModel(GenericFakeChatModel):
  def bind_tools(self, tools, **kwargs):  # pyright: ignore[reportIncompatibleMethodOverride]  (the fake replies are fixed)
    return self


@pytest.fixture
def orjson_calls(monkeypatch) -> list[str]:
  """Records every call to orjson, including langsmith's copies imported with `from orjson import ...`."""
  calls: list[str] = []

  def record(name, function):
    def wrapper(*args, **kwargs):
      calls.append(name)
      return function(*args, **kwargs)
    return wrapper

  for module in (orjson, langsmith_orjson):
    monkeypatch.setattr(module, "dumps", record("dumps", orjson.dumps))
    monkeypatch.setattr(module, "loads", record("loads", orjson.loads))
  return calls


@pytest.fixture
def chat_turn(monkeypatch):
  """Runs one /chat turn through the real coordinator and sub-agent graphs with a fake LLM."""
  llm = ToolCallingFakeModel(messages = iter([
    AIMessage("", tool_calls = [{"name": "delegar_area", "args": {"area": "Ventas", "consulta": "precio"}, "id": "1"}]),
    AIMessage("Respuesta de ventas"),
    AIMessage("Respuesta final"),
  ]))

  async def create(session):
    return SimpleNamespace(llm = llm, embeddings = None)

  async def get_prompt(session, name):
    return "prompt"

  async def list_sub_agents(session):
    return [SubAgentConfig("Agente Ventas", "prompt de ventas", "Ventas", "Planes y precios")]

  async def session():
    yield None

  monkeypatch.setattr(assistant, "LLM", SimpleNamespace(create = create))
  monkeypatch.setattr(assistant, "get_prompt", get_prompt)
  monkeypatch.setattr(assistant, "list_sub_agents", list_sub_agents)
  monkeypatch.setitem(app.dependency_overrides, get_session, session)
  monkeypatch.setattr(app.state, "graph", coordinator_builder.compile(checkpointer = InMemorySaver()), raising = False)

  def run() -> dict:
    response = TestClient(app).post("/chat", json = {"chat_id": str(uuid4()), "mensaje": "Hola"})
    wait_for_all_tracers()
    assert response.status_code == 200
    return response.json()

  return run


def set_tracing(monkeypatch, enabled: bool):
  for variable in TRACING_VARIABLES:
    monkeypatch.delenv(variable, raising = False)
  monkeypatch.setenv("LANGSMITH_TRACING", "true" if enabled else "false")
  if enabled:
    monkeypatch.setenv("LANGSMITH_API_KEY", "test")
    monkeypatch.setenv("LANGSMITH_ENDPOINT", "http://127.0.0.1:9")
    monkeypatch.setattr(requests.Session, "send", accept_without_sending)
  langsmith_utils.get_env_var.cache_clear()  # pyright: ignore[reportFunctionMemberAccess]  (lru_cache hidden by its @overload)


def accept_without_sending(session, request, **kwargs) -> requests.Response:
  """Answers LangSmith's requests with 200 so traces are dropped without network calls or retries."""
  response = requests.Response()
  response.status_code = 200
  response._content = b"{}"
  response.request = request
  response.url = request.url
  return response


def test_a_chat_turn_never_calls_orjson_with_tracing_disabled(monkeypatch, orjson_calls, chat_turn):
  set_tracing(monkeypatch, enabled = False)

  assert chat_turn() == {"respuesta": "Respuesta final"}
  assert orjson_calls == []


def test_langsmith_tracing_is_what_calls_orjson(monkeypatch, orjson_calls, chat_turn):
  # Control for the test above: the recorder does see orjson once tracing is on.
  set_tracing(monkeypatch, enabled = True)

  chat_turn()

  assert orjson_calls
