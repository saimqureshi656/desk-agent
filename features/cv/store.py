"""Load and save the CV, keeping a snapshot of every earlier version."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from pydantic import ValidationError

from .operations import CVError, explain_validation
from .render import RenderResult, render_all
from .schema import CV

ROOT = Path(__file__).resolve().parent.parent.parent


@dataclass
class CVStore:
    path: Path = field(default_factory=lambda: ROOT / "data" / "cv.json")
    history_dir: Path = field(default_factory=lambda: ROOT / "data" / "cv_history")
    output_dir: Path = field(default_factory=lambda: ROOT / "output")
    sample_path: Path = field(default_factory=lambda: ROOT / "data" / "sample_cv.json")

    def load(self) -> CV:
        """The user's CV, or the sample one until they save their own."""
        path = self.path if self.path.exists() else self.sample_path
        if not path.exists():
            return CV()
        try:
            return CV.model_validate_json(path.read_text(encoding="utf-8"))
        except ValidationError as error:
            raise CVError(f"{path.name} is damaged: {explain_validation(error)}") from error

    def save(self, cv: CV) -> RenderResult:
        """Snapshot the old version, save the new one, then regenerate the DOCX and PDF."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            self.history_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            shutil.copy2(self.path, self.history_dir / f"cv-{stamp}.json")
        temp = self.path.with_suffix(".tmp")  # a crash mid-write must not damage the CV
        temp.write_text(cv.model_dump_json(indent=2), encoding="utf-8")
        os.replace(temp, self.path)
        return render_all(cv, self.output_dir)
