from __future__ import annotations

import io

from PIL import Image

from app.jobs.worker import Worker

PROJECT = {
    "title": "What Would Happen If the Internet Disappeared?",
    "prompt": "Explain what happens in the first 48 hours without the Internet.",
    "target_duration_s": 18,
    "primary_language": "en",
    "visual_style": "documentary-viz",
    "master_aspect": "16:9",
    "settings": {"render_profiles": ["preview-360p"], "max_shot_s": 6},
}


def png_bytes(size=(128, 128)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(buf, "PNG")
    return buf.getvalue()


async def test_auth_flow(client):
    r = await client.post("/api/auth/register", json={"email": "a@example.com", "password": "short",
                                                      "display_name": "A"})
    assert r.status_code == 422
    r = await client.post("/api/auth/register", json={"email": "a@example.com", "password": "long-enough-pw",
                                                      "display_name": "A"})
    assert r.status_code == 201 and r.json()["user"]["role"] == "admin"  # first user
    assert (await client.post("/api/auth/register", json={"email": "A@example.com", "password": "long-enough-pw",
                                                          "display_name": "A"})).status_code == 409
    assert (await client.post("/api/auth/login", json={"email": "a@example.com", "password": "nope-nope-nope"})
            ).status_code == 401
    r = await client.post("/api/auth/login", json={"email": "a@example.com", "password": "long-enough-pw"})
    token = r.json()["access_token"]
    assert (await client.get("/api/auth/me")).status_code == 401
    me = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.json()["email"] == "a@example.com"
    assert (await client.get("/api/auth/me", headers={"Authorization": "Bearer garbage"})).status_code == 401


async def test_catalog_and_providers_hide_secrets(auth_client):
    cat = (await auth_client.get("/api/meta/catalog")).json()
    assert any(l["code"] == "ur" and l["direction"] == "rtl" for l in cat["languages"])
    assert any(p["slug"] == "shorts-1080" for p in cat["render_profiles"])
    prov = (await auth_client.get("/api/meta/providers")).text
    assert "api_key" not in prov.lower()


async def test_project_validation_and_isolation(auth_client, client):
    bad = PROJECT | {"primary_language": "xx"}
    assert (await auth_client.post("/api/projects", json=bad)).status_code == 422
    assert (await auth_client.post("/api/projects", json=PROJECT | {"master_aspect": "7:3"})).status_code == 422
    r = await auth_client.post("/api/projects", json=PROJECT)
    assert r.status_code == 201
    pid = r.json()["id"]

    # A second user cannot see or touch it
    other = await client.post("/api/auth/register", json={"email": "b@example.com", "password": "long-enough-pw",
                                                          "display_name": "B"})
    h = {"Authorization": f"Bearer {other.json()['access_token']}"}
    assert (await client.get(f"/api/projects/{pid}", headers=h)).status_code == 404
    assert (await client.post(f"/api/projects/{pid}/generate", headers=h)).status_code == 404
    assert (await client.get("/api/projects", headers=h)).json() == []


async def test_prompts_add_edit_reorder(auth_client):
    pid = (await auth_client.post("/api/projects", json=PROJECT)).json()["id"]
    url = f"/api/projects/{pid}/prompts"
    p2 = (await auth_client.post(url, json={"text": "Now explain undersea cables."})).json()
    p3 = (await auth_client.post(f"/api/projects/{pid}/prompts", json={"text": "Finish with 48-hour effects."})).json()
    prompts = (await auth_client.get(f"/api/projects/{pid}/prompts")).json()
    assert [p["position"] for p in prompts] == [0, 1, 2]
    ids = [p3["id"], prompts[0]["id"], p2["id"]]
    r = await auth_client.post(f"/api/projects/{pid}/prompts/reorder", json={"ids": ids})
    assert [p["id"] for p in r.json()] == ids
    r = await auth_client.patch(f"/api/projects/{pid}/prompts/{p2['id']}", json={"text": "Undersea cables, visually."})
    assert r.json()["text"] == "Undersea cables, visually."
    assert (await auth_client.post(f"/api/projects/{pid}/prompts/reorder", json={"ids": ids[:2]})).status_code == 422


async def test_character_reference_upload_security(auth_client):
    pid = (await auth_client.post("/api/projects", json=PROJECT)).json()["id"]
    c = (await auth_client.post(f"/api/projects/{pid}/characters", json={"name": "Nova", "appearance": "blue"})).json()
    url = f"/api/projects/{pid}/characters/{c['id']}/references"
    # rights not confirmed
    r = await auth_client.post(url, files={"file": ("a.png", png_bytes(), "image/png")})
    assert r.status_code == 422
    # disguised non-image
    r = await auth_client.post(url, files={"file": ("evil.png", b"<?php system($_GET[1]); ?>" * 4, "image/png")},
                               data={"rights_confirmed": "true"})
    assert r.status_code == 415
    # valid, with hostile filename
    r = await auth_client.post(url, files={"file": ("../../etc/passwd.png", png_bytes(), "image/png")},
                               data={"rights_confirmed": "true", "notes": "front view"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["asset"]["original_filename"] == "passwd.png"
    assert "storage" not in r.text and "/projects/" not in body["asset"]["url"].split("?")[0].replace("/api/", "")
    # media URL works and is bound to the asset
    content = await auth_client.get(body["asset"]["url"])
    assert content.status_code == 200 and content.headers["content-type"] == "image/png"
    forged = body["asset"]["url"].replace(body["asset"]["id"], "00000000-0000-0000-0000-000000000000")
    assert (await auth_client.get(forged)).status_code == 403


async def test_generate_render_and_edit_via_api(auth_client):
    pid = (await auth_client.post("/api/projects", json=PROJECT)).json()["id"]
    est = (await auth_client.get(f"/api/projects/{pid}/estimate")).json()
    assert est["shots"] >= 3 and est["cost_usd"]["complete"] is True  # dev providers report $0

    r = await auth_client.post(f"/api/projects/{pid}/generate")
    assert r.status_code == 202
    assert (await auth_client.post(f"/api/projects/{pid}/generate")).status_code == 409  # already running

    await Worker("api-test").run_until_idle(timeout=300)

    prog = (await auth_client.get(f"/api/projects/{pid}/progress")).json()
    assert prog["active"] is False and prog["overall"] == 1.0, prog
    assert all(s["status"] == "completed" for s in prog["stages"])

    structure = (await auth_client.get(f"/api/projects/{pid}/structure")).json()
    shots = [sh for ch in structure["chapters"] for sc in ch["scenes"] for sh in sc["shots"]]
    assert shots and all(sh["current_take"]["clip_url"] for sh in shots)
    assert all(sh["current_take"]["is_dev"] for sh in shots)

    renders = (await auth_client.get(f"/api/projects/{pid}/renders")).json()
    assert len(renders) == 1 and renders[0]["status"] == "completed"
    assert renders[0]["is_dev"] is True and renders[0]["qc_report"]["passed"]
    assert {s["format"] for s in renders[0]["subtitles"]} == {"srt", "vtt"}
    video = await auth_client.get(renders[0]["video_url"], headers={"Range": "bytes=0-99"})
    assert video.status_code == 206 and len(video.content) == 100

    docs = {d["kind"]: d for d in (await auth_client.get(f"/api/projects/{pid}/documents")).json()}
    assert docs["metadata"]["content"]["title"]

    # Edit a line and a shot, regenerate just that shot, select previous take, version + revert
    shot = shots[0]
    line = shot["lines"][0]
    r = await auth_client.patch(f"/api/projects/{pid}/lines/{line['id']}", json={"text": "A brand new opening line."})
    assert r.status_code == 200
    v = (await auth_client.post(f"/api/projects/{pid}/versions", json={"label": "before regen"})).json()
    r = await auth_client.post(f"/api/projects/{pid}/shots/{shot['id']}/regenerate",
                               json={"visual": True, "voice": True})
    assert r.status_code == 202
    await Worker("api-test-2").run_until_idle(timeout=120)
    takes = (await auth_client.get(f"/api/projects/{pid}/shots/{shot['id']}/takes")).json()
    assert len(takes) == 2 and takes[0]["version"] == 2
    s2 = (await auth_client.get(f"/api/projects/{pid}/shots/{shot['id']}")).json()
    assert s2["current_take"]["version"] == 2 and s2["lines"][0]["text"] == "A brand new opening line."

    r = await auth_client.post(f"/api/projects/{pid}/versions/{v['number']}/revert")
    assert r.status_code == 200
    s3 = (await auth_client.get(f"/api/projects/{pid}/shots/{shot['id']}")).json()
    assert s3["current_take"]["version"] == 1

    # Re-render a vertical Shorts preview of the same project with burned subtitles
    r = await auth_client.post(f"/api/projects/{pid}/renders", json={"profile": "preview-vertical",
                                                                     "subtitle_mode": "burned"})
    assert r.status_code == 202
    await Worker("api-test-3").run_until_idle(timeout=120)
    renders = (await auth_client.get(f"/api/projects/{pid}/renders")).json()
    vertical = next(x for x in renders if x["profile"] == "preview-vertical")
    assert vertical["status"] == "completed", vertical


async def test_localize_reuses_visuals(auth_client):
    pid = (await auth_client.post("/api/projects", json=PROJECT | {"target_duration_s": 12})).json()["id"]
    await auth_client.post(f"/api/projects/{pid}/generate")
    await Worker("loc").run_until_idle(timeout=300)
    before = (await auth_client.get(f"/api/projects/{pid}/assets?kind=video")).json()
    clips_before = [a for a in before if a["source"] == "generated"]

    r = await auth_client.post(f"/api/projects/{pid}/localize", json={
        "language": "ur", "renders": [{"profile": "preview-360p", "subtitle_mode": "both"}]})
    assert r.status_code == 202
    await Worker("loc2").run_until_idle(timeout=300)

    after = (await auth_client.get(f"/api/projects/{pid}/assets?kind=video")).json()
    assert len([a for a in after if a["source"] == "generated"]) == len(clips_before)  # no new visuals
    renders = (await auth_client.get(f"/api/projects/{pid}/renders")).json()
    ur = next(x for x in renders if x["language"] == "ur")
    assert ur["status"] == "completed", ur
    structure = (await auth_client.get(f"/api/projects/{pid}/structure?language=ur")).json()
    assert "ur" in structure["languages"]


async def test_extend_appends_chapters(auth_client):
    pid = (await auth_client.post("/api/projects", json=PROJECT | {"target_duration_s": 12})).json()["id"]
    await auth_client.post(f"/api/projects/{pid}/generate")
    await Worker("ext").run_until_idle(timeout=300)
    ch_before = (await auth_client.get(f"/api/projects/{pid}/structure")).json()["chapters"]
    r = await auth_client.post(f"/api/projects/{pid}/extend", json={"prompt": "Continue with the recovery.",
                                                                    "duration_s": 12})
    assert r.status_code == 202
    await Worker("ext2").run_until_idle(timeout=300)
    ch_after = (await auth_client.get(f"/api/projects/{pid}/structure")).json()["chapters"]
    assert len(ch_after) > len(ch_before)
    assert [c["id"] for c in ch_after[: len(ch_before)]] == [c["id"] for c in ch_before]  # untouched
    project = (await auth_client.get(f"/api/projects/{pid}")).json()
    assert project["target_duration_s"] == 24
