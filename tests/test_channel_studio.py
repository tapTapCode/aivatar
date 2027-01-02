from pathlib import Path
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import hmac
import json
import time
from uuid import uuid4
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from pipeline.api.main import app
from pipeline.core.config import settings
from pipeline.models.entities import Channel, Avatar, Project, Job, Asset, BillingOperation, CreditLedger
from pipeline.storage.db import Base, get_db
from pipeline.studio.planning import ProductionOptions, build_plan
from pipeline.studio.production import run_production


@pytest.fixture
def studio(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path}/test.db", connect_args={"check_same_thread":False})
    Base.metadata.create_all(engine)
    monkeypatch.setattr(settings,"aivatar_workspace",tmp_path / "media")
    monkeypatch.setattr(settings,"aivatar_env","test")
    def get_test_db():
        with Session(engine, expire_on_commit=False) as db: yield db
    app.dependency_overrides[get_db] = get_test_db
    # Do not run global lifespan/recover real jobs in an isolated API test.
    client = TestClient(app)
    channel = client.post('/channels',json={"name":"Test channel"}).json()
    yield client, engine, channel
    app.dependency_overrides.clear()
    engine.dispose()


def test_script_preserved_and_distributed():
    text = ' '.join(f'word{i}' for i in range(600))
    options = ProductionOptions(channel_id='channel',name='Long video',script=text,mode='demo')
    plan = build_plan(options)
    assert ' '.join(s['narration'] for s in plan['scenes']) == text
    assert len(plan['scenes']) > 6
    assert plan['scenes'][0]['start'] == 0
    assert abs(plan['scenes'][-1]['end'] - 600/145*60) < .01
    assert any(s['type'] == 'PRESENTER' for s in plan['scenes'][-2:])
    assert all(a['end'] == b['start'] for a,b in zip(plan['scenes'],plan['scenes'][1:]))


def test_profiles_and_separate_consent(studio):
    client, _, channel = studio
    assert "wildlife_nature" in client.get("/production-profiles").json()["niches"]
    response = client.patch(f"/studio/channels/{channel['id']}", json={
        "niche": "wildlife_nature", "production_mode": "faceless_broll",
    })
    assert response.json()["niche"] == "wildlife_nature"
    assert response.json()["production_mode"] == "faceless_broll"
    assert client.post("/channels", json={"name": "Invalid", "niche": "unsupported"}).status_code == 422
    avatar = client.post("/avatars", json={
        "channel_id": channel["id"], "name": "Host", "likeness_consent_status": "confirmed",
    }).json()
    assert avatar["likeness_consent_status"] == "confirmed"
    assert avatar["voice_consent_status"] == "pending"
    plan = client.post("/studio/plan", json={
        "channel_id": channel["id"], "avatar_id": avatar["id"], "name": "Video",
        "script": "An original wildlife story.", "presenter_target": 0,
    }).json()
    assert any("character's voice" in blocker for blocker in plan["blockers"])


def test_credit_reset_and_monthly_first(studio, monkeypatch):
    client, engine, _ = studio
    monkeypatch.setattr(settings, "aivatar_auth_mode", "local")
    monkeypatch.setattr(settings, "aivatar_default_credits", 0)
    base = "/studio/commercial/credits"
    reset = datetime.now(timezone.utc) + timedelta(days=10)
    for bucket, amount, expires in [("monthly", 5, reset.isoformat()), ("pack", 10, None)]:
        assert client.post(f"{base}/grants", json={
            "bucket": bucket, "amount": amount, "expires_at": expires, "reason": "Test",
        }).status_code == 200
    result = client.post(f"{base}/consume", json={"amount": 3, "reason": "Test"}).json()
    assert result == {"monthly": 2, "pack": 10, "total": 12}
    with Session(engine) as db:
        monthly = db.scalars(select(CreditLedger).where(
            CreditLedger.bucket == "monthly", CreditLedger.entry_type == "grant",
        )).one()
        monthly.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    assert client.post(f"{base}/consume", json={"amount": 11, "reason": "Test"}).status_code == 409
    assert client.get(base).json() == {"monthly": 0, "pack": 10, "total": 10}
    assert client.post(f"{base}/grants", json={
        "bucket": "pack", "amount": 1, "expires_at": reset.isoformat(), "reason": "Test",
    }).status_code == 422


