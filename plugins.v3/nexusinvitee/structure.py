"""Use one unsupported-structure decision for cached display and bulk skipping."""
import re


def apply_failure_state(cached, current):
    """Preserve members but supersede an old unsupported tag with new evidence."""
    tag = current.get("structure_tag")
    if tag == "unknown_structure":
        cached["structure_tag"] = "unknown_structure"
        cached.pop("access_state", None)
        cached.pop("challenge_blocked", None)
        if "unsupported_parser_attempt" in current:
            cached["unsupported_parser_attempt"] = current["unsupported_parser_attempt"]
    elif current.get("access_state") == "two_factor":
        cached.update(structure_tag="access_pending", access_state="two_factor")
        cached.pop("challenge_blocked", None)
        cached.setdefault("invite_status", {})["can_invite"] = False
    elif current.get("challenge_blocked"):
        cached.update(structure_tag="access_challenge", challenge_blocked=True)
        cached.pop("access_state", None)
    elif current.get("access_state") in ("login", "dynamic", "invalid", "http_error"):
        cached["structure_tag"] = "dynamic_unresolved" if current["access_state"] == "dynamic" else "access_pending"
        cached["access_state"] = current["access_state"]
        cached.pop("challenge_blocked", None)
    elif tag in ("specific_handler", "nexusphp", "access_pending", "dynamic_unresolved"):
        cached["structure_tag"] = tag
        cached.pop("access_state", None)
        cached.pop("challenge_blocked", None)
    if cached.get("structure_tag") != "unknown_structure":
        cached.pop("unsupported_parser_attempt", None)
    if isinstance(current.get("site_profile"), dict):
        cached["site_profile"] = current["site_profile"]
    return cached


def _cached_payloads(data):
    for _ in range(4):
        if not isinstance(data, dict):
            break
        yield data
        data = data.get("data")


def cached_site_schema(data):
    """Use the newest stored page fingerprint, including nested legacy caches."""
    for payload in _cached_payloads(data):
        profile = payload.get("site_profile")
        if isinstance(profile, dict):
            return profile.get("schema")
    return None


def is_unknown_structure(data):
    """Read explicit tags and older error-only caches, including nested imports.

    A browser challenge or a known parser result is not an unsupported layout.
    Never infer this state from transport errors or an empty member list.
    """
    for payload in _cached_payloads(data):
        tag = payload.get("structure_tag")
        if payload.get("challenge_blocked") or tag in ("access_challenge", "access_pending", "dynamic_unresolved", "nexusphp", "specific_handler"):
            return False
        if tag == "unknown_structure":
            return True
        status = payload.get("invite_status")
        reason = status.get("reason", "") if isinstance(status, dict) else ""
        text = f"{reason} {payload.get('error', '')}"
        if re.search(r"非\s*nexus(?:php)?|未知结构", text, re.IGNORECASE):
            return True
    return False
