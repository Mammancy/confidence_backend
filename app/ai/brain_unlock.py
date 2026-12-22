from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class BrainUnlockDecision:
    """A small, conversation-scoped assistance state; it is not a proficiency score."""

    level: int = 0
    active: bool = False
    transition: str = "none"

    def metadata(self) -> dict[str, Any]:
        return {"level": self.level, "active": self.active, "transition": self.transition}

    def prompt_context(self) -> dict[str, Any]:
        # Keep the provider context compact; level-specific guidance lives in the system prompt.
        return self.metadata()


class BrainUnlockEngine:
    """Detect explicit expression difficulty and progress through four help levels."""

    MAX_LEVEL = 3

    _DIFFICULTY_PATTERNS = tuple(
        re.compile(pattern)
        for pattern in (
            r"\bi\s+(?:do not|don't|dont|cannot|can't|cant)\s+know\s+how\s+to\s+(?:say|explain|express|phrase)\b",
            r"\bi\s+(?:still\s+)?(?:do not|don't|dont|cannot|can't|cant|could not|couldn't|couldnt)\s+(?:quite\s+)?(?:say|explain|express|phrase)\b",
            r"\bi\s+(?:do not|don't|dont|cannot|can't|cant)\s+(?:put\s+(?:it|this|that)\s+into\s+words|find\s+(?:the\s+)?(?:right\s+)?(?:english\s+)?word)\b",
            r"\bwhat\s+(?:is|'s)\s+(?:the\s+)?(?:english\s+)?word\s+for\b",
            r"\bi\s+know\s+(?:what\s+)?i\s+want\s+to\s+say.{0,60}\bbut\b.{0,60}\b(?:can't|cannot|don't know how|am struggling)\b",
            r"\bi\s+(?:am|'m)\s+struggling\s+to\s+(?:say|explain|express|find\s+the\s+words?)\b",
            r"\bi\s+(?:am|'m)\s+unable\s+to\s+(?:say|explain|express|find\s+the\s+words?)\b",
            r"\bi\s+can't\s+put\s+(?:it|this|that)\s+into\s+words\b",
        )
    )
    _HELP_PATTERNS = tuple(
        re.compile(pattern)
        for pattern in (
            r"\bhelp\s+me\s+(?:to\s+)?(?:say|explain|express|phrase|find\s+the\s+words?)\b",
            r"\bhow\s+(?:can|do)\s+i\s+(?:say|explain|express|phrase)\b",
            r"\bgive\s+me\s+(?:a\s+)?hint\b",
            r"\b(?:help\s+me\s+)?find\s+the\s+right\s+words?\b",
        )
    )
    _MORE_HELP_PATTERNS = tuple(
        re.compile(pattern)
        for pattern in (
            r"\b(?:another|one\s+more|more)\s+(?:small\s+)?(?:hint|clue|help)\b",
            r"\b(?:i\s+need|give\s+me|can\s+you\s+give\s+me)\s+more\s+help\b",
            r"\bcan\s+you\s+help\s+me\s+more\b",
        )
    )
    _DECLINE_PATTERNS = tuple(
        re.compile(pattern)
        for pattern in (
            r"\blet\s+me\s+try(?:\s+again|\s+it|\s+that)?\b",
            r"\bi(?:'ll|\s+will)\s+try\s+(?:again|it|that|myself)\b",
            r"\bi\s+(?:want|would\s+like)\s+to\s+try\s+(?:it\s+)?myself\b",
            r"\bi\s+can\s+try\s+(?:it\s+)?myself\b",
            r"\bno\s+(?:thanks|thank\s+you)\b",
            r"\bstop\s+helping\s+me\b",
        )
    )

    def decide(self, message: str, current_level: int = 0) -> BrainUnlockDecision:
        text = self._normalize(message)
        previous_level = self._bounded_level(current_level)

        # A decline takes priority if a message both mentions difficulty and asks to try alone.
        if previous_level and self._matches(text, self._DECLINE_PATTERNS):
            return BrainUnlockDecision(level=0, active=False, transition="declined")

        difficulty = self._matches(text, self._DIFFICULTY_PATTERNS)
        help_requested = self._matches(text, self._HELP_PATTERNS)
        more_help = self._matches(text, self._MORE_HELP_PATTERNS)
        if difficulty or help_requested or more_help:
            level = min(self.MAX_LEVEL, previous_level + 1) if previous_level else 1
            if previous_level == 0:
                transition = "started"
            elif level > previous_level:
                transition = "advanced"
            else:
                transition = "continued"
            return BrainUnlockDecision(level=level, active=True, transition=transition)

        if previous_level:
            return BrainUnlockDecision(level=0, active=False, transition="resumed")
        return BrainUnlockDecision()

    @classmethod
    def level_from_assistant_metadata(cls, metadata: Any) -> int:
        """Read only the latest assistant turn's small state marker; tolerate old records."""
        if not isinstance(metadata, dict):
            return 0
        state = metadata.get("brain_unlock")
        if not isinstance(state, dict) or not state.get("active"):
            return 0
        return cls._bounded_level(state.get("level", 0))

    @staticmethod
    def apply_rules_fallback(response: dict[str, str], decision: BrainUnlockDecision) -> dict[str, str]:
        """Keep Brain Unlock useful offline without pretending a rules reply is model-generated."""
        if not decision.active:
            return response

        result = dict(response)
        if decision.level == 1:
            result["reply"] = "What is one small detail you can describe? A few words are enough."
            result["suggested_topic"] = "What is the first detail you remember?"
        elif decision.level == 2:
            result["reply"] = "Try starting with, “I want to explain…” Then finish the thought in your own words."
            result["suggested_topic"] = "How would you finish that sentence?"
        else:
            result["reply"] = "For example, “I want to explain my idea, but I can't find the right words.” Now try expressing your own idea."
            result["suggested_topic"] = "How would you express your idea in one sentence?"
        return result

    @staticmethod
    def _normalize(message: str) -> str:
        return " ".join(str(message or "").casefold().replace("’", "'").split())

    @staticmethod
    def _matches(text: str, patterns: tuple[re.Pattern[str], ...]) -> bool:
        return any(pattern.search(text) for pattern in patterns)

    @classmethod
    def _bounded_level(cls, value: Any) -> int:
        try:
            return max(0, min(cls.MAX_LEVEL, int(value)))
        except (TypeError, ValueError):
            return 0
