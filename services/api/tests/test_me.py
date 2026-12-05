"""PATCH /me: account settings (task 23)."""


def test_patch_me_sets_family_mode(client, auth_headers):
    assert client.get("/me", headers=auth_headers).json()["family_mode"] is False
    resp = client.patch("/me", headers=auth_headers, json={"family_mode": True})
    assert resp.status_code == 200
    assert resp.json()["family_mode"] is True
    assert client.get("/me", headers=auth_headers).json()["family_mode"] is True
    # Also what onboarding reports.
    assert client.get("/onboarding", headers=auth_headers).json()["family_mode"] is True

    off = client.patch("/me", headers=auth_headers, json={"family_mode": False})
    assert off.json()["family_mode"] is False


def test_patch_me_with_nothing_changes_nothing(client, auth_headers):
    before = client.get("/me", headers=auth_headers).json()
    resp = client.patch("/me", headers=auth_headers, json={})
    assert resp.status_code == 200
    assert resp.json() == before


def test_patch_me_rejects_unknown_or_bad_fields(client, auth_headers):
    assert client.patch("/me", headers=auth_headers, json={"email": "x@y.z"}).status_code == 422
    assert (
        client.patch("/me", headers=auth_headers, json={"family_mode": "maybe"}).status_code == 422
    )
    assert (
        client.patch("/me", headers=auth_headers, json={"onboarding_completed": False}).status_code
        == 422
    )


def test_patch_me_requires_auth(client):
    assert client.patch("/me", json={"family_mode": True}).status_code == 401
