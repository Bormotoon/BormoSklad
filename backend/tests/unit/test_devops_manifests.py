"""Unit tests validating Helm chart, Dockerfile, and Docker Compose manifests."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
HELM_DIR = REPO_ROOT / "deploy" / "helm" / "bormosklad"

_BLOCK_OPEN_RE = re.compile(r"\{\{-?\s*(?:if|range|define|with)\b")
_BLOCK_END_RE = re.compile(r"\{\{-?\s*end\s*-?\}\}")


def test_helm_chart_structure_and_template_balance() -> None:
    required_files = (
        HELM_DIR / "Chart.yaml",
        HELM_DIR / "values.yaml",
        HELM_DIR / "templates" / "_helpers.tpl",
        HELM_DIR / "templates" / "workloads.yaml",
        HELM_DIR / "templates" / "migration-job.yaml",
        HELM_DIR / "templates" / "extras.yaml",
    )
    for path in required_files:
        assert path.is_file(), f"Missing Helm file: {path}"

    chart_text = (HELM_DIR / "Chart.yaml").read_text(encoding="utf-8")
    assert "apiVersion: v2" in chart_text
    assert "name: bormosklad" in chart_text
    assert "type: application" in chart_text

    values_text = (HELM_DIR / "values.yaml").read_text(encoding="utf-8")
    for secret_key in (
        "postgresPassword",
        "appDbPassword",
        "databaseUrl",
        "databaseAdminUrl",
        "appSecretKey",
        "adminApiKey",
        "vendorJwtSecret",
    ):
        assert f'{secret_key}: ""' in values_text, (
            f"values.yaml must not contain a hardcoded {secret_key}"
        )

    for tpl in (
        HELM_DIR / "templates" / "_helpers.tpl",
        HELM_DIR / "templates" / "workloads.yaml",
        HELM_DIR / "templates" / "migration-job.yaml",
        HELM_DIR / "templates" / "extras.yaml",
    ):
        txt = tpl.read_text(encoding="utf-8")
        opens = len(_BLOCK_OPEN_RE.findall(txt))
        ends = len(_BLOCK_END_RE.findall(txt))
        assert opens == ends, (
            f"Unbalanced Go template blocks in {tpl.name}: {opens} opens vs {ends} ends"
        )


def test_helm_security_and_postgres_invariants() -> None:
    workloads_text = (HELM_DIR / "templates" / "workloads.yaml").read_text(encoding="utf-8")
    migration_text = (HELM_DIR / "templates" / "migration-job.yaml").read_text(encoding="utf-8")

    for text, label in ((workloads_text, "workloads.yaml"), (migration_text, "migration-job.yaml")):
        assert "runAsNonRoot: true" in text, f"{label} missing runAsNonRoot: true"
        assert "readOnlyRootFilesystem: true" in text, (
            f"{label} missing readOnlyRootFilesystem: true"
        )
        assert "allowPrivilegeEscalation: false" in text, (
            f"{label} missing allowPrivilegeEscalation: false"
        )

    assert "-c" in workloads_text
    assert "jit=off" in workloads_text
    assert '"helm.sh/hook": pre-install,pre-upgrade' in migration_text


def test_dockerfile_and_dockerignore_invariants() -> None:
    dockerfile = REPO_ROOT / "Dockerfile"
    dockerignore = REPO_ROOT / ".dockerignore"
    assert dockerfile.is_file()
    assert dockerignore.is_file()

    df_text = dockerfile.read_text(encoding="utf-8")
    assert "AS rust-builder" in df_text
    assert "AS py-builder" in df_text
    assert "AS runtime" in df_text
    assert "uv sync --frozen --no-dev --no-editable" in df_text
    assert "USER bormosklad" in df_text
    assert "HEALTHCHECK" in df_text

    di_text = dockerignore.read_text(encoding="utf-8")
    for pattern in (".git", ".venv", "target", "*.tsbuildinfo"):
        assert pattern in di_text, f".dockerignore missing {pattern}"


def test_docker_compose_invariants() -> None:
    compose_prod = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    compose_dev = (REPO_ROOT / "docker-compose.dev.yml").read_text(encoding="utf-8")

    for text, label in (
        (compose_prod, "docker-compose.yml"),
        (compose_dev, "docker-compose.dev.yml"),
    ):
        assert "127.0.0.1:" in text, f"{label} must bind ports to 127.0.0.1"
        assert "jit=off" in text, f"{label} must disable PostgreSQL JIT"

    assert "migrate:" in compose_prod
    assert "apply_all.py" in compose_prod
    for required_var in (
        "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD must be set}",
        "${BORMOSKLAD_SECRET_KEY:?BORMOSKLAD_SECRET_KEY must be set}",
        "${BORMOSKLAD_ADMIN_API_KEY:?BORMOSKLAD_ADMIN_API_KEY must be set}",
        "${VENDOR_JWT_SECRET:?VENDOR_JWT_SECRET must be set}",
    ):
        assert required_var in compose_prod, (
            f"docker-compose.yml missing required secret {required_var}"
        )


def test_helm_lint_if_installed() -> None:
    helm_bin = shutil.which("helm")
    if helm_bin is None:
        return
    proc = subprocess.run(  # noqa: S603
        [helm_bin, "lint", str(HELM_DIR)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"helm lint failed:\n{proc.stdout}\n{proc.stderr}"
