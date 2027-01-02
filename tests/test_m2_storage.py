"""Profile versioning, migration compatibility and optimistic updates."""
from pathlib import Path

from alembic import command
from alembic.config import Config
import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from pipeline.core.config import settings
from pipeline.models.entities import Avatar, Channel, ProfileRevision
from pipeline.storage import migrate as bootstrap


@pytest.fixture
def storage(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'profiles.db'}"
    engine = sa.create_engine(url)
    monkeypatch.setattr(settings, "aivatar_database_url", url)
    monkeypatch.setattr(bootstrap, "engine", engine)
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).resolve().parents[1] / "migrations"))
    yield engine, config
    engine.dispose()


@pytest.mark.parametrize("path", ["local", "alembic"])
def test_profile_schema_fresh_and_existing(storage, path):
    engine, config = storage

    def upgrade():
        if path == "local":
            bootstrap.migrate()
        else:
            command.upgrade(config, "head")
        inspector = sa.inspect(engine)
        assert "profile_revisions" in inspector.get_table_names()
        assert "revision" in {c["name"] for c in inspector.get_columns("channels")}
        assert {"revision", "voice_epoch", "likeness_epoch"} <= {c["name"] for c in inspector.get_columns("avatars")}

    upgrade()
    with Session(engine) as db:
        channel = Channel(id="channel", name="Wildlife", profile_version=4)
        db.add(Avatar(id="host", name="Host", channel=channel, settings_json={"persona": "Guide"}))
        db.commit()
        assert channel.revision == 1
        assert db.get(Avatar, "host").revision == 1

    # Remove only M2 to reproduce an existing installation with real profile data.
    if path == "local":
        command.stamp(config, "0008_profile_revisions")
    command.downgrade(config, "0007_billing_operations")
    assert "profile_revisions" not in sa.inspect(engine).get_table_names()
    assert "revision" not in {c["name"] for c in sa.inspect(engine).get_columns("channels")}
    assert "voice_epoch" not in {c["name"] for c in sa.inspect(engine).get_columns("avatars")}
    upgrade()
    # Users can switch between the desktop bootstrap and Alembic.
    command.upgrade(config, "head")
    bootstrap.migrate()
    with Session(engine) as db:
        channel = db.get(Channel, "channel")
        host = db.get(Avatar, "host")
        assert (channel.profile_version, channel.revision) == (4, 1)
        assert channel.name == "Wildlife" and host.channel_id == channel.id
        assert host.settings_json == {"persona": "Guide"}
        assert (host.revision, host.voice_epoch, host.likeness_epoch) == (1, 1, 1)
        db.add(ProfileRevision(kind="character", profile_id=host.id, revision=host.revision,
                               data_json={"name": host.name}))
        host.name = "Revised"
        db.commit()
        assert (host.revision, host.voice_epoch, host.likeness_epoch) == (2, 1, 1)
        assert db.get(ProfileRevision, ("character", host.id, 1)).data_json == {"name": "Host"}
        with pytest.raises(sa.exc.IntegrityError):
            db.add(ProfileRevision(kind="character", profile_id=host.id, revision=1, data_json={}))
            db.commit()


@pytest.mark.parametrize("model", [Channel, Avatar])
def test_concurrent_profile_edit_is_rejected(storage, model):
    engine, _ = storage
    bootstrap.migrate()
    with Session(engine) as db:
        channel = Channel(id="ch", name="Channel")
        db.add(Avatar(id="av", name="Character", channel=channel))
        db.commit()
    key = "ch" if model is Channel else "av"
    with Session(engine) as first, Session(engine) as stale:
        original = stale.get(model, key)
        current = first.get(model, key)
        current.settings_json = {"consistency": "Updated"}
        first.commit()
        assert current.revision == 2
        original.name = "Lost update"
        with pytest.raises(StaleDataError):
            stale.commit()
        stale.rollback()
        assert original.settings_json == {"consistency": "Updated"}
        assert original.name != "Lost update"
