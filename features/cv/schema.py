"""The CV data model. Everything that reads or writes a CV goes through these classes."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Text = Annotated[str, StringConstraints(strip_whitespace=True)]
Required = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class _Strict(BaseModel):
    # An unknown field is an error, so a model's typo is reported instead of silently dropped.
    model_config = ConfigDict(extra="forbid")


class Personal(_Strict):
    name: Text = ""
    email: Text = ""
    phone: Text = ""
    location: Text = ""
    linkedin: Text = ""
    github: Text = ""
    summary: Text = ""


class Education(_Strict):
    degree: Required
    institute: Required
    start: Text = ""
    end: Text = ""
    grade: Text = ""


class Experience(_Strict):
    role: Required
    company: Required
    start: Text = ""
    end: Text = ""
    bullets: list[Required] = Field(default_factory=list)


class Project(_Strict):
    name: Required
    tech: list[Required] = Field(default_factory=list)
    description: Text = ""
    link: Text = ""


class CV(_Strict):
    personal: Personal = Field(default_factory=Personal)
    education: list[Education] = Field(default_factory=list)
    experience: list[Experience] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    skills: dict[Required, list[Required]] = Field(default_factory=dict)
    certifications: list[Required] = Field(default_factory=list)
    achievements: list[Required] = Field(default_factory=list)
