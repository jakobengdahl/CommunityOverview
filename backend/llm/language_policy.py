from typing import Any, Dict


def get_language_policy(presentation: Dict[str, Any]) -> Dict[str, Any]:
    """Return a normalized graph language policy from presentation config.

    Only configured values: no language is assumed when none is configured.
    """
    policy = dict(presentation.get("language_policy") or {})
    # Not ``default_language``: that has a code default, and an assistant
    # must not state a policy nobody configured.
    primary_language = policy.get("primary_language") or None
    allowed_languages = policy.get("allowed_languages") or (
        [primary_language] if primary_language else []
    )

    return {
        "mode": policy.get("mode", "preferred"),
        "primary_language": primary_language,
        "allowed_languages": allowed_languages,
        "description_sv": policy.get("description_sv", ""),
        "description_en": policy.get("description_en", ""),
    }


def format_language_policy_for_prompt(
    presentation: Dict[str, Any], *, external_agent: bool = False
) -> str:
    """Format graph language policy instructions for prompts and MCP agents."""
    policy = get_language_policy(presentation)
    user_language_line = (
        "- You may still respond to the user in their own language, but any new or updated graph content must follow this language policy."
        if external_agent
        else "- You may respond to the user in their own language, but any new or updated graph content must follow this language policy."
    )
    if not policy["primary_language"]:
        return (
            "LANGUAGE POLICY:\n"
            "- No graph language policy is configured; do not state one to "
            "the user.\n"
        )
    # The description is the text the web app shows users; state it as-is.
    description = policy["description_en"] or policy["description_sv"]
    description_line = f"- Policy description: {description}\n" if description else ""

    return (
        "LANGUAGE POLICY:\n"
        f"- Mode: {policy['mode']}\n"
        f"- Primary language for graph content: {policy['primary_language']}\n"
        f"- Allowed languages for graph content: {', '.join(policy['allowed_languages'])}\n"
        f"{description_line}"
        f"{user_language_line}\n"
    )
