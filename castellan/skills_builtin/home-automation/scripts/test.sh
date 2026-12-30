#!/usr/bin/env bash
# Without configuration the client must refuse clearly.
cd "$(dirname "$0")" && echo '{}' | env -u HASS_URL -u HASS_TOKEN python3 ha.py 2>&1 | grep -q 'not set'
