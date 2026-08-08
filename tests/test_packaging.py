"""Static checks on the files HACS and hassfest validate."""

from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys

REPO = Path(__file__).parent.parent
INTEGRATION = REPO / "custom_components" / "neighborhue"

# .venv has no direct PyYAML dependency -- it is only ever pulled in
# transitively (by homeassistant/annotatedyaml), so it is not something this
# suite can rely on being there. A regex over the two `--deselect` lines is
# all this needs and adds nothing to requirements_test.txt.
DESELECT_RE = re.compile(r"--deselect\s+(\S+)")


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_manifest_keys_are_sorted() -> None:
    """hassfest requires domain, name, then strict alphabetical order."""
    keys = list(_load(INTEGRATION / "manifest.json"))
    assert keys[:2] == ["domain", "name"]
    assert keys[2:] == sorted(keys[2:])


def test_manifest_required_keys() -> None:
    manifest = _load(INTEGRATION / "manifest.json")
    assert manifest["domain"] == "neighborhue"
    # Shape, not value — Task 11's release automation bumps this.
    assert re.fullmatch(r"\d+\.\d+\.\d+", manifest["version"])
    assert manifest["integration_type"] == "service"
    assert manifest["iot_class"] == "cloud_polling"
    # No third-party runtime dependencies, ever.
    assert manifest["requirements"] == []
    for key in ("documentation", "issue_tracker", "codeowners"):
        assert manifest[key]


def test_hacs_json() -> None:
    hacs = _load(REPO / "hacs.json")
    assert hacs["name"] == "Neighborhue"
    assert hacs["content_in_root"] is False
    # Raised from 2025.12.0 after the floor was actually executed for the
    # first time: 2025.12.0's dependency set resolves aiodns 3.5.0 against
    # pycares 5.0.1, which cannot even be imported
    # (`module 'pycares' has no attribute 'ares_query_a_result'`). 2025.12.4
    # pins aiodns 3.6.1 and installs clean. Kept in lockstep with the CI job
    # that proves it, so the declared floor can never again be one nobody has
    # run.
    assert hacs["homeassistant"] == "2025.12.4"
    # Undocumented no-op; must not be reintroduced.
    assert "render_readme" not in hacs


def test_license_exists() -> None:
    """HACS validation fails without an OSI-approved license."""
    assert (REPO / "LICENSE").is_file()


def test_no_strings_json() -> None:
    """Custom integrations must ship translations/en.json only."""
    assert not (INTEGRATION / "strings.json").exists()


def test_custom_components_is_a_package() -> None:
    """Without this file the integration cannot be imported in tests."""
    assert (REPO / "custom_components" / "__init__.py").is_file()


def test_requires_python_matches_the_ci_python() -> None:
    """The dev floor must be declared, and must match what CI actually runs.

    phcc requires >= 3.14; below it the dev install fails with an opaque pip
    resolver error rather than a clear message, which is a bad first
    experience for a drive-by contributor. Cross-checked against the workflow
    so the declaration and the version CI proves cannot drift apart.
    """
    pyproject = (REPO / "pyproject.toml").read_text(encoding="utf-8")
    assert 'requires-python = ">=3.14"' in pyproject

    workflow = (REPO / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    assert 'python-version: "3.14"' in workflow


def test_ruff_actually_runs_in_ci() -> None:
    """`[tool.ruff]` was configured from the first commit and never executed.

    A linter that is configured but never run is worse than no linter: it
    reads as enforced in review and enforces nothing. Pinned rather than
    floating, so a new ruff release's default-rule changes cannot redden an
    unrelated PR.
    """
    workflow = (REPO / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    assert "ruff check ." in workflow
    assert re.search(r"pip install ruff==\d+\.\d+\.\d+", workflow)


def test_ha_floor_deselects_are_pinned_and_swallow_nothing_else() -> None:
    """`--deselect` is a PREFIX match, not an exact one.

    `_pytest/main.py` implements deselection as
    `nodeid.startswith(deselected_id)`, so a future test whose node id
    EXTENDS one of the two ids the ha-floor job deselects is silently
    dropped from that job too -- no warning, no red build. For example,
    adding `test_diagnostics_redacts_identifying_fields_and_also_the_etag`
    next to the already-deselected
    `test_diagnostics.py::test_diagnostics_redacts_identifying_fields`
    would remove it from the floor job's coverage without anyone noticing.

    This pins the deselect list to exactly the two ids the review vetted
    (so a third deselect added later must come back here too) and proves,
    against the real, currently-collected suite, that neither id is a
    string-prefix of any OTHER node id -- i.e. that nothing is being
    silently swallowed alongside the two intended exclusions.
    """
    workflow = (REPO / ".github" / "workflows" / "test.yml").read_text(encoding="utf-8")
    deselected = DESELECT_RE.findall(workflow)

    assert len(deselected) == 2, (
        f"expected exactly 2 --deselect flags on the ha-floor job, found "
        f"{len(deselected)}: {deselected!r}. Update this test (and re-check "
        "for prefix collisions) if a deselect was deliberately added or "
        "removed."
    )

    collected = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/", "--collect-only", "-q"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    )
    node_ids = [line for line in collected.stdout.splitlines() if "::" in line]
    assert node_ids, "collect-only produced no node ids; parsing broke"

    for deselect_id in deselected:
        # The deselected test itself is expected to match its own id; only
        # OTHER node ids sharing the prefix indicate silent swallowing.
        swallowed = [
            node_id
            for node_id in node_ids
            if node_id != deselect_id and node_id.startswith(deselect_id)
        ]
        assert not swallowed, (
            f"{deselect_id!r} is a string-prefix of {swallowed!r} too -- "
            "pytest --deselect would silently drop them from the ha-floor "
            "job as well"
        )
        assert deselect_id in node_ids, (
            f"{deselect_id!r} does not match any collected test; the "
            "deselect in test.yml is stale and should be removed or fixed"
        )


def test_release_workflow_requests_no_write_access() -> None:
    """release.yml only reads the manifest, so it must not hold `contents: write`.

    It verifies the tag against manifest.json rather than rewriting it: a
    rewrite would run after `release: published` and land on the branch, not
    in the tag HACS installs from, leaving the shipped artifact just as wrong.
    """
    workflow = (REPO / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    assert "contents: write" not in workflow
    assert "contents: read" in workflow
