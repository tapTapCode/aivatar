"""A profile revision freezes creative choices, but never extends permission."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from pipeline.core.config import settings
from pipeline.core.services import generate_master_voice
from pipeline.models.entities import Asset, Avatar, Channel, Project, Scene
from pipeline.presenter.service import generate_presenter_for_scene
from pipeline.providers.base import ProviderUnavailable
from pipeline.render.scene_preview import render_scene_preview
from pipeline.storage.db import Base
from pipeline.studio.authorization import authorization_errors, require_cached_presenter, require_presenter, require_voice
from pipeline.studio.commercial import PreviewRequest, preview_file, voice_preview
from pipeline.studio.profiles import edit_profile, profile_data


@pytest.fixture
def studio(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "aivatar_workspace", tmp_path)
    engine = create_engine(f"sqlite:///{tmp_path / 'session.db'}")
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        channel = Channel(name="Field Notes")
        avatar = Avatar(channel=channel, name="Gia", voice_provider="ai33", voice_id="saved-voice",
                        likeness_consent_status="confirmed", voice_consent_status="confirmed",
                        presenter_provider="authorized_higgsfield", reference_image_path="portrait.png",
                        settings_json={"appearance": "short hair", "wardrobe": "green jacket",
                                       "background": "studio", "framing": "medium shot",
                                       "motion": "gesture gently", "consistency": "retain glasses"})
        db.add(channel)
        db.flush()
        project = Project(channel=channel, avatar_id=avatar.id, name="Forests", script="Listen to the forest.",
                          production_json={"mode": "production", "presenter_target": 1,
                                           "profile_snapshot": {"character": profile_data(avatar),
                                                                "channel": profile_data(channel)}})
        scene = Scene(project=project, type="PRESENTER", ordinal=1, start=0, end=5)
        db.add(project)
        db.commit()
        yield db, avatar, project, scene
    engine.dispose()


def test_voice_authorization_must_match_identity_before_generation(studio, monkeypatch):
    db, avatar, project, _ = studio
    monkeypatch.setattr("pipeline.core.services.voice_provider", lambda *_: pytest.fail("provider reached"))
    assert require_voice(db, project, "ai33", None) == "saved-voice"
    for provider, voice_id in (("69labs", "saved-voice"), ("ai33", "other")):
        with pytest.raises(ValueError, match="provider and voice ID"):
            generate_master_voice(db, project, provider, voice_id=voice_id)
    edit_profile(db, avatar, {"voice_consent_status": "revoked"}, None)
    with pytest.raises(ValueError, match="voice"):
        generate_master_voice(db, project, "ai33")
    assert project.state == "CREATED"
    assert require_voice(db, project, "imported_audio", None) is None
    assert require_voice(db, project, "mock_voice", None) is None
    project.avatar_id = None
    with pytest.raises(ValueError, match="authorized character"):
        generate_master_voice(db, project, "ai33")


def test_wrong_channel_and_provider_blocked(studio):
    db, avatar, project, _ = studio
    with pytest.raises(ValueError, match="presenter provider"):
        require_presenter(db, project, provider_name="authorized_heygen")
    other = Channel(name="Other")
    db.add(other)
    db.flush()
    project.channel_id = other.id
    assert authorization_errors(db, project)
    with pytest.raises(ValueError, match="channel"):
        require_voice(db, project, "ai33", avatar.voice_id)


def test_regrant_cannot_reauthorize_old_voice_or_preview(studio, monkeypatch):
    db, avatar, project, _ = studio
    calls = []

    def generate(text, duration, directory, voice_id):
        calls.append(voice_id)
        path = directory / "preview.wav"
        path.write_bytes(b"preview fixture")
        return SimpleNamespace(path=path, duration=duration, provider="ai33", actual_cost_usd=0)

    monkeypatch.setattr("pipeline.studio.commercial.voice_provider", lambda _: SimpleNamespace(generate=generate))
    request = PreviewRequest(avatar_id=avatar.id, channel_id=avatar.channel_id, text="Forest")
    for override in ({"channel_id": "other"}, {"voice_id": "other"}, {"provider": "69labs"}):
        with pytest.raises(HTTPException) as error:
            voice_preview(request.model_copy(update=override), db)
        assert error.value.status_code == 403
    preview = voice_preview(request, db)
    preview_id, filename = preview["preview_url"].split("/")[-2:]
    assert preview_file(preview_id, filename, db).headers["cache-control"] == "private, no-store"
    with pytest.raises(HTTPException):
        preview_file(preview_id, "authorization.json", db)
    edit_profile(db, avatar, {"voice_consent_status": "revoked"}, None)
    with pytest.raises(HTTPException):
        voice_preview(request, db)
    edit_profile(db, avatar, {"voice_consent_status": "confirmed"}, None)
    assert authorization_errors(db, project)
    with pytest.raises(HTTPException):
        preview_file(preview_id, filename, db)
    assert calls == ["saved-voice"]


def test_revocation_in_other_session_blocks_cached_presenter_and_preview(studio, tmp_path):
    db, avatar, project, scene = studio
    clip = tmp_path / "cached.mp4"
    clip.write_bytes(b"cached")
    db.add(Asset(project=project, scene_id=scene.id, kind="presenter_clip",
                 provider=avatar.presenter_provider, path=str(clip)))
    db.commit()
    with Session(db.get_bind()) as admin:
        edit_profile(admin, admin.get(Avatar, avatar.id), {"likeness_consent_status": "revoked"}, None)
    assert authorization_errors(db, project)
    assert require_voice(db, project, "ai33", None) == "saved-voice"
    with pytest.raises(ValueError, match="likeness"):
        generate_presenter_for_scene(db, project, scene, provider_name="mock_presenter")
    with pytest.raises(ValueError, match="likeness"):
        render_scene_preview(db, project, scene)
    edit_profile(db, avatar, {"likeness_consent_status": "confirmed"}, None)
    with pytest.raises(ValueError, match="authorization changed"):
        require_presenter(db, project)


def test_presenter_uses_pinned_styling_after_edit(studio, tmp_path, monkeypatch):
    db, avatar, project, scene = studio
    edit_profile(db, avatar, {"settings_json": {"wardrobe": "yellow jacket"}}, None)
    assert authorization_errors(db, project) == []
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"audio")
    db.add(Asset(project=project, kind="master_audio", provider="imported_audio", path=str(audio)))
    db.commit()
    monkeypatch.setattr("pipeline.presenter.service.cut_audio_segment", lambda *_: None)
    monkeypatch.setattr("pipeline.presenter.service.assert_project_budget", lambda *_: 0)

    class Observed(Exception):
        pass

    def record(*args, **kwargs):
        assert kwargs["reference_image_path"] == "portrait.png"
        assert "yellow jacket" not in kwargs["prompt"]
        for text in ("short hair", "green jacket", "studio", "medium shot", "gesture gently", "retain glasses"):
            assert text in kwargs["prompt"]
        raise Observed

    monkeypatch.setattr("pipeline.presenter.service.presenter_provider", lambda _: SimpleNamespace(generate=record))
    with pytest.raises(Observed):
        generate_presenter_for_scene(db, project, scene)


def test_bound_character_never_shares_media_with_backup(studio, tmp_path, monkeypatch):
    db, avatar, project, scene = studio
    clip = Asset(project_id=project.id, scene_id=scene.id, kind="presenter_clip",
                 provider="musetalk_fallback", metadata_json={"primary_provider": avatar.presenter_provider})
    with pytest.raises(ValueError, match="presenter provider"):
        require_cached_presenter(db, project, clip)
    audio = tmp_path / "audio.wav"
    audio.write_bytes(b"audio")
    db.add(Asset(project=project, kind="master_audio", provider="imported_audio", path=str(audio)))
    db.commit()
    monkeypatch.setattr("pipeline.presenter.service.cut_audio_segment", lambda *_: None)
    monkeypatch.setattr("pipeline.presenter.service.assert_project_budget", lambda *_: 0)
    attempts = []

    def provider(name):
        attempts.append(name)

        def fail(*args, **kwargs):
            raise ProviderUnavailable("offline")

        return SimpleNamespace(generate=fail)

    monkeypatch.setattr("pipeline.presenter.service.presenter_provider", provider)
    with pytest.raises(ProviderUnavailable, match="offline"):
        generate_presenter_for_scene(db, project, scene, allow_fallback=True)
    assert attempts == ["authorized_higgsfield"]


@pytest.mark.parametrize("missing", [None, "  "])
def test_hosted_voice_never_inherits_provider_defaults(studio, monkeypatch, missing):
    db, avatar, project, _ = studio
    avatar.voice_id = missing
    project.production_json = {**project.production_json, "profile_snapshot": {"character": profile_data(avatar)}}
    db.commit()
    monkeypatch.setattr("pipeline.studio.commercial.voice_provider", lambda _: pytest.fail("provider reached"))
    monkeypatch.setattr("pipeline.core.services.voice_provider", lambda _: pytest.fail("provider reached"))
    assert "voice ID" in authorization_errors(db, project)[0]
    with pytest.raises(ValueError, match="voice ID"):
        generate_master_voice(db, project, "ai33")
    with pytest.raises(HTTPException) as error:
        voice_preview(PreviewRequest(avatar_id=avatar.id, provider="ai33", text="Preview this voice"), db)
    assert "voice ID" in error.value.detail
    project.production_json = {**project.production_json, "narration_path": "local.wav"}
    assert authorization_errors(db, project) == []
