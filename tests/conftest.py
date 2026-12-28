import pytest

from app.config import Config
from app.db import DB


@pytest.fixture
def cfg(tmp_path):
    return Config(data_dir=tmp_path, google_client_id="cid", google_client_secret="sec",
                  llm_base_url="http://llm/v1", llm_api_key="k")


@pytest.fixture
def db(cfg):
    return DB(cfg.db_path)


def video(i, channel="C1", **kw):
    return {"id": i, "channel_id": channel, "title": f"Titolo {i}", "thumbnail": "",
            "published_at": "2026-12-01T10:00:00Z", "duration": 600, "live": "none", "category": "27"} | kw


@pytest.fixture
def seeded(db):
    db.replace_subscriptions([{"id": "C1", "title": "Uno", "thumbnail": ""},
                              {"id": "C2", "title": "Due", "thumbnail": ""}])
    db.upsert_videos([video("a", published_at="2026-12-01T10:00:00Z"),
                      video("b", "C2", published_at="2026-12-03T10:00:00Z"),
                      video("short", published_at="2026-12-04T10:00:00Z", duration=45)])
    return db
