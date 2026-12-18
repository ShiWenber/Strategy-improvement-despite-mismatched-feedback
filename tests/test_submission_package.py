"""Check the ScholarOne submission package contract.

The upload form asks every file to carry a designation, and it does not
verify the LaTeX compilation.  These tests guard the two properties that
would otherwise break a submission: the package must contain every file the
manuscript actually reads, and the source archive must compile on its own.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from tools import package_submission

PAPER = package_submission.PAPER
HAS_LATEX = shutil.which("latexmk") is not None and shutil.which("xelatex") is not None


def test_dependency_closure_covers_every_input_and_figure():
    sources, graphics = package_submission.collect_sources(PAPER / "main.tex")
    names = {path.name for path in sources}
    # The class and the bibliography style are needed to compile, and a
    # missing one is the failure the upload form would not catch.
    assert "IEEEtran.cls" in names
    assert "IEEEtran.bst" in names
    assert "references.bib" in names
    assert "main.tex" in names
    # Every figure the manuscript draws must be resolved to a real file.
    assert graphics
    for path in graphics:
        assert path.is_file()


def test_build_artifacts_are_never_packaged():
    for name in ("main.aux", "main.log", "main.bbl", "main.fls", "main.synctex.gz"):
        assert package_submission.is_excluded(PAPER / name)


def test_manifest_declares_every_upload_designation(tmp_path):
    output = _build(tmp_path)
    manifest = json.loads((output / "submission_manifest.json").read_text(encoding="utf-8"))
    designations = manifest["designations"]
    assert set(designations) == {
        package_submission.MAIN_DOCUMENT,
        package_submission.FIGURE,
        package_submission.TABLE,
        package_submission.SUPPLEMENTARY,
        package_submission.TEX_SUPPLEMENT,
    }
    assert designations[package_submission.MAIN_DOCUMENT] == ["main.pdf"]
    assert designations[package_submission.TEX_SUPPLEMENT] == ["manuscript_tex_source.zip"]
    # The appendix lives inside the main document, so nothing is separate.
    assert designations[package_submission.SUPPLEMENTARY] == []


def test_source_archive_contains_the_class_and_bibliography(tmp_path):
    output = _build(tmp_path)
    with zipfile.ZipFile(output / "manuscript_tex_source.zip") as handle:
        members = set(handle.namelist())
    assert "IEEEtran.cls" in members
    assert "IEEEtran.bst" in members
    assert "references.bib" in members
    assert "main.tex" in members
    # Intermediate files must not travel with the sources.
    assert not any(name.endswith((".aux", ".log", ".bbl", ".fls")) for name in members)


def test_figure_archive_matches_the_graphics_the_manuscript_uses(tmp_path):
    output = _build(tmp_path)
    sources, graphics = package_submission.collect_sources(PAPER / "main.tex")
    with zipfile.ZipFile(output / "manuscript_figures.zip") as handle:
        members = set(handle.namelist())
    expected = {path.relative_to(PAPER).as_posix() for path in graphics}
    assert members == expected


@pytest.mark.skipif(not HAS_LATEX, reason="latexmk and xelatex are required")
def test_extracted_package_compiles_standalone(tmp_path):
    """The archive must build on its own; ScholarOne never checks this."""
    output = _build(tmp_path)
    work = tmp_path / "unpacked"
    work.mkdir()
    with zipfile.ZipFile(output / "manuscript_tex_source.zip") as handle:
        handle.extractall(work)
    with zipfile.ZipFile(output / "manuscript_figures.zip") as handle:
        handle.extractall(work)
    completed = subprocess.run(
        ["latexmk", "-xelatex", "-interaction=nonstopmode", "main.tex"],
        cwd=work, capture_output=True, text=True, timeout=900,
    )
    assert completed.returncode == 0, completed.stdout[-3000:]
    assert (work / "main.pdf").is_file()
    assert (work / "main.pdf").stat().st_size > 0


def _build(tmp_path: Path) -> Path:
    """Run the packager against the real manuscript and return the output dir."""
    output = tmp_path / "submission"
    completed = subprocess.run(
        [sys.executable, "-m", "tools.package_submission", "--output", str(output)],
        cwd=Path(__file__).resolve().parents[1], capture_output=True, text=True, timeout=300,
    )
    assert completed.returncode == 0, completed.stderr[-3000:]
    manifest = json.loads((output / "submission_manifest.json").read_text(encoding="utf-8"))
    assert manifest["designations"]
    return output
