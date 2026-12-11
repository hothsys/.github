#!/usr/bin/env bash
# shellcheck disable=SC2034
# Shared patterns for chief steps. Source this file; it only sets variables.
# CHIEF_SECRET_PAT: secret and runner environment text. Never allowed in a bot comment.
# CHIEF_FAIL_PAT: model or runner error text. Not allowed in a reply, and removed after a failed run.
CHIEF_SECRET_PAT='declare -x |GH_TOKEN=|GITHUB_TOKEN=|OPENROUTER_API_KEY=|ACTIONS_RUNTIME_TOKEN|ghs_[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|sk-or-v1-[A-Za-z0-9]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,}|[Bb]earer [A-Za-z0-9._~+/=-]{20,}'
CHIEF_FAIL_PAT='APIError|AI_APICallError|Author identity unknown|Model not found|rate-limited upstream|Process completed with exit code|Traceback \(most recent call last\)|##\[error\]'
# Long unbroken base64 or hex, and three or more NAME=value lines, look like a dump.
CHIEF_BLOB_PAT='[A-Za-z0-9+/_-]{80,}'
CHIEF_ENVLINE_PAT='^[A-Z][A-Z0-9_]{2,}='