def test_studio_asset_rights_lists_draft_inputs_and_persists_edits(studio, tmp_path, monkeypatch):
    client, engine, channel = studio
    monkeypatch.setattr(settings, "aivatar_auth_mode", "local")
    inputs = {
        "asset_paths": [str(tmp_path / "forest.mp4")],
        "music_path": str(tmp_path / "track.wav"),
        "narration_path": str(tmp_path / "voice.wav"),
    }
    draft = {"channel_id": channel["id"], "name": "Forest", "script": "An original wildlife story.",
             "mode": "demo", "presenter_target": 0}
    project_id = client.post("/studio/productions", json={**draft, **inputs}).json()["project"]["id"]
    other_id = client.post("/studio/productions", json=draft).json()["project"]["id"]
    with Session(engine) as db:
        db.add(Asset(project_id=project_id, kind="visual", provider="mock_image", path="/media/scene.png"))
        db.commit()

    base = "/studio/commercial/productions"
    url = f"{base}/{project_id}/assets"
    assets = client.get(url).json()
    assert [asset["kind"] for asset in assets] == ["supporting_media", "music", "narration", "visual"]
    assert all(asset["rights_json"] == {} for asset in assets)
    asset_id = assets[0]["id"]
    rights_url = f"{url}/{asset_id}/rights"
    invalid = {"source": "Creator's camera", "status": "approved", "license": " "}
    assert client.patch(rights_url, json=invalid).status_code == 422
    assert client.get(url).json() == assets

    rights = {"source": "Creator's camera", "status": "restricted",
              "license": "Written permission", "restrictions": "This episode only"}
    assert client.patch(f"{base}/{other_id}/assets/{asset_id}/rights", json=rights).status_code == 404
    assert client.patch(rights_url, json=rights).json() == {"id": asset_id, "rights_json": rights}
    assert client.get(url).json()[0]["rights_json"] == rights
    revised = {**rights, "status": "approved", "restrictions": ""}
    assert client.patch(rights_url, json=revised).status_code == 200
    with Session(engine) as db:
        assert db.get(Asset, asset_id).rights_json == revised
        assert len(db.scalars(select(Asset).where(Asset.project_id == project_id)).all()) == 2


