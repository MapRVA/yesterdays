from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

import pytest
import vcr

from subjects.wikidata_closure import WDQS_ENDPOINT

WIKIDATA_CASSETTE = Path(__file__).parent / "subjects/cassettes/wikidata.yaml"
WDQS_HOST = urlsplit(WDQS_ENDPOINT).hostname

# Everything else is dropped from recordings: Wikidata's responses carry the
# requester's IP address and location, and the cassette is committed.
RECORDED_HEADERS = {"content-type", "content-encoding", "location"}


def pytest_addoption(parser):
    parser.addoption(
        "--record-wikidata",
        action="store_true",
        help="Fetch Wikidata responses missing from the cassette and record them.",
    )


def _only_wikidata(request):
    """Leave requests to any other host alone."""
    if request.host == WDQS_HOST or f".{request.host}".endswith(".wikidata.org"):
        return request
    return None


def _strip_headers(response):
    response["headers"] = {
        name: value
        for name, value in response["headers"].items()
        if name.lower() in RECORDED_HEADERS
    }
    return response


def _hydrate_for_real(*args, **kwargs):
    pytest.fail("hydrate_wikidata_item was queued for real; patch its delay().")


@pytest.fixture(scope="session", autouse=True)
def replay_wikidata(request):
    """Answer Wikidata requests from a recording, never the live site.

    Session-scoped so that it also covers setUpTestData. A request that isn't
    in the cassette raises unless --record-wikidata is given. The cassette
    can't reach Celery workers, so queueing a hydration fails the test.
    """
    recording = request.config.getoption("--record-wikidata")
    with (
        vcr.use_cassette(
            str(WIKIDATA_CASSETTE),
            record_mode="new_episodes" if recording else "none",
            match_on=("method", "scheme", "host", "port", "path", "query", "body"),
            before_record_request=_only_wikidata,
            before_record_response=_strip_headers,
            allow_playback_repeats=True,
        ),
        patch("subjects.tasks.hydrate_wikidata_item.apply_async", _hydrate_for_real),
    ):
        yield
