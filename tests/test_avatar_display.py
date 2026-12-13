"""Avatar display: profile photo wherever an avatar renders.

Bug (Dec 13): the sidebar identity area always showed a generic
initial-letter circle next to @flan / Log out, even with a profile
photo set. The profile page, Settings photo card, and follow-list
rows already honored the photo; the sidebar never checked, and
runner-search rows rendered no avatar at all.

Fix: get_user_by_id carries a has_photo flag (never the bytes), a
shared _avatar.html macro renders photo-or-initial, the sidebar and
search rows use it.
"""

import pytest
from fastapi.testclient import TestClient

import app.db as db
from app.auth import (
    clear_profile_photo,
    get_user_by_email,
    get_user_by_id,
    search_users,
    set_profile_photo,
    set_username,
)
from app.main import app

PNG_BYTES = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


@pytest.fixture
def client(tmp_path):
    db.DB_PATH = tmp_path / "test.db"
    db.init_db()
    return TestClient(app)


def _register(client, email="babyalan@test.com", password="password123"):
    client.post("/register", data={"email": email, "password": password})
    return get_user_by_email(email)


def test_get_user_by_id_carries_has_photo_flag(client):
    user = _register(client)
    assert not get_user_by_id(user["id"])["has_photo"]
    set_profile_photo(user["id"], PNG_BYTES)
    assert get_user_by_id(user["id"])["has_photo"]
    clear_profile_photo(user["id"])
    assert not get_user_by_id(user["id"])["has_photo"]


def test_sidebar_shows_photo_when_set(client):
    user = _register(client)
    set_username(user["id"], "flan")
    set_profile_photo(user["id"], PNG_BYTES)
    page = client.get("/").text
    assert 'class="avatar-img"' in page
    assert 'src="/u/flan/photo"' in page
    # The generic email-initial circle is gone.
    assert '<span class="avatar" aria-hidden="true">B</span>' not in page


def test_sidebar_shows_initial_without_photo(client):
    user = _register(client)
    set_username(user["id"], "flan")
    page = client.get("/").text
    assert '<span class="avatar" aria-hidden="true">B</span>' in page
    assert 'class="avatar-img"' not in page


def test_sidebar_photo_works_before_username_set(client):
    """No username yet: own photo is served at /settings/photo."""
    user = _register(client)
    set_profile_photo(user["id"], PNG_BYTES)
    page = client.get("/").text
    assert 'class="avatar-img"' in page
    assert 'src="/settings/photo"' in page


def test_search_rows_show_other_users_photo_or_initial(client):
    _register(client)
    other = _register(client, email="adyn@test.com")
    set_username(other["id"], "adynl")
    set_profile_photo(other["id"], PNG_BYTES)
    third = _register(client, email="nophoto@test.com")
    set_username(third["id"], "nophoto")

    results = {r["username"]: r for r in search_users("adynl")}
    assert results["adynl"]["has_photo"]
    results = {r["username"]: r for r in search_users("nophoto")}
    assert not results["nophoto"]["has_photo"]

    page = client.get("/users", params={"q": "adynl"}).text
    assert 'src="/u/adynl/photo"' in page
    page = client.get("/users", params={"q": "nophoto"}).text
    assert 'class="avatar-initials-sm"' in page
    assert "/u/nophoto/photo" not in page