def test_stripe_checkout_contract_and_idempotent_fulfillment(studio, monkeypatch):
    client, _, _ = studio
    from pipeline.studio import commercial

    monkeypatch.setattr(settings, "aivatar_auth_mode", "local")
    monkeypatch.setattr(settings, "aivatar_default_credits", 0)
    monkeypatch.setattr(settings, "stripe_secret_key", "sk_test_example")
    monkeypatch.setattr(settings, "stripe_webhook_secret", "test-signing-secret")
    monkeypatch.setattr(settings, "stripe_price_id", "price_monthly")
    monkeypatch.setattr(settings, "stripe_credit_price_id", "price_pack")
    monkeypatch.setattr(settings, "stripe_monthly_credits", Decimal(20))
    monkeypatch.setattr(settings, "stripe_pack_credits", Decimal(10))
    sent = {}

    class CheckoutClient:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def post(self, url, *, data, auth):
            from httpx import Request, Response
            sent.update(data)
            return Response(200, request=Request("POST", url), json={"id": "cs_test", "url": "https://checkout.stripe.com/test"})

    monkeypatch.setattr(commercial, "httpx", type("StripeTransport", (), {"Client": CheckoutClient}))
    base = "/studio/commercial"
    assert client.post(f"{base}/checkout", json={"kind": "credits"}).status_code == 200
    workspace_id = sent["client_reference_id"]
    pack_metadata = {key.removeprefix("metadata[")[:-1]: value for key, value in sent.items()
                     if key.startswith("metadata[")}
    assert pack_metadata["credits"] == "10"
    sent.clear()
    assert client.post(f"{base}/checkout", json={"kind": "subscription"}).status_code == 200
    prefix = "subscription_data[metadata]["
    monthly_metadata = {key.removeprefix(prefix)[:-1]: value for key, value in sent.items()
                        if key.startswith(prefix)}
    assert monthly_metadata["credits"] == "20"

    def webhook(kind, obj, event_id="evt_example", *, signature_valid=True, age=0):
        body = json.dumps({"id": event_id, "type": kind, "livemode": False, "data": {"object": obj}}).encode()
        timestamp = str(int(time.time()) - age)
        secret = b"test-signing-secret" if signature_valid else b"wrong-secret"
        sig = hmac.new(secret, timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
        return client.post(f"{base}/stripe/webhook", content=body, headers={"Stripe-Signature": f"t={timestamp},v1={sig}"})

    session = {"id": "cs_test", "mode": "payment", "payment_status": "unpaid",
               "client_reference_id": workspace_id, "metadata": pack_metadata}
    assert webhook("checkout.session.completed", session).json()["outcome"] == "ignored"
    session["payment_status"] = "paid"
    assert webhook("checkout.session.async_payment_succeeded", session, signature_valid=False).status_code == 400
    assert webhook("checkout.session.async_payment_succeeded", session, age=600).status_code == 400
    assert webhook("checkout.session.async_payment_succeeded", session).json()["outcome"] == "fulfilled"
    assert webhook("checkout.session.completed", session, "evt_duplicate").json()["outcome"] == "duplicate"

    invoice = {"id": "in_first", "status": "paid", "billing_reason": "subscription_create", "customer": "cus_aivatar",
               "parent": {"subscription_details": {"metadata": monthly_metadata, "subscription": "sub_aivatar"}},
               "lines": {"data": [{"pricing": {"price_details": {"price": "price_monthly"}},
                                   "period": {"end": int(time.time()) + 86400}}]}}
    assert webhook("invoice.paid", invoice).json()["outcome"] == "fulfilled"
    assert webhook("invoice.paid", invoice, "evt_invoice_retry").json()["outcome"] == "duplicate"
    assert client.get(f"{base}/credits").json() == {"monthly": 20.0, "pack": 10.0, "total": 30.0}
    assert client.get(f"{base}/status").json()["subscription"]["status"] == "active"
    # A delayed notification for a past period must not resurrect its allotment.
    invoice["id"] = "in_old"
    invoice["billing_reason"] = "subscription_cycle"
    invoice["lines"]["data"][0]["period"]["end"] = int(time.time()) - 1
    assert webhook("invoice.paid", invoice).json()["outcome"] == "fulfilled"
    assert client.get(f"{base}/credits").json()["monthly"] == 20.0
    invoice["id"] = "in_renewal"
    invoice["lines"]["data"][0]["period"]["end"] = int(time.time()) + 30 * 86400
    assert webhook("invoice.paid", invoice).json()["outcome"] == "fulfilled"
    assert webhook("customer.subscription.deleted", {"id": "sub_aivatar", "metadata": monthly_metadata}).status_code == 200
    assert client.get(f"{base}/status").json()["subscription"]["status"] == "canceled"


def test_production_billing_uses_finished_runtime_and_debits_once(studio, tmp_path, monkeypatch):
    from pipeline.render.ffmpeg import run
    from pipeline.studio.render_billing import render_credits, settle_render

    client, engine, channel = studio
    monkeypatch.setattr(settings, "aivatar_auth_mode", "local")
    monkeypatch.setattr(settings, "aivatar_default_credits", 0)
    monkeypatch.setattr(settings, "aivatar_render_credits_per_minute", Decimal(60))
    narration, asset = tmp_path / "narration.wav", tmp_path / "forest.mp4"
    run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=3", str(narration)])
    run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=blue:s=160x90:d=2", str(asset)])
    options = {"channel_id": channel["id"], "name": "Metered", "script": "A forest story.",
               "narration_path": str(narration), "asset_paths": [str(asset)], "presenter_target": 0,
               "resolution": "720p", "captions": False}
    draft = client.post("/studio/productions", json=options).json()
    project_id = draft["project"]["id"]
    # Studio now measures imported audio for every provider. Change the source
    # after review to keep testing settlement against the actual runtime.
    assert draft["review"]["estimated_render_credits"] == 3.0
    run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=4", str(narration)])
    assert not draft["review"]["ready"]
    delivery = f"/studio/productions/{project_id}/files/video"
    with Session(engine) as db:
        with pytest.raises(ValueError, match="Insufficient credits"):
            run_production(db, db.get(Project, project_id))
        assert db.get(BillingOperation, f"render:{project_id}") is None
    assert client.get(delivery).status_code == 404
    credits = "/studio/commercial/credits"
    reset = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    for kind, amount, expiry in [("monthly", 2, reset), ("pack", 10, None)]:
        assert client.post(f"{credits}/grants", json={
            "bucket": kind, "amount": amount, "expires_at": expiry, "reason": "Test allowance",
        }).status_code == 200
    with Session(engine) as db:
        job = Job(project_id=project_id, kind="studio_render", state="RUNNING")
        db.add(job)
        db.commit()
        result = run_production(db, db.get(Project, project_id), job=job)
        assert job.state == "COMPLETED"
        assert job.payload_json["result"] == result
        expected = render_credits(result["duration"], False)
        assert result["render_credits"] == float(expected) > draft["review"]["estimated_render_credits"]
        assert settle_render(db, project_id, expected) == float(expected)
        db.commit()
    assert client.get(credits).json() == {"monthly": 0, "pack": float(12 - expected), "total": float(12 - expected)}
    assert client.get(delivery).status_code == 200


def test_saved_voice_and_cross_channel_validation(studio):
    client, engine, channel = studio
    avatar = client.post('/avatars',json={'channel_id':channel['id'],'name':'Host','voice_id':'specific-voice'}).json()
    assert avatar['voice_id'] == 'specific-voice'
    other = client.post('/channels',json={'name':'Other channel'}).json()
    result = client.post('/studio/plan',json={'channel_id':other['id'],'avatar_id':avatar['id'],'name':'Video','script':'Test script','mode':'demo'})
    assert result.status_code == 422
    result = client.post('/projects',json={'channel_id':other['id'],'avatar_id':avatar['id'],'name':'Video','script':'Test script'})
    assert result.status_code == 422


def test_preflight_stops_unconfigured_paid_render(studio,monkeypatch):
    client, engine, channel = studio
    monkeypatch.setattr(settings,'ai33_api_key',None)
    monkeypatch.setattr(settings,'fal_api_key',None)
    options = {'channel_id':channel['id'],'name':'No paid request','script':'A visual story about forests.','presenter_target':0}
    review = client.post('/studio/plan',json=options).json()
    assert review['ready'] is False and len(review['blockers']) >= 2
    saved = client.post('/studio/productions',json=options).json()
    result = client.post(f"/studio/productions/{saved['project']['id']}/generate",json={'approved':True})
    assert result.status_code == 409
    with Session(engine) as db: assert db.scalars(select(Job)).first() is None


def test_duplicate_active_submission_reuses_job(studio):
    client,engine,channel = studio
    payload={'channel_id':channel['id'],'name':'Demo','script':'A short story.','mode':'demo'}
    saved=client.post('/studio/productions',json=payload).json()['project']
    with Session(engine) as db:
        job=Job(project_id=saved['id'],kind='studio_render',state='QUEUED');db.add(job);db.commit();job_id=job.id
    url=f"/studio/productions/{saved['id']}/generate"
    assert client.post(url,json={'approved':False}).status_code==422
    response=client.post(url,json={'approved':True}).json()
    assert response['job_id']==job_id and response['reused'] is True


def test_native_image_uploads(studio, tmp_path):
    from pipeline.providers.mock import MockImageProvider
    from pipeline.render.ffmpeg import ffprobe

    client, _, _ = studio
    image = MockImageProvider().generate("fixture", tmp_path, width=2560, height=1440)
    for kind in ("image", "asset"):
        response = client.post(f"/studio/uploads/{kind}", content=image.path.read_bytes(),
                               headers={"X-Filename": "scene.png"})
        assert response.status_code == 200
        stream = ffprobe(Path(response.json()["path"]))["streams"][0]
        assert (stream["width"], stream["height"]) == (2560, 1440)


def test_bad_media_rejected(studio):
    client,_,_=studio
    response=client.post('/studio/uploads/image',content=b'not an image',headers={'X-Filename':'image.png'})
    assert response.status_code==422
    response=client.post('/studio/uploads/image',content=b'x',headers={'X-Filename':'../bad.exe'})
    assert response.status_code==422


def test_demo_production_exports_video_captions_and_plan(studio, monkeypatch):
    from pipeline.render.ffmpeg import run, ffprobe
    client,engine,channel=studio
    monkeypatch.setattr(settings, "aivatar_render_credits_per_minute", Decimal(60))
    music=settings.aivatar_workspace / 'music.wav';music.parent.mkdir(parents=True,exist_ok=True)
    run(['ffmpeg','-y','-loglevel','error','-f','lavfi','-i','sine=frequency=440:duration=2',str(music)])
    options={'channel_id':channel['id'],'name':'Smoke test','script':'A short story about a beautiful forest and its wildlife.',
             'mode':'demo','presenter_target':0,'aspect_ratio':'9:16','resolution':'720p','music_path':str(music)}
    saved=client.post('/studio/productions',json=options).json()['project']
    stages=[]
    with Session(engine,expire_on_commit=False) as db:
        project=db.get(Project,saved['id'])
        result=run_production(db,project,lambda stage,fraction: stages.append(stage))
        assert result["render_credits"] == 0
        assert project.state=='COMPLETED'
        assert project.actual_cost_usd==0
        assets=db.scalars(select(Asset).where(Asset.kind=='visual')).all()
        assert all(a.provider.startswith('mock') or a.provider.startswith('cache:mock') for a in assets)
    info=ffprobe(Path(result['final']))
    video=next(s for s in info['streams'] if s['codec_type']=='video')
    assert (video['width'],video['height'])==(720,1280)
    assert any(s['codec_type']=='audio' for s in info['streams'])
    assert 'Checking exported video' in stages
    for kind in ('video','captions','plan'):
        assert client.get(f"/studio/productions/{saved['id']}/files/{kind}").status_code==200
    assert client.get(f"/studio/productions/{saved['id']}/files/secrets").status_code==404


def test_demo_presenter_split_and_resumption(studio):
    client,engine,channel=studio
    options={'channel_id':channel['id'],'name':'Presenter test','script':' '.join(['A clear documentary narration about wildlife and nature.']*5),
             'mode':'demo','presenter_target':1,'aspect_ratio':'1:1','resolution':'720p','words_per_minute':220,'scene_seconds':5}
    saved=client.post('/studio/productions',json=options).json()['project']
    with Session(engine,expire_on_commit=False) as db:
        project=db.get(Project,saved['id'])
        def interrupt(stage,fraction):
            if stage.startswith('Producing scene 2/'):
                raise RuntimeError('Simulated interruption')
        with pytest.raises(RuntimeError,match='Simulated interruption'):
            run_production(db,project,interrupt)
        master_before=db.scalars(select(Asset).where(Asset.kind=='master_audio')).first().id
        presenter_before=db.scalars(select(Asset).where(Asset.kind=='presenter_clip')).first().id
        run_production(db,project)
        assert project.state=='COMPLETED'
        assert db.get(Asset,master_before)
        assert db.get(Asset,presenter_before)
        assert any(s.type=='SPLIT' for s in project.scenes)


def test_commercial_controls_are_safe_in_local_mode(studio):
    client, _, _ = studio
    status = client.get('/studio/commercial/status')
    assert status.status_code == 200
    body = status.json()
    assert body['credits'] >= 0
    assert body['features']['voice_preview'] is True
    assert body['features']['team_roles'] is False
    assert body['features']['stripe_subscriptions'] is False
    direction = client.post('/studio/commercial/scene-direction', json={
        'script': 'Open with the problem, show the process, and close with a useful next step.',
        'visual_style': 'clean documentary',
    })
    assert direction.status_code == 200
    assert direction.json()['scenes'][0]['direction'].startswith('presenter close-up')
    assert client.get('/studio/commercial/music/recommend').json()['selected'] is None

