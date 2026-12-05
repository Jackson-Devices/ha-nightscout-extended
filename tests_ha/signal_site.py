"""Mock the bounded legacy SGV read for Home Assistant fixtures."""

import re

from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMockResponse

URL = "https://parity.example.invalid"
ENTRIES_V1 = "/api/v1/entries.json"


def _mock_v1_sgv(mocker, entries=(), *, status=200, site_url=URL):
    """Serve a legacy snapshot using the requested measurement-time bounds."""
    path = re.escape(site_url + ENTRIES_V1)

    async def entries_response(method, url, _data):
        query = url.query
        assert set(query) - {"token"} == {
            "find[date][$gte]", "find[date][$lt]", "count",
        }
        start, end = int(query["find[date][$gte]"]), int(query["find[date][$lt]"])
        assert start < end
        count = int(query["count"])
        assert count > 0
        rows = sorted(
            (row for row in entries if start <= row["date"] < end),
            key=lambda row: row["date"], reverse=True,
        )
        return AiohttpClientMockResponse(method, url, status=status, json=rows[:count])

    mocker.get(re.compile(rf"^{path}\?"), side_effect=entries_response)
