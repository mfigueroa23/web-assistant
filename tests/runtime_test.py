import ast
import re
import sys
import tomllib
from pathlib import Path

# Spec 014, RF-05: desarrollo, CI e imagen corren con Python 3.15, la versión que trae la corrección de las CVEs del
# intérprete (D3 del plan).
ROOT = Path(__file__).parent.parent


def test_rf05_el_interprete_es_python_3_15():
    assert sys.version_info[:2] == (3, 15)


def test_rf05_python_version_y_requires_python_fijan_3_15():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert (ROOT / ".python-version").read_text().strip() == "3.15"
    assert project["requires-python"] == ">=3.15"


def test_d7_el_uv_del_ci_es_el_de_la_imagen():
    # uv 0.12.23 solo conoce 3.15.0rc3: el CI usa el mismo uv que la etapa `uv` del Dockerfile (D7 del plan 014).
    image_uv = re.search(r"astral-sh/uv:(\S+?)@", (ROOT / "Dockerfile").read_text())
    assert image_uv
    for workflow in ("testing.yaml", "security.yaml", "release.yaml"):
        text = (ROOT / ".github" / "workflows" / workflow).read_text()
        versions = re.findall(r"setup-uv@\S+.*\n\s+with:\n\s+version: (\S+)", text)
        assert versions and set(versions) == {image_uv.group(1)}


def test_rf06_rf08_la_imagen_es_python_3_15_alpine_sin_compilador_en_la_etapa_final():
    # La etapa build compila pyyaml, zstandard y websockets; el compilador no llega a la final (D5 y D6 del plan 014).
    stages = re.split(r"^FROM ", (ROOT / "Dockerfile").read_text(), flags = re.MULTILINE)[1:]
    python_stages = [stage for stage in stages if stage.startswith("python:")]
    assert len(python_stages) == 2
    assert all(re.match(r"python:3\.15-alpine3\.25@sha256:[0-9a-f]{64}", stage) for stage in python_stages)
    build, final = python_stages
    assert "build-base" in build and "build-base" not in final


def test_both_python_stages_use_the_same_alpine_3_25_image():
    # Alpine 3.25 ships the busybox, musl and sqlite fixes that Docker Scout knows, so they need no VEX statement. The
    # final stage must be the build stage's image, or the virtual environment's interpreter links break.
    images = re.findall(r"^FROM (python:\S+) AS", (ROOT / "Dockerfile").read_text(), flags = re.MULTILINE)
    assert len(images) == 2 and images[0] == images[1]
    assert images[0].startswith("python:3.15-alpine3.25@sha256:")


def test_the_final_image_has_no_pip_nor_sqlite_module():
    # pip and its ensurepip wheel vendor msgpack, urllib3 and setuptools, which the API never uses; without the _sqlite3
    # module the sqlite library cannot be loaded (the API uses PostgreSQL).
    final = re.split(r"^FROM ", (ROOT / "Dockerfile").read_text(), flags = re.MULTILINE)[-1]
    for path in (
        "/usr/local/lib/python3.15/site-packages/pip", "/usr/local/lib/python3.15/ensurepip", "/usr/local/bin/pip",
        "/usr/local/lib/python3.15/lib-dynload/_sqlite3",
    ):
        assert path in final, f"the final stage does not remove {path}"


def test_the_final_image_disables_langsmith_tracing():
    # Only LangSmith tracing calls orjson, whose unfixed CVEs are accepted in .github/vex (see tests/orjson_test.py).
    final = re.split(r"^FROM ", (ROOT / "Dockerfile").read_text(), flags = re.MULTILINE)[-1]
    assert re.search(r"^\s*LANGSMITH_TRACING=false\b", final, flags = re.MULTILINE)


def test_the_final_image_starts_the_api_without_a_shell():
    # No shell is involved: the exec form runs fastapi directly, so shell CVEs in busybox cannot be reached.
    final = re.split(r"^FROM ", (ROOT / "Dockerfile").read_text(), flags = re.MULTILINE)[-1]
    commands = re.findall(r"^(CMD|ENTRYPOINT)\s+(.*)$", final, flags = re.MULTILINE)
    assert commands == [("CMD", '["fastapi", "run", "main.py", "--host", "0.0.0.0", "--port", "8000"]')]


SPAWNING_MODULES = {"subprocess", "pty", "multiprocessing"}
SPAWNING_CALLS = re.compile(r"^(os\.(system|popen|exec\w*|spawn\w*|posix_spawn\w*|fork\w*)|asyncio\.create_subprocess_\w+)$")


def test_the_api_code_never_spawns_processes():
    # busybox CVEs in awk, ash or wget can only be reached if the API runs a process.
    for path in [ROOT / "main.py", *sorted((ROOT / "src").rglob("*.py"))]:
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                modules = {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                modules = {(node.module or "").split(".")[0]}
                assert not (node.module in ("os", "asyncio") and any(
                    SPAWNING_CALLS.match(f"{node.module}.{alias.name}") for alias in node.names
                )), f"{path.name} imports a process-spawning function"
            else:
                modules = set()
                if isinstance(node, ast.Call):
                    assert not SPAWNING_CALLS.match(ast.unparse(node.func)), f"{path.name} spawns a process"
            assert not modules & SPAWNING_MODULES, f"{path.name} imports {modules & SPAWNING_MODULES}"
