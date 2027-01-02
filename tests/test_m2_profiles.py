"""Studio HTTP contracts for reusable profiles and safe draft approval."""
import pytest
from sqlalchemy.orm import Session

from pipeline.core.config import settings
from pipeline.models.entities import Asset, Project
from pipeline.studio.production import run_production
from pipeline.studio.profiles import project_avatar
from test_channel_studio import studio


@pytest.fixture
def profiles(studio):
    client, engine, channel = studio
    base = {"channel_id": channel["id"], "name": "Kai"}
    host = client.post("/avatars", json={
        **base, "voice_id": "studio-voice", "voice_consent_status": "confirmed",
        "likeness_consent_status": "confirmed", "settings_json": {"wardrobe": "blue shirt"},
    }).json()
    draft = {"channel_id": channel["id"], "avatar_id": host["id"],
             "name": "Forest", "script": "The understory shelters new growth."}
    return client, engine, base, draft, "/studio/channels/" + channel["id"], "/studio/characters/" + host["id"]


def test_channel_and_host_reuse_with_overrides_and_revisions(profiles):
    client, engine, base, draft, channel, host = profiles
    style = {"audience": "Students", "narration_tone": "Friendly", "layout": "pip",
             "visual_style": "Soft shadows", "music_volume": 0.2, "captions": True}
    patch = {"resolution": "1440p", "aspect_ratio": "9:16", "settings_json": style}
    assert client.patch(channel, json=patch).json()["revision"] == 2
    assert client.patch(channel, json=patch).json()["revision"] == 2
    assert client.patch(channel, json={**patch, "expected_revision": 1}).status_code == 409
    reviewed = {**draft, "expected_channel_revision": 2, "expected_character_revision": 1}
    first = client.post("/studio/productions", json=reviewed).json()["project"]
    saved = first["production_json"]
    assert all(saved[k] == v for k, v in style.items())
    assert first["aspect_ratio"] == "9:16" and first["resolution"] == "1440p"
    second = client.post("/studio/productions", json={
        **reviewed, "name": "Coast", "music_volume": 0, "captions": False,
    }).json()["project"]["production_json"]
    assert second["music_volume"] == 0 and second["captions"] is False
    assert second["profile_snapshot"] == saved["profile_snapshot"]
    assert client.post("/studio/plan", json=reviewed).status_code == 200
    change = {**base, "expected_revision": 1, "settings_json": {"wardrobe": "green shirt"}}
    edited = client.put(host, json=change).json()
    assert edited["revision"] == 2 and edited["likeness_consent_status"] == "confirmed"
    assert client.put(host, json=change).status_code == 409
    assert client.post("/studio/productions", json=reviewed).status_code == 409
    client.patch(channel, json={"settings_json": {"audience": "Teachers"}}).raise_for_status()
    assert client.post("/studio/plan", json={**reviewed, "expected_character_revision": 2}).status_code == 409
    latest = client.post("/studio/productions", json=draft).json()["project"]["production_json"]
    assert latest["audience"] == "Teachers" and latest["visual_style"] == style["visual_style"]
    assert latest["profile_snapshot"]["character"]["settings_json"]["wardrobe"] == "green shirt"
    with Session(engine) as db:
        p = db.get(Project, first["id"])
        assert p.production_json == saved
        assert project_avatar(db, p).settings_json["wardrobe"] == "blue shirt"
    assert [x["revision"] for x in client.get(channel + "/revisions").json()] == [3, 2, 1]
    assert [x["revision"] for x in client.get(host + "/revisions").json()] == [2, 1]
    assert client.post("/studio/productions", json=saved).status_code == 422


def test_revocation_and_regrant_block_saved_approval_and_legacy_routes(profiles):
    client, engine, base, draft, _, host = profiles
    saved = client.post("/studio/productions", json=draft).json()["project"]
    pid = saved["id"]
    for status in ("revoked", "confirmed"):
        client.put(host, json={**base, "voice_consent_status": status}).raise_for_status()
        denied = client.post(f"/studio/productions/{pid}/generate", json={"approved": True})
        assert denied.status_code == 409 and "voice" in denied.text.lower()
        assert client.post(f"/projects/{pid}/render-presenter").status_code == 409
        with Session(engine) as db, pytest.raises(ValueError, match="(?i)voice"):
            run_production(db, db.get(Project, pid))
    edited = client.put(host, json={**base, "voice_id": "another-voice"}).json()
    assert edited["voice_consent_status"] == "pending"
    assert edited["likeness_consent_status"] == "confirmed"


def test_reference_files_and_secondary_identity_change(profiles, tmp_path):
    client, _, base, _, _, host = profiles
    folder = settings.aivatar_workspace / "uploads"
    folder.mkdir(parents=True, exist_ok=True)
    primary, other, outside = folder / "a.png", folder / "b.jpg", tmp_path / "private.png"
    for path in (primary, other, outside):
        path.write_bytes(path.name.encode())
    client.put(host, json={**base, "reference_image_path": str(primary),
                          "likeness_consent_status": "confirmed"}).raise_for_status()
    result = client.put(host, json={**base, "settings_json": {"reference_images": [str(other), str(outside)]}})
    assert result.json()["likeness_consent_status"] == "pending"
    assert client.get(host + "/image").content == b"a.png"
    assert client.get(host + "/image?index=1").content == b"b.jpg"
    for index in (-1, 2, 3):
        assert client.get(host + f"/image?index={index}").status_code == 404


def test_imported_narration_cannot_reuse_hosted_master(profiles, tmp_path):
    client, engine, _, draft, _, _ = profiles
    options = {**draft, "avatar_id": None, "layout": "voiceover_only",
               "narration_path": str(tmp_path / "upload.wav")}
    pid = client.post("/studio/productions", json=options).json()["project"]["id"]
    assert client.post(f"/projects/{pid}/voice", json={"provider": "ai33"}).status_code == 409
    with Session(engine) as db:
        db.add(Asset(project_id=pid, kind="master_audio", provider="ai33", path="prior.wav"))
        db.commit()
        with pytest.raises(ValueError, match="approved provider"):
            run_production(db, db.get(Project, pid))
