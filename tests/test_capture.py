import json

import pytest

from myservice.core.capture import endpoint_of, mask_headers, mask_json, mask_url


def test_secret_headers_are_masked():
    h = mask_headers({"Cookie": "a=1", "Authorization": "Bearer x", "X-CSRF-Token": "t", "X-OWA-Canary": "c",
                      "Accept": "application/json"})
    assert h == {"Cookie": "***", "Authorization": "***", "X-CSRF-Token": "***", "X-OWA-Canary": "***",
                 "Accept": "application/json"}


def test_secret_json_fields_are_masked_at_any_depth():
    body = {"user": "me", "auth": {"access_token": "abc", "expires": 3}, "items": [{"sessionId": "s", "n": 1}]}
    assert mask_json(body) == {"user": "me", "auth": {"access_token": "***", "expires": 3},
                               "items": [{"sessionId": "***", "n": 1}]}


def test_secret_query_values_are_masked():
    assert mask_url("https://h/x?token=abc&page=2") == "https://h/x?token=%2A%2A%2A&page=2"


@pytest.mark.parametrize("url,expected", [
    ("https://h/api/notes/123?x=1", "GET /api/notes/{id}"),
    ("https://h/api/users/5f3a9c1e2b7d4e60a1b2c3d4/files", "GET /api/users/{id}/files"),
    ("https://h/api/notes", "GET /api/notes"),
])
def test_endpoints_are_grouped(url, expected):
    assert endpoint_of("GET", url) == expected


@pytest.mark.browser
def test_capture_records_the_page_and_masks_it(signed_in):
    from myservice.core import capture

    def use_the_site(page):
        page.wait_for_selector("#notes li")
        page.click("#notes li >> nth=0")
        page.wait_for_function("document.querySelector('#note').textContent.length > 0")

    path, summary = capture.run(signed_in, headless=True, on_page=use_the_site)
    endpoints = {s["endpoint"] for s in summary}
    assert {"GET /api/notes", "GET /api/notes/{id}"} <= endpoints
    lines = [json.loads(x) for x in path.read_text().splitlines()]
    assert all(r["request_headers"].get("x-csrf-token") in (None, "***") for r in lines)
    assert oct(path.stat().st_mode & 0o777) == "0o600"



@pytest.mark.browser
def test_capture_waits_and_records_until_the_time_is_up(signed_in):
    from myservice.core import capture
    path, summary = capture.run(signed_in, minutes=0.05, headless=True)  # the page loads its notes by itself
    assert "GET /api/notes" in {s["endpoint"] for s in summary}
    assert path.read_text().strip()
