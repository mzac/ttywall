"""Credit and licence of a source's data (#805). A plugin states them as the facts ``credit`` (who to name, at most
about 100 characters), ``licence`` (SPDX id or short name, optional) and ``credit_required`` (true when the licence
obliges the wall to show it). There is no user option to hide a required credit. Text from a source is untrusted:
cleaned here like every other. The rule for boxes and pages: docs/INTERFACES.md 30.1."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from ttywall.core.messages import clean

CREDIT_MAX = 100
LICENCE_MAX = 40


@dataclass(frozen=True)
class Credit:
    text: str
    licence: str = ""
    required: bool = False

    @property
    def line(self) -> str:
        """``credit, licence``; the licence is not repeated when the credit already names it."""
        if not self.licence or self.licence.lower() in self.text.lower():
            return self.text
        return f"{self.text}, {self.licence}"


def credit_of(facts: Mapping[str, Any]) -> Credit | None:
    """The credit a source's facts state, or None."""
    text = facts.get("credit")
    if not isinstance(text, str):
        return None
    text = clean(text, CREDIT_MAX)
    if not text:
        return None
    licence = facts.get("licence")
    return Credit(text, clean(licence, LICENCE_MAX) if isinstance(licence, str) else "",
                  bool(facts.get("credit_required")))
