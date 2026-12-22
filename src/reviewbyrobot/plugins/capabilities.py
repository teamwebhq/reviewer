"""Capabilities plugins advertise. The core branches on these, never on plugin names."""

from enum import StrEnum


class Capability(StrEnum):
    # Sandbox
    SNAPSHOT = "snapshot"  # capture a sandbox's disk and boot new sandboxes from it
    FORK = "fork"  # copy a running sandbox
    PUBLIC_URL = "public_url"  # expose a port on a public HTTPS URL
    DOCKER = "docker"  # a Docker daemon (and compose) is available inside
    # Forge
    THREAD_RESOLVE = "thread_resolve"  # review threads can be marked resolved
    CHECKS = "checks"  # rich status reporting (e.g. GitHub check runs)
    INLINE_REVIEW = "inline_review"  # comments anchored to file/line
    # Agent
    STRUCTURED_OUTPUT = "structured_output"  # agent can be constrained to a JSON schema
