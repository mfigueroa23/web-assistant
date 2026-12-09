import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
RELEASE = (WORKFLOWS / "release.yaml").read_text()
SECURITY = (WORKFLOWS / "security.yaml").read_text()
TESTING = (WORKFLOWS / "testing.yaml").read_text()


def job(workflow: str, name: str) -> str:
    match = re.search(rf"^  {name}:\n(.*?)(?=^  [a-z-]+:\n|\Z)", workflow, flags = re.MULTILINE | re.DOTALL)
    assert match, f"missing job {name}"
    return match.group(1)


def test_testing_runs_pyright_and_pytest_on_prs_to_main():
    assert re.search(r"pull_request:\n\s+branches:\n\s+- main", TESTING)
    assert "uv run pyright" in TESTING and "uv run pytest" in TESTING


def test_security_runs_every_scanner():
    for name in ("codeql", "sonar", "osv", "dependency-review", "image"):
        job(SECURITY, name)
    assert "workflow_call:" in SECURITY


def test_release_builds_each_platform_on_its_native_runner_without_qemu():
    package = job(RELEASE, "package")
    assert "setup-qemu-action" not in RELEASE
    assert re.search(r"- arch: amd64\n\s+runner: ubuntu-24\.04\n", package)
    assert re.search(r"- arch: arm64\n\s+runner: ubuntu-24\.04-arm\n", package)
    assert "runs-on: ${{ matrix.runner }}" in package
    assert "platforms: linux/${{ matrix.arch }}" in package


def test_release_rebuilds_the_final_stage_so_apk_upgrade_installs_the_latest_alpine_fixes():
    # A cached `apk upgrade` layer keeps the packages of the first build: only the build stage may come from the cache.
    package = job(RELEASE, "package")
    assert "no-cache-filters: runtime" in package
    assert "cache-from: type=gha,scope=release-${{ matrix.arch }}" in package
    final = re.findall(r"^FROM (.+)$", (ROOT / "Dockerfile").read_text(), flags = re.MULTILINE)[-1]
    assert final.endswith(" AS runtime")

def test_release_publishes_only_the_commit_tag_before_the_scan():
    package, merge = job(RELEASE, "package"), job(RELEASE, "merge")
    assert "push-by-digest=true" in package and "tags:" not in package
    assert "needs: package" in merge
    assert '--tag "$REPOSITORY:sha-$GITHUB_SHA"' in merge


def test_release_tags_version_and_latest_only_after_the_scan():
    promote = job(RELEASE, "promote")
    assert "- scan" in promote
    assert '"$published" != "$DIGEST"' in promote
    assert '--tag "$REPOSITORY:$VERSION"' in promote and '--tag "$REPOSITORY:latest"' in promote


def test_release_migrates_before_deploying_the_scanned_digest():
    migrate, deploy = job(RELEASE, "migrate"), job(RELEASE, "deploy")
    assert "needs: promote" in migrate and "uv run --no-sync alembic upgrade head" in migrate
    assert "- migrate" in deploy
    assert "${{ needs.merge.outputs.digest }}" in deploy
    assert 'set image deployment/web web="$IMAGE" -n virtual-assistant' in deploy
    assert "rollout status deployment/web -n virtual-assistant" in deploy


def test_docker_scout_applies_the_vex_statements():
    image = job(SECURITY, "image")
    assert image.count("vex-location: .github/vex") == 2
    assert image.count("vex-author: mfigueroa23") == 2


def test_every_vex_statement_justifies_why_the_image_is_not_affected():
    statements = [json.loads(path.read_text()) for path in (ROOT / ".github" / "vex").glob("*.json")]
    assert statements
    for document in statements:
        assert document["@context"] == "https://openvex.dev/ns/v0.2.0"
        for statement in document["statements"]:
            assert statement["status"] == "not_affected"
            assert statement["justification"] and statement["impact_statement"]


def test_no_vex_statement_covers_openssl_since_alpine_ships_the_fixes():
    # apk upgrade installs openssl 3.5.10-r0, which fixes every OpenSSL CVE accepted before.
    for path in (ROOT / ".github" / "vex").glob("*.json"):
        for statement in json.loads(path.read_text())["statements"]:
            for product in statement["products"]:
                assert not product["@id"].startswith("pkg:apk/alpine/openssl@"), path.name


def test_vex_statement_accepts_the_busybox_cve_fixed_by_alpine():
    # Remove this test with the statement once Docker Scout knows the fix in busybox 1.37.0-r32.
    cve = "CVE-2026-140044"
    document = json.loads((ROOT / ".github" / "vex" / f"{cve}.json").read_text())
    assert document["@id"].endswith(f"/.github/vex/{cve}.json")
    [statement] = document["statements"]
    assert statement["vulnerability"]["name"] == cve
    assert statement["products"] == [{"@id": "pkg:apk/alpine/busybox@1.37.0-r32?os_name=alpine&os_version=3.24"}]
    assert statement["justification"] == "vulnerable_code_not_present"


def test_vex_statement_accepts_the_unfixed_sqlite_cve_installed_by_alpine():
    # Remove this test with the statement once Alpine 3.24 ships a fixed sqlite, which apk upgrade then installs.
    cve = "CVE-2026-119586"
    document = json.loads((ROOT / ".github" / "vex" / f"{cve}.json").read_text())
    assert document["@id"].endswith(f"/.github/vex/{cve}.json")
    [statement] = document["statements"]
    assert statement["vulnerability"]["name"] == cve
    assert statement["products"] == [{"@id": "pkg:apk/alpine/sqlite@3.54.1-r0?os_name=alpine&os_version=3.24"}]
    assert statement["justification"] == "vulnerable_code_not_in_execute_path"
