"""What is wrong with an uploaded API description, in a form that can be shown and tested."""

from __future__ import annotations

from typing import List

from pydantic import BaseModel

MAX_PROBLEMS = 50


class SpecProblem(BaseModel):
    code: str
    #: JSON Pointer to the place in the document.
    path: str
    message: str


class SpecInvalidError(Exception):
    def __init__(self, problems: List[SpecProblem]) -> None:
        super().__init__("; ".join(f"{p.path}: {p.message}" for p in problems[:3]))
        self.problems = problems


def refuse(code: str, message: str, path: str = "") -> SpecInvalidError:
    return SpecInvalidError([SpecProblem(code=code, path=path or "/", message=message)])
