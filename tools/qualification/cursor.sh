#!/usr/bin/env bash
# Cursor adapter. It only selects the provider name and calls the shared bootstrap.
set -euo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
exec python3 "$root/tools/qualification/bootstrap.py" --provider cursor "$@"
